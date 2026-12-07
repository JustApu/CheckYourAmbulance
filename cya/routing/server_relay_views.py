"""Server mail: the server relay and operations-alert recipients (SPEC 13.0.0 DEP-13; #445).

A system-administration console page (request.cya_system_admin is the active administrator,
checked on each request by cya.routing.admin_middleware). Every action is a POST with CSRF and an
operation id. Nothing is shown or changed during troubleshooting access (TEN-8, TEN-15): not
inside a view-as request, and not while the administrator has an access of either form open. The
password is write-only: the form never contains it, and leaving the field blank keeps it.
"""

import logging
from functools import wraps
from urllib.parse import urlencode

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.fields import new_id
from cya.notifications import relay as relay_rules
from cya.routing import server_relay, troubleshoot
from cya.routing.admin_views import _canonical_uuid, _log_failure, _page, _unavailable
from cya.view_as.context import current as current_view_as
from cya.view_as.context import refuse

logger = logging.getLogger(__name__)

TITLE = "Server mail"
FORM_FIELDS = ("host", "port", "tls_mode", "auth_mode", "username", "sender", "operator", "deputy")
ERRORS = {
    "invalid_operation": "The form expired. Try again.",
    "operation_id_conflict": "The form was already used for a different change. Try again.",
    "server_relay_busy": "Another change to the server relay is in progress. Try again.",
    "server_relay_changed": (
        "The server relay was changed since this page was shown. Review it and save again."
    ),
    "server_relay_not_set": "Save the server relay before sending a test email.",
    "system_admin_actor_inactive": "Your administrator account is not active.",
    "troubleshooting_access_open": (
        "Server mail is not available while you have troubleshooting access open. End it first."
    ),
}
TEST_RESULTS = {
    "SENT": "Test email sent to every operator and deputy address. Check that it arrived.",
    "CONNECT_FAILED": "The relay could not be reached. Check the host and port.",
    "TLS_FAILED": "The relay did not accept an encrypted connection. Check the TLS setting.",
    "AUTH_FAILED": "The relay refused the username or password.",
    "REJECTED": "The relay refused the message. Check the sender and recipient addresses, and "
    "that the relay allows this server.",
    "DEFERRED": "The relay refused the message for now (a temporary refusal). Try again in a few "
    "minutes.",
    "TIMEOUT": "The relay did not answer in time.",
    "KEY_MISSING": "The server cannot read the stored password. Check the mail relay key in the "
    "secrets file.",
    "UNKNOWN": "The test email could not be sent.",
    "CHANGED": "The server relay changed while the test was starting. Nothing was sent; try again.",
    "REPLAYED": "This test was already requested, so nothing more was sent. Check that it "
    "arrived, or send a new test.",
}


def _refused(request, code):
    return _page(
        request,
        TITLE,
        format_html("<h1>{}</h1><p>{}</p>", TITLE, ERRORS.get(code, code)),
        status=403,
    )


def console(view):
    """Refuse the page during troubleshooting access of either form, then run it.

    This early check is not the protection: _render reads the relay through
    server_relay.console_read, which checks again under the administrator's row lock.
    """

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if current_view_as() is not None:
            refuse("ROUTE_NOT_READABLE")
        try:
            access = troubleshoot.current_access(str(request.cya_system_admin.pk))
        except DatabaseError as exc:
            correlation_id = new_id()
            _log_failure("server mail unavailable", exc, correlation_id)
            return _unavailable(request, correlation_id)
        if access is not None:
            return _refused(request, "troubleshooting_access_open")
        return view(request, *args, **kwargs)

    return wrapped


def _form_from(relay):
    if relay is None:
        return {"tls_mode": "STARTTLS", "auth_mode": "PASSWORD", "port": "587"}
    return {
        "host": relay.host,
        "port": str(relay.port),
        "tls_mode": relay.tls_mode,
        "auth_mode": relay.auth_mode,
        "username": relay.username,
        "sender": relay.sender,
        "operator": "\n".join(relay.operator_addresses),
        "deputy": "\n".join(relay.deputy_addresses),
    }


def _render(request, *, status=200, errors=None, form=None, test_result=None):
    try:
        relay = server_relay.console_read(str(request.cya_system_admin.pk))
    except server_relay.ServerRelayRefused as refused:
        return _refused(request, refused.args[0])
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("server mail unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    body = render_to_string(
        "routing/server_mail.html",
        {
            "relay": relay,
            "password_set": bool(relay and relay.password_ciphertext),
            "revision": relay.revision if relay else 0,
            "form": form or _form_from(relay),
            "operation_id": new_id(),
            "test_operation_id": new_id(),
            "errors": errors or [],
            "saved": request.GET.get("saved") == "1",
            "test_result": test_result,
            "max_recipients": relay_rules.MAX_RECIPIENTS,
        },
        request=request,
    )
    return _page(request, TITLE, mark_safe(body), status=status)


@never_cache
@require_GET
@console
def home(request):
    return _render(request)


@never_cache
@require_POST
@console
def save(request):
    form = {key: request.POST.get(key, "") for key in FORM_FIELDS}
    operation_id = request.POST.get("operation_id")
    try:
        base_revision = int(request.POST.get("base_revision", ""))
    except ValueError:
        base_revision = None
    if not _canonical_uuid(operation_id) or base_revision is None:
        return _render(request, errors=[ERRORS["invalid_operation"]], form=form, status=400)
    password = request.POST.get("password", "")
    try:
        server_relay.set_server_relay(
            host=form["host"],
            port=form["port"],
            tls_mode=form["tls_mode"],
            auth_mode=form["auth_mode"],
            username=form["username"],
            password=password or None,
            sender=form["sender"],
            operator_addresses=form["operator"],
            deputy_addresses=form["deputy"],
            base_revision=base_revision,
            actor_id=str(request.cya_system_admin.pk),
            operation_id=operation_id,
        )
    except relay_rules.RelayError as error:
        return _render(request, errors=[str(error)], form=form, status=400)
    except server_relay.ServerRelayRefused as refused:
        code = refused.args[0]
        status = (
            403 if code in ("troubleshooting_access_open", "system_admin_actor_inactive") else 409
        )
        return _render(request, errors=[ERRORS.get(code, code)], form=form, status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("server relay could not be saved", exc, correlation_id)
        return _unavailable(request, correlation_id)
    return HttpResponseRedirect(reverse("system-admin-server-mail") + "?" + urlencode({"saved": 1}))


@never_cache
@require_POST
@console
def test(request):
    operation_id = request.POST.get("operation_id")
    if not _canonical_uuid(operation_id):
        return _render(request, errors=[ERRORS["invalid_operation"]], status=400)
    try:
        revision = server_relay.request_test(
            actor_id=str(request.cya_system_admin.pk), operation_id=operation_id
        )
        code = "REPLAYED" if revision is None else server_relay.send_test(revision)
    except server_relay.ServerRelayRefused as refused:
        code = refused.args[0]
        status = (
            403 if code in ("troubleshooting_access_open", "system_admin_actor_inactive") else 409
        )
        return _render(request, errors=[ERRORS.get(code, code)], status=status)
    except DatabaseError as exc:
        correlation_id = new_id()
        _log_failure("server relay test unavailable", exc, correlation_id)
        return _unavailable(request, correlation_id)
    logger.info("server relay test: %s", code)
    return _render(request, test_result={"ok": code == "SENT", "text": TEST_RESULTS[code]})
