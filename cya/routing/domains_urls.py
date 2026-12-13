"""Routes for the system-administrator agency console (TEN-2/TEN-8/TEN-14; issues #367, #468).

Everything done for one agency is under its id: <agency_id>/...
"""

from django.urls import path

from cya.routing import (
    domains_views,
    module_views,
    offboarding_views,
    provisioning_views,
    recovery_views,
)

urlpatterns = [
    path("", domains_views.home, name="system-admin-agencies"),
    # Provisioning requests (SPEC 15.0.0 TEN-10; issue #478). Before the agency routes, which
    # would otherwise take "requests" as an agency id.
    path("requests/", provisioning_views.home, name="system-admin-provisioning"),
    path("requests/new/", provisioning_views.submit, name="system-admin-provisioning-submit"),
    path(
        "requests/<str:request_id>/cancel/",
        provisioning_views.cancel,
        name="system-admin-provisioning-cancel",
    ),
    path(
        "requests/<str:request_id>/retry/",
        provisioning_views.retry,
        name="system-admin-provisioning-retry",
    ),
    path("<str:agency_id>/", domains_views.agency, name="system-admin-agency"),
    path("<str:agency_id>/domains/", domains_views.add, name="system-admin-domain-add"),
    path(
        "<str:agency_id>/modules/",
        module_views.agency_modules,
        name="system-admin-agency-modules",
    ),
    path(
        "<str:agency_id>/recover-administrator/",
        recovery_views.recover,
        name="system-admin-agency-recover-administrator",
    ),
    path(
        "domains/<str:domain_id>/verify/",
        domains_views.verify,
        name="system-admin-domain-verify",
    ),
    path(
        "domains/<str:domain_id>/remove/",
        domains_views.remove,
        name="system-admin-domain-remove",
    ),
    # Offboarding (SPEC 14.0.0 TEN-14; issue #335).
    path(
        "<str:agency_id>/offboarding/start/",
        offboarding_views.start,
        name="system-admin-offboarding-start",
    ),
    path(
        "<str:agency_id>/offboarding/cancel/",
        offboarding_views.cancel,
        name="system-admin-offboarding-cancel",
    ),
]
