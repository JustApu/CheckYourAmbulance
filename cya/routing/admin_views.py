"""Separate system-administrator sign-in pages (SPEC TEN-8, issue #366)."""

import hmac
import json
import logging
import uuid
from datetime import UTC, datetime

from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts import signin
from cya.accounts.fields import new_id
from cya.accounts.oidc import authorization_url
from cya.accounts.ratelimit import limited
from cya.integrations import (
    IdentityProviderUnavailable,
    IdentityRejected,
    get_system_admin_oidc_provider,
)
from cya.routing import admin_lifecycle, admin_signin, troubleshoot
from cya.routing.admin_middleware import SESSION_ADMIN_AUTH_TIME_KEY, SESSION_ADMIN_ID_KEY
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import SystemAdministrator

logger = logging.getLogger(__name__)
COOKIE_NAME = "cya_system_admin_signin"
COOKIE_SALT = "cya.routing.system_admin.signin"
COOKIE_MAX_AGE = 600
COOKIE_PATH = "/system-admin/"


def _page(request, title, body, *, status=200, refresh_to=None):
    response = HttpResponse(
        render_to_string(
            "shell/base.html",
            {"title": title, "body": body, "refresh_to": refresh_to},
            request=request,
        ),
        status=status,
    )
    response["Cache-Control"] = "no-store"
    return response


def _message(request, title, lines, *, reference=None, link=None, status=200, refresh_to=None):
    """A console result page from routing/message.html: paragraphs, a reference, a link (#438)."""
    body = render_to_string(
        "routing/message.html", {"lines": lines, "reference": reference, "link": link}
    )
    return _page(request, title, body, status=status, refresh_to=refresh_to)


REFUSED = "This account is not authorized for system-administrator access."


def _stored_transaction(request):
    raw = request.get_signed_cookie(
        COOKIE_NAME, default=None, salt=COOKIE_SALT, max_age=COOKIE_MAX_AGE
    )
    try:
        value = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _transaction_ids(stored):
    operation_id = stored.get("operation_id") if isinstance(stored, dict) else None
    correlation_id = stored.get("correlation_id") if isinstance(stored, dict) else None
    return (
        operation_id if _canonical_uuid(operation_id) else new_id(),
        correlation_id if _canonical_uuid(correlation_id) else new_id(),
    )


def _canonical_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


@never_cache
@limited("login")
@require_GET
def sign_in(request):
    try:
        config = admin_signin.system_admin_google_config()
        get_system_admin_oidc_provider()  # fail closed before starting an unusable flow
    except Exception as exc:
        correlation_id = new_id()
        _log_failure("system sign-in not configured", exc, correlation_id)
        return _unavailable(request, correlation_id)
    sign_in = signin.start_transaction()
    stored = sign_in.as_dict()
    stored["operation_id"] = new_id()
    stored["correlation_id"] = new_id()
    response = HttpResponseRedirect(
        authorization_url(
            config,
            state=sign_in.state,
            nonce=sign_in.nonce,
            code_challenge=sign_in.code_challenge,
        )
    )
    response.set_signed_cookie(
        COOKIE_NAME,
        json.dumps(stored),
        salt=COOKIE_SALT,
        max_age=COOKIE_MAX_AGE,
        path=COOKIE_PATH,
        secure=True,
        httponly=True,
        samesite="Lax",
    )
    return response


@never_cache
@limited("callback")
@require_GET
def callback(request):
    stored = _stored_transaction(request)
    operation_id, correlation_id = _transaction_ids(stored)
    try:
        sign_in = signin.SignInTransaction.from_dict(stored)
        config = admin_signin.system_admin_google_config()
        provider = get_system_admin_oidc_provider()
        if request.GET.get("error"):
            raise IdentityRejected("provider_error")
        state = request.GET.get("state")
        if not isinstance(state, str) or not hmac.compare_digest(
            state.encode(), sign_in.state.encode()
        ):
            raise IdentityRejected("state_mismatch")
        code = request.GET.get("code")
        if not isinstance(code, str) or not code or len(code) > signin.MAX_CODE_LENGTH:
            raise IdentityRejected("missing_code")
        id_token = provider.exchange_code(
            code=code, redirect_uri=config.redirect_uri, code_verifier=sign_in.code_verifier
        )
        identity = admin_signin.verify_identity(
            id_token, nonce=sign_in.nonce, key_provider=provider
        )
        administrator = admin_signin.bind_or_find(
            identity, operation_id=operation_id, correlation_id=correlation_id
        )
    except admin_signin.SystemAdminSignInRefused:
        response = _message(
            request, "System sign-in refused", [REFUSED], reference=correlation_id, status=403
        )
    except (IdentityRejected, signin.SignInRefused) as exc:
        try:
            admin_signin.record_signin_attempt(
                getattr(exc, "reason", "SIGN_IN_REFUSED"),
                operation_id=operation_id,
                correlation_id=correlation_id,
            )
        except Exception as audit_error:
            _log_failure("could not audit refused system sign-in", audit_error, correlation_id)
            response = _unavailable(request, correlation_id)
        else:
            response = _message(
                request, "System sign-in refused", [REFUSED], reference=correlation_id, status=403
            )
    except (IdentityProviderUnavailable, RuntimeError) as exc:
        _audit_failure("SYSTEM_ADMIN_PROVIDER_UNAVAILABLE", operation_id, correlation_id)
        _log_failure("system sign-in unavailable", exc, correlation_id)
        response = _unavailable(request, correlation_id)
    except Exception as exc:
        _audit_failure("SYSTEM_ADMIN_INTERNAL_ERROR", operation_id, correlation_id)
        _log_failure("system sign-in failed", exc, correlation_id)
        response = _unavailable(request, correlation_id)
    else:
        # Re-key the signed-cookie session and replace its identity with the admin identity.
        request.cya_drop_agency_identity = True
        request.session.flush()
        request.session[SESSION_ADMIN_ID_KEY] = str(administrator.pk)
        request.session[SESSION_ADMIN_AUTH_TIME_KEY] = int(datetime.now(UTC).timestamp())
        response = _message(
            request,
            "Signed in",
            [],
            link={"href": "/system-admin/", "text": "Continue"},
            refresh_to="/system-admin/",
        )
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, samesite="Lax")
    return response


def _audit_failure(reason, operation_id, correlation_id):
    try:
        admin_signin.record_signin_attempt(
            reason,
            outcome="FAILED",
            operation_id=operation_id,
            correlation_id=correlation_id,
        )
    except Exception as exc:
        _log_failure("could not audit system sign-in failure", exc, correlation_id)


def _log_failure(message, exc, correlation_id):
    logger.error("%s (%s); correlation id %s", message, type(exc).__name__, correlation_id)


def _unavailable(request, correlation_id):
    return _message(
        request,
        "System sign-in unavailable",
        ["System-administrator sign-in is not available right now."],
        reference=correlation_id,
        status=503,
    )


@never_cache
@require_GET
def home(request):
    return _home(request)


# Confirmations after a change (#438): the redirect names one of these, never free text.
HOME_SAVED = {
    "added": "Invitation added. It is bound when they first sign in.",
    "deactivated": "System administrator deactivated.",
}
# Refusals in words (#472): the page never shows a refusal code.
HOME_ERRORS = {
    "cannot_deactivate_last_system_admin": (
        "The last active system administrator can't be deactivated. Add another system "
        "administrator first."
    ),
    "invalid_email": "Enter a valid email address.",
    "invalid_operation": "The form expired. Try again.",
    "operation_id_conflict": "The form was used for a different change. Try again.",
    "system_admin_operation_inconsistent": "The form was used for a different change. Try again.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "system_admin_change_busy": "Another system-administrator change is in progress. Try again.",
    "system_admin_domain_not_configured": (
        "System-administrator sign-in has no Google Workspace domain configured."
    ),
    "system_admin_email_exists": "That email is already a system administrator.",
    "system_admin_inactive": "That system administrator is already inactive.",
    "system_admin_not_found": "That system administrator was not found.",
    "wrong_system_admin_domain": (
        "The email must be on the system administrators' Google Workspace domain."
    ),
}
HOME_REFUSED = "The requested change was refused."


def _home(request, *, error="", status=200):
    try:
        administrators = list(SystemAdministrator.objects.using(ROUTING_ALIAS).order_by("email"))
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("system-administrator list unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    rows = [
        {
            "id": str(row.pk),
            "email": row.email,
            "active": row.active,
            "operation_id": new_id(),
        }
        for row in administrators
    ]
    body = render_to_string(
        "routing/system_admin_home.html",
        {
            "administrator": request.cya_system_admin,
            "administrators": rows,
            # The service refuses deactivating the last active one; don't offer it (#472).
            "can_deactivate": sum(row["active"] for row in rows) > 1,
            "operation_id": new_id(),
            "new_administrator_id": new_id(),
            "error": HOME_ERRORS.get(error, HOME_REFUSED) if error else "",
            "saved": "" if error else HOME_SAVED.get(request.GET.get("saved", ""), ""),
        },
        request=request,
    )
    return _page(request, "System administration", mark_safe(body), status=status)


@never_cache
@require_POST
def add_administrator(request):
    operation_id = request.POST.get("operation_id")
    administrator_id = request.POST.get("administrator_id")
    if not _canonical_uuid(operation_id) or not _canonical_uuid(administrator_id):
        return _home(request, error="invalid_operation", status=400)
    try:
        admin_lifecycle.add_system_administrator(
            request.POST.get("email"),
            actor_id=request.cya_system_admin.pk,
            operation_id=operation_id,
            administrator_id=administrator_id,
        )
    except admin_lifecycle.AdminLifecycleRefused as exc:
        return _home(request, error=exc.args[0], status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("system-administrator add unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect("/system-admin/?saved=added")


@never_cache
@require_POST
def deactivate_administrator(request, administrator_id):
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(operation_id) or not _canonical_uuid(administrator_id):
        return _home(request, error="invalid_operation", status=400)
    try:
        admin_lifecycle.deactivate_system_administrator(
            administrator_id,
            actor_id=request.cya_system_admin.pk,
            operation_id=operation_id,
        )
    except admin_lifecycle.AdminLifecycleRefused as exc:
        return _home(request, error=exc.args[0], status=409)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("system-administrator deactivation unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect("/system-admin/?saved=deactivated")


@never_cache
@require_POST
def sign_out(request):
    administrator = getattr(request, "cya_system_admin", None)
    correlation_id = new_id()
    audit_failed = False
    if administrator is not None:
        try:
            admin_signin.record_successful_authentication(
                administrator.pk,
                action="SYSTEM_ADMIN_SIGN_OUT",
                correlation_id=correlation_id,
            )
        except Exception as exc:
            _log_failure("could not audit system-administrator sign-out", exc, correlation_id)
            audit_failed = True
        try:
            # TEN-15: signing out ends the administrator's open view-as access.
            troubleshoot.end_at_sign_out(administrator.pk)
        except Exception as exc:
            _log_failure("could not end view-as access at sign-out", exc, correlation_id)
            audit_failed = True
    request.session.pop(SESSION_ADMIN_ID_KEY, None)
    request.session.pop(SESSION_ADMIN_AUTH_TIME_KEY, None)
    if audit_failed:
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect("/system-admin/sign-in/")
