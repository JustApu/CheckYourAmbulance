"""The instant of a local time on a daylight-saving day (TIME-3), for every module's schedules.

Pure: no persistence and no Django.
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo


def resolve_local(day, wall_time, zone):
    """Resolve first fold occurrence or the exact end of a gap, returning UTC.

    PEP 495 permits constructing imaginary times. Round trips detect them;
    their two offsets bracket the forward transition. Binary search locates
    its first valid microsecond, rather than shifting 02:30 to 03:30.
    """
    local = datetime.combine(day, wall_time)
    tz = ZoneInfo(zone)
    candidates = sorted(local.replace(tzinfo=tz, fold=f).astimezone(UTC) for f in (0, 1))
    valid = [c for c in candidates if c.astimezone(tz).replace(tzinfo=None) == local]
    if valid:
        return valid[0]
    low, high = candidates
    while high - low > timedelta(microseconds=1):
        middle = low + (high - low) // 2
        if middle.astimezone(tz).replace(tzinfo=None) >= local:
            high = middle
        else:
            low = middle
    return high
