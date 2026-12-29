"""Photos and documents of maintenance work (SPEC 19.0.0 MWK-6, PHO-11, §17.10; issue #809).

A file belongs to a draft, to posted work, or to a contract (``contract_files``). Posted work also has the files of the draft it was
posted from, and at most ten that are not removed, counted together. A closed draft takes no new
file: one is then added to the work. Voided work takes none either.

**Seeing.** Whoever may view the work sees its files, except an invoice, which needs the costs
group (MCS-2). Whoever adds a file has it in hand and must say whether it is an invoice;
a recorder's service report is then seen by everyone with view, as PHO-11 says. Once a file is
marked as an invoice, only someone with costs can say that it is not one.

**Removing** needs a reason and either the record-work group and one's own file, or the
manage-rules group. **Purging** (PHO-7) is an Administrator's, with a reason, on a removed file,
once. For an invoice someone else added, both also need costs.

**Copies.** The server keeps its copy while the work is a draft and for 30 days after it was
posted, or after the draft was cancelled; the archive keeps a copy from upload. The jobs, and the
replay of a purge after a restore, are shared (``cya.deficiencies.record_files``).
"""

from dataclasses import dataclass
from datetime import timedelta

from django.db.models import Exists, OuterRef, Q

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.authorization.policy import Role
from cya.core.audit_commands import CommandDenied, Plan
from cya.deficiencies.record_files import (
    SERVER_RETENTION,
    RecordFiles,
    store_file,
    write_event,
    write_purge,
)
from cya.deficiencies.record_uploads import valid_file
from cya.maintenance.access import user_groups
from cya.maintenance.costs import GROUP as COSTS
from cya.maintenance.models import (
    MAX_FILES,
    MaintenanceContract,
    MaintenanceContractTerm,
    MaintenanceContractVersion,
    MaintenanceFile,
    MaintenanceFileEvent,
    MaintenanceWork,
    MaintenanceWorkDraft,
)
from cya.maintenance.readings import GROUP as RECORD
from cya.maintenance.rules import GROUP as MANAGE
from cya.maintenance.rules import _run, _snapshot
from cya.maintenance.subjects import VEHICLE_SCOPE
from cya.maintenance.work import WorkRefused, _reason, current_draft, current_work

ADD = "MAINTENANCE_FILE_ADD"
MARK = "MAINTENANCE_FILE_MARK"
REMOVE = "MAINTENANCE_FILE_REMOVE"
PURGE = "MAINTENANCE_FILE_PURGE"


def _kept_contract(column, now):
    """The contract has not expired or ended, or did so in the last 30 days (PHO-11).

    Its dates are the agency's and the server's day can be one ahead, so a day more is kept.
    """
    since = (now - SERVER_RETENTION).date() - timedelta(days=1)
    ended = MaintenanceContractVersion.objects.filter(
        contract_id=OuterRef(column), event="ENDED", ended_on__lt=since
    )
    newer = MaintenanceContractTerm.objects.filter(
        contract_id=OuterRef("contract_id"),
        number=OuterRef("number"),
        revision__gt=OuterRef("revision"),
    )
    term = MaintenanceContractTerm.objects.filter(
        ~Exists(newer),
        Q(end_on__isnull=True) | Q(end_on__gte=since),
        contract_id=OuterRef(column),
        removed=False,
    )
    return Q(Exists(term)) & ~Q(Exists(ended))


class MaintenanceFiles(RecordFiles):
    kind = "MAINTENANCE_FILE"
    is_audit_target = False  # as no maintenance command names one; the snapshot names the file
    label = "maintenance file"
    outbox_field = "maintenance_file_id"
    owner_key = "owner_id"
    not_retained_code = "FILE_RECORD_NOT_RETAINED"
    restore_cursor_id = "00000000-0000-0000-0000-000000000809"

    def files(self):
        return MaintenanceFile.objects.all()

    def events(self):
        return MaintenanceFileEvent.objects.all()

    def owner_id(self, file_row):
        return str(file_row.draft_id or file_row.work_id or file_row.contract_id)

    def lock_owner(self, organization_id, file_row):
        if file_row.contract_id:
            model = MaintenanceContract
        else:
            model = MaintenanceWorkDraft if file_row.draft_id else MaintenanceWork
        return (
            model.objects.select_for_update()
            .filter(organization_id=organization_id, pk=self.owner_id(file_row))
            .first()
        )

    def retained(self, owner, now):
        if isinstance(owner, MaintenanceContract):
            return MaintenanceContract.objects.filter(
                _kept_contract("pk", now), pk=owner.pk
            ).exists()
        # A closed draft was last written when it was posted or cancelled.
        return getattr(owner, "state", None) == "OPEN" or owner.recorded_at > now - SERVER_RETENTION

    def _rows(self, organization_id, condition):
        return self.files().filter(condition, organization_id=organization_id)

    def retained_files(self, organization_id, now):
        since = now - SERVER_RETENTION
        return self._rows(
            organization_id,
            Q(draft__state="OPEN")
            | Q(draft__recorded_at__gt=since)
            | Q(work__recorded_at__gt=since)
            | (Q(contract__isnull=False) & _kept_contract("contract_id", now)),
        )

    def expired_files(self, organization_id, now):
        until = now - SERVER_RETENTION
        return self._rows(
            organization_id,
            Q(draft__state__in=("POSTED", "CANCELLED"), draft__recorded_at__lte=until)
            | Q(work__recorded_at__lte=until)
            | (Q(contract__isnull=False) & ~_kept_contract("contract_id", now)),
        )


FILES = MaintenanceFiles()


@dataclass(frozen=True)
class FileState:
    """A file as its events leave it."""

    row: MaintenanceFile
    invoice: bool
    removed: MaintenanceFileEvent | None
    purged: MaintenanceFileEvent | None


def _states(rows):
    found = []
    for row in (
        rows.select_related("stored_file", "actor_user", "draft")
        .prefetch_related("events__actor_user")
        .order_by("sequence", "pk")
    ):
        events = sorted(row.events.all(), key=lambda event: event.sequence)
        last = {event.event_type: event for event in events}
        invoice = row.invoice
        for event in events:
            if event.event_type in ("INVOICE", "NOT_INVOICE"):
                invoice = event.event_type == "INVOICE"
        found.append(FileState(row, invoice, last.get("REMOVE"), last.get("PURGE")))
    return found


def _of(organization_id, *, draft_id=None, work_id=None):
    rows = MaintenanceFile.objects.filter(organization_id=organization_id)
    if draft_id is not None:
        return rows.filter(draft_id=draft_id)
    return rows.filter(Q(work_id=work_id) | Q(draft__work_id=work_id))


def file_states(organization_id, *, draft_id=None, work_id=None):
    """Every file of a draft or of posted work, removed ones too, in the order they were added."""
    return _states(_of(organization_id, draft_id=draft_id, work_id=work_id))


def file_state(organization_id, file_id, scope=VEHICLE_SCOPE):
    """A file of this scope's work or drafts, or None."""
    column = f"{scope.column}__isnull"
    rows = MaintenanceFile.objects.filter(
        Q(**{f"draft__{column}": False}) | Q(**{f"work__{column}": False}),
        organization_id=organization_id,
        pk=file_id,
    )
    found = _states(rows)
    return found[0] if found else None


def may_open(groups, state):
    """Whether someone with ``groups`` may see the file's content (PHO-11)."""
    return "view" in groups and (COSTS in groups or not state.invoice)


def _is_own(user, groups, state):
    return RECORD in groups and str(state.row.actor_user_id) == str(user.pk)


def may_remove(user, groups, state):
    return _is_own(user, groups, state) or (MANAGE in groups and may_open(groups, state))


def may_mark(groups, state):
    return RECORD in groups and may_open(groups, state)


def _command(command_type, scope, request, prepare, context, *, group="view", role=None):
    return _run(
        command_type,
        scope.module,
        {"scope": scope.key, **request},
        prepare,
        agency_lock=False,
        context=context,
        group=group,
        role=role,
    )


def _hold_open(scope, organization_id, draft_id, work_id):
    """Take the lock of the record a file is added to, or refuse one that takes no more."""
    if draft_id is not None:
        draft = current_draft(organization_id, draft_id, scope, lock=True)
        if draft is None:
            raise WorkRefused("DRAFT_NOT_FOUND")
        if draft.state != "OPEN":
            raise WorkRefused("DRAFT_CLOSED")
        return
    held = MaintenanceWork.objects.select_for_update().filter(
        organization_id=organization_id, pk=work_id
    )
    if scope.only(held).first() is None:
        raise WorkRefused("WORK_NOT_FOUND")
    if current_work(organization_id, work_id, scope).event == "VOIDED":
        raise WorkRefused("WORK_VOIDED")


def add_file(
    *,
    stored_file_id,
    kind,
    original_sha256,
    content_hash,
    size_bytes,
    width=None,
    height=None,
    draft_id=None,
    work_id=None,
    invoice=None,
    scope=VEHICLE_SCOPE,
    **context,
):
    """Record a file already written to the agency's file store as ``stored_file_id``.

    The page removes the file from the store if this refuses or replays (``record_uploads``).
    """
    organization_id = context["organization_id"]
    if (draft_id is None) == (work_id is None):
        raise WorkRefused("INVALID_REQUEST")
    if not isinstance(invoice, bool):  # never assumed: "no" shows the file to everyone with view
        raise WorkRefused("INVOICE_NOT_SAID", "invoice")
    draft_id = None if draft_id is None else str(canonical_id(draft_id))
    work_id = None if work_id is None else str(canonical_id(work_id))
    stored_file_id = str(canonical_id(stored_file_id))
    if not valid_file(kind, (original_sha256, content_hash), size_bytes, width, height):
        raise WorkRefused("INVALID_FILE", "file")
    owner = {"draft_id": draft_id} if draft_id else {"work_id": work_id}

    def prepare(_actor):
        _hold_open(scope, organization_id, draft_id, work_id)
        states = file_states(organization_id, **owner)
        if sum(state.removed is None for state in states) >= MAX_FILES:
            raise WorkRefused("FILE_LIMIT_REACHED", "file")
        file_id = new_id()
        sequence = max((state.row.sequence for state in states), default=0) + 1

        def apply(receipt, current):
            store_file(
                receipt,
                current,
                stored_file_id=stored_file_id,
                kind=kind,
                content_hash=content_hash,
                size_bytes=size_bytes,
                width=width,
                height=height,
            )
            MaintenanceFile.objects.create(
                id=file_id,
                organization_id=organization_id,
                stored_file_id=stored_file_id,
                sequence=sequence,
                invoice=invoice,
                command=receipt,
                operation_id=receipt.operation_id,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
                **owner,
            )

        # The database reads the file's id from the response.
        return Plan(
            response_body={"code": "FILE_ADDED", "file_id": file_id},
            apply=apply,
            response_status=201,
            new_snapshot=_snapshot(
                {
                    **owner,
                    "file_id": file_id,
                    "stored_file_id": stored_file_id,
                    "kind": kind,
                    "invoice": invoice,
                }
            ),
        )

    # The stored file's id is new on each try, so a repeat is known by what was uploaded.
    request = {**owner, "original_sha256": original_sha256, "invoice": invoice}
    return _command(ADD, scope, request, prepare, context, group=RECORD)


def _hold_file(scope, actor, organization_id, file_id):
    """(the file as it is now, the actor's groups), with the record's row held."""
    found = file_state(organization_id, file_id, scope)
    if found is None or FILES.lock_owner(organization_id, found.row) is None:
        raise WorkRefused("FILE_NOT_FOUND")
    state = file_state(organization_id, file_id, scope)  # as it is under the lock
    return state, user_groups(actor.user, scope.module)


def _change(command_type, code, scope, file_id, event_type, reason, check, context, **who):
    """One event of a file. ``check(actor, state, groups)`` refuses what is not allowed."""
    organization_id, file_id = context["organization_id"], str(canonical_id(file_id))

    def prepare(actor):
        state, groups = _hold_file(scope, actor, organization_id, file_id)
        check(actor, state, groups)

        def apply(receipt, current):
            values = (FILES, state.row, receipt, current)
            if event_type == "PURGE":
                write_purge(*values, reason, receipt.operation_id, request_actor_id=current.user.pk)
            else:
                write_event(*values, event_type, reason, receipt.operation_id)

        return Plan(
            response_body={"code": code, "file_id": file_id},
            apply=apply,
            new_snapshot=_snapshot({"file_id": file_id, "event": event_type, "reason": reason}),
        )

    request = {"file_id": file_id, "event": event_type, "reason": reason}
    return _command(command_type, scope, request, prepare, context, **who)


def mark_file(*, file_id, invoice, scope=VEHICLE_SCOPE, **context):
    """Say whether a file is an invoice, which only the costs group may open (PHO-11)."""
    if not isinstance(invoice, bool):
        raise WorkRefused("INVALID_REQUEST")

    def check(actor, state, groups):
        if not may_open(groups, state):
            raise WorkRefused("FILE_NOT_FOUND")
        if state.removed:
            raise WorkRefused("FILE_REMOVED")
        if state.invoice == invoice:
            raise WorkRefused("NO_CHANGE")

    event_type = "INVOICE" if invoice else "NOT_INVOICE"
    return _change(
        MARK, "FILE_MARKED", scope, file_id, event_type, "", check, context, group=RECORD
    )


def remove_file(*, file_id, reason, scope=VEHICLE_SCOPE, **context):
    """Take a file off the record, with a reason. The record keeps that it was there."""

    def check(actor, state, groups):
        if not may_remove(actor.user, groups, state):
            if not may_open(groups, state):
                raise WorkRefused("FILE_NOT_FOUND")
            raise CommandDenied(actor)
        if state.removed:
            raise WorkRefused("FILE_REMOVED")

    return _change(
        REMOVE, "FILE_REMOVED", scope, file_id, "REMOVE", _reason(reason), check, context
    )


def purge_file(*, file_id, reason, scope=VEHICLE_SCOPE, **context):
    """Delete a removed file for good (PHO-7): the copies go, the record of it stays."""

    def check(actor, state, groups):
        if not (may_open(groups, state) or _is_own(actor.user, groups, state)):
            raise WorkRefused("FILE_NOT_FOUND")
        if not state.removed:
            raise WorkRefused("FILE_NOT_REMOVED")
        if state.purged:
            raise WorkRefused("FILE_PURGED")

    return _change(
        PURGE,
        "FILE_PURGED",
        scope,
        file_id,
        "PURGE",
        _reason(reason),
        check,
        context,
        role=Role.ADMINISTRATOR,
    )
