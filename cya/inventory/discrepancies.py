"""Inventory discrepancies (SPEC 10.10 DSC-1, DSC-2, IAZ-2; issue #589).

A discrepancy records a difference to be looked into:
- an overdraw (MOV-6, #590);
- a short or failed transfer receipt (MOV-8, #592);
- a count difference (CNT-4, #598, #599);
- an impossible reversal (LCR-2, #596);
- a property finding (PROP-11, #616).

Its status is open, investigating, resolved or dismissed; dismissing needs a reason. It may be
assigned to a person, carries notes, and links to its source transaction and to any correction.

**Not a deficiency (DSC-2).** It has no deadline and no escalation, and nothing here reads or
writes problems (deficiencies, section 8).

**Opening.** ``open_discrepancy`` is called by the command that finds the difference, inside that
command's own transaction, so the difference and the discrepancy are recorded together or not at
all. Its OPENED event is attributed to that command's receipt. There is no command to open one by
hand: every discrepancy has a source.

**Managing.** Changing the status, assigning, adding a note and linking a correction are audited
commands. Each needs *adjust* at the discrepancy's location (IAZ-2), holds the agency lock and
checks the revision, so concurrent changes cannot both apply. Each change appends an event with
the state after it. A resolved or dismissed discrepancy may be reopened (to open or investigating),
when a closing turns out to be wrong; the history keeps every step.

Viewing needs *view stock* at the location (IAZ-1); others are absent, not redacted (IAZ-5).
"""

import unicodedata

from cya.accounts.models import Organization, User
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, location_path, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    DISCREPANCY_KINDS,
    DISCREPANCY_STATUSES,
    MAX_DISCREPANCY_TEXT,
    MAX_LOT,
    InventoryDiscrepancy,
    InventoryDiscrepancyEvent,
    LedgerTransaction,
    StorageLocation,
)

CONTROL = "".join(chr(code) for code in (*range(0, 9), *range(11, 32), 127))
MAX_SUMMARY = 200
CLOSED = frozenset({"RESOLVED", "DISMISSED"})


def _text(value, *, limit, reason, multiline=True, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit:
        raise CommandRefused(reason)
    value = unicodedata.normalize("NFC", value.replace("\r\n", "\n").strip())
    if any(char in CONTROL for char in value) or (not multiline and "\n" in value):
        raise CommandRefused(reason)
    if required and not value:
        raise CommandRefused(reason)
    return value


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_REVISION")
    return value


def may(user, permission, location_id):
    """Whether ``user`` holds ``permission`` at the location (IAZ-1), from live grants."""
    if not user.active or not user.organization.active:
        return False
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles,
        permission=permission,
        location_path=location_path(location_id, organization_id=user.organization_id),
        entries=entries,
    ).allowed


def _write_event(receipt, actor, row, event_type, *, note="", correction=None):
    previous = (
        InventoryDiscrepancyEvent.objects.filter(discrepancy=row).order_by("-sequence").first()
    )
    return InventoryDiscrepancyEvent.objects.create(
        organization_id=row.organization_id,
        discrepancy=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        status=row.status,
        assignee=row.assignee,
        note=note,
        correction_transaction=correction,
        recorded_at=receipt.recorded_at,
    )


def open_discrepancy(
    receipt,
    current,
    *,
    kind,
    location,
    summary,
    item=None,
    variant=None,
    lot="",
    expiry=None,
    quantity=None,
    source_transaction=None,
    source_count_line=None,
    source_audit_finding=None,
):
    """Open a discrepancy inside the ``apply`` of the command that found the difference.

    ``current`` is that command's actor; ``quantity`` is the size of the difference in base units,
    when it has one. A discrepancy has at most one source: the transaction or, for a
    COUNT_DIFFERENCE (and only for one), the count line whose reconciliation found it (#599), or,
    for a PROPERTY_FINDING (and only for one), the audit finding whose audit's finish opened it
    (#616).
    Returns the new discrepancy. Raises ValueError for a caller's mistake: a discrepancy is never
    opened from user input directly.
    """
    if kind not in DISCREPANCY_KINDS:
        raise ValueError("unknown discrepancy kind")
    if quantity is not None and (isinstance(quantity, bool) or not isinstance(quantity, int)):
        raise ValueError("a discrepancy quantity is a whole number of base units")
    if quantity is not None and quantity <= 0:
        raise ValueError("a discrepancy quantity is positive")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > MAX_SUMMARY:
        raise ValueError("a discrepancy needs a summary of up to 200 characters")
    if not isinstance(lot, str) or len(lot) > MAX_LOT:
        raise ValueError("invalid lot")
    organization_id = location.organization_id
    for record in (item, variant, source_transaction, source_count_line, source_audit_finding):
        if record is not None and record.organization_id != organization_id:
            raise ValueError("a discrepancy stays in its agency")
    sources = (source_transaction, source_count_line, source_audit_finding)
    if sum(source is not None for source in sources) > 1:
        raise ValueError("a discrepancy has at most one source")
    if (kind == "PROPERTY_FINDING") != (source_audit_finding is not None):
        raise ValueError("a property finding, and only one, comes from its audit finding")
    if (kind == "COUNT_DIFFERENCE") != (source_count_line is not None):
        raise ValueError("a count difference, and only one, comes from its count line")
    if source_transaction is not None and source_transaction.command_id != receipt.pk:
        # The source command opens its own discrepancy (migration 0016 checks it too).
        raise ValueError("a discrepancy is opened by its source transaction's command")
    row = InventoryDiscrepancy.objects.create(
        organization_id=organization_id,
        kind=kind,
        location=location,
        item=item,
        variant=variant,
        lot=lot,
        expiry=expiry,
        quantity=quantity,
        summary=" ".join(summary.split()),
        source_transaction=source_transaction,
        source_count_line=source_count_line,
        source_audit_finding=source_audit_finding,
        opened_at=receipt.recorded_at,
    )
    history = _write_event(receipt, current, row, "OPENED")
    # IRP-1 (issue #602): in the source command's transaction, like the discrepancy itself.
    from cya.inventory import notices

    notices.discrepancy(receipt, row, history, event="inventory.discrepancy_opened")
    return row


def link_adjustment(receipt, current, row, adjustment):
    """Link a count adjustment to its line's open discrepancy inside the adjusting command's
    ``apply`` (CNT-4, DSC-1, #599); its status stays for people to decide. ``row`` is locked by
    the caller."""
    row.revision += 1
    row.save(update_fields=["revision"])
    _write_event(receipt, current, row, "CORRECTION_LINKED", correction=adjustment)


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


def _location_of(org_id, discrepancy_id):
    row = (
        InventoryDiscrepancy.objects.filter(organization_id=org_id, pk=discrepancy_id)
        .values("location_id")
        .first()
    )
    if row is None:
        raise CommandRefused("DISCREPANCY_NOT_FOUND")
    return row["location_id"]


def _require_adjust(actor, org_id, discrepancy_id):
    """DSC-1, IAZ-2: adjust at the discrepancy's location; the location never changes."""
    location_id = _location_of(org_id, discrepancy_id)
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=org_id, role_ids=roles)
    path = location_path(location_id, organization_id=org_id)
    if not resolve_access(
        role_ids=roles, permission="adjust", location_path=path, entries=entries
    ).allowed:
        raise CommandDenied(actor)


def _locked(org_id, discrepancy_id, expected):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryDiscrepancy.objects.select_for_update()
        .filter(organization_id=org_id, pk=discrepancy_id)
        .first()
    )
    if row is None:
        raise CommandRefused("DISCREPANCY_NOT_FOUND")
    if expected is not None and row.revision != expected:
        raise CommandRefused("STALE_REVISION")
    return row


def _plan(discrepancy_id, apply, values):
    return Plan(
        response_body={"discrepancy_id": discrepancy_id},
        apply=apply,
        target_type="INVENTORY_DISCREPANCY",
        target_id=discrepancy_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def set_discrepancy_status(*, discrepancy_id, revision, status, reason="", **context):
    """Move a discrepancy to another status; dismissing needs a reason (DSC-1).

    ``reason`` is kept with the change; for a dismissal it is also the discrepancy's dismissal
    reason, cleared again if it is reopened.
    """
    discrepancy_id = canonical_id(discrepancy_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        if status not in DISCREPANCY_STATUSES:
            raise CommandRefused("INVALID_DISCREPANCY_STATUS")
        why = _text(reason, limit=MAX_DISCREPANCY_TEXT, reason="INVALID_DISCREPANCY_REASON")
        if status == "DISMISSED" and not why:
            raise CommandRefused("DISMISSAL_REASON_REQUIRED")
        _require_adjust(actor, org_id, discrepancy_id)

        def apply(receipt, current):
            row = _locked(org_id, discrepancy_id, expected)
            if row.status == status:
                raise CommandRefused("NO_CHANGE")
            row.status = status
            row.dismissal_reason = why if status == "DISMISSED" else ""
            row.revision += 1
            row.save(update_fields=["status", "dismissal_reason", "revision"])
            _write_event(receipt, current, row, "STATUS_CHANGED", note=why)

        return _plan(discrepancy_id, apply, {"status": status})

    return _run(
        context,
        "INVENTORY_DISCREPANCY_SET_STATUS",
        {
            "discrepancy_id": discrepancy_id,
            "revision": revision,
            "status": status,
            "reason": reason,
        },
        build,
    )


def assign_discrepancy(*, discrepancy_id, revision, assignee_id, **context):
    """Assign a discrepancy to an active user of the agency, or clear it with None (DSC-1)."""
    discrepancy_id = canonical_id(discrepancy_id)
    if assignee_id is not None:
        assignee_id = canonical_id(assignee_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        _require_adjust(actor, org_id, discrepancy_id)

        def apply(receipt, current):
            row = _locked(org_id, discrepancy_id, expected)
            assignee = None
            if assignee_id is not None:
                assignee = User.objects.filter(
                    organization_id=org_id, pk=assignee_id, active=True
                ).first()
                if assignee is None:
                    raise CommandRefused("USER_NOT_FOUND")
            if row.assignee_id == (assignee.pk if assignee else None):
                raise CommandRefused("NO_CHANGE")
            row.assignee = assignee
            row.revision += 1
            row.save(update_fields=["assignee", "revision"])
            history = _write_event(receipt, current, row, "ASSIGNED")
            if assignee is not None:
                from cya.inventory import notices

                notices.discrepancy(receipt, row, history, event="inventory.discrepancy_assigned")

        return _plan(discrepancy_id, apply, {"assigned": assignee_id is not None})

    return _run(
        context,
        "INVENTORY_DISCREPANCY_ASSIGN",
        {"discrepancy_id": discrepancy_id, "revision": revision, "assignee_id": assignee_id},
        build,
    )


def add_discrepancy_note(*, discrepancy_id, note, **context):
    """Add a note; notes never change and need no revision, since they only append."""
    discrepancy_id = canonical_id(discrepancy_id)
    org_id = context["organization_id"]

    def build(actor):
        text = _text(
            note, limit=MAX_DISCREPANCY_TEXT, reason="INVALID_DISCREPANCY_NOTE", required=True
        )
        _require_adjust(actor, org_id, discrepancy_id)

        def apply(receipt, current):
            row = _locked(org_id, discrepancy_id, None)
            row.revision += 1
            row.save(update_fields=["revision"])
            _write_event(receipt, current, row, "NOTE_ADDED", note=text)

        return _plan(discrepancy_id, apply, {"note_added": True})

    return _run(
        context,
        "INVENTORY_DISCREPANCY_NOTE",
        {"discrepancy_id": discrepancy_id, "note": note},
        build,
    )


def link_discrepancy_correction(*, discrepancy_id, revision, transaction_id, **context):
    """Link a posted ledger transaction that corrects the difference (DSC-1, LCR-1).

    Linking records the relationship only; it changes no balance and no status. A
    ``PROPERTY_FINDING`` discrepancy takes no correction (``NOT_LINKABLE``).
    """
    discrepancy_id = canonical_id(discrepancy_id)
    transaction_id = canonical_id(transaction_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        _require_adjust(actor, org_id, discrepancy_id)

        def apply(receipt, current):
            row = _locked(org_id, discrepancy_id, expected)
            if row.kind == "PROPERTY_FINDING":
                # A property finding is reconciled through its audit (PROP-11, #616), never by a
                # stock ledger correction; the database refuses the link too.
                raise CommandRefused("NOT_LINKABLE")
            correction = LedgerTransaction.objects.filter(
                organization_id=org_id, pk=transaction_id
            ).first()
            if correction is None:
                raise CommandRefused("TRANSACTION_NOT_FOUND")
            if row.source_transaction_id == correction.pk:
                raise CommandRefused("CORRECTION_IS_SOURCE")
            if correction.corrects_id is None and correction.transaction_type != "COUNT_ADJUSTMENT":
                # Only an LCR-1 correction (#596) or a count adjustment (CNT-4, #599) is linked.
                raise CommandRefused("NOT_A_CORRECTION")
            if InventoryDiscrepancyEvent.objects.filter(
                discrepancy=row, correction_transaction=correction
            ).exists():
                raise CommandRefused("CORRECTION_ALREADY_LINKED")
            row.revision += 1
            row.save(update_fields=["revision"])
            _write_event(receipt, current, row, "CORRECTION_LINKED", correction=correction)

        return _plan(discrepancy_id, apply, {"correction_linked": True})

    return _run(
        context,
        "INVENTORY_DISCREPANCY_LINK_CORRECTION",
        {"discrepancy_id": discrepancy_id, "revision": revision, "transaction_id": transaction_id},
        build,
    )


def viewable_location_ids(user):
    """The locations where ``user`` may view stock (IAZ-1), from live grants."""
    if not user.active or not user.organization.active:
        return []
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    allowed = []
    for location_id in StorageLocation.objects.filter(
        organization_id=user.organization_id
    ).values_list("pk", flat=True):
        path = location_path(location_id, organization_id=user.organization_id)
        if resolve_access(
            role_ids=roles, permission="view_stock", location_path=path, entries=entries
        ).allowed:
            allowed.append(location_id)
    return allowed


def visible_discrepancies(user, *, statuses=None, show_archived=True):
    """Discrepancies at locations where ``user`` may view stock (IAZ-5), newest first."""
    rows = InventoryDiscrepancy.objects.filter(
        organization_id=user.organization_id, location_id__in=viewable_location_ids(user)
    )
    if statuses:
        rows = rows.filter(status__in=statuses)
    from cya.inventory import archive  # archive imports this module's neighbours

    rows = archive.hide(rows, user.organization_id, "DISCREPANCY", show_archived=show_archived)
    return rows.select_related("location", "item", "variant", "assignee").order_by(
        "-opened_at", "-id"
    )


def allowed_at_root(user, permission):
    """Whether ``user`` holds ``permission`` at the agency root, which covers every location."""
    from cya.inventory.access import current_entries, current_role_ids, resolve_access

    if not user.active or not user.organization.active:
        return False
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=(None,), entries=entries
    ).allowed
