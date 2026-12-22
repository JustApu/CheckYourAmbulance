"""Map an inspection item to equivalent catalog items (SPEC 10.16 INT-1, INT-2; issue #610).

An inspection item (SPEC 4, ``cya_checklists.Item``) may be mapped to one or more catalog items,
each as a whole item or as one of its variants. Each change appends one revision to the series of
that inspection item, catalog item and variant (``inspection_item_catalog_map``); the latest
revision is current, and the item is mapped there while it is ``MAPPED``. Nothing is substituted
automatically (CAT-3): a mapping only names what a later restocking panel may offer (INT-3).

The feature exists only while the agency has both Inventory and Ambulance checks (INT-1, §3.3a):
the commands are marked BOTH, so run_command refuses them otherwise, and the policy action is
denied before roles are considered. Mapping needs the Administrator role (§3.3, INT-2 [P]) and
catalog management at the agency root (IAZ-2). Both are checked under the agency lock that the
command's authorization takes, so concurrent changes to one series are serialized; the database
repeats the revision, effect, stock and attribution rules (migration 0040).
"""

from collections import namedtuple

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.authorization.policy import permitted
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import CatalogItem, CatalogVariant, InspectionItemCatalogMap
from cya.routing.modules import BOTH
from cya.vehicle_checks.facade import inspection_items

COMMAND_TYPE = "INSPECTION_ITEM_CATALOG_MAP_SET"
TARGET_TYPE = "INSPECTION_ITEM_CATALOG_MAP"
ACTION = "map_inspection_item_catalog_items"
MAPPED, UNMAPPED = "MAPPED", "UNMAPPED"

Mapping = namedtuple("Mapping", "map_id catalog_item catalog_variant revision recorded_at")


def _require_permission(actor, organization_id):
    """§3.3 row "Map an inspection item to equivalent catalog items": the Administrator role
    (INT-2 [P]; the module gate of §3.3a is part of permitted) and catalog management at the
    agency root (IAZ-2)."""
    if not permitted(ACTION, str(actor.user.pk), actor.roles):
        raise CommandDenied(actor)
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=organization_id, role_ids=roles)
    if not resolve_access(
        role_ids=roles, permission="catalog", location_path=(None,), entries=entries
    ).allowed:
        raise CommandDenied(actor)


def may_map(user):
    """Whether ``user`` may map items now: for pages, which every command checks again."""
    if not user.active or not user.organization.active:
        return False
    from cya.shell.navigation import roles_for

    if not permitted(ACTION, str(user.pk), tuple(roles_for(user))):
        return False
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission="catalog", location_path=(None,), entries=entries
    ).allowed


def _expected(value):
    """The caller's latest revision of the series (0 for none), or None for no check."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CommandRefused("INVALID_REVISION")
    return value


def _latest(organization_id, inspection_item_id, catalog_item_id, variant_key):
    return (
        InspectionItemCatalogMap.objects.filter(
            organization_id=organization_id,
            inspection_item_id=inspection_item_id,
            catalog_item_id=catalog_item_id,
            variant_key=variant_key,
        )
        .order_by("-revision")
        .first()
    )


def _set(effect, inspection_item_id, catalog_item_id, variant_id, expected_revision, context):
    organization_id = context["organization_id"]
    canonical_id(context["actor_id"])
    for value in (inspection_item_id, catalog_item_id):
        canonical_id(value)
    if variant_id is not None:
        canonical_id(variant_id)
    variant_key = str(variant_id) if variant_id is not None else ""
    request = {
        "inspection_item_id": str(inspection_item_id),
        "catalog_item_id": str(catalog_item_id),
        "variant_id": variant_key or None,
        "effect": effect,
        "expected_revision": expected_revision,
    }

    def prepare(actor):
        # Who may act is decided before anything about the records is revealed.
        _require_permission(actor, organization_id)
        expected = _expected(expected_revision)
        # The agency row is locked by the authorization (cya.inventory.commands.authorizer), so
        # every change to a series runs one at a time; the rows read below are current.
        if not inspection_items(organization_id).filter(pk=inspection_item_id).exists():
            raise CommandRefused("ITEM_NOT_FOUND")
        item = (
            CatalogItem.objects.select_for_update()
            .filter(organization_id=organization_id, pk=catalog_item_id)
            .first()
        )
        if item is None:
            raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
        variant = None
        if variant_id is not None:
            variant = (
                CatalogVariant.objects.select_for_update()
                .filter(organization_id=organization_id, item_id=item.pk, pk=variant_id)
                .first()
            )
            if variant is None:
                raise CommandRefused("VARIANT_NOT_FOUND")
        current = _latest(organization_id, inspection_item_id, item.pk, variant_key)
        current_revision = current.revision if current else 0
        if expected is not None and expected != current_revision:
            raise CommandRefused("STALE")
        current_effect = current.effect if current else UNMAPPED
        if effect == MAPPED:
            # Only consumable stock can restock a vehicle: the linked withdrawal (MOV-4) takes
            # consumables only; returnable stock is assigned (PROP-5) and individual items are
            # property, so neither can be a restocking target (issue #610 review).
            if item.kind != "INVENTORY" or item.tracking_mode != "CONSUMABLE":
                raise CommandRefused("NOT_STOCKED")
            # A new mapping names an active catalog item and variant; one made before its
            # target was deactivated can still be removed (issue #610 review).
            if not item.active:
                raise CommandRefused("ITEM_INACTIVE")
            if variant is not None and not variant.active:
                raise CommandRefused("VARIANT_INACTIVE")
            if current_effect == MAPPED:
                raise CommandRefused("ALREADY_MAPPED")
        elif current_effect != MAPPED:
            raise CommandRefused("NOT_MAPPED")
        revision = current_revision + 1
        map_id = new_id()
        before = {
            "inspection_item_id": str(inspection_item_id),
            "catalog_item_id": str(item.pk),
            "variant_id": variant_key or None,
            "effect": current_effect,
            "revision": current_revision,
        }
        after = {**before, "effect": effect, "revision": revision}

        def apply(receipt, current_actor):
            InspectionItemCatalogMap.objects.create(
                id=map_id,
                organization_id=organization_id,
                inspection_item_id=inspection_item_id,
                catalog_item=item,
                catalog_variant=variant,
                variant_key=variant_key,
                effect=effect,
                revision=revision,
                prior_map=current,
                command=receipt,
                actor_user=current_actor.user,
                actor_roles_at_time=list(current_actor.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current_actor.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"code": COMMAND_TYPE, "map_id": map_id, **after},
            apply=apply,
            target_type=TARGET_TYPE,
            target_id=map_id,
            prior_snapshot={"schema_version": 1, "values": before},
            new_snapshot={"schema_version": 1, "values": after},
        )

    # SPEC §3.3a, INT-1: refused unless the agency has both modules.
    prepare.cya_module = BOTH
    return run_command(
        organization_id=organization_id,
        operation_id=context["operation_id"],
        command_type=COMMAND_TYPE,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(organization_id, context["actor_id"]),
        prepare=prepare,
    )


def map_item(
    *, inspection_item_id, catalog_item_id, variant_id=None, expected_revision=None, **context
):
    """Map the inspection item to the catalog item, or to one variant of it (INT-2).

    ``expected_revision`` is the series' latest revision the caller saw (0 for none); a
    different one is refused as STALE. Refusals: ITEM_NOT_FOUND, CATALOG_ITEM_NOT_FOUND,
    VARIANT_NOT_FOUND, NOT_STOCKED, ITEM_INACTIVE, VARIANT_INACTIVE, ALREADY_MAPPED, STALE,
    INVALID_REVISION.
    """
    return _set(MAPPED, inspection_item_id, catalog_item_id, variant_id, expected_revision, context)


def unmap_item(
    *, inspection_item_id, catalog_item_id, variant_id=None, expected_revision=None, **context
):
    """End a current mapping; the series keeps its history. Refusals as map_item, with
    NOT_MAPPED instead of NOT_STOCKED, ITEM_INACTIVE, VARIANT_INACTIVE and ALREADY_MAPPED."""
    return _set(
        UNMAPPED, inspection_item_id, catalog_item_id, variant_id, expected_revision, context
    )


def _latest_rows(organization_id, inspection_item_id):
    latest = {}
    rows = (
        InspectionItemCatalogMap.objects.filter(
            organization_id=organization_id, inspection_item_id=inspection_item_id
        )
        .select_related("catalog_item", "catalog_variant")
        .order_by("catalog_item_id", "variant_key", "revision")
    )
    for row in rows:
        latest[(row.catalog_item_id, row.variant_key)] = row
    return latest.values()


def current_mappings(organization_id, inspection_item_id):
    """The inspection item's current mappings, by catalog item name, then variant.

    Each is a Mapping whose ``catalog_variant`` is None for the whole item. A reader of another
    agency's item finds none: every row is filtered by the agency.
    """
    found = [
        Mapping(str(row.pk), row.catalog_item, row.catalog_variant, row.revision, row.recorded_at)
        for row in _latest_rows(organization_id, inspection_item_id)
        if row.effect == MAPPED
    ]
    return sorted(
        found,
        key=lambda m: (
            m.catalog_item.name.casefold(),
            m.catalog_item.internal_id,
            m.catalog_variant.internal_id if m.catalog_variant else "",
        ),
    )


def restocking_mappings(organization_id, inspection_item_id):
    """The current mappings a withdrawal can restock from: those whose catalog item is still
    active consumable inventory and whose variant, if it names one, is still active (issue #610
    review). A catalog item's tracking mode may change while it has no stock, and an item or
    variant may be deactivated, so a mapping made earlier can later name returnable stock,
    property or an inactive target; the restocking panel, the linked-withdrawal start and the
    link check all leave it out."""
    return [
        mapping
        for mapping in current_mappings(organization_id, inspection_item_id)
        if mapping.catalog_item.kind == "INVENTORY"
        and mapping.catalog_item.tracking_mode == "CONSUMABLE"
        and mapping.catalog_item.active
        and (mapping.catalog_variant is None or mapping.catalog_variant.active)
    ]


def series_revisions(organization_id, inspection_item_id):
    """The latest revision of each series of the inspection item, keyed by (catalog item id,
    variant key): what a page sends back as ``expected_revision``."""
    return {
        (str(row.catalog_item_id), row.variant_key): row.revision
        for row in _latest_rows(organization_id, inspection_item_id)
    }


def history(organization_id, inspection_item_id, limit=100):
    """The inspection item's mapping changes, newest first."""
    return list(
        InspectionItemCatalogMap.objects.filter(
            organization_id=organization_id, inspection_item_id=inspection_item_id
        )
        .select_related("catalog_item", "catalog_variant", "actor_user")
        .order_by("-recorded_at", "-revision")[:limit]
    )
