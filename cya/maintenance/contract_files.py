"""Photos and documents of a contract (SPEC 19.0.0 MCO-1, MCO-6, PHO-11; issue #813).

They are maintenance files with a contract as their owner, so the upload checks, the archive, the
30 days on the server and the purge are those of ``files``. Each is about vehicles, equipment or
both, and that decides who knows of it: a file someone may not see is the same as an unknown id.

**Seeing.** *Contracts* in the module the file is about. A file about both needs both modules
while, or because, it was part of the contract when that had subjects of both. An invoice needs
costs as the contract's own costs do.

**Changing** needs *contracts* in each module the file is about, and being able to see it.
Whoever added an invoice may take it off again without costs. An Administrator may purge a
removed file they may see.
"""

from dataclasses import dataclass
from datetime import datetime

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.authorization.policy import Role
from cya.core.audit_commands import CommandDenied, Plan
from cya.core.evidence import MAX_TEXT
from cya.deficiencies.record_files import store_file, write_event, write_purge
from cya.deficiencies.record_uploads import valid_file
from cya.maintenance.contract_state import shared_periods
from cya.maintenance.contracts import (
    GROUP,
    SCOPES,
    ContractRefused,
    _Access,
    _open,
    _Records,
    _views,
    _words,
)
from cya.maintenance.files import ADD, FILES, MARK, PURGE, REMOVE, FileState, _states
from cya.maintenance.models import MAX_FILES, MaintenanceContract, MaintenanceFile
from cya.maintenance.rules import _run, _snapshot

BOTH = "both"
ABOUT = (*SCOPES, BOTH)


@dataclass(frozen=True)
class ContractFileView:
    """One file as a page lists it. It has no number: that would count the withheld ones."""

    id: str
    kind: str
    size_bytes: int
    about: str
    invoice: bool
    added_at: datetime
    added_by: str
    removed_at: datetime | None = None
    removed_by: str = ""
    reason: str = ""
    purged_at: datetime | None = None
    can: frozenset = frozenset()


class _Sight:
    """What one user may see and do with the files of one contract."""

    def __init__(self, user, records, contract_id):
        self.user_id = str(user.pk)
        self.access = _Access(user)
        self.periods = shared_periods(records.events(contract_id))
        self.covered = [kind for kind, ids in records.covered(contract_id).items() if ids]

    def _modules(self, state):
        """The modules whose *contracts* the file needs, to be seen."""
        about = state.row.about
        if about in SCOPES:
            return (about,)
        until = state.removed.recorded_at if state.removed else None
        if self.access.shared(self.periods, state.row.recorded_at, until):
            # Not shared, or the user has both modules.
            return self.covered
        return tuple(SCOPES)

    def knows(self, state):
        return all(self.access.contracts[kind] for kind in self._modules(state))

    def opens(self, state):
        if not self.knows(state):
            return False
        if not state.invoice:
            return True
        # A cost of a contract that both modules have needs costs in both, whatever it is about.
        until = state.removed.recorded_at if state.removed else None
        return all(self.access.costs[kind] for kind in self._modules(state)) and (
            self.access.shared(self.periods, state.row.recorded_at, until, costs=True)
        )

    def own(self, state):
        return self.knows(state) and str(state.row.actor_user_id) == self.user_id

    def changes(self, about):
        kinds = SCOPES if about == BOTH else (about,)
        return all(self.access.contracts[kind] for kind in kinds)

    def lists(self, state):
        """An invoice of one's own is listed without costs, so that it can be taken off."""
        return self.opens(state) or self.own(state)

    def can(self, state):
        if state.removed or not self.changes(state.row.about):
            return frozenset()
        return frozenset({"remove", "mark"} if self.opens(state) else {"remove"})


def _rows(organization_id, contract_id):
    return _states(
        MaintenanceFile.objects.filter(organization_id=organization_id, contract_id=contract_id)
    )


def _sight(user, scope, contract_id):
    """The user's sight of a contract that this module shows them, or None."""
    if not _views(user, scope, [contract_id]):
        return None
    return _Sight(user, _Records(str(user.organization_id), [contract_id]), contract_id)


def contract_files(user, scope, contract_id):
    """The files this user may know of, removed ones too, in the order they were added."""
    contract_id = str(canonical_id(str(contract_id)))
    sight = _sight(user, scope, contract_id)
    if sight is None:
        return ()
    return tuple(
        ContractFileView(
            id=str(state.row.pk),
            kind=state.row.stored_file.kind,
            size_bytes=state.row.stored_file.size_bytes,
            about=state.row.about,
            invoice=state.invoice,
            added_at=state.row.recorded_at,
            added_by=state.row.actor_user.display_name,
            removed_at=state.removed.recorded_at if state.removed else None,
            removed_by=state.removed.actor_user.display_name if state.removed else "",
            reason=state.removed.reason if state.removed else "",
            purged_at=state.purged.recorded_at if state.purged else None,
            can=sight.can(state),
        )
        for state in _rows(str(user.organization_id), contract_id)
        if sight.lists(state)
    )


def may_add_about(user, contract):
    """What a file this user adds to this contract can be about, the usual choice first."""
    access = _Access(user)
    if contract.ended_on:
        return ()
    held = tuple(kind for kind in SCOPES if access.contracts[kind] and kind in contract.sections)
    covering = tuple(kind for kind in held if contract.sections[kind].subjects)
    return (BOTH, *covering) if len(held) == len(SCOPES) else covering


def open_contract_file(user, scope, contract_id, file_id) -> FileState | None:
    """The file to serve, or None when this user may not have its content (PHO-11)."""
    contract_id, file_id = str(canonical_id(str(contract_id))), str(canonical_id(str(file_id)))
    sight = _sight(user, scope, contract_id)
    if sight is None:
        return None
    return next(
        (
            state
            for state in _rows(str(user.organization_id), contract_id)
            if str(state.row.pk) == file_id and sight.opens(state)
        ),
        None,
    )


def _command(command_type, scope, request, prepare, context, *, role=None):
    return _run(
        command_type,
        scope.module,
        {"scope": scope.key, **request},
        prepare,
        agency_lock=True,
        context=context,
        group=GROUP,
        role=role,
    )


def _hold(organization_id, scope, contract_id, *, ended=True):
    """The contract's rows, with the row held that the file jobs hold too."""
    records = _open(organization_id, scope, contract_id, costs_only=ended)
    MaintenanceContract.objects.select_for_update().get(
        organization_id=organization_id, pk=contract_id
    )
    return records


def add_contract_file(
    *,
    contract_id,
    about,
    invoice,
    stored_file_id,
    kind,
    original_sha256,
    content_hash,
    size_bytes,
    width=None,
    height=None,
    scope,
    **context,
):
    """Record a file already written to the agency's file store as ``stored_file_id``.

    The page removes the file from the store if this refuses or replays (``record_uploads``).
    """
    organization_id = context["organization_id"]
    contract_id = str(canonical_id(contract_id))
    if about not in ABOUT:
        raise ContractRefused("INVALID_CONTRACT", "about")
    if not isinstance(invoice, bool):
        raise ContractRefused("INVOICE_NOT_SAID", "invoice")
    stored_file_id = str(canonical_id(stored_file_id))
    if not valid_file(kind, (original_sha256, content_hash), size_bytes, width, height):
        raise ContractRefused("INVALID_FILE", "file")

    def prepare(actor):
        records = _hold(organization_id, scope, contract_id, ended=False)
        sight = _Sight(actor.user, records, contract_id)
        if not sight.changes(about):
            raise CommandDenied(actor)
        if about != BOTH and about not in sight.covered:
            raise ContractRefused("INVALID_CONTRACT", "about")
        states = _rows(organization_id, contract_id)
        if sum(state.removed is None for state in states) >= MAX_FILES:
            raise ContractRefused("FILE_LIMIT_REACHED", "file")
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
                contract_id=contract_id,
                about=about,
                stored_file_id=stored_file_id,
                sequence=sequence,
                invoice=invoice,
                command=receipt,
                operation_id=receipt.operation_id,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"code": "FILE_ADDED", "file_id": file_id},
            apply=apply,
            response_status=201,
            new_snapshot=_snapshot(
                {"contract_id": contract_id, "file_id": file_id, "about": about, "kind": kind}
            ),
        )

    # The stored file's id is new on each try, so a repeat is known by what was uploaded.
    request = {
        "contract_id": contract_id,
        "about": about,
        "invoice": invoice,
        "original_sha256": original_sha256,
    }
    return _command(ADD, scope, request, prepare, context)


def _change(
    command_type, code, scope, contract_id, file_id, event_type, reason, check, context, role=None
):
    organization_id = context["organization_id"]
    contract_id, file_id = str(canonical_id(contract_id)), str(canonical_id(file_id))

    def prepare(actor):
        records = _hold(organization_id, scope, contract_id)
        sight = _Sight(actor.user, records, contract_id)
        found = [one for one in _rows(organization_id, contract_id) if str(one.row.pk) == file_id]
        if not found or not sight.lists(found[0]):
            raise ContractRefused("FILE_NOT_FOUND")
        (state,) = found
        if not sight.changes(state.row.about):
            raise CommandDenied(actor)
        check(sight, state)

        def apply(receipt, current):
            values = (FILES, state.row, receipt, current)
            if event_type == "PURGE":
                write_purge(*values, reason, receipt.operation_id, request_actor_id=current.user.pk)
            else:
                write_event(*values, event_type, reason, receipt.operation_id)

        # The reason may say what the file is, so the audit trail only says there is one.
        return Plan(
            response_body={"code": code, "file_id": file_id},
            apply=apply,
            new_snapshot=_snapshot(
                {"contract_id": contract_id, "file_id": file_id, "event": event_type}
            ),
        )

    request = {
        "contract_id": contract_id,
        "file_id": file_id,
        "event": event_type,
        "reason": reason,
    }
    return _command(command_type, scope, request, prepare, context, role=role)


def _reason(reason):
    return _words(reason, "reason", MAX_TEXT, required=True)


def mark_contract_file(*, scope, contract_id, file_id, invoice, **context):
    """Say whether a file is an invoice, which needs costs to be seen (MCS-2)."""
    if not isinstance(invoice, bool):
        raise ContractRefused("INVALID_CONTRACT", "invoice")

    def check(sight, state):
        if not sight.opens(state):
            raise ContractRefused("FILE_NOT_FOUND")
        if state.removed:
            raise ContractRefused("FILE_REMOVED")
        if state.invoice == invoice:
            raise ContractRefused("NO_CHANGE")

    event_type = "INVOICE" if invoice else "NOT_INVOICE"
    return _change(MARK, "FILE_MARKED", scope, contract_id, file_id, event_type, "", check, context)


def remove_contract_file(*, scope, contract_id, file_id, reason, **context):
    """Take a file off the contract, with a reason. The contract keeps that it was there."""

    def check(_sight, state):
        if state.removed:
            raise ContractRefused("FILE_REMOVED")

    return _change(
        REMOVE,
        "FILE_REMOVED",
        scope,
        contract_id,
        file_id,
        "REMOVE",
        _reason(reason),
        check,
        context,
    )


def purge_contract_file(*, scope, contract_id, file_id, reason, **context):
    """Delete a removed file for good (PHO-7): the copies go, the record of it stays."""

    def check(_sight, state):
        if not state.removed:
            raise ContractRefused("FILE_NOT_REMOVED")
        if state.purged:
            raise ContractRefused("FILE_PURGED")

    return _change(
        PURGE,
        "FILE_PURGED",
        scope,
        contract_id,
        file_id,
        "PURGE",
        _reason(reason),
        check,
        context,
        role=Role.ADMINISTRATOR,
    )
