"""The posted transaction page and its guided correction (SPEC 10.9 LCR-1 to LCR-4, IAZ-5;
issue #596).

A transaction is shown to a user who may view stock at every location it touches; otherwise it is
not found (IAZ-5). It lists its lines with what each has had taken back, the transaction it
corrects and its corrections. A user with adjust at every location it touches, when the
transaction is corrected here (not a two-stage transfer leg, a transit shortfall or a property
issue or return, which link to their own workflows instead), gets the guided correction: the
quantity to take back from each line, an optional replacement prefilled from the original, and a
reason. When the correction would take stock below zero or below what is held, the page offers to
record the reversal for reconciliation instead (a REVERSAL_IMPOSSIBLE discrepancy). Every change
goes through cya.inventory.corrections, which checks the grants again.
"""

import datetime
import logging
import uuid
from decimal import Decimal

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import backdating, corrections, costs, counts, recall
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.models import (
    LEDGER_DESTINATIONS,
    CostLayer,
    InventoryCount,
    LedgerLine,
    LedgerTransaction,
)
from cya.inventory.receiving import Access
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)

TYPE_LABELS = {
    "RECEIPT": "Receipt",
    "OPENING_BALANCE": "Opening balance",
    "RETURN": "Return",
    "WITHDRAWAL": "Withdrawal",
    "TRANSFER": "Transfer",
    "DISPOSITION": "Disposition",
    "TRANSIT_SHORTFALL": "Closed short in transit",
    "PROPERTY_ASSIGN": "Property issued",
    "PROPERTY_RETURN": "Property returned",
    "CORRECTION": "Correction",
    "COUNT_ADJUSTMENT": "Count adjustment",
}
WORKFLOWS = {
    "COUNT": (
        "This is a count adjustment. It is not corrected: mark its count line for recount, then "
        "reconcile and adjust the recount.",
        "inventory-counts",
    ),
    "TWO_STAGE_TRANSFER": (
        "This is part of a two-stage transfer. Correct it from the transfer: receive or close it, "
        "or return the stock.",
        "inventory-transfers",
    ),
    "PROPERTY": (
        "This is a property issue or return. Correct it from the assignment: return it or record "
        "an incident.",
        "inventory-property",
    ),
    "UNKNOWN": ("This transaction cannot be corrected here.", "inventory-stock"),
}
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
WOULD_GO_NEGATIVE = (
    "This correction would take stock below zero at its date or later. Nothing was changed. "
    "You can record it for reconciliation instead."
)
REFUSALS = {
    "TRANSACTION_NOT_FOUND": "That transaction was not found.",
    "NOT_CORRECTABLE": "This transaction is corrected from its own workflow.",
    "STALE_REVISION": "Someone corrected this transaction meanwhile. Review it and try again.",
    "CORRECTION_REASON_REQUIRED": "Enter the reason for the correction.",
    "INVALID_REASON": "Enter a reason of up to 2,000 characters.",
    "REVERSAL_REQUIRED": "Enter a quantity to take back from at least one line.",
    "INVALID_REVERSALS": INVALID_REQUEST,
    "INVALID_QUANTITY": "Enter each quantity as a whole number greater than zero.",
    "LINE_NOT_FOUND": "A line was not found. Reload the page and try again.",
    "DUPLICATE_LINE": INVALID_REQUEST,
    "EXCEEDS_REMAINING": "A quantity is more than its line has left to take back.",
    "TRANSFER_LEGS_UNPAIRED": "Take both legs of a transfer back by the same quantity.",
    "REPLACEMENT_NOT_ALLOWED": "A correction is not replaced; correct it again instead.",
    "INVALID_REPLACEMENT": "The replacement was not valid.",
    "WOULD_GO_NEGATIVE": WOULD_GO_NEGATIVE,
    "STOCK_HELD": "This correction would take held stock. Release the hold first.",
    "LOCATION_RETIRED": "A location is retired, so stock cannot be put back there.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_NOT_POSTABLE": "Stock cannot be posted to an in-transit location.",
    "LOCATION_QUARANTINED": "Stock in quarantine is moved only by adjust or disposed of.",
    "INSUFFICIENT_STOCK": WOULD_GO_NEGATIVE,
    "STOCK_EXPIRED": "Expired stock cannot be issued or moved out of quarantine.",
    "INVALID_LINES": "The replacement needs at least one line.",
    "INVALID_LINE": "A replacement line was not valid.",
    "INVALID_DESTINATION": "Choose the withdrawal's destination.",
    "DESTINATION_EXPLANATION_REQUIRED": "Explain the Other destination.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_ITEM_INACTIVE": "An item or variant is inactive.",
    "DUPLICATE_STOCK_GROUP": "A stock group is named twice in the replacement.",
    "LOT_REQUIRED": "Enter the lot.",
    "LOT_NOT_TRACKED": "This item does not track lots.",
    "EXPIRY_REQUIRED": "Enter the expiry date.",
    "EXPIRY_NOT_TRACKED": "This item does not track expiry dates.",
    "INVALID_COST": "Enter the cost as a number.",
}
RECONCILE_REFUSALS = {
    "CORRECTION_REASON_REQUIRED": "Enter the reason for the reconciliation.",
    "INVALID_REASON": "Enter a reason of up to 2,000 characters.",
    "INVALID_QUANTITY": "Enter the quantity as a whole number greater than zero.",
    "LINE_NOT_FOUND": "A line was not found. Reload the page and try again.",
    "EXCEEDS_REMAINING": "The quantity is more than the line has left to take back.",
    "NOT_CORRECTABLE": "This transaction is corrected from its own workflow.",
}


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _unavailable(request):
    return render(
        request,
        "inventory/transaction.html",
        {
            "title": "Transaction unavailable",
            "error": "The transaction could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _locations(lines):
    found = set()
    for line in lines:
        found.add(str(line.location_id))
        if line.counterpart_location_id is not None:
            found.add(str(line.counterpart_location_id))
    return found


def _visible(user, access, transaction_id):
    """The transaction and its lines, when the user may view stock wherever it moved stock."""
    try:
        transaction_id = canonical_id(transaction_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        LedgerTransaction.objects.filter(organization_id=user.organization_id, pk=transaction_id)
        .select_related("actor_user", "command", "corrects")
        .first()
    )
    if row is None:
        raise Http404
    lines = list(
        LedgerLine.objects.filter(ledger_transaction_id=row.pk)
        .select_related("item", "variant", "location", "counterpart_location")
        .order_by("line_number")
    )
    if not lines or not all(access.may("view_stock", pk) for pk in _locations(lines)):
        raise Http404
    return row, lines


def viewable(user, access, transaction_ids):
    """The transactions of these whose page this viewer may open, by the rule of ``_visible``."""
    places = {}
    for line in LedgerLine.objects.filter(
        organization_id=user.organization_id,
        ledger_transaction_id__in={pk for pk in transaction_ids if pk},
    ):
        places.setdefault(line.ledger_transaction_id, []).append(line)
    return {
        pk
        for pk, lines in places.items()
        if all(access.may("view_stock", place) for place in _locations(lines))
    }


def _whole(value):
    value = (value or "").strip()
    if not value:
        return None
    try:
        number = int(value)
    except ValueError:
        raise CommandRefused("INVALID_QUANTITY") from None
    if number < 0:
        raise CommandRefused("INVALID_QUANTITY")
    return number or None


def _reversals(post, lines):
    found = []
    for line in lines:
        quantity = _whole(post.get(f"reverse-{line.pk}"))
        if quantity is not None:
            found.append({"line_id": str(line.pk), "quantity": quantity})
    return found


def _replacement(post, row, lines):
    """The replacement rows the user filled: one per original line, item fixed, quantity blank
    for none; None when no row has a quantity."""
    if post.get("replace") != "1" or row.transaction_type == "CORRECTION":
        return None
    found = []
    for line in lines:
        if row.transaction_type == "TRANSFER" and line.base_quantity > 0:
            continue  # a transfer's replacement names each source once, with its destination
        quantity = _whole(post.get(f"replace-{line.pk}-quantity"))
        if quantity is None:
            continue
        values = {
            "item_id": str(line.item_id),
            "variant_id": str(line.variant_id) if line.variant_id else None,
            "location_id": post.get(f"replace-{line.pk}-location") or str(line.location_id),
            "quantity": quantity,
            "unit_conversion_id": None,
            "lot": post.get(f"replace-{line.pk}-lot", line.lot),
            "expiry": post.get(f"replace-{line.pk}-expiry") or None,
        }
        if row.transaction_type == "TRANSFER":
            values["destination_location_id"] = post.get(f"replace-{line.pk}-destination") or str(
                line.counterpart_location_id
            )
        if row.transaction_type in corrections.INCOMING_TYPES - {"RETURN"}:
            cost = (post.get(f"replace-{line.pk}-cost") or "").strip()
            values["unit_cost"] = cost or None
        found.append(values)
    if not found:
        return None
    replacement = {"lines": found}
    if row.transaction_type == "WITHDRAWAL":
        replacement["destination"] = post.get("replace-destination") or row.destination
        replacement["destination_text"] = post.get("replace-destination-text", "")
    return replacement


def _expiry(value):
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise CommandRefused("INVALID_EXPIRY") from None


def _shown_lines(access, row, lines, taken):
    """Each line with what it has had taken back and has left, and, for a replacement of an
    incoming line, its layer's current cost per base unit as the default cost where the user may
    enter costs (CST-3); elsewhere the replacement's cost stays unknown until finance corrects it."""
    layers = {}
    if row.transaction_type in corrections.INCOMING_TYPES - {"RETURN"}:
        layers = {
            layer.ledger_line_id: layer
            for layer in CostLayer.objects.filter(ledger_line__in=[line.pk for line in lines])
        }
    shown = []
    for line in lines:
        line.taken_back = taken.get(str(line.pk), 0)
        line.remaining = abs(line.base_quantity) - line.taken_back
        line.default_cost = ""
        layer = layers.get(line.pk)
        if layer is not None and access.may("financial_manage", str(line.location_id)):
            cost = costs.unit_cost(layer)
            if cost is not None:
                line.default_cost = str(cost.quantize(Decimal("0.0001")))
        shown.append(line)
    return shown


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def transaction_detail(request, transaction_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status, offer_reconcile = None, 200, False
    try:
        access = Access(user)
        row, lines = _visible(user, access, transaction_id)
        locations = _locations(lines)
        workflow = corrections.workflow(row)
        can_correct = workflow is None and all(access.may("adjust", pk) for pk in locations)
        # LCR-3 (#597): a correction is effective at this transaction's instant, so beyond the
        # agency's backdating window it also needs the override at each location it touches.
        # The command checks the locations a correction actually touches; the page only says so,
        # and withholds the form when the override is held at none of them.
        needs_override = can_correct and backdating.beyond(
            row.effective_at, timezone.now(), backdating.window_hours(user.organization_id)
        )
        override_at = (
            {pk for pk in locations if access.may("backdate_beyond_window", pk)}
            if needs_override
            else set()
        )
        needs_override = needs_override and override_at != set(locations)
        can_correct = can_correct and not (needs_override and not override_at)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("transaction unavailable (%s)", type(failure).__name__)
        return _unavailable(request)
    if request.method == "POST":
        action = request.POST.get("action", "")
        if not can_correct:
            return _forbidden(request)
        if action not in {"correct", "reconcile"}:
            error, status = INVALID_REQUEST, 400
        else:
            try:
                context = _context(user, _operation_id(request))
                if action == "correct":
                    reversals = _reversals(request.POST, lines)
                    replacement = _replacement(request.POST, row, lines)
                    if replacement is not None:
                        for values in replacement["lines"]:
                            values["expiry"] = _expiry(values["expiry"])
                    revision = int(request.POST.get("revision") or -1)

                    def command():
                        return corrections.correct_transaction(
                            transaction_id=str(row.pk),
                            revision=revision,
                            reversals=reversals,
                            replacement=replacement,
                            reason=request.POST.get("reason", ""),
                            **context,
                        )

                    messages = REFUSALS
                else:
                    line_id = request.POST.get("line_id", "")
                    quantity = _whole(request.POST.get("quantity"))

                    def command():
                        return corrections.record_reversal_impossible(
                            transaction_id=str(row.pk),
                            line_id=line_id,
                            quantity=quantity,
                            reason=request.POST.get("reason", ""),
                            **context,
                        )

                    messages = RECONCILE_REFUSALS
            except (CommandRefused, ValueError):
                error, status = INVALID_REQUEST, 400
            else:
                error, refused, result = _run(request, user, command, messages)
                if refused == 403:
                    return _forbidden(request)
                if error is None:
                    if action == "reconcile":
                        return HttpResponseRedirect(reverse("inventory-discrepancies") + "?saved=1")
                    target = reverse("inventory-transaction", args=[row.pk])
                    held = "&released=1" if result.body.get("not_restored") else ""
                    return HttpResponseRedirect(f"{target}?saved=1{held}")
                status = refused
                offer_reconcile = action == "correct" and error == WOULD_GO_NEGATIVE
    try:
        taken = corrections.reversed_quantities(lines)
        corrected_by = list(
            LedgerTransaction.objects.filter(corrects_id=row.pk)
            .select_related("actor_user")
            .order_by("recorded_at", "id")
        )
        for other in [*corrected_by, *([row.corrects] if row.corrects else [])]:
            other.type_label = TYPE_LABELS.get(other.transaction_type, other.transaction_type)
        # CNT-4 (#599): a count adjustment names its count, linked where the user may see it.
        adjusted_count = None
        if row.count_line_id is not None:
            count_row = InventoryCount.objects.filter(
                organization_id=user.organization_id, lines__pk=row.count_line_id
            ).first()
            if count_row is not None and counts.may_view(access, count_row):
                adjusted_count = count_row
        context = {
            "title": f"Transaction: {TYPE_LABELS.get(row.transaction_type, row.transaction_type)}",
            "row": row,
            "type_label": TYPE_LABELS.get(row.transaction_type, row.transaction_type),
            "destination_label": recall._destination(row) if row.destination else "",
            "lines": _shown_lines(access, row, lines, taken),
            "corrected_by": corrected_by,
            "adjusted_count": adjusted_count,
            "workflow": WORKFLOWS.get(workflow) if workflow else None,
            "can_correct": can_correct,
            "needs_override": needs_override,
            "can_replace": can_correct and row.transaction_type != "CORRECTION",
            "revision": corrections.correction_count(row),
            "destinations": LEDGER_DESTINATIONS,
            "error": error,
            "offer_reconcile": offer_reconcile,
            "saved": request.GET.get("saved") if error is None else None,
            "released": request.GET.get("released") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("transaction page unavailable")
        return _unavailable(request)
    return render(request, "inventory/transaction.html", context, status=status)
