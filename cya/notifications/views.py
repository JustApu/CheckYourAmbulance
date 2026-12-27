"""My notifications: the signed-in user's recent notifications and their own switches (SPEC
NOT-1, IRP-1; issue #602).

GET lists the newest in-app notifications (each with its link) and, for every event the agency
has, each channel's switch and, for an inventory event's email, how often it is sent: right away,
or collected into a daily or weekly digest. Each switch is its own form, and a POST goes through
commands.set_preference, which decides what is allowed (a mandatory pair cannot be switched off,
only an inventory email takes a frequency). The page shows the user only their own settings;
under view-as the GET shows the viewed user's, and the middleware refuses every POST.
"""

import logging

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.admin_pages import UNAVAILABLE, context_ids
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.notifications import commands, inbox, recipients
from cya.notifications.models import CHANNELS, FREQUENCIES, NotificationPolicy, NotificationPref
from cya.notifications.rules import NotificationError

logger = logging.getLogger(__name__)

CHANNEL_NAMES = {"IN_APP": "In the app", "EMAIL": "Email"}
FREQUENCY_NAMES = {"IMMEDIATE": "Right away", "DAILY": "Daily summary", "WEEKLY": "Weekly summary"}
MESSAGES = {
    "MANDATORY_EVENT": "Your agency requires this notification; it cannot be switched off.",
    "INVALID_FREQUENCY": "Only an inventory email can be collected into a summary.",
}
INVALID = "The change was not valid. Reload the page and try again."


def _rows(user):
    """Each visible event and channel with the user's switch, its policy and its frequency."""
    from cya.routing.modules import notification_events

    org = user.organization_id
    visible = notification_events(org)
    events = sorted(
        (event for event in recipients.defaults() if event in visible), key=recipients.label
    )
    prefs = {
        (row.event_type, row.channel): row
        for row in NotificationPref.objects.filter(
            organization_id=org, user_id=user.pk, event_type__in=events
        )
    }
    mandatory = {
        (row.event_type, row.channel)
        for row in NotificationPolicy.objects.filter(
            organization_id=org, event_type__in=events, mandatory=True
        )
    }
    rows = []
    for event in events:
        for channel in recipients.available_channels(event):
            pref = prefs.get((event, channel))
            frequency = pref.frequency if pref is not None else "IMMEDIATE"
            rows.append(
                {
                    "event_type": event,
                    "label": recipients.label(event),
                    "channel": channel,
                    "channel_name": CHANNEL_NAMES[channel],
                    "enabled": True if pref is None else pref.enabled,
                    "mandatory": (event, channel) in mandatory,
                    "digestible": channel == "EMAIL" and recipients.digestible(event),
                    "frequency": frequency,
                    "frequency_name": FREQUENCY_NAMES[frequency],
                    "key": f"{event}-{channel}".replace(".", "-").replace("_", "-").lower(),
                }
            )
    return rows


def _recent(user):
    page = inbox.inbox(user, limit=inbox.DEFAULT_LIMIT)
    for item in page["items"]:
        item["label"] = recipients.label(item["event_type"])
    return page


@never_cache
@require_http_methods(["GET", "POST"])
def my_notifications(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    from cya.shell import navigation

    if not navigation.roles_for(user):
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)

    def page(status=200, errors=None, saved=None):
        try:
            context = {
                "title": "My notifications",
                "recent": _recent(user),
                "rows": _rows(user),
                "frequencies": [(value, FREQUENCY_NAMES[value]) for value in FREQUENCIES],
                "operation_id": admin_pages.new_operation_id(),
                "errors": errors or [],
                "saved": saved,
            }
        except UNAVAILABLE as error:
            logger.error("my notifications unavailable (%s)", type(error).__name__)
            return render(
                request,
                "notifications/my_notifications.html",
                {"title": "My notifications", "unavailable": True},
                status=503,
            )
        return render(request, "notifications/my_notifications.html", context, status=status)

    if request.method == "GET":
        return page(saved="Saved." if request.GET.get("saved") else None)
    operation_id = admin_pages.operation_id_from(request)
    channel = request.POST.get("channel", "")
    frequency = request.POST.get("frequency") or None
    if operation_id is None or channel not in CHANNELS:
        return page(400, [INVALID])
    try:
        commands.set_preference(
            event_type=request.POST.get("event_type", ""),
            channel=channel,
            enabled=request.POST.get("enabled") == "on",
            frequency=frequency,
            **{**context_ids(user), "operation_id": operation_id},
        )
    except NotificationError as error:
        status = error.status if error.status in (400, 404, 409) else 400
        return page(status, [MESSAGES.get(error.code, INVALID)])
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return page(409, ["This form was already used; try again."])
    except UNAVAILABLE as error:
        logger.error("notification preference unavailable (%s)", type(error).__name__)
        return page(503, ["The change could not be completed; nothing was changed. Try again."])
    return HttpResponseRedirect(reverse("my-notifications") + "?saved=1")
