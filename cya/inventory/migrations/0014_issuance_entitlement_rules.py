"""Database rules for issuance policies and entitlements (SPEC 10.13 PROP-13, issue #618): the
organization-scoped keys, the command-receipt insert guards, consecutive versions and changes, and
the append-only triggers. ``size_preference`` holds current values and is only ever updated."""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

ROLES = '\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\''
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
GROUP = "eligibility_group"
MEMBERSHIP = "eligibility_membership"
TEMPLATE = "issuance_template"
LINE = "issuance_template_line"
EXCEPTION = "issuance_exception"
SIZE = "size_preference"
ORGANIZATION_KEYS = (
    ("actor_user_id", "user", "actor_org_fk"),
    ("command_id", "command_receipt", "command_org_fk"),
)
SUBJECT_KEYS = (
    ("item_id", "catalog_item", "item_org_fk"),
    ("variant_id", "catalog_variant", "variant_org_fk"),
)
RECIPIENT_KEY = ("recipient_id", "recipient", "recipient_org_fk")
# (table, constraint prefix, organization-scoped keys)
TABLES = (
    (GROUP, "elig_group", (*ORGANIZATION_KEYS, ("series_id", GROUP, "series_org_fk"))),
    (
        MEMBERSHIP,
        "elig_member",
        (*ORGANIZATION_KEYS, ("group_id", GROUP, "group_org_fk"), RECIPIENT_KEY),
    ),
    (
        TEMPLATE,
        "iss_template",
        (
            *ORGANIZATION_KEYS,
            ("series_id", TEMPLATE, "series_org_fk"),
            ("group_id", GROUP, "group_org_fk"),
        ),
    ),
    (
        LINE,
        "iss_line",
        (*ORGANIZATION_KEYS, ("template_id", TEMPLATE, "template_org_fk"), *SUBJECT_KEYS),
    ),
    (
        EXCEPTION,
        "iss_exception",
        (
            *ORGANIZATION_KEYS,
            ("grant_id", EXCEPTION, "grant_org_fk"),
            ("template_id", TEMPLATE, "template_org_fk"),
            RECIPIENT_KEY,
            *SUBJECT_KEYS,
        ),
    ),
)
SIZE_KEYS = (RECIPIENT_KEY, *SUBJECT_KEYS)


def _running(command, key, column="id"):
    """The row is written by its own running command (no audit row yet), whose response names it."""
    return f"""IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ({command})
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.{key}'))=NEW.{column}
 AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an issuance policy row is written by its command';
END IF;
"""


def _refuse(condition, message):
    return f"IF {condition}\nTHEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'; END IF;\n"


def _first(table, column):
    """``column`` names something other than the first version of a series."""
    return (
        f"NEW.{column} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {table} f "
        f"WHERE f.id=NEW.{column} AND f.series_id IS NULL)"
    )


def _next_version(table):
    return _refuse(_first(table, "series_id"), "a version belongs to a first version") + _refuse(
        f"NEW.revision <> 1+COALESCE((SELECT MAX(v.revision) FROM {table} v "
        "WHERE v.id=NEW.series_id OR v.series_id=NEW.series_id),0)",
        "issuance policy revision mismatch",
    )


SUBJECT = _refuse(
    "NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id AND i.kind='INVENTORY'"
    " AND i.tracking_mode IN ('RETURNABLE','INDIVIDUAL'))",
    "an issuance policy is for property",
)
VARIANT = _refuse(
    "NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v"
    " WHERE v.id=NEW.variant_id AND v.item_id=NEW.item_id)",
    "the variant is another item''s",
)
GUARDS = {
    GROUP: _running("'ELIGIBILITY_GROUP_SET'", "version_id") + _next_version(GROUP),
    MEMBERSHIP: _running("'ELIGIBILITY_MEMBER_SET'", "membership_id")
    + _refuse(_first(GROUP, "group_id"), "a membership names a first version")
    + _refuse(
        f"NEW.sequence <> (SELECT COALESCE(MAX(m.sequence),0)+1 FROM {MEMBERSHIP} m"
        " WHERE m.group_id=NEW.group_id AND m.recipient_id=NEW.recipient_id)",
        "membership sequence mismatch",
    )
    + _refuse(
        f"NEW.member = COALESCE((SELECT m.member FROM {MEMBERSHIP} m WHERE m.group_id=NEW.group_id"
        " AND m.recipient_id=NEW.recipient_id ORDER BY m.sequence DESC LIMIT 1),0)",
        "a membership row changes it",
    ),
    TEMPLATE: _running("'ISSUANCE_TEMPLATE_SET'", "version_id")
    + _next_version(TEMPLATE)
    + _refuse(_first(GROUP, "group_id"), "a template names a first version"),
    LINE: _running("'ISSUANCE_TEMPLATE_SET'", "version_id", "template_id") + SUBJECT + VARIANT,
    EXCEPTION: _running(
        "'ISSUANCE_EXCEPTION_GRANT','ISSUANCE_EXCEPTION_REVOKE'",
        "row_id",
    )
    + _refuse(
        "(NEW.grant_id IS NULL) <> EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
        " AND r.command_type='ISSUANCE_EXCEPTION_GRANT')",
        "an exception step does not match its command",
    )
    + _refuse(_first(TEMPLATE, "template_id"), "an exception names a first version")
    + SUBJECT
    + VARIANT
    + _refuse(
        f"NEW.grant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {EXCEPTION} g"
        " WHERE g.id=NEW.grant_id AND g.grant_id IS NULL AND g.recipient_id=NEW.recipient_id"
        " AND g.template_id=NEW.template_id AND g.item_id=NEW.item_id"
        " AND g.variant_id<=>NEW.variant_id AND g.kind=NEW.kind AND g.quantity<=>NEW.quantity"
        " AND g.ends_on<=>NEW.ends_on)",
        "a revocation repeats its exception",
    ),
}


def _key(table, prefix, column, target, suffix):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_{suffix}` FOREIGN KEY "
        f"(`organization_id`,`{column}`) REFERENCES `{target}` (`organization_id`,`id`) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


def _check(table, prefix, suffix, condition):
    return f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_{suffix}` CHECK ({condition})"


def _forward():
    statements = []
    uuid_check = f"cast(`id` as char charset binary) regexp {UUID}"
    for table, prefix, keys in TABLES:
        statements += [_key(table, prefix, *key) for key in keys]
        statements += [
            _check(table, prefix, "uuid", uuid_check),
            _check(table, prefix, "custom", "json_type(`actor_custom_roles_at_time`) = 'ARRAY'"),
            _check(
                table,
                prefix,
                "roles",
                "json_type(`actor_roles_at_time`) = 'ARRAY' and "
                "json_length(`actor_roles_at_time`) <= 6 and "
                f"json_contains({ROLES},`actor_roles_at_time`)",
            ),
        ]
        statements += [
            f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} ON `{table}` FOR EACH ROW "
            "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
            for event, suffix in (("UPDATE", "bu"), ("DELETE", "bd"))
        ]
        statements.append(
            f"CREATE TRIGGER `cya_{table}_bi` BEFORE INSERT ON `{table}` FOR EACH ROW BEGIN\n"
            f"{GUARDS[table]}END"
        )
    statements += [_key(SIZE, "size_pref", *key) for key in SIZE_KEYS]
    statements += [
        _check(SIZE, "size_pref", "uuid", uuid_check),
        _check(SIZE, "size_pref", "one", "`variant_id` is null or `size` = ''"),
        f"CREATE TRIGGER `cya_{SIZE}_immutable_bu` BEFORE UPDATE ON `{SIZE}` FOR EACH ROW BEGIN\n"
        + _refuse(
            "NOT (OLD.id<=>NEW.id AND OLD.organization_id<=>NEW.organization_id"
            " AND OLD.recipient_id<=>NEW.recipient_id AND OLD.item_id<=>NEW.item_id"
            " AND NEW.revision=OLD.revision+1)",
            "a size preference keeps its person and item",
        )
        + VARIANT
        + "END",
    ]
    return statements


def _reverse():
    statements = [
        f"DROP TRIGGER IF EXISTS `cya_{SIZE}_immutable_bu`",
        *(f"ALTER TABLE `{SIZE}` DROP CONSTRAINT `size_pref_{name}`" for name in ("one", "uuid")),
        *(
            f"ALTER TABLE `{SIZE}` DROP FOREIGN KEY `size_pref_{suffix}`"
            for _column, _target, suffix in reversed(SIZE_KEYS)
        ),
    ]
    for table, prefix, keys in reversed(TABLES):
        statements += [
            f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`" for suffix in ("bi", "bd", "bu")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP CONSTRAINT `{prefix}_{suffix}`"
            for suffix in ("roles", "custom", "uuid")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP FOREIGN KEY `{prefix}_{suffix}`"
            for _column, _target, suffix in reversed(keys)
        ]
    return statements


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in (
        "EligibilityGroup",
        "EligibilityMembership",
        "IssuanceTemplate",
        "IssuanceTemplateLine",
        "IssuanceException",
        "SizePreference",
    ):
        if apps.get_model("cya_inventory", name)._default_manager.using(alias).exists():
            raise RuntimeError("cannot reverse while issuance policies hold rows (issue #618)")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0013_issuance_entitlements")]

    operations = [
        migrations.RunSQL(sql=_forward(), reverse_sql=_reverse()),
        SyncAuditTargetGuard(
            reverse_drops=(
                "ELIGIBILITY_GROUP",
                "ISSUANCE_TEMPLATE",
                "ISSUANCE_EXCEPTION",
                "SIZE_PREFERENCE",
            )
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
