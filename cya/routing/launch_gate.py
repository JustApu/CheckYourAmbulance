"""The multi-agency launch gate (issue #372; SPEC 9.0.0 §17.9).

A second production agency stayed disabled until every gate in #372 had passed with its evidence
and the owner had confirmed it. While the gate is closed, provisioning refuses a production agency
while another one exists that is not closed. Synthetic test agencies (TEN-12) never count and are
never refused.

The gate is this constant, not deployment configuration, so it changes only through a reviewed
change. It passed on 2026-12-10: every #372 gate has its evidence, and the owner confirmed that a
second agency may be enabled. The check stays, so closing the gate again is a one-line change.
"""

from cya.routing.models import Agency

MULTI_AGENCY_GATE_PASSED = True


class LaunchGateClosed(RuntimeError):
    """A second production agency was requested while the launch gate is closed."""


def check_new_agency(*, synthetic):
    """Raise LaunchGateClosed if a new agency of this kind may not be provisioned yet."""
    if synthetic or MULTI_AGENCY_GATE_PASSED:
        return
    production = Agency.objects.filter(synthetic=False).exclude(state=Agency.CLOSED)
    if production.exists():
        raise LaunchGateClosed(
            "a production agency already exists, and a second one stays disabled until every "
            "gate of the multi-agency launch gate (issue #372) has passed"
        )
