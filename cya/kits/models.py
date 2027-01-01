"""Append-only kit assignment history (SPEC 4.2, TIME-1a, 18; OQ-54).

kit_assignment_event records where a kit instance was and whether it was active, one event at
a time per kit. It is the source for every as-of question about which kit instances a vehicle
had (obligation generation reads it, never the mutable kit_instance row), so the answer for a
past instant cannot change. kit_instance's vehicle, compartment and active flag are only a
projection of the latest event, updated by the same command (cya.kits.commands).

An assignment takes effect at the instant it is recorded and is never backdated (migration 0002
refuses effective_at before recorded_at). Writers go through cya.kits.commands; the reader is
cya.kits.history. kit_movement (SPEC 18.0.0 KMV-2) extends an event with a storage place and a
note; it never changes the event.
"""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.checklists.models import (
    KINDS,
    ChecklistVersion,
    Compartment,
    Item,
    KitInstance,
    Vehicle,
    non_blank,
    organization_fk,
)
from cya.operations.models import Evidence


class KitAssignmentEvent(Evidence):
    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kit = models.ForeignKey(KitInstance, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveBigIntegerField()
    prior_event = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="+"
    )
    # Where the kit is while active; both null once it is deactivated (not on any vehicle).
    vehicle = models.ForeignKey(Vehicle, null=True, on_delete=models.PROTECT, related_name="+")
    compartment = models.ForeignKey(
        Compartment, null=True, on_delete=models.PROTECT, related_name="+"
    )
    active = models.BooleanField()
    effective_at = models.DateTimeField()

    class Meta:
        db_table = "kit_assignment_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitassign_org_id"),
            models.UniqueConstraint(fields=["kit", "sequence"], name="kitassign_sequence"),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="kitassign_seq_min"),
            models.CheckConstraint(
                condition=models.Q(active__in=[True, False]), name="kitassign_active_bool"
            ),
            models.CheckConstraint(
                condition=models.Q(prior_event__isnull=False) | models.Q(sequence=1),
                name="kitassign_first",
            ),
            # Never backdated: an assignment takes effect when recorded, or later.
            models.CheckConstraint(
                condition=models.Q(effective_at__gte=models.F("recorded_at")),
                name="kitassign_not_retroactive",
            ),
            # An active kit is in a compartment slot of a vehicle; a compartment implies a vehicle.
            models.CheckConstraint(
                condition=(
                    models.Q(active=True, vehicle__isnull=True, compartment__isnull=True)
                    | models.Q(active=True, vehicle__isnull=False, compartment__isnull=False)
                    | models.Q(active=False, vehicle__isnull=True, compartment__isnull=True)
                ),
                name="kitassign_placement",
            ),
        ]

    def __str__(self):
        return f"KitAssignmentEvent {self.pk}"


class KitSealDesignation(Evidence):
    """Append-only history of whether a kit instance is sealed (SPEC 10.1 SEAL-1, issue #131).

    Kept apart from kit_assignment_event, which drives obligation generation: designating a kit
    sealed changes nothing about where it is or which checks it owes. A designation takes
    effect when recorded (effective_at = recorded_at). The latest row recorded by an instant is
    the kit's designation then; a kit with no row is not sealed.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kit = models.ForeignKey(KitInstance, on_delete=models.PROTECT, related_name="+")
    sequence = models.PositiveBigIntegerField()
    prior_designation = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="+"
    )
    sealable = models.BooleanField()
    effective_at = models.DateTimeField()

    class Meta:
        db_table = "kit_seal_designation"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitsealdes_org_id"),
            models.UniqueConstraint(fields=["kit", "sequence"], name="kitsealdes_sequence"),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="kitsealdes_seq_min"),
            models.CheckConstraint(
                condition=models.Q(sealable__in=[True, False]), name="kitsealdes_sealable_bool"
            ),
            models.CheckConstraint(
                condition=models.Q(prior_designation__isnull=False) | models.Q(sequence=1),
                name="kitsealdes_first",
            ),
            models.CheckConstraint(
                condition=models.Q(effective_at=models.F("recorded_at")),
                name="kitsealdes_effective_when_recorded",
            ),
        ]

    def __str__(self):
        return f"KitSealDesignation {self.pk}"


MAX_STORAGE_PLACE = 200
MAX_MOVEMENT_NOTE = 500


class KitMovement(Evidence):
    """Where a kit not on a vehicle is stored, and why it moved (SPEC 18.0.0 KMV-2, issue #607).

    One row extends one kit_assignment_event, written by the same command, when the move names
    a storage place or a note. It never changes the event, so obligation generation, which reads
    only kit_assignment_event (TIME-1a), is unaffected. A storage place is allowed only on an
    event with no vehicle (migration 0004 refuses otherwise). The kit's current storage place is
    the one on its latest event; none there means no place is named. A kit's contents are never
    Inventory stock (KMV-1): nothing here touches the Inventory module.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    event = models.OneToOneField(
        KitAssignmentEvent, on_delete=models.PROTECT, related_name="movement"
    )
    kit = models.ForeignKey(KitInstance, on_delete=models.PROTECT, related_name="+")
    storage_place = models.CharField(max_length=MAX_STORAGE_PLACE, null=True)  # noqa: DJ001
    note = models.CharField(max_length=MAX_MOVEMENT_NOTE, null=True)  # noqa: DJ001

    class Meta:
        db_table = "kit_movement"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitmove_org_id"),
            models.CheckConstraint(
                condition=models.Q(storage_place__isnull=True) | non_blank("storage_place"),
                name="kitmove_place_nonblank",
            ),
            models.CheckConstraint(
                condition=models.Q(note__isnull=True) | non_blank("note"),
                name="kitmove_note_nonblank",
            ),
            models.CheckConstraint(
                condition=models.Q(storage_place__isnull=False) | models.Q(note__isnull=False),
                name="kitmove_says_something",
            ),
        ]

    def __str__(self):
        return f"KitMovement {self.pk}"


# --- kit definitions (SPEC 4.6 KDEF-1 to KDEF-8, issue #129) ---------------------------------

# A kit holds items only (KDEF-5); a vehicle reading is never a kit content.
KIT_KINDS = tuple(kind for kind in KINDS if kind != "VEHICLE_READING")
MAX_KEY = 100


class KitDefinition(models.Model):
    """A kit type: what a complete kit contains, versioned (KDEF-1, KDEF-2).

    The key is the stable, administrator-maintained name files use (SPEC 4.7 IMP-1). Label and
    active flag change through audited commands; the contents live only in versions. Each
    definition has its own presence item (KDEF-12).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    key = models.CharField(max_length=MAX_KEY)
    label = models.CharField(max_length=200)
    active = models.BooleanField(default=True)
    # The item a kit presence check counts (SPEC 2.0.0 KDEF-12): created with the definition,
    # never changed, never kit content. Its organization-pair key and immutability are migration
    # 0010's; db_constraint=False so the reverse migration can drop its index.
    presence_item = models.OneToOneField(
        Item, on_delete=models.PROTECT, related_name="+", db_constraint=False
    )

    class Meta:
        db_table = "kit_definition"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitdef_org_id"),
            models.UniqueConstraint(fields=["organization", "key"], name="kitdef_org_key"),
            models.CheckConstraint(
                condition=models.Q(active__in=[True, False]), name="kitdef_bool"
            ),
            models.CheckConstraint(condition=non_blank("label"), name="kitdef_label"),
            models.CheckConstraint(
                condition=models.Q(key__regex=r"^[a-z0-9][a-z0-9._-]*$"), name="kitdef_key_format"
            ),
        ]

    def __str__(self):
        return f"KitDefinition {self.pk}"


class KitDefinitionVersion(models.Model):
    """One revision of a kit definition's contents. Published iff a publication names it."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    created_at = models.DateTimeField()
    # Who saved it (SPEC 23.4.0 CHK-2a); null only for a revision published before that was kept.
    saved_by = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "kit_definition_version"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitdefver_org_id"),
            models.UniqueConstraint(fields=["definition", "revision"], name="kitdefver_revision"),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="kitdefver_revision_min"
            ),
        ]

    def __str__(self):
        return f"KitDefinitionVersion {self.pk}"


class KitDefinitionItem(models.Model):
    """One content entry of a kit definition version (KDEF-1); frozen once published."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    version = models.ForeignKey(KitDefinitionVersion, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="+")
    display_order = models.PositiveIntegerField()
    instructions = models.CharField(max_length=4000, blank=True)
    kind = models.CharField(max_length=30)
    expected_quantity = models.PositiveIntegerField(null=True)
    unit = models.CharField(max_length=40, null=True)  # noqa: DJ001
    allowed_outcomes = models.JSONField()
    expiration_tracked = models.BooleanField(default=False)
    # Limits, step and choices of a measurement (SPEC 4.4 MSL-1, MSL-2); null when it has none.
    measurement_rules = models.JSONField(null=True)

    class Meta:
        db_table = "kit_definition_item"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitdefitem_org_id"),
            models.UniqueConstraint(fields=["version", "item"], name="kitdefitem_version_item"),
            # Target of requirement_version's composite key: a row cannot name another item.
            models.UniqueConstraint(fields=["id", "item"], name="kitdefitem_id_item"),
            models.CheckConstraint(condition=models.Q(kind__in=KIT_KINDS), name="kitdefitem_kind"),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="QUANTITY", expected_quantity__isnull=False)
                    | (~models.Q(kind="QUANTITY") & models.Q(expected_quantity__isnull=True))
                ),
                name="kitdefitem_quantity_by_kind",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="MEASUREMENT", unit__isnull=False)
                    | (~models.Q(kind="MEASUREMENT") & models.Q(unit__isnull=True))
                ),
                name="kitdefitem_unit_by_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(measurement_rules__isnull=True) | models.Q(kind="MEASUREMENT"),
                name="kitdefitem_measurement_rules_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(expiration_tracked__in=[True, False]),
                name="kitdefitem_expiration_bool",
            ),
        ]

    def __str__(self):
        return f"KitDefinitionItem {self.pk}"


class KitDefinitionPublication(Evidence):
    """Append-only publication of one kit definition version (KDEF-2, CHK-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    version = models.OneToOneField(KitDefinitionVersion, on_delete=models.PROTECT, related_name="+")
    effective_at = models.DateTimeField()

    class Meta:
        db_table = "kit_definition_publication"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitdefpub_org_id"),
            models.CheckConstraint(
                condition=models.Q(effective_at__gte=models.F("recorded_at")),
                name="kitdefpub_not_retroactive",
            ),
        ]

    def __str__(self):
        return f"KitDefinitionPublication {self.pk}"


class KitDefinitionDraftDiscard(Evidence):
    """Append-only: this revision was the working draft and was discarded (SPEC 23.4.0 CHK-2c).

    The revision stays in the history and can be restored, but never published (migration 0006).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    version = models.OneToOneField(KitDefinitionVersion, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "kit_definition_draft_discard"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitdefdiscard_org_id")
        ]

    def __str__(self):
        return f"KitDefinitionDraftDiscard {self.pk}"


class KitInstanceDefinition(Evidence):
    """The kit definition a kit instance has, fixed when the instance is created (KDEF-3).

    One append-only row per kit instance; kit_instance itself is not changed, so instances made
    before kit definitions (KDEF-8) simply have no row.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kit = models.OneToOneField(KitInstance, on_delete=models.PROTECT, related_name="+")
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "kit_instance_definition"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitinstdef_org_id"),
        ]

    def __str__(self):
        return f"KitInstanceDefinition {self.pk}"


class ChecklistKitPlacement(models.Model):
    """A kit definition a checklist version inspects on its schedule (SPEC 4.6 KDEF-4).

    Names no compartment and no count. Assignment history determines which physical instances
    the vehicle is expected to carry; the placement selects which definition the checklist
    inspects. Frozen with its checklist version once published (migration 0007).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    checklist_version = models.ForeignKey(
        ChecklistVersion, on_delete=models.PROTECT, related_name="+"
    )
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT, related_name="+")
    display_order = models.PositiveIntegerField()

    class Meta:
        db_table = "checklist_kit_placement"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitplace_org_id"),
            models.UniqueConstraint(
                fields=["checklist_version", "definition"], name="kitplace_version_definition"
            ),
        ]

    def __str__(self):
        return f"ChecklistKitPlacement {self.pk}"


# The largest count the column stores on every supported database; a storage range, not a
# product limit (SPEC 2.0.0 KDEF-9 sets only r >= 1).
STORED_COUNT_MAX = 2_147_483_647


class VehicleKitListVersion(models.Model):
    """One revision of a vehicle's kit list (KDEF-9). Published iff a publication names it."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name="+")
    revision = models.PositiveIntegerField()
    created_at = models.DateTimeField()

    class Meta:
        db_table = "vehicle_kit_list_version"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitlistver_org_id"),
            models.UniqueConstraint(fields=["vehicle", "revision"], name="kitlistver_revision"),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="kitlistver_revision_min"
            ),
        ]

    def __str__(self):
        return f"VehicleKitListVersion {self.pk}"


class VehicleKitRequirement(models.Model):
    """One kit list line: exactly required_count instances of a definition in a slot (KDEF-9).

    The compartment is one of the vehicle's own rows and names its slot (stable_slot_id).
    Frozen with its version once published (migration 0007).
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    version = models.ForeignKey(VehicleKitListVersion, on_delete=models.PROTECT, related_name="+")
    definition = models.ForeignKey(KitDefinition, on_delete=models.PROTECT, related_name="+")
    compartment = models.ForeignKey(Compartment, on_delete=models.PROTECT, related_name="+")
    required_count = models.PositiveIntegerField()
    display_order = models.PositiveIntegerField()

    class Meta:
        db_table = "vehicle_kit_requirement"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitreq_org_id"),
            models.UniqueConstraint(
                fields=["version", "compartment", "definition"], name="kitreq_version_slot_def"
            ),
            models.CheckConstraint(
                condition=models.Q(required_count__gte=1),
                name="kitreq_required_count",
            ),
        ]

    def __str__(self):
        return f"VehicleKitRequirement {self.pk}"


class VehicleKitListPublication(Evidence):
    """Append-only publication of one vehicle kit list version (KDEF-9, CHK-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    version = models.OneToOneField(
        VehicleKitListVersion, on_delete=models.PROTECT, related_name="+"
    )
    effective_at = models.DateTimeField()

    class Meta:
        db_table = "vehicle_kit_list_publication"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitlistpub_org_id"),
            models.CheckConstraint(
                condition=models.Q(effective_at__gte=models.F("recorded_at")),
                name="kitlistpub_not_retroactive",
            ),
        ]

    def __str__(self):
        return f"VehicleKitListPublication {self.pk}"


POSITION_KINDS = ("COMPARTMENT", "SYSTEM")


class PositionKey(Evidence):
    """The organization-wide key of a compartment or vehicle-system position (SPEC 2.1.0 IMP-6).

    A position is a stable slot: every vehicle's row of it shares its stable_slot_id, and so
    shares this key. Append-only: a key is set once and never changed or removed.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kind = models.CharField(max_length=12)
    stable_slot_id = IdentityIDField()
    key = models.CharField(max_length=MAX_KEY, db_collation="ascii_bin")

    class Meta:
        db_table = "position_key"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="poskey_org_id"),
            models.UniqueConstraint(
                fields=["organization", "kind", "stable_slot_id"], name="poskey_slot"
            ),
            models.UniqueConstraint(fields=["organization", "kind", "key"], name="poskey_key"),
            models.CheckConstraint(condition=models.Q(kind__in=POSITION_KINDS), name="poskey_kind"),
            models.CheckConstraint(
                condition=models.Q(key__regex=r"^[a-z0-9][a-z0-9._-]*$"), name="poskey_format"
            ),
        ]

    def __str__(self):
        return f"PositionKey {self.pk}"


class VehiclePositionKey(Evidence):
    """A position's key on one vehicle (SPEC 5.0.0 IMP-6, CFG-2).

    Unique only within the vehicle: equal keys on two vehicles name unrelated positions. Set
    once, then never changed (append-only). The migration of SPEC 18.2 copies each vehicle's
    organization-wide key (position_key) here; position_key stays as legacy evidence.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    vehicle = models.ForeignKey(
        "cya_checklists.Vehicle", on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=12)
    stable_slot_id = IdentityIDField()
    key = models.CharField(max_length=MAX_KEY, db_collation="ascii_bin")

    class Meta:
        db_table = "vehicle_position_key"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="vposkey_org_id"),
            models.UniqueConstraint(
                fields=["vehicle", "kind", "stable_slot_id"], name="vposkey_slot"
            ),
            models.UniqueConstraint(fields=["vehicle", "kind", "key"], name="vposkey_key"),
            models.CheckConstraint(
                condition=models.Q(kind__in=POSITION_KINDS), name="vposkey_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(key__regex=r"^[a-z0-9][a-z0-9._-]*$"), name="vposkey_format"
            ),
        ]

    def __str__(self):
        return f"VehiclePositionKey {self.pk}"
