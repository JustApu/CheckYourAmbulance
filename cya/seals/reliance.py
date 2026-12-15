"""Whether an intact seal may be relied on under the current designation (SPEC SEAL-10, CAB-7;
issue #608 review).

A seal covers its contents only if it was applied while the kit or cabinet was continuously
designated sealable up to now. When the designation is removed and later restored, a seal applied
before the restore is no longer relied on: its contents need a fresh full inspection and reseal.
Otherwise turning the designation off and on would bring back an old seal, and with it skip the
audit that was withdrawn when the designation was removed (KAUD-4).

The current designation starts at:
- for a kit: the latest kit_seal_designation row when it is sealable (rows alternate, so it
  starts the current sealable run);
- for a cabinet: the earliest effective_at of the unbroken run of sealable, unretired revisions
  ending at the slot's current revision (a revision that only renames or reorders the slot
  keeps the run going).

A seal is relied on when its qualifying instant (paper performance time, else recorded time) is
at or after that start. These reads are batched and bounded like kit_sealable.
"""

from cya.checklists.models import Compartment
from cya.kits.models import KitSealDesignation
from cya.kits.sealable import LOOKUP_LIMIT

MAX_REVISIONS = 20000  # compartment revisions read per call


def _qualifying(seal):
    return getattr(seal, "performed_at", None) or seal.recorded_at


def kit_designation_starts(organization_id, kit_ids, at):
    """{kit id: start of its current sealable designation at `at`}; unsealed kits are absent."""
    ids = sorted({str(k) for k in kit_ids})
    if len(ids) > LOOKUP_LIMIT:
        raise ValueError(f"at most {LOOKUP_LIMIT} kit instances per lookup")
    if not ids:
        return {}
    latest = {}
    for row in (
        KitSealDesignation.objects.filter(
            organization_id=organization_id, kit_id__in=ids, recorded_at__lte=at
        )
        .order_by("kit_id", "-sequence")
        .values("kit_id", "sealable", "effective_at")
    ):
        latest.setdefault(str(row["kit_id"]), row)
    return {k: row["effective_at"] for k, row in latest.items() if row["sealable"]}


def compartment_designation_starts(organization_id, vehicle_ids, at, slot_ids=None):
    """{(vehicle id, slot id): start of the current sealable run at `at`}; slots that are not
    currently sealable (or are retired) are absent."""
    vehicles = sorted({str(v) for v in vehicle_ids})
    if len(vehicles) > LOOKUP_LIMIT:
        raise ValueError(f"at most {LOOKUP_LIMIT} vehicles per lookup")
    if not vehicles:
        return {}
    rows = Compartment.objects.filter(
        organization_id=organization_id, vehicle_id__in=vehicles, effective_at__lte=at
    )
    if slot_ids is not None:
        rows = rows.filter(stable_slot_id__in=sorted({str(s) for s in slot_ids}))
    rows = list(
        rows.order_by("vehicle_id", "stable_slot_id", "-effective_at", "-revision").values(
            "vehicle_id", "stable_slot_id", "effective_at", "sealable", "retired"
        )[: MAX_REVISIONS + 1]
    )
    if len(rows) > MAX_REVISIONS:
        raise ValueError("compartment history exceeds its supported size")
    starts, closed = {}, set()
    for row in rows:  # newest revision of each slot first
        key = (str(row["vehicle_id"]), str(row["stable_slot_id"]))
        if key in closed:
            continue
        if row["sealable"] and not row["retired"]:
            starts[key] = row["effective_at"]  # extends the run back to this revision
        else:
            closed.add(key)
    return starts


def relied_on(seal, start):
    """Whether this intact seal may be relied on, given its subject's designation start."""
    return seal is not None and start is not None and _qualifying(seal) >= start


def seal_relied_on(organization_id, seal, at):
    """relied_on for one seal event's own subject, judged at `at`."""
    if seal is None:
        return False
    if seal.kit_id is not None:
        start = kit_designation_starts(organization_id, [seal.kit_id], at).get(str(seal.kit_id))
    else:
        key = (str(seal.vehicle_id), str(seal.compartment_slot_id))
        start = compartment_designation_starts(
            organization_id, [seal.vehicle_id], at, slot_ids=[seal.compartment_slot_id]
        ).get(key)
    return relied_on(seal, start)
