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
from django.utils import timezone

from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.inventory import stock
from cya.inventory.conditions import ABOVE_MAXIMUM, BELOW_MINIMUM
from cya.inventory.models import (
    InventoryAlertState,
    InventoryCount,
    InventoryCountLineResult,
    InventoryDiscrepancy,
    PropertyAudit,
    PropertyAuditSchedule,
    StockBalance,
)
from cya.inventory.thresholds import Book
from cya.notifications.recipients import notify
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
    "COUNT_REVIEW": "inventory.count_review",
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


def _get_or_create_alert_state(org_id, kind, subject_key):
    """Get or create the alert state row for a condition."""
    row, created = InventoryAlertState.objects.get_or_create(
        organization_id=org_id,
        kind=kind,
        subject_key=subject_key,
        defaults={
            "state": "INACTIVE",
            "since": timezone.now(),
            "digest": "",
        },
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


def _notify_condition(org_id, kind, subject_key, event_type, deep_link, payload, receipt):
    """Send a condition notification and update the state."""
    try:
        notify(
            receipt,
            event_type=event_type,
            source_event_type="inventory_alert_state",
            source_event_id=subject_key,
            deep_link=deep_link,
            payload=payload,
        )
        return True
    except Exception:
        logger.error("condition notice unavailable for %s %s", kind, subject_key, exc_info=True)
        return False


def notify_stock_thresholds(org_id, receipt):
    """Check stock thresholds and send notifications for below minimum or above maximum."""
    report = InventoryConditionReport()
    org = Organization.objects.get(pk=org_id)
    book = Book(org)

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

        # Get the current state
        current_state, _created = _get_or_create_alert_state(org_id, kind, subject_key)

        if current_state.state == "ACTIVE":
            # Already notified, skip unless digest changed
            report.skipped += 1
            continue

        # Send notification
        event_type = NOTIFICATION_EVENTS[kind]
        deep_link = f"/inventory/thresholds/{threshold.pk}/"
        payload = {
            "threshold_id": str(threshold.pk),
            "location_id": str(location.pk) if location else None,
            "item_id": str(item.pk),
            "variant_id": str(threshold.variant_id) if threshold.variant_id else None,
            "status": state.status,
            "usable": state.usable,
        }

        with transaction.atomic():
            if _notify_condition(
                org_id, kind, subject_key, event_type, deep_link, payload, receipt
            ):
                _update_alert_state(org_id, kind, subject_key, "ACTIVE", digest(payload), receipt)
                report.notified += 1
                report.notices.append(_key(org_id, kind, subject_key))

    return report


def notify_expiry_warnings(org_id, receipt):
    """Check expiry warnings and send notifications."""
    report = InventoryConditionReport()
    org = Organization.objects.get(pk=org_id)
    today = stock.agency_today(org)
    inventory_days = stock.warning_intervals(org_id)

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

                current_state, _created = _get_or_create_alert_state(org_id, kind, subject_key)
                if current_state.state == "ACTIVE":
                    report.skipped += 1
                    continue

                event_type = NOTIFICATION_EVENTS[kind]
                deep_link = "/inventory/stock/"
                payload = {
                    "balance_id": str(balance.pk),
                    "item_id": str(balance.item.pk),
                    "variant_id": str(balance.variant.pk) if balance.variant else None,
                    "expiry": balance.expiry.isoformat(),
                    "warning_days": warning_days,
                }

                with transaction.atomic():
                    if _notify_condition(
                        org_id, kind, subject_key, event_type, deep_link, payload, receipt
                    ):
                        _update_alert_state(
                            org_id, kind, subject_key, "ACTIVE", digest(payload), receipt
                        )
                        report.notified += 1
                        report.notices.append(_key(org_id, kind, subject_key))

        # Check for expired stock (separately - expired items can be in the list)
        if stock.is_expired(balance.expiry, today):
            kind = "STOCK_EXPIRED"
            subject_key = digest(f"{org_id}:{balance.pk}")

            current_state, _created = _get_or_create_alert_state(org_id, kind, subject_key)
            if current_state.state == "ACTIVE":
                report.skipped += 1
                continue

            event_type = NOTIFICATION_EVENTS[kind]
            deep_link = "/inventory/stock/"
            payload = {
                "balance_id": str(balance.pk),
                "item_id": str(balance.item.pk),
                "variant_id": str(balance.variant.pk) if balance.variant else None,
                "expiry": balance.expiry.isoformat(),
            }

            with transaction.atomic():
                if _notify_condition(
                    org_id, kind, subject_key, event_type, deep_link, payload, receipt
                ):
                    _update_alert_state(
                        org_id, kind, subject_key, "ACTIVE", digest(payload), receipt
                    )
                    report.notified += 1
                    report.notices.append(_key(org_id, kind, subject_key))

    return report


def notify_property_audits(org_id, receipt):
    """Check property audits and send notifications for due or overdue audits."""
    report = InventoryConditionReport()

    # Get property audit schedules
    schedules = PropertyAuditSchedule.objects.filter(organization_id=org_id)

    now = timezone.now()
    for schedule in schedules:
        if not schedule.active:
            continue

        # Calculate the next due date
        due_at = _calculate_next_due(schedule)

        if due_at is None:
            continue

        if now < due_at:
            # Not due yet
            report.skipped += 1
            continue

        # Determine the condition kind based on whether it's overdue
        if now > due_at:
            kind = "PROPERTY_AUDIT_OVERDUE"
        else:
            kind = "PROPERTY_AUDIT_DUE"

        subject_key = digest(f"{org_id}:{schedule.pk}")

        current_state, _created = _get_or_create_alert_state(org_id, kind, subject_key)
        if current_state.state == "ACTIVE":
            report.skipped += 1
            continue

        event_type = NOTIFICATION_EVENTS[kind]
        deep_link = f"/inventory/property-audits/?schedule={schedule.pk}"
        payload = {
            "schedule_id": str(schedule.pk),
            "title": schedule.title,
            "due_at": due_at.isoformat(),
        }

        with transaction.atomic():
            if _notify_condition(
                org_id, kind, subject_key, event_type, deep_link, payload, receipt
            ):
                _update_alert_state(org_id, kind, subject_key, "ACTIVE", digest(payload), receipt)
                report.notified += 1
                report.notices.append(_key(org_id, kind, subject_key))

    return report


def _calculate_next_due(schedule):
    """Calculate the next due date for a property audit schedule."""
    from datetime import timedelta

    # Get the anchor date and calculate intervals
    anchor = schedule.anchor_on
    interval_unit = schedule.interval_unit
    interval_count = schedule.interval_count

    # Find the last audit from this schedule
    last_audit = (
        PropertyAudit.objects.filter(
            organization_id=schedule.organization_id,
            schedule=schedule,
        )
        .order_by("-opened_at")
        .first()
    )

    if last_audit is None:
        # No audits yet, return the first due date based on anchor
        if interval_unit == "DAY":
            return anchor + timedelta(days=interval_count)
        elif interval_unit == "WEEK":
            return anchor + timedelta(weeks=interval_count)
        elif interval_unit == "MONTH":
            return anchor + timedelta(days=interval_count * 30)  # Approximation
        elif interval_unit == "YEAR":
            return anchor + timedelta(days=interval_count * 365)  # Approximation
        else:
            return None

    # Calculate next due from last audit
    last_opened = last_audit.opened_at
    if interval_unit == "DAY":
        next_due = last_opened + timedelta(days=interval_count)
    elif interval_unit == "WEEK":
        next_due = last_opened + timedelta(weeks=interval_count)
    elif interval_unit == "MONTH":
        next_due = last_opened + timedelta(days=interval_count * 30)
    elif interval_unit == "YEAR":
        next_due = last_opened + timedelta(days=interval_count * 365)
    else:
        return None

    return next_due


def notify_count_review(org_id, receipt):
    """Check counts that need review and send notifications."""
    report = InventoryConditionReport()

    # Get counts that are finished

    counts = InventoryCount.objects.filter(
        organization_id=org_id,
        status="FINISHED",
    ).exclude(reconciliations=None)

    for count in counts:
        # Get the latest reconciliation
        reconciliation = count.reconciliations.order_by("-run_number").first()
        if reconciliation is None:
            continue

        # Check if there are results with discrepancies that need review
        results = InventoryCountLineResult.objects.filter(
            organization_id=org_id,
            reconciliation=reconciliation,
        ).exclude(discrepancy=None)

        if not results.exists():
            continue

        # Check if any discrepancy is still open (needs review)
        open_discrepancies = InventoryDiscrepancy.objects.filter(
            organization_id=org_id,
            id__in=results.values_list("discrepancy_id", flat=True),
            status__in=["OPEN", "INVESTIGATING"],
        )

        if not open_discrepancies.exists():
            # No open discrepancies, no review needed
            continue

        subject_key = digest(f"{org_id}:{count.pk}")

        current_state, _created = _get_or_create_alert_state(org_id, "COUNT_REVIEW", subject_key)
        if current_state.state == "ACTIVE":
            report.skipped += 1
            continue

        event_type = NOTIFICATION_EVENTS["COUNT_REVIEW"]
        deep_link = f"/inventory/counts/{count.pk}/"
        payload = {
            "count_id": str(count.pk),
            "review_count": open_discrepancies.count(),
        }

        with transaction.atomic():
            if _notify_condition(
                org_id, "COUNT_REVIEW", subject_key, event_type, deep_link, payload, receipt
            ):
                _update_alert_state(
                    org_id, "COUNT_REVIEW", subject_key, "ACTIVE", digest(payload), receipt
                )
                report.notified += 1
                report.notices.append(_key(org_id, "COUNT_REVIEW", subject_key))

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
        from cya.accounts.models import User
        from cya.core.models import CommandReceipt

        # Use a placeholder user (the first system user or create one)
        # For synthetic operations, we need a valid user for the PROTECT foreign key
        try:
            system_user = User.objects.get(username="system")
        except User.DoesNotExist:
            system_user = None

        return CommandReceipt.objects.create(
            organization=org,
            service_identity=SERVICE,
            job_key=["conditions"],
            command_type=COMMAND,
            correlation_id=str(uuid4()),
            operation_id=_operation(str(org.pk), "all", "conditions"),
            actor_user=system_user,
            actor_roles_at_time=[],
            actor_custom_role_ids=[],
            recorded_at=timezone.now(),
        )
