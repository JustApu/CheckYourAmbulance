"""What a maintenance record is about: a vehicle or an asset (SPEC 19.0.0 §11.1, AC-58(3)).

A module's own route or job names its scope as one of the constants below, never a form or filter
value. A shared service checks the permission in the scope's module first and then looks only among
that scope's records, so the other module's record is the same as an unknown id.
"""

from dataclasses import dataclass

from cya.authorization.backend import canonical_id
from cya.maintenance.assets import asset_subjects
from cya.maintenance.vehicles import vehicles
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE

_KINDS = {VEHICLE_MAINTENANCE: "vehicle", EQUIPMENT_MAINTENANCE: "asset"}


@dataclass(frozen=True)
class SubjectScope:
    """The immutable module and subject kind a shared maintenance service may read."""

    module: str
    kind: str

    def __post_init__(self):
        if _KINDS.get(self.module) != self.kind:
            raise ValueError("unsupported maintenance subject scope")

    @property
    def column(self):
        """The column of a rule, a work record or a draft that names the subject."""
        return f"{self.kind}_id"

    @property
    def not_found(self):
        return f"{self.kind.upper()}_NOT_FOUND"

    @property
    def has_readings(self):
        """Only vehicles have an odometer and engine hours (MRL-2)."""
        return self.kind == "vehicle"

    @property
    def key(self):
        """What a request's digest says, so that a repeat is never answered across modules."""
        return [self.module, self.kind]

    def of(self, row):
        """The id of the subject a rule, a work record or a draft names."""
        return str(getattr(row, self.column))

    def only(self, rows, path=""):
        """These rows, without those of the other kind. ``path`` leads to the subject's row."""
        return rows.filter(**{f"{path}{self.column}__isnull": False})

    def subjects(self, organization_id, subject_ids=None, **options):
        """The agency's own subjects by name, all or these; for reading, without their rows held.

        Each has ``pk``, ``display_name`` and ``active``; ``active_only`` leaves out the others.
        """
        read = vehicles if self.kind == "vehicle" else asset_subjects
        return read(organization_id, subject_ids, **options)

    def hold(self, organization_id, subject_ids):
        """{id: subject} of the agency's own subjects among these, with their rows held.

        Rows are taken in the order of their ids. An inactive subject is found too: its rules can
        be ended and its past work recorded.
        """
        held = self.subjects(organization_id, subject_ids, lock=True)
        return {str(row.pk): row for row in held}


VEHICLE_SCOPE = SubjectScope(VEHICLE_MAINTENANCE, "vehicle")
ASSET_SCOPE = SubjectScope(EQUIPMENT_MAINTENANCE, "asset")


def named_subject(vehicle_id, asset_id):
    """(scope, id) for a command that names a vehicle or an asset: the keyword is the scope."""
    if (vehicle_id is None) == (asset_id is None):
        raise ValueError("name one vehicle or one asset")
    if asset_id is not None:
        return ASSET_SCOPE, str(canonical_id(asset_id))
    return VEHICLE_SCOPE, str(canonical_id(vehicle_id))


def scope_for_module(module):
    """Return the subject scope selected by a trusted module-owned route or job."""
    if module == VEHICLE_MAINTENANCE:
        return VEHICLE_SCOPE
    if module == EQUIPMENT_MAINTENANCE:
        return ASSET_SCOPE
    raise ValueError("unsupported maintenance module")
