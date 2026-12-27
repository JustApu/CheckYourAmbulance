"""Property assignment and default return policies (SPEC 10.13 PROP-5, PROP-6, IAZ-2, 10.7 CST-2,
CST-5; issue #613: individually tracked assets in part A, returnable quantities in part B).

**Assignment (PROP-5).** An asset is assigned to exactly one of a recipient, a vehicle, a storage
location or another asset. A vehicle is one of the agency's vehicles when it has Ambulance checks,
otherwise a name typed in (as a withdrawal's ambulance, MOV-4). An assignment is temporary (with an
expected return date), indefinite (returnable with no due date) or permanent (a permanent issue).
An asset has at most one open assignment: one not yet returned (``ASSET_ALREADY_ASSIGNED``; the
database refuses a second one again). The assignment row is written once and never changed; its
events record its history and carry its current terms:

- ``ASSIGNED`` (``assign``): the terms it was made on;
- ``RETURNED`` (``return_assignment``): the last event; nothing changes after it;
- ``CONVERTED`` (``convert_assignment``, with a reason): between returnable and permanent;
- ``POLICY_OVERRIDDEN`` (``override_policy``, with a reason): new terms for a returnable one.

**What an assignment changes on the asset (PROP-2, PROP-6).** Assigning to a recipient makes them
the custodian; returning clears the custodian only while that recipient still holds the asset. A
permanent issue (only to a recipient) records the asset's status as its *prior status* and sets
the asset permanently issued; returning it, or converting it back to returnable, restores exactly
that prior status. An assignment never changes the asset's physical location or responsible
party. The asset's own status command no longer sets or clears a permanent issue
(``PERMANENT_ISSUE_VIA_ASSIGNMENT``). The asset changes through its own history
(``property.record_event``), so the database binds each change to the assignment event of the same
command.

**Default return policies (PROP-6; owner decisions 2026-12-16 and 2026-12-17).** Catalog
management at the agency root sets the default return policy of a category (matched on its exact
text, so renaming a category leaves its policy behind) and of an item; an item's policy wins over
its category's. A policy is a number of days (the return is due that many days after assignment,
in the agency's time zone), indefinite, or never returned (assigning under it is a permanent
issue). Each change is a new version (``set_default_policy``); ``NONE`` removes a scope's own
default. An assignment records the policy in force when it was made. Choosing other terms than the
policy's default is an override, recorded on the assignment with a reason (``policy_overridden``).

**Permissions (IAZ-2).** Assignment commands need ``property`` at the asset's home location, and
assigning to another asset also at that asset's home. Policies need ``catalog`` at the agency
root. Each command runs under the agency row lock and checks a revision: the asset's for
``assign``, the assignment's (its latest event's sequence) otherwise.

**Returnable quantities (part B; PROP-5, CST-2, CST-5).** ``assign`` with ``item_id``,
``variant_id``, ``quantity`` (base units) and ``location_id`` (the source) instead of an asset
assigns a quantity of a returnable item: under the lock it takes usable stock first expiring
first, then first received first (MOV-2, LOT-4, ``allocation.suggest``) and posts it out of the
source location as one PROPERTY_ASSIGN transaction, one line per stock group, whose lines name
the assignment; the assignment keeps those layers (``costs.assignment_walk``). It needs property
at the source location, and has no revision (``revision`` is None). Each event records what is
*outstanding* (accountable) and what is *permanently issued* after it:

- ``return_assignment`` with a ``quantity`` (default: all of it) and a ``location_id`` (default:
  the source) posts one PROPERTY_RETURN transaction into that location, which needs property
  there. It takes outstanding stock first, then permanently issued stock (a voluntary return,
  PROP-6), each identity in the order the assignment took them, and brings back the same layers
  at their cost. A return of the last of it ends the assignment.
- ``convert_assignment`` with ``kind`` PERMANENT and a ``quantity`` (default: all outstanding) is
  a permanent issue: a posted, audited event that moves that quantity from outstanding to issued
  with no stock movement (CST-5); with a returnable kind it converts issued stock back under
  those terms. When nothing is left outstanding the assignment's kind is PERMANENT.
- ``override_policy`` changes the terms of what is outstanding.

Refusals: ``ITEM_NOT_RETURNABLE``, ``INVALID_QUANTITY``, ``INSUFFICIENT_STOCK`` (not that much
stock at the source), ``STOCK_NOT_USABLE`` (enough stock, but not enough of it usable: expired,
quarantined or in transit), ``TOO_MANY_STOCK_GROUPS`` (more than ``ledger.MAX_LINES`` groups),
``RETURN_EXCEEDS_OUTSTANDING`` and ``NOTHING_OUTSTANDING``. Write-off (#617) will take from the
same outstanding and issued quantities.
"""

import datetime

from django.db.models import Exists, OuterRef, Q, Sum

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import allocation, conditions, costs, ledger
from cya.inventory import property as assets
from cya.inventory.commands import authorizer
from cya.inventory.costs import MAX_REASON
from cya.inventory.models import (
    MAX_ASSIGNMENT_VEHICLE_TEXT,
    MAX_RETURN_POLICY_DAYS,
    PROPERTY_ASSIGNEE_KINDS,
    PROPERTY_ASSIGNMENT_KINDS,
    PROPERTY_RETURN_POLICY_SCOPES,
    PROPERTY_RETURN_POLICY_VALUES,
    CatalogItem,
    PropertyAsset,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyReturnPolicy,
    StockBalance,
    StorageLocation,
)

ASSIGN = "PROPERTY_ASSIGNMENT_ASSIGN"
RETURN = "PROPERTY_ASSIGNMENT_RETURN"
CONVERT = "PROPERTY_ASSIGNMENT_CONVERT"
OVERRIDE = "PROPERTY_ASSIGNMENT_OVERRIDE"
POLICY_SET = "PROPERTY_RETURN_POLICY_SET"
COMMAND_TYPES = (ASSIGN, RETURN, CONVERT, OVERRIDE, POLICY_SET)
RETURNABLE_KINDS = ("TEMPORARY", "INDEFINITE")
MAX_CATEGORY = 100
# The texts the asset's own history records for the status changes an assignment makes; the
# database requires a reason for them (PROP-6).
PERMANENT_ISSUE_TEXT = "Permanently issued by assignment"
PERMANENT_END_TEXT = "Permanent issue ended"


# Validation -----------------------------------------------------------------------------------


def _id(value, code):
    if value is None:
        return None
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(code) from None


def _kind(value, *, required):
    if value is None and not required:
        return None
    if value not in PROPERTY_ASSIGNMENT_KINDS:
        raise CommandRefused("INVALID_KIND")
    return value


def _date(value):
    """None, or a date given as a date or an ISO date string."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    if not isinstance(value, str):
        raise CommandRefused("INVALID_EXPECTED_RETURN")
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        raise CommandRefused("INVALID_EXPECTED_RETURN") from None


def _reason(value, *, required, code="REASON_REQUIRED"):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > MAX_REASON:
        raise CommandRefused("INVALID_REASON")
    value = value.strip()
    if required and not value:
        raise CommandRefused(code)
    return value


def _vehicle_text(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CommandRefused("INVALID_AMBULANCE_NAME")
    value = " ".join(value.split())
    if len(value) > MAX_ASSIGNMENT_VEHICLE_TEXT or assets.CONTROL.search(value):
        raise CommandRefused("INVALID_AMBULANCE_NAME")
    return value


def _category(value):
    """A category's exact text: one line, without surrounding spaces (as the catalog keeps it)."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or value != value.strip()
        or len(value) > MAX_CATEGORY
        or assets.CONTROL.search(value)
    ):
        raise CommandRefused("INVALID_CATEGORY")
    return value


def _quantity(value, *, required=True):
    """A whole base quantity of at least one, or None when it may be left out."""
    if value is None and not required:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= allocation.MAX_QUANTITY
    ):
        raise CommandRefused("INVALID_QUANTITY")
    return value


def _terms(kind, expected, today):
    """Check a kind and its expected return date together."""
    if kind == "TEMPORARY":
        if expected is None:
            raise CommandRefused("EXPECTED_RETURN_REQUIRED")
        if expected < today:
            raise CommandRefused("EXPECTED_RETURN_IN_PAST")
    elif expected is not None:
        raise CommandRefused("EXPECTED_RETURN_NOT_ALLOWED")
    return kind, expected


# Policies -------------------------------------------------------------------------------------


def _latest_policy(org_id, *, item_id=None, category=None):
    rows = PropertyReturnPolicy.objects.filter(organization_id=org_id)
    if item_id is not None:
        rows = rows.filter(scope="ITEM", item_id=item_id)
    else:
        # The column's binary collation makes this an exact, case-sensitive match.
        rows = rows.filter(scope="CATEGORY", category=category)
    return rows.order_by("-revision").first()


def policy_for(org_id, item):
    """The default return policy in force for ``item``, as ``(policy, days)``, or None: the item's
    own, else its category's (matched on its exact text)."""
    own = _latest_policy(org_id, item_id=item.pk)
    if own is not None and own.policy != "NONE":
        return own.policy, own.days
    if item.category:
        shared = _latest_policy(org_id, category=item.category)
        if shared is not None and shared.policy != "NONE":
            return shared.policy, shared.days
    return None


def _default_policy(org_id, assignee, item, variant_id):
    """The default for a new assignment: an issuance template's for this recipient (PROP-13, issue
    #618), else the item's or its category's."""
    from cya.inventory import entitlements

    recipient = assignee["recipient"]
    if recipient is not None:
        found = entitlements.return_policy_for(org_id, recipient, item.pk, variant_id)
        if found is not None:
            return found
    return policy_for(org_id, item)


def default_terms(policy, today):
    """The kind and expected return date a policy gives an assignment made ``today``."""
    if policy is None:
        return None, None
    value, days = policy
    if value == "DAYS":
        return "TEMPORARY", today + datetime.timedelta(days=days)
    if value == "INDEFINITE":
        return "INDEFINITE", None
    return "PERMANENT", None


# Writing --------------------------------------------------------------------------------------


def snapshot(row):
    """The assignment's fixed record that each of its events repeats (AUD-1)."""

    def text(value):
        return None if value is None else str(value)

    return {
        "asset_id": text(row.asset_id),
        "item_id": text(row.item_id),
        "variant_id": text(row.variant_id),
        "quantity": row.quantity,
        "home_location_id": str(row.home_location_id),
        "assignee_kind": row.assignee_kind,
        "recipient_id": text(row.recipient_id),
        "vehicle_id": text(row.vehicle_id),
        "vehicle_text": row.vehicle_text,
        "location_id": text(row.location_id),
        "target_asset_id": text(row.target_asset_id),
        "return_policy": row.return_policy,
        "return_policy_days": row.return_policy_days,
    }


def _event(
    receipt,
    actor,
    assignment,
    event_type,
    *,
    kind,
    expected,
    overridden,
    prior,
    reason,
    quantity=None,
    outstanding=None,
    issued=None,
):
    from cya.inventory import confirmations, recovery

    previous = latest_event(assignment)
    row = PropertyAssignmentEvent.objects.create(
        organization_id=assignment.organization_id,
        assignment=assignment,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        kind=kind,
        expected_return_on=expected,
        policy_overridden=overridden,
        prior_status=prior,
        reason=reason,
        snapshot=snapshot(assignment),
        recorded_at=receipt.recorded_at,
        quantity=quantity,
        outstanding_quantity=outstanding,
        issued_quantity=issued,
    )
    # PROP-7, PROP-8 (issue #614): its requests open and close in the same command.
    confirmations.assignment_changed(receipt, actor, assignment, row)
    # PROP-9 (issue #615): so does its line on an open recovery's checklist.
    recovery.assignment_changed(receipt, actor, assignment, row)
    return row


def latest_event(assignment):
    return (
        PropertyAssignmentEvent.objects.filter(assignment=assignment).order_by("-sequence").first()
    )


def is_closed(event):
    """Whether an assignment's latest event ends it: an asset's return, or the return of the last
    of a quantity (nothing outstanding and nothing permanently issued)."""
    return event.event_type == "RETURNED" and not (
        event.outstanding_quantity or event.issued_quantity
    )


def still_open(rows):
    """``rows`` (assignments) without those a return has ended."""
    ending = PropertyAssignmentEvent.objects.filter(
        assignment=OuterRef("pk"), event_type="RETURNED"
    ).filter(Q(outstanding_quantity__isnull=True) | Q(outstanding_quantity=0, issued_quantity=0))
    return rows.filter(~Exists(ending))


def open_assignment(org_id, asset_id):
    """The asset's assignment that has not been returned, or None."""
    return (
        PropertyAssignment.objects.filter(organization_id=org_id, asset_id=asset_id)
        .exclude(events__event_type="RETURNED")
        .first()
    )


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


def _plan(assignment_id, asset_id, apply, values, transaction_id=None):
    # The database reads these: the assignment's rows and events name the assignment, the asset's
    # own events name the asset (cya_property_asset_evt_bi), and a quantity's ledger transaction
    # names the transaction (cya_ledger_txn_bi).
    body = {"assignment_id": assignment_id}
    if asset_id is not None:
        body["asset_id"] = asset_id
    if transaction_id is not None:
        body["transaction_id"] = transaction_id
    return Plan(
        response_body=body,
        apply=apply,
        target_type="PROPERTY_ASSIGNMENT",
        target_id=assignment_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def would_be_part_of_itself(org_id, asset_id, target_id):
    """Whether assigning ``asset_id`` to the asset ``target_id`` makes it part of itself (PROP-3).

    Everything that holds the target is reached through two kinds of link: the asset it is
    attached to (``parent``, PROP-3) and the asset it is assigned to by an open assignment. Both
    can meet in one chain, so this is a breadth-first walk that visits each asset once. It is
    bounded by the agency's asset count; a walk that exceeds it is treated as a cycle. Called
    under the agency lock, so no assignment or attachment changes meanwhile; the database checks
    it again (``cya_property_assignment_bi``)."""
    links = {}
    for pk, parent in PropertyAsset.objects.filter(
        organization_id=org_id, parent__isnull=False
    ).values_list("pk", "parent_id"):
        links.setdefault(str(pk), set()).add(str(parent))
    for pk, target in (
        PropertyAssignment.objects.filter(
            organization_id=org_id, asset__isnull=False, target_asset__isnull=False
        )
        .exclude(events__event_type="RETURNED")
        .values_list("asset_id", "target_asset_id")
    ):
        links.setdefault(str(pk), set()).add(str(target))
    bound = PropertyAsset.objects.filter(organization_id=org_id).count()
    subject = str(asset_id)
    seen, frontier, steps = set(), [str(target_id)], 0
    while frontier:
        current = frontier.pop()
        if current == subject:
            return True
        if current in seen:
            continue
        seen.add(current)
        steps += 1
        if steps > bound:
            return True
        frontier.extend(links.get(current, ()))
    return False


def _assignee(org_id, kind, assignee_id, vehicle_text, asset):
    """The assignee's fields, checked under the lock; ``asset`` is None for a quantity, which can
    never make an asset part of itself."""
    fields = {
        "recipient": None,
        "vehicle_id": None,
        "vehicle_text": "",
        "location": None,
        "target_asset": None,
    }
    if kind == "RECIPIENT":
        if assignee_id is None:
            raise CommandRefused("ASSIGNEE_REQUIRED")
        fields["recipient"] = assets._recipient(org_id, assignee_id)
    elif kind == "VEHICLE":
        from cya.inventory.withdrawals import vehicles_offered
        from cya.vehicle_checks.facade import vehicle_contexts

        if vehicles_offered(org_id):
            if vehicle_text:
                raise CommandRefused("ASSIGNEE_INVALID")
            if assignee_id is None:
                raise CommandRefused("VEHICLE_REQUIRED")
            vehicle = vehicle_contexts(org_id, [assignee_id]).get(str(assignee_id))
            if vehicle is None:
                raise CommandRefused("VEHICLE_NOT_FOUND")
            if not vehicle.active:
                raise CommandRefused("VEHICLE_INACTIVE")
            fields["vehicle_id"] = vehicle.pk
        else:
            if assignee_id is not None:
                raise CommandRefused("VEHICLE_NOT_OFFERED")
            if not vehicle_text:
                raise CommandRefused("AMBULANCE_NAME_REQUIRED")
            fields["vehicle_text"] = vehicle_text
    elif kind == "LOCATION":
        if assignee_id is None:
            raise CommandRefused("ASSIGNEE_REQUIRED")
        place = StorageLocation.objects.filter(organization_id=org_id, pk=assignee_id).first()
        if place is None or place.state != "ACTIVE":
            raise CommandRefused("LOCATION_INVALID")
        fields["location"] = place
    else:
        if assignee_id is None:
            raise CommandRefused("ASSIGNEE_REQUIRED")
        if asset is not None and str(assignee_id) == str(asset.pk):
            raise CommandRefused("ASSIGNEE_INVALID")
        target = (
            PropertyAsset.objects.filter(
                organization_id=org_id,
                pk=assignee_id,
                item__isnull=False,
                home_location__isnull=False,
            )
            .select_for_update()
            .first()
        )
        if target is None:
            raise CommandRefused("ASSIGNEE_ASSET_NOT_FOUND")
        if target.status in assets.CLOSED_STATUSES:
            raise CommandRefused("ASSIGNEE_ASSET_CLOSED")
        if asset is not None and would_be_part_of_itself(org_id, asset.pk, target.pk):
            raise CommandRefused("ASSIGNMENT_CYCLE")
        fields["target_asset"] = target
    if kind != "VEHICLE" and vehicle_text:
        raise CommandRefused("ASSIGNEE_INVALID")
    return fields


def _issue(receipt, actor, row, prior):
    """Make the asset permanently issued (PROP-6); its custodian is already the recipient."""
    if row.status != prior:
        raise CommandRefused("STALE_REVISION")
    row.status = "PERMANENTLY_ISSUED"
    assets._save(receipt, actor, row, ["status"], "STATUS_CHANGED", PERMANENT_ISSUE_TEXT)


def _end_issue(receipt, actor, row, prior, reason):
    """Restore the status the asset had before its permanent issue (PROP-6)."""
    if row.status == "PERMANENTLY_ISSUED" and prior is not None:
        row.status = prior
        assets._save(receipt, actor, row, ["status"], "STATUS_CHANGED", reason)


def _assignment_terms(policy, chosen_kind, chosen_expected, reason, today, assignee_kind):
    """The kind, expected return date and override flag of a new assignment (PROP-6)."""
    default_kind, default_expected = default_terms(policy, today)
    terms_kind = chosen_kind or default_kind
    if terms_kind is None:
        raise CommandRefused("KIND_REQUIRED")
    terms_expected = chosen_expected
    if terms_expected is None and terms_kind == "TEMPORARY" and default_kind == "TEMPORARY":
        terms_expected = default_expected
    _terms(terms_kind, terms_expected, today)
    overridden = policy is not None and (terms_kind, terms_expected) != (
        default_kind,
        default_expected,
    )
    if overridden and not reason:
        raise CommandRefused("OVERRIDE_REASON_REQUIRED")
    if terms_kind == "PERMANENT" and assignee_kind != "RECIPIENT":
        # A never-returned default applies to a person; other assignees need an override.
        raise CommandRefused("PERMANENT_NEEDS_RECIPIENT")
    return terms_kind, terms_expected, overridden


# Commands -------------------------------------------------------------------------------------


def assign(
    *,
    asset_id=None,
    revision=None,
    assignee_kind,
    assignee_id=None,
    vehicle_text="",
    kind=None,
    expected_return_on=None,
    override_reason="",
    item_id=None,
    variant_id=None,
    quantity=None,
    location_id=None,
    condition_id=None,
    **context,
):
    """Assign an asset (PROP-5). ``revision`` is the asset's. Without ``kind`` the default return
    policy decides the terms; other terms than its default are an override and need
    ``override_reason`` (PROP-6). ``condition_id``, if given, records the asset's condition at
    issue: one of the agency's active values (PROP-12).

    Without ``asset_id``, assign ``quantity`` base units of the returnable ``item_id`` (and
    ``variant_id``) from the source ``location_id`` instead (part B; ``revision`` stays None)."""
    if asset_id is None:
        if condition_id is not None:
            # A condition value is recorded of an asset only (PROP-12).
            raise CommandRefused("INVALID_SUBJECT")
        return _assign_quantity(
            item_id=item_id,
            variant_id=variant_id,
            quantity=quantity,
            location_id=location_id,
            revision=revision,
            assignee_kind=assignee_kind,
            assignee_id=assignee_id,
            vehicle_text=vehicle_text,
            kind=kind,
            expected_return_on=expected_return_on,
            override_reason=override_reason,
            context=context,
        )
    canonical_id(asset_id)
    subject_extras = (item_id, variant_id, quantity, location_id)
    org_id = context["organization_id"]
    assignment_id = new_id()
    request = {
        "asset_id": asset_id,
        "revision": revision,
        "assignee_kind": assignee_kind,
        "assignee_id": None if assignee_id is None else str(assignee_id),
        "vehicle_text": vehicle_text,
        "kind": kind,
        "expected_return_on": None if expected_return_on is None else str(expected_return_on),
        "override_reason": override_reason,
    }
    if condition_id is not None:
        # Without a condition the request keeps its earlier shape and replay digest.
        request["condition_id"] = str(condition_id)

    def check(actor, row):
        homes = [row.home_location_id]
        if assignee_kind == "ASSET" and target_id is not None and str(target_id) != str(row.pk):
            target = (
                PropertyAsset.objects.filter(
                    organization_id=org_id,
                    pk=target_id,
                    item__isnull=False,
                    home_location__isnull=False,
                )
                .values_list("home_location_id", flat=True)
                .first()
            )
            if target is not None:
                homes.append(target)
        assets._require(actor, "property", *homes)

    def build(actor):
        nonlocal target_id
        expected_revision = assets._revision(revision)
        if any(value is not None for value in subject_extras):
            # An asset is its own subject: no item, quantity or source location besides it.
            raise CommandRefused("INVALID_SUBJECT")
        if assignee_kind not in PROPERTY_ASSIGNEE_KINDS:
            raise CommandRefused("ASSIGNEE_INVALID")
        target_id = _id(assignee_id, "ASSIGNEE_INVALID")
        chosen_kind = _kind(kind, required=False)
        chosen_expected = _date(expected_return_on)
        text = _vehicle_text(vehicle_text)
        reason = _reason(override_reason, required=False)
        check(actor, assets._asset(org_id, asset_id))

        def apply(receipt, current):
            assets._lock(org_id)
            row = assets._asset(org_id, asset_id, lock=True)
            # The lock is taken after authorization; authorize again on the locked row.
            check(current, row)
            assets._stale(row, expected_revision)
            assets._open(row)
            if open_assignment(org_id, row.pk) is not None:
                raise CommandRefused("ASSET_ALREADY_ASSIGNED")
            if row.status == "PERMANENTLY_ISSUED":
                raise CommandRefused("ASSET_PERMANENTLY_ISSUED")
            assignee = _assignee(org_id, assignee_kind, target_id, text, row)
            condition = conditions.chosen_condition(org_id, condition_id)
            today = assets._today(current, receipt)
            policy = _default_policy(org_id, assignee, row.item, row.variant_id)
            terms_kind, terms_expected, overridden = _assignment_terms(
                policy, chosen_kind, chosen_expected, reason, today, assignee_kind
            )
            assignment = PropertyAssignment.objects.create(
                id=assignment_id,
                organization_id=org_id,
                asset=row,
                home_location_id=row.home_location_id,
                assignee_kind=assignee_kind,
                **assignee,
                kind=terms_kind,
                expected_return_on=terms_expected,
                return_policy=policy[0] if policy else None,
                return_policy_days=policy[1] if policy else None,
                policy_overridden=overridden,
                override_reason=reason if overridden else "",
                prior_status=row.status if terms_kind == "PERMANENT" else None,
            )
            history = _event(
                receipt,
                current,
                assignment,
                "ASSIGNED",
                kind=terms_kind,
                expected=terms_expected,
                overridden=overridden,
                prior=assignment.prior_status,
                reason=assignment.override_reason,
            )
            recipient = assignee["recipient"]
            if recipient is not None and row.custodian_id != recipient.pk:
                row.custodian = recipient
                assets._save(receipt, current, row, ["custodian"], "CUSTODY_CHANGED")
            if terms_kind == "PERMANENT":
                _issue(receipt, current, row, assignment.prior_status)
            assets.record_condition(receipt, current, row, condition)
            _notify(receipt, assignment, history, "inventory.asset_assigned")

        return _plan(
            assignment_id,
            asset_id,
            apply,
            {"assignee_kind": assignee_kind, "kind": chosen_kind, "assigned": True},
        )

    target_id = None
    return _run(context, ASSIGN, request, build)


def _location_known(org_id, location_id):
    """Refuse a location that is not the agency's before its grants are read."""
    if not StorageLocation.objects.filter(organization_id=org_id, pk=location_id).exists():
        raise CommandRefused("LOCATION_NOT_FOUND")


def _shortfall(org_id, item_id, variant_id, location_id, amount):
    """Why the source cannot give ``amount``: not that much stock there, or not enough of it
    usable (LOT-4: expired, quarantined or in transit)."""
    held = (
        StockBalance.objects.filter(
            organization_id=org_id, item_id=item_id, variant_id=variant_id, location_id=location_id
        ).aggregate(total=Sum("quantity"))["total"]
        or 0
    )
    raise CommandRefused("STOCK_NOT_USABLE" if held >= amount else "INSUFFICIENT_STOCK")


def _assign_quantity(
    *,
    item_id,
    variant_id,
    quantity,
    location_id,
    revision,
    assignee_kind,
    assignee_id,
    vehicle_text,
    kind,
    expected_return_on,
    override_reason,
    context,
):
    """Assign a returnable quantity (PROP-5, CST-2): take usable stock FIFO at the source and post
    it out to the new assignment in one PROPERTY_ASSIGN transaction. Needs property at the source
    location, and at the target asset's home when assigned to an asset (IAZ-2)."""
    org_id = context["organization_id"]
    assignment_id = new_id()
    transaction_id = new_id()
    request = {
        "item_id": None if item_id is None else str(item_id),
        "variant_id": None if variant_id is None else str(variant_id),
        "quantity": quantity,
        "location_id": None if location_id is None else str(location_id),
        "revision": revision,
        "assignee_kind": assignee_kind,
        "assignee_id": None if assignee_id is None else str(assignee_id),
        "vehicle_text": vehicle_text,
        "kind": kind,
        "expected_return_on": None if expected_return_on is None else str(expected_return_on),
        "override_reason": override_reason,
    }
    cleaned = {}

    def check(actor):
        places = [cleaned["source"]]
        if assignee_kind == "ASSET" and cleaned["target"] is not None:
            home = (
                PropertyAsset.objects.filter(
                    organization_id=org_id,
                    pk=cleaned["target"],
                    item__isnull=False,
                    home_location__isnull=False,
                )
                .values_list("home_location_id", flat=True)
                .first()
            )
            if home is not None:
                places.append(home)
        assets._require(actor, "property", *places)

    def build(actor):
        if revision is not None:
            # A quantity has no row to version; the agency lock serializes its assignments.
            raise CommandRefused("INVALID_REVISION")
        if assignee_kind not in PROPERTY_ASSIGNEE_KINDS:
            raise CommandRefused("ASSIGNEE_INVALID")
        cleaned["item"] = _id(item_id, "CATALOG_ITEM_NOT_FOUND")
        cleaned["variant"] = _id(variant_id, "CATALOG_VARIANT_NOT_FOUND")
        cleaned["source"] = _id(location_id, "LOCATION_NOT_FOUND")
        if cleaned["item"] is None:
            raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
        if cleaned["source"] is None:
            raise CommandRefused("LOCATION_NOT_FOUND")
        amount = _quantity(quantity)
        cleaned["target"] = _id(assignee_id, "ASSIGNEE_INVALID")
        chosen_kind = _kind(kind, required=False)
        chosen_expected = _date(expected_return_on)
        text = _vehicle_text(vehicle_text)
        reason = _reason(override_reason, required=False)
        _location_known(org_id, cleaned["source"])
        check(actor)

        def apply(receipt, current):
            assets._lock(org_id)
            # The lock is taken after authorization; authorize again under it.
            check(current)
            # MOV-2, LOT-4: usable stock only, first expiring first, then first received first.
            # Read under the lock, so a concurrent assignment of the same stock either fits or
            # leaves this one short (LED-4).
            selection = allocation.suggest(
                current.user,
                operation="PROPERTY_ASSIGN",
                item_id=cleaned["item"],
                variant_id=cleaned["variant"],
                location_id=cleaned["source"],
                quantity=amount,
            )
            if selection.shortfall:
                _shortfall(org_id, cleaned["item"], cleaned["variant"], cleaned["source"], amount)
            item = CatalogItem.objects.get(organization_id=org_id, pk=cleaned["item"])
            assignee = _assignee(org_id, assignee_kind, cleaned["target"], text, None)
            today = assets._today(current, receipt)
            policy = _default_policy(org_id, assignee, item, cleaned["variant"])
            terms_kind, terms_expected, overridden = _assignment_terms(
                policy, chosen_kind, chosen_expected, reason, today, assignee_kind
            )
            assignment = PropertyAssignment.objects.create(
                id=assignment_id,
                organization_id=org_id,
                item_id=cleaned["item"],
                variant_id=cleaned["variant"],
                quantity=amount,
                home_location_id=cleaned["source"],
                assignee_kind=assignee_kind,
                **assignee,
                kind=terms_kind,
                expected_return_on=terms_expected,
                return_policy=policy[0] if policy else None,
                return_policy_days=policy[1] if policy else None,
                policy_overridden=overridden,
                override_reason=reason if overridden else "",
            )
            # CST-2: one line per stock group taken, each naming the assignment.
            post = ledger.prepare_posting(
                current,
                org_id,
                transaction_id,
                transaction_type="PROPERTY_ASSIGN",
                lines=[line.as_ledger_line() for line in selection.lines],
                property_assignment_id=assignment_id,
            )
            post(receipt, current)
            permanent = terms_kind == "PERMANENT"
            history = _event(
                receipt,
                current,
                assignment,
                "ASSIGNED",
                kind=terms_kind,
                expected=terms_expected,
                overridden=overridden,
                prior=None,
                reason=assignment.override_reason,
                quantity=amount,
                outstanding=0 if permanent else amount,
                issued=amount if permanent else 0,
            )
            _notify(receipt, assignment, history, "inventory.asset_assigned")

        return _plan(
            assignment_id,
            None,
            apply,
            {
                "assignee_kind": assignee_kind,
                "kind": chosen_kind,
                "quantity": amount,
                "assigned": True,
            },
            transaction_id,
        )

    return _run(context, ASSIGN, request, build)


def _notify(receipt, assignment, history, event):
    """IRP-1 (issue #602): an assignment's notice, in its command's transaction."""
    from cya.inventory import notices

    notices.assignment(receipt, assignment, history, event=event)


def _assignment(org_id, assignment_id, *, lock=False):
    rows = PropertyAssignment.objects.filter(organization_id=org_id, pk=assignment_id)
    row = (rows.select_for_update() if lock else rows).select_related("asset").first()
    if row is None:
        raise CommandRefused("ASSIGNMENT_NOT_FOUND")
    return row


def _assignment_change(
    context,
    command_type,
    assignment_id,
    revision,
    request,
    prepare,
    change,
    *,
    where=None,
    transaction_id=None,
):
    """One change to an existing assignment: ``prepare()`` checks the request before the lock;
    ``change(receipt, actor, assignment, latest, asset)`` makes it under the lock (``asset`` is
    None for a quantity). Needs ``property`` at the asset's home location, or at a quantity's
    source location, or, with ``where(assignment)``, at the locations it names for a quantity
    (IAZ-2). A quantity's change that posts a ledger transaction names it ``transaction_id``."""
    canonical_id(assignment_id)
    org_id = context["organization_id"]
    holder = {}

    def check(actor, assignment):
        if assignment.asset_id is not None:
            places = [assignment.asset.home_location_id]
        elif where is not None:
            places = where(assignment)
        else:
            places = [assignment.home_location_id]
        assets._require(actor, "property", *places)

    def build(actor):
        expected = assets._revision(revision)
        prepare()
        assignment = _assignment(org_id, assignment_id)
        holder["asset_id"] = str(assignment.asset_id) if assignment.asset_id else None
        holder["transaction_id"] = transaction_id if assignment.quantity is not None else None
        check(actor, assignment)

        def apply(receipt, current):
            assets._lock(org_id)
            assignment = _assignment(org_id, assignment_id, lock=True)
            check(current, assignment)
            latest = latest_event(assignment)
            if latest.sequence != expected:
                raise CommandRefused("STALE_REVISION")
            if is_closed(latest):
                raise CommandRefused("ASSIGNMENT_RETURNED")
            asset = None
            if assignment.asset_id is not None:
                asset = assets._asset(org_id, assignment.asset_id, lock=True)
            change(receipt, current, assignment, latest, asset)

        return _plan(
            assignment_id,
            holder["asset_id"],
            apply,
            {"command": command_type},
            holder["transaction_id"],
        )

    return _run(
        context,
        command_type,
        {"assignment_id": assignment_id, "revision": revision, **request},
        build,
    )


def _return_lines(assignment, amount, place):
    """The PROPERTY_RETURN lines of a return of ``amount`` into ``place`` (CST-2): outstanding
    stock first, then permanently issued stock, each in the order the assignment took its stock
    identities, one line per identity."""
    walk = costs.assignment_walk(assignment.pk)
    taking = {}
    remaining = amount
    for pool in (walk.outstanding, walk.issued):
        for key in walk.identities:
            moving = min(pool.get(key, 0), remaining)
            if moving > 0:
                taking[key] = taking.get(key, 0) + moving
                remaining -= moving
    if remaining:
        raise CommandRefused("RETURN_EXCEEDS_OUTSTANDING")
    return [
        {
            "item_id": item_id,
            "variant_id": variant_id,
            "location_id": place,
            "quantity": moving,
            "lot": lot,
            "expiry": expiry.isoformat() if expiry else None,
        }
        for (item_id, variant_id, lot, expiry), moving in taking.items()
    ]


def _return_quantity(receipt, actor, assignment, latest, cleaned, transaction_id):
    """Bring back part or all of a returnable quantity (PROP-5, PROP-6, CST-2)."""
    outstanding, issued = latest.outstanding_quantity, latest.issued_quantity
    amount = cleaned["quantity"] or outstanding + issued
    if amount > outstanding + issued:
        raise CommandRefused("RETURN_EXCEEDS_OUTSTANDING")
    place = cleaned["location"] or str(assignment.home_location_id)
    post = ledger.prepare_posting(
        actor,
        assignment.organization_id,
        transaction_id,
        transaction_type="PROPERTY_RETURN",
        lines=_return_lines(assignment, amount, place),
        property_assignment_id=str(assignment.pk),
    )
    post(receipt, actor)
    from_outstanding = min(outstanding, amount)
    _event(
        receipt,
        actor,
        assignment,
        "RETURNED",
        kind=latest.kind,
        expected=latest.expected_return_on,
        overridden=latest.policy_overridden,
        prior=None,
        reason="",
        quantity=amount,
        outstanding=outstanding - from_outstanding,
        issued=issued - (amount - from_outstanding),
    )


def return_assignment(
    *, assignment_id, revision, quantity=None, location_id=None, condition_id=None, **context
):
    """Record that an assigned asset came back (PROP-5). A permanent issue's asset gets back its
    prior status (PROP-6); the recipient stops being custodian if they still are. With
    ``condition_id``, the asset's condition on return is recorded too (PROP-12).

    For a returnable quantity: bring back ``quantity`` base units (default: all of it) into
    ``location_id`` (default: its source location), posting a PROPERTY_RETURN transaction with
    the layers it took, at their cost (CST-2). It needs property at both the source location and
    that location (IAZ-2)."""
    org_id = context["organization_id"]
    transaction_id = new_id()
    cleaned = {}

    def prepare():
        cleaned["quantity"] = _quantity(quantity, required=False)
        cleaned["location"] = _id(location_id, "LOCATION_NOT_FOUND")
        cleaned["condition"] = _id(condition_id, "INVALID_CONDITION")

    def where(assignment):
        # A quantity's return needs property at both ends: the source it was taken from, and
        # the location it comes back to (IAZ-2). Read again under the agency lock.
        source = str(assignment.home_location_id)
        place = cleaned["location"] or source
        _location_known(org_id, place)
        return [source] if place == source else [source, place]

    def change(receipt, actor, assignment, latest, asset):
        if assignment.quantity is not None:
            if cleaned["condition"] is not None:
                # A condition value is recorded of an asset only (PROP-12).
                raise CommandRefused("INVALID_SUBJECT")
            _return_quantity(receipt, actor, assignment, latest, cleaned, transaction_id)
            return
        if cleaned["quantity"] is not None or cleaned["location"] is not None:
            # An asset comes back whole; where it is kept is its own command (PROP-2).
            raise CommandRefused("INVALID_SUBJECT")
        _event(
            receipt,
            actor,
            assignment,
            "RETURNED",
            kind=latest.kind,
            expected=latest.expected_return_on,
            overridden=latest.policy_overridden,
            prior=latest.prior_status,
            reason="",
        )
        condition = conditions.chosen_condition(org_id, cleaned["condition"])
        if asset.status in assets.CLOSED_STATUSES:
            # A retired or written-off asset changes no further (PROP-12); the return is recorded.
            if condition is not None:
                raise CommandRefused("ASSET_CLOSED")
            return
        if latest.kind == "PERMANENT":
            _end_issue(receipt, actor, asset, latest.prior_status, PERMANENT_END_TEXT)
        if assignment.recipient_id is not None and asset.custodian_id == assignment.recipient_id:
            asset.custodian = None
            assets._save(receipt, actor, asset, ["custodian"], "CUSTODY_CHANGED")
        assets.record_condition(receipt, actor, asset, condition)

    # An asset's request keeps its part A shape, so its replay digest is unchanged.
    request = {}
    if quantity is not None or location_id is not None:
        request = {
            "quantity": quantity,
            "location_id": None if location_id is None else str(location_id),
        }
    if condition_id is not None:
        request["condition_id"] = str(condition_id)

    def change_and_notify(receipt, actor, assignment, latest, asset):
        change(receipt, actor, assignment, latest, asset)
        # The RETURNED event just written is the assignment's latest.
        _notify(receipt, assignment, latest_event(assignment), "inventory.assignment_returned")

    return _assignment_change(
        context,
        RETURN,
        assignment_id,
        revision,
        request,
        prepare,
        change_and_notify,
        where=where,
        transaction_id=transaction_id,
    )


def _convert_quantity(receipt, actor, assignment, latest, cleaned):
    """A permanent issue of part or all of what is outstanding, or a conversion of permanently
    issued stock back to returnable terms (PROP-6, CST-5): no stock moves."""
    new_kind, expected = cleaned["kind"], cleaned["expected"]
    outstanding, issued = latest.outstanding_quantity, latest.issued_quantity
    today = assets._today(actor, receipt)
    if new_kind == "PERMANENT":
        if assignment.assignee_kind != "RECIPIENT":
            raise CommandRefused("PERMANENT_NEEDS_RECIPIENT")
        if outstanding == 0:
            raise CommandRefused("NOTHING_OUTSTANDING")
        amount = cleaned["quantity"] or outstanding
        if amount > outstanding:
            raise CommandRefused("CONVERSION_EXCEEDS_QUANTITY")
        _terms(new_kind, expected, today)
        outstanding, issued = outstanding - amount, issued + amount
        if outstanding == 0:
            kind, expected = "PERMANENT", None
        else:
            # The rest stays outstanding on its terms.
            kind, expected = latest.kind, latest.expected_return_on
    else:
        if issued == 0:
            raise CommandRefused("NOT_A_CONVERSION")
        amount = cleaned["quantity"] or issued
        if amount > issued:
            raise CommandRefused("CONVERSION_EXCEEDS_QUANTITY")
        # The terms given apply to everything outstanding afterwards.
        _terms(new_kind, expected, today)
        outstanding, issued = outstanding + amount, issued - amount
        kind = new_kind
    _event(
        receipt,
        actor,
        assignment,
        "CONVERTED",
        kind=kind,
        expected=expected,
        overridden=latest.policy_overridden,
        prior=None,
        reason=cleaned["reason"],
        quantity=amount,
        outstanding=outstanding,
        issued=issued,
    )


def convert_assignment(
    *, assignment_id, revision, kind, reason, expected_return_on=None, quantity=None, **context
):
    """Convert a returnable assignment to a permanent issue, or a permanent issue back to a
    returnable assignment, with a reason (PROP-6).

    For a returnable quantity, ``quantity`` (default: all outstanding, or all issued when
    converting back) is what converts; a permanent issue removes it from outstanding value with no
    stock movement (CST-5)."""
    cleaned = {}

    def prepare():
        cleaned["kind"] = _kind(kind, required=True)
        cleaned["expected"] = _date(expected_return_on)
        cleaned["reason"] = _reason(reason, required=True)
        cleaned["quantity"] = _quantity(quantity, required=False)

    def change(receipt, actor, assignment, latest, asset):
        if assignment.quantity is not None:
            _convert_quantity(receipt, actor, assignment, latest, cleaned)
            return
        if cleaned["quantity"] is not None:
            raise CommandRefused("INVALID_SUBJECT")
        new_kind, expected = cleaned["kind"], cleaned["expected"]
        if new_kind == latest.kind:
            raise CommandRefused("NO_CHANGE")
        if (new_kind == "PERMANENT") == (latest.kind == "PERMANENT"):
            # Changing between temporary and indefinite is an override of the policy's terms.
            raise CommandRefused("NOT_A_CONVERSION")
        assets._open(asset)
        _terms(new_kind, expected, assets._today(actor, receipt))
        if new_kind == "PERMANENT":
            if assignment.assignee_kind != "RECIPIENT":
                raise CommandRefused("PERMANENT_NEEDS_RECIPIENT")
            if asset.custodian_id != assignment.recipient_id:
                raise CommandRefused("CUSTODIAN_NOT_ASSIGNEE")
            if not asset.custodian.active:
                raise CommandRefused("RECIPIENT_INACTIVE")
            if asset.status not in ("IN_SERVICE", "OUT_OF_SERVICE"):
                raise CommandRefused("ASSET_PERMANENTLY_ISSUED")
            prior = asset.status
        else:
            prior = latest.prior_status
        _event(
            receipt,
            actor,
            assignment,
            "CONVERTED",
            kind=new_kind,
            expected=expected,
            overridden=latest.policy_overridden,
            prior=prior,
            reason=cleaned["reason"],
        )
        if new_kind == "PERMANENT":
            _issue(receipt, actor, asset, prior)
        else:
            _end_issue(receipt, actor, asset, prior, cleaned["reason"])

    request = {
        "kind": kind,
        "reason": reason,
        "expected_return_on": None if expected_return_on is None else str(expected_return_on),
    }
    if quantity is not None:
        request["quantity"] = quantity
    return _assignment_change(context, CONVERT, assignment_id, revision, request, prepare, change)


def override_policy(*, assignment_id, revision, kind, reason, expected_return_on=None, **context):
    """Give a returnable assignment other terms than its policy's, with a reason (PROP-6): a new
    expected return date, or a change between temporary and indefinite."""
    cleaned = {}

    def prepare():
        cleaned["kind"] = _kind(kind, required=True)
        cleaned["expected"] = _date(expected_return_on)
        cleaned["reason"] = _reason(reason, required=True, code="OVERRIDE_REASON_REQUIRED")

    def change(receipt, actor, assignment, latest, asset):
        new_kind, expected = cleaned["kind"], cleaned["expected"]
        if latest.kind == "PERMANENT":
            raise CommandRefused("ASSIGNMENT_PERMANENT")
        if new_kind == "PERMANENT":
            raise CommandRefused("NOT_AN_OVERRIDE")
        if assignment.quantity is not None and latest.outstanding_quantity == 0:
            # Only what is outstanding has return terms.
            raise CommandRefused("NOTHING_OUTSTANDING")
        _terms(new_kind, expected, assets._today(actor, receipt))
        if (new_kind, expected) == (latest.kind, latest.expected_return_on):
            raise CommandRefused("NO_CHANGE")
        _event(
            receipt,
            actor,
            assignment,
            "POLICY_OVERRIDDEN",
            kind=new_kind,
            expected=expected,
            overridden=True,
            prior=latest.prior_status,
            reason=cleaned["reason"],
            outstanding=latest.outstanding_quantity,
            issued=latest.issued_quantity,
        )

    request = {
        "kind": kind,
        "reason": reason,
        "expected_return_on": None if expected_return_on is None else str(expected_return_on),
    }
    return _assignment_change(context, OVERRIDE, assignment_id, revision, request, prepare, change)


def _require_catalog(actor):
    if not assets.Access(actor.user).allows("catalog", None):
        raise CommandDenied(actor)


def set_default_policy(
    *, scope, revision, policy, days=None, category=None, item_id=None, **context
):
    """Set, change or remove (``NONE``) the default return policy of a category or an item.
    ``revision`` is the scope's current revision (0 when it has none). Needs ``catalog`` at the
    agency root (PROP-6, IAZ-2)."""
    org_id = context["organization_id"]
    policy_id = new_id()
    request = {
        "scope": scope,
        "revision": revision,
        "policy": policy,
        "days": days,
        "category": category,
        "item_id": None if item_id is None else str(item_id),
    }

    def build(actor):
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise CommandRefused("INVALID_REVISION")
        if scope not in PROPERTY_RETURN_POLICY_SCOPES:
            raise CommandRefused("INVALID_SCOPE")
        if policy not in PROPERTY_RETURN_POLICY_VALUES:
            raise CommandRefused("INVALID_RETURN_POLICY")
        if policy == "DAYS":
            if (
                isinstance(days, bool)
                or not isinstance(days, int)
                or not 1 <= days <= MAX_RETURN_POLICY_DAYS
            ):
                raise CommandRefused("INVALID_RETURN_DAYS")
        elif days is not None:
            raise CommandRefused("INVALID_RETURN_DAYS")
        if scope == "CATEGORY":
            if item_id is not None:
                raise CommandRefused("INVALID_SCOPE")
            key = {"category": _category(category)}
        else:
            if category is not None:
                raise CommandRefused("INVALID_SCOPE")
            key = {"item_id": _id(item_id, "ITEM_NOT_FOUND")}
            if key["item_id"] is None:
                raise CommandRefused("ITEM_NOT_FOUND")
        _require_catalog(actor)

        def apply(receipt, current):
            assets._lock(org_id)
            _require_catalog(current)
            if scope == "ITEM":
                item = CatalogItem.objects.filter(organization_id=org_id, pk=key["item_id"]).first()
                if item is None:
                    raise CommandRefused("ITEM_NOT_FOUND")
                if item.kind != "INVENTORY" or item.tracking_mode not in (
                    "RETURNABLE",
                    "INDIVIDUAL",
                ):
                    raise CommandRefused("ITEM_NOT_ASSIGNABLE")
            latest = _latest_policy(org_id, **key)
            if (latest.revision if latest else 0) != revision:
                raise CommandRefused("STALE_REVISION")
            in_force = (latest.policy, latest.days) if latest else ("NONE", None)
            if in_force == (policy, days):
                raise CommandRefused("NO_CHANGE")
            PropertyReturnPolicy.objects.create(
                id=policy_id,
                organization_id=org_id,
                scope=scope,
                category=key.get("category"),
                item_id=key.get("item_id"),
                revision=revision + 1,
                policy=policy,
                days=days,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"policy_id": policy_id},
            apply=apply,
            target_type="PROPERTY_RETURN_POLICY",
            target_id=policy_id,
            new_snapshot={
                "schema_version": 1,
                "values": {"scope": scope, "policy": policy, "days": days},
            },
        )

    return _run(context, POLICY_SET, request, build)


# Reading --------------------------------------------------------------------------------------


def current_policies(org_id):
    """The newest version of every scope that has one: ``(categories, items)``, each a dict from
    the category text or item id to its row (a row whose policy is NONE included)."""
    categories, items = {}, {}
    for row in PropertyReturnPolicy.objects.filter(organization_id=org_id).order_by(
        "scope", "category", "item_id", "-revision"
    ):
        if row.scope == "CATEGORY":
            categories.setdefault(row.category, row)
        else:
            items.setdefault(str(row.item_id), row)
    return categories, items


def assignments_of(user, *, recipient_ids):
    """The open assignments to the given recipients, with their current terms: assets and
    returnable quantities (a quantity stays open until the last of it is returned)."""
    return still_open(
        PropertyAssignment.objects.filter(
            organization_id=user.organization_id, recipient_id__in=recipient_ids
        )
    ).select_related("asset", "asset__item", "item", "variant", "recipient")


def quantity_assignments(user, access, *, open_only=True):
    """Returnable quantity assignments whose source location grants ``user`` property (IAZ-2,
    IAZ-5); others are absent."""
    places = access.locations("property")
    rows = PropertyAssignment.objects.filter(
        organization_id=user.organization_id,
        asset__isnull=True,
        home_location_id__in=places,
    )
    if open_only:
        rows = still_open(rows)
    return rows.select_related("item", "variant", "home_location", "recipient", "location")
