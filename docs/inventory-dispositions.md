# Inventory dispositions

SPEC 10.8 MOV-3 and MOV-11, 10.5 IAZ-1/IAZ-2, 10.7 LED-5 and CST-2; [issue #594](https://github.com/JustApu/CheckYourAmbulance/issues/594). Code:
- `cya/inventory/dispositions.py`: the draft/post/discard commands;
- `cya/inventory/disposition_reasons.py`: the agency's reason list;
- `cya/inventory/disposition_views.py`: the pages;
- migrations `0039_dispositions` and `0040_disposition_rules` (after supplier binding `0032`, counts `0033/0034`, returns `0035/0036` and transfers `0037/0038`).

## A disposition (MOV-3, MOV-11)

A disposition writes stock off a location for a reason: expired, damaged, discarded, returned to a supplier, or another reason the agency defines. It is drafted, then posted as one `DISPOSITION` ledger transaction, or discarded. There is no return-authorization or refund workflow. Cost and history stay in the ledger.

- **Reason:** one of the agency's disposition reasons (IAZ-2). The supplier-return seed names an active supplier; no other reason takes a supplier. The reason is an accounting label: an `EXPIRED` reason does not have to match expired stock.
- **Notes:** optional, up to 2,000 characters.
- **Lines** (up to 50): item or variant, optional packaging unit, entered quantity, source location and the stock groups the user chose, with base-unit quantities.
- **No overdraw.** The picks cover the line exactly, each is no larger than its group holds, and a stock group appears once in the document. A draft never reserves stock.
- **Supplier attribution:** stored on the document and its events, and included in the immutable ledger reason, for example `Returned to supplier: Synthetic supplier`.

## Reasons (MOV-11, IAZ-2)

Every agency starts with `EXPIRED`, `DAMAGED`, `DISCARDED` and `RETURNED_TO_SUPPLIER` (`seed_key` on the seeded rows). `ensure_default_disposition_reasons` and the data migration seed them idempotently, without a command or event and without overwriting a renamed row. New agencies get them through provisioning and `create_organization`.

Inventory settings at the agency root adds, renames, reorders, deactivates and reactivates reasons. They are never deleted. A new disposition may use only an active reason; a draft keeps a reason deactivated after it was chosen and may be posted with it. The supplier-return seed is the only reason that requires a supplier; custom reasons do not. Each change is an audited command (`INVENTORY_DISPOSITION_REASON`) with an append-only event.

## Choosing stock groups (MOV-2)

The editor and `dispositions._select` use `allocation.suggest` / `allocation.validate` with `operation="DISPOSITION"`:
- suggestions stay usable-stock only (LOT-4);
- physical picks may be usable, expired, held or quarantined, but never in transit (LOT-3/4, MOV-12); a posted disposition consumes quantity holds in placement order and records the events, while item/lot holds stay active for future matching stock;
- the line's picks must be complete (`SELECTION_SHORT` is refused), no group is over-picked (`INSUFFICIENT_STOCK`), and no group appears twice in the document;
- the service computes `physical_override` from the unordered pick set versus a fresh suggestion.

## Lifecycle (LED-5)

- **Drafts hold nothing.** A draft or discarded disposition changes no balance and writes nothing to the ledger. Another posting may take the stock first.
- **Saving** checks every line's target, location, quantity and picks. An empty draft is allowed; posting needs at least one line (`DISPOSITION_HAS_NO_LINES`).
- **Posting** runs under the agency lock and revalidates the same picks. A group that has shrunk gives `INSUFFICIENT_STOCK`; a group that is no longer allowed for a disposition gives the selection reason. Then `ledger.prepare_posting` writes one `DISPOSITION` transaction with one line per pick, in document order. There is no floor-at-zero. It may be backdated under the agency's [backdating window](inventory-backdating.md); its reason serves beyond the window.
- **The document is final.** Posting sets each line's and pick's `removed` to the chosen quantity, the posted transaction and time, and a `POSTED` event. Posted and discarded documents, their lines and picks never change or delete.
- **Replay (REC-4).** The same operation id returns the original result and writes nothing more.
- **Concurrency.** Every command holds the agency lock and checks the document revision; stale revisions are refused (`STALE_REVISION`), and only a draft changes (`DISPOSITION_NOT_DRAFT`).

## Permissions (IAZ-1, IAZ-2, IAZ-5)

- **Drafting, editing, discarding and posting** need *adjust* at every line's location and *view stock* there to see the groups. An empty draft needs *adjust* at one active location or more.
- **Seeing a disposition:** a draft is seen by those who may edit it; a posted or discarded disposition by those with *view stock* at one of its lines' locations, and only those lines. Others get 404, not a redacted document. History is filtered the same way for every event, including earlier draft versions, so moving a line never exposes the old location, item or stock group to a viewer who cannot see it.
- **Candidate groups** are listed only at a line location where the viewer has *view stock*; an error never renders stock groups from a location they cannot see.
- **Reason settings** need *inventory settings* at the agency root. Reason changes are command-audited.
- Cross-tenant ids are not found, and every query is scoped to the user's agency.

## History and audit (AUD-1)

Each command appends one `inventory_disposition_event` (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`) with the header, reason and supplier names, lines and picks, and one audit event with target `INVENTORY_DISPOSITION`. Reason changes use target `INVENTORY_DISPOSITION_REASON`. The database binds events and rows to their commands, keeps history append-only, and checks that a posted disposition's ledger transaction is the posting command's `DISPOSITION` transaction with one line per pick.

Cost layers are not copied or edited: `costs`/ledger replay consumes each selected group's layers first in, first out, exactly as it does for a withdrawal (CST-2).

## Pages

- `/inventory/dispositions/`: drafts, posted and discarded dispositions the user may see.
- `/inventory/dispositions/new/`: choose the reason, supplier and lines; blank picks are filled from the usable-stock suggestion.
- `/inventory/dispositions/<id>/`: edit a draft, choose groups from the line's location (including expired/held/quarantine groups), save, post or discard; posted documents show their lines, picks and history.
- `/inventory/disposition-reasons/`: the agency's reason list and history, for users with inventory settings.

All pages are registered in `urls.py`, `INVENTORY_ROUTES`, shell navigation, view-as and cross-organization isolation fixtures. Posts are refused under view-as and offboarding read-only access.

## Database rules (`disposition_rules`)

- Tenant references for every reason, supplier, user, document, line, pick, transaction and event.
- Reasons are inserted only by their create command (a seeded default may be inserted exactly as seeded); edits and activation changes are bound to the latest event and next revision. Seeded rows carry their `seed_key`; custom rows have none.
- Dispositions start as drafts; only a draft changes, each change adds one to the revision, and posted/discarded rows are immutable. Lines and picks change only while the draft is current, through their commands; posting changes only `removed`.
- Supplier rules: only `RETURNED_TO_SUPPLIER` has a supplier, which exists in the agency (active when the command checks it); no other reason names one.
- A posted disposition names the `DISPOSITION` transaction from its `INVENTORY_DISPOSITION_POST` command, with one ledger line per pick for exactly that group and quantity. The event snapshot must equal the live header, reason/supplier names, lines and picks.
- `cya_ledger_txn_bi` also accepts a `DISPOSITION` transaction from `INVENTORY_DISPOSITION_POST` when its id is the command response's `transaction_id`.
- Audit targets `INVENTORY_DISPOSITION` and `INVENTORY_DISPOSITION_REASON` are added to the check and guard.
- Reversing is refused while dispositions, reasons, their history, their commands or their audit events exist; restore a backup or rebuild instead. The reason seed migration's own reverse removes only untouched seeded rows, or refuses.

## Failure behavior

Refusals include `INVALID_DISPOSITION`, `DISPOSITION_REASON_REQUIRED`, `DISPOSITION_REASON_NOT_FOUND`, `DISPOSITION_REASON_INACTIVE`, `SUPPLIER_REQUIRED`, `SUPPLIER_NOT_ALLOWED`, `SUPPLIER_NOT_FOUND`, `SUPPLIER_INACTIVE`, `INVALID_NOTES`, `INVALID_LINES`, `INVALID_LINE`, `INVALID_QUANTITY`, `INVALID_PICKS`, `SELECTION_REQUIRED`, `SELECTION_SHORT`, `SELECTION_EXCEEDS_REQUEST`, `DUPLICATE_STOCK_GROUP`, `INSUFFICIENT_STOCK`, `STOCK_EXPIRED`, `STOCK_HELD`, `LOCATION_QUARANTINED`, `LOCATION_NOT_POSTABLE`, `STALE_REVISION`, `DISPOSITION_NOT_DRAFT` and `DISPOSITION_HAS_NO_LINES`. A refused command changes nothing and is audited by the command infrastructure.

## Tests

Host tests (`cya.inventory.tests.test_dispositions`, `cya.inventory.tests.test_disposition_reasons`) cover draft lifecycle, reasons and suppliers, exact picks/no overdraw, expired/held/quarantine stock, shrunken or newly unusable groups at posting, permissions and tenant isolation, replay, pages, reason settings, event/audit binding, and the candidate/history visibility regressions. The cumulative CI run exercises cost replay and the migration rollback suites separately.
