"""Routes for contact tickets in the system-administrator console (TEN-16; issue #425)."""

from django.urls import path

from cya.routing import tickets_views

urlpatterns = [
    path("", tickets_views.ticket_list, name="system-admin-tickets"),
    path("retention/", tickets_views.set_retention, name="system-admin-ticket-retention"),
    path("<str:ticket_id>/", tickets_views.ticket_page, name="system-admin-ticket"),
    path(
        "<str:ticket_id>/classify/",
        tickets_views.classify,
        name="system-admin-ticket-classify",
    ),
    path("<str:ticket_id>/reply/", tickets_views.reply, name="system-admin-ticket-reply"),
    path(
        "<str:ticket_id>/replies-received/",
        tickets_views.reply_received,
        name="system-admin-ticket-reply-received",
    ),
    path("<str:ticket_id>/notes/", tickets_views.note, name="system-admin-ticket-note"),
    path("<str:ticket_id>/close/", tickets_views.close, name="system-admin-ticket-close"),
    path("<str:ticket_id>/reopen/", tickets_views.reopen, name="system-admin-ticket-reopen"),
    path("<str:ticket_id>/delete/", tickets_views.delete, name="system-admin-ticket-delete"),
]
