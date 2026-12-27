"""Share the existing property asset identity with Equipment maintenance (issue #811)."""

from importlib import import_module

from django.db import migrations, models

import cya.accounts.fields
import cya.inventory.models


def _asset_triggers():
    """Adapt the installed asset guards to the shared identity and place columns."""
    old = import_module("cya.inventory.migrations.0002_database_rules_reset").TRIGGERS
    result = {}

    def replace(sql, before, after, *, count=1):
        if sql.count(before) != count:
            raise RuntimeError("Unexpected prior property-asset trigger text")
        return sql.replace(before, after)

    item_check = """IF NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='INDIVIDUAL')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item is not individually tracked';
END IF;"""
    nullable_item_check = """IF NEW.item_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='INDIVIDUAL')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item is not individually tracked';
END IF;"""

    result["cya_property_asset_bi"] = replace(
        old["cya_property_asset_bi"], item_check, nullable_item_check
    )
    vehicle_guard = (
        "IF NEW.place_kind='VEHICLE' THEN SIGNAL SQLSTATE '45000' "
        "SET MESSAGE_TEXT = 'vehicle places require module link rules'; END IF;\n"
    )
    variant_check = (
        "IF NEW.variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v\n"
    )
    result["cya_property_asset_bi"] = replace(
        result["cya_property_asset_bi"], variant_check, vehicle_guard + variant_check
    )
    create_receipt = "AND r.command_type='PROPERTY_ASSET_CREATE' AND IFNULL(json_type(json_extract(r.response_body,'$.asset_id'))='STRING' AND BINARY json_unquote(json_extract(r.response_body,'$.asset_id')) = BINARY NEW.id, FALSE))"
    shared_create_receipt = (
        "AND ((r.command_type='PROPERTY_ASSET_CREATE' AND NEW.item_id IS NOT NULL AND NEW.home_location_id IS NOT NULL) OR "
        "(r.command_type='EQUIPMENT_ASSET_CREATE' AND NEW.item_id IS NULL AND NEW.home_location_id IS NULL)) "
        "AND IFNULL(json_type(json_extract(r.response_body,'$.asset_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(r.response_body,'$.asset_id')) = BINARY NEW.id, FALSE))"
    )
    result["cya_property_asset_bi"] = replace(
        result["cya_property_asset_bi"], create_receipt, shared_create_receipt
    )

    bu = old["cya_property_asset_bu"]
    bu = replace(bu, item_check, nullable_item_check)
    bu = replace(bu, variant_check, vehicle_guard + variant_check)
    fixed_identity = (
        "IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)\n"
        " OR NOT (NEW.item_id <=> OLD.item_id) OR NOT (NEW.variant_id <=> OLD.variant_id)\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item and variant are fixed'; END IF;"
    )
    add_identity_guard = (
        "IF NOT (NEW.id <=> OLD.id) OR NOT (NEW.organization_id <=> OLD.organization_id)\n"
        " OR NOT ((NEW.item_id <=> OLD.item_id AND NEW.variant_id <=> OLD.variant_id)\n"
        " OR (OLD.item_id IS NULL AND OLD.variant_id IS NULL AND OLD.home_location_id IS NULL\n"
        " AND NEW.item_id IS NOT NULL AND NEW.home_location_id IS NOT NULL AND EXISTS (\n"
        " SELECT 1 FROM property_asset_event e JOIN command_receipt r ON r.id=e.command_id\n"
        " WHERE e.asset_id=OLD.id AND e.organization_id=OLD.organization_id\n"
        " AND e.sequence=(SELECT MAX(m.sequence) FROM property_asset_event m WHERE m.asset_id=OLD.id)\n"
        " AND e.event_type='ADDED_TO_INVENTORY' AND r.command_type='PROPERTY_ASSET_ADD_TO_INVENTORY'\n"
        " AND IFNULL(json_type(json_extract(r.response_body,'$.item_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(r.response_body,'$.item_id')) = BINARY NEW.item_id, FALSE)\n"
        " AND IFNULL(IF(json_type(json_extract(r.response_body,'$.variant_id'))='NULL', "
        "NEW.variant_id IS NULL, json_type(json_extract(r.response_body,'$.variant_id'))='STRING' "
        "AND BINARY json_unquote(json_extract(r.response_body,'$.variant_id')) = BINARY NEW.variant_id), FALSE)\n"
        " AND IFNULL(json_type(json_extract(r.response_body,'$.home_location_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(r.response_body,'$.home_location_id')) = BINARY NEW.home_location_id, FALSE)\n"
        " )))\n"
        "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset item and variant are fixed'; END IF;"
    )
    bu = replace(bu, fixed_identity, add_identity_guard)
    bu = replace(
        bu,
        "AND e.location_id <=> NEW.location_id\n",
        "AND e.location_id <=> NEW.location_id\n"
        " AND e.place_kind <=> NEW.place_kind\n"
        " AND e.place_vehicle_id <=> NEW.place_vehicle_id\n"
        " AND e.place_name <=> NEW.place_name\n",
    )
    bu = replace(bu, "json_length(e.snapshot) = 9", "json_length(e.snapshot) IN (9,11)")
    bu = replace(
        bu,
        "IFNULL(json_type(json_extract(e.snapshot,'$.item_id'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.item_id')) = BINARY NEW.item_id, FALSE)",
        "IFNULL(IF(NEW.item_id IS NULL, json_type(json_extract(e.snapshot,'$.item_id'))='NULL', "
        "json_type(json_extract(e.snapshot,'$.item_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(e.snapshot,'$.item_id')) = BINARY NEW.item_id), FALSE)",
    )
    bu = replace(
        bu,
        "IFNULL(json_type(json_extract(e.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.asset_tag')) = BINARY NEW.asset_tag, FALSE)",
        "IFNULL(json_type(json_extract(e.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.asset_tag')) = BINARY NEW.asset_tag, FALSE)\n"
        " AND IFNULL(json_type(json_extract(e.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.name')) = BINARY NEW.name, FALSE)\n"
        " AND IFNULL(json_type(json_extract(e.snapshot,'$.category'))='STRING' AND BINARY json_unquote(json_extract(e.snapshot,'$.category')) = BINARY NEW.category, FALSE)",
    )
    result["cya_property_asset_bu"] = bu

    event = old["cya_property_asset_evt_bi"]
    event_gate = "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id\n"
    event = replace(event, event_gate, vehicle_guard + event_gate)
    event = replace(
        event,
        "(NEW.event_type='CREATED' AND r.command_type='PROPERTY_ASSET_CREATE') OR",
        "(NEW.event_type='CREATED' AND r.command_type IN ('PROPERTY_ASSET_CREATE','EQUIPMENT_ASSET_CREATE')) OR\n"
        "  (NEW.event_type='ADDED_TO_INVENTORY' AND r.command_type='PROPERTY_ASSET_ADD_TO_INVENTORY') OR",
    )
    event = replace(
        event,
        "(NEW.event_type='UPDATED' AND r.command_type='PROPERTY_ASSET_UPDATE') OR",
        "(NEW.event_type='UPDATED' AND r.command_type IN ('PROPERTY_ASSET_UPDATE','EQUIPMENT_ASSET_UPDATE')) OR",
    )
    event = replace(
        event,
        "(NEW.event_type='MOVED' AND r.command_type='PROPERTY_ASSET_MOVE') OR",
        "(NEW.event_type='MOVED' AND r.command_type IN ('PROPERTY_ASSET_MOVE','EQUIPMENT_ASSET_MOVE')) OR",
    )
    event = replace(
        event,
        "(NEW.event_type='STATUS_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_STATUS','PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN','PROPERTY_ASSIGNMENT_CONVERT','PROPERTY_INCIDENT_RESOLVE')) OR",
        "(NEW.event_type='STATUS_CHANGED' AND r.command_type IN ('PROPERTY_ASSET_STATUS','PROPERTY_ASSIGNMENT_ASSIGN','PROPERTY_ASSIGNMENT_RETURN','PROPERTY_ASSIGNMENT_CONVERT','PROPERTY_INCIDENT_RESOLVE','EQUIPMENT_ASSET_RETIRE','EQUIPMENT_ASSET_RESTORE')) OR",
    )
    add_event_guard = (
        "IF NEW.event_type='ADDED_TO_INVENTORY' AND NOT EXISTS (\n"
        " SELECT 1 FROM property_asset a JOIN command_receipt r ON r.id=NEW.command_id\n"
        " WHERE a.id=NEW.asset_id AND a.organization_id=NEW.organization_id\n"
        " AND a.item_id IS NULL AND a.home_location_id IS NULL\n"
        " AND r.command_type='PROPERTY_ASSET_ADD_TO_INVENTORY'\n"
        " AND IFNULL(json_type(json_extract(r.response_body,'$.item_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(r.response_body,'$.item_id')) = "
        "BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')), FALSE)\n"
        " AND IFNULL(IF(json_type(json_extract(r.response_body,'$.variant_id'))='NULL', "
        "json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', "
        "json_type(json_extract(r.response_body,'$.variant_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(r.response_body,'$.variant_id')) = "
        "BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id'))), FALSE)\n"
        " AND IFNULL(json_type(json_extract(r.response_body,'$.home_location_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(r.response_body,'$.home_location_id')) = "
        "BINARY NEW.home_location_id, FALSE)\n"
        " AND IFNULL(IF(json_type(json_extract(r.response_body,'$.condition_id'))='NULL', "
        "NEW.condition_id IS NULL, json_type(json_extract(r.response_body,'$.condition_id'))='STRING' "
        "AND BINARY json_unquote(json_extract(r.response_body,'$.condition_id')) = BINARY NEW.condition_id), FALSE)\n"
        ") THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'asset inventory addition is not bound'; END IF;\n"
    )
    event = replace(
        event,
        "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id\n",
        add_event_guard
        + "IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id\n",
    )
    event = replace(
        event,
        "AND NEW.location_id <=> a.location_id\n",
        "AND NEW.location_id <=> a.location_id\n"
        " AND NEW.place_kind <=> a.place_kind\n"
        " AND NEW.place_vehicle_id <=> a.place_vehicle_id\n"
        " AND NEW.place_name <=> a.place_name\n",
    )
    event = replace(
        event,
        "AND (NEW.event_type IN ('MOVED') OR NEW.location_id <=> a.location_id)\n",
        "AND (NEW.event_type IN ('MOVED') OR (NEW.location_id <=> a.location_id\n"
        " AND NEW.place_kind <=> a.place_kind AND NEW.place_vehicle_id <=> a.place_vehicle_id\n"
        " AND NEW.place_name <=> a.place_name))\n",
    )
    event = replace(
        event,
        "AND (NEW.event_type IN ('REHOMED') OR NEW.home_location_id <=> a.home_location_id)\n",
        "AND (NEW.event_type IN ('REHOMED', 'ADDED_TO_INVENTORY') OR NEW.home_location_id <=> a.home_location_id)\n",
    )
    event = replace(
        event,
        "AND (NEW.event_type IN ('CONDITION_CHANGED') OR NEW.condition_id <=> a.condition_id)\n",
        "AND (NEW.event_type IN ('CONDITION_CHANGED', 'ADDED_TO_INVENTORY') OR NEW.condition_id <=> a.condition_id)\n",
    )
    item_snapshot = (
        "IFNULL(json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')) = BINARY a.item_id, FALSE)"
    )
    item_snapshot_add = (
        "IFNULL(IF(NEW.event_type='ADDED_TO_INVENTORY', "
        "json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING', "
        "IF(a.item_id IS NULL, json_type(json_extract(NEW.snapshot,'$.item_id'))='NULL', "
        "json_type(json_extract(NEW.snapshot,'$.item_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(NEW.snapshot,'$.item_id')) = BINARY a.item_id)), FALSE)"
    )
    event = replace(event, item_snapshot, item_snapshot_add, count=2)
    variant_snapshot = (
        "IFNULL(IF(a.variant_id IS NULL, json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', "
        "json_type(json_extract(NEW.snapshot,'$.variant_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id')) = BINARY a.variant_id), FALSE)"
    )
    variant_snapshot_add = (
        "IFNULL(IF(NEW.event_type='ADDED_TO_INVENTORY', "
        "json_type(json_extract(NEW.snapshot,'$.variant_id')) IN ('STRING','NULL'), "
        "IF(a.variant_id IS NULL, json_type(json_extract(NEW.snapshot,'$.variant_id'))='NULL', "
        "json_type(json_extract(NEW.snapshot,'$.variant_id'))='STRING' AND "
        "BINARY json_unquote(json_extract(NEW.snapshot,'$.variant_id')) = BINARY a.variant_id)), FALSE)"
    )
    event = replace(event, variant_snapshot, variant_snapshot_add, count=2)
    event = replace(
        event, "json_length(NEW.snapshot) = 9", "json_length(NEW.snapshot) = 11", count=2
    )
    event = replace(
        event,
        "IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_tag')) = BINARY a.asset_tag, FALSE)",
        "IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.asset_tag')) = BINARY a.asset_tag, FALSE)\n"
        " AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.name')) = BINARY a.name, FALSE)\n"
        " AND IFNULL(json_type(json_extract(NEW.snapshot,'$.category'))='STRING' AND BINARY json_unquote(json_extract(NEW.snapshot,'$.category')) = BINARY a.category, FALSE)",
        count=2,
    )
    event = replace(
        event,
        "AND (NEW.event_type<>'UPDATED' OR (IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag')) IN ('STRING'), FALSE)",
        "AND (NEW.event_type<>'UPDATED' OR (IFNULL(json_type(json_extract(NEW.snapshot,'$.asset_tag')) IN ('STRING'), FALSE)\n"
        " AND IFNULL(json_type(json_extract(NEW.snapshot,'$.name'))='STRING', FALSE)\n"
        " AND IFNULL(json_type(json_extract(NEW.snapshot,'$.category'))='STRING', FALSE)",
    )
    result["cya_property_asset_evt_bi"] = event
    result["cya_property_asset_evt_update"] = old["cya_property_asset_evt_update"]
    return result


def _drop_asset_triggers(schema_editor):
    for name in (
        "cya_property_asset_bi",
        "cya_property_asset_bu",
        "cya_property_asset_evt_bi",
        "cya_property_asset_evt_update",
    ):
        schema_editor.execute(f"DROP TRIGGER IF EXISTS `{name}`")


def _install_asset_triggers(schema_editor, *, reverse=False):
    old = import_module("cya.inventory.migrations.0002_database_rules_reset").TRIGGERS
    _drop_asset_triggers(schema_editor)
    statements = old if reverse else _asset_triggers()
    for name in (
        "cya_property_asset_bi",
        "cya_property_asset_bu",
        "cya_property_asset_evt_bi",
        "cya_property_asset_evt_update",
    ):
        schema_editor.execute(statements[name])


def _forward_shared_asset_data(apps, schema_editor):
    PropertyAsset = apps.get_model("cya_inventory", "PropertyAsset")
    PropertyAssetEvent = apps.get_model("cya_inventory", "PropertyAssetEvent")
    for asset in PropertyAsset.objects.select_related("item").iterator():
        if asset.item_id:
            asset.name = asset.item.name
            asset.category = asset.item.category
        asset.place_kind = "STORAGE" if asset.location_id else "UNKNOWN"
        asset.place_vehicle_id = None
        asset.place_name = None
        asset.save(
            update_fields=["name", "category", "place_kind", "place_vehicle_id", "place_name"]
        )
    for event in PropertyAssetEvent.objects.iterator():
        event.place_kind = "STORAGE" if event.location_id else "UNKNOWN"
        event.place_vehicle_id = None
        event.place_name = None
        event.save(update_fields=["place_kind", "place_vehicle_id", "place_name"])
    # Upgrade only the current snapshot. Earlier immutable snapshots retain their original shape
    # and evidence; their location_id still determines the storage/unknown place they recorded.
    for asset in PropertyAsset.objects.select_related("item").iterator():
        event = PropertyAssetEvent.objects.filter(asset_id=asset.pk).order_by("-sequence").first()
        if event is None:
            raise RuntimeError("Property asset has no creation event")
        event.snapshot = {
            "asset_tag": asset.asset_tag,
            "item_id": str(asset.item_id) if asset.item_id else None,
            "variant_id": str(asset.variant_id) if asset.variant_id else None,
            "name": asset.name,
            "category": asset.category,
            "serial_number": asset.serial_number,
            "make": asset.make,
            "model_name": asset.model_name,
            "barcode": asset.barcode,
            "acquired_on": asset.acquired_on.isoformat() if asset.acquired_on else None,
            "revision": asset.revision,
        }
        event.save(update_fields=["snapshot"])


def _preflight_reverse_shared_asset_data(apps, schema_editor):
    PropertyAsset = apps.get_model("cya_inventory", "PropertyAsset")
    PropertyAssetEvent = apps.get_model("cya_inventory", "PropertyAssetEvent")
    if PropertyAssetEvent.objects.filter(
        models.Q(place_kind__in=("NAMED", "VEHICLE")) | models.Q(event_type="ADDED_TO_INVENTORY")
    ).exists():
        raise RuntimeError("Cannot reverse shared assets while non-Inventory asset data exists")
    # Complete the entire data-loss preflight before touching trigger DDL. Some
    # database backends do not roll trigger changes back when this migration
    # raises, so a refused downgrade must leave the installed guards intact.
    for asset in PropertyAsset.objects.select_related("item").iterator():
        if (
            asset.item_id is None
            or asset.home_location_id is None
            or asset.place_kind not in {"STORAGE", "UNKNOWN"}
            or asset.name != asset.item.name
            or asset.category != asset.item.category
        ):
            raise RuntimeError("Cannot reverse shared assets while non-Inventory asset data exists")
        events = PropertyAssetEvent.objects.filter(asset_id=asset.pk)
        for event in events.iterator():
            if (
                event.snapshot.get("name", asset.name) != asset.item.name
                or event.snapshot.get("category", asset.item.category) != asset.item.category
            ):
                raise RuntimeError("Cannot reverse shared assets without losing identity history")


def _reverse_shared_asset_data(apps, schema_editor):
    PropertyAsset = apps.get_model("cya_inventory", "PropertyAsset")
    PropertyAssetEvent = apps.get_model("cya_inventory", "PropertyAssetEvent")
    _preflight_reverse_shared_asset_data(apps, schema_editor)

    for asset in PropertyAsset.objects.select_related("item").iterator():
        events = PropertyAssetEvent.objects.filter(asset_id=asset.pk)
        for event in events.iterator():
            event.place_kind = "UNKNOWN" if event.location_id is None else "STORAGE"
            event.place_vehicle_id = None
            event.place_name = None
            if len(event.snapshot) == 11:
                event.snapshot = {
                    key: event.snapshot[key]
                    for key in (
                        "asset_tag",
                        "item_id",
                        "variant_id",
                        "serial_number",
                        "make",
                        "model_name",
                        "barcode",
                        "acquired_on",
                        "revision",
                    )
                }
            event.save(update_fields=["place_kind", "place_vehicle_id", "place_name", "snapshot"])
    for asset in PropertyAsset.objects.iterator():
        asset.place_kind = "STORAGE" if asset.location_id else "UNKNOWN"
        asset.place_vehicle_id = None
        asset.place_name = None
        asset.save(update_fields=["place_kind", "place_vehicle_id", "place_name"])


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0014_issuance_entitlement_rules")]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql="ALTER TABLE `property_asset` MODIFY `item_id` "
                    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL",
                    reverse_sql="ALTER TABLE `property_asset` MODIFY `item_id` "
                    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL",
                )
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="propertyasset",
                    name="item",
                    field=models.ForeignKey(
                        null=True,
                        on_delete=models.PROTECT,
                        related_name="assets",
                        to="cya_inventory.catalogitem",
                    ),
                )
            ],
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql="ALTER TABLE `property_asset` MODIFY `home_location_id` "
                    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL",
                    reverse_sql="ALTER TABLE `property_asset` MODIFY `home_location_id` "
                    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL",
                )
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="propertyasset",
                    name="home_location",
                    field=models.ForeignKey(
                        null=True,
                        on_delete=models.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                )
            ],
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql="ALTER TABLE `property_asset_event` MODIFY `home_location_id` "
                    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL",
                    reverse_sql="ALTER TABLE `property_asset_event` MODIFY `home_location_id` "
                    "CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL",
                )
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="propertyassetevent",
                    name="home_location",
                    field=models.ForeignKey(
                        null=True,
                        on_delete=models.PROTECT,
                        related_name="+",
                        to="cya_inventory.storagelocation",
                    ),
                )
            ],
        ),
        migrations.AddField(
            model_name="propertyasset",
            name="name",
            field=models.CharField(default="", max_length=200),
        ),
        migrations.AddField(
            model_name="propertyasset",
            name="category",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="propertyasset",
            name="place_kind",
            field=models.CharField(default="UNKNOWN", max_length=12),
        ),
        migrations.AddField(
            model_name="propertyasset",
            name="place_vehicle_id",
            field=cya.accounts.fields.IdentityIDField(null=True),
        ),
        migrations.AddField(
            model_name="propertyasset",
            name="place_name",
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.AddField(
            model_name="propertyassetevent",
            name="place_kind",
            field=models.CharField(default="UNKNOWN", max_length=12),
        ),
        migrations.AddField(
            model_name="propertyassetevent",
            name="place_vehicle_id",
            field=cya.accounts.fields.IdentityIDField(null=True),
        ),
        migrations.AddField(
            model_name="propertyassetevent",
            name="place_name",
            field=models.CharField(max_length=200, null=True),
        ),
        migrations.RunSQL(
            sql=[
                "DROP TRIGGER IF EXISTS `cya_property_asset_bi`",
                "DROP TRIGGER IF EXISTS `cya_property_asset_bu`",
                "DROP TRIGGER IF EXISTS `cya_property_asset_evt_bi`",
                "DROP TRIGGER IF EXISTS `cya_property_asset_evt_update`",
            ],
            reverse_sql=[
                import_module("cya.inventory.migrations.0002_database_rules_reset").TRIGGERS[name]
                for name in (
                    "cya_property_asset_bi",
                    "cya_property_asset_bu",
                    "cya_property_asset_evt_bi",
                    "cya_property_asset_evt_update",
                )
            ],
        ),
        migrations.RunPython(_forward_shared_asset_data, _reverse_shared_asset_data),
        migrations.RunSQL(
            sql=[
                _asset_triggers()[name]
                for name in (
                    "cya_property_asset_bi",
                    "cya_property_asset_bu",
                    "cya_property_asset_evt_bi",
                    "cya_property_asset_evt_update",
                )
            ],
            reverse_sql=[
                "DROP TRIGGER IF EXISTS `cya_property_asset_bi`",
                "DROP TRIGGER IF EXISTS `cya_property_asset_bu`",
                "DROP TRIGGER IF EXISTS `cya_property_asset_evt_bi`",
                "DROP TRIGGER IF EXISTS `cya_property_asset_evt_update`",
            ],
        ),
        migrations.RemoveConstraint(
            model_name="propertyassetevent", name="property_asset_evt_type"
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.CheckConstraint(
                condition=models.Q(event_type__in=cya.inventory.models.PROPERTY_ASSET_EVENT_TYPES),
                name="property_asset_evt_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(item__isnull=True, home_location__isnull=True)
                    | models.Q(item__isnull=False, home_location__isnull=False)
                ),
                name="property_asset_inventory_pair",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="property_asset_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyasset",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        place_kind="STORAGE",
                        location__isnull=False,
                        place_vehicle_id__isnull=True,
                        place_name__isnull=True,
                    )
                    | models.Q(
                        place_kind="VEHICLE",
                        location__isnull=True,
                        place_vehicle_id__isnull=False,
                        place_name__isnull=True,
                    )
                    | models.Q(
                        place_kind="NAMED",
                        location__isnull=True,
                        place_vehicle_id__isnull=True,
                        place_name__regex=r"\S",
                    )
                    | models.Q(
                        place_kind="UNKNOWN",
                        location__isnull=True,
                        place_vehicle_id__isnull=True,
                        place_name__isnull=True,
                    )
                ),
                name="property_asset_place",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        place_kind="STORAGE",
                        location__isnull=False,
                        place_vehicle_id__isnull=True,
                        place_name__isnull=True,
                    )
                    | models.Q(
                        place_kind="VEHICLE",
                        location__isnull=True,
                        place_vehicle_id__isnull=False,
                        place_name__isnull=True,
                    )
                    | models.Q(
                        place_kind="NAMED",
                        location__isnull=True,
                        place_vehicle_id__isnull=True,
                        place_name__regex=r"\S",
                    )
                    | models.Q(
                        place_kind="UNKNOWN",
                        location__isnull=True,
                        place_vehicle_id__isnull=True,
                        place_name__isnull=True,
                    )
                ),
                name="property_asset_evt_place",
            ),
        ),
        # On reversal this must run before constraints and fields are changed. In particular,
        # the old event-type constraint cannot be restored while an ADDED_TO_INVENTORY event
        # exists, and that refusal must happen before any schema or trigger DDL.
        migrations.RunPython(migrations.RunPython.noop, _preflight_reverse_shared_asset_data),
    ]
