"""An agency Administrator's account administration (SPEC 9.0.0 §3.3, TEN-6; issue #365).

An Administrator creates accounts one at a time or imports them from a file, and turns the
agency's auto-enrollment on or off. Both are audited commands (cya.core.audit_commands) that
only an Administrator may run; the page that offers them is a convenience only.

Accounts. Every email must be on one of the agency's verified domains (TEN-2: verified in the
routing database, for the agency whose database this is, while it is active). One request creates every account it lists or none: an email on any other domain, or one
that would make sign-in ambiguous, refuses the whole request, and the refusal is audited with its
reason. A created account is unbound (TEN-5): it holds the email and name the Administrator gave,
and the first verified sign-in with that email binds it (cya.accounts.signin). It starts with
the Crew role only, granted under the Administrator's command receipt so the grant is
attributed to them; further roles are given on the role page.

The email rules match sign-in's (cya.accounts.signin._bind_or_enroll), comparing emails without
regard to case. An email is refused when an active account bound to someone already has it, or
when an unbound account (active or not) already has it, since sign-in would then refuse both as
ambiguous. An inactive bound account does not block: that is how an Administrator retires a
reused address.

Auto-enrollment. When on, a person who signs in with a Workspace account of one of the agency's
verified domains and has no account is created with Crew only (AUTH-6). The runtime may change
this one column of the organization row and nothing else on it
(tools.audit_enforcement.IDENTITY_RUNTIME_PRIVILEGES).

Both commands take the organization row lock first, as sign-in's provisioning does, so they
serialize with it.
"""

import csv
import io
import re
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django.db.models.functions import Lower

from cya.accounts.fields import new_id
from cya.accounts.models import Organization, User
from cya.authorization.backend import canonical_id, load_state
from cya.authorization.lifecycle import plan_initial_crew
from cya.authorization.persistence import DatabaseRoleBackend, append_change, digest
from cya.core.audit_commands import CommandRefused, Plan, run_command
from cya.core.audit_repository import append_audit
from cya.routing import context
from cya.routing.context import ROUTING_ALIAS
from cya.routing.domains import DomainChangeRefused, normalize_domain
from cya.routing.models import Agency, AgencyDomain

CREATE_ACTION = "create_import_user_accounts"
CREATE_COMMAND = "USER_ACCOUNTS_CREATE"
AUTO_ENROLL_ACTION = "set_auto_enrollment"
AUTO_ENROLL_COMMAND = "AUTO_ENROLLMENT_SET"

# One request: at most this many accounts, from a file of at most this many bytes.
MAX_ACCOUNTS = 500
MAX_IMPORT_BYTES = 256 * 1024
MAX_EMAIL = 254
MAX_DISPLAY_NAME = 200

# Refusal reasons, recorded in the audit log.
DOMAIN_NOT_VERIFIED = "EMAIL_DOMAIN_NOT_VERIFIED"
EMAIL_IN_USE = "EMAIL_IN_USE"
NO_CHANGE = "NO_CHANGE"

CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_email_validator = EmailValidator()


@dataclass(frozen=True)
class NewAccount:
    email: str
    display_name: str = ""
    # The import file's line, for messages; None for an account entered on the form.
    line: int | None = None


class AccountRequestInvalid(ValueError):
    """The request is malformed; nothing was run. problems are messages safe to show."""

    def __init__(self, problems):
        super().__init__("invalid account request")
        self.problems = tuple(problems)


class AccountsRefused(CommandRefused):
    """An audited refusal; emails are the addresses that caused it (shown, never audited)."""

    def __init__(self, reason_code, emails):
        super().__init__(reason_code)
        self.emails = tuple(emails)


def _where(line):
    return f"Line {line}: " if line is not None else ""


def new_account(email, display_name="", *, line=None):
    """One account's fields, checked; raises AccountRequestInvalid."""
    email = email.strip() if isinstance(email, str) else ""
    display_name = display_name.strip() if isinstance(display_name, str) else ""
    problems = []
    try:
        if len(email) > MAX_EMAIL:
            raise ValidationError("too long")
        _email_validator(email)
    except ValidationError:
        shown = f" {email!r}" if email and len(email) <= MAX_EMAIL else ""
        problems.append(f"{_where(line)}enter a valid email address{shown}.")
    if len(display_name) > MAX_DISPLAY_NAME or CONTROL.search(display_name):
        problems.append(
            f"{_where(line)}the name must be at most {MAX_DISPLAY_NAME} characters, on one line."
        )
    if problems:
        raise AccountRequestInvalid(problems)
    return NewAccount(email, display_name, line)


def parse_import(data):
    """The accounts in an import file: CSV, UTF-8, one account per row, email then name.

    The name is optional. A first row whose first cell is "email" is a header. Blank rows are
    skipped. Raises AccountRequestInvalid listing every problem found.
    """
    if not isinstance(data, bytes) or not data.strip():
        raise AccountRequestInvalid(["The file is empty."])
    if len(data) > MAX_IMPORT_BYTES:
        raise AccountRequestInvalid([f"The file is larger than {MAX_IMPORT_BYTES // 1024} KB."])
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AccountRequestInvalid(["The file must be UTF-8 text (CSV)."]) from None
    accounts, problems = [], []
    try:
        # strict: malformed quoting is an error, never a row read some other way.
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error:
        raise AccountRequestInvalid(["The file is not valid CSV."]) from None
    for number, row in enumerate(rows, start=1):
        cells = [cell.strip() for cell in row]
        if not any(cells):
            continue
        if number == 1 and cells[0].lower() == "email":
            continue
        if len(cells) > 2 and any(cells[2:]):
            problems.append(f"Line {number}: use two columns, the email and then the name.")
            continue
        try:
            accounts.append(new_account(cells[0], cells[1] if len(cells) > 1 else "", line=number))
        except AccountRequestInvalid as error:
            problems.extend(error.problems)
    if not accounts and not problems:
        problems.append("The file lists no accounts.")
    if problems:
        raise AccountRequestInvalid(problems)
    return accounts


def _check(accounts):
    if not isinstance(accounts, (list, tuple)) or not accounts:
        raise AccountRequestInvalid(["List at least one account."])
    if len(accounts) > MAX_ACCOUNTS:
        raise AccountRequestInvalid([f"Import at most {MAX_ACCOUNTS} accounts at a time."])
    if not all(isinstance(account, NewAccount) for account in accounts):
        raise TypeError("accounts must be NewAccount values")
    seen, problems = {}, []
    for account in accounts:
        key = account.email.lower()
        if key in seen:
            problems.append(f"{_where(account.line)}{account.email} is listed more than once.")
        seen.setdefault(key, account)
    if problems:
        raise AccountRequestInvalid(problems)


def verified_domains():
    """The selected agency's verified sign-in domains, sorted; none while it is not active.

    Raises cya.routing.context.AgencyNotSelected outside an agency's work.
    """
    return sorted(
        AgencyDomain.objects.using(ROUTING_ALIAS)
        .filter(
            agency_id=context.current().agency_id,
            agency__state=Agency.ACTIVE,
            verified_at__isnull=False,
        )
        .values_list("domain", flat=True)
    )


def email_domain(email):
    """The email's domain, normalized as agency domains are, or None."""
    try:
        return normalize_domain(email.rpartition("@")[2])
    except DomainChangeRefused:
        return None


def _authorizer(organization_id, actor_id, action):
    # Imported here: the authorization modules import models that import this app.
    from cya.core.authorizers import authorizer

    return authorizer(organization_id, actor_id, action, lock_organization=True)


def create_accounts(
    *, accounts, organization_id, actor_id, operation_id, correlation_id, request_attempt_id
):
    """Create every listed account, unbound and with Crew only, or none (TEN-6)."""
    canonical_id(organization_id)
    canonical_id(actor_id)
    _check(accounts)
    org = organization_id
    request = {"accounts": [[account.email, account.display_name] for account in accounts]}

    def prepare(actor):
        domains = set(verified_domains())
        off_domain = [a.email for a in accounts if email_domain(a.email) not in domains]
        if off_domain:
            raise AccountsRefused(DOMAIN_NOT_VERIFIED, off_domain)
        wanted = {account.email.lower() for account in accounts}
        in_use = sorted(
            {
                user.email
                for user in User.objects.annotate(lower_email=Lower("email")).filter(
                    organization_id=org, lower_email__in=wanted
                )
                if user.idp_subject is None or user.active
            },
            key=str.lower,
        )
        if in_use:
            raise AccountsRefused(EMAIL_IN_USE, in_use)
        user_ids = [new_id() for _ in accounts]

        def apply(receipt, current):
            backend = DatabaseRoleBackend()
            for account, user_id in zip(accounts, user_ids, strict=True):
                user = User(
                    id=user_id,
                    organization_id=org,
                    email=account.email,
                    display_name=account.display_name,
                )
                user.save(force_insert=True)
                append_change(
                    user=user,
                    change=plan_initial_crew(load_state(backend, user)),
                    receipt=receipt,
                    actor_roles=current.roles,
                )
                # The audit guard ties a receipt's rows to its command type. Emails stay in the
                # user table, not the audit log.
                append_audit(
                    organization=receipt.organization,
                    command=receipt,
                    request_attempt_id=request_attempt_id,
                    correlation_id=correlation_id,
                    action=CREATE_COMMAND,
                    outcome="SUCCEEDED",
                    actor_user=current.user,
                    roles_at_time=list(current.roles),
                    target_type="USER",
                    target_id=user_id,
                    new_snapshot={
                        "schema_version": 1,
                        "values": {"roles": ["CREW"], "bound": False, "active": True},
                    },
                )

        return Plan(
            response_body={"code": "SAVED", "created": len(user_ids), "user_ids": user_ids},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            new_snapshot={"schema_version": 1, "values": {"created": len(user_ids)}},
        )

    return run_command(
        organization_id=org,
        operation_id=operation_id,
        command_type=CREATE_COMMAND,
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(org, actor_id, CREATE_ACTION),
        prepare=prepare,
    )


def set_auto_enrollment(
    *, enabled, organization_id, actor_id, operation_id, correlation_id, request_attempt_id
):
    """Turn the agency's auto-enrollment on or off (TEN-6, AUTH-6)."""
    canonical_id(organization_id)
    canonical_id(actor_id)
    if type(enabled) is not bool:
        raise ValueError("enabled must be a boolean")
    org = organization_id

    def prepare(actor):
        # The authorizer holds the organization row lock, so this value cannot change under us.
        previous = Organization.objects.values_list("auto_enroll", flat=True).get(pk=org)
        if previous == enabled:
            raise CommandRefused(NO_CHANGE)

        def apply(receipt, current):
            Organization.objects.filter(pk=org).update(auto_enroll=enabled)

        return Plan(
            response_body={"code": "SAVED", "auto_enroll": enabled},
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot={"schema_version": 1, "values": {"auto_enroll": previous}},
            new_snapshot={"schema_version": 1, "values": {"auto_enroll": enabled}},
        )

    return run_command(
        organization_id=org,
        operation_id=operation_id,
        command_type=AUTO_ENROLL_COMMAND,
        request_digest=digest({"auto_enroll": enabled}),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(org, actor_id, AUTO_ENROLL_ACTION),
        prepare=prepare,
    )
