"""Maintenance templates, rules and margins, each change audited (SPEC 19.0.0 §11.3, issue #807).

Every change is one command with one receipt and one new append-only revision per thing changed.
A caller sends the revision its page showed; if there is a newer one, the change is refused.
Rule changes hold the row of the vehicle or asset; template and margin changes hold the agency's row, which
rule changes read in share mode, so neither can change under the other.
"""

from dataclasses import asdict, dataclass, fields
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.utils import timezone

from cya.authorization.backend import canonical_id, load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, current_custom_role_ids, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.core.evidence import MAX_TEXT
from cya.maintenance.access import has_group
from cya.maintenance.due_state import (
    DEFAULT_AGENCY_TIME_MARGIN_DAYS,
    DEFAULT_AGENCY_USAGE_MARGINS,
    TimeInterval,
    UsageInterval,
    validate_rule_warning_margin,
)
from cya.maintenance.models import (
    DISTANCE_UNITS,
    FIRST_START,
    GRANT_MODULES,
    LAST_START,
    MAX_NAME,
    MAX_TIME_AMOUNT,
    READING_LIMIT,
    MaintenanceRule,
    MaintenanceRuleVersion,
    MaintenanceSetting,
    MaintenanceTemplate,
)
from cya.maintenance.subjects import VEHICLE_SCOPE, named_subject
from cya.maintenance.vehicles import latest_readings
from cya.routing.modules import VEHICLE_MAINTENANCE

GROUP = "manage_rules"
MAX_TARGETS = 100

TEMPLATE_SAVE = "MAINTENANCE_TEMPLATE_SAVE"
TEMPLATE_SET_ACTIVE = "MAINTENANCE_TEMPLATE_SET_ACTIVE"
TEMPLATE_APPLY = "MAINTENANCE_TEMPLATE_APPLY"
RULE_CREATE = "MAINTENANCE_RULE_CREATE"
RULE_CHANGE = "MAINTENANCE_RULE_CHANGE"
RULE_END = "MAINTENANCE_RULE_END"
RULE_RESTART = "MAINTENANCE_RULE_RESTART"
MARGINS_SET = "MAINTENANCE_MARGINS_SET"


class RuleRefused(CommandRefused):
    """A refusal a page can place: the field it is about, or {subject id: code} for targets."""

    def __init__(self, reason_code, field=None, targets=None):
        super().__init__(reason_code)
        self.field = field
        self.targets = targets or {}


@dataclass(frozen=True)
class RuleText:
    """What a template or a rule says (MRL-2, MRL-5, MRL-8). A null margin is the agency's."""

    name: str
    instructions: str = ""
    time_amount: int | None = None
    time_unit: str | None = None
    time_margin_days: int | None = None
    distance_amount: Decimal | None = None
    distance_unit: str | None = None
    distance_margin: Decimal | None = None
    hours_amount: Decimal | None = None
    hours_margin: Decimal | None = None
    fixed_calendar: bool = False


@dataclass(frozen=True)
class Start:
    """Where a rule counts from (MRL-4). The odometer reading is in the rule's distance unit."""

    on: date
    odometer: Decimal | None = None
    hours: Decimal | None = None


@dataclass(frozen=True)
class Target:
    """One vehicle or asset a template is applied to.

    The distance fields are for a vehicle whose readings use the other unit: the interval the
    user entered in that unit, never a conversion (MRL-3).
    """

    subject_id: str
    start: Start
    distance_amount: Decimal | None = None
    distance_unit: str | None = None
    distance_margin: Decimal | None = None


TEXT_FIELDS = tuple(field.name for field in fields(RuleText))


def text_of(row):
    """The RuleText a stored template or rule version holds."""
    return RuleText(**{name: getattr(row, name) for name in TEXT_FIELDS})


def start_of(version):
    return Start(version.start_on, version.start_odometer, version.start_hours)


def _text(value, field, limit, *, required):
    if not isinstance(value, str):
        raise RuleRefused("INVALID_RULE", field)
    value = value.replace("\r\n", "\n").strip()
    if len(value) > limit or "\x00" in value or (required and not value):
        raise RuleRefused("INVALID_RULE", field)
    return value


def _whole(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise RuleRefused("INVALID_RULE", field)
    return value


def _tenths(value, field, *, positive=False):
    """A usage amount, margin or reading: at most one decimal place, below ten million."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise RuleRefused("INVALID_RULE", field)
    if not (0 < value if positive else 0 <= value) or value >= READING_LIMIT:
        raise RuleRefused("INVALID_RULE", field)
    try:
        exact = value.quantize(Decimal("0.1"))
    except InvalidOperation:
        raise RuleRefused("INVALID_RULE", field) from None
    if exact != value:
        raise RuleRefused("INVALID_RULE", field)
    return exact


def _margin(interval, field):
    try:
        validate_rule_warning_margin(interval)
    except ValueError:
        raise RuleRefused("MARGIN_TOO_LONG", field) from None


def clean_text(module, text):
    """The text as it is stored, or RuleRefused naming the first field that is wrong."""
    if not isinstance(text, RuleText) or type(text.fixed_calendar) is not bool:
        raise RuleRefused("INVALID_RULE")
    values = {
        "name": _text(text.name, "name", MAX_NAME, required=True),
        "instructions": _text(text.instructions, "instructions", MAX_TEXT, required=False),
        "fixed_calendar": text.fixed_calendar,
    }
    if text.time_amount is None:
        if text.time_unit is not None or text.time_margin_days is not None:
            raise RuleRefused("INVALID_RULE", "time_amount")
        if text.fixed_calendar:
            raise RuleRefused("INVALID_RULE", "fixed_calendar")
    else:
        if not isinstance(text.time_unit, str) or text.time_unit not in MAX_TIME_AMOUNT:
            raise RuleRefused("INVALID_RULE", "time_unit")
        amount = _whole(text.time_amount, "time_amount", 1, MAX_TIME_AMOUNT[text.time_unit])
        margin = text.time_margin_days
        if margin is not None:
            _whole(margin, "time_margin_days", 0, MAX_TIME_AMOUNT["days"])
            _margin(TimeInterval(amount, text.time_unit, margin), "time_margin_days")
        values.update(time_amount=amount, time_unit=text.time_unit, time_margin_days=margin)
    for kind in ("distance", "hours"):
        amount, margin = getattr(text, f"{kind}_amount"), getattr(text, f"{kind}_margin")
        unit = text.distance_unit if kind == "distance" else "engine_hours"
        if amount is None:
            if margin is not None or (kind == "distance" and unit is not None):
                raise RuleRefused("INVALID_RULE", f"{kind}_amount")
            continue
        if module != VEHICLE_MAINTENANCE:
            raise RuleRefused("TIME_ONLY", f"{kind}_amount")
        if kind == "distance":
            if unit not in DISTANCE_UNITS:
                raise RuleRefused("INVALID_RULE", "distance_unit")
            values["distance_unit"] = unit
        amount = _tenths(amount, f"{kind}_amount", positive=True)
        if margin is not None:
            margin = _tenths(margin, f"{kind}_margin")
            _margin(UsageInterval(amount, unit, margin), f"{kind}_margin")
        values.update({f"{kind}_amount": amount, f"{kind}_margin": margin})
    cleaned = RuleText(**values)
    if (cleaned.time_amount, cleaned.distance_amount, cleaned.hours_amount) == (None, None, None):
        raise RuleRefused("NO_INTERVAL")
    return cleaned


def clean_start(text, start):
    """A starting point that fits the rule: a reading only for an interval the rule has."""
    on = start.on if isinstance(start, Start) else None
    if not isinstance(on, date) or isinstance(on, datetime) or not FIRST_START <= on <= LAST_START:
        raise RuleRefused("INVALID_RULE", "start_on")
    readings = {}
    for kind, value, amount in (
        ("odometer", start.odometer, text.distance_amount),
        ("hours", start.hours, text.hours_amount),
    ):
        if value is None:
            continue
        if amount is None:
            raise RuleRefused("INVALID_RULE", f"start_{kind}")
        readings[kind] = _tenths(value, f"start_{kind}")
    return Start(on, **readings)


def _reason(value, *, required):
    value = _text("" if value is None else value, "reason", MAX_TEXT, required=required)
    return value or None


def _revision(value):
    """An exact integer: True equals 1, so it would pass as the first revision."""
    if type(value) is not int:
        raise RuleRefused("INVALID_RULE")
    return value


def _plain(values):
    """JSON values for a digest or snapshot: exact decimals and dates as text."""
    return {
        key: str(value) if isinstance(value, (Decimal, date)) else value
        for key, value in values.items()
    }


def _version_values(text, start, *, active=True, reason=None):
    return {
        **_plain(asdict(text)),
        "start": _plain(asdict(start)),
        "active": active,
        "reason": reason,
    }


def _snapshot(values):
    return {"schema_version": 1, "values": values}


def _module(module):
    if module not in GRANT_MODULES:
        raise RuleRefused("INVALID_RULE")
    return module


def _authorizer(organization_id, actor_id, module, *, agency_lock, group, role):
    backend = DatabaseRoleBackend()

    def authorize(_organization):
        # Grants change under the agency's exclusive lock, so the group read here stays true.
        with locked_identities(
            organization_id,
            [actor_id],
            lock_organization=agency_lock,
            share_organization=not agency_lock,
        ) as (_org, users):
            user = users[actor_id]
            roles = {
                Role.CREW if role == Role.EMT else role for role in load_state(backend, user).grants
            }
            actor = Actor(user=user, roles=tuple(sorted(role.value for role in roles)))
            if (role is not None and role not in roles) or not has_group(user, module, group):
                raise CommandDenied(actor)
            return actor

    return authorize


def _run(command_type, module, request, prepare, *, agency_lock, context, group=GROUP, role=None):
    # Refused while the agency does not have the module (AC-57(3)).
    prepare.cya_module = module
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=_authorizer(
            context["organization_id"],
            context["actor_id"],
            module,
            agency_lock=agency_lock,
            group=group,
            role=role,
        ),
        prepare=prepare,
    )


def _evidence(receipt, actor):
    return {
        "organization_id": receipt.organization_id,
        "command": receipt,
        "actor_user": actor.user,
        "actor_roles_at_time": list(actor.roles),
        "actor_custom_roles_at_time": sorted(current_custom_role_ids(actor.user)),
        "recorded_at": receipt.recorded_at,
    }


# Templates (MRL-1)


def current_template(organization_id, module, template_key):
    return (
        MaintenanceTemplate.objects.filter(
            organization_id=organization_id, module=module, template_key=template_key
        )
        .order_by("-revision")
        .first()
    )


def _expected_template(organization_id, module, template_key, revision):
    template = current_template(organization_id, module, template_key)
    if template is None:
        raise RuleRefused("TEMPLATE_NOT_FOUND")
    if template.revision != revision:
        raise RuleRefused("STALE_TEMPLATE")
    return template


def _template_values(text, active, reason):
    return {**_plain(asdict(text)), "active": active, "reason": reason}


def _write_template(command_type, request, context, plan_values):
    """One new template revision; plan_values() gives (prior row, key, text, active, reason)."""
    module = request["module"]

    def prepare(_actor):
        prior, key, text, active, reason = plan_values()
        revision = prior.revision + 1 if prior else 1

        def apply(receipt, actor):
            MaintenanceTemplate.objects.create(
                template_key=key,
                module=module,
                revision=revision,
                active=active,
                reason=reason,
                **asdict(text),
                **_evidence(receipt, actor),
            )

        name = {"template_id": key, "module": module}
        before = prior and {
            **name,
            "revision": prior.revision,
            **_template_values(text_of(prior), prior.active, prior.reason),
        }
        after = {**name, "revision": revision, **_template_values(text, active, reason)}
        return Plan(
            response_body={"code": command_type, "template_id": key, "revision": revision},
            apply=apply,
            prior_snapshot=_snapshot(before) if before else None,
            new_snapshot=_snapshot(after),
        )

    return _run(command_type, module, request, prepare, agency_lock=True, context=context)


def create_template(*, module, text, **context):
    _module(module)
    text = clean_text(module, text)
    # The operation names the template, so a repeat of the request is the same template.
    key = canonical_id(context["operation_id"])
    request = {"module": module, "template_id": None, "text": _plain(asdict(text))}
    return _write_template(TEMPLATE_SAVE, request, context, lambda: (None, key, text, True, None))


def change_template(*, module, template_id, expected_revision, text, **context):
    """Change what a template says. Rules already made from it stay as they are (MRL-1)."""
    _module(module)
    _revision(expected_revision)
    text = clean_text(module, text)
    canonical_id(template_id)
    request = {
        "module": module,
        "template_id": template_id,
        "expected_revision": expected_revision,
        "text": _plain(asdict(text)),
    }

    def values():
        prior = _expected_template(
            context["organization_id"], module, template_id, expected_revision
        )
        if text_of(prior) == text:
            raise RuleRefused("NO_CHANGE")
        return prior, template_id, text, prior.active, prior.reason

    return _write_template(TEMPLATE_SAVE, request, context, values)


def set_template_active(*, module, template_id, expected_revision, active, reason=None, **context):
    _module(module)
    _revision(expected_revision)
    canonical_id(template_id)
    if type(active) is not bool:
        raise RuleRefused("INVALID_RULE")
    reason = _reason(reason, required=False)
    request = {
        "module": module,
        "template_id": template_id,
        "expected_revision": expected_revision,
        "active": active,
        "reason": reason,
    }

    def values():
        prior = _expected_template(
            context["organization_id"], module, template_id, expected_revision
        )
        if prior.active == active:
            raise RuleRefused("NO_CHANGE")
        return prior, template_id, text_of(prior), active, reason

    return _write_template(TEMPLATE_SET_ACTIVE, request, context, values)


# Rules (MRL-1 to MRL-7)


def vehicle_distance_unit(organization_id, vehicle_id):
    """The unit of the vehicle's odometer readings, or None before the first one (MRL-3)."""
    latest = latest_readings(organization_id, [vehicle_id])[vehicle_id].get("odometer")
    return latest.unit if latest else None


def _agency_date(organization, instant):
    return instant.astimezone(ZoneInfo(organization.station_zone)).date()


def _check_subject(actor, subject_id, text, start):
    """The refusal code for this rule on this subject, or None. The subject's row is held.

    Only a vehicle's rule has a distance or a reading (MRL-2).
    """
    if text.distance_unit is not None:
        unit = vehicle_distance_unit(str(actor.user.organization_id), subject_id)
        if unit is not None and unit != text.distance_unit:
            return "VEHICLE_UNIT"
    # A date to come may be chosen, but nobody knows a reading on it.
    if (start.odometer, start.hours) != (None, None) and start.on > _agency_date(
        actor.user.organization, timezone.now()
    ):
        return "READING_IN_FUTURE"
    return None


def _create_version(rule, revision, event, text, start, evidence, *, reason=None, template=None):
    return MaintenanceRuleVersion.objects.create(
        rule=rule,
        revision=revision,
        event=event,
        active=event != "ENDED",
        reason=reason,
        source_template=template,
        start_on=start.on,
        start_odometer=start.odometer,
        start_odometer_unit=text.distance_unit if start.odometer is not None else None,
        start_hours=start.hours,
        **asdict(text),
        **evidence,
    )


def _create_rules(command_type, scope, request, context, targets, template_of=None):
    """New rules, all or none. targets: ((subject id, text, start), ...), checked for form."""
    organization_id = context["organization_id"]
    request = {"scope": scope.key, **request}

    def prepare(actor):
        template = template_of() if template_of else None
        plans = targets(template) if callable(targets) else targets
        found = scope.hold(organization_id, [subject_id for subject_id, _text, _start in plans])
        refused = {}
        for subject_id, text, start in plans:
            code = (
                scope.not_found
                if subject_id not in found
                else _check_subject(actor, subject_id, text, start)
            )
            if code:
                refused[subject_id] = code
        if refused:
            codes = set(refused.values())
            raise RuleRefused(
                codes.pop() if len(codes) == 1 else "TARGETS_REFUSED", targets=refused
            )
        rules = [
            (
                MaintenanceRule(organization_id=organization_id, **{scope.column: subject_id}),
                text,
                start,
            )
            for subject_id, text, start in plans
        ]

        def apply(receipt, current):
            evidence = _evidence(receipt, current)
            for rule, text, start in rules:
                rule.command, rule.actor_user = receipt, current.user
                rule.recorded_at = receipt.recorded_at
                rule.save(force_insert=True)
                _create_version(rule, 1, "CREATED", text, start, evidence, template=template)

        made = [{"rule_id": str(rule.pk), scope.column: scope.of(rule)} for rule, *_ in rules]
        return Plan(
            response_body={"code": command_type, "rules": made},
            apply=apply,
            new_snapshot=_snapshot(
                {
                    "template_id": template and template.template_key,
                    "template_revision": template and template.revision,
                    "rules": [
                        {**name, "revision": 1, **_version_values(text, start)}
                        for name, (_rule, text, start) in zip(made, rules, strict=True)
                    ],
                }
            ),
        )

    return _run(command_type, scope.module, request, prepare, agency_lock=False, context=context)


def create_rule(*, text, start, vehicle_id=None, asset_id=None, **context):
    """A rule written for one vehicle or one asset without a template."""
    scope, subject_id = named_subject(vehicle_id, asset_id)
    text = clean_text(scope.module, text)
    start = clean_start(text, start)
    request = {scope.column: subject_id, **_version_values(text, start)}
    return _create_rules(RULE_CREATE, scope, request, context, ((subject_id, text, start),))


def _target_text(module, template_text, target):
    """The template's text for one target, with the interval entered in its own unit if any."""
    own = (target.distance_amount, target.distance_unit, target.distance_margin)
    if own == (None, None, None):
        return template_text
    if template_text.distance_amount is None or target.distance_unit == template_text.distance_unit:
        raise RuleRefused("INVALID_RULE", "distance_amount")
    values = asdict(template_text)
    values.update(
        distance_amount=target.distance_amount,
        distance_unit=target.distance_unit,
        distance_margin=target.distance_margin,
    )
    return clean_text(module, RuleText(**values))


def _check_target(target):
    """Refuse a target that is not made of the right types; planning checks its values."""
    if not isinstance(target, Target) or not isinstance(target.start, Start):
        raise RuleRefused("INVALID_RULE")
    canonical_id(target.subject_id)
    numbers = (
        target.distance_amount,
        target.distance_margin,
        target.start.odometer,
        target.start.hours,
    )
    if (
        any(value is not None and not isinstance(value, Decimal) for value in numbers)
        or not (target.distance_unit is None or isinstance(target.distance_unit, str))
        or not isinstance(target.start.on, date)
    ):
        raise RuleRefused("INVALID_RULE")


def apply_template(*, template_id, expected_revision, targets, scope=VEHICLE_SCOPE, **context):
    """Give each vehicle or asset its own rule from the template: every one of them, or none (MRL-1)."""
    canonical_id(template_id)
    _revision(expected_revision)
    if not isinstance(targets, (list, tuple)):
        raise RuleRefused("INVALID_RULE")
    if not 1 <= len(targets) <= MAX_TARGETS:
        raise RuleRefused("TARGET_COUNT")
    for target in targets:
        _check_target(target)
    if len({target.subject_id for target in targets}) != len(targets):
        raise RuleRefused("INVALID_RULE")

    def template_of():
        template = _expected_template(
            context["organization_id"], scope.module, template_id, expected_revision
        )
        if not template.active:
            raise RuleRefused("TEMPLATE_INACTIVE")
        return template

    def planned(template):
        plans, refused = [], {}
        for target in targets:
            try:
                text = _target_text(scope.module, text_of(template), target)
                plans.append((target.subject_id, text, clean_start(text, target.start)))
            except RuleRefused as refusal:
                refused[target.subject_id] = refusal.reason_code
        if refused:
            raise RuleRefused("TARGETS_REFUSED", targets=refused)
        return plans

    request = {
        "template_id": template_id,
        "expected_revision": expected_revision,
        "targets": [
            {**_plain(asdict(target)), "start": _plain(asdict(target.start))}
            for target in sorted(targets, key=lambda target: target.subject_id)
        ],
    }
    return _create_rules(TEMPLATE_APPLY, scope, request, context, planned, template_of)


def current_version(organization_id, rule_id, scope=VEHICLE_SCOPE):
    """The newest version of a rule of this scope, or None."""
    versions = MaintenanceRuleVersion.objects.filter(
        organization_id=organization_id, rule_id=rule_id
    )
    return scope.only(versions, "rule__").select_related("rule").order_by("-revision").first()


def _next_version(command_type, event, scope, context, rule_id, expected_revision, request, values):
    """One more version of a rule; values(prior) gives (text, start, reason)."""
    canonical_id(rule_id)
    _revision(expected_revision)
    organization_id = context["organization_id"]
    request = {
        "scope": scope.key,
        "rule_id": rule_id,
        "expected_revision": expected_revision,
        **request,
    }

    def prepare(actor):
        rules = MaintenanceRule.objects.filter(organization_id=organization_id, pk=rule_id)
        rule = scope.only(rules).first()
        if rule is None:
            raise RuleRefused("RULE_NOT_FOUND")
        subject_id = scope.of(rule)
        # The subject's row serializes the changes of its rules.
        if not scope.hold(organization_id, [subject_id]):
            raise RuleRefused(scope.not_found)
        prior = current_version(organization_id, rule_id, scope)
        if prior.revision != expected_revision:
            raise RuleRefused("STALE_RULE")
        if prior.active == (event == "RESTARTED"):
            raise RuleRefused("RULE_ACTIVE" if prior.active else "RULE_ENDED")
        text, start, reason = values(prior)
        if event != "ENDED":
            code = _check_subject(actor, subject_id, text, start)
            if code:
                raise RuleRefused(code, targets={subject_id: code})
        revision = prior.revision + 1

        def apply(receipt, current):
            _create_version(
                rule,
                revision,
                event,
                text,
                start,
                _evidence(receipt, current),
                reason=reason,
                template=prior.source_template,
            )

        name = {"rule_id": rule_id, scope.column: subject_id}
        before = _version_values(
            text_of(prior), start_of(prior), active=prior.active, reason=prior.reason
        )
        after = _version_values(text, start, active=event != "ENDED", reason=reason)
        return Plan(
            response_body={"code": command_type, **name, "revision": revision},
            apply=apply,
            prior_snapshot=_snapshot({**name, "revision": prior.revision, **before}),
            new_snapshot=_snapshot({**name, "revision": revision, **after}),
        )

    return _run(command_type, scope.module, request, prepare, agency_lock=False, context=context)


def change_rule(*, rule_id, expected_revision, text, start, scope=VEHICLE_SCOPE, **context):
    """Change what an active rule says or counts from (MRL-7, MDUE-4)."""
    text = clean_text(scope.module, text)
    start = clean_start(text, start)

    def values(prior):
        if (text_of(prior), start_of(prior)) == (text, start):
            raise RuleRefused("NO_CHANGE")
        return text, start, None

    request = _version_values(text, start)
    return _next_version(
        RULE_CHANGE, "CHANGED", scope, context, rule_id, expected_revision, request, values
    )


def end_rule(*, rule_id, expected_revision, reason, scope=VEHICLE_SCOPE, **context):
    reason = _reason(reason, required=True)
    return _next_version(
        RULE_END,
        "ENDED",
        scope,
        context,
        rule_id,
        expected_revision,
        {"reason": reason},
        lambda prior: (text_of(prior), start_of(prior), reason),
    )


def restart_rule(
    *, rule_id, expected_revision, text, start, reason=None, scope=VEHICLE_SCOPE, **context
):
    """Restart an ended rule from a new starting point (MRL-7)."""
    text = clean_text(scope.module, text)
    start = clean_start(text, start)
    reason = _reason(reason, required=False)
    return _next_version(
        RULE_RESTART,
        "RESTARTED",
        scope,
        context,
        rule_id,
        expected_revision,
        _version_values(text, start, reason=reason),
        lambda _prior: (text, start, reason),
    )


# The agency's margins (MRL-8)


@dataclass(frozen=True)
class Margins:
    """The agency's warning margins for a module; the usage ones are for vehicles only."""

    time_margin_days: int = DEFAULT_AGENCY_TIME_MARGIN_DAYS
    margin_mi: Decimal | None = None
    margin_km: Decimal | None = None
    margin_hours: Decimal | None = None

    def usage(self):
        return {
            "mi": self.margin_mi,
            "km": self.margin_km,
            "engine_hours": self.margin_hours,
        }


def starting_margins(module):
    if module != VEHICLE_MAINTENANCE:
        return Margins()
    return Margins(
        margin_mi=DEFAULT_AGENCY_USAGE_MARGINS["mi"],
        margin_km=DEFAULT_AGENCY_USAGE_MARGINS["km"],
        margin_hours=DEFAULT_AGENCY_USAGE_MARGINS["engine_hours"],
    )


def current_margins(organization_id, module):
    """(revision, Margins): revision 0 is the starting margins, before anyone changed them."""
    row = (
        MaintenanceSetting.objects.filter(organization_id=organization_id, module=module)
        .order_by("-revision")
        .first()
    )
    if row is None:
        return 0, starting_margins(module)
    return row.revision, Margins(
        row.time_margin_days, row.margin_mi, row.margin_km, row.margin_hours
    )


def set_margins(*, module, expected_revision, margins, **context):
    _module(module)
    _revision(expected_revision)
    if not isinstance(margins, Margins):
        raise RuleRefused("INVALID_RULE")
    _whole(margins.time_margin_days, "time_margin_days", 0, MAX_TIME_AMOUNT["days"])
    usage = {}
    for name in ("margin_mi", "margin_km", "margin_hours"):
        value = getattr(margins, name)
        if module == VEHICLE_MAINTENANCE:
            usage[name] = _tenths(value, name)
        elif value is not None:
            raise RuleRefused("TIME_ONLY", name)
    margins = Margins(margins.time_margin_days, **usage)
    values = _plain(asdict(margins))
    request = {"module": module, "expected_revision": expected_revision, **values}

    def prepare(_actor):
        revision, current = current_margins(context["organization_id"], module)
        if revision != expected_revision:
            raise RuleRefused("STALE_MARGINS")
        if current == margins:
            raise RuleRefused("NO_CHANGE")

        def apply(receipt, actor):
            MaintenanceSetting.objects.create(
                module=module,
                revision=revision + 1,
                **asdict(margins),
                **_evidence(receipt, actor),
            )

        return Plan(
            response_body={"code": MARGINS_SET, "module": module, "revision": revision + 1},
            apply=apply,
            prior_snapshot=_snapshot(
                {"module": module, "revision": revision, **_plain(asdict(current))}
            ),
            new_snapshot=_snapshot({"module": module, "revision": revision + 1, **values}),
        )

    return _run(MARGINS_SET, module, request, prepare, agency_lock=True, context=context)


UNSET_NAME = "A rule"


def version_names(organization_id, rule_ids):
    """[{"id", "name"}] of these rules by their present names, in name order."""
    names = {}
    rows = (
        MaintenanceRuleVersion.objects.filter(organization_id=organization_id, rule_id__in=rule_ids)
        .order_by("revision")
        .values_list("rule_id", "name")
    )
    for rule_id, name in rows:
        names[str(rule_id)] = name
    return [
        {"id": rule_id, "name": name}
        for rule_id, name in sorted(names.items(), key=lambda pair: (pair[1].casefold(), pair[0]))
    ]
