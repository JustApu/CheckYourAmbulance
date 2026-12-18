"""Property issuance policies, eligibility groups, templates, size preferences and compliance
(SPEC 10.13 PROP-13, 10.5 IAZ-2, 10.11 RPL-3; issue #618).

Eligibility groups and issuance templates are managed by *inventory settings* at the agency root.
Size preferences are visible and editable only by property managers (``property`` anywhere) and the
linked person themselves. Issuance exceptions are granted and revoked by property managers.
Nothing is issued, purchased or recovered automatically: templates suggest what to issue, offer
variants from recorded size preferences, supply return-policy overrides when issuing, feed
anticipated demand into replenishment suggestions, and report compliance.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import assignment, stock
from cya.inventory.models import (
    ISSUANCE_EXCEPTION_TYPES,
    ISSUANCE_LINE_RETURN_POLICIES,
    MAX_ISSUANCE_NAME,
    MAX_ISSUANCE_REASON,
    MAX_REPLACEMENT_INTERVAL_DAYS,
    MAX_RETURN_POLICY_DAYS,
    MAX_SIZE_LABEL,
    CatalogItem,
    CatalogVariant,
    EligibilityGroup,
    EligibilityGroupEvent,
    EligibilityGroupMember,
    EligibilityGroupMemberEvent,
    IssuanceException,
    IssuanceExceptionEvent,
    IssuanceTemplate,
    IssuanceTemplateEvent,
    IssuanceTemplateLine,
    IssuanceTemplateLineEvent,
    PropertyAssignment,
    Recipient,
    SizePreference,
    SizePreferenceEvent,
)
from cya.inventory.property import Access as PropertyAccess
from cya.inventory.receiving import _revision, _run
from cya.inventory.suppliers import CONTROL, name_key

MAX_NAME_KEY = 300


def _clean_text(value, *, max_length, required, code):
    if not isinstance(value, str):
        raise CommandRefused(code)
    cleaned = value.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned if ch not in "\r\n\t"):
        raise CommandRefused(code)
    if required and not cleaned:
        raise CommandRefused(code)
    if max_length is not None and len(cleaned) > max_length:
        raise CommandRefused(code)
    return cleaned


def _clean_name(value, code="INVALID_NAME"):
    if not isinstance(value, str):
        raise CommandRefused(code)
    cleaned = value.strip()
    if not cleaned or len(cleaned) > MAX_ISSUANCE_NAME or CONTROL.search(cleaned):
        raise CommandRefused(code)
    key = name_key(cleaned)
    if len(key) > MAX_NAME_KEY:
        raise CommandRefused(code)
    return cleaned, key


def _clean_int(value, *, minimum, maximum, required, code):
    if value in (None, ""):
        if required:
            raise CommandRefused(code)
        return None
    if isinstance(value, bool):
        raise CommandRefused(code)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise CommandRefused(code) from None
    if number < minimum or (maximum is not None and number > maximum):
        raise CommandRefused(code)
    return number


def _clean_date(value, code="INVALID_DATE"):
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise CommandRefused(code)
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise CommandRefused(code) from None


def _require_settings(actor):
    if not stock.allowed_at_root(actor, "inventory_settings"):
        raise CommandDenied("INVENTORY_SETTINGS_REQUIRED")


def _require_property(actor):
    if not PropertyAccess(actor).anywhere("property"):
        raise CommandDenied("PROPERTY_ACCESS_REQUIRED")


def may_view_size_preferences(actor, recipient):
    """Size preferences are visible only to property managers and the person themselves."""
    if actor is None or recipient is None:
        return False
    if recipient.user_id is not None and str(recipient.user_id) == str(actor.pk):
        return True
    return PropertyAccess(actor).anywhere("property")


def may_edit_size_preferences(actor, recipient):
    """Property managers and the person themselves may set or clear size preferences."""
    return may_view_size_preferences(actor, recipient)


def _actor_custom_roles(actor):
    return sorted(current_custom_role_ids(actor))


def _record_event(
    *,
    model,
    target_field,
    target,
    organization_id,
    receipt,
    actor,
    actor_roles,
    custom_roles,
    sequence,
    event_type,
    snapshot,
):
    return model.objects.create(
        id=new_id(),
        organization_id=organization_id,
        command=receipt,
        actor_user=actor,
        actor_roles_at_time=sorted(actor_roles),
        actor_custom_roles_at_time=custom_roles,
        sequence=sequence,
        event_type=event_type,
        snapshot=snapshot,
        recorded_at=receipt.recorded_at,
        **{target_field: target},
    )


def _next_sequence(event_model, organization_id, **filters):
    last = (
        event_model.objects.filter(organization_id=organization_id, **filters)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    return (last or 0) + 1


def _run_entitlement_command(
    *,
    actor,
    operation_id,
    request_id,
    correlation_id,
    command_type,
    target_type,
    request_payload,
    build,
):
    return _run(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type=command_type,
        target_type=target_type,
        request_payload=request_payload,
        build=build,
    )


# Eligibility groups ---------------------------------------------------------------------------


def _group_snapshot(group):
    return {
        "group_id": str(group.pk),
        "name": group.name,
        "description": group.description,
        "active": group.active,
        "revision": group.revision,
    }


def create_group(*, values, actor, operation_id, request_id, correlation_id):
    _require_settings(actor)
    name, key = _clean_name(values.get("name"), "INVALID_GROUP_NAME")
    description = _clean_text(
        values.get("description", ""), max_length=4000, required=False, code="INVALID_DESCRIPTION"
    )

    def build():
        if EligibilityGroup.objects.filter(
            organization_id=actor.organization_id, name_key=key
        ).exists():
            raise CommandRefused("GROUP_NAME_EXISTS")
        group = EligibilityGroup(
            id=new_id(),
            organization_id=actor.organization_id,
            name=name,
            name_key=key,
            description=description,
            active=True,
            revision=1,
        )

        def apply(receipt, actor_roles):
            group.save()
            snapshot = _group_snapshot(group)
            _record_event(
                model=EligibilityGroupEvent,
                target_field="group",
                target=group,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=1,
                event_type="CREATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(group.pk), response=_group_snapshot(group), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ELIGIBILITY_GROUP_CREATE",
        target_type="ELIGIBILITY_GROUP",
        request_payload={"name": name, "description": description},
        build=build,
    )


def update_group(*, group_id, revision, values, actor, operation_id, request_id, correlation_id):
    _require_settings(actor)
    gid = canonical_id(group_id)
    rev = _revision(revision)
    name, key = _clean_name(values.get("name"), "INVALID_GROUP_NAME")
    description = _clean_text(
        values.get("description", ""), max_length=4000, required=False, code="INVALID_DESCRIPTION"
    )

    def build():
        group = (
            EligibilityGroup.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=gid)
            .first()
        )
        if group is None:
            raise CommandRefused("GROUP_NOT_FOUND")
        if group.revision != rev:
            raise CommandRefused("STALE_REVISION")
        if group.name == name and group.description == description:
            raise CommandRefused("NO_CHANGE")
        if (
            EligibilityGroup.objects.filter(organization_id=actor.organization_id, name_key=key)
            .exclude(pk=gid)
            .exists()
        ):
            raise CommandRefused("GROUP_NAME_EXISTS")

        def apply(receipt, actor_roles):
            group.name = name
            group.name_key = key
            group.description = description
            group.revision += 1
            group.save(update_fields=["name", "name_key", "description", "revision"])
            snapshot = _group_snapshot(group)
            seq = _next_sequence(EligibilityGroupEvent, actor.organization_id, group=group)
            _record_event(
                model=EligibilityGroupEvent,
                target_field="group",
                target=group,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="UPDATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(group.pk), response=_group_snapshot(group), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ELIGIBILITY_GROUP_UPDATE",
        target_type="ELIGIBILITY_GROUP",
        request_payload={
            "group_id": gid,
            "revision": rev,
            "name": name,
            "description": description,
        },
        build=build,
    )


def set_group_active(
    *, group_id, revision, active, actor, operation_id, request_id, correlation_id
):
    _require_settings(actor)
    gid = canonical_id(group_id)
    rev = _revision(revision)
    if not isinstance(active, bool):
        raise CommandRefused("INVALID_ACTIVE_STATE")

    def build():
        group = (
            EligibilityGroup.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=gid)
            .first()
        )
        if group is None:
            raise CommandRefused("GROUP_NOT_FOUND")
        if group.revision != rev:
            raise CommandRefused("STALE_REVISION")
        if group.active == active:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, actor_roles):
            group.active = active
            group.revision += 1
            group.save(update_fields=["active", "revision"])
            snapshot = _group_snapshot(group)
            seq = _next_sequence(EligibilityGroupEvent, actor.organization_id, group=group)
            _record_event(
                model=EligibilityGroupEvent,
                target_field="group",
                target=group,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="REACTIVATED" if active else "DEACTIVATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(group.pk), response=_group_snapshot(group), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ELIGIBILITY_GROUP_SET_ACTIVE",
        target_type="ELIGIBILITY_GROUP",
        request_payload={"group_id": gid, "revision": rev, "active": active},
        build=build,
    )


def _member_snapshot(member):
    return {
        "member_id": str(member.pk),
        "group_id": str(member.group_id),
        "recipient_id": str(member.recipient_id),
        "active": member.active,
        "revision": member.revision,
    }


def add_group_member(*, group_id, recipient_id, actor, operation_id, request_id, correlation_id):
    _require_settings(actor)
    gid = canonical_id(group_id)
    rid = canonical_id(recipient_id)

    def build():
        group = EligibilityGroup.objects.filter(
            organization_id=actor.organization_id, pk=gid
        ).first()
        if group is None:
            raise CommandRefused("GROUP_NOT_FOUND")
        if not group.active:
            raise CommandRefused("GROUP_INACTIVE")
        recipient = Recipient.objects.filter(organization_id=actor.organization_id, pk=rid).first()
        if recipient is None:
            raise CommandRefused("RECIPIENT_NOT_FOUND")
        existing = (
            EligibilityGroupMember.objects.select_for_update()
            .filter(organization_id=actor.organization_id, group=group, recipient=recipient)
            .first()
        )
        if existing is not None and existing.active:
            raise CommandRefused("MEMBER_ALREADY_ACTIVE")
        member = existing or EligibilityGroupMember(
            id=new_id(),
            organization_id=actor.organization_id,
            group=group,
            recipient=recipient,
            active=True,
            revision=1,
        )
        event_type = "RE_ADDED" if existing is not None else "ADDED"

        def apply(receipt, actor_roles):
            if existing is None:
                member.save()
                seq = 1
            else:
                member.active = True
                member.revision += 1
                member.save(update_fields=["active", "revision"])
                seq = _next_sequence(
                    EligibilityGroupMemberEvent, actor.organization_id, member=member
                )
            snapshot = _member_snapshot(member)
            _record_event(
                model=EligibilityGroupMemberEvent,
                target_field="member",
                target=member,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type=event_type,
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(member.pk), response=_member_snapshot(member), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ELIGIBILITY_GROUP_MEMBER_ADD",
        target_type="ELIGIBILITY_GROUP_MEMBER",
        request_payload={"group_id": gid, "recipient_id": rid},
        build=build,
    )


def remove_group_member(*, group_id, recipient_id, actor, operation_id, request_id, correlation_id):
    _require_settings(actor)
    gid = canonical_id(group_id)
    rid = canonical_id(recipient_id)

    def build():
        member = (
            EligibilityGroupMember.objects.select_for_update()
            .filter(organization_id=actor.organization_id, group_id=gid, recipient_id=rid)
            .first()
        )
        if member is None or not member.active:
            raise CommandRefused("MEMBER_NOT_ACTIVE")

        def apply(receipt, actor_roles):
            member.active = False
            member.revision += 1
            member.save(update_fields=["active", "revision"])
            snapshot = _member_snapshot(member)
            seq = _next_sequence(EligibilityGroupMemberEvent, actor.organization_id, member=member)
            _record_event(
                model=EligibilityGroupMemberEvent,
                target_field="member",
                target=member,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="REMOVED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(member.pk), response=_member_snapshot(member), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ELIGIBILITY_GROUP_MEMBER_REMOVE",
        target_type="ELIGIBILITY_GROUP_MEMBER",
        request_payload={"group_id": gid, "recipient_id": rid},
        build=build,
    )


# Issuance templates and lines -----------------------------------------------------------------


def _template_snapshot(template):
    return {
        "template_id": str(template.pk),
        "name": template.name,
        "description": template.description,
        "eligibility_group_id": str(template.eligibility_group_id)
        if template.eligibility_group_id
        else None,
        "active": template.active,
        "revision": template.revision,
    }


def create_template(*, values, actor, operation_id, request_id, correlation_id):
    _require_settings(actor)
    name, key = _clean_name(values.get("name"), "INVALID_TEMPLATE_NAME")
    description = _clean_text(
        values.get("description", ""), max_length=4000, required=False, code="INVALID_DESCRIPTION"
    )
    raw_group = values.get("eligibility_group_id") or ""
    group_id = canonical_id(raw_group) if raw_group else None

    def build():
        if IssuanceTemplate.objects.filter(
            organization_id=actor.organization_id, name_key=key
        ).exists():
            raise CommandRefused("TEMPLATE_NAME_EXISTS")
        group = None
        if group_id is not None:
            group = EligibilityGroup.objects.filter(
                organization_id=actor.organization_id, pk=group_id
            ).first()
            if group is None:
                raise CommandRefused("GROUP_NOT_FOUND")
        template = IssuanceTemplate(
            id=new_id(),
            organization_id=actor.organization_id,
            name=name,
            name_key=key,
            description=description,
            eligibility_group=group,
            active=True,
            revision=1,
        )

        def apply(receipt, actor_roles):
            template.save()
            snapshot = _template_snapshot(template)
            _record_event(
                model=IssuanceTemplateEvent,
                target_field="template",
                target=template,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=1,
                event_type="CREATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(template.pk), response=_template_snapshot(template), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_TEMPLATE_CREATE",
        target_type="ISSUANCE_TEMPLATE",
        request_payload={
            "name": name,
            "description": description,
            "eligibility_group_id": group_id,
        },
        build=build,
    )


def update_template(
    *, template_id, revision, values, actor, operation_id, request_id, correlation_id
):
    _require_settings(actor)
    tid = canonical_id(template_id)
    rev = _revision(revision)
    name, key = _clean_name(values.get("name"), "INVALID_TEMPLATE_NAME")
    description = _clean_text(
        values.get("description", ""), max_length=4000, required=False, code="INVALID_DESCRIPTION"
    )
    raw_group = values.get("eligibility_group_id") or ""
    group_id = canonical_id(raw_group) if raw_group else None

    def build():
        template = (
            IssuanceTemplate.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=tid)
            .first()
        )
        if template is None:
            raise CommandRefused("TEMPLATE_NOT_FOUND")
        if template.revision != rev:
            raise CommandRefused("STALE_REVISION")
        current_gid = str(template.eligibility_group_id) if template.eligibility_group_id else None
        if (
            template.name == name
            and template.description == description
            and current_gid == group_id
        ):
            raise CommandRefused("NO_CHANGE")
        if (
            IssuanceTemplate.objects.filter(organization_id=actor.organization_id, name_key=key)
            .exclude(pk=tid)
            .exists()
        ):
            raise CommandRefused("TEMPLATE_NAME_EXISTS")
        group = None
        if group_id is not None:
            group = EligibilityGroup.objects.filter(
                organization_id=actor.organization_id, pk=group_id
            ).first()
            if group is None:
                raise CommandRefused("GROUP_NOT_FOUND")

        def apply(receipt, actor_roles):
            template.name = name
            template.name_key = key
            template.description = description
            template.eligibility_group = group
            template.revision += 1
            template.save(
                update_fields=["name", "name_key", "description", "eligibility_group", "revision"]
            )
            snapshot = _template_snapshot(template)
            seq = _next_sequence(IssuanceTemplateEvent, actor.organization_id, template=template)
            _record_event(
                model=IssuanceTemplateEvent,
                target_field="template",
                target=template,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="UPDATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(template.pk), response=_template_snapshot(template), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_TEMPLATE_UPDATE",
        target_type="ISSUANCE_TEMPLATE",
        request_payload={
            "template_id": tid,
            "revision": rev,
            "name": name,
            "description": description,
            "eligibility_group_id": group_id,
        },
        build=build,
    )


def set_template_active(
    *, template_id, revision, active, actor, operation_id, request_id, correlation_id
):
    _require_settings(actor)
    tid = canonical_id(template_id)
    rev = _revision(revision)
    if not isinstance(active, bool):
        raise CommandRefused("INVALID_ACTIVE_STATE")

    def build():
        template = (
            IssuanceTemplate.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=tid)
            .first()
        )
        if template is None:
            raise CommandRefused("TEMPLATE_NOT_FOUND")
        if template.revision != rev:
            raise CommandRefused("STALE_REVISION")
        if template.active == active:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, actor_roles):
            template.active = active
            template.revision += 1
            template.save(update_fields=["active", "revision"])
            snapshot = _template_snapshot(template)
            seq = _next_sequence(IssuanceTemplateEvent, actor.organization_id, template=template)
            _record_event(
                model=IssuanceTemplateEvent,
                target_field="template",
                target=template,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="REACTIVATED" if active else "DEACTIVATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(template.pk), response=_template_snapshot(template), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_TEMPLATE_SET_ACTIVE",
        target_type="ISSUANCE_TEMPLATE",
        request_payload={"template_id": tid, "revision": rev, "active": active},
        build=build,
    )


def _line_snapshot(line):
    return {
        "line_id": str(line.pk),
        "template_id": str(line.template_id),
        "item_id": str(line.item_id),
        "variant_id": str(line.variant_id) if line.variant_id else None,
        "required": line.required,
        "quantity_limit": line.quantity_limit,
        "replacement_interval_days": line.replacement_interval_days,
        "return_policy": line.return_policy,
        "return_policy_days": line.return_policy_days,
        "notes": line.notes,
        "active": line.active,
        "revision": line.revision,
    }


def _clean_line_values(values):
    required = bool(values.get("required", True))
    quantity_limit = _clean_int(
        values.get("quantity_limit", 1),
        minimum=1,
        maximum=1_000_000,
        required=True,
        code="INVALID_QUANTITY_LIMIT",
    )
    replacement_interval_days = _clean_int(
        values.get("replacement_interval_days"),
        minimum=1,
        maximum=MAX_REPLACEMENT_INTERVAL_DAYS,
        required=False,
        code="INVALID_REPLACEMENT_INTERVAL",
    )
    return_policy = values.get("return_policy", "INHERIT")
    if return_policy not in ISSUANCE_LINE_RETURN_POLICIES:
        raise CommandRefused("INVALID_RETURN_POLICY")
    if return_policy == "DAYS":
        return_policy_days = _clean_int(
            values.get("return_policy_days"),
            minimum=1,
            maximum=MAX_RETURN_POLICY_DAYS,
            required=True,
            code="INVALID_RETURN_POLICY_DAYS",
        )
    else:
        if values.get("return_policy_days") not in (None, ""):
            raise CommandRefused("INVALID_RETURN_POLICY_DAYS")
        return_policy_days = None
    notes = _clean_text(
        values.get("notes", ""), max_length=4000, required=False, code="INVALID_NOTES"
    )
    return {
        "required": required,
        "quantity_limit": quantity_limit,
        "replacement_interval_days": replacement_interval_days,
        "return_policy": return_policy,
        "return_policy_days": return_policy_days,
        "notes": notes,
    }


def add_template_line(*, template_id, values, actor, operation_id, request_id, correlation_id):
    _require_settings(actor)
    tid = canonical_id(template_id)
    item_id = canonical_id(values.get("item_id", ""))
    raw_variant = values.get("variant_id") or ""
    variant_id = canonical_id(raw_variant) if raw_variant else None
    cleaned = _clean_line_values(values)

    def build():
        template = IssuanceTemplate.objects.filter(
            organization_id=actor.organization_id, pk=tid
        ).first()
        if template is None:
            raise CommandRefused("TEMPLATE_NOT_FOUND")
        item = CatalogItem.objects.filter(
            organization_id=actor.organization_id, pk=item_id, kind="INVENTORY"
        ).first()
        if item is None:
            raise CommandRefused("ITEM_NOT_FOUND")
        if not item.active:
            raise CommandRefused("ITEM_INACTIVE")
        variant = None
        if variant_id is not None:
            variant = CatalogVariant.objects.filter(
                organization_id=actor.organization_id, pk=variant_id, item=item
            ).first()
            if variant is None:
                raise CommandRefused("VARIANT_NOT_FOUND")
            if not variant.active:
                raise CommandRefused("VARIANT_INACTIVE")
        line = IssuanceTemplateLine(
            id=new_id(),
            organization_id=actor.organization_id,
            template=template,
            item=item,
            variant=variant,
            active=True,
            revision=1,
            **cleaned,
        )

        def apply(receipt, actor_roles):
            line.save()
            snapshot = _line_snapshot(line)
            _record_event(
                model=IssuanceTemplateLineEvent,
                target_field="line",
                target=line,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=1,
                event_type="ADDED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(line.pk), response=_line_snapshot(line), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_TEMPLATE_LINE_ADD",
        target_type="ISSUANCE_TEMPLATE_LINE",
        request_payload={
            "template_id": tid,
            "item_id": item_id,
            "variant_id": variant_id,
            **cleaned,
        },
        build=build,
    )


def update_template_line(
    *, line_id, revision, values, actor, operation_id, request_id, correlation_id
):
    _require_settings(actor)
    lid = canonical_id(line_id)
    rev = _revision(revision)
    raw_variant = values.get("variant_id") or ""
    variant_id = canonical_id(raw_variant) if raw_variant else None
    cleaned = _clean_line_values(values)

    def build():
        line = (
            IssuanceTemplateLine.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=lid)
            .first()
        )
        if line is None:
            raise CommandRefused("LINE_NOT_FOUND")
        if line.revision != rev:
            raise CommandRefused("STALE_REVISION")
        variant = None
        if variant_id is not None:
            variant = CatalogVariant.objects.filter(
                organization_id=actor.organization_id, pk=variant_id, item_id=line.item_id
            ).first()
            if variant is None:
                raise CommandRefused("VARIANT_NOT_FOUND")
        current_vid = str(line.variant_id) if line.variant_id else None
        if (
            current_vid == variant_id
            and line.required == cleaned["required"]
            and line.quantity_limit == cleaned["quantity_limit"]
            and line.replacement_interval_days == cleaned["replacement_interval_days"]
            and line.return_policy == cleaned["return_policy"]
            and line.return_policy_days == cleaned["return_policy_days"]
            and line.notes == cleaned["notes"]
        ):
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, actor_roles):
            line.variant = variant
            for key, value in cleaned.items():
                setattr(line, key, value)
            line.revision += 1
            line.save(
                update_fields=[
                    "variant",
                    "required",
                    "quantity_limit",
                    "replacement_interval_days",
                    "return_policy",
                    "return_policy_days",
                    "notes",
                    "revision",
                ]
            )
            snapshot = _line_snapshot(line)
            seq = _next_sequence(IssuanceTemplateLineEvent, actor.organization_id, line=line)
            _record_event(
                model=IssuanceTemplateLineEvent,
                target_field="line",
                target=line,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="UPDATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(line.pk), response=_line_snapshot(line), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_TEMPLATE_LINE_UPDATE",
        target_type="ISSUANCE_TEMPLATE_LINE",
        request_payload={"line_id": lid, "revision": rev, "variant_id": variant_id, **cleaned},
        build=build,
    )


def set_template_line_active(
    *, line_id, revision, active, actor, operation_id, request_id, correlation_id
):
    _require_settings(actor)
    lid = canonical_id(line_id)
    rev = _revision(revision)
    if not isinstance(active, bool):
        raise CommandRefused("INVALID_ACTIVE_STATE")

    def build():
        line = (
            IssuanceTemplateLine.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=lid)
            .first()
        )
        if line is None:
            raise CommandRefused("LINE_NOT_FOUND")
        if line.revision != rev:
            raise CommandRefused("STALE_REVISION")
        if line.active == active:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, actor_roles):
            line.active = active
            line.revision += 1
            line.save(update_fields=["active", "revision"])
            snapshot = _line_snapshot(line)
            seq = _next_sequence(IssuanceTemplateLineEvent, actor.organization_id, line=line)
            _record_event(
                model=IssuanceTemplateLineEvent,
                target_field="line",
                target=line,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="REACTIVATED" if active else "DEACTIVATED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(line.pk), response=_line_snapshot(line), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_TEMPLATE_LINE_SET_ACTIVE",
        target_type="ISSUANCE_TEMPLATE_LINE",
        request_payload={"line_id": lid, "revision": rev, "active": active},
        build=build,
    )


# Size preferences (visible and editable only by property managers and the person) ------------


def _size_snapshot(pref):
    return {
        "preference_id": str(pref.pk),
        "recipient_id": str(pref.recipient_id),
        "item_id": str(pref.item_id),
        "preferred_variant_id": str(pref.preferred_variant_id)
        if pref.preferred_variant_id
        else None,
        "size_label": pref.size_label,
        "notes": pref.notes,
        "active": pref.active,
        "revision": pref.revision,
    }


def set_size_preference(
    *,
    recipient_id,
    item_id,
    preferred_variant_id=None,
    size_label="",
    notes="",
    actor,
    operation_id,
    request_id,
    correlation_id,
):
    rid = canonical_id(recipient_id)
    iid = canonical_id(item_id)
    vid = canonical_id(preferred_variant_id) if preferred_variant_id else None
    cleaned_size = _clean_text(
        size_label or "", max_length=MAX_SIZE_LABEL, required=False, code="INVALID_SIZE_LABEL"
    )
    cleaned_notes = _clean_text(notes or "", max_length=1000, required=False, code="INVALID_NOTES")
    if vid is None and not cleaned_size:
        raise CommandRefused("SIZE_PREFERENCE_EMPTY")

    def build():
        recipient = Recipient.objects.filter(organization_id=actor.organization_id, pk=rid).first()
        if recipient is None:
            raise CommandRefused("RECIPIENT_NOT_FOUND")
        if not may_edit_size_preferences(actor, recipient):
            raise CommandDenied("SIZE_PREFERENCE_FORBIDDEN")
        item = CatalogItem.objects.filter(
            organization_id=actor.organization_id, pk=iid, kind="INVENTORY"
        ).first()
        if item is None:
            raise CommandRefused("ITEM_NOT_FOUND")
        variant = None
        if vid is not None:
            variant = CatalogVariant.objects.filter(
                organization_id=actor.organization_id, pk=vid, item=item
            ).first()
            if variant is None:
                raise CommandRefused("VARIANT_NOT_FOUND")
        existing = (
            SizePreference.objects.select_for_update()
            .filter(organization_id=actor.organization_id, recipient=recipient, item=item)
            .first()
        )
        pref = existing or SizePreference(
            id=new_id(),
            organization_id=actor.organization_id,
            recipient=recipient,
            item=item,
            preferred_variant=variant,
            size_label=cleaned_size,
            notes=cleaned_notes,
            active=True,
            revision=1,
        )

        def apply(receipt, actor_roles):
            if existing is None:
                pref.save()
                seq = 1
            else:
                pref.preferred_variant = variant
                pref.size_label = cleaned_size
                pref.notes = cleaned_notes
                pref.active = True
                pref.revision += 1
                pref.save(
                    update_fields=["preferred_variant", "size_label", "notes", "active", "revision"]
                )
                seq = _next_sequence(SizePreferenceEvent, actor.organization_id, preference=pref)
            snapshot = _size_snapshot(pref)
            _record_event(
                model=SizePreferenceEvent,
                target_field="preference",
                target=pref,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="SET",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(pref.pk), response=_size_snapshot(pref), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="SIZE_PREFERENCE_SET",
        target_type="SIZE_PREFERENCE",
        request_payload={
            "recipient_id": rid,
            "item_id": iid,
            "preferred_variant_id": vid,
            "size_label": cleaned_size,
            "notes": cleaned_notes,
        },
        build=build,
    )


def clear_size_preference(
    *, recipient_id, item_id, actor, operation_id, request_id, correlation_id
):
    rid = canonical_id(recipient_id)
    iid = canonical_id(item_id)

    def build():
        recipient = Recipient.objects.filter(organization_id=actor.organization_id, pk=rid).first()
        if recipient is None:
            raise CommandRefused("RECIPIENT_NOT_FOUND")
        if not may_edit_size_preferences(actor, recipient):
            raise CommandDenied("SIZE_PREFERENCE_FORBIDDEN")
        pref = (
            SizePreference.objects.select_for_update()
            .filter(
                organization_id=actor.organization_id, recipient=recipient, item_id=iid, active=True
            )
            .first()
        )
        if pref is None:
            raise CommandRefused("SIZE_PREFERENCE_NOT_FOUND")

        def apply(receipt, actor_roles):
            pref.preferred_variant = None
            pref.size_label = ""
            pref.notes = ""
            pref.active = False
            pref.revision += 1
            pref.save(
                update_fields=["preferred_variant", "size_label", "notes", "active", "revision"]
            )
            snapshot = _size_snapshot(pref)
            seq = _next_sequence(SizePreferenceEvent, actor.organization_id, preference=pref)
            _record_event(
                model=SizePreferenceEvent,
                target_field="preference",
                target=pref,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="CLEARED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(pref.pk), response=_size_snapshot(pref), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="SIZE_PREFERENCE_CLEAR",
        target_type="SIZE_PREFERENCE",
        request_payload={"recipient_id": rid, "item_id": iid},
        build=build,
    )


# Issuance exceptions --------------------------------------------------------------------------


def _exception_snapshot(exc):
    return {
        "exception_id": str(exc.pk),
        "recipient_id": str(exc.recipient_id),
        "template_line_id": str(exc.template_line_id),
        "exception_type": exc.exception_type,
        "extra_quantity": exc.extra_quantity,
        "reason": exc.reason,
        "expires_on": exc.expires_on.isoformat() if exc.expires_on else None,
        "active": exc.active,
        "revision": exc.revision,
    }


def grant_exception(
    *,
    recipient_id,
    line_id,
    exception_type,
    extra_quantity=None,
    reason,
    expires_on=None,
    actor,
    operation_id,
    request_id,
    correlation_id,
):
    _require_property(actor)
    rid = canonical_id(recipient_id)
    lid = canonical_id(line_id)
    if exception_type not in ISSUANCE_EXCEPTION_TYPES:
        raise CommandRefused("INVALID_EXCEPTION_TYPE")
    if exception_type == "EXTRA_QUANTITY":
        qty = _clean_int(
            extra_quantity,
            minimum=1,
            maximum=1_000_000,
            required=True,
            code="INVALID_EXTRA_QUANTITY",
        )
    else:
        if extra_quantity not in (None, ""):
            raise CommandRefused("INVALID_EXTRA_QUANTITY")
        qty = None
    cleaned_reason = _clean_text(
        reason, max_length=MAX_ISSUANCE_REASON, required=True, code="REASON_REQUIRED"
    )
    cleaned_expires = _clean_date(expires_on, code="INVALID_EXPIRES_ON")

    def build():
        recipient = Recipient.objects.filter(organization_id=actor.organization_id, pk=rid).first()
        if recipient is None:
            raise CommandRefused("RECIPIENT_NOT_FOUND")
        line = IssuanceTemplateLine.objects.filter(
            organization_id=actor.organization_id, pk=lid
        ).first()
        if line is None:
            raise CommandRefused("LINE_NOT_FOUND")
        exc = IssuanceException(
            id=new_id(),
            organization_id=actor.organization_id,
            recipient=recipient,
            template_line=line,
            exception_type=exception_type,
            extra_quantity=qty,
            reason=cleaned_reason,
            expires_on=cleaned_expires,
            active=True,
            revision=1,
        )

        def apply(receipt, actor_roles):
            exc.save()
            snapshot = _exception_snapshot(exc)
            _record_event(
                model=IssuanceExceptionEvent,
                target_field="exception",
                target=exc,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=1,
                event_type="GRANTED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(exc.pk), response=_exception_snapshot(exc), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_EXCEPTION_GRANT",
        target_type="ISSUANCE_EXCEPTION",
        request_payload={
            "recipient_id": rid,
            "line_id": lid,
            "exception_type": exception_type,
            "extra_quantity": qty,
            "reason": cleaned_reason,
            "expires_on": cleaned_expires.isoformat() if cleaned_expires else None,
        },
        build=build,
    )


def revoke_exception(*, exception_id, revision, actor, operation_id, request_id, correlation_id):
    _require_property(actor)
    eid = canonical_id(exception_id)
    rev = _revision(revision)

    def build():
        exc = (
            IssuanceException.objects.select_for_update()
            .filter(organization_id=actor.organization_id, pk=eid)
            .first()
        )
        if exc is None:
            raise CommandRefused("EXCEPTION_NOT_FOUND")
        if exc.revision != rev:
            raise CommandRefused("STALE_REVISION")
        if not exc.active:
            raise CommandRefused("NO_CHANGE")

        def apply(receipt, actor_roles):
            exc.active = False
            exc.revision += 1
            exc.save(update_fields=["active", "revision"])
            snapshot = _exception_snapshot(exc)
            seq = _next_sequence(IssuanceExceptionEvent, actor.organization_id, exception=exc)
            _record_event(
                model=IssuanceExceptionEvent,
                target_field="exception",
                target=exc,
                organization_id=actor.organization_id,
                receipt=receipt,
                actor=actor,
                actor_roles=actor_roles,
                custom_roles=_actor_custom_roles(actor),
                sequence=seq,
                event_type="REVOKED",
                snapshot=snapshot,
            )
            return snapshot

        return Plan(target_id=str(exc.pk), response=_exception_snapshot(exc), apply=apply)

    return _run_entitlement_command(
        actor=actor,
        operation_id=operation_id,
        request_id=request_id,
        correlation_id=correlation_id,
        command_type="ISSUANCE_EXCEPTION_REVOKE",
        target_type="ISSUANCE_EXCEPTION",
        request_payload={"exception_id": eid, "revision": rev},
        build=build,
    )


# Evaluation: suggestions, size matching, compliance & anticipated demand ------------------------


@dataclass(frozen=True)
class LineEvaluation:
    template: IssuanceTemplate
    line: IssuanceTemplateLine
    suggested_variant: CatalogVariant | None
    size_preference: SizePreference | None
    counted_issued: int
    effective_limit: int
    remaining: int
    waived: bool
    early_replacement: bool
    status: str  # COMPLIANT | PARTIAL | MISSING | WAIVED | OPTIONAL
    exceptions: tuple[IssuanceException, ...]
    return_policy_override: tuple[str, int | None, str] | None


def _match_variant_from_size(item_variants, size_label):
    needle = size_label.strip().lower()
    if not needle:
        return None
    matches = []
    for variant in item_variants:
        if not variant.active:
            continue
        if variant.internal_id.lower() == needle:
            matches.append(variant)
            continue
        if isinstance(variant.attributes, dict):
            for value in variant.attributes.values():
                if str(value).strip().lower() == needle:
                    matches.append(variant)
                    break
    return matches[0] if len(matches) == 1 else None


def _counted_quantity_for_line(line, recipient_assignments, *, today, early_replacement):
    """Count open assignments and (if replacement_interval_days is set and not waived by
    EARLY_REPLACEMENT) recent closed assignments within the replacement interval."""
    item_id = str(line.item_id)
    variant_id = str(line.variant_id) if line.variant_id else None
    cutoff = (
        today - timedelta(days=line.replacement_interval_days)
        if line.replacement_interval_days is not None and not early_replacement
        else None
    )
    total = 0
    for row in recipient_assignments:
        row_item_id = str(row.asset.item_id) if row.asset_id else str(row.item_id)
        if row_item_id != item_id:
            continue
        if variant_id is not None:
            row_variant_id = (
                str(row.asset.variant_id)
                if row.asset_id and row.asset.variant_id
                else (str(row.variant_id) if row.variant_id else None)
            )
            if row_variant_id != variant_id:
                continue
        latest = assignment.latest_event(row)
        closed = assignment.is_closed(latest)
        if not closed:
            if row.asset_id:
                total += 1
            else:
                total += latest.outstanding_quantity + latest.permanently_issued_quantity
        elif cutoff is not None and row.recorded_at.date() >= cutoff:
            total += 1 if row.asset_id else row.quantity
    return total


def recipient_entitlements(
    organization_id, recipient, *, today=None, include_size_preferences=True
):
    """Evaluate all active issuance template lines for ``recipient`` (read-only)."""
    today = today or date.today()
    group_ids = set(
        EligibilityGroupMember.objects.filter(
            organization_id=organization_id,
            recipient=recipient,
            active=True,
            group__active=True,
        ).values_list("group_id", flat=True)
    )
    templates = list(
        IssuanceTemplate.objects.filter(organization_id=organization_id, active=True)
        .select_related("eligibility_group")
        .order_by("name", "id")
    )
    applicable_templates = [
        tpl
        for tpl in templates
        if tpl.eligibility_group_id is None or tpl.eligibility_group_id in group_ids
    ]
    if not applicable_templates:
        return []
    lines = list(
        IssuanceTemplateLine.objects.filter(
            organization_id=organization_id,
            template__in=applicable_templates,
            active=True,
        )
        .select_related("template", "item", "variant")
        .order_by("template__name", "item__name", "id")
    )
    if not lines:
        return []
    item_ids = {line.item_id for line in lines}
    variants_by_item = {}
    for variant in CatalogVariant.objects.filter(
        organization_id=organization_id, item_id__in=item_ids, active=True
    ).order_by("internal_id", "id"):
        variants_by_item.setdefault(str(variant.item_id), []).append(variant)
    prefs_by_item = {}
    if include_size_preferences:
        for pref in SizePreference.objects.filter(
            organization_id=organization_id, recipient=recipient, item_id__in=item_ids, active=True
        ).select_related("preferred_variant"):
            prefs_by_item[str(pref.item_id)] = pref
    exceptions_by_line = {}
    for exc in IssuanceException.objects.filter(
        organization_id=organization_id,
        recipient=recipient,
        template_line__in=lines,
        active=True,
    ).order_by("id"):
        if exc.expires_on is not None and exc.expires_on < today:
            continue
        exceptions_by_line.setdefault(str(exc.template_line_id), []).append(exc)
    assignments = list(
        PropertyAssignment.objects.filter(
            organization_id=organization_id, recipient=recipient
        ).select_related("asset", "item", "variant")
    )
    results = []
    for line in lines:
        line_excs = tuple(exceptions_by_line.get(str(line.pk), ()))
        extra_qty = sum(
            exc.extra_quantity or 0 for exc in line_excs if exc.exception_type == "EXTRA_QUANTITY"
        )
        waived = any(exc.exception_type == "WAIVE_REQUIRED" for exc in line_excs)
        early_replacement = any(exc.exception_type == "EARLY_REPLACEMENT" for exc in line_excs)
        counted = _counted_quantity_for_line(
            line, assignments, today=today, early_replacement=early_replacement
        )
        effective_limit = line.quantity_limit + extra_qty
        remaining = max(0, effective_limit - counted)
        if waived:
            status = "WAIVED"
        elif not line.required:
            status = "COMPLIANT" if counted >= 1 else "OPTIONAL"
        elif counted >= line.quantity_limit:
            status = "COMPLIANT"
        elif counted > 0:
            status = "PARTIAL"
        else:
            status = "MISSING"
        pref = prefs_by_item.get(str(line.item_id)) if include_size_preferences else None
        suggested_variant = line.variant
        if suggested_variant is None and pref is not None:
            if pref.preferred_variant is not None and pref.preferred_variant.active:
                suggested_variant = pref.preferred_variant
            elif pref.size_label:
                suggested_variant = _match_variant_from_size(
                    variants_by_item.get(str(line.item_id), ()), pref.size_label
                )
        policy_override = (
            (
                line.return_policy,
                line.return_policy_days,
                f"Issuance template: {line.template.name}",
            )
            if line.return_policy != "INHERIT"
            else None
        )
        results.append(
            LineEvaluation(
                template=line.template,
                line=line,
                suggested_variant=suggested_variant,
                size_preference=pref,
                counted_issued=counted,
                effective_limit=effective_limit,
                remaining=remaining,
                waived=waived,
                early_replacement=early_replacement,
                status=status,
                exceptions=line_excs,
                return_policy_override=policy_override,
            )
        )
    return results


def compliance_summary(organization_id, *, today=None):
    """Per-recipient entitlement compliance across active recipients (PROP-13)."""
    today = today or date.today()
    recipients = list(
        Recipient.objects.filter(organization_id=organization_id, active=True).order_by(
            "name", "id"
        )
    )
    rows = []
    for recipient in recipients:
        evals = recipient_entitlements(
            organization_id, recipient, today=today, include_size_preferences=False
        )
        if not evals:
            continue
        required_lines = [e for e in evals if e.line.required]
        missing = sum(1 for e in required_lines if e.status == "MISSING")
        partial = sum(1 for e in required_lines if e.status == "PARTIAL")
        compliant = sum(1 for e in required_lines if e.status in ("COMPLIANT", "WAIVED"))
        rows.append(
            {
                "recipient": recipient,
                "evaluations": evals,
                "required_count": len(required_lines),
                "missing_count": missing,
                "partial_count": partial,
                "compliant_count": compliant,
                "is_compliant": missing == 0 and partial == 0,
            }
        )
    return rows


def anticipated_entitlement_demand(organization_id, *, today=None):
    """Aggregate unmet required entitlement quantities by (item, variant) for replenishment
    suggestions (PROP-13, RPL-3)."""
    today = today or date.today()
    recipients = list(
        Recipient.objects.filter(organization_id=organization_id, active=True).order_by("id")
    )
    demand = {}
    for recipient in recipients:
        evals = recipient_entitlements(
            organization_id, recipient, today=today, include_size_preferences=True
        )
        for ev in evals:
            if not ev.line.required or ev.waived or ev.remaining <= 0:
                continue
            item = ev.line.item
            if item.kind != "INVENTORY" or item.tracking_mode == "INDIVIDUAL":
                continue
            variant = ev.suggested_variant or ev.line.variant
            key = (str(item.pk), str(variant.pk) if variant else None)
            if key not in demand:
                demand[key] = {"item": item, "variant": variant, "quantity": 0}
            demand[key]["quantity"] += ev.remaining
    return list(demand.values())
