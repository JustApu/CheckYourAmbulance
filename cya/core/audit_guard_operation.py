"""``SyncAuditTargetGuard``: bring the ``audit_target`` CHECK and the ``cya_audit_attribution_bi``
trigger of ``audit_event`` to the text ``cya.core.audit_targets`` renders (issue #767).

The operation reads the stored text, compares it with the render for the modules whose tables
exist, and replaces the CHECK or the trigger only when its text differs. On a database whose guard
already matches it runs no DDL. It changes no table, column, index or row.
"""

from __future__ import annotations

from collections.abc import Collection

from django.db import migrations, router

from cya.core import audit_targets

CHECK_NAME = "audit_target"
TRIGGER_NAME = "cya_audit_attribution_bi"
_BODY_MARKER = "FOR EACH ROW "


def optional_modules() -> tuple[str, ...]:
    """The module keys whose audit targets are not core or shared, in list order."""
    return tuple(
        dict.fromkeys(
            target.module
            for target in audit_targets.AUDIT_TARGETS
            if target.module not in audit_targets.ALWAYS_INSTALLED
            and target.module != audit_targets.CORE
        )
    )


def installed_modules(connection) -> tuple[str, ...]:
    """The optional modules all of whose guarded tables exist in the connected database."""
    with connection.cursor() as cursor:
        present = set(connection.introspection.table_names(cursor))
    return tuple(
        module
        for module in optional_modules()
        if all(table in present for table in audit_targets.tables_of(module))
    )


def _trigger_body(statement: str) -> str:
    """The part of a CREATE TRIGGER statement MariaDB keeps as ``ACTION_STATEMENT``."""
    return statement.split(_BODY_MARKER, 1)[1]


def _stored_check(cursor) -> str | None:
    cursor.execute(
        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS "
        "WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'audit_event' "
        "AND CONSTRAINT_NAME = %s",
        [CHECK_NAME],
    )
    row = cursor.fetchone()
    return None if row is None else row[0]


def _stored_trigger(cursor) -> str | None:
    cursor.execute(
        "SELECT ACTION_STATEMENT FROM information_schema.TRIGGERS "
        "WHERE TRIGGER_SCHEMA = DATABASE() AND TRIGGER_NAME = %s",
        [TRIGGER_NAME],
    )
    row = cursor.fetchone()
    return None if row is None else row[0]


def _missing_targets(connection) -> frozenset[str]:
    """The optional modules' target types whose table does not exist in the database."""
    with connection.cursor() as cursor:
        present = set(connection.introspection.table_names(cursor))
    return frozenset(
        target.target_type
        for target in audit_targets.targets_for(optional_modules())
        if target.module in optional_modules()
        and target.table is not None
        and target.table.strip("`") not in present
    )


def sync(
    schema_editor, modules: tuple[str, ...] | list[str] | None, without: Collection[str] = ()
) -> list[str]:
    """Make the stored CHECK and trigger match the render; return what was replaced."""
    connection = schema_editor.connection
    chosen = installed_modules(connection) if modules is None else tuple(modules)
    check = audit_targets.render_check(chosen, without)
    guard = audit_targets.render_guard(chosen, without)
    with connection.cursor() as cursor:
        stored_check = _stored_check(cursor)
        stored_trigger = _stored_trigger(cursor)
    replaced = []
    if stored_check != check:
        if stored_check is not None:
            schema_editor.execute(f"ALTER TABLE `audit_event` DROP CONSTRAINT `{CHECK_NAME}`", None)
        schema_editor.execute(
            f"ALTER TABLE `audit_event` ADD CONSTRAINT `{CHECK_NAME}` CHECK ({check})", None
        )
        replaced.append(CHECK_NAME)
    if stored_trigger != _trigger_body(guard):
        if stored_trigger is not None:
            schema_editor.execute(f"DROP TRIGGER `{TRIGGER_NAME}`", None)
        schema_editor.execute(guard, None)
        replaced.append(TRIGGER_NAME)
    return replaced


class SyncAuditTargetGuard(migrations.operations.base.Operation):
    """Render the audit target CHECK and trigger for the installed modules.

    ``modules`` names the optional modules to render for; None renders for the modules whose
    tables exist. ``reverse_modules`` is what a reverse renders for; None renders every optional
    target whose table exists at that point, which is a no-op on a database already in sync.

    ``reverse_drops`` names the target types whose tables this reversal removes. A reverse runs
    before those tables are dropped, so without it the trigger would go on naming them and every
    later insert into ``audit_event`` would fail.
    """

    reversible = True
    reduces_to_sql = False

    def __init__(self, modules=None, reverse_modules=None, reverse_drops=()):
        self.modules = None if modules is None else tuple(modules)
        self.reverse_modules = None if reverse_modules is None else tuple(reverse_modules)
        self.reverse_drops = tuple(reverse_drops)

    def deconstruct(self):
        kwargs = {}
        if self.modules is not None:
            kwargs["modules"] = self.modules
        if self.reverse_modules is not None:
            kwargs["reverse_modules"] = self.reverse_modules
        if self.reverse_drops:
            kwargs["reverse_drops"] = self.reverse_drops
        return (self.__class__.__qualname__, [], kwargs)

    def state_forwards(self, app_label, state):
        pass

    def _allowed(self, app_label, schema_editor):
        """Whether the router lets this app's migration run on the connection (TEN-4).

        On the routing database the agency apps are refused, so the operation neither reads its
        schema nor runs DDL there.
        """
        return router.allow_migrate(schema_editor.connection.alias, app_label)

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        if self._allowed(app_label, schema_editor):
            sync(schema_editor, self.modules)

    def database_backwards(self, app_label, schema_editor, from_state, to_state):
        if self._allowed(app_label, schema_editor):
            modules, without = self.reverse_modules, frozenset(self.reverse_drops)
            if modules is None:
                modules = optional_modules()
                without |= _missing_targets(schema_editor.connection)
            sync(schema_editor, modules, without)

    def describe(self):
        return "Render the audit target CHECK and trigger from cya.core.audit_targets"
