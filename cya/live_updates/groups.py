"""Channel-layer group names, scoped to the agency (SPEC 9.0.0 TEN-3, issue #363).

Agency databases are separate, so the same organization, vehicle or session identifier can exist
in two agencies (a database copied to start a new agency keeps every identifier). Every group
name therefore carries the agency, and a hint or row message reaches only sockets of the agency
that committed it. Names are a digest so they stay inside the channel layer's 100-character
limit and its character set.
"""

import hashlib


def _name(kind, agency_id, *parts):
    digest = hashlib.blake2b(
        "|".join((kind, str(agency_id), *(str(part) for part in parts))).encode("ascii"),
        digest_size=20,
    ).hexdigest()
    return f"{kind}.{digest}"


def vehicle_group(agency_id, organization_id, vehicle_id):
    return _name("vehicle", agency_id, organization_id, vehicle_id)


def asset_group(agency_id, organization_id, asset_id):
    """A separate identifier-only group for one equipment asset."""
    return _name("asset", agency_id, organization_id, asset_id)


def session_group(agency_id, organization_id, session_id):
    return _name("session", agency_id, organization_id, session_id)


def view_as_group(access_id):
    """Every connection bound to one view-as access (TEN-15): closed together when it ends."""
    return _name("viewas", access_id)
