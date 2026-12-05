"""Agency-domain lifecycle and DNS TXT verification (SPEC TEN-2/TEN-8; issue #367)."""

import ipaddress
import secrets
import uuid
from contextlib import contextmanager

import dns.exception
import dns.resolver
from django.db import IntegrityError, connections, transaction
from django.utils import timezone

from cya.accounts.fields import new_id
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import (
    Agency,
    AgencyDomain,
    HostAlertRelayAgency,
    RoutingAuditEvent,
    SystemAdministrator,
)

TXT_PREFIX = "cya-verification="


class DomainChangeRefused(ValueError):
    """A domain change is not permitted; args[0] is a safe reason code."""


@contextmanager
def _host_relay_lock():
    connection = connections[ROUTING_ALIAS]
    name = "cya:host-alert-relay"
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [name, 10])
        acquired = cursor.fetchone()[0]
    if acquired != 1:
        raise DomainChangeRefused("host_relay_change_busy")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def normalize_domain(value):
    if not isinstance(value, str):
        raise DomainChangeRefused("invalid_domain")
    value = value.strip().lower()
    if not value or value.endswith(".."):
        raise DomainChangeRefused("invalid_domain")
    value = value[:-1] if value.endswith(".") else value
    if len(value) > 253:
        raise DomainChangeRefused("invalid_domain")
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError:
        raise DomainChangeRefused("invalid_domain") from None
    if len(value) > 253:
        raise DomainChangeRefused("invalid_domain")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        raise DomainChangeRefused("invalid_domain")
    labels = value.split(".")
    invalid_label = any(
        not label
        or len(label) > 63
        or label.startswith("-")
        or label.endswith("-")
        or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in label
        )
        for label in labels
    )
    if len(labels) < 2 or invalid_label:
        raise DomainChangeRefused("invalid_domain")
    return value


def _canonical_uuid(value):
    if not isinstance(value, str):
        return None
    try:
        canonical = str(uuid.UUID(value))
    except ValueError:
        return None
    return canonical if canonical == value else None


def _active_actor(actor_id):
    actor_id = _canonical_uuid(str(actor_id))
    if actor_id is None:
        raise DomainChangeRefused("system_admin_actor_inactive")
    actor = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=actor_id, active=True)
        .first()
    )
    if actor is None:
        raise DomainChangeRefused("system_admin_actor_inactive")
    return actor_id


def _snapshot(domain):
    return {
        "agency_id": str(domain.agency_id),
        "domain": domain.domain,
        "verified": domain.verified_at is not None,
        "verified_at": domain.verified_at.isoformat() if domain.verified_at else None,
    }


def _insert_domain(row):
    try:
        with transaction.atomic(using=ROUTING_ALIAS):
            row.save(force_insert=True, using=ROUTING_ALIAS)
    except IntegrityError:
        raise DomainChangeRefused("domain_already_owned") from None


def add_domain(domain, *, agency_id, actor_id, operation_id, domain_id=None):
    domain = normalize_domain(domain)
    agency_id = _canonical_uuid(agency_id)
    operation_id = _canonical_uuid(operation_id)
    domain_id = _canonical_uuid(domain_id or new_id())
    if None in (agency_id, operation_id, domain_id):
        raise DomainChangeRefused("invalid_operation")
    row = AgencyDomain(
        id=domain_id,
        agency_id=agency_id,
        domain=domain,
        verification_token=secrets.token_urlsafe(32),
    )
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        agency = (
            Agency.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=agency_id, state=Agency.ACTIVE)
            .first()
        )
        if agency is None:
            raise DomainChangeRefused("agency_not_active")
        if AgencyDomain.objects.using(ROUTING_ALIAS).filter(domain=domain).exists():
            existing = AgencyDomain.objects.using(ROUTING_ALIAS).filter(pk=domain_id).first()
            if (
                existing is None
                or existing.domain != domain
                or str(existing.agency_id) != agency_id
                or not RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                .filter(
                    operation_id=operation_id,
                    action="AGENCY_DOMAIN_ADDED",
                    actor_id=actor_id,
                    target_type="agency_domain",
                    target_id=domain_id,
                    agency_id=agency_id,
                )
                .exists()
            ):
                raise DomainChangeRefused("domain_already_owned")
            return existing
        try:
            with transaction.atomic(using=ROUTING_ALIAS):
                record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.system_admin(actor_id),
                    action="AGENCY_DOMAIN_ADDED",
                    target=("agency_domain", domain_id),
                    prior=None,
                    new=_snapshot(row),
                    apply=lambda: _insert_domain(row),
                    agency=agency_id,
                )
        except OperationConflict:
            raise DomainChangeRefused("operation_id_conflict") from None
    return row


def txt_record(domain):
    return f"_cya-verify.{domain}", f"{TXT_PREFIX}{domain.verification_token}"


def _dns_txt_matches(name, expected, *, resolver=None):
    resolver = resolver or dns.resolver
    try:
        answers = resolver.resolve(name, "TXT", lifetime=3.0, search=False)
    except (dns.exception.DNSException, OSError):
        return False
    for answer in answers:
        value = b"".join(answer.strings).decode("utf-8", errors="replace")
        if value == expected:
            return True
    return False


def _check_verified_operation(row, *, actor_id, operation_id):
    """Refuse conflicting operation ids even when verification is already complete."""
    existing = (
        RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
    )
    if existing is None:
        return
    try:
        record_change(
            operation_id=operation_id,
            actor=RoutingActor.system_admin(actor_id),
            action="AGENCY_DOMAIN_VERIFIED",
            target=("agency_domain", str(row.pk)),
            prior=None,
            new=_snapshot(row),
            agency=str(row.agency_id),
        )
    except OperationConflict:
        raise DomainChangeRefused("operation_id_conflict") from None


def verify_domain(domain_id, *, actor_id, operation_id, resolver=None, now=None):
    domain_id = _canonical_uuid(domain_id)
    operation_id = _canonical_uuid(operation_id)
    if domain_id is None or operation_id is None:
        raise DomainChangeRefused("invalid_operation")
    row = AgencyDomain.objects.using(ROUTING_ALIAS).filter(pk=domain_id).first()
    if row is None:
        raise DomainChangeRefused("domain_not_found")
    if row.verified_at is not None:
        with transaction.atomic(using=ROUTING_ALIAS):
            actor_id = _active_actor(actor_id)
            agency = (
                Agency.objects.using(ROUTING_ALIAS)
                .select_for_update()
                .filter(pk=row.agency_id, state=Agency.ACTIVE)
                .first()
            )
            if agency is None:
                raise DomainChangeRefused("agency_not_active")
            row = (
                AgencyDomain.objects.using(ROUTING_ALIAS)
                .select_for_update()
                .filter(pk=domain_id)
                .first()
            )
            if row is None:
                raise DomainChangeRefused("domain_not_found")
            if row.verified_at is not None:
                _check_verified_operation(row, actor_id=actor_id, operation_id=operation_id)
                return row
    name, expected = txt_record(row)
    if not _dns_txt_matches(name, expected, resolver=resolver):
        raise DomainChangeRefused("verification_record_missing")
    now = now or timezone.now()
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        agency = (
            Agency.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=row.agency_id, state=Agency.ACTIVE)
            .first()
        )
        if agency is None:
            raise DomainChangeRefused("agency_not_active")
        row = (
            AgencyDomain.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=domain_id)
            .first()
        )
        if row is None:
            raise DomainChangeRefused("domain_not_found")
        if row.verified_at is not None:
            _check_verified_operation(row, actor_id=actor_id, operation_id=operation_id)
            return row
        prior = _snapshot(row)
        row.verified_at = now
        try:
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(actor_id),
                action="AGENCY_DOMAIN_VERIFIED",
                target=("agency_domain", str(row.pk)),
                prior=prior,
                new=_snapshot(row),
                apply=lambda: row.save(update_fields=("verified_at",), using=ROUTING_ALIAS),
                agency=str(row.agency_id),
            )
        except OperationConflict:
            raise DomainChangeRefused("operation_id_conflict") from None
    return row


def remove_domain(domain_id, *, actor_id, operation_id):
    domain_id = _canonical_uuid(domain_id)
    operation_id = _canonical_uuid(operation_id)
    if domain_id is None or operation_id is None:
        raise DomainChangeRefused("invalid_operation")
    with transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        prior_event = (
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
        )
        if prior_event is not None:
            if (
                prior_event.action == "AGENCY_DOMAIN_REMOVED"
                and prior_event.actor_id == actor_id
                and prior_event.target_type == "agency_domain"
                and str(prior_event.target_id) == domain_id
                and (prior_event.new_snapshot or {}).get("agency_id") == prior_event.agency_id
                and (prior_event.new_snapshot or {}).get("removed") is True
            ):
                return None
            raise DomainChangeRefused("operation_id_conflict")
        row = (
            AgencyDomain.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=domain_id)
            .first()
        )
        if row is None:
            raise DomainChangeRefused("domain_not_found")
        try:
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(actor_id),
                action="AGENCY_DOMAIN_REMOVED",
                target=("agency_domain", str(row.pk)),
                prior=_snapshot(row),
                new={"agency_id": str(row.agency_id), "domain": row.domain, "removed": True},
                apply=lambda: row.delete(using=ROUTING_ALIAS),
                agency=str(row.agency_id),
            )
        except OperationConflict:
            raise DomainChangeRefused("operation_id_conflict") from None


def set_host_alert_relay_agency(agency_id, *, actor_id, operation_id):
    """Select which agency supplies the host-alert relay (TEN-2, DEP-13)."""
    agency_id = _canonical_uuid(agency_id)
    operation_id = _canonical_uuid(operation_id)
    if agency_id is None or operation_id is None:
        raise DomainChangeRefused("invalid_operation")
    with _host_relay_lock(), transaction.atomic(using=ROUTING_ALIAS):
        actor_id = _active_actor(actor_id)
        agency = (
            Agency.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=agency_id, state=Agency.ACTIVE)
            .first()
        )
        if agency is None:
            raise DomainChangeRefused("agency_not_active")
        selection = HostAlertRelayAgency.objects.using(ROUTING_ALIAS).select_for_update().first()
        prior = {"agency_id": str(selection.agency_id)} if selection else None
        new = {"agency_id": agency_id}

        def apply():
            if selection is None:
                HostAlertRelayAgency.objects.using(ROUTING_ALIAS).create(id=1, agency_id=agency_id)
            else:
                selection.agency_id = agency_id
                selection.save(update_fields=("agency",), using=ROUTING_ALIAS)

        try:
            with transaction.atomic(using=ROUTING_ALIAS):
                record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.system_admin(actor_id),
                    action="HOST_ALERT_RELAY_AGENCY_CHANGED",
                    target=("host_alert_relay_agency", agency_id),
                    prior=prior,
                    new=new,
                    apply=apply,
                    agency=agency_id,
                )
        except OperationConflict:
            raise DomainChangeRefused("operation_id_conflict") from None
        return HostAlertRelayAgency.objects.using(ROUTING_ALIAS).get(pk=1)


def verified_agency_for_domain(domain):
    """Return the active agency for a verified domain, or None (fail closed; issue #365)."""
    try:
        domain = normalize_domain(domain)
    except DomainChangeRefused:
        return None
    row = (
        AgencyDomain.objects.using(ROUTING_ALIAS)
        .filter(domain=domain, verified_at__isnull=False, agency__state=Agency.ACTIVE)
        .select_related("agency")
        .first()
    )
    return row.agency if row else None
