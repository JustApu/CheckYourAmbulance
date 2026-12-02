"""System checks for agency selection (issue #363)."""

from django.conf import settings
from django.core.checks import Error, register
from django.db import DEFAULT_DB_ALIAS
from django.db.models.signals import pre_migrate
from django.dispatch import receiver
from django.utils.module_loading import import_string

AGENCY_MIDDLEWARE = "cya.routing.middleware.AgencyMiddleware"
ROUTER = "cya.routing.router.AgencyRouter"


def _same_routing_name(databases):
    """Both aliases name the routing database (or, during a test run, their own test databases)."""
    default, routing = databases[DEFAULT_DB_ALIAS], databases["routing"]
    if default.get("NAME") == routing.get("NAME"):
        return True
    return all(
        entry.get("NAME") == (entry.get("TEST") or {}).get("NAME") for entry in (default, routing)
    )


@register()
def agency_selection(app_configs, **kwargs):
    errors = []
    if ROUTER not in getattr(settings, "DATABASE_ROUTERS", []):
        errors.append(Error(f"{ROUTER} must be in DATABASE_ROUTERS.", id="cya_routing.E001"))
    databases = settings.DATABASES
    if "routing" not in databases:
        errors.append(Error("DATABASES must define the 'routing' alias.", id="cya_routing.E002"))
    elif not _same_routing_name(databases):
        errors.append(
            Error(
                "'default' and 'routing' must both name the routing database.",
                id="cya_routing.E003",
            )
        )
    middleware = list(settings.MIDDLEWARE)
    if AGENCY_MIDDLEWARE not in middleware:
        errors.append(Error(f"{AGENCY_MIDDLEWARE} must be installed.", id="cya_routing.E004"))
        return errors
    for path in middleware[middleware.index(AGENCY_MIDDLEWARE) + 1 :]:
        factory = import_string(path)
        if not getattr(factory, "sync_capable", True):
            errors.append(
                Error(
                    f"{path} is async-only; it would run outside the agency's thread.",
                    id="cya_routing.E005",
                )
            )
    return errors


@receiver(pre_migrate)
def refuse_unselected_default_migrate(sender, using, **kwargs):
    """Never record agency migrations in the routing database through "default".

    Django records every migration of the plan as applied on the target database even when the
    router skips its operations, so "migrate" on "default" with no agency selected would mark the
    agency schema as present in the routing database. Migrate the routing app with
    --database routing and the agencies with migrate_agencies.
    """
    from cya.routing.context import selected

    if using == DEFAULT_DB_ALIAS and selected() is None:
        raise RuntimeError(
            "migrate on 'default' needs a selected agency: use --database routing for the "
            "routing database, or migrate_agencies for agency databases"
        )
