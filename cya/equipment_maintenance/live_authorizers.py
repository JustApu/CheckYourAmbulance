"""Equipment-check live socket authorization for an asset subject (SPEC MAZ-4, #840)."""


def asset(user, organization_id, asset_id):
    """Whether this current user may see equipment checks for this agency's asset.

    Retired assets remain readable. The page is not a maintenance-detail route, so the built-in
    Equipment maintenance ``view`` group is not required when the user has ``check_equipment``.
    """
    from cya.maintenance import assets
    from cya.maintenance.check_gate import equipment_checks_open
    from cya.maintenance.check_policy import check_access

    if (
        not user.active
        or str(user.organization_id) != str(organization_id)
        or not equipment_checks_open()
        or not check_access(user).may("see_equipment_checks")
    ):
        return False
    return bool(assets.asset_subjects(str(organization_id), [str(asset_id)]))
