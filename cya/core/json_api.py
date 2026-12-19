"""JSON command helpers shared by every module's HTTP API (issue #722).

They began in cya.checks.api, cya.deficiencies.api and cya.operations.api, which still
re-export them under their old names. Status codes, error codes and response bodies are the
record-check shape (contracts section 4) and are unchanged.
"""

import json
import logging
import uuid
from datetime import UTC

from django.db import DatabaseError
from django.http import JsonResponse

from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandDenied, OperationConflict, OutcomeUnknown, RetryLater
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.shell.navigation import roles_for
from tools.command_identity import human_operation_id

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 256 * 1024


class Rejected(Exception):
    def __init__(self, status, code, field_errors=()):
        super().__init__(code)
        self.status, self.code, self.field_errors = status, code, list(field_errors)


class ApiError(ValueError):
    """A rule was violated; the calling command rolls back whole.

    code is the stable wire code, status the HTTP status, path a safe schema path. Each module's
    own error class subclasses this one and keeps its own constructor.
    """

    def __init__(self, code, message, *, status=422, path=None):
        super().__init__(message)
        self.code, self.status, self.path = code, status, path


def reply(status, code, correlation_id, field_errors=()):
    return JsonResponse(
        {
            "status": "REJECTED",
            "code": code,
            "correlation_id": correlation_id,
            "field_errors": [{"path": path, "code": c} for path, c in field_errors],
        },
        status=status,
    )


def read_body(request):
    """At most MAX_BODY_BYTES, whatever the declared length claims."""
    try:
        declared = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        raise Rejected(400, "MALFORMED_REQUEST") from None
    if declared > MAX_BODY_BYTES:
        raise Rejected(413, "REQUEST_TOO_LARGE")
    raw = request.read(MAX_BODY_BYTES + 1)
    if len(raw) > MAX_BODY_BYTES:
        raise Rejected(413, "REQUEST_TOO_LARGE")
    return raw


def json_body(request, required, optional=frozenset()):
    if request.content_type != "application/json":
        raise Rejected(400, "MALFORMED_REQUEST")
    try:
        body = json.loads(read_body(request).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Rejected(400, "MALFORMED_REQUEST") from None
    if not isinstance(body, dict):
        raise Rejected(400, "MALFORMED_REQUEST")
    problems = [(name, "REQUIRED") for name in sorted(required) if name not in body]
    if set(body) - required - optional:
        problems.append(("$", "UNKNOWN_FIELD"))
    if problems:
        raise Rejected(400, "MALFORMED_REQUEST", problems)
    return body


def stamp(value):
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def operation(value, malformed=None):
    """`value` when it is a human operation id, else `malformed("operation_id")` is raised."""
    try:
        human_operation_id(value)
    except (TypeError, ValueError, AttributeError):
        if malformed is None:
            raise ApiError(
                "MALFORMED_REQUEST",
                "operation_id is invalid",
                status=400,
                path="operation_id",
            ) from None
        raise malformed("operation_id") from None
    return value


def reader(request, allowed):
    """(user, None, correlation id) for a permitted GET, else (None, the refusal, correlation id)."""
    correlation_id = str(uuid.uuid4())
    user = request.cya_user
    if user is None:
        return None, reply(401, "AUTHENTICATION_REQUIRED", correlation_id), correlation_id
    if not roles_for(user):
        return None, reply(403, "FORBIDDEN", correlation_id), correlation_id
    if set(request.GET) - allowed or any(len(request.GET.getlist(k)) > 1 for k in request.GET):
        refusal = reply(400, "MALFORMED_REQUEST", correlation_id, [("$", "INVALID_FIELDS")])
        return None, refusal, correlation_id
    return user, None, correlation_id


def run(request, label, call):
    """Common authentication, error mapping and replay handling for the three POST commands."""
    correlation_id = str(uuid.uuid4())
    user = request.cya_user
    if user is None:
        return reply(401, "AUTHENTICATION_REQUIRED", correlation_id)
    try:
        operation_id, result, acknowledge = call(user, correlation_id)
        if result.operation_reused:
            return reply(409, "OPERATION_REUSED", correlation_id, [("operation_id", "REUSED")])
        return JsonResponse(
            {
                "status": "COMMITTED",
                "operation_id": operation_id,
                "correlation_id": result.correlation_id,
                "result": acknowledge(result),
            },
            status=result.status,
        )
    except Rejected as error:
        return reply(error.status, error.code, correlation_id, error.field_errors)
    except ApiError as error:
        errors = [(error.path, error.code)] if error.path else []
        return reply(error.status, error.code, correlation_id, errors)
    except CommandDenied:
        return reply(403, "FORBIDDEN", correlation_id)
    except OperationConflict:
        return reply(409, "OPERATION_OWNED_BY_ANOTHER_ACTOR", correlation_id)
    except AuditPersistenceFailure:
        logger.error("%s not confirmed: audit unavailable", label)
        return reply(503, "AUDIT_UNAVAILABLE", correlation_id)
    except AuthorizationUnavailable:
        logger.error("%s not confirmed: authorization unavailable", label)
        return reply(503, "CONFIGURATION_UNAVAILABLE", correlation_id)
    except (RetryLater, OutcomeUnknown, DatabaseError):
        logger.error("%s not confirmed: retry with the same operation id", label)
        return reply(503, "RETRY_LATER", correlation_id)
