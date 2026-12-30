"""What an asset's status means for its scheduled checks (SPEC EQC-12 to EQC-14, issue #841).

The status is the one on the shared asset record, whoever changed it: Equipment maintenance or
Inventory. Nothing is stored about it with the checks. What is exempt, and what a retirement ends, is
worked out from the asset's own history each time, so no command that changes a status has to know
about checks.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise

from cya.maintenance import assets

PAUSED = frozenset({"OUT_OF_SERVICE", "PERMANENTLY_ISSUED"})
CLOSED = frozenset({"RETIRED", "WRITTEN_OFF"})
SPAN = timedelta(days=2)


@dataclass(frozen=True)
class Pause:
    """A time in which the asset owed no scheduled check, with one status.

    ``began_at`` is when the asset was last taken out of service: earlier than ``recorded_at`` when
    it was already paused, for example out of service and then permanently issued.
    """

    id: str
    status: str
    recorded_at: datetime
    ended_at: datetime | None
    began_at: datetime

    def covers(self, instant):
        return self.recorded_at <= instant and (self.ended_at is None or instant < self.ended_at)


def pauses(changes):
    """The asset's pauses, from its history (``assets.status_history``), in order."""
    found, began_at = [], None
    for change, after in pairwise((*changes, None)):
        if change.status in PAUSED:
            # A retirement in between does not put it in service.
            began_at = began_at or change.recorded_at
            found.append(
                Pause(
                    change.id,
                    change.status,
                    change.recorded_at,
                    after and after.recorded_at,
                    began_at,
                )
            )
        elif change.status not in CLOSED:
            began_at = None
    return tuple(found)


def paused_at(changes, instant):
    return next((pause for pause in pauses(changes) if pause.covers(instant)), None)


def closed_at(changes, due_at, at=None):
    """When a retirement ended a check that is due at ``due_at``, or None (EQC-13).

    One that was due before the retirement is ended by it for good. One that falls between the
    retirement and the restoration is not owed. A later one is owed again after the restoration.
    ``at``: only what was recorded by then counts.
    """
    start = None
    for change in changes:
        if at is not None and change.recorded_at > at:
            break
        if change.status in CLOSED:
            start = start or change.recorded_at
        elif start is not None:
            if due_at < change.recorded_at:
                return start
            start = None
    return start


def earliest(moments):
    """{asset id: the earliest of its moments} of (asset id, moment) pairs."""
    found = {}
    for asset_id, moment in moments:
        asset_id = str(asset_id)
        found[asset_id] = min(moment, found.get(asset_id, moment))
    return found


def shared_starts(since):
    """{start: asset ids}: few starts for many assets, each at or before the moment of its assets.

    ``since`` is {asset id: moment}. A query needs a condition for each start, so several assets
    share one. The spans back from the latest moment double: an asset is read at most twice as far
    back as it needs, or two days, whatever another asset needs.
    """
    found = defaultdict(list)
    latest = max(since.values(), default=None)
    for asset_id, moment in since.items():
        span = SPAN if moment < latest else timedelta(0)
        while latest - span > moment:
            span *= 2
        found[latest - span].append(asset_id)
    return dict(found)


def histories(organization_id, since):
    """{asset id: the changes that decide about due times, and moments, from its ``since`` on} (NFR-6).

    ``since`` is {asset id: moment}.
    """
    return assets.status_histories(organization_id, shared_starts(since))


def history(organization_id, asset_id, since):
    return histories(organization_id, {str(asset_id): since}).get(str(asset_id), ())


def paused_until(organization_id, asset_id, before):
    """The last moment up to ``before`` at which the asset was paused, or None if it never was."""
    return assets.status_until(organization_id, asset_id, PAUSED, before)
