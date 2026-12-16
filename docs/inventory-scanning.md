# Barcode and QR scanning and labels

SPEC 10.6 CAT-9 and VW-4; [issue #583](https://github.com/JustApu/CheckYourAmbulance/issues/583). Code: `cya/inventory/scanning.py` (rules), `cya/inventory/scan_views.py` (pages).

## What a scan can be

A scan arrives as a string. A camera, a keyboard-emulating scanner and typing all produce the same string, and `scanning.resolve(user, code)` reads it in this order:

1. **A label code.** The form is `CYA` and eight base32 characters, for example `CYA7K2MQQXP`, matched without regard to case. The code is looked up in `scan_label`. A label names one item, variant, packaging unit, storage location or stock group, the last being an item or variant at a location with a lot and an expiration date.
2. **GS1 data.** The string is treated as GS1 when it has a GS1 symbology identifier (`]C1`, `]e0`, `]d2`, `]Q3`, `]J1`), a GS separator, or the bracketed human-readable form `(01)…(17)…(10)…`.
   - The GTIN (AI 01) is looked up among the catalog's active barcodes.
   - The lot (AI 10) and the expiration date (AI 17) are returned with the result. Day `00` means the last day of the month, and the century follows GS1's sliding window.
   - Other common AIs are recognized, so a code that carries them still parses, but they are not used.
3. **A catalog barcode.** The string is matched exactly, case included, against the active barcodes of the agency's catalog. A valid GTIN also matches its 8-, 12-, 13- and 14-digit equivalent forms.
4. **A GS1 code without its separators.** Some keyboard scanners drop the symbology identifier and the GS separators. A string that starts with AI 01 and a valid GTIN is then read as GS1, but only partly. Without separators, the end of a variable-length field such as the lot (AI 10) cannot be known. So the GTIN and the fixed-length fields before it, such as the expiry (AI 17), are read. The lot and everything after it are not read: the result says so, and the lot is entered by hand.

## Failure behavior

| Situation | Result |
|---|---|
| No record the user may see has the code | Reported as unknown; nothing is guessed, and there is no partial or fuzzy match (CAT-9) |
| The code names two records (equivalent GTIN forms assigned before this rule) | `AMBIGUOUS_CODE`; nothing is chosen. A user who may not see catalog items gets "unknown" instead, so they learn nothing about catalog codes |
| Malformed GS1 data: unknown AI, bad GTIN check digit, invalid date, oversized field, one AI with two values | `INVALID_GS1`; nothing is looked up |
| Empty, longer than 512 characters, or containing control characters other than GS | `INVALID_CODE` |
| Retired catalog barcode | No longer matches |
| A label's record is retired or inactive | The label still reads, and the result shows the state |
| The camera is unavailable, refused, or the browser has no barcode detector | The camera button is hidden or reports the failure; typing and keyboard scanners still work |

## Access

Reading a code is not audited, because it changes nothing. What a result shows follows IAZ-5: a record the user may not see is treated as absent, not redacted.

- **Which item a code names:** shown with catalog access, or with view stock, withdraw, manage stock or adjust at any location.
- **A location, or a stock group's location:** shown with one of the IAZ-1 permissions at that location.
- **The scan page:** needs one of the above. A refused page is audited as `SCAN_INVENTORY_CODE`.
- **The label page:** needs catalog access, or manage storage or view stock somewhere. A refused page is audited as `PRINT_INVENTORY_LABEL`.

## Labels

`scanning.issue_label` is an audited command, `SCAN_LABEL_ISSUE`, with the audit target `SCAN_LABEL`. Each kind of label needs its own permission:

| Label kind | Permission needed |
|---|---|
| Catalog item, variant or packaging unit | Catalog access |
| Storage location | Manage storage at that location |
| Stock group | View stock at that location |

A stock-group label needs an inventory item that is consumable or returnable. If the item has variants, it must name a variant. Its lot and expiration date must follow the item's policies (LOT-1): each is given when required, and left blank when not tracked.

`scan_label` rules, enforced by the database:

- **One label per target.** `target_key` is a SHA-256 of the target's identity, recomputed by a trigger and unique in the agency. A second request for the same target is refused with `LABEL_EXISTS`, and the page shows the existing label.
- **Codes are never reassigned.** The table is append-only, so a printed label always names the same record.
- **Codes are short.** Eleven characters give a Code 128 symbol of about 167 modules, roughly 5 cm at 0.3 mm, so it fits a shelf edge. The code is an opaque identifier, never a credential (VW-4).
- **Codes never collide.** A label code is never a catalog barcode. The catalog in turn refuses any barcode of the label form (`BARCODE_RESERVED`), and any GTIN already assigned in an equivalent form (`BARCODE_ASSIGNED`), so each code names one record.
- **References stay valid.** Every reference stays in the agency. A variant must belong to its item, and a packaging unit to its item or variant.

The page prints labels as Code 128 (code set B) in SVG, drawn on the server with no extra dependency, and includes the readable code and the record's name. A print stylesheet prints only the label.

## Module boundaries

All of this belongs to Inventory (TEN-7). Its routes are `inventory-scan` and `inventory-labels`, and the agency must have the Inventory module.

The Ambulance checks QR entry points for vehicles and kits (VW-4) are separate and are not changed here. Stock pages that issue the label of the group they show (#584 and later), and document forms filled by scanning (MOV-3), call `scanning.resolve` and `scanning.issue_label`.
