"""Audited custom Inventory role identity and membership commands (SPEC 3.1a, issue #579)."""

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.commands import _authorizer, _refuse_losing_maintenance
from cya.authorization.models import CustomRole, CustomRoleAssignment, CustomRoleEvent
from cya.authorization.persistence import DatabaseRoleBackend, current_custom_role_ids, digest
from cya.core.audit_commands import CommandRefused, Plan, run_command
from cya.routing import registries

MAX_NAME = 100


def _valid_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_NAME:
        raise CommandRefused("INVALID_ROLE_NAME")
    return value.strip()


def _role_snapshot(role):
    return {
        "custom_role_id": str(role.pk),
        "name": role.name,
        "active": role.active,
        "revision": role.revision,
    }


def _sequence(model, **filters):
    latest = (
        model.objects.filter(**filters)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    return (latest or 0) + 1


def _has_name(organization_id, name, *, except_id=None):
    rows = CustomRole.objects.filter(organization_id=organization_id, name=name)
    if except_id is not None:
        rows = rows.exclude(pk=except_id)
    return rows.exists()


def create_custom_role(
    *, name, organization_id, actor_id, operation_id, correlation_id, request_attempt_id
):
    canonical_id(organization_id)
    canonical_id(actor_id)
    request = {"name": name}
    backend, locked = DatabaseRoleBackend(), {}

    def authorize(org):
        return _authorizer(organization_id, actor_id, actor_id, backend, locked)(org)

    def prepare(actor):
        valid_name = _valid_name(name)
        if _has_name(organization_id, valid_name):
            raise CommandRefused("ROLE_NAME_EXISTS")
        role_id = new_id()

        def apply(receipt, current):
            actor_custom_roles = sorted(current_custom_role_ids(current.user))
            role = CustomRole.objects.create(
                id=role_id, organization_id=organization_id, name=valid_name, active=True
            )
            CustomRoleEvent.objects.create(
                organization_id=organization_id,
                custom_role=role,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=actor_custom_roles,
                sequence=role.revision,
                event_type="CREATED",
                name=valid_name,
                active=True,
                recorded_at=receipt.recorded_at,
            )

        snapshot = {
            "custom_role_id": role_id,
            "name": valid_name,
            "active": True,
            "revision": 1,
        }
        return Plan(
            response_body={"code": "CUSTOM_ROLE_CREATED", **snapshot},
            apply=apply,
            new_snapshot={"schema_version": 1, "values": snapshot},
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="CUSTOM_ROLE_CREATE",
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorize,
        prepare=prepare,
    )


def _edit_role(
    *,
    action,
    role_id,
    name=None,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    canonical_id(organization_id)
    canonical_id(actor_id)
    canonical_id(role_id)
    if action not in {"RENAME", "RETIRE"}:
        raise ValueError("unsupported custom role operation")
    request = {"role_id": role_id, "name": name} if action == "RENAME" else {"role_id": role_id}
    backend, locked = DatabaseRoleBackend(), {}

    def authorize(org):
        return _authorizer(organization_id, actor_id, actor_id, backend, locked)(org)

    def prepare(actor):
        role = (
            CustomRole.objects.select_for_update()
            .filter(organization_id=organization_id, pk=role_id)
            .first()
        )
        if role is None:
            raise CommandRefused("CUSTOM_ROLE_NOT_FOUND")
        before = _role_snapshot(role)
        if not role.active:
            raise CommandRefused("CUSTOM_ROLE_RETIRED")
        if action == "RENAME":
            valid_name = _valid_name(name)
            if valid_name == role.name:
                raise CommandRefused("NO_CHANGE")
            if _has_name(organization_id, valid_name, except_id=role.pk):
                raise CommandRefused("ROLE_NAME_EXISTS")
            after = {**before, "name": valid_name, "revision": before["revision"] + 1}
            command_type = "CUSTOM_ROLE_RENAME"
            event_type = "RENAMED"
        else:
            removes_last_active_root_access_manager = registries.registered_hooks("ROLE_GUARDS")[
                "removes_last_active_root_access_manager"
            ]

            if removes_last_active_root_access_manager(
                organization_id=organization_id,
                removed_role_ids={str(role.pk)},
            ):
                raise CommandRefused("LAST_ROOT_ACCESS_MANAGER")
            # SPEC 19.0.0 MAZ-3: someone keeps every group of each maintenance module.
            _refuse_losing_maintenance(organization_id, removed_role_ids={str(role.pk)})
            after = {**before, "active": False, "revision": before["revision"] + 1}
            command_type = "CUSTOM_ROLE_RETIRE"
            event_type = "RETIRED"

        def apply(receipt, current):
            actor_custom_roles = sorted(current_custom_role_ids(current.user))
            CustomRoleEvent.objects.create(
                organization_id=organization_id,
                custom_role=role,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=actor_custom_roles,
                sequence=after["revision"],
                event_type=event_type,
                name=after["name"],
                active=after["active"],
                recorded_at=receipt.recorded_at,
            )
            updates = {"name": after["name"]} if action == "RENAME" else {"active": False}
            updates["revision"] = after["revision"]
            CustomRole.objects.filter(pk=role.pk, organization_id=organization_id).update(**updates)

        return Plan(
            response_body={"code": command_type, **after},
            apply=apply,
            target_type=None,
            prior_snapshot={"schema_version": 1, "values": before},
            new_snapshot={"schema_version": 1, "values": after},
        )

    command_type = "CUSTOM_ROLE_RENAME" if action == "RENAME" else "CUSTOM_ROLE_RETIRE"
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorize,
        prepare=prepare,
    )


def rename_custom_role(*, role_id, name, **context):
    return _edit_role(action="RENAME", role_id=role_id, name=name, **context)


def retire_custom_role(*, role_id, **context):
    return _edit_role(action="RETIRE", role_id=role_id, **context)


def assign_custom_role(
    *,
    custom_role_id,
    user_id,
    assigned,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    for value in (organization_id, actor_id, custom_role_id, user_id):
        canonical_id(value)
    if not isinstance(assigned, bool):
        raise CommandRefused("MALFORMED_REQUEST")
    backend, locked = DatabaseRoleBackend(), {}

    def authorize(org):
        return _authorizer(organization_id, actor_id, user_id, backend, locked)(org)

    def prepare(actor):
        role = (
            CustomRole.objects.select_for_update()
            .filter(organization_id=organization_id, pk=custom_role_id)
            .first()
        )
        target = locked[user_id]
        if role is None:
            raise CommandRefused("CUSTOM_ROLE_NOT_FOUND")
        if not role.active:
            raise CommandRefused("CUSTOM_ROLE_RETIRED")
        if not target.active:
            raise CommandRefused("TARGET_INACTIVE")
        latest = (
            CustomRoleAssignment.objects.filter(
                organization_id=organization_id, custom_role_id=role.pk, user_id=target.pk
            )
            .order_by("-sequence")
            .first()
        )
        current = latest is not None and latest.action == "GRANT"
        if current == assigned:
            raise CommandRefused("NO_CHANGE")
        if not assigned:
            role_guards = registries.registered_hooks("ROLE_GUARDS")
            current_role_ids = role_guards["current_role_ids"]
            removes_last_active_root_access_manager = role_guards[
                "removes_last_active_root_access_manager"
            ]

            roles_after = set(current_role_ids(target))
            roles_after.discard(str(role.pk))
            if removes_last_active_root_access_manager(
                organization_id=organization_id,
                role_overrides={str(target.pk): roles_after},
            ):
                raise CommandRefused("LAST_ROOT_ACCESS_MANAGER")
            _refuse_losing_maintenance(
                organization_id, role_overrides={str(target.pk): roles_after}
            )
        action = "GRANT" if assigned else "REVOKE"
        command_type = "CUSTOM_ROLE_ASSIGN" if assigned else "CUSTOM_ROLE_REVOKE"
        prior = None if assigned else latest
        before = {"user_id": str(target.pk), "custom_role_id": str(role.pk), "assigned": current}
        after = {**before, "assigned": assigned}

        def apply(receipt, current_actor):
            actor_custom_roles = sorted(current_custom_role_ids(current_actor.user))
            CustomRoleAssignment.objects.create(
                organization_id=organization_id,
                custom_role=role,
                user=target,
                command=receipt,
                actor_user=current_actor.user,
                actor_roles_at_time=list(current_actor.roles),
                actor_custom_roles_at_time=actor_custom_roles,
                sequence=_sequence(CustomRoleAssignment, custom_role_id=role.pk, user_id=target.pk),
                action=action,
                prior_grant=prior,
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"code": command_type, **after},
            apply=apply,
            target_type="USER",
            target_id=str(target.pk),
            prior_snapshot={"schema_version": 1, "values": before},
            new_snapshot={"schema_version": 1, "values": after},
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type="CUSTOM_ROLE_ASSIGN" if assigned else "CUSTOM_ROLE_REVOKE",
        request_digest=digest(
            {"custom_role_id": custom_role_id, "user_id": user_id, "assigned": assigned}
        ),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorize,
        prepare=prepare,
    )
