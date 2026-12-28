"""Open equipment checks for a test (SPEC 22.0.0 §2.1d; cya.maintenance.check_gate)."""

from unittest import mock


def open_equipment_checks(is_open=True):
    """A context manager; every thread of the test sees the change."""
    return mock.patch("cya.maintenance.check_gate._OPEN", is_open)
