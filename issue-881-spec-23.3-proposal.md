# Issue #881 — proposed SPEC 23.3.0 amendment

**Base:** owner-approved SPEC 23.2.0 for issue #880. **Applied version:** 23.3.0. The owner approved this exact CFG-2, AC-80 and OQ-145 proposal on 2026-12-31 with the reply “Approved”. The amendment is now recorded in SPEC.md in this worktree.

## §4.8 CFG-2 addition

Append the following to CFG-2.

> **Default and explicit position order.** A position revision may have an explicit `display_order` or no explicit order. In the effective vehicle layout, positions with explicit order precede positions without one and retain ascending explicit order. Positions without explicit order sort by a locale-independent natural comparison of their labels, case-insensitively, then by case-sensitive label code-point order, then by stable position identity. A natural comparison treats each contiguous run of ASCII digits as a nonnegative integer, so “Interior 2” precedes “Interior 10”; numerically equal runs are tied by their original label under the later tie rules. Compartments and vehicle systems are ordered independently. Not placed is not a position and remains after placed groups. This is presentation order only and does not change a position, checklist, kit-list, check, obligation or history.
>
> **Explicit alphabetize action.** A Supervisor or Administrator may request “Alphabetize positions” for one vehicle. Before writes, the application shows a preview of the effective active compartments and systems in their proposed order, the current order, and any excluded retired positions or future-effective position revisions. Confirmation is one audited, idempotent command with an operation id (REC-4). It appends effective-dated position revisions for the active positions in each kind, assigning consecutive explicit orders that match the preview. The command changes no label, identity, sealable designation, retirement state or item/kit placement, and never updates or deletes an earlier revision. A retry of the same operation id does not append another revision. Import continues to preserve any explicit order in the file and never invokes this action implicitly. A preview based on a layout that changed before confirmation is refused and must be previewed again.

## §3.3 permission matrix

Add a row **Preview and alphabetize a vehicle's compartments and systems** with No for Crew, Yes for Supervisor, No for Supply Officer and Yes for Administrator. Cite CFG-2 and AUD-1. It is available only to a user authorized to manage that vehicle's positions.

## §23 acceptance criterion AC-80

Add **AC-80 [C] Natural and explicit vehicle-position order**. Given a vehicle with compartments and systems using explicit and unset display orders, labels containing mixed case and numeric runs, duplicate labels, retired positions, Not placed checklist items, historical revisions and a future-effective revision, when the current layout is read, a preview is made, the layout changes before confirmation, the stale preview is confirmed, and then a fresh preview is confirmed and the command is replayed, then explicit positions retain their configured order and precede unset positions; unset positions use the CFG-2 locale-independent natural order with deterministic ties; compartments and systems each use that rule; Not placed remains separate; retired and future-effective state is identified and not silently changed; stale confirmation writes nothing; the confirmed command appends only effective-dated active-position revisions in preview order, with no history or placement rewrite; replay creates no additional revision; and a vehicle import with explicit display order preserves that order without running the action. Crew and Supply Officer are refused, while an authorized Supervisor and Administrator may preview and confirm. Tests cover Interior 2/10, case-only ties, duplicate labels, leading-zero numeric ties, empty order, retired positions, future revisions, both position kinds, imports and a concurrent layout edit.

Requirements for AC-80 are AUD-1, CFG-2, IMP-2, IMP-3, IMP-7 and REC-4.

## §24 decision register

Add **OQ-145 [Decision requested] Natural position ordering and alphabetize action**. The proposed defaults are the locale-independent ASCII-digit natural comparison above, explicit-order positions first, independent compartment/system ordering, Not placed outside position ordering, and a previewed, audited command that appends current-effective revisions for active positions only. Confirm or replace each default before implementation. No historical revision may be edited or deleted, and explicit import order is preserved.

## Approval request

The owner approved this exact text. The grouping, navigation, filtering and Priority layout changes in the #881 UI slice do not depend on this amendment. SPEC.md now includes the approved wording, OQ-145, AC-80, §25.6 record and 23.3.0 change-log entry after the issue #880 23.2.0 text.

