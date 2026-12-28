"""An agency's categories, cost centers, projects and purchasing locations (PAL-1, PAL-3, PAL-4).

Each change is one command with one receipt and one new append-only revision. A caller sends the
revision its page showed; if there is a newer one, the change is refused. Changes hold the
agency's row, so two of them never see different lists.

A value in use has only values in use above it, so nothing that can be chosen stands under
something that cannot: a value is retired after those under it, and restored after those above.
"""

from dataclasses import asdict, dataclass

from cya.authorization.backend import canonical_id
from cya.core.audit_commands import Plan
from cya.purchasing import references
from cya.purchasing.commands import PurchasingRefused, custom_roles, evidence, run, snapshot
from cya.purchasing.models import (
    LIST_KINDS,
    LOCATION,
    MAX_ADDRESS,
    MAX_DEPTH,
    MAX_NAME,
    PATH_SEPARATOR,
    PurchasingListValue,
    PurchasingListValueVersion,
)

GROUP = "manage_settings"
VALUE_CREATE = "PURCHASING_LIST_VALUE_CREATE"
VALUE_CHANGE = "PURCHASING_LIST_VALUE_CHANGE"
VALUE_RETIRE = "PURCHASING_LIST_VALUE_RETIRE"
VALUE_RESTORE = "PURCHASING_LIST_VALUE_RESTORE"
# How many values of one list can be in use at once; retired ones do not count.
MAX_ACTIVE = 1000


@dataclass(frozen=True)
class ValueText:
    """What a person enters for a value. Only a purchasing location has the last two (PAL-4)."""

    name: str
    parent_id: str | None = None
    address: str = ""
    storage_location_id: str | None = None


@dataclass(frozen=True)
class Value:
    """A value as it is now, with its name under the values above it."""

    id: str
    kind: str
    revision: int
    active: bool
    text: ValueText
    path: str
    depth: int

    @property
    def name(self):
        return self.text.name


def _text_of(row):
    return ValueText(
        row.name,
        row.parent_id and str(row.parent_id),
        row.address,
        row.storage_location_id and str(row.storage_location_id),
    )


def _paths(latest):
    """{value id: the names from the top of its list down to it}."""
    paths = {}
    for value_id in latest:
        chain = []
        while value_id is not None and value_id not in paths and value_id not in chain:
            chain.append(value_id)
            parent_id = latest[value_id].parent_id
            value_id = parent_id and str(parent_id)
        above = paths.get(value_id, ())
        for found in reversed(chain):
            above = paths[found] = (*above, latest[found].name)
    return paths


def current_values(organization_id, kind=None):
    """{value id: Value}, retired ones included, each list in the order of its paths."""
    rows = PurchasingListValueVersion.objects.filter(organization_id=organization_id)
    if kind is not None:
        rows = rows.filter(value__kind=kind)
    latest = {str(row.value_id): row for row in rows.select_related("value").order_by("revision")}
    paths = _paths(latest)
    values = {
        value_id: Value(
            id=value_id,
            kind=row.value.kind,
            revision=row.revision,
            active=row.active,
            text=_text_of(row),
            path=PATH_SEPARATOR.join(paths[value_id]),
            depth=len(paths[value_id]),
        )
        for value_id, row in latest.items()
    }
    ordered = sorted(
        values.values(),
        key=lambda value: (
            LIST_KINDS.index(value.kind),
            tuple(name.casefold() for name in paths[value.id]),
            value.id,
        ),
    )
    return {value.id: value for value in ordered}


def history(organization_id, value_id):
    """Every revision of a value, the newest first, with who made it."""
    return list(
        PurchasingListValueVersion.objects.filter(
            organization_id=organization_id, value_id=value_id
        )
        .select_related("actor_user")
        .order_by("-revision")
    )


def record_id(value, field):
    """A canonical id, or a refusal that names the field it was entered in."""
    try:
        return canonical_id(value)
    except ValueError:
        raise PurchasingRefused("INVALID_VALUE", field) from None


def one_line(value, field, limit):
    """Text on one line with single spaces, or a refusal that names the field."""
    if not isinstance(value, str) or "\x00" in value:
        raise PurchasingRefused("INVALID_VALUE", field)
    value = " ".join(value.split())
    if len(value) > limit:
        raise PurchasingRefused("INVALID_VALUE", field)
    return value


def _clean(kind, text):
    if not isinstance(text, ValueText):
        raise PurchasingRefused("INVALID_VALUE")
    name = one_line(text.name, "name", MAX_NAME)
    if not name:
        raise PurchasingRefused("INVALID_VALUE", "name")
    if text.parent_id is not None:
        record_id(text.parent_id, "parent")
    if kind != LOCATION:
        if text.address or text.storage_location_id is not None:
            raise PurchasingRefused("INVALID_VALUE", "address")
        return ValueText(name, text.parent_id)
    if not isinstance(text.address, str) or "\x00" in text.address:
        raise PurchasingRefused("INVALID_VALUE", "address")
    lines = (" ".join(line.split()) for line in text.address.splitlines())
    address = "\n".join(line for line in lines if line)
    if not address or len(address) > MAX_ADDRESS:
        raise PurchasingRefused("INVALID_VALUE", "address")
    if text.storage_location_id is not None:
        record_id(text.storage_location_id, "storage_location")
    return ValueText(name, text.parent_id, address, text.storage_location_id)


def _kind(kind):
    if kind not in LIST_KINDS:
        raise PurchasingRefused("INVALID_VALUE")
    return kind


def _revision(value):
    """An exact integer: True equals 1, so it would pass as the first revision."""
    if type(value) is not int:
        raise PurchasingRefused("INVALID_VALUE")
    return value


def beneath(values, value_id):
    """The value and everything beneath it in its list."""
    found, waiting = {value_id}, [value_id]
    while waiting:
        above = waiting.pop()
        for value in values.values():
            if value.text.parent_id == above and value.id not in found:
                found.add(value.id)
                waiting.append(value.id)
    return found


def name_key(name):
    """What two names in one place must differ in: more than capitals.

    MariaDB lowers a dotted capital I to a plain i, and Python does not. Whatever the database
    calls the same name must be the same here, or it would refuse what this module accepted.
    """
    return name.replace("\u0130", "i").casefold()


def _check_place(values, text, value_id=None):
    """The value may stand where it is put, with a name nothing beside it has."""
    own = beneath(values, value_id) if value_id else set()
    depth = 1
    if text.parent_id is not None:
        parent = values.get(text.parent_id)
        if parent is None:
            raise PurchasingRefused("PARENT_NOT_FOUND", "parent")
        if parent.id in own:
            raise PurchasingRefused("PARENT_BENEATH", "parent")
        if not parent.active:
            raise PurchasingRefused("PARENT_RETIRED", "parent")
        depth = parent.depth + 1
    if value_id:
        # Retired values beneath it count too: they keep their place and can be restored.
        depth += max(values[other].depth for other in own) - values[value_id].depth
    if depth > MAX_DEPTH:
        raise PurchasingRefused("TOO_DEEP", "parent")
    if any(
        value.active
        and value.id != value_id
        and value.text.parent_id == text.parent_id
        and name_key(value.name) == name_key(text.name)
        for value in values.values()
    ):
        raise PurchasingRefused("NAME_IN_USE", "name")


def _check_storage(user, text, prior):
    """A new link needs Inventory and a location the user may see; an old one may stay (PAL-4)."""
    wanted = text.storage_location_id
    if wanted == (prior.text.storage_location_id if prior else None):
        return
    if not references.storage_available():
        raise PurchasingRefused("NO_INVENTORY", "storage_location")
    if wanted is not None and wanted not in references.storage_locations(user):
        raise PurchasingRefused("STORAGE_LOCATION_NOT_FOUND", "storage_location")


def _values_of(value_id, kind, revision, active, text):
    return {
        "value_id": value_id,
        "kind": kind,
        "revision": revision,
        "active": active,
        **asdict(text),
    }


def _write(command_type, request, context, plan):
    """One new revision; ``plan(user)`` gives (prior value or None, its id, kind, event, text)."""

    def prepare(actor):
        prior, value_id, kind, event, text = plan(actor.user)
        revision = prior.revision + 1 if prior else 1
        active = event != "RETIRED"

        def apply(receipt, actor):
            said = evidence(receipt, actor)
            if prior is None:
                PurchasingListValue.objects.create(
                    id=value_id,
                    kind=kind,
                    **{k: v for k, v in said.items() if k != "actor_roles_at_time"},
                )
            PurchasingListValueVersion.objects.create(
                value_id=value_id,
                revision=revision,
                event=event,
                active=active,
                actor_custom_roles_at_time=custom_roles(actor),
                **asdict(text),
                **said,
            )

        before = prior and _values_of(value_id, kind, prior.revision, prior.active, prior.text)
        return Plan(
            response_body={"code": command_type, "value_id": value_id, "revision": revision},
            apply=apply,
            prior_snapshot=snapshot(before) if before else None,
            new_snapshot=snapshot(_values_of(value_id, kind, revision, active, text)),
        )

    return run(command_type, request, prepare, group=GROUP, agency_lock=True, context=context)


def create_value(*, kind, text, **context):
    text = _clean(_kind(kind), text)
    # The operation names the value, so a repeat of the request is the same value.
    value_id = canonical_id(context["operation_id"])

    def plan(user):
        values = current_values(context["organization_id"], kind)
        if sum(value.active for value in values.values()) >= MAX_ACTIVE:
            raise PurchasingRefused("LIST_FULL")
        _check_place(values, text)
        _check_storage(user, text, None)
        return None, value_id, kind, "CREATED", text

    return _write(VALUE_CREATE, {"kind": kind, "text": asdict(text)}, context, plan)


def _expected(organization_id, value_id, revision):
    """(the value's list, the value), or a refusal when it is gone or has changed."""
    identity = PurchasingListValue.objects.filter(
        organization_id=organization_id, pk=value_id
    ).first()
    if identity is None:
        raise PurchasingRefused("VALUE_NOT_FOUND")
    values = current_values(organization_id, identity.kind)
    if values[value_id].revision != revision:
        raise PurchasingRefused("STALE_VALUE")
    return values, values[value_id]


def change_value(*, value_id, expected_revision, text, **context):
    """Rename or move a value in use. Earlier purchases keep the name they had (PAL-3)."""
    canonical_id(value_id)
    _revision(expected_revision)
    if not isinstance(text, ValueText):
        raise PurchasingRefused("INVALID_VALUE")

    def plan(user):
        values, prior = _expected(context["organization_id"], value_id, expected_revision)
        if not prior.active:
            raise PurchasingRefused("VALUE_RETIRED")
        cleaned = _clean(prior.kind, text)
        if cleaned == prior.text:
            raise PurchasingRefused("NO_CHANGE")
        _check_place(values, cleaned, value_id)
        _check_storage(user, cleaned, prior)
        return prior, value_id, prior.kind, "CHANGED", cleaned

    request = {
        "value_id": value_id,
        "expected_revision": expected_revision,
        "text": asdict(text),
    }
    return _write(VALUE_CHANGE, request, context, plan)


def retire_value(*, value_id, expected_revision, **context):
    """Stop offering a value for new purchases; earlier ones keep it (PAL-3)."""
    canonical_id(value_id)
    _revision(expected_revision)

    def plan(_user):
        values, prior = _expected(context["organization_id"], value_id, expected_revision)
        if not prior.active:
            raise PurchasingRefused("VALUE_RETIRED")
        if any(value.active and value.text.parent_id == value_id for value in values.values()):
            raise PurchasingRefused("VALUES_BENEATH")
        return prior, value_id, prior.kind, "RETIRED", prior.text

    request = {"value_id": value_id, "expected_revision": expected_revision}
    return _write(VALUE_RETIRE, request, context, plan)


def restore_value(*, value_id, expected_revision, **context):
    """Offer a retired value again, where it was."""
    canonical_id(value_id)
    _revision(expected_revision)

    def plan(_user):
        values, prior = _expected(context["organization_id"], value_id, expected_revision)
        if prior.active:
            raise PurchasingRefused("NO_CHANGE")
        if sum(value.active for value in values.values()) >= MAX_ACTIVE:
            raise PurchasingRefused("LIST_FULL")
        _check_place(values, prior.text, value_id)
        return prior, value_id, prior.kind, "RESTORED", prior.text

    request = {"value_id": value_id, "expected_revision": expected_revision}
    return _write(VALUE_RESTORE, request, context, plan)
