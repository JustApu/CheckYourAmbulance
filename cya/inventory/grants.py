"""Receipt-backed, append-only Inventory grant changes (SPEC 10.5 IAZ-3 to IAZ-4)."""

from django.db.models import F, Window
from django.db.models.functions import RowNumber

from cya.accounts.fields import new_id
from cya.accounts.models import User
from cya.authorization.backend import canonical_id, load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, current_custom_role_ids, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import (
    GrantEntry,
    current_entries,
    current_role_ids,
    location_path,
    require_grant_change,
    resolve_access,
)
from cya.inventory.models import (
    INVENTORY_BUILTIN_ROLES,
    INVENTORY_GRANT_EFFECTS,
    INVENTORY_GRANT_PERMISSIONS,
    INVENTORY_ROOT_PERMISSIONS,
    InventoryGrant,
)
from cya.routing.modules import CORE, INVENTORY, module_is_subscribed


def _role_id(built_in_role, custom_role_id):
    if (built_in_role is None) == (custom_role_id is None):
        raise CommandRefused("INVALID_GRANT_ROLE")
    if built_in_role is not None:
        if built_in_role not in INVENTORY_BUILTIN_ROLES:
            raise CommandRefused("INVALID_GRANT_ROLE")
        return built_in_role
    canonical_id(custom_role_id)
    return str(custom_role_id)


def _latest(role_id, permission, location_id, organization_id):
    query = InventoryGrant.objects.filter(
        organization_id=organization_id,
        permission=permission,
        location_id=location_id,
    )
    query = (
        query.filter(built_in_role=role_id)
        if role_id in INVENTORY_BUILTIN_ROLES
        else query.filter(custom_role_id=role_id)
    )
    return query.order_by("-revision").first()


def _entries_after_change(entries, *, role_id, permission, location_id, effect, entry_id):
    retained = tuple(
        entry
        for entry in entries
        if (entry.role_id, entry.permission, entry.location_id)
        != (role_id, permission, location_id)
    )
    return retained + (
        (GrantEntry(role_id, permission, location_id, effect, entry_id),)
        if effect != "NONE"
        else ()
    )


def _current_root_access_entries(organization_id):
    rows = (
        InventoryGrant.objects.filter(
            organization_id=organization_id,
            permission="manage_access",
            location_id__isnull=True,
        )
        .annotate(
            _revision_rank=Window(
                expression=RowNumber(),
                partition_by=[F("built_in_role"), F("custom_role_id")],
                order_by=F("revision").desc(),
            )
        )
        .filter(_revision_rank=1)
        .values("id", "built_in_role", "custom_role_id", "effect")
    )
    return tuple(
        GrantEntry(
            row["built_in_role"] or str(row["custom_role_id"]),
            "manage_access",
            None,
            row["effect"],
            str(row["id"]),
        )
        for row in rows
        if row["effect"] != "NONE"
    )


def any_active_root_access_manager(
    *,
    organization_id,
    excluded_user_ids=(),
    role_overrides=None,
    removed_role_ids=(),
    root_grant_change=None,
):
    """Resolve whether any active user retains agency-root manage access after a change."""
    excluded = {str(user_id) for user_id in excluded_user_ids}
    overrides = {
        str(user_id): frozenset(roles) for user_id, roles in (role_overrides or {}).items()
    }
    removed = frozenset(removed_role_ids)
    entries = _current_root_access_entries(organization_id)
    if root_grant_change is not None:
        role_id, effect, entry_id = root_grant_change
        entries = _entries_after_change(
            entries,
            role_id=role_id,
            permission="manage_access",
            location_id=None,
            effect=effect,
            entry_id=entry_id,
        )
    if not any(entry.effect == "ALLOW" for entry in entries):
        return False
    active = User.objects.filter(organization_id=organization_id, active=True).select_related(
        "organization"
    )
    for user in active:
        user_id = str(user.pk)
        if user_id in excluded:
            continue
        roles = overrides.get(user_id)
        if roles is None:
            roles = current_role_ids(user)
        roles = roles.difference(removed)
        if resolve_access(
            role_ids=roles,
            permission="manage_access",
            location_path=(None,),
            entries=entries,
        ).allowed:
            return True
    return False


def removes_last_active_root_access_manager(organization_id, **change):
    """Return true only when a change takes an agency from a manager to none."""
    return any_active_root_access_manager(
        organization_id=organization_id
    ) and not any_active_root_access_manager(organization_id=organization_id, **change)


def set_inventory_grant(
    *,
    built_in_role=None,
    custom_role_id=None,
    permission,
    location_id=None,
    effect,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """Set an ALLOW, DENY, or NONE revision under current manage-access authority."""
    for value in (organization_id, actor_id):
        canonical_id(value)
    if location_id is not None:
        canonical_id(location_id)
    role_id = _role_id(built_in_role, custom_role_id)
    if permission not in INVENTORY_GRANT_PERMISSIONS or effect not in INVENTORY_GRANT_EFFECTS:
        raise CommandRefused("INVALID_GRANT")
    if permission in INVENTORY_ROOT_PERMISSIONS and location_id is not None:
        raise CommandRefused("ROOT_PERMISSION_REQUIRED")
    request = {
        "built_in_role": built_in_role,
        "custom_role_id": custom_role_id,
        "permission": permission,
        "location_id": location_id,
        "effect": effect,
    }
    backend = DatabaseRoleBackend()

    def authorize(_organization):
        with locked_identities(organization_id, [actor_id], lock_organization=True) as (org, users):
            user = users[actor_id]
            builtins = frozenset(
                Role.CREW if role == Role.EMT else role for role in load_state(backend, user).grants
            )
            actor = Actor(user=user, roles=tuple(sorted(role.value for role in builtins)))
            if not org.active or not user.active:
                raise CommandDenied(actor)
            return actor

    def prepare(actor):
        if location_id is not None and not module_is_subscribed(INVENTORY):
            raise CommandRefused("INVENTORY_NOT_SUBSCRIBED")
        roles = current_role_ids(actor.user)
        entries = current_entries(organization_id=organization_id, role_ids=roles | {role_id})
        try:
            path = location_path(location_id, organization_id=organization_id)
        except ValueError as error:
            if not resolve_access(
                role_ids=roles,
                permission="manage_access",
                location_path=(None,),
                entries=entries,
            ).allowed:
                raise CommandDenied(actor) from None
            raise CommandRefused("LOCATION_NOT_FOUND") from error
        try:
            require_grant_change(
                actor_role_ids=roles,
                target_role_id=role_id,
                permission=permission,
                location_path=path,
                effect=effect,
                entries=entries,
            )
        except PermissionError:
            raise CommandDenied(actor) from None
        # Resolve the target role only after checking the actor's scope, so an unauthorized
        # caller cannot use error differences to enumerate custom role identities.
        if custom_role_id is not None:
            from cya.authorization.models import CustomRole

            role = (
                CustomRole.objects.select_for_update()
                .filter(organization_id=organization_id, pk=custom_role_id, active=True)
                .first()
            )
            if role is None:
                raise CommandRefused("CUSTOM_ROLE_NOT_FOUND")
        current = _latest(role_id, permission, location_id, organization_id)
        current_effect = current.effect if current and current.effect != "NONE" else "NONE"
        if current_effect == effect:
            raise CommandRefused("NO_CHANGE")
        revision = current.revision + 1 if current else 1
        row_id = new_id()
        if (
            permission == "manage_access"
            and location_id is None
            and removes_last_active_root_access_manager(
                organization_id=organization_id,
                root_grant_change=(role_id, effect, row_id),
            )
        ):
            raise CommandRefused("LAST_ROOT_ACCESS_MANAGER")
        before = {
            "role_id": role_id,
            "permission": permission,
            "location_id": str(location_id) if location_id else None,
            "effect": current_effect,
            "revision": current.revision if current else 0,
        }
        after = {**before, "effect": effect, "revision": revision}

        def apply(receipt, current_actor):
            custom_snapshot = sorted(current_custom_role_ids(current_actor.user))
            InventoryGrant.objects.create(
                id=row_id,
                organization_id=organization_id,
                built_in_role=built_in_role,
                custom_role_id=custom_role_id,
                location_id=location_id,
                permission=permission,
                effect=effect,
                revision=revision,
                prior_grant_id=current.pk if current else None,
                command=receipt,
                actor_user=current_actor.user,
                actor_roles_at_time=list(current_actor.roles),
                actor_custom_roles_at_time=custom_snapshot,
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"code": "INVENTORY_GRANT_SET", "grant_id": row_id, **after},
            apply=apply,
            new_snapshot={"schema_version": 1, "values": after},
            prior_snapshot={"schema_version": 1, "values": before},
        )

    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="INVENTORY_GRANT_SET",
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorize,
        prepare=prepare,
    )
