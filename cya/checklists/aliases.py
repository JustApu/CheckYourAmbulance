"""An item's alternate names (SPEC 15.4.0 §4.9 LOC-3; issue #203).

An alternate name, such as "BVM" for a bag-valve-mask, belongs to the organization-wide item, so
it applies on every vehicle. An Administrator adds or removes one with the audited
ITEM_ALIAS_CHANGE command; each change is an append-only item_alias row, so a removed name stops
matching and its history is kept. [P] An item's names in force are unique ignoring case and
accents, none repeats the item's own name, each is 1 to 60 characters, and an item has at most 10.

`fold` is the comparison LOC-3 uses for matching as well (the vehicle search, issue #203 part B):
case and accents are ignored and runs of white space count as one space.
"""

import unicodedata

from django.db.models import Max

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.checklists.models import (
    ALIAS_ACTIONS,
    MAX_ALIAS,
    MAX_ALIASES_PER_ITEM,
    Item,
    ItemAlias,
)
from cya.core.audit_commands import Plan, run_command

ALIAS_COMMAND = "ITEM_ALIAS_CHANGE"
ALIAS_ACTION = "manage_item_alternate_names"


class AliasError(ValueError):
    def __init__(self, message, *, code, status, path=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.path = path


def fold(text):
    """`text` with case and accents ignored and white space collapsed, for comparison only."""
    decomposed = unicodedata.normalize("NFKD", text)
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(bare.casefold().split())


def clean_name(raw):
    """The name as stored: surrounding white space removed and inner runs made one space."""
    if not isinstance(raw, str):
        raise AliasError("name must be text", code="MALFORMED_REQUEST", status=400, path="name")
    name = " ".join(raw.split())
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        raise AliasError(
            "name must not contain control characters",
            code="INVALID_NAME",
            status=422,
            path="name",
        )
    if not 1 <= len(name) <= MAX_ALIAS:
        raise AliasError(
            f"an alternate name is 1 to {MAX_ALIAS} characters",
            code="INVALID_NAME",
            status=422,
            path="name",
        )
    return name


def names_in_force(organization_id, item_ids=None):
    """{item_id: [name, ...]}: the names added and not since removed, oldest first."""
    rows = ItemAlias.objects.filter(organization_id=organization_id)
    if item_ids is not None:
        rows = rows.filter(item_id__in=[str(i) for i in item_ids])
    current = {}
    # Each item's changes in the order they were made (sequence), never by instant and id: two
    # changes can share an instant and the id is random (#525 review).
    for item_id, name, action in rows.order_by("item_id", "sequence").values_list(
        "item_id", "name", "action"
    ):
        names = current.setdefault(str(item_id), {})
        if action == "ADD":
            names[fold(name)] = name
        else:
            names.pop(fold(name), None)
    return {item_id: list(names.values()) for item_id, names in current.items() if names}


def history(organization_id, item_id):
    """Every change to the item's alternate names, newest first, for the administration page."""
    return list(
        ItemAlias.objects.filter(organization_id=organization_id, item_id=str(item_id))
        .select_related("actor_user")
        .order_by("-sequence")
    )


def change_item_alias(
    *,
    item_id,
    name,
    action,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """An Administrator adds or removes one alternate name of an item (LOC-3, AUD-1)."""
    from cya.authorization.backend import canonical_id
    from cya.kits import definitions

    canonical_id(organization_id)
    canonical_id(actor_id)
    if action not in ALIAS_ACTIONS:
        raise AliasError(
            "action must be ADD or REMOVE", code="MALFORMED_REQUEST", status=400, path="action"
        )
    try:
        canonical_id(item_id)
    except ValueError:
        raise AliasError(
            "item_id is not an id", code="MALFORMED_REQUEST", status=400, path="item_id"
        ) from None
    name = clean_name(name)
    org = organization_id

    def build(actor):
        item = Item.objects.filter(organization_id=org, pk=item_id).first()
        if item is None:
            raise AliasError("no such item", code="UNKNOWN_ITEM", status=404, path="item_id")
        before = names_in_force(org, [item.pk]).get(str(item.pk), [])
        by_fold = {fold(existing): existing for existing in before}
        key = fold(name)
        if action == "ADD":
            if key == fold(item.label):
                raise AliasError(
                    "an alternate name may not repeat the item's own name",
                    code="SAME_AS_ITEM_NAME",
                    status=422,
                    path="name",
                )
            if key in by_fold:
                raise AliasError(
                    f"the item already has the alternate name {by_fold[key]!r}",
                    code="DUPLICATE_NAME",
                    status=409,
                    path="name",
                )
            if len(before) >= MAX_ALIASES_PER_ITEM:
                raise AliasError(
                    f"an item has at most {MAX_ALIASES_PER_ITEM} alternate names",
                    code="TOO_MANY_NAMES",
                    status=422,
                    path="name",
                )
            stored = name
            after = [*before, name]
        else:
            if key not in by_fold:
                raise AliasError(
                    "the item has no such alternate name",
                    code="UNKNOWN_NAME",
                    status=404,
                    path="name",
                )
            # The removal names the spelling that was added, whatever case the request used.
            stored = by_fold[key]
            after = [existing for existing in before if fold(existing) != key]
        alias_id = new_id()
        # The next place in the item's stream, read under the organization row lock this command
        # holds, so no other change to the item can take it first; the database's unique
        # (item, sequence) refuses a duplicate if one ever tried.
        last = (
            ItemAlias.objects.filter(organization_id=org, item_id=item.pk)
            .aggregate(last=Max("sequence"))
            .get("last")
        )
        sequence = (last or 0) + 1

        def apply(receipt, current):
            ItemAlias.objects.create(
                id=alias_id,
                organization_id=org,
                item_id=item.pk,
                name=stored,
                action=action,
                sequence=sequence,
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )

        body = {
            "code": ALIAS_COMMAND,
            "item_id": str(item.pk),
            "action": action,
            "name": stored,
            "names": after,
        }
        return Plan(
            response_body=body,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot={
                "schema_version": 1,
                "values": {"item_id": str(item.pk), "names": before},
            },
            new_snapshot={"schema_version": 1, "values": body},
        )

    return run_command(
        organization_id=org,
        operation_id=operation_id,
        command_type=ALIAS_COMMAND,
        request_digest=digest({"item_id": str(item_id), "name": name, "action": action}),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        # The organization row lock serializes the folded-name rules (unique, at most 10).
        authorize=definitions.authorizer(org, actor_id, ALIAS_ACTION, lock_organization=True),
        prepare=build,
    )
