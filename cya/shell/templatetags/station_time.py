"""Render aware instants in station time (issue #235 C1, owner decision 2026-11-19).

An organization works in one time zone, so a time is shown without a zone name or offset. The
one exception is the hour a fall-back transition repeats: there the same wall time names two
instants, so it carries the zone abbreviation ("01:30 EDT", then "01:30 EST").
"""

from datetime import UTC, datetime

from django import template
from django.utils import timezone

register = template.Library()


def repeated_wall_time(local):
    """True when this local time occurs twice (the repeated hour of a fall-back transition)."""
    return local.replace(fold=1 - local.fold).utcoffset() != local.utcoffset()


# The forms a page may show (#484): a full date and time, with seconds, the time alone, or the
# weekday and time. Each one marks the repeated hour.
PATTERNS = {
    "minutes": "%Y-%m-%d %H:%M",
    "seconds": "%Y-%m-%d %H:%M:%S",
    "time": "%H:%M",
    "weekday": "%a %H:%M",
}


def local_strftime(local, pattern):
    """A local datetime in the given pattern, with the zone abbreviation in a repeated hour."""
    if repeated_wall_time(local):
        pattern += " %Z"
    return local.strftime(pattern)


def station_strftime(value, pattern):
    """An aware instant in the active station zone, for text built in Python (#484)."""
    if not isinstance(value, datetime) or timezone.is_naive(value):
        return ""
    return local_strftime(value.astimezone(timezone.get_current_timezone()), pattern)


@register.filter
def station_time(value, precision="minutes"):
    """Format an aware instant in the active station zone, without Django's fold suppression."""
    return station_strftime(value, PATTERNS[precision])


@register.filter
def utc_iso(value):
    """An aware instant as ISO 8601 in UTC, for a machine-readable attribute (TIME-6, #477).

    Django renders an aware datetime, and anything a date filter formats, in the active zone, so
    `|date:'c'` would carry the agency's offset. This always gives UTC.
    """
    if not isinstance(value, datetime) or timezone.is_naive(value):
        return ""
    return value.astimezone(UTC).isoformat()
