"""Validation, preview and application of inventory imports (SPEC 10.12 IRP-4, issue #605).

A preview calls ``build_plan`` and reads only. Confirmation runs the same planner under the shared
inventory authorizer's organization row lock, compares the state token, then applies every logical
record in one command transaction. Import records provide stable-key idempotency; per-subsystem
events provide each record's history.
"""

import datetime
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

from django.db import transaction

from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import catalog, counts, ledger, receiving, suppliers, thresholds, units
from cya.inventory.commands import authorizer
from cya.inventory.imports import (
    IMPORT_ORDER,
    RowError,
    Source,
    _key_text,
    _unit_key,
)
from cya.inventory.models import (
    CatalogBarcode,
    CatalogItem,
    CatalogSupplierItem,
    CatalogVariant,
    InventoryCount,
    InventoryCountGroup,
    InventoryCountLine,
    InventoryImportRecord,
    InventoryReceipt,
    InventoryReceiptLine,
    LedgerTransaction,
    StockBalance,
    StockThreshold,
    StorageLocation,
    Supplier,
    SupplierQuote,
    UnitConversion,
)

COMMAND = "INVENTORY_IMPORT"
MAX_COMMAND_RESPONSE_BYTES = 240_000
TARGET_TYPES = {
    "catalog": "CATALOG_ITEM",
    "variants": "CATALOG_VARIANT",
    "locations": "STORAGE_LOCATION",
    "suppliers": "SUPPLIER",
    "units": "UNIT_CONVERSION",
    "barcodes": "CATALOG_BARCODE",
    "opening_balances": "LEDGER_TRANSACTION",
    "thresholds": "STOCK_THRESHOLD",
    "receipts": "INVENTORY_RECEIPT",
    "counts": "INVENTORY_COUNT",
    "supplier_prices": "SUPPLIER_QUOTE",
}


class ImportPlanError(ValueError):
    pass


@dataclass(frozen=True)
class PlannedRecord:
    kind: str
    key: str
    values: dict[str, object]
    source: object
    action: str
    target_type: str
    target_id: str
    payload_digest: str
    public_payload_digest: str
    prepared: dict[str, object] = field(default_factory=dict)
    children: tuple[dict[str, object], ...] = ()
    transaction_id: str | None = None
    write_record: bool = True


@dataclass(frozen=True)
class ImportPlan:
    records: tuple[PlannedRecord, ...]
    errors: tuple[object, ...]
    token: str
    counts: dict[str, int]
    warnings: tuple[object, ...] = ()

    @property
    def ok(self):
        return not self.errors


def _canonical(value):
    if isinstance(value, dict):
        return {str(key): _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, list | tuple):
        return [_canonical(item) for item in value]
    if isinstance(value, datetime.date | datetime.datetime):
        return value.isoformat()
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _digest_values(value):
    return hashlib.sha256(
        json.dumps(_canonical(value), ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _key_digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _without_costs(value):
    if isinstance(value, dict):
        return {
            str(key): _without_costs(item)
            for key, item in sorted(value.items())
            if key != "unit_cost"
        }
    if isinstance(value, list | tuple):
        return [_without_costs(item) for item in value]
    return value


def _import_id(organization_id, kind, key, suffix=""):
    return str(
        uuid.uuid5(
            uuid.UUID(str(organization_id)),
            f"checkyourambulance:inventory-import:{kind}:{key}:{suffix}",
        )
    )


def _target_id(organization_id, kind, key):
    return _import_id(organization_id, kind, key, "target")


def _transaction_id(organization_id, kind, key):
    return _import_id(organization_id, kind, key, "ledger")


def _model_values(row, fields):
    return {field: getattr(row, field) for field in fields}


def actor_for_user(user):
    from cya.authorization.backend import load_state
    from cya.authorization.persistence import DatabaseRoleBackend
    from cya.authorization.policy import Role

    roles = frozenset(
        Role.CREW if role == Role.EMT else role
        for role in load_state(DatabaseRoleBackend(), user).grants
    )
    return Actor(user=user, roles=tuple(sorted(role.value for role in roles)))


class ImportPlanner:
    def __init__(self, actor, parsed):
        if not isinstance(actor, Actor):
            actor = actor_for_user(actor)
        self.actor = actor
        self.user = actor.user
        self.organization = self.user.organization
        self.organization_id = str(self.organization.pk)
        self.parsed = parsed
        self.access = receiving.Access(self.user)
        self.planned_stock = set()
        self.errors = list(parsed.errors)
        self.records = []
        self.contexts = {}
        self._overlay = None
        self.token_parts = [
            parsed.file_digest,
            str(self.user.pk),
            list(actor.roles),
            self.organization.station_zone,
            self._permission_evidence(),
            self._location_evidence(),
        ]
        digests = {
            _key_digest(row.key): True
            for row in parsed.rows
            if row.kind not in {"receipt_lines", "count_lines"}
        }
        self.import_records = {
            (row.kind, row.key_digest): row
            for row in InventoryImportRecord.objects.filter(
                organization_id=self.organization_id, key_digest__in=digests
            )
        }

    def _permission_evidence(self):
        return [
            [entry.role_id, entry.permission, entry.location_id, entry.effect, entry.entry_id]
            for entry in sorted(
                self.access.entries,
                key=lambda entry: (
                    entry.role_id,
                    entry.permission,
                    entry.location_id or "",
                    entry.effect,
                    entry.entry_id,
                ),
            )
        ]

    def _location_evidence(self):
        return [
            [str(pk), str(parent) if parent else None, name, kind, state]
            for pk, parent, name, kind, state in StorageLocation.objects.filter(
                organization_id=self.organization_id
            )
            .order_by("id")
            .values_list("id", "parent_id", "name", "kind", "state")
        ]

    def _note(self, *values):
        self.token_parts.append(_canonical(values))

    def _error(self, row, code):
        from cya.inventory.imports import RowError

        self.errors.append(RowError(row.kind, row.source, code))

    def _denied(self, row):
        self._error(row, "PERMISSION_DENIED")

    def _root(self, permission):
        return suppliers.may_at_root(self.user, permission)

    def _may_at(self, permission, location):
        if self.access.may(permission, location["id"]):
            return True
        if location.get("existing") is not None:
            return False
        if self._root(permission):
            return True
        parent_id = location.get("parent_id")
        return bool(parent_id and self.access.may(permission, parent_id))

    def _references_exist(self, lines):
        for line in lines:
            if not CatalogItem.objects.filter(
                organization_id=self.organization_id, pk=line["item_id"]
            ).exists():
                return False
            if (
                line.get("variant_id")
                and not CatalogVariant.objects.filter(
                    organization_id=self.organization_id, pk=line["variant_id"]
                ).exists()
            ):
                return False
            if not StorageLocation.objects.filter(
                organization_id=self.organization_id, pk=line["location_id"]
            ).exists():
                return False
            if (
                line.get("unit_conversion_id")
                and not UnitConversion.objects.filter(
                    organization_id=self.organization_id, pk=line["unit_conversion_id"]
                ).exists()
            ):
                return False
        return True

    def _variant_required(self, item, variant):
        if variant is not None:
            return
        if CatalogVariant.objects.filter(
            organization_id=self.organization_id, item_id=item["id"]
        ).exists():
            raise ImportPlanError("VARIANT_REQUIRED")
        if any(
            context.get("item_id") == item["id"]
            for key, context in self.contexts.items()
            if isinstance(key, tuple) and len(key) == 2 and key[0] == "variants"
        ):
            raise ImportPlanError("VARIANT_REQUIRED")

    def _posting_overlay(self):
        if self._overlay is not None:
            return self._overlay
        overlay = ledger.PostingOverlay()
        for key, context in self.contexts.items():
            if not isinstance(key, tuple) or len(key) != 2:
                continue
            kind = key[0]
            if kind not in {"catalog", "variants", "units"}:
                continue
            values = context["values"]
            if kind == "catalog":
                overlay.add_item(
                    CatalogItem(
                        id=context["id"],
                        organization_id=self.organization_id,
                        internal_id=values.get("internal_id", ""),
                        name=values.get("name", ""),
                        base_unit=values.get("base_unit", ""),
                        category=values.get("category", ""),
                        kind=values.get("kind"),
                        tracking_mode=values.get("tracking_mode"),
                        lot_policy=values.get("lot_policy"),
                        expiry_policy=values.get("expiry_policy"),
                        active=context.get("active", values.get("active", True)),
                    )
                )
            elif kind == "variants":
                overlay.add_variant(
                    CatalogVariant(
                        id=context["id"],
                        organization_id=self.organization_id,
                        item_id=context["item_id"],
                        internal_id=values.get("internal_id", ""),
                        lot_policy=values.get("lot_policy"),
                        expiry_policy=values.get("expiry_policy"),
                        active=context.get("active", values.get("active", True)),
                    )
                )
            elif kind == "units":
                unit = values.get("unit", "")
                overlay.add_unit(
                    UnitConversion(
                        id=context["id"],
                        organization_id=self.organization_id,
                        item_id=context["item_id"],
                        variant_id=context["variant_id"],
                        unit=unit,
                        unit_key=units.unit_key(unit),
                        base_quantity=values.get("base_quantity"),
                        base_unit=values.get("base_unit", ""),
                        state=values.get("state", "ACTIVE"),
                    )
                )
        for location in self.contexts.get(("locations",), ()):
            overlay.add_location(
                StorageLocation(
                    id=location["id"],
                    organization_id=self.organization_id,
                    parent_id=location["parent_id"],
                    name=location["name"],
                    kind=location["kind"],
                    state=location["state"],
                )
            )
        self._overlay = overlay
        return overlay

    def _validate_ledger_lines(self, transaction_type, lines):
        """Run the shared posting checks against planned and existing records."""
        ledger.validate_for_preview(
            self.organization_id,
            transaction_type,
            lines,
            effective_at=datetime.datetime.now(datetime.UTC),
            zone=ZoneInfo(self.organization.station_zone),
            overlay=self._posting_overlay(),
        )

    def _validate_ledger_source(self, transaction_type, lines, *, kind, source):
        try:
            self._validate_ledger_lines(transaction_type, lines)
        except CommandRefused as error:
            self.errors.append(RowError(kind, source, error.reason_code))
            return False
        except ImportPlanError as error:
            self.errors.append(RowError(kind, source, str(error)))
            return False
        return True

    def _catalog_allowed(self, row):
        if not self._root("catalog"):
            self._denied(row)
            return False
        return True

    def _record(self, kind, key, payload, target_type, target_id, action, row, prepared, **extra):
        self.records.append(
            PlannedRecord(
                kind=kind,
                key=key,
                values=dict(row.values),
                source=row.source,
                action=action,
                target_type=target_type,
                target_id=target_id,
                payload_digest=_digest_values(payload),
                public_payload_digest=_digest_values(_without_costs(payload)),
                prepared=prepared,
                **extra,
            )
        )

    def _existing_record(self, kind, key, payload, *, public=False):
        record = self.import_records.get((kind, _key_digest(key)))
        if record is None:
            return None, None
        if public:
            matches = record.public_payload_digest == _digest_values(_without_costs(payload))
        else:
            matches = record.payload_digest == _digest_values(payload)
        if not matches:
            return record, "IMPORT_KEY_CONFLICT"
        return record, None

    def _check_record(self, row, kind, payload, *, public=False):
        record, conflict = self._existing_record(kind, row.key, payload, public=public)
        if conflict:
            self._error(row, conflict)
            return None
        return record

    def _cost_hidden(self, kind, payload):
        if kind not in {"opening_balances", "receipts"}:
            return False
        locations = []
        if kind == "opening_balances":
            locations = [payload[0]["location_path"]]
        else:
            locations = [line["location_path"] for line in payload[1]]
        for path in locations:
            location = self._location(path)
            if location is None or not self._may_at("financial_view", location):
                return True
        return False

    def _replay_record(self, row, kind, payload, target_type):
        public = self._cost_hidden(kind, payload)
        record, conflict = self._existing_record(kind, row.key, payload, public=public)
        if conflict:
            self._error(row, conflict)
            return True
        if record is None:
            return False
        if record.target_type != target_type:
            self._error(row, "IMPORT_KEY_CONFLICT")
            return True
        self._record(
            kind,
            row.key,
            payload,
            target_type,
            str(record.target_id),
            "UNCHANGED",
            row,
            {},
            write_record=False,
        )
        return True

    def _app_replay(self, row, kind, payload, natural_key, target_type):
        target_id = self._app_target(kind, natural_key)
        if target_id is None:
            return False
        self._record(
            kind,
            row.key,
            payload,
            target_type,
            target_id,
            "UNCHANGED",
            row,
            {},
            write_record=False,
        )
        return True

    def _finish(self, row, kind, payload, target_type, target_id, action, prepared, **extra):
        public = self._cost_hidden(kind, payload)
        record = self._check_record(row, kind, payload, public=public)
        if record is None and any(
            error.source == row.source and error.code == "IMPORT_KEY_CONFLICT"
            for error in self.errors
        ):
            return None
        if record is not None and record.target_type != target_type:
            self._error(row, "IMPORT_KEY_CONFLICT")
            return None
        if record is not None:
            target_id = str(record.target_id)
            action = "UNCHANGED"
        self.last_action = action
        self.last_record_existed = record is not None
        self._record(
            kind,
            row.key,
            payload,
            target_type,
            target_id,
            action,
            row,
            prepared,
            write_record=record is None and action != "UNCHANGED",
            **extra,
        )
        return target_id

    def build(self):
        if self.parsed.errors:
            return ImportPlan((), tuple(self.errors), "", {})
        by_kind = {kind: [] for kind in IMPORT_ORDER}
        for row in self.parsed.rows:
            by_kind[row.kind].append(row)
        by_kind["locations"].sort(
            key=lambda row: (len(row.values["parent_path"]), row.values["name"])
        )
        for kind in IMPORT_ORDER:
            if kind in {"receipt_lines", "count_lines"}:
                continue
            method = getattr(self, f"_plan_{kind}")
            for row in by_kind[kind]:
                try:
                    method(row, by_kind)
                except CommandDenied:
                    self._denied(row)
                except CommandRefused as error:
                    self._error(row, error.reason_code)
                except ImportPlanError as error:
                    self._error(row, str(error))
        counts = {"CREATE": 0, "CHANGE": 0, "UNCHANGED": 0}
        for record in self.records:
            counts[record.action] = counts.get(record.action, 0) + 1
        if not self.errors:
            response = _command_response(tuple(self.records), counts)
            encoded = json.dumps(response, ensure_ascii=True, allow_nan=False).encode("ascii")
            if len(encoded) > MAX_COMMAND_RESPONSE_BYTES:
                self.errors.append(RowError("", Source("", 0), "TOO_MANY_ROWS"))
        token = digest(
            json.dumps(_canonical(self.token_parts), ensure_ascii=False, separators=(",", ":"))
        )
        return ImportPlan(tuple(self.records), tuple(self.errors), token, counts)

    def _plan_catalog(self, row, by_kind):
        if not self._catalog_allowed(row):
            return
        values = row.values
        existing = CatalogItem.objects.filter(
            organization_id=self.organization_id, internal_id=values["item_internal_id"]
        ).first()
        self._note(
            "catalog",
            values["item_internal_id"],
            catalog.item_snapshot(existing) if existing else None,
        )
        target_id = self._target_id(row, "catalog")
        item_values = {key: values[key] for key in catalog.ITEM_FIELDS if key in values}
        item_values["internal_id"] = values["item_internal_id"]
        cleaned = catalog._item_values(item_values)
        payload = [cleaned]
        if existing is None:
            if CatalogVariant.objects.filter(
                organization_id=self.organization_id, internal_id=values["item_internal_id"]
            ).exists():
                raise ImportPlanError("INTERNAL_ID_EXISTS")
            action = "CREATE"
        else:
            target_id = str(existing.pk)
            changed = any(getattr(existing, key) != value for key, value in cleaned.items())
            action = "CHANGE" if changed or existing.active != values["active"] else "UNCHANGED"
        prepared = {"values": cleaned, "active": values["active"], "existing": existing}
        target_id = self._finish(
            row, "catalog", payload, "CATALOG_ITEM", target_id, action, prepared
        )
        if target_id is not None:
            if self.last_action == "UNCHANGED" and existing is not None:
                cleaned = catalog.item_snapshot(existing)
            self.contexts[("catalog", values["item_internal_id"])] = {
                "id": target_id,
                "values": cleaned,
                "active": values["active"],
                "existing": existing,
            }
            self._overlay = None

    def _target_id(self, row, kind):
        return _target_id(self.organization_id, kind, row.key)

    def _plan_variants(self, row, by_kind):
        if not self._catalog_allowed(row):
            return
        values = row.values
        item_context = self.contexts.get(("catalog", values["item_internal_id"]))
        if item_context is None:
            item = CatalogItem.objects.filter(
                organization_id=self.organization_id,
                internal_id=values["item_internal_id"],
            ).first()
            if item is None:
                raise ImportPlanError("CATALOG_ITEM_NOT_FOUND")
            item_context = {
                "id": str(item.pk),
                "values": catalog.item_snapshot(item),
                "existing": item,
            }
            self.contexts[("catalog", values["item_internal_id"])] = item_context
            self._overlay = None
        existing = CatalogVariant.objects.filter(
            organization_id=self.organization_id, internal_id=values["variant_internal_id"]
        ).first()
        if existing is not None and str(existing.item_id) != item_context["id"]:
            raise ImportPlanError("VARIANT_NOT_OF_ITEM")
        self._note(
            "variant",
            values["variant_internal_id"],
            catalog.variant_snapshot(existing) if existing else None,
        )
        variant_values = {key: values[key] for key in catalog.VARIANT_FIELDS if key in values}
        variant_values["internal_id"] = values["variant_internal_id"]
        cleaned = catalog._variant_values(variant_values)
        if existing is None:
            if CatalogItem.objects.filter(
                organization_id=self.organization_id, internal_id=values["variant_internal_id"]
            ).exists():
                raise ImportPlanError("INTERNAL_ID_EXISTS")
            action = "CREATE"
            target_id = self._target_id(row, "variants")
        else:
            target_id = str(existing.pk)
            changed = any(getattr(existing, key) != value for key, value in cleaned.items())
            action = "CHANGE" if changed or existing.active != values["active"] else "UNCHANGED"
        payload = [cleaned]
        prepared = {
            "values": cleaned,
            "active": values["active"],
            "item_id": item_context["id"],
            "existing": existing,
        }
        target_id = self._finish(
            row, "variants", payload, "CATALOG_VARIANT", target_id, action, prepared
        )
        if target_id is not None:
            if self.last_action == "UNCHANGED" and existing is not None:
                cleaned = catalog.variant_snapshot(existing)
            self.contexts[("variants", values["variant_internal_id"])] = {
                "id": target_id,
                "item_id": item_context["id"],
                "values": cleaned,
                "active": values["active"],
                "existing": existing,
            }
            self._overlay = None

    def _location(self, path):
        if not path:
            raise ImportPlanError("INVALID_LOCATION_PATH")
        current = None
        parent = None
        for name in path:
            found = None
            for candidate in self.contexts.get(("locations",), ()):
                if (
                    candidate["parent_id"] == (str(parent.pk) if parent else None)
                    and candidate["name"] == name
                ):
                    found = candidate
                    break
            if found is None:
                rows = StorageLocation.objects.filter(
                    organization_id=self.organization_id, parent=parent, name=name
                )
                row = rows.first()
                if row is None:
                    return None
                found = {
                    "id": str(row.pk),
                    "name": row.name,
                    "parent_id": str(row.parent_id) if row.parent_id else None,
                    "kind": row.kind,
                    "state": row.state,
                    "existing": row,
                }
            current = found
            parent = type("Parent", (), {"pk": current["id"]})()
        return current

    def _plan_locations(self, row, by_kind):
        values = row.values
        parent_path = values["parent_path"]
        if not self._root("manage_storage"):
            if parent_path:
                parent = self._location(parent_path)
                if parent is None or not self.access.may("manage_storage", parent["id"]):
                    self._denied(row)
                    return
            else:
                self._denied(row)
                return
        parent = self._location(parent_path) if parent_path else None
        if parent_path and parent is None:
            raise ImportPlanError("LOCATION_NOT_FOUND")
        if parent is not None and parent["state"] != "ACTIVE":
            raise ImportPlanError("PARENT_RETIRED")
        path = (*parent_path, values["name"])
        existing = None
        for candidate in self.contexts.get(("locations",), ()):
            if candidate["path"] == path:
                existing = candidate
                break
        if existing is None:
            row_obj = StorageLocation.objects.filter(
                organization_id=self.organization_id,
                parent_id=parent["id"] if parent else None,
                name=values["name"],
            ).first()
            if row_obj is not None:
                existing = {
                    "id": str(row_obj.pk),
                    "path": path,
                    "name": row_obj.name,
                    "parent_id": str(row_obj.parent_id) if row_obj.parent_id else None,
                    "kind": row_obj.kind,
                    "state": row_obj.state,
                    "existing": row_obj,
                }
        self._note("location", path, existing)
        payload = [values["parent_path"], values["name"], values["kind"]]
        if existing is None:
            if StorageLocation.objects.filter(
                organization_id=self.organization_id,
                parent_id=parent["id"] if parent else None,
                name=values["name"],
            ).exists():
                raise ImportPlanError("SIBLING_NAME_EXISTS")
            action = "CREATE"
            target_id = self._target_id(row, "locations")
            prior = None
        else:
            target_id = existing["id"]
            prior = existing.get("existing")
            action = (
                "CHANGE"
                if existing["kind"] != values["kind"] or existing["state"] != values["state"]
                else "UNCHANGED"
            )
        prepared = {
            "path": path,
            "parent_id": parent["id"] if parent else None,
            "kind": values["kind"],
            "state": values["state"],
            "existing": prior,
        }
        target_id = self._finish(
            row, "locations", payload, "STORAGE_LOCATION", target_id, action, prepared
        )
        if target_id is not None:
            context = {
                "id": target_id,
                "path": path,
                "name": values["name"],
                "parent_id": parent["id"] if parent else None,
                "kind": values["kind"],
                "state": values["state"],
                "existing": prior,
            }
            self.contexts.setdefault(("locations",), []).append(context)
            self._overlay = None

    def _plan_suppliers(self, row, by_kind):
        if not self._catalog_allowed(row):
            return
        values = row.values
        key = suppliers.name_key(values["name"])
        existing = Supplier.objects.filter(
            organization_id=self.organization_id, name_key=key
        ).first()
        self._note("supplier", key, suppliers.snapshot(existing) if existing else None)
        cleaned = suppliers._values({field: values[field] for field in suppliers.FIELDS})
        payload = [cleaned]
        if existing is None:
            action = "CREATE"
            target_id = self._target_id(row, "suppliers")
        else:
            target_id = str(existing.pk)
            changed = any(getattr(existing, field) != value for field, value in cleaned.items())
            action = "CHANGE" if changed or existing.active != values["active"] else "UNCHANGED"
        prepared = {"values": cleaned, "active": values["active"], "existing": existing}
        target_id = self._finish(row, "suppliers", payload, "SUPPLIER", target_id, action, prepared)
        if target_id is not None:
            if self.last_action == "UNCHANGED":
                current = Supplier.objects.filter(
                    organization_id=self.organization_id, pk=target_id
                ).first()
                if current is not None:
                    cleaned = suppliers.snapshot(current)
                    existing = current
                    values["active"] = current.active
            self.contexts[("suppliers", key)] = {
                "id": target_id,
                "values": cleaned,
                "active": values["active"],
                "existing": existing,
            }

    def _item_context(self, internal_id):
        context = self.contexts.get(("catalog", internal_id))
        if context is not None:
            return context
        item = CatalogItem.objects.filter(
            organization_id=self.organization_id, internal_id=internal_id
        ).first()
        if item is None:
            raise ImportPlanError("CATALOG_ITEM_NOT_FOUND")
        context = {"id": str(item.pk), "values": catalog.item_snapshot(item), "existing": item}
        self.contexts[("catalog", internal_id)] = context
        self._overlay = None
        return context

    def _variant_context(self, internal_id, item_context=None):
        context = self.contexts.get(("variants", internal_id))
        if context is not None:
            return context
        if not internal_id:
            return None
        variant = CatalogVariant.objects.filter(
            organization_id=self.organization_id, internal_id=internal_id
        ).first()
        if variant is None:
            raise ImportPlanError("CATALOG_VARIANT_NOT_FOUND")
        if item_context is not None and str(variant.item_id) != item_context["id"]:
            raise ImportPlanError("VARIANT_NOT_OF_ITEM")
        context = {
            "id": str(variant.pk),
            "item_id": str(variant.item_id),
            "values": catalog.variant_snapshot(variant),
            "existing": variant,
        }
        self.contexts[("variants", internal_id)] = context
        self._overlay = None
        return context

    def _unit_context(self, item, variant, unit_name, *, required=True):
        if not unit_name:
            return None
        key = (
            item["values"]["internal_id"],
            variant["values"]["internal_id"] if variant else "",
            units.unit_key(unit_name),
        )
        context = self.contexts.get(("units", key))
        if context is not None:
            return context
        row = UnitConversion.objects.filter(
            organization_id=self.organization_id,
            item_id=item["id"],
            variant_id=variant["id"] if variant else None,
            unit_key=units.unit_key(unit_name),
            state="ACTIVE",
        ).first()
        if row is None and variant is not None:
            row = UnitConversion.objects.filter(
                organization_id=self.organization_id,
                item_id=item["id"],
                variant_id=None,
                unit_key=units.unit_key(unit_name),
                state="ACTIVE",
            ).first()
        if row is None:
            if required:
                raise ImportPlanError("UNIT_NOT_AVAILABLE")
            return None
        context = {
            "id": str(row.pk),
            "item_id": item["id"],
            "variant_id": str(row.variant_id) if row.variant_id else None,
            "values": units.conversion_snapshot(row),
            "existing": row,
        }
        self.contexts[("units", key)] = context
        self._overlay = None
        return context

    def _plan_units(self, row, by_kind):
        if not self._catalog_allowed(row):
            return
        values = row.values
        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        if variant is not None and str(variant["item_id"]) != item["id"]:
            raise ImportPlanError("VARIANT_NOT_OF_ITEM")
        key = (
            values["item_internal_id"],
            values["variant_internal_id"],
            units.unit_key(values["unit"]),
        )
        existing_context = self.contexts.get(("units", key))
        existing = existing_context["existing"] if existing_context else None
        if existing is None:
            matching = UnitConversion.objects.filter(
                organization_id=self.organization_id,
                item_id=item["id"],
                variant_id=variant["id"] if variant else None,
                unit_key=units.unit_key(values["unit"]),
            )
            existing = matching.filter(state="ACTIVE").first()
            if existing is None and values["state"] == "RETIRED":
                existing = matching.order_by("-id").first()
        self._note(
            "unit",
            key,
            units.conversion_snapshot(existing) if existing else None,
        )
        if values["unit"] == item["values"]["base_unit"] and values["state"] == "ACTIVE":
            raise ImportPlanError("UNIT_IS_BASE_UNIT")
        payload = [
            values["item_internal_id"],
            values["variant_internal_id"],
            units.unit_key(values["unit"]),
            values["base_quantity"],
        ]
        if existing is None:
            if values["state"] == "RETIRED":
                raise ImportPlanError("UNIT_NOT_FOUND")
            action = "CREATE"
            target_id = self._target_id(row, "units")
        else:
            target_id = str(existing.pk)
            same = (
                existing.unit == values["unit"]
                and existing.base_quantity == values["base_quantity"]
                and existing.base_unit == item["values"]["base_unit"]
                and existing.state == values["state"]
            )
            if values["state"] == "ACTIVE" and (
                existing.base_quantity != values["base_quantity"]
                or existing.base_unit != item["values"]["base_unit"]
            ):
                raise ImportPlanError("UNIT_CONVERSION_IMMUTABLE")
            action = "UNCHANGED" if same else "CHANGE"
        prepared = {
            "item_id": item["id"],
            "variant_id": variant["id"] if variant else None,
            "unit": values["unit"],
            "base_quantity": values["base_quantity"],
            "base_unit": item["values"]["base_unit"],
            "state": values["state"],
            "existing": existing,
        }
        target_id = self._finish(
            row, "units", payload, "UNIT_CONVERSION", target_id, action, prepared
        )
        if target_id is not None:
            self.contexts[("units", key)] = {
                "id": target_id,
                "item_id": item["id"],
                "variant_id": variant["id"] if variant else None,
                "values": prepared,
                "existing": existing,
            }
            self._overlay = None

    def _plan_barcodes(self, row, by_kind):
        if not self._catalog_allowed(row):
            return
        values = row.values
        from cya.inventory import scanning

        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        if variant is not None and str(variant["item_id"]) != item["id"]:
            raise ImportPlanError("VARIANT_NOT_OF_ITEM")
        unit = self._unit_context(item, variant, values["unit"], required=False)
        if values["unit"] and unit is None:
            raise ImportPlanError("UNIT_NOT_AVAILABLE")
        if not catalog.CODE.match(values["code"]) or scanning.reserved(values["code"]):
            raise ImportPlanError("INVALID_BARCODE")
        matching = CatalogBarcode.objects.filter(
            organization_id=self.organization_id, code=values["code"]
        )
        existing = matching.filter(state="ACTIVE").first()
        if existing is None and values["state"] == "RETIRED":
            existing = matching.order_by("-id").first()
        self._note(
            "barcode",
            values["code"],
            catalog.barcode_snapshot(existing) if existing else None,
        )
        payload = [
            values["code"],
            values["item_internal_id"],
            values["variant_internal_id"],
            _unit_key(values["unit"]) if values["unit"] else "",
        ]
        if existing is None:
            if values["state"] == "RETIRED":
                raise ImportPlanError("BARCODE_NOT_FOUND")
            if scanning.assigned_elsewhere(self.organization_id, values["code"]):
                raise ImportPlanError("BARCODE_ASSIGNED")
            action = "CREATE"
            target_id = self._target_id(row, "barcodes")
        else:
            target_id = str(existing.pk)
            if values["state"] == "ACTIVE":
                if str(existing.item_id) != item["id"] or (
                    existing.variant_id if existing.variant_id else None
                ) != (variant["id"] if variant else None):
                    raise ImportPlanError("BARCODE_ASSIGNED")
                if existing.state == "RETIRED":
                    action = "CHANGE"
                else:
                    action = "UNCHANGED"
            else:
                action = "UNCHANGED" if existing.state == "RETIRED" else "CHANGE"
        prepared = {
            "item_id": item["id"],
            "variant_id": variant["id"] if variant else None,
            "unit_conversion_id": unit["id"] if unit else None,
            "code": values["code"],
            "state": values["state"],
            "existing": existing,
        }
        self._finish(row, "barcodes", payload, "CATALOG_BARCODE", target_id, action, prepared)

    def _plan_opening_balances(self, row, by_kind):
        values = row.values
        payload_values = {
            **values,
            "unit": _unit_key(values["unit"]) if values["unit"] else "",
        }
        payload = [payload_values]
        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        self._variant_required(item, variant)
        location = self._location(values["location_path"])
        if location is None:
            raise ImportPlanError("LOCATION_NOT_FOUND")
        if not self._may_at("manage_stock", location):
            raise CommandDenied(self.actor)
        if values["unit_cost"] is not None and not self._may_at("financial_manage", location):
            raise CommandDenied(self.actor)
        if self._replay_record(row, "opening_balances", payload, "LEDGER_TRANSACTION"):
            return
        if self._app_replay(
            row,
            "opening_balances",
            payload,
            values["opening_key"],
            "LEDGER_TRANSACTION",
        ):
            return
        unit = self._unit_context(item, variant, values["unit"])
        if values["unit"] and unit is None:
            raise ImportPlanError("UNIT_NOT_AVAILABLE")
        line = {
            "item_id": item["id"],
            "variant_id": variant["id"] if variant else None,
            "location_id": location["id"],
            "quantity": values["quantity"],
            "unit_conversion_id": unit["id"] if unit else None,
            "lot": values["lot"],
            "expiry": values["expiry"],
            "unit_cost": values["unit_cost"],
        }
        transaction_id = _transaction_id(self.organization_id, "opening_balances", row.key)
        self.planned_stock.add(
            (
                item["id"],
                variant["id"] if variant else None,
                location["id"],
                values["lot"],
                values["expiry"] or None,
            )
        )
        self._validate_ledger_lines("OPENING_BALANCE", [line])
        self._note(
            "opening",
            row.key,
            self._import_record_state("opening_balances", row.key),
            ledger.group_key(
                item_id=item["id"],
                variant_id=variant["id"] if variant else None,
                location_id=location["id"],
                lot=values["lot"],
                expiry=datetime.date.fromisoformat(values["expiry"]) if values["expiry"] else None,
            ),
        )
        action = self._transactional_action(row, "opening_balances", payload, values["opening_key"])
        if action is None:
            return
        target_id, action = action
        target_id = self._finish(
            row,
            "opening_balances",
            payload,
            "LEDGER_TRANSACTION",
            target_id,
            action,
            {
                "line": line,
                "transaction_id": transaction_id,
                "show_cost": self._may_at("financial_view", location),
            },
            transaction_id=transaction_id,
        )
        if target_id is None:
            return

    def _import_record_state(self, kind, key):
        record = self.import_records.get((kind, _key_digest(key)))
        if record is None:
            return None
        return [record.payload_digest, record.target_type, str(record.target_id)]

    def _app_target(self, kind, key):
        prefixes = {
            "opening_balances": (
                "opening:",
                LedgerTransaction,
                {"transaction_type": "OPENING_BALANCE"},
            ),
            "receipts": ("receipt:", InventoryReceipt, {}),
            "counts": ("count:", InventoryCount, {}),
        }
        prefix, model, extra = prefixes[kind]
        if not key.startswith(prefix):
            return None
        try:
            target_id = canonical_id(key[len(prefix) :])
        except (TypeError, ValueError):
            return None
        row = model.objects.filter(
            organization_id=self.organization_id, pk=target_id, **extra
        ).first()
        return str(row.pk) if row is not None else None

    def _transactional_action(self, row, kind, payload, natural_key):
        public = self._cost_hidden(kind, payload)
        record, conflict = self._existing_record(kind, row.key, payload, public=public)
        if conflict:
            self._error(row, conflict)
            return None
        if record is not None:
            return str(record.target_id), "UNCHANGED"
        app_target = self._app_target(kind, natural_key)
        if app_target is not None:
            return app_target, "UNCHANGED"
        return _target_id(self.organization_id, kind, row.key), "CREATE"

    def _plan_thresholds(self, row, by_kind):
        values = row.values
        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        if values["scope"] == "AGENCY":
            if not self._root("manage_stock"):
                raise CommandDenied(self.actor)
            location = None
        else:
            location = self._location(values["location_path"])
            if location is None:
                raise ImportPlanError("LOCATION_NOT_FOUND")
            if not self._may_at("manage_stock", location):
                raise CommandDenied(self.actor)
        if (
            values["clear"]
            and not StockThreshold.objects.filter(
                organization_id=self.organization_id,
                scope=values["scope"],
                location_id=location["id"] if location else None,
                item_id=item["id"],
                variant_id=variant["id"] if variant else None,
            ).exists()
        ):
            raise ImportPlanError("THRESHOLD_NOT_FOUND")
        if (
            item["values"].get("kind") != "INVENTORY"
            or item["values"].get("tracking_mode") == "INDIVIDUAL"
        ):
            raise ImportPlanError("ITEM_NOT_STOCKED")
        if location is not None and (
            location["state"] != "ACTIVE" or location["kind"] != "ORDINARY"
        ):
            raise ImportPlanError("LOCATION_NOT_ELIGIBLE")
        existing = StockThreshold.objects.filter(
            organization_id=self.organization_id,
            scope=values["scope"],
            location_id=location["id"] if location else None,
            item_id=item["id"],
            variant_id=variant["id"] if variant else None,
        ).first()
        latest = thresholds.latest_event(existing) if existing else None
        self._note(
            "threshold",
            values["scope"],
            values["location_path"],
            values["item_internal_id"],
            values["variant_internal_id"],
            thresholds.snapshot(existing, latest) if existing else None,
        )
        payload = [
            values["scope"],
            values["location_path"],
            values["item_internal_id"],
            values["variant_internal_id"],
        ]
        if existing is None:
            action = "CREATE"
            target_id = self._target_id(row, "thresholds")
        else:
            target_id = str(existing.pk)
            if values["clear"]:
                action = "UNCHANGED" if latest and latest.event_type == "CLEARED" else "CHANGE"
            else:
                current = (
                    (latest.minimum, latest.target, latest.maximum)
                    if latest is not None and latest.event_type == "SET"
                    else (None, None, None)
                )
                wanted = (values["minimum"], values["target"], values["maximum"])
                action = "UNCHANGED" if current == wanted else "CHANGE"
        prepared = {
            "scope": values["scope"],
            "location_id": location["id"] if location else None,
            "item_id": item["id"],
            "variant_id": variant["id"] if variant else None,
            "levels": (values["minimum"], values["target"], values["maximum"]),
            "clear": values["clear"],
            "existing": existing,
        }
        self._finish(row, "thresholds", payload, "STOCK_THRESHOLD", target_id, action, prepared)

    def _plan_receipts(self, row, by_kind):
        values = row.values
        lines = [
            line
            for line in by_kind["receipt_lines"]
            if line.values["receipt_key"] == values["receipt_key"]
        ]
        if not lines:
            raise ImportPlanError("RECEIPT_HAS_NO_LINES")
        if len(lines) > receiving.MAX_LINES:
            raise ImportPlanError("INVALID_LINES")
        lines = sorted(lines, key=lambda line: line.values["line_number"])
        if [line.values["line_number"] for line in lines] != list(range(1, len(lines) + 1)):
            raise ImportPlanError("INVALID_LINE_NUMBER")
        payload_header = {
            **values,
            "supplier_name": (
                suppliers.name_key(values["supplier_name"])
                if values["source_type"] == "SUPPLIER"
                else ""
            ),
            "receiver_id": values["receiver_id"] or str(self.user.pk),
        }
        payload_lines = [
            {
                **line.values,
                "unit": _unit_key(line.values["unit"]) if line.values["unit"] else "",
            }
            for line in lines
        ]
        payload = [payload_header, payload_lines]
        for line in lines:
            location = self._location(line.values["location_path"])
            if location is None:
                raise ImportPlanError("LOCATION_NOT_FOUND")
            if not self._may_at("manage_stock", location):
                raise CommandDenied(self.actor)
            if line.values["unit_cost"] is not None and not self._may_at(
                "financial_manage", location
            ):
                raise CommandDenied(self.actor)
        if self._replay_record(row, "receipts", payload, "INVENTORY_RECEIPT"):
            return
        if self._app_replay(row, "receipts", payload, values["receipt_key"], "INVENTORY_RECEIPT"):
            return
        supplier = None
        supplier_planned = False
        if values["source_type"] == "SUPPLIER":
            supplier = self.contexts.get(("suppliers", suppliers.name_key(values["supplier_name"])))
            if supplier is None:
                supplier_obj = Supplier.objects.filter(
                    organization_id=self.organization_id,
                    name_key=suppliers.name_key(values["supplier_name"]),
                ).first()
                if supplier_obj is None:
                    raise ImportPlanError("SUPPLIER_NOT_FOUND")
                supplier = {"id": str(supplier_obj.pk), "existing": supplier_obj}
            else:
                supplier_state = supplier.get("existing")
                if "active" in supplier:
                    if not supplier["active"]:
                        raise ImportPlanError("SUPPLIER_INACTIVE")
                    supplier_planned = supplier_state is None or supplier["active"] != (
                        supplier_state.active
                    )
                else:
                    supplier_planned = supplier_state is None
        receipt_type_id = self._receipt_type(values["receipt_type"])
        prepared_lines = []
        for line in lines:
            prepared_lines.append(self._receipt_line(line, values["receipt_key"]))
        header = {
            "source_type": values["source_type"],
            "supplier_id": supplier["id"] if supplier else None,
            "source_text": values["source_text"],
            "receipt_type": receipt_type_id,
            "received_on": values["received_on"],
            "reference": values["reference"],
            "notes": values["notes"],
            "receiver_id": values["receiver_id"] or str(self.user.pk),
        }
        header = receiving._header(header)
        checked_header = {**header, "supplier_id": None} if supplier_planned else header
        receiving._check_header(
            self.organization_id,
            self.organization,
            checked_header,
            header["receiver_id"],
        )
        for line in prepared_lines:
            location = next(
                (
                    candidate
                    for candidate in self.contexts.get(("locations",), ())
                    if candidate["id"] == line["location_id"]
                ),
                None,
            )
            if location is None:
                location_row = StorageLocation.objects.filter(
                    organization_id=self.organization_id, pk=line["location_id"]
                ).first()
                if location_row is not None:
                    location = {
                        "id": str(location_row.pk),
                        "parent_id": (
                            str(location_row.parent_id) if location_row.parent_id else None
                        ),
                        "existing": location_row,
                    }
            if location is None or not self._may_at("manage_stock", location):
                raise CommandDenied(self.actor)
            if line["unit_cost"] is not None and not self._may_at("financial_manage", location):
                raise CommandDenied(self.actor)
        keys = set()
        valid = True
        for line in prepared_lines:
            key = ledger.group_key(
                item_id=line["item_id"],
                variant_id=line["variant_id"],
                location_id=line["location_id"],
                lot=line["lot"],
                expiry=line["expiry"],
            )
            if key in keys:
                raise ImportPlanError("DUPLICATE_STOCK_GROUP")
            keys.add(key)
            if not self._validate_ledger_source(
                "RECEIPT", [line], kind="receipt_lines", source=line["source"]
            ):
                valid = False
        if not valid:
            return
        self._note("receipt", values["receipt_key"], self._import_record_state("receipts", row.key))
        transaction_id = _transaction_id(self.organization_id, "receipts", row.key)
        action = self._transactional_action(row, "receipts", payload, values["receipt_key"])
        if action is None:
            return
        target_id, action = action
        target_id = self._finish(
            row,
            "receipts",
            payload,
            "INVENTORY_RECEIPT",
            target_id,
            action,
            {"header": header, "lines": prepared_lines, "transaction_id": transaction_id},
            children=tuple({"values": line.values, "source": line.source} for line in lines),
            transaction_id=transaction_id,
        )
        if target_id is None:
            return

    def _receipt_type(self, name):
        from cya.inventory.models import ReceiptType
        from cya.inventory.receipt_types import name_key as receipt_type_key

        self._note("receipt_type", name)
        row = ReceiptType.objects.filter(
            organization_id=self.organization_id, name_key=receipt_type_key(name)
        ).first()
        if row is None:
            raise ImportPlanError("INVALID_RECEIPT_TYPE")
        if not row.active:
            raise ImportPlanError("RECEIPT_TYPE_INACTIVE")
        return str(row.pk)

    def _receipt_line(self, line, receipt_key):
        values = line.values
        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        self._variant_required(item, variant)
        location = self._location(values["location_path"])
        if location is None:
            raise ImportPlanError("LOCATION_NOT_FOUND")
        unit = self._unit_context(item, variant, values["unit"])
        if values["unit"] and unit is None:
            raise ImportPlanError("UNIT_NOT_AVAILABLE")
        self.planned_stock.add(
            (
                item["id"],
                variant["id"] if variant else None,
                location["id"],
                values["lot"],
                values["expiry"] or None,
            )
        )
        return {
            "line_number": values["line_number"],
            "item_id": item["id"],
            "destination_location_id": None,
            "variant_id": variant["id"] if variant else None,
            "location_id": location["id"],
            "quantity": values["quantity"],
            "unit_conversion_id": unit["id"] if unit else None,
            "lot": values["lot"],
            "expiry": datetime.date.fromisoformat(values["expiry"]) if values["expiry"] else None,
            "unit_cost": values["unit_cost"],
            "show_cost": self._may_at("financial_view", location),
            "source": line.source,
        }

    def _plan_counts(self, row, by_kind):
        values = row.values
        lines = [
            line
            for line in by_kind["count_lines"]
            if line.values["count_key"] == values["count_key"]
        ]
        if not lines:
            raise ImportPlanError("COUNT_HAS_NO_LINES")
        if len(lines) > counts.MAX_COUNT_LINES:
            raise ImportPlanError("COUNT_TOO_MANY_LINES")
        lines = sorted(lines, key=lambda line: line.values["line_number"])
        if [line.values["line_number"] for line in lines] != list(range(1, len(lines) + 1)):
            raise ImportPlanError("INVALID_LINE_NUMBER")
        payload = [values, [line.values for line in lines]]
        location = self._location(values["scope_location_path"])
        if location is None:
            raise ImportPlanError("LOCATION_NOT_FOUND")
        if not self._may_at("manage_stock", location) or not self._may_at("view_stock", location):
            raise CommandDenied(self.actor)
        for line in lines:
            line_location = self._location(line.values["location_path"])
            if line_location is None:
                raise ImportPlanError("LOCATION_NOT_FOUND")
            if not self._may_at("manage_stock", line_location) or not self._may_at(
                "view_stock", line_location
            ):
                raise CommandDenied(self.actor)
        if self._replay_record(row, "counts", payload, "INVENTORY_COUNT"):
            return
        if self._app_replay(row, "counts", payload, values["count_key"], "INVENTORY_COUNT"):
            return
        item = None
        variant = None
        if values["item_internal_id"]:
            item = self._item_context(values["item_internal_id"])
            if values["variant_internal_id"]:
                variant = self._variant_context(values["variant_internal_id"], item)
        elif values["variant_internal_id"]:
            raise ImportPlanError("INVALID_SCOPE")
        scope = counts._scope(
            {
                "location_id": location["id"],
                "category": values["category"],
                "item_id": item["id"] if item else None,
                "variant_id": variant["id"] if variant else None,
                "title": values["title"],
                "note": values["note"],
            }
        )
        prepared_lines = []
        identities = set()
        valid = True
        for line in lines:
            try:
                prepared = self._count_line(line, location, scope)
            except CommandRefused as error:
                self.errors.append(RowError("count_lines", line.source, error.reason_code))
                valid = False
                continue
            except ImportPlanError as error:
                self.errors.append(RowError("count_lines", line.source, str(error)))
                valid = False
                continue
            identity = (
                prepared["location_id"],
                prepared["item_id"],
                prepared["variant_id"],
                prepared["lot"],
                prepared["expiry"],
            )
            if identity in identities:
                raise ImportPlanError("DUPLICATE_COUNT_LINE")
            identities.add(identity)
            prepared_lines.append(prepared)
        if not valid:
            return
        self._note("count", values["count_key"], self._import_record_state("counts", row.key))
        action = self._transactional_action(row, "counts", payload, values["count_key"])
        if action is None:
            return
        target_id, action = action
        target_id = self._finish(
            row,
            "counts",
            payload,
            "INVENTORY_COUNT",
            target_id,
            action,
            {"scope": scope, "lines": prepared_lines},
            children=tuple({"values": line.values, "source": line.source} for line in lines),
        )
        if target_id is None:
            return

    def _count_line(self, line, scope_location, scope):
        values = line.values
        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        self._variant_required(item, variant)
        location = self._location(values["location_path"])
        if location is None:
            raise ImportPlanError("LOCATION_NOT_FOUND")
        references_exist = self._references_exist(
            [
                {
                    "item_id": item["id"],
                    "variant_id": variant["id"] if variant else None,
                    "location_id": location["id"],
                    "unit_conversion_id": None,
                }
            ]
        )
        overlay = self._posting_overlay()
        if not counts.within(self.access, location["id"], scope_location["id"], overlay=overlay):
            raise ImportPlanError("COUNT_LOCATION_OUTSIDE_SCOPE")
        if not self._may_at("manage_stock", location) or not self._may_at("view_stock", location):
            raise CommandDenied(self.actor)
        counts._check_line_identity(
            self.organization_id,
            self.access,
            type(
                "CountScope",
                (),
                {
                    "location_id": scope["location_id"],
                    "item_id": scope["item_id"],
                    "variant_id": scope["variant_id"],
                    "category": scope["category"],
                },
            )(),
            {
                "location_id": location["id"],
                "item_id": item["id"],
                "variant_id": variant["id"] if variant else None,
            },
            overlay=overlay,
        )
        balance = StockBalance.objects.filter(
            organization_id=self.organization_id,
            item_id=item["id"],
            variant_id=variant["id"] if variant else None,
            location_id=location["id"],
            lot=values["lot"],
            expiry=values["expiry"] or None,
        ).first()
        self._note(
            "count_balance",
            values["location_path"],
            values["item_internal_id"],
            values["variant_internal_id"],
            values["lot"],
            values["expiry"],
            str(balance.pk) if balance else None,
        )
        identity = (
            item["id"],
            variant["id"] if variant else None,
            location["id"],
            values["lot"],
            values["expiry"] or None,
        )
        deferred_balance = balance is None and (
            not references_exist or identity in self.planned_stock
        )
        if values["finding"] == "NOT_FOUND" and balance is None:
            raise ImportPlanError("COUNT_GROUP_NOT_FOUND")
        if values["finding"] == "COUNTED" and balance is None and not deferred_balance:
            raise ImportPlanError("COUNT_GROUP_NOT_FOUND")
        if values["finding"] == "UNEXPECTED" and deferred_balance:
            raise ImportPlanError("COUNT_GROUP_NOT_FOUND")
        return {
            "line_number": values["line_number"],
            "location_id": location["id"],
            "item_id": item["id"],
            "variant_id": variant["id"] if variant else None,
            "lot": values["lot"],
            "expiry": datetime.date.fromisoformat(values["expiry"]) if values["expiry"] else None,
            "counted_quantity": values["counted_quantity"],
            "finding": values["finding"],
            "balance_id": str(balance.pk) if balance else None,
            "deferred_balance": deferred_balance,
            "source": line.source,
        }

    def _plan_supplier_prices(self, row, by_kind):
        values = row.values
        payload = [
            suppliers.name_key(values["supplier_name"]),
            values["item_internal_id"],
            values["variant_internal_id"],
            values["supplier_item_code"],
            values["price"],
            values["quoted_on"],
        ]
        if not self._root("financial_manage"):
            raise CommandDenied(self.actor)
        if self._replay_record(row, "supplier_prices", payload, "SUPPLIER_QUOTE"):
            return
        supplier_context = self.contexts.get(
            ("suppliers", suppliers.name_key(values["supplier_name"]))
        )
        if supplier_context is None:
            supplier = Supplier.objects.filter(
                organization_id=self.organization_id,
                name_key=suppliers.name_key(values["supplier_name"]),
            ).first()
            if supplier is None:
                raise ImportPlanError("SUPPLIER_NOT_FOUND")
            supplier_context = {"id": str(supplier.pk), "existing": supplier}
        supplier_state = supplier_context.get("existing")
        item = self._item_context(values["item_internal_id"])
        variant = (
            self._variant_context(values["variant_internal_id"], item)
            if values["variant_internal_id"]
            else None
        )
        link = CatalogSupplierItem.objects.filter(
            organization_id=self.organization_id,
            supplier_id=supplier_context["id"],
            item_id=item["id"],
            variant_id=variant["id"] if variant else None,
        ).first()
        self._note(
            "price",
            suppliers.name_key(values["supplier_name"]),
            values["item_internal_id"],
            values["variant_internal_id"],
            suppliers.supplier_item_snapshot(link) if link else None,
        )
        link_key = (
            supplier_context["id"],
            item["id"],
            variant["id"] if variant else "",
        )
        link_context = self.contexts.get(("supplier_links", link_key))
        if link_context is not None:
            if link_context["code"] != values["supplier_item_code"]:
                raise ImportPlanError("SUPPLIER_ITEM_CODE_CONFLICT")
            link_id = link_context["id"]
            link_action = link_context["action"]
        elif link is None:
            link_id = _import_id(
                self.organization_id,
                "supplier-links",
                _key_text(link_key),
            )
            link_action = "CREATE"
            self.contexts[("supplier_links", link_key)] = {
                "id": link_id,
                "action": link_action,
                "code": values["supplier_item_code"],
            }
        else:
            link_id = str(link.pk)
            link_action = (
                "CHANGE" if link.supplier_item_code != values["supplier_item_code"] else "UNCHANGED"
            )
            self.contexts[("supplier_links", link_key)] = {
                "id": link_id,
                "action": link_action,
                "code": values["supplier_item_code"],
            }
        if link_action in {"CREATE", "CHANGE"} and not self._root("catalog"):
            raise CommandDenied(self.actor)
        quoted_on = datetime.date.fromisoformat(values["quoted_on"])
        zone = ZoneInfo(self.organization.station_zone)
        if quoted_on > datetime.datetime.now(datetime.UTC).astimezone(zone).date():
            raise ImportPlanError("QUOTE_DATE_IN_FUTURE")
        price = suppliers._price(values["price"])
        quote = SupplierQuote.objects.filter(
            organization_id=self.organization_id,
            supplier_item_id=link_id,
            price=price,
            quoted_on=quoted_on,
        ).first()
        if quote is not None:
            action = "UNCHANGED" if link_action == "UNCHANGED" else "CHANGE"
        else:
            action = "CREATE"
        record, conflict = self._existing_record("supplier_prices", row.key, payload)
        if conflict:
            self._error(row, conflict)
            return
        if record is not None:
            action = "UNCHANGED"
        if action != "UNCHANGED":
            if "active" in supplier_context:
                if not supplier_context["active"]:
                    raise ImportPlanError("SUPPLIER_INACTIVE")
            elif supplier_state is not None and not supplier_state.active:
                raise ImportPlanError("SUPPLIER_INACTIVE")
        prepared = {
            "supplier_id": supplier_context["id"],
            "item_id": item["id"],
            "variant_id": variant["id"] if variant else None,
            "supplier_item_id": link_id,
            "supplier_item_code": values["supplier_item_code"],
            "link_action": link_action,
            "price": price,
            "quoted_on": quoted_on,
            "existing": quote,
            "show_price": self._root("financial_view"),
        }
        self._finish(
            row,
            "supplier_prices",
            payload,
            "SUPPLIER_QUOTE",
            str(quote.pk)
            if quote
            else _target_id(self.organization_id, "supplier_prices", row.key),
            action,
            prepared,
        )


def build_plan(actor, parsed):
    with transaction.atomic():
        return ImportPlanner(actor, parsed).build()


def _apply_catalog(record, receipt, current, org_id):
    values = record.prepared["values"]
    if record.action == "CREATE":
        row = CatalogItem.objects.create(
            id=record.target_id,
            organization_id=org_id,
            active=record.prepared["active"],
            **values,
        )
        catalog._write_event(receipt, current, row, "ITEM_CREATED", catalog.item_snapshot(row))
        return
    row = CatalogItem.objects.select_for_update().get(organization_id=org_id, pk=record.target_id)
    changed_fields = {field for field, value in values.items() if getattr(row, field) != value}
    if changed_fields:
        if changed_fields & {
            "base_unit",
            "tracking_mode",
            "kind",
        } and catalog.has_posted_transactions(item_id=row.pk):
            raise CommandRefused("ITEM_HAS_POSTED_TRANSACTIONS")
        if (
            values["base_unit"] != row.base_unit
            and UnitConversion.objects.filter(item=row, state="ACTIVE").exists()
        ):
            raise CommandRefused("BASE_UNIT_HAS_PACKAGING_UNITS")
        if values["kind"] != "INVENTORY" and (
            CatalogVariant.objects.filter(item=row, lot_policy__isnull=False).exists()
            or CatalogVariant.objects.filter(item=row, expiry_policy__isnull=False).exists()
        ):
            raise CommandRefused("VARIANT_OVERRIDES_NEED_INVENTORY_KIND")
        for field, value in values.items():
            setattr(row, field, value)
        row.revision += 1
        row.save(update_fields=[*values, "revision"])
        catalog._write_event(receipt, current, row, "ITEM_UPDATED", catalog.item_snapshot(row))
    if row.active != record.prepared["active"]:
        row.active = record.prepared["active"]
        row.revision += 1
        row.save(update_fields=["active", "revision"])
        catalog._write_event(
            receipt,
            current,
            row,
            "ITEM_REACTIVATED" if row.active else "ITEM_DEACTIVATED",
            catalog.item_snapshot(row),
        )


def _apply_variant(record, receipt, current, org_id):
    values = record.prepared["values"]
    item = CatalogItem.objects.select_for_update().get(
        organization_id=org_id, pk=record.prepared["item_id"]
    )
    if record.action == "CREATE":
        if not item.variants.exists() and catalog.has_posted_transactions(item_id=item.pk):
            raise CommandRefused("ITEM_HAS_POSTED_TRANSACTIONS")
        catalog._check_variant(org_id, item, values)
        row = CatalogVariant.objects.create(
            id=record.target_id,
            organization_id=org_id,
            item=item,
            active=record.prepared["active"],
            **values,
        )
        catalog._write_event(
            receipt,
            current,
            item,
            "VARIANT_CREATED",
            catalog.variant_snapshot(row),
            variant=row,
        )
        return
    row = CatalogVariant.objects.select_for_update().get(
        organization_id=org_id, item=item, pk=record.target_id
    )
    changed = any(getattr(row, field) != value for field, value in values.items())
    if changed:
        catalog._check_variant(org_id, item, values, variant_id=row.pk)
        for field, value in values.items():
            setattr(row, field, value)
        row.revision += 1
        row.save(update_fields=[*values, "revision"])
        catalog._write_event(
            receipt,
            current,
            item,
            "VARIANT_UPDATED",
            catalog.variant_snapshot(row),
            variant=row,
        )
    if row.active != record.prepared["active"]:
        row.active = record.prepared["active"]
        row.revision += 1
        row.save(update_fields=["active", "revision"])
        catalog._write_event(
            receipt,
            current,
            item,
            "VARIANT_REACTIVATED" if row.active else "VARIANT_DEACTIVATED",
            catalog.variant_snapshot(row),
            variant=row,
        )


def _apply_location(record, receipt, current, org_id):
    prepared = record.prepared
    if record.action == "CREATE":
        parent = (
            StorageLocation.objects.select_for_update().get(
                organization_id=org_id, pk=prepared["parent_id"]
            )
            if prepared["parent_id"]
            else None
        )
        if parent is not None:
            from cya.inventory.counts import location_has_open_count

            if location_has_open_count(org_id, parent.pk):
                raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
        row = StorageLocation.objects.create(
            id=record.target_id,
            organization_id=org_id,
            parent=parent,
            name=prepared["path"][-1],
            kind=prepared["kind"],
            state=prepared["state"],
        )
        _location_event(receipt, current, row, "CREATED")
        return
    row = StorageLocation.objects.select_for_update().get(
        organization_id=org_id, pk=record.target_id
    )
    if row.kind != prepared["kind"]:
        raise CommandRefused("LOCATION_KIND_IMMUTABLE")
    if row.state != prepared["state"]:
        if prepared["state"] == "RETIRED":
            if StorageLocation.objects.filter(
                organization_id=org_id, parent=row, state="ACTIVE"
            ).exists():
                raise CommandRefused("LOCATION_HAS_ACTIVE_CHILDREN")
            if StockBalance.objects.filter(
                organization_id=org_id, location=row, quantity__gt=0
            ).exists():
                raise CommandRefused("LOCATION_HAS_STOCK")
            from cya.inventory.counts import location_has_open_count
            from cya.inventory.property import location_has_property

            if location_has_property(org_id, row.pk):
                raise CommandRefused("LOCATION_HAS_PROPERTY")
            if location_has_open_count(org_id, row.pk):
                raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
            row.state = "RETIRED"
            row.save(update_fields=["state"])
            _location_event(receipt, current, row, "RETIRED")
        else:
            from cya.inventory.counts import location_has_open_count

            if location_has_open_count(org_id, row.pk):
                raise CommandRefused("LOCATION_HAS_OPEN_COUNT")
            if (
                StorageLocation.objects.filter(
                    organization_id=org_id, parent_id=row.parent_id, name=row.name
                )
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("SIBLING_NAME_EXISTS")
            row.state = "ACTIVE"
            row.save(update_fields=["state"])
            _location_event(receipt, current, row, "RESTORED")


def _location_event(receipt, current, row, event_type):
    from cya.inventory.models import StorageLocationEvent

    previous = StorageLocationEvent.objects.filter(location=row).order_by("-sequence").first()
    StorageLocationEvent.objects.create(
        organization_id=row.organization_id,
        location=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        name=row.name,
        parent_id_at_time=row.parent_id,
        kind=row.kind,
        state=row.state,
        recorded_at=receipt.recorded_at,
    )


def _apply_supplier(record, receipt, current, org_id):
    values = record.prepared["values"]
    if record.action == "CREATE":
        row = Supplier.objects.create(
            id=record.target_id,
            organization_id=org_id,
            name_key=suppliers.name_key(values["name"]),
            active=True,
            **values,
        )
        _supplier_event(receipt, current, row, "CREATED")
        if not record.prepared["active"]:
            row.active = False
            row.revision += 1
            _supplier_event(receipt, current, row, "DEACTIVATED")
            row.save(update_fields=["active", "revision"])
        return
    row = Supplier.objects.select_for_update().get(organization_id=org_id, pk=record.target_id)
    changed = any(getattr(row, field) != value for field, value in values.items())
    active = record.prepared["active"]
    if not changed and row.active == active:
        return
    was_active = row.active
    for field_name, value in values.items():
        setattr(row, field_name, value)
    row.name_key = suppliers.name_key(row.name)
    row.active = active
    row.revision += 1
    if was_active != active:
        event_type = "REACTIVATED" if active else "DEACTIVATED"
    else:
        event_type = "UPDATED"
    _supplier_event(receipt, current, row, event_type)
    row.save(update_fields=[*values, "name_key", "active", "revision"])


def _supplier_event(receipt, current, row, event_type):
    from cya.inventory.models import SupplierEvent

    previous = SupplierEvent.objects.filter(supplier=row).order_by("-sequence").first()
    SupplierEvent.objects.create(
        organization_id=row.organization_id,
        supplier=row,
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=suppliers.snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _apply_unit(record, receipt, current, org_id):
    prepared = record.prepared
    if record.action == "CREATE":
        item = CatalogItem.objects.select_for_update().get(
            organization_id=org_id, pk=prepared["item_id"]
        )
        variant = (
            CatalogVariant.objects.select_for_update().get(
                organization_id=org_id, pk=prepared["variant_id"]
            )
            if prepared["variant_id"]
            else None
        )
        row = UnitConversion.objects.create(
            id=record.target_id,
            organization_id=org_id,
            item=item,
            variant=variant,
            variant_key=str(variant.pk) if variant else "",
            unit=prepared["unit"],
            unit_key=units.unit_key(prepared["unit"]),
            active_unit_key=units.unit_key(prepared["unit"])
            if prepared["state"] == "ACTIVE"
            else None,
            base_quantity=prepared["base_quantity"],
            base_unit=prepared["base_unit"],
            state=prepared["state"],
        )
        catalog._write_event(
            receipt,
            current,
            item,
            "UNIT_ADDED",
            units.conversion_snapshot(row),
            variant=variant,
            unit_conversion=row,
        )
        return
    row = UnitConversion.objects.select_for_update().get(
        organization_id=org_id, pk=record.target_id
    )
    if prepared["state"] == "ACTIVE":
        if row.state == "RETIRED":
            raise CommandRefused("UNIT_CONVERSION_IMMUTABLE")
        if row.base_quantity != prepared["base_quantity"] or row.base_unit != prepared["base_unit"]:
            raise CommandRefused("UNIT_CONVERSION_IMMUTABLE")
        return
    if row.state == "ACTIVE":
        for barcode in CatalogBarcode.objects.select_for_update().filter(
            organization_id=org_id, unit_conversion=row, state="ACTIVE"
        ):
            barcode.state = "RETIRED"
            barcode.active_code = None
            barcode.save(update_fields=["state", "active_code"])
            catalog._write_event(
                receipt,
                current,
                row.item,
                "BARCODE_RETIRED",
                catalog.barcode_snapshot(barcode),
                variant=barcode.variant,
                barcode=barcode,
            )
        row.state = "RETIRED"
        row.active_unit_key = None
        row.save(update_fields=["state", "active_unit_key"])
        catalog._write_event(
            receipt,
            current,
            row.item,
            "UNIT_RETIRED",
            units.conversion_snapshot(row),
            variant=row.variant,
            unit_conversion=row,
        )


def _apply_barcode(record, receipt, current, org_id):
    prepared = record.prepared
    if record.action == "CREATE":
        item = CatalogItem.objects.select_for_update().get(
            organization_id=org_id, pk=prepared["item_id"]
        )
        variant = (
            CatalogVariant.objects.select_for_update().get(
                organization_id=org_id, pk=prepared["variant_id"]
            )
            if prepared["variant_id"]
            else None
        )
        unit = (
            UnitConversion.objects.select_for_update().get(
                organization_id=org_id, pk=prepared["unit_conversion_id"]
            )
            if prepared["unit_conversion_id"]
            else None
        )
        row = CatalogBarcode.objects.create(
            id=record.target_id,
            organization_id=org_id,
            item=item,
            variant=variant,
            code=prepared["code"],
            active_code=prepared["code"] if prepared["state"] == "ACTIVE" else None,
            unit_conversion=unit,
            state=prepared["state"],
        )
        catalog._write_event(
            receipt,
            current,
            item,
            "BARCODE_ADDED",
            catalog.barcode_snapshot(row),
            variant=variant,
            barcode=row,
        )
        return
    row = CatalogBarcode.objects.select_for_update().get(
        organization_id=org_id, pk=record.target_id
    )
    if prepared["state"] == "RETIRED" and row.state == "ACTIVE":
        row.state = "RETIRED"
        row.active_code = None
        row.save(update_fields=["state", "active_code"])
        catalog._write_event(
            receipt,
            current,
            row.item,
            "BARCODE_RETIRED",
            catalog.barcode_snapshot(row),
            variant=row.variant,
            barcode=row,
        )
    elif prepared["state"] == "ACTIVE" and row.state == "RETIRED":
        row.state = "ACTIVE"
        row.active_code = row.code
        row.save(update_fields=["state", "active_code"])
        catalog._write_event(
            receipt,
            current,
            row.item,
            "BARCODE_ADDED",
            catalog.barcode_snapshot(row),
            variant=row.variant,
            barcode=row,
        )


def _apply_opening(record, receipt, current, org_id):
    transaction_id = record.transaction_id
    post = ledger.prepare_posting(
        current,
        org_id,
        transaction_id,
        transaction_type="OPENING_BALANCE",
        lines=[record.prepared["line"]],
    )
    post(receipt, current)


def _apply_threshold(record, receipt, current, org_id):
    prepared = record.prepared
    if prepared["clear"]:
        if prepared["existing"] is None:
            raise CommandRefused("THRESHOLD_NOT_FOUND")
        latest = thresholds.latest_event(prepared["existing"])
        if latest is None or latest.event_type == "CLEARED":
            return
        threshold = prepared["existing"]
        event_type = "CLEARED"
        sequence = latest.sequence + 1
        levels = (None, None, None)
    elif prepared["existing"] is None:
        threshold = StockThreshold.objects.create(
            id=record.target_id,
            organization_id=org_id,
            scope=prepared["scope"],
            location_id=prepared["location_id"],
            item_id=prepared["item_id"],
            variant_id=prepared["variant_id"],
            command=receipt,
            actor_user=current.user,
            actor_roles_at_time=list(current.roles),
            actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
            recorded_at=receipt.recorded_at,
        )
        event_type = "SET"
        sequence = 1
        levels = prepared["levels"]
    else:
        threshold = prepared["existing"]
        latest = thresholds.latest_event(threshold)
        current_levels = (
            (latest.minimum, latest.target, latest.maximum)
            if latest is not None and latest.event_type == "SET"
            else (None, None, None)
        )
        if current_levels == prepared["levels"]:
            return
        event_type = "SET"
        sequence = (latest.sequence if latest else 0) + 1
        levels = prepared["levels"]
    thresholds._append(
        receipt,
        current,
        threshold,
        event_type,
        sequence,
        levels,
        "Imported",
    )


def _apply_receipt(record, receipt, current, org_id):
    prepared = record.prepared
    row = InventoryReceipt.objects.create(
        id=record.target_id,
        organization_id=org_id,
        status="DRAFT",
        source_type=prepared["header"]["source_type"],
        supplier_id=prepared["header"]["supplier_id"],
        source_text=prepared["header"]["source_text"],
        receipt_type_id=prepared["header"]["receipt_type"],
        received_on=prepared["header"]["received_on"],
        reference=prepared["header"]["reference"],
        notes=prepared["header"]["notes"],
        receiver_id=prepared["header"]["receiver_id"],
        created_by=current.user,
        created_at=receipt.recorded_at,
    )
    for line in prepared["lines"]:
        InventoryReceiptLine.objects.create(
            organization_id=org_id,
            receipt=row,
            line_number=line["line_number"],
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            unit_conversion_id=line["unit_conversion_id"],
            quantity=line["quantity"],
            location_id=line["location_id"],
            lot=line["lot"],
            expiry=line["expiry"] or None,
            unit_cost=line["unit_cost"],
            cost_author_id=current.user.pk if line["unit_cost"] is not None else None,
            cost_stale=False,
        )
    receiving._write_event(receipt, current, row, "CREATED", {})
    post = ledger.prepare_posting(
        current,
        org_id,
        record.transaction_id,
        transaction_type="RECEIPT",
        lines=[
            {
                "item_id": line["item_id"],
                "variant_id": line["variant_id"],
                "location_id": line["location_id"],
                "quantity": line["quantity"],
                "unit_conversion_id": line["unit_conversion_id"],
                "lot": line["lot"],
                "expiry": line["expiry"] or None,
                "unit_cost": line["unit_cost"],
            }
            for line in prepared["lines"]
        ],
        authored_costs=frozenset(),
    )
    post(receipt, current)
    row.status = "POSTED"
    row.posted_transaction_id = record.transaction_id
    row.posted_at = receipt.recorded_at
    row.revision += 1
    row.save(update_fields=["status", "posted_transaction", "posted_at", "revision"])
    receiving._write_event(receipt, current, row, "POSTED", {})


def _apply_count(record, receipt, current, org_id):
    scope = record.prepared["scope"]
    row = InventoryCount.objects.create(
        id=record.target_id,
        organization_id=org_id,
        kind="SESSION",
        status="OPEN",
        location_id=scope["location_id"],
        category=scope["category"],
        item_id=scope["item_id"],
        variant_id=scope["variant_id"],
        title=scope["title"],
        note=scope["note"],
        opened_by=current.user,
        opened_at=receipt.recorded_at,
    )
    groups = {}
    for line in record.prepared["lines"]:
        if line.get("deferred_balance"):
            balance = StockBalance.objects.filter(
                organization_id=org_id,
                item_id=line["item_id"],
                variant_id=line["variant_id"],
                location_id=line["location_id"],
                lot=line["lot"],
                expiry=line["expiry"],
            ).first()
            if balance is None:
                raise CommandRefused("COUNT_GROUP_NOT_FOUND")
            line["balance_id"] = str(balance.pk)
        if line["finding"] == "UNEXPECTED" or not line["balance_id"]:
            continue
        balance = StockBalance.objects.get(organization_id=org_id, pk=line["balance_id"])
        group = InventoryCountGroup.objects.create(
            organization_id=org_id,
            count=row,
            group_number=len(groups) + 1,
            balance=balance,
            location_id=balance.location_id,
            item_id=balance.item_id,
            variant_id=balance.variant_id,
            lot=balance.lot,
            expiry=balance.expiry,
        )
        groups[line["line_number"]] = group
    counts.record_event(receipt, current, row, "OPENED", {})
    for line in record.prepared["lines"]:
        InventoryCountLine.objects.create(
            organization_id=org_id,
            count=row,
            line_number=line["line_number"],
            command=receipt,
            location_id=line["location_id"],
            item_id=line["item_id"],
            variant_id=line["variant_id"],
            lot=line["lot"],
            expiry=line["expiry"],
            counted_quantity=line["counted_quantity"],
            finding=line["finding"],
            group=groups.get(line["line_number"]),
            balance_id=line["balance_id"],
            counter=current.user,
            counted_at=receipt.recorded_at,
        )
    row.status = "FINISHED"
    row.finished_by = current.user
    row.finished_at = receipt.recorded_at
    row.revision += 1
    row.save(update_fields=["status", "finished_by", "finished_at", "revision"])
    counts.record_event(receipt, current, row, "FINISHED", {})


def _apply_price(record, receipt, current, org_id):
    prepared = record.prepared
    link = CatalogSupplierItem.objects.filter(
        organization_id=org_id, pk=prepared["supplier_item_id"]
    ).first()
    if link is None:
        link = CatalogSupplierItem.objects.create(
            id=prepared["supplier_item_id"],
            organization_id=org_id,
            supplier_id=prepared["supplier_id"],
            item_id=prepared["item_id"],
            variant_id=prepared["variant_id"],
            variant_key=prepared["variant_id"] or "",
            supplier_item_code=prepared["supplier_item_code"],
        )
        catalog._write_event(
            receipt,
            current,
            link.item,
            "SOURCE_ADDED",
            suppliers.supplier_item_snapshot(link),
            variant=link.variant,
            supplier_item=link,
        )
    else:
        link = CatalogSupplierItem.objects.select_for_update().get(
            organization_id=org_id, pk=prepared["supplier_item_id"]
        )
        if link.supplier_item_code != prepared["supplier_item_code"]:
            link.supplier_item_code = prepared["supplier_item_code"]
            link.revision += 1
            link.save(update_fields=["supplier_item_code", "revision"])
            catalog._write_event(
                receipt,
                current,
                link.item,
                "SOURCE_UPDATED",
                suppliers.supplier_item_snapshot(link),
                variant=link.variant,
                supplier_item=link,
            )
    if record.action == "UNCHANGED" or prepared["existing"] is not None:
        return
    previous = SupplierQuote.objects.filter(supplier_item=link).order_by("-sequence").first()
    SupplierQuote.objects.create(
        id=record.target_id,
        organization_id=org_id,
        supplier_item=link,
        sequence=(previous.sequence if previous else 0) + 1,
        price=prepared["price"],
        quoted_on=prepared["quoted_on"],
        command=receipt,
        actor_user=current.user,
        actor_roles_at_time=list(current.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
        recorded_at=receipt.recorded_at,
    )


APPLIERS = {
    "catalog": _apply_catalog,
    "variants": _apply_variant,
    "locations": _apply_location,
    "suppliers": _apply_supplier,
    "units": _apply_unit,
    "barcodes": _apply_barcode,
    "opening_balances": _apply_opening,
    "thresholds": _apply_threshold,
    "receipts": _apply_receipt,
    "counts": _apply_count,
    "supplier_prices": _apply_price,
}


def apply_import(plan, receipt, current):
    org_id = str(current.user.organization_id)
    results = []
    for record in plan.records:
        if record.action == "UNCHANGED":
            if record.write_record:
                _write_import_record(record, receipt, org_id)
            results.append(
                {
                    "kind": record.kind,
                    "key": record.key,
                    "action": record.action,
                    "target_id": record.target_id,
                }
            )
            continue
        APPLIERS[record.kind](record, receipt, current, org_id)
        _write_import_record(record, receipt, org_id)
        results.append(
            {
                "kind": record.kind,
                "key": record.key,
                "action": record.action,
                "target_id": record.target_id,
            }
        )
    return results


def _write_import_record(record, receipt, org_id):
    if not record.write_record:
        return
    InventoryImportRecord.objects.create(
        organization_id=org_id,
        kind=record.kind,
        key=record.key,
        key_digest=_key_digest(record.key),
        payload_digest=record.payload_digest,
        public_payload_digest=record.public_payload_digest,
        actor_user_id=receipt.actor_user_id,
        target_type=record.target_type,
        target_id=record.target_id,
        ledger_transaction_id=record.transaction_id if record.action == "CREATE" else None,
        command=receipt,
        recorded_at=receipt.recorded_at,
    )


def _command_response(records, counts):
    def ids(predicate):
        return sorted({record.target_id for record in records if predicate(record)})

    catalog_item_ids = set()
    for record in records:
        if record.action == "UNCHANGED":
            continue
        if record.kind == "catalog":
            catalog_item_ids.add(record.target_id)
        elif record.kind in {"variants", "units", "barcodes", "supplier_prices"}:
            catalog_item_ids.add(str(record.prepared["item_id"]))
    return {
        "counts": counts,
        "transaction_ids": sorted(
            {
                record.transaction_id
                for record in records
                if record.action == "CREATE" and record.transaction_id is not None
            }
        ),
        "receipt_ids": ids(
            lambda record: record.kind == "receipts" and record.action != "UNCHANGED"
        ),
        "receipt_transactions": {
            record.target_id: record.transaction_id
            for record in records
            if record.kind == "receipts"
            and record.action == "CREATE"
            and record.transaction_id is not None
        },
        "count_ids": ids(lambda record: record.kind == "counts" and record.action != "UNCHANGED"),
        "threshold_ids": ids(
            lambda record: record.kind == "thresholds" and record.action != "UNCHANGED"
        ),
        "supplier_ids": ids(
            lambda record: record.kind == "suppliers" and record.action != "UNCHANGED"
        ),
        "quote_ids": ids(
            lambda record: record.kind == "supplier_prices" and record.action != "UNCHANGED"
        ),
        "catalog_item_ids": sorted(catalog_item_ids),
        "location_ids": ids(
            lambda record: record.kind == "locations" and record.action != "UNCHANGED"
        ),
    }


def import_inventory(*, data, filename, token, **context):
    org_id = context["organization_id"]
    canonical_id(context["actor_id"])

    def build(actor):
        parsed = _parse_for_command(data, filename)
        plan = build_plan(actor, parsed)
        if plan.errors:
            if any(error.code == "PERMISSION_DENIED" for error in plan.errors):
                raise CommandDenied(actor)
            raise CommandRefused(plan.errors[0].code)
        if plan.token != token:
            raise CommandRefused("STALE_PREVIEW")
        response = _command_response(plan.records, plan.counts)

        def apply(receipt, current):
            apply_import(plan, receipt, current)

        return Plan(
            response_body=response,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org_id,
            new_snapshot={"schema_version": 1, "values": response},
        )

    return run_command(
        organization_id=org_id,
        operation_id=context["operation_id"],
        command_type=COMMAND,
        request_digest=digest({"file_digest": hashlib.sha256(data).hexdigest()}),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org_id, context["actor_id"]),
        prepare=build,
    )


def _parse_for_command(data, filename):
    from cya.inventory.imports import parse_upload

    return parse_upload(filename, data)


__all__ = [
    "COMMAND",
    "ImportPlan",
    "ImportPlanError",
    "PlannedRecord",
    "actor_for_user",
    "apply_import",
    "build_plan",
    "import_inventory",
]
