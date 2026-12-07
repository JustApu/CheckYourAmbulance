"""Read-only access for an offboarding agency's Administrators (SPEC TEN-14, issue #335 part B).

While an agency is offboarding, AgencyMiddleware selects it with a read-only agency connection
that screens each statement (cya.routing.middleware.agency_request). Two middlewares then apply
TEN-14's access rules:

- OffboardingMiddleware runs after CurrentUserMiddleware, so it knows the signed-in user. A user
  who does not hold the Administrator role has their session ended and is refused. An
  Administrator's request runs inside a read-only frame (cya.view_as.context, the same layers as
  view as a user, TEN-15): GET and HEAD only, only routes marked readable while offboarding, a
  read-only session, and every effect guard (email, notifications, the relay, outbound calls,
  file writes). Unlike view-as, downloads are allowed: exports are how the agency takes its
  records. Signing out is not framed, but its connection is read-only too: the sign-out, like
  the sign-in, is recorded in the routing audit log (cya.accounts.signin.record_offboarding).
- OffboardingAuditMiddleware runs before AgencyMiddleware. It records the frame's refusals in the
  routing audit log, each as a denied action of the Administrator (actor AGENCY_USER), once the
  agency lease has ended, as ViewAsMiddleware does for view-as. A refusal that cannot be recorded
  makes the page a 503.
"""

from django.http import HttpResponse

from cya.view_as.context import OffboardingContext, audit_pending_refusals, bind
from cya.view_as.middleware import read_only_response
from cya.view_as.routes import route_is_readable_while_offboarding

ENDED_TEXT = "This agency's service has ended."
REFUSED_TEXT = "This agency's service has ended. Its records can be read but not changed."
UNAVAILABLE_TEXT = "The agency's records are unavailable. Try again shortly."
FRAMES_ATTRIBUTE = "cya_offboarding_frames"


def _text(text, status):
    return HttpResponse(text, status=status, content_type="text/plain; charset=utf-8")


def is_administrator(user):
    """True if the user currently holds the Administrator role in their agency."""
    from cya.authorization.persistence import current_role_codes

    return "ADMINISTRATOR" in current_role_codes(user)


class OffboardingAuditMiddleware:
    """Record an offboarding request's refusals after the agency lease has ended."""

    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        frames = []
        setattr(request, FRAMES_ATTRIBUTE, frames)
        response = self.get_response(request)
        for frame in frames:
            audit_pending_refusals(frame)
            if frame.audit_failed:
                return _text(UNAVAILABLE_TEXT, 503)
            if frame.denied and response.status_code != 403:
                return _text(REFUSED_TEXT, 403)
        return response


class OffboardingMiddleware:
    """Admit only an offboarding agency's Administrators, and only read-only."""

    sync_capable = True
    async_capable = False

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from cya.routing.middleware import SIGN_OUT_PATH

        offboarding_id = getattr(request, "cya_offboarding_id", None)
        if offboarding_id is None:
            return self.get_response(request)
        if request.path_info == SIGN_OUT_PATH and request.method == "POST":
            return self.get_response(request)
        user = getattr(request, "cya_user", None)
        if user is None:
            # Not signed in: pages only send the visitor to sign-in, where only an Administrator
            # is admitted (cya.accounts.signin). Nothing else is accepted.
            if request.method not in {"GET", "HEAD"}:
                return _text(ENDED_TEXT, 403)
            return self.get_response(request)
        if not is_administrator(user):
            # TEN-14: every other session of the agency ends.
            request.session.flush()
            request.cya_user = None
            return _text(ENDED_TEXT, 403)
        frames = getattr(request, FRAMES_ATTRIBUTE, None)
        if frames is None:
            # Without the audit middleware a refusal could not be recorded: fail closed.
            return _text(UNAVAILABLE_TEXT, 503)
        context = OffboardingContext(str(user.pk), str(request.cya_agency_id), offboarding_id)
        with bind(context, request=request) as frame:
            frames.append(frame)
            return read_only_response(
                request,
                frame,
                self.get_response,
                readable=route_is_readable_while_offboarding,
                allow_downloads=True,
                refused_text=REFUSED_TEXT,
                unavailable_text=UNAVAILABLE_TEXT,
                audit=False,
            )
