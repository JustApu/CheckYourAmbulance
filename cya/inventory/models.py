"""Inventory storage places (SPEC 10.4 STO-1..STO-4, issue #578) and the shared catalog
(SPEC 10.6 CAT-1..CAT-5, issue #580).

Location is the current projection; LocationEvent is its append-only, receipt-linked history.
Writers use cya.inventory.commands so the projection and history commit together. Catalog
records are written only by cya.inventory.catalog, which keeps CatalogEvent in step.
"""

from django.db import models
from django.db.models.functions import Abs
from django.db.models.lookups import Exact
from django.utils import timezone

from cya.accounts.fields import IdentityIDField, new_id
from cya.core.fields import organization_fk

LOCATION_KINDS = ("ORDINARY", "QUARANTINE", "IN_TRANSIT")
LOCATION_STATES = ("ACTIVE", "RETIRED")
LOCATION_EVENT_TYPES = ("CREATED", "RENAMED", "MOVED", "RETIRED", "RESTORED")
INVENTORY_GRANT_PERMISSIONS = (
    "view_stock",
    "withdraw",
    "manage_stock",
    "adjust",
    "manage_storage",
    "manage_access",
    "catalog",
    "financial_view",
    "financial_manage",
    "property",
    "directory",
    "inventory_settings",
    "backdate_beyond_window",
)
INVENTORY_ROOT_PERMISSIONS = ("catalog", "directory", "inventory_settings")
INVENTORY_GRANT_EFFECTS = ("ALLOW", "DENY", "NONE")
INVENTORY_BUILTIN_ROLES = (
    "CREW",
    "SUPERVISOR",
    "SUPPLY_OFFICER",
    "VEHICLE_OFFICER",
    "ADMINISTRATOR",
)


class StorageLocation(models.Model):
    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    parent = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="children")
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, default="ORDINARY")
    state = models.CharField(max_length=10, default="ACTIVE")
    # The two-stage transfer whose dispatch made this in-transit location (MOV-8, issue #592):
    # set exactly when the kind is IN_TRANSIT, and never changed.
    transfer = models.OneToOneField(
        "InventoryTransfer", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "storage_location"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="storage_loc_org_id"),
            models.UniqueConstraint(
                fields=["organization", "parent", "name"],
                name="storage_loc_sibling",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=LOCATION_KINDS), name="storage_loc_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=LOCATION_STATES), name="storage_loc_state"
            ),
            models.CheckConstraint(condition=models.Q(name__regex=r"\S"), name="storage_loc_name"),
            models.CheckConstraint(
                condition=models.Q(kind="IN_TRANSIT", transfer__isnull=False)
                | (~models.Q(kind="IN_TRANSIT") & models.Q(transfer__isnull=True)),
                name="storage_loc_transit_transfer",
            ),
        ]

    def __str__(self):
        return f"StorageLocation {self.name} ({self.pk})"


class StorageLocationEvent(models.Model):
    """One immutable action, with the complete post-action location state."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=12)
    name = models.CharField(max_length=200)
    parent_id_at_time = IdentityIDField(null=True)
    kind = models.CharField(max_length=20)
    state = models.CharField(max_length=10)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "storage_location_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="storage_evt_org_id"),
            models.UniqueConstraint(fields=["location", "sequence"], name="storage_evt_sequence"),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="storage_evt_seq_min"),
            models.CheckConstraint(
                condition=models.Q(event_type__in=LOCATION_EVENT_TYPES),
                name="storage_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=LOCATION_KINDS), name="storage_evt_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=LOCATION_STATES), name="storage_evt_state"
            ),
        ]

    def __str__(self):
        return f"StorageLocationEvent {self.event_type} #{self.sequence} ({self.pk})"


class InventoryGrant(models.Model):
    """Append-only grant revisions; latest revision per role, permission and location is current."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    built_in_role = models.CharField(max_length=30, null=True)  # noqa: DJ001 (exclusive role FK)
    custom_role = models.ForeignKey(
        "cya_authorization.CustomRole",
        null=True,
        on_delete=models.PROTECT,
        related_name="inventory_grants",
    )
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="inventory_grants"
    )
    permission = models.CharField(max_length=32)
    effect = models.CharField(max_length=5)
    revision = models.PositiveIntegerField()
    prior_grant = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_grant"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_grant_org_id"),
            models.CheckConstraint(
                condition=(
                    models.Q(built_in_role__isnull=False, custom_role__isnull=True)
                    | models.Q(built_in_role__isnull=True, custom_role__isnull=False)
                ),
                name="inv_grant_one_role",
            ),
            models.CheckConstraint(
                condition=models.Q(built_in_role__in=INVENTORY_BUILTIN_ROLES)
                | models.Q(built_in_role__isnull=True),
                name="inv_grant_role",
            ),
            models.CheckConstraint(
                condition=models.Q(permission__in=INVENTORY_GRANT_PERMISSIONS),
                name="inv_grant_permission",
            ),
            models.CheckConstraint(
                condition=models.Q(effect__in=INVENTORY_GRANT_EFFECTS), name="inv_grant_effect"
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="inv_grant_revision"),
            models.CheckConstraint(
                condition=(
                    models.Q(revision=1, prior_grant__isnull=True)
                    | models.Q(revision__gt=1, prior_grant__isnull=False)
                ),
                name="inv_grant_prior_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(permission__in=INVENTORY_ROOT_PERMISSIONS, location__isnull=True)
                | ~models.Q(permission__in=INVENTORY_ROOT_PERMISSIONS),
                name="inv_grant_root_scope",
            ),
        ]

    def __str__(self):
        role = self.built_in_role or self.custom_role_id
        return f"InventoryGrant {role}/{self.permission}/{self.revision}"


# Shared catalog records (SPEC INVM-2, CAT-1 to CAT-5; issue #580). They live in the Inventory
# app while Inventory is their only user; Purchasing (issue #621) will read the same tables.
CATALOG_KINDS = ("INVENTORY", "NON_STOCK", "SERVICE")
CATALOG_TRACKING_MODES = ("CONSUMABLE", "RETURNABLE", "INDIVIDUAL")
CATALOG_POLICIES = ("NOT_TRACKED", "OPTIONAL", "REQUIRED")
CATALOG_BARCODE_STATES = ("ACTIVE", "RETIRED")
CATALOG_EVENT_TYPES = (
    "ITEM_CREATED",
    "ITEM_UPDATED",
    "ITEM_DEACTIVATED",
    "ITEM_REACTIVATED",
    "VARIANT_CREATED",
    "VARIANT_UPDATED",
    "VARIANT_DEACTIVATED",
    "VARIANT_REACTIVATED",
    "BARCODE_ADDED",
    "BARCODE_RETIRED",
    # An item's suppliers (CAT-8, issue #582): the catalog_supplier_item link.
    "SOURCE_ADDED",
    "SOURCE_UPDATED",
    "SOURCE_DEACTIVATED",
    "SOURCE_REACTIVATED",
    # Packaging units (CAT-6, CAT-7, issue #581): the unit_conversion rows.
    "UNIT_ADDED",
    "UNIT_RETIRED",
)
UNIT_CONVERSION_STATES = ("ACTIVE", "RETIRED")
# The largest number of base units one packaging unit may hold (a synthetic case of 1,000 boxes
# of 1,000 each is the largest expected); the base unit is the smallest unit counted.
MAX_BASE_QUANTITY = 1000000


class CatalogItem(models.Model):
    """One catalog item (CAT-1). Inventory settings are present exactly for inventory items."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    internal_id = models.CharField(max_length=64)
    name = models.CharField(max_length=200)
    base_unit = models.CharField(max_length=40)
    description = models.TextField(default="", blank=True)
    category = models.CharField(max_length=100, default="", blank=True)
    alternate_names = models.JSONField(default=list)
    notes = models.TextField(default="", blank=True)
    kind = models.CharField(max_length=10)
    tracking_mode = models.CharField(max_length=12, null=True)  # noqa: DJ001 (inventory only)
    lot_policy = models.CharField(max_length=12, null=True)  # noqa: DJ001 (inventory only)
    expiry_policy = models.CharField(max_length=12, null=True)  # noqa: DJ001 (inventory only)
    # SPEC 18.0.0 EXW-1 (issue #601): this item's own expiration warning intervals, largest first;
    # None uses Inventory's (cya.core.expiry_warnings), [] warns for none. Inventory items only.
    expiry_warning_days = models.JSONField(null=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "catalog_item"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="catalog_item_org_id"),
            models.UniqueConstraint(
                fields=["organization", "internal_id"], name="catalog_item_internal_id"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=CATALOG_KINDS), name="catalog_item_kind"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="INVENTORY",
                        tracking_mode__in=CATALOG_TRACKING_MODES,
                        lot_policy__in=CATALOG_POLICIES,
                        expiry_policy__in=CATALOG_POLICIES,
                    )
                    | (
                        ~models.Q(kind="INVENTORY")
                        & models.Q(
                            tracking_mode__isnull=True,
                            lot_policy__isnull=True,
                            expiry_policy__isnull=True,
                            expiry_warning_days__isnull=True,
                        )
                    )
                ),
                name="catalog_item_inventory_settings",
            ),
            models.CheckConstraint(condition=models.Q(name__regex=r"\S"), name="catalog_item_name"),
            models.CheckConstraint(
                condition=models.Q(internal_id__regex=r"\S"), name="catalog_item_internal_id_text"
            ),
            models.CheckConstraint(
                condition=models.Q(base_unit__regex=r"\S"), name="catalog_item_base_unit"
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="catalog_item_revision"
            ),
        ]

    def __str__(self):
        return f"CatalogItem {self.internal_id} ({self.pk})"


class CatalogVariant(models.Model):
    """A variant of a parent item (CAT-2); a null policy inherits the parent's."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="variants")
    internal_id = models.CharField(max_length=64)
    attributes = models.JSONField(default=dict)
    lot_policy = models.CharField(max_length=12, null=True)  # noqa: DJ001 (null inherits)
    expiry_policy = models.CharField(max_length=12, null=True)  # noqa: DJ001 (null inherits)
    notes = models.TextField(default="", blank=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "catalog_variant"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="catalog_variant_org_id"),
            models.UniqueConstraint(
                fields=["organization", "internal_id"], name="catalog_variant_internal_id"
            ),
            models.CheckConstraint(
                condition=models.Q(lot_policy__in=CATALOG_POLICIES)
                | models.Q(lot_policy__isnull=True),
                name="catalog_variant_lot_policy",
            ),
            models.CheckConstraint(
                condition=models.Q(expiry_policy__in=CATALOG_POLICIES)
                | models.Q(expiry_policy__isnull=True),
                name="catalog_variant_expiry_policy",
            ),
            models.CheckConstraint(
                condition=models.Q(internal_id__regex=r"\S"),
                name="catalog_variant_internal_id_text",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="catalog_variant_revision"
            ),
        ]

    def __str__(self):
        return f"CatalogVariant {self.internal_id} ({self.pk})"


class CatalogBarcode(models.Model):
    """A code assigned to an item or one of its variants; retired codes are kept (CAT-1, CAT-9).

    ``active_code`` repeats ``code`` while the barcode is active and is null once retired, so the
    unique index admits one active assignment per code in an agency (MariaDB has no partial
    indexes; NULLs never collide).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="barcodes")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="barcodes"
    )
    # Codes are printable ASCII and case-sensitive (QR, Code 128), so they compare as bytes.
    code = models.CharField(max_length=128, db_collation="ascii_bin")
    active_code = models.CharField(  # noqa: DJ001 (unique while active)
        max_length=128, null=True, db_collation="ascii_bin"
    )
    state = models.CharField(max_length=8, default="ACTIVE")
    # The packaging unit this code identifies (CAT-6, CAT-9); null for the base unit.
    unit_conversion = models.ForeignKey(
        "UnitConversion", null=True, on_delete=models.PROTECT, related_name="barcodes"
    )

    class Meta:
        db_table = "catalog_barcode"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="catalog_barcode_org_id"),
            models.UniqueConstraint(
                fields=["organization", "active_code"], name="catalog_barcode_active_code"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(state="ACTIVE", active_code=models.F("code"))
                    | models.Q(state="RETIRED", active_code__isnull=True)
                ),
                name="catalog_barcode_state",
            ),
            models.CheckConstraint(
                condition=models.Q(code__regex=r"^[!-~]+$"), name="catalog_barcode_code"
            ),
        ]

    def __str__(self):
        return f"CatalogBarcode {self.code} ({self.pk})"


class CatalogEvent(models.Model):
    """One immutable catalog change with the complete post-change record (CAT-5)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="events")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="events"
    )
    barcode = models.ForeignKey(
        CatalogBarcode, null=True, on_delete=models.PROTECT, related_name="events"
    )
    supplier_item = models.ForeignKey(
        "CatalogSupplierItem", null=True, on_delete=models.PROTECT, related_name="events"
    )
    unit_conversion = models.ForeignKey(
        "UnitConversion", null=True, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=20)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "catalog_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="catalog_evt_org_id"),
            models.UniqueConstraint(fields=["item", "sequence"], name="catalog_evt_sequence"),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="catalog_evt_seq_min"),
            models.CheckConstraint(
                condition=models.Q(event_type__in=CATALOG_EVENT_TYPES), name="catalog_evt_type"
            ),
        ]

    def __str__(self):
        return f"CatalogEvent {self.event_type} #{self.sequence} ({self.pk})"


# Shared supplier directory (SPEC INVM-2, CAT-8; issue #582). Suppliers are never deleted, so
# receipts and dispositions keep their supplier reference after it becomes inactive.
SUPPLIER_EVENT_TYPES = ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED")


class Supplier(models.Model):
    """One supplier (CAT-8). ``name_key`` is the case-folded name, unique in the agency, because
    imports match suppliers by name (IRP-4)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    name = models.CharField(max_length=200)
    name_key = models.CharField(max_length=600, db_collation="utf8mb4_bin")
    supplier_type = models.CharField(max_length=100, default="", blank=True)
    contact_person = models.CharField(max_length=200, default="", blank=True)
    email = models.CharField(max_length=254, default="", blank=True)
    phone = models.CharField(max_length=40, default="", blank=True)
    address = models.TextField(default="", blank=True)
    website = models.CharField(max_length=300, default="", blank=True)
    account_number = models.CharField(max_length=100, default="", blank=True)
    notes = models.TextField(default="", blank=True)
    # Does maintenance work (SPEC 19.0.0 MVN-1, issue #809); such a supplier may sell goods too.
    service_vendor = models.BooleanField(default=False, db_default=False)
    active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "supplier"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="supplier_org_id"),
            models.UniqueConstraint(fields=["organization", "name_key"], name="supplier_name"),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="supplier_name_text"
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="supplier_revision"),
        ]

    def __str__(self):
        return f"Supplier {self.name} ({self.pk})"


class SupplierEvent(models.Model):
    """One immutable supplier change with the complete post-change record."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=12)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "supplier_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="supplier_evt_org_id"),
            models.UniqueConstraint(fields=["supplier", "sequence"], name="supplier_evt_sequence"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="supplier_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=SUPPLIER_EVENT_TYPES), name="supplier_evt_type"
            ),
        ]

    def __str__(self):
        return f"SupplierEvent {self.event_type} #{self.sequence} ({self.pk})"


class CatalogSupplierItem(models.Model):
    """One supplier of a catalog item or variant, with the supplier's item code (CAT-8).

    Quoted prices are financial data (IAZ-2) and are not stored here: they are dated, append-only
    SupplierQuote rows on this link. A link is never deleted; ``variant_key`` is the variant
    id or empty, so each supplier is listed once per item or variant. Its history is the item's
    catalog_event rows (``SOURCE_*``).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="supplier_items")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="supplier_items"
    )
    variant_key = models.CharField(max_length=36, default="", blank=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="catalog_items")
    supplier_item_code = models.CharField(max_length=100, default="", blank=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "catalog_supplier_item"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="catalog_source_org_id"),
            models.UniqueConstraint(
                fields=["supplier", "item", "variant_key"], name="catalog_source_once"
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="catalog_source_revision"
            ),
        ]

    def __str__(self):
        return f"CatalogSupplierItem {self.supplier_item_code or '-'} ({self.pk})"


class UnitConversion(models.Model):
    """A packaging unit of an item or one variant with its fixed conversion (CAT-6, CAT-7).

    ``base_quantity`` base units make one ``unit``. A conversion is never edited: it is retired
    and a new one added, which applies only to later transactions, so a posted line keeps the
    quantity, unit and conversion entered (LED-2). ``base_unit`` records the item's base unit
    when the conversion was added. A variant uses its own packaging units and, for a unit name it
    does not define, its item's (CAT-2). ``unit_key`` is the normalized unit name;
    ``active_unit_key`` repeats it while active and is null once retired, so one active unit of a
    name exists per item or variant (``variant_key`` is the variant id or empty).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="unit_conversions")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="unit_conversions"
    )
    variant_key = models.CharField(max_length=36, default="", blank=True)
    unit = models.CharField(max_length=40)
    unit_key = models.CharField(max_length=120, db_collation="utf8mb4_bin")
    active_unit_key = models.CharField(  # noqa: DJ001 (unique while active)
        max_length=120, null=True, db_collation="utf8mb4_bin"
    )
    base_quantity = models.PositiveIntegerField()
    base_unit = models.CharField(max_length=40)
    state = models.CharField(max_length=8, default="ACTIVE")

    class Meta:
        db_table = "unit_conversion"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="unit_conversion_org_id"),
            models.UniqueConstraint(
                fields=["item", "variant_key", "active_unit_key"], name="unit_conversion_active"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(state="ACTIVE", active_unit_key=models.F("unit_key"))
                    | models.Q(state="RETIRED", active_unit_key__isnull=True)
                ),
                name="unit_conversion_state",
            ),
            models.CheckConstraint(
                condition=models.Q(base_quantity__gte=1, base_quantity__lte=MAX_BASE_QUANTITY),
                name="unit_conversion_quantity",
            ),
            models.CheckConstraint(
                condition=models.Q(unit__regex=r"\S"), name="unit_conversion_unit"
            ),
        ]

    def __str__(self):
        return f"UnitConversion {self.unit} = {self.base_quantity} {self.base_unit} ({self.pk})"


# Recipient directory (SPEC 10.13 PROP-4, IAZ-2 directory; issue #612): the people and
# organizations accountable property can be assigned to. It is not a personnel or HR record, so it
# holds only a name, kind and optional contact details. Recipients are never deleted: an inactive
# recipient keeps their history and outstanding property.
RECIPIENT_KINDS = ("PERSON", "ORGANIZATION")
RECIPIENT_EVENT_TYPES = ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED", "LINKED")


class Recipient(models.Model):
    """One recipient (PROP-4).

    ``external`` marks an outside individual or organization; an entry that is not external is a
    member of the agency, with or without a user account. ``user`` links the entry to that member's
    account: an entry for an existing user names it from the start, and a non-user entry may be
    linked later, once. ``name_key`` (the case-folded name) flags likely duplicates and is not
    unique; ``email_key`` (the case-folded email) is unique in the agency, as is ``user``.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=12)
    external = models.BooleanField(default=False)
    user = models.ForeignKey(
        "cya_accounts.User",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recipient_entries",
    )
    name = models.CharField(max_length=200)
    name_key = models.CharField(max_length=600, db_collation="utf8mb4_bin")
    email = models.CharField(max_length=254, default="", blank=True)
    email_key = models.CharField(  # noqa: DJ001 - NULL when there is no email, so it may repeat
        max_length=254, null=True, blank=True, db_collation="utf8mb4_bin"
    )
    phone = models.CharField(max_length=40, default="", blank=True)
    address = models.TextField(default="", blank=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "recipient"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="recipient_org_id"),
            models.UniqueConstraint(fields=["organization", "user"], name="recipient_user"),
            models.UniqueConstraint(fields=["organization", "email_key"], name="recipient_email"),
            models.CheckConstraint(
                condition=models.Q(kind__in=RECIPIENT_KINDS), name="recipient_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(user__isnull=True) | models.Q(kind="PERSON", external=False),
                name="recipient_user_is_member",
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="recipient_name_text"
            ),
            models.CheckConstraint(
                condition=(models.Q(email="") & models.Q(email_key__isnull=True))
                | (~models.Q(email="") & models.Q(email_key__isnull=False)),
                name="recipient_email_key",
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="recipient_revision"),
        ]
        indexes = [models.Index(fields=["organization", "name_key"], name="recipient_name")]

    def __str__(self):
        return f"Recipient {self.name} ({self.pk})"


class RecipientEvent(models.Model):
    """One immutable recipient change with the complete post-change record."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    recipient = models.ForeignKey(Recipient, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=12)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "recipient_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="recipient_evt_org_id"),
            models.UniqueConstraint(
                fields=["recipient", "sequence"], name="recipient_evt_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="recipient_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=RECIPIENT_EVENT_TYPES),
                name="recipient_evt_type",
            ),
        ]

    def __str__(self):
        return f"RecipientEvent {self.event_type} #{self.sequence} ({self.pk})"


# The inventory ledger (SPEC 10.7 LED-1 to LED-7, issue #584). ledger_transaction and ledger_line
# are append-only; stock_balance is the current balance of each stock group, a projection the
# database moves only when a ledger line is inserted.
LEDGER_TRANSACTION_TYPES = (
    "RECEIPT",
    "OPENING_BALANCE",
    "RETURN",
    "WITHDRAWAL",
    "TRANSFER",
    "DISPOSITION",
    # MOV-8 (#592): closing a two-stage transfer removes what never arrived from its in-transit
    # location; the transfer records the shortfall and opens a TRANSFER_SHORT discrepancy.
    "TRANSIT_SHORTFALL",
    # A returnable quantity posted out of a location to its assignment, and back from it
    # (PROP-5, CST-2, issue #613). Only the assignment commands post them.
    "PROPERTY_ASSIGN",
    "PROPERTY_RETURN",
    # A guided correction's reversal (LCR-1, issue #596): each line takes back all or part of one
    # line of the transaction it corrects (``corrects``), named by ``reverses_line``.
    "CORRECTION",
    # A count adjustment (CNT-4, issue #599): one line, effective when posted, bringing a stock
    # group to what a reconciled count line found. It names that line (``count_line``); only the
    # INVENTORY_COUNT_LINE_ADJUST command posts one.
    "COUNT_ADJUSTMENT",
)
PROPERTY_LEDGER_TYPES = ("PROPERTY_ASSIGN", "PROPERTY_RETURN")
# MOV-4 destinations of a withdrawal. CUSTOM is one of the agency's own destinations
# (inventory_destination); the withdrawal document names which, and the vehicle of an AMBULANCE
# destination when the agency has vehicle checks (issue #590).
LEDGER_DESTINATIONS = (
    "AMBULANCE",
    "TRAINING",
    "STATION",
    "EVENT",
    "DONATION",
    "CUSTOM",
    "OTHER",
)
MAX_LOT = 100


class StockBalance(models.Model):
    """The current balance of one stock group: item or variant, location, lot and expiry (LED-3).

    It is derived from the ledger: inserting a ledger line adds the line's base quantity, and
    nothing else may change it. ``group_key`` is a digest of the group's identity, so blank lots
    and expiries take part in the unique key.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    # LOT-1: a lot is matched exactly (L1 and l1 are different lots), as group_key hashes it.
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    group_key = models.CharField(max_length=64, db_collation="ascii_bin")
    quantity = models.BigIntegerField(default=0)

    class Meta:
        db_table = "stock_balance"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="stock_balance_org_id"),
            models.UniqueConstraint(
                fields=["organization", "group_key"], name="stock_balance_group"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=0), name="stock_balance_nonnegative"
            ),
            models.CheckConstraint(
                condition=models.Q(group_key__regex=r"^[0-9a-f]{64}$"),
                name="stock_balance_group_key",
            ),
        ]
        indexes = [models.Index(fields=["organization", "location"], name="stock_balance_loc")]

    def __str__(self):
        return f"StockBalance {self.quantity} ({self.pk})"


class LedgerTransaction(models.Model):
    """One posted stock change of one or more lines; never edited or deleted (LED-1, LED-2)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    transaction_type = models.CharField(max_length=20)
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    destination = models.CharField(max_length=12, null=True)  # noqa: DJ001 (withdrawals only)
    destination_text = models.CharField(max_length=200, default="", blank=True)
    reason = models.TextField(default="", blank=True)
    # The number of lines. Inserting the transaction seals them: it is refused unless exactly
    # these lines are present, and no line can be added once it exists.
    line_count = models.PositiveIntegerField()
    # The transaction a correction reverses (LCR-1, issue #596): set on its CORRECTION and on the
    # replacement the same command posts, never on anything else.
    corrects = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="corrections"
    )
    # The reconciled count line a COUNT_ADJUSTMENT brings its stock group to (CNT-4, issue #599);
    # one adjustment per line, and set on nothing else.
    count_line = models.OneToOneField(
        "InventoryCountLine", null=True, on_delete=models.PROTECT, related_name="adjustment"
    )

    class Meta:
        db_table = "ledger_transaction"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="ledger_txn_org_id"),
            models.CheckConstraint(
                condition=models.Q(transaction_type__in=LEDGER_TRANSACTION_TYPES),
                name="ledger_txn_type",
            ),
            models.CheckConstraint(
                condition=models.Q(effective_at__lte=models.F("recorded_at")),
                name="ledger_txn_not_future",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(transaction_type="WITHDRAWAL", destination__in=LEDGER_DESTINATIONS)
                    | (
                        ~models.Q(transaction_type="WITHDRAWAL")
                        & models.Q(destination__isnull=True, destination_text="")
                    )
                ),
                name="ledger_txn_destination",
            ),
            models.CheckConstraint(
                condition=~models.Q(destination="OTHER") | models.Q(destination_text__regex=r"\S"),
                name="ledger_txn_other_explained",
            ),
            models.CheckConstraint(
                condition=models.Q(line_count__gte=1), name="ledger_txn_line_count"
            ),
            # MOV-11: a disposal carries its reason (its categories arrive with #594).
            models.CheckConstraint(
                condition=~models.Q(transaction_type="DISPOSITION") | models.Q(reason__regex=r"\S"),
                name="ledger_txn_disposal_reason",
            ),
            # CNT-4: a count adjustment names its count line and carries its reason, effective
            # when it is posted; nothing else names a count line.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        transaction_type="COUNT_ADJUSTMENT",
                        count_line__isnull=False,
                        reason__regex=r"\S",
                        effective_at=models.F("recorded_at"),
                    )
                    | (
                        ~models.Q(transaction_type="COUNT_ADJUSTMENT")
                        & models.Q(count_line__isnull=True)
                    )
                ),
                name="ledger_txn_count_adjustment",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "recorded_at"], name="ledger_txn_recorded"),
        ]

    def __str__(self):
        return f"LedgerTransaction {self.transaction_type} ({self.pk})"


class LedgerLine(models.Model):
    """One stock group's change in a transaction (LED-2).

    A posting writes its lines first and then its transaction, which seals them and moves the
    stock balances; a line whose transaction was never written is not posted and counts nowhere.
    Lines are never updated or deleted.

    ``base_quantity`` is signed: positive into the location, negative out of it. ``quantity``,
    ``unit``, ``unit_conversion`` and ``base_per_unit`` are what was entered (CAT-7), so a later
    unit change never alters a posted line. ``counterpart_location`` is the other end of a
    transfer. ``effective_at`` repeats the transaction's, for ordering a group's history.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    # Lines are written before their transaction, which seals them (migration 0014), so the
    # reference is checked by the transaction's trigger rather than a foreign key.
    ledger_transaction = models.ForeignKey(
        LedgerTransaction, on_delete=models.PROTECT, related_name="lines", db_constraint=False
    )
    line_number = models.PositiveIntegerField()
    balance = models.ForeignKey(StockBalance, on_delete=models.PROTECT, related_name="lines")
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    counterpart_location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    # LOT-1: a lot is matched exactly (L1 and l1 are different lots), as group_key hashes it.
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    base_quantity = models.BigIntegerField()
    quantity = models.PositiveIntegerField()
    unit = models.CharField(max_length=40)
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    base_per_unit = models.PositiveIntegerField()
    effective_at = models.DateTimeField()
    # The assignment a returnable quantity is posted out to or back from (PROP-5, CST-2, issue
    # #613): set exactly on PROPERTY_ASSIGN and PROPERTY_RETURN lines, which the transaction's
    # trigger checks when it seals them (a line is written before its transaction).
    property_assignment = models.ForeignKey(
        "PropertyAssignment", null=True, on_delete=models.PROTECT, related_name="ledger_lines"
    )
    # The line a CORRECTION line takes back, in full or in part (LCR-1, issue #596): set exactly on
    # CORRECTION lines, in the same stock group with the opposite sign; the transaction's trigger
    # checks it when it seals them.
    reverses_line = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="reversals"
    )

    class Meta:
        db_table = "ledger_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="ledger_line_org_id"),
            models.UniqueConstraint(
                fields=["ledger_transaction", "line_number"], name="ledger_line_number"
            ),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="ledger_line_number_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1) & models.Q(base_per_unit__gte=1),
                name="ledger_line_entered",
            ),
            # ABS of the signed column: negating the unsigned quantity would overflow.
            models.CheckConstraint(
                condition=Exact(
                    Abs("base_quantity"), models.F("quantity") * models.F("base_per_unit")
                ),
                name="ledger_line_conversion",
            ),
            models.CheckConstraint(condition=models.Q(unit__regex=r"\S"), name="ledger_line_unit"),
        ]
        indexes = [
            models.Index(fields=["balance", "effective_at"], name="ledger_line_group_time"),
        ]

    def __str__(self):
        return f"LedgerLine {self.base_quantity} ({self.pk})"


# Acquisition cost (SPEC 10.7 CST-1 to CST-5, issue #586). Costs are financial data (IAZ-2): read
# with financial view and entered or corrected with financial manage at the location.
COST_LAYER_ORIGINS = ("RECEIPT", "OPENING_BALANCE", "RETURN")
MAX_COST = 1_000_000_000  # per entered unit, in the agency's currency
COST_PLACES = 4  # the cost as entered
BASE_COST_PLACES = 10  # the cost per base unit


class CostLayer(models.Model):
    """The stock one incoming line brought into its group, at one cost (CST-1, CST-2).

    A receipt or opening-balance line has a layer at the cost entered or unknown; a return line a
    layer of unknown cost [P]. Nothing else is stored: which layers a group holds, and which a
    transfer carried, are derived from the ledger in effective order (cya.inventory.costs), so a
    later backdated posting changes them as it changes the balances. A correction
    (CostCorrection) changes a layer's cost wherever its stock went.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    balance = models.ForeignKey(StockBalance, on_delete=models.PROTECT, related_name="layers")
    ledger_line = models.OneToOneField(LedgerLine, on_delete=models.PROTECT, related_name="layer")
    origin = models.CharField(max_length=15)
    quantity = models.BigIntegerField()
    # Per entered unit as entered, and per base unit; both NULL when the cost is unknown (CST-1).
    entered_unit_cost = models.DecimalField(max_digits=14, decimal_places=COST_PLACES, null=True)
    unit_cost = models.DecimalField(max_digits=24, decimal_places=BASE_COST_PLACES, null=True)

    class Meta:
        db_table = "cost_layer"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="cost_layer_org_id"),
            models.CheckConstraint(
                condition=models.Q(origin__in=COST_LAYER_ORIGINS), name="cost_layer_origin"
            ),
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="cost_layer_quantity"),
            # Known costs are not negative, and the two forms are known or unknown together; a
            # return enters with an unknown cost [P].
            models.CheckConstraint(
                condition=(
                    models.Q(entered_unit_cost__isnull=True) & models.Q(unit_cost__isnull=True)
                )
                | (
                    models.Q(entered_unit_cost__gte=0)
                    & models.Q(unit_cost__gte=0)
                    & ~models.Q(origin="RETURN")
                ),
                name="cost_layer_cost",
            ),
        ]

    def __str__(self):
        return f"CostLayer {self.origin} {self.quantity} ({self.pk})"


class CostCorrection(models.Model):
    """A corrected cost for a layer: an audited correction with a reason (CST-3, LCR-1).

    The layer keeps the cost it was entered with; its current cost is its latest correction.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    layer = models.ForeignKey(CostLayer, on_delete=models.PROTECT, related_name="corrections")
    sequence = models.PositiveIntegerField()
    entered_unit_cost = models.DecimalField(max_digits=14, decimal_places=COST_PLACES, null=True)
    unit_cost = models.DecimalField(max_digits=24, decimal_places=BASE_COST_PLACES, null=True)
    reason = models.TextField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "cost_correction"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="cost_correction_org_id"),
            models.UniqueConstraint(fields=["layer", "sequence"], name="cost_correction_sequence"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="cost_correction_seq_min"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(entered_unit_cost__isnull=True) & models.Q(unit_cost__isnull=True)
                )
                | (models.Q(entered_unit_cost__gte=0) & models.Q(unit_cost__gte=0)),
                name="cost_correction_cost",
            ),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="cost_correction_reason"
            ),
        ]

    def __str__(self):
        return f"CostCorrection #{self.sequence} ({self.pk})"


class SupplierQuote(models.Model):
    """A supplier's quoted price for an item or variant, per base unit, with its date (CAT-8).

    A new quote is a new entry; earlier ones are kept. Quotes are financial data (IAZ-2): read with
    financial view and added with financial manage, both at the agency root. They are not catalog
    events, so the catalog history shows no price.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    supplier_item = models.ForeignKey(
        CatalogSupplierItem, on_delete=models.PROTECT, related_name="quotes"
    )
    sequence = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=14, decimal_places=COST_PLACES)
    quoted_on = models.DateField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "catalog_supplier_quote"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="supplier_quote_org_id"),
            models.UniqueConstraint(
                fields=["supplier_item", "sequence"], name="supplier_quote_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="supplier_quote_seq_min"
            ),
            models.CheckConstraint(condition=models.Q(price__gte=0), name="supplier_quote_price"),
        ]

    def __str__(self):
        return f"SupplierQuote #{self.sequence} ({self.pk})"


# Inventory discrepancies (SPEC 10.10 DSC-1, DSC-2, issue #589). A discrepancy records a difference
# to be looked into; it is not a deficiency and has no deadline. The header holds its current
# state; every change appends an inventory_discrepancy_event.
DISCREPANCY_KINDS = (
    "OVERDRAW",  # MOV-6, issue #590
    "TRANSFER_SHORT",  # MOV-8, issue #592
    "COUNT_DIFFERENCE",  # CNT-4, issues #598 and #599
    "REVERSAL_IMPOSSIBLE",  # LCR-2, issue #596
    "PROPERTY_FINDING",  # PROP-11, issue #616
)
DISCREPANCY_STATUSES = ("OPEN", "INVESTIGATING", "RESOLVED", "DISMISSED")
DISCREPANCY_EVENT_TYPES = (
    "OPENED",
    "STATUS_CHANGED",
    "ASSIGNED",
    "NOTE_ADDED",
    "CORRECTION_LINKED",
)
MAX_DISCREPANCY_TEXT = 2000


class InventoryDiscrepancy(models.Model):
    """One difference to be looked into (DSC-1).

    What it is about never changes once opened: its kind, location, the stock it concerns, the
    quantity of the difference in base units and its source transaction. Its status, assignee and
    dismissal reason change, each with an event. Discrepancies are never deleted.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=20)
    status = models.CharField(max_length=13, default="OPEN")
    # The location the discrepancy is about: viewing needs view stock there and managing needs
    # adjust there (IAZ-2, DSC-1).
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    quantity = models.BigIntegerField(null=True)
    summary = models.CharField(max_length=200)
    source_transaction = models.ForeignKey(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    # A COUNT_DIFFERENCE's source: the count line whose reconciliation found it (CNT-4, #599).
    source_count_line = models.ForeignKey(
        "InventoryCountLine", null=True, on_delete=models.PROTECT, related_name="discrepancies"
    )
    # A PROPERTY_FINDING's source: the audit finding whose audit's finish opened it (PROP-11,
    # #616).
    source_audit_finding = models.ForeignKey(
        "PropertyAuditFinding", null=True, on_delete=models.PROTECT, related_name="discrepancies"
    )
    assignee = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    dismissal_reason = models.TextField(default="", blank=True)
    opened_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "inventory_discrepancy"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_discrepancy_org_id"),
            models.CheckConstraint(
                condition=models.Q(kind__in=DISCREPANCY_KINDS), name="inv_discrepancy_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=DISCREPANCY_STATUSES), name="inv_discrepancy_status"
            ),
            models.CheckConstraint(
                condition=models.Q(variant__isnull=True) | models.Q(item__isnull=False),
                name="inv_discrepancy_variant_item",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__isnull=True) | models.Q(quantity__gt=0),
                name="inv_discrepancy_quantity",
            ),
            models.CheckConstraint(
                condition=models.Q(summary__regex=r"\S"), name="inv_discrepancy_summary"
            ),
            # DSC-1: a dismissal needs a reason, and only a dismissed discrepancy has one.
            models.CheckConstraint(
                condition=(models.Q(status="DISMISSED") & models.Q(dismissal_reason__regex=r"\S"))
                | (~models.Q(status="DISMISSED") & models.Q(dismissal_reason="")),
                name="inv_discrepancy_dismissal",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_discrepancy_revision"
            ),
            # At most one source; a count difference always comes from its count line (#599).
            models.CheckConstraint(
                condition=models.Q(source_transaction__isnull=True)
                | models.Q(source_count_line__isnull=True),
                name="inv_discrepancy_one_source",
            ),
            # A property finding always comes from its audit finding (PROP-11, #616), and names no
            # other source.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="PROPERTY_FINDING",
                        source_audit_finding__isnull=False,
                        source_transaction__isnull=True,
                        source_count_line__isnull=True,
                    )
                    | (
                        ~models.Q(kind="PROPERTY_FINDING")
                        & models.Q(source_audit_finding__isnull=True)
                    )
                ),
                name="inv_discrepancy_audit_source",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="COUNT_DIFFERENCE", source_count_line__isnull=False)
                    | (
                        ~models.Q(kind="COUNT_DIFFERENCE")
                        & models.Q(source_count_line__isnull=True)
                    )
                ),
                name="inv_discrepancy_count_source",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "opened_at"], name="inv_discrepancy_status_at"
            ),
            models.Index(fields=["location", "status"], name="inv_discrepancy_location"),
        ]

    def __str__(self):
        return f"InventoryDiscrepancy {self.kind} {self.status} ({self.pk})"


class InventoryDiscrepancyEvent(models.Model):
    """One immutable change to a discrepancy, with its state after the change (DSC-1)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    discrepancy = models.ForeignKey(
        InventoryDiscrepancy, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=17)
    status = models.CharField(max_length=13)
    assignee = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    # A note (NOTE_ADDED), or the reason given with a status change (a dismissal needs one).
    note = models.TextField(default="", blank=True)
    correction_transaction = models.ForeignKey(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_discrepancy_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_disc_evt_org_id"),
            models.UniqueConstraint(
                fields=["discrepancy", "sequence"], name="inv_disc_evt_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_disc_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=DISCREPANCY_EVENT_TYPES),
                name="inv_disc_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=DISCREPANCY_STATUSES), name="inv_disc_evt_status"
            ),
            models.CheckConstraint(
                condition=~models.Q(event_type="NOTE_ADDED") | models.Q(note__regex=r"\S"),
                name="inv_disc_evt_note",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(event_type="CORRECTION_LINKED")
                    & models.Q(correction_transaction__isnull=False)
                )
                | (
                    ~models.Q(event_type="CORRECTION_LINKED")
                    & models.Q(correction_transaction__isnull=True)
                ),
                name="inv_disc_evt_correction",
            ),
        ]

    def __str__(self):
        return f"InventoryDiscrepancyEvent {self.event_type} #{self.sequence} ({self.pk})"


SCAN_LABEL_KINDS = ("ITEM", "VARIANT", "PACKAGING", "LOCATION", "STOCK_GROUP")


class ScanLabel(models.Model):
    """The short code of a printed label and what it identifies (SPEC 10.6 CAT-9, issue #583).

    Labels are optional. One target has one label (``target_key``, the SHA-256 of its identity,
    recomputed by the database) and a code is never reassigned, so a printed label always names
    the same record. A label stays readable after its record is retired or made inactive.
    Labels are never changed or deleted.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    code = models.CharField(max_length=11, db_collation="ascii_bin")
    kind = models.CharField(max_length=12)
    item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    # A lot is matched exactly (LOT-1), as target_key hashes it.
    lot = models.CharField(max_length=100, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    target_key = models.CharField(max_length=64, db_collation="ascii_bin")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "scan_label"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="scan_label_org_id"),
            models.UniqueConstraint(fields=["organization", "code"], name="scan_label_code"),
            models.UniqueConstraint(
                fields=["organization", "target_key"], name="scan_label_target"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=SCAN_LABEL_KINDS), name="scan_label_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(code__regex=r"^CYA[A-Z2-7]{8}$"), name="scan_label_code_form"
            ),
            models.CheckConstraint(
                condition=models.Q(target_key__regex=r"^[0-9a-f]{64}$"),
                name="scan_label_target_key",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="ITEM",
                        item__isnull=False,
                        variant__isnull=True,
                        unit_conversion__isnull=True,
                        location__isnull=True,
                    )
                    | models.Q(
                        kind="VARIANT",
                        item__isnull=False,
                        variant__isnull=False,
                        unit_conversion__isnull=True,
                        location__isnull=True,
                    )
                    | models.Q(
                        kind="PACKAGING",
                        item__isnull=False,
                        unit_conversion__isnull=False,
                        location__isnull=True,
                    )
                    | models.Q(
                        kind="LOCATION",
                        item__isnull=True,
                        variant__isnull=True,
                        unit_conversion__isnull=True,
                        location__isnull=False,
                    )
                    | models.Q(
                        kind="STOCK_GROUP",
                        item__isnull=False,
                        unit_conversion__isnull=True,
                        location__isnull=False,
                    )
                ),
                name="scan_label_shape",
            ),
            # Only a stock-group label carries a lot or an expiry.
            models.CheckConstraint(
                condition=models.Q(kind="STOCK_GROUP") | models.Q(lot="", expiry__isnull=True),
                name="scan_label_lot_expiry",
            ),
        ]

    def __str__(self):
        return f"ScanLabel {self.code} {self.kind} ({self.pk})"


# Multi-item receiving (SPEC 10.8 MOV-1, 10.7 LED-5, issue #587). A receipt is drafted, then
# posted as one RECEIPT ledger transaction; a draft holds nothing and changes no balance. The
# header holds the receipt's current state; once posted or discarded, the database refuses any
# change to it or its lines.
RECEIPT_STATUSES = ("DRAFT", "POSTED", "DISCARDED")
RECEIPT_SOURCE_TYPES = ("SUPPLIER", "OTHER")
MAX_RECEIPT_SOURCE_TEXT = 200
MAX_RECEIPT_REFERENCE = 100
MAX_RECEIPT_NOTES = 2000

# Agency receipt types (SPEC 10.8 MOV-1, 10.5 IAZ-2, AC-50 item 8; issue #668). Each agency keeps
# its own list, seeded with Purchase, Donation and Other (``seed_key`` names a seeded row, so
# seeding again matches by key, never by name). Catalog management at the agency root changes it
# through cya.inventory.receipt_types. Types are deactivated, never deleted: every receipt keeps
# its type.
RECEIPT_TYPE_SEED_KEYS = ("PURCHASE", "DONATION", "OTHER")
RECEIPT_TYPE_EVENT_TYPES = ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED")
MAX_RECEIPT_TYPE_NAME = 100
MAX_RECEIPT_TYPE_SORT_ORDER = 1000000


class ReceiptType(models.Model):
    """One receipt type of an agency (MOV-1): its name, place in the list and active flag.

    ``name_key`` is the whitespace-collapsed, NFC-normalized, case-folded name, unique in the
    agency. ``seed_key`` is set only on the three seeded rows and never changes.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    name = models.CharField(max_length=MAX_RECEIPT_TYPE_NAME)
    name_key = models.CharField(max_length=300, db_collation="utf8mb4_bin")
    sort_order = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)
    seed_key = models.CharField(  # noqa: DJ001 (unique when seeded)
        max_length=8, null=True, db_collation="utf8mb4_bin"
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "receipt_type"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="receipt_type_org_id"),
            models.UniqueConstraint(fields=["organization", "name_key"], name="receipt_type_name"),
            # NULL seed keys are distinct, so only the seeded rows are unique per agency.
            models.UniqueConstraint(fields=["organization", "seed_key"], name="receipt_type_seed"),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="receipt_type_name_text"
            ),
            models.CheckConstraint(
                condition=models.Q(seed_key__isnull=True)
                | models.Q(seed_key__in=RECEIPT_TYPE_SEED_KEYS),
                name="receipt_type_seed_key",
            ),
            models.CheckConstraint(
                condition=models.Q(sort_order__lte=MAX_RECEIPT_TYPE_SORT_ORDER),
                name="receipt_type_sort_order",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="receipt_type_revision"
            ),
        ]

    def __str__(self):
        return f"ReceiptType {self.name} ({self.pk})"


class ReceiptTypeEvent(models.Model):
    """One immutable change to a receipt type, with the complete record after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    receipt_type = models.ForeignKey(ReceiptType, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=11)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "receipt_type_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="receipt_type_evt_org_id"),
            models.UniqueConstraint(
                fields=["receipt_type", "sequence"], name="receipt_type_evt_sequence"
            ),
            # One command writes exactly one event.
            models.UniqueConstraint(fields=["command"], name="receipt_type_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="receipt_type_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=RECEIPT_TYPE_EVENT_TYPES),
                name="receipt_type_evt_type",
            ),
        ]

    def __str__(self):
        return f"ReceiptTypeEvent {self.event_type} #{self.sequence} ({self.pk})"


class InventoryReceipt(models.Model):
    """One receipt document (MOV-1): its header and, once posted, its ledger transaction.

    The source is a supplier (``supplier``) or another source named in ``source_text``.
    ``received_on`` is the document date, informational only: the posting is effective when it
    is posted (backdating is issue #597). A posted receipt names its transaction and is never
    changed (a correction is issue #596); a discarded draft is kept. Receipts are never deleted.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    status = models.CharField(max_length=9, default="DRAFT")
    source_type = models.CharField(max_length=8)
    supplier = models.ForeignKey(Supplier, null=True, on_delete=models.PROTECT, related_name="+")
    source_text = models.CharField(max_length=MAX_RECEIPT_SOURCE_TEXT, default="", blank=True)
    # The agency's type (issue #668); a draft may keep a type deactivated after it was chosen.
    receipt_type = models.ForeignKey(ReceiptType, on_delete=models.PROTECT, related_name="+")
    received_on = models.DateField()
    reference = models.CharField(max_length=MAX_RECEIPT_REFERENCE, default="", blank=True)
    notes = models.TextField(default="", blank=True)
    receiver = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)
    posted_transaction = models.OneToOneField(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    posted_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "inventory_receipt"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_receipt_org_id"),
            models.CheckConstraint(
                condition=models.Q(status__in=RECEIPT_STATUSES), name="inv_receipt_status"
            ),
            # MOV-1: a supplier, or another source named in text; never both.
            models.CheckConstraint(
                condition=(
                    models.Q(source_type="SUPPLIER", supplier__isnull=False, source_text="")
                    | models.Q(source_type="OTHER", supplier__isnull=True, source_text__regex=r"\S")
                ),
                name="inv_receipt_source",
            ),
            # A posted receipt names its transaction and when it was posted; nothing else does.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="POSTED",
                        posted_transaction__isnull=False,
                        posted_at__isnull=False,
                    )
                    | (
                        ~models.Q(status="POSTED")
                        & models.Q(posted_transaction__isnull=True, posted_at__isnull=True)
                    )
                ),
                name="inv_receipt_posted",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_receipt_revision"
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "created_at"], name="inv_receipt_status_at"
            ),
        ]

    def __str__(self):
        return f"InventoryReceipt {self.status} ({self.pk})"


class InventoryReceiptLine(models.Model):
    """One line of a receipt (MOV-1): what is received, where, and its optional cost.

    ``quantity`` is in the entered unit (``unit_conversion``; NULL is the base unit) and
    ``unit_cost`` is per entered unit, NULL when unknown (CST-1). Lines change only while their
    receipt is a draft; posting makes them the transaction's ledger lines, in line order.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    receipt = models.ForeignKey(InventoryReceipt, on_delete=models.PROTECT, related_name="lines")
    line_number = models.PositiveIntegerField()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.PositiveIntegerField()
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    # LOT-1: a lot is matched exactly (L1 and l1 are different lots), as the ledger does.
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    unit_cost = models.DecimalField(max_digits=14, decimal_places=COST_PLACES, null=True)
    # MOV-1, CST-3 (issue #667, option B): who entered or last changed the known cost, set only
    # when a user with financial manage at the line's location gives the cost; NULL for an
    # unknown cost and for costs saved before #667. ``cost_stale`` turns on when any
    # cost-affecting field (item or variant, unit, quantity, location, lot, expiry) changes
    # after the cost was given, by anyone, even back to its old value; only giving the cost
    # again clears it. A user without financial manage may post a known cost only when it has
    # an author and is not stale.
    cost_author = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    cost_stale = models.BooleanField(default=False)

    class Meta:
        db_table = "inventory_receipt_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_receipt_line_org_id"),
            models.UniqueConstraint(
                fields=["receipt", "line_number"], name="inv_receipt_line_number"
            ),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="inv_receipt_line_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="inv_receipt_line_quantity"
            ),
            models.CheckConstraint(
                condition=models.Q(unit_cost__isnull=True) | models.Q(unit_cost__gte=0),
                name="inv_receipt_line_cost",
            ),
            # An unknown cost has no author and no lineage (issue #667).
            models.CheckConstraint(
                condition=models.Q(unit_cost__isnull=False)
                | models.Q(cost_author__isnull=True, cost_stale=False),
                name="inv_receipt_line_cost_author",
            ),
        ]

    def __str__(self):
        return f"InventoryReceiptLine #{self.line_number} ({self.pk})"


RECEIPT_EVENT_TYPES = ("CREATED", "UPDATED", "DISCARDED", "POSTED")


class InventoryReceiptEvent(models.Model):
    """One immutable change to a receipt, with the header and all its lines after the change.

    Each receipt command appends one, so consecutive events give every accepted change before
    and after. The snapshot keeps each line's cost; costs are financial data (CST-3), so the
    command's audit snapshot omits them and pages show them only with financial view.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    receipt = models.ForeignKey(InventoryReceipt, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=9)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_receipt_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_receipt_evt_org_id"),
            models.UniqueConstraint(
                fields=["receipt", "sequence"], name="inv_receipt_evt_sequence"
            ),
            # One import may write each event type once for each of several receipts.
            models.UniqueConstraint(
                fields=["command", "receipt", "event_type"], name="inv_receipt_evt_command_receipt"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_receipt_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=RECEIPT_EVENT_TYPES),
                name="inv_receipt_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryReceiptEvent {self.event_type} #{self.sequence} ({self.pk})"


# Accountable property (SPEC 10.13 PROP-1 to PROP-3, issue #611). An individually tracked unit
# is an asset: property_asset is its current record (the shared identity of PROP-3 plus where it
# is, who has it and who answers for it) and property_asset_event its append-only history.
PROPERTY_ASSET_STATUSES = (
    "IN_SERVICE",
    "OUT_OF_SERVICE",
    "PERMANENTLY_ISSUED",
    "RETIRED",
    "WRITTEN_OFF",
)
# Statuses in which an asset is accountable: counted as outstanding, with its value (CST-5).
PROPERTY_OUTSTANDING_STATUSES = ("IN_SERVICE", "OUT_OF_SERVICE")
PROPERTY_ASSET_EVENT_TYPES = (
    "CREATED",
    "ADDED_TO_INVENTORY",
    "UPDATED",
    "MOVED",
    "CUSTODY_CHANGED",
    "RESPONSIBILITY_CHANGED",
    "REHOMED",
    "ATTACHED",
    "DETACHED",
    "STATUS_CHANGED",
    "COST_CORRECTED",
    # PROP-12 (#617): the asset's condition value, recorded on its own or with a move, an
    # assignment, a return or an incident's resolution.
    "CONDITION_CHANGED",
)
ASSET_PLACE_KINDS = ("STORAGE", "VEHICLE", "NAMED", "UNKNOWN")


class PropertyAsset(models.Model):
    """One individually tracked asset (PROP-2, PROP-3).

    Its identity (``asset_tag``, the agency-unique asset id; serial number, make and model) is a
    shared record that later asset work attaches to (PROP-3). ``home_location`` is the storage
    location it belongs to and scopes the ``property`` grant (IAZ-2); ``location`` is where it
    physically is, ``custodian`` who has it and ``responsible`` who answers for it, each changed
    on its own (PROP-2). ``parent`` attaches it to another asset; a chain never leads back to the
    asset itself. ``acquisition_cost`` is financial data (CST-3). Assets are never deleted.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    asset_tag = models.CharField(max_length=64)
    # Both are NULL for an equipment-only asset. They become set together when it is added to
    # Inventory, without changing the shared identity or recording a place movement (EQA-2/5).
    item = models.ForeignKey(
        CatalogItem, null=True, on_delete=models.PROTECT, related_name="assets"
    )
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="assets"
    )
    serial_number = models.CharField(max_length=100, default="", blank=True)
    make = models.CharField(max_length=100, default="", blank=True)
    model_name = models.CharField(max_length=100, default="", blank=True)
    name = models.CharField(max_length=200, default="")
    category = models.CharField(max_length=100, default="", blank=True)
    # Printable ASCII and case-sensitive, like catalog barcodes (CAT-9); unique among assets.
    barcode = models.CharField(  # noqa: DJ001 (NULL when none, so it may repeat)
        max_length=128, null=True, db_collation="ascii_bin"
    )
    # Per asset, in the agency's currency; NULL is unknown, not zero (CST-1).
    acquisition_cost = models.DecimalField(max_digits=14, decimal_places=COST_PLACES, null=True)
    acquired_on = models.DateField(null=True)
    # PROP-12 (#617): one of the agency's condition values, or none recorded.
    condition = models.ForeignKey(
        "PropertyCondition", null=True, on_delete=models.PROTECT, related_name="+"
    )
    status = models.CharField(max_length=20, default="IN_SERVICE")
    home_location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    place_kind = models.CharField(max_length=12, default="UNKNOWN")
    place_vehicle_id = IdentityIDField(null=True)
    place_name = models.CharField(max_length=200, null=True)  # noqa: DJ001 (no named place)
    custodian = models.ForeignKey(Recipient, null=True, on_delete=models.PROTECT, related_name="+")
    responsible = models.ForeignKey(
        Recipient, null=True, on_delete=models.PROTECT, related_name="+"
    )
    parent = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="attached")
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "property_asset"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="property_asset_org_id"),
            models.UniqueConstraint(
                fields=["organization", "asset_tag"], name="property_asset_tag"
            ),
            models.UniqueConstraint(
                fields=["organization", "barcode"], name="property_asset_barcode"
            ),
            models.CheckConstraint(
                condition=models.Q(asset_tag__regex=r"\S"), name="property_asset_tag_text"
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="property_asset_name"
            ),
            models.CheckConstraint(
                condition=models.Q(barcode__isnull=True) | models.Q(barcode__regex=r"^[!-~]+$"),
                name="property_asset_barcode_code",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=PROPERTY_ASSET_STATUSES),
                name="property_asset_status",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(item__isnull=True, home_location__isnull=True)
                    | models.Q(item__isnull=False, home_location__isnull=False)
                ),
                name="property_asset_inventory_pair",
            ),
            models.CheckConstraint(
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
            models.CheckConstraint(
                condition=models.Q(acquisition_cost__isnull=True)
                | models.Q(acquisition_cost__gte=0),
                name="property_asset_cost",
            ),
            # A permanently issued asset has someone who holds it (PROP-6).
            models.CheckConstraint(
                condition=~models.Q(status="PERMANENTLY_ISSUED")
                | models.Q(custodian__isnull=False),
                name="property_asset_permanent_custodian",
            ),
            models.CheckConstraint(
                condition=~models.Q(parent=models.F("id")), name="property_asset_not_own_parent"
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="property_asset_revision"
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "serial_number"], name="property_asset_serial"),
        ]

    def __str__(self):
        return f"PropertyAsset {self.asset_tag} ({self.pk})"


class PropertyAssetEvent(models.Model):
    """One immutable asset change (PROP-2). The columns repeat the asset's status, places,
    people and parent after the change, and ``snapshot`` its identity and descriptive fields;
    ``acquisition_cost`` is kept apart from the snapshot because only financial view may read it
    (CST-3). ``reason`` is given for a cost correction and for issuing permanently or undoing it.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    asset = models.ForeignKey(PropertyAsset, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=24)
    status = models.CharField(max_length=20)
    home_location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    place_kind = models.CharField(max_length=12, default="UNKNOWN")
    place_vehicle_id = IdentityIDField(null=True)
    place_name = models.CharField(max_length=200, null=True)  # noqa: DJ001 (no named place)
    custodian = models.ForeignKey(Recipient, null=True, on_delete=models.PROTECT, related_name="+")
    responsible = models.ForeignKey(
        Recipient, null=True, on_delete=models.PROTECT, related_name="+"
    )
    parent = models.ForeignKey(PropertyAsset, null=True, on_delete=models.PROTECT, related_name="+")
    acquisition_cost = models.DecimalField(max_digits=14, decimal_places=COST_PLACES, null=True)
    # PROP-12 (#617): the asset's condition value after the change.
    condition = models.ForeignKey(
        "PropertyCondition", null=True, on_delete=models.PROTECT, related_name="+"
    )
    snapshot = models.JSONField()
    reason = models.TextField(default="", blank=True)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_asset_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_asset_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["asset", "sequence"], name="property_asset_evt_sequence"
            ),
            # One command writes at most one event of each kind (PROP-2). An asset's own commands
            # write one event; an assignment command (#613) may write a custody change and a
            # status change of its asset, as a permanent issue to a person or its return does.
            models.UniqueConstraint(
                fields=["command", "event_type"], name="property_asset_evt_command_type"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="property_asset_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=PROPERTY_ASSET_EVENT_TYPES),
                name="property_asset_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=PROPERTY_ASSET_STATUSES),
                name="property_asset_evt_status",
            ),
            models.CheckConstraint(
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
        ]

    def __str__(self):
        return f"PropertyAssetEvent {self.event_type} #{self.sequence} ({self.pk})"


# Property assignment and default return policies (SPEC 10.13 PROP-5, PROP-6, issue #613). An
# assignment issues an asset or a returnable quantity to a recipient, a vehicle, a location or
# another asset; it is written once and never changed, and its events (assigned, returned,
# converted, policy overridden) carry its current terms and, for a quantity, what is outstanding
# and what is permanently issued.
PROPERTY_ASSIGNEE_KINDS = ("RECIPIENT", "VEHICLE", "LOCATION", "ASSET")
PROPERTY_ASSIGNMENT_KINDS = ("TEMPORARY", "INDEFINITE", "PERMANENT")
PROPERTY_ASSIGNMENT_EVENT_TYPES = ("ASSIGNED", "RETURNED", "CONVERTED", "POLICY_OVERRIDDEN")
# A default return policy (owner decisions 2026-12-16 and 2026-12-17): a number of days, indefinite
# or never returned. NONE records that a scope no longer has its own default.
PROPERTY_RETURN_POLICIES = ("DAYS", "INDEFINITE", "NEVER_RETURNED")
PROPERTY_RETURN_POLICY_VALUES = (*PROPERTY_RETURN_POLICIES, "NONE")
PROPERTY_RETURN_POLICY_SCOPES = ("CATEGORY", "ITEM")
MAX_RETURN_POLICY_DAYS = 3650
MAX_ASSIGNMENT_VEHICLE_TEXT = 200
MAX_ASSIGNMENT_REASON = 2000


class PropertyReturnPolicy(models.Model):
    """One version of a default return policy (PROP-6), for a category or an item.

    A category's policy is keyed on the category's exact text (``category``, binary collation, so
    the match is case-sensitive; renaming a category leaves its policy behind). An item's policy
    wins over its category's. Each change is a new version of its scope (``revision`` counts from
    1), written by its command and never changed; the newest version is the policy in force.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    scope = models.CharField(max_length=8)
    category = models.CharField(  # noqa: DJ001 (NULL for an item's policy)
        max_length=100, null=True, db_collation="utf8mb4_bin"
    )
    item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    policy = models.CharField(max_length=14)
    days = models.PositiveIntegerField(null=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_return_policy"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_return_policy_org_id"
            ),
            models.UniqueConstraint(
                fields=["organization", "category", "revision"],
                name="property_return_policy_cat_rev",
            ),
            models.UniqueConstraint(
                fields=["organization", "item", "revision"],
                name="property_return_policy_item_rev",
            ),
            # One command writes one version.
            models.UniqueConstraint(fields=["command"], name="property_return_policy_command"),
            models.CheckConstraint(
                condition=models.Q(scope="CATEGORY", item__isnull=True, category__regex=r"\S")
                | models.Q(scope="ITEM", item__isnull=False, category__isnull=True),
                name="property_return_policy_scope",
            ),
            models.CheckConstraint(
                condition=models.Q(policy="DAYS", days__gte=1, days__lte=MAX_RETURN_POLICY_DAYS)
                | models.Q(policy__in=("INDEFINITE", "NEVER_RETURNED", "NONE"), days__isnull=True),
                name="property_return_policy_value",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="property_return_policy_revision"
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "scope"], name="property_policy_scope_idx"),
        ]

    def __str__(self):
        return f"PropertyReturnPolicy {self.scope} r{self.revision} ({self.pk})"


class PropertyAssignment(models.Model):
    """One assignment of an asset or a returnable quantity (PROP-5), written by its assign command
    and never changed.

    The subject is an asset, or a returnable quantity: ``item`` (and ``variant`` when the item has
    variants) and ``quantity`` in base units, posted out of ``home_location`` (its source
    location) by a PROPERTY_ASSIGN ledger transaction whose lines name this assignment (CST-2).
    ``home_location`` is the asset's home when it was assigned, or a quantity's source location;
    it scopes the ``property`` grant for the assignment (IAZ-2). The assignee is exactly one of a recipient, a vehicle (one of the
    agency's vehicles when it has Ambulance checks, otherwise ``vehicle_text``), a location or
    another asset. ``kind``, ``expected_return_on`` and ``policy_overridden`` are the terms it was
    assigned on; its events carry the current terms. ``return_policy`` is the default policy in
    force at assignment (NULL when none applied). ``prior_status`` is the asset's status just
    before a permanent issue, restored when it ends (PROP-6).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    asset = models.ForeignKey(
        PropertyAsset, null=True, on_delete=models.PROTECT, related_name="assignments"
    )
    # A returnable quantity (#613 part B): the item or variant and the base quantity assigned;
    # all NULL for an asset.
    item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.BigIntegerField(null=True)
    home_location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    assignee_kind = models.CharField(max_length=9)
    recipient = models.ForeignKey(
        Recipient, null=True, on_delete=models.PROTECT, related_name="property_assignments"
    )
    vehicle_id = IdentityIDField(null=True)
    vehicle_text = models.CharField(max_length=MAX_ASSIGNMENT_VEHICLE_TEXT, default="", blank=True)
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    target_asset = models.ForeignKey(
        PropertyAsset, null=True, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=10)
    expected_return_on = models.DateField(null=True)
    return_policy = models.CharField(  # noqa: DJ001 (NULL when no default applied)
        max_length=14, null=True
    )
    return_policy_days = models.PositiveIntegerField(null=True)
    policy_overridden = models.BooleanField(default=False)
    override_reason = models.TextField(default="", blank=True)
    prior_status = models.CharField(  # noqa: DJ001 (NULL unless permanently issued)
        max_length=20, null=True
    )

    class Meta:
        db_table = "property_assignment"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_assignment_org_id"
            ),
            # An asset, or a returnable quantity of an item (#613 part B).
            models.CheckConstraint(
                condition=models.Q(
                    asset__isnull=False,
                    item__isnull=True,
                    variant__isnull=True,
                    quantity__isnull=True,
                )
                | models.Q(asset__isnull=True, item__isnull=False, quantity__gte=1),
                name="property_assignment_subject",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        assignee_kind="RECIPIENT",
                        recipient__isnull=False,
                        vehicle_id__isnull=True,
                        vehicle_text="",
                        location__isnull=True,
                        target_asset__isnull=True,
                    )
                    | models.Q(
                        assignee_kind="VEHICLE",
                        recipient__isnull=True,
                        vehicle_id__isnull=False,
                        vehicle_text="",
                        location__isnull=True,
                        target_asset__isnull=True,
                    )
                    | models.Q(
                        assignee_kind="VEHICLE",
                        recipient__isnull=True,
                        vehicle_id__isnull=True,
                        vehicle_text__regex=r"\S",
                        location__isnull=True,
                        target_asset__isnull=True,
                    )
                    | models.Q(
                        assignee_kind="LOCATION",
                        recipient__isnull=True,
                        vehicle_id__isnull=True,
                        vehicle_text="",
                        location__isnull=False,
                        target_asset__isnull=True,
                    )
                    | models.Q(
                        assignee_kind="ASSET",
                        recipient__isnull=True,
                        vehicle_id__isnull=True,
                        vehicle_text="",
                        location__isnull=True,
                        target_asset__isnull=False,
                    )
                ),
                name="property_assignment_assignee",
            ),
            models.CheckConstraint(
                condition=~models.Q(target_asset=models.F("asset")),
                name="property_assignment_not_itself",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="TEMPORARY", expected_return_on__isnull=False)
                | models.Q(kind__in=("INDEFINITE", "PERMANENT"), expected_return_on__isnull=True),
                name="property_assignment_kind",
            ),
            # A permanent issue is to a recipient, who becomes the custodian (PROP-6).
            models.CheckConstraint(
                condition=~models.Q(kind="PERMANENT") | models.Q(assignee_kind="RECIPIENT"),
                name="property_assignment_permanent_recipient",
            ),
            models.CheckConstraint(
                condition=models.Q(return_policy__isnull=True, return_policy_days__isnull=True)
                | models.Q(
                    return_policy="DAYS",
                    return_policy_days__gte=1,
                    return_policy_days__lte=MAX_RETURN_POLICY_DAYS,
                )
                | models.Q(
                    return_policy__in=("INDEFINITE", "NEVER_RETURNED"),
                    return_policy_days__isnull=True,
                ),
                name="property_assignment_policy",
            ),
            models.CheckConstraint(
                condition=models.Q(policy_overridden=False, override_reason="")
                | models.Q(policy_overridden=True, override_reason__regex=r"\S"),
                name="property_assignment_override",
            ),
            # An asset's status before its permanent issue; a quantity has no status.
            models.CheckConstraint(
                condition=models.Q(
                    kind="PERMANENT",
                    asset__isnull=False,
                    prior_status__in=PROPERTY_OUTSTANDING_STATUSES,
                )
                | (
                    ~models.Q(kind="PERMANENT", asset__isnull=False)
                    & models.Q(prior_status__isnull=True)
                ),
                name="property_assignment_prior_status",
            ),
        ]

    def __str__(self):
        return f"PropertyAssignment {self.kind} ({self.pk})"


class PropertyAssignmentEvent(models.Model):
    """One immutable change to an assignment (PROP-5, PROP-6, AUD-1).

    ``kind``, ``expected_return_on``, ``policy_overridden`` and ``prior_status`` are the
    assignment's terms after the change: the latest event's are the current ones. ``reason`` is
    required for a conversion and a policy override, and is the override reason of an ASSIGNED
    event. ``snapshot`` repeats the assignment's fixed record.

    For a returnable quantity (CST-2, CST-5), ``quantity`` is what the event moved: assigned,
    returned, or converted between returnable and permanently issued (NULL for a policy
    override), and ``outstanding_quantity`` and ``issued_quantity`` are what is still accountable
    and what is permanently issued after it; all three are NULL for an asset. An asset's RETURNED
    event is its last; a quantity's is its last when nothing is left outstanding or issued.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    assignment = models.ForeignKey(
        PropertyAssignment, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=17)
    kind = models.CharField(max_length=10)
    expected_return_on = models.DateField(null=True)
    policy_overridden = models.BooleanField(default=False)
    prior_status = models.CharField(  # noqa: DJ001 (NULL unless a permanent issue is involved)
        max_length=20, null=True
    )
    reason = models.TextField(default="", blank=True)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()
    # A returnable quantity's movement and state after this event (#613 part B); NULL for an asset.
    quantity = models.BigIntegerField(null=True)
    outstanding_quantity = models.BigIntegerField(null=True)
    issued_quantity = models.BigIntegerField(null=True)

    class Meta:
        db_table = "property_assignment_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_assignment_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["assignment", "sequence"], name="property_assignment_evt_seq"
            ),
            # One command writes one assignment event.
            models.UniqueConstraint(fields=["command"], name="property_assignment_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="property_assignment_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=PROPERTY_ASSIGNMENT_EVENT_TYPES),
                name="property_assignment_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="TEMPORARY", expected_return_on__isnull=False)
                | models.Q(kind__in=("INDEFINITE", "PERMANENT"), expected_return_on__isnull=True),
                name="property_assignment_evt_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(prior_status__isnull=True)
                | models.Q(prior_status__in=PROPERTY_OUTSTANDING_STATUSES),
                name="property_assignment_evt_prior",
            ),
            # PROP-6: a conversion and an override each give a reason.
            models.CheckConstraint(
                condition=~models.Q(event_type__in=("CONVERTED", "POLICY_OVERRIDDEN"))
                | models.Q(reason__regex=r"\S"),
                name="property_assignment_evt_reason",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    quantity__isnull=True,
                    outstanding_quantity__isnull=True,
                    issued_quantity__isnull=True,
                )
                | (
                    models.Q(outstanding_quantity__gte=0, issued_quantity__gte=0)
                    & (models.Q(quantity__isnull=True) | models.Q(quantity__gte=1))
                ),
                name="property_assignment_evt_quantity",
            ),
        ]

    def __str__(self):
        return f"PropertyAssignmentEvent {self.event_type} #{self.sequence} ({self.pk})"


# Acknowledgment and possession verification (SPEC 10.13 PROP-7, PROP-8, issue #614).
PROPERTY_CONFIRMATION_NEEDS = ("ACKNOWLEDGMENT", "POSSESSION")
PROPERTY_CONFIRMATION_UNITS = ("DAYS", "WEEKS", "MONTHS")
MAX_CONFIRMATION_DAYS = 365
MAX_CONFIRMATION_INTERVAL = 365
MAX_CONFIRMATION_TEXT = 2000


class PropertyConfirmationPolicy(models.Model):
    """One version of an agency's policy to have recipients acknowledge property (PROP-7) or
    confirm periodically that they still have it (PROP-8), for a category or an item.

    Scoped and versioned as PropertyReturnPolicy is: a category's exact text, an item's policy
    wins, ``NONE`` removes the scope's own, and the newest version is in force. ``respond_days``
    is how long a recipient has to answer; ``reminder_days`` how often they are reminded. Only
    possession verification repeats, every ``interval_count`` ``interval_unit``.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    need = models.CharField(max_length=14)
    scope = models.CharField(max_length=8)
    category = models.CharField(  # noqa: DJ001 (NULL for an item's policy)
        max_length=100, null=True, db_collation="utf8mb4_bin"
    )
    item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    policy = models.CharField(max_length=8)
    respond_days = models.PositiveIntegerField(null=True)
    reminder_days = models.PositiveIntegerField(null=True)
    interval_unit = models.CharField(  # noqa: DJ001 (NULL unless it repeats)
        max_length=6, null=True
    )
    interval_count = models.PositiveIntegerField(null=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_confirmation_policy"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_conf_policy_org_id"),
            models.UniqueConstraint(
                fields=["organization", "need", "category", "revision"],
                name="prop_conf_policy_cat_rev",
            ),
            models.UniqueConstraint(
                fields=["organization", "need", "item", "revision"],
                name="prop_conf_policy_item_rev",
            ),
            # One command writes one version.
            models.UniqueConstraint(fields=["command"], name="prop_conf_policy_command"),
            models.CheckConstraint(
                condition=models.Q(need__in=PROPERTY_CONFIRMATION_NEEDS),
                name="prop_conf_policy_need",
            ),
            models.CheckConstraint(
                condition=models.Q(scope="CATEGORY", item__isnull=True, category__regex=r"\S")
                | models.Q(scope="ITEM", item__isnull=False, category__isnull=True),
                name="prop_conf_policy_scope",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    policy="NONE",
                    respond_days__isnull=True,
                    reminder_days__isnull=True,
                    interval_unit__isnull=True,
                    interval_count__isnull=True,
                )
                | models.Q(
                    models.Q(
                        need="ACKNOWLEDGMENT",
                        interval_unit__isnull=True,
                        interval_count__isnull=True,
                    )
                    | models.Q(
                        need="POSSESSION",
                        interval_unit__isnull=False,
                        interval_unit__in=PROPERTY_CONFIRMATION_UNITS,
                        interval_count__isnull=False,
                        interval_count__gte=1,
                        interval_count__lte=MAX_CONFIRMATION_INTERVAL,
                    ),
                    policy="REQUIRED",
                    respond_days__isnull=False,
                    respond_days__gte=1,
                    respond_days__lte=MAX_CONFIRMATION_DAYS,
                    reminder_days__isnull=False,
                    reminder_days__gte=1,
                    reminder_days__lte=MAX_CONFIRMATION_DAYS,
                ),
                name="prop_conf_policy_value",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="prop_conf_policy_revision"
            ),
        ]

    def __str__(self):
        return f"PropertyConfirmationPolicy {self.need} {self.scope} r{self.revision} ({self.pk})"


class PropertyConfirmationEvent(models.Model):
    """What PropertyAcknowledgment and PossessionVerification share: one step in the history of an
    assignment's confirmations, numbered by ``sequence`` and never changed.

    ``REQUESTED`` opens a request and keeps its terms (``due_on``, ``reminder_days``, and the
    ``policy`` version it came from, if any). ``REMINDED``, ``MISSED`` (the deadline passed),
    ``CONFIRMED`` and ``CLOSED`` (the property came back, or need not be confirmed any more) name
    that ``request``; a confirmation may follow a missed deadline and both stay. ``occurred_on``
    is the agency date of the step; a confirmation staff record has the documented date, with its
    ``evidence``. The job's steps have no ``actor_user``.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    assignment = models.ForeignKey(PropertyAssignment, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=9)
    request = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="+")
    policy = models.ForeignKey(
        PropertyConfirmationPolicy, null=True, on_delete=models.PROTECT, related_name="+"
    )
    due_on = models.DateField(null=True)
    reminder_days = models.PositiveIntegerField(null=True)
    occurred_on = models.DateField()
    evidence = models.TextField(default="", blank=True)
    reason = models.TextField(default="", blank=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        abstract = True

    def __str__(self):
        return f"{type(self).__name__} {self.event_type} {self.sequence} ({self.pk})"


def _confirmation_constraints(prefix, event_types):
    """The constraints of one confirmation table; ``event_types`` are those it may hold."""
    return [
        models.UniqueConstraint(fields=["organization", "id"], name=f"{prefix}_org_id"),
        models.UniqueConstraint(fields=["assignment", "sequence"], name=f"{prefix}_sequence"),
        # One command writes one step of an assignment.
        models.UniqueConstraint(fields=["command", "assignment"], name=f"{prefix}_command"),
        models.CheckConstraint(
            condition=models.Q(event_type__in=event_types), name=f"{prefix}_type"
        ),
        models.CheckConstraint(
            condition=models.Q(
                event_type="REQUESTED",
                request__isnull=True,
                due_on__isnull=False,
                due_on__gte=models.F("occurred_on"),
                reminder_days__isnull=False,
                reminder_days__gte=1,
                reminder_days__lte=MAX_CONFIRMATION_DAYS,
            )
            | models.Q(
                event_type="EXEMPTED",
                request__isnull=True,
                policy__isnull=True,
                due_on__isnull=True,
                reminder_days__isnull=True,
                reason__regex=r"\S",
            )
            | models.Q(
                event_type__in=("REMINDED", "CONFIRMED", "MISSED", "CLOSED"),
                request__isnull=False,
                policy__isnull=True,
                due_on__isnull=True,
                reminder_days__isnull=True,
                reason="",
            ),
            name=f"{prefix}_terms",
        ),
        models.CheckConstraint(
            condition=models.Q(evidence="") | models.Q(event_type="CONFIRMED"),
            name=f"{prefix}_evidence",
        ),
        models.CheckConstraint(condition=models.Q(sequence__gte=1), name=f"{prefix}_seq_from_1"),
    ]


class PropertyAcknowledgment(PropertyConfirmationEvent):
    """The history of a recipient's acknowledgment of one assignment (PROP-7): one request, or an
    exemption staff gave with a reason."""

    class Meta(PropertyConfirmationEvent.Meta):
        abstract = False
        db_table = "property_acknowledgment"
        constraints = _confirmation_constraints(
            "prop_ack", ("REQUESTED", "REMINDED", "CONFIRMED", "MISSED", "CLOSED", "EXEMPTED")
        )


class PossessionVerification(PropertyConfirmationEvent):
    """The history of a recipient's periodic confirmations that they still have one assignment's
    property (PROP-8): a request each period."""

    class Meta(PropertyConfirmationEvent.Meta):
        abstract = False
        db_table = "possession_verification"
        constraints = _confirmation_constraints(
            "poss_ver", ("REQUESTED", "REMINDED", "CONFIRMED", "MISSED", "CLOSED")
        )


# Personnel separation and property recovery (SPEC 10.13 PROP-9, issue #615).
PROPERTY_RECOVERY_EVENT_TYPES = ("STARTED", "FINISHED", "CANCELLED")
PROPERTY_RECOVERY_CAUSES = ("LEAVING", "INACTIVE")
PROPERTY_RECOVERY_DISPOSITIONS = ("STILL_OWED", "LOST", "AGREED_TO_KEEP", "OTHER")
MAX_RECOVERY_REASON = 2000


class PropertyRecovery(models.Model):
    """One step in a recipient's recoveries, numbered by ``sequence`` and never changed.

    ``STARTED`` opens a recovery, and its id is the recovery's: the recipient is ``LEAVING``
    (perhaps on ``leaves_on``) or was made ``INACTIVE``. ``FINISHED`` or ``CANCELLED`` (with a
    reason) ends the one ``start`` names. A recipient has at most one open.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    recipient = models.ForeignKey(Recipient, on_delete=models.PROTECT, related_name="recoveries")
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=9)
    start = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="+")
    cause = models.CharField(max_length=8, default="", blank=True)
    leaves_on = models.DateField(null=True)
    reason = models.TextField(default="", blank=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_recovery"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_recovery_org_id"),
            models.UniqueConstraint(
                fields=["recipient", "sequence"], name="prop_recovery_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="prop_recovery_command"),
            # A recovery ends once.
            models.UniqueConstraint(fields=["start"], name="prop_recovery_end"),
            models.CheckConstraint(
                condition=models.Q(event_type__in=PROPERTY_RECOVERY_EVENT_TYPES),
                name="prop_recovery_type",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    event_type="STARTED",
                    start__isnull=True,
                    cause__in=PROPERTY_RECOVERY_CAUSES,
                    reason="",
                )
                | models.Q(
                    event_type="FINISHED",
                    start__isnull=False,
                    cause="",
                    leaves_on__isnull=True,
                    reason="",
                )
                | models.Q(
                    event_type="CANCELLED",
                    start__isnull=False,
                    cause="",
                    leaves_on__isnull=True,
                    reason__regex=r"\S",
                ),
                name="prop_recovery_terms",
            ),
            models.CheckConstraint(
                condition=models.Q(leaves_on__isnull=True) | models.Q(cause="LEAVING"),
                name="prop_recovery_leaves_on",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="prop_recovery_seq_from_1"
            ),
        ]

    def __str__(self):
        return f"PropertyRecovery {self.event_type} {self.sequence} ({self.pk})"


class PropertyRecoveryItem(models.Model):
    """One step of one assignment's line on a recovery's checklist, never changed.

    ``outstanding`` is what is still to come back after it: base units of a quantity, or 1 or 0
    for an asset. ``LISTED`` raises it; ``RECOVERED`` (a return) and ``REMOVED`` (permanently
    issued) lower it; ``EXCEPTION`` leaves it and records what was decided and why.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    recovery = models.ForeignKey(PropertyRecovery, on_delete=models.PROTECT, related_name="items")
    assignment = models.ForeignKey(PropertyAssignment, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=9)
    outstanding = models.PositiveBigIntegerField()
    disposition = models.CharField(max_length=14, default="", blank=True)
    reason = models.TextField(default="", blank=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_recovery_item"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="prop_recovery_item_org_id"
            ),
            models.UniqueConstraint(
                fields=["recovery", "assignment", "sequence"], name="prop_recovery_item_sequence"
            ),
            # One command writes one step of a line.
            models.UniqueConstraint(
                fields=["command", "assignment"], name="prop_recovery_item_command"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    event_type="LISTED", outstanding__gte=1, disposition="", reason=""
                )
                | models.Q(event_type__in=("RECOVERED", "REMOVED"), disposition="", reason="")
                | models.Q(
                    event_type="EXCEPTION",
                    outstanding__gte=1,
                    disposition__in=PROPERTY_RECOVERY_DISPOSITIONS,
                    reason__regex=r"\S",
                ),
                name="prop_recovery_item_terms",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="prop_recovery_item_seq_from_1"
            ),
        ]

    def __str__(self):
        return f"PropertyRecoveryItem {self.event_type} {self.sequence} ({self.pk})"


# Condition values (SPEC 10.13 PROP-12, OQ-110, issue #617). They are inventory settings (IAZ-2):
# four seeded values plus agency-added ones, renamed, deactivated and reactivated, never deleted;
# an asset and its history keep the value they named.
MAX_PROPERTY_CONDITION_NAME = 100
MAX_PROPERTY_CONDITION_SORT_ORDER = 1000000
PROPERTY_CONDITION_EVENT_TYPES = ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED")
PROPERTY_CONDITION_SEED_KEYS = ("GOOD", "FAIR", "DAMAGED", "UNSERVICEABLE")


class PropertyCondition(models.Model):
    """One agency condition value (PROP-12): a seeded value or an agency-added one (IAZ-2)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    name = models.CharField(max_length=MAX_PROPERTY_CONDITION_NAME)
    name_key = models.CharField(max_length=300, db_collation="utf8mb4_bin")
    seed_key = models.CharField(  # noqa: DJ001 (null means an agency-added value)
        max_length=16, null=True, db_collation="utf8mb4_bin"
    )
    active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "property_condition"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_condition_org_id"
            ),
            models.UniqueConstraint(
                fields=["organization", "name_key"], name="property_condition_name"
            ),
            models.UniqueConstraint(
                fields=["organization", "seed_key"], name="property_condition_seed"
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="property_condition_named"
            ),
            models.CheckConstraint(
                condition=models.Q(seed_key__isnull=True)
                | models.Q(seed_key__in=PROPERTY_CONDITION_SEED_KEYS),
                name="property_condition_seed_key",
            ),
            models.CheckConstraint(
                condition=models.Q(sort_order__lte=MAX_PROPERTY_CONDITION_SORT_ORDER),
                name="property_condition_sort_order",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="property_condition_revision"
            ),
        ]

    def __str__(self):
        return f"PropertyCondition {self.name} ({self.pk})"


class PropertyConditionEvent(models.Model):
    """One immutable change to a condition value, with its record after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    condition = models.ForeignKey(
        PropertyCondition, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=12)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_condition_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_condition_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["condition", "sequence"], name="property_condition_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="property_condition_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="property_condition_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=PROPERTY_CONDITION_EVENT_TYPES),
                name="property_condition_evt_type",
            ),
        ]

    def __str__(self):
        return f"PropertyConditionEvent {self.event_type} #{self.sequence} ({self.pk})"


# Property incidents (SPEC 10.13 PROP-12, OQ-110, issue #617). A loss, damage or malfunction
# report about an asset, or a loss or damage report about a returnable quantity assignment; open
# until resolved with exactly one outcome. Reporting changes nothing else; a resolution changes
# the asset's status only through its outcome, and never returns or ends an assignment.
PROPERTY_INCIDENT_KINDS = ("LOSS", "DAMAGE", "MALFUNCTION")
PROPERTY_INCIDENT_QUANTITY_KINDS = ("LOSS", "DAMAGE")
PROPERTY_INCIDENT_STATUSES = ("OPEN", "RESOLVED")
PROPERTY_INCIDENT_OUTCOMES = (
    "AVAILABLE",
    "UNAVAILABLE",
    "RECOVERED",
    "RETIRED",
    "WRITTEN_OFF",
    "RECORDED",
)
# The outcomes that need a reason (PROP-12, OQ-110).
PROPERTY_INCIDENT_REASON_OUTCOMES = ("RETIRED", "WRITTEN_OFF", "RECORDED")
PROPERTY_INCIDENT_EVENT_TYPES = ("REPORTED", "RESOLVED")
MAX_INCIDENT_DESCRIPTION = 2000
MAX_INCIDENT_REASON = 2000


class PropertyIncident(models.Model):
    """One property incident (PROP-12): its subject, what was reported and how it ended.

    The subject is an asset (``asset``; ``assignment`` names the recipient's assignment when they
    reported it), or a returnable quantity assignment (``assignment``, no asset). The report's
    fields never change; resolving sets ``status``, ``outcome``, ``recovered_status`` (the status
    a recovered asset returns to), ``resolution_reason``, ``resolved_by`` and ``resolved_at``
    once, each written as the incident's RESOLVED event first.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    asset = models.ForeignKey(
        PropertyAsset, null=True, on_delete=models.PROTECT, related_name="incidents"
    )
    assignment = models.ForeignKey(
        PropertyAssignment, null=True, on_delete=models.PROTECT, related_name="incidents"
    )
    kind = models.CharField(max_length=11)
    description = models.TextField()
    reported_condition = models.ForeignKey(
        PropertyCondition, null=True, on_delete=models.PROTECT, related_name="+"
    )
    reported_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    reported_at = models.DateTimeField()
    status = models.CharField(max_length=8, default="OPEN")
    outcome = models.CharField(max_length=11, null=True)  # noqa: DJ001 (NULL while open)
    recovered_status = models.CharField(max_length=14, null=True)  # noqa: DJ001
    resolution_reason = models.TextField(default="", blank=True)
    resolved_by = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    resolved_at = models.DateTimeField(null=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "property_incident"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="property_incident_org_id"),
            models.CheckConstraint(
                condition=models.Q(asset__isnull=False) | models.Q(assignment__isnull=False),
                name="property_incident_subject",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=PROPERTY_INCIDENT_KINDS)
                & (
                    models.Q(asset__isnull=False)
                    | models.Q(kind__in=PROPERTY_INCIDENT_QUANTITY_KINDS)
                ),
                name="property_incident_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(description__regex=r"\S"),
                name="property_incident_description",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="OPEN",
                        outcome__isnull=True,
                        recovered_status__isnull=True,
                        resolution_reason="",
                        resolved_by__isnull=True,
                        resolved_at__isnull=True,
                    )
                    | models.Q(
                        status="RESOLVED",
                        outcome__in=PROPERTY_INCIDENT_OUTCOMES,
                        resolved_by__isnull=False,
                        resolved_at__isnull=False,
                    )
                ),
                name="property_incident_resolution",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        outcome="RECOVERED", recovered_status__in=PROPERTY_OUTSTANDING_STATUSES
                    )
                    | (~models.Q(outcome="RECOVERED") & models.Q(recovered_status__isnull=True))
                    | models.Q(outcome__isnull=True)
                ),
                name="property_incident_recovered",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__isnull=True)
                | ~models.Q(outcome__in=PROPERTY_INCIDENT_REASON_OUTCOMES)
                | models.Q(resolution_reason__regex=r"\S"),
                name="property_incident_reason",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__isnull=True)
                | ~models.Q(outcome="RECOVERED")
                | models.Q(kind="LOSS"),
                name="property_incident_recovery_loss",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__in=(1, 2)), name="property_incident_revision"
            ),
        ]

    def __str__(self):
        return f"PropertyIncident {self.kind} {self.status} ({self.pk})"


class PropertyIncidentEvent(models.Model):
    """One immutable step of an incident: its report or its resolution, with the record after."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    incident = models.ForeignKey(PropertyIncident, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=8)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_incident_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_incident_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["incident", "sequence"], name="property_incident_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="property_incident_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__in=(1, 2)), name="property_incident_evt_seq"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type="REPORTED", sequence=1)
                | models.Q(event_type="RESOLVED", sequence=2),
                name="property_incident_evt_type",
            ),
        ]

    def __str__(self):
        return f"PropertyIncidentEvent {self.event_type} ({self.pk})"


# Files on a property incident (SPEC PHO-10, issue #617): photos re-encoded as JPEGs and PDF
# documents kept unaltered, each in its own stored_file row (§17.10 FS-2). A file is removed with
# a reason; it is never changed or deleted here.
PROPERTY_INCIDENT_MAX_FILES = 10
PROPERTY_INCIDENT_FILE_EVENT_TYPES = ("REMOVE", "PURGE")


class PropertyIncidentFile(models.Model):
    """One file attached to an incident, one-to-one with its stored file (PHO-10)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    incident = models.ForeignKey(PropertyIncident, on_delete=models.PROTECT, related_name="files")
    stored_file = models.OneToOneField(
        "cya_stored_files.StoredFile", on_delete=models.PROTECT, related_name="+"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    operation_id = IdentityIDField()
    sequence = models.PositiveBigIntegerField()
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_incident_file"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_incident_file_org_id"
            ),
            models.UniqueConstraint(
                fields=["organization", "operation_id"], name="property_incident_file_operation"
            ),
            models.UniqueConstraint(
                fields=["incident", "sequence"], name="property_incident_file_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="property_incident_file_seq"
            ),
        ]

    def __str__(self):
        return f"PropertyIncidentFile {self.sequence} ({self.pk})"


class PropertyIncidentFileEvent(models.Model):
    """The append-only removal of one incident file, then its purge, each with a reason (PHO-10,
    PHO-7). A purge replayed after a restore is a named service action with no user."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    file = models.ForeignKey(PropertyIncidentFile, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    operation_id = IdentityIDField()
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=10)
    reason = models.TextField()
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    service_identity = models.CharField(max_length=200, blank=True, default="")
    job_key = models.CharField(max_length=200, blank=True, default="")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_incident_file_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="property_incident_fevt_org_id"
            ),
            models.UniqueConstraint(
                fields=["organization", "operation_id"], name="property_incident_fevt_operation"
            ),
            models.UniqueConstraint(
                fields=["file", "sequence"], name="property_incident_fevt_sequence"
            ),
            # A removal first, then at most one purge.
            models.CheckConstraint(
                condition=models.Q(event_type="REMOVE", sequence=1)
                | models.Q(event_type="PURGE", sequence=2),
                name="property_incident_fevt_seq",
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=PROPERTY_INCIDENT_FILE_EVENT_TYPES),
                name="property_incident_fevt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="property_incident_fevt_reason"
            ),
        ]

    def __str__(self):
        return f"PropertyIncidentFileEvent {self.event_type} ({self.pk})"


# Agency-defined withdrawal destinations (SPEC 10.8 MOV-4, issue #590). They are inventory
# settings (IAZ-2): managed with inventory settings at the agency root, deactivated and never
# deleted; a withdrawal keeps the destination it named.
MAX_DESTINATION_NAME = 100
DESTINATION_EVENT_TYPES = ("CREATED", "UPDATED")


class InventoryDestination(models.Model):
    """One of an agency's own withdrawal destinations (MOV-4)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    name = models.CharField(max_length=MAX_DESTINATION_NAME)
    # The name folded for the case-insensitive uniqueness check (MOV-4).
    name_key = models.CharField(max_length=MAX_DESTINATION_NAME, db_collation="utf8mb4_bin")
    active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "inventory_destination"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_destination_org_id"),
            models.UniqueConstraint(
                fields=["organization", "name_key"], name="inv_destination_name"
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="inv_destination_named"
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_destination_revision"
            ),
        ]

    def __str__(self):
        return f"InventoryDestination {self.name} ({self.pk})"


class InventoryDestinationEvent(models.Model):
    """One immutable change to a custom destination, with its values after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    destination = models.ForeignKey(
        InventoryDestination, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=7)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_destination_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_destination_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["destination", "sequence"], name="inv_destination_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="inv_destination_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_destination_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=DESTINATION_EVENT_TYPES),
                name="inv_destination_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryDestinationEvent {self.event_type} #{self.sequence} ({self.pk})"


# Withdrawals (SPEC 10.8 MOV-2 to MOV-6, 10.7 LED-5, issue #590). A withdrawal is drafted, then
# posted as one WITHDRAWAL ledger transaction; a draft holds nothing. Each line records the
# quantity actually taken and the stock groups the user confirmed; posting records what the
# ledger removed and the overdraw, for which an OVERDRAW discrepancy is opened (MOV-6).
WITHDRAWAL_STATUSES = ("DRAFT", "POSTED", "DISCARDED")
WITHDRAWAL_EVENT_TYPES = ("CREATED", "UPDATED", "DISCARDED", "POSTED")
MAX_WITHDRAWAL_DESTINATION_TEXT = 200
MAX_WITHDRAWAL_NOTES = 2000


class InventoryWithdrawal(models.Model):
    """One withdrawal document (MOV-3, MOV-4): its destination and, once posted, its transaction.

    ``destination`` is a MOV-4 destination. CUSTOM names ``custom_destination``; AMBULANCE names
    ``vehicle`` when the agency had vehicle checks when it was saved, otherwise the ambulance in
    ``destination_text``; OTHER explains itself in ``destination_text``. A posted withdrawal names
    its transaction when anything was removed (a withdrawal whose lines were all overdrawn
    removes nothing and has none) and is never changed; a discarded draft is kept.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    status = models.CharField(max_length=9, default="DRAFT")
    destination = models.CharField(max_length=9)
    custom_destination = models.ForeignKey(
        InventoryDestination, null=True, on_delete=models.PROTECT, related_name="+"
    )
    vehicle_id = IdentityIDField(null=True)
    destination_text = models.CharField(
        max_length=MAX_WITHDRAWAL_DESTINATION_TEXT, default="", blank=True
    )
    notes = models.TextField(default="", blank=True)
    created_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)
    posted_transaction = models.OneToOneField(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    posted_at = models.DateTimeField(null=True)
    # SPEC 10.16 INT-3 (issue #610): the problem a restocking withdrawal was started from, set
    # only when it is created and never changed. It goes to that problem's vehicle. Nothing here
    # changes the problem (INT-4); migration 0042 holds the link, its tenant and its vehicle.
    deficiency_id = IdentityIDField(null=True)

    class Meta:
        db_table = "inventory_withdrawal"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_withdrawal_org_id"),
            models.CheckConstraint(
                condition=models.Q(status__in=WITHDRAWAL_STATUSES), name="inv_withdrawal_status"
            ),
            models.CheckConstraint(
                condition=models.Q(destination__in=LEDGER_DESTINATIONS),
                name="inv_withdrawal_destination",
            ),
            # MOV-4: the destination's detail, and only the detail its kind uses.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        destination="CUSTOM",
                        custom_destination__isnull=False,
                        vehicle_id__isnull=True,
                        destination_text="",
                    )
                    | models.Q(
                        destination="AMBULANCE",
                        custom_destination__isnull=True,
                        vehicle_id__isnull=False,
                        destination_text="",
                    )
                    | models.Q(
                        destination="AMBULANCE",
                        custom_destination__isnull=True,
                        vehicle_id__isnull=True,
                        destination_text__regex=r"\S",
                    )
                    | models.Q(
                        destination="OTHER",
                        custom_destination__isnull=True,
                        vehicle_id__isnull=True,
                        destination_text__regex=r"\S",
                    )
                    | models.Q(
                        destination__in=("TRAINING", "STATION", "EVENT", "DONATION"),
                        custom_destination__isnull=True,
                        vehicle_id__isnull=True,
                        destination_text="",
                    )
                ),
                name="inv_withdrawal_dest_detail",
            ),
            # Only a posted withdrawal has a posting instant; its transaction is optional (above).
            models.CheckConstraint(
                condition=(
                    models.Q(status="POSTED", posted_at__isnull=False)
                    | (
                        ~models.Q(status="POSTED")
                        & models.Q(posted_transaction__isnull=True, posted_at__isnull=True)
                    )
                ),
                name="inv_withdrawal_posted",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_withdrawal_revision"
            ),
            # INT-3: a withdrawal linked to a problem goes to an ambulance chosen from the
            # vehicles; the rules migration checks that it is the problem's vehicle.
            models.CheckConstraint(
                condition=models.Q(deficiency_id__isnull=True)
                | models.Q(destination="AMBULANCE", vehicle_id__isnull=False),
                name="inv_withdrawal_link_vehicle",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "created_at"], name="inv_withdrawal_status_at"
            ),
        ]

    def __str__(self):
        return f"InventoryWithdrawal {self.status} ({self.pk})"


class InventoryWithdrawalLine(models.Model):
    """One line of a withdrawal: what was taken, from where, and, once posted, how it posted.

    ``quantity`` is the quantity actually taken in the entered unit (``unit_conversion``; NULL is
    the base unit) and ``base_quantity`` the same in base units. ``removed`` is what the ledger
    removed from the confirmed groups and ``overdrawn`` the rest (MOV-6); both are set once, on
    posting, and ``removed + overdrawn = base_quantity``. ``physical_override`` records that the
    confirmed groups differ from the suggestion (MOV-2).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    withdrawal = models.ForeignKey(
        InventoryWithdrawal, on_delete=models.PROTECT, related_name="lines"
    )
    line_number = models.PositiveIntegerField()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.PositiveIntegerField()
    base_quantity = models.BigIntegerField()
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    physical_override = models.BooleanField(default=False)
    removed = models.BigIntegerField(null=True)
    overdrawn = models.BigIntegerField(null=True)
    # The OVERDRAW discrepancy posting opened for this line (MOV-6, DSC-1); set exactly when
    # ``overdrawn`` is positive.
    overdraw_discrepancy = models.OneToOneField(
        InventoryDiscrepancy, null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "inventory_withdrawal_line"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_withdrawal_line_org_id"
            ),
            models.UniqueConstraint(
                fields=["withdrawal", "line_number"], name="inv_withdrawal_line_number"
            ),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="inv_withdrawal_line_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1, base_quantity__gte=1),
                name="inv_withdrawal_line_quantity",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(removed__isnull=True, overdrawn__isnull=True)
                    | models.Q(
                        removed__gte=0,
                        overdrawn__gte=0,
                        base_quantity=models.F("removed") + models.F("overdrawn"),
                    )
                ),
                name="inv_withdrawal_line_posted",
            ),
            models.CheckConstraint(
                condition=models.Q(overdrawn__gt=0, overdraw_discrepancy__isnull=False)
                | (~models.Q(overdrawn__gt=0) & models.Q(overdraw_discrepancy__isnull=True)),
                name="inv_withdrawal_line_overdraw",
            ),
        ]

    def __str__(self):
        return f"InventoryWithdrawalLine #{self.line_number} ({self.pk})"


class InventoryWithdrawalPick(models.Model):
    """One stock group the user confirmed for a withdrawal line, and how much from it (MOV-2).

    ``quantity`` is in base units. ``removed`` is set on posting: the pick, or less when the group
    held less by then (the balance floors at zero, MOV-6).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    line = models.ForeignKey(
        InventoryWithdrawalLine, on_delete=models.PROTECT, related_name="picks"
    )
    pick_number = models.PositiveIntegerField()
    balance = models.ForeignKey(StockBalance, on_delete=models.PROTECT, related_name="+")
    quantity = models.BigIntegerField()
    removed = models.BigIntegerField(null=True)

    class Meta:
        db_table = "inventory_withdrawal_pick"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_withdrawal_pick_org_id"
            ),
            models.UniqueConstraint(
                fields=["line", "pick_number"], name="inv_withdrawal_pick_number"
            ),
            models.UniqueConstraint(fields=["line", "balance"], name="inv_withdrawal_pick_group"),
            models.CheckConstraint(
                condition=models.Q(pick_number__gte=1), name="inv_withdrawal_pick_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="inv_withdrawal_pick_quantity"
            ),
            models.CheckConstraint(
                condition=models.Q(removed__isnull=True)
                | models.Q(removed__gte=0, removed__lte=models.F("quantity")),
                name="inv_withdrawal_pick_removed",
            ),
        ]

    def __str__(self):
        return f"InventoryWithdrawalPick #{self.pick_number} ({self.pk})"


class InventoryWithdrawalEvent(models.Model):
    """One immutable change to a withdrawal, with the header, lines and picks after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    withdrawal = models.ForeignKey(
        InventoryWithdrawal, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=9)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_withdrawal_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_withdrawal_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["withdrawal", "sequence"], name="inv_withdrawal_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="inv_withdrawal_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_withdrawal_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=WITHDRAWAL_EVENT_TYPES),
                name="inv_withdrawal_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryWithdrawalEvent {self.event_type} #{self.sequence} ({self.pk})"


# Counts (SPEC 10.10 CNT-1 to CNT-3, issue #598). A **spot count** is one direct observation,
# recorded and finished by one command. A **count session** is opened over a scope (a location and
# everything beneath it, optionally narrowed to a category or to an item or variant), counted by
# several people whose progress is saved as they go, and finished or cancelled. Counting takes no
# stock lock and never writes the ledger, so movements continue (CNT-2); finishing changes no
# balance (CNT-3). Expected quantities, reconciliation and adjustments are CNT-4 (issue #599),
# which computes each line's expected quantity from the ledger at that line's counted_at.
COUNT_KINDS = ("SPOT", "SESSION")
COUNT_STATUSES = ("OPEN", "FINISHED", "CANCELLED")
COUNT_FINDINGS = ("COUNTED", "UNEXPECTED", "NOT_FOUND")
COUNT_EVENT_TYPES = (
    "OPENED",
    "LINES_RECORDED",
    "FINISHED",
    "CANCELLED",
    # CNT-4 (issue #599): reviewing a finished count.
    "RECONCILED",
    "ADJUSTED",
    "RECOUNT_REQUESTED",
)
MAX_COUNT_TITLE = 200
MAX_COUNT_NOTE = 2000
MAX_COUNT_CANCEL_REASON = 2000
MAX_COUNT_CATEGORY = 100  # as catalog_item.category
MAX_COUNTED_QUANTITY = 10_000_000  # base units


class InventoryCount(models.Model):
    """One spot count or count session (CNT-1) and its fixed scope.

    ``location`` is the scope: it and every location beneath it. ``category`` (a catalog item
    category, matched exactly) or ``item`` (with an optional ``variant``) narrows it; the scope
    never changes once opened. A spot count is created ``FINISHED`` by its one command; a session
    starts ``OPEN`` and is finished or cancelled (with a reason). It holds no quantity of its own.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=7)
    status = models.CharField(max_length=9, default="OPEN")
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    category = models.CharField(
        max_length=MAX_COUNT_CATEGORY, default="", blank=True, db_collation="utf8mb4_bin"
    )
    item = models.ForeignKey(CatalogItem, null=True, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    title = models.CharField(max_length=MAX_COUNT_TITLE, default="", blank=True)
    note = models.TextField(default="", blank=True)
    opened_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    opened_at = models.DateTimeField()
    finished_by = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    finished_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    cancelled_at = models.DateTimeField(null=True)
    cancel_reason = models.TextField(default="", blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "inventory_count"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_org_id"),
            models.CheckConstraint(condition=models.Q(kind__in=COUNT_KINDS), name="inv_count_kind"),
            models.CheckConstraint(
                condition=models.Q(status__in=COUNT_STATUSES), name="inv_count_status"
            ),
            # A spot count is finished by the command that records it.
            models.CheckConstraint(
                condition=~models.Q(kind="SPOT") | models.Q(status="FINISHED"),
                name="inv_count_spot_finished",
            ),
            # The scope narrows by a category or by an item (and variant), never both.
            models.CheckConstraint(
                condition=models.Q(category="") | models.Q(item__isnull=True),
                name="inv_count_scope_one",
            ),
            models.CheckConstraint(
                condition=models.Q(variant__isnull=True) | models.Q(item__isnull=False),
                name="inv_count_scope_variant",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="OPEN",
                        finished_by__isnull=True,
                        finished_at__isnull=True,
                        cancelled_by__isnull=True,
                        cancelled_at__isnull=True,
                        cancel_reason="",
                    )
                    | models.Q(
                        status="FINISHED",
                        finished_by__isnull=False,
                        finished_at__isnull=False,
                        cancelled_by__isnull=True,
                        cancelled_at__isnull=True,
                        cancel_reason="",
                    )
                    | models.Q(
                        status="CANCELLED",
                        finished_by__isnull=True,
                        finished_at__isnull=True,
                        cancelled_by__isnull=False,
                        cancelled_at__isnull=False,
                        cancel_reason__regex=r"\S",
                    )
                ),
                name="inv_count_closed",
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="inv_count_revision"),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "opened_at"], name="inv_count_status_at"
            ),
        ]

    def __str__(self):
        return f"InventoryCount {self.kind} {self.status} ({self.pk})"


class InventoryCountGroup(models.Model):
    """One stock group on a session's opening worklist (CNT-1, CNT-2).

    The worklist is captured when the session is opened, so the sheet stays stable while
    movements continue, and never changes. It is only the blind worklist, a membership
    snapshot: it holds no quantity and is not a reconciliation baseline. Issue #599 computes each
    count line's expected quantity from the ledger at that line's ``counted_at`` (CNT-4).
    Stock found that is not on it is recorded as an ``UNEXPECTED`` line, never added here.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    count = models.ForeignKey(InventoryCount, on_delete=models.PROTECT, related_name="groups")
    group_number = models.PositiveIntegerField()
    balance = models.ForeignKey(StockBalance, on_delete=models.PROTECT, related_name="+")
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)

    class Meta:
        db_table = "inventory_count_group"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_group_org_id"),
            models.UniqueConstraint(
                fields=["count", "group_number"], name="inv_count_group_number"
            ),
            models.UniqueConstraint(fields=["count", "balance"], name="inv_count_group_balance"),
            models.CheckConstraint(
                condition=models.Q(group_number__gte=1), name="inv_count_group_num_min"
            ),
        ]

    def __str__(self):
        return f"InventoryCountGroup #{self.group_number} ({self.pk})"


class InventoryCountLine(models.Model):
    """One counted line (CNT-1): who counted what, where, when, and how many, in base units.

    ``finding`` is ``COUNTED`` (a worklist group, or for a spot count an existing stock group),
    ``UNEXPECTED`` (stock not on the worklist, or not an existing group) or ``NOT_FOUND`` (a
    worklist group marked missing, at quantity 0). ``counter`` and ``counted_at`` are the
    recording command's actor and instant; ``command`` is that command's receipt. A line is never
    edited or deleted: a correction is a new line naming the line it ``replaces``, and a line is
    replaced at most once. Expected quantities are not recorded here (CNT-4, issue #599).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    count = models.ForeignKey(InventoryCount, on_delete=models.PROTECT, related_name="lines")
    line_number = models.PositiveIntegerField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    counted_quantity = models.BigIntegerField()
    finding = models.CharField(max_length=10)
    group = models.ForeignKey(
        InventoryCountGroup, null=True, on_delete=models.PROTECT, related_name="lines"
    )
    balance = models.ForeignKey(StockBalance, null=True, on_delete=models.PROTECT, related_name="+")
    # The columns carry the standard receipt-attribution names, so the uniform command-receipt
    # guard check (cya.core.audit_schema) covers this table like every other command table.
    counter = models.ForeignKey(
        "cya_accounts.User",
        on_delete=models.PROTECT,
        related_name="+",
        db_column="actor_user_id",
    )
    counted_at = models.DateTimeField(db_column="recorded_at")
    replaces = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="replaced_by"
    )

    class Meta:
        db_table = "inventory_count_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_line_org_id"),
            models.UniqueConstraint(fields=["count", "line_number"], name="inv_count_line_number"),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="inv_count_line_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    counted_quantity__gte=0, counted_quantity__lte=MAX_COUNTED_QUANTITY
                ),
                name="inv_count_line_quantity",
            ),
            models.CheckConstraint(
                condition=models.Q(finding__in=COUNT_FINDINGS), name="inv_count_line_finding"
            ),
            # NOT_FOUND is a worklist group at zero; UNEXPECTED is never a worklist group.
            models.CheckConstraint(
                condition=~models.Q(finding="NOT_FOUND")
                | models.Q(counted_quantity=0, group__isnull=False),
                name="inv_count_line_not_found",
            ),
            models.CheckConstraint(
                condition=~models.Q(finding="UNEXPECTED") | models.Q(group__isnull=True),
                name="inv_count_line_unexpected",
            ),
            models.CheckConstraint(
                condition=models.Q(replaces__isnull=True) | ~models.Q(replaces=models.F("id")),
                name="inv_count_line_not_self",
            ),
        ]

    def __str__(self):
        return f"InventoryCountLine #{self.line_number} ({self.pk})"


class InventoryCountEvent(models.Model):
    """One immutable command on a count, with its header after the command, the worklist it
    captured (``OPENED`` only) and the lines it recorded."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    count = models.ForeignKey(InventoryCount, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=17)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_count_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_evt_org_id"),
            models.UniqueConstraint(fields=["count", "sequence"], name="inv_count_evt_sequence"),
            # One import may write each event type once for each of several counts.
            models.UniqueConstraint(
                fields=["command", "count", "event_type"], name="inv_count_evt_command_count"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_count_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=COUNT_EVENT_TYPES), name="inv_count_evt_type"
            ),
        ]

    def __str__(self):
        return f"InventoryCountEvent {self.event_type} #{self.sequence} ({self.pk})"


# Count reconciliation (SPEC 10.10 CNT-4, DSC-1; issue #599). A finished count is reconciled
# against the ledger: each current line's expected quantity is the stock group's balance at that
# line's counted_at, as the ledger records it when read. Each run is kept, with one result per
# current line; lines and counts are never edited. Adjustments are COUNT_ADJUSTMENT ledger
# transactions naming their line (ledger_transaction.count_line); a recount request marks a line.
MAX_RECOUNT_REASON = 2000


class InventoryCountReconciliation(models.Model):
    """One reconciliation run of a finished count, by its command, at its instant (CNT-4).

    ``recorded_at`` is the instant the ledger was read; ``run_number`` counts the count's runs
    from 1.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    count = models.ForeignKey(
        InventoryCount, on_delete=models.PROTECT, related_name="reconciliations"
    )
    run_number = models.PositiveIntegerField()
    command = models.OneToOneField(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_count_reconciliation"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_rec_org_id"),
            models.UniqueConstraint(fields=["count", "run_number"], name="inv_count_rec_run"),
            models.CheckConstraint(
                condition=models.Q(run_number__gte=1), name="inv_count_rec_run_min"
            ),
        ]

    def __str__(self):
        return f"InventoryCountReconciliation #{self.run_number} ({self.pk})"


class InventoryCountLineResult(models.Model):
    """One current line's result in one run (CNT-4): expected and difference in base units.

    ``discrepancy`` is the COUNT_DIFFERENCE discrepancy covering a non-zero difference: opened by
    this run, or kept open from the line's previous run when the difference is unchanged.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    reconciliation = models.ForeignKey(
        InventoryCountReconciliation, on_delete=models.PROTECT, related_name="results"
    )
    count = models.ForeignKey(InventoryCount, on_delete=models.PROTECT, related_name="+")
    line = models.ForeignKey(InventoryCountLine, on_delete=models.PROTECT, related_name="results")
    expected_quantity = models.BigIntegerField()
    difference = models.BigIntegerField()
    discrepancy = models.ForeignKey(
        "InventoryDiscrepancy", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "inventory_count_line_result"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_res_org_id"),
            models.UniqueConstraint(
                fields=["reconciliation", "line"], name="inv_count_res_line_once"
            ),
            models.CheckConstraint(
                condition=models.Q(discrepancy__isnull=True) | ~models.Q(difference=0),
                name="inv_count_res_discrepancy",
            ),
        ]

    def __str__(self):
        return f"InventoryCountLineResult {self.difference} ({self.pk})"


class InventoryCountRecountRequest(models.Model):
    """A current line of a finished count marked for recount, with a reason (CNT-4).

    Satisfied, as read, by any later line of a finished count with the same stock group.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    count = models.ForeignKey(InventoryCount, on_delete=models.PROTECT, related_name="+")
    line = models.OneToOneField(
        InventoryCountLine, on_delete=models.PROTECT, related_name="recount_request"
    )
    reason = models.TextField()
    command = models.OneToOneField(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_count_recount_request"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_count_rcr_org_id"),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="inv_count_rcr_reason"
            ),
        ]

    def __str__(self):
        return f"InventoryCountRecountRequest ({self.pk})"


# Returns (SPEC 10.8 MOV-9, 10.7 CST-2, LOT-1, issue #593). A return brings stock back into a
# location in one command: it is posted as one RETURN ledger transaction when it is recorded, has
# no draft (MOV-3, LED-5 list none), and is never changed. It may link to the posted withdrawal
# the stock came from; the withdrawal is never changed by it (AC-50 item 4).
MAX_RETURN_SOURCE_TEXT = 200
MAX_RETURN_NOTES = 2000
RETURN_EVENT_TYPES = ("POSTED",)


class InventoryReturn(models.Model):
    """One posted return (MOV-9): where the stock came back from, and its transaction.

    ``source`` is one of the MOV-4 kinds, read as where the stock came back from: CUSTOM names
    ``custom_destination``; AMBULANCE names ``vehicle`` when the agency has vehicle checks,
    otherwise the ambulance in ``source_text``; OTHER explains itself in ``source_text``.
    ``withdrawal`` is the posted withdrawal the stock came from, when linked; every line of a
    linked return then names a line of that withdrawal.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    source = models.CharField(max_length=9)
    custom_destination = models.ForeignKey(
        InventoryDestination, null=True, on_delete=models.PROTECT, related_name="+"
    )
    vehicle_id = IdentityIDField(null=True)
    source_text = models.CharField(max_length=MAX_RETURN_SOURCE_TEXT, default="", blank=True)
    notes = models.TextField(default="", blank=True)
    withdrawal = models.ForeignKey(
        InventoryWithdrawal, null=True, on_delete=models.PROTECT, related_name="returns"
    )
    posted_transaction = models.OneToOneField(
        LedgerTransaction, on_delete=models.PROTECT, related_name="+"
    )
    posted_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    posted_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_return"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_return_org_id"),
            models.CheckConstraint(
                condition=models.Q(source__in=LEDGER_DESTINATIONS), name="inv_return_source"
            ),
            # MOV-4 kinds as sources: the detail each kind uses, and only that detail.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        source="CUSTOM",
                        custom_destination__isnull=False,
                        vehicle_id__isnull=True,
                        source_text="",
                    )
                    | models.Q(
                        source="AMBULANCE",
                        custom_destination__isnull=True,
                        vehicle_id__isnull=False,
                        source_text="",
                    )
                    | models.Q(
                        source="AMBULANCE",
                        custom_destination__isnull=True,
                        vehicle_id__isnull=True,
                        source_text__regex=r"\S",
                    )
                    | models.Q(
                        source="OTHER",
                        custom_destination__isnull=True,
                        vehicle_id__isnull=True,
                        source_text__regex=r"\S",
                    )
                    | models.Q(
                        source__in=("TRAINING", "STATION", "EVENT", "DONATION"),
                        custom_destination__isnull=True,
                        vehicle_id__isnull=True,
                        source_text="",
                    )
                ),
                name="inv_return_source_detail",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "posted_at"], name="inv_return_posted_at"),
        ]

    def __str__(self):
        return f"InventoryReturn {self.source} ({self.pk})"


class InventoryReturnLine(models.Model):
    """One line of a return: what came back, into which location and stock group.

    ``quantity`` is in the entered unit (``unit_conversion``; NULL is the base unit) and
    ``base_quantity`` in base units. ``ledger_line`` is the RETURN ledger line it posted.
    A line of a linked return names ``withdrawal_line``; with ``withdrawal_pick`` it returns
    stock that pick removed (same lot and expiry, at most what it removed), and without one it
    returns stock the line took beyond the record (its overdraw). A line of an unlinked return
    may instead name ``transfer_shortfall``: it returns stock a closed transfer wrote off as never
    arriving (same item or variant, lot and expiry, at most the shortfall; MOV-8, MOV-9).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inventory_return = models.ForeignKey(
        InventoryReturn, on_delete=models.PROTECT, related_name="lines"
    )
    line_number = models.PositiveIntegerField()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.PositiveIntegerField()
    base_quantity = models.BigIntegerField()
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    withdrawal_line = models.ForeignKey(
        InventoryWithdrawalLine, null=True, on_delete=models.PROTECT, related_name="returns"
    )
    withdrawal_pick = models.ForeignKey(
        InventoryWithdrawalPick, null=True, on_delete=models.PROTECT, related_name="returns"
    )
    ledger_line = models.OneToOneField(LedgerLine, on_delete=models.PROTECT, related_name="+")
    # MOV-8, MOV-9 (#592): stock a closed transfer wrote off as never arriving, found later.
    transfer_shortfall = models.ForeignKey(
        "InventoryTransferShortfall", null=True, on_delete=models.PROTECT, related_name="returns"
    )

    class Meta:
        db_table = "inventory_return_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_return_line_org_id"),
            models.UniqueConstraint(
                fields=["inventory_return", "line_number"], name="inv_return_line_number"
            ),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="inv_return_line_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1, base_quantity__gte=1),
                name="inv_return_line_quantity",
            ),
            # A pick is named only with its withdrawal line.
            models.CheckConstraint(
                condition=models.Q(withdrawal_pick__isnull=True)
                | models.Q(withdrawal_line__isnull=False),
                name="inv_return_line_pick_line",
            ),
            # A line returns against a withdrawal or a transfer's shortfall, not both.
            models.CheckConstraint(
                condition=models.Q(withdrawal_line__isnull=True)
                | models.Q(transfer_shortfall__isnull=True),
                name="inv_return_line_one_source",
            ),
        ]

    def __str__(self):
        return f"InventoryReturnLine #{self.line_number} ({self.pk})"


class InventoryReturnEvent(models.Model):
    """The immutable record of a return as its posting command wrote it (AUD-1)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inventory_return = models.ForeignKey(
        InventoryReturn, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=6)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_return_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_return_evt_org_id"),
            models.UniqueConstraint(
                fields=["inventory_return", "sequence"], name="inv_return_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="inv_return_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_return_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=RETURN_EVENT_TYPES),
                name="inv_return_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryReturnEvent {self.event_type} #{self.sequence} ({self.pk})"


# Transfers (SPEC 10.8 MOV-2, MOV-3, MOV-7, MOV-8, 10.7 LED-5, issues #591 and #592). A transfer
# is drafted, then either posted as one TRANSFER ledger transaction that moves the confirmed stock
# groups from its source location to its destination with their lot, expiry and cost layers, or
# dispatched in two stages (MOV-8): dispatching moves them into the transfer's own in-transit
# location, each receipt moves what arrived on to the destination, and the transfer is RECEIVED
# once nothing is left in transit or CLOSED when what never arrived is written off as its
# shortfall. A draft holds nothing. Unlike a withdrawal there is no overdraw: posting or
# dispatching moves every confirmed quantity or nothing.
TRANSFER_STATUSES = ("DRAFT", "POSTED", "DISCARDED", "IN_TRANSIT", "RECEIVED", "CLOSED")
TRANSFER_DISPATCHED_STATUSES = ("IN_TRANSIT", "RECEIVED", "CLOSED")
# MOV-8: chosen on the draft. An IMMEDIATE transfer is posted; a TWO_STAGE one is dispatched.
TRANSFER_MODES = ("IMMEDIATE", "TWO_STAGE")
TRANSFER_EVENT_TYPES = (
    "CREATED",
    "UPDATED",
    "DISCARDED",
    "POSTED",
    "DISPATCHED",
    "RECEIVED",
    "CLOSED",
)
MAX_TRANSFER_NOTES = 2000


class InventoryTransfer(models.Model):
    """One transfer (MOV-3, MOV-7, MOV-8): its two locations and what posting or dispatch wrote.

    Every line moves stock from ``source_location`` to ``destination_location``, which differ.
    A posted transfer names the TRANSFER transaction its posting wrote and is never changed; a
    discarded draft is kept. A dispatched transfer (MOV-8) names its own in-transit location and
    the TRANSFER transaction that moved its stock there; its receipts and shortfall are
    ``receipts`` and ``shortfalls``. ``closed_at`` is when it became RECEIVED or CLOSED, and
    ``close_reason`` why a CLOSED transfer was closed short. ``mode`` is chosen on the draft:
    an IMMEDIATE transfer is posted and a TWO_STAGE one dispatched (MOV-8); it never changes
    once the draft is posted, dispatched or discarded.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    status = models.CharField(max_length=10, default="DRAFT")
    mode = models.CharField(max_length=9, default="IMMEDIATE")
    source_location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    destination_location = models.ForeignKey(
        StorageLocation, on_delete=models.PROTECT, related_name="+"
    )
    notes = models.TextField(default="", blank=True)
    created_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)
    posted_transaction = models.OneToOneField(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    posted_at = models.DateTimeField(null=True)
    transit_location = models.OneToOneField(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    dispatch_transaction = models.OneToOneField(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    dispatched_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)
    close_reason = models.TextField(default="", blank=True)

    class Meta:
        db_table = "inventory_transfer"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_transfer_org_id"),
            models.CheckConstraint(
                condition=models.Q(status__in=TRANSFER_STATUSES), name="inv_transfer_status"
            ),
            models.CheckConstraint(
                condition=~models.Q(source_location=models.F("destination_location")),
                name="inv_transfer_two_locations",
            ),
            # A posted transfer always moved something, so it names its transaction.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="POSTED",
                        posted_transaction__isnull=False,
                        posted_at__isnull=False,
                    )
                    | (
                        ~models.Q(status="POSTED")
                        & models.Q(posted_transaction__isnull=True, posted_at__isnull=True)
                    )
                ),
                name="inv_transfer_posted",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_transfer_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(mode__in=TRANSFER_MODES), name="inv_transfer_mode"
            ),
            # MOV-8: only a two-stage transfer is dispatched, and only an immediate one posted.
            models.CheckConstraint(
                condition=(
                    ~models.Q(status__in=TRANSFER_DISPATCHED_STATUSES) | models.Q(mode="TWO_STAGE")
                )
                & (~models.Q(status="POSTED") | models.Q(mode="IMMEDIATE")),
                name="inv_transfer_mode_status",
            ),
            # MOV-8: a dispatched transfer names its in-transit location and dispatch.
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status__in=TRANSFER_DISPATCHED_STATUSES,
                        transit_location__isnull=False,
                        dispatch_transaction__isnull=False,
                        dispatched_at__isnull=False,
                    )
                    | (
                        ~models.Q(status__in=TRANSFER_DISPATCHED_STATUSES)
                        & models.Q(
                            transit_location__isnull=True,
                            dispatch_transaction__isnull=True,
                            dispatched_at__isnull=True,
                        )
                    )
                ),
                name="inv_transfer_dispatched",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status__in=("RECEIVED", "CLOSED"), closed_at__isnull=False)
                    | (
                        ~models.Q(status__in=("RECEIVED", "CLOSED"))
                        & models.Q(closed_at__isnull=True)
                    )
                ),
                name="inv_transfer_closed",
            ),
            # Only a transfer closed short says why.
            models.CheckConstraint(
                condition=models.Q(status="CLOSED", close_reason__regex=r"\S")
                | (~models.Q(status="CLOSED") & models.Q(close_reason="")),
                name="inv_transfer_close_reason",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "created_at"], name="inv_transfer_status_at"
            ),
        ]

    def __str__(self):
        return f"InventoryTransfer {self.status} ({self.pk})"


class InventoryTransferLine(models.Model):
    """One line of a transfer: what moves and how much.

    ``quantity`` is in the entered unit (``unit_conversion``; NULL is the base unit) and
    ``base_quantity`` the same in base units; the line's confirmed groups (picks) add up to
    exactly ``base_quantity``. ``physical_override`` records that they differ from the
    suggestion (MOV-2). A line never changes: a draft's lines are replaced as a whole.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    transfer = models.ForeignKey(InventoryTransfer, on_delete=models.PROTECT, related_name="lines")
    line_number = models.PositiveIntegerField()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.PositiveIntegerField()
    base_quantity = models.BigIntegerField()
    physical_override = models.BooleanField(default=False)

    class Meta:
        db_table = "inventory_transfer_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_transfer_line_org_id"),
            models.UniqueConstraint(
                fields=["transfer", "line_number"], name="inv_transfer_line_number"
            ),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="inv_transfer_line_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1, base_quantity__gte=1),
                name="inv_transfer_line_quantity",
            ),
        ]

    def __str__(self):
        return f"InventoryTransferLine #{self.line_number} ({self.pk})"


class InventoryTransferPick(models.Model):
    """One stock group at the transfer's source confirmed for a line, and how much from it, in
    base units (MOV-2). A group is named once per transfer."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    line = models.ForeignKey(InventoryTransferLine, on_delete=models.PROTECT, related_name="picks")
    pick_number = models.PositiveIntegerField()
    balance = models.ForeignKey(StockBalance, on_delete=models.PROTECT, related_name="+")
    quantity = models.BigIntegerField()

    class Meta:
        db_table = "inventory_transfer_pick"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_transfer_pick_org_id"),
            models.UniqueConstraint(
                fields=["line", "pick_number"], name="inv_transfer_pick_number"
            ),
            models.UniqueConstraint(fields=["line", "balance"], name="inv_transfer_pick_group"),
            models.CheckConstraint(
                condition=models.Q(pick_number__gte=1), name="inv_transfer_pick_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="inv_transfer_pick_quantity"
            ),
        ]

    def __str__(self):
        return f"InventoryTransferPick #{self.pick_number} ({self.pk})"


class InventoryTransferEvent(models.Model):
    """One immutable change to a transfer, with the header, lines and picks after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    transfer = models.ForeignKey(InventoryTransfer, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=10)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_transfer_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_transfer_evt_org_id"),
            models.UniqueConstraint(
                fields=["transfer", "sequence"], name="inv_transfer_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="inv_transfer_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_transfer_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=TRANSFER_EVENT_TYPES),
                name="inv_transfer_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryTransferEvent {self.event_type} #{self.sequence} ({self.pk})"


class InventoryTransferReceipt(models.Model):
    """One receipt of a dispatched transfer at its destination (MOV-8).

    ``ledger_transaction`` is the TRANSFER transaction that moved what arrived from the transfer's
    in-transit location to its destination; its actor and recorded instant are who received it
    and when. ``receipt_number`` counts the transfer's receipts from 1. Append-only.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    transfer = models.ForeignKey(
        InventoryTransfer, on_delete=models.PROTECT, related_name="receipts"
    )
    receipt_number = models.PositiveIntegerField()
    ledger_transaction = models.OneToOneField(
        LedgerTransaction, on_delete=models.PROTECT, related_name="+"
    )
    notes = models.TextField(default="", blank=True)

    class Meta:
        db_table = "inventory_transfer_receipt"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_transfer_receipt_org_id"
            ),
            models.UniqueConstraint(
                fields=["transfer", "receipt_number"], name="inv_transfer_receipt_number"
            ),
            models.CheckConstraint(
                condition=models.Q(receipt_number__gte=1), name="inv_transfer_receipt_num_min"
            ),
        ]

    def __str__(self):
        return f"InventoryTransferReceipt #{self.receipt_number} ({self.pk})"


class InventoryTransferReceiptLine(models.Model):
    """How much of one dispatched pick a receipt took in, in base units (MOV-8). Append-only."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    receipt = models.ForeignKey(
        InventoryTransferReceipt, on_delete=models.PROTECT, related_name="lines"
    )
    pick = models.ForeignKey(
        InventoryTransferPick, on_delete=models.PROTECT, related_name="received"
    )
    quantity = models.BigIntegerField()

    class Meta:
        db_table = "inventory_transfer_receipt_line"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_transfer_rcpt_line_org_id"
            ),
            models.UniqueConstraint(fields=["receipt", "pick"], name="inv_transfer_rcpt_line_pick"),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="inv_transfer_rcpt_line_quantity"
            ),
        ]

    def __str__(self):
        return f"InventoryTransferReceiptLine {self.quantity} ({self.pk})"


class InventoryTransferShortfall(models.Model):
    """What of one dispatched pick never arrived, written off when its transfer was closed short
    (MOV-8): ``ledger_line`` is the TRANSIT_SHORTFALL line that removed it from the in-transit
    location and ``discrepancy`` the TRANSFER_SHORT discrepancy it opened. A return of stock
    found later may name it (MOV-9). Append-only."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    transfer = models.ForeignKey(
        InventoryTransfer, on_delete=models.PROTECT, related_name="shortfalls"
    )
    pick = models.OneToOneField(
        InventoryTransferPick, on_delete=models.PROTECT, related_name="shortfall"
    )
    quantity = models.BigIntegerField()
    ledger_line = models.OneToOneField(LedgerLine, on_delete=models.PROTECT, related_name="+")
    discrepancy = models.OneToOneField(
        InventoryDiscrepancy, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "inventory_transfer_shortfall"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_transfer_short_org_id"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="inv_transfer_short_quantity"
            ),
        ]

    def __str__(self):
        return f"InventoryTransferShortfall {self.quantity} ({self.pk})"


# Dispositions (SPEC 10.8 MOV-3, MOV-11, 10.7 LED-5, issue #594). A disposition is drafted, then
# posted as one DISPOSITION ledger transaction; a draft holds nothing. Its lines name the stock
# groups the user confirmed, and posting removes exactly those quantities (there is no overdraw).
# Reasons are agency inventory settings (IAZ-2): four seeded kinds plus agency-added ones. The
# supplier-return seed is the only reason that names a supplier (MOV-11).
DISPOSITION_STATUSES = ("DRAFT", "POSTED", "DISCARDED")
DISPOSITION_EVENT_TYPES = ("CREATED", "UPDATED", "DISCARDED", "POSTED")
DISPOSITION_REASON_EVENT_TYPES = ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED")
DISPOSITION_REASON_SEED_KEYS = (
    "EXPIRED",
    "DAMAGED",
    "DISCARDED",
    "RETURNED_TO_SUPPLIER",
)
MAX_DISPOSITION_REASON_NAME = 100
MAX_DISPOSITION_REASON_SORT_ORDER = 1000000
MAX_DISPOSITION_NOTES = 2000


class InventoryDispositionReason(models.Model):
    """One agency disposition reason (MOV-11): a seeded kind or an agency-added one (IAZ-2)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    name = models.CharField(max_length=MAX_DISPOSITION_REASON_NAME)
    name_key = models.CharField(max_length=300, db_collation="utf8mb4_bin")
    seed_key = models.CharField(  # noqa: DJ001 (null means an agency-added reason)
        max_length=24, null=True, db_collation="utf8mb4_bin"
    )
    active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "inventory_disposition_reason"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_disposition_reason_org_id"
            ),
            models.UniqueConstraint(
                fields=["organization", "name_key"], name="inv_disposition_reason_name"
            ),
            models.UniqueConstraint(
                fields=["organization", "seed_key"], name="inv_disposition_reason_seed"
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="inv_disposition_reason_named"
            ),
            models.CheckConstraint(
                condition=models.Q(seed_key__isnull=True)
                | models.Q(seed_key__in=DISPOSITION_REASON_SEED_KEYS),
                name="inv_disposition_reason_seed_key",
            ),
            models.CheckConstraint(
                condition=models.Q(sort_order__lte=MAX_DISPOSITION_REASON_SORT_ORDER),
                name="inv_disposition_reason_sort_order",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_disposition_reason_revision"
            ),
        ]

    def __str__(self):
        return f"InventoryDispositionReason {self.name} ({self.pk})"

    @property
    def supplier_required(self):
        """MOV-11: only the supplier-return seed names a supplier."""
        return self.seed_key == "RETURNED_TO_SUPPLIER"


class InventoryDispositionReasonEvent(models.Model):
    """One immutable change to a disposition reason, with its record after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    reason = models.ForeignKey(
        InventoryDispositionReason, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=12)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_disposition_reason_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_disposition_reason_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["reason", "sequence"], name="inv_disposition_reason_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="inv_disposition_reason_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_disposition_reason_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=DISPOSITION_REASON_EVENT_TYPES),
                name="inv_disposition_reason_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryDispositionReasonEvent {self.event_type} #{self.sequence} ({self.pk})"


class InventoryDisposition(models.Model):
    """One disposition document (MOV-3, MOV-11): its reason and, once posted, transaction."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    status = models.CharField(max_length=9, default="DRAFT")
    reason = models.ForeignKey(
        InventoryDispositionReason, on_delete=models.PROTECT, related_name="+"
    )
    supplier = models.ForeignKey(Supplier, null=True, on_delete=models.PROTECT, related_name="+")
    notes = models.TextField(default="", blank=True)
    created_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)
    posted_transaction = models.OneToOneField(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    posted_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "inventory_disposition"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_disposition_org_id"),
            models.CheckConstraint(
                condition=models.Q(status__in=DISPOSITION_STATUSES),
                name="inv_disposition_status",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="POSTED",
                        posted_transaction__isnull=False,
                        posted_at__isnull=False,
                    )
                    | (
                        ~models.Q(status="POSTED")
                        & models.Q(posted_transaction__isnull=True, posted_at__isnull=True)
                    )
                ),
                name="inv_disposition_posted",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_disposition_revision"
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "created_at"],
                name="inv_disposition_status_at",
            ),
        ]

    def __str__(self):
        return f"InventoryDisposition {self.status} ({self.pk})"


class InventoryDispositionLine(models.Model):
    """One line of a disposition: item, entered quantity, location and confirmed groups."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    disposition = models.ForeignKey(
        InventoryDisposition, on_delete=models.PROTECT, related_name="lines"
    )
    line_number = models.PositiveIntegerField()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    unit_conversion = models.ForeignKey(
        UnitConversion, null=True, on_delete=models.PROTECT, related_name="+"
    )
    quantity = models.PositiveIntegerField()
    base_quantity = models.BigIntegerField()
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    physical_override = models.BooleanField(default=False)
    removed = models.BigIntegerField(null=True)

    class Meta:
        db_table = "inventory_disposition_line"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_disposition_line_org_id"
            ),
            models.UniqueConstraint(
                fields=["disposition", "line_number"],
                name="inv_disposition_line_number",
            ),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1), name="inv_disposition_line_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1, base_quantity__gte=1),
                name="inv_disposition_line_quantity",
            ),
            models.CheckConstraint(
                condition=models.Q(removed__isnull=True)
                | models.Q(removed__gte=0, removed__lte=models.F("base_quantity")),
                name="inv_disposition_line_removed",
            ),
        ]

    def __str__(self):
        return f"InventoryDispositionLine #{self.line_number} ({self.pk})"


class InventoryDispositionPick(models.Model):
    """One stock group a disposition line confirms, with its base-unit quantity (MOV-2)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    line = models.ForeignKey(
        InventoryDispositionLine, on_delete=models.PROTECT, related_name="picks"
    )
    pick_number = models.PositiveIntegerField()
    balance = models.ForeignKey(StockBalance, on_delete=models.PROTECT, related_name="+")
    quantity = models.BigIntegerField()
    removed = models.BigIntegerField(null=True)

    class Meta:
        db_table = "inventory_disposition_pick"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_disposition_pick_org_id"
            ),
            models.UniqueConstraint(
                fields=["line", "pick_number"], name="inv_disposition_pick_number"
            ),
            models.UniqueConstraint(fields=["line", "balance"], name="inv_disposition_pick_group"),
            models.CheckConstraint(
                condition=models.Q(pick_number__gte=1), name="inv_disposition_pick_num_min"
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1), name="inv_disposition_pick_quantity"
            ),
            models.CheckConstraint(
                condition=models.Q(removed__isnull=True)
                | models.Q(removed__gte=0, removed__lte=models.F("quantity")),
                name="inv_disposition_pick_removed",
            ),
        ]

    def __str__(self):
        return f"InventoryDispositionPick #{self.pick_number} ({self.pk})"


class InventoryDispositionEvent(models.Model):
    """One immutable change to a disposition, with header, lines and picks after the change."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    disposition = models.ForeignKey(
        InventoryDisposition, on_delete=models.PROTECT, related_name="events"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=9)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_disposition_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inv_disposition_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["disposition", "sequence"], name="inv_disposition_evt_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="inv_disposition_evt_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="inv_disposition_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=DISPOSITION_EVENT_TYPES),
                name="inv_disposition_evt_type",
            ),
        ]

    def __str__(self):
        return f"InventoryDispositionEvent {self.event_type} #{self.sequence} ({self.pk})"


# Inventory and Ambulance checks together (SPEC 10.16 INT-1, INT-2; issue #610).
ITEM_CATALOG_MAP_EFFECTS = ("MAPPED", "UNMAPPED")


class InspectionItemCatalogMap(models.Model):
    """Append-only revisions mapping an inspection item (SPEC 4) to an equivalent catalog item,
    or one of its variants (INT-2).

    One series per inspection item, catalog item and variant (``variant_key`` is the variant id,
    or empty for the whole item); revisions are consecutive from 1, each naming its prior. The
    latest revision of a series is current: the item is mapped there while it is ``MAPPED``. Rows
    are written only by cya.inventory.item_catalog_map, one per command (the database repeats
    every rule: migration 0040). Nothing is substituted automatically (CAT-3).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inspection_item_id = IdentityIDField()
    catalog_item = models.ForeignKey(
        CatalogItem, on_delete=models.PROTECT, related_name="inspection_item_maps"
    )
    catalog_variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="inspection_item_maps"
    )
    variant_key = models.CharField(max_length=36, default="", blank=True)
    effect = models.CharField(max_length=8)
    revision = models.PositiveIntegerField()
    prior_map = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="+")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inspection_item_catalog_map"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="item_catalog_map_org_id"),
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "inspection_item_id",
                    "catalog_item",
                    "variant_key",
                    "revision",
                ],
                name="item_catalog_map_revision_once",
            ),
            models.UniqueConstraint(fields=["command"], name="item_catalog_map_command"),
            models.CheckConstraint(
                condition=models.Q(effect__in=ITEM_CATALOG_MAP_EFFECTS),
                name="item_catalog_map_effect",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="item_catalog_map_revision"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revision=1, prior_map__isnull=True)
                    | models.Q(revision__gt=1, prior_map__isnull=False)
                ),
                name="item_catalog_map_prior_revision",
            ),
        ]

    def __str__(self):
        return f"InspectionItemCatalogMap {self.effect} r{self.revision} ({self.pk})"


# Holds (SPEC 10.8 MOV-12, issue #595). A stock_hold row is an immutable placement; release and
# disposal are append-only events. Current state is read from the events, never stored on a mutable
# header. Item/lot holds apply to current and future matching stock; a quantity hold names the
# exact stock group its placement allocated.
HOLD_SCOPES = ("AGENCY", "LOCATION")
HOLD_TARGET_KINDS = ("ITEM", "LOT", "QUANTITY")
# RESTORED gives back disposed held units when a correction reverses the disposition, and
# UNRESTORED takes a restoration back when a later correction reverses that one (issue #596).
HOLD_EVENT_TYPES = ("PLACED", "RELEASED", "DISPOSED", "RESTORED", "UNRESTORED")
MAX_HOLD_REASON = 1000


class StockHold(models.Model):
    """One placed hold target (MOV-12). Append-only; release/disposal are events."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    batch_id = IdentityIDField()
    scope = models.CharField(max_length=8)
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    target_kind = models.CharField(max_length=8)
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    lot = models.CharField(max_length=MAX_LOT, default="", blank=True, db_collation="utf8mb4_bin")
    expiry = models.DateField(null=True)
    quantity = models.BigIntegerField(null=True)
    balance = models.ForeignKey(StockBalance, null=True, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "stock_hold"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="stock_hold_org_id"),
            models.CheckConstraint(
                condition=models.Q(scope__in=HOLD_SCOPES), name="stock_hold_scope"
            ),
            models.CheckConstraint(
                condition=models.Q(target_kind__in=HOLD_TARGET_KINDS),
                name="stock_hold_target_kind",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(scope="AGENCY", location__isnull=True)
                    | models.Q(scope="LOCATION", location__isnull=False)
                ),
                name="stock_hold_scope_location",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        target_kind="ITEM",
                        lot="",
                        expiry__isnull=True,
                        quantity__isnull=True,
                        balance__isnull=True,
                    )
                    | models.Q(
                        target_kind="LOT",
                        expiry__isnull=True,
                        quantity__isnull=True,
                        balance__isnull=True,
                    )
                    | models.Q(
                        target_kind="QUANTITY",
                        quantity__isnull=False,
                        balance__isnull=False,
                    )
                ),
                name="stock_hold_target_fields",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__isnull=True) | models.Q(quantity__gte=1),
                name="stock_hold_quantity_min",
            ),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="stock_hold_reason_required"
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "batch_id"], name="stock_hold_batch"),
            models.Index(
                fields=["organization", "target_kind", "item", "variant", "lot"],
                name="stock_hold_target",
            ),
            models.Index(fields=["organization", "balance"], name="stock_hold_balance"),
        ]

    def __str__(self):
        return f"StockHold {self.target_kind} ({self.pk})"


class StockHoldEvent(models.Model):
    """One PLACED/RELEASED/DISPOSED transition of a hold (MOV-12). Append-only."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    hold = models.ForeignKey(StockHold, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=10)
    quantity = models.BigIntegerField(null=True)
    reason = models.TextField(default="", blank=True)
    # A RESTORED event's DISPOSED event, or an UNRESTORED event's RESTORED event, of the same hold
    # (issue #596); NULL on every other event.
    restores_event = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="restorations"
    )
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "stock_hold_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="stock_hold_evt_org_id"),
            models.UniqueConstraint(fields=["hold", "sequence"], name="stock_hold_evt_sequence"),
            models.UniqueConstraint(
                fields=["hold", "command", "event_type"],
                name="stock_hold_evt_once",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="stock_hold_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=HOLD_EVENT_TYPES),
                name="stock_hold_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__isnull=True) | models.Q(quantity__gte=1),
                name="stock_hold_evt_quantity_min",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "hold", "sequence"], name="stock_hold_evt_order"),
        ]

    def __str__(self):
        return f"StockHoldEvent {self.event_type} #{self.sequence} ({self.pk})"


# Thresholds (SPEC 10.11 RPL-1 to RPL-3, issue #600). A stock_threshold row is the immutable
# identity of one threshold: its scope (one location, a location and everything beneath it, or the
# agency), item and optional variant. Its levels are versioned in append-only events: SET carries
# the levels in force from then on, CLEARED ends them, and a later SET revives the threshold.
THRESHOLD_SCOPES = ("DIRECT", "SUBTREE", "AGENCY")
THRESHOLD_EVENT_TYPES = ("SET", "CLEARED")
MAX_THRESHOLD_REASON = 1000


def _threshold_key():
    """scope:location:item:variant, never NULL, so the unique key covers AGENCY and parent rows
    (MariaDB lets a UNIQUE index hold many NULLs).

    The UUID references are CHAR(32) columns, and MariaDB refuses a CHAR column inside CONCAT in a
    generated column (error 1901): its trailing spaces depend on sql_mode PAD_CHAR_TO_FULL_LENGTH.
    RTRIM makes each one mode-independent; a UUID's 32 hex digits have no spaces to lose."""
    from django.db.models.functions import Coalesce, Concat, RTrim

    text = models.CharField(max_length=128, db_collation="ascii_bin")
    return Concat(
        models.F("scope"),
        models.Value(":"),
        Coalesce(
            RTrim(models.F("location"), output_field=text), models.Value("-"), output_field=text
        ),
        models.Value(":"),
        RTrim(models.F("item"), output_field=text),
        models.Value(":"),
        Coalesce(
            RTrim(models.F("variant"), output_field=text), models.Value("-"), output_field=text
        ),
        output_field=text,
    )


class StockThreshold(models.Model):
    """The identity of one threshold (RPL-1, RPL-2). Append-only; its levels are events."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    scope = models.CharField(max_length=8, db_collation="ascii_bin")
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    threshold_key = models.GeneratedField(
        expression=_threshold_key(),
        output_field=models.CharField(max_length=128, db_collation="ascii_bin"),
        db_persist=True,
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "stock_threshold"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="stock_threshold_org_id"),
            models.UniqueConstraint(
                fields=["organization", "threshold_key"], name="stock_threshold_key"
            ),
            models.CheckConstraint(
                condition=models.Q(scope__in=THRESHOLD_SCOPES), name="stock_threshold_scope"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(scope="AGENCY", location__isnull=True)
                    | models.Q(scope__in=("DIRECT", "SUBTREE"), location__isnull=False)
                ),
                name="stock_threshold_scope_location",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "item", "variant"], name="stock_threshold_item"),
        ]

    def __str__(self):
        return f"StockThreshold {self.scope} ({self.pk})"


class StockThresholdEvent(models.Model):
    """One SET or CLEARED revision of a threshold's levels (RPL-1, AUD-4). Append-only."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    threshold = models.ForeignKey(StockThreshold, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=8)
    minimum = models.BigIntegerField(null=True)
    target = models.BigIntegerField(null=True)
    maximum = models.BigIntegerField(null=True)
    reason = models.TextField(default="", blank=True)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "stock_threshold_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="stock_threshold_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["threshold", "sequence"], name="stock_threshold_evt_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="stock_threshold_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=THRESHOLD_EVENT_TYPES),
                name="stock_threshold_evt_type",
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(minimum__isnull=True) | models.Q(minimum__gte=0))
                    & (models.Q(target__isnull=True) | models.Q(target__gte=0))
                    & (models.Q(maximum__isnull=True) | models.Q(maximum__gte=0))
                ),
                name="stock_threshold_evt_levels_min",
            ),
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(minimum__isnull=True)
                        | models.Q(target__isnull=True)
                        | models.Q(minimum__lte=models.F("target"))
                    )
                    & (
                        models.Q(target__isnull=True)
                        | models.Q(maximum__isnull=True)
                        | models.Q(target__lte=models.F("maximum"))
                    )
                    & (
                        models.Q(minimum__isnull=True)
                        | models.Q(maximum__isnull=True)
                        | models.Q(minimum__lte=models.F("maximum"))
                    )
                ),
                name="stock_threshold_evt_levels_order",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(event_type="SET")
                    & (
                        models.Q(minimum__isnull=False)
                        | models.Q(target__isnull=False)
                        | models.Q(maximum__isnull=False)
                    )
                )
                | models.Q(
                    event_type="CLEARED",
                    minimum__isnull=True,
                    target__isnull=True,
                    maximum__isnull=True,
                ),
                name="stock_threshold_evt_levels_set",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "threshold", "sequence"], name="stock_threshold_evt_order"
            ),
        ]

    def __str__(self):
        return f"StockThresholdEvent {self.event_type} #{self.sequence} ({self.pk})"


# Accountable property audits (SPEC 10.13 PROP-10, PROP-11, PROP-12, IAZ-2, IAZ-5, issue #616).
# An audit checks the accountable property recorded under a home location (its subtree; NULL is
# the whole agency), optionally narrowed by exactly one of a category, a physical location, a
# vehicle, a custodian or a responsible party. Opening it snapshots what is expected; auditors
# record findings; finishing writes MISSING for what was not found and opens one PROPERTY_FINDING
# discrepancy per finding that needs attention. Reconciling a finding records what was done
# through the existing workflows: the audit itself never reassigns, moves, returns or writes off
# anything (PROP-11).
MAX_AUDIT_TITLE = 200
MAX_AUDIT_NOTE = 2000
MAX_AUDIT_CATEGORY = 100
MAX_AUDIT_EXPECTED = 2000
MAX_AUDIT_FINDINGS = 100
AUDIT_STATUSES = ("OPEN", "FINISHED", "CANCELLED", "RECONCILED")
AUDIT_FINDING_KINDS = (
    "FOUND_OK",
    "UNEXPECTED",
    "DAMAGED",
    "WRONG_ASSIGNMENT",
    "QUANTITY_SHORT",
    "QUANTITY_OVER",
    "MISSING",
)
AUDIT_ATTENTION_KINDS = tuple(kind for kind in AUDIT_FINDING_KINDS if kind != "FOUND_OK")
AUDIT_OUTCOMES = ("CONFIRMED_RECORD", "RECORDS_CORRECTED", "NO_ACTION")
AUDIT_EVENT_TYPES = (
    "OPENED",
    "FINDINGS_RECORDED",
    "FINISHED",
    "CANCELLED",
    "FINDING_RECONCILED",
)
AUDIT_INTERVAL_UNITS = ("DAYS", "WEEKS", "MONTHS")
MAX_AUDIT_INTERVAL = 365
AUDIT_SCHEDULE_EVENT_TYPES = ("SET", "STOPPED")


def _audit_scope_fields():
    """The scope columns an audit and a schedule share."""
    return {
        "home_location": models.ForeignKey(
            StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
        ),
        "category": models.CharField(
            max_length=MAX_AUDIT_CATEGORY, default="", blank=True, db_collation="utf8mb4_bin"
        ),
        "location": models.ForeignKey(
            StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
        ),
        "vehicle_id": IdentityIDField(null=True),
        "vehicle_text": models.CharField(
            max_length=MAX_ASSIGNMENT_VEHICLE_TEXT,
            default="",
            blank=True,
            db_collation="utf8mb4_bin",
        ),
        "custodian": models.ForeignKey(
            Recipient, null=True, on_delete=models.PROTECT, related_name="+"
        ),
        "responsible": models.ForeignKey(
            Recipient, null=True, on_delete=models.PROTECT, related_name="+"
        ),
    }


def _audit_scope_one(prefix):
    """At most one narrowing (PROP-10, #616)."""
    narrowings = [
        ~models.Q(category=""),
        models.Q(location__isnull=False),
        models.Q(vehicle_id__isnull=False) | ~models.Q(vehicle_text=""),
        models.Q(custodian__isnull=False),
        models.Q(responsible__isnull=False),
    ]
    allowed = models.Q(*[~narrowing for narrowing in narrowings])
    for chosen in narrowings:
        allowed |= models.Q(chosen, *[~other for other in narrowings if other is not chosen])
    return [
        models.CheckConstraint(condition=allowed, name=f"{prefix}_scope_one"),
        models.CheckConstraint(
            condition=models.Q(vehicle_id__isnull=True) | models.Q(vehicle_text=""),
            name=f"{prefix}_scope_vehicle",
        ),
    ]


class PropertyAuditSchedule(models.Model):
    """A recurring audit scope (PROP-10): every ``interval_count`` ``interval_unit`` from
    ``anchor_on``. Set and stopped with property at its scope home location.

    One schedule per scope: the rules migration adds a stored generated ``scope_key`` over the
    scope columns, unique in the agency, so setting a scope again changes its schedule. Next due is
    derived on read from the anchor and the last audit opened from it; condition_notices reminds.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    locals().update(_audit_scope_fields())
    title = models.CharField(max_length=MAX_AUDIT_TITLE, default="", blank=True)
    interval_unit = models.CharField(max_length=6)
    interval_count = models.PositiveIntegerField()
    anchor_on = models.DateField()
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "property_audit_schedule"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_audit_sched_org_id"),
            *_audit_scope_one("prop_audit_sched"),
            models.CheckConstraint(
                condition=models.Q(interval_unit__in=AUDIT_INTERVAL_UNITS),
                name="prop_audit_sched_unit",
            ),
            models.CheckConstraint(
                condition=models.Q(interval_count__gte=1, interval_count__lte=MAX_AUDIT_INTERVAL),
                name="prop_audit_sched_count",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="prop_audit_sched_revision"
            ),
        ]

    def __str__(self):
        return f"PropertyAuditSchedule ({self.pk})"


class PropertyAuditScheduleEvent(models.Model):
    """A schedule's history: each set or stop, with the schedule after it (AUD-1)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    schedule = models.ForeignKey(
        PropertyAuditSchedule, on_delete=models.PROTECT, related_name="events"
    )
    command = models.OneToOneField(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=7)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_audit_schedule_event"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="prop_audit_sched_evt_org_id"
            ),
            models.UniqueConstraint(
                fields=["schedule", "sequence"], name="prop_audit_sched_evt_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=AUDIT_SCHEDULE_EVENT_TYPES),
                name="prop_audit_sched_evt_type",
            ),
        ]

    def __str__(self):
        return f"PropertyAuditScheduleEvent {self.event_type} ({self.pk})"


class PropertyAudit(models.Model):
    """One property audit (PROP-10): its scope, status and attribution. The scope never changes.

    ``OPEN`` until finished or cancelled; a finished audit becomes ``RECONCILED`` once each of its
    findings that needs attention is reconciled (at once, when none does).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    schedule = models.ForeignKey(
        PropertyAuditSchedule, null=True, on_delete=models.PROTECT, related_name="audits"
    )
    due_on = models.DateField(null=True)
    locals().update(_audit_scope_fields())
    title = models.CharField(max_length=MAX_AUDIT_TITLE, default="", blank=True)
    status = models.CharField(max_length=10, default="OPEN")
    opened_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    opened_at = models.DateTimeField()
    finished_by = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    finished_at = models.DateTimeField(null=True)
    cancelled_by = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    cancelled_at = models.DateTimeField(null=True)
    cancel_reason = models.TextField(default="", blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "property_audit"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_audit_org_id"),
            *_audit_scope_one("prop_audit"),
            models.CheckConstraint(
                condition=models.Q(status__in=AUDIT_STATUSES), name="prop_audit_status"
            ),
            models.CheckConstraint(
                condition=models.Q(schedule__isnull=False) | models.Q(due_on__isnull=True),
                name="prop_audit_due_schedule",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="OPEN",
                        finished_by__isnull=True,
                        finished_at__isnull=True,
                        cancelled_by__isnull=True,
                        cancelled_at__isnull=True,
                        cancel_reason="",
                    )
                    | models.Q(
                        status__in=("FINISHED", "RECONCILED"),
                        finished_by__isnull=False,
                        finished_at__isnull=False,
                        cancelled_by__isnull=True,
                        cancelled_at__isnull=True,
                        cancel_reason="",
                    )
                    | models.Q(
                        status="CANCELLED",
                        finished_by__isnull=True,
                        finished_at__isnull=True,
                        cancelled_by__isnull=False,
                        cancelled_at__isnull=False,
                        cancel_reason__regex=r"\S",
                    )
                ),
                name="prop_audit_closing",
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="prop_audit_revision"),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "opened_at"], name="prop_audit_status_at"
            )
        ]

    def __str__(self):
        return f"PropertyAudit {self.status} ({self.pk})"


class PropertyAuditExpected(models.Model):
    """What an audit expects, captured when it opens (PROP-10): each in-scope accountable asset
    (in service or out of service) with its record, or each open returnable quantity assignment
    with its outstanding quantity (PROP-5). Never changed."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    audit = models.ForeignKey(PropertyAudit, on_delete=models.PROTECT, related_name="expected")
    entry_number = models.PositiveIntegerField()
    asset = models.ForeignKey(PropertyAsset, null=True, on_delete=models.PROTECT, related_name="+")
    assignment = models.ForeignKey(
        PropertyAssignment, null=True, on_delete=models.PROTECT, related_name="+"
    )
    home_location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    custodian = models.ForeignKey(Recipient, null=True, on_delete=models.PROTECT, related_name="+")
    responsible = models.ForeignKey(
        Recipient, null=True, on_delete=models.PROTECT, related_name="+"
    )
    vehicle_id = IdentityIDField(null=True)
    vehicle_text = models.CharField(
        max_length=MAX_ASSIGNMENT_VEHICLE_TEXT, default="", blank=True, db_collation="utf8mb4_bin"
    )
    open_assignment = models.ForeignKey(
        PropertyAssignment, null=True, on_delete=models.PROTECT, related_name="+"
    )
    outstanding_quantity = models.BigIntegerField(null=True)

    class Meta:
        db_table = "property_audit_expected"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_audit_exp_org_id"),
            models.UniqueConstraint(fields=["audit", "entry_number"], name="prop_audit_exp_number"),
            models.UniqueConstraint(fields=["audit", "asset"], name="prop_audit_exp_asset"),
            models.UniqueConstraint(
                fields=["audit", "assignment"], name="prop_audit_exp_assignment"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        asset__isnull=False,
                        assignment__isnull=True,
                        outstanding_quantity__isnull=True,
                    )
                    | models.Q(
                        asset__isnull=True,
                        assignment__isnull=False,
                        open_assignment__isnull=True,
                        outstanding_quantity__gt=0,
                    )
                ),
                name="prop_audit_exp_subject",
            ),
            models.CheckConstraint(
                condition=models.Q(entry_number__gte=1), name="prop_audit_exp_number_min"
            ),
        ]

    def __str__(self):
        return f"PropertyAuditExpected #{self.entry_number} ({self.pk})"


class PropertyAuditFinding(models.Model):
    """One finding of an audit, attributed to its auditor and instant (PROP-10). Several auditors
    record findings; a finding is replaced, never edited. ``MISSING`` is written by the finish
    command for each expected entry left without a current finding. A condition is recorded on
    an asset's finding only, through the asset's CONDITION_CHANGED event (PROP-12)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    audit = models.ForeignKey(PropertyAudit, on_delete=models.PROTECT, related_name="findings")
    finding_number = models.PositiveIntegerField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()
    expected = models.ForeignKey(
        PropertyAuditExpected, null=True, on_delete=models.PROTECT, related_name="findings"
    )
    asset = models.ForeignKey(PropertyAsset, null=True, on_delete=models.PROTECT, related_name="+")
    assignment = models.ForeignKey(
        PropertyAssignment, null=True, on_delete=models.PROTECT, related_name="+"
    )
    home_location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=16)
    counted_quantity = models.BigIntegerField(null=True)
    found_location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="+"
    )
    found_recipient = models.ForeignKey(
        Recipient, null=True, on_delete=models.PROTECT, related_name="+"
    )
    found_vehicle_id = IdentityIDField(null=True)
    damaged = models.BooleanField(default=False)
    note = models.TextField(default="", blank=True)
    condition = models.ForeignKey(
        "PropertyCondition", null=True, on_delete=models.PROTECT, related_name="+"
    )
    condition_event = models.OneToOneField(
        PropertyAssetEvent, null=True, on_delete=models.PROTECT, related_name="audit_finding"
    )
    replaces = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="replaced_by"
    )

    class Meta:
        db_table = "property_audit_finding"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_audit_fnd_org_id"),
            models.UniqueConstraint(
                fields=["audit", "finding_number"], name="prop_audit_fnd_number"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=AUDIT_FINDING_KINDS), name="prop_audit_fnd_kind"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(asset__isnull=False, assignment__isnull=True)
                    & models.Q(counted_quantity__isnull=True)
                    & ~models.Q(kind__in=("QUANTITY_SHORT", "QUANTITY_OVER"))
                )
                | (
                    models.Q(asset__isnull=True, assignment__isnull=False)
                    & models.Q(condition__isnull=True)
                    & (
                        models.Q(kind="MISSING", counted_quantity__isnull=True)
                        | models.Q(counted_quantity__gte=0)
                    )
                ),
                name="prop_audit_fnd_subject",
            ),
            # Only what was not expected is unexpected; MISSING is never recorded with details.
            models.CheckConstraint(
                condition=(models.Q(kind="UNEXPECTED") & models.Q(expected__isnull=True))
                | (~models.Q(kind="UNEXPECTED") & models.Q(expected__isnull=False)),
                name="prop_audit_fnd_expected",
            ),
            models.CheckConstraint(
                condition=~models.Q(kind="MISSING")
                | models.Q(
                    found_location__isnull=True,
                    found_recipient__isnull=True,
                    found_vehicle_id__isnull=True,
                    damaged=False,
                    condition__isnull=True,
                    replaces__isnull=True,
                ),
                name="prop_audit_fnd_missing",
            ),
            models.CheckConstraint(
                condition=models.Q(condition_event__isnull=True)
                | models.Q(condition__isnull=False),
                name="prop_audit_fnd_condition",
            ),
            models.CheckConstraint(
                condition=models.Q(found_recipient__isnull=True)
                | models.Q(found_vehicle_id__isnull=True),
                name="prop_audit_fnd_holder",
            ),
        ]

    def __str__(self):
        return f"PropertyAuditFinding {self.kind} #{self.finding_number} ({self.pk})"


class PropertyAuditResolution(models.Model):
    """How a finding that needed attention was reconciled (PROP-11): the record was right
    (``CONFIRMED_RECORD``), the records were corrected through their own workflow, linked here
    (``RECORDS_CORRECTED``), or nothing was done, with a reason (``NO_ACTION``)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    audit = models.ForeignKey(PropertyAudit, on_delete=models.PROTECT, related_name="+")
    finding = models.OneToOneField(
        PropertyAuditFinding, on_delete=models.PROTECT, related_name="resolution"
    )
    outcome = models.CharField(max_length=17)
    reason = models.TextField(default="", blank=True)
    asset_event = models.ForeignKey(
        PropertyAssetEvent, null=True, on_delete=models.PROTECT, related_name="+"
    )
    assignment_event = models.ForeignKey(
        "PropertyAssignmentEvent", null=True, on_delete=models.PROTECT, related_name="+"
    )
    incident = models.ForeignKey(
        "PropertyIncident", null=True, on_delete=models.PROTECT, related_name="+"
    )
    command = models.OneToOneField(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_audit_resolution"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_audit_res_org_id"),
            models.CheckConstraint(
                condition=models.Q(outcome__in=AUDIT_OUTCOMES), name="prop_audit_res_outcome"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        outcome="RECORDS_CORRECTED",
                        asset_event__isnull=False,
                        assignment_event__isnull=True,
                        incident__isnull=True,
                    )
                    | models.Q(
                        outcome="RECORDS_CORRECTED",
                        asset_event__isnull=True,
                        assignment_event__isnull=False,
                        incident__isnull=True,
                    )
                    | models.Q(
                        outcome="RECORDS_CORRECTED",
                        asset_event__isnull=True,
                        assignment_event__isnull=True,
                        incident__isnull=False,
                    )
                    | (
                        models.Q(outcome__in=("CONFIRMED_RECORD", "NO_ACTION"))
                        & models.Q(
                            asset_event__isnull=True,
                            assignment_event__isnull=True,
                            incident__isnull=True,
                        )
                    )
                ),
                name="prop_audit_res_link",
            ),
            models.CheckConstraint(
                condition=~models.Q(outcome="NO_ACTION") | models.Q(reason__regex=r"\S"),
                name="prop_audit_res_reason",
            ),
        ]

    def __str__(self):
        return f"PropertyAuditResolution {self.outcome} ({self.pk})"


class PropertyAuditEvent(models.Model):
    """An audit's history (AUD-1): one event per command, with the header after it."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    audit = models.ForeignKey(PropertyAudit, on_delete=models.PROTECT, related_name="events")
    command = models.OneToOneField(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=18)
    snapshot = models.JSONField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "property_audit_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="prop_audit_evt_org_id"),
            models.UniqueConstraint(fields=["audit", "sequence"], name="prop_audit_evt_sequence"),
            models.CheckConstraint(
                condition=models.Q(event_type__in=AUDIT_EVENT_TYPES), name="prop_audit_evt_type"
            ),
        ]

    def __str__(self):
        return f"PropertyAuditEvent {self.event_type} #{self.sequence} ({self.pk})"


MAX_BACKDATING_WINDOW_HOURS = 720  # 30 days; an implementation choice (SPEC 10.9 LCR-3, OQ-99)


class InventoryBackdatingWindow(models.Model):
    """One revision of the agency's backdating window (SPEC 10.9 LCR-3, OQ-99; issue #597).

    A posting may be effective up to ``window_hours`` before it is recorded with its ordinary
    permissions; earlier needs *backdate beyond window* at every affected location and a reason.
    Each change is a new revision (from 1, consecutive per agency) written by its
    ``INVENTORY_BACKDATING_WINDOW_SET`` command and never changed. A posting uses the newest
    revision recorded at or before its own recorded instant; with none, the window is 0: no
    backdating without the permission.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    revision = models.PositiveIntegerField()
    window_hours = models.PositiveIntegerField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    # The name of each role in ``actor_custom_roles_at_time``, in the same order, as it was when
    # the revision was recorded: custom roles can be renamed later.
    actor_custom_role_names_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_backdating_window"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "id"], name="inventory_backdating_window_org_id"
            ),
            models.UniqueConstraint(
                fields=["organization", "revision"], name="inventory_backdating_window_rev"
            ),
            # One command writes one revision.
            models.UniqueConstraint(fields=["command"], name="inventory_backdating_window_cmd"),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inventory_backdating_window_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    window_hours__gte=0, window_hours__lte=MAX_BACKDATING_WINDOW_HOURS
                ),
                name="inventory_backdating_window_hours",
            ),
        ]

    def __str__(self):
        return f"InventoryBackdatingWindow r{self.revision} ({self.pk})"


# Bulk imports (SPEC 10.12 IRP-4, issue #605). Each row's stable key is indexed by a digest so a
# long location path or a compound key cannot exceed MariaDB's unique-index length.
IMPORT_RECORD_KINDS = (
    "catalog",
    "variants",
    "locations",
    "suppliers",
    "units",
    "barcodes",
    "opening_balances",
    "thresholds",
    "receipts",
    "counts",
    "supplier_prices",
)


class InventoryImportRecord(models.Model):
    """One logical record applied by one INVENTORY_IMPORT command (IRP-4).

    The same stable key with the same payload is an idempotent replay; a different payload is a
    conflict. The target id names the created/changed record without a cross-table foreign key.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=32)
    key = models.TextField()
    key_digest = models.CharField(max_length=64, db_collation="ascii_bin")
    payload_digest = models.CharField(max_length=64, db_collation="ascii_bin")
    public_payload_digest = models.CharField(
        max_length=64, db_collation="ascii_bin", default="0" * 64
    )
    target_type = models.CharField(max_length=40)
    target_id = IdentityIDField()
    ledger_transaction = models.ForeignKey(
        LedgerTransaction, null=True, on_delete=models.PROTECT, related_name="+"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_import_record"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_import_record_org_id"),
            models.UniqueConstraint(
                fields=["organization", "kind", "key_digest"], name="inv_import_record_key"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=IMPORT_RECORD_KINDS),
                name="inv_import_record_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(key_digest__regex=r"^[0-9a-f]{64}$"),
                name="inv_import_record_key_digest",
            ),
            models.CheckConstraint(
                condition=models.Q(payload_digest__regex=r"^[0-9a-f]{64}$"),
                name="inv_import_record_payload",
            ),
            models.CheckConstraint(
                condition=models.Q(public_payload_digest__regex=r"^[0-9a-f]{64}$"),
                name="inv_import_record_public_payload",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "target_type", "target_id"],
                name="inv_import_record_target",
            )
        ]

    def __str__(self):
        return f"InventoryImportRecord {self.kind}/{self.key_digest[:12]} ({self.pk})"


# What the hourly condition job has alerted (SPEC 10.12 IRP-1, issue #602): one row per condition,
# ACTIVE from the pass that found it until the pass that no longer does. No row means INACTIVE.
ALERT_KINDS = (
    "STOCK_BELOW_MINIMUM",
    "STOCK_ABOVE_MAXIMUM",
    "EXPIRY_WARNING",
    "STOCK_EXPIRED",
    "PROPERTY_AUDIT_DUE",
    "PROPERTY_AUDIT_OVERDUE",
    "COUNT_REVIEW",
)


class InventoryAlertState(models.Model):
    """Whether one condition is in force and has been alerted; written only by the job."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=24)
    # The threshold, stock group and interval, schedule and due date, or count it is about.
    subject_key = models.CharField(max_length=64, db_collation="ascii_bin")
    state = models.CharField(max_length=8)
    # What the active condition covers; empty while inactive.
    fingerprint = models.CharField(max_length=64, db_collation="ascii_bin", default="", blank=True)
    revision = models.PositiveIntegerField()
    since = models.DateTimeField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "inventory_alert_state"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_alert_org_id"),
            models.UniqueConstraint(
                fields=["organization", "kind", "subject_key"], name="inv_alert_subject"
            ),
            models.CheckConstraint(condition=models.Q(kind__in=ALERT_KINDS), name="inv_alert_kind"),
            models.CheckConstraint(
                condition=models.Q(state="ACTIVE", fingerprint__regex=r"^[0-9a-f]{64}$")
                | models.Q(state="INACTIVE", fingerprint=""),
                name="inv_alert_state",
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="inv_alert_revision"),
        ]

    def __str__(self):
        return f"InventoryAlertState {self.kind} {self.state} ({self.pk})"


class SavedFilter(models.Model):
    """One user's saved Inventory report definition (IRP-3, RPT-3, issue #604).

    A definition names the report kind, its filters, columns, grouping and sort. It is private
    unless ``shared_roles`` names roles its owner holds; matching role holders may read it. Removing
    one deactivates it: saved definitions are Inventory records and are never hard-deleted
    (IRP-6).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    owner = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    name = models.CharField(max_length=120)
    report_kind = models.CharField(max_length=40)
    definition = models.JSONField(default=dict)
    shared_roles = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "saved_filter"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="saved_filter_org_id"),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="saved_filter_named"
            ),
            models.CheckConstraint(
                condition=models.Q(report_kind__regex=r"\S"),
                name="saved_filter_report_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="saved_filter_revision"
            ),
        ]

    def __str__(self):
        return f"SavedFilter {self.name} ({self.pk})"


# A descriptive alias used by report callers; the table and history are SavedFilter's.
SavedReport = SavedFilter


class InventoryDashboardPreference(models.Model):
    """One user's saved Inventory dashboard layout (IRP-2, issue #603).

    The layout is a presentation preference only. Every read filters it through current
    permissions, so it can never grant access to a widget or its destination.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    layout = models.JSONField(default=dict)
    updated_at = models.DateTimeField()

    class Meta:
        db_table = "inventory_dashboard_preference"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_dash_pref_org_id"),
            models.UniqueConstraint(fields=["organization", "user"], name="inv_dash_pref_org_user"),
        ]

    def __str__(self):
        return f"InventoryDashboardPreference {self.user_id}"


# Archive and legal holds (SPEC 10.12 IRP-5, IRP-6, issue #606). Nothing is moved or deleted: a
# record is archived while its latest archive event is ARCHIVED, which only takes it off the
# day-to-day lists. Rules, events and holds are all append-only.
ARCHIVE_RECORD_TYPES = (
    "WITHDRAWAL",
    "RECEIPT",
    "TRANSFER",
    "RETURN",
    "COUNT",
    "DISPOSITION",
    "DISCREPANCY",
    "ASSIGNMENT",
    "INCIDENT",
    "AUDIT",
)
ARCHIVE_EVENT_TYPES = ("ARCHIVED", "RESTORED")
LEGAL_HOLD_EVENT_TYPES = ("PLACED", "RELEASED")
MAX_ARCHIVE_MONTHS = 600
MAX_ARCHIVE_REASON = 1000


class ArchiveStamp(models.Model):
    """Who recorded an archive rule, event or hold, and when."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    record_type = models.CharField(max_length=12)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    # NULL only on what the archive job records; its command receipt names the job.
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        abstract = True


class InventoryArchiveRule(ArchiveStamp):
    """One revision of a record type's rule. ``after_months`` NULL keeps records indefinitely."""

    revision = models.PositiveIntegerField()
    after_months = models.PositiveIntegerField(null=True)

    class Meta:
        db_table = "inventory_archive_rule"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_arch_rule_org_id"),
            models.UniqueConstraint(
                fields=["organization", "record_type", "revision"], name="inv_arch_rule_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(record_type__in=ARCHIVE_RECORD_TYPES), name="inv_arch_rule_type"
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="inv_arch_rule_rev_min"
            ),
            models.CheckConstraint(
                condition=models.Q(after_months__isnull=True)
                | models.Q(after_months__gte=1, after_months__lte=MAX_ARCHIVE_MONTHS),
                name="inv_arch_rule_months",
            ),
        ]

    def __str__(self):
        return f"InventoryArchiveRule {self.record_type} r{self.revision} ({self.pk})"


class ArchiveEvent(ArchiveStamp):
    """One archiving or restoring of one record."""

    record_id = IdentityIDField()
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=8)

    class Meta:
        db_table = "archive_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="archive_evt_org_id"),
            models.UniqueConstraint(
                fields=["organization", "record_type", "record_id", "sequence"],
                name="archive_evt_sequence",
            ),
            models.CheckConstraint(
                condition=models.Q(record_type__in=ARCHIVE_RECORD_TYPES), name="archive_evt_type"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=ARCHIVE_EVENT_TYPES), name="archive_evt_event"
            ),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="archive_evt_seq_min"),
        ]

    def __str__(self):
        return f"ArchiveEvent {self.event_type} {self.record_type} ({self.pk})"


class LegalHold(ArchiveStamp):
    """A hold placed on one record, or on a whole record type, and later its release."""

    hold_id = IdentityIDField()
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=8)
    # Blank holds every record of the type.
    record_id = models.CharField(max_length=36, default="", blank=True)
    reason = models.TextField()

    class Meta:
        db_table = "legal_hold"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="legal_hold_org_id"),
            models.UniqueConstraint(
                fields=["organization", "hold_id", "sequence"], name="legal_hold_sequence"
            ),
            models.CheckConstraint(
                condition=models.Q(record_type__in=ARCHIVE_RECORD_TYPES), name="legal_hold_type"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type="PLACED", sequence=1)
                | models.Q(event_type="RELEASED", sequence=2),
                name="legal_hold_event",
            ),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="legal_hold_reason_required"
            ),
        ]

    def __str__(self):
        return f"LegalHold {self.event_type} {self.record_type} ({self.pk})"


# Issuance policies and entitlements (SPEC 10.13 PROP-13, issue #618). Groups and templates are
# versioned like PropertyConfirmationPolicy: every row is one whole version and the newest is in
# force. ``series`` is the first version, NULL on that version itself; other tables refer to it.
MAX_ISSUANCE_NAME = 200
MAX_ISSUANCE_TEXT = 2000
MAX_ISSUANCE_LINES = 100
MAX_ISSUANCE_QUANTITY = 10_000
MAX_REPLACEMENT_DAYS = 36_500
MAX_SIZE_TEXT = 100
ISSUANCE_RETURN_POLICIES = ("DAYS", "INDEFINITE", "NEVER_RETURNED")
ISSUANCE_EXCEPTION_KINDS = ("EXTRA", "WAIVED", "EARLY")


class EligibilityGroup(models.Model):
    """One version of a group of recipients (PROP-13). It has nothing to do with security roles."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    series = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="versions")
    revision = models.PositiveIntegerField()
    name = models.CharField(max_length=MAX_ISSUANCE_NAME)
    description = models.TextField(default="", blank=True)
    active = models.BooleanField(default=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "eligibility_group"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="elig_group_org_id"),
            models.UniqueConstraint(fields=["series", "revision"], name="elig_group_revision"),
            models.UniqueConstraint(fields=["command"], name="elig_group_command"),
            models.CheckConstraint(
                condition=models.Q(series__isnull=True, revision=1)
                | models.Q(series__isnull=False, revision__gte=2),
                name="elig_group_first",
            ),
            models.CheckConstraint(condition=models.Q(name__regex=r"\S"), name="elig_group_name"),
        ]

    def __str__(self):
        return f"EligibilityGroup {self.key} v{self.revision}"

    @property
    def key(self):
        """The group's stable id: its first version's."""
        return str(self.series_id or self.pk)


class EligibilityMembership(models.Model):
    """One change of whether a recipient is in a group; the newest one counts (PROP-13)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    group = models.ForeignKey(EligibilityGroup, on_delete=models.PROTECT, related_name="+")
    recipient = models.ForeignKey(Recipient, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveIntegerField()
    member = models.BooleanField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "eligibility_membership"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="elig_member_org_id"),
            models.UniqueConstraint(
                fields=["group", "recipient", "sequence"], name="elig_member_sequence"
            ),
            models.UniqueConstraint(fields=["command"], name="elig_member_command"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="elig_member_sequence_min"
            ),
        ]

    def __str__(self):
        return f"EligibilityMembership {self.group_id}:{self.recipient_id} #{self.sequence}"


class IssuanceTemplate(models.Model):
    """One version of a list of what recipients should or may have (PROP-13): those in ``group``
    (an EligibilityGroup's first version), or everyone when it is NULL."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    series = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="versions")
    revision = models.PositiveIntegerField()
    name = models.CharField(max_length=MAX_ISSUANCE_NAME)
    description = models.TextField(default="", blank=True)
    group = models.ForeignKey(
        EligibilityGroup, null=True, on_delete=models.PROTECT, related_name="+"
    )
    active = models.BooleanField(default=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "issuance_template"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="iss_template_org_id"),
            models.UniqueConstraint(fields=["series", "revision"], name="iss_template_revision"),
            models.UniqueConstraint(fields=["command"], name="iss_template_command"),
            models.CheckConstraint(
                condition=models.Q(series__isnull=True, revision=1)
                | models.Q(series__isnull=False, revision__gte=2),
                name="iss_template_first",
            ),
            models.CheckConstraint(condition=models.Q(name__regex=r"\S"), name="iss_template_name"),
        ]

    def __str__(self):
        return f"IssuanceTemplate {self.key} v{self.revision}"

    @property
    def key(self):
        """The template's stable id: its first version's."""
        return str(self.series_id or self.pk)


class IssuanceTemplateLine(models.Model):
    """One item of one template version. ``quantity`` is how many a recipient should have of a
    required item, or may have of an optional one. After ``replacement_days`` an issue no longer
    counts against it. ``return_policy`` replaces the item's default when set (PROP-6)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    template = models.ForeignKey(IssuanceTemplate, on_delete=models.PROTECT, related_name="lines")
    line_number = models.PositiveIntegerField()
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    required = models.BooleanField()
    quantity = models.PositiveIntegerField()
    replacement_days = models.PositiveIntegerField(null=True)
    return_policy = models.CharField(  # noqa: DJ001 (NULL keeps the item's default)
        max_length=14, null=True
    )
    return_days = models.PositiveIntegerField(null=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "issuance_template_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="iss_line_org_id"),
            models.UniqueConstraint(fields=["template", "line_number"], name="iss_line_number"),
            models.CheckConstraint(
                condition=models.Q(line_number__gte=1, line_number__lte=MAX_ISSUANCE_LINES),
                name="iss_line_number_range",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1, quantity__lte=MAX_ISSUANCE_QUANTITY),
                name="iss_line_quantity",
            ),
            models.CheckConstraint(
                condition=models.Q(replacement_days__isnull=True)
                | models.Q(
                    replacement_days__isnull=False,
                    replacement_days__gte=1,
                    replacement_days__lte=MAX_REPLACEMENT_DAYS,
                ),
                name="iss_line_replacement",
            ),
            models.CheckConstraint(
                condition=models.Q(return_policy__isnull=True, return_days__isnull=True)
                | models.Q(
                    return_policy__isnull=False,
                    return_policy="DAYS",
                    return_days__isnull=False,
                    return_days__gte=1,
                    return_days__lte=MAX_RETURN_POLICY_DAYS,
                )
                | models.Q(
                    return_policy__isnull=False,
                    return_policy__in=("INDEFINITE", "NEVER_RETURNED"),
                    return_days__isnull=True,
                ),
                name="iss_line_return_policy",
            ),
        ]

    def __str__(self):
        return f"IssuanceTemplateLine {self.template_id} #{self.line_number}"


class IssuanceException(models.Model):
    """One exception for a recipient to a template's item (PROP-13), or its end: a row with
    ``grant`` revokes that one. ``EXTRA`` allows ``quantity`` more, ``WAIVED`` means a required
    item is not needed, ``EARLY`` allows a replacement now. It ends after ``ends_on``."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    grant = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="revocation"
    )
    recipient = models.ForeignKey(Recipient, on_delete=models.PROTECT, related_name="+")
    template = models.ForeignKey(IssuanceTemplate, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=6)
    quantity = models.PositiveIntegerField(null=True)
    ends_on = models.DateField(null=True)
    reason = models.TextField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "issuance_exception"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="iss_exception_org_id"),
            models.UniqueConstraint(fields=["command"], name="iss_exception_command"),
            models.CheckConstraint(
                condition=models.Q(
                    kind="EXTRA",
                    quantity__isnull=False,
                    quantity__gte=1,
                    quantity__lte=MAX_ISSUANCE_QUANTITY,
                )
                | models.Q(kind__in=("WAIVED", "EARLY"), quantity__isnull=True),
                name="iss_exception_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(reason__regex=r"\S"), name="iss_exception_reason"
            ),
        ]

    def __str__(self):
        return f"IssuanceException {self.kind} ({self.pk})"


class SizePreference(models.Model):
    """The variant or size a recipient wants of an item (PROP-13). Only property managers and the
    person may see it, so its audit rows say that it changed and not what it is."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    recipient = models.ForeignKey(Recipient, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(CatalogItem, on_delete=models.PROTECT, related_name="+")
    variant = models.ForeignKey(
        CatalogVariant, null=True, on_delete=models.PROTECT, related_name="+"
    )
    size = models.CharField(max_length=MAX_SIZE_TEXT, default="", blank=True)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField()

    class Meta:
        db_table = "size_preference"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="size_pref_org_id"),
            models.UniqueConstraint(fields=["recipient", "item"], name="size_pref_item"),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="size_pref_revision"),
        ]

    def __str__(self):
        return f"SizePreference {self.recipient_id}:{self.item_id}"
