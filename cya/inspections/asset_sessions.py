"""Inspection sessions about an asset (SPEC EQC-1, EQC-7, EQC-17, §6; issue #837).

The records, the end instant, the resume limit and the closing job are those of ``commands``. The
subject is an asset's checklist and the policy is that of Equipment maintenance. The lock on the
asset stands in for the lock on the vehicle: starts, checks and the job take it first, and so do
the commands that retire the asset or change its checklist.

Reopening a session tells nobody: NOT-9 gives an asset only the events of problems.
"""

from datetime import timedelta

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import digest
from cya.core.audit_commands import CommandDenied, run_command
from cya.deficiencies import subjects
from cya.deficiencies.commands import _authorizer
from cya.inspections.commands import (
    DEADLINE_PASSED,
    IN_PROGRESS,
    SessionError,
    _event,
    _evidence,
    _participant,
    _plan,
    _settle_end,
    running,
)
from cya.inspections.models import InspectionSession, SessionEvent, SessionParticipant
from cya.inspections.projections import current_state, deadline_passed, is_expired
from cya.inspections.resume_limit import resume_limit_hours

ASSET_RETIRED = "ASSET_RETIRED"
NO_CHECKLIST = "NO_CHECKLIST"


def _run(
    build,
    *,
    subject,
    command_type,
    action,
    request,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """``subject`` only says that the command is about an asset; which one, build finds itself."""
    canonical_id(organization_id)
    canonical_id(actor_id)
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id, action, asset_id=subject),
        prepare=subjects.owned(build, subject),
    )


def _sessions(organization_id):
    return InspectionSession.all_subjects.filter(
        organization_id=organization_id, asset_id__isnull=False
    )


def _joined(session, actor):
    return SessionParticipant.objects.filter(session=session, user=actor.user).exists()


def _own_session(organization_id, session_id, actor):
    """The session, with its asset locked, for a participant; anyone else gets one answer."""
    session = _sessions(organization_id).filter(pk=session_id).first()
    if session is None or not _joined(session, actor):
        raise CommandDenied(actor)
    if subjects.lock_asset(organization_id, str(session.asset_id)) is None:
        raise SessionError("the asset is unavailable")
    return session


def session_in_progress(organization_id, checklist_id, moment, *, exclude=None):
    """(session, state) of the one session of this checklist in progress at moment, or None.

    A session that pins an earlier version counts (SES-7), and one past its end instant does not,
    also before the job has closed it (SES-9). The caller authorized the read.
    """
    sessions = _sessions(organization_id).filter(equipment_checklist_id=checklist_id)
    return next(running(sessions, moment, exclude=exclude), None)


def open_or_join_asset_session(*, asset_id, separate=False, **context):
    """Join the session of the asset's checklist in progress, or open one (SES-7).

    A new session pins the version in force. Joining one that pins an earlier version keeps that
    version (CHK-4). separate=True asks for a second session and is refused while one is in
    progress. Refused for a retired asset, and for one with no checklist in use.
    """
    asset_id = canonical_id(asset_id)
    if type(separate) is not bool:
        raise SessionError("separate must be a boolean")
    org = context["organization_id"]

    def build(actor):
        in_use = subjects.lock_asset(org, asset_id)
        if in_use is None:
            raise SessionError("the asset was not found", code="NOT_FOUND")
        if not in_use:
            raise SessionError("the asset is retired", code=ASSET_RETIRED)
        now = timezone.now()
        held = subjects.checklist_in_force(org, asset_id, now)
        if held is None:
            raise SessionError("the asset has no checklist in use", code=NO_CHECKLIST)
        checklist_id, version_id = held
        found = session_in_progress(org, checklist_id, now)
        if found is not None:
            if separate:
                raise SessionError(
                    "a session of this checklist is in progress; join it", code=IN_PROGRESS
                )
            session, state = found
            already = _joined(session, actor)

            def join(receipt, current):
                if not already:
                    _participant(session, receipt, current)
                    prior = SessionEvent.objects.get(pk=state.last_event_id)
                    _event(session, receipt, current, "JOIN", prior)

            return _plan(
                org,
                {
                    "code": "ALREADY_PARTICIPANT" if already else "SESSION_JOINED",
                    "session_id": str(session.pk),
                    "equipment_version_id": str(session.equipment_version_id),
                    "state": "OPEN",
                    "resume_deadline_at": state.resume_deadline_at.isoformat(),
                },
                join,
                current={"session_id": str(session.pk), "asset_id": asset_id, "state": "OPEN"},
            )
        session_id = new_id()
        limit_hours = resume_limit_hours(org)

        def start(receipt, current):
            session = InspectionSession.all_subjects.create(
                id=session_id,
                organization_id=org,
                asset_id=asset_id,
                equipment_checklist_id=checklist_id,
                equipment_version_id=version_id,
                opened_at=now,
                resume_limit_hours=limit_hours,
                **_evidence(receipt, current),
            )
            _participant(session, receipt, current)
            _event(session, receipt, current, "OPEN", None, effective_at=now)

        return _plan(
            org,
            {
                "code": "SESSION_OPENED",
                "session_id": session_id,
                "equipment_version_id": version_id,
                "state": "OPEN",
                "resume_deadline_at": (now + timedelta(hours=limit_hours)).isoformat(),
            },
            start,
            current={
                "session_id": session_id,
                "asset_id": asset_id,
                "state": "OPEN",
                "equipment_version_id": version_id,
            },
        )

    return _run(
        build,
        subject=asset_id,
        command_type="SESSION_OPEN_OR_JOIN",
        action="open_join_inspection_session",
        request={"asset_id": asset_id, "separate": separate},
        **context,
    )


def reopen_asset_session(*, session_id, **context):
    """A participant resumes an ended session before its resume deadline (SES-2, SES-3, SES-8).

    Refused while another session of the checklist is in progress. Allowed after the asset was
    retired or its checklist ended, because the checks may still be corrected (EQC-5, EQC-13).
    """
    session_id = canonical_id(session_id)
    org = context["organization_id"]
    _settle_end(org, session_id, about_asset=True)

    def build(actor):
        session = _own_session(org, session_id, actor)
        state = current_state(session)
        now = timezone.now()
        if state.state == "OPEN" and not is_expired(state, now):
            raise SessionError("session is already open")
        if deadline_passed(state, now):
            raise SessionError(
                "the session has reached its resume deadline; start a new inspection",
                code=DEADLINE_PASSED,
            )
        if state.state == "OPEN":
            raise SessionError("session has gone idle and is closing; try again")
        if session_in_progress(org, session.equipment_checklist_id, now, exclude=session.pk):
            raise SessionError(
                "another session of this checklist is in progress; join it", code=IN_PROGRESS
            )
        prior = SessionEvent.objects.get(pk=state.last_event_id)

        def apply(receipt, current):
            _event(session, receipt, current, "REOPEN", prior)

        return _plan(
            org,
            {
                "code": "SESSION_REOPENED",
                "session_id": session_id,
                "equipment_version_id": str(session.equipment_version_id),
                "state": "OPEN",
                "resume_deadline_at": state.resume_deadline_at.isoformat(),
            },
            apply,
            previous={"session_id": session_id, "state": state.state},
            current={"session_id": session_id, "state": "OPEN"},
        )

    return _run(
        build,
        subject=session_id,
        command_type="SESSION_REOPEN",
        action="rejoin_inspection_session",
        request={"session_id": session_id},
        **context,
    )


def end_asset_session(*, session_id, state="CLOSED", **context):
    """A participant ends a session; its state is informational only."""
    session_id = canonical_id(session_id)
    if state not in ("CLOSED", "INCOMPLETE"):
        raise SessionError("end state must be CLOSED or INCOMPLETE")
    org = context["organization_id"]
    _settle_end(org, session_id, about_asset=True)

    def build(actor):
        session = _own_session(org, session_id, actor)
        previous = current_state(session)
        if previous.state != "OPEN" or is_expired(previous, timezone.now()):
            raise SessionError("only an open session may be ended")
        prior = SessionEvent.objects.get(pk=previous.last_event_id)

        def apply(receipt, current):
            _event(session, receipt, current, "END_" + state, prior)

        return _plan(
            org,
            {"code": "SESSION_ENDED", "session_id": session_id, "state": state},
            apply,
            previous={"session_id": session_id, "state": "OPEN"},
            current={"session_id": session_id, "state": state},
        )

    return _run(
        build,
        subject=session_id,
        command_type="SESSION_END",
        action="end_inspection_session",
        request={"session_id": session_id, "state": state},
        **context,
    )
