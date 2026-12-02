"""Agency database names (SPEC 9.0.0 TEN-4).

A name is never free text: it is "cyaa" followed by the agency id as 32 lowercase hexadecimal
characters, so it contains no "_" or "%" (MariaDB wildcards in database-level grants, TEN-10).
Every name is checked against this exact pattern before it is used.
"""

import re
import uuid

PATTERN = re.compile(r"cyaa[0-9a-f]{32}")


class InvalidDatabaseName(ValueError):
    pass


def database_name(agency_id):
    """The database name for an agency id (a UUID or its string form)."""
    return "cyaa" + uuid.UUID(str(agency_id)).hex


def matching(agency_id, name):
    """Return name if it is exactly the TEN-4 name of agency_id; raise otherwise."""
    if checked(name) != database_name(agency_id):
        raise InvalidDatabaseName("database name does not belong to this agency")
    return name


def checked(name):
    """Return name if it matches the pattern exactly; raise otherwise."""
    if not isinstance(name, str) or not PATTERN.fullmatch(name):
        raise InvalidDatabaseName("agency database name does not match the required pattern")
    return name
