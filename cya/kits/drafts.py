"""The working draft and history of a kit definition (SPEC 23.4.0 CHK-2a to CHK-2c, KDEF-2)."""

from cya.checklists.drafts import LEFT_OUT, History, active_items
from cya.kits.models import (
    KitDefinitionDraftDiscard,
    KitDefinitionItem,
    KitDefinitionPublication,
    KitDefinitionVersion,
)

KIT_DEFINITIONS = History(
    versions=KitDefinitionVersion,
    owner="definition",
    publications=KitDefinitionPublication,
    discards=KitDefinitionDraftDiscard,
    link="version",
)

CONTENT_SPEC_FIELDS = (
    "item_id",
    "display_order",
    "kind",
    "instructions",
    "expected_quantity",
    "unit",
    "allowed_outcomes",
    "expiration_tracked",
    "measurement_rules",
)


def version_contents(version):
    """A version's contents as save_kit_definition_draft takes them, in display order."""
    if version is None:
        return []
    rows = []
    for row in KitDefinitionItem.objects.filter(version=version).order_by("display_order", "id"):
        spec = {name: getattr(row, name) for name in CONTENT_SPEC_FIELDS}
        spec["item_id"] = str(spec["item_id"])
        spec["allowed_outcomes"] = list(spec["allowed_outcomes"])
        rows.append(spec)
    return rows


def restorable(organization_id, version):
    """(contents, notes) of a revision as a restore would save them: inactive items left out."""
    source = version_contents(version)
    usable = active_items(organization_id, [s["item_id"] for s in source])
    return (
        [s for s in source if s["item_id"] in usable],
        [(LEFT_OUT, s["item_id"]) for s in source if s["item_id"] not in usable],
    )
