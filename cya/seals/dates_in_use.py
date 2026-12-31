"""The expiration date in use of a vehicle's items (SPEC 7.10 EXD-6; issue #880).

For each item requirement of a vehicle, and each item in each physical kit, the date in use is
the one from the latest effective check or completed seal inspection that has a date, by the time
the work was performed (LATE-5). A later one that found no unit there ends it; one whose date
could not be read, or that was Unable to Inspect, does not. A kit's items keep their dates when
the kit moves. This module only reads.

A daily checked fleet has a long history, so the newest live check of each item comes from one
seek of an index by `date_reading` and never from older checks. Only chains that were corrected
and checks copied from paper are ranked together, because their place in time is not the instant
they were recorded; both are few. The query count is fixed for up to KEYS_PER_READ items.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime

from django.db import connection
from django.db.models import Case, Exists, F, OuterRef, Q, When, Window
from django.db.models.functions import Coalesce, RowNumber

from cya.accounts.models import User
from cya.checks.judging import DATED, NO_UNITS
from cya.checks.models import CheckEvent, CheckRecord
from cya.paper.models import PaperEntryInvalidationEvent, PaperEntryPerformer
from cya.seals.models import SealInspectionItem

KEYS_PER_READ = 2000


@dataclass(frozen=True)
class DateKey:
    """One physical stock of an item: in a kit, or loose on a vehicle by its item requirement.

    requirement_id is None for a loose item before the item-requirement cutover.
    """

    vehicle_id: str
    item_id: str
    kit_id: str | None = None
    requirement_id: str | None = None


@dataclass(frozen=True)
class DateInUse:
    expires_on: date
    read_at: datetime  # when the work was performed
    reader_ids: tuple  # who read it; a paper entry's performers
    source: str  # CHECK or SEAL
    source_id: str  # the check, or the reseal event of the inspection


@dataclass(frozen=True)
class _Reading:
    rank: tuple
    expires_on: date | None  # None: no unit was there
    actor_id: str
    paper_batch_id: str | None
    source: str
    source_id: str

    @property
    def performed_at(self):
        return self.rank[0]


_COLUMNS = """n INT PATH '$.n',
 v CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PATH '$.v',
 i CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PATH '$.i',
 k CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PATH '$.k',
 r CHAR(36) CHARACTER SET ascii COLLATE ascii_bin PATH '$.r'"""
_LOOSE = """c.organization_id=%s AND c.vehicle_id=j.v AND c.item_id=j.i AND c.kit_id IS NULL
 AND (c.item_requirement_version_id IS NULL OR EXISTS (
  SELECT 1 FROM vehicle_item_requirement_version rv
  WHERE rv.id=c.item_requirement_version_id AND rv.requirement_id=j.r))"""
_IN_KIT = "c.organization_id=%s AND c.kit_id=j.k AND c.item_id=j.i"


def _seek(scope, reading):
    """The newest live check of the key with this reading that nothing corrected or invalidated."""
    return f"""(SELECT c.id FROM check_record c WHERE {scope}
 AND c.date_reading='{reading}' AND c.recorded_at<=%s
 AND c.predecessor_check_id IS NULL AND c.performed_at IS NULL
 AND NOT EXISTS (SELECT 1 FROM check_event e WHERE e.root_check_id=c.id AND e.recorded_at<=%s)
 ORDER BY c.recorded_at DESC, c.id DESC LIMIT 1)"""


def _newest_plain(organization_id, keys, scope, at):
    """{key: [check id, ...]}: at most one with a date and one that found no unit."""
    if not keys:
        return {}
    rows = [
        {"n": n, "v": k.vehicle_id, "i": k.item_id, "k": k.kit_id, "r": k.requirement_id}
        for n, k in enumerate(keys)
    ]
    sql = (
        f"SELECT j.n, {_seek(scope, DATED)}, {_seek(scope, NO_UNITS)}"
        f" FROM JSON_TABLE(%s, '$[*]' COLUMNS({_COLUMNS})) j"
    )
    seek = [organization_id, at, at]
    with connection.cursor() as cursor:
        cursor.execute(sql, [*seek, *seek, json.dumps(rows)])
        return {keys[n]: [pk for pk in found if pk] for n, *found in cursor.fetchall()}


def _in_scope(keys):
    """Rows of the keys' items on their vehicles, or in their kits wherever those were."""
    return Q(item_id__in={k.item_id for k in keys}) & (
        Q(kit_id__in={k.kit_id for k in keys if k.kit_id})
        | Q(kit_id__isnull=True, vehicle_id__in={k.vehicle_id for k in keys if not k.kit_id})
    )


def _batch_invalidated(batch, at):
    return Exists(
        PaperEntryInvalidationEvent.objects.filter(batch_id=OuterRef(batch), recorded_at__lte=at)
    )


def _newest_of_each(rows, vehicle, performed):
    """Only the newest row of each stock, so a long history is ranked by the database."""
    return rows.annotate(
        performed=performed,
        place=Case(When(kit_id__isnull=True, then=F(vehicle))),
        position=Window(
            RowNumber(),
            partition_by=[
                F("item_id"),
                F("kit_id"),
                F("place"),
                F("item_requirement_version__requirement_id"),
            ],
            order_by=[F("performed").desc(), F("recorded_at").desc(), F("pk").desc()],
        ),
    ).filter(position=1)


def _moved_in_time(organization_id, keys, at):
    """The newest effective check of each stock among corrected chains and paper entries."""
    children = CheckRecord.objects.filter(predecessor_check_id=OuterRef("pk"), recorded_at__lte=at)
    invalidated = CheckEvent.objects.filter(
        root_check_id=OuterRef("root_check_id"), event_type="INVALIDATION", recorded_at__lte=at
    )
    rows = CheckRecord.objects.filter(
        _in_scope(keys),
        ~Exists(children),
        ~Exists(invalidated),
        ~_batch_invalidated("paper_entry_batch_id", at),
        organization_id=organization_id,
        recorded_at__lte=at,
        date_reading__in=[DATED, NO_UNITS],
    )
    # Each part has its own index: a chain's replacements, and a paper entry's batch.
    parts = (
        rows.filter(predecessor_check_id__isnull=False),
        rows.filter(predecessor_check_id__isnull=True, paper_entry_batch_id__isnull=False),
    )
    return [
        row
        for part in parts
        for row in _newest_of_each(
            part, "vehicle_id", Coalesce("performed_at", "root_check__recorded_at")
        ).values_list(*_CHECK_FIELDS)
    ]


_CHECK_FIELDS = (
    "vehicle_id",
    "item_id",
    "kit_id",
    "item_requirement_version__requirement_id",
    "performed",
    "recorded_at",
    "pk",
    "observed_date",
    "actor_user_id",
    "paper_entry_batch_id",
)


def _seal_inspections(organization_id, keys, at):
    """The newest completed seal inspection of each stock that has a date or found no unit."""
    rows = SealInspectionItem.objects.filter(
        Q(item_id__in={k.item_id for k in keys})
        & (
            Q(kit_id__in={k.kit_id for k in keys if k.kit_id})
            | Q(
                kit_id__isnull=True,
                inspection__reseal__vehicle_id__in={k.vehicle_id for k in keys if not k.kit_id},
            )
        ),
        Q(expiration__isnull=False) | Q(count=0),
        ~_batch_invalidated("inspection__reseal__paper_entry_batch_id", at),
        organization_id=organization_id,
        recorded_at__lte=at,
    )
    return _newest_of_each(
        rows,
        "inspection__reseal__vehicle_id",
        Coalesce("inspection__reseal__performed_at", "recorded_at"),
    ).values_list(
        "inspection__reseal__vehicle_id",
        "item_id",
        "kit_id",
        "item_requirement_version__requirement_id",
        "performed",
        "recorded_at",
        "inspection__reseal_id",
        "expiration",
        "actor_user_id",
        "inspection__reseal__paper_entry_batch_id",
    )


def dates_in_use(organization_id, keys, *, at):
    """{DateKey: DateInUse} for the keys that have a date in use at this instant."""
    organization_id, keys = str(organization_id), sorted(set(keys), key=_order)
    result = {}
    for first in range(0, len(keys), KEYS_PER_READ):
        result.update(_read(organization_id, keys[first : first + KEYS_PER_READ], at))
    return result


def _order(key):
    return (key.vehicle_id, key.item_id, key.kit_id or "", key.requirement_id or "")


def _read(organization_id, keys, at):
    loose, in_kit = [k for k in keys if not k.kit_id], [k for k in keys if k.kit_id]
    plain = _newest_plain(organization_id, loose, _LOOSE, at) | _newest_plain(
        organization_id, in_kit, _IN_KIT, at
    )
    rows = {
        str(row[6]): row
        for row in CheckRecord.objects.filter(
            organization_id=organization_id, pk__in={pk for found in plain.values() for pk in found}
        )
        .annotate(performed=F("recorded_at"))
        .values_list(*_CHECK_FIELDS)
    }
    readings = {key: [_reading(rows[str(pk)], "CHECK") for pk in plain[key]] for key in plain}
    # A stock's rows from before its item requirement existed are this vehicle's rows without one.
    by_stock = {}
    for row, source in (
        *((row, "CHECK") for row in _moved_in_time(organization_id, keys, at)),
        *((row, "SEAL") for row in _seal_inspections(organization_id, keys, at)),
    ):
        vehicle_id, item_id, kit_id, requirement_id = (str(v) if v else None for v in row[:4])
        stock = (None if kit_id else vehicle_id, item_id, kit_id, requirement_id)
        by_stock.setdefault(stock, []).append(_reading(row, source))
    for key in keys:
        place = (None if key.kit_id else key.vehicle_id, key.item_id, key.kit_id)
        for requirement_id in {None, key.requirement_id}:
            readings.setdefault(key, []).extend(by_stock.get((*place, requirement_id), ()))
    newest = {key: max(found, key=lambda r: r.rank) for key, found in readings.items() if found}
    newest = {key: found for key, found in newest.items() if found.expires_on is not None}
    performers = _performers(organization_id, {r.paper_batch_id for r in newest.values()} - {None})
    return {
        key: DateInUse(
            expires_on=found.expires_on,
            read_at=found.performed_at,
            reader_ids=performers.get(found.paper_batch_id) or (found.actor_id,),
            source=found.source,
            source_id=found.source_id,
        )
        for key, found in newest.items()
    }


def _reading(row, source):
    performed, recorded_at, pk, expires_on, actor_id, batch_id = row[4:]
    return _Reading(
        rank=(performed, recorded_at, str(pk)),
        expires_on=expires_on,
        actor_id=str(actor_id),
        paper_batch_id=str(batch_id) if batch_id else None,
        source=source,
        source_id=str(pk),
    )


def _performers(organization_id, batch_ids):
    found = {}
    if batch_ids:
        for batch_id, performer_id in (
            PaperEntryPerformer.objects.filter(
                organization_id=organization_id, batch_id__in=batch_ids
            )
            .order_by("performer_id")
            .values_list("batch_id", "performer_id")
        ):
            found.setdefault(str(batch_id), []).append(str(performer_id))
    return {batch_id: tuple(ids) for batch_id, ids in found.items()}


def reader_names(organization_id, dates):
    """{user id: display name} of everyone who read one of these dates (EXD-5)."""
    ids = {user_id for found in dates for user_id in found.reader_ids}
    if not ids:
        return {}
    return {
        str(pk): name
        for pk, name in User.objects.filter(
            organization_id=organization_id, pk__in=ids
        ).values_list("pk", "display_name")
    }
