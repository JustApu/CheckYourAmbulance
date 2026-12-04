"""System-administrator Workspace identity binding and sign-in (SPEC TEN-8)."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from cya.accounts.fields import new_id
from cya.accounts.google import GoogleIdTokenVerifier
from cya.accounts.oidc import LOCAL_DEV_PREFIXES, GoogleConfig
from cya.integrations import IdentityRejected
from cya.routing.audit import RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import SystemAdministrator


class SystemAdminSignInRefused(Exception):
    """An administrator sign-in attempt that was durably refused."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def system_admin_domain():
    domain = getattr(settings, "CYA_SYSTEM_ADMIN_DOMAIN", "")
    if not isinstance(domain, str):
        return ""
    return domain.strip().rstrip(".").lower()


def system_admin_google_config():
    values = {
        "client_id": getattr(settings, "CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID", ""),
        "client_secret": getattr(settings, "CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET", ""),
        "hosted_domain": system_admin_domain(),
        "redirect_uri": getattr(settings, "CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI", ""),
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise RuntimeError("system-administrator sign-in is not configured")
    uri = values["redirect_uri"]
    if not (uri.startswith("https://") or uri.startswith(LOCAL_DEV_PREFIXES)):
        raise RuntimeError("system-administrator callback URI must use HTTPS")
    try:
        validate_email(f"operator@{values['hosted_domain']}")
    except ValidationError:
        raise RuntimeError("system-administrator domain is invalid") from None
    return GoogleConfig(**values)


def system_admin_google_provider():
    """Settings factory for the system-administrator OIDC adapter."""
    from cya.accounts.oidc import GoogleOidcProvider

    return GoogleOidcProvider(system_admin_google_config())


def verify_identity(id_token, *, nonce, key_provider, now=None):
    """Verify Google claims for the separately configured system-administrator domain."""
    domain = system_admin_domain()
    if not domain:
        raise RuntimeError("system-administrator Workspace domain is not configured")
    client_id = getattr(settings, "CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID", "")
    if not client_id:
        raise RuntimeError("system-administrator Google client id is not configured")
    identity = GoogleIdTokenVerifier(client_id, domain, key_provider).verify(
        id_token, nonce=nonce, now=now
    )
    email = identity.email.strip()
    local, separator, email_domain = email.rpartition("@")
    try:
        validate_email(email)
    except ValidationError:
        raise IdentityRejected("invalid_email") from None
    if not separator or not local or email_domain.lower() != domain:
        raise IdentityRejected("wrong_email_domain")
    # Store one canonical form so the case-sensitive routing database uniqueness check
    # implements case-insensitive email matching for this Workspace domain.
    return identity.__class__(
        issuer=identity.issuer,
        subject=identity.subject,
        email=email.lower(),
        display_name=identity.display_name,
        hosted_domain=identity.hosted_domain,
    )


def _record_refusal(reason, *, operation_id, correlation_id, target=None):
    code = reason.upper()
    if not code.replace("_", "").isalnum():
        code = "SIGN_IN_REFUSED"
    record_signin_attempt(
        code,
        outcome="DENIED",
        operation_id=operation_id,
        correlation_id=correlation_id,
        target=target,
    )


def record_signin_attempt(reason, *, outcome="DENIED", operation_id, correlation_id, target=None):
    if outcome not in {"DENIED", "FAILED"}:
        raise ValueError("sign-in attempt outcome must be DENIED or FAILED")
    code = reason.upper()
    if len(code) > 100 or not code.replace("_", "").isalnum():
        code = "SIGN_IN_FAILED"
    with transaction.atomic(using=ROUTING_ALIAS):
        return record_change(
            operation_id=operation_id,
            actor=RoutingActor.anonymous(),
            action="SYSTEM_ADMIN_SIGN_IN",
            target=target,
            prior=None,
            new={"reason": code},
            outcome=outcome,
            reason_code=code,
            correlation_id=correlation_id,
        )


def record_successful_authentication(administrator_id, *, action, correlation_id):
    if action not in {"SYSTEM_ADMIN_SIGN_IN", "SYSTEM_ADMIN_SIGN_OUT"}:
        raise ValueError("unknown system-administrator authentication action")
    with transaction.atomic(using=ROUTING_ALIAS):
        return record_change(
            operation_id=new_id(),
            actor=RoutingActor.system_admin(str(administrator_id)),
            action=action,
            target=("system_admin", str(administrator_id)),
            prior=None,
            new={"authenticated": action == "SYSTEM_ADMIN_SIGN_IN"},
            outcome="SUCCEEDED",
            correlation_id=correlation_id,
        )


def record_request_refusal(reason, *, administrator_id=None):
    """Audit a previously authenticated administrator whose request is now refused."""
    code = reason.upper()
    if len(code) > 100 or not code.replace("_", "").isalnum():
        code = "ADMIN_REQUEST_REFUSED"
    target = ("system_admin", administrator_id) if administrator_id else None
    with transaction.atomic(using=ROUTING_ALIAS):
        return record_change(
            operation_id=new_id(),
            actor=RoutingActor.anonymous(),
            action="SYSTEM_ADMIN_REQUEST",
            target=target,
            prior=None,
            new={"reason": code},
            outcome="DENIED",
            reason_code=code,
            correlation_id=new_id(),
        )


def bind_or_find(identity, *, operation_id=None, correlation_id=None):
    """Return the active invited administrator, binding email once when needed.

    All lookup and binding work happens in the routing transaction. Locking the email row
    serializes the first bind; later sign-ins use issuer and subject as the identity key.
    """
    operation_id = operation_id or new_id()
    correlation_id = correlation_id or new_id()
    refusal = None
    administrator = None
    refusal_target = None
    with transaction.atomic(using=ROUTING_ALIAS):
        manager = SystemAdministrator.objects.using(ROUTING_ALIAS)
        administrator = (
            manager.select_for_update()
            .filter(issuer=identity.issuer, subject=identity.subject)
            .first()
        )
        if administrator is None:
            candidate = manager.select_for_update().filter(email=identity.email).first()
            if candidate is None:
                refusal = "administrator_not_invited"
            else:
                refusal_target = ("system_admin", str(candidate.pk))
                if candidate.issuer is not None and (
                    candidate.issuer != identity.issuer or candidate.subject != identity.subject
                ):
                    # An email address can identify an unbound invitation once only. A bound
                    # administrator is found above by issuer and subject, never by email.
                    refusal = "identity_mismatch"
                elif not candidate.active:
                    refusal = "administrator_inactive"
                elif candidate.issuer == identity.issuer and candidate.subject == identity.subject:
                    # Another callback may have completed the first bind while this one waited
                    # for the email row lock.
                    administrator = candidate
                else:
                    prior = {"email": candidate.email, "issuer": None, "subject": None}
                    new = {
                        "email": candidate.email,
                        "issuer": identity.issuer,
                        "subject": identity.subject,
                    }

                    def bind():
                        candidate.issuer = identity.issuer
                        candidate.subject = identity.subject
                        candidate.save(update_fields=("issuer", "subject"), using=ROUTING_ALIAS)

                    record_change(
                        operation_id=operation_id,
                        actor=RoutingActor.system_admin(str(candidate.pk)),
                        action="SYSTEM_ADMIN_BOUND",
                        target=("system_admin", str(candidate.pk)),
                        prior=prior,
                        new=new,
                        apply=bind,
                        correlation_id=correlation_id,
                    )
                    administrator = manager.get(pk=candidate.pk)
        elif not administrator.active:
            refusal = "administrator_inactive"
            refusal_target = ("system_admin", str(administrator.pk))

        if refusal is not None:
            _record_refusal(
                refusal,
                operation_id=operation_id,
                correlation_id=correlation_id,
                target=refusal_target,
            )
        else:
            record_successful_authentication(
                administrator.pk,
                action="SYSTEM_ADMIN_SIGN_IN",
                correlation_id=correlation_id,
            )

    if refusal is not None:
        raise SystemAdminSignInRefused(refusal)
    return administrator
