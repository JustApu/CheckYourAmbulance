"""The sealable setting as the vehicle configuration pages show it (SPEC SEAL-1, CAB-1; #882).

The setting says whether a cabinet or a physical kit is handled with a seal at all. The seal's
own state is a separate fact, read from the seal events, and is shown beside the setting.
Changing the setting runs the audited commands of cya.kits.sealable, which authorize again.
"""

import logging

from django.db import DatabaseError

from cya.authorization.policy import permitted
from cya.kits.sealable import ACTION
from cya.shell import navigation

logger = logging.getLogger(__name__)

STATES = {
    "OPEN": "Open: no seal on it",
    "SEALED": "Sealed",
    "EXPIRED": "Sealed, but expired",
    "AUDIT_PENDING": "Full audit pending",
    "RESEAL_REQUIRED": "Needs a full inspection and a new seal",
}
# The chip's tint; the words carry the meaning.
TONES = {"OPEN": "pill-wait", "SEALED": "pill-ok"}
UNAVAILABLE_TEXT = "Seal state unavailable"
UNAVAILABLE_CHIP = {"text": UNAVAILABLE_TEXT, "tone": "pill-neutral"}


def may_designate(user):
    """Whether to offer the control; the command decides (SPEC 3.2)."""
    return permitted(ACTION, str(user.pk), navigation.roles_for(user))


def state_text(subject):
    """One seal's actual state in words, with the expiration written on it."""
    text = STATES[subject["state"]]
    if subject["state"] == "OPEN":
        return text
    if subject["no_expiration"]:
        return f"{text} · no expiration"
    return f"{text} · expires {subject['expiration']}" if subject["expiration"] else text


def seal_states(user, vehicle):
    """{("slot" or "kit", id): {"text", "tone"}} for the vehicle's sealable cabinets and kits.

    None when the states cannot be read, so a page never shows an unread seal as open. An
    inactive vehicle has no seal handling and answers {}.
    """
    from cya.seals.readers import subjects  # cya.seals imports this package

    try:
        found = subjects(str(user.organization_id), str(vehicle.pk))
    except LookupError:
        return {}
    except (DatabaseError, ValueError) as error:
        logger.error("seal states unavailable (%s)", type(error).__name__)
        return None
    return {
        (row["kind"], row["id"]): {
            "text": state_text(row),
            "tone": TONES.get(row["state"], "pill-bad"),
        }
        for row in found
    }


def wanted(value):
    """The submitted setting: True, False, or None when it is neither."""
    return {"true": True, "false": False}.get(value)
