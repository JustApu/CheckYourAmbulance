"""Routes for the system-administrator agency/domain console (TEN-2/TEN-8; issue #367)."""

from django.urls import path

from cya.routing import domains_views, offboarding_views, recovery_views

urlpatterns = [
    path("", domains_views.home, name="system-admin-agencies"),
    path("domains/", domains_views.add, name="system-admin-domain-add"),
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
    # Offboarding (SPEC 13.1.0 TEN-14; issue #335).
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
