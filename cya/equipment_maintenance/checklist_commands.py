"""Audited setup commands for an asset's flat checklist (SPEC §11.12 EQC-2 to EQC-6)."""

from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id, load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.equipment_maintenance.changes import Change, effect_of, refuse_other_effect
from cya.equipment_maintenance.models import (
    MAX_CHECKLIST_ITEMS,
    MAX_ITEM_INSTRUCTIONS,
    MAX_ITEM_NAME,
    MAX_UNIT_LENGTH,
    EquipmentChecklist,
    EquipmentChecklistDraft,
    EquipmentChecklistEnd,
    EquipmentChecklistItem,
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
    EquipmentCheckSchedule,
)
from cya.equipment_maintenance.schedule_values import schedule_columns, schedule_from_json
from cya.maintenance import assets
from cya.maintenance.check_policy import check_access
from cya.vehicle_checks.facade import asset_schedule_changed

_COMMON = {"name", "instructions", "kind"}
_KIND_FIELDS = {
    "condition": set(),
    "count": {"expected_count", "unit"},
    "measurement": {"unit", "minimum", "maximum"},
    "expiration_date": set(),
}
# What an item's kind adds to it, as a draft, a template and a version call it.
KIND_COLUMNS = (
    "expected_count",
    "count_unit",
    "measurement_unit",
    "measurement_min",
    "measurement_max",
)
_ALLOWED = _COMMON | {"item_id", "draft_item_id"} | set().union(*_KIND_FIELDS.values())


def _execute(
    *,
    user,
    operation_id,
    correlation_id,
    request_attempt_id,
    command_type,
    intent,
    build,
    changes_what_is_owed=False,
):
    organization_id, actor_id = str(user.organization_id), str(user.pk)
    canonical_id(organization_id)
    canonical_id(actor_id)
    backend = DatabaseRoleBackend()

    def authorize(organization):
        with locked_identities(organization_id, [actor_id], lock_organization=True) as (
            _organization,
            users,
        ):
            current_user = users[actor_id]
            state = load_state(backend, current_user)
            roles = frozenset(Role.CREW if role == Role.EMT else role for role in state.grants)
            actor = Actor(user=current_user, roles=tuple(sorted(role.value for role in roles)))
            if not check_access(current_user).may("set_up_equipment_checks"):
                raise CommandDenied(actor)
            return actor

    result = run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=command_type,
        request_digest=digest(intent),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorize,
        prepare=build,
    )
    if changes_what_is_owed:
        asset_schedule_changed(organization_id, canonical_id(intent["asset_id"]))
    return result


def _lock_asset(organization_id, asset_id, *, allow_closed=False, lock=True):
    """The asset; without ``lock`` only its checks, for a preview."""
    rows = assets.asset_subjects(organization_id, [asset_id], lock=lock)
    if not rows:
        raise CommandRefused("ASSET_NOT_FOUND")
    asset = rows[0]
    if not asset.active and not allow_closed:
        raise CommandRefused("ASSET_RETIRED")
    return asset


def _first(model, lock, **named):
    rows = model.objects.filter(**named)
    return (rows.select_for_update() if lock else rows).first()


def _latest(organization_id, checklist_id):
    return (
        EquipmentChecklistVersion.objects.filter(
            organization_id=organization_id,
            checklist_id=checklist_id,
            id__in=EquipmentChecklistVersionPublication.objects.filter(
                organization_id=organization_id, checklist_id=checklist_id
            ).values("version_id"),
        )
        .order_by("-revision")
        .first()
    )


def _text(value, field, maximum, *, required):
    if not isinstance(value, str):
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"{field} must be text")
    value = value.strip()
    if (required and not value) or len(value) > maximum:
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"Enter a valid {field}")
    return value


def _decimal(value, field):
    if value in (None, ""):
        return None
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"{field} must be a number")
    if len(str(value)) > 24:
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"{field} is too large")
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"{field} must be a number") from None
    if not number.is_finite() or abs(number) >= Decimal("1000000000"):
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"{field} is outside the allowed range")
    if number.as_tuple().exponent < -3:
        raise CommandRefused("INVALID_CHECKLIST_ITEM", f"{field} may have at most 3 decimals")
    return number


def _normalize_items(items, *, source_ids, removed_ids, removed_draft_ids):
    if not isinstance(items, list) or len(items) > MAX_CHECKLIST_ITEMS:
        raise CommandRefused("INVALID_CHECKLIST_ITEMS")
    used = (set(), set())
    normalized = []
    for number, raw in enumerate(items, 1):
        try:
            normalized.append(
                _normalize_item(raw, used, source_ids, removed_ids, removed_draft_ids)
            )
        except CommandRefused as refused:
            raise item_refusal(raw, number, refused) from None
    return normalized


def item_refusal(raw, number, problem):
    """A refusal of one item that names it, or its position when it has no name."""
    name = raw.get("name") if isinstance(raw, dict) else None
    name = name.strip()[:MAX_ITEM_NAME] if isinstance(name, str) else ""
    return CommandRefused("INVALID_CHECKLIST_ITEM", f"{name or f'Item {number}'}: {problem}")


def _normalize_item(raw, used, source_ids, removed_ids, removed_draft_ids):
    used_ids, used_draft_ids = used
    if not isinstance(raw, dict) or set(raw) - _ALLOWED:
        raise CommandRefused("INVALID_CHECKLIST_ITEM", "An item has fields the form does not allow")
    item_id, draft_item_id = raw.get("item_id"), raw.get("draft_item_id")
    if bool(item_id) == bool(draft_item_id):
        raise CommandRefused("INVALID_CHECKLIST_ITEM", "An item needs one valid identity")
    identity = item_id or draft_item_id
    try:
        identity = canonical_id(identity)
    except (TypeError, ValueError):
        raise CommandRefused("INVALID_CHECKLIST_ITEM", "The item identity is not valid") from None
    if item_id:
        if identity not in source_ids or identity in removed_ids or identity in used_ids:
            raise CommandRefused(
                "INVALID_CHECKLIST_ITEM", "That item is not in this draft's source version"
            )
        used_ids.add(identity)
    else:
        if identity in removed_draft_ids or identity in used_draft_ids:
            raise CommandRefused("INVALID_CHECKLIST_ITEM", "That draft item was already removed")
        used_draft_ids.add(identity)

    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _KIND_FIELDS:
        raise CommandRefused("INVALID_CHECKLIST_ITEM", "Choose a valid item kind")
    identity_key = "item_id" if item_id else "draft_item_id"
    allowed = _COMMON | {identity_key} | _KIND_FIELDS[kind]
    required = {"name", "kind", identity_key}
    if kind == "count":
        required |= {"expected_count", "unit"}
    elif kind == "measurement":
        required.add("unit")
    if set(raw) - allowed or not required <= set(raw):
        raise CommandRefused(
            "INVALID_CHECKLIST_ITEM", "An item has fields that do not match its kind"
        )
    item = {
        "name": _text(raw.get("name"), "item name", MAX_ITEM_NAME, required=True),
        "instructions": _text(
            raw.get("instructions", ""), "instructions", MAX_ITEM_INSTRUCTIONS, required=False
        ),
        "kind": kind,
    }
    if item_id:
        item["item_id"] = identity
    else:
        item["draft_item_id"] = identity
    if kind == "count":
        count = raw.get("expected_count")
        if type(count) is not int or not 0 <= count <= 2_147_483_647:
            raise CommandRefused("INVALID_CHECKLIST_ITEM", "Enter an exact expected count")
        item["expected_count"] = count
        item["count_unit"] = _text(raw.get("unit"), "unit", MAX_UNIT_LENGTH, required=True)
    elif kind == "measurement":
        item["measurement_unit"] = _text(raw.get("unit"), "unit", MAX_UNIT_LENGTH, required=True)
        low = _decimal(raw.get("minimum"), "lowest value")
        high = _decimal(raw.get("maximum"), "highest value")
        if low is not None and high is not None and low > high:
            raise CommandRefused("INVALID_CHECKLIST_ITEM", "The lowest value exceeds the highest")
        item["measurement_min"] = str(low) if low is not None else None
        item["measurement_max"] = str(high) if high is not None else None
    return item


def save_checklist_draft(
    *,
    asset_id,
    checklist_id=None,
    source_version_id=None,
    expected_revision=0,
    expected_draft_id=None,
    items,
    leave_out_schedule=False,
    **context,
):
    """Save the complete ordered item set, refusing stale and cross-checklist identities.

    A draft keeps the schedule that a copy brought until it is left out.
    """
    org = str(context["organization_id"])
    intent = {
        "asset_id": asset_id,
        "checklist_id": checklist_id,
        "source_version_id": source_version_id,
        "expected_revision": expected_revision,
        "expected_draft_id": expected_draft_id,
        "items": items,
        "leave_out_schedule": leave_out_schedule,
    }

    def build(actor):
        nonlocal asset_id, checklist_id, source_version_id, expected_draft_id
        try:
            asset_id = canonical_id(asset_id)
            checklist_id = canonical_id(checklist_id) if checklist_id else None
            source_version_id = canonical_id(source_version_id) if source_version_id else None
            expected_draft_id = canonical_id(expected_draft_id) if expected_draft_id else None
        except (TypeError, ValueError):
            raise CommandRefused("INVALID_CHECKLIST_REFERENCE") from None
        if type(expected_revision) is not int or expected_revision < 0:
            raise CommandRefused("INVALID_CHECKLIST_REVISION")
        if not isinstance(items, list) or type(leave_out_schedule) is not bool:
            raise CommandRefused("INVALID_CHECKLIST_ITEMS")
        _lock_asset(org, asset_id)
        opened = (
            EquipmentChecklistOpen.objects.select_for_update()
            .filter(organization_id=org, asset_id=asset_id)
            .first()
        )
        if checklist_id is None:
            if opened is not None:
                raise CommandRefused("CHECKLIST_EXISTS")
            current_checklist = None
            latest = None
        else:
            if opened is None or str(opened.checklist_id) != checklist_id:
                raise CommandRefused("CHECKLIST_ENDED_OR_CHANGED")
            current_checklist = checklist_id
            latest = _latest(org, current_checklist)
            if latest is None:
                raise CommandRefused("CHECKLIST_HAS_NO_VERSION")
        expected_source = str(latest.id) if latest else None
        if source_version_id != expected_source:
            raise CommandRefused("STALE_CHECKLIST_VERSION")

        draft = (
            EquipmentChecklistDraft.objects.select_for_update()
            .filter(organization_id=org, asset_id=asset_id)
            .first()
        )
        if draft is not None:
            if (
                (str(draft.checklist_id) if draft.checklist_id else None) != current_checklist
                or draft.revision != expected_revision
                or str(draft.id) != expected_draft_id
                or (str(draft.source_version_id) if draft.source_version_id else None)
                != expected_source
            ):
                raise CommandRefused("STALE_CHECKLIST_DRAFT")
        elif expected_revision != 0 or expected_draft_id is not None:
            raise CommandRefused("STALE_CHECKLIST_DRAFT")

        source_ids = set()
        source_kinds = {}
        if latest is not None:
            source_rows = EquipmentChecklistVersionItem.objects.filter(
                organization_id=org, version_id=latest.id
            ).values_list("item_id", "kind")
            source_kinds = {str(item_id): kind for item_id, kind in source_rows}
            source_ids = set(source_kinds)
        removed_ids = set(draft.removed_item_ids if draft else ())
        removed_draft_ids = set(draft.removed_draft_item_ids if draft else ())
        old_items_by_draft_id = {
            item["draft_item_id"]: item
            for item in (draft.items if draft else ())
            if item.get("draft_item_id")
        }
        normalized_input = []
        for raw in items:
            if not isinstance(raw, dict):
                normalized_input.append(raw)
                continue
            item = dict(raw)
            old_item_id = item.get("item_id")
            old_draft_item_id = item.get("draft_item_id")
            if old_item_id in source_kinds and item.get("kind") != source_kinds[old_item_id]:
                item.pop("item_id", None)
                item["draft_item_id"] = new_id()
                removed_ids.add(str(old_item_id))
            elif (
                old_draft_item_id
                and old_draft_item_id in old_items_by_draft_id
                and item.get("kind") != old_items_by_draft_id[old_draft_item_id].get("kind")
            ):
                item["draft_item_id"] = new_id()
                removed_draft_ids.add(str(old_draft_item_id))
            normalized_input.append(item)
        normalized = _normalize_items(
            normalized_input,
            source_ids={str(value) for value in source_ids},
            removed_ids={str(value) for value in removed_ids},
            removed_draft_ids={str(value) for value in removed_draft_ids},
        )
        old_items = draft.items if draft else []
        current_ids = {item["item_id"] for item in normalized if item.get("item_id")}
        current_draft_ids = {
            item["draft_item_id"] for item in normalized if item.get("draft_item_id")
        }
        for item in old_items:
            if item.get("item_id") and item["item_id"] not in current_ids:
                removed_ids.add(item["item_id"])
            if item.get("draft_item_id") and item["draft_item_id"] not in current_draft_ids:
                removed_draft_ids.add(item["draft_item_id"])
        if current_ids & removed_ids or current_draft_ids & removed_draft_ids:
            raise CommandRefused("REMOVED_CHECKLIST_ITEM")
        draft_id = str(draft.id) if draft else new_id()
        next_revision = expected_revision + 1

        def apply(receipt, current_actor):
            values = {
                "organization_id": org,
                "asset_id": asset_id,
                "checklist_id": current_checklist,
                "source_version_id": expected_source,
                "revision": next_revision,
                "items": normalized,
                "removed_item_ids": sorted(removed_ids),
                "removed_draft_item_ids": sorted(removed_draft_ids),
                "schedule": draft.schedule if draft and not leave_out_schedule else None,
                "recorded_at": receipt.recorded_at,
                "command": receipt,
                "actor_user": current_actor.user,
            }
            if draft:
                for field, value in values.items():
                    setattr(draft, field, value)
                draft.save(
                    update_fields=(
                        "organization",
                        "asset_id",
                        "checklist_id",
                        "source_version_id",
                        "revision",
                        "items",
                        "removed_item_ids",
                        "removed_draft_item_ids",
                        "schedule",
                        "recorded_at",
                        "command",
                        "actor_user",
                    )
                )
            else:
                EquipmentChecklistDraft.objects.create(id=draft_id, **values)

        return Plan(
            response_body={"code": "SAVED", "draft_id": draft_id, "revision": next_revision},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "asset_id": asset_id,
                    "checklist_id": current_checklist,
                    "draft_id": draft_id,
                    "revision": next_revision,
                    "schedule_left_out": bool(draft and draft.schedule and leave_out_schedule),
                },
            },
        )

    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type="EQUIPMENT_CHECKLIST_DRAFT_SAVE",
        intent=intent,
        build=build,
    )


def agency_zone(organization_id):
    """The zone that a new schedule keeps, read from the row that the command holds."""
    return Organization.objects.select_for_update().get(pk=organization_id).station_zone


def _evidence(receipt, actor):
    return {
        "organization_id": receipt.organization_id,
        "recorded_at": receipt.recorded_at,
        "command": receipt,
        "actor_user": actor.user,
    }


def write_version(
    *,
    asset_id,
    checklist_id,
    version_id,
    revision,
    effective_at,
    items,
    schedule,
    zone,
    evidence,
):
    """Write one version with its items. The first one starts the checklist, and its schedule."""
    pin = {"checklist_id": checklist_id, "asset_id": asset_id}
    organization_id = evidence["organization_id"]
    if revision == 1:
        EquipmentChecklist.objects.create(id=checklist_id, asset_id=asset_id, **evidence)
        EquipmentChecklistOpen.objects.create(**pin, **evidence)
    EquipmentChecklistVersion.objects.create(
        id=version_id, revision=revision, effective_at=effective_at, **pin, **evidence
    )
    placed = [(item.get("item_id") or new_id(), item) for item in items]
    EquipmentChecklistItem.objects.bulk_create(
        EquipmentChecklistItem(id=item_id, kind=item["kind"], **pin, **evidence)
        for item_id, item in placed
        if not item.get("item_id")
    )
    EquipmentChecklistVersionItem.objects.bulk_create(
        EquipmentChecklistVersionItem(
            organization_id=organization_id,
            version_id=version_id,
            item_id=item_id,
            position=position,
            **pin,
            **{name: item[name] for name in ("name", "instructions", "kind")},
            **{name: item.get(name) for name in KIND_COLUMNS},
        )
        for position, (item_id, item) in enumerate(placed, start=1)
    )
    EquipmentChecklistVersionPublication.objects.create(version_id=version_id, **pin, **evidence)
    if schedule is not None:
        EquipmentCheckSchedule.objects.create(
            revision=1,
            event="SET",
            effective_at=effective_at,
            **pin,
            **schedule_columns(schedule, zone),
            **evidence,
        )


def publish_checklist_draft(
    *,
    asset_id,
    expected_revision,
    expected_draft_id=None,
    effective_at=None,
    effect=None,
    preview=False,
    **context,
):
    """Publish a nonempty draft as an immutable, ordered version, with the schedule it brings.

    ``preview`` changes nothing and answers the effect on what is owed, or None for a first version;
    ``effect`` is the digest of the one shown (CFG-6).
    """
    org = str(context["organization_id"])
    effective_key = effective_at.isoformat() if isinstance(effective_at, datetime) else effective_at
    intent = {
        "asset_id": asset_id,
        "expected_revision": expected_revision,
        "expected_draft_id": expected_draft_id,
        "effective_at": effective_key,
        "effect": effect,
    }

    def found(*, lock):
        """(draft, checklist id, latest version, change from a time on), or a refusal."""
        nonlocal asset_id, expected_draft_id
        try:
            asset_id = canonical_id(asset_id)
            expected_draft_id = canonical_id(expected_draft_id) if expected_draft_id else None
        except (TypeError, ValueError):
            raise CommandRefused("INVALID_ASSET_REFERENCE") from None
        if type(expected_revision) is not int or expected_revision < 1:
            raise CommandRefused("INVALID_CHECKLIST_REVISION")
        if effective_at is not None and (
            not isinstance(effective_at, datetime) or effective_at.utcoffset() is None
        ):
            raise CommandRefused("INVALID_EFFECTIVE_TIME")
        _lock_asset(org, asset_id, lock=lock)
        draft = _first(EquipmentChecklistDraft, lock, organization_id=org, asset_id=asset_id)
        if (
            draft is None
            or draft.revision != expected_revision
            or str(draft.id) != expected_draft_id
        ):
            raise CommandRefused("STALE_CHECKLIST_DRAFT")
        if not draft.items:
            raise CommandRefused("CHECKLIST_NEEDS_ITEMS")
        opened = _first(EquipmentChecklistOpen, lock, organization_id=org, asset_id=asset_id)
        if draft.checklist_id:
            checklist_id = str(draft.checklist_id)
            if opened is None or str(opened.checklist_id) != checklist_id:
                raise CommandRefused("CHECKLIST_ENDED_OR_CHANGED")
            latest = _latest(org, checklist_id)
            if latest is None or str(latest.id) != str(draft.source_version_id):
                raise CommandRefused("STALE_CHECKLIST_VERSION")
        else:
            if opened is not None or draft.source_version_id is not None:
                raise CommandRefused("CHECKLIST_EXISTS")
            latest = None
            checklist_id = None
        item_ids = (
            {
                str(row.item_id)
                for row in EquipmentChecklistVersionItem.objects.filter(
                    organization_id=org, version_id=latest.id
                )
            }
            if latest
            else set()
        )
        for item in draft.items:
            if item.get("item_id") and item["item_id"] not in item_ids:
                raise CommandRefused("INVALID_CHECKLIST_ITEM_ID")

        def at(now):
            effective = effective_at or now
            if effective < now:
                raise CommandRefused("EFFECTIVE_TIME_IN_PAST")
            if latest is not None and effective <= latest.effective_at:
                raise CommandRefused("SCHEDULED_VERSION_BLOCKS_EARLIER")
            if latest is None:
                return effective, None
            # A new item gets its own id only when it is written; the draft's is the same each time.
            items = tuple(item.get("item_id") or item["draft_item_id"] for item in draft.items)
            asked = {
                "draft_id": str(draft.id),
                "draft_revision": draft.revision,
                "effective_at": effective_at and effective_at.isoformat(),
            }
            return effective, Change(asset_id, checklist_id, effective, items=items, asked=asked)

        return draft, checklist_id, latest, at

    if preview:
        now = timezone.now()
        _effective, change = found(lock=False)[-1](now)
        return change and effect_of(org, change, now)

    def build(actor):
        draft, checklist_id, latest, at = found(lock=True)
        version_id = new_id()
        new_checklist_id = checklist_id or new_id()
        revision = (latest.revision if latest else 0) + 1
        schedule = schedule_from_json(draft.schedule) if draft.schedule else None
        zone = agency_zone(org)

        def apply(receipt, current_actor):
            effective, change = at(receipt.recorded_at)
            if change is not None:
                refuse_other_effect(org, change, receipt.recorded_at, effect)
            write_version(
                asset_id=asset_id,
                checklist_id=new_checklist_id,
                version_id=version_id,
                revision=revision,
                effective_at=effective,
                items=draft.items,
                schedule=schedule,
                zone=zone,
                evidence=_evidence(receipt, current_actor),
            )
            draft.delete()

        return Plan(
            response_body={
                "code": "PUBLISHED",
                "checklist_id": new_checklist_id,
                "version_id": version_id,
                "revision": revision,
            },
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "asset_id": asset_id,
                    "checklist_id": new_checklist_id,
                    "revision": revision,
                    "schedule": draft.schedule,
                },
            },
        )

    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type="EQUIPMENT_CHECKLIST_PUBLISH",
        intent=intent,
        build=build,
        changes_what_is_owed=True,
    )


def discard_checklist_draft(
    *, asset_id, expected_revision, checklist_id=None, expected_draft_id=None, **context
):
    """Discard a draft, including one whose asset has since been retired or written off."""
    org = str(context["organization_id"])
    intent = {
        "asset_id": asset_id,
        "checklist_id": checklist_id,
        "expected_revision": expected_revision,
        "expected_draft_id": expected_draft_id,
    }

    def build(actor):
        nonlocal asset_id, checklist_id, expected_draft_id
        try:
            asset_id = canonical_id(asset_id)
            checklist_id = canonical_id(checklist_id) if checklist_id else None
            expected_draft_id = canonical_id(expected_draft_id) if expected_draft_id else None
        except (TypeError, ValueError):
            raise CommandRefused("INVALID_CHECKLIST_REFERENCE") from None
        if type(expected_revision) is not int or expected_revision < 1:
            raise CommandRefused("INVALID_CHECKLIST_REVISION")
        _lock_asset(org, asset_id, allow_closed=True)
        draft = (
            EquipmentChecklistDraft.objects.select_for_update()
            .filter(organization_id=org, asset_id=asset_id)
            .first()
        )
        if (
            draft is None
            or draft.revision != expected_revision
            or str(draft.id) != expected_draft_id
            or (str(draft.checklist_id) if draft.checklist_id else None) != checklist_id
        ):
            raise CommandRefused("STALE_CHECKLIST_DRAFT")

        def apply(_receipt, _current_actor):
            draft.delete()

        return Plan(
            response_body={"code": "DISCARDED"},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={
                "schema_version": 1,
                "values": {"asset_id": asset_id, "draft_discarded": True},
            },
        )

    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type="EQUIPMENT_CHECKLIST_DRAFT_DISCARD",
        intent=intent,
        build=build,
    )


def end_checklist(*, asset_id, checklist_id, reason, effect=None, preview=False, **context):
    """End the active checklist once, retaining its immutable reason and history.

    ``effect`` and ``preview`` are as for ``publish_checklist_draft``.
    """
    org = str(context["organization_id"])
    intent = {
        "asset_id": asset_id,
        "checklist_id": checklist_id,
        "reason": reason,
        "effect": effect,
    }

    def found(*, lock):
        nonlocal asset_id, checklist_id, reason
        try:
            asset_id, checklist_id = canonical_id(asset_id), canonical_id(checklist_id)
        except (TypeError, ValueError):
            raise CommandRefused("INVALID_CHECKLIST_REFERENCE") from None
        reason = _text(reason, "reason", 2_000, required=True)
        _lock_asset(org, asset_id, allow_closed=True, lock=lock)
        named = {"organization_id": org, "asset_id": asset_id, "checklist_id": checklist_id}
        opened = _first(EquipmentChecklistOpen, lock, **named)
        if opened is None:
            raise CommandRefused("CHECKLIST_ENDED_OR_CHANGED")
        if EquipmentChecklistEnd.objects.filter(
            organization_id=org, checklist_id=checklist_id
        ).exists():
            raise CommandRefused("CHECKLIST_ALREADY_ENDED")
        return opened

    if preview:
        found(lock=False)
        now = timezone.now()
        return effect_of(org, Change(asset_id, checklist_id, now, asked={"reason": reason}), now)

    def build(actor):
        opened = found(lock=True)

        def apply(receipt, current_actor):
            at = receipt.recorded_at
            change = Change(asset_id, checklist_id, at, asked={"reason": reason})
            refuse_other_effect(org, change, at, effect)
            EquipmentChecklistEnd.objects.create(
                checklist_id=checklist_id,
                organization_id=org,
                asset_id=asset_id,
                reason=reason,
                recorded_at=receipt.recorded_at,
                command=receipt,
                actor_user=current_actor.user,
            )
            opened.delete()

        return Plan(
            response_body={"code": "ENDED", "checklist_id": checklist_id},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={
                "schema_version": 1,
                "values": {"asset_id": asset_id, "checklist_id": checklist_id, "ended": True},
            },
        )

    return _execute(
        user=context["user"],
        operation_id=context["operation_id"],
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        command_type="EQUIPMENT_CHECKLIST_END",
        intent=intent,
        build=build,
        changes_what_is_owed=True,
    )
