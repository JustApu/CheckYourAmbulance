"""The name people see for a schedule slot (SPEC §5.2, §4.7 IMP-6; issue #878).

A slot's key (schedule_rule.slot) is internal: bindings, obligations, vehicle files and the
operator commands refer to it, and it never changes. No page shows it. Its name is ordinary
text that an Administrator chooses and can change at any time. Each change is an append-only
schedule_slot_name row; the newest one is the name in force. A slot without a row (seeded, or
created by the publish_schedule command) shows a readable form of its key until it is named.

A name is 1 to 100 characters, and no two slots of an agency show the same one, ignoring case,
accents and spacing. The commands hold the organization row lock, which serializes that rule.
"""

import re
import unicodedata
from uuid import UUID

from django.utils.text import slugify

from cya.checklists.aliases import fold
from cya.schedules.models import MAX_SLOT_NAME, ScheduleRule, ScheduleSlotName

# What a vehicle file import says of a slot it does not know (IMP-6).
NO_SCHEDULE = "no schedule slot has that name"


class NameRefused(ValueError):
    """The slot cannot take that name; the message says why."""


def clean_name(raw):
    """The name as stored: surrounding white space removed and inner runs made one space."""
    name = " ".join(raw.split()) if isinstance(raw, str) else ""
    if not 1 <= len(name) <= MAX_SLOT_NAME:
        raise NameRefused(f"Enter a name of 1 to {MAX_SLOT_NAME} characters")
    if any(unicodedata.category(ch).startswith("C") for ch in name) or not fold(name):
        raise NameRefused("The name contains characters that cannot be shown")
    return name


def readable_key(slot):
    """What a slot without a name shows: "first-due-0600" reads "First due 0600".

    Only a hyphen between two letters or digits becomes a space. Repeated and final hyphens stay,
    so two keys never read the same.
    """
    words = re.sub(r"(?<=[a-z0-9])-(?=[a-z0-9])", " ", slot)
    return words[:1].upper() + words[1:]


def generated_key(name, operation_id):
    """The key of a slot created with this name; the same for a resubmitted form.

    It starts with the name, so the order of keys that CHK-10 uses follows the names the slots
    were created with. A later rename leaves the key, and so that order, as it is.
    """
    base = slugify(name).replace("_", "-").strip("-")[:75].rstrip("-") or "slot"
    return f"{base}-{UUID(str(operation_id)).hex[:24]}"


def slot_names(organization_id, slots):
    """{slot: the name to show} for each of the slots."""
    names = {slot: readable_key(slot) for slot in slots}
    names.update(
        ScheduleSlotName.objects.filter(organization_id=organization_id, slot__in=list(names))
        .order_by("revision")
        .values_list("slot", "name")
    )
    return names


def latest_name(organization_id, slot):
    """The slot's newest name row, or None while it has none."""
    return (
        ScheduleSlotName.objects.filter(organization_id=organization_id, slot=slot)
        .order_by("-revision")
        .first()
    )


def refuse_taken_name(organization_id, slot, name=None):
    """Refuse a name, or a new slot's key, that already means another slot of the organization.

    Without a name, the slot shows its readable key. No name may equal another slot's key either,
    since a vehicle file may use both (slot_resolver). Call under the organization lock.
    """
    others = list(
        ScheduleRule.objects.filter(organization_id=organization_id)
        .exclude(slot=slot)
        .values_list("slot", flat=True)
        .distinct()
    )
    taken = {fold(shown) for shown in slot_names(organization_id, others).values()}
    if not taken.union(others).isdisjoint({slot, fold(name or readable_key(slot))}):
        raise NameRefused("Another schedule slot already has that name")


def slot_resolver(organization_id):
    """A function from what a vehicle file calls a slot to its key, or None (IMP-6).

    A file written by a person uses the slot's name, compared as names are; an exported file
    uses the key, so it still imports after a rename. A key is tried first.
    """
    slots = list(
        ScheduleRule.objects.filter(organization_id=organization_id)
        .values_list("slot", flat=True)
        .distinct()
    )
    by_name = {fold(name): slot for slot, name in slot_names(organization_id, slots).items()}
    return lambda text: text if text in slots else by_name.get(fold(text))


def append_name(organization_id, slot, revision, name, receipt, actor):
    return ScheduleSlotName.objects.create(
        organization_id=organization_id,
        slot=slot,
        revision=revision,
        name=name,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        recorded_at=receipt.recorded_at,
    )
