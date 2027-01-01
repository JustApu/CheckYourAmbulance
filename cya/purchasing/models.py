"""Records of the Purchasing module (SPEC 20.0.0 §11a, §18). All of them are append-only."""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.core.evidence import Evidence
from cya.core.fields import non_blank, organization_fk

CATEGORY, COST_CENTER, PROJECT, LOCATION = LIST_KINDS = (
    "CATEGORY",
    "COST_CENTER",
    "PROJECT",
    "LOCATION",
)
VALUE_EVENTS = ("CREATED", "CHANGED", "RETIRED", "RESTORED")
MAX_NAME = 120
MAX_ADDRESS = 500
MAX_DEPTH = 5
# A value's name with those above it, "Training / Instructors", at the deepest level.
PATH_SEPARATOR = " / "
MAX_PATH = MAX_DEPTH * MAX_NAME + (MAX_DEPTH - 1) * len(PATH_SEPARATOR)

PERCENT, AMOUNT = BASES = ("PERCENT", "AMOUNT")
MAX_PARTS = 50
MAX_AMOUNT_DIGITS = 14


class PurchasingListValue(models.Model):
    """One value of an agency's list (PAL-1, PAL-4): its identity, which never changes."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=11)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "purchasing_list_value"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="purch_val_org_id"),
            models.CheckConstraint(condition=models.Q(kind__in=LIST_KINDS), name="purch_val_kind"),
        ]

    def __str__(self):
        return f"PurchasingListValue {self.kind}/{self.pk}"


class PurchasingListValueVersion(Evidence):
    """What a value says from this revision on; the newest one is current (PAL-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    value = models.ForeignKey(
        PurchasingListValue, on_delete=models.PROTECT, related_name="versions"
    )
    revision = models.PositiveIntegerField()
    event = models.CharField(max_length=8)
    name = models.CharField(max_length=MAX_NAME)
    parent = models.ForeignKey(
        PurchasingListValue, null=True, on_delete=models.PROTECT, related_name="+"
    )
    # A purchasing location's delivery address, and nothing for the other lists (PAL-4).
    address = models.CharField(max_length=MAX_ADDRESS, default="")
    # Another module's row: cya_module_links holds the key (docs/modules.md).
    storage_location_id = IdentityIDField(null=True)
    active = models.BooleanField()
    actor_custom_roles_at_time = models.JSONField(default=list)

    class Meta:
        db_table = "purchasing_list_value_version"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="purch_val_v_org_id"),
            models.UniqueConstraint(
                fields=["organization", "value", "revision"], name="purch_val_v_revision"
            ),
            models.CheckConstraint(condition=non_blank("name"), name="purch_val_v_name"),
            models.CheckConstraint(
                condition=models.Q(event="CREATED", revision=1, active=True)
                | models.Q(event__in=("CHANGED", "RESTORED"), revision__gt=1, active=True)
                | models.Q(event="RETIRED", revision__gt=1, active=False),
                name="purch_val_v_event",
            ),
        ]

    def __str__(self):
        return f"PurchasingListValueVersion {self.value_id}/{self.revision}"


class PurchaseAllocation(Evidence):
    """What a purchase, or a line of one, is for (PAL-1, PAL-2).

    It is written once, after its parts, and the database refuses it unless they are all there and
    add up. A request or an order names one as its default, and a line
    names one of its own; a change writes a new allocation (issues #627 and #629). ``total`` is
    what the shares of the parts add up to: 100 percent, or the amount of the line they split.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    basis = models.CharField(max_length=7)
    total = models.DecimalField(max_digits=MAX_AMOUNT_DIGITS, decimal_places=2)
    part_count = models.PositiveSmallIntegerField()

    class Meta:
        db_table = "purchase_allocation"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="purch_alloc_org_id"),
            models.CheckConstraint(
                condition=models.Q(basis=PERCENT, total=100) | models.Q(basis=AMOUNT, total__gt=0),
                name="purch_alloc_basis",
            ),
            models.CheckConstraint(
                condition=models.Q(part_count__gte=1, part_count__lte=MAX_PARTS),
                name="purch_alloc_parts",
            ),
        ]

    def __str__(self):
        return f"PurchaseAllocation {self.pk}"


def _list_value():
    return models.ForeignKey(
        PurchasingListValue, null=True, on_delete=models.PROTECT, related_name="+"
    )


def _value_name():
    return models.CharField(max_length=MAX_PATH, default="")


class PurchaseAllocationPart(models.Model):
    """One part of an allocation, with every name as it was when it was written (PAL-3).

    A list value has its id and its name. A vehicle, an asset or a storage location has a name,
    and an id only when it is a record of a module the agency had. A part may name nothing.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    # No key in the database: the parts are written before the allocation that they complete.
    allocation = models.ForeignKey(
        PurchaseAllocation, on_delete=models.PROTECT, related_name="parts", db_constraint=False
    )
    ordinal = models.PositiveSmallIntegerField()
    # A percentage or an amount, as the allocation's basis says.
    share = models.DecimalField(max_digits=MAX_AMOUNT_DIGITS, decimal_places=2)
    category = _list_value()
    category_name = _value_name()
    cost_center = _list_value()
    cost_center_name = _value_name()
    project = _list_value()
    project_name = _value_name()
    location = _list_value()
    location_name = _value_name()
    # Other modules' rows: cya_module_links holds the keys (docs/modules.md).
    vehicle_id = IdentityIDField(null=True)
    vehicle_name = _value_name()
    asset_id = IdentityIDField(null=True)
    asset_name = _value_name()
    storage_location_id = IdentityIDField(null=True)
    storage_location_name = _value_name()

    class Meta:
        db_table = "purchase_allocation_part"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="purch_part_org_id"),
            models.UniqueConstraint(
                fields=["organization", "allocation", "ordinal"], name="purch_part_ordinal"
            ),
            models.CheckConstraint(
                condition=models.Q(ordinal__gte=1, ordinal__lte=MAX_PARTS, share__gt=0),
                name="purch_part_share",
            ),
            *(
                models.CheckConstraint(
                    condition=models.Q(**{f"{field}_id__isnull": True, f"{field}_name": ""})
                    | (models.Q(**{f"{field}_id__isnull": False}) & non_blank(f"{field}_name")),
                    name=f"purch_part_{field}",
                )
                for field in ("category", "cost_center", "project", "location")
            ),
            *(
                models.CheckConstraint(
                    condition=models.Q(**{f"{field}_id__isnull": True})
                    | non_blank(f"{field}_name"),
                    name=f"purch_part_{field}",
                )
                for field in ("vehicle", "asset", "storage_location")
            ),
        ]

    def __str__(self):
        return f"PurchaseAllocationPart {self.allocation_id}/{self.ordinal}"
