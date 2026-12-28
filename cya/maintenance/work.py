"""Work records: drafts, posting, correction and void (SPEC 19.0.0 §11.5 MWK-1 to MWK-5, #808).

A draft changes nothing. Posting writes the record, its readings and the rules it completes in one
transaction, with the row of the vehicle or asset held. An asset's work has no readings (MRL-2). Posted work is never edited: a correction or a void is a
new version, and the newest one is in effect.

A reading keeps its own history. Correcting when the work was done leaves its reading where it is,
unless the reading's author replaces it in the same step (MTR-3).

Costs are not part of the text (MCS-2). A command takes them as ``costs``, only from someone with
the costs group; None keeps what the draft or the earlier version has. The audit says that costs
changed, never what they are.
"""

from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace

from django.db.models import Exists, OuterRef
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.core.evidence import MAX_TEXT
from cya.maintenance.access import has_group
from cya.maintenance.costs import GROUP as COSTS
from cya.maintenance.costs import NOTHING, as_json, clean_costs, costs_of, from_json, write_lines
from cya.maintenance.models import (
    MAX_PERFORMER,
    WORK_KINDS,
    MaintenanceCompletion,
    MaintenanceRuleVersion,
    MaintenanceWork,
    MaintenanceWorkDraft,
    MaintenanceWorkVersion,
)
from cya.maintenance.readings import (
    GROUP,
    KINDS,
    clean_confirm,
    clean_instant,
    clean_readings,
    readings_text,
)
from cya.maintenance.rules import RuleRefused, _evidence, _run, _snapshot, _text
from cya.maintenance.subjects import VEHICLE_SCOPE, named_subject
from cya.maintenance.vehicles import ReadingRefused, current_readings, plan_readings
from cya.maintenance.vendors import hold_vendor

MAX_RULES = 50

DRAFT_SAVE = "MAINTENANCE_WORK_DRAFT_SAVE"
DRAFT_CANCEL = "MAINTENANCE_WORK_DRAFT_CANCEL"
WORK_POST = "MAINTENANCE_WORK_POST"
WORK_CORRECT = "MAINTENANCE_WORK_CORRECT"
WORK_VOID = "MAINTENANCE_WORK_VOID"


class WorkRefused(CommandRefused):
    """A refusal a page can place: the field it is about."""

    def __init__(self, reason_code, field=None):
        super().__init__(reason_code)
        self.field = field


@dataclass(frozen=True)
class WorkText:
    """What a work record says. A draft may leave out what posting needs."""

    kind: str
    performed_at: datetime | None = None
    description: str = ""
    performed_by: str = ""
    # {"odometer": (value, unit), "hours": value}
    readings: dict = field(default_factory=dict)
    rule_ids: tuple[str, ...] = ()
    # The service vendor that did it, instead of performed_by.
    vendor_id: str | None = None


def _words(value, name, limit, *, required):
    try:
        return _text(value, name, limit, required=required)
    except RuleRefused:
        raise WorkRefused("INVALID_WORK", name) from None


def clean_work(text, *, draft=False, scope=VEHICLE_SCOPE):
    """The record as it is stored, or a refusal naming the first field that is wrong."""
    if not isinstance(text, WorkText):
        raise WorkRefused("INVALID_WORK")
    if not isinstance(text.kind, str) or text.kind not in WORK_KINDS:
        raise WorkRefused("INVALID_WORK", "kind")
    if text.performed_at is None:
        if not draft:
            raise WorkRefused("INVALID_WORK", "performed_at")
        performed_at = None
    else:
        performed_at = clean_instant(text.performed_at, "performed_at")
    if not isinstance(text.readings, dict):
        raise ReadingRefused("INVALID_READING")
    if text.readings and not scope.has_readings:
        raise ReadingRefused("TIME_ONLY", "readings")
    if not isinstance(text.rule_ids, (tuple, list)) or len(text.rule_ids) > MAX_RULES:
        raise WorkRefused("INVALID_WORK", "rules")
    try:
        rule_ids = tuple(sorted({str(canonical_id(rule_id)) for rule_id in text.rule_ids}))
    except ValueError:
        raise WorkRefused("INVALID_WORK", "rules") from None
    try:
        vendor_id = str(canonical_id(text.vendor_id)) if text.vendor_id is not None else None
    except ValueError:
        raise WorkRefused("VENDOR_NOT_FOUND", "vendor") from None
    performed_by = _words(
        text.performed_by,
        "performed_by",
        MAX_PERFORMER,
        required=not draft and vendor_id is None,
    )
    if vendor_id is not None and performed_by:
        raise WorkRefused("TWO_PERFORMERS", "vendor")
    return WorkText(
        kind=text.kind,
        performed_at=performed_at,
        description=_words(text.description, "description", MAX_TEXT, required=not draft),
        performed_by=performed_by,
        readings=clean_readings(text.readings) if text.readings else {},
        rule_ids=rule_ids,
        vendor_id=vendor_id,
    )


def _values(text):
    return {
        "kind": text.kind,
        "performed_at": text.performed_at.isoformat() if text.performed_at else None,
        "description": text.description,
        "performed_by": text.performed_by,
        "vendor_id": text.vendor_id,
        "readings": readings_text(text.readings),
        "rules": list(text.rule_ids),
    }


def _revision(value):
    if type(value) is not int:  # True equals 1, so it would pass as the first revision
        raise WorkRefused("INVALID_WORK")
    return value


def _reason(value):
    return _words("" if value is None else value, "reason", MAX_TEXT, required=True)


def _hold_subject(scope, organization_id, subject_id):
    """Hold the vehicle's or asset's row; one out of use may still get past records."""
    if not scope.hold(organization_id, [subject_id]):
        raise WorkRefused(scope.not_found, scope.kind)


def _plan_readings(scope, organization_id, actor, subject_id, text, **options):
    if not scope.has_readings:
        return SimpleNamespace(apply=lambda _receipt, _actor: None, entries={}, confirmed=())
    return plan_readings(
        organization_id,
        str(actor.user.pk),
        subject_id,
        text.readings,
        taken_at=text.performed_at,
        **options,
    )


def _subject_rules(scope, organization_id, subject_id, rule_ids, *, kept=()):
    """Refuse a rule of another vehicle or asset, or an ended one that the record did not name before."""
    if not rule_ids:
        return
    active = {}
    rows = (
        MaintenanceRuleVersion.objects.filter(
            organization_id=organization_id,
            rule_id__in=rule_ids,
            **{f"rule__{scope.column}": subject_id},
        )
        .order_by("revision")
        .values_list("rule_id", "active")
    )
    for rule_id, is_active in rows:
        active[str(rule_id)] = is_active
    if set(active) != set(rule_ids):
        raise WorkRefused("RULE_NOT_FOUND", "rules")
    if any(not active[rule_id] and rule_id not in kept for rule_id in rule_ids):
        raise WorkRefused("RULE_ENDED", "rules")


def _vendor(organization_id, vendor_id, *, kept=None):
    """Refuse a vendor out of use, unless the record named it before (MVN-1)."""
    if vendor_id is None or vendor_id == kept:
        return
    vendor = hold_vendor(organization_id, vendor_id)
    if vendor is None or not vendor["service_vendor"]:
        raise WorkRefused("VENDOR_NOT_FOUND", "vendor")
    if not vendor["active"]:
        raise WorkRefused("VENDOR_INACTIVE", "vendor")


def _may_change_costs(actor, costs, scope):
    if costs is not None and not has_group(actor.user, scope.module, COSTS):
        raise CommandDenied(actor)


def _asked(costs):
    return None if costs is None else as_json(costs)


def _past(performed_at, now):
    if performed_at > now:
        raise WorkRefused("DONE_IN_FUTURE", "performed_at")


def _command(command_type, request, prepare, context, scope=VEHICLE_SCOPE):
    return _run(
        command_type,
        scope.module,
        {"scope": scope.key, **request},
        prepare,
        agency_lock=False,
        context=context,
        group=GROUP,
    )


# Drafts (MWK-2)


def current_draft(organization_id, draft_id, scope=VEHICLE_SCOPE, *, lock=False):
    rows = scope.only(
        MaintenanceWorkDraft.objects.filter(organization_id=organization_id, pk=draft_id)
    )
    return (rows.select_for_update() if lock else rows).first()


def draft_text(draft):
    """The WorkText an open draft holds."""
    readings = {}
    if draft.odometer is not None:
        readings["odometer"] = (draft.odometer, draft.odometer_unit)
    if draft.hours is not None:
        readings["hours"] = draft.hours
    return WorkText(
        draft.kind,
        draft.performed_at,
        draft.description,
        draft.performed_by,
        readings,
        tuple(draft.rule_ids),
        draft.vendor_id,
    )


def _open_draft(scope, organization_id, draft_id, expected_revision, subject_id=None):
    """The draft with its row held. The subject's row is always taken first."""
    draft = current_draft(organization_id, draft_id, scope, lock=True)
    if draft is None or (subject_id is not None and scope.of(draft) != subject_id):
        raise WorkRefused("DRAFT_NOT_FOUND")
    if draft.state != "OPEN":
        raise WorkRefused("DRAFT_CLOSED")
    if draft.revision != expected_revision:
        raise WorkRefused("STALE_DRAFT")
    return draft


def _draft_columns(text):
    odometer, unit = text.readings.get("odometer", (None, None))
    return {
        "kind": text.kind,
        "performed_at": text.performed_at,
        "description": text.description,
        "performed_by": text.performed_by,
        "vendor_id": text.vendor_id,
        "odometer": odometer,
        "odometer_unit": unit,
        "hours": text.readings.get("hours", (None,))[0],
        "rule_ids": list(text.rule_ids),
    }


def _write_draft(draft_id, receipt, actor, **changes):
    draft = MaintenanceWorkDraft.objects.get(pk=draft_id)
    for name, value in changes.items():
        setattr(draft, name, value)
    draft.revision += 1
    draft.command, draft.actor_user, draft.recorded_at = receipt, actor.user, receipt.recorded_at
    draft.save()


def save_draft(
    *,
    text,
    vehicle_id=None,
    asset_id=None,
    draft_id=None,
    expected_revision=None,
    costs=None,
    **context,
):
    """Save work not posted yet, new or again. It changes no rule, reading or total."""
    organization_id = context["organization_id"]
    scope, subject_id = named_subject(vehicle_id, asset_id)
    text = clean_work(text, draft=True, scope=scope)
    costs = None if costs is None else clean_costs(costs)
    if draft_id is not None:
        draft_id = str(canonical_id(draft_id))
        _revision(expected_revision)
    elif expected_revision is not None:
        raise WorkRefused("INVALID_WORK")

    def prepare(actor):
        _may_change_costs(actor, costs, scope)
        _hold_subject(scope, organization_id, subject_id)
        _subject_rules(scope, organization_id, subject_id, text.rule_ids)
        before, had, kept = None, NOTHING, None
        if draft_id is not None:
            draft = _open_draft(scope, organization_id, draft_id, expected_revision, subject_id)
            before = _values(clean_work(draft_text(draft), draft=True))
            had, kept = from_json(draft.costs), draft.vendor_id
        _vendor(organization_id, text.vendor_id, kept=kept)
        saved_id = draft_id or new_id()
        columns = _draft_columns(text)
        if costs is not None:
            columns["costs"] = as_json(costs) if costs else {}

        def apply(receipt, current):
            if draft_id is not None:
                _write_draft(draft_id, receipt, current, **columns)
                return
            MaintenanceWorkDraft.objects.create(
                id=saved_id,
                organization_id=organization_id,
                **{scope.column: subject_id},
                created_by=current.user,
                created_at=receipt.recorded_at,
                command=receipt,
                actor_user=current.user,
                recorded_at=receipt.recorded_at,
                **columns,
            )

        revision = 1 if draft_id is None else expected_revision + 1
        return Plan(
            response_body={"code": "DRAFT_SAVED", "draft_id": saved_id, "revision": revision},
            apply=apply,
            prior_snapshot=_snapshot(before) if before else None,
            new_snapshot=_snapshot(
                {
                    "draft_id": saved_id,
                    scope.column: subject_id,
                    "costs_changed": costs is not None and costs != had,
                    **_values(text),
                }
            ),
        )

    request = {
        scope.column: subject_id,
        "draft_id": draft_id,
        "expected_revision": expected_revision,
        "text": _values(text),
        "costs": _asked(costs),
    }
    return _command(DRAFT_SAVE, request, prepare, context, scope)


def cancel_draft(*, draft_id, expected_revision, scope=VEHICLE_SCOPE, **context):
    """Cancel an open draft; it stays in the record (MWK-2)."""
    draft_id = str(canonical_id(draft_id))
    _revision(expected_revision)

    def prepare(actor):
        _open_draft(scope, context["organization_id"], draft_id, expected_revision)

        def apply(receipt, current):
            _write_draft(draft_id, receipt, current, state="CANCELLED")

        return Plan(
            response_body={"code": "DRAFT_CANCELLED", "draft_id": draft_id},
            apply=apply,
            new_snapshot=_snapshot({"draft_id": draft_id, "state": "CANCELLED"}),
        )

    request = {"draft_id": draft_id, "expected_revision": expected_revision}
    return _command(DRAFT_CANCEL, request, prepare, context, scope)


# Posted work (MWK-1, MWK-3 to MWK-5)


def current_work(organization_id, work_id, scope=VEHICLE_SCOPE):
    """The newest version of a work record of this scope, or None."""
    versions = MaintenanceWorkVersion.objects.filter(
        organization_id=organization_id, work_id=work_id
    )
    return scope.only(versions, "work__").select_related("work").order_by("-revision").first()


def newest_versions(organization_id, scope=VEHICLE_SCOPE):
    """The version in effect of every work record of this scope, voids included."""
    newer = MaintenanceWorkVersion.objects.filter(
        organization_id=organization_id,
        work_id=OuterRef("work_id"),
        revision__gt=OuterRef("revision"),
    )
    return scope.only(
        MaintenanceWorkVersion.objects.filter(~Exists(newer), organization_id=organization_id),
        "work__",
    )


def _write_version(
    receipt, actor, *, work_id, revision, event, text, costs, reading_ids, reason=None
):
    version = MaintenanceWorkVersion.objects.create(
        work_id=work_id,
        revision=revision,
        event=event,
        reason=reason,
        kind=text.kind,
        performed_at=text.performed_at,
        description=text.description,
        performed_by=text.performed_by,
        vendor_id=text.vendor_id,
        odometer_reading_id=reading_ids.get("odometer"),
        hours_reading_id=reading_ids.get("hours"),
        **_evidence(receipt, actor),
    )
    for rule_id in text.rule_ids:
        MaintenanceCompletion.objects.create(
            organization_id=receipt.organization_id, version=version, rule_id=rule_id
        )
    write_lines(version, costs)


def post_work(
    *,
    text,
    vehicle_id=None,
    asset_id=None,
    draft_id=None,
    expected_revision=None,
    costs=None,
    confirm=(),
    **context,
):
    """Post work with its readings and the rules it completes: all of it, or nothing (MWK-2)."""
    organization_id = context["organization_id"]
    scope, subject_id = named_subject(vehicle_id, asset_id)
    text = clean_work(text, scope=scope)
    costs = None if costs is None else clean_costs(costs)
    confirm = clean_confirm(confirm)
    if draft_id is not None:
        draft_id = str(canonical_id(draft_id))
        _revision(expected_revision)
    elif expected_revision is not None:
        raise WorkRefused("INVALID_WORK")

    def prepare(actor):
        _may_change_costs(actor, costs, scope)
        _hold_subject(scope, organization_id, subject_id)
        posted = NOTHING if costs is None else costs
        if draft_id is not None:
            draft = _open_draft(scope, organization_id, draft_id, expected_revision, subject_id)
            if costs is None:
                posted = from_json(draft.costs)
        now = timezone.now()
        _past(text.performed_at, now)
        _subject_rules(scope, organization_id, subject_id, text.rule_ids)
        _vendor(organization_id, text.vendor_id)
        readings = _plan_readings(
            scope,
            organization_id,
            actor,
            subject_id,
            text,
            now=now,
            confirm=confirm,
        )
        work_id = new_id()

        def apply(receipt, current):
            readings.apply(receipt, current)
            MaintenanceWork.objects.create(
                id=work_id,
                organization_id=organization_id,
                **{scope.column: subject_id},
                command=receipt,
                actor_user=current.user,
                recorded_at=receipt.recorded_at,
            )
            _write_version(
                receipt,
                current,
                work_id=work_id,
                revision=1,
                event="POSTED",
                text=text,
                costs=posted,
                reading_ids=readings.entries,
            )
            if draft_id is not None:
                # The closed draft says what was posted, also when that was never saved before.
                _write_draft(
                    draft_id,
                    receipt,
                    current,
                    state="POSTED",
                    work_id=work_id,
                    costs=as_json(posted) if posted else {},
                    **_draft_columns(text),
                )

        return Plan(
            response_body={
                "code": "WORK_POSTED",
                "work_id": work_id,
                "entries": readings.entries,
            },
            apply=apply,
            response_status=201,
            new_snapshot=_snapshot(
                {
                    "work_id": work_id,
                    scope.column: subject_id,
                    "draft_id": draft_id,
                    "entries": readings.entries,
                    "confirmed": list(readings.confirmed),
                    "costs_recorded": bool(posted),
                    **_values(text),
                }
            ),
            recorded_at=now,
        )

    request = {
        scope.column: subject_id,
        "draft_id": draft_id,
        "expected_revision": expected_revision,
        "confirm": list(confirm),
        "text": _values(text),
        "costs": _asked(costs),
    }
    return _command(WORK_POST, request, prepare, context, scope)


def _hold_work(scope, organization_id, work_id, expected_revision):
    """The newest version, with the subject's row held, or a refusal."""
    works = MaintenanceWork.objects.filter(organization_id=organization_id, pk=work_id)
    first = scope.only(works).first()
    if first is None:
        raise WorkRefused("WORK_NOT_FOUND")
    _hold_subject(scope, organization_id, scope.of(first))
    version = current_work(organization_id, work_id, scope)
    if version.event == "VOIDED":
        raise WorkRefused("WORK_VOIDED")
    if version.revision != expected_revision:
        raise WorkRefused("STALE_WORK")
    return version


def rules_of(version):
    return tuple(
        sorted(str(rule_id) for rule_id in version.rules.values_list("rule_id", flat=True))
    )


def readings_of(organization_id, version):
    """{kind: what the work's reading says now}; none for one that was invalidated."""
    asked = {
        kind: {getattr(version, f"{kind}_reading_id")}
        for kind in KINDS
        if getattr(version, f"{kind}_reading_id")
    }
    found = current_readings(organization_id, asked) if asked else {}
    return {kind: row for kind, rows in found.items() for row in rows.values()}


def _stored_text(version):
    return WorkText(
        version.kind,
        version.performed_at,
        version.description,
        version.performed_by,
        {},
        rules_of(version),
        version.vendor_id,
    )


def _stored_costs(version):
    return costs_of(version.organization_id, [version.pk])[str(version.pk)]


def correct_work(
    *,
    work_id,
    expected_revision,
    text,
    reason,
    costs=None,
    replace=(),
    confirm=(),
    scope=VEHICLE_SCOPE,
    **context,
):
    """Post a new version of work in effect, with a reason (MWK-4).

    ``text.readings`` adds a reading the work does not have. For a kind named in ``replace`` it
    replaces the one it has, which only that reading's author may do; the new one is taken when the
    corrected work was done (MTR-3). Every other reading stays as it is.
    """
    organization_id = context["organization_id"]
    work_id = str(canonical_id(work_id))
    _revision(expected_revision)
    text = clean_work(text, scope=scope)
    costs = None if costs is None else clean_costs(costs)
    reason = _reason(reason)
    replace, confirm = clean_confirm(replace), clean_confirm(confirm)
    if not set(replace) <= set(text.readings):
        raise ReadingRefused("INVALID_READING", "replace")

    def prepare(actor):
        _may_change_costs(actor, costs, scope)
        version = _hold_work(scope, organization_id, work_id, expected_revision)
        had = _stored_costs(version)
        now = timezone.now()
        _past(text.performed_at, now)
        subject_id, before = scope.of(version.work), _stored_text(version)
        _subject_rules(scope, organization_id, subject_id, text.rule_ids, kept=before.rule_ids)
        _vendor(organization_id, text.vendor_id, kept=before.vendor_id)
        has = readings_of(organization_id, version)
        for kind in text.readings:
            if (kind in has) != (kind in replace):
                raise ReadingRefused(
                    "WORK_HAS_READING" if kind in has else "READING_NOT_EFFECTIVE", kind
                )
        readings = _plan_readings(
            scope,
            organization_id,
            actor,
            subject_id,
            text,
            now=now,
            confirm=confirm,
            replacing={kind: has[kind].root_id for kind in replace},
            reason=reason,
        )
        # An invalidated reading is no longer the work's; its history keeps it.
        reading_ids = {
            **{kind: row.root_id for kind, row in has.items()},
            **readings.entries,
        }

        def apply(receipt, current):
            readings.apply(receipt, current)
            _write_version(
                receipt,
                current,
                work_id=work_id,
                revision=version.revision + 1,
                event="CORRECTED",
                text=text,
                costs=had if costs is None else costs,
                reading_ids=reading_ids,
                reason=reason,
            )

        return Plan(
            response_body={
                "code": "WORK_CORRECTED",
                "work_id": work_id,
                "revision": version.revision + 1,
                "entries": readings.entries,
            },
            apply=apply,
            prior_snapshot=_snapshot({"work_id": work_id, **_values(before)}),
            new_snapshot=_snapshot(
                {
                    "work_id": work_id,
                    scope.column: subject_id,
                    "reason": reason,
                    "entries": readings.entries,
                    "replaced": list(replace),
                    "confirmed": list(readings.confirmed),
                    "costs_changed": costs is not None and costs != had,
                    **_values(text),
                }
            ),
            recorded_at=now,
        )

    request = {
        "work_id": work_id,
        "expected_revision": expected_revision,
        "reason": reason,
        "replace": list(replace),
        "confirm": list(confirm),
        "text": _values(text),
        "costs": _asked(costs),
    }
    return _command(WORK_CORRECT, request, prepare, context, scope)


def void_work(*, work_id, expected_revision, reason, scope=VEHICLE_SCOPE, **context):
    """End a work record with a reason (MWK-4). Its readings stay in effect."""
    organization_id = context["organization_id"]
    work_id = str(canonical_id(work_id))
    _revision(expected_revision)
    reason = _reason(reason)

    def prepare(actor):
        version = _hold_work(scope, organization_id, work_id, expected_revision)
        text, costs = _stored_text(version), _stored_costs(version)

        def apply(receipt, current):
            _write_version(
                receipt,
                current,
                work_id=work_id,
                revision=version.revision + 1,
                event="VOIDED",
                text=text,
                costs=costs,
                reading_ids={kind: getattr(version, f"{kind}_reading_id") for kind in KINDS},
                reason=reason,
            )

        return Plan(
            response_body={"code": "WORK_VOIDED", "work_id": work_id},
            apply=apply,
            prior_snapshot=_snapshot({"work_id": work_id, **_values(text)}),
            new_snapshot=_snapshot({"work_id": work_id, "reason": reason, "event": "VOIDED"}),
            recorded_at=timezone.now(),
        )

    request = {"work_id": work_id, "expected_revision": expected_revision, "reason": reason}
    return _command(WORK_VOID, request, prepare, context, scope)
