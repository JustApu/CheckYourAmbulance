"""Human-readable labels for Inventory item and variant choices (issue #790)."""

from collections.abc import Mapping
from dataclasses import dataclass

SEPARATOR = " · "


@dataclass(frozen=True)
class ItemChoice:
    key: str
    item: object
    variant: object | None = None
    unit: str | None = None
    suffix: str = ""


def _get(value, key, default=None):
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _subject(value, variant=None):
    """Accept catalog items, variants, or records carrying item/variant relations."""
    if variant is None and _get(value, "attributes") is not None:
        related = _get(value, "item")
        if related is not None:
            variant, value = value, related
    elif _get(value, "item") is not None:
        variant = variant or _get(value, "variant")
        value = _get(value, "item")
    return value, variant


def item_label(value, variant=None, *, unit=None):
    """Return one stable human label without exposing a catalog internal ID."""
    item, variant = _subject(value, variant)
    if item is None:
        return ""
    name = _get(item, "name", "")
    if not name:
        return ""
    parts = [name]
    attributes = _get(variant, "attributes") or {}
    parts.extend(
        f"{name}: {value}"
        for name, value in sorted(
            attributes.items(), key=lambda row: (str(row[0]).casefold(), str(row[0]))
        )
    )
    base_unit = unit or _get(item, "base_unit", "")
    if base_unit:
        parts.append("each" if str(base_unit).casefold() == "each" else f"per {base_unit}")
    return SEPARATOR.join(parts)


def _human_context(item):
    parts = []
    category = (_get(item, "category", "") or "").strip()
    if category:
        parts.append(f"category: {category}")
    names = [str(value).strip() for value in (_get(item, "alternate_names") or [])]
    names = sorted({name for name in names if name}, key=str.casefold)
    if names:
        parts.append(f"also called: {', '.join(names)}")
    description = " ".join((_get(item, "description", "") or "").split())
    if description:
        parts.append(f"description: {description}")
    return parts


def _choice_labels(choices):
    """Return labels and keys which remain ambiguous after adding human context.

    Catalog IDs remain the option values and server-side binding. If the normal human label
    collides, existing category, alternate-name and description fields provide further context.
    An exact collision is an error, never an invitation to select whichever row sorts first.
    """
    choices = list(choices)
    labels = {
        choice.key: item_label(choice.item, choice.variant, unit=choice.unit)
        for choice in choices
    }
    labels = {
        choice.key: labels[choice.key] + (f"{SEPARATOR}{choice.suffix}" if choice.suffix else "")
        for choice in choices
    }
    by_label = {}
    for choice in choices:
        by_label.setdefault(labels[choice.key], []).append(choice)

    for label, group in by_label.items():
        if len(group) < 2:
            continue
        for choice in group:
            context = _human_context(choice.item)
            if context:
                labels[choice.key] = f"{label}{SEPARATOR}{SEPARATOR.join(context)}"

    by_label = {}
    for key, label in labels.items():
        by_label.setdefault(label, []).append(key)
    ambiguous = {key for keys in by_label.values() if len(keys) > 1 for key in keys}
    return labels, ambiguous


def choice_options(choices):
    """Return safe options, whether any were omitted, and labels for the omitted keys.

    An editor can use an omitted label only to keep the exact selection of an existing saved row.
    It must not add that key to the general options shown on a new row.
    """
    labels, ambiguous = _choice_labels(list(choices))
    options = [(key, label) for key, label in labels.items() if key not in ambiguous]
    return options, bool(ambiguous), {key: labels[key] for key in ambiguous}


def safe_choice_options(choices):
    """Return selectable ``(stable_key, human_label)`` pairs and whether any were omitted.

    Exact duplicate labels are omitted together. A caller can show an error banner and the
    catalog manager can add a meaningful distinction before those options become selectable.
    """
    options, ambiguous, _labels = choice_options(choices)
    return options, ambiguous


def preserve_ambiguous_draft_choices(rows, lines, labels):
    """Keep an ambiguous target only when some line of this draft already names it.

    Some draft forms replace their lines on each save and do not post stable line IDs. The target
    itself remains server-bound, so preserving it anywhere in the existing draft does not add a
    new selectable choice.
    """
    shown = [dict(row) for row in rows]
    saved_targets = set()
    for line in lines:
        item_id = _get(line, "item_id")
        variant_id = _get(line, "variant_id")
        if item_id:
            saved_targets.add(str(item_id) + (f"/{variant_id}" if variant_id else ""))
    for row in shown:
        key = row.get("target")
        if key is None and row.get("item_id"):
            variant_id = row.get("variant_id")
            key = str(row["item_id"]) + (f"/{variant_id}" if variant_id else "")
        if key in saved_targets and key in labels:
            row["preserved_target_label"] = (
                f"{labels[key]} (current draft item with an ambiguous label)"
            )
    return shown
