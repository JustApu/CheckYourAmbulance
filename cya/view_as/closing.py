"""Closing a view-as access's WebSocket connections at once (TEN-15, issue #417).

Every connection bound to a view-as access joins the access's own channel group. When the access
ends for any reason, a close message goes to that group after the ending commits, so its
connections close without waiting for an update or a request. When the target user's roles or
active state change, or the agency's state changes, a recheck message goes to the group of each
open access that could be affected; each connection then checks the access, the administrator,
the target and the agency again and closes if any no longer qualifies.

These are the paths that send them:
- close: troubleshoot._record_end, the one place every ending is recorded (ended by the
  administrator, expired, administrator signed out or deactivated, or found ineligible);
- recheck, target: authorization.commands (one role change, a batch role change, and setting a
  user active or inactive);
- recheck, agency: recheck_agency, for any path that changes an agency's routing state. None
  changes an active agency's state today; such a path must call it.
A connection also closes itself at the access's end instant, checks again before each send, and
checks again every CYA_VIEW_AS_LIVE_RECHECK_SECONDS with nothing pending. Channels may drop a group
message without an error (a recipient over capacity), so these messages make the close immediate
when delivered, and that periodic check bounds it when one is lost.
"""

import logging

from django.db import transaction

logger = logging.getLogger(__name__)

CLOSE = "view_as.close"
RECHECK = "view_as.recheck"


def access_group(access_id):
    from cya.live_updates.groups import view_as_group

    return view_as_group(str(access_id))


def _send(access_ids, kind):
    """Send now, outside any view-as frame: this is the access's own required effect, not a live
    update of the viewed agency (TEN-15 requires the close)."""
    from asgiref.sync import async_to_sync
    from channels.layers import get_channel_layer

    from cya.view_as.context import _FRAME

    layer = get_channel_layer()
    if layer is None:
        return
    token = _FRAME.set(None)
    try:
        for access_id in access_ids:
            try:
                async_to_sync(layer.group_send)(access_group(access_id), {"type": kind})
            except Exception as error:
                # The connection's own checks (before each send, and its end-instant timer)
                # still close it.
                logger.error("view-as close message failed (%s)", type(error).__name__)
    finally:
        _FRAME.reset(token)


def close_access(access_id):
    """After the ending commits in routing, close every connection bound to this access."""
    from cya.routing.context import ROUTING_ALIAS

    transaction.on_commit(lambda: _send([access_id], CLOSE), using=ROUTING_ALIAS)


def _open_view_as(agency_id, target_user_id=None):
    from cya.routing.context import ROUTING_ALIAS
    from cya.routing.models import TroubleshootAccess

    rows = TroubleshootAccess.objects.using(ROUTING_ALIAS).filter(
        agency_id=agency_id, scope_kind=TroubleshootAccess.VIEW_AS, end__isnull=True
    )
    return [
        str(row.pk)
        for row in rows.only("id", "scope_ids")
        if target_user_id is None or [str(target_user_id)] == [str(v) for v in row.scope_ids]
    ]


def _recheck(agency_id, target_user_id=None):
    try:
        access_ids = _open_view_as(agency_id, target_user_id)
    except Exception as error:
        logger.error("view-as recheck lookup failed (%s)", type(error).__name__)
        return
    _send(access_ids, RECHECK)


def recheck_target(target_user_id):
    """After the agency transaction commits, recheck connections viewing as this user."""
    from cya.routing.context import selected

    selection = selected()
    if selection is None:
        return
    agency_id = selection.agency_id
    transaction.on_commit(lambda: _recheck(agency_id, target_user_id))


def recheck_agency(agency_id):
    """After the routing transaction commits, recheck every view-as connection of the agency."""
    from cya.routing.context import ROUTING_ALIAS

    transaction.on_commit(lambda: _recheck(str(agency_id)), using=ROUTING_ALIAS)
