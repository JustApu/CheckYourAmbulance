"""Django settings for Check Your Ambulance.

All deployment-specific values come from CYA_* environment variables, so no
configuration or secret is committed (SPEC 17.6). A missing required value
stops startup with ImproperlyConfigured instead of falling back to a default.
"""

import copy
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import validate_email

from cya.core.shared_store import channel_layers

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name, default=None):
    """Return CYA_<name>, or default; raise if it is unset and has no default."""
    value = os.environ.get(f"CYA_{name}")
    if value is None or value == "":
        if default is None:
            raise ImproperlyConfigured(f"Environment variable CYA_{name} is required.")
        return default
    return value


def env_int(name, default, minimum, maximum):
    """Parse an optional integer CYA_<name> within [minimum, maximum]."""
    value = env(name, str(default)).strip()
    if not value.isdigit() or not minimum <= int(value) <= maximum:
        raise ImproperlyConfigured(f"CYA_{name} must be an integer from {minimum} to {maximum}.")
    return int(value)


def env_flag(name):
    """Parse an optional boolean CYA_<name>; only 0/1/true/false are accepted."""
    value = env(name, "0").strip().lower()
    if value not in ("0", "1", "true", "false"):
        raise ImproperlyConfigured(f"CYA_{name} must be 0, 1, true or false, not {value!r}.")
    return value in ("1", "true")


SECRET_KEY = env("SECRET_KEY")
CYA_DATABASE_ROLE = env("DATABASE_ROLE", "runtime")
if CYA_DATABASE_ROLE not in {"runtime", "schema_owner"}:
    raise ImproperlyConfigured("CYA_DATABASE_ROLE must be runtime or schema_owner.")
DEBUG = env_flag("DEBUG")
ALLOWED_HOSTS = [h.strip() for h in env("ALLOWED_HOSTS", "localhost").split(",") if h.strip()]
if "*" in ALLOWED_HOSTS:
    raise ImproperlyConfigured(
        "CYA_ALLOWED_HOSTS must be explicit so WebSocket origins can be checked."
    )

if os.environ.get("CYA_SCOPED_MODULE"):
    # Every agency database holds every module; cya.testing.scoped_settings is for tests only.
    raise ImproperlyConfigured("CYA_SCOPED_MODULE is for cya.testing.scoped_settings only.")

INSTALLED_APPS = [
    "channels",
    # Agencies and the routing database; per-agency database selection (SPEC 9.0.0 §17.9, #363).
    "cya.routing",
    "cya.view_as.apps.ViewAsConfig",
    # Workspace sign-in and identity anchors live in accounts (issue 21 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/21)); role
    # evidence and server-side authorization belong to authorization (issue 22 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/22)).
    # Conditional rules and roster integration belong to conditions (issue 58 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/58)).
    # Obligations, their selection stream and reconciliation belong to obligations (issue 59 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/59)).
    # Check records and the record-check command belong to checks (issue 73 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/73)).
    # Odometer entries, anomaly confirmation and obligation satisfaction belong to odometer (issue 79 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/79)).
    # Kit assignment history and its commands belong to kits (issue 92 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/92)).
    # Deficiencies, evidence, links and their creation belong to deficiencies (issue 80 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/80)).
    "cya.core",
    "cya.authorization",
    "cya.accounts",
    # Grants, rules and work of both maintenance modules (SPEC 19.0.0 TEN-7, issue #806).
    "cya.maintenance",
    "cya.checklists",
    "cya.schedules",
    "cya.conditions",
    "cya.operations",
    "cya.notifications",
    "cya.obligations",
    "cya.checks",
    # The stored-file records the modules share (issue #720).
    "cya.stored_files",
    "cya.deficiencies",
    "cya.attention",
    "cya.odometer",
    "cya.kits",
    "cya.seals",
    "cya.paper",
    "cya.inspections",
    "cya.inventory.apps.InventoryConfig",
    # Vehicle and Equipment maintenance (SPEC 19.0.0 §11, issue #806).
    "cya.vehicle_maintenance.apps.VehicleMaintenanceConfig",
    "cya.equipment_maintenance.apps.EquipmentMaintenanceConfig",
    "cya.purchasing.apps.PurchasingConfig",
    # The foreign keys and trigger rules between modules (issue #720).
    "cya.module_links",
    "cya.shell",
    "cya.contact",
]

MIDDLEWARE = [
    # First, so every later layer and view sees HEAD as GET (issue #8: uptime monitors).
    "cya.core.middleware.HeadAsGetMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    # Admin requests carry a separate identity and skip agency selection (#366, TEN-8).
    "cya.routing.admin_middleware.SystemAdministratorMiddleware",
    # An administrator's open view-as access applies to their agency requests (#417, TEN-15).
    "cya.view_as.resolver.ViewAsResolverMiddleware",
    # Bind view-as policy before agency database selection (#413, TEN-15).
    "cya.view_as.middleware.ViewAsMiddleware",
    # Records an offboarding Administrator's refused requests once the agency lease has ended
    # (#335, TEN-14); must come before AgencyMiddleware.
    "cya.view_as.offboarding.OffboardingAuditMiddleware",
    # Selects the request's agency database (from the session) before anything reads agency
    # data (#363). Synchronous only; must follow the session middleware.
    "cya.routing.middleware.AgencyMiddleware",
    # A route of a module the agency does not have answers 404 (SPEC 16.0.0 TEN-7, issue #541).
    "cya.routing.modules.ModuleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "cya.accounts.middleware.CurrentUserMiddleware",
    # An offboarding agency admits only its Administrators, read-only (#335, TEN-14).
    "cya.view_as.offboarding.OffboardingMiddleware",
    "cya.accounts.middleware.OrganizationTimezoneMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# Sessions (SPEC 16.2, 17.7 item 5; AUTH-4). Signed-cookie sessions need no
# session table. Every request re-checks the user (cya.accounts.middleware), and
# a session older than CYA_SESSION_MAX_AGE seconds requires signing in again
# with Google, which bounds how long a Workspace-disabled account keeps access.
CYA_SESSION_MAX_AGE = env_int("SESSION_MAX_AGE", 8 * 3600, 300, 24 * 3600)
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME = "cya_session"
SESSION_COOKIE_AGE = CYA_SESSION_MAX_AGE
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Strict"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_SAMESITE = "Strict"
# JSON refusal for /api/ routes; HTML pages keep Django's default page.
CSRF_FAILURE_VIEW = "cya.checks.api.csrf_failure"

# HTTPS behind the TLS-terminating reverse proxy (SPEC DEP-10; issue 25). All off by default, so
# development and tests are unchanged; a deployment turns them on explicitly
# (docs/deployment-runbook.md, "Proxy and application service").
# CYA_TRUST_PROXY_SSL_HEADER=1 trusts X-Forwarded-Proto. That is safe only when the proxy
# overwrites the header on every request and the application is unreachable except through it
# (loopback or a Unix socket, DEP-10); otherwise a client could claim HTTPS.
# CYA_SSL_REDIRECT=1 and CYA_HSTS_SECONDS > 0 need that trust: behind the proxy every request
# reaches the application as plain HTTP, so a redirect would loop and HSTS would never be sent.
# HSTS starts short (the runbook starts at 300 seconds) and grows only after HTTPS sign-in and
# forms are checked; subdomains and preload stay off unless the owner approves them.
CYA_TRUST_PROXY_SSL_HEADER = env_flag("TRUST_PROXY_SSL_HEADER")
CYA_SSL_REDIRECT = env_flag("SSL_REDIRECT")
CYA_HSTS_SECONDS = env_int("HSTS_SECONDS", 0, 0, 63072000)
if (CYA_SSL_REDIRECT or CYA_HSTS_SECONDS) and not CYA_TRUST_PROXY_SSL_HEADER:
    raise ImproperlyConfigured(
        "CYA_SSL_REDIRECT and CYA_HSTS_SECONDS need CYA_TRUST_PROXY_SSL_HEADER=1 behind the proxy."
    )
SECURE_PROXY_SSL_HEADER = (
    ("HTTP_X_FORWARDED_PROTO", "https") if CYA_TRUST_PROXY_SSL_HEADER else None
)
SECURE_SSL_REDIRECT = CYA_SSL_REDIRECT
SECURE_HSTS_SECONDS = CYA_HSTS_SECONDS
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
# Owner decision (2026-12-02, issue #6): both stay off. includeSubDomains would force HTTPS on every
# subdomain of the site's domain, which is the domain owner's decision, not the application's;
# preload needs includeSubDomains and is slow to undo. Their deployment-check warnings are
# therefore expected, and silenced so that `check --deploy --fail-level WARNING` passes.
SILENCED_SYSTEM_CHECKS = ["security.W005", "security.W021"]

# Application-level sign-in rate limit (SPEC 16.2, DEP-10; issue 26; cya.accounts.ratelimit):
# requests per window per sign-in route and client address. The defaults let a crew sign in
# from one shared station address in the same minute while bounding scripted attempts.
CYA_SIGNIN_RATE_LIMIT = env_int("SIGNIN_RATE_LIMIT", 30, 1, 1000)
CYA_SIGNIN_RATE_WINDOW_SECONDS = env_int("SIGNIN_RATE_WINDOW_SECONDS", 60, 1, 3600)
# Application-level limit on configuration export and template downloads (issue #378), per
# route and client address, matching the proxy's cya_export zone (12 a minute, burst 10).
CYA_EXPORT_RATE_LIMIT = env_int("EXPORT_RATE_LIMIT", 12, 1, 1000)
CYA_EXPORT_RATE_WINDOW_SECONDS = env_int("EXPORT_RATE_WINDOW_SECONDS", 60, 1, 3600)

# Google Workspace sign-in (cya.accounts.oidc). Unset values make sign-in
# unavailable (fail closed); the rest of the application still starts.
CYA_GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", "")
CYA_GOOGLE_CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET", "")
CYA_GOOGLE_HOSTED_DOMAIN = env("GOOGLE_HOSTED_DOMAIN", "")
CYA_GOOGLE_REDIRECT_URI = env("GOOGLE_REDIRECT_URI", "")

# A separate OAuth client and callback keep system-administrator sign-in distinct from agencies.
CYA_SYSTEM_ADMIN_DOMAIN = env("SYSTEM_ADMIN_DOMAIN", "").strip().lower()
CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID = env("SYSTEM_ADMIN_GOOGLE_CLIENT_ID", "")
CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET = env("SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET", "")
CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI = env("SYSTEM_ADMIN_GOOGLE_REDIRECT_URI", "")
CYA_SYSTEM_ADMIN_OIDC_PROVIDER = env(
    "SYSTEM_ADMIN_OIDC_PROVIDER", "cya.routing.admin_signin.system_admin_google_provider"
)

# Notification email (cya.notifications). An empty default From leaves relay-less email queued;
# nothing is hard-coded. SENDER is a dotted path to a zero-argument factory.
CYA_PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", "")
CYA_NOTIFICATION_SENDER = env("NOTIFICATION_SENDER", "")
CYA_MAIL_DEFAULT_FROM = env("MAIL_DEFAULT_FROM", "").strip()
if CYA_MAIL_DEFAULT_FROM:
    try:
        validate_email(CYA_MAIL_DEFAULT_FROM)
    except ValidationError:
        raise ImproperlyConfigured("CYA_MAIL_DEFAULT_FROM must be a valid email address.") from None
DEFAULT_FROM_EMAIL = CYA_MAIL_DEFAULT_FROM
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = "127.0.0.1"
EMAIL_PORT = 25
EMAIL_USE_TLS = False  # app-to-MTA stays on loopback; Postfix uses opportunistic outbound TLS
EMAIL_USE_SSL = False
EMAIL_TIMEOUT = 10
CYA_NOTIFICATION_MAX_ATTEMPTS = env_int("NOTIFICATION_MAX_ATTEMPTS", 5, 1, 20)
CYA_NOTIFICATION_RETRY_SECONDS = env_int("NOTIFICATION_RETRY_SECONDS", 60, 1, 86400)

# Outgoing-mail relay (SPEC 4.2.0 DEP-13, issue #8). KEY is a Fernet key from the root-owned
# secrets file; without it a relay password can be neither saved nor used (DEP-10 exception).
# TRANSPORT is a dotted path to a zero-argument factory; tests inject a stub (no network).
CYA_MAIL_RELAY_KEY = env("MAIL_RELAY_KEY", "")
CYA_MAIL_RELAY_TRANSPORT = env("MAIL_RELAY_TRANSPORT", "cya.notifications.relay.SmtpTransport")

# Contact messages and their tickets (SPEC 12.1.0 TEN-16; issue #425). The intake key is shared
# with the website's contact handler and held in deployment configuration on both hosts, never in
# the repository; unset, the intake refuses every request (fail closed). The support sender is
# the From address of a reply sent from the console through the app host's outgoing mail
# (DEP-13); unset, replies are refused with a fixed code. The intake is rate-limited per client
# address, as the sign-in routes are (cya.accounts.ratelimit).
CYA_CONTACT_INTAKE_KEY = env("CONTACT_INTAKE_KEY", "")
if CYA_CONTACT_INTAKE_KEY and len(CYA_CONTACT_INTAKE_KEY) < 32:
    raise ImproperlyConfigured("CYA_CONTACT_INTAKE_KEY must be at least 32 characters.")
CYA_CONTACT_INTAKE_RATE_LIMIT = env_int("CONTACT_INTAKE_RATE_LIMIT", 20, 1, 1000)
CYA_CONTACT_INTAKE_RATE_WINDOW_SECONDS = env_int("CONTACT_INTAKE_RATE_WINDOW_SECONDS", 60, 1, 3600)
# The in-app contact form (SPEC 15.7.0 TEN-16, issue #539) posts to the contact intake at this
# HTTPS address with CYA_CONTACT_INTAKE_KEY, and emails CYA_CONTACT_TEAM_INBOX.
CYA_CONTACT_INTAKE_URL = env("CONTACT_INTAKE_URL", "").strip()
if CYA_CONTACT_INTAKE_URL and not CYA_CONTACT_INTAKE_URL.startswith("https://"):
    raise ImproperlyConfigured("CYA_CONTACT_INTAKE_URL must be an https:// address.")
CYA_CONTACT_TEAM_INBOX = env("CONTACT_TEAM_INBOX", "").strip()
if CYA_CONTACT_TEAM_INBOX:
    try:
        validate_email(CYA_CONTACT_TEAM_INBOX)
    except ValidationError:
        raise ImproperlyConfigured(
            "CYA_CONTACT_TEAM_INBOX must be a valid email address."
        ) from None
CYA_CONTACT_USER_RATE_LIMIT = env_int("CONTACT_USER_RATE_LIMIT", 5, 1, 100)
CYA_SUPPORT_SENDER = env("SUPPORT_SENDER", "").strip()
if CYA_SUPPORT_SENDER:
    try:
        validate_email(CYA_SUPPORT_SENDER)
    except ValidationError:
        raise ImproperlyConfigured("CYA_SUPPORT_SENDER must be a valid email address.") from None

ROOT_URLCONF = "cya.urls"
ASGI_APPLICATION = "cya.asgi.application"

# DEP-2 (amendment 8.2.0): one process uses the in-memory layer (the default). Several
# processes share live updates and the sign-in counters through a Redis-compatible server on
# this host, named by CYA_SHARED_STORE_URL with CYA_SHARED_STORE_PASSWORD (cya.core.shared_store).
CYA_SHARED_STORE_URL = env("SHARED_STORE_URL", "")
CYA_SHARED_STORE_PASSWORD = env("SHARED_STORE_PASSWORD", "")
CHANNEL_LAYERS = channel_layers(CYA_SHARED_STORE_URL, CYA_SHARED_STORE_PASSWORD)
CYA_LIVE_MAX_CONNECTIONS_PER_USER = env_int("LIVE_MAX_CONNECTIONS_PER_USER", 4, 1, 32)
CYA_LIVE_AUTH_RECHECK_SECONDS = env_int("LIVE_AUTH_RECHECK_SECONDS", 60, 10, 300)
# A view-as connection checks its access again this often even with no update or message, so it
# closes within this bound when a close or recheck message is lost (TEN-15, #417).
CYA_VIEW_AS_LIVE_RECHECK_SECONDS = env_int(
    "VIEW_AS_LIVE_RECHECK_SECONDS", 2, 1, 2
)  # TEN-15 bound (SPEC 12.2.0)
CYA_LIVE_MAX_MESSAGE_BYTES = 64 * 1024

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["cya.shell.context.shell"]},
    }
]

# Every connection is configured, then verified by cya.core.db (SPEC 17.7
# item 4; docs/data-model-contracts.md section 3).
DATABASE_INIT_COMMAND = (
    "SET time_zone = '+00:00', "
    "sql_mode = 'STRICT_ALL_TABLES,ERROR_FOR_DIVISION_BY_ZERO,NO_ZERO_DATE,"
    "NO_ZERO_IN_DATE,NO_ENGINE_SUBSTITUTION', "
    "foreign_key_checks = 1, check_constraint_checks = 1"
)

CYA_ROUTING_DB_NAME = env("ROUTING_DB_NAME", "cya_routing")
_DATABASE = {
    "ENGINE": "django.db.backends.mysql",
    # "default" and "routing" both name the routing database (SPEC 9.0.0 TEN-4). An agency's
    # database is selected per thread by cya.routing.context.use_agency.
    "NAME": CYA_ROUTING_DB_NAME,
    "USER": env("DB_USER"),
    "PASSWORD": env("DB_PASSWORD"),
    "HOST": env("DB_HOST", "127.0.0.1"),
    "PORT": env("DB_PORT", "3306"),
    # Connections are opened per request or per use_agency block, never kept (TEN-11).
    "CONN_MAX_AGE": 0,
    "OPTIONS": {
        "charset": "utf8mb4",
        "init_command": DATABASE_INIT_COMMAND,
        "isolation_level": "read committed",
    },
}
_TEST_NAME = env("DB_TEST_NAME", "test_cya")
DATABASES = {
    # In tests, "default" is the test agency's database (cya.testing.runner selects that agency)
    # and "routing" is a separate test routing database.
    "default": {
        **copy.deepcopy(_DATABASE),
        "TEST": {"NAME": _TEST_NAME, "CHARSET": "utf8mb4", "COLLATION": "utf8mb4_unicode_ci"},
    },
    "routing": {
        **copy.deepcopy(_DATABASE),
        "TEST": {
            "NAME": _TEST_NAME + "_routing",
            "CHARSET": "utf8mb4",
            "COLLATION": "utf8mb4_unicode_ci",
            # Created on its own: without this Django makes it depend on "default", and a run
            # that needs only the routing database fails with a circular dependency (#443).
            "DEPENDENCIES": [],
        },
    },
}
DATABASE_ROUTERS = ["cya.routing.router.AgencyRouter"]
# Each agency database has its own runtime account (SPEC 9.0.0 TEN-10). Its login is read from
# <this directory>/<agency database name>.env, never from the routing database or the repository;
# a missing or unsafe file refuses the connection (cya.routing.context.runtime_credentials).
CYA_AGENCY_CREDENTIALS_DIR = env("AGENCY_CREDENTIALS_DIR", "")
# The program the offboarding drop uploads its removal marker with (SPEC 14.0.0 TEN-14; issue
# #335): the backup upload helper, run as root with the backup upload key. Not configurable from
# the environment; the tests replace it.
CYA_BACKUP_UPLOAD_COMMAND = ["/usr/local/sbin/cya-backup-upload"]
# The backup scripts' state directory on the database host (cya-backup-full's CYA_BACKUP_STATE):
# the offboarding drop takes an agency's backup barrier, <this>/agency/<database>.lock, there
# (issue #335; Codex on #463).
CYA_BACKUP_STATE = env("BACKUP_STATE", "/var/lib/cya-backup")
# The backup store whose deletion receipts record_backup_deletion accepts (issue #335, #336): the
# B2 bucket ID and store prefix the backups are uploaded to. A receipt naming another store (a
# rehearsal one, say) is refused; with either unset, every receipt is refused.
CYA_BACKUP_BUCKET_ID = env("BACKUP_BUCKET_ID", "")
CYA_BACKUP_STORE_PREFIX = env("BACKUP_STORE_PREFIX", "")
# Photo uploads fail closed until the local ClamAV daemon socket is configured (SPEC PHO-3).
CYA_CLAMD_SOCKET = env("CLAMD_SOCKET", "")
# The decoder is a separate systemd-confined process; a missing socket refuses uploads (PHO-1–4).
CYA_PHOTO_DECODE_SOCKET = env("PHOTO_DECODE_SOCKET", "/run/cya-photo-decode.sock")
CYA_PHOTO_STORE_ROOT = Path(env("PHOTO_STORE_ROOT", "/var/lib/cya/photo-store"))
if not CYA_PHOTO_STORE_ROOT.is_absolute():
    raise ImproperlyConfigured("CYA_PHOTO_STORE_ROOT must be an absolute path.")
CYA_PHOTO_ARCHIVE_REMOTE = env("PHOTO_ARCHIVE_REMOTE", "")
CYA_PHOTO_ARCHIVE_CONFIG = Path(
    env("PHOTO_ARCHIVE_CONFIG", "/etc/check-your-ambulance/photos/rclone.conf")
)
CYA_PHOTO_ARCHIVE_DELETE_CONFIG = env("PHOTO_ARCHIVE_DELETE_CONFIG", "")
CYA_PHOTO_RCLONE_BINARY = Path(env("PHOTO_RCLONE_BINARY", "/usr/bin/rclone"))
if (
    not CYA_PHOTO_ARCHIVE_CONFIG.is_absolute()
    or not CYA_PHOTO_RCLONE_BINARY.is_absolute()
    or (CYA_PHOTO_ARCHIVE_DELETE_CONFIG and not Path(CYA_PHOTO_ARCHIVE_DELETE_CONFIG).is_absolute())
):
    raise ImproperlyConfigured("Photo archive config and rclone paths must be absolute.")
CYA_PHOTO_PURGE_SPOOL_ROOT = Path(env("PHOTO_PURGE_SPOOL_ROOT", "/var/lib/cya/photo-purge-spool"))
if not CYA_PHOTO_PURGE_SPOOL_ROOT.is_absolute():
    raise ImproperlyConfigured("CYA_PHOTO_PURGE_SPOOL_ROOT must be an absolute path.")
# The restore job's rotating page cursor (issue #558). It is kept apart from the purge spool so the
# restore job never needs write access to purge records, which drive server-copy deletion.
CYA_PHOTO_RESTORE_STATE_ROOT = Path(
    env("PHOTO_RESTORE_STATE_ROOT", "/var/lib/cya/photo-restore-state")
)
if not CYA_PHOTO_RESTORE_STATE_ROOT.is_absolute():
    raise ImproperlyConfigured("CYA_PHOTO_RESTORE_STATE_ROOT must be an absolute path.")
# Keep multipart uploads disk-backed and bound aggregate non-file fields before parsing.
FILE_UPLOAD_MAX_MEMORY_SIZE = 1_000_000
DATA_UPLOAD_MAX_MEMORY_SIZE = 20_064_000
# TEN-11: seconds for_agencies waits after fencing an agency before migrating it, so requests that
# passed the fence check first can finish. The default covers the proxy's 60 s read timeout.
CYA_MIGRATION_DRAIN_SECONDS = env_int("MIGRATION_DRAIN_SECONDS", 65, 0, 600)
# TEN-9: deliver_routing_audit exits non-zero, so its unit fails and DEP-13 alerts, while any routing
# audit outbox row has been waiting longer than this many minutes for its agency (issue #368).
CYA_ROUTING_AUDIT_ALERT_MINUTES = env_int("ROUTING_AUDIT_ALERT_MINUTES", 60, 1, 10080)

# Store and compute in UTC; authenticated requests use the configured station zone for display.
USE_TZ = True
TIME_ZONE = "UTC"
LANGUAGE_CODE = "en-us"
USE_I18N = False

TEST_RUNNER = "cya.testing.runner.OfflineTestRunner"

# Dotted paths to factories for external-service adapters (cya.integrations).
# None means "not configured", which fails closed; tests inject stubs.
CYA_OIDC_PROVIDER = "cya.accounts.oidc.google_provider"
CYA_ROSTER_PROVIDER = None
# Sign-in collaborators; the role callable also needs the backend below.
# CYA_INITIAL_ROLE_GRANTER: grants Crew to a newly provisioned user (issue 22 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/22) / SPEC 1.4.0).
# CYA_AUTH_AUDIT_SINK: records sign-in audit events durably (issue 23 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/23)).
CYA_INITIAL_ROLE_GRANTER = "cya.authorization.roles.grant_initial_crew"
CYA_AUTH_AUDIT_SINK = "cya.core.auth_audit.record_auth_event"
# Factory for current role evidence, atomic role appends and durable denials.
# Missing/failed storage remains fail-closed; there is no in-memory fallback.
CYA_AUTHORIZATION_BACKEND = "cya.authorization.persistence.DatabaseRoleBackend"
# Current uncached contract role codes for the shell and authentication audit.
CYA_ROLE_LOOKUP = "cya.authorization.persistence.current_role_codes"
# Collaborator for current item-check evidence used by conditional carry-over
# evaluation and waiver re-evaluation (issue 58 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/58); concrete check storage arrives with the
# check-recording work, not with obligation generation).
# None means "not configured", which fails closed; there is no process-local fallback.
CYA_PRIOR_CHECK_LOOKUP = None
# Obligation generation window (issue 59 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/59), SPEC TIME-1): hours ahead to materialize, and hours
# back to repair after missed job runs. The generate_obligations command can override both.
CYA_OBLIGATION_HORIZON_HOURS = 48
CYA_OBLIGATION_LOOKBACK_HOURS = 168
# SPEC SCH-2/SCH-3 (amendment 1.26.0, issue #61): a late check may complete an overdue
# obligation only within this many hours after its grace deadline; later it stays missed.
CYA_LATE_COMPLETION_HOURS = env_int("LATE_COMPLETION_HOURS", 12, 0, 168)
# Issue #99: how many decoded obligation-projection rows each worker process keeps for current
# checklist and readiness reads. Rows are keyed on their content, so the cache never serves
# stale facts; it only bounds memory. 0 turns it off.
CYA_CURRENT_FACTS_CACHE_ROWS = env_int("CURRENT_FACTS_CACHE_ROWS", 50000, 0, 1000000)
# Issue #278 Part I: how many evaluated states of those rows each worker process keeps for the
# readiness picture. An entry is keyed on the row's content and the status and activity events
# that apply to it, and is used only until the next instant of its evidence, so it never serves
# a state the evaluator would not give; it only bounds memory. 0 turns it off.
CYA_CURRENT_STATES_CACHE_ROWS = env_int("CURRENT_STATES_CACHE_ROWS", 50000, 0, 1000000)
# SPEC 8.4.0 §17.3 (OQ-89, issue #278 Part J): a live re-read of the fleet-readiness panel may
# show the organization's most recent picture if its instant is at most this many seconds before
# the re-read began (cya.attention.shared_picture). The SPEC caps it at 15; 0 turns sharing off.
CYA_READINESS_SHARED_PICTURE_SECONDS = env_int("READINESS_SHARED_PICTURE_SECONDS", 15, 0, 15)
