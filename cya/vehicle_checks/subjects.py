"""Subject identity shared by vehicle and equipment checks (SPEC §11.12 EQC-1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from django.db import models

SubjectKind = Literal["vehicle", "asset"]


@dataclass(frozen=True, slots=True)
class CheckSubject:
    """A canonical, immutable reference to exactly one checkable subject.

    The kind is supplied by a trusted route or job. Forms must never use a user-provided kind
    to choose a subject, and constructing this value does not authorize access to its record.
    """

    kind: SubjectKind
    id: str

    def __post_init__(self):
        if self.kind not in ("vehicle", "asset"):
            raise ValueError("unsupported check subject kind")
        if not isinstance(self.id, str):
            raise ValueError("check subject id must be a canonical UUID")
        try:
            parsed = UUID(self.id)
        except (ValueError, AttributeError) as exc:
            raise ValueError("check subject id must be a canonical UUID") from exc
        if str(parsed) != self.id:
            raise ValueError("check subject id must be a canonical UUID")

    @classmethod
    def vehicle(cls, vehicle_id: str) -> CheckSubject:
        return cls("vehicle", vehicle_id)

    @classmethod
    def asset(cls, asset_id: str) -> CheckSubject:
        return cls("asset", asset_id)


def one_check_subject(name: str) -> models.CheckConstraint:
    """Require every shared check row to name one, and only one, subject."""

    return models.CheckConstraint(
        condition=(
            models.Q(vehicle_id__isnull=False, asset_id__isnull=True)
            | models.Q(vehicle_id__isnull=True, asset_id__isnull=False)
        ),
        name=name,
    )


def subject_id_values(subject: CheckSubject) -> dict[str, str | None]:
    """Return model field values for a subject descriptor."""

    return {
        "vehicle_id": subject.id if subject.kind == "vehicle" else None,
        "asset_id": subject.id if subject.kind == "asset" else None,
    }
