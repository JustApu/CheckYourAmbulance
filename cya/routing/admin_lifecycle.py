"""Audited system-administrator provisioning and lifecycle changes (SPEC TEN-8)."""

from contextlib import contextmanager

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connections, transaction

from cya.accounts.fields import new_id
from cya.routing import troubleshoot
from cya.routing.audit import OperationConflict, RoutingActor, record_change
from cya.routing.context import ROUTING_ALIAS
from cya.routing.models import RoutingAuditEvent, SystemAdministrator
from cya.routing.schema import lock_name


class AdminLifecycleRefused(ValueError):
    """A requested administrator lifecycle transition is not permitted."""


@contextmanager
def _admin_change_lock():
    connection = connections[ROUTING_ALIAS]
    name = lock_name("system-admin")
    with connection.cursor() as cursor:
        cursor.execute("SELECT GET_LOCK(%s, %s)", [name, 10])
        acquired = cursor.fetchone()[0]
    if acquired != 1:
        raise AdminLifecycleRefused("system_admin_change_busy")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT RELEASE_LOCK(%s)", [name])


def normalize_admin_email(email):
    if not isinstance(email, str):
        raise AdminLifecycleRefused("invalid_email")
    value = email.strip().lower()
    try:
        validate_email(value)
    except ValidationError:
        raise AdminLifecycleRefused("invalid_email") from None
    domain = getattr(settings, "CYA_SYSTEM_ADMIN_DOMAIN", "").strip().lower().rstrip(".")
    if not domain:
        raise AdminLifecycleRefused("system_admin_domain_not_configured")
    if value.rpartition("@")[2] != domain:
        raise AdminLifecycleRefused("wrong_system_admin_domain")
    return value


def create_system_administrator(
    email,
    *,
    actor,
    action,
    operation_id=None,
    administrator_id=None,
    first_only=False,
):
    email = normalize_admin_email(email)
    operation_id = operation_id or new_id()
    administrator_id = administrator_id or new_id()
    with _admin_change_lock(), transaction.atomic(using=ROUTING_ALIAS):
        administrators = SystemAdministrator.objects.using(ROUTING_ALIAS)
        if actor.kind == RoutingAuditEvent.SYSTEM_ADMIN:
            active_actor = (
                administrators.select_for_update().filter(pk=actor.id, active=True).first()
            )
            if active_actor is None:
                raise AdminLifecycleRefused("system_admin_actor_inactive")
        administrator = SystemAdministrator(id=administrator_id, email=email)

        def insert():
            administrator.save(force_insert=True, using=ROUTING_ALIAS)

        if (
            RoutingAuditEvent.objects.using(ROUTING_ALIAS)
            .filter(operation_id=operation_id)
            .exists()
        ):
            try:
                record_change(
                    operation_id=operation_id,
                    actor=actor,
                    action=action,
                    target=("system_admin", administrator_id),
                    prior=None,
                    new={"email": email, "active": True},
                    apply=insert,
                )
            except OperationConflict:
                raise AdminLifecycleRefused("operation_id_conflict") from None
            existing = administrators.filter(pk=administrator_id).first()
            if existing is None:
                raise AdminLifecycleRefused("system_admin_operation_inconsistent")
            return existing
        if first_only and administrators.select_for_update().exists():
            raise AdminLifecycleRefused("system_admin_already_bootstrapped")
        if administrators.filter(email=email).exists():
            raise AdminLifecycleRefused("system_admin_email_exists")

        try:
            record_change(
                operation_id=operation_id,
                actor=actor,
                action=action,
                target=("system_admin", administrator_id),
                prior=None,
                new={"email": email, "active": True},
                apply=insert,
            )
        except OperationConflict:
            raise AdminLifecycleRefused("operation_id_conflict") from None
        return administrators.get(pk=administrator_id)


def add_system_administrator(email, *, actor_id, operation_id, administrator_id):
    return create_system_administrator(
        email,
        actor=RoutingActor.system_admin(actor_id),
        action="SYSTEM_ADMIN_ADDED",
        operation_id=operation_id,
        administrator_id=administrator_id,
    )


def bootstrap_system_administrator(email, *, operator_label, operation_id=None):
    return create_system_administrator(
        email,
        actor=RoutingActor.operator(operator_label),
        action="SYSTEM_ADMIN_BOOTSTRAPPED",
        operation_id=operation_id,
        first_only=True,
    )


def recover_system_administrator(email, *, operator_label, operation_id=None):
    return create_system_administrator(
        email,
        actor=RoutingActor.operator(operator_label),
        action="SYSTEM_ADMIN_RECOVERED",
        operation_id=operation_id,
    )


def deactivate_system_administrator(administrator_id, *, actor_id, operation_id):
    with _admin_change_lock(), transaction.atomic(using=ROUTING_ALIAS):
        administrators = SystemAdministrator.objects.using(ROUTING_ALIAS)
        rows = list(administrators.select_for_update().order_by("pk"))
        actor = next((row for row in rows if str(row.pk) == str(actor_id)), None)
        if actor is None or not actor.active:
            raise AdminLifecycleRefused("system_admin_actor_inactive")
        target = next((row for row in rows if str(row.pk) == str(administrator_id)), None)
        if target is None:
            raise AdminLifecycleRefused("system_admin_not_found")
        prior = {"email": target.email, "active": True, "deactivated_at": None}
        # Keep the snapshot stable so an identical operation-id retry has
        # the same audit digest.
        new = {"email": target.email, "active": False, "deactivated_at": "now"}

        if not target.active:
            if (
                not RoutingAuditEvent.objects.using(ROUTING_ALIAS)
                .filter(operation_id=operation_id)
                .exists()
            ):
                raise AdminLifecycleRefused("system_admin_inactive")
            try:
                record_change(
                    operation_id=operation_id,
                    actor=RoutingActor.system_admin(actor_id),
                    action="SYSTEM_ADMIN_DEACTIVATED",
                    target=("system_admin", str(target.pk)),
                    prior=prior,
                    new=new,
                )
            except OperationConflict:
                raise AdminLifecycleRefused("operation_id_conflict") from None
            return target
        if sum(row.active for row in rows) <= 1:
            raise AdminLifecycleRefused("cannot_deactivate_last_system_admin")

        def deactivate():
            from django.utils import timezone

            target.active = False
            target.deactivated_at = timezone.now()
            target.save(update_fields=("active", "deactivated_at"), using=ROUTING_ALIAS)

        try:
            record_change(
                operation_id=operation_id,
                actor=RoutingActor.system_admin(actor_id),
                action="SYSTEM_ADMIN_DEACTIVATED",
                target=("system_admin", str(target.pk)),
                prior=prior,
                new=new,
                apply=deactivate,
            )
        except OperationConflict:
            raise AdminLifecycleRefused("operation_id_conflict") from None
        # TEN-15: deactivation ends the administrator's open view-as access, in this transaction.
        troubleshoot.end_at_deactivation(target.pk, actor_id=actor_id, now=target.deactivated_at)
        return administrators.get(pk=target.pk)
