"""Audited storage-location commands (SPEC 10.4, issue #578).

Location changes require current scoped ``manage_storage`` access (IAZ-1 to IAZ-4, issue #579).
IAZ-7 seeds the Administrator role with root grants when Inventory is first subscribed.
"""

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id, load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, current_custom_role_ids, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, location_path, resolve_access
from cya.inventory.models import StockBalance, StorageLocation, StorageLocationEvent

MAX_NAME = 200
EVENT_TYPES = {
    "CREATE": "CREATED",
    "RENAME": "RENAMED",
    "MOVE": "MOVED",
    "RETIRE": "RETIRED",
    "RESTORE": "RESTORED",
}


def authorizer(organization_id, actor_id):
    canonical_id(actor_id)
    backend = DatabaseRoleBackend()

    def authorize(_organization):
        with locked_identities(organization_id, [actor_id], lock_organization=True) as (org, users):
            user = users[actor_id]
            roles = frozenset(
                Role.CREW if role == Role.EMT else role for role in load_state(backend, user).grants
            )
            actor = Actor(user=user, roles=tuple(sorted(role.value for role in roles)))
            if not org.active or not user.active:
                raise CommandDenied(actor)
            return actor

    return authorize


def _run(context, action, request, build):
    canonical_id(context["actor_id"])
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=f"STORAGE_LOCATION_{action}",
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(context["organization_id"], context["actor_id"]),
        prepare=build,
    )


def _require_storage(actor, context, *location_ids):
    """Require manage_storage at every affected location/root under the org lock."""
    organization_id = context["organization_id"]
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=organization_id, role_ids=roles)
    for location_id in location_ids:
        try:
            path = location_path(location_id, organization_id=organization_id)
        except ValueError as error:
            if not resolve_access(
                role_ids=roles,
                permission="manage_storage",
                location_path=(None,),
                entries=entries,
            ).allowed:
                raise CommandDenied(actor) from None
            raise CommandRefused("LOCATION_NOT_FOUND") from error
        if not resolve_access(
            role_ids=roles,
            permission="manage_storage",
            location_path=path,
            entries=entries,
        ).allowed:
            raise CommandDenied(actor)


def _require_parent_storage(actor, context, location_id):
    """Authorize the parent scope before revealing whether a location ID exists."""
    try:
        parent_id = _parent_location_id(context["organization_id"], location_id)
    except CommandRefused:
        _require_storage(actor, context, None)
        raise
    _require_storage(actor, context, parent_id)
    return parent_id


def _validate_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
        raise CommandRefused("INVALID_LOCATION_NAME")
    return name.strip()


def _locked_location(org_id, location_id):
    row = (
        StorageLocation.objects.select_for_update()
        .filter(organization_id=org_id, pk=location_id)
        .first()
    )
    if row is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    # MOV-8, LOT-4 (#592): a two-stage transfer's in-transit location belongs to its transfer.
    # Nobody renames, moves, retires or restores it, or places a location inside it.
    if row.kind == "IN_TRANSIT":
        raise CommandRefused("LOCATION_IN_TRANSIT")
    return row


def _parent_location_id(org_id, location_id):
    """Return the scope controlling a location mutation: its parent, or the agency root."""
    row = (
        StorageLocation.objects.filter(organization_id=org_id, pk=location_id)
        .values("parent_id")
        .first()
    )
    if row is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    return row["parent_id"]


def _write_event(receipt, actor, row, action):
    previous = StorageLocationEvent.objects.filter(location=row).order_by("-sequence").first()
    StorageLocationEvent.objects.create(
        organization_id=row.organization_id,
        location=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=EVENT_TYPES[action],
        name=row.name,
        parent_id_at_time=row.parent_id,
        kind=row.kind,
        state=row.state,
        recorded_at=receipt.recorded_at,
    )


def create_location(*, name, parent_id=None, kind="ORDINARY", **context):
    if parent_id is not None:
        canonical_id(parent_id)
    org_id = context["organization_id"]
    request = {"name": name, "parent_id": parent_id, "kind": kind}
    location_id = new_id()

    def build(actor):
        valid_name = _validate_name(name)
        if not isinstance(kind, str) or kind not in {"ORDINARY", "QUARANTINE"}:
            raise CommandRefused("INVALID_LOCATION_KIND")
        _require_storage(actor, context, parent_id)

        def apply(receipt, current):
            # Serialize sibling uniqueness including roots (NULL-parent unique indexes are not
            # portable on MariaDB) and all concurrent hierarchy edits within this agency.
            Organization.objects.select_for_update().get(pk=org_id)
            parent = _locked_location(org_id, parent_id) if parent_id else None
            if parent and parent.state != "ACTIVE":
                raise CommandRefused("PARENT_RETIRED")
            if StorageLocation.objects.filter(
                organization_id=org_id,
                parent_id=parent_id,
                name=valid_name,
            ).exists():
                raise CommandRefused("SIBLING_NAME_EXISTS")
            # STO-2, CNT-1: no location joins an open count session's scope (#598).
            if parent is not None:
                from cya.inventory.counts import location_has_open_count

                if location_has_open_count(org_id, parent.pk):
                    raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
            row = StorageLocation.objects.create(
                id=location_id,
                organization_id=org_id,
                parent=parent,
                name=valid_name,
                kind=kind,
            )
            _write_event(receipt, current, row, "CREATE")

        return Plan(
            response_body={"location_id": location_id},
            apply=apply,
            target_type="STORAGE_LOCATION",
            target_id=location_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"location_created": True, "kind": kind},
            },
        )

    return _run(context, "CREATE", request, build)


def rename_location(*, location_id, name, **context):
    canonical_id(location_id)
    org_id = context["organization_id"]

    def build(actor):
        valid_name = _validate_name(name)
        _require_parent_storage(actor, context, location_id)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked_location(org_id, location_id)
            if row.state != "ACTIVE":
                raise CommandRefused("LOCATION_RETIRED")
            if (
                StorageLocation.objects.filter(
                    organization_id=org_id,
                    parent_id=row.parent_id,
                    name=valid_name,
                )
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("SIBLING_NAME_EXISTS")
            row.name = valid_name
            row.save(update_fields=["name"])
            _write_event(receipt, current, row, "RENAME")

        return Plan(
            response_body={"location_id": location_id},
            apply=apply,
            target_type="STORAGE_LOCATION",
            target_id=location_id,
            new_snapshot={"schema_version": 1, "values": {"renamed": True}},
        )

    return _run(context, "RENAME", {"location_id": location_id, "name": name}, build)


def move_location(*, location_id, parent_id=None, **context):
    canonical_id(location_id)
    if parent_id is not None:
        canonical_id(parent_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_parent_storage(actor, context, location_id)
        _require_storage(actor, context, parent_id)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked_location(org_id, location_id)
            if row.state != "ACTIVE":
                raise CommandRefused("LOCATION_RETIRED")
            parent = _locked_location(org_id, parent_id) if parent_id else None
            if parent and parent.state != "ACTIVE":
                raise CommandRefused("PARENT_RETIRED")
            cursor = parent
            seen = set()
            while cursor is not None:
                if cursor.state != "ACTIVE":
                    raise CommandRefused("PARENT_RETIRED")
                if cursor.pk == row.pk:
                    raise CommandRefused("LOCATION_CYCLE")
                if cursor.pk in seen:
                    raise CommandRefused("LOCATION_HIERARCHY_INVALID")
                seen.add(cursor.pk)
                cursor = (
                    StorageLocation.objects.filter(
                        organization_id=org_id, pk=cursor.parent_id
                    ).first()
                    if cursor.parent_id
                    else None
                )
            if (
                StorageLocation.objects.filter(
                    organization_id=org_id,
                    parent_id=parent_id,
                    name=row.name,
                )
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("SIBLING_NAME_EXISTS")
            # STO-2, CNT-1: an open count session's scope is fixed, so no move may bring a
            # location into or out of its subtree (#598). ``seen`` holds the new ancestors.
            from cya.inventory.counts import move_changes_open_scope

            old_ancestors, cursor_id, depth = set(), row.parent_id, 0
            while cursor_id is not None and depth < 1000:
                old_ancestors.add(cursor_id)
                cursor_id = (
                    StorageLocation.objects.filter(organization_id=org_id, pk=cursor_id)
                    .values_list("parent_id", flat=True)
                    .first()
                )
                depth += 1
            if move_changes_open_scope(org_id, old_ancestors, seen):
                raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
            row.parent = parent
            row.save(update_fields=["parent"])
            _write_event(receipt, current, row, "MOVE")

        return Plan(
            response_body={"location_id": location_id},
            apply=apply,
            target_type="STORAGE_LOCATION",
            target_id=location_id,
            new_snapshot={"schema_version": 1, "values": {"parent_changed": True}},
        )

    return _run(context, "MOVE", {"location_id": location_id, "parent_id": parent_id}, build)


def retire_location(*, location_id, **context):
    canonical_id(location_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_parent_storage(actor, context, location_id)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked_location(org_id, location_id)
            if row.state != "ACTIVE":
                raise CommandRefused("LOCATION_RETIRED")
            if StorageLocation.objects.filter(
                organization_id=org_id, parent_id=row.pk, state="ACTIVE"
            ).exists():
                raise CommandRefused("LOCATION_HAS_ACTIVE_CHILDREN")
            # STO-2: a location holding stock is not retired until it is empty (ledger, #584),
            # nor while it holds property (#611) or open count work (#598).
            if StockBalance.objects.filter(
                organization_id=org_id, location_id=row.pk, quantity__gt=0
            ).exists():
                raise CommandRefused("LOCATION_HAS_STOCK")
            # STO-2: nor while it is the home location of property, or holds an asset (#611).
            from cya.inventory.property import location_has_property

            if location_has_property(org_id, row.pk):
                raise CommandRefused("LOCATION_HAS_PROPERTY")
            # STO-2: nor while it lies within an open count session's scope, or that session's
            # worklist lists stock there (#598).
            from cya.inventory.counts import location_has_open_count

            if location_has_open_count(org_id, row.pk):
                raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
            row.state = "RETIRED"
            row.save(update_fields=["state"])
            _write_event(receipt, current, row, "RETIRE")

        return Plan(
            response_body={"location_id": location_id},
            apply=apply,
            target_type="STORAGE_LOCATION",
            target_id=location_id,
            new_snapshot={"schema_version": 1, "values": {"state": "RETIRED"}},
        )

    return _run(context, "RETIRE", {"location_id": location_id}, build)


def restore_location(*, location_id, **context):
    canonical_id(location_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_parent_storage(actor, context, location_id)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked_location(org_id, location_id)
            if row.state != "RETIRED":
                raise CommandRefused("LOCATION_NOT_RETIRED")
            if row.parent_id:
                parent = _locked_location(org_id, row.parent_id)
                if parent.state != "ACTIVE":
                    raise CommandRefused("PARENT_RETIRED")
            if (
                StorageLocation.objects.filter(
                    organization_id=org_id,
                    parent_id=row.parent_id,
                    name=row.name,
                )
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("SIBLING_NAME_EXISTS")
            # STO-2, CNT-1: nor restored into an open count session's scope (#598).
            from cya.inventory.counts import location_has_open_count

            if location_has_open_count(org_id, row.pk):
                raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
            row.state = "ACTIVE"
            row.save(update_fields=["state"])
            _write_event(receipt, current, row, "RESTORE")

        return Plan(
            response_body={"location_id": location_id},
            apply=apply,
            target_type="STORAGE_LOCATION",
            target_id=location_id,
            new_snapshot={"schema_version": 1, "values": {"state": "ACTIVE"}},
        )

    return _run(context, "RESTORE", {"location_id": location_id}, build)
