"""URLs for troubleshooting access in the system-administrator mode (SPEC TEN-8; issue #369).

Every route under <access_id>/ is GET-only and read-only. The required test
(cya.routing.test_troubleshoot_scope) walks them all: a new route there fails it until it is
classified, and no export, download or search route may be added.
"""

from django.urls import path

from cya.routing import troubleshoot_views

urlpatterns = [
    path("", troubleshoot_views.home, name="system-admin-troubleshoot"),
    path("open/", troubleshoot_views.open_access, name="system-admin-troubleshoot-open"),
    path(
        "<str:access_id>/end/",
        troubleshoot_views.end_access,
        name="system-admin-troubleshoot-end",
    ),
    path(
        "<str:access_id>/",
        troubleshoot_views.access_home,
        name="system-admin-troubleshoot-access",
    ),
    path(
        "<str:access_id>/configuration/",
        troubleshoot_views.configuration_view,
        name="system-admin-troubleshoot-configuration",
    ),
    path(
        "<str:access_id>/vehicles/<str:vehicle_id>/",
        troubleshoot_views.vehicle_view,
        name="system-admin-troubleshoot-vehicle",
    ),
    path(
        "<str:access_id>/users/<str:user_id>/",
        troubleshoot_views.user_view,
        name="system-admin-troubleshoot-user",
    ),
]
