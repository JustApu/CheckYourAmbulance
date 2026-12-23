# Inventory imports and exports

SPEC 10.12 IRP-4; [issue #605](https://github.com/JustApu/CheckYourAmbulance/issues/605).

Code:
- `cya/inventory/imports.py`: bounded CSV/XLSX parsing, validation and rendering;
- `cya/inventory/import_planner.py`: read-only preview, state token, idempotent application;
- `cya/inventory/import_exports.py`: permission-filtered export rows;
- `cya/inventory/import_views.py`: upload, preview, confirm, templates and download pages;
- `cya/inventory/migrations/0069_inventory_imports.py`: the import-record table and subsystem
  attribution rules.

## Files and validation

Templates are available as one `.xlsx` workbook or a `.zip` of named CSV files; a single named
`.csv` is also accepted. Excel sheets and CSV files are named `catalog`, `variants`, `locations`,
`suppliers`, `units`, `barcodes`, `opening_balances`, `thresholds`, `receipts`, `receipt_lines`,
`counts`, `count_lines` and `supplier_prices`. Headers must match the template exactly.

Limits are 5,000,000 bytes, 20,000 rows, 40 columns, 4,000 characters per cell, 32 ZIP entries,
and 32 workbook sheets. XLSX expansion is capped at 50,000,000 bytes of uncompressed members. Formulas, macros, encrypted archives, path entries, unknown sheets/files,
duplicate rows, invalid headers and bad values are refused with their sheet and row. The parser
never writes. XLSX files are read with formula evaluation disabled; formula cells are refused.
Downloaded CSV/XLSX cells neutralize spreadsheet formulas, and parsing restores the exact text.

The preview validates typed values, cross-row keys (a receipt/count line needs its header, line
numbers are contiguous from 1 in order), current-state references and permissions, and reports
`CREATE`, `CHANGE` and `UNCHANGED` counts. It takes the agency lock only for reading and writes
nothing. Confirm re-uploads the same file: the preview token binds the file digest, actor, roles,
permission evidence, station zone and relevant current state. Any change, another user's token,
or a different operation's file produces `STALE_PREVIEW`.

One `INVENTORY_IMPORT` then applies every logical record in one database transaction. The shared
inventory authorizer locks the organization row, so a concurrent import cannot pass the same
preview against changed state. The command receipt is written first; a refused command rolls
back all records and their subsystem history. `import_inventory` also accepts an operation id,
so retrying a committed request with the same file replays its acknowledgement instead of
applying twice; the request digest covers the file bytes, not a fresh preview token or the display
filename.

## Record types and permissions

| Type | What is written | Permission |
|---|---|---|
| `catalog`, `variants`, `units`, `barcodes` | catalog rows and their catalog history | *catalog* at the agency root |
| `locations` | storage locations and their history | *manage storage* at the parent, or at the agency root |
| `suppliers` | suppliers and their history | *catalog* at the agency root |
| `opening_balances` | an `OPENING_BALANCE` ledger transaction per row | *manage stock* at the location; *financial manage* too for a cost |
| `thresholds` | threshold rows and `SET`/`CLEARED` events | *manage stock* at the location (agency root for agency scope) |
| `receipts`, `receipt_lines` | a posted receipt and its `RECEIPT` ledger transaction | *manage stock* at each line's location; *financial manage* for a cost; receiver must be active |
| `counts`, `count_lines` | a finished session, its worklist and lines | *manage stock* and *view stock* at the scope and each line location |
| `supplier_prices` | the supplier-item link (when needed) and append-only quotes | *financial manage* at the agency root; *catalog* too to add or change a link |

New rows get deterministic UUIDs from the agency and the row's stable key. Importing a row whose
application record already exists is `UNCHANGED` and writes no new stock or history. The
`inventory_import_record` row for each logical key stores its payload digest and target. It
also stores a public payload digest with cost fields omitted, used when the reader may see stock
but not its costs, so a cost-hidden export still re-imports unchanged without exposing or clearing
the stored cost. Reusing
a key with different typed content is refused as `IMPORT_KEY_CONFLICT`; the same key and payload
is an idempotent replay. Re-importing an export of records made in the app matches their
`opening:<id>`, `receipt:<id>` or `count:<id>` keys without creating anything.

A count never changes stock. Imported counts record the importing user as counter and the
command's instant as `counted_at`, then finish the session; opening balances and receipts use
the normal ledger posting path. Counts can reference stock created earlier in the same file or
already present. A `COUNTED` line whose stock group does not exist is refused.

## Exports

The export page offers only types the user may read. Catalog and supplier rows need *catalog*
at the root; locations need *manage storage*; stock, thresholds, receipts and counts need *view
stock* (at every receipt line for a receipt); supplier prices need *financial view* at the root.
Cost columns are emitted only where the user has *financial view* at the line's location;
otherwise the cell is blank. Only active packaging units and barcodes are exported; historical
quotes are de-duplicated by their import key. Exports use the same columns as imports, so an
unchanged export can be previewed again as an idempotent re-import.

`INVENTORY_EXPORT` is a write-free command: its audit snapshot contains only the format and
per-type counts, never the exported rows. Repeating a download with the same operation id
replays the audit receipt and re-reads the currently visible rows without a second audit entry.
Exports are capped at 20,000 rows and 20,000,000 rendered bytes. While viewing as a user or
reading during offboarding, the agency database is read-only: the download is served without an
agency command, and routing's audit log/delivery outbox records the export instead.

## Failure and recovery

Expected refusals include `STALE_PREVIEW`, `IMPORT_KEY_CONFLICT`, `PERMISSION_DENIED`,
`TOO_MANY_ROWS`, unknown references, invalid policies, duplicate rows and malformed files. They
return a bounded error; the upload is not stored or logged. Unexpected database or authorization
failures return a sanitized unavailable response and leave no partial import. Retrying with the
same operation id is safe. There is no separate `--dry-run` flag: the preview is the dry run.

Imports are limited by the command receipt/audit JSON bound as well as the parser bounds; a file
whose compact response would exceed that bound is refused before confirmation. The upload is
held only in memory for the request. Export downloads are `no-store`.

## Database rules

`inventory_import_record` is append-only, bound to its running `INVENTORY_IMPORT` receipt
(organization, non-null actor, instant and command type), and refuses update/delete. Its tenant
composite foreign keys keep it in the command's and ledger transaction's agency. Reverse
migration is refused once any import record exists.

The import command writes several records, so the existing catalog, location, supplier,
supplier-quote, ledger, receipt, count and threshold triggers also accept the running import
receipt only when its response names the affected row(s):
- `catalog_item_ids` for catalog history, `location_ids` for location history;
- `supplier_ids`, `quote_ids` and `threshold_ids` for their rows and events;
- `transaction_ids` for opening/receipt ledger transactions;
- `receipt_ids` and the `receipt_transactions` map for receipts and their events/posting;
- `count_ids` for counts, worklists, lines and events.

Those exceptions end when the success audit row exists, so a committed receipt cannot authorize
later raw writes. One import may write `CREATED` and `POSTED` for each receipt and `OPENED` and
`FINISHED` for each count; uniqueness is per command, subject and event type, not one event for
the whole command. Existing subsystem checks on snapshots, sequences, tenants, actors and
instants remain in force.

## Verification

Offline tests use synthetic records and no network. `cya.inventory.tests.test_import_parser`
covers typed CSV/XLSX parsing, bounds, formulas/macros, ZIP paths, date cells and formula-safe
round trips. `cya.inventory.tests.test_imports` covers preview read-only behavior, permission
denials, one-file dependencies, multiple records in one command, supplier event ordering,
idempotent replay/conflict, stale previews, export/re-import, app-created records, page
confirmation and export audit replay.
