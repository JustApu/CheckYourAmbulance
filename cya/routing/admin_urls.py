"""URLs for the separate system-administrator sign-in mode (SPEC TEN-8)."""

from django.urls import include, path

from cya.routing import admin_views

urlpatterns = [
    path("agencies/", include("cya.routing.domains_urls")),
    path("server-mail/", include("cya.routing.server_relay_urls")),
    path("", admin_views.home, name="system-admin-home"),
    path("sign-in/", admin_views.sign_in, name="system-admin-sign-in"),
    path("callback/", admin_views.callback, name="system-admin-callback"),
    path("sign-out/", admin_views.sign_out, name="system-admin-sign-out"),
    path("administrators/", admin_views.add_administrator, name="system-admin-add"),
    path(
        "administrators/<str:administrator_id>/deactivate/",
        admin_views.deactivate_administrator,
        name="system-admin-deactivate",
    ),
    path("troubleshoot/", include("cya.routing.troubleshoot_urls")),
    path("tickets/", include("cya.routing.tickets_urls")),
]
