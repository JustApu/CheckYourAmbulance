"""Explicit maintenance module and subject scopes used by shared read and alert services.

The Vehicle maintenance issue currently supplies vehicle subjects. Equipment maintenance extends
the mapping when its asset rule and work records are added. Callers select a module from a trusted
route/job, never from a filter value.
"""

from dataclasses import dataclass

from cya.routing.modules import VEHICLE_MAINTENANCE


@dataclass(frozen=True)
class SubjectScope:
    """The immutable module and subject kind a shared maintenance service may read."""

    module: str
    kind: str

    def __post_init__(self):
        if self.module == VEHICLE_MAINTENANCE and self.kind == "vehicle":
            return
        raise ValueError("unsupported maintenance subject scope")


VEHICLE_SCOPE = SubjectScope(VEHICLE_MAINTENANCE, "vehicle")


def scope_for_module(module):
    """Return the subject scope selected by a trusted module-owned route or job."""
    if module == VEHICLE_MAINTENANCE:
        return VEHICLE_SCOPE
    raise ValueError("unsupported maintenance module")
