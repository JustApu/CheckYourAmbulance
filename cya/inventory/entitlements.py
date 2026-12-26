"""Issuance policies and entitlements (SPEC 10.13 PROP-13, PROP-6, 10.5 IAZ-2, IAZ-5, 10.11 RPL-3;
issue #618).

**Setting up** (*inventory settings* at the agency root). An eligibility group is a list of
recipients and has nothing to do with security roles; seeing or changing who is in it also needs
*directory* (PROP-4). A template lists items a group, or everyone in the agency, should have
(required) or may have (optional). Both are saved as whole new versions.

**Deciding for one person** (*property* anywhere). An exception allows more, waives a required
item or allows an early replacement, with a reason, until it ends or is revoked. A size preference
is seen and set only by a property manager and by the person themselves.

**Reading.** ``entitlements_of`` compares what a recipient has with the templates that apply. It
counts only property at places where the viewer has *property*, so a manager of one station learns
nothing about another's (IAZ-5). An issue older than a line's replacement interval is still
something they have, but no longer counts against the limit, so they may have a replacement.

**Nothing here issues, buys or recovers anything.** The result is a suggestion; assigning property
stays its own command.
"""

import datetime
from dataclasses import dataclass, field

from cya.accounts.fields import new_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import assignment as assignments
from cya.inventory import property as assets
from cya.inventory import stock
from cya.inventory.incidents import home_of
from cya.inventory.models import (
    ISSUANCE_EXCEPTION_KINDS,
    ISSUANCE_RETURN_POLICIES,
    MAX_ISSUANCE_LINES,
    MAX_ISSUANCE_NAME,
    MAX_ISSUANCE_QUANTITY,
    MAX_ISSUANCE_TEXT,
    MAX_REPLACEMENT_DAYS,
    MAX_RETURN_POLICY_DAYS,
    MAX_SIZE_TEXT,
    CatalogItem,
    CatalogVariant,
    EligibilityGroup,
    EligibilityMembership,
    IssuanceException,
    IssuanceTemplate,
    IssuanceTemplateLine,
    PropertyAssignment,
    PropertyAssignmentEvent,
    Recipient,
    SizePreference,
)

GROUP_SET = "ELIGIBILITY_GROUP_SET"
MEMBER_SET = "ELIGIBILITY_MEMBER_SET"
TEMPLATE_SET = "ISSUANCE_TEMPLATE_SET"
EXCEPTION_GRANT = "ISSUANCE_EXCEPTION_GRANT"
EXCEPTION_REVOKE = "ISSUANCE_EXCEPTION_REVOKE"
SIZE_SET = "SIZE_PREFERENCE_SET"
PROPERTY_MODES = ("RETURNABLE", "INDIVIDUAL")


# Validation -----------------------------------------------------------------------------------


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_ISSUANCE_NAME:
        raise CommandRefused("INVALID_NAME")
    return " ".join(value.split())


def _description(value):
    if not isinstance(value, str) or len(value) > MAX_ISSUANCE_TEXT:
        raise CommandRefused("INVALID_DESCRIPTION")
    return value.strip()


def _reason(value):
    if not isinstance(value, str) or len(value) > MAX_ISSUANCE_TEXT or not value.strip():
        raise CommandRefused("REASON_REQUIRED")
    return value.strip()


def _whole(value, maximum, code, *, minimum=1):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise CommandRefused(code)
    return value


def _flag(value, code):
    if not isinstance(value, bool):
        raise CommandRefused(code)
    return value


def _day(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.date.fromisoformat(value.strip())
    except (AttributeError, ValueError):
        raise CommandRefused("INVALID_ENDS_ON") from None


@dataclass(frozen=True)
class LineSpec:
    """One line of a template as its author gives it."""

    item_id: str
    required: bool
    quantity: int
    variant_id: str | None = None
    replacement_days: int | None = None
    return_policy: str | None = None
    return_days: int | None = None

    def as_dict(self):
        return dict(self.__dict__)


def _check_line(line):
    item_id = assignments._id(line.item_id, "ITEM_NOT_FOUND")
    if item_id is None:
        raise CommandRefused("ITEM_NOT_FOUND")
    _flag(line.required, "INVALID_LINE")
    _whole(line.quantity, MAX_ISSUANCE_QUANTITY, "INVALID_QUANTITY")
    if line.replacement_days is not None:
        _whole(line.replacement_days, MAX_REPLACEMENT_DAYS, "INVALID_REPLACEMENT")
    if line.return_policy == "DAYS":
        _whole(line.return_days, MAX_RETURN_POLICY_DAYS, "INVALID_RETURN_POLICY")
    elif line.return_days is not None or (
        line.return_policy is not None and line.return_policy not in ISSUANCE_RETURN_POLICIES
    ):
        raise CommandRefused("INVALID_RETURN_POLICY")
    return LineSpec(
        **{
            **line.as_dict(),
            "item_id": str(item_id),
            "variant_id": _text_id(line.variant_id, "VARIANT_NOT_FOUND"),
        }
    )


def _text_id(value, code):
    found = assignments._id(value, code)
    return None if found is None else str(found)


def _subject(org_id, item_id, variant_id):
    """The item and variant a line or preference names: property only, and its own variant."""
    item = CatalogItem.objects.filter(organization_id=org_id, pk=item_id).first()
    if item is None:
        raise CommandRefused("ITEM_NOT_FOUND")
    if item.kind != "INVENTORY" or item.tracking_mode not in PROPERTY_MODES:
        raise CommandRefused("ITEM_NOT_ASSIGNABLE")
    variant = None
    if variant_id is not None:
        variant = CatalogVariant.objects.filter(
            organization_id=org_id, pk=variant_id, item=item
        ).first()
        if variant is None:
            raise CommandRefused("VARIANT_NOT_FOUND")
    return item, variant


# Permission -----------------------------------------------------------------------------------


def _require_settings(actor):
    if not stock.allowed_at_root(actor.user, "inventory_settings"):
        raise CommandDenied(actor)


def _require_directory(actor):
    """Who is in a group is the recipient directory's to show, not a setting (IAZ-2, PROP-4)."""
    if not stock.allowed_at_root(actor.user, "directory"):
        raise CommandDenied(actor)


def _require_property(actor):
    if not assets.Access(actor.user).anywhere("property"):
        raise CommandDenied(actor)


def is_self(user, recipient):
    return recipient.user_id is not None and str(recipient.user_id) == str(user.pk)


def may_see_sizes(user, recipient, access=None):
    """Property managers and the person themselves (PROP-13)."""
    return is_self(user, recipient) or (access or assets.Access(user)).anywhere("property")


# State ----------------------------------------------------------------------------------------


def _newest(model, org_id):
    """``{key: newest version}`` of every group or template of an agency."""
    found = {}
    for row in model.objects.filter(organization_id=org_id).order_by("revision"):
        found[row.key] = row
    return found


def groups_of(org_id):
    return _newest(EligibilityGroup, org_id)


def templates_of(org_id):
    return _newest(IssuanceTemplate, org_id)


def memberships(org_id, *, group_id=None, recipient_id=None):
    """``{(group key, recipient id): newest membership change}``."""
    rows = EligibilityMembership.objects.filter(organization_id=org_id)
    if group_id is not None:
        rows = rows.filter(group_id=group_id)
    if recipient_id is not None:
        rows = rows.filter(recipient_id=recipient_id)
    return {
        (str(row.group_id), str(row.recipient_id)): row
        for row in rows.select_related("recipient").order_by("sequence")
    }


# Writing --------------------------------------------------------------------------------------


def _signed(receipt, actor):
    return {
        "organization_id": str(receipt.organization_id),
        "command": receipt,
        "actor_user": actor.user,
        "actor_roles_at_time": list(actor.roles),
        "actor_custom_roles_at_time": sorted(current_custom_role_ids(actor.user)),
        "recorded_at": receipt.recorded_at,
    }


def _plan(target_type, target_id, apply, values, **response):
    return Plan(
        response_body=response,
        apply=apply,
        target_type=target_type,
        target_id=target_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def _current(found, key, revision, code):
    """The version a change starts from: None for something new (``revision`` 0)."""
    if key is None:
        if revision != 0:
            raise CommandRefused("INVALID_REVISION")
        return None
    latest = found.get(key)
    if latest is None:
        raise CommandRefused(code)
    if latest.revision != revision:
        raise CommandRefused("STALE_REVISION")
    return latest


def _require_free_name(found, key, name, active):
    """No two active groups, or templates, share a name, whatever its case."""
    if active and any(
        row.active and other != key and row.name.casefold() == name.casefold()
        for other, row in found.items()
    ):
        raise CommandRefused("NAME_IN_USE")


def set_group(*, revision, name, description="", active=True, group_id=None, **context):
    """Create an eligibility group, or save its next version."""
    org_id = context["organization_id"]
    version_id = new_id()
    request = {
        "group_id": group_id,
        "revision": revision,
        "name": name,
        "description": description,
        "active": active,
    }

    def build(actor):
        _require_settings(actor)
        key = _text_id(group_id, "GROUP_NOT_FOUND")
        _whole(revision, 2**31 - 2, "INVALID_REVISION", minimum=0)
        values = {
            "name": _name(name),
            "description": _description(description),
            "active": _flag(active, "INVALID_ACTIVE_STATE"),
        }

        def apply(receipt, current):
            assets._lock(org_id)
            _require_settings(current)
            found = groups_of(org_id)
            latest = _current(found, key, revision, "GROUP_NOT_FOUND")
            _require_free_name(found, key, values["name"], values["active"])
            if latest and all(getattr(latest, column) == new for column, new in values.items()):
                raise CommandRefused("NO_CHANGE")
            EligibilityGroup.objects.create(
                id=version_id,
                series_id=key,
                revision=revision + 1,
                **values,
                **_signed(receipt, current),
            )

        target = key or version_id
        return _plan(
            "ELIGIBILITY_GROUP", target, apply, values, group_id=target, version_id=version_id
        )

    return assignments._run(context, GROUP_SET, request, build)


def set_member(*, group_id, recipient_id, member, **context):
    """Add a recipient to a group or take them out."""
    org_id = context["organization_id"]
    row_id = new_id()
    request = {"group_id": group_id, "recipient_id": recipient_id, "member": member}

    def build(actor):
        _require_settings(actor)
        _require_directory(actor)
        key = _text_id(group_id, "GROUP_NOT_FOUND")
        person = _text_id(recipient_id, "RECIPIENT_NOT_FOUND")
        _flag(member, "INVALID_MEMBER")

        def apply(receipt, current):
            assets._lock(org_id)
            _require_settings(current)
            _require_directory(current)
            group = groups_of(org_id).get(key)
            if group is None:
                raise CommandRefused("GROUP_NOT_FOUND")
            recipient = Recipient.objects.filter(organization_id=org_id, pk=person).first()
            if recipient is None:
                raise CommandRefused("RECIPIENT_NOT_FOUND")
            if member and not group.active:
                raise CommandRefused("GROUP_INACTIVE")
            if member and not recipient.active:
                raise CommandRefused("RECIPIENT_INACTIVE")
            latest = memberships(org_id, group_id=key, recipient_id=person).get((key, person))
            if (latest.member if latest else False) == member:
                raise CommandRefused("NO_CHANGE")
            EligibilityMembership.objects.create(
                id=row_id,
                group_id=key,
                recipient=recipient,
                sequence=(latest.sequence if latest else 0) + 1,
                member=member,
                **_signed(receipt, current),
            )

        return _plan(
            "ELIGIBILITY_GROUP",
            key,
            apply,
            {"recipient_id": person, "member": member},
            membership_id=row_id,
        )

    return assignments._run(context, MEMBER_SET, request, build)


def lines_as_specs(template):
    """A template version's lines, as they would be given to ``set_template`` again."""
    return [
        LineSpec(
            item_id=str(row.item_id),
            variant_id=None if row.variant_id is None else str(row.variant_id),
            required=row.required,
            quantity=row.quantity,
            replacement_days=row.replacement_days,
            return_policy=row.return_policy,
            return_days=row.return_days,
        )
        for row in template.lines.order_by("line_number")
    ]


def set_template(
    *,
    revision,
    name,
    lines,
    description="",
    group_id=None,
    active=True,
    template_id=None,
    **context,
):
    """Create an issuance template, or save its next version with all of its lines."""
    org_id = context["organization_id"]
    version_id = new_id()
    request = {
        "template_id": template_id,
        "revision": revision,
        "name": name,
        "description": description,
        "group_id": group_id,
        "active": active,
        "lines": [line.as_dict() for line in lines],
    }

    def build(actor):
        _require_settings(actor)
        key = _text_id(template_id, "TEMPLATE_NOT_FOUND")
        _whole(revision, 2**31 - 2, "INVALID_REVISION", minimum=0)
        group = _text_id(group_id, "GROUP_NOT_FOUND")
        values = {
            "name": _name(name),
            "description": _description(description),
            "active": _flag(active, "INVALID_ACTIVE_STATE"),
        }
        if len(lines) > MAX_ISSUANCE_LINES:
            raise CommandRefused("TOO_MANY_LINES")
        checked = [_check_line(line) for line in lines]
        # An item may be listed once as a whole, or once for each of several variants, so that no
        # assignment counts for two lines of one template.
        named = [(line.item_id, line.variant_id) for line in checked]
        whole = {item for item, variant in named if variant is None}
        if len(set(named)) != len(named) or any(
            item in whole and variant is not None for item, variant in named
        ):
            raise CommandRefused("ITEM_LISTED_TWICE")

        def apply(receipt, current):
            assets._lock(org_id)
            _require_settings(current)
            found = templates_of(org_id)
            latest = _current(found, key, revision, "TEMPLATE_NOT_FOUND")
            _require_free_name(found, key, values["name"], values["active"])
            if group is not None:
                chosen = groups_of(org_id).get(group)
                if chosen is None:
                    raise CommandRefused("GROUP_NOT_FOUND")
                kept = latest is not None and str(latest.group_id) == group
                if not chosen.active and not kept:
                    raise CommandRefused("GROUP_INACTIVE")
            if (
                latest
                and all(getattr(latest, column) == new for column, new in values.items())
                and (None if latest.group_id is None else str(latest.group_id)) == group
                and lines_as_specs(latest) == checked
            ):
                raise CommandRefused("NO_CHANGE")
            subjects = [_subject(org_id, line.item_id, line.variant_id) for line in checked]
            signed = _signed(receipt, current)
            template = IssuanceTemplate.objects.create(
                id=version_id,
                series_id=key,
                revision=revision + 1,
                group_id=group,
                **values,
                **signed,
            )
            for number, (line, (item, variant)) in enumerate(
                zip(checked, subjects, strict=True), start=1
            ):
                IssuanceTemplateLine.objects.create(
                    template=template,
                    line_number=number,
                    item=item,
                    variant=variant,
                    required=line.required,
                    quantity=line.quantity,
                    replacement_days=line.replacement_days,
                    return_policy=line.return_policy,
                    return_days=line.return_days,
                    **signed,
                )

        target = key or version_id
        return _plan(
            "ISSUANCE_TEMPLATE",
            target,
            apply,
            {**values, "group_id": group, "lines": [line.as_dict() for line in checked]},
            template_id=target,
            version_id=version_id,
        )

    return assignments._run(context, TEMPLATE_SET, request, build)


def grant_exception(
    *,
    recipient_id,
    template_id,
    item_id,
    kind,
    reason,
    variant_id=None,
    quantity=None,
    ends_on=None,
    **context,
):
    """Allow one recipient something else than a template's line says."""
    org_id = context["organization_id"]
    exception_id = new_id()
    request = {
        "recipient_id": recipient_id,
        "template_id": template_id,
        "item_id": item_id,
        "variant_id": variant_id,
        "kind": kind,
        "quantity": quantity,
        "ends_on": None if ends_on is None else str(ends_on),
        "reason": reason,
    }

    def build(actor):
        _require_property(actor)
        person = _text_id(recipient_id, "RECIPIENT_NOT_FOUND")
        key = _text_id(template_id, "TEMPLATE_NOT_FOUND")
        item = _text_id(item_id, "LINE_NOT_FOUND")
        variant = _text_id(variant_id, "LINE_NOT_FOUND")
        if kind not in ISSUANCE_EXCEPTION_KINDS:
            raise CommandRefused("INVALID_KIND")
        if kind == "EXTRA":
            _whole(quantity, MAX_ISSUANCE_QUANTITY, "INVALID_QUANTITY")
        elif quantity is not None:
            raise CommandRefused("INVALID_QUANTITY")
        last_day = _day(ends_on)
        text = _reason(reason)

        def apply(receipt, current):
            assets._lock(org_id)
            _require_property(current)
            recipient = (
                Recipient.objects.filter(organization_id=org_id, pk=person)
                .select_related("organization")
                .first()
            )
            if recipient is None:
                raise CommandRefused("RECIPIENT_NOT_FOUND")
            template = templates_of(org_id).get(key)
            if template is None or not template.active:
                raise CommandRefused("TEMPLATE_NOT_FOUND")
            line = template.lines.filter(item_id=item, variant_id=variant).first()
            if line is None:
                raise CommandRefused("LINE_NOT_FOUND")
            if kind == "WAIVED" and not line.required:
                raise CommandRefused("LINE_OPTIONAL")
            if kind == "EARLY" and line.replacement_days is None:
                raise CommandRefused("NO_REPLACEMENT_INTERVAL")
            today = stock.agency_today(recipient.organization, receipt.recorded_at)
            if last_day is not None and last_day < today:
                raise CommandRefused("INVALID_ENDS_ON")
            IssuanceException.objects.create(
                id=exception_id,
                recipient=recipient,
                template_id=key,
                item_id=item,
                variant_id=variant,
                kind=kind,
                quantity=quantity,
                ends_on=last_day,
                reason=text,
                **_signed(receipt, current),
            )

        return _plan(
            "ISSUANCE_EXCEPTION",
            exception_id,
            apply,
            {**request, "reason": text},
            exception_id=exception_id,
            row_id=exception_id,
        )

    return assignments._run(context, EXCEPTION_GRANT, request, build)


def revoke_exception(*, exception_id, reason, **context):
    """End an exception. Both rows stay."""
    org_id = context["organization_id"]
    row_id = new_id()
    request = {"exception_id": exception_id, "reason": reason}

    def build(actor):
        _require_property(actor)
        granted = _text_id(exception_id, "EXCEPTION_NOT_FOUND")
        text = _reason(reason)

        def apply(receipt, current):
            assets._lock(org_id)
            _require_property(current)
            row = IssuanceException.objects.filter(
                organization_id=org_id, pk=granted, grant__isnull=True
            ).first()
            if row is None:
                raise CommandRefused("EXCEPTION_NOT_FOUND")
            if IssuanceException.objects.filter(grant=row).exists():
                raise CommandRefused("EXCEPTION_REVOKED")
            IssuanceException.objects.create(
                id=row_id,
                grant=row,
                recipient_id=row.recipient_id,
                template_id=row.template_id,
                item_id=row.item_id,
                variant_id=row.variant_id,
                kind=row.kind,
                quantity=row.quantity,
                ends_on=row.ends_on,
                reason=text,
                **_signed(receipt, current),
            )

        return _plan(
            "ISSUANCE_EXCEPTION",
            granted,
            apply,
            {"revoked": True, "reason": text},
            exception_id=granted,
            row_id=row_id,
        )

    return assignments._run(context, EXCEPTION_REVOKE, request, build)


def set_size(*, recipient_id, item_id, revision, variant_id=None, size="", **context):
    """Set or clear (neither value) a recipient's size preference for an item."""
    org_id = context["organization_id"]
    preference_id = new_id()
    request = {
        "recipient_id": recipient_id,
        "item_id": item_id,
        "revision": revision,
        "variant_id": variant_id,
        "size": size,
    }

    def recipient_for(actor):
        person = _text_id(recipient_id, "RECIPIENT_NOT_FOUND")
        recipient = Recipient.objects.filter(organization_id=org_id, pk=person).first()
        if recipient is None:
            # Someone who may not see sizes is refused the same way for any id.
            _require_property(actor)
            raise CommandRefused("RECIPIENT_NOT_FOUND")
        if not may_see_sizes(actor.user, recipient):
            raise CommandDenied(actor)
        return recipient

    def build(actor):
        recipient = recipient_for(actor)
        _whole(revision, 2**31 - 2, "INVALID_REVISION", minimum=0)
        item = _text_id(item_id, "ITEM_NOT_FOUND")
        if item is None:
            raise CommandRefused("ITEM_NOT_FOUND")
        variant = _text_id(variant_id, "VARIANT_NOT_FOUND")
        if not isinstance(size, str) or len(size) > MAX_SIZE_TEXT:
            raise CommandRefused("INVALID_SIZE")
        text = " ".join(size.split())
        if variant is not None and text:
            raise CommandRefused("INVALID_SIZE")
        existing = SizePreference.objects.filter(
            organization_id=org_id, recipient=recipient, item_id=item
        ).first()
        target = preference_id if existing is None else str(existing.pk)

        def apply(receipt, current):
            assets._lock(org_id)
            person = recipient_for(current)
            _subject(org_id, item, variant)
            row = SizePreference.objects.filter(
                organization_id=org_id, recipient=person, item_id=item
            ).first()
            if (row.revision if row else 0) != revision:
                raise CommandRefused("STALE_REVISION")
            before = (
                (None if row is None or row.variant_id is None else str(row.variant_id)),
                (row.size if row else ""),
            )
            if before == (variant, text):
                raise CommandRefused("NO_CHANGE")
            values = {"variant_id": variant, "size": text, "updated_at": receipt.recorded_at}
            if row is None:
                SizePreference.objects.create(
                    id=target, organization_id=org_id, recipient=person, item_id=item, **values
                )
            else:
                SizePreference.objects.filter(pk=row.pk).update(revision=revision + 1, **values)

        return _plan(
            "SIZE_PREFERENCE",
            target,
            apply,
            # Who may read the audit trail is not who may see a size (PROP-13).
            {"item_id": item, "cleared": variant is None and not text},
            preference_id=target,
        )

    return assignments._run(context, SIZE_SET, request, build)


# Reading --------------------------------------------------------------------------------------


@dataclass
class Entitlement:
    """One template line for one recipient, against what they have."""

    template: IssuanceTemplate
    line: IssuanceTemplateLine
    has: int  # what they have now, returnable or permanently issued
    due: int  # how much of that may be replaced
    allowed: int  # the line's quantity and any extra
    waived: bool
    variant: CatalogVariant | None  # what to offer
    exceptions: list = field(default_factory=list)

    @property
    def suggested(self):
        """How many more to offer now: what is missing and what may be replaced."""
        return 0 if self.waived else max(0, self.allowed - (self.has - self.due))

    @property
    def missing(self):
        """How many of a required item they still need. Extra is allowed, not required."""
        if self.waived or not self.line.required:
            return 0
        return max(0, self.line.quantity - self.has)

    @property
    def status(self):
        if self.has - self.due > self.allowed:
            return "OVER"
        if self.missing:
            return "MISSING"
        if self.waived and self.has < self.line.quantity:
            return "WAIVED"
        if self.due and self.suggested:
            return "REPLACEMENT_DUE"
        return "MET" if self.has or self.line.required else "OPTIONAL"

    def terms(self, today):
        """The kind and return date the template asks for, or None to keep the default."""
        if self.line.return_policy is None:
            return None
        return assignments.default_terms((self.line.return_policy, self.line.return_days), today)


def _offer(line, preference, variants):
    """The variant to offer: the line's, the preferred one, or the only one matching the size."""
    if line.variant_id is not None:
        return line.variant
    if preference is None:
        return None
    active = [row for row in variants if row.active]
    if preference.variant_id is not None:
        return next((row for row in active if row.pk == preference.variant_id), None)
    wanted = preference.size.casefold()
    if not wanted:
        return None
    found = [
        row
        for row in active
        if row.internal_id.casefold() == wanted
        or any(str(value).strip().casefold() == wanted for value in row.attributes.values())
    ]
    return found[0] if len(found) == 1 else None


class Book:
    """Everything an agency's entitlements are worked out from, read once.

    ``access`` is the viewer's: only property at places where they have *property* is counted."""

    def __init__(self, org, access, *, recipient_ids=None, today=None):
        self.org_id = str(org.pk)
        self.org = org
        self.today = today or stock.agency_today(org)
        self.templates = [row for row in templates_of(self.org_id).values() if row.active]
        self.templates.sort(key=lambda row: (row.name.casefold(), row.key))
        groups = groups_of(self.org_id)
        self.members = {
            pair
            for pair, row in memberships(self.org_id).items()
            if row.member and pair[0] in groups and groups[pair[0]].active
        }
        self.lines = {}
        for line in (
            IssuanceTemplateLine.objects.filter(
                organization_id=self.org_id, template__in=[row.pk for row in self.templates]
            )
            .select_related("item", "variant")
            .order_by("line_number")
        ):
            self.lines.setdefault(line.template_id, []).append(line)
        items = {line.item_id for rows in self.lines.values() for line in rows}
        self.variants = {}
        for row in CatalogVariant.objects.filter(
            organization_id=self.org_id, item_id__in=items
        ).order_by("internal_id"):
            self.variants.setdefault(row.item_id, []).append(row)

        def of_people(rows):
            return rows if recipient_ids is None else rows.filter(recipient_id__in=recipient_ids)

        self.sizes = {
            (str(row.recipient_id), row.item_id): row
            for row in of_people(
                SizePreference.objects.filter(organization_id=self.org_id, item_id__in=items)
            )
        }
        self.exceptions = {}
        for row in of_people(
            IssuanceException.objects.filter(
                organization_id=self.org_id, grant__isnull=True, revocation__isnull=True
            )
        ).order_by("recorded_at", "id"):
            if row.ends_on is None or row.ends_on >= self.today:
                key = (str(row.recipient_id), str(row.template_id), row.item_id, row.variant_id)
                self.exceptions.setdefault(key, []).append(row)
        self.held = self._held(access, of_people, items)

    def _held(self, access, of_people, items):
        """``{(recipient, item): [(variant, quantity, instant issued)]}`` the viewer may count."""
        rows = [
            row
            for row in assignments.still_open(
                of_people(
                    PropertyAssignment.objects.filter(
                        organization_id=self.org_id, recipient__isnull=False
                    )
                )
            ).select_related("asset")
            if (row.asset.item_id if row.asset_id else row.item_id) in items
            and access.allows("property", home_of(assignment=row))
        ]
        first, latest = {}, {}
        for event in PropertyAssignmentEvent.objects.filter(
            organization_id=self.org_id, assignment__in=[row.pk for row in rows]
        ).order_by("sequence"):
            first.setdefault(event.assignment_id, event)
            latest[event.assignment_id] = event
        held = {}
        for row in rows:
            event = latest[row.pk]
            amount = (
                1
                if row.asset_id
                else (event.outstanding_quantity or 0) + (event.issued_quantity or 0)
            )
            subject = row.asset if row.asset_id else row
            held.setdefault((str(row.recipient_id), subject.item_id), []).append(
                (subject.variant_id, amount, first[row.pk].recorded_at)
            )
        return held

    def of(self, recipient):
        """The recipient's entitlements, template by template."""
        person = str(recipient.pk)
        found = []
        for template in self.templates:
            if not (
                is_member(recipient)
                if template.group_id is None
                else (str(template.group_id), person) in self.members
            ):
                continue
            for line in self.lines.get(template.pk, ()):
                exceptions = self.exceptions.get(
                    (person, template.key, line.item_id, line.variant_id), []
                )
                kinds = {row.kind for row in exceptions}
                # An early replacement is of what they had when it was allowed, not of the
                # replacement itself.
                early = max(
                    (row.recorded_at for row in exceptions if row.kind == "EARLY"), default=None
                )
                has = due = 0
                for variant_id, amount, issued_at in self.held.get((person, line.item_id), ()):
                    if line.variant_id is not None and variant_id != line.variant_id:
                        continue
                    has += amount
                    if line.replacement_days is not None and (
                        (early is not None and issued_at <= early)
                        or (self.today - stock.agency_today(self.org, issued_at)).days
                        >= line.replacement_days
                    ):
                        due += amount
                found.append(
                    Entitlement(
                        template=template,
                        line=line,
                        has=has,
                        due=due,
                        allowed=line.quantity
                        + sum(row.quantity for row in exceptions if row.kind == "EXTRA"),
                        waived="WAIVED" in kinds,
                        variant=_offer(
                            line,
                            self.sizes.get((person, line.item_id)),
                            self.variants.get(line.item_id, ()),
                        ),
                        exceptions=exceptions,
                    )
                )
        return found


def is_member(recipient):
    """Whether a template for everyone is for this recipient: a person of the agency. An outside
    person or an organization is issued by a template only through a group."""
    return recipient.kind == "PERSON" and not recipient.external


def _lines_for(org_id, recipient):
    """The lines of the active templates that apply to a recipient."""
    person = str(recipient.pk)
    groups = groups_of(org_id)
    members = {
        key
        for (key, _person), row in memberships(org_id, recipient_id=person).items()
        if row.member and groups[key].active
    }
    applying = [
        row.pk
        for row in templates_of(org_id).values()
        if row.active
        and (is_member(recipient) if row.group_id is None else str(row.group_id) in members)
    ]
    return IssuanceTemplateLine.objects.filter(organization_id=org_id, template__in=applying)


def items_for(org_id, recipient):
    """The items a recipient's templates list, which is all a person is asked sizes for."""
    return list({line.item for line in _lines_for(org_id, recipient).select_related("item")})


def return_policy_for(org_id, recipient, item_id, variant_id):
    """The return policy the recipient's templates give an item, as ``(policy, days)``, instead of
    the item's default (PROP-6, PROP-13). None when no template says, or when two disagree."""
    found = {
        (line.return_policy, line.return_days)
        for line in _lines_for(org_id, recipient).filter(
            item_id=item_id, return_policy__isnull=False
        )
        if line.variant_id is None or str(line.variant_id) == str(variant_id)
    }
    return found.pop() if len(found) == 1 else None


def entitlements_of(user, recipient, access=None):
    """What the templates say about one recipient, as ``user`` may see it."""
    access = access or assets.Access(user)
    return Book(recipient.organization, access, recipient_ids=[recipient.pk]).of(recipient)


@dataclass
class Demand:
    """What active recipients still need of one item or variant, against usable stock."""

    item: CatalogItem
    variant: CatalogVariant | None
    needed: int
    usable: int | None  # None for assets, which are not stock

    @property
    def short(self):
        return None if self.usable is None else max(0, self.needed - self.usable)


def may_see_demand(user):
    """Demand covers the whole agency's people and stock, so it needs both permissions there."""
    return stock.allowed_at_root(user, "property") and stock.allowed_at_root(user, "view_stock")


def _usable(org, item, variant, variants):
    """Usable stock of what is needed: of any variant when none is chosen yet. None for assets."""
    if item.tracking_mode == "INDIVIDUAL":
        return None
    targets = [variant.pk] if variant else [None, *(row.pk for row in variants)]
    return sum(stock.usable_quantity(org, item_id=item.pk, variant_id=pk) for pk in targets)


def anticipated_demand(user):
    """Required items active recipients lack or may replace (PROP-13, RPL-3). Two templates that
    ask for the same thing ask for it once: the larger need counts."""
    if not may_see_demand(user):
        return []
    org = user.organization
    book = Book(org, assets.Access(user))
    totals = {}
    for recipient in Recipient.objects.filter(organization=org, active=True):
        needs = {}
        for row in book.of(recipient):
            if not row.line.required or row.waived:
                continue
            amount = max(0, row.line.quantity - (row.has - row.due))
            key = (row.line.item, row.variant)
            needs[key] = max(needs.get(key, 0), amount)
        for key, amount in needs.items():
            totals[key] = totals.get(key, 0) + amount
    found = [
        Demand(
            item=item,
            variant=variant,
            needed=amount,
            usable=_usable(org, item, variant, book.variants.get(item.pk, ())),
        )
        for (item, variant), amount in totals.items()
        if amount > 0
    ]
    return sorted(found, key=lambda row: (row.item.name.casefold(), str(row.item.pk), row.needed))
