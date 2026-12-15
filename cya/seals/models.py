"""Immutable evidence shared by cabinet and kit seal workflows."""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.checklists.models import non_blank, organization_fk
from cya.operations.models import Evidence

SEAL_EVENT_TYPES = ["BREAK", "RESEAL", "AUDIT_REQUEST", "AUDIT_FULFILLED", "AUDIT_WITHDRAWN"]
# SPEC 18.0.0 KAUD-4 (issue #608): the only reason an audit is withdrawn, recorded as text.
WITHDRAWN_REASON = "no longer sealable"
# The worker that selects audits and withdraws those whose subject stopped being sealable.
AUDIT_SELECTION_SERVICE = "worker.kit_audit_selection"

# Audit programs, selections and exemptions (SPEC 18.0.0 KAUD-1 to KAUD-4, issue #608).
AUDIT_PROGRAM_SUBJECTS = ("KIT_DEFINITION", "CABINETS")
AUDIT_PROGRAM_MODES = ("PERIODIC", "RANDOM")
MAX_AUDIT_PERIOD_DAYS = 365
MAX_AUDIT_MIN_DAYS = 365
MAX_AUDIT_CANDIDATES = 2000
MAX_EXEMPTION_DAYS = 365
MAX_EXEMPTION_REASON = 4000


class SealEvent(Evidence):
    """One event in a kit or vehicle-compartment seal stream.

    An AUDIT_REQUEST is a person's (SEAL-7) or, naming its audit_selection, the audit-selection
    worker's (KAUD-3). AUDIT_WITHDRAWN ends a pending audit whose subject stopped being sealable
    (KAUD-4); the worker records it, naming the request in audit_request. Worker events have no
    actor user and record no roles.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    vehicle = models.ForeignKey(
        "cya_checklists.Vehicle", on_delete=models.PROTECT, related_name="+"
    )
    kit = models.ForeignKey(
        "cya_checklists.KitInstance", null=True, on_delete=models.PROTECT, related_name="+"
    )
    compartment_slot_id = IdentityIDField(null=True)
    sequence = models.PositiveBigIntegerField()
    prior_event = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="+"
    )
    audit_request = models.OneToOneField(
        "self", null=True, on_delete=models.PROTECT, related_name="+"
    )
    event_type = models.CharField(max_length=20)
    marking = models.CharField(max_length=200, null=True)  # noqa: DJ001
    expiration = models.DateField(null=True)
    no_expiration = models.BooleanField(default=False)
    reason = models.TextField(null=True)  # noqa: DJ001
    # SPEC 8.0.0 LATE-7 (issue #9 Part B4): a record copied from an outage paper form names its
    # batch and repeats the batch's performance instant; its qualifying instant is
    # COALESCE(performed_at, recorded_at). Both are null for a live record.
    paper_entry_batch = models.ForeignKey(
        "cya_paper.PaperEntryBatch",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
        db_constraint=False,  # organization-pair key in migration 0010
    )
    performed_at = models.DateTimeField(null=True)
    audit_selection = models.ForeignKey(
        "KitAuditSelection", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "seal_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="seal_event_org_id"),
            models.UniqueConstraint(fields=["kit", "sequence"], name="seal_event_kit_seq"),
            models.UniqueConstraint(
                fields=["vehicle", "compartment_slot_id", "sequence"], name="seal_event_slot_seq"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kit__isnull=False, compartment_slot_id__isnull=True)
                    | models.Q(kit__isnull=True, compartment_slot_id__isnull=False)
                ),
                name="seal_event_subject",
            ),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="seal_event_seq_min"),
            models.CheckConstraint(
                condition=models.Q(no_expiration__in=[True, False]), name="seal_event_exp_bool"
            ),
            models.CheckConstraint(
                condition=models.Q(prior_event__isnull=False) | models.Q(sequence=1),
                name="seal_event_first",
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=SEAL_EVENT_TYPES),
                name="seal_event_type",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        event_type__in=["AUDIT_FULFILLED", "AUDIT_WITHDRAWN"],
                        audit_request__isnull=False,
                    )
                    | (
                        ~models.Q(event_type__in=["AUDIT_FULFILLED", "AUDIT_WITHDRAWN"])
                        & models.Q(audit_request__isnull=True)
                    )
                ),
                name="seal_event_audit_ref",
            ),
            # Only an audit request can name a selection (KAUD-3).
            models.CheckConstraint(
                condition=models.Q(audit_selection__isnull=True)
                | models.Q(event_type="AUDIT_REQUEST"),
                name="seal_event_selection_ref",
            ),
            # The worker, and only the worker, writes selected requests and withdrawals. Each
            # side states its null test: a SQL CHECK passes on NULL.
            models.CheckConstraint(
                condition=(
                    models.Q(actor_user__isnull=True)
                    & (
                        models.Q(event_type="AUDIT_WITHDRAWN")
                        | models.Q(event_type="AUDIT_REQUEST", audit_selection__isnull=False)
                    )
                )
                | (
                    models.Q(actor_user__isnull=False)
                    & ~models.Q(event_type="AUDIT_WITHDRAWN")
                    & (
                        ~models.Q(event_type="AUDIT_REQUEST")
                        | models.Q(audit_selection__isnull=True)
                    )
                ),
                name="seal_event_actor_shape",
            ),
            models.CheckConstraint(
                condition=~models.Q(event_type="AUDIT_WITHDRAWN")
                | models.Q(reason=WITHDRAWN_REASON),
                name="seal_event_withdrawn_reason",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(event_type="BREAK")
                    | (models.Q(reason__isnull=False) & non_blank("reason"))
                ),
                name="seal_event_break_reason",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(event_type="RESEAL")
                    | (
                        models.Q(marking__isnull=False)
                        & non_blank("marking")
                        & (
                            models.Q(expiration__isnull=False, no_expiration=False)
                            | models.Q(expiration__isnull=True, no_expiration=True)
                        )
                    )
                ),
                name="seal_event_reseal_marking",
            ),
        ]


class SealSubstitution(Evidence):
    """An intact-seal attestation relying on a specific reseal event."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    vehicle = models.ForeignKey(
        "cya_checklists.Vehicle", on_delete=models.PROTECT, related_name="+"
    )
    seal_event = models.ForeignKey(SealEvent, on_delete=models.PROTECT, related_name="+")
    entered_marking = models.CharField(max_length=200)
    intact_attestation = models.BooleanField()
    # SPEC 8.0.0 LATE-7 (issue #9 Part B4): a record copied from an outage paper form names its
    # batch and repeats the batch's performance instant; its qualifying instant is
    # COALESCE(performed_at, recorded_at). Both are null for a live record.
    paper_entry_batch = models.ForeignKey(
        "cya_paper.PaperEntryBatch",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
        db_constraint=False,  # organization-pair key in migration 0010
    )
    performed_at = models.DateTimeField(null=True)

    class Meta:
        db_table = "seal_substitution"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealsub_org_id"),
            models.CheckConstraint(
                condition=models.Q(intact_attestation=True), name="sealsub_attest"
            ),
            models.CheckConstraint(condition=non_blank("entered_marking"), name="sealsub_marking"),
        ]


class SealSubstitutionObligation(Evidence):
    """A substitution's explicit link to one obligation; never a fabricated check."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    substitution = models.ForeignKey(SealSubstitution, on_delete=models.PROTECT, related_name="+")
    obligation = models.ForeignKey(
        "cya_obligations.Obligation", on_delete=models.PROTECT, related_name="+"
    )
    item = models.ForeignKey("cya_checklists.Item", on_delete=models.PROTECT, related_name="+")
    kit_key = IdentityIDField()
    ordinal = models.PositiveIntegerField()
    shared_rule = models.ForeignKey(
        "cya_obligations.SharedSatisfactionRule",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    conditional_rule = models.ForeignKey(
        "cya_conditions.ConditionalRule", null=True, on_delete=models.PROTECT, related_name="+"
    )
    late_eligible = models.BooleanField(default=False)

    class Meta:
        db_table = "seal_substitution_obligation"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealsublink_org_id"),
            models.UniqueConstraint(fields=["substitution", "obligation"], name="sealsublink_pair"),
            models.UniqueConstraint(
                fields=["substitution", "item", "kit_key", "ordinal"], name="sealsublink_ordinal"
            ),
            models.CheckConstraint(
                condition=models.Q(ordinal=0, shared_rule__isnull=True)
                | models.Q(ordinal__gt=0, shared_rule__isnull=False),
                name="sealsublink_shared_shape",
            ),
            models.CheckConstraint(
                condition=models.Q(late_eligible__in=[True, False]), name="sealsublink_late_bool"
            ),
        ]


class SealInspection(Evidence):
    """A full inspection used for a reseal; results are retained per physical item."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    reseal = models.OneToOneField(SealEvent, on_delete=models.PROTECT, related_name="+")
    break_event = models.ForeignKey(
        SealEvent, null=True, on_delete=models.PROTECT, related_name="+"
    )
    start_receipt = models.ForeignKey(
        "cya_core.CommandReceipt", null=True, on_delete=models.PROTECT, related_name="+"
    )
    fresh_entry_attestation = models.BooleanField()
    written_marking_attestation = models.BooleanField()

    class Meta:
        db_table = "seal_inspection"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealinspect_org_id"),
            models.CheckConstraint(
                condition=models.Q(fresh_entry_attestation=True, written_marking_attestation=True),
                name="sealinspect_attest",
            ),
        ]


class SealInspectionItem(Evidence):
    """A fresh observation for one covered item and its physical kit, if any."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inspection = models.ForeignKey(SealInspection, on_delete=models.PROTECT, related_name="+")
    item = models.ForeignKey("cya_checklists.Item", on_delete=models.PROTECT, related_name="+")
    kit = models.ForeignKey(
        "cya_checklists.KitInstance", null=True, on_delete=models.PROTECT, related_name="+"
    )
    # A non-null key makes the no-kit case unique in MariaDB as well.
    instance_key = IdentityIDField()
    item_def = models.ForeignKey(
        "cya_checklists.ChecklistItemDef", null=True, on_delete=models.PROTECT, related_name="+"
    )
    kit_definition_item = models.ForeignKey(
        "cya_kits.KitDefinitionItem", null=True, on_delete=models.PROTECT, related_name="+"
    )
    # SPEC 6.0.0 CHK-11: the item requirement version of a loose item's row; it scopes the
    # links like a check's (cya_seals 0008).
    item_requirement_version = models.ForeignKey(
        "cya_checklists.VehicleItemRequirementVersion",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    outcome = models.CharField(max_length=20)
    count = models.PositiveIntegerField(null=True)
    expiration = models.DateField(null=True)
    measurement_value = models.DecimalField(max_digits=30, decimal_places=10, null=True)
    measurement_unit = models.CharField(max_length=40, null=True)  # noqa: DJ001

    class Meta:
        db_table = "seal_inspection_item"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealinspectitem_org_id"),
            models.UniqueConstraint(
                fields=["inspection", "item", "instance_key"], name="sealinspectitem_scope"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(item_def__isnull=False, kit_definition_item__isnull=True)
                    | models.Q(
                        item_def__isnull=True,
                        kit_definition_item__isnull=False,
                        kit__isnull=False,
                    )
                ),
                name="sealinspectitem_source",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=["PASSED", "FAILED", "NOT_APPLICABLE"]),
                name="sealinspectitem_outcome",
            ),
        ]


class SealInspectionKitCount(Evidence):
    """The freshly counted kit-list line certified when a cabinet is sealed."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inspection = models.ForeignKey(SealInspection, on_delete=models.PROTECT, related_name="+")
    kit_requirement = models.ForeignKey(
        "cya_kits.VehicleKitRequirement", on_delete=models.PROTECT, related_name="+"
    )
    check_record = models.ForeignKey(
        "cya_checks.CheckRecord", null=True, on_delete=models.PROTECT, related_name="+"
    )
    count = models.PositiveIntegerField()

    class Meta:
        db_table = "seal_inspection_kit_count"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealkitcount_org_id"),
            models.UniqueConstraint(
                fields=["inspection", "kit_requirement"], name="sealkitcount_line"
            ),
        ]


class SealInspectionKitInstance(Evidence):
    """An instance and assignment included in a certified kit count."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kit_count = models.ForeignKey(
        SealInspectionKitCount, on_delete=models.PROTECT, related_name="+"
    )
    kit = models.ForeignKey(
        "cya_checklists.KitInstance", on_delete=models.PROTECT, related_name="+"
    )
    assignment = models.ForeignKey(
        "cya_kits.KitAssignmentEvent", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "seal_inspection_kit_instance"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealkitinst_org_id"),
            models.UniqueConstraint(fields=["kit_count", "kit"], name="sealkitinst_count_kit"),
        ]


class SealInspectionKitPresence(Evidence):
    """A fresh, individually attributed count of one assigned physical kit during reseal."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inspection = models.ForeignKey(SealInspection, on_delete=models.PROTECT, related_name="+")
    kit = models.ForeignKey(
        "cya_checklists.KitInstance", on_delete=models.PROTECT, related_name="+"
    )
    assignment = models.ForeignKey(
        "cya_kits.KitAssignmentEvent",
        on_delete=models.PROTECT,
        related_name="+",
        db_constraint=False,
    )
    item = models.ForeignKey("cya_checklists.Item", on_delete=models.PROTECT, related_name="+")
    check_record = models.ForeignKey(
        "cya_checks.CheckRecord",
        on_delete=models.PROTECT,
        related_name="+",
        db_constraint=False,
    )
    count = models.PositiveIntegerField()

    class Meta:
        db_table = "seal_inspection_kit_presence"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealkitpresence_org_id"),
            models.UniqueConstraint(fields=["inspection", "kit"], name="sealkitpresence_kit"),
            models.CheckConstraint(
                condition=models.Q(count__in=[0, 1]), name="sealkitpresence_count"
            ),
        ]


class SealInspectionKitVerification(Evidence):
    """A nested kit's own seal substitution used during a cabinet inspection (OQ-65)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inspection = models.ForeignKey(SealInspection, on_delete=models.PROTECT, related_name="+")
    kit = models.ForeignKey(
        "cya_checklists.KitInstance", on_delete=models.PROTECT, related_name="+"
    )
    substitution = models.ForeignKey(SealSubstitution, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "seal_inspection_kit_verification"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealkitverify_org_id"),
            models.UniqueConstraint(
                fields=["inspection", "kit"], name="sealkitverify_inspection_kit"
            ),
        ]


class SealInspectionObligation(Evidence):
    """A freshly inspected item's explicit link to an obligation."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    inspection_item = models.ForeignKey(
        SealInspectionItem, on_delete=models.PROTECT, related_name="+"
    )
    obligation = models.ForeignKey(
        "cya_obligations.Obligation", on_delete=models.PROTECT, related_name="+"
    )
    ordinal = models.PositiveIntegerField()
    shared_rule = models.ForeignKey(
        "cya_obligations.SharedSatisfactionRule",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    late_eligible = models.BooleanField(default=False)

    class Meta:
        db_table = "seal_inspection_obligation"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="sealinspob_org_id"),
            models.UniqueConstraint(
                fields=["inspection_item", "obligation"], name="sealinspob_pair"
            ),
            models.UniqueConstraint(
                fields=["inspection_item", "ordinal"], name="sealinspob_ordinal"
            ),
            models.CheckConstraint(
                condition=models.Q(ordinal=0, shared_rule__isnull=True)
                | models.Q(ordinal__gt=0, shared_rule__isnull=False),
                name="sealinspob_shared_shape",
            ),
            models.CheckConstraint(
                condition=models.Q(late_eligible__in=[True, False]), name="sealinspob_late_bool"
            ),
        ]


class KitAuditProgram(Evidence):
    """One revision of a scheduled or random audit program (SPEC 18.0.0 KAUD-1, KAUD-2).

    Revisions of one program share program_id and are numbered from 1 without gaps; the subject
    (a kit definition, or the sealable cabinets) is fixed by revision 1. A change appends a
    revision; ending a program appends one with active false, and an ended program takes no
    further revision. Periods are counted from revision 1's recorded_at.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    program_id = IdentityIDField()
    revision = models.PositiveIntegerField()
    subject = models.CharField(max_length=20)
    kit_definition = models.ForeignKey(
        "cya_kits.KitDefinition", null=True, on_delete=models.PROTECT, related_name="+"
    )
    mode = models.CharField(max_length=10)
    period_days = models.PositiveSmallIntegerField()
    select_count = models.PositiveIntegerField(null=True)
    select_percent = models.PositiveSmallIntegerField(null=True)
    min_days = models.PositiveSmallIntegerField(null=True)
    active = models.BooleanField()

    class Meta:
        db_table = "kit_audit_program"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitauditprog_org_id"),
            models.UniqueConstraint(fields=["program_id", "revision"], name="kitauditprog_rev"),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="kitauditprog_rev_min"
            ),
            models.CheckConstraint(
                condition=models.Q(subject="KIT_DEFINITION", kit_definition__isnull=False)
                | models.Q(subject="CABINETS", kit_definition__isnull=True),
                name="kitauditprog_subject",
            ),
            models.CheckConstraint(
                condition=models.Q(mode__in=AUDIT_PROGRAM_MODES), name="kitauditprog_mode"
            ),
            models.CheckConstraint(
                condition=models.Q(period_days__gte=1, period_days__lte=MAX_AUDIT_PERIOD_DAYS),
                name="kitauditprog_period",
            ),
            models.CheckConstraint(
                condition=models.Q(mode="PERIODIC", select_count__isnull=True)
                & models.Q(select_percent__isnull=True)
                | models.Q(mode="RANDOM", select_count__isnull=False, select_percent__isnull=True)
                | models.Q(mode="RANDOM", select_count__isnull=True, select_percent__isnull=False),
                name="kitauditprog_amount",
            ),
            models.CheckConstraint(
                condition=models.Q(select_count__isnull=True)
                | models.Q(select_count__gte=1, select_count__lte=MAX_AUDIT_CANDIDATES),
                name="kitauditprog_count",
            ),
            models.CheckConstraint(
                condition=models.Q(select_percent__isnull=True)
                | models.Q(select_percent__gte=1, select_percent__lte=100),
                name="kitauditprog_percent",
            ),
            models.CheckConstraint(
                condition=models.Q(min_days__isnull=True)
                | models.Q(min_days__gte=1, min_days__lte=MAX_AUDIT_MIN_DAYS),
                name="kitauditprog_min_days",
            ),
            models.CheckConstraint(
                condition=models.Q(active__in=[True, False]), name="kitauditprog_active"
            ),
        ]

    def __str__(self):
        return f"KitAuditProgram {self.pk}"


class KitAuditExemption(Evidence):
    """A kit or cabinet left out of automatic audits until ends_at, with a reason (KAUD-4).

    In force while recorded_at <= now < ends_at; it ends at its time and is never edited.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    kit = models.ForeignKey(
        "cya_checklists.KitInstance", null=True, on_delete=models.PROTECT, related_name="+"
    )
    vehicle = models.ForeignKey(
        "cya_checklists.Vehicle", null=True, on_delete=models.PROTECT, related_name="+"
    )
    compartment_slot_id = IdentityIDField(null=True)
    reason = models.TextField()
    ends_at = models.DateTimeField()

    class Meta:
        db_table = "kit_audit_exemption"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitauditexempt_org_id"),
            models.CheckConstraint(
                condition=models.Q(
                    kit__isnull=False, vehicle__isnull=True, compartment_slot_id__isnull=True
                )
                | models.Q(
                    kit__isnull=True, vehicle__isnull=False, compartment_slot_id__isnull=False
                ),
                name="kitauditexempt_subject",
            ),
            models.CheckConstraint(condition=non_blank("reason"), name="kitauditexempt_reason"),
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("recorded_at")),
                name="kitauditexempt_ends",
            ),
        ]

    def __str__(self):
        return f"KitAuditExemption {self.pk}"


class KitAuditSelection(models.Model):
    """One program period's selection, written once by the worker (KAUD-2, KAUD-3).

    candidates lists every candidate with its weight in days, as
    {"subject": "kit" | "slot", "id", "vehicle_id", "weight_days"}; selected lists the chosen
    subject ids. seed is the random input; the choice can be re-derived from it (see
    cya.seals.audit_selection.choose). The receipt is the worker's, so there is no actor user.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    program_revision = models.ForeignKey(
        KitAuditProgram, on_delete=models.PROTECT, related_name="+"
    )
    program_id = IdentityIDField()
    period_index = models.PositiveIntegerField()
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    seed = models.CharField(max_length=64)
    candidates = models.JSONField()
    selected = models.JSONField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField()
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "kit_audit_selection"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="kitauditsel_org_id"),
            models.UniqueConstraint(
                fields=["program_id", "period_index"], name="kitauditsel_period"
            ),
            models.CheckConstraint(
                condition=models.Q(actor_user__isnull=True), name="kitauditsel_worker"
            ),
            models.CheckConstraint(
                condition=models.Q(seed__regex=r"^[0-9a-f]{32}$"), name="kitauditsel_seed"
            ),
            models.CheckConstraint(
                condition=models.Q(period_end__gt=models.F("period_start")),
                name="kitauditsel_period_order",
            ),
        ]

    def __str__(self):
        return f"KitAuditSelection {self.pk}"
