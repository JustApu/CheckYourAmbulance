"""Keys and guards from checks of an asset to its checklist (SPEC EQC-1, EQC-5, issue #837).

They are triggers of their own, beside those that cya_inspections installs for both kinds, because
they read tables of Equipment maintenance and of Inventory. The same holds for cya_checks.

Every session, session event and check of an asset takes the lock on the asset first, before any trigger
reads what the session holds. So a check and the end of its session, or two starts, wait for each
other also when they do not come from the commands. The connections use READ COMMITTED, so what is
read after the wait is what the other one committed.
"""

import importlib

from django.db import migrations, router

SESSIONS = importlib.import_module("cya.inspections.migrations.0002_database_rules")
KEYS = (
    (
        "inspection_session",
        "session_asset_fk",
        ("asset_id",),
        "property_asset",
        ("id",),
    ),
    (
        "inspection_session",
        "session_equipment_version_fk",
        ("equipment_version_id", "equipment_checklist_id", "asset_id"),
        "equipment_checklist_version",
        ("id", "checklist_id", "asset_id"),
    ),
    (
        "check_record",
        "check_asset_item_fk",
        ("asset_item_version_id", "asset_item_id", "asset_id"),
        "equipment_checklist_version_item",
        ("version_id", "item_id", "asset_id"),
    ),
    ("check_record", "check_asset_fk", ("asset_id",), "property_asset", ("id",)),
    (
        "check_record",
        "check_place_location_fk",
        ("place_location_id",),
        "storage_location",
        ("id",),
    ),
    ("check_record", "check_place_vehicle_fk", ("place_vehicle_id",), "vehicle", ("id",)),
)
SUBJECTS = {"check_record": "a check", "inspection_session": "a session"}


def _refuse(condition, message):
    return f"IF {condition}\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"


def _still_in_progress():
    """The vehicle rule's own test that session `o` has not ended, also by time alone (SES-9)."""
    text = SESSIONS.TRIGGERS["cya_session_event_bi"]
    start = " AND (SELECT e.event_type FROM session_event e WHERE e.session_id=o.id\n"
    end = "\n THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'another session of this vehicle"
    if text.count(start) != 1 or text.count(end) != 1:
        raise RuntimeError("cya_session_event_bi: the test of a session in progress has moved")
    body = text[text.index(start) : text.index(end)]
    # The last bracket closes the EXISTS that the text was cut from.
    if not body.endswith(")"):
        raise RuntimeError("cya_session_event_bi: the test of a session in progress has changed")
    return body[:-1]


def _not_in_force(version, instant):
    """The version is not the one in force then: published by then, and no later one (EQC-5)."""
    return f"""NOT EXISTS (
 SELECT 1 FROM equipment_checklist_version v
 JOIN equipment_checklist_version_publication p
  ON p.organization_id=v.organization_id AND p.version_id=v.id
 WHERE v.id=NEW.{version} AND v.organization_id=NEW.organization_id
 AND v.effective_at<=NEW.{instant} AND p.recorded_at<=NEW.{instant}
 AND NOT EXISTS (SELECT 1 FROM equipment_checklist_version n
  JOIN equipment_checklist_version_publication np
   ON np.organization_id=n.organization_id AND np.version_id=n.id
  WHERE n.organization_id=v.organization_id AND n.checklist_id=v.checklist_id
  AND n.effective_at>v.effective_at AND n.effective_at<=NEW.{instant}
  AND np.recorded_at<=NEW.{instant}))"""


# What a check of each kind holds and how it is judged (EQC-3). The day an expiration date is
# compared with is a day in the agency's time zone, so only the command judges that. Each part is
# true or false, never NULL, once the item is known.
_NOTHING = "NEW.quantity IS NULL AND NEW.measurement_value IS NULL AND NEW.observed_date IS NULL"
RESULT = f"""NOT (CASE
 WHEN NEW.outcome='UNABLE_TO_INSPECT' OR v_kind='condition' THEN {_NOTHING}
 WHEN v_kind='count' THEN NEW.quantity IS NOT NULL AND NEW.measurement_value IS NULL
  AND NEW.observed_date IS NULL
  AND NEW.outcome<=>IF(NEW.quantity=v_expected,'PASSED','FAILED')
 WHEN v_kind='measurement' THEN NEW.measurement_value IS NOT NULL AND NEW.quantity IS NULL
  AND NEW.observed_date IS NULL AND BINARY NEW.measurement_unit<=>BINARY v_unit
  AND ((v_lowest IS NULL AND v_highest IS NULL) OR NEW.outcome<=>IF(
   NEW.measurement_value<COALESCE(v_lowest,NEW.measurement_value)
   OR NEW.measurement_value>COALESCE(v_highest,NEW.measurement_value),'FAILED','PASSED'))
 ELSE NEW.quantity IS NULL AND NEW.measurement_value IS NULL
  AND (NEW.outcome='FAILED' OR NEW.observed_date IS NOT NULL) END)"""

TRIGGERS = {
    "cya_inspection_session_asset_bi": (
        "CREATE TRIGGER cya_inspection_session_asset_bi BEFORE INSERT ON inspection_session\n"
        "FOR EACH ROW BEGIN\n"
        "DECLARE v_locked CHAR(36) CHARACTER SET ascii COLLATE ascii_bin;\n"
        "IF NEW.asset_id IS NOT NULL THEN\n"
        "SELECT a.id INTO v_locked FROM property_asset a\n"
        " WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        + _refuse(
            _not_in_force("equipment_version_id", "opened_at"),
            "session version is not in force at open",
        )
        + _refuse(
            "EXISTS (SELECT 1 FROM equipment_checklist_end x\n"
            " WHERE x.organization_id=NEW.organization_id\n"
            " AND x.checklist_id=NEW.equipment_checklist_id)",
            "session checklist has ended",
        )
        + "END IF;\nEND"
    ),
    # An ended session of a retired asset may be reopened: its checks may still be corrected (EQC-13).
    "cya_session_event_asset_bi": (
        "CREATE TRIGGER cya_session_event_asset_bi BEFORE INSERT ON session_event\n"
        "FOR EACH ROW PRECEDES cya_session_event_bi BEGIN\n"
        "DECLARE v_asset CHAR(36) CHARACTER SET ascii COLLATE ascii_bin DEFAULT\n"
        " (SELECT s.asset_id FROM inspection_session s WHERE s.id=NEW.session_id);\n"
        "DECLARE v_status VARCHAR(20);\n"
        "IF v_asset IS NOT NULL THEN\n"
        "SELECT a.status INTO v_status FROM property_asset a\n"
        " WHERE a.id=v_asset AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        + _refuse(
            "NEW.event_type='OPEN' AND (v_status IS NULL OR v_status IN ('RETIRED','WRITTEN_OFF'))",
            "session asset is not in use",
        )
        + _refuse(
            "NEW.event_type IN ('OPEN','REOPEN') AND EXISTS (SELECT 1 FROM inspection_session me\n"
            " JOIN inspection_session o ON o.organization_id=me.organization_id\n"
            "  AND o.equipment_checklist_id=me.equipment_checklist_id AND o.id<>me.id\n"
            " WHERE me.id=NEW.session_id AND me.organization_id=NEW.organization_id\n"
            + _still_in_progress()
            + ")",
            "another session of this asset checklist is in progress",
        )
        + "END IF;\nEND"
    ),
    # A correction keeps what the first check had, so only its result is judged: it may follow a
    # retirement, the end of the checklist or the removal of the item (EQC-5, EQC-13).
    "cya_check_record_asset_bi": (
        "CREATE TRIGGER cya_check_record_asset_bi BEFORE INSERT ON check_record\n"
        "FOR EACH ROW PRECEDES cya_check_record_bi BEGIN\n"
        "DECLARE v_kind, v_status VARCHAR(20);\n"
        "DECLARE v_unit VARCHAR(40);\n"
        "DECLARE v_expected INT UNSIGNED;\n"
        "DECLARE v_lowest, v_highest DECIMAL(12,3);\n"
        "DECLARE v_same_place BOOLEAN;\n"
        "IF NEW.asset_id IS NOT NULL THEN\n"
        "SELECT a.status, a.place_kind<=>NEW.place_kind AND a.location_id<=>NEW.place_location_id\n"
        " AND a.place_vehicle_id<=>NEW.place_vehicle_id\n"
        " AND BINARY a.place_name<=>BINARY NEW.place_name\n"
        " INTO v_status, v_same_place FROM property_asset a\n"
        " WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        "SELECT i.kind, i.expected_count, i.measurement_unit, i.measurement_min, i.measurement_max\n"
        " INTO v_kind, v_expected, v_unit, v_lowest, v_highest\n"
        " FROM equipment_checklist_version_item i WHERE i.organization_id=NEW.organization_id\n"
        " AND i.version_id=NEW.asset_item_version_id AND i.item_id=NEW.asset_item_id\n"
        " AND i.asset_id=NEW.asset_id;\n"
        + _refuse("v_kind IS NULL", "check item is not in the version")
        + _refuse(RESULT, "check result does not fit the item")
        + "IF NEW.predecessor_check_id IS NULL THEN\n"
        + _refuse(
            "v_status IS NULL OR v_status IN ('RETIRED','WRITTEN_OFF')",
            "checked asset is not in use",
        )
        + _refuse("NOT v_same_place", "check place is not the place of the asset")
        + _refuse(
            "EXISTS (SELECT 1 FROM equipment_checklist_end x\n"
            " JOIN equipment_checklist_version v ON v.organization_id=x.organization_id\n"
            "  AND v.checklist_id=x.checklist_id\n"
            " WHERE x.organization_id=NEW.organization_id AND v.id=NEW.asset_item_version_id)",
            "checklist has ended",
        )
        # A session keeps the version it was opened with.
        + _refuse(
            "NEW.session_id IS NULL AND " + _not_in_force("asset_item_version_id", "recorded_at"),
            "check version is not in force",
        )
        + "END IF;\nEND IF;\nEND"
    ),
}


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        for table, row in SUBJECTS.items():
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM `{table}` WHERE `asset_id` IS NOT NULL)")
            if cursor.fetchone()[0]:
                raise RuntimeError(
                    f"cannot reverse cya_module_links while {row} is about an asset (issue #837)"
                )


def _names(columns):
    return ",".join(f"`{column}`" for column in ("organization_id", *columns))


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checks", "0005_asset_checks"),
        ("cya_equipment_maintenance", "0002_database_rules"),
        ("cya_inspections", "0004_asset_sessions"),
        ("cya_inventory", "0016_service_vendors"),
        ("cya_module_links", "0010_asset_problems"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY ({_names(columns)}) "
                f"REFERENCES `{target}` ({_names(parents)}) ON DELETE RESTRICT ON UPDATE RESTRICT"
                for table, name, columns, target, parents in KEYS
            ],
            # MariaDB keeps the key's index; without the column it would hold the name.
            reverse_sql=[
                statement
                for table, name, *_rest in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
