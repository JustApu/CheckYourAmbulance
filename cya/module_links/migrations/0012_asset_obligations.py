"""Keys and guards from an asset's obligations to its checklist and schedule (SPEC EQC-9, #838).

They are triggers of their own, beside those that the owning apps install for both kinds, because
they read tables of Equipment maintenance and of Inventory. Each takes the lock on the asset first,
as in 0011: what it reads after the wait is what the other command committed.
"""

from django.db import migrations, router

KEYS = (
    ("obligation", "obligation_asset_fk", ("asset_id",), "property_asset", ("id",)),
    (
        "obligation",
        "obligation_asset_item_fk",
        ("asset_item_version_id", "asset_item_id", "asset_id"),
        "equipment_checklist_version_item",
        ("version_id", "item_id", "asset_id"),
    ),
    (
        "obligation",
        "obligation_check_schedule_fk",
        ("check_schedule_id", "asset_id"),
        "equipment_check_schedule",
        ("id", "asset_id"),
    ),
    ("obligation_selection", "selection_asset_fk", ("asset_id",), "property_asset", ("id",)),
)


def _refuse(condition, message):
    return f"IF {condition}\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"


def _version_in_force(version, checklist, instant, known):
    """`version` is the checklist's version at that instant, as published by `known` (EQC-5)."""
    return f"""{version}=(SELECT v.id FROM equipment_checklist_version v
 JOIN equipment_checklist_version_publication p
  ON p.organization_id=v.organization_id AND p.version_id=v.id
 WHERE v.organization_id=NEW.organization_id AND v.checklist_id={checklist}
 AND v.effective_at<={instant} AND p.recorded_at<={known}
 ORDER BY v.effective_at DESC LIMIT 1)"""


def _ended(known):
    """When a check of v_at is too late for an obligation of v_item. v_next, v_checklist and
    v_revision are of the obligation and its schedule. Which window another schedule opened first
    is read from the obligations that were selected by `known`."""
    return (
        # The limit is the next window of the obligation's own schedule, or, when another schedule
        # was in force before that, the first window which that one opened.
        _refuse(
            "v_at>=v_next AND NOT EXISTS (SELECT 1 FROM equipment_check_schedule n\n"
            " WHERE n.organization_id=NEW.organization_id AND n.checklist_id=v_checklist\n"
            " AND n.revision>v_revision AND n.event='SET' AND n.effective_at<v_next)",
            "check is in the next window",
        )
        + _refuse(
            "EXISTS (SELECT 1 FROM equipment_check_schedule n\n"
            " WHERE n.organization_id=NEW.organization_id AND n.checklist_id=v_checklist\n"
            " AND n.revision>v_revision AND n.effective_at<=v_at AND (n.event<>'SET'\n"
            "  OR EXISTS (SELECT 1 FROM obligation o JOIN obligation_selection s\n"
            f"    ON s.selected_obligation_id=o.id AND s.recorded_at<={known}\n"
            "   WHERE o.organization_id=NEW.organization_id AND o.check_schedule_id=n.id\n"
            "   AND o.asset_item_id=v_item AND o.early_at<=v_at\n"
            "   AND NOT EXISTS (SELECT 1 FROM obligation_selection l\n"
            "    WHERE l.organization_id=s.organization_id AND l.asset_id=s.asset_id\n"
            "    AND l.asset_item_id=s.asset_item_id AND l.due_at=s.due_at\n"
            f"    AND l.sequence>s.sequence AND l.recorded_at<={known}))))",
            "check is after a change of schedule",
        )
        + _refuse(
            "EXISTS (SELECT 1 FROM equipment_checklist_end x\n"
            " WHERE x.organization_id=NEW.organization_id AND x.checklist_id=v_checklist\n"
            " AND x.recorded_at<=v_at)",
            "check is after the end of the checklist",
        )
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM equipment_checklist_version_item i\n"
            " WHERE i.organization_id=NEW.organization_id AND i.item_id=v_item AND "
            + _version_in_force("i.version_id", "v_checklist", "v_at", "v_at")
            + ")",
            "check item is no longer on the checklist",
        )
    )


_ID = "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin"
TRIGGERS = {
    # The window of a first due time can have opened before anything was owed. Then early_at is the
    # later moment, and the version in force at that moment governs.
    "cya_obligation_asset_bi": (
        "CREATE TRIGGER cya_obligation_asset_bi BEFORE INSERT ON obligation\n"
        "FOR EACH ROW PRECEDES cya_obligation_bi BEGIN\n"
        "DECLARE v_status VARCHAR(20);\n"
        f"DECLARE v_checklist {_ID};\n"
        "DECLARE v_effective DATETIME(6);\n"
        "IF NEW.asset_id IS NOT NULL THEN\n"
        "SELECT a.status INTO v_status FROM property_asset a\n"
        " WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        "SELECT s.checklist_id, s.effective_at INTO v_checklist, v_effective\n"
        " FROM equipment_check_schedule s WHERE s.id=NEW.check_schedule_id\n"
        " AND s.organization_id=NEW.organization_id AND s.asset_id=NEW.asset_id AND s.event='SET';\n"
        + _refuse(
            "v_status IS NULL OR v_status IN ('RETIRED','WRITTEN_OFF')",
            "obligation asset is not in use",
        )
        + _refuse(
            "v_effective IS NULL OR NEW.due_at<v_effective OR NEW.early_at<v_effective",
            "obligation is not of this schedule",
        )
        + _refuse(
            "NOT COALESCE("
            + _version_in_force(
                "NEW.asset_item_version_id", "v_checklist", "NEW.early_at", "NEW.recorded_at"
            )
            + ",FALSE)",
            "obligation version is not in force",
        )
        + _refuse(
            "EXISTS (SELECT 1 FROM equipment_checklist_end x\n"
            " WHERE x.organization_id=NEW.organization_id AND x.checklist_id=v_checklist)",
            "obligation checklist has ended",
        )
        + "END IF;\nEND"
    ),
    "cya_obligation_selection_asset_bi": (
        "CREATE TRIGGER cya_obligation_selection_asset_bi BEFORE INSERT ON obligation_selection\n"
        "FOR EACH ROW PRECEDES cya_obligation_selection_bi BEGIN\n"
        f"DECLARE v_locked {_ID};\n"
        "IF NEW.asset_id IS NOT NULL THEN\n"
        "SELECT a.id INTO v_locked FROM property_asset a\n"
        " WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        "END IF;\nEND"
    ),
    "cya_obligation_determination_asset_bi": (
        "CREATE TRIGGER cya_obligation_determination_asset_bi\n"
        "BEFORE INSERT ON obligation_determination\n"
        "FOR EACH ROW PRECEDES cya_obligation_determination_bi BEGIN\n"
        f"DECLARE v_asset {_ID} DEFAULT (SELECT o.asset_id FROM obligation o\n"
        " WHERE o.id=NEW.obligation_id AND o.organization_id=NEW.organization_id);\n"
        f"DECLARE v_locked, v_item, v_checklist {_ID};\n"
        "DECLARE v_at, v_next DATETIME(6);\n"
        "DECLARE v_revision INT UNSIGNED;\n"
        "IF v_asset IS NOT NULL THEN\n"
        "SELECT a.id INTO v_locked FROM property_asset a\n"
        " WHERE a.id=v_asset AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        # The link trigger did this for a check that has a link. One that is older than its obligation
        # has none (asset_links.made_before).
        "SELECT root.recorded_at, o.asset_item_id, o.next_opens_at, s.checklist_id, s.revision\n"
        " INTO v_at, v_item, v_next, v_checklist, v_revision\n"
        " FROM check_record c JOIN check_record root ON root.id=c.root_check_id\n"
        " JOIN obligation o ON o.id=NEW.obligation_id AND o.organization_id=NEW.organization_id\n"
        " JOIN equipment_check_schedule s ON s.id=o.check_schedule_id\n"
        " WHERE NEW.determination_type='SUPERVISOR_COMPLETED'\n"
        " AND c.id=JSON_UNQUOTE(JSON_EXTRACT(NEW.evaluated_inputs,'$.check_id'))\n"
        " AND c.organization_id=NEW.organization_id\n"
        " AND NOT EXISTS (SELECT 1 FROM check_obligation_link l WHERE l.check_id=root.id);\n"
        # No run succeeded just before this check, so what applied then was created later.
        "IF v_at IS NOT NULL THEN\n" + _ended("NEW.recorded_at") + "END IF;\n"
        "END IF;\nEND"
    ),
    # v_at is when the item was first checked: a correction counts where its first check did.
    "cya_check_obligation_link_asset_bi": (
        "CREATE TRIGGER cya_check_obligation_link_asset_bi BEFORE INSERT ON check_obligation_link\n"
        "FOR EACH ROW PRECEDES cya_check_obligation_link_bi BEGIN\n"
        f"DECLARE v_locked, v_item, v_checklist {_ID};\n"
        f"DECLARE v_asset {_ID} DEFAULT (SELECT c.asset_id FROM check_record c\n"
        " WHERE c.id=NEW.check_id AND c.organization_id=NEW.organization_id);\n"
        "DECLARE v_at, v_opens, v_next DATETIME(6);\n"
        "DECLARE v_revision INT UNSIGNED;\n"
        # Of every link, as the trigger after this one asks of a vehicle's: verify_audit_schema
        # wants the receipt tested by a guard of its own.
        + _refuse(
            "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id\n"
            " AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at\n"
            " AND r.actor_user_id=NEW.actor_user_id\n"
            " AND r.command_type IN ('CHECK_RECORD','CHECK_CORRECTION'))",
            "check obligation link scope mismatch",
        )
        + "IF v_asset IS NOT NULL THEN\n"
        "SELECT a.id INTO v_locked FROM property_asset a\n"
        " WHERE a.id=v_asset AND a.organization_id=NEW.organization_id FOR UPDATE;\n"
        "SELECT root.recorded_at, o.asset_item_id, o.early_at, o.next_opens_at, s.checklist_id,\n"
        " s.revision INTO v_at, v_item, v_opens, v_next, v_checklist, v_revision\n"
        " FROM check_record c JOIN check_record root ON root.id=c.root_check_id\n"
        " JOIN obligation o ON o.id=NEW.obligation_id AND o.organization_id=NEW.organization_id\n"
        "  AND o.asset_id=c.asset_id AND o.asset_item_id=c.asset_item_id\n"
        " JOIN equipment_check_schedule s ON s.id=o.check_schedule_id\n"
        " WHERE c.id=NEW.check_id AND c.organization_id=NEW.organization_id\n"
        " AND c.command_id=NEW.command_id AND c.recorded_at=NEW.recorded_at\n"
        " AND c.actor_user_id=NEW.actor_user_id;\n"
        + _refuse("v_at IS NULL", "check obligation link scope mismatch")
        # The windows of one schedule never overlap, so a check counts for one due time.
        + _refuse(
            "NEW.ordinal<>0 OR EXISTS (SELECT 1 FROM check_obligation_link x\n"
            " WHERE x.check_id=NEW.check_id)",
            "check of an asset has one obligation",
        )
        + _refuse(
            "NOT COALESCE(NEW.obligation_id=(SELECT s.selected_obligation_id\n"
            " FROM obligation_selection s JOIN obligation o ON o.id=NEW.obligation_id\n"
            " WHERE s.organization_id=NEW.organization_id AND s.asset_id=v_asset\n"
            " AND s.asset_item_id=v_item AND s.due_at=o.due_at AND s.recorded_at<=v_at\n"
            " ORDER BY s.sequence DESC LIMIT 1),FALSE)",
            "linked obligation is not the one in effect",
        )
        + _refuse("v_at<v_opens", "check is before the window")
        + _ended("v_at")
        + "END IF;\nEND"
    ),
}


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `obligation` WHERE `asset_id` IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_module_links while an obligation is about an asset (issue #838)"
            )


def _names(columns):
    return ",".join(f"`{column}`" for column in ("organization_id", *columns))


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checks", "0006_asset_links"),
        ("cya_conditions", "0003_asset_determinations"),
        ("cya_equipment_maintenance", "0002_database_rules"),
        ("cya_inventory", "0016_service_vendors"),
        ("cya_module_links", "0011_asset_checks"),
        ("cya_obligations", "0004_asset_obligations"),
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
