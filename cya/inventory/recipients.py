"""Audited recipient-directory commands (SPEC 10.13 PROP-4, IAZ-2 directory; issue #612).

The recipient directory lists the people and organizations accountable property can be assigned
to: existing users, agency members who are not users, and outside individuals and organizations,
each with optional contact details. It is not a personnel or HR record, so an entry holds only a
name, its kind and optional email, phone and address.

Every command and page needs the agency-wide ``directory`` grant at the agency root (IAZ-2).
Recipients are never deleted: an inactive recipient keeps their history and, once property can be
assigned (issues #613 and later), their outstanding property and obligations; deactivating one
releases nothing (PROP-9). Each change appends a RecipientEvent with the complete post-change
record.

Duplicates (PROP-4):
- an entry for a user who already has one is refused (``USER_HAS_RECIPIENT``);
- an email already in the directory is refused (``RECIPIENT_EMAIL_EXISTS``);
- a likely duplicate by name (the same case-folded name) is flagged: adding it is refused with
  ``RECIPIENT_POSSIBLE_DUPLICATE`` unless the request confirms it is a different recipient.
The database repeats the first two as unique keys, so concurrent requests cannot both succeed.
"""

import unicodedata

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import RECIPIENT_KINDS, Recipient, RecipientEvent
from cya.inventory.suppliers import CONTROL, EMAIL, MAX_NAME_KEY, name_key

FIELDS = {
    # field: (limit, multi-line)
    "name": (200, False),
    "email": (254, False),
    "phone": (40, False),
    "address": (1000, True),
}
MAX_EMAIL_KEY = 254


def email_key(email):
    """The agency-unique key for an email: NFC-normalized and case-folded, compared byte for byte.

    Mailbox names are case-insensitive in practice, so *Pat@Example.org* and *pat@example.org* are
    one address. Empty means no email, stored as NULL so it may repeat.
    """
    if not email:
        return None
    return unicodedata.normalize("NFC", email).casefold()


def _values(values):
    if not isinstance(values, dict) or set(values) - {*FIELDS, "kind", "external"}:
        raise CommandRefused("INVALID_RECIPIENT")
    cleaned = {}
    for field, (limit, multiline) in FIELDS.items():
        value = values.get(field)
        if value is None:
            value = ""
        if not isinstance(value, str) or len(value) > limit:
            raise CommandRefused(f"INVALID_RECIPIENT_{field.upper()}")
        value = value.replace("\r\n", "\n").strip()
        if CONTROL.search(value) or (not multiline and "\n" in value):
            raise CommandRefused(f"INVALID_RECIPIENT_{field.upper()}")
        cleaned[field] = value
    cleaned["name"] = " ".join(cleaned["name"].split())
    if not cleaned["name"] or len(name_key(cleaned["name"])) > MAX_NAME_KEY:
        raise CommandRefused("INVALID_RECIPIENT_NAME")
    if cleaned["email"] and (
        not EMAIL.match(cleaned["email"]) or len(email_key(cleaned["email"])) > MAX_EMAIL_KEY
    ):
        raise CommandRefused("INVALID_RECIPIENT_EMAIL")
    kind, external = values.get("kind"), values.get("external")
    if kind not in RECIPIENT_KINDS or not isinstance(external, bool):
        raise CommandRefused("INVALID_RECIPIENT_KIND")
    cleaned["kind"], cleaned["external"] = kind, external
    return cleaned


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_REVISION")
    return value


def _require_directory(actor, context):
    org_id = context["organization_id"]
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=org_id, role_ids=roles)
    if not resolve_access(
        role_ids=roles, permission="directory", location_path=(None,), entries=entries
    ).allowed:
        raise CommandDenied(actor)


def _run(context, command_type, request, build):
    canonical_id(context["actor_id"])
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(context["organization_id"], context["actor_id"]),
        prepare=build,
    )


def snapshot(row):
    return {
        **{field: getattr(row, field) for field in (*FIELDS, "kind", "external", "active")},
        "user_id": str(row.user_id) if row.user_id else None,
        "revision": row.revision,
    }


def _write_event(receipt, actor, row, event_type):
    previous = RecipientEvent.objects.filter(recipient=row).order_by("-sequence").first()
    RecipientEvent.objects.create(
        organization_id=row.organization_id,
        recipient=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _locked(org_id, recipient_id):
    row = (
        Recipient.objects.select_for_update()
        .filter(organization_id=org_id, pk=recipient_id)
        .first()
    )
    if row is None:
        raise CommandRefused("RECIPIENT_NOT_FOUND")
    return row


def _member_user(org_id, user_id):
    """An active user of this agency who has no directory entry yet."""
    user = User.objects.filter(organization_id=org_id, pk=user_id, active=True).first()
    if user is None:
        raise CommandRefused("USER_NOT_FOUND")
    if Recipient.objects.filter(organization_id=org_id, user=user).exists():
        raise CommandRefused("USER_HAS_RECIPIENT")
    return user


def _email_taken(org_id, key, exclude=None):
    rows = Recipient.objects.filter(organization_id=org_id, email_key=key)
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    return key is not None and rows.exists()


def similar_recipients(organization_id, name, exclude=None):
    """Entries whose name matches ``name`` once case and spacing are ignored (PROP-4 flag)."""
    rows = Recipient.objects.filter(organization_id=organization_id, name_key=name_key(name))
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    return rows.order_by("name", "id")


def _plan(recipient_id, apply, values):
    return Plan(
        response_body={"recipient_id": recipient_id},
        apply=apply,
        target_type="RECIPIENT",
        target_id=recipient_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def create_recipient(*, values, user_id=None, confirm_similar=False, **context):
    """Add a recipient; with ``user_id``, an entry for that existing user of the agency."""
    if user_id is not None:
        canonical_id(user_id)
    org_id = context["organization_id"]
    recipient_id = new_id()

    def build(actor):
        _require_directory(actor, context)
        cleaned = _values(values)
        if not isinstance(confirm_similar, bool):
            raise CommandRefused("INVALID_RECIPIENT")
        if user_id is not None and (cleaned["kind"] != "PERSON" or cleaned["external"]):
            raise CommandRefused("INVALID_RECIPIENT_KIND")

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            user = _member_user(org_id, user_id) if user_id is not None else None
            key = email_key(cleaned["email"])
            if _email_taken(org_id, key):
                raise CommandRefused("RECIPIENT_EMAIL_EXISTS")
            if not confirm_similar and similar_recipients(org_id, cleaned["name"]).exists():
                raise CommandRefused("RECIPIENT_POSSIBLE_DUPLICATE")
            row = Recipient.objects.create(
                id=recipient_id,
                organization_id=org_id,
                user=user,
                name_key=name_key(cleaned["name"]),
                email_key=key,
                **cleaned,
            )
            _write_event(receipt, current, row, "CREATED")

        return _plan(
            recipient_id,
            apply,
            {"recipient_created": True, "for_user": user_id is not None},
        )

    return _run(
        context,
        "RECIPIENT_CREATE",
        {"values": values, "user_id": user_id, "confirm_similar": confirm_similar},
        build,
    )


def update_recipient(*, recipient_id, revision, values, **context):
    canonical_id(recipient_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_directory(actor, context)
        cleaned = _values(values)
        expected = _revision(revision)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked(org_id, recipient_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if all(getattr(row, field) == value for field, value in cleaned.items()):
                raise CommandRefused("NO_CHANGE")
            if row.user_id and (cleaned["kind"] != "PERSON" or cleaned["external"]):
                raise CommandRefused("INVALID_RECIPIENT_KIND")
            key = email_key(cleaned["email"])
            if _email_taken(org_id, key, exclude=row.pk):
                raise CommandRefused("RECIPIENT_EMAIL_EXISTS")
            for field, value in cleaned.items():
                setattr(row, field, value)
            row.name_key = name_key(cleaned["name"])
            row.email_key = key
            row.revision += 1
            row.save(update_fields=[*cleaned, "name_key", "email_key", "revision"])
            _write_event(receipt, current, row, "UPDATED")

        return _plan(recipient_id, apply, {"recipient_updated": True})

    return _run(
        context,
        "RECIPIENT_UPDATE",
        {"recipient_id": recipient_id, "revision": revision, "values": values},
        build,
    )


def set_recipient_active(*, recipient_id, revision, active, **context):
    """Deactivate or reactivate a recipient; history and property stay with them (PROP-4).
    Deactivating one who still has property to return starts its recovery (PROP-9)."""
    from cya.inventory import recovery

    canonical_id(recipient_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_directory(actor, context)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked(org_id, recipient_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.active == active:
                raise CommandRefused("NO_CHANGE")
            row.active = active
            row.revision += 1
            row.save(update_fields=["active", "revision"])
            _write_event(receipt, current, row, "REACTIVATED" if active else "DEACTIVATED")
            if not active:
                recovery.recipient_deactivated(receipt, current, row)

        return _plan(recipient_id, apply, {"active": active})

    return _run(
        context,
        "RECIPIENT_SET_ACTIVE",
        {"recipient_id": recipient_id, "revision": revision, "active": active},
        build,
    )


def link_recipient_user(*, recipient_id, revision, user_id, **context):
    """Link a member's entry to their user account, once (PROP-4); the link is never undone."""
    canonical_id(recipient_id)
    canonical_id(user_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_directory(actor, context)
        expected = _revision(revision)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked(org_id, recipient_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.user_id is not None:
                raise CommandRefused("RECIPIENT_ALREADY_LINKED")
            if row.kind != "PERSON" or row.external:
                raise CommandRefused("INVALID_RECIPIENT_KIND")
            row.user = _member_user(org_id, user_id)
            row.revision += 1
            row.save(update_fields=["user", "revision"])
            _write_event(receipt, current, row, "LINKED")

        return _plan(recipient_id, apply, {"user_linked": True})

    return _run(
        context,
        "RECIPIENT_LINK_USER",
        {"recipient_id": recipient_id, "revision": revision, "user_id": user_id},
        build,
    )
