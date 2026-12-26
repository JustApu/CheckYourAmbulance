"""Stock holds and their event-derived state (SPEC 10.8 MOV-12, issue #595).

A hold is placed by a user with *adjust* at its scope. Item and lot holds cover current and future
matching stock; a quantity hold is allocated to exact stock groups when it is placed and can cover
only part of a group. Every placement and transition is append-only history: the stock_hold row is
immutable and stock_hold_event records PLACED, RELEASED and DISPOSED. Disposing held stock remains
the #594 disposition path, which already needs *adjust* and writes the DISPOSED events here. A
guided correction (#596) that takes a disposition back gives the held units it disposed back to
their hold (RESTORED), and one that takes that back again removes them (UNRESTORED); a quantity
hold's outstanding amount is its quantity less released, disposed and unrestored, plus restored.

Quantities are base units. Scope is the agency, or one location and its descendants, like the
grant paths in IAZ-1. ``held_quantities`` is the shared read used by stock, allocation and the
ledger so all three agree on what is held; it is not a reservation and writes nothing.
"""

import datetime
from dataclasses import dataclass

from django.db.models import Q

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import stock
from cya.inventory.access import effective_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    MAX_LOT,
    CatalogItem,
    CatalogVariant,
    StockBalance,
    StockHold,
    StockHoldEvent,
    StorageLocation,
)

MAX_HOLD_GROUPS = 200
MAX_HOLD_SCAN = 5000
MAX_REASON = 1000


# Values ---------------------------------------------------------------------------------------


def _text(value, *, limit, reason, multiline=False):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise CommandRefused(reason)
    value = value.replace("\r\n", "\n").strip()
    if any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise CommandRefused(reason)
    if not multiline and "\n" in value:
        raise CommandRefused(reason)
    return value


def _id(value, reason):
    if value is None or value == "":
        return None
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise CommandRefused(reason) from None


def _required_id(value, reason):
    found = _id(value, reason)
    if found is None:
        raise CommandRefused(reason)
    return found


def _date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime.datetime):
        raise CommandRefused("INVALID_EXPIRY")
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            pass
    raise CommandRefused("INVALID_EXPIRY")


def _quantity(value, reason="INVALID_QUANTITY"):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10**12:
        raise CommandRefused(reason)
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


# Hold state ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class HoldState:
    hold: object
    active: bool
    outstanding: int | None


def _events_by_hold(holds):
    found = {str(hold.pk): [] for hold in holds}
    rows = StockHoldEvent.objects.filter(hold_id__in=list(found)).order_by("hold_id", "sequence")
    for event in rows:
        found[str(event.hold_id)].append(event)
    return found


def hold_states(holds):
    """The event-derived state of each hold, in the order given."""
    holds = list(holds)
    events = _events_by_hold(holds)
    states = []
    for hold in holds:
        history = events[str(hold.pk)]
        if hold.target_kind == "QUANTITY":
            used = sum(
                event.quantity or 0
                for event in history
                if event.event_type in {"RELEASED", "DISPOSED", "UNRESTORED"}
            ) - sum(event.quantity or 0 for event in history if event.event_type == "RESTORED")
            outstanding = max(0, (hold.quantity or 0) - used)
            states.append(HoldState(hold, outstanding > 0, outstanding))
            continue
        released = any(event.event_type == "RELEASED" for event in history)
        states.append(HoldState(hold, not released, None))
    return states


def active_total(user):
    """How many active holds ``user`` may see, in full."""
    from cya.inventory.receiving import Access

    access = Access(user)
    released = StockHoldEvent.objects.filter(event_type="RELEASED").values("hold_id")
    # A quantity hold may be released in part, so its events decide.
    rows = (
        StockHold.objects.filter(organization_id=user.organization_id)
        .filter(Q(target_kind="QUANTITY") | ~Q(pk__in=released))
        .select_related("balance")
    )
    return sum(state.active and may_view(access, state.hold) for state in hold_states(rows))


def _location_parents(organization_id):
    return {
        str(pk): str(parent) if parent else None
        for pk, parent in StorageLocation.objects.filter(
            organization_id=organization_id
        ).values_list("pk", "parent_id")
    }


def _in_scope(hold, location_id, parents):
    if hold.scope == "AGENCY":
        return True
    current = str(location_id)
    seen = set()
    while current is not None and current not in seen:
        if str(hold.location_id) == current:
            return True
        seen.add(current)
        current = parents.get(current)
    return False


def _item_matches(hold, balance):
    if str(hold.item_id) != str(balance.item_id):
        return False
    if hold.variant_id is not None and str(hold.variant_id) != str(balance.variant_id):
        return False
    return True


def _load_for_balances(balances):
    balances = list(balances)
    if not balances:
        return [], {}
    organization_ids = {str(row.organization_id) for row in balances}
    if len(organization_ids) != 1:
        raise ValueError("balances span agencies")
    organization_id = organization_ids.pop()
    item_ids = {row.item_id for row in balances}
    balance_ids = {row.pk for row in balances}
    holds = list(
        StockHold.objects.filter(organization_id=organization_id, item_id__in=item_ids)
        .filter(
            # Item/lot holds can cover any group of their item; quantity holds name exact groups.
            models_q_item_or_lot() | models_q_quantity(balance_ids)
        )
        .select_related("location", "balance")
    )
    return holds, {str(row.pk): row for row in balances}


def models_q_item_or_lot():
    from django.db.models import Q

    return Q(target_kind__in=("ITEM", "LOT"))


def models_q_quantity(balance_ids):
    from django.db.models import Q

    return Q(target_kind="QUANTITY", balance_id__in=balance_ids)


def held_quantities(balances):
    """How much of each balance is held, keyed by balance id (LOT-4, MOV-12).

    An active item or lot hold covers the whole group. Quantity holds cover their allocated
    quantity; overlapping quantity holds are capped at the physical quantity. The result is
    deliberately independent of expiry and location kind: callers combine it with those reasons.
    """
    holds, by_id = _load_for_balances(balances)
    if not holds:
        return {balance_id: 0 for balance_id in by_id}
    parents = _location_parents(next(iter(by_id.values())).organization_id)
    states = hold_states(holds)
    held = {balance_id: 0 for balance_id in by_id}
    for state in states:
        if not state.active:
            continue
        hold = state.hold
        for balance_id, balance in by_id.items():
            if hold.target_kind == "QUANTITY":
                if str(hold.balance_id) != balance_id:
                    continue
                amount = state.outstanding or 0
            else:
                if not _in_scope(hold, balance.location_id, parents):
                    continue
                if not _item_matches(hold, balance):
                    continue
                if hold.target_kind == "LOT" and hold.lot != balance.lot:
                    continue
                amount = balance.quantity
            if amount >= balance.quantity:
                held[balance_id] = balance.quantity
            else:
                held[balance_id] = min(balance.quantity, held[balance_id] + amount)
    return held


def available_quantities(balances):
    """Physical quantity less held quantity for each balance, never below zero."""
    balances = list(balances)
    held = held_quantities(balances)
    return {str(row.pk): max(0, row.quantity - held.get(str(row.pk), 0)) for row in balances}


def may_view(access, hold):
    """Whether a user (their receiving.Access) may see a hold: view stock where it applies, at
    the held stock group's location for a quantity hold, at any location for an agency hold,
    else at the scope location or beneath it (IAZ-1, IAZ-5)."""
    if hold.target_kind == "QUANTITY":
        return hold.balance_id is not None and access.may(
            "view_stock", str(hold.balance.location_id)
        )
    if hold.scope == "AGENCY":
        return any(access.may("view_stock", pk) for pk in access.parents)
    if hold.location_id is None:
        return False
    return any(
        access.may("view_stock", location_id)
        for location_id in location_subtree(hold.organization_id, hold.location_id)
    )


def has_active_hold_for_scope(hold, user):
    """Whether ``user`` may release a hold at its scope (MOV-12)."""
    if hold.scope == "AGENCY":
        return stock.allowed_at_root(user, "adjust")
    return effective_access(
        user=user, permission="adjust", location_id=str(hold.location_id)
    ).allowed


# Placement -----------------------------------------------------------------------------------


def _target(organization_id, target_kind, item_id, variant_id, lot, expiry, quantity):
    if target_kind not in {"ITEM", "LOT", "QUANTITY"}:
        raise CommandRefused("INVALID_HOLD_TARGET")
    item_id = _required_id(item_id, "CATALOG_ITEM_NOT_FOUND")
    item = CatalogItem.objects.filter(organization_id=organization_id, pk=item_id).first()
    if item is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    variant = None
    variants = CatalogVariant.objects.filter(organization_id=organization_id, item=item)
    if variant_id is not None and variant_id != "":
        variant = variants.filter(pk=_required_id(variant_id, "CATALOG_VARIANT_NOT_FOUND")).first()
        if variant is None:
            raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    elif target_kind == "QUANTITY" and variants.exists():
        raise CommandRefused("VARIANT_REQUIRED")
    if item.kind != "INVENTORY":
        raise CommandRefused("ITEM_NOT_STOCKED")
    if item.tracking_mode == "INDIVIDUAL":
        raise CommandRefused("ITEM_IS_ASSET")
    if target_kind == "ITEM":
        # An item hold names no lot, expiry or quantity: a stale or malformed quantity is refused,
        # never widened to the whole item.
        if lot not in (None, "") or expiry not in (None, "") or quantity not in (None, ""):
            raise CommandRefused("INVALID_HOLD_TARGET")
        lot, expiry, quantity = "", None, None
    elif target_kind == "LOT":
        if lot is None:
            lot = ""
        if not isinstance(lot, str) or len(lot) > MAX_LOT:
            raise CommandRefused("INVALID_LOT")
        if expiry not in (None, "") or quantity not in (None, ""):
            raise CommandRefused("INVALID_HOLD_TARGET")
        expiry, quantity = None, None
    else:
        if lot is not None and (not isinstance(lot, str) or len(lot) > MAX_LOT):
            raise CommandRefused("INVALID_LOT")
        expiry = _date(expiry)
        quantity = _quantity(quantity)
    return item, variant, lot, expiry, quantity


def _scope(organization_id, scope, location_id, actor):
    user = actor.user
    if scope not in {"AGENCY", "LOCATION"}:
        raise CommandRefused("INVALID_HOLD_SCOPE")
    if scope == "AGENCY":
        if location_id not in (None, ""):
            raise CommandRefused("INVALID_HOLD_SCOPE")
        if not stock.allowed_at_root(user, "adjust"):
            raise CommandDenied(actor)
        return None
    location_id = _required_id(location_id, "LOCATION_NOT_FOUND")
    location = StorageLocation.objects.filter(
        organization_id=organization_id, pk=location_id
    ).first()
    if location is None:
        raise CommandRefused("LOCATION_NOT_FOUND")
    if location.state != "ACTIVE":
        raise CommandRefused("LOCATION_RETIRED")
    if not effective_access(user=user, permission="adjust", location_id=location_id).allowed:
        raise CommandDenied(actor)
    return location


def location_subtree(organization_id, location):
    """The ids of a location (a row or its id) and every location below it."""
    root = str(getattr(location, "pk", location))
    parents = _location_parents(organization_id)
    found = []
    for candidate in parents:
        current = candidate
        seen = set()
        while current is not None and current not in seen:
            if current == root:
                found.append(candidate)
                break
            seen.add(current)
            current = parents.get(current)
    return found


def _allocate_quantity(actor, organization_id, *, item, variant, lot, expiry, location, quantity):
    user = actor.user
    if location is None:
        if not stock.allowed_at_root(user, "view_stock"):
            raise CommandDenied(actor)
        location_ids = None
    else:
        if not effective_access(
            user=user, permission="view_stock", location_id=str(location.pk)
        ).allowed:
            raise CommandDenied(actor)
        location_ids = location_subtree(organization_id, location)
    rows = StockBalance.objects.filter(
        organization_id=organization_id,
        item=item,
        quantity__gt=0,
    )
    if variant is not None:
        rows = rows.filter(variant=variant)
    else:
        rows = rows.filter(variant__isnull=True)
    if lot is not None:
        rows = rows.filter(lot=lot)
    if expiry is not None:
        rows = rows.filter(expiry=expiry)
    # IAZ-1: every balance read needs view stock at its own location; an explicit DENY at a
    # descendant overrides access inherited from the scope (#686), so the scope check above is
    # not enough on its own.
    viewable = set(stock.viewable_location_ids(user))
    location_ids = [
        pk for pk in (viewable if location_ids is None else location_ids) if pk in viewable
    ]
    rows = rows.filter(location_id__in=location_ids)
    rows = list(
        rows.exclude(location__kind="IN_TRANSIT").select_related("location")[: MAX_HOLD_SCAN + 1]
    )
    if len(rows) > MAX_HOLD_SCAN:
        raise CommandRefused("TOO_MANY_STOCK_GROUPS")
    if not rows:
        raise CommandRefused("INSUFFICIENT_STOCK")
    from cya.inventory import allocation

    available = available_quantities(rows)
    keys = allocation._fifo_keys(rows)
    ordered = sorted(rows, key=lambda row: keys[str(row.pk)])
    chosen = []
    remaining = quantity
    for row in ordered:
        if remaining <= 0:
            break
        amount = min(remaining, available.get(str(row.pk), 0))
        if amount <= 0:
            continue
        chosen.append((row, amount))
        remaining -= amount
        if len(chosen) > MAX_HOLD_GROUPS:
            raise CommandRefused("TOO_MANY_STOCK_GROUPS")
    if remaining:
        raise CommandRefused("INSUFFICIENT_STOCK")
    return chosen


def snapshot(hold):
    return {
        "hold_id": str(hold.pk),
        "batch_id": str(hold.batch_id),
        "scope": hold.scope,
        "location_id": str(hold.location_id) if hold.location_id else None,
        "target_kind": hold.target_kind,
        "item_id": str(hold.item_id),
        "variant_id": str(hold.variant_id) if hold.variant_id else None,
        "lot": hold.lot,
        "expiry": hold.expiry.isoformat() if hold.expiry else None,
        "quantity": hold.quantity,
        "balance_id": str(hold.balance_id) if hold.balance_id else None,
        "reason": hold.reason,
        "recorded_at": instant(hold.recorded_at),
    }


def _append_event(
    receipt, current, hold, event_type, *, quantity=None, reason="", extra=None, restores=None
):
    previous = StockHoldEvent.objects.filter(hold=hold).order_by("-sequence").first()
    values = snapshot(hold)
    if extra:
        values.update(extra)
    return StockHoldEvent.objects.create(
        organization_id=hold.organization_id,
        hold=hold,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        quantity=quantity,
        reason=reason,
        snapshot=values,
        recorded_at=receipt.recorded_at,
        restores_event=restores,
    )


def place_hold(
    *,
    target_kind,
    scope,
    item_id,
    reason,
    variant_id=None,
    lot=None,
    expiry=None,
    quantity=None,
    location_id=None,
    **context,
):
    """Place an item, lot or quantity hold (MOV-12)."""
    org_id = context["organization_id"]
    target_kind = str(target_kind or "").upper()
    scope = str(scope or "").upper()
    reason = _text(reason, limit=MAX_REASON, reason="HOLD_REASON_REQUIRED", multiline=True)
    if not reason:
        raise CommandRefused("HOLD_REASON_REQUIRED")
    batch_id = new_id()

    def build(actor):
        item, variant, lot_value, expiry_value, quantity_value = _target(
            org_id, target_kind, item_id, variant_id, lot, expiry, quantity
        )
        location = _scope(org_id, scope, location_id, actor)
        if target_kind == "QUANTITY":
            allocations = _allocate_quantity(
                actor,
                org_id,
                item=item,
                variant=variant,
                lot=lot_value,
                expiry=expiry_value,
                location=location,
                quantity=quantity_value,
            )
            rows = [
                {
                    "id": new_id(),
                    "balance": balance,
                    "lot": balance.lot,
                    "expiry": balance.expiry,
                    "quantity": amount,
                }
                for balance, amount in allocations
            ]
        else:
            rows = [
                {
                    "id": new_id(),
                    "balance": None,
                    "lot": lot_value,
                    "expiry": None,
                    "quantity": None,
                }
            ]
        audit = {}

        def apply(receipt, current):
            holds = []
            for values in rows:
                balance = values["balance"]
                hold = StockHold.objects.create(
                    id=values["id"],
                    organization_id=org_id,
                    batch_id=batch_id,
                    scope=scope,
                    location=location,
                    target_kind=target_kind,
                    item=item,
                    variant=variant,
                    lot=values["lot"],
                    expiry=values["expiry"],
                    quantity=values["quantity"],
                    balance=balance,
                    reason=reason,
                    command=receipt,
                    actor_user=current.user,
                    actor_roles_at_time=list(current.roles),
                    actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                    recorded_at=receipt.recorded_at,
                )
                holds.append(hold)
            placed = [
                _append_event(
                    receipt,
                    current,
                    hold,
                    "PLACED",
                    quantity=hold.quantity if target_kind == "QUANTITY" else None,
                )
                for hold in holds
            ]
            audit["batch_id"] = str(batch_id)
            audit["holds"] = [snapshot(hold) for hold in holds]
            # IRP-1 (issue #602): one notice for the placement, sourced to its first event.
            from cya.inventory import notices

            notices.hold(receipt, holds, placed[0], event="inventory.hold_placed")

        first_id = rows[0]["id"]
        return Plan(
            response_body={
                "hold_batch_id": str(batch_id),
                "hold_ids": [row["id"] for row in rows],
                "target_kind": target_kind,
                "scope": scope,
                "quantity": quantity_value if target_kind == "QUANTITY" else None,
            },
            apply=apply,
            target_type="STOCK_HOLD",
            target_id=first_id,
            new_snapshot={"schema_version": 1, "values": audit},
        )

    request = {
        "target_kind": target_kind,
        "scope": scope,
        "item_id": item_id,
        "variant_id": variant_id,
        "lot": lot,
        "expiry": expiry.isoformat() if isinstance(expiry, datetime.date) else expiry,
        "quantity": quantity,
        "location_id": location_id,
        "reason": reason,
    }
    return _run(context, "STOCK_HOLD_PLACE", request, build)


def _release_state(hold):
    return hold_states([hold])[0]


def release_hold(*, hold_id, **context):
    """Release one hold (MOV-12), for a quantity row its full outstanding amount."""
    org_id = context["organization_id"]
    hold_id = _required_id(hold_id, "HOLD_NOT_FOUND")

    def build(actor):
        hold = (
            StockHold.objects.select_for_update().filter(organization_id=org_id, pk=hold_id).first()
        )
        if hold is None:
            raise CommandRefused("HOLD_NOT_FOUND")
        if not has_active_hold_for_scope(hold, actor.user):
            raise CommandDenied(actor)
        state = _release_state(hold)
        if not state.active:
            raise CommandRefused("HOLD_NOT_ACTIVE")
        quantity = state.outstanding if hold.target_kind == "QUANTITY" else None
        prior = snapshot(hold)
        audit = {}

        def apply(receipt, current):
            event = _append_event(
                receipt,
                current,
                hold,
                "RELEASED",
                quantity=quantity,
                extra={"released_quantity": quantity},
            )
            audit["hold"] = snapshot(hold)
            audit["released_quantity"] = quantity
            audit["event_id"] = str(event.pk)
            from cya.inventory import notices

            notices.hold(receipt, [hold], event, event="inventory.hold_released")

        return Plan(
            response_body={"hold_id": str(hold.pk), "released_quantity": quantity},
            apply=apply,
            target_type="STOCK_HOLD",
            target_id=str(hold.pk),
            prior_snapshot={"schema_version": 1, "values": prior},
            new_snapshot={"schema_version": 1, "values": audit},
        )

    return _run(
        context,
        "STOCK_HOLD_RELEASE",
        {"hold_id": hold_id},
        build,
    )


# Disposal integration -------------------------------------------------------------------------


def consume_disposed(receipt, current, ledger_lines, disposition_id):
    """Reduce quantity holds for stock a posted disposition removed (MOV-12).

    Held units are treated as disposed first within each exact group; a disposition may still
    remove unheld stock from a partly held group. Returns the consumed holds for the disposition's
    audit snapshot. Item/lot holds stay active for future matching stock and need no quantity
    transition.
    """
    removals = {}
    for line in ledger_lines:
        if line.base_quantity >= 0:
            continue
        removals[str(line.balance_id)] = removals.get(str(line.balance_id), 0) + (
            -line.base_quantity
        )
    if not removals:
        return []
    active = [
        state
        for state in hold_states(
            StockHold.objects.filter(
                organization_id=receipt.organization_id,
                target_kind="QUANTITY",
                balance_id__in=list(removals),
            ).order_by("recorded_at", "id")
        )
        if state.active and str(state.hold.balance_id) in removals
    ]
    consumed = []
    for state in active:
        remaining = removals.get(str(state.hold.balance_id), 0)
        if remaining <= 0:
            continue
        amount = min(remaining, state.outstanding or 0)
        if amount <= 0:
            continue
        _append_event(
            receipt,
            current,
            state.hold,
            "DISPOSED",
            quantity=amount,
            reason="Disposed by disposition",
            extra={
                "disposition_id": str(disposition_id),
                "disposed_quantity": amount,
                "outstanding_after": (state.outstanding or 0) - amount,
            },
        )
        consumed.append(
            {
                "hold_id": str(state.hold.pk),
                "balance_id": str(state.hold.balance_id),
                "quantity": amount,
            }
        )
        removals[str(state.hold.balance_id)] = remaining - amount
    return consumed


# Corrections (#596) -----------------------------------------------------------------------------


def _released(hold_ids):
    return {
        str(pk)
        for pk in StockHoldEvent.objects.filter(
            hold_id__in=list(hold_ids), event_type="RELEASED"
        ).values_list("hold_id", flat=True)
    }


def _net(events, restored):
    """What of each event is still in force: a DISPOSED event's restored less unrestored units,
    or a RESTORED event's unrestored units (``restored`` False)."""
    found = {str(event.pk): 0 for event in events}
    if not found:
        return found
    if restored:
        rows = StockHoldEvent.objects.filter(
            restores_event_id__in=list(found), event_type="RESTORED"
        )
        restorations = list(rows)
        for row in restorations:
            found[str(row.restores_event_id)] += row.quantity
        if restorations:
            undone = StockHoldEvent.objects.filter(
                restores_event_id__in=[row.pk for row in restorations], event_type="UNRESTORED"
            ).values_list("restores_event_id", "quantity")
            parent = {str(row.pk): str(row.restores_event_id) for row in restorations}
            for restored_id, quantity in undone:
                found[parent[str(restored_id)]] -= quantity
        return found
    for restored_id, quantity in StockHoldEvent.objects.filter(
        restores_event_id__in=list(found), event_type="UNRESTORED"
    ).values_list("restores_event_id", "quantity"):
        found[str(restored_id)] += quantity
    return found


def plan_restorations(balance_id, disposition_command_id, quantity):
    """The holds a correction gives back ``quantity`` units of a disposition's stock group to.

    Held units come back first, in the reverse of the order the disposition took them (MOV-12):
    each DISPOSED event of that disposition in the group gives back what it disposed and has not
    had back yet. A hold released since gets nothing back; its stock returns unheld. Returns
    ``(restorations, not_restored)``: (DISPOSED event, quantity) pairs and the released holds' ids.
    """
    events = list(
        StockHoldEvent.objects.filter(
            command_id=disposition_command_id,
            event_type="DISPOSED",
            hold__balance_id=balance_id,
        )
        .select_related("hold")
        .order_by("-hold__recorded_at", "-hold_id")
    )
    released = _released(event.hold_id for event in events)
    restored = _net(events, restored=True)
    plan, not_restored = [], []
    for event in events:
        if quantity <= 0:
            break
        if str(event.hold_id) in released:
            not_restored.append(str(event.hold_id))
            continue
        amount = min(quantity, event.quantity - restored[str(event.pk)])
        if amount > 0:
            plan.append((event, amount))
            quantity -= amount
    return plan, sorted(set(not_restored))


def plan_unrestorations(balance_id, correction_command_id, quantity):
    """What a correction takes back of the holds an earlier correction restored in one group.

    Restored held units come off first, newest first: each RESTORED event of that correction in
    the group gives up what it restored and has not given up yet, at most the hold's outstanding
    amount. A hold released since needs nothing: its release already covered the restored units.
    Returns ``(unrestorations, not_unrestored)``: (RESTORED event, quantity) pairs and the released
    holds' ids.
    """
    events = list(
        StockHoldEvent.objects.filter(
            command_id=correction_command_id,
            event_type="RESTORED",
            hold__balance_id=balance_id,
        )
        .select_related("hold")
        .order_by("-hold__recorded_at", "-hold_id")
    )
    released = _released(event.hold_id for event in events)
    undone = _net(events, restored=False)
    states = {str(state.hold.pk): state for state in hold_states(event.hold for event in events)}
    plan, not_unrestored = [], []
    for event in events:
        if quantity <= 0:
            break
        if str(event.hold_id) in released:
            not_unrestored.append(str(event.hold_id))
            continue
        outstanding = states[str(event.hold_id)].outstanding or 0
        amount = min(quantity, event.quantity - undone[str(event.pk)], outstanding)
        if amount > 0:
            plan.append((event, amount))
            quantity -= amount
    return plan, sorted(set(not_unrestored))


def write_restorations(receipt, current, correction_id, restorations, unrestorations):
    """Write a running correction's RESTORED and UNRESTORED events, after its CORRECTION
    transaction; returns them for its audit snapshot."""
    written = []
    for event_type, rows in (("RESTORED", restorations), ("UNRESTORED", unrestorations)):
        for source, amount in rows:
            hold = StockHold.objects.get(pk=source.hold_id)
            _append_event(
                receipt,
                current,
                hold,
                event_type,
                quantity=amount,
                reason="Restored by correction"
                if event_type == "RESTORED"
                else "Restoration taken back by correction",
                extra={"correction_id": str(correction_id), "quantity": amount},
                restores=source,
            )
            written.append(
                {
                    "event_type": event_type,
                    "hold_id": str(hold.pk),
                    "balance_id": str(hold.balance_id),
                    "quantity": amount,
                }
            )
    return written
