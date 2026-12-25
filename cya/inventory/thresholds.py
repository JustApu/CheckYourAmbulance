"""Stock thresholds, their status and replenishment suggestions (SPEC 10.11 RPL-1 to RPL-3, LOT-4,
IAZ-1, IAZ-5, AUD-4; issue #600).

**Thresholds (RPL-1, RPL-2).** A threshold names a scope, an item and optionally one of its
variants, and carries an optional minimum, target and maximum in base units, at least one of them
set and minimum ≤ target ≤ maximum where set. Its scope is ``DIRECT`` (one location),
``SUBTREE`` (a location and everything beneath it) or ``AGENCY``. A location must be active and
ordinary: quarantine and in-transit stock is never usable. There is one threshold per scope,
location, item and variant: ``stock_threshold`` is its immutable identity and
``stock_threshold_event`` its append-only history, so every change shows (AUD-4). ``SET`` carries
the levels in force from then on; ``CLEARED`` ends them, and a later ``SET`` revives the
threshold. Both are audited commands with operation-id replay and a revision (the latest event's
sequence) against lost updates. They need *manage stock* at the location, or at the agency root
for an agency threshold (IAZ-1, §10.5). Nothing here touches the ledger, and a receipt is never
checked against a threshold (RPL-3).

**Status.** A threshold compares against **usable** stock only (LOT-4): not expired, not held
(the unheld part of a partly held group counts), not in quarantine and not in transit. A direct
threshold counts its location, a subtree threshold its location and every location beneath it,
an agency threshold every location; each stock group is in one location, so each unit counts
once. A variant threshold counts that variant. A parent threshold counts all the item's variants
when it has variants (stock recorded on the item itself is then not counted), else the item's own
stock. The status is ``BELOW_MINIMUM``, ``BELOW_TARGET``, ``ABOVE_MAXIMUM`` or ``WITHIN``, skipping
any unset level. Everything is read in one pass, capped; too much to read is an error, never a
partial answer.

**Suggestions (RPL-3).** A threshold below its minimum needs its target (else its minimum) less
its usable stock and less what earlier suggestions already bring into its scope for its item and
variant. One deterministic pass serves the short thresholds in a fixed order: variant thresholds
before parent ones, then direct, subtree, agency, then location path and item internal id. Each
is served first by **transfers** from locations outside its scope whose own direct threshold for
the same item and variant has a target or maximum and stock above it, largest surplus first, then
by location path. A source never goes below the target (else maximum, else minimum) of any direct
threshold it has for that variant or for the parent item, nor below its unheld usable stock, and
every unit offered is taken from all of those at once, so nothing is offered twice. A parent
transfer is split into exact variants by internal id (CAT-3); the transfer editor then suggests
the stock groups first-expiry/first-received. What transfers cannot cover becomes a **purchase**;
an agency threshold is only ever bought. Only thresholds the user may view stock for are served,
and only sources the user may draft that transfer from (IAZ-5), both decided before the pass, so
a hidden source never uses surplus a shown row could have used. Nothing is created or sent:
transfer rows link to a prefilled new-transfer page, and alerts are sent by condition_notices.
"""

import datetime
from collections import defaultdict
from dataclasses import dataclass

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import holds, stock
from cya.inventory.access import effective_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    MAX_THRESHOLD_REASON,
    THRESHOLD_SCOPES,
    CatalogItem,
    CatalogVariant,
    StockBalance,
    StockThreshold,
    StockThresholdEvent,
    StorageLocation,
)

MAX_THRESHOLDS = 2000
MAX_THRESHOLD_GROUPS = 20000
MAX_LEVEL = 10**12

BELOW_MINIMUM = "BELOW_MINIMUM"
BELOW_TARGET = "BELOW_TARGET"
WITHIN = "WITHIN"
ABOVE_MAXIMUM = "ABOVE_MAXIMUM"
STATUS_LABELS = {
    BELOW_MINIMUM: "Below minimum",
    BELOW_TARGET: "Below target",
    WITHIN: "Within levels",
    ABOVE_MAXIMUM: "Above maximum",
}
SCOPE_LABELS = {
    "DIRECT": "This location",
    "SUBTREE": "This location and beneath",
    "AGENCY": "Whole agency",
}
TRANSFER = "TRANSFER"
PURCHASE = "PURCHASE"
_SCOPE_ORDER = {"DIRECT": 0, "SUBTREE": 1, "AGENCY": 2}


class ThresholdReadError(ValueError):
    """Too much to read in one pass: the caller answers 503, never a partial list."""


# Values ---------------------------------------------------------------------------------------


def _text(value, *, limit, reason):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise CommandRefused(reason)
    value = value.replace("\r\n", "\n").strip()
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise CommandRefused(reason)
    return value


def _id(value, reason):
    if value is None or value == "":
        return None
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(reason) from None


def _level(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_LEVEL:
        raise CommandRefused("INVALID_LEVELS")
    return value


def levels(minimum, target, maximum):
    """RPL-1: whole base units, at least one set, minimum ≤ target ≤ maximum where set."""
    values = (_level(minimum), _level(target), _level(maximum))
    if all(value is None for value in values):
        raise CommandRefused("NO_LEVEL_SET")
    present = [value for value in values if value is not None]
    if present != sorted(present):
        raise CommandRefused("INVALID_LEVELS")
    return values


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CommandRefused("STALE_REVISION")
    return value


def instant(value):
    if value is None:
        return None
    return value.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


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


# Access ---------------------------------------------------------------------------------------


def _allowed(user, permission, location_id):
    if location_id is None:
        return stock.allowed_at_root(user, permission)
    return effective_access(user=user, permission=permission, location_id=str(location_id)).allowed


def may_manage(user, threshold):
    """Set and clear: manage stock at the location, or at the agency root (RPL-1, IAZ-1)."""
    return _allowed(user, "manage_stock", threshold.location_id)


def may_manage_any(user, access):
    """Whether the user may set some threshold: manage stock at an active location or the root."""
    return access.anywhere("manage_stock") or stock.allowed_at_root(user, "manage_stock")


class Visibility:
    """Which thresholds a user may see and which transfers they may draft (IAZ-1, IAZ-5)."""

    def __init__(self, user):
        from cya.inventory.receiving import Access

        self.access = Access(user)
        self.root_view = stock.allowed_at_root(user, "view_stock")
        self.root_manage = stock.allowed_at_root(user, "manage_stock")

    def may_view(self, threshold):
        if threshold.location_id is None:
            return self.root_view
        return self.access.may("view_stock", str(threshold.location_id))

    def may_manage(self, threshold):
        if threshold.location_id is None:
            return self.root_manage
        return self.access.may("manage_stock", str(threshold.location_id))

    def may_transfer(self, source_id, destination_id):
        from cya.inventory import transfers

        return transfers.may_draft(self.access, str(source_id), str(destination_id))

    def may_enter(self):
        return self.root_view or self.access.anywhere("view_stock")


# Commands -------------------------------------------------------------------------------------


def _target(organization_id, item_id, variant_id):
    item_id = _id(item_id, "CATALOG_ITEM_NOT_FOUND")
    if item_id is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    item = CatalogItem.objects.filter(organization_id=organization_id, pk=item_id).first()
    if item is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    if item.kind != "INVENTORY" or item.tracking_mode == "INDIVIDUAL":
        raise CommandRefused("ITEM_NOT_STOCKED")
    variant = None
    variant_id = _id(variant_id, "VARIANT_NOT_OF_ITEM")
    if variant_id is not None:
        variant = CatalogVariant.objects.filter(
            organization_id=organization_id, item=item, pk=variant_id
        ).first()
        if variant is None:
            raise CommandRefused("VARIANT_NOT_OF_ITEM")
    return item, variant


def _scope(organization_id, scope, location_id, actor):
    """The threshold's location, refusing a scope the actor may not manage. A denial carries the
    actor, so its DENIED audit event names them (as the authorization commands do)."""
    user = actor.user
    if scope not in THRESHOLD_SCOPES:
        raise CommandRefused("INVALID_THRESHOLD_SCOPE")
    if scope == "AGENCY":
        if location_id not in (None, ""):
            raise CommandRefused("INVALID_THRESHOLD_SCOPE")
        if not stock.allowed_at_root(user, "manage_stock"):
            raise CommandDenied(actor)
        return None
    location_id = _id(location_id, "LOCATION_NOT_FOUND")
    if location_id is None:
        raise CommandRefused("INVALID_THRESHOLD_SCOPE")
    location = StorageLocation.objects.filter(
        organization_id=organization_id, pk=location_id
    ).first()
    if location is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    if not effective_access(user=user, permission="manage_stock", location_id=location_id).allowed:
        raise CommandDenied(actor)
    if location.state != "ACTIVE" or location.kind != "ORDINARY":
        raise CommandRefused("LOCATION_NOT_ELIGIBLE")
    return location


def snapshot(threshold, event=None):
    values = {
        "threshold_id": str(threshold.pk),
        "scope": threshold.scope,
        "location_id": str(threshold.location_id) if threshold.location_id else None,
        "item_id": str(threshold.item_id),
        "variant_id": str(threshold.variant_id) if threshold.variant_id else None,
    }
    if event is not None:
        values.update(
            {
                "revision": event.sequence,
                "event_type": event.event_type,
                "minimum": event.minimum,
                "target": event.target,
                "maximum": event.maximum,
                "reason": event.reason,
                "recorded_at": instant(event.recorded_at),
            }
        )
    return values


def latest_event(threshold):
    return StockThresholdEvent.objects.filter(threshold=threshold).order_by("-sequence").first()


def _append(receipt, current, threshold, event_type, sequence, values, reason):
    minimum, target, maximum = values
    row = StockThresholdEvent(
        organization_id=threshold.organization_id,
        threshold=threshold,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=sequence,
        event_type=event_type,
        minimum=minimum,
        target=target,
        maximum=maximum,
        reason=reason,
        recorded_at=receipt.recorded_at,
    )
    row.snapshot = snapshot(threshold, row)
    row.save(force_insert=True)
    return row


def set_threshold(
    *,
    scope,
    item_id,
    revision,
    location_id=None,
    variant_id=None,
    minimum=None,
    target=None,
    maximum=None,
    reason="",
    **context,
):
    """Create a threshold on first use and set its levels (RPL-1, RPL-2)."""
    org_id = context["organization_id"]
    scope = str(scope or "").upper()
    reason = _text(reason, limit=MAX_THRESHOLD_REASON, reason="INVALID_REASON")
    values = levels(minimum, target, maximum)
    revision = _revision(revision)
    new_threshold_id = new_id()

    def build(actor):
        item, variant = _target(org_id, item_id, variant_id)
        location = _scope(org_id, scope, location_id, actor)
        existing = (
            StockThreshold.objects.select_for_update()
            .filter(organization_id=org_id, scope=scope, item=item, variant=variant)
            .filter(location=location)
            .first()
        )
        latest = latest_event(existing) if existing is not None else None
        current_revision = latest.sequence if latest is not None else 0
        if revision != current_revision:
            raise CommandRefused("STALE_REVISION")
        threshold_id = str(existing.pk) if existing is not None else new_threshold_id
        prior = snapshot(existing, latest) if existing is not None else None
        audit = {}

        def apply(receipt, current):
            threshold = existing
            if threshold is None:
                threshold = StockThreshold.objects.create(
                    id=threshold_id,
                    organization_id=org_id,
                    scope=scope,
                    location=location,
                    item=item,
                    variant=variant,
                    command=receipt,
                    actor_user=current.user,
                    actor_roles_at_time=list(current.roles),
                    actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                    recorded_at=receipt.recorded_at,
                )
            event = _append(
                receipt, current, threshold, "SET", current_revision + 1, values, reason
            )
            audit.update(event.snapshot)

        return Plan(
            response_body={
                "threshold_id": threshold_id,
                "revision": current_revision + 1,
                "event_type": "SET",
            },
            apply=apply,
            target_type="STOCK_THRESHOLD",
            target_id=threshold_id,
            prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
            new_snapshot={"schema_version": 1, "values": audit},
        )

    request = {
        "scope": scope,
        "location_id": location_id,
        "item_id": item_id,
        "variant_id": variant_id,
        "minimum": values[0],
        "target": values[1],
        "maximum": values[2],
        "reason": reason,
        "revision": revision,
    }
    return _run(context, "STOCK_THRESHOLD_SET", request, build)


def clear_threshold(*, threshold_id, revision, reason="", **context):
    """End a threshold's levels; a later SET revives it (RPL-1, AUD-4)."""
    org_id = context["organization_id"]
    threshold_id = _id(threshold_id, "THRESHOLD_NOT_FOUND")
    if threshold_id is None:
        raise CommandRefused("THRESHOLD_NOT_FOUND")
    reason = _text(reason, limit=MAX_THRESHOLD_REASON, reason="INVALID_REASON")
    revision = _revision(revision)

    def build(actor):
        threshold = (
            StockThreshold.objects.select_for_update()
            .filter(organization_id=org_id, pk=threshold_id)
            .first()
        )
        if threshold is None:
            raise CommandRefused("THRESHOLD_NOT_FOUND")
        if not may_manage(actor.user, threshold):
            raise CommandDenied(actor)
        latest = latest_event(threshold)
        if latest is None or latest.sequence != revision:
            raise CommandRefused("STALE_REVISION")
        if latest.event_type != "SET":
            raise CommandRefused("THRESHOLD_NOT_SET")
        prior = snapshot(threshold, latest)
        audit = {}

        def apply(receipt, current):
            event = _append(
                receipt, current, threshold, "CLEARED", revision + 1, (None, None, None), reason
            )
            audit.update(event.snapshot)

        return Plan(
            response_body={
                "threshold_id": str(threshold.pk),
                "revision": revision + 1,
                "event_type": "CLEARED",
            },
            apply=apply,
            target_type="STOCK_THRESHOLD",
            target_id=str(threshold.pk),
            prior_snapshot={"schema_version": 1, "values": prior},
            new_snapshot={"schema_version": 1, "values": audit},
        )

    return _run(
        context,
        "STOCK_THRESHOLD_CLEAR",
        {"threshold_id": threshold_id, "revision": revision, "reason": reason},
        build,
    )


# Evaluation -----------------------------------------------------------------------------------


def status_of(usable, minimum, target, maximum):
    """RPL-1: the first level crossed, skipping unset ones."""
    if minimum is not None and usable < minimum:
        return BELOW_MINIMUM
    if target is not None and usable < target:
        return BELOW_TARGET
    if maximum is not None and usable > maximum:
        return ABOVE_MAXIMUM
    return WITHIN


@dataclass(frozen=True)
class ThresholdState:
    threshold: object
    event: object
    usable: int | None
    status: str | None

    @property
    def active(self):
        return self.event is not None and self.event.event_type == "SET"

    @property
    def minimum(self):
        return self.event.minimum if self.active else None

    @property
    def target(self):
        return self.event.target if self.active else None

    @property
    def maximum(self):
        return self.event.maximum if self.active else None

    @property
    def revision(self):
        return self.event.sequence if self.event is not None else 0

    @property
    def status_label(self):
        return STATUS_LABELS.get(self.status, "Cleared")

    @property
    def scope_label(self):
        return SCOPE_LABELS[self.threshold.scope]

    @property
    def floor(self):
        """What a source keeps of this threshold's stock: target, else maximum, else minimum."""
        for level in (self.target, self.maximum, self.minimum):
            if level is not None:
                return level
        return None

    @property
    def wanted(self):
        """What a short threshold is filled to: its target, else its minimum."""
        return self.target if self.target is not None else self.minimum


class Book:
    """Every threshold of an agency, its latest event and usable stock, read in one pass."""

    def __init__(self, organization, *, today=None, thresholds=None):
        self.organization_id = str(organization.pk)
        self.today = today or stock.agency_today(organization)
        rows = StorageLocation.objects.filter(organization_id=self.organization_id)
        self.locations = {str(row.pk): row for row in rows}
        self.parents = {
            pk: (str(row.parent_id) if row.parent_id else None)
            for pk, row in self.locations.items()
        }
        self.children = defaultdict(list)
        for pk, parent in self.parents.items():
            if parent is not None:
                self.children[parent].append(pk)
        self._subtrees = {}
        self._paths = {}
        if thresholds is None:
            thresholds = StockThreshold.objects.filter(organization_id=self.organization_id)
        thresholds = list(
            thresholds.select_related("location", "item", "variant").order_by("recorded_at", "id")[
                : MAX_THRESHOLDS + 1
            ]
        )
        if len(thresholds) > MAX_THRESHOLDS:
            raise ThresholdReadError("too many thresholds")
        latest = {}
        for event in StockThresholdEvent.objects.filter(
            organization_id=self.organization_id,
            threshold_id__in=[row.pk for row in thresholds],
        ).order_by("threshold_id", "sequence"):
            latest[str(event.threshold_id)] = event
        item_ids = {row.item_id for row in thresholds}
        variants = list(
            CatalogVariant.objects.filter(
                organization_id=self.organization_id, item_id__in=item_ids
            ).order_by("internal_id", "id")
        )
        self.variants_of = defaultdict(list)
        for variant in variants:
            self.variants_of[str(variant.item_id)].append(variant)
        self.usable = self._load_stock(item_ids)
        self.states = []
        for row in thresholds:
            event = latest.get(str(row.pk))
            if event is not None and event.event_type == "SET":
                usable = self.count(row)
                status = status_of(usable, event.minimum, event.target, event.maximum)
            else:
                usable, status = None, None
            self.states.append(ThresholdState(row, event, usable, status))
        self.by_id = {str(state.threshold.pk): state for state in self.states}

    def _load_stock(self, item_ids):
        """Usable base units by (item, variant) and location (LOT-4)."""
        found = defaultdict(lambda: defaultdict(int))
        if not item_ids:
            return found
        rows = list(
            StockBalance.objects.filter(
                organization_id=self.organization_id,
                item_id__in=item_ids,
                quantity__gt=0,
                location__kind="ORDINARY",
            ).exclude(expiry__lt=self.today)[: MAX_THRESHOLD_GROUPS + 1]
        )
        if len(rows) > MAX_THRESHOLD_GROUPS:
            raise ThresholdReadError("too many stock groups")
        available = holds.available_quantities(rows)
        for row in rows:
            key = (str(row.item_id), str(row.variant_id) if row.variant_id else None)
            found[key][str(row.location_id)] += available.get(str(row.pk), 0)
        return found

    # Locations --------------------------------------------------------------------------------

    def subtree(self, location_id):
        location_id = str(location_id)
        if location_id not in self._subtrees:
            found, pending = set(), [location_id]
            while pending:
                current = pending.pop()
                if current in found:
                    continue
                found.add(current)
                pending.extend(self.children.get(current, ()))
            self._subtrees[location_id] = frozenset(found)
        return self._subtrees[location_id]

    def scope_of(self, threshold):
        """The locations a threshold counts, or None for the whole agency."""
        if threshold.scope == "AGENCY":
            return None
        if threshold.scope == "SUBTREE":
            return self.subtree(threshold.location_id)
        return frozenset({str(threshold.location_id)})

    def path(self, location_id):
        """Location names from the top down, then the id: the order locations are listed in."""
        if location_id is None:
            return ()
        location_id = str(location_id)
        if location_id not in self._paths:
            names, seen, current = [], set(), location_id
            while current is not None and current not in seen and current in self.locations:
                seen.add(current)
                names.append(self.locations[current].name)
                current = self.parents.get(current)
            self._paths[location_id] = (*reversed(names), location_id)
        return self._paths[location_id]

    # Counting ---------------------------------------------------------------------------------

    def has_variants(self, item_id):
        return bool(self.variants_of.get(str(item_id)))

    def units(self, item_id, variant_id):
        """The exact targets a threshold counts: its variant, the item's variants, or the item."""
        item_id = str(item_id)
        if variant_id is not None:
            return [str(variant_id)]
        if self.has_variants(item_id):
            return [str(variant.pk) for variant in self.variants_of[item_id]]
        return [None]

    def count(self, threshold):
        scope = self.scope_of(threshold)
        total = 0
        for unit in self.units(threshold.item_id, threshold.variant_id):
            for location_id, quantity in self.usable.get(
                (str(threshold.item_id), unit), {}
            ).items():
                if scope is None or location_id in scope:
                    total += quantity
        return total


def states_for(user, book=None, *, today=None):
    """The thresholds a user may see, with their status, and the visibility used (IAZ-5)."""
    book = book or Book(user.organization, today=today)
    visibility = Visibility(user)
    return [state for state in book.states if visibility.may_view(state.threshold)], visibility


def direct_statuses(user, groups):
    """The direct thresholds at each shown group's location for its variant and its parent item,
    by balance id (for the stock page); only thresholds the user may see."""
    if (
        not groups
        or not StockThreshold.objects.filter(
            organization_id=user.organization_id, scope="DIRECT"
        ).exists()
    ):
        return {}
    book = Book(
        user.organization,
        thresholds=StockThreshold.objects.filter(
            organization_id=user.organization_id, scope="DIRECT"
        ),
    )
    visibility = Visibility(user)
    direct = {}
    for state in book.states:
        if state.active and visibility.may_view(state.threshold):
            row = state.threshold
            key = (
                str(row.location_id),
                str(row.item_id),
                str(row.variant_id) if row.variant_id else None,
            )
            direct[key] = state
    found = {}
    for group in groups:
        location_id, item_id = str(group.location.pk), str(group.item.pk)
        variant_id = str(group.variant.pk) if group.variant else None
        matches = []
        for key in ((location_id, item_id, variant_id), (location_id, item_id, None)):
            state = direct.get(key)
            if state is not None and state not in matches:
                matches.append(state)
        if matches:
            found[group.balance_id] = matches
    return found


# Suggestions ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Suggestion:
    kind: str
    state: ThresholdState
    item: object
    variant: object
    quantity: int
    source: object
    destination: object

    @property
    def transfer_target(self):
        return str(self.item.pk) + (f"/{self.variant.pk}" if self.variant is not None else "")


def _short_order(book, state):
    row = state.threshold
    return (
        0 if row.variant_id is not None else 1,
        _SCOPE_ORDER[row.scope],
        book.path(row.location_id),
        row.item.internal_id,
        row.variant.internal_id if row.variant is not None else "",
        str(row.pk),
    )


class _Allocation:
    """The shared bookkeeping of one suggestion pass (RPL-3)."""

    def __init__(self, book, visibility):
        self.book = book
        self.visibility = visibility
        self.direct = {}
        self.surplus = {}
        for state in book.states:
            row = state.threshold
            if row.scope != "DIRECT" or not state.active:
                continue
            key = (
                str(row.location_id),
                str(row.item_id),
                str(row.variant_id) if row.variant_id else None,
            )
            self.direct[key] = state
            floor = state.floor
            self.surplus[str(row.pk)] = max(0, state.usable - floor) if floor is not None else 0
        self.stock = {
            (location_id, item_id, unit): quantity
            for (item_id, unit), by_location in book.usable.items()
            for location_id, quantity in by_location.items()
        }
        # Net base units suggested into (+) or out of (-) each location, by exact target; an
        # agency purchase has no location.
        self.moved = defaultdict(int)

    def covered(self, state):
        """What earlier rows already bring into a threshold's scope for its item and variant."""
        row = state.threshold
        scope = self.book.scope_of(row)
        item_id = str(row.item_id)
        if row.variant_id is not None:
            units = {str(row.variant_id)}
        elif self.book.has_variants(item_id):
            # A parent purchase names no variant; it still serves the parent.
            units = {*self.book.units(item_id, None), None}
        else:
            units = {None}
        return sum(
            quantity
            for (location_id, moved_item, unit), quantity in self.moved.items()
            if moved_item == item_id and unit in units and (scope is None or location_id in scope)
        )

    def _caps(self, location_id, item_id, unit):
        caps = [self.stock.get((location_id, item_id, unit), 0)]
        if unit is not None:
            variant_threshold = self.direct.get((location_id, item_id, unit))
            if variant_threshold is not None:
                caps.append(self.surplus[str(variant_threshold.threshold.pk)])
        return min(caps)

    def offer(self, location_id, item_id, units, limit):
        """What a source can give, by exact target, in order, never more than ``limit``."""
        parent = self.direct.get((location_id, item_id, None))
        parent_left = self.surplus[str(parent.threshold.pk)] if parent is not None else None
        taken = []
        for unit in units:
            if limit <= 0:
                break
            cap = self._caps(location_id, item_id, unit)
            if parent_left is not None:
                cap = min(cap, parent_left)
            quantity = min(cap, limit)
            if quantity > 0:
                taken.append((unit, quantity))
                limit -= quantity
                if parent_left is not None:
                    parent_left -= quantity
        return taken

    def take(self, source_id, destination_id, item_id, taken):
        parent = self.direct.get((source_id, item_id, None))
        for unit, quantity in taken:
            self.stock[(source_id, item_id, unit)] -= quantity
            if unit is not None:
                variant_threshold = self.direct.get((source_id, item_id, unit))
                if variant_threshold is not None:
                    self.surplus[str(variant_threshold.threshold.pk)] -= quantity
            if parent is not None:
                self.surplus[str(parent.threshold.pk)] -= quantity
            self.moved[(source_id, item_id, unit)] -= quantity
            self.moved[(destination_id, item_id, unit)] += quantity

    def sources(self, state):
        """Direct thresholds of the same item and variant outside the short scope, with a target
        or maximum, at active ordinary locations the user may draft this transfer from."""
        row = state.threshold
        scope = self.book.scope_of(row)
        item_id = str(row.item_id)
        unit = str(row.variant_id) if row.variant_id else None
        found = []
        for (location_id, source_item, source_unit), source in self.direct.items():
            if source_item != item_id or source_unit != unit or location_id in scope:
                continue
            if source.target is None and source.maximum is None:
                continue
            location = self.book.locations.get(location_id)
            if location is None or location.state != "ACTIVE" or location.kind != "ORDINARY":
                continue
            if not self.visibility.may_transfer(location_id, row.location_id):
                continue
            found.append(source)
        return found


def suggest(user, book=None, *, today=None):
    """The replenishment rows a user may see and act on, and the short thresholds they serve."""
    book = book or Book(user.organization, today=today)
    visibility = Visibility(user)
    short = sorted(
        (
            state
            for state in book.states
            if state.active
            and state.status == BELOW_MINIMUM
            and visibility.may_view(state.threshold)
        ),
        key=lambda state: _short_order(book, state),
    )
    allocation = _Allocation(book, visibility)
    variants = {
        str(variant.pk): variant for variants in book.variants_of.values() for variant in variants
    }
    rows = []
    for state in short:
        threshold = state.threshold
        destination = threshold.location
        if destination is not None and (
            destination.state != "ACTIVE" or destination.kind != "ORDINARY"
        ):
            continue
        need = state.wanted - (state.usable + allocation.covered(state))
        if need <= 0:
            continue
        item_id = str(threshold.item_id)
        destination_id = str(destination.pk) if destination is not None else None
        if destination is not None:
            units = book.units(item_id, threshold.variant_id)
            offers = []
            for source in allocation.sources(state):
                source_id = str(source.threshold.location_id)
                offered = allocation.offer(source_id, item_id, units, need)
                total = sum(quantity for _unit, quantity in offered)
                if total > 0:
                    offers.append((-total, book.path(source_id), source))
            for _total, _path, source in sorted(offers, key=lambda offer: offer[:2]):
                if need <= 0:
                    break
                source_id = str(source.threshold.location_id)
                taken = allocation.offer(source_id, item_id, units, need)
                allocation.take(source_id, destination_id, item_id, taken)
                for unit, quantity in taken:
                    rows.append(
                        Suggestion(
                            kind=TRANSFER,
                            state=state,
                            item=threshold.item,
                            variant=variants.get(unit) if unit is not None else None,
                            quantity=quantity,
                            source=book.locations[source_id],
                            destination=destination,
                        )
                    )
                    need -= quantity
        if need > 0:
            unit = str(threshold.variant_id) if threshold.variant_id else None
            allocation.moved[(destination_id, item_id, unit)] += need
            rows.append(
                Suggestion(
                    kind=PURCHASE,
                    state=state,
                    item=threshold.item,
                    variant=threshold.variant,
                    quantity=need,
                    source=None,
                    destination=destination,
                )
            )
    return short, rows
