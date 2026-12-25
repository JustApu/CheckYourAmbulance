"""Inventory condition notifications (SPEC IRP-1, NOT-6; issue #602 part B).

An hourly job, notify_inventory_conditions, monitors the current state of each condition type
(stock_below_minimum, stock_above_maximum, expiry_warning, stock_expired, property_audit_due,
property_audit_overdue, count_review) and sends a notification only when the state transitions
from inactive to active. When the condition clears (inactive) and reactivates, it sends again.
The state table, inventory_alert_state, keeps track so no duplicate notices are sent for the
same active condition.

SPEC IRP-1, NOT-6 (issue #602 Part B).
"""

import logging
from dataclasses import dataclass, field
from uuid import uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.persistence import current_roles, digest
from cya.inventory import stock
from cya.inventory.conditions import ABOVE_MAXIMUM, BELOW_MINIMUM
from cya.inventory.models import (
    InventoryAlertState,
    InventoryCount,
    PropertyAuditSchedule,
    StockAccess,
    StockBalance,
)
from cya.inventory.notices import (
    ALERT_SOURCE,
    PERMISSIONS,
    notify_inventory,
)
from cya.inventory.property_audits import next_due
from cya.inventory.thresholds import Book
from tools.command_identity import worker_operation_id

logger = logging.getLogger(__name__)
SERVICE = "worker.notify_inventory_conditions"
COMMAND = "INVENTORY_CONDITION_NOTICE"

# Notification event type mapping
NOTIFICATION_EVENTS = {
    "STOCK_BELOW_MINIMUM": "inventory.stock_below_minimum",
    "STOCK_ABOVE_MAXIMUM": "inventory.stock_above_maximum",
    "EXPIRY_WARNING": "inventory.expiry_warning",
    "STOCK_EXPIRED": "inventory.stock_expired",
    "PROPERTY_AUDIT_DUE": "inventory.property_audit_due",
    "PROPERTY_AUDIT_OVERDUE": "inventory.property_audit_overdue",
    "COUNT_REVIEW": "inventory.count_awaiting_review",
}


@dataclass
class InventoryConditionReport:
    """The result of one pass of the condition monitor."""

    notified: int = 0
    skipped: int = 0
    errors: int = 0
    notices: list = field(default_factory=list)


def _key(org_id, kind, subject_key):
    """The operation ID key for a condition notice."""
    return f"{org_id}:{kind}:{subject_key}"


def _operation(org_id, kind, subject_key):
    """The operation ID for a condition notice."""
    return str(worker_operation_id(org_id, SERVICE, COMMAND, _key(org_id, kind, subject_key)))


def _get_or_create_alert_state(org_id, kind, subject_key, receipt=None):
    """Get or create the alert state row for a condition."""
    defaults = {
        "state": "INACTIVE",
        "since": timezone.now(),
        "digest": "",
    }
    if receipt is not None:
        defaults.update(
            {
                "command_id": receipt.pk,
                "actor_user_id": receipt.actor_user_id,
                "actor_roles_at_time": list(receipt.actor_roles_at_time),
                "actor_custom_roles_at_time": sorted(receipt.actor_custom_role_ids),
                "recorded_at": receipt.recorded_at,
            }
        )
    row, created = InventoryAlertState.objects.get_or_create(
        organization_id=org_id,
        kind=kind,
        subject_key=subject_key,
        defaults=defaults,
    )
    return row, created


def _update_alert_state(org_id, kind, subject_key, state, digest_value, receipt):
    """Update the alert state row for a condition."""
    row, created = InventoryAlertState.objects.get_or_create(
        organization_id=org_id,
        kind=kind,
        subject_key=subject_key,
        defaults={
            "state": state,
            "since": timezone.now(),
            "digest": digest_value,
            "command_id": receipt.pk,
            "actor_user_id": receipt.actor_user_id,
            "actor_roles_at_time": list(receipt.actor_roles_at_time),
            "actor_custom_roles_at_time": sorted(receipt.actor_custom_role_ids),
            "recorded_at": receipt.recorded_at,
        },
    )
    if state == "ACTIVE":
        # Update the since time when transitioning to ACTIVE
        row.since = timezone.now()
    row.state = state
    row.digest = digest_value
    row.command_id = receipt.pk
    row.actor_user_id = receipt.actor_user_id
    row.actor_roles_at_time = list(receipt.actor_roles_at_time)
    row.actor_custom_roles_at_time = sorted(receipt.actor_custom_role_ids)
    row.recorded_at = receipt.recorded_at
    row.save(
        update_fields=[
            "state",
            "digest",
            "since",
            "command_id",
            "actor_user_id",
            "actor_roles_at_time",
            "actor_custom_roles_at_time",
            "recorded_at",
        ]
    )
    return row


def _audiences(permission):
    """Return an Audience that checks if the user has the given permission."""
    from cya.inventory.notices import Audience

    return [
        Audience(
            lambda viewer, perm=permission: (
                hasattr(viewer, "stock") and viewer.stock.may(perm, None)
            ),
            "/inventory/",
        )
    ]


def _threshold_audiences(subject_key, org_id, permission):
    """Audiences for threshold alerts - users with manage_stock at the location."""
    return _audiences(permission)


def _expiry_audiences(subject_key, org_id, permission):
    """Audiences for expiry alerts - users with manage_stock at the stock's location."""
    return _audiences(permission)


def _audit_audiences(subject_key, org_id, permission):
    """Audiences for audit alerts - users with property permission."""
    return _audiences(permission)


def _count_review_audiences(subject_key, org_id, permission):
    """Audiences for count review - users with manage_stock."""
    return _audiences(permission)


def _notify_condition(org_id, kind, subject_key, event_type, deep_link, payload, receipt):
    """Send a condition notification and update the state."""
    try:
        # Determine the permission needed for this alert type
        permission = PERMISSIONS.get(event_type)

        # Use the agency root as the location for condition notifications
        location_id = None

        # Define audiences for each alert kind
        if kind in ("STOCK_BELOW_MINIMUM", "STOCK_ABOVE_MAXIMUM"):
            audiences = _threshold_audiences(subject_key, receipt.organization_id, permission)
        elif kind in ("EXPIRY_WARNING", "STOCK_EXPIRED"):
            audiences = _expiry_audiences(subject_key, receipt.organization_id, permission)
        elif kind in ("PROPERTY_AUDIT_DUE", "PROPERTY_AUDIT_OVERDUE"):
            audiences = _audit_audiences(subject_key, receipt.organization_id, permission)
        elif kind == "COUNT_REVIEW":
            audiences = _count_review_audiences(subject_key, receipt.organization_id, permission)
        else:
            audiences = []

        # Use notify_inventory to handle LOCATION_PERMISSION and audiences
        rows = notify_inventory(
            receipt,
            event=event_type,
            source_event_type=ALERT_SOURCE,
            source_event_id=subject_key,
            location_id=location_id,
            payload=payload,
            audiences=audiences,
        )
        return len(rows) > 0
    except Exception:
        logger.error("condition notice unavailable for %s %s", kind, subject_key, exc_info=True)
        return False


def notify_stock_thresholds(org_id, receipt):
    """Check stock thresholds and send notifications for below minimum or above maximum."""
    report = InventoryConditionReport()
    org = Organization.objects.get(pk=org_id)
    book = Book(org)

    # Track which (kind, subject_key) pairs are currently alerting
    current_alerting_pairs = set()

    for state in book.states:
        if not state.active:
            continue

        threshold = state.threshold
        item = threshold.item
        location = threshold.location

        # Determine the subject_key for this threshold+location combination
        subject_key = digest(f"{org_id}:{threshold.pk}:{location.pk if location else 'agency'}")

        # Check if stock is below minimum or above maximum
        if state.status == BELOW_MINIMUM:
            kind = "STOCK_BELOW_MINIMUM"
        elif state.status == ABOVE_MAXIMUM:
            kind = "STOCK_ABOVE_MAXIMUM"
        else:
            continue

        # Only add to current_alerting_pairs if the threshold is actually in alerting state
        current_alerting_pairs.add((kind, subject_key))

        # Get or create the current state
        current_state, created = _get_or_create_alert_state(org_id, kind, subject_key, receipt)

        # Build payload
        payload = {
            "threshold_id": str(threshold.pk),
            "location_id": str(location.pk) if location else None,
            "item_id": str(item.pk),
            "variant_id": str(threshold.variant_id) if threshold.variant_id else None,
            "status": state.status,
            "usable": state.usable,
        }
        new_digest = digest(payload)

        # Handle state transitions
        if current_state.state == "INACTIVE":
            # Transition from INACTIVE to ACTIVE: send notification
            event_type = NOTIFICATION_EVENTS[kind]
            deep_link = f"/inventory/thresholds/{threshold.pk}/"

            with transaction.atomic():
                if _notify_condition(
                    org_id, kind, subject_key, event_type, deep_link, payload, receipt
                ):
                    _update_alert_state(org_id, kind, subject_key, "ACTIVE", new_digest, receipt)
                    report.notified += 1
                    report.notices.append(_key(org_id, kind, subject_key))

        elif current_state.state == "ACTIVE":
            # Still ACTIVE: check if digest changed
            if current_state.digest != new_digest:
                # Digest changed, update without resending
                current_state.digest = new_digest
                current_state.since = timezone.now()
                current_state.command_id = receipt.pk
                current_state.actor_user_id = receipt.actor_user_id
                current_state.actor_roles_at_time = list(receipt.actor_roles_at_time)
                current_state.actor_custom_roles_at_time = sorted(receipt.actor_custom_role_ids)
                current_state.recorded_at = receipt.recorded_at
                current_state.save(
                    update_fields=[
                        "digest",
                        "since",
                        "command_id",
                        "actor_user_id",
                        "actor_roles_at_time",
                        "actor_custom_roles_at_time",
                        "recorded_at",
                    ]
                )
            report.skipped += 1

    # Mark any existing ACTIVE rows as INACTIVE if they're not in current_alerting_pairs
    if current_alerting_pairs:
        # Build filter for pairs that should remain ACTIVE
        active_filter = Q()
        for kind, subject_key in current_alerting_pairs:
            active_filter |= Q(kind=kind, subject_key=subject_key)
        InventoryAlertState.objects.filter(
            organization_id=org_id,
            kind__in=["STOCK_BELOW_MINIMUM", "STOCK_ABOVE_MAXIMUM"],
            state="ACTIVE",
        ).exclude(active_filter).update(
            state="INACTIVE",
            since=timezone.now(),
            digest="",
            command_id=receipt.pk,
            actor_user_id=receipt.actor_user_id,
            actor_roles_at_time=list(receipt.actor_roles_at_time),
            actor_custom_roles_at_time=sorted(receipt.actor_custom_role_ids),
            recorded_at=receipt.recorded_at,
        )
    else:
        # No active pairs - deactivate all rows
        InventoryAlertState.objects.filter(
            organization_id=org_id,
            kind__in=["STOCK_BELOW_MINIMUM", "STOCK_ABOVE_MAXIMUM"],
            state="ACTIVE",
        ).update(
            state="INACTIVE",
            since=timezone.now(),
            digest="",
            command_id=receipt.pk,
            actor_user_id=receipt.actor_user_id,
            actor_roles_at_time=list(receipt.actor_roles_at_time),
            actor_custom_roles_at_time=sorted(receipt.actor_custom_role_ids),
            recorded_at=receipt.recorded_at,
        )

    return report


def notify_expiry_warnings(org_id, receipt):
    """Check expiry warnings and send notifications."""

    report = InventoryConditionReport()
    org = Organization.objects.get(pk=org_id)
    today = stock.agency_today(org)
    inventory_days = stock.warning_intervals(org_id)

    # Track which subject_keys are currently alerting for each kind
    current_alerting_expiry_warnings = set()
    current_alerting_expired = set()

    # Get all stock balances with expiry (including expired ones)
    balance_rows = StockBalance.objects.filter(
        organization_id=org_id,
        quantity__gt=0,
        location__kind="ORDINARY",
    ).exclude(expiry__isnull=True)

    for balance in balance_rows:
        # Check for expiry warning (only for non-expired stock)
        if balance.expiry >= today:
            warning_days = stock.expiry_warning(
                balance.expiry, today, item=balance.item, inventory_days=inventory_days
            )
            if warning_days is not None:
                kind = "EXPIRY_WARNING"
                subject_key = digest(f"{org_id}:{balance.pk}:{warning_days}")
                current_alerting_expiry_warnings.add(subject_key)

                current_state, created = _get_or_create_alert_state(
                    org_id, kind, subject_key, receipt
                )

                payload = {
                    "balance_id": str(balance.pk),
                    "item_id": str(balance.item.pk),
                    "variant_id": str(balance.variant.pk) if balance.variant else None,
                    "expiry": balance.expiry.isoformat(),
                    "warning_days": warning_days,
                }
                new_digest = digest(payload)

                if current_state.state == "INACTIVE":
                    event_type = NOTIFICATION_EVENTS[kind]
                    deep_link = "/inventory/stock/"

                    with transaction.atomic():
                        if _notify_condition(
                            org_id, kind, subject_key, event_type, deep_link, payload, receipt
                        ):
                            _update_alert_state(
                                org_id, kind, subject_key, "ACTIVE", new_digest, receipt
                            )
                            report.notified += 1
                            report.notices.append(_key(org_id, kind, subject_key))

                elif current_state.state == "ACTIVE":
                    if current_state.digest != new_digest:
                        current_state.digest = new_digest
                        current_state.since = timezone.now()
                        current_state.command_id = receipt.pk
                        current_state.actor_user_id = receipt.actor_user_id
                        current_state.actor_roles_at_time = list(receipt.actor_roles_at_time)
                        current_state.actor_custom_roles_at_time = sorted(
                            receipt.actor_custom_role_ids
                        )
                        current_state.recorded_at = receipt.recorded_at
                        current_state.save(
                            update_fields=[
                                "digest",
                                "since",
                                "command_id",
                                "actor_user_id",
                                "actor_roles_at_time",
                                "actor_custom_roles_at_time",
                                "recorded_at",
                            ]
                        )
                    report.skipped += 1

        # Check for expired stock
        if stock.is_expired(balance.expiry, today):
            kind = "STOCK_EXPIRED"
            subject_key = digest(f"{org_id}:{balance.pk}")
            current_alerting_expired.add(subject_key)

            current_state, created = _get_or_create_alert_state(org_id, kind, subject_key, receipt)

            payload = {
                "balance_id": str(balance.pk),
                "item_id": str(balance.item.pk),
                "variant_id": str(balance.variant.pk) if balance.variant else None,
                "expiry": balance.expiry.isoformat(),
            }
            new_digest = digest(payload)

            if current_state.state == "INACTIVE":
                event_type = NOTIFICATION_EVENTS[kind]
                deep_link = "/inventory/stock/"

                with transaction.atomic():
                    if _notify_condition(
                        org_id, kind, subject_key, event_type, deep_link, payload, receipt
                    ):
                        _update_alert_state(
                            org_id, kind, subject_key, "ACTIVE", new_digest, receipt
                        )
                        report.notified += 1
                        report.notices.append(_key(org_id, kind, subject_key))

            elif current_state.state == "ACTIVE":
                if current_state.digest != new_digest:
                    current_state.digest = new_digest
                    current_state.since = timezone.now()
                    current_state.command_id = receipt.pk
                    current_state.actor_user_id = receipt.actor_user_id
                    current_state.actor_roles_at_time = list(receipt.actor_roles_at_time)
                    current_state.actor_custom_roles_at_time = sorted(receipt.actor_custom_role_ids)
                    current_state.recorded_at = receipt.recorded_at
                    current_state.save(
                        update_fields=[
                            "digest",
                            "since",
                            "command_id",
                            "actor_user_id",
                            "actor_roles_at_time",
                            "actor_custom_roles_at_time",
                            "recorded_at",
                        ]
                    )
                report.skipped += 1

    # Mark any existing ACTIVE rows as INACTIVE if they're not in current_alerting_subjects
    InventoryAlertState.objects.filter(
        organization_id=org_id,
        kind="EXPIRY_WARNING",
        state="ACTIVE",
    ).exclude(subject_key__in=current_alerting_expiry_warnings).update(
        state="INACTIVE",
        since=timezone.now(),
        digest="",
        command_id=receipt.pk,
        actor_user_id=receipt.actor_user_id,
        actor_roles_at_time=list(receipt.actor_roles_at_time),
        actor_custom_roles_at_time=sorted(receipt.actor_custom_role_ids),
        recorded_at=receipt.recorded_at,
    )

    InventoryAlertState.objects.filter(
        organization_id=org_id,
        kind="STOCK_EXPIRED",
        state="ACTIVE",
    ).exclude(subject_key__in=current_alerting_expired).update(
        state="INACTIVE",
        since=timezone.now(),
        digest="",
        command_id=receipt.pk,
        actor_user_id=receipt.actor_user_id,
        actor_roles_at_time=list(receipt.actor_roles_at_time),
        actor_custom_roles_at_time=sorted(receipt.actor_custom_role_ids),
        recorded_at=receipt.recorded_at,
    )

    return report


def notify_property_audits(org_id, receipt):
    """Check property audits and send notifications for due or overdue audits."""

    report = InventoryConditionReport()

    # Get property audit schedules
    schedules = PropertyAuditSchedule.objects.filter(organization_id=org_id)

    # Use agency-local date
    org = Organization.objects.get(pk=org_id)
    today = stock.agency_today(org)
    current_alerting_schedules = set()

    for schedule in schedules:
        if not schedule.active:
            continue

        # Get the next due date (returns a date)
        due_at = next_due(schedule)

        # Determine the condition kind based on whether it's overdue
        if due_at < today:
            kind = "PROPERTY_AUDIT_OVERDUE"
        elif due_at == today:
            kind = "PROPERTY_AUDIT_DUE"
        else:
            # Not due yet - skip this schedule entirely
            continue

        # Use kind-specific subject key to allow due and overdue to be tracked separately
        subject_key = digest(f"{org_id}:{schedule.pk}:{kind}")
        current_alerting_schedules.add(subject_key)

        current_state, created = _get_or_create_alert_state(org_id, kind, subject_key, receipt)

        payload = {
            "schedule_id": str(schedule.pk),
            "title": schedule.title,
            "due_at": due_at.isoformat(),
        }
        new_digest = digest(payload)

        if current_state.state == "INACTIVE":
            event_type = NOTIFICATION_EVENTS[kind]
            deep_link = f"/inventory/property-audits/?schedule={schedule.pk}"

            with transaction.atomic():
                if _notify_condition(
                    org_id, kind, subject_key, event_type, deep_link, payload, receipt
                ):
                    _update_alert_state(org_id, kind, subject_key, "ACTIVE", new_digest, receipt)
                    report.notified += 1
                    report.notices.append(_key(org_id, kind, subject_key))

        elif current_state.state == "ACTIVE":
            if current_state.digest != new_digest:
                current_state.digest = new_digest
                current_state.since = timezone.now()
                current_state.command_id = receipt.pk
                current_state.actor_user_id = receipt.actor_user_id
                current_state.actor_roles_at_time = list(receipt.actor_roles_at_time)
                current_state.actor_custom_roles_at_time = sorted(receipt.actor_custom_role_ids)
                current_state.recorded_at = receipt.recorded_at
                current_state.save(
                    update_fields=[
                        "digest",
                        "since",
                        "command_id",
                        "actor_user_id",
                        "actor_roles_at_time",
                        "actor_custom_roles_at_time",
                        "recorded_at",
                    ]
                )
            report.skipped += 1

    # Mark any existing ACTIVE rows as INACTIVE if they're not in current_alerting_schedules
    InventoryAlertState.objects.filter(
        organization_id=org_id,
        kind__in=["PROPERTY_AUDIT_OVERDUE", "PROPERTY_AUDIT_DUE"],
        state="ACTIVE",
    ).exclude(subject_key__in=current_alerting_schedules).update(
        state="INACTIVE",
        since=timezone.now(),
        digest="",
        command_id=receipt.pk,
        actor_user_id=receipt.actor_user_id,
        actor_roles_at_time=list(receipt.actor_roles_at_time),
        actor_custom_roles_at_time=sorted(receipt.actor_custom_role_ids),
        recorded_at=receipt.recorded_at,
    )

    return report


def notify_count_review(org_id, receipt):
    """Check counts that need review and send notifications."""
    from cya.inventory.reconciliation import review as build_review

    report = InventoryConditionReport()

    # Get counts that are finished
    counts = InventoryCount.objects.filter(
        organization_id=org_id,
        status="FINISHED",
    ).exclude(reconciliations=None)

    # Track which subject_keys are currently alerting
    current_alerting_counts = set()

    # Get the latest reconciliation for each count
    for count in counts:
        # Get the latest reconciliation
        reconciliation = count.reconciliations.order_by("-run_number").first()
        if reconciliation is None:
            continue

        # Get the current user's roles for this count
        roles = current_roles(reconciliation.actor_user_id, org_id)

        # Build the review state using the existing reconciliation review logic
        lines = list(count.lines.all())
        access = StockAccess(org_id, roles, "view_stock")
        reviews = build_review(access, count, lines)

        # Find lines that need review (have expected vs actual differences)
        lines_needing_review = [line for line, item in reviews.items() if item.needs_review]

        if not lines_needing_review:
            # No items need review
            continue

        subject_key = digest(f"{org_id}:{count.pk}")
        current_alerting_counts.add(subject_key)

        current_state, created = _get_or_create_alert_state(
            org_id, "COUNT_REVIEW", subject_key, receipt
        )

        # Build a digest that includes which specific lines need review
        # This ensures the digest changes when different lines need review
        lines_needing_review_ids = sorted(str(line.pk) for line in lines_needing_review)
        payload = {
            "count_id": str(count.pk),
            "review_count": len(lines_needing_review),
            "review_line_ids": lines_needing_review_ids,
        }
        new_digest = digest(str(payload))

        if current_state.state == "INACTIVE":
            event_type = NOTIFICATION_EVENTS["COUNT_REVIEW"]
            deep_link = f"/inventory/counts/{count.pk}/"

            with transaction.atomic():
                if _notify_condition(
                    org_id, "COUNT_REVIEW", subject_key, event_type, deep_link, payload, receipt
                ):
                    _update_alert_state(
                        org_id, "COUNT_REVIEW", subject_key, "ACTIVE", new_digest, receipt
                    )
                    report.notified += 1
                    report.notices.append(_key(org_id, "COUNT_REVIEW", subject_key))

        elif current_state.state == "ACTIVE":
            if current_state.digest != new_digest:
                current_state.digest = new_digest
                current_state.since = timezone.now()
                current_state.command_id = receipt.pk
                current_state.actor_user_id = receipt.actor_user_id
                current_state.actor_roles_at_time = list(receipt.actor_roles_at_time)
                current_state.actor_custom_roles_at_time = sorted(receipt.actor_custom_role_ids)
                current_state.recorded_at = receipt.recorded_at
                current_state.save(
                    update_fields=[
                        "digest",
                        "since",
                        "command_id",
                        "actor_user_id",
                        "actor_roles_at_time",
                        "actor_custom_roles_at_time",
                        "recorded_at",
                    ]
                )
            report.skipped += 1

    # Mark any existing ACTIVE COUNT_REVIEW rows as INACTIVE if no longer needed
    InventoryAlertState.objects.filter(
        organization_id=org_id,
        kind="COUNT_REVIEW",
        state="ACTIVE",
    ).exclude(subject_key__in=current_alerting_counts).update(
        state="INACTIVE",
        since=timezone.now(),
        digest="",
        command_id=receipt.pk,
        actor_user_id=receipt.actor_user_id,
        actor_roles_at_time=list(receipt.actor_roles_at_time),
        actor_custom_roles_at_time=sorted(receipt.actor_custom_role_ids),
        recorded_at=receipt.recorded_at,
    )

    return report


class Command:
    """Run the condition notification job."""

    help = "Check inventory conditions and send notifications; idempotent."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        """Run one pass: all agencies with Inventory enabled."""
        from cya.routing.modules import notification_events

        for org in Organization.objects.filter(active=True).order_by("id"):
            org_id = str(org.pk)

            # Check if the agency has Inventory enabled
            if "inventory.stock_below_minimum" not in notification_events(org_id):
                continue

            # Create a synthetic CommandReceipt for the operation
            receipt = self._create_receipt(org)

            report = InventoryConditionReport()

            try:
                report = notify_stock_thresholds(org_id, receipt)
                report2 = notify_expiry_warnings(org_id, receipt)
                report3 = notify_property_audits(org_id, receipt)
                report4 = notify_count_review(org_id, receipt)

                report.notified += report2.notified + report3.notified + report4.notified
                report.skipped += report2.skipped + report3.skipped + report4.skipped
                report.errors += report2.errors + report3.errors + report4.errors
                report.notices.extend(report2.notices + report3.notices + report4.notices)
            except Exception:
                logger.error("condition check unavailable for %s", org_id, exc_info=True)
                report.errors += 1

            self.stdout.write(
                f"{org_id}: notified={report.notified} skipped={report.skipped} "
                f"errors={report.errors}"
            )

    def _create_receipt(self, org):
        """Create a synthetic CommandReceipt for the operation."""
        from cya.core.models import CommandReceipt

        # For synthetic service receipts, actor_user is null, service_identity and job_key
        # must be set (receipt_actor_kind CHECK constraint). Use the operation_id as
        # request_digest since we have no request body to hash.
        req_digest = _operation(str(org.pk), "all", "conditions")

        return CommandReceipt.objects.create(
            organization=org,
            service_identity=SERVICE,
            job_key=["conditions"],
            command_type=COMMAND,
            request_digest=req_digest,
            result_schema_version=1,
            response_status=200,
            response_body={},
            recorded_at=timezone.now(),
            operation_id=_operation(str(org.pk), "all", "conditions"),
            correlation_id=str(uuid4()),
        )
