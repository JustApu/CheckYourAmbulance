"""The agency zone's UTC offsets under the server's rules, for page scripts to compare (TIME-6).

A browser converts times with its own copy of the time-zone rules, which may be older than the
server's (issue #482). Each page carries, for the agency's zone, the offset at instants over the
past year and the next: one about every month, and the last second before and the first second
after every change of offset the server's rules have in that span. A browser whose rules move
a change to another day, drop it or add one gets a different offset at one of them.
"""

from datetime import UTC, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAY = 86400
MONTH = 30 * DAY
SPAN = 366 * DAY


def offset_seconds(zone, epoch):
    """The zone's UTC offset in seconds at the instant `epoch` (whole seconds since 1970)."""
    return int(datetime.fromtimestamp(epoch, UTC).astimezone(zone).utcoffset().total_seconds())


def first_second_after(zone, low, high):
    """The first whole second in (low, high] whose offset differs from the offset at `low`."""
    before = offset_seconds(zone, low)
    while high - low > 1:
        middle = (low + high) // 2
        if offset_seconds(zone, middle) == before:
            low = middle
        else:
            high = middle
    return high


@lru_cache(maxsize=64)
def zone_offsets(name, day):
    """[[epoch milliseconds, offset seconds], ...] for zone `name` around the date `day`.

    None for a name the server's rules do not have; pages then say the zone is unavailable.
    """
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None
    middle = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())
    months = range(middle - SPAN, middle + SPAN + MONTH, MONTH)
    start, end = months[0], months[-1]
    instants = set(months)
    previous_at, previous = start, offset_seconds(zone, start)
    for at in range(start + DAY, end + 1, DAY):
        current = offset_seconds(zone, at)
        if current != previous:
            change = first_second_after(zone, previous_at, at)
            instants.update((change - 1, change))
        previous_at, previous = at, current
    return tuple((at * 1000, offset_seconds(zone, at)) for at in sorted(instants))


def page_zone_rules(name, today=None):
    """The JSON the base template writes for `name`, or None without a usable zone."""
    if not name:
        return None
    offsets = zone_offsets(name, today or datetime.now(UTC).date())
    if offsets is None:
        return None
    return {"zone": name, "offsets": [list(pair) for pair in offsets]}
