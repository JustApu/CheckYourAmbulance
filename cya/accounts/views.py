"""Sign-in, sign-out and sign-in status pages.

There is no password login and no other sign-in route (SPEC AUTH-5, OQ-13). Agency sign-in is
email-first (SPEC AUTH-7, issue #549): the page asks for a work email, and the address's domain
chooses where sign-in starts.
Pages are deliberately minimal; the application shell (issue 24 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/24)) styles them.
"""

import json
import logging
import time
import uuid
from datetime import UTC, datetime

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cya.accounts import returns, signin
from cya.accounts.middleware import SESSION_AUTH_TIME_KEY, SESSION_USER_KEY
from cya.accounts.oidc import authorization_url, google_config
from cya.accounts.ratelimit import limited
from cya.integrations import (
    IdentityProviderUnavailable,
    IdentityRejected,
    IntegrationNotConfigured,
    get_oidc_provider,
)
from cya.routing.middleware import (
    SESSION_AGENCY_KEY,
    AgencyUnavailable,
    agency_request,
    selection_for_agency,
)

logger = logging.getLogger(__name__)

# The sign-in transaction cookie must reach the callback, which arrives as a
# cross-site top-level navigation from Google, so it is SameSite=Lax (the
# session cookie itself is Strict). It is signed, HttpOnly, Secure, limited to
# /auth/, expires after 10 minutes, and is deleted when the callback runs. It also
# carries the page to return to after sign-in, when that page is safe (issue 52).
SIGNIN_COOKIE = "cya_signin"
SIGNIN_COOKIE_SALT = "cya.accounts.signin"
SIGNIN_COOKIE_MAX_AGE = 600
SIGNIN_COOKIE_PATH = "/auth/"
STATUS_PATH = "/auth/status/"

# Constant page fragments (no user data, so safe to mark as HTML).
UNAVAILABLE_HTML = mark_safe(
    '<div class="banner banner-error" role="alert">'
    '<span class="indicator-icon" aria-hidden="true">&#9888;</span>'
    "<p>Sign-in is not available right now. Try again later.</p></div>"
)
NOT_SIGNED_IN_HTML = mark_safe('<p><a href="/auth/login/">Sign in</a></p>')
SIGNED_OUT_HTML = mark_safe('<p><a href="/auth/login/">Sign in again</a></p>')


def _page(request, title, body, status=200, refresh_to=None):
    html = render_to_string(
        "shell/base.html",
        {"title": title, "body": body, "refresh_to": refresh_to},
        request=request,
    )
    response = HttpResponse(html, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _unavailable(request, correlation_id=None):
    body = UNAVAILABLE_HTML
    if correlation_id:
        body = format_html("{}<p>Reference: {}</p>", UNAVAILABLE_HTML, correlation_id)
    return _page(request, "Sign-in unavailable", body, status=503)


def _log_failure(what, exc, correlation_id):
    """Log a handled failure without its message or traceback.

    Exceptions from adapters, collaborators and the database have no
    sanitization contract: their text could hold tokens, credentials or
    profile data (SPEC 16.2). Only a fixed description, the exception class
    names (including any chained causes) and the correlation ID are logged.
    """
    names = []
    seen = set()
    while exc is not None and id(exc) not in seen and len(names) < 5:
        seen.add(id(exc))
        names.append(type(exc).__name__)
        exc = exc.__cause__ or exc.__context__
    logger.error("%s (%s); correlation id %s", what, " <- ".join(names), correlation_id)


def _sign_in_form(request, return_to, *, email="", error=None, status=200):
    """The email-first sign-in page (SPEC AUTH-7): one work-email field, no provider named.

    The field is an email username so the person's browser or password manager may offer it; the
    application itself remembers nothing (no cookie or storage holds the address).
    """
    described = ' aria-invalid="true" aria-describedby="signin-email-error"' if error else ""
    message = (
        format_html(
            '<p id="signin-email-error" class="field-error banner banner-error" role="alert">'
            '<span class="indicator-icon" aria-hidden="true">&#9888;</span>'
            "<span>Error: {}</span></p>",
            error,
        )
        if error
        else ""
    )
    next_field = (
        format_html('<input type="hidden" name="next" value="{}">', return_to) if return_to else ""
    )
    body = format_html(
        '<div class="sign-in-card">'
        '<form method="post" action="{}" class="form-fields sign-in-form" novalidate>'
        '<input type="hidden" name="csrfmiddlewaretoken" value="{}">{}'
        '<div class="sign-in-field"><label for="signin-email">Work email address</label>'
        '<input type="email" id="signin-email" name="email" value="{}" required '
        'autocomplete="username" inputmode="email" autocapitalize="none" spellcheck="false" '
        'maxlength="{}"{}>{}</div>'
        '<p class="sign-in-actions"><button type="submit" class="button primary">Continue</button>'
        "</p></form></div>",
        returns.SIGN_IN_PATH,
        get_token(request),
        next_field,
        email,
        signin.MAX_EMAIL_LENGTH,
        mark_safe(described),
        message,
    )
    return _page(request, "Sign in", body, status=status)


def _has_session(request):
    """A session from an earlier sign-in that has not yet expired (SPEC AUTH-7: skip the page).

    The sign-in page runs with no agency selected, so the user is not read here. The page asked
    for checks the session in full; if it is no longer valid, that page ends it and comes back
    here, which then shows the form: at most one extra hop, never a loop.
    """
    session = request.session
    auth_time = session.get(SESSION_AUTH_TIME_KEY)
    if not (session.get(SESSION_USER_KEY) and session.get(SESSION_AGENCY_KEY)):
        return False
    if not isinstance(auth_time, int):
        return False
    return 0 <= time.time() - auth_time <= settings.CYA_SESSION_MAX_AGE


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def sign_in(request):
    if request.method == "POST":
        return _start_sign_in(request)
    return _show_sign_in(request)


@limited("login_page")
def _show_sign_in(request):
    return_to = returns.safe_return_path(request.GET.get("next"))
    if _has_session(request):
        return HttpResponseRedirect(return_to or STATUS_PATH)
    try:
        google_config()
        signin.audit_sink()
    except IntegrationNotConfigured:
        return _unavailable(request)
    return _sign_in_form(request, return_to)


@limited("login")
def _start_sign_in(request):
    return_to = returns.safe_return_path(request.POST.get("next"))
    # A submitted address always starts a sign-in, even with a session: the person chose to sign
    # in (perhaps as someone else on a shared device), and the callback replaces the session.
    try:
        config = google_config()
        signin.audit_sink()  # refuse to start if refusals could not be audited
    except IntegrationNotConfigured:
        return _unavailable(request)
    typed = request.POST.get("email", "")
    email = signin.work_email(typed)
    if email is None:
        # Refused on the page, before any provider is contacted (AUTH-7).
        return _sign_in_form(
            request,
            return_to,
            email=typed[: signin.MAX_EMAIL_LENGTH] if isinstance(typed, str) else "",
            error="Enter your work email address, for example name@youragency.org.",
            status=400,
        )
    # The address only chooses where sign-in starts; it is not kept anywhere and never trusted.
    try:
        start = signin.sign_in_start(signin.email_domain(email))
    except DatabaseError as exc:
        # The routing database could not be read: the same answer for every domain.
        correlation_id = str(uuid.uuid4())
        _log_failure("sign-in could not find the agency", exc, correlation_id)
        return _unavailable(request, correlation_id)
    transaction = signin.start_transaction()
    stored = transaction.as_dict()
    if return_to is not None:
        stored["return_to"] = return_to
    response = HttpResponseRedirect(
        authorization_url(
            config,
            state=transaction.state,
            nonce=transaction.nonce,
            code_challenge=transaction.code_challenge,
            login_hint=email,
            hosted_domain=start.hosted_domain,
        )
    )
    response.set_signed_cookie(
        SIGNIN_COOKIE,
        json.dumps(stored),
        salt=SIGNIN_COOKIE_SALT,
        max_age=SIGNIN_COOKIE_MAX_AGE,
        path=SIGNIN_COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="Lax",
    )
    return response


def _stored_transaction(request):
    """The signed transaction cookie's contents, or None if it is missing, expired or altered."""
    raw = request.get_signed_cookie(
        SIGNIN_COOKIE, default=None, salt=SIGNIN_COOKIE_SALT, max_age=SIGNIN_COOKIE_MAX_AGE
    )
    try:
        return json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return None


def _return_path(stored):
    """Where to go after this transaction's sign-in; checked again, never trusted as stored."""
    value = stored.get("return_to") if isinstance(stored, dict) else None
    return returns.safe_return_path(value) or STATUS_PATH


@never_cache
@limited("callback")
@require_GET
def callback(request):
    correlation_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    response = _callback_response(request, correlation_id, now)
    # Every exit, including failures, retires the one-time transaction cookie.
    response.delete_cookie(SIGNIN_COOKIE, path=SIGNIN_COOKIE_PATH, samesite="Lax")
    return response


def _callback_response(request, correlation_id, now):
    """Run the sign-in command and map every outcome to a safe page; never raises."""
    stored = _stored_transaction(request)
    attempt = signin.SignInAttempt()
    try:
        transaction = signin.SignInTransaction.from_dict(stored)
        config = google_config()
        user = signin.complete_sign_in(
            request.GET,
            transaction,
            provider=get_oidc_provider(),
            config=config,
            correlation_id=correlation_id,
            now=now,
            attempt=attempt,
        )
    except (signin.SignInRefused, IdentityRejected) as exc:
        reason = signin.refusal_reason(exc)
        if not _audit(attempt, "REFUSED", reason, correlation_id, now):
            # A refusal that cannot be audited is not reported as one.
            return _unavailable(request, correlation_id)
        if reason == signin.SERVICE_ENDED:
            return _page(
                request,
                "Sign-in refused",
                format_html(
                    '<div class="banner banner-error" role="alert">'
                    '<span class="indicator-icon" aria-hidden="true">&#9888;</span><div>'
                    "<p>This agency's service has ended.</p><p>Reference: {} ({})</p>"
                    "</div></div>",
                    reason,
                    correlation_id,
                ),
                status=403,
            )
        return _page(
            request,
            "Sign-in refused",
            format_html(
                '<div class="banner banner-error" role="alert">'
                '<span class="indicator-icon" aria-hidden="true">&#9888;</span><div>'
                "<p>This account cannot sign in. Use your organization Google Workspace "
                "account, or ask an administrator.</p><p>Reference: {} ({})</p>"
                "</div></div>",
                reason,
                correlation_id,
            ),
            status=403,
        )
    except AgencyUnavailable:
        _audit(attempt, "FAILED", "agency_unavailable", correlation_id, now)
        return _unavailable(request, correlation_id)
    except IdentityProviderUnavailable:
        _audit(attempt, "FAILED", "provider_unavailable", correlation_id, now)
        return _unavailable(request, correlation_id)
    except IntegrationNotConfigured:
        _audit(attempt, "FAILED", "not_configured", correlation_id, now)
        return _unavailable(request, correlation_id)
    except Exception as exc:
        # Collaborator or storage failure (role grant, audit, database). The
        # sign-in transaction has rolled back; record the failure separately.
        _log_failure("sign-in failed", exc, correlation_id)
        _audit(attempt, "FAILED", "internal_error", correlation_id, now)
        return _unavailable(request, correlation_id)
    # Start an empty session under a new key: nothing from an earlier session
    # (possibly another person on a shared device) carries over. The session names the agency
    # whose verified domain the identity matched, and every later request selects it (TEN-4).
    request.session.flush()
    request.session[SESSION_AGENCY_KEY] = str(attempt.agency.pk)
    request.session[SESSION_USER_KEY] = str(user.id)
    request.session[SESSION_AUTH_TIME_KEY] = int(now.timestamp())
    # A redirect would inherit the cross-site context of Google's redirect,
    # and the SameSite=Strict session cookie would not be sent with it.
    # A page that refreshes to our own URL starts a same-site navigation: to the
    # page that asked for sign-in when it is safe, otherwise the status page.
    target = _return_path(stored)
    return _page(
        request,
        "Signed in",
        format_html('<p><a href="{}">Continue</a></p>', target),
        refresh_to=target,
    )


def _audit(attempt, outcome, reason, correlation_id, now):
    """Record a refusal or failure outside any business transaction (SPEC TEN-5).

    Once the agency's organization was read, it goes to that agency's audit log, in the agency's
    selection. Before that (a bad response or token, a domain that is not verified, an agency that
    is unavailable), while the agency is offboarding (its database is read-only, TEN-14), or if
    the agency's log cannot take it, it goes to the routing audit log.
    Returns False (and logs) if neither can record it.
    """
    if attempt.organization_id is not None:
        try:
            if _audit_in_agency(attempt, outcome, reason, correlation_id, now):
                return True
        except Exception as exc:
            _log_failure(f"could not audit sign-in {reason} in the agency", exc, correlation_id)
    try:
        signin.record_routing_attempt(
            reason, outcome=outcome, correlation_id=correlation_id, attempt=attempt
        )
    except Exception as exc:
        _log_failure(f"could not audit sign-in {reason}", exc, correlation_id)
        return False
    return True


def _audit_in_agency(attempt, outcome, reason, correlation_id, now):
    recorder = signin.record_refusal if outcome == "REFUSED" else signin.record_failure
    selection = selection_for_agency(attempt.agency, allow_offboarding=True)
    if selection is None:
        raise AgencyUnavailable("agency no longer qualifies")
    if selection.offboarding_id is not None:
        # The agency's database is read-only while it is offboarding (TEN-14): the routing audit
        # log records the refusal.
        return False
    with agency_request(selection):
        recorder(
            reason,
            correlation_id=correlation_id,
            now=now,
            organization_id=attempt.organization_id,
        )
    return True


@never_cache
@require_GET
def status(request):
    user = request.cya_user
    if user is None:
        return _page(request, "Not signed in", NOT_SIGNED_IN_HTML)
    return _page(
        request,
        "Signed in",
        format_html("<p>{} ({})</p>", user.display_name or user.email, user.email),
    )


@never_cache
@require_POST
def sign_out(request):
    user = request.cya_user
    # Signing out only removes access, so the session always ends, even if
    # the audit record cannot be written; that case is reported as a 503.
    request.session.flush()
    request.cya_user = None  # the confirmation page must not look signed in
    if user is None:
        return _page(request, "Signed out", SIGNED_OUT_HTML)
    correlation_id = str(uuid.uuid4())
    event = signin.AuthAuditEvent(
        action="SIGN_OUT",
        outcome="SUCCEEDED",
        reason_code="",
        organization_id=str(user.organization_id),
        user_id=str(user.id),
        correlation_id=correlation_id,
        recorded_at=datetime.now(UTC),
    )
    offboarding_id = getattr(request, "cya_offboarding_id", None)
    try:
        if offboarding_id is None:
            signin.record(event)
        else:
            # The agency's database is read-only while it is offboarding (TEN-14).
            signin.record_offboarding(
                event, agency_id=request.cya_agency_id, offboarding_id=offboarding_id
            )
    except Exception as exc:
        _log_failure("could not audit sign-out", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return _page(request, "Signed out", SIGNED_OUT_HTML)
