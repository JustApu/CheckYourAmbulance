"""Routing database models (SPEC 9.0.0 TEN-2). They live only in the routing database.

An agency's id equals the id of the one organization row in its own database (TEN-3).
The routing audit log (TEN-9) is RoutingAuditEvent (#368); cya.routing.audit.record_change is the
only way to write it.
"""

from django.db import models

from cya.accounts.fields import UUID_PATTERN, IdentityIDField, new_id, new_ordered_id
from cya.routing.catalog import MODULE_EQUIPMENT_MAINTENANCE as MODULE_EQUIPMENT_MAINTENANCE
from cya.routing.catalog import MODULE_INVENTORY as MODULE_INVENTORY
from cya.routing.catalog import MODULE_KEYS as MODULE_KEYS
from cya.routing.catalog import MODULE_PURCHASING as MODULE_PURCHASING
from cya.routing.catalog import MODULE_VEHICLE_CHECKS as MODULE_VEHICLE_CHECKS
from cya.routing.catalog import MODULE_VEHICLE_MAINTENANCE as MODULE_VEHICLE_MAINTENANCE
from cya.routing.catalog import MODULES as MODULES

# A synthetic agency holds only synthetic data and test accounts (SPEC 10.0.0 TEN-12), and its
# name says so. It does not count as a production agency for the launch gate (#372).
SYNTHETIC_NAME_PREFIX = "Synthetic test agency"

# The optional modules an agency subscribes to (SPEC 16.0.0 TEN-7, issue #541). Everything else is
# the core, which every agency has. cya.routing.modules reads them.
# A provisioning request's modules: one or more keys, sorted, comma-joined, none repeated (the
# service sorts and checks them; the pattern keeps the column to known keys).
MODULES_FIELD_MAX = 128
MODULES_FIELD_PATTERN = (
    r"^(equipment_maintenance|inventory|purchasing|vehicle_checks|vehicle_maintenance)"
    r"(,(equipment_maintenance|inventory|purchasing|vehicle_checks|vehicle_maintenance)){0,4}$"
)
MODULE_REASON_MAX = 500


class Agency(models.Model):
    """One agency in the routing register (TEN-2).

    OFFBOARDING (SPEC 14.0.0 TEN-14; issue #335) is the period between the end of the agency's
    subscription and the drop of its database. Every check that requires ACTIVE refuses it, so an
    offboarding agency fails closed wherever its state is read. Its state changes only together
    with an AgencyOffboarding or AgencyOffboardingEnd row: a trigger on routing_agency (migration
    0014) refuses any other move into or out of OFFBOARDING, and any change to a CLOSED agency.
    """

    ACTIVE, SUSPENDED, OFFBOARDING, CLOSED = "ACTIVE", "SUSPENDED", "OFFBOARDING", "CLOSED"
    STATES = [
        (ACTIVE, "Active"),
        (SUSPENDED, "Suspended"),
        (OFFBOARDING, "Offboarding"),
        (CLOSED, "Closed"),
    ]

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(max_length=200)
    state = models.CharField(max_length=12, choices=STATES, default=ACTIVE)
    database_name = models.CharField(max_length=64, unique=True, db_collation="ascii_bin")
    # TEN-11 fence, seen by every worker: while on, the agency is refused (migration or restore in
    # progress). Every change bumps schema_generation, which keys the per-process "schema current"
    # cache, so no worker keeps serving from a check made before the change.
    maintenance = models.BooleanField(default=False)
    # Who holds the raised fence (cya.routing.schema): MIGRATE (a migration, lowered when it
    # succeeds), MANUAL (an operator; lowered only by agency_maintenance --off), RESTORE (a restore
    # is writing the database; no migration runs) or ZONE (a time-zone change, SPEC 15.1.0 TIME-5,
    # issue #481). Empty while the fence is down (issue #392).
    maintenance_reason = models.CharField(max_length=8, blank=True, default="", editable=False)
    # For a ZONE fence, the operation id of the zone change it is held for (TIME-5: the fence
    # "records who holds it, here the zone change under its operation id"); null otherwise.
    maintenance_operation = IdentityIDField(null=True, blank=True, default=None, editable=False)
    schema_generation = models.PositiveIntegerField(default=0)
    # The migrations applied in the agency's database, [[app_label, name], ...], read there by the
    # schema owner and written when the fence is lowered or the agency is provisioned. The TEN-11
    # check compares the code's migrations with it, so the runtime never reads django_migrations
    # (issue #392). Null (no record yet) counts as behind.
    applied_migrations = models.JSONField(null=True, default=None, editable=False)
    synthetic = models.BooleanField(default=False)
    # The agency's IANA time zone (TIME-5), copied from its organization when the routing entry is
    # written, so the console shows it in every state, closed included (#484). Empty only for an
    # entry made before the copy, until record_agency_zone fills it. Only the operator procedure
    # changes an agency's zone (TIME-5; issue #481, cya.routing.zone_changes), and it changes this
    # copy with it, in the routing transaction that marks the change Applied.
    station_zone = models.CharField(max_length=64, blank=True, default="", editable=False)

    class Meta:
        db_table = "routing_agency"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=["ACTIVE", "SUSPENDED", "OFFBOARDING", "CLOSED"]),
                name="routing_agency_state",
            ),
            models.CheckConstraint(
                condition=models.Q(database_name__regex=r"^cyaa[0-9a-f]{32}$"),
                name="routing_agency_database_name",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    maintenance_reason__in=["", "MIGRATE", "MANUAL", "RESTORE", "ZONE"]
                ),
                name="routing_agency_maintenance_reason",
            ),
            # A ZONE fence names its zone change's operation; no other holder names one.
            models.CheckConstraint(
                condition=(
                    models.Q(maintenance_reason="ZONE", maintenance_operation__isnull=False)
                    | (
                        ~models.Q(maintenance_reason="ZONE")
                        & models.Q(maintenance_operation__isnull=True)
                    )
                ),
                name="routing_agency_maintenance_operation",
            ),
            # The name marks a synthetic agency, and only a synthetic one.
            models.CheckConstraint(
                condition=(
                    models.Q(synthetic=True, name__startswith=SYNTHETIC_NAME_PREFIX)
                    | (
                        models.Q(synthetic=False)
                        & ~models.Q(name__startswith=SYNTHETIC_NAME_PREFIX)
                    )
                ),
                name="routing_agency_synthetic_name",
            ),
        ]

    def __str__(self):
        return self.name


class AgencyDomain(models.Model):
    """A globally unique agency sign-in domain, usable only after TXT verification (TEN-2)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="domains")
    domain = models.CharField(max_length=253, unique=True, db_collation="ascii_bin")
    verification_token = models.CharField(max_length=64)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "routing_agency_domain"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    domain__regex=(
                        r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
                    )
                ),
                name="routing_agency_domain_name",
            ),
            models.CheckConstraint(
                condition=models.Q(verification_token__regex=r"^[A-Za-z0-9_-]{32,64}$"),
                name="routing_agency_domain_token",
            ),
        ]

    def __str__(self):
        return self.domain


SERVER_RELAY_TLS_MODES = ("STARTTLS", "TLS")  # a plaintext relay is refused (SPEC DEP-13)
SERVER_RELAY_AUTH_MODES = ("PASSWORD", "IP")


class ServerRelay(models.Model):
    """The server relay and operations-alert recipients (SPEC 13.0.0 DEP-13, TEN-2; issue #445).

    One row, set by an active system administrator in the system-administration console through
    an audited routing command (cya.routing.server_relay), never during troubleshooting access.
    Host alerts read it only through the root-run host copy (export_mail_relay). The password,
    when the relay uses one, is stored only as Fernet ciphertext under the app host's mail relay
    key (DEP-10 exception) and is never shown back; with IP authentication nothing is stored for
    it. Recipient addresses are configuration, never repository content (DEP-3).
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    host = models.CharField(max_length=253)
    port = models.PositiveIntegerField()
    tls_mode = models.CharField(max_length=8)
    auth_mode = models.CharField(max_length=8)
    username = models.CharField(max_length=254, blank=True, default="")
    password_ciphertext = models.TextField(blank=True, default="")
    sender = models.CharField(max_length=254)
    operator_addresses = models.JSONField(default=list)
    deputy_addresses = models.JSONField(default=list)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "routing_server_relay"
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="routing_server_relay_singleton"),
            models.CheckConstraint(
                condition=models.Q(tls_mode__in=SERVER_RELAY_TLS_MODES),
                name="routing_server_relay_tls",
            ),
            models.CheckConstraint(
                condition=models.Q(auth_mode__in=SERVER_RELAY_AUTH_MODES),
                name="routing_server_relay_auth",
            ),
            models.CheckConstraint(
                condition=models.Q(port__gte=1, port__lte=65535), name="routing_server_relay_port"
            ),
            # IP authentication stores no credential at all.
            models.CheckConstraint(
                condition=~models.Q(auth_mode="IP") | models.Q(username="", password_ciphertext=""),
                name="routing_server_relay_ip_no_secret",
            ),
        ]

    def __str__(self):
        return f"ServerRelay revision {self.revision}"


class AppendOnly(RuntimeError):
    """An append-only routing row cannot be changed or deleted (the triggers refuse it too)."""


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnly("append-only table")

    def delete(self):
        raise AppendOnly("append-only table")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AppendOnly("append-only table")

    def update_or_create(self, defaults=None, create_defaults=None, **kwargs):
        raise AppendOnly("append-only table")


class RoutingAuditEvent(models.Model):
    """One change, or refused attempt, recorded in the routing audit log (SPEC 9.0.0 TEN-9).

    Append-only: BEFORE UPDATE and BEFORE DELETE triggers refuse any change (migration 0005), and
    the model refuses one before it reaches the database. operation_id is the idempotency key: a
    repeated operation is answered from its first event (cya.routing.audit.record_change), and
    request_digest tells an identical retry from a different request reusing the id.
    """

    SYSTEM_ADMIN, OPERATOR, ANONYMOUS = "SYSTEM_ADMIN", "OPERATOR", "ANONYMOUS"
    # An agency user, named by their id in the agency's database: an offboarding agency's
    # Administrator whose read-only request was refused (TEN-14, issue #335 part B).
    AGENCY_USER = "AGENCY_USER"
    ACTOR_KINDS = [
        (SYSTEM_ADMIN, "System administrator"),
        (OPERATOR, "Operator command"),
        (ANONYMOUS, "Anonymous"),
        (AGENCY_USER, "Agency user"),
    ]
    NAMED_ACTOR_KINDS = (SYSTEM_ADMIN, AGENCY_USER)

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    operation_id = IdentityIDField()
    request_digest = models.CharField(max_length=64, db_collation="ascii_bin")
    recorded_at = models.DateTimeField()
    correlation_id = IdentityIDField()
    actor_kind = models.CharField(max_length=12, choices=ACTOR_KINDS)
    # The system administrator's or agency user's id; null for an operator command or an
    # anonymous attempt.
    actor_id = IdentityIDField(null=True, blank=True)
    # Sanitized: for an operator command, who ran it and why (TEN-8's recovery command). Never a
    # secret, token or raw request.
    actor_label = models.CharField(max_length=200, blank=True, default="")
    action = models.CharField(max_length=100)
    target_type = models.CharField(max_length=100, null=True, blank=True)  # noqa: DJ001
    target_id = IdentityIDField(null=True, blank=True)
    # The agency the change affects, if any. Its events are delivered to that agency's own audit
    # log by the outbox (#368 part B); until then record_change refuses an agency.
    agency = models.ForeignKey(
        Agency, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    outcome = models.CharField(max_length=30)
    reason_code = models.CharField(max_length=100, null=True, blank=True)  # noqa: DJ001
    prior_snapshot = models.JSONField(null=True, blank=True)
    new_snapshot = models.JSONField(null=True, blank=True)

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        db_table = "routing_audit_event"
        constraints = [
            models.UniqueConstraint(fields=["operation_id"], name="routing_audit_operation"),
            models.CheckConstraint(
                condition=models.Q(
                    actor_kind__in=["SYSTEM_ADMIN", "OPERATOR", "ANONYMOUS", "AGENCY_USER"]
                ),
                name="routing_audit_actor_kind",
            ),
            # A system administrator or agency user is named by id; an operator or anonymous
            # actor has none.
            models.CheckConstraint(
                condition=(
                    models.Q(actor_kind__in=["SYSTEM_ADMIN", "AGENCY_USER"], actor_id__isnull=False)
                    | (
                        ~models.Q(actor_kind__in=["SYSTEM_ADMIN", "AGENCY_USER"])
                        & models.Q(actor_id__isnull=True)
                    )
                ),
                name="routing_audit_actor_id",
            ),
            models.CheckConstraint(
                condition=models.Q(request_digest__regex=r"^[0-9a-f]{64}$"),
                name="routing_audit_request_digest",
            ),
            # A target is named by both its type and its id, or not at all.
            models.CheckConstraint(
                condition=(
                    models.Q(target_type__isnull=True, target_id__isnull=True)
                    | models.Q(target_type__isnull=False, target_id__isnull=False)
                ),
                name="routing_audit_target",
            ),
        ]

    def __str__(self):
        return f"RoutingAuditEvent {self.pk}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnly("append-only table")
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnly("append-only table")


class AppendOnlyRow(models.Model):
    """A row that is only ever inserted: saving an existing row or deleting one raises."""

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnly("append-only table")
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnly("append-only table")


class RoutingAuditOutbox(AppendOnlyRow):
    """A routing audit event that affects an agency, to be copied into that agency's own audit log
    (SPEC 9.0.0 TEN-9; issue #368).

    record_change writes it in the same routing transaction as the event and the change, so the
    three commit together. The agency copy is built from the event (cya.routing.audit_delivery), so
    the outbox holds no second copy of the payload. Append-only: a row is delivered by adding its
    RoutingAuditDelivery, never by changing it.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    event = models.OneToOneField(RoutingAuditEvent, on_delete=models.PROTECT, related_name="outbox")
    # Always the event's agency (a BEFORE INSERT trigger refuses any other, migration 0006); kept
    # here so that the delivery job finds an agency's pending rows without reading the events.
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()

    class Meta:
        db_table = "routing_audit_outbox"
        indexes = [
            models.Index(fields=["agency", "created_at", "id"], name="routing_outbox_agency_time")
        ]

    def __str__(self):
        return f"RoutingAuditOutbox {self.pk}"


class RoutingAuditDelivery(AppendOnlyRow):
    """The outbox row has been copied into the agency's audit log. Written only after the agency
    commit, at most once per outbox row (unique). The agency row's id is the routing event's id
    (issue #368, plan revision 2), so it is not stored again here."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    outbox = models.OneToOneField(
        RoutingAuditOutbox, on_delete=models.PROTECT, related_name="delivery"
    )
    delivered_at = models.DateTimeField()

    class Meta:
        db_table = "routing_audit_delivery"

    def __str__(self):
        return f"RoutingAuditDelivery {self.pk}"


class SystemAdministrator(models.Model):
    """A deployer-approved identity allowed to administer the system (TEN-8)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    email = models.EmailField(max_length=254, unique=True, db_collation="utf8mb4_bin")
    issuer = models.CharField(  # noqa: DJ001 - NULL represents an unbound invitation.
        max_length=255, null=True, blank=True, db_collation="utf8mb4_bin"
    )
    subject = models.CharField(  # noqa: DJ001 - NULL represents an unbound invitation.
        max_length=255, null=True, blank=True, db_collation="utf8mb4_bin"
    )
    active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "routing_system_administrator"
        constraints = [
            models.UniqueConstraint(fields=["issuer", "subject"], name="routing_admin_identity"),
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN), name="routing_admin_id_uuid"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(issuer__isnull=True, subject__isnull=True)
                    | models.Q(issuer__isnull=False, subject__isnull=False)
                ),
                name="routing_admin_binding_pair",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(active=True, deactivated_at__isnull=True)
                    | models.Q(active=False, deactivated_at__isnull=False)
                ),
                name="routing_admin_active_timestamp",
            ),
        ]

    def __str__(self):
        return self.email


# Troubleshooting access (SPEC 11.1.0 TEN-8; issue #369). A system administrator opens read-only
# access to one agency, with a stated reason and a chosen scope, for at most four hours.
TROUBLESHOOT_MAX_HOURS = 4
TROUBLESHOOT_MAX_VEHICLES = 10
TROUBLESHOOT_REASON_MIN, TROUBLESHOOT_REASON_MAX = 10, 500


class TroubleshootAccess(AppendOnlyRow):
    """One opening of troubleshooting access. Append-only: it ends by adding a TroubleshootEnd row.

    scope_ids names what the scope covers: 1 to TROUBLESHOOT_MAX_VEHICLES vehicle ids for
    VEHICLES, one user id for USER, nothing for CONFIGURATION (CHECKs in migration 0008). Every
    troubleshooting request reads only within it (cya.routing.troubleshoot).

    VIEW_AS is the view-as form (SPEC 12.0.0 TEN-15; issue #415): scope_ids holds the target
    user's stable id and target_roles the roles that user held at opening. The email used to open
    it is never stored, in any form (CHECKs in migration 0010).
    """

    CONFIGURATION, VEHICLES, USER, VIEW_AS = "CONFIGURATION", "VEHICLES", "USER", "VIEW_AS"
    SCOPES = [
        (CONFIGURATION, "The agency's configuration"),
        (VEHICLES, "Named vehicles"),
        (USER, "One user's account"),
        (VIEW_AS, "View as a user"),
    ]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    administrator = models.ForeignKey(
        SystemAdministrator, on_delete=models.PROTECT, related_name="+"
    )
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="+")
    scope_kind = models.CharField(max_length=13, choices=SCOPES)
    scope_ids = models.JSONField(default=list)
    # VIEW_AS only: the target's role codes at opening, sorted; empty for every other form.
    target_roles = models.JSONField(default=list)
    reason = models.CharField(max_length=TROUBLESHOOT_REASON_MAX)
    opened_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    # The operation id of the TROUBLESHOOT_ACCESS_OPENED routing audit event; a retried form post
    # with the same id finds this row instead of opening a second access.
    operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_troubleshoot_access"
        indexes = [
            models.Index(fields=["administrator", "opened_at"], name="routing_troubleshoot_admin"),
            models.Index(fields=["expires_at"], name="routing_troubleshoot_expiry"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(scope_kind__in=["CONFIGURATION", "VEHICLES", "USER", "VIEW_AS"]),
                name="routing_troubleshoot_scope_kind",
            ),
        ]

    def __str__(self):
        return f"TroubleshootAccess {self.pk}"


class TroubleshootEnd(AppendOnlyRow):
    """The access has ended, and how. At most one per access.

    Every form ends when the administrator ends it, signs out or is deactivated, or when it
    expires (TEN-8). A view-as access (TEN-15) also ends at the next request after the target
    user or the agency stops qualifying.
    """

    ENDED_BY_ADMINISTRATOR, EXPIRED = "ENDED_BY_ADMINISTRATOR", "EXPIRED"
    SIGNED_OUT, ADMIN_DEACTIVATED = "SIGNED_OUT", "ADMIN_DEACTIVATED"
    TARGET_INELIGIBLE, AGENCY_INELIGIBLE = "TARGET_INELIGIBLE", "AGENCY_INELIGIBLE"
    HOWS = [
        (ENDED_BY_ADMINISTRATOR, "Ended by the administrator"),
        (EXPIRED, "Expired"),
        (SIGNED_OUT, "The administrator signed out"),
        (ADMIN_DEACTIVATED, "The administrator was deactivated"),
        (TARGET_INELIGIBLE, "The user no longer qualified"),
        (AGENCY_INELIGIBLE, "The agency no longer qualified"),
    ]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    access = models.OneToOneField(TroubleshootAccess, on_delete=models.PROTECT, related_name="end")
    ended_at = models.DateTimeField()
    how = models.CharField(max_length=22, choices=HOWS)

    class Meta:
        db_table = "routing_troubleshoot_end"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    how__in=[
                        "ENDED_BY_ADMINISTRATOR",
                        "EXPIRED",
                        "SIGNED_OUT",
                        "ADMIN_DEACTIVATED",
                        "TARGET_INELIGIBLE",
                        "AGENCY_INELIGIBLE",
                    ]
                ),
                name="routing_troubleshoot_end_how",
            ),
        ]

    def __str__(self):
        return f"TroubleshootEnd {self.pk}"


# One request made during a view-as access (TEN-15): never query strings, content or form values.
TROUBLESHOOT_ROUTE_MAX = 200
TROUBLESHOOT_PATH_IDS_MAX = 10


class TroubleshootRequest(AppendOnlyRow):
    """One request made during a view-as access (SPEC 12.0.0 TEN-15; issue #415). Append-only.

    It records the route's name, the record ids in its path, the method, the outcome and the
    instant, and nothing else: no query string, form value or response content. The ending
    copied to the agency's audit log carries the number of these rows; they are not copied.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    access = models.ForeignKey(TroubleshootAccess, on_delete=models.PROTECT, related_name="+")
    route_name = models.CharField(max_length=TROUBLESHOOT_ROUTE_MAX)
    path_ids = models.JSONField(default=list)
    method = models.CharField(max_length=10)
    outcome = models.CharField(max_length=40)
    requested_at = models.DateTimeField()

    class Meta:
        db_table = "routing_troubleshoot_request"
        indexes = [
            models.Index(fields=["access", "requested_at"], name="routing_troubleshoot_req"),
        ]

    def __str__(self):
        return f"TroubleshootRequest {self.pk}"


# Contact messages and their tickets (SPEC 12.1.0 TEN-16; issue #425). CheckYour's own
# correspondence, kept only in the routing database. The intake's size limits are the columns'.
CONTACT_NAME_MAX = 200
CONTACT_EMAIL_MAX = 254
CONTACT_TEXT_MAX = 10000
CONTACT_SUBJECT_MAX = 200
# Every classification's retention period starts at three years (owner, 2026-12-05).
CONTACT_RETENTION_DEFAULT_MONTHS = 36
CONTACT_RETENTION_MAX_MONTHS = 1200


class ContactTicket(models.Model):
    """One message sent through the CheckYour website's contact form (TEN-16).

    The id is opaque (random). message_id is the id the website's contact handler made, unique so
    that a repeated delivery stores nothing new. Deleting (spam only, no reply sent) or the end of
    the retention period empties the message and the sender's details and removes every entry; the id, the received instant and the routing audit events remain, and
    content_removed_at/content_removed_by say when and how. last_event_at is when the ticket was
    received or last acted on; its retention period runs from it.
    """

    NEW, OPEN, ANSWERED, CLOSED = "NEW", "OPEN", "ANSWERED", "CLOSED"
    STATES = [(NEW, "New"), (OPEN, "Open"), (ANSWERED, "Answered"), (CLOSED, "Closed")]
    SPAM, PRIVACY, SALES, SUPPORT, OTHER = "SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER"
    CLASSIFICATIONS = [
        (SPAM, "Spam"),
        (PRIVACY, "Privacy"),
        (SALES, "Sales"),
        (SUPPORT, "Support"),
        (OTHER, "Other"),
    ]
    DELETED, RETENTION = "DELETED", "RETENTION"
    REMOVALS = [(DELETED, "Deleted"), (RETENTION, "Retention period ended")]
    WEBSITE, APP = "WEBSITE", "APP"
    SOURCES = [(WEBSITE, "Website"), (APP, "App")]
    # The in-app form's suggested categories (SPEC 15.7.0); a hint, never the classification.
    # The same keys as cya.contact.categories.SUGGESTED_CATEGORIES (a test keeps them equal).
    SUGGESTIONS = [
        ("HELP", "Help using the app"),
        ("BROKEN", "Something is not working"),
        ("QUESTION", "Question"),
        ("FEATURE", "Feature request"),
        ("ACCESS", "Account or sign-in access"),
        ("PRIVACY", "Privacy or data request"),
        ("BILLING", "Billing or subscription"),
        ("OTHER", "Other"),
    ]

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    message_id = IdentityIDField(unique=True)
    received_at = models.DateTimeField()
    sender_name = models.CharField(max_length=CONTACT_NAME_MAX, blank=True, default="")
    sender_email = models.CharField(max_length=CONTACT_EMAIL_MAX, blank=True, default="")
    message = models.TextField(blank=True, default="")
    state = models.CharField(max_length=8, choices=STATES, default=NEW)
    classification = models.CharField(  # noqa: DJ001 - NULL is "unclassified".
        max_length=8, choices=CLASSIFICATIONS, null=True, blank=True
    )
    last_event_at = models.DateTimeField()
    content_removed_at = models.DateTimeField(null=True, blank=True)
    content_removed_by = models.CharField(max_length=9, choices=REMOVALS, blank=True, default="")
    # The in-app contact form (SPEC 15.7.0 TEN-16, issue #539). A website message has source
    # WEBSITE and none of the rest. For an APP message the agency, the sender's user id and roles
    # and the subject are sender details: removing content empties them (routing_contact_removed).
    # Emptied with the content: what remains after removal is only the record-keeping that
    # TEN-16 lists, so neither the source nor the sender's suggestion survives it.
    source = models.CharField(max_length=7, choices=SOURCES, blank=True, default=WEBSITE)
    agency_id = models.CharField(max_length=36, blank=True, default="")
    agency_name = models.CharField(max_length=200, blank=True, default="")
    sender_user_id = models.CharField(max_length=36, blank=True, default="")
    sender_roles = models.CharField(max_length=200, blank=True, default="")
    subject = models.CharField(max_length=CONTACT_SUBJECT_MAX, blank=True, default="")
    suggested_category = models.CharField(max_length=8, choices=SUGGESTIONS, blank=True, default="")

    class Meta:
        db_table = "routing_contact_ticket"
        indexes = [
            models.Index(fields=["received_at"], name="routing_contact_received"),
            models.Index(
                fields=["content_removed_at", "last_event_at"], name="routing_contact_retention"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN), name="routing_contact_id_uuid"
            ),
            models.CheckConstraint(
                condition=models.Q(message_id__regex=UUID_PATTERN),
                name="routing_contact_message_id_uuid",
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=["NEW", "OPEN", "ANSWERED", "CLOSED"]),
                name="routing_contact_state",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(classification__isnull=True)
                    | models.Q(classification__in=["SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER"])
                ),
                name="routing_contact_classification",
            ),
            # Removed content is gone: the marker and the instant go together, and nothing of
            # the message or the sender remains beside them.
            models.CheckConstraint(
                condition=(
                    models.Q(content_removed_at__isnull=True, content_removed_by="")
                    | models.Q(
                        content_removed_at__isnull=False,
                        content_removed_by__in=["DELETED", "RETENTION"],
                        sender_name="",
                        sender_email="",
                        message="",
                        agency_id="",
                        agency_name="",
                        sender_user_id="",
                        sender_roles="",
                        subject="",
                        source="",
                        suggested_category="",
                    )
                ),
                name="routing_contact_removed",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["WEBSITE", "APP", ""]), name="routing_contact_source"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    suggested_category__in=[
                        "",
                        "HELP",
                        "BROKEN",
                        "QUESTION",
                        "FEATURE",
                        "ACCESS",
                        "PRIVACY",
                        "BILLING",
                        "OTHER",
                    ]
                ),
                name="routing_contact_suggestion",
            ),
            # A website message carries none of the in-app fields; an in-app one names a
            # suggestion; a removed ticket has no source left (routing_contact_removed).
            models.CheckConstraint(
                condition=(
                    models.Q(
                        source="WEBSITE",
                        agency_id="",
                        agency_name="",
                        sender_user_id="",
                        sender_roles="",
                        subject="",
                        suggested_category="",
                    )
                    | (models.Q(source="APP") & ~models.Q(suggested_category=""))
                    | models.Q(source="", content_removed_at__isnull=False)
                ),
                name="routing_contact_app_fields",
            ),
        ]

    def __str__(self):
        return f"ContactTicket {self.pk}"


class ContactTicketEntry(models.Model):
    """A reply sent, a reply received (pasted by an administrator) or an internal note (TEN-16).

    created_at is when it was sent (REPLY_SENT) or entered. Deleting a ticket or the end of its
    retention period deletes every entry of the ticket.

    REPLY_PENDING marks a reply being sent: it is committed, with the reply's text, before the mail is
    handed to the server, and replaced by the REPLY_SENT entry when the send is recorded. One left
    behind means the send's outcome is unknown, so a retried form never sends a second copy.
    """

    REPLY_SENT, REPLY_RECEIVED, NOTE = "REPLY_SENT", "REPLY_RECEIVED", "NOTE"
    REPLY_PENDING = "REPLY_PENDING"
    KINDS = [
        (REPLY_SENT, "Reply sent"),
        (REPLY_RECEIVED, "Reply received by email"),
        (NOTE, "Note"),
        (REPLY_PENDING, "Reply being sent"),
    ]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    ticket = models.ForeignKey(ContactTicket, on_delete=models.PROTECT, related_name="entries")
    kind = models.CharField(max_length=14, choices=KINDS)
    body = models.TextField()
    administrator = models.ForeignKey(
        SystemAdministrator, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField()

    class Meta:
        db_table = "routing_contact_ticket_entry"
        indexes = [models.Index(fields=["ticket", "created_at"], name="routing_contact_entry")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=["REPLY_SENT", "REPLY_RECEIVED", "NOTE", "REPLY_PENDING"]
                ),
                name="routing_contact_entry_kind",
            ),
        ]

    def __str__(self):
        return f"ContactTicketEntry {self.pk}"


class ContactRetention(models.Model):
    """The retention period, in months, of one classification, or DEFAULT for an unclassified
    ticket (TEN-16). Seeded by migration 0011 at three years each; changed only in the console."""

    DEFAULT = "DEFAULT"
    KEYS = [(DEFAULT, "Unclassified (default)"), *ContactTicket.CLASSIFICATIONS]

    classification = models.CharField(primary_key=True, max_length=8, choices=KEYS)
    months = models.PositiveSmallIntegerField(default=CONTACT_RETENTION_DEFAULT_MONTHS)

    class Meta:
        db_table = "routing_contact_retention"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    classification__in=["DEFAULT", "SPAM", "PRIVACY", "SALES", "SUPPORT", "OTHER"]
                ),
                name="routing_contact_retention_key",
            ),
            models.CheckConstraint(
                condition=models.Q(months__gte=1, months__lte=CONTACT_RETENTION_MAX_MONTHS),
                name="routing_contact_retention_months",
            ),
        ]

    def __str__(self):
        return f"ContactRetention {self.pk}"


# Offboarding (SPEC 14.0.0 TEN-14; issue #335): the read-only period between the end of an
# agency's subscription and the drop of its database.
OFFBOARDING_DAYS = 90
OFFBOARDING_REASON_MIN, OFFBOARDING_REASON_MAX = 10, 500


class AgencyOffboarding(AppendOnlyRow):
    """One start of an agency's offboarding period. Append-only: it ends with an AgencyOffboardingEnd.

    prior_state is the state the agency had when offboarding started, which cancelling restores.
    drop_due_at is OFFBOARDING_DAYS after started_at. At most one offboarding of an agency is open
    (has no end) at a time: the service holds the agency row's lock while it checks.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="+")
    administrator = models.ForeignKey(
        SystemAdministrator, on_delete=models.PROTECT, related_name="+"
    )
    prior_state = models.CharField(max_length=12)
    reason = models.CharField(max_length=OFFBOARDING_REASON_MAX)
    started_at = models.DateTimeField()
    drop_due_at = models.DateTimeField()
    # The operation id of the AGENCY_OFFBOARDING_START routing audit event.
    operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_agency_offboarding"
        indexes = [
            models.Index(fields=["agency", "started_at"], name="routing_offboarding_agency"),
            models.Index(fields=["drop_due_at"], name="routing_offboarding_due"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(prior_state__in=["ACTIVE", "SUSPENDED"]),
                name="routing_offboarding_prior_state",
            ),
            models.CheckConstraint(
                condition=models.Q(drop_due_at__gt=models.F("started_at")),
                name="routing_offboarding_due_after_start",
            ),
        ]

    def __str__(self):
        return f"AgencyOffboarding {self.pk}"


class AgencyOffboardingEnd(AppendOnlyRow):
    """The offboarding has ended, and how. At most one per offboarding.

    CANCELLED: a system administrator returned the agency to its prior state. DROPPED: the drop
    job dropped the agency's database (part C of issue #335); it names no administrator.
    """

    CANCELLED, DROPPED = "CANCELLED", "DROPPED"
    OUTCOMES = [(CANCELLED, "Cancelled"), (DROPPED, "Database dropped")]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    offboarding = models.OneToOneField(
        AgencyOffboarding, on_delete=models.PROTECT, related_name="end"
    )
    outcome = models.CharField(max_length=9, choices=OUTCOMES)
    administrator = models.ForeignKey(
        SystemAdministrator, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    reason = models.CharField(max_length=OFFBOARDING_REASON_MAX, blank=True, default="")
    ended_at = models.DateTimeField()
    operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_agency_offboarding_end"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(outcome__in=["CANCELLED", "DROPPED"]),
                name="routing_offboarding_end_outcome",
            ),
            # A cancellation names the system administrator who made it; a drop names none.
            models.CheckConstraint(
                condition=(
                    models.Q(outcome="CANCELLED", administrator__isnull=False)
                    | models.Q(outcome="DROPPED", administrator__isnull=True)
                ),
                name="routing_offboarding_end_actor",
            ),
        ]

    def __str__(self):
        return f"AgencyOffboardingEnd {self.pk}"


# Part C of issue #335 (SPEC 14.0.0 TEN-14): the warnings, the drop and the backup deletion.
OFFBOARDING_WARNING_DAYS = (30, 14, 7, 1)
# The drop waits this long after the 1-day warning was recorded as sent.
DROP_WARNING_WAIT_HOURS = 24
# An operations alert is raised every day once the drop is this late.
DROP_LATE_DAYS = 30
# The check that no full backup from before the drop remains runs this long after the drop instant.
BACKUP_CHECK_DAYS = 31
# TEN-14: backup deletion must be complete within this many days of the drop instant.
BACKUP_DELETION_DAYS = 30
BACKUP_RECEIPT_SCHEMA = "cya.backup-deletion-receipt/2"


class AgencyOffboardingNotice(AppendOnlyRow):
    """One attempt to send one warning to one recipient (SPEC 14.0.0 TEN-14; issue #335 part C).

    The recipient is named only by a keyed digest of the address: the routing database outlives
    the agency's database, and the agency's Administrators' addresses are the agency's data, which
    the drop deletes. The digest lets a later run send only to recipients not yet reached.
    """

    AGENCY_ADMINISTRATOR, SYSTEM_ADMINISTRATOR = "AGENCY_ADMIN", "SYSTEM_ADMIN"
    KINDS = [
        (AGENCY_ADMINISTRATOR, "Agency Administrator"),
        (SYSTEM_ADMINISTRATOR, "System administrator"),
    ]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    offboarding = models.ForeignKey(AgencyOffboarding, on_delete=models.PROTECT, related_name="+")
    days = models.PositiveSmallIntegerField()
    recipient_kind = models.CharField(max_length=12, choices=KINDS)
    recipient_digest = models.CharField(max_length=64, db_collation="ascii_bin")
    # A relay SEND_CODES code: SENT, or why it was not.
    outcome = models.CharField(max_length=16)
    attempted_at = models.DateTimeField()

    class Meta:
        db_table = "routing_agency_offboarding_notice"
        indexes = [
            models.Index(fields=["offboarding", "days"], name="routing_offboarding_notice"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(days__in=[30, 14, 7, 1]), name="routing_notice_days"
            ),
            models.CheckConstraint(
                condition=models.Q(recipient_kind__in=["AGENCY_ADMIN", "SYSTEM_ADMIN"]),
                name="routing_notice_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(recipient_digest__regex=r"^[0-9a-f]{64}$"),
                name="routing_notice_digest",
            ),
        ]

    def __str__(self):
        return f"AgencyOffboardingNotice {self.pk}"


class AgencyOffboardingWarning(AppendOnlyRow):
    """A warning has been sent: every recipient of a run was reached or refused it permanently.
    At most one per offboarding and number of days."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    offboarding = models.ForeignKey(AgencyOffboarding, on_delete=models.PROTECT, related_name="+")
    days = models.PositiveSmallIntegerField()
    sent_at = models.DateTimeField()
    recipients = models.PositiveIntegerField()
    refused = models.PositiveIntegerField(default=0)
    operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_agency_offboarding_warning"
        constraints = [
            models.UniqueConstraint(fields=["offboarding", "days"], name="routing_warning_once"),
            models.CheckConstraint(
                condition=models.Q(days__in=[30, 14, 7, 1]), name="routing_warning_days"
            ),
        ]

    def __str__(self):
        return f"AgencyOffboardingWarning {self.pk}"


class AgencyDrop(AppendOnlyRow):
    """The drop of the agency's database has begun. Committed before the database is dropped, it
    makes the offboarding uncancellable; dropped_at is the drop instant, which starts the deletion
    clock and names the removal marker. The drop is done once the offboarding has its DROPPED end.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    offboarding = models.OneToOneField(
        AgencyOffboarding, on_delete=models.PROTECT, related_name="drop"
    )
    database_name = models.CharField(max_length=64, db_collation="ascii_bin")
    dropped_at = models.DateTimeField()
    operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_agency_drop"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(database_name__regex=r"^cyaa[0-9a-f]{32}$"),
                name="routing_drop_database_name",
            ),
        ]

    def __str__(self):
        return f"AgencyDrop {self.pk}"


class AgencyDropConfirmed(AppendOnlyRow):
    """The drop is confirmed: the database is absent and the removal marker was uploaded. Only the
    schema owner's offboarding job writes it (the runtime login has no privilege on the table), and
    the database triggers let an offboarding end as DROPPED, and the agency become CLOSED, only
    once it exists."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    drop = models.OneToOneField(AgencyDrop, on_delete=models.PROTECT, related_name="confirmed")
    confirmed_at = models.DateTimeField()

    class Meta:
        db_table = "routing_agency_drop_confirmed"

    def __str__(self):
        return f"AgencyDropConfirmed {self.pk}"


class BackupDeletionReceipt(AppendOnlyRow):
    """A receipt of the backup-deletion process (issue #336) for one dropped agency, recorded by
    an operator (record_backup_deletion). document is the receipt exactly as checked; complete
    means it lists nothing uncertain, remaining or left out."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    drop = models.ForeignKey(AgencyDrop, on_delete=models.PROTECT, related_name="+")
    receipt_id = IdentityIDField(unique=True)
    complete = models.BooleanField()
    deleted = models.PositiveIntegerField()
    finished_at = models.DateTimeField()
    document = models.JSONField()
    digest = models.CharField(max_length=64, db_collation="ascii_bin")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "routing_backup_deletion_receipt"

    def __str__(self):
        return f"BackupDeletionReceipt {self.pk}"


class BackupDeletionCheck(AppendOnlyRow):
    """The check BACKUP_CHECK_DAYS after the drop instant found a complete receipt: no full
    backup from before the drop remains. At most one per drop. late is set when the receipt
    finished more than BACKUP_DELETION_DAYS after the drop instant, which TEN-14 does not allow;
    the job then alerts."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    drop = models.OneToOneField(AgencyDrop, on_delete=models.PROTECT, related_name="backup_check")
    receipt = models.ForeignKey(BackupDeletionReceipt, on_delete=models.PROTECT, related_name="+")
    checked_at = models.DateTimeField()
    late = models.BooleanField(default=False)

    class Meta:
        db_table = "routing_backup_deletion_check"

    def __str__(self):
        return f"BackupDeletionCheck {self.pk}"


class RoutingAuditUndeliverable(AppendOnlyRow):
    """The outbox row can no longer be copied into the agency's audit log: the agency's database
    was dropped before it was delivered (TEN-14). It is never retried."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    outbox = models.OneToOneField(
        RoutingAuditOutbox, on_delete=models.PROTECT, related_name="undeliverable"
    )
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "routing_audit_undeliverable"

    def __str__(self):
        return f"RoutingAuditUndeliverable {self.pk}"


# Changing an agency's time zone (SPEC 15.1.0 TIME-5 "Changing the zone"; issue #481).
ZONE_REASON_MAX = 500
ZONE_OPERATOR_MAX = 200


class AgencyZoneChange(AppendOnlyRow):
    """An operator's change of an agency's IANA time zone, recorded Pending (TIME-5).

    Append-only: it ends with an AgencyZoneChangeEnd, APPLIED or CANCELLED, so a change with no
    end is Pending. At most one change of an agency is Pending: the service checks it under the
    agency row's lock, and an insert trigger refuses a second (migration 0019). operation_id is
    the routing audit event that recorded it, and the agency transaction's receipt is derived
    from it (cya.routing.zone_changes), so a run that stops is resumed, never repeated.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="+")
    operation_id = IdentityIDField(unique=True)
    old_zone = models.CharField(max_length=64)
    new_zone = models.CharField(max_length=64)
    effective_at = models.DateTimeField()
    reason = models.CharField(max_length=ZONE_REASON_MAX)
    # Who recorded it ($SUDO_USER, else the login), as the routing audit event's actor label.
    operator = models.CharField(max_length=ZONE_OPERATOR_MAX)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "routing_agency_zone_change"
        indexes = [
            models.Index(fields=["agency", "recorded_at"], name="routing_zone_change_agency"),
            models.Index(fields=["effective_at"], name="routing_zone_change_due"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(new_zone=models.F("old_zone")),
                name="routing_zone_change_differs",
            ),
            models.CheckConstraint(
                condition=~models.Q(reason=""), name="routing_zone_change_reason"
            ),
        ]

    def __str__(self):
        return f"AgencyZoneChange {self.pk}"


class AgencyZoneChangeEnd(AppendOnlyRow):
    """How a zone change ended; at most one per change.

    APPLIED: both databases have the new zone, and the fence held for the change was lowered in
    the same routing transaction. CANCELLED: the operator cancelled it before its fence was
    raised. Insert triggers check both (migration 0019).
    """

    APPLIED, CANCELLED = "APPLIED", "CANCELLED"
    OUTCOMES = [(APPLIED, "Applied"), (CANCELLED, "Cancelled")]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    change = models.OneToOneField(AgencyZoneChange, on_delete=models.PROTECT, related_name="end")
    outcome = models.CharField(max_length=9, choices=OUTCOMES)
    ended_at = models.DateTimeField()
    # The operator who cancelled, or the command or job that applied it.
    operator = models.CharField(max_length=ZONE_OPERATOR_MAX)
    operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_agency_zone_change_end"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(outcome__in=["APPLIED", "CANCELLED"]),
                name="routing_zone_change_end_outcome",
            ),
        ]

    def __str__(self):
        return f"AgencyZoneChangeEnd {self.pk}"


class AgencyZoneChangeNotice(AppendOnlyRow):
    """One attempt to email one of the agency's Administrators about a zone change (TIME-5
    "Notice"): that it was recorded, or that it was cancelled.

    As for the offboarding warnings, the recipient is named only by a keyed digest of the address
    (cya.routing.offboarding_jobs.recipient_digest): the addresses are the agency's data. A later
    run sends only to recipients not yet reached (cya.routing.zone_notices).
    """

    RECORDED, CANCELLED = "RECORDED", "CANCELLED"
    EVENTS = [(RECORDED, "Recorded"), (CANCELLED, "Cancelled")]

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    change = models.ForeignKey(AgencyZoneChange, on_delete=models.PROTECT, related_name="+")
    event = models.CharField(max_length=9, choices=EVENTS)
    recipient_digest = models.CharField(max_length=64, db_collation="ascii_bin")
    # A relay SEND_CODES code: SENT, or why it was not.
    outcome = models.CharField(max_length=16)
    attempted_at = models.DateTimeField()

    class Meta:
        db_table = "routing_agency_zone_change_notice"
        indexes = [
            models.Index(fields=["change", "event"], name="routing_zone_notice_change"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(event__in=["RECORDED", "CANCELLED"]),
                name="routing_zone_notice_event",
            ),
            models.CheckConstraint(
                condition=models.Q(recipient_digest__regex=r"^[0-9a-f]{64}$"),
                name="routing_zone_notice_digest",
            ),
        ]

    def __str__(self):
        return f"AgencyZoneChangeNotice {self.pk}"


# Provisioning requests (SPEC 15.0.0 TEN-10; issue #478). A system administrator requests a new
# agency in the console; the provisioning job, a separate service in the schema-owner role, runs it.
PROVISIONING_REASON_MAX = 200


class ProvisioningRequest(models.Model):
    """A request to provision one agency, and where it stands (SPEC 15.0.0 TEN-10; #478).

    The agency id is fixed when the request is accepted and is never reused: every item a run
    creates (database, runtime account, credentials file, routing entry) is named from it, so a
    run, its cleanup and the recovery after a stop all find the same items.

    Only the state, its time, its reason and change_operation_id ever change, and only along
    the transitions the BEFORE UPDATE trigger of migration cya_routing 0020 allows; the trigger
    also keeps every other column fixed, and refuses a delete. Each row and each change is
    written only with its routing audit event (record_change), which the triggers require: a
    request is inserted Queued with its submission's event, and every change carries the
    operation id of its own event. Runtime code changes a request only to cancel or retry it;
    the job runs in the schema-owner role.
    """

    QUEUED, RUNNING, DONE = "QUEUED", "RUNNING", "DONE"
    REFUSED, FAILED, NEEDS_OPERATOR, CANCELLED = "REFUSED", "FAILED", "NEEDS_OPERATOR", "CANCELLED"
    STATES = [
        (QUEUED, "Queued"),
        (RUNNING, "Running"),
        (DONE, "Done"),
        (REFUSED, "Refused"),
        (FAILED, "Failed"),
        (NEEDS_OPERATOR, "Needs operator"),
        (CANCELLED, "Cancelled"),
    ]
    # The trigger's transitions, as (from, to); every other change of state is refused.
    TRANSITIONS = frozenset(
        {
            (QUEUED, RUNNING),
            (QUEUED, CANCELLED),
            (RUNNING, DONE),
            (RUNNING, REFUSED),
            (RUNNING, FAILED),
            (RUNNING, NEEDS_OPERATOR),
            (FAILED, QUEUED),
            (NEEDS_OPERATOR, FAILED),
        }
    )

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    # The submission's one-time operation id; its routing audit event has the same id.
    operation_id = IdentityIDField(unique=True)
    agency_id = IdentityIDField(unique=True)
    name = models.CharField(max_length=200)
    time_zone = models.CharField(max_length=64)
    admin_email = models.EmailField(max_length=254)
    synthetic = models.BooleanField()
    # The agency's modules (SPEC 16.0.0 TEN-7, issue #541): their keys, sorted and comma-joined.
    # The system administrator chooses at least one; there is no default.
    modules = models.CharField(max_length=MODULES_FIELD_MAX)
    requested_by = models.ForeignKey(
        SystemAdministrator, on_delete=models.PROTECT, related_name="+"
    )
    requested_at = models.DateTimeField()
    state = models.CharField(max_length=16, choices=STATES)
    state_changed_at = models.DateTimeField()
    # Why it was refused, failed or needs an operator: a short, fixed text, never an error's
    # own text or a credential.
    reason = models.CharField(max_length=PROVISIONING_REASON_MAX, blank=True, default="")
    # The host part of the runtime account, set by the job when it starts the request, so the
    # recovery and the operator's cleanup remove the account the run created.
    runtime_host = models.CharField(max_length=255, blank=True, default="")
    # The operation id of the audited change that set the current state: the submission's on
    # insert, then a new one with each change (the triggers check its event).
    change_operation_id = IdentityIDField(unique=True)

    class Meta:
        db_table = "routing_provisioning_request"
        indexes = [models.Index(fields=["state", "requested_at"], name="routing_prov_state")]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    state__in=[
                        "QUEUED",
                        "RUNNING",
                        "DONE",
                        "REFUSED",
                        "FAILED",
                        "NEEDS_OPERATOR",
                        "CANCELLED",
                    ]
                ),
                name="routing_prov_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN)
                & models.Q(operation_id__regex=UUID_PATTERN)
                & models.Q(agency_id__regex=UUID_PATTERN)
                & models.Q(change_operation_id__regex=UUID_PATTERN),
                name="routing_prov_ids_uuid",
            ),
            # The job records the host when it starts the request: queued requests have none.
            models.CheckConstraint(
                condition=~models.Q(state="RUNNING") | ~models.Q(runtime_host=""),
                name="routing_prov_running_host",
            ),
            models.CheckConstraint(
                condition=models.Q(modules__regex=MODULES_FIELD_PATTERN),
                name="routing_prov_modules",
            ),
        ]

    def __str__(self):
        return f"ProvisioningRequest {self.pk}"


class ProvisioningApproval(models.Model):
    """An operator's approval of one queued provisioning request (SPEC 15.3.0 TEN-10; #478).

    The job runs a request only once it has one: the BEFORE UPDATE trigger of migration
    cya_routing 0020 refuses Queued to Running without it. An operator records it on the server
    with `manage.py approve_provisioning_request`, in the schema-owner role, with its routing audit
    event. The web application's database login may only read it (SPEC 15.3.0), so a request that
    reached the routing database by any path other than the console still never runs unapproved.
    It is append-only; an approval is for its request only, and a retried request keeps it.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    request = models.OneToOneField(
        ProvisioningRequest, on_delete=models.PROTECT, related_name="approval"
    )
    # The approval's one-time operation id; its routing audit event has the same id.
    operation_id = IdentityIDField(unique=True)
    approved_at = models.DateTimeField()

    class Meta:
        db_table = "routing_provisioning_approval"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN)
                & models.Q(operation_id__regex=UUID_PATTERN),
                name="routing_prov_approval_ids_uuid",
            ),
        ]

    def __str__(self):
        return f"ProvisioningApproval {self.pk}"


class ProvisioningJobChange(models.Model):
    """The job's own record of each change of state it makes (SPEC 15.3.0 TEN-10; #478).

    The provisioning job and the operator's cleanup, in the schema-owner role, write one with
    each Running, Done, Refused, Failed or Needs operator they set, under the change's operation
    id. The request's BEFORE UPDATE trigger (migration cya_routing 0020) accepts a job transition
    only with it. The web application's database login holds no privilege on it, so it cannot
    forge the job's start or outcome even though it can write routing audit events (Codex, PR
    #499 review 6255396771). Append-only.
    """

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    request = models.ForeignKey(ProvisioningRequest, on_delete=models.PROTECT, related_name="+")
    # The change's operation id: the request's change_operation_id, and its audit event's.
    operation_id = IdentityIDField(unique=True)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "routing_provisioning_job_change"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN)
                & models.Q(operation_id__regex=UUID_PATTERN),
                name="routing_prov_job_change_ids_uuid",
            ),
        ]

    def __str__(self):
        return f"ProvisioningJobChange {self.pk}"


class RoutingPhotoPurge(models.Model):
    """Durable routing-database marker that a purged file must never be served again.

    Its owner is a deficiency photo (PHO-7) or a property incident file (PHO-10): ``photo_id``
    holds the owner row's id, ``owner_kind`` says which, and ``file_kind`` is the stored file's
    kind, which names its archive object.
    """

    OWNER_KINDS = ("DEFICIENCY_PHOTO", "PROPERTY_INCIDENT_FILE", "MAINTENANCE_FILE")
    FILE_KINDS = ("JPEG", "PDF")

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="+")
    file_identifier = IdentityIDField()
    photo_id = IdentityIDField()
    owner_kind = models.CharField(max_length=30, default="DEFICIENCY_PHOTO")
    file_kind = models.CharField(max_length=10, default="JPEG")
    operation_id = IdentityIDField()
    reason = models.CharField(max_length=4000)
    recorded_at = models.DateTimeField()
    audit_event = models.OneToOneField(
        RoutingAuditEvent, on_delete=models.PROTECT, related_name="photo_purge"
    )

    class Meta:
        db_table = "routing_photo_purge"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN)
                & models.Q(file_identifier__regex=UUID_PATTERN)
                & models.Q(photo_id__regex=UUID_PATTERN)
                & models.Q(operation_id__regex=UUID_PATTERN),
                name="routing_photopurge_ids_uuid",
            ),
            models.UniqueConstraint(
                fields=["agency", "operation_id"], name="routing_photopurge_operation"
            ),
            models.UniqueConstraint(
                fields=["agency", "file_identifier"], name="routing_photopurge_file"
            ),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="routing_photopurge_reason"
            ),
            # A photo is a JPEG; another record's file is a JPEG photo or a PDF document.
            models.CheckConstraint(
                condition=models.Q(owner_kind="DEFICIENCY_PHOTO", file_kind="JPEG")
                | models.Q(
                    owner_kind__in=("PROPERTY_INCIDENT_FILE", "MAINTENANCE_FILE"),
                    file_kind__in=("JPEG", "PDF"),
                ),
                name="routing_photopurge_owner_kind",
            ),
        ]

    def __str__(self):
        return f"RoutingPhotoPurge {self.pk}"


class RoutingPhotoPurgeArchiveDeletion(models.Model):
    """Operator-audited receipt that a purged image's off-host archive version was deleted."""

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    purge = models.OneToOneField(
        RoutingPhotoPurge, on_delete=models.PROTECT, related_name="archive_deletion"
    )
    recorded_at = models.DateTimeField()
    audit_event = models.OneToOneField(
        RoutingAuditEvent, on_delete=models.PROTECT, related_name="photo_archive_deletion"
    )

    class Meta:
        db_table = "routing_photo_purge_archive_deletion"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id__regex=UUID_PATTERN),
                name="routing_photoarchive_deletion_ids_uuid",
            ),
        ]

    def __str__(self):
        return f"RoutingPhotoPurgeArchiveDeletion {self.pk}"


class AgencyModuleChange(AppendOnlyRow):
    """An agency subscribing to a module, or ending a subscription (SPEC 16.0.0 TEN-7; #541).

    Append-only: the agency's current modules are those whose latest change subscribes. Every
    change has its routing audit event, copied to the agency's audit log (TEN-9), except the rows
    migration cya_routing 0004 wrote for the agencies that existed before the amendment, which
    subscribe each of them to Ambulance checks. An insert trigger checks the event (migration
    cya_routing 0004).
    """

    MIGRATION, PROVISIONING, CONSOLE = "MIGRATION", "PROVISIONING", "CONSOLE"
    SOURCES = [
        (MIGRATION, "Existing agency (SPEC 16.0.0)"),
        (PROVISIONING, "Chosen at setup"),
        (CONSOLE, "Changed in the console"),
    ]
    SUBSCRIBE, END = "AGENCY_MODULE_SUBSCRIBE", "AGENCY_MODULE_END"

    id = IdentityIDField(primary_key=True, default=new_ordered_id, editable=False)
    agency = models.ForeignKey(Agency, on_delete=models.PROTECT, related_name="+")
    module = models.CharField(max_length=32, choices=MODULES)
    subscribed = models.BooleanField()
    source = models.CharField(max_length=12, choices=SOURCES)
    reason = models.CharField(max_length=MODULE_REASON_MAX)
    recorded_at = models.DateTimeField()
    audit_event = models.OneToOneField(
        RoutingAuditEvent, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        db_table = "routing_agency_module_change"
        indexes = [
            models.Index(
                fields=["agency", "module", "recorded_at"], name="routing_module_change_agency"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(module__in=list(MODULE_KEYS)),
                name="routing_module_change_module",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["MIGRATION", "PROVISIONING", "CONSOLE"]),
                name="routing_module_change_source",
            ),
            models.CheckConstraint(
                condition=~models.Q(reason=""), name="routing_module_change_reason"
            ),
            # Only the migration's rows for existing agencies have no event of their own.
            models.CheckConstraint(
                condition=(
                    models.Q(source="MIGRATION", audit_event__isnull=True, subscribed=True)
                    | (~models.Q(source="MIGRATION") & models.Q(audit_event__isnull=False))
                ),
                name="routing_module_change_event",
            ),
        ]

    def __str__(self):
        return f"AgencyModuleChange {self.pk}"
