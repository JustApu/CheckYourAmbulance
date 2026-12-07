"""Routes for the system-administrator agency/domain console (TEN-2/TEN-8; issue #367)."""

from django.urls import path

from cya.routing import domains_views, recovery_views

urlpatterns = [
    path("", domains_views.home, name="system-admin-agencies"),
    path(
        "host-alert-relay/",
        domains_views.set_relay_agency,
        name="system-admin-host-relay-set",
    ),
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
]
