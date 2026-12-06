"""Routes for the server mail page (SPEC 13.0.0 DEP-13; issue #445)."""

from django.urls import path

from cya.routing import server_relay_views

urlpatterns = [
    path("", server_relay_views.home, name="system-admin-server-mail"),
    path("save/", server_relay_views.save, name="system-admin-server-mail-save"),
    path("test/", server_relay_views.test, name="system-admin-server-mail-test"),
]
