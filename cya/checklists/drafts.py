"""One working draft for each checklist and kit definition (SPEC 23.4.0 CHK-2a to CHK-2c, KDEF-2).

Revisions are never changed or removed. The working draft is the newest revision while it is
neither published nor discarded; every other unpublished revision is history. An edit starts from
the working draft, or from the baseline when there is none: the newest publication by effective
instant, which is the newest scheduled version if there is one, otherwise the version in force.

`History` names one kind's tables; CHECKLISTS is here and cya.kits.drafts holds the one for kit
definitions. Commands call these functions after they locked the owner row.
"""

from dataclasses import dataclass

from cya.authorization.backend import canonical_id
from cya.checklists.models import (
    ChecklistDraftDiscard,
    ChecklistItemDef,
    ChecklistPublication,
    ChecklistVersion,
)
from cya.checklists.validation import ChecklistValidationError, validate_definition

UNSET = object()  # base_version_id was not given: only the revision number is compared

SPEC_FIELDS = (
    "item_id",
    "display_order",
    "kind",
    "instructions",
    "expected_quantity",
    "unit",
    "allowed_outcomes",
    "expiration_tracked",
    "measurement_rules",
    "compartment_id",
    "system_id",
    "kit_id",
)

# What a restore does with content that can no longer be used (CHK-2b).
LEFT_OUT = "LEFT_OUT"
NOT_PLACED = "NOT_PLACED"
KIT_LEFT_OUT = "KIT_LEFT_OUT"


@dataclass(frozen=True)
class History:
    """The version, publication and discard tables of one kind of versioned list."""

    versions: type
    owner: str  # the version's reference to what it is a version of
    publications: type
    discards: type
    link: str  # the publication's and the discard's reference to the version

    def of(self, owner):
        return self.versions.objects.filter(**{self.owner: owner})

    def newest(self, owner):
        return self.of(owner).order_by("-revision").first()

    def is_published(self, version):
        return self.publications.objects.filter(**{self.link: version}).exists()

    def is_discarded(self, version):
        return self.discards.objects.filter(**{self.link: version}).exists()

    def working_draft(self, owner):
        """The one revision that can be edited further and published, or None (CHK-2a)."""
        newest = self.newest(owner)
        if newest is None or self.is_published(newest) or self.is_discarded(newest):
            return None
        return newest

    def baseline(self, owner):
        """The newest scheduled version, otherwise the version in force, or None (CHK-2c)."""
        publication = (
            self.publications.objects.filter(**{f"{self.link}__{self.owner}": owner})
            .select_related(self.link)
            .order_by("-effective_at", f"-{self.link}__revision")
            .first()
        )
        return getattr(publication, self.link) if publication else None

    def start(self, owner):
        """The version the next edit starts from, or None for an empty list."""
        return self.working_draft(owner) or self.baseline(owner)

    def base(self, owner):
        """(newest revision number, id of the start version or None): changes with every save
        and discard, so an edit, restore or preview made from an older list is refused."""
        newest, start = self.newest(owner), self.start(owner)
        return (newest.revision if newest else 0, str(start.pk) if start else None)

    def require_start(self, owner, base_version_id, error, what):
        """Refuse when the list an edit started from is no longer the one to start from."""
        if base_version_id is not UNSET and self.base(owner)[1] != base_version_id:
            raise error(f"the {what} was changed since this edit started; reload it and try again")

    def require_working_draft(self, owner, version, error):
        """Only the working draft can be published or discarded."""
        if self.is_discarded(version):
            raise error("this draft was discarded; restore it first")
        draft = self.working_draft(owner)
        if draft is None or draft.pk != version.pk:
            raise error(
                f"revision {version.revision} is an earlier save, not the working draft; "
                "restore it first"
            )


CHECKLISTS = History(
    versions=ChecklistVersion,
    owner="template",
    publications=ChecklistPublication,
    discards=ChecklistDraftDiscard,
    link="checklist_version",
)


def base_version(value, error):
    """A given base_version_id, checked: a canonical id, None for an empty list, or UNSET."""
    if value is UNSET or value is None:
        return value
    try:
        return canonical_id(value)
    except (TypeError, ValueError):
        raise error("base_version_id must be a canonical UUID or null") from None


def version_specs(version):
    """A version's item definitions as save_template_draft takes them, in display order."""
    specs = []
    if version is None:
        return specs
    for definition in ChecklistItemDef.objects.filter(checklist_version=version).order_by(
        "display_order", "id"
    ):
        spec = {name: getattr(definition, name) for name in SPEC_FIELDS}
        for name in ("item_id", "compartment_id", "system_id", "kit_id"):
            spec[name] = str(spec[name]) if spec[name] is not None else None
        spec["allowed_outcomes"] = list(spec["allowed_outcomes"])
        specs.append(spec)
    return specs


def placement_specs(version):
    """A version's placed kit definitions as save_template_draft takes them, in order."""
    from cya.kits.placements import placements_of

    if version is None:
        return []
    return [
        {"definition_id": str(p.definition_id), "display_order": p.display_order}
        for p in placements_of(version.pk)
    ]


def active_items(organization_id, item_ids):
    from cya.checklists.models import Item

    return {
        str(pk)
        for pk in Item.objects.filter(
            organization_id=organization_id, pk__in=item_ids, active=True
        ).values_list("pk", flat=True)
    }


def restorable(organization_id, template, version):
    """(item specs, placements, notes) of a revision, as a restore would save them (CHK-2b).

    Each note is (what happens, item or kit definition id). An inactive item or kit definition is
    left out. An item whose place can no longer be used (a retired position, or a kit that is
    inactive or was moved away) becomes Not placed; a legacy shared template has no Not placed
    items, so there it is left out.
    """
    from cya.kits.models import KitDefinition

    owner = str(template.vehicle_id) if template.vehicle_id else None
    source = version_specs(version)
    usable = active_items(organization_id, [s["item_id"] for s in source])
    specs, notes = [], []
    for spec in source:
        if spec["item_id"] not in usable:
            notes.append((LEFT_OUT, spec["item_id"]))
            continue
        placed = spec["compartment_id"] or spec["system_id"]
        if placed:
            try:
                validate_definition(organization_id, spec, vehicle_id=owner)
            except ChecklistValidationError:
                if owner is None:
                    notes.append((LEFT_OUT, spec["item_id"]))
                    continue
                spec = {**spec, "compartment_id": None, "system_id": None, "kit_id": None}
                notes.append((NOT_PLACED, spec["item_id"]))
        specs.append(spec)
    placements = placement_specs(version)
    active = {
        str(pk)
        for pk in KitDefinition.objects.filter(
            organization_id=organization_id,
            pk__in=[p["definition_id"] for p in placements],
            active=True,
        ).values_list("pk", flat=True)
    }
    notes += [
        (KIT_LEFT_OUT, p["definition_id"]) for p in placements if p["definition_id"] not in active
    ]
    return specs, [p for p in placements if p["definition_id"] in active], notes


def restore_token(version, base, content):
    """What a restore preview showed: the source, the list it was compared with, the result.

    The restore is refused when this differs at the confirmation (CHK-2b).
    """
    from cya.authorization.persistence import digest

    return digest({"version": str(version.pk), "base": list(base), "content": content})
