"""The provisioning job: it runs system administrators' provisioning requests (SPEC 15.0.0 TEN-10).

A separate service on the server (cya-provisioning.service, started by its timer), never the web
application, runs `manage.py run_provisioning` in the schema-owner role. Each start, under its own
named lock:

1. It finishes every cleanup intent that has no outcome (a stop between the two records): if the
   item is gone, the outcome is "removed after a stop"; if it is present, it is removed and the
   outcome recorded.
2. It reconciles each request it left Running: Done if the routing entry for its agency id exists;
   otherwise it removes what the interrupted run left, recording each removal, and marks it Failed
   ("the run was interrupted"), or Needs operator if a removal fails.
3. It runs approved queued requests one at a time, oldest first, with cya.routing.provisioning.provision,
   and records Done, Refused, Failed or Needs operator.

Cleanup records are routing audit events (TEN-9), each committed before the next action: an intent
(PROVISIONING_CLEANUP_INTENT, its target the request) before a removal, written only for an item
that is present, and an outcome (PROVISIONING_CLEANUP_OUTCOME, its target the intent) after it.
They have no agency: the request never had a routing entry, so no agency audit log receives them.

The job runs only a request an operator has approved (SPEC 15.3.0), with
`manage.py approve_provisioning_request` (approve below); the web application's database login
cannot record an approval, and the request's trigger refuses Queued to Running without one.

The operator completes the cleanup of a request marked Needs operator with
`manage.py clean_up_provisioning_request`, which marks it Failed once nothing remains.

No request, reason or audit event holds a credential or an error's own text; errors are named by
their class (and database error code) only.
"""

import logging
import uuid
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.routing import provisioning, schema
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    PROVISIONING_REASON_MAX,
    Agency,
    ProvisioningApproval,
    ProvisioningJobChange,
    ProvisioningRequest,
    RoutingAuditEvent,
)

logger = logging.getLogger(__name__)

JOB_LABEL = "provisioning job"
START_ACTION = "PROVISIONING_REQUEST_START"
FINISH_ACTION = "PROVISIONING_REQUEST_FINISH"
APPROVE_ACTION = "PROVISIONING_REQUEST_APPROVE"
INTENT_ACTION = "PROVISIONING_CLEANUP_INTENT"
OUTCOME_ACTION = "PROVISIONING_CLEANUP_OUTCOME"
REQUEST_TARGET = "provisioning_request"
INTENT_TARGET = "provisioning_cleanup_intent"
REMOVED, REMOVED_AFTER_STOP, NOT_REMOVED = "REMOVED", "REMOVED_AFTER_STOP", "NOT_REMOVED"

INTERRUPTED = "the run was interrupted"
OPERATOR_CLEANED = "an operator removed what the run left"
BUSY = "another provisioning was running; retry it"


class JobBusy(RuntimeError):
    """Another run of the job holds its lock."""


class CleanupRefused(ValueError):
    """The operator's cleanup does not apply to this request."""


class ApprovalRefused(ValueError):
    """The operator's approval does not apply to this request."""


@dataclass
class RunResult:
    """One pass: how many requests reached each outcome, and lines that need an operator."""

    counts: dict = field(default_factory=dict)
    alerts: list = field(default_factory=list)

    def count(self, key):
        self.counts[key] = self.counts.get(key, 0) + 1


def _actor(label=JOB_LABEL):
    return RoutingActor.operator(label)


def _snapshot(row):
    return {
        "request_id": str(row.pk),
        "agency_id": str(row.agency_id),
        "state": row.state,
        "reason": row.reason,
    }


def _short(text):
    return text[:PROVISIONING_REASON_MAX]


def change_state(row_id, old, new, *, reason="", actor=None, runtime_host=None):
    """Move a request from old to new, with its routing audit event, in one transaction.

    Returns the updated row, or None if the request is no longer in state old.
    """
    actor = actor or _actor()
    with transaction.atomic(using=ROUTING_ALIAS):
        row = (
            ProvisioningRequest.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=row_id, state=old)
            .first()
        )
        if row is None:
            return None
        prior = _snapshot(row)
        operation_id = new_id()
        row.state, row.reason, row.state_changed_at = new, _short(reason), timezone.now()
        row.change_operation_id = operation_id  # the trigger checks this change's event
        fields = ["state", "reason", "state_changed_at", "change_operation_id"]
        if runtime_host is not None:
            row.runtime_host = runtime_host
            fields.append("runtime_host")
        new_snapshot = _snapshot(row)

        def apply():
            # The job's own record of the change, which the trigger requires and the runtime
            # login cannot write (Codex, PR #499 review 6255396771).
            ProvisioningJobChange.objects.using(ROUTING_ALIAS).create(
                request=row, operation_id=operation_id, recorded_at=row.state_changed_at
            )
            row.save(using=ROUTING_ALIAS, update_fields=fields)

        record_change(
            operation_id=operation_id,
            actor=actor,
            action=START_ACTION if new == ProvisioningRequest.RUNNING else FINISH_ACTION,
            target=(REQUEST_TARGET, row.pk),
            prior=prior,
            new=new_snapshot,
            apply=apply,
            outcome=new,
        )
    return row


class CleanupRecorder:
    """Records each removal of one request's items as an intent, then an outcome (TEN-10).

    Used by provisioning._Undo for a failed run, and by the recovery and the operator's cleanup
    below. Each record is its own committed routing transaction.
    """

    def __init__(self, row, the_plan, host, actor=None):
        self.row, self.plan, self.host = row, the_plan, host
        self.actor = actor or _actor()
        self.intent_id = None

    def record_intent(self, item):
        """Commit an intent if the item is present; leave intent_id None if it is not."""
        self.intent_id = None
        if not provisioning.item_present(self.plan, self.host, item):
            return
        with transaction.atomic(using=ROUTING_ALIAS):
            recorded = record_change(
                operation_id=new_id(),
                actor=self.actor,
                action=INTENT_ACTION,
                target=(REQUEST_TARGET, self.row.pk),
                prior=None,
                new={"item": item, "agency_id": str(self.row.agency_id)},
            )
        self.intent_id = recorded.event.pk

    def record_outcome(self, item, *, removed):
        record_outcome(self.intent_id, item, REMOVED if removed else NOT_REMOVED, self.actor)


def record_outcome(intent_id, item, result, actor):
    with transaction.atomic(using=ROUTING_ALIAS):
        record_change(
            operation_id=new_id(),
            actor=actor,
            action=OUTCOME_ACTION,
            target=(INTENT_TARGET, intent_id),
            prior=None,
            new={"item": item, "result": result},
            outcome="SUCCEEDED" if result != NOT_REMOVED else "FAILED",
        )


def open_intents():
    """Cleanup intents without an outcome, oldest first."""
    finished = RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(
        action=OUTCOME_ACTION, target_type=INTENT_TARGET
    )
    return list(
        RoutingAuditEvent.objects.using(ROUTING_ALIAS)
        .filter(action=INTENT_ACTION, target_type=REQUEST_TARGET)
        .exclude(pk__in=finished.values("target_id"))
        .order_by("recorded_at", "id")
    )


def _remove_with_retries(the_plan, host, item):
    """Remove the item, trying again once; True when it is gone. Errors are logged by class."""
    for attempt in range(1, provisioning.UNDO_ATTEMPTS + 1):
        try:
            provisioning.remove_item(the_plan, host, item)
        except Exception as error:
            logger.error(
                "provisioning cleanup could not remove the %s, attempt %d of %d (%s)",
                item,
                attempt,
                provisioning.UNDO_ATTEMPTS,
                type(error).__name__,
            )
            if attempt < provisioning.UNDO_ATTEMPTS:
                provisioning.time.sleep(provisioning.UNDO_RETRY_DELAY)
        else:
            return True
    return False


def finish_open_intents(actor=None):
    """Complete every intent a stop left without an outcome. Returns how many failed."""
    actor = actor or _actor()
    failed = 0
    for intent in open_intents():
        row = ProvisioningRequest.objects.using(ROUTING_ALIAS).get(pk=intent.target_id)
        item = intent.new_snapshot["item"]
        the_plan = provisioning.cleanup_plan(row.agency_id)
        if not provisioning.item_present(the_plan, row.runtime_host, item):
            record_outcome(intent.pk, item, REMOVED_AFTER_STOP, actor)
        elif _remove_with_retries(the_plan, row.runtime_host, item):
            record_outcome(intent.pk, item, REMOVED, actor)
        else:
            record_outcome(intent.pk, item, NOT_REMOVED, actor)
            failed += 1
    return failed


def remove_leftovers(row, actor=None):
    """Remove whatever a run for this request left, recording each removal. Returns what remains."""
    the_plan = provisioning.cleanup_plan(row.agency_id)
    recorder = CleanupRecorder(row, the_plan, row.runtime_host, actor)
    remaining = []
    for item in provisioning.CLEANUP_ITEMS:
        try:
            recorder.record_intent(item)
        except Exception as error:
            logger.error(
                "provisioning cleanup could not check or record the %s (%s)",
                item,
                type(error).__name__,
            )
            remaining.append(item)
            continue
        if recorder.intent_id is None:
            continue
        removed = _remove_with_retries(the_plan, row.runtime_host, item)
        recorder.record_outcome(item, removed=removed)
        if not removed:
            remaining.append(item)
    return remaining


def _needs_operator(remaining):
    return "cleanup could not remove: " + ", ".join(remaining)


def reconcile(row):
    """A request this job left Running when it stopped (TEN-10, recovery after a stop).

    Returns the state it was given.
    """
    if Agency.objects.using(ROUTING_ALIAS).filter(pk=row.agency_id).exists():
        change_state(row.pk, row.RUNNING, row.DONE)
        return row.DONE
    remaining = remove_leftovers(row)
    if remaining:
        change_state(row.pk, row.RUNNING, row.NEEDS_OPERATOR, reason=_needs_operator(remaining))
        return row.NEEDS_OPERATOR
    change_state(row.pk, row.RUNNING, row.FAILED, reason=INTERRUPTED)
    return row.FAILED


def run_one(row, *, runtime_host, service_user=None, stdout=None):
    """Start one queued request and run it to its outcome. Returns the final state."""
    row = change_state(row.pk, row.QUEUED, row.RUNNING, runtime_host=runtime_host)
    if row is None:  # Cancelled meanwhile.
        return None
    request = provisioning.Request(
        name=row.name,
        time_zone=row.time_zone,
        runtime_host=runtime_host,
        admin_email=row.admin_email,
        synthetic=row.synthetic,
        service_user=service_user,
        modules=tuple(row.modules.split(",")),
        requested_by=str(row.requested_by_id),
    )
    recorder = CleanupRecorder(row, provisioning.cleanup_plan(row.agency_id), runtime_host)
    try:
        provisioning.provision(request, agency_id=row.agency_id, stdout=stdout, recorder=recorder)
    except provisioning.ProvisioningBusy:
        new, reason = row.FAILED, BUSY
    except provisioning.ProvisioningRefused as error:
        new, reason = row.REFUSED, str(error)
    except provisioning.ProvisioningFailed as error:
        logger.error(
            "provisioning request %s failed at %s (%s); correlation id %s",
            row.pk,
            error.step,
            type(error.cause).__name__,
            error.correlation_id,
        )
        if error.leftovers:
            new, reason = row.NEEDS_OPERATOR, _needs_operator(error.leftovers)
        else:
            new, reason = row.FAILED, f"failed at {error.step} ({type(error.cause).__name__})"
    except Exception as error:
        # Raised before anything was created (provision registers each item it creates).
        logger.error("provisioning request %s failed (%s)", row.pk, type(error).__name__)
        new, reason = row.FAILED, f"failed before provisioning ({type(error).__name__})"
    else:
        new, reason = row.DONE, ""
    change_state(row.pk, row.RUNNING, new, reason=reason)
    return new


def _next_queued():
    return (
        ProvisioningRequest.objects.using(ROUTING_ALIAS)
        .filter(state=ProvisioningRequest.QUEUED, approval__isnull=False)
        .order_by("requested_at", "id")
        .first()
    )


class _JobLock:
    def __enter__(self):
        from cya.routing.provisioning import _routing_cursor

        self.name = schema.lock_name("provisioning-job")
        with _routing_cursor() as cursor:
            cursor.execute("SELECT GET_LOCK(%s, 0)", [self.name])
            (got,) = cursor.fetchone()
        if got != 1:
            raise JobBusy("another provisioning job is running")
        return self

    def __exit__(self, *exc):
        from cya.routing.provisioning import _routing_cursor

        with _routing_cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [self.name])


def run(*, runtime_host, service_user=None, stdout=None):
    """One pass of the job. Returns a RunResult."""
    result = RunResult()
    with _JobLock():
        failed = finish_open_intents()
        if failed:
            result.alerts.append(f"{failed} interrupted cleanup removal(s) failed again")
        running = ProvisioningRequest.objects.using(ROUTING_ALIAS).filter(
            state=ProvisioningRequest.RUNNING
        )
        for row in running.order_by("requested_at", "id"):
            state = reconcile(row)
            result.count("reconciled")
            if state == ProvisioningRequest.NEEDS_OPERATOR:
                result.alerts.append(f"provisioning request {row.pk} needs an operator")
        while (row := _next_queued()) is not None:
            state = run_one(
                row, runtime_host=runtime_host, service_user=service_user, stdout=stdout
            )
            if state is None:
                continue
            result.count(state)
            if state == ProvisioningRequest.NEEDS_OPERATOR:
                result.alerts.append(f"provisioning request {row.pk} needs an operator")
    return result


def _request_id(request_id, refused):
    try:
        return str(uuid.UUID(str(request_id)))
    except ValueError:
        raise refused("not a provisioning request id") from None


def pending_approval():
    """Queued requests that no operator has approved yet, oldest first."""
    return list(
        ProvisioningRequest.objects.using(ROUTING_ALIAS)
        .filter(state=ProvisioningRequest.QUEUED, approval__isnull=True)
        .select_related("requested_by")
        .order_by("requested_at", "id")
    )


def find_request(request_id):
    """The request, for the operator to read before approving it."""
    request_id = _request_id(request_id, ApprovalRefused)
    row = (
        ProvisioningRequest.objects.using(ROUTING_ALIAS)
        .select_related("requested_by")
        .filter(pk=request_id)
        .first()
    )
    if row is None:
        raise ApprovalRefused("no such provisioning request")
    return row


def approve(request_id, *, label):
    """An operator's approval of one queued request (SPEC 15.3.0 TEN-10), with its audit event.

    Runs in the schema-owner role: the runtime login cannot insert an approval. Returns the
    approval.
    """
    request_id = _request_id(request_id, ApprovalRefused)
    actor = _actor(label)
    operation_id = new_id()
    with transaction.atomic(using=ROUTING_ALIAS):
        row = (
            ProvisioningRequest.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=request_id)
            .first()
        )
        if row is None:
            raise ApprovalRefused("no such provisioning request")
        if ProvisioningApproval.objects.using(ROUTING_ALIAS).filter(request=row).exists():
            raise ApprovalRefused("the request is already approved")
        if row.state != ProvisioningRequest.QUEUED:
            raise ApprovalRefused("only a queued request is approved")
        approval = ProvisioningApproval(
            request=row, operation_id=operation_id, approved_at=timezone.now()
        )

        def apply():
            approval.save(using=ROUTING_ALIAS, force_insert=True)

        record_change(
            operation_id=operation_id,
            actor=actor,
            action=APPROVE_ACTION,
            target=(REQUEST_TARGET, row.pk),
            prior={**_snapshot(row), "approved": False},
            new={**_snapshot(row), "approved": True},
            apply=apply,
        )
    return approval


def operator_cleanup(request_id, *, label):
    """The operator's cleanup of a request marked Needs operator. Returns what remains.

    Under the job's lock, so it never runs beside the job. Marks the request Failed when nothing
    remains.
    """
    request_id = _request_id(request_id, CleanupRefused)
    actor = _actor(label)
    with _JobLock():
        row = ProvisioningRequest.objects.using(ROUTING_ALIAS).filter(pk=request_id).first()
        if row is None:
            raise CleanupRefused("no such provisioning request")
        if row.state != ProvisioningRequest.NEEDS_OPERATOR:
            raise CleanupRefused("the request is not marked Needs operator")
        finish_open_intents(actor)
        remaining = remove_leftovers(row, actor)
        if not remaining:
            change_state(
                row.pk, row.NEEDS_OPERATOR, row.FAILED, reason=OPERATOR_CLEANED, actor=actor
            )
    return remaining
