"""Database rules of Purchasing's lists and allocations (SPEC 20.0.0 PAL-1 to PAL-4, #622)."""

from django.db import migrations

UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
_WRITTEN = {"command_id": "command_receipt", "actor_user_id": "user"}
LISTS = {
    "category": "CATEGORY",
    "cost_center": "COST_CENTER",
    "project": "PROJECT",
    "location": "LOCATION",
}
# table: (constraint prefix, columns that are ids and may be null, {column: table it refers to})
TABLES = {
    "purchasing_list_value": ("purch_val", ("id",), _WRITTEN),
    "purchasing_list_value_version": (
        "purch_val_v",
        ("id", "storage_location_id"),
        {**_WRITTEN, "value_id": "purchasing_list_value", "parent_id": "purchasing_list_value"},
    ),
    "purchase_allocation": ("purch_alloc", ("id",), _WRITTEN),
    "purchase_allocation_part": (
        "purch_part",
        ("id", "allocation_id", "vehicle_id", "asset_id", "storage_location_id"),
        # No key to the allocation: it is written after its parts (see its trigger below).
        {f"{field}_id": "purchasing_list_value" for field in LISTS},
    ),
}


def _constraints():
    """(table, name, definition, whether it is a foreign key)."""
    found = []
    for table, (prefix, ids, keys) in TABLES.items():
        for column, target in keys.items():
            found.append(
                (
                    table,
                    f"{prefix}_{column.removesuffix('_id')}_org_fk",
                    f"FOREIGN KEY (`organization_id`,`{column}`) REFERENCES `{target}` "
                    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
                    True,
                )
            )
        for column in ids:
            found.append(
                (
                    table,
                    f"cya_{prefix}_{column}_uuid",
                    f"CHECK (cast(`{column}` as char charset binary) regexp {UUID})",
                    False,
                )
            )
    for table in ("purchasing_list_value_version", "purchase_allocation"):
        found.append(
            (
                table,
                f"cya_{TABLES[table][0]}_roles",
                "CHECK (json_type(`actor_roles_at_time`) = 'ARRAY' and "
                "json_length(`actor_roles_at_time`) <= 6 and "
                'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER",'
                '"ADMINISTRATOR"]\',`actor_roles_at_time`))',
                False,
            )
        )
    found.append(
        (
            "purchasing_list_value_version",
            "cya_purch_val_v_custom_roles",
            "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
            False,
        )
    )
    return found


CONSTRAINTS = _constraints()


def _refuse(condition, message):
    return (
        f"  IF {condition} THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"
    )


def _receipt(commands):
    return _refuse(
        "NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id "
        "AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at "
        "AND r.actor_user_id=NEW.actor_user_id AND r.service_identity IS NULL "
        f"AND {commands})",
        "purchasing receipt attribution mismatch",
    )


def _insert(table, body):
    return (
        f"CREATE TRIGGER `cya_{table}_bi` BEFORE INSERT ON `{table}`\nFOR EACH ROW BEGIN\n{body}END"
    )


VALUE = "SELECT 1 FROM purchasing_list_value v WHERE v.organization_id=NEW.organization_id AND "
VERSION = (
    "SELECT 1 FROM purchasing_list_value_version p WHERE p.organization_id=NEW.organization_id AND "
)
# The newest revision of a value: no later one exists.
NEWEST = (
    "NOT EXISTS (SELECT 1 FROM purchasing_list_value_version q "
    "WHERE q.organization_id=p.organization_id AND q.value_id=p.value_id AND q.revision>p.revision)"
)
SAME_TEXT = (
    "BINARY p.name=BINARY NEW.name AND p.parent_id<=>NEW.parent_id "
    "AND BINARY p.address=BINARY NEW.address AND p.storage_location_id<=>NEW.storage_location_id"
)
# What the lists allow, as in cya/purchasing/models.py and lists.py.
MAX_DEPTH = 5
MAX_ACTIVE = 1000
# Other values of the same list that are in use now.
OTHERS_IN_USE = (
    "FROM purchasing_list_value v JOIN purchasing_list_value u "
    "ON u.organization_id=v.organization_id AND BINARY u.kind=BINARY v.kind AND u.id<>v.id "
    "JOIN purchasing_list_value_version p ON p.organization_id=u.organization_id "
    "AND p.value_id=u.id AND p.active "
    f"WHERE v.organization_id=NEW.organization_id AND v.id=NEW.value_id AND {NEWEST}"
)
# How many values are above the new revision, and how many levels it has with those beneath it.
# Each walk stops one step past the limit, so it ends even if the stored rows form a circle.
ABOVE = (
    "(WITH RECURSIVE above (id, levels) AS (SELECT NEW.parent_id, 1 UNION ALL "
    "SELECT p.parent_id, above.levels+1 FROM above JOIN purchasing_list_value_version p "
    "ON p.organization_id=NEW.organization_id AND p.value_id=above.id "
    f"WHERE p.parent_id IS NOT NULL AND above.levels<={MAX_DEPTH} AND {NEWEST}) "
    "SELECT MAX(levels) FROM above WHERE id IS NOT NULL)"
)
BENEATH = (
    "WITH RECURSIVE beneath (id, levels) AS (SELECT NEW.value_id, 1 UNION ALL "
    "SELECT p.value_id, beneath.levels+1 FROM beneath JOIN purchasing_list_value_version p "
    "ON p.organization_id=NEW.organization_id AND p.parent_id=beneath.id "
    f"WHERE beneath.levels<={MAX_DEPTH} AND {NEWEST}) "
)
VERSION_COMMANDS = (
    "((NEW.event='CREATED' AND r.command_type='PURCHASING_LIST_VALUE_CREATE') "
    "OR (NEW.event='CHANGED' AND r.command_type='PURCHASING_LIST_VALUE_CHANGE') "
    "OR (NEW.event='RETIRED' AND r.command_type='PURCHASING_LIST_VALUE_RETIRE') "
    "OR (NEW.event='RESTORED' AND r.command_type='PURCHASING_LIST_VALUE_RESTORE'))"
)
INSERT_TRIGGERS = (
    _insert("purchasing_list_value", _receipt("r.command_type='PURCHASING_LIST_VALUE_CREATE'")),
    _insert(
        "purchasing_list_value_version",
        _refuse(
            "NEW.revision <> (SELECT COALESCE(MAX(p.revision),0)+1 "
            "FROM purchasing_list_value_version p "
            "WHERE p.organization_id=NEW.organization_id AND p.value_id=NEW.value_id)",
            "purchasing list revision mismatch",
        )
        # A retired value can only be restored; one in use cannot be restored (PAL-3).
        + _refuse(
            f"NEW.revision>1 AND NOT EXISTS ({VERSION}p.value_id=NEW.value_id "
            "AND p.revision=NEW.revision-1 AND p.active=(NEW.event<>'RESTORED'))",
            "a purchasing list value cannot change that way",
        )
        + _refuse(
            f"NEW.event IN ('RETIRED','RESTORED') AND NOT EXISTS ({VERSION}p.value_id=NEW.value_id "
            f"AND p.revision=NEW.revision-1 AND {SAME_TEXT})",
            "retiring or restoring a purchasing list value changes nothing else",
        )
        + _refuse(
            "NEW.parent_id IS NOT NULL AND (NEW.parent_id=NEW.value_id OR NOT EXISTS ("
            "SELECT 1 FROM purchasing_list_value v JOIN purchasing_list_value u "
            "ON u.organization_id=v.organization_id AND BINARY u.kind=BINARY v.kind "
            "WHERE v.organization_id=NEW.organization_id AND v.id=NEW.value_id "
            "AND u.id=NEW.parent_id))",
            "a purchasing list value stands under another of its own list",
        )
        # Nothing in use stands under something that is not.
        + _refuse(
            f"NEW.active AND NEW.parent_id IS NOT NULL AND NOT EXISTS ({VERSION}"
            f"p.value_id=NEW.parent_id AND p.active AND {NEWEST})",
            "a purchasing list value in use stands under one in use",
        )
        + _refuse(
            f"NOT NEW.active AND EXISTS ({VERSION}p.parent_id=NEW.value_id AND p.active AND {NEWEST})",
            "purchasing list values under this one are in use",
        )
        + _refuse(
            "NEW.active AND NEW.parent_id IS NOT NULL AND EXISTS "
            f"({BENEATH}SELECT 1 FROM beneath WHERE id=NEW.parent_id)",
            "a purchasing list value cannot stand beneath itself",
        )
        + _refuse(
            f"NEW.active AND COALESCE({ABOVE},0) + ({BENEATH}SELECT MAX(levels) FROM beneath) "
            f"> {MAX_DEPTH}",
            "a purchasing list has at most five levels",
        )
        + _refuse(
            f"NEW.active AND EXISTS (SELECT 1 {OTHERS_IN_USE} AND p.parent_id<=>NEW.parent_id "
            "AND BINARY LOWER(p.name)=BINARY LOWER(NEW.name))",
            "a purchasing list value in the same place has this name",
        )
        + _refuse(
            "NEW.event IN ('CREATED','RESTORED') AND "
            f"(SELECT COUNT(*) {OTHERS_IN_USE}) >= {MAX_ACTIVE}",
            "a purchasing list has at most 1000 values in use",
        )
        # Only a purchasing location has a delivery address, and always (PAL-4).
        + _refuse(
            f"(NEW.address REGEXP '[^[:space:]]') <> EXISTS ({VALUE}v.id=NEW.value_id "
            "AND v.kind='LOCATION') OR (NEW.storage_location_id IS NOT NULL "
            f"AND NOT EXISTS ({VALUE}v.id=NEW.value_id AND v.kind='LOCATION'))",
            "only a purchasing location has an address and a storage location",
        )
        + _receipt(VERSION_COMMANDS),
    ),
    # The parts are written first and the allocation last, so that one with a part missing never
    # exists (PAL-2): MariaDB has no check that waits for the end of a transaction. Parts whose
    # allocation was never written are not an allocation, and nothing can name them.
    _insert(
        "purchase_allocation",
        _refuse(
            "NEW.part_count <> (SELECT COUNT(*) FROM purchase_allocation_part p "
            "WHERE p.organization_id=NEW.organization_id AND p.allocation_id=NEW.id)",
            "a purchase allocation is written after all of its parts",
        )
        + _refuse(
            "NEW.total <> (SELECT SUM(p.share) FROM purchase_allocation_part p "
            "WHERE p.organization_id=NEW.organization_id AND p.allocation_id=NEW.id)",
            "purchase allocation parts do not add up",
        )
        # The commands of requests and orders (issues #627 and #629) are added with their tables.
        + _receipt("r.command_type='PURCHASE_ALLOCATION_SET'"),
    ),
    _insert(
        "purchase_allocation_part",
        _refuse(
            "EXISTS (SELECT 1 FROM purchase_allocation a WHERE a.id=NEW.allocation_id)",
            "a purchase allocation has the parts it was written with",
        )
        + _refuse(
            "NEW.ordinal <> (SELECT COUNT(*)+1 FROM purchase_allocation_part p "
            "WHERE p.organization_id=NEW.organization_id AND p.allocation_id=NEW.allocation_id)",
            "purchase allocation parts are written in order",
        )
        + "".join(
            _refuse(
                f"NEW.{field}_id IS NOT NULL AND NOT EXISTS ({VALUE}v.id=NEW.{field}_id "
                f"AND v.kind='{kind}')",
                "a purchase allocation names a value of another list",
            )
            for field, kind in LISTS.items()
        ),
    ),
)
APPEND_ONLY = tuple(
    f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} ON `{table}` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    for table in TABLES
    for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
)


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in ("PurchasingListValue", "PurchaseAllocationPart"):
        if apps.get_model("cya_purchasing", name).objects.using(alias).exists():
            raise RuntimeError("cannot reverse the Purchasing rules while their tables hold rows")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_purchasing", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` {definition}"
                for table, name, definition, _is_key in CONSTRAINTS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP {'FOREIGN KEY' if is_key else 'CONSTRAINT'} `{name}`"
                for table, name, _definition, is_key in reversed(CONSTRAINTS)
            ],
        ),
        migrations.RunSQL(
            sql=[*INSERT_TRIGGERS, *APPEND_ONLY],
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`"
                for table in reversed(TABLES)
                for suffix in ("bd", "bu", "bi")
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
