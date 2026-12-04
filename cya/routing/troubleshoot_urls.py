"""URLs for troubleshooting access in the system-administrator mode (SPEC TEN-8; issue #369)."""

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
]
