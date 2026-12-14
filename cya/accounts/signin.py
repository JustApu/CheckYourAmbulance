"""Sign-in commands: start, complete (verify and provision), and audit.

Flow (OpenID Connect authorization code flow with PKCE):

1. start_transaction() creates a random state, nonce and PKCE verifier. The
   view keeps them in a short-lived signed cookie and redirects to Google.
2. complete_sign_in() checks the returned state, exchanges the code, verifies
   the ID token (cya.accounts.google), chooses the agency whose verified domain the
   identity has (SPEC TEN-5, issue #365), then finds, binds or enrolls the user in
   that agency's database (TEN-5, TEN-6, AUTH-6).

Two collaborators are injected through settings and fail closed when unset:
the initial role granter (issue 22 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/22) owns role grants; AUTH-6 "Crew only", formerly "EMT only") and
the audit sink (issue 23 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/23) owns durable audit). Successful sign-ins and
provisioning are audited inside the same transaction as the user write;
refusals are audited after that transaction has rolled back, so the refusal
record survives the rollback: in the agency's log once its organization was read,
otherwise in the routing audit log (record_routing_attempt).
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils.module_loading import import_string

from cya.accounts.google import ANY_WORKSPACE_DOMAIN, GoogleIdTokenVerifier
from cya.accounts.models import Organization, User
from cya.integrations import IdentityRejected, IntegrationNotConfigured
from cya.routing.domains import DomainChangeRefused, normalize_domain, verified_agency_for_domain
from cya.routing.models import Agency

MAX_CODE_LENGTH = 2048


class SignInRefused(Exception):
    """Sign-in was refused. args[0] is a short reason code safe to log and show."""

    @property
    def reason(self):
        return self.args[0]


@dataclass(frozen=True)
class SignInTransaction:
    state: str
    nonce: str
    code_verifier: str

    @property
    def code_challenge(self):
        digest = hashlib.sha256(self.code_verifier.encode("ascii")).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")

    def as_dict(self):
        return {"state": self.state, "nonce": self.nonce, "code_verifier": self.code_verifier}

    @classmethod
    def from_dict(cls, data):
        fields = ("state", "nonce", "code_verifier")
        if not isinstance(data, dict) or not all(
            isinstance(data.get(f), str) and data.get(f) for f in fields
        ):
            raise SignInRefused("signin_expired")
        return cls(*(data[f] for f in fields))


@dataclass(frozen=True)
class AuthAuditEvent:
    """What sign-in reports to the audit sink. Never contains tokens or codes.

    changes holds (field, prior value, new value) for USER_PROFILE_UPDATED, so
    the audit keeps the values an update replaced (SPEC AUD-3); it is empty
    for every other action.
    """

    action: str  # SIGN_IN, USER_PROVISIONED, USER_BOUND, USER_PROFILE_UPDATED, SIGN_OUT
    outcome: str  # SUCCEEDED, REFUSED, or FAILED (could not complete)
    reason_code: str
    organization_id: str | None
    user_id: str | None
    correlation_id: str
    recorded_at: datetime
    changes: tuple[tuple[str, str, str], ...] = ()


def start_transaction():
    return SignInTransaction(
        state=secrets.token_urlsafe(32),
        nonce=secrets.token_urlsafe(32),
        # RFC 7636: 43-128 characters; 64 random bytes encode to 86.
        code_verifier=secrets.token_urlsafe(64),
    )


def _setting_callable(name):
    path = getattr(settings, name, None)
    if not path:
        raise IntegrationNotConfigured(f"settings.{name} is not set.")
    return import_string(path)


def audit_sink():
    return _setting_callable("CYA_AUTH_AUDIT_SINK")


def record(event):
    audit_sink()(event)


def the_organization():
    """An agency database has exactly one organization (TEN-3); anything else fails closed."""
    organizations = list(Organization.objects.filter(active=True)[:2])
    if len(organizations) != 1:
        raise SignInRefused("organization_not_configured")
    return organizations[0]


@dataclass
class SignInAttempt:
    """What one callback learned on the way, so its refusal or failure is audited in the right
    place: the agency's audit log once the agency's organization was read, otherwise the routing
    audit log (SPEC TEN-5). complete_sign_in fills it in."""

    agency: object = None  # the routing Agency whose verified domain matched
    organization_id: str | None = None


def email_domain(email):
    """The email's domain in lower case, or None if the address has no usable domain."""
    if not isinstance(email, str):
        return None
    local, separator, domain = email.strip().rpartition("@")
    if not separator or not local or not domain:
        return None
    return domain.lower()


MAX_EMAIL_LENGTH = 254  # RFC 5321's limit on a forward path
GOOGLE = "google"


def work_email(value):
    """The typed address in normalized form (domain lower-cased, IDNA-encoded), or None if it is
    not a plausible email address (SPEC AUTH-7: refused on the page, no provider contacted).

    This only decides where sign-in starts. Whether the person may sign in is decided after the
    provider returns, from the verified identity alone (AUTH-3, TEN-5).
    """
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_EMAIL_LENGTH:
        return None
    try:
        validate_email(value)
    except ValidationError:
        return None
    local, _, domain = value.rpartition("@")
    try:
        domain = normalize_domain(domain)
    except DomainChangeRefused:
        return None
    if "." not in domain:
        return None
    return f"{local}@{domain}"


@dataclass(frozen=True)
class SignInStart:
    """Where an agency sign-in starts (SPEC AUTH-7): the provider and its hosted-domain hint."""

    provider: str
    hosted_domain: str


def sign_in_start(domain):
    """Find the agency whose verified domain this is and where its sign-in starts (SPEC AUTH-7).

    The server reads the routing database for the active (or offboarding, TEN-14) agency with
    this verified domain, and starts that agency's sign-in: Google Workspace, the only provider in
    this version, with the agency's domain as the hosted-domain hint. An address whose domain is
    no agency's is not revealed as such: it takes the same path, with its own domain as the hint,
    and is refused after the provider returns (TEN-5). The same single query runs for every
    domain, and a routing failure raises for every domain alike, so the response never tells a
    customer domain from another. A second provider (a separate amendment) is chosen here from
    the agency.
    """
    agency = verified_agency_for_domain(domain, include_offboarding=True)
    if agency is None:
        return SignInStart(provider=GOOGLE, hosted_domain=domain)
    return SignInStart(provider=GOOGLE, hosted_domain=normalize_domain(domain))


def agency_for_identity(identity):
    """The active (or offboarding) agency for a verified identity (SPEC TEN-5, TEN-14), or raise
    SignInRefused.

    Google's verified hosted-domain claim and the email's domain must both equal one verified
    domain of one active agency. The routing database decides; nothing is configured per
    deployment.
    """
    domain = email_domain(identity.email)
    if domain is None:
        raise SignInRefused("invalid_email")
    if domain != identity.hosted_domain.lower():
        raise SignInRefused("wrong_email_domain")
    agency = verified_agency_for_domain(domain, include_offboarding=True)
    if agency is None:
        raise SignInRefused("domain_not_verified")
    return agency


def complete_sign_in(params, sign_in, *, provider, config, correlation_id, now=None, attempt=None):
    """Verify the provider's response and return the signed-in User.

    The agency is chosen from the verified identity (agency_for_identity); the user is then found,
    bound or enrolled in that agency's database, under the same TEN-11 checks as a request.
    attempt (a SignInAttempt) records how far the callback got.

    Raises SignInRefused / IdentityRejected for refusals, and lets
    IdentityProviderUnavailable / IntegrationNotConfigured / AgencyUnavailable propagate.
    """
    from cya.routing.middleware import SelectionChanged

    attempt = attempt if attempt is not None else SignInAttempt()
    now = now or datetime.now(UTC)
    if params.get("error"):
        raise SignInRefused("provider_error")
    state = params.get("state")
    if not isinstance(state, str) or not hmac.compare_digest(
        state.encode(), sign_in.state.encode()
    ):
        raise SignInRefused("state_mismatch")
    code = params.get("code")
    if not isinstance(code, str) or not code or len(code) > MAX_CODE_LENGTH:
        raise SignInRefused("missing_code")
    id_token = provider.exchange_code(
        code=code, redirect_uri=config.redirect_uri, code_verifier=sign_in.code_verifier
    )
    verifier = GoogleIdTokenVerifier(config.client_id, ANY_WORKSPACE_DOMAIN, provider)
    identity = verifier.verify(id_token, nonce=sign_in.nonce, now=now)
    agency = agency_for_identity(identity)
    # If the agency's state changes between selecting it and taking the request lease (an
    # offboarding started, cancelled or dropped), it is selected once more from its routing row.
    for last_try in (False, True):
        try:
            return _sign_in_to_agency(identity, agency, attempt, correlation_id, now)
        except SelectionChanged:
            if last_try:
                raise
            agency = Agency.objects.filter(pk=agency.pk).first()
            if agency is None:
                raise SignInRefused("agency_not_configured") from None


def _sign_in_to_agency(identity, agency, attempt, correlation_id, now):
    from cya.routing.middleware import agency_request, selection_for_agency

    selection = selection_for_agency(agency, allow_offboarding=True)
    if selection is None:
        # An offboarding agency whose drop is due is refused like any agency that cannot be
        # selected (TEN-14, AC-44(6)), but with its own reason.
        if agency.state == agency.OFFBOARDING:
            raise SignInRefused(SERVICE_ENDED)
        raise SignInRefused("agency_not_configured")
    attempt.agency = agency
    offboarding = selection.offboarding_id is not None
    # While the agency is offboarding its connection is read-only (TEN-14): the sign-in is
    # recorded in the routing audit log instead. agency_request raises SelectionChanged before
    # the block if the agency's state changed since selection.
    with agency_request(selection):
        organization = the_organization()
        attempt.organization_id = str(organization.pk)
        if offboarding:
            return _find_offboarding_administrator(
                identity, organization, selection, correlation_id, now
            )
        try:
            return _find_or_provision(identity, organization, correlation_id, now)
        except IntegrityError:
            # A concurrent first sign-in for the same identity inserted or bound the row first;
            # this transaction rolled back completely, so re-reading is safe.
            return _find_or_provision(identity, organization, correlation_id, now)


def _find_offboarding_administrator(identity, organization, selection, correlation_id, now):
    """Sign-in while the agency is offboarding (SPEC TEN-14): only an active user already bound to
    this identity who holds the Administrator role. Nothing is written to the agency's database,
    which is reached read-only: no account is bound, enrolled or updated, and the sign-in is
    recorded in the routing audit log (record_offboarding). Everyone else is refused with
    SERVICE_ENDED, which the caller records in the routing audit log too."""
    from cya.view_as.offboarding import is_administrator

    if not organization.active:
        raise SignInRefused("organization_not_configured")
    user = User.objects.filter(
        organization=organization,
        idp_issuer=identity.issuer,
        idp_subject=identity.subject,
        active=True,
    ).first()
    if user is None or not is_administrator(user):
        raise SignInRefused(SERVICE_ENDED)
    record_offboarding(
        _event("SIGN_IN", "SUCCEEDED", "", organization, user, correlation_id, now),
        agency_id=selection.agency_id,
        offboarding_id=selection.offboarding_id,
    )
    return user


OFFBOARDING_ACTIONS = {"SIGN_IN": "OFFBOARDING_SIGN_IN", "SIGN_OUT": "OFFBOARDING_SIGN_OUT"}


def record_offboarding(event, *, agency_id, offboarding_id):
    """Record an offboarding agency's Administrator signing in or out (SPEC TEN-14).

    The agency's database is reached only read-only while the agency is offboarding, so the event
    goes to the routing audit log, with the Administrator as the actor (AGENCY_USER) and the
    offboarding as the target; its copy reaches the agency's own audit log through audit delivery
    (TEN-9) while the database exists.
    """
    from cya.accounts.fields import new_id
    from cya.routing.audit import RoutingActor, record_change
    from cya.routing.context import ROUTING_ALIAS

    if event.outcome != "SUCCEEDED":
        raise ValueError("only a completed sign-in or sign-out is recorded this way")
    with transaction.atomic(using=ROUTING_ALIAS):
        record_change(
            operation_id=new_id(),
            actor=RoutingActor.agency_user(event.user_id),
            action=OFFBOARDING_ACTIONS[event.action],
            target=("agency_offboarding", offboarding_id),
            prior=None,
            new={"offboarding_id": offboarding_id, "user_id": event.user_id},
            agency=agency_id,
            correlation_id=event.correlation_id,
        )


# The refusal reason while an agency is offboarding, for everyone but its Administrators, and
# for everyone once the drop is due (TEN-14).
SERVICE_ENDED = "agency_service_ended"


def _find_or_provision(identity, organization, correlation_id, now):
    granter = _setting_callable("CYA_INITIAL_ROLE_GRANTER")
    sink = audit_sink()
    with transaction.atomic():
        # Share the organization-first order with role/bootstrap commands.
        # This also serializes concurrent first sign-ins before user creation or binding.
        organization = Organization.objects.select_for_update().get(pk=organization.pk)
        if not organization.active:
            raise SignInRefused("organization_not_configured")
        user = (
            User.objects.select_for_update()
            .filter(
                organization=organization,
                idp_issuer=identity.issuer,
                idp_subject=identity.subject,
            )
            .first()
        )
        if user is None:
            user = _bind_or_enroll(identity, organization, granter, sink, correlation_id, now)
        elif not user.active:
            raise SignInRefused("user_inactive")
        else:
            _refresh_profile(user, identity, organization, sink, correlation_id, now)
        sink(_event("SIGN_IN", "SUCCEEDED", "", organization, user, correlation_id, now))
    return user


def _bind_or_enroll(identity, organization, granter, sink, correlation_id, now):
    """First sign-in of an identity in this agency (SPEC TEN-5, TEN-6, AUTH-6).

    The accounts with the same email, compared ignoring case, decide:
    - an active account already bound to another subject: the address was reused; refused;
    - more than one unbound account: refused, since either could be meant;
    - one unbound account: bound to this identity if active, refused if inactive;
    - none: created with Crew only if the agency has auto-enrollment on, refused otherwise.
    An inactive account bound to another subject does not block: it is how an administrator
    retires a reused address (deactivate the old account, create a new one).
    Google has already marked the email verified (cya.accounts.google).
    """
    same_email = list(
        User.objects.select_for_update()
        .filter(organization=organization, email__iexact=identity.email)
        .order_by("pk")
    )
    if any(u.idp_subject is not None and u.active for u in same_email):
        raise SignInRefused("email_reused")
    unbound = [u for u in same_email if u.idp_subject is None]
    if len(unbound) > 1:
        raise SignInRefused("duplicate_email")
    if unbound:
        candidate = unbound[0]
        if not candidate.active:
            raise SignInRefused("user_inactive")
        bound = User.objects.filter(
            pk=candidate.pk, idp_issuer__isnull=True, idp_subject__isnull=True
        ).update(idp_issuer=identity.issuer, idp_subject=identity.subject)
        if bound != 1:
            # Bound meanwhile by another callback; the caller retries and finds it by identity.
            raise IntegrityError("account bound concurrently")
        candidate.idp_issuer, candidate.idp_subject = identity.issuer, identity.subject
        sink(_event("USER_BOUND", "SUCCEEDED", "", organization, candidate, correlation_id, now))
        _refresh_profile(candidate, identity, organization, sink, correlation_id, now)
        return candidate
    if not organization.auto_enroll:
        raise SignInRefused("no_account")
    user = User(
        organization=organization,
        idp_issuer=identity.issuer,
        idp_subject=identity.subject,
        email=identity.email,
        display_name=identity.display_name,
    )
    user.save(force_insert=True)
    granter(user=user, command_id=correlation_id)
    sink(_event("USER_PROVISIONED", "SUCCEEDED", "", organization, user, correlation_id, now))
    return user


def _refresh_profile(user, identity, organization, sink, correlation_id, now):
    """Update the email and name captured at sign-in; the identity never changes (AUTH-3)."""
    changes = tuple(
        (field, getattr(user, field), getattr(identity, field))
        for field in ("email", "display_name")
        if getattr(user, field) != getattr(identity, field)
    )
    if not changes:
        return
    User.objects.filter(pk=user.pk).update(email=identity.email, display_name=identity.display_name)
    user.email, user.display_name = identity.email, identity.display_name
    sink(
        _event(
            "USER_PROFILE_UPDATED",
            "SUCCEEDED",
            "",
            organization,
            user,
            correlation_id,
            now,
            changes=changes,
        )
    )


def record_refusal(reason, *, correlation_id, now=None, organization_id=None):
    """Audit a refused sign-in in the agency's log. Call after any sign-in transaction has ended,
    inside the agency's selection."""
    record(_event("SIGN_IN", "REFUSED", reason, organization_id, None, correlation_id, now))


def record_failure(reason, *, correlation_id, now=None, organization_id=None):
    """Audit a sign-in that could not complete (outage, storage error) in the agency's log.
    Call after any sign-in transaction has rolled back, inside the agency's selection."""
    record(_event("SIGN_IN", "FAILED", reason, organization_id, None, correlation_id, now))


ROUTING_OUTCOMES = {"REFUSED": "DENIED", "FAILED": "FAILED"}


def record_routing_attempt(reason, *, outcome, correlation_id, attempt=None):
    """Audit, in the routing database, a sign-in refused or failed before an agency's
    organization was read (SPEC TEN-5): a bad response or token, or a domain that is not a
    verified domain of an active agency. Holds the reason code and, once known, the agency;
    never the token, code, email or name."""
    from cya.accounts.fields import new_id
    from cya.routing.audit import RoutingActor, record_change
    from cya.routing.context import ROUTING_ALIAS

    code = reason.upper() if isinstance(reason, str) else ""
    if not code or len(code) > 100 or not code.replace("_", "").isalnum():
        code = "SIGN_IN_REFUSED" if outcome == "REFUSED" else "SIGN_IN_FAILED"
    agency = getattr(attempt, "agency", None)
    with transaction.atomic(using=ROUTING_ALIAS):
        record_change(
            operation_id=new_id(),
            actor=RoutingActor.anonymous(),
            action="AGENCY_SIGN_IN",
            target=("agency", str(agency.pk)) if agency is not None else None,
            prior=None,
            new={"reason": code},
            outcome=ROUTING_OUTCOMES[outcome],
            reason_code=code,
            correlation_id=correlation_id,
        )


def _event(action, outcome, reason, organization, user, correlation_id, now, changes=()):
    if organization is None or isinstance(organization, str):
        organization_id = organization
    else:
        organization_id = str(organization.id)
    return AuthAuditEvent(
        action=action,
        outcome=outcome,
        reason_code=reason,
        organization_id=organization_id,
        user_id=str(user.id) if user else None,
        correlation_id=correlation_id,
        recorded_at=now or datetime.now(UTC),
        changes=changes,
    )


def refusal_reason(exc):
    if isinstance(exc, SignInRefused | IdentityRejected):
        return exc.reason
    return "refused"
