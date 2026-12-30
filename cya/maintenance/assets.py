"""Core-facing operations over the shared asset-record hook (SPEC 19.0.0 §11.7, #811).

This module keeps Equipment maintenance independent from Inventory's models. The owning module
registers the persistence and command hooks, which enforce the permissions appropriate to each
operation.
"""

from cya.routing.registries import registered_hooks


def _hook(name):
    hooks = registered_hooks("ASSET_RECORDS")
    try:
        return hooks[name]
    except KeyError:
        raise RuntimeError(f"asset-record hook is unavailable: {name}") from None


def asset_contexts(user, asset_ids):
    return _hook("contexts")(user, asset_ids)


def asset_subjects(organization_id, asset_ids=None, *, active_only=False, lock=False):
    """The agency's own assets, or those among these, for a caller that checked its permission."""
    return _hook("subjects")(organization_id, asset_ids, active_only=active_only, lock=lock)


def recorded_place(organization_id, asset_id):
    """Where the asset's record says it is, as the place columns of a check (EQC-10).

    For a record only: a page that shows it hides what the person may not see (EQA-4).
    """
    return _hook("recorded_place")(organization_id, asset_id)


class TooManyStatusChanges(RuntimeError):
    """More changes of status than may be read at once; an answer without some could be wrong."""


def status_histories(organization_id, starts):
    """{asset id: [(id, recorded_at, status, reason)] in order}, for the assets that have any.

    ``starts`` is {moment: asset ids}. Each history starts where the asset was last in service at or
    before its moment.
    """
    found = _hook("status_histories")(organization_id, starts)
    if found is None:
        raise TooManyStatusChanges("too many changes of status to calculate what is owed")
    return found


def status_history(organization_id, asset_id, since):
    return status_histories(organization_id, {since: [str(asset_id)]}).get(str(asset_id), ())


def status_page(organization_id, asset_id, *, offset, limit):
    """(offset, total, at most ``limit`` of them, the newest first); the offset is kept in the list."""
    return _hook("status_page")(organization_id, asset_id, offset, limit)


def status_until(organization_id, asset_id, statuses, before):
    """The last moment up to ``before`` at which the asset had one of these statuses, or None."""
    return _hook("status_until")(organization_id, asset_id, statuses, before)


def asset_options(user, *, active_only=True, limit=100, offset=0):
    return _hook("options")(user, active_only=active_only, limit=limit, offset=offset)


def custody_contexts(user, asset_ids):
    return _hook("custody_contexts")(user, asset_ids)


def place_history(user, asset_id):
    return _hook("place_history")(user, asset_id)


def recorded_places(user, places):
    """{key: name} of the places that records have: (asset id, kind, location, vehicle, name)."""
    return _hook("recorded_places")(user, places)


def places_at(user, moments, *, limit):
    """{key: the name of the asset's place then} for {key: (asset id, instant)}.

    None when more than ``limit`` changes of the assets would have to be read.
    """
    return _hook("places_at")(user, moments, limit=limit)


def check_place_labels(user, asset_id, checks):
    """Names of places saved with checks, limited by the shared asset-place policy."""
    return _hook("check_place_labels")(user, asset_id, checks)


def inventory_add_options(user):
    return _hook("inventory_add_options")(user)


def equipment_place_options(user):
    return _hook("equipment_place_options")(user)


def duplicate_serial_in_model(organization_id, *, serial_number, make, model_name, exclude_id=None):
    return _hook("duplicate_serial_in_model")(
        organization_id,
        serial_number=serial_number,
        make=make,
        model_name=model_name,
        exclude_id=exclude_id,
    )


def create_equipment_asset(*, values, confirm_duplicate=False, **context):
    return _hook("create")(values=values, confirm_duplicate=confirm_duplicate, **context)


def update_equipment_asset(*, asset_id, revision, values, confirm_duplicate=False, **context):
    return _hook("update")(
        asset_id=asset_id,
        revision=revision,
        values=values,
        confirm_duplicate=confirm_duplicate,
        **context,
    )


def move_equipment_asset(
    *,
    asset_id,
    revision,
    place_kind,
    location_id=None,
    vehicle_id=None,
    place_name=None,
    note="",
    **context,
):
    return _hook("move")(
        asset_id=asset_id,
        revision=revision,
        place_kind=place_kind,
        location_id=location_id,
        vehicle_id=vehicle_id,
        place_name=place_name,
        note=note,
        **context,
    )


def set_equipment_asset_status(*, asset_id, revision, status, reason, **context):
    return _hook("set_status")(
        asset_id=asset_id, revision=revision, status=status, reason=reason, **context
    )


def retire_equipment_asset(*, asset_id, revision, reason, **context):
    return _hook("retire")(asset_id=asset_id, revision=revision, reason=reason, **context)


def restore_equipment_asset(*, asset_id, revision, reason="", **context):
    return _hook("restore")(asset_id=asset_id, revision=revision, reason=reason, **context)


def add_asset_to_inventory(
    *, asset_id, revision, item_id, home_location_id, variant_id=None, condition_id=None, **context
):
    return _hook("add_to_inventory")(
        asset_id=asset_id,
        revision=revision,
        item_id=item_id,
        home_location_id=home_location_id,
        variant_id=variant_id,
        condition_id=condition_id,
        **context,
    )
