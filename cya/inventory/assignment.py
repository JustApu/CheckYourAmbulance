"""Property assignment and default return policies (SPEC 10.13 PROP-5, PROP-6, IAZ-2; issue #613
part A: individually tracked assets).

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

Returnable quantities (#613 part B) will use the reserved ``PropertyAssignment.quantity`` column.
"""

import datetime

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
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


def _event(receipt, actor, assignment, event_type, *, kind, expected, overridden, prior, reason):
    previous = latest_event(assignment)
    return PropertyAssignmentEvent.objects.create(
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
    )


def latest_event(assignment):
    return (
        PropertyAssignmentEvent.objects.filter(assignment=assignment).order_by("-sequence").first()
    )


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


def _plan(assignment_id, asset_id, apply, values):
    return Plan(
        # The database reads both: the assignment's rows and events name the assignment, and the
        # asset's own events name the asset (cya_property_asset_evt_bi).
        response_body={"assignment_id": assignment_id, "asset_id": asset_id},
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
        PropertyAssignment.objects.filter(organization_id=org_id, target_asset__isnull=False)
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
    """The assignee's fields, checked under the lock."""
    fields = {
        "recipient": None,
        "vehicle": None,
        "vehicle_text": "",
        "location": None,
        "target_asset": None,
    }
    if kind == "RECIPIENT":
        if assignee_id is None:
            raise CommandRefused("ASSIGNEE_REQUIRED")
        fields["recipient"] = assets._recipient(org_id, assignee_id)
    elif kind == "VEHICLE":
        from cya.checklists.models import Vehicle
        from cya.inventory.withdrawals import vehicles_offered

        if vehicles_offered(org_id):
            if vehicle_text:
                raise CommandRefused("ASSIGNEE_INVALID")
            if assignee_id is None:
                raise CommandRefused("VEHICLE_REQUIRED")
            vehicle = Vehicle.objects.filter(organization_id=org_id, pk=assignee_id).first()
            if vehicle is None:
                raise CommandRefused("VEHICLE_NOT_FOUND")
            if not vehicle.active:
                raise CommandRefused("VEHICLE_INACTIVE")
            fields["vehicle"] = vehicle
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
        if str(assignee_id) == str(asset.pk):
            raise CommandRefused("ASSIGNEE_INVALID")
        target = (
            PropertyAsset.objects.filter(organization_id=org_id, pk=assignee_id)
            .select_for_update()
            .first()
        )
        if target is None:
            raise CommandRefused("ASSIGNEE_ASSET_NOT_FOUND")
        if target.status in assets.CLOSED_STATUSES:
            raise CommandRefused("ASSIGNEE_ASSET_CLOSED")
        if would_be_part_of_itself(org_id, asset.pk, target.pk):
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


# Commands -------------------------------------------------------------------------------------


def assign(
    *,
    asset_id,
    revision,
    assignee_kind,
    assignee_id=None,
    vehicle_text="",
    kind=None,
    expected_return_on=None,
    override_reason="",
    **context,
):
    """Assign an asset (PROP-5). ``revision`` is the asset's. Without ``kind`` the default return
    policy decides the terms; other terms than its default are an override and need
    ``override_reason`` (PROP-6)."""
    canonical_id(asset_id)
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

    def check(actor, row):
        homes = [row.home_location_id]
        if assignee_kind == "ASSET" and target_id is not None and str(target_id) != str(row.pk):
            target = (
                PropertyAsset.objects.filter(organization_id=org_id, pk=target_id)
                .values_list("home_location_id", flat=True)
                .first()
            )
            if target is not None:
                homes.append(target)
        assets._require(actor, "property", *homes)

    def build(actor):
        nonlocal target_id
        expected_revision = assets._revision(revision)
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
            today = assets._today(current, receipt)
            policy = policy_for(org_id, row.item)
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
            _event(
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

        return _plan(
            assignment_id,
            asset_id,
            apply,
            {"assignee_kind": assignee_kind, "kind": chosen_kind, "assigned": True},
        )

    target_id = None
    return _run(context, ASSIGN, request, build)


def _assignment(org_id, assignment_id, *, lock=False):
    rows = PropertyAssignment.objects.filter(organization_id=org_id, pk=assignment_id)
    row = (rows.select_for_update() if lock else rows).select_related("asset").first()
    if row is None:
        raise CommandRefused("ASSIGNMENT_NOT_FOUND")
    return row


def _assignment_change(context, command_type, assignment_id, revision, request, prepare, change):
    """One change to an existing assignment: ``prepare()`` checks the request before the lock;
    ``change(receipt, actor, assignment, latest, asset)`` makes it under the lock. Needs
    ``property`` at the asset's home location (IAZ-2)."""
    canonical_id(assignment_id)
    org_id = context["organization_id"]
    holder = {}

    def check(actor, assignment):
        assets._require(actor, "property", assignment.asset.home_location_id)

    def build(actor):
        expected = assets._revision(revision)
        prepare()
        assignment = _assignment(org_id, assignment_id)
        holder["asset_id"] = str(assignment.asset_id)
        check(actor, assignment)

        def apply(receipt, current):
            assets._lock(org_id)
            assignment = _assignment(org_id, assignment_id, lock=True)
            check(current, assignment)
            latest = latest_event(assignment)
            if latest.sequence != expected:
                raise CommandRefused("STALE_REVISION")
            if latest.event_type == "RETURNED":
                raise CommandRefused("ASSIGNMENT_RETURNED")
            asset = assets._asset(org_id, assignment.asset_id, lock=True)
            change(receipt, current, assignment, latest, asset)

        return _plan(assignment_id, holder["asset_id"], apply, {"command": command_type})

    return _run(
        context,
        command_type,
        {"assignment_id": assignment_id, "revision": revision, **request},
        build,
    )


def return_assignment(*, assignment_id, revision, **context):
    """Record that an assigned asset came back (PROP-5). A permanent issue's asset gets back its
    prior status (PROP-6); the recipient stops being custodian if they still are."""

    def prepare():
        return None

    def change(receipt, actor, assignment, latest, asset):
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
        if asset.status in assets.CLOSED_STATUSES:
            # A retired or written-off asset changes no further (PROP-12); the return is recorded.
            return
        if latest.kind == "PERMANENT":
            _end_issue(receipt, actor, asset, latest.prior_status, PERMANENT_END_TEXT)
        if assignment.recipient_id is not None and asset.custodian_id == assignment.recipient_id:
            asset.custodian = None
            assets._save(receipt, actor, asset, ["custodian"], "CUSTODY_CHANGED")

    return _assignment_change(context, RETURN, assignment_id, revision, {}, prepare, change)


def convert_assignment(
    *, assignment_id, revision, kind, reason, expected_return_on=None, **context
):
    """Convert a returnable assignment to a permanent issue, or a permanent issue back to a
    returnable assignment, with a reason (PROP-6)."""
    cleaned = {}

    def prepare():
        cleaned["kind"] = _kind(kind, required=True)
        cleaned["expected"] = _date(expected_return_on)
        cleaned["reason"] = _reason(reason, required=True)

    def change(receipt, actor, assignment, latest, asset):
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
    """The open assignments to the given recipients, with their current terms."""
    return (
        PropertyAssignment.objects.filter(
            organization_id=user.organization_id, recipient_id__in=recipient_ids
        )
        .exclude(events__event_type="RETURNED")
        .select_related("asset", "asset__item", "recipient")
    )
