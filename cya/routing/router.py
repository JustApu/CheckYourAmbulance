"""Database router (SPEC 9.0.0 TEN-4).

- Routing models (this app) use the "routing" connection, which always names the routing
  database.
- Every other model of the project uses "default", and only while an agency is selected:
  cya.routing.context.use_agency then points "default" at that agency's database. With no agency
  selected, the router refuses (AgencyNotSelected) instead of letting the query reach any
  database.
- A model of any other app is unclassified and refused.
- Migrations: the routing app only on "routing"; the agency apps only on "default" while an
  agency is selected (cya.routing.management.commands.migrate_agencies).
"""

from django.apps import apps
from django.db import DEFAULT_DB_ALIAS

from cya.routing.context import ROUTING_ALIAS, current, selected

ROUTING_APP = "cya_routing"


class UnclassifiedModel(RuntimeError):
    pass


def agency_app_labels():
    return {
        config.label
        for config in apps.get_app_configs()
        if config.name.startswith("cya.") and config.label != ROUTING_APP
    }


def _alias(model):
    label = model._meta.app_label
    if label == ROUTING_APP:
        return ROUTING_ALIAS
    if label in agency_app_labels():
        current()
        return DEFAULT_DB_ALIAS
    raise UnclassifiedModel(f"model of app {label!r} is neither routing nor agency data")


class AgencyRouter:
    def db_for_read(self, model, **hints):
        return _alias(model)

    def db_for_write(self, model, **hints):
        return _alias(model)

    def allow_relation(self, obj1, obj2, **hints):
        first, second = obj1._state.db, obj2._state.db
        if first is None or second is None:
            return None
        return first == second

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label == ROUTING_APP:
            return db == ROUTING_ALIAS
        if app_label in agency_app_labels():
            return db == DEFAULT_DB_ALIAS and selected() is not None
        return False
