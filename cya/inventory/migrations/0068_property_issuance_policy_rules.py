"""Database rules for property issuance policies and entitlements (SPEC 10.13 PROP-13; issue #618).

- All six event tables are append-only with command, actor and sequence checks.
- Composite tenant foreign keys bind every child row to the same organization.
- The audit targets admit ``ELIGIBILITY_GROUP``, ``ELIGIBILITY_GROUP_MEMBER``,
  ``ISSUANCE_TEMPLATE``, ``ISSUANCE_TEMPLATE_LINE``, ``SIZE_PREFERENCE`` and
  ``ISSUANCE_EXCEPTION``.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_rewrite = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")._rewrite
_latest = importlib.import_module("cya.inventory.migrations.0066_property_audit_rules")
_tenant_fk = _suppliers._tenant_fk
_append_only = _withdrawals._append_only
_event_checks = _withdrawals._event_checks

TARGETS = (
    "ELIGIBILITY_GROUP",
    "ELIGIBILITY_GROUP_MEMBER",
    "ISSUANCE_TEMPLATE",
    "ISSUANCE_TEMPLATE_LINE",
    "SIZE_PREFERENCE",
    "ISSUANCE_EXCEPTION",
)
COMMAND_TYPES = (
    "ELIGIBILITY_GROUP_CREATE",
    "ELIGIBILITY_GROUP_UPDATE",
    "ELIGIBILITY_GROUP_SET_ACTIVE",
    "ELIGIBILITY_GROUP_MEMBER_ADD",
    "ELIGIBILITY_GROUP_MEMBER_REMOVE",
    "ISSUANCE_TEMPLATE_CREATE",
    "ISSUANCE_TEMPLATE_UPDATE",
    "ISSUANCE_TEMPLATE_SET_ACTIVE",
    "ISSUANCE_TEMPLATE_LINE_ADD",
    "ISSUANCE_TEMPLATE_LINE_UPDATE",
    "ISSUANCE_TEMPLATE_LINE_SET_ACTIVE",
    "SIZE_PREFERENCE_SET",
    "SIZE_PREFERENCE_CLEAR",
    "ISSUANCE_EXCEPTION_GRANT",
    "ISSUANCE_EXCEPTION_REVOKE",
)

# --- Audit target rewrite: re-anchor here on rebase -----------------------------------------------
KEPT_TARGETS = (*_latest.KEPT_TARGETS, *_latest.TARGETS)
_TARGET_TABLES = (
    ("ELIGIBILITY_GROUP", "eligibility_group", "eg"),
    ("ELIGIBILITY_GROUP_MEMBER", "eligibility_group_member", "egm"),
    ("ISSUANCE_TEMPLATE", "issuance_template", "it"),
    ("ISSUANCE_TEMPLATE_LINE", "issuance_template_line", "itl"),
    ("SIZE_PREFERENCE", "size_preference", "sp"),
    ("ISSUANCE_EXCEPTION", "issuance_exception", "ie"),
)
AUDIT_TARGET_CHECK = _rewrite(
    _latest.AUDIT_TARGET_CHECK,
    [
        (
            "'PROPERTY_AUDIT','PROPERTY_AUDIT_SCHEDULE')",
            "'PROPERTY_AUDIT','PROPERTY_AUDIT_SCHEDULE',"
            + ",".join(f"'{target}'" for target in TARGETS)
            + ")",
        )
    ],
)
CREATE_AUDIT_TARGET_GUARD = _rewrite(
    _latest.CREATE_AUDIT_TARGET_GUARD,
    [
        (
            " SELECT 1 FROM property_audit_schedule ps WHERE ps.id=NEW.target_id AND "
            "ps.organization_id=NEW.organization_id)) THEN",
            " SELECT 1 FROM property_audit_schedule ps WHERE ps.id=NEW.target_id AND "
            "ps.organization_id=NEW.organization_id))\n"
            + "\n".join(
                f" OR (NEW.target_type = '{target}' AND NOT EXISTS (\n"
                f" SELECT 1 FROM {table} {alias} WHERE {alias}.id=NEW.target_id AND "
                f"{alias}.organization_id=NEW.organization_id))"
                for target, table, alias in _TARGET_TABLES
            )
            + " THEN",
        )
    ],
)
if any(
    f"'{kept}'" not in text
    for kept in (*KEPT_TARGETS, *TARGETS)
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
):
    raise RuntimeError("issuance policy audit target rewrite did not apply")
AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _latest.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_latest.AUDIT_TARGET_CHECK})",
]
# --- End audit target rewrite ---------------------------------------------------------------------

SQL = [
    # Tenant FKs for headers and memberships
    _tenant_fk("eligibility_group_member", "group_id", "eligibility_group", "elig_mbr_grp_org_fk"),
    _tenant_fk("eligibility_group_member", "recipient_id", "recipient", "elig_mbr_rcp_org_fk"),
    _tenant_fk(
        "issuance_template", "eligibility_group_id", "eligibility_group", "iss_tpl_grp_org_fk"
    ),
    _tenant_fk("issuance_template_line", "template_id", "issuance_template", "iss_line_tpl_org_fk"),
    _tenant_fk("issuance_template_line", "item_id", "catalog_item", "iss_line_item_org_fk"),
    _tenant_fk("issuance_template_line", "variant_id", "catalog_variant", "iss_line_var_org_fk"),
    _tenant_fk("size_preference", "recipient_id", "recipient", "size_pref_rcp_org_fk"),
    _tenant_fk("size_preference", "item_id", "catalog_item", "size_pref_item_org_fk"),
    _tenant_fk(
        "size_preference", "preferred_variant_id", "catalog_variant", "size_pref_var_org_fk"
    ),
    _tenant_fk("issuance_exception", "recipient_id", "recipient", "iss_exc_rcp_org_fk"),
    _tenant_fk(
        "issuance_exception", "template_line_id", "issuance_template_line", "iss_exc_line_org_fk"
    ),
    # Event tables: tenant FKs, event checks, append-only guards
    _tenant_fk(
        "eligibility_group_event", "group_id", "eligibility_group", "elig_grp_evt_grp_org_fk"
    ),
    *_event_checks("eligibility_group_event", "elig_grp_evt"),
    *_append_only("eligibility_group_event", "cya_eligibility_group_evt"),
    _tenant_fk(
        "eligibility_group_member_event",
        "member_id",
        "eligibility_group_member",
        "elig_mbr_evt_mbr_org_fk",
    ),
    *_event_checks("eligibility_group_member_event", "elig_mbr_evt"),
    *_append_only("eligibility_group_member_event", "cya_eligibility_group_mbr_evt"),
    _tenant_fk(
        "issuance_template_event", "template_id", "issuance_template", "iss_tpl_evt_tpl_org_fk"
    ),
    *_event_checks("issuance_template_event", "iss_tpl_evt"),
    *_append_only("issuance_template_event", "cya_issuance_template_evt"),
    _tenant_fk(
        "issuance_template_line_event",
        "line_id",
        "issuance_template_line",
        "iss_line_evt_line_org_fk",
    ),
    *_event_checks("issuance_template_line_event", "iss_line_evt"),
    *_append_only("issuance_template_line_event", "cya_issuance_template_line_evt"),
    _tenant_fk(
        "size_preference_event", "preference_id", "size_preference", "size_pref_evt_pref_org_fk"
    ),
    *_event_checks("size_preference_event", "size_pref_evt"),
    *_append_only("size_preference_event", "cya_size_preference_evt"),
    _tenant_fk(
        "issuance_exception_event", "exception_id", "issuance_exception", "iss_exc_evt_exc_org_fk"
    ),
    *_event_checks("issuance_exception_event", "iss_exc_evt"),
    *_append_only("issuance_exception_event", "cya_issuance_exception_evt"),
    *AUDIT_SQL,
]

_TENANT_FKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in SQL
    if " FOREIGN KEY (organization_id," in statement
]
_POLICY_SQL = [statement for statement in SQL if statement not in AUDIT_SQL]
_CHECKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in _POLICY_SQL
    if statement.startswith("ALTER TABLE")
    and " ADD CONSTRAINT " in statement
    and " FOREIGN KEY " not in statement
]
_TRIGGERS = [
    statement.split("`")[1] for statement in _POLICY_SQL if statement.startswith("CREATE TRIGGER")
]
REVERSE_SQL = [
    *(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`" for table, name in _TENANT_FKS),
    *(f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`" for table, name in _TENANT_FKS),
    *AUDIT_REVERSE_SQL,
    *(f"DROP TRIGGER `{name}`" for name in reversed(_TRIGGERS)),
    *(f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`" for table, name in reversed(_CHECKS)),
]


def refuse_reverse_with_issuance_policy_rows(apps, schema_editor):
    """Refuse to drop issuance policy tables while records, history or commands exist."""
    alias = schema_editor.connection.alias
    for name in (
        "EligibilityGroup",
        "EligibilityGroupEvent",
        "EligibilityGroupMember",
        "EligibilityGroupMemberEvent",
        "IssuanceTemplate",
        "IssuanceTemplateEvent",
        "IssuanceTemplateLine",
        "IssuanceTemplateLineEvent",
        "SizePreference",
        "SizePreferenceEvent",
        "IssuanceException",
        "IssuanceExceptionEvent",
    ):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse issuance policies while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type__in=TARGETS).exists():
        raise RuntimeError("cannot reverse issuance policies while audit events refer to them")
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError("cannot reverse issuance policies while policy command receipts exist")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0067_property_issuance_policies")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_issuance_policy_rows),
    ]
