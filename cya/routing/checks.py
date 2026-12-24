"""System checks for agency selection (issue #363)."""

from asgiref.sync import iscoroutinefunction
from django.conf import settings
from django.core.checks import Error, register
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.models.signals import pre_migrate
from django.dispatch import receiver
from django.utils.module_loading import import_string

AGENCY_MIDDLEWARE = "cya.routing.middleware.AgencyMiddleware"
ROUTER = "cya.routing.router.AgencyRouter"


def _same_routing_name(databases, routing_name=None):
    """Both aliases name the configured routing database.

    During a test run Django renames only the aliases the selected tests use, to their test
    database or a parallel worker's clone (<test name>_<n>); an alias it did not create a test
    database for keeps the configured routing name. So each alias must name either the configured
    routing database or its own test database.
    """
    if routing_name is None:
        routing_name = getattr(settings, "CYA_ROUTING_DB_NAME", None)
    default, routing = databases[DEFAULT_DB_ALIAS], databases["routing"]
    if default.get("NAME") == routing.get("NAME") == routing_name:
        return True
    return all(
        entry.get("NAME") == routing_name
        or _is_test_name(entry.get("NAME"), (entry.get("TEST") or {}).get("NAME"))
        for entry in (default, routing)
    )


def _is_test_name(name, test_name):
    if not name or not test_name:
        return False
    if name == test_name:
        return True
    suffix = name.removeprefix(test_name + "_")
    return suffix != name and suffix.isdigit()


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
    errors.extend(_async_view_errors())
    return errors


def _is_async_view(callback):
    view_class = getattr(callback, "view_class", None)
    if view_class is not None and getattr(view_class, "view_is_async", False):
        return True
    return iscoroutinefunction(callback)


def _walk(patterns, prefix=""):
    from django.urls import URLPattern, URLResolver

    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _walk(pattern.url_patterns, prefix + str(pattern.pattern))
        elif isinstance(pattern, URLPattern):
            yield prefix + str(pattern.pattern), pattern.callback


def _async_view_errors():
    """Every view, in every included URLconf, must be synchronous.

    An async view would run its database work outside the thread where AgencyMiddleware
    selected the agency (thread-critical connections; issue #363, plan revision 3).
    """
    from django.urls import get_resolver

    return [
        Error(
            f"URL {route!r} routes to an async view; views must be synchronous so they run in "
            "the agency's thread.",
            id="cya_routing.E006",
        )
        for route, callback in _walk(get_resolver().url_patterns)
        if _is_async_view(callback)
    ]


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


@receiver(pre_migrate)
def refuse_unmoved_record(sender, using, **kwargs):
    """Refuse a database whose record a registered reset has not moved (issue #720).

    The project's migrate command refuses or moves such a record before Django reads it; this is
    the backstop for a direct call to Django's own migrate. Django 6.1 sends pre_migrate after it
    plans and before it runs any operation (management/commands/migrate.py). A record that Django's
    own consistency check already rejects is refused by that check, earlier still. The signal is
    sent once per app, so only the routing app's is used.
    """
    from cya.routing.migration_reset import unmoved_record

    if sender.label != "cya_routing":
        return
    problem = unmoved_record(connections[using])
    if problem:
        raise RuntimeError(problem)
