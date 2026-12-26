"""URL configuration. Further routes are added by the feature issues."""

from django.urls import include, path

from cya.accounts import admin_views as account_admin_views
from cya.accounts import views as accounts
from cya.authorization import views as authorization
from cya.contact import views as contact_views
from cya.maintenance import views as maintenance_views
from cya.notifications import api as notifications_api
from cya.notifications import expiry_views, relay_views
from cya.notifications import views as notification_views
from cya.routing import registries, tickets_views, troubleshoot_agency
from cya.shell import brand_views
from cya.shell import views as shell

urlpatterns = [
    path("", shell.home, name="home"),
    path("manifest.webmanifest", brand_views.manifest, name="web-manifest"),
    path("icons/<str:name>", brand_views.icon, name="brand-icon"),
    # RPT-1 (issue #485): search the agency's inspections and paper entries.
    # SPEC 8.0.0 REC-5, 7.9 (issue #9 Part B6): Paper entry setup and the paper checklist screen.
    # SPEC 8.5.0 LATE-7 (issue #9 Part B6c): the sheet's seal records.
    path("administration/", shell.administration, name="administration"),
    path("administration/roles/", authorization.roles, name="administration-roles"),
    path(
        "administration/accounts/",
        account_admin_views.accounts,
        name="administration-accounts",
    ),
    path(
        "administration/roles/<uuid:target_id>/history/",
        authorization.role_history,
        name="administration-role-history",
    ),
    path("administration/mail-relay/", relay_views.mail_relay, name="mail-relay"),
    path(
        "administration/system-administrator-access/",
        troubleshoot_agency.system_administrator_access,
        name="system-administrator-access",
    ),
    path(
        "administration/expiration-warnings/",
        expiry_views.expiry_warning_settings,
        name="expiry-warning-settings",
    ),
    path(
        "administration/maintenance-access/",
        maintenance_views.maintenance_access,
        name="maintenance-access",
    ),
    # SPEC 8.0.0 7.9 (issue #9 Part B): paper entry of outage records.
    path("auth/login/", accounts.sign_in, name="sign-in"),
    path("auth/callback/", accounts.callback, name="sign-in-callback"),
    path("system-admin/", include("cya.routing.admin_urls")),
    # SPEC 12.1.0 TEN-16 (issue #425): the website's contact handler posts each message here.
    path("intake/contact/", tickets_views.contact_intake, name="contact-intake"),
    path("contact/", contact_views.contact, name="contact"),
    path("notifications/", notification_views.my_notifications, name="my-notifications"),
    path("api/v1/notifications", notifications_api.notifications, name="api-notifications"),
    path(
        "api/v1/notifications/<str:notification_id>/reads",
        notifications_api.reads,
        name="api-notification-reads",
    ),
    path(
        "api/v1/notification-preferences",
        notifications_api.preferences,
        name="api-notification-preferences",
    ),
    path("api/v1/notification-policy", notifications_api.policy, name="api-notification-policy"),
    path(
        "api/v1/notification-recipients",
        notifications_api.recipient_rules,
        name="api-notification-recipients",
    ),
    path(
        "api/v1/notification-recipient-targets",
        notifications_api.recipient_targets,
        name="api-notification-recipient-targets",
    ),
    path(
        "api/v1/notification-failures", notifications_api.failures, name="api-notification-failures"
    ),
    path("auth/status/", accounts.status, name="sign-in-status"),
    path("auth/logout/", accounts.sign_out, name="sign-out"),
]

# Module URL configurations are appended in catalogue order. Their prefixes are part of the
# registry so adding a module does not require a core URL import.
urlpatterns.extend(
    path(prefix, include(urlconf)) for prefix, urlconf in registries.ordered_values("URLCONFS")
)
