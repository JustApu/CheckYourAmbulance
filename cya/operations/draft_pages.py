"""What the checklist and kit definition editors share (SPEC 23.4.0 CHK-2a to CHK-2c, KDEF-2).

Each editor shows one list at a time and says which one it is. This module reads which list that
is, the history with who saved, published or discarded each revision, and what differs between two
lists. It writes nothing; the commands check everything again under their locks.
"""

from django.http import Http404
from django.utils import timezone

from cya.checklists import measurement_text
from cya.checklists.drafts import KIT_LEFT_OUT, LEFT_OUT, NOT_PLACED
from cya.checklists.models import Compartment, Item, KitInstance, VehicleSystem
from cya.kits.models import KitDefinition

KIND_LABELS = {
    "PRESENCE_CONDITION": "Present and in good condition",
    "QUANTITY": "Quantity",
    "MEASUREMENT": "Measurement",
    "SPECIAL_OBSERVATION": "Special observation",
    "VEHICLE_READING": "Vehicle reading",
}
VERSION_PAGE = 25  # versions per page of history, and offered for duplication (SPEC NFR-6)
SCHEDULED_LIMIT = 25
DEFAULT_OUTCOMES = {"PASSED", "FAILED", "UNABLE_TO_INSPECT"}

DRAFT, IN_FORCE, SCHEDULED = "DRAFT", "IN_FORCE", "SCHEDULED"
STATE_LABELS = {
    DRAFT: "Working draft",
    IN_FORCE: "In force",
    SCHEDULED: "Scheduled",
    "REPLACED": "No longer in force",
    "DISCARDED": "Discarded draft",
    "SAVED": "Earlier save",
}
NOTE_TEXT = {
    LEFT_OUT: "left out, because it is no longer active or has no usable place",
    NOT_PLACED: "restored as Not placed, because its place can no longer be used",
    KIT_LEFT_OUT: "left out, because the kit definition is no longer active",
}


def revision_param(value):
    """A revision number from a query parameter, or None (SPEC NFR-6 keyset pages)."""
    value = value or ""
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


# --- which list, and the history -------------------------------------------------------------


def _described(history, versions, in_force, draft, now):
    """Each version with its state, publication, discard and the person who saved it."""
    publications = {
        getattr(p, f"{history.link}_id"): p
        for p in history.publications.objects.filter(
            **{f"{history.link}__in": versions}
        ).select_related("actor_user")
    }
    discards = {
        getattr(d, f"{history.link}_id"): d
        for d in history.discards.objects.filter(
            **{f"{history.link}__in": versions}
        ).select_related("actor_user")
    }
    rows = []
    for version in versions:
        publication, discard = publications.get(version.pk), discards.get(version.pk)
        if publication is not None:
            state = (
                SCHEDULED
                if publication.effective_at > now
                else IN_FORCE
                if in_force is not None and publication.pk == in_force.pk
                else "REPLACED"
            )
        elif discard is not None:
            state = "DISCARDED"
        else:
            state = DRAFT if draft is not None and draft.pk == version.pk else "SAVED"
        rows.append(
            {
                "version": version,
                "state": state,
                "state_label": STATE_LABELS[state],
                "publication": publication,
                "discard": discard,
            }
        )
    return rows


def one_version(history, owner, value):
    """The owner's revision a link names, or 404."""
    number = revision_param(value)
    found = (
        history.of(owner).select_related("saved_by").filter(revision=number).first()
        if number is not None
        else None
    )
    if found is None:
        raise Http404("no such revision")
    return found


def state(history, owner, query):
    """The page's list and history. ?view= shows another revision, ?before= older history."""
    now = timezone.now()
    newest, draft, baseline = history.newest(owner), history.working_draft(owner), None
    published = history.publications.objects.filter(
        **{f"{history.link}__{history.owner}": owner}
    ).select_related(history.link)
    in_force = published.filter(effective_at__lte=now).order_by("-effective_at").first()
    scheduled = list(
        published.filter(effective_at__gt=now).order_by("effective_at")[:SCHEDULED_LIMIT]
    )
    baseline = history.baseline(owner)
    start = draft or baseline
    shown = one_version(history, owner, query["view"]) if "view" in query else start

    versions = history.of(owner).select_related("saved_by").order_by("-revision")
    before = revision_param(query.get("before"))
    if before is not None:
        versions = versions.filter(revision__lt=before)
    page = list(versions[: VERSION_PAGE + 1])
    older = page[VERSION_PAGE - 1].revision if len(page) > VERSION_PAGE else None

    def describe(versions):
        return _described(history, versions, in_force, draft, now)

    # The lists a person can switch to; each is shown alone.
    lists = [v for v in (draft, *(getattr(p, history.link) for p in reversed(scheduled))) if v]
    if in_force is not None:
        lists.append(getattr(in_force, history.link))
    return {
        "newest": newest,
        "draft": draft,
        "start": start,
        "in_force": in_force,
        "scheduled": scheduled,
        "shown": describe([shown])[0] if shown else None,
        "based_on": describe([baseline])[0] if draft and baseline else None,
        "baseline": describe([baseline])[0] if baseline else None,
        "lists": describe(lists),
        "editable": start is None or shown.pk == start.pk,
        "base_revision": newest.revision if newest else 0,
        "base_version": str(start.pk) if start else "",
        "versions": describe(page[:VERSION_PAGE]),
        "older": older,
        "paged": query.get("before") is not None,
    }


# --- what differs between two lists ----------------------------------------------------------


def _outcomes_text(codes):
    return ", ".join(code.replace("_", " ").lower() for code in codes)


def _rules_text(rules):
    texts = measurement_text.to_text(rules, ", ")
    return "; ".join(f"{name} {text}" for name, text in texts.items() if text) or "none"


def _labels(model, ids):
    return {
        str(pk): label for pk, label in model.objects.filter(pk__in=ids).values_list("pk", "label")
    }


def _places(specs):
    """{row id: (stable slot id, label)} of the positions and {id: label} of the kits named."""
    rows = {}
    for model, name in ((Compartment, "compartment_id"), (VehicleSystem, "system_id")):
        ids = {s[name] for s in specs if s.get(name)}
        for pk, slot, label in model.objects.filter(pk__in=ids).values_list(
            "pk", "stable_slot_id", "label"
        ):
            rows[str(pk)] = (str(slot), label)
    return rows, _labels(KitInstance, {s["kit_id"] for s in specs if s.get("kit_id")})


def _place(spec, rows, kits):
    """(what is compared, what is shown): a renamed or revised position is the same place."""
    row = spec["compartment_id"] or spec["system_id"]
    if row is None:
        return None, "Not placed"
    slot, label = rows.get(row, (row, "a removed position"))
    kit = spec["kit_id"]
    return (slot, kit), f"{label}, kit {kits.get(kit, 'not found')}" if kit else label


def differences(old, new, old_placements=(), new_placements=()):
    """Every difference from one list to another: items and placed kits added, removed, changed."""
    both = [*old, *new]
    names = _labels(Item, {s["item_id"] for s in both})
    kit_names = _labels(
        KitDefinition, {p["definition_id"] for p in [*old_placements, *new_placements]}
    )
    rows, kits = _places(both)

    def fields(spec):
        """{field name: (what is compared, what is shown)}"""
        quantity = spec["expected_quantity"]
        found = {
            "Order": (spec["display_order"],) * 2,
            "Kind of check": (spec["kind"], KIND_LABELS.get(spec["kind"], spec["kind"])),
            "Quantity": (quantity, "none" if quantity is None else quantity),
            "Unit": (spec["unit"], spec["unit"] or "none"),
            "Limits, step and choices": (
                spec["measurement_rules"],
                _rules_text(spec["measurement_rules"]),
            ),
            "Outcomes": (set(spec["allowed_outcomes"]), _outcomes_text(spec["allowed_outcomes"])),
            "Expiration": (
                spec["expiration_tracked"],
                "tracked" if spec["expiration_tracked"] else "not tracked",
            ),
            "Instructions": (spec["instructions"], spec["instructions"] or "none"),
        }
        if "compartment_id" in spec:
            found["Place"] = _place(spec, rows, kits)
        return found

    def listed(specs, placements):
        entries = {s["item_id"]: (names.get(s["item_id"], "an item"), fields(s)) for s in specs}
        for p in placements:
            label = f"Kit: {kit_names.get(p['definition_id'], 'a kit definition')}"
            entries[f"kit:{p['definition_id']}"] = (label, {"Order": (p["display_order"],) * 2})
        return entries

    before, after = listed(old, old_placements), listed(new, new_placements)
    changed = []
    for key in set(before) & set(after):
        was, now = before[key][1], after[key][1]
        parts = [
            {"name": name, "old": was[name][1], "new": now[name][1]}
            for name in now
            if was[name][0] != now[name][0]
        ]
        if parts:
            changed.append({"label": after[key][0], "fields": parts})
    return {
        "added": sorted(after[key][0] for key in set(after) - set(before)),
        "removed": sorted(before[key][0] for key in set(before) - set(after)),
        "changed": sorted(changed, key=lambda row: row["label"]),
    }


def note_rows(notes):
    """A restore's notes as text, each naming the item or kit definition (CHK-2b)."""
    names = {
        **_labels(Item, [pk for kind, pk in notes if kind != KIT_LEFT_OUT]),
        **_labels(KitDefinition, [pk for kind, pk in notes if kind == KIT_LEFT_OUT]),
    }
    return [{"label": names.get(pk, "an item"), "text": NOTE_TEXT[kind]} for kind, pk in notes]
