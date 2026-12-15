"""What troubleshooting access may read, and how (SPEC TEN-8; issue #369 part B).

Every read here runs in an agency database through use_agency(read_only=True): a new connection
whose MariaDB session is read-only, so any write fails. Before that, the same TEN-11 checks as the
agency middleware: the agency must be active, the request holds the shared lease on its routing
row, and the agency must be neither fenced nor behind on migrations.

Each function returns fixed field lists through .values(...), so no other column is ever read:
in particular MailRelay.password_ciphertext, and free text such as deficiency summaries and
descriptions, check explanations, status explanations and restrictions, and odometer
confirmation notes (owner decision, 2026-12-04: free text stays out of every scope). History
lists hold the most recent HISTORY_LIMIT rows each; configuration lists at most CONFIG_LIMIT.
"""

from contextlib import contextmanager

from cya.routing import names, troubleshoot
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import Agency
from cya.routing.schema import SchemaBehind, request_lease, require_current_schema

HISTORY_LIMIT = 50
CONFIG_LIMIT = 200
SIGN_IN_ACTIONS = ("SIGN_IN", "SIGN_IN_FAILED", "SIGN_IN_REFUSED", "SIGN_OUT", "USER_PROVISIONED")


class NotInScope(Exception):
    """No open access of this administrator covers the request; answered as 404."""


class AgencyUnavailable(Exception):
    """The agency is not active, is fenced or is behind; answered as 503."""


def usable_access(access_id, administrator_id, *, kind=None, object_id=None):
    """The administrator's open access with this id, covering kind and object_id; else NotInScope.

    current_access records the end of an access it finds expired, so an expired access is never
    usable and its end is recorded by the first request that finds it.
    """
    access = troubleshoot.current_access(str(administrator_id))
    if access is None or str(access.pk) != str(access_id):
        raise NotInScope
    if kind is not None and access.scope_kind != kind:
        raise NotInScope
    if object_id is not None and str(object_id) not in access.scope_ids:
        raise NotInScope
    return access


def _still_active(agency_id):
    """Whether the agency is ACTIVE, read under the caller's request lease (issue #509).

    Every change of routing_agency.state (offboarding started, cancelled or ended, a suspension)
    waits for the lease, so the state read here holds until the block ends, as
    cya.routing.middleware._selection_current relies on for ordinary requests.
    """
    from django.db import connections

    with connections[ROUTING_ALIAS].cursor() as cursor:
        cursor.execute(
            "SELECT state FROM routing_agency WHERE id = %s LOCK IN SHARE MODE", [agency_id]
        )
        row = cursor.fetchone()
    return row is not None and row[0] == Agency.ACTIVE


@contextmanager
def agency_reader(agency_id):
    """Run the block against the agency's database, read-only, under the TEN-11 lease.

    The agency must be ACTIVE both when it is looked up and again under the lease: a state change
    committed between the two (an offboarding started, a suspension) refuses the read before any
    agency data is read (TEN-14: troubleshooting stays limited to active agencies; issue #509).
    """
    agency = (
        Agency.objects.using(ROUTING_ALIAS)
        .filter(pk=agency_id, state=Agency.ACTIVE)
        .only("id", "database_name")
        .first()
    )
    if agency is None:
        raise AgencyUnavailable("agency_not_active")
    try:
        names.matching(str(agency.pk), agency.database_name)
    except (names.InvalidDatabaseName, ValueError):
        raise AgencyUnavailable("agency_misconfigured") from None
    with request_lease(str(agency.pk)) as live:
        if live is None or live[0]:
            raise AgencyUnavailable("agency_upgrading")
        if not _still_active(str(agency.pk)):
            raise AgencyUnavailable("agency_not_active")
        maintenance, generation = live
        with use_agency(str(agency.pk), agency.database_name, read_only=True):
            try:
                require_current_schema(str(agency.pk), maintenance, generation)
            except SchemaBehind:
                raise AgencyUnavailable("agency_upgrading") from None
            yield


def _rows(queryset, *fields, limit):
    return list(queryset.values(*fields)[:limit])


def configuration(organization_id):
    from cya.accounts.models import Organization
    from cya.checklists.models import ChecklistPublication, ChecklistTemplate, ChecklistVersion
    from cya.deficiencies.models import (
        DeficiencyAcknowledgementRule,
        DeficiencyAgeRule,
        DeficiencyCategory,
        DeficiencySeverity,
    )
    from cya.inspections.models import SessionResumeLimit
    from cya.notifications.models import MailRelay, NotificationPolicy, NotificationRecipientRule
    from cya.operations.models import VehicleAssignmentLimit
    from cya.schedules.models import ScheduleRule

    org = {"organization_id": organization_id}
    relay = MailRelay.objects.filter(**org)
    relay_row = relay.values(
        "host",
        "port",
        "tls_mode",
        "auth_mode",
        "username",
        "sender",
        "revision",
    ).first()
    if relay_row is not None:
        # Compared in the database; the ciphertext itself is never selected.
        relay_row["password_set"] = relay.exclude(password_ciphertext="").exists()
    versions = _rows(
        ChecklistVersion.objects.filter(**org).order_by("-created_at", "-id"),
        "id",
        "template_id",
        "revision",
        "created_at",
        limit=CONFIG_LIMIT,
    )
    published = dict(
        ChecklistPublication.objects.filter(
            **org, checklist_version_id__in=[row["id"] for row in versions]
        ).values_list("checklist_version_id", "effective_at")
    )
    for row in versions:
        row["published_effective_at"] = published.get(row["id"])
    return {
        "organization": Organization.objects.filter(pk=organization_id)
        .values("name", "station_zone", "active")
        .first(),
        "mail_relay": relay_row,
        "notification_policy": _rows(
            NotificationPolicy.objects.filter(**org).order_by("event_type", "channel"),
            "event_type",
            "channel",
            "mandatory",
            limit=CONFIG_LIMIT,
        ),
        "recipient_rules": _rows(
            NotificationRecipientRule.objects.filter(**org).order_by("event_type", "recipient"),
            "event_type",
            "recipient",
            "enabled",
            limit=CONFIG_LIMIT,
        ),
        "categories": _rows(
            DeficiencyCategory.objects.filter(**org).order_by("label", "-revision"),
            "stable_category_id",
            "revision",
            "label",
            "supply_related",
            "vehicle_related",
            "effective_at",
            limit=CONFIG_LIMIT,
        ),
        "severities": _rows(
            DeficiencySeverity.objects.filter(**org).order_by("rank", "-revision"),
            "code",
            "revision",
            "label",
            "rank",
            "active",
            "effective_at",
            limit=CONFIG_LIMIT,
        ),
        "age_rule": DeficiencyAgeRule.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "age_thresholds_days", "long_running_age_days", "recorded_at")
        .first(),
        "acknowledgement_rule": DeficiencyAcknowledgementRule.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "maximum_days", "recorded_at")
        .first(),
        "schedule_rules": _rows(
            ScheduleRule.objects.filter(**org).order_by("slot", "-revision"),
            "slot",
            "revision",
            "zone",
            "wall_time",
            "recurrence",
            "interval_days",
            "anchor_date",
            "early_seconds",
            "grace_seconds",
            "effective_at",
            limit=CONFIG_LIMIT,
        ),
        "templates": _rows(
            ChecklistTemplate.objects.filter(**org).order_by("label", "id"),
            "id",
            "label",
            "key",
            "active",
            "vehicle_id",
            "precedence",
            limit=CONFIG_LIMIT,
        ),
        "versions": versions,
        "resume_limit": SessionResumeLimit.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "hours")
        .first(),
        "assignment_limit": VehicleAssignmentLimit.objects.filter(**org)
        .order_by("-revision")
        .values("revision", "max_hours")
        .first(),
    }


def vehicle(organization_id, vehicle_id):
    """One vehicle and its recent history; None if the agency has no such vehicle."""
    from cya.checklists.models import Vehicle
    from cya.checks.models import CheckRecord
    from cya.deficiencies.models import Deficiency, DeficiencyProjection
    from cya.inspections.models import SessionProjection
    from cya.odometer.models import OdometerEntry
    from cya.operations.models import VehicleAssignmentEvent, VehicleStatusEvent

    org = {"organization_id": organization_id}
    row = (
        Vehicle.objects.filter(**org, pk=vehicle_id)
        .values("id", "number", "display_name", "active", "key")
        .first()
    )
    if row is None:
        return None
    mine = {**org, "vehicle_id": vehicle_id}
    deficiencies = _rows(
        Deficiency.objects.filter(**mine).order_by("-reported_at", "-id"),
        "id",
        "reported_at",
        "category_version__label",
        "severity_version__code",
        limit=HISTORY_LIMIT,
    )
    states = dict(
        DeficiencyProjection.objects.filter(
            **org, deficiency_id__in=[d["id"] for d in deficiencies]
        ).values_list("deficiency_id", "status")
    )
    for deficiency in deficiencies:
        deficiency["status"] = states.get(deficiency["id"])
    return {
        "vehicle": row,
        "checks": _rows(
            CheckRecord.objects.filter(**mine).order_by("-performed_at", "-id"),
            "id",
            "outcome",
            "purpose",
            "session_id",
            "performed_at",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
        "sessions": _rows(
            SessionProjection.objects.filter(**org, session__vehicle_id=vehicle_id).order_by(
                "-session__opened_at", "-id"
            ),
            "session_id",
            "state",
            "session__opened_at",
            "last_activity_at",
            "ends_at",
            limit=HISTORY_LIMIT,
        ),
        "deficiencies": deficiencies,
        "status_events": _rows(
            VehicleStatusEvent.objects.filter(**mine).order_by("-sequence"),
            "sequence",
            "status",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
        "assignment_events": _rows(
            VehicleAssignmentEvent.objects.filter(**mine).order_by("-sequence"),
            "sequence",
            "action",
            "source",
            "ends_at",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
        "odometer": _rows(
            OdometerEntry.objects.filter(**mine).order_by("-performed_at", "-id"),
            "value",
            "unit",
            "anomaly_confirmed",
            "performed_at",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
    }


def user(organization_id, user_id):
    """One user's account, roles and recent sign-in events; None if not in the agency."""
    from django.db.models import Q

    from cya.accounts.models import User
    from cya.authorization.models import RoleGrant
    from cya.authorization.persistence import current_role_codes
    from cya.core.models import AuditEvent

    account = User.objects.filter(organization_id=organization_id, pk=user_id).first()
    if account is None:
        return None
    subject = account.idp_subject or ""
    return {
        "user": {
            "email": account.email,
            "display_name": account.display_name,
            "active": account.active,
            "idp_issuer": account.idp_issuer,
            "idp_subject": f"{subject[:6]}…" if len(subject) > 6 else subject,
        },
        "roles": sorted(current_role_codes(account)),
        "role_history": _rows(
            RoleGrant.objects.filter(organization_id=organization_id, user_id=user_id).order_by(
                "-recorded_at", "-sequence"
            ),
            "role",
            "action",
            "recorded_at",
            "actor_user__email",
            limit=HISTORY_LIMIT,
        ),
        "sign_in_events": _rows(
            AuditEvent.objects.filter(organization_id=organization_id, action__in=SIGN_IN_ACTIONS)
            .filter(Q(actor_user_id=user_id) | Q(target_type="USER", target_id=user_id))
            .order_by("-recorded_at", "-id"),
            "action",
            "outcome",
            "reason_code",
            "recorded_at",
            limit=HISTORY_LIMIT,
        ),
    }


def vehicle_ids_by_name(organization_id, names):
    """The ids of the vehicles named, each by its number or its VIN, or None unless all match.

    Each name must match exactly one vehicle: its number (case ignored) or its VIN. A name that
    matches no vehicle, or more than one (a number shared by two vehicles), is a refusal. Used only
    inside an audited open: no labels are returned.
    """
    from django.db.models import Q

    from cya.checklists.models import Vehicle

    ids = []
    for name in names:
        rows = list(
            Vehicle.objects.filter(organization_id=organization_id)
            .filter(Q(number__iexact=name) | Q(key=name.upper()))
            .values_list("id", flat=True)[:2]
        )
        if len(rows) != 1:
            return None
        if str(rows[0]) not in ids:
            ids.append(str(rows[0]))
    return ids


def user_id_by_email(organization_id, email):
    """The id of the one user with exactly this email (case ignored), or None."""
    from cya.accounts.models import User

    rows = list(
        User.objects.filter(organization_id=organization_id, email__iexact=email).values_list(
            "id", flat=True
        )[:2]
    )
    return str(rows[0]) if len(rows) == 1 else None


def _current_roles(account):
    from cya.authorization.persistence import current_custom_role_ids, current_role_codes

    roles = set(current_role_codes(account))
    if current_custom_role_ids(account):
        roles.add("CUSTOM_ROLE")
    return sorted(roles)


def view_as_target(organization_id, email):
    """(refusal code or None, user id, roles) for a view-as target named by email (TEN-15).

    The email is matched exactly, ignoring case. Only one active account holding at least one
    role is a target; agency Administrators may be. The refusal codes are fixed, and none carries
    the email: view_as_no_match, view_as_several_matches, view_as_target_inactive and
    view_as_target_has_no_roles. Used only inside an audited open.
    """
    from cya.accounts.models import User

    rows = list(User.objects.filter(organization_id=organization_id, email__iexact=email)[:2])
    if not rows:
        return "view_as_no_match", None, []
    if len(rows) > 1:
        return "view_as_several_matches", None, []
    account = rows[0]
    if not account.active:
        return "view_as_target_inactive", None, []
    roles = _current_roles(account)
    if not roles:
        return "view_as_target_has_no_roles", None, []
    return None, str(account.pk), roles


def view_as_target_qualifies(organization_id, user_id):
    """True while the target user exists in the agency, is active and holds at least one role."""
    from cya.accounts.models import User

    account = User.objects.filter(organization_id=organization_id, pk=user_id).first()
    return account is not None and account.active and bool(_current_roles(account))
