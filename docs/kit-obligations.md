# Obligations per kit instance

[issue #92](https://github.com/JustApu/CheckYourAmbulance-archive/issues/92) implements [SPEC §4.2, §5.1, TIME-1 and TIME-1a, SEAL-10, §18 and §18.1](../SPEC.md) as
amended by SPEC 1.8.0 and 1.10.0 (decisions OQ-53 and OQ-54). A kit is a template; a vehicle keeps
zero, one or several instances of it; **each instance owes its own obligation**, so checking one
of several identical kits never satisfies the others. SPEC and the
[contracts](data-model-contracts.md) win if they disagree with this page.

## Physical-kit presence (issue #273)

Current expectations are generated per assigned physical kit, not from editable vehicle kit-list
counts. A checklist placement selects the kit definition to inspect; the vehicle's append-only
assignment history selects the physical instances expected. Each presence obligation pins the
kit instance and the assignment event that began its current vehicle assignment. The crew row is
shown under that unit's label, expects quantity 1, and records a zero count when the unit is
missing. Unassigned stock creates no vehicle obligation. Legacy kit-list obligations and checks
remain available for historical records.

## What exists

| Piece | Where |
|---|---|
| Append-only assignment history, guards, grants | `cya/kits/models.py`, migrations `0001_initial`, `0002_kit_guards` |
| "Which instances were in this slot on this vehicle, as the records stood" | `cya/kits/history.py` |
| Audited commands to add, move and deactivate a kit instance | `cya/kits/commands.py` |
| The kit instance in the obligation anchor | `cya/obligations/models.py`, migration `0003_kit_instance_anchor` |
| One requirement per instance | `cya/obligations/requirements.py` (`desired_at`) |
| Planning, writing, reading | `planning.py`, `generation.py`, `queries.py`, `projections.py`, `state.py` |
| Tests | `cya/kits/tests/`, `cya/obligations/tests/test_kits.py` |

## The assignment record

`kit_assignment_event` (append-only) records where a kit instance was and whether it was active:
a gapless per-kit sequence, each event strictly later than the one before, vehicle and
compartment (both set while active, both null once deactivated). An assignment takes effect when
it is recorded and is never backdated; the database refuses `effective_at` before `recorded_at`.
`kit_instance`'s vehicle, compartment and active flag are only a projection of the latest event,
updated in the same transaction. Every as-of question reads the events, never the row.

**Commands.** `add_kit_instance` creates the instance and its first event;
`record_kit_assignment` moves it (a vehicle and compartment) or deactivates it. Both need the
`manage_kit_assignment` permission (Supervisor, Supply Officer, Administrator; not Crew), run
through `run_command` (audited, idempotent on the operation id), and lock the vehicles involved
in id order before the kit, the same lock order as obligation generation. After the command
commits, those vehicles' upcoming obligations are reconciled; a failure there is logged and left
to the next `generate_obligations` run, as for requirement bindings. A caller may pass
`expected_event_id`, the latest event it showed; if the kit's latest event is any other,
`record_kit_assignment` raises `KitChanged` (a `KitError`) and appends no event; the refusal
is audited as failed (issue #277).
The Administration screens provide separate stock creation and vehicle assignment workflows,
and an organization-wide list that finds any kit and moves it in one event, including directly
from one vehicle to another.

## Storage places and movement history (issue #607)

SPEC 18.0.0 KMV-1 and KMV-2: kits stay Ambulance checks records whether or not the agency has
Inventory, and a kit's contents are never Inventory stock. A kit not on a vehicle may name where
it is stored, and any move may carry a note.

- **Record.** `kit_movement` (append-only) extends one `kit_assignment_event` with an optional
  `storage_place` (at most 200 characters) and `note` (at most 500). The command that writes the
  event writes the row, in the same transaction; a row is written only when the move names a
  place or a note. The database refuses a storage place on an event that names a vehicle, a row
  for another command's event, and any update or delete.
- **Commands.** `add_kit_instance` and `record_kit_assignment` take optional `storage_place`
  and `note`; text is stripped, and blank means none. A storage place on a move onto a vehicle,
  or on a deactivation, is refused (`KitError`); a deactivation may carry a note. The kit's current storage place is the one on its latest event, so
  moving a kit in stock to another place, or clearing its place, appends a new event. Moving to
  the same place, or adding only a note, is "already in that state". The place and note are in
  the request digest only when given, so earlier requests keep their digests. Audit snapshots
  hold no free text: only `has_storage_place` and `has_note`, when true.
- **Obligations.** A storage-only move names no vehicle: no vehicle is locked or reconciled,
  and obligation generation, which reads only the events' vehicle and compartment (TIME-1a),
  is unchanged. `kit_movement` is never read by obligation generation.
- **Screen.** On *Find and move physical kits* a move to unassigned stock can name a storage
  place (ignored when the kit moves onto a vehicle) and a note. The list shows "Unassigned
  stock, stored at …", search matches the storage place, and each row opens its movement
  history (newest first, at most 50 entries) from the append-only records.
- **Later.** The optional link from a storage place to an Inventory storage location (KMV-2)
  needs the Inventory storage locations of [issue #578](https://github.com/JustApu/CheckYourAmbulance/issues/578);
  it will be added as a nullable reference then.

## Which instances a vehicle owes

An instance is in a slot on a vehicle at an instant when its latest event effective by then is
active, on that vehicle, in a compartment of that slot (`stable_slot_id`). A checklist item names
a slot through its kit reference; the slot is the one the reference kit was **first placed in**,
so moving or deactivating the reference kit does not change what the item means.

For a due instant `D` the generator writes one obligation per instance in the slot:

- no instance, no obligation; items outside a kit are unchanged;
- an instance added later is owed only for due instants whose early window had not yet opened at
  its activation (SPEC TIME-1a): an inspection whose window is already open is not required for
  it, and an inspection already due is not backfilled, so it is owed from the next due instant;
- an instance removed, deactivated or moved stops being owed: obligations due after the removal
  are retired (even in-window), earlier ones keep their state, so a removal cannot erase a miss;
- a move is a removal plus an addition; a temporary absence is a gap with no backfill;
- a kit that leaves and returns gets a new requirement (it pins the first event of its current
  run), so its retired obligations are never revived.

The assignment history is deliberately **not** cut off at the freeze instant that protects
in-window obligations from later checklist publications (SPEC §5.7): a removal is a physical fact
and retires what is due after it. Publications still behave as before, per instance.

## The anchor

An obligation, its requirement version and its selection stream gain `kit_instance` (the real
foreign key, null outside a kit) and `kit_key`: the same id, or the all-zero UUID for no kit, as
a NOT NULL value. MariaDB `UNIQUE` treats NULLs as distinct, so two rows differing only by a
missing instance would otherwise both be allowed; with `kit_key` they cannot (SPEC §18.1 item 3).
A CHECK keeps the two columns in step. The unique keys, the three composite anchor foreign keys
and the stream trigger now include `kit_key`, and a trigger refuses a requirement for a kit item
that names no instance, or pins an event that is not that instance being active on the vehicle in
the item's slot. A non-kit requirement's id is computed exactly as before, so no existing
obligation is replaced.

## Reading, and what check linking needs

Effective obligations, the as-of projection and the state engine carry `kit_instance_id`;
`effective_selection(..., kit_instance_id=)` names an instance. [issue #74](https://github.com/JustApu/CheckYourAmbulance-archive/issues/74) links a check to the
obligation whose `kit_instance_id` equals the check's `kit_id` and to no other. State is derived
per obligation, so one instance's check cannot satisfy another's.

## Migration

`cya.kits` `0001` refuses (changing nothing) if any `kit_instance` row already exists: active kits
come only from the assignment history, an event needs a command receipt that cannot be invented
for a past action, and a kit with no history would silently owe nothing. Resolve such rows first.

`0003` adds columns with the all-zero default, so existing rows (all outside a kit) take it
from the default; no `UPDATE` runs, so the append-only triggers never fire. It drops the three anchor foreign keys and two triggers, replaces five unique keys and
recreates them against `kit_key`. **This migration refuses before changing its anchor** if any
row names a kit instance (a guard that runs first within this migration, because MariaDB DDL is
not transactional). Django may already have unapplied dependent migrations before reaching that
guard. The refusal test restores the migration leaves in a finally block and verifies the
check-record keys, indexes and append-only triggers are unchanged afterward; [issue #145](https://github.com/JustApu/CheckYourAmbulance-archive/issues/145) makes
that restoration work on dump-loaded worker databases too (see
[check-reference migration reversals](check-records.md#reversing-reference-migrations-on-cloned-test-databases)).
Without kit rows the migration reverses and re-applies cleanly, which
`cya.tests.test_audit_integrity_db` exercises for every migration.

## Not in this issue

Check-to-obligation linking and the conflict warning ([issue #74](https://github.com/JustApu/CheckYourAmbulance-archive/issues/74), [issue #75](https://github.com/JustApu/CheckYourAmbulance-archive/issues/75)); the attention state
([issue #83](https://github.com/JustApu/CheckYourAmbulance-archive/issues/83)); per-instance expiration dates (the sealed-kit
workflow, SPEC §10.1); roles beyond `manage_kit_assignment`. SPEC §23 has no numbered criterion
for kit instances: `tests/scenarios/EX-kit-instance-obligations.json` is a pending contract
citing AC-1, because adding a numbered criterion needs a SPEC amendment.

## Verification

`python manage.py test cya.kits cya.obligations --noinput` covers: two identical kits owing
separately; none owing nothing; add, remove, return, move and temporary absence; publication per
instance; as-of history; idempotent regeneration; the database guards attacked directly; the
reverse-migration refusal; command authorization, validation, replay and a concurrent-move race;
and, with `CYA_DB_SECURITY_TESTS=1`, the real runtime account.

## Sealable designations

Issue #131 slice 1 records which cabinets and kits are sealed (SPEC §10.1 SEAL-1, §10.2 CAB-1). Both commands are in `cya/kits/sealable.py`. They run through `run_command` (operation-id receipt and replay, success or failure audit) under the policy action `designate_sealable` (Supervisors and Administrators; §3.3).

| Command | Writes | Rules |
|---|---|---|
| `designate_compartment_sealable(vehicle_id, compartment_id, sealable, effective_at=None)` | a new `compartment` revision of the same slot, label copied, `sealable` set | Compartment rows are immutable, so the old value stays in history. `compartment_id` may name any revision of the slot on that vehicle. The change takes effect when recorded or at a later `effective_at`, never before the slot's latest revision; a value equal to that revision is refused. |
| `designate_kit_sealable(kit_id, sealable)` | a `kit_seal_designation` row (append-only; next in the kit's sequence) | Effective when recorded. A kit with no row is not sealed. A value equal to the kit's current designation is refused. |

`kit_sealable(organization_id, kit_ids, at)` answers which kits were sealed at an instant, from `kit_seal_designation` only, for at most 2000 kits per call. A compartment's designation at an instant is the `sealable` flag of the revision `vehicle_slots` returns for that instant.

Designations do not themselves change obligations, checks or kit assignment history. The shared seal workflow records verification, break, full inspection and reseal for designated cabinets and kits (SEAL-4, CAB-4); see the [seal command contracts](data-model-contracts.md#seal-commands-and-query-results). The paper checklist prints seal rows from the designations; see [crew inspection screens](crew-inspection-ui.md#paper-checklists-for-outages). Supervisors and Administrators change the setting on the vehicle's Compartments and systems page (a cabinet) and its Physical kit assignments page (one physical kit); see [configuration management](configuration-management.md#compartments-and-systems-cfg-2).


## Scheduled and random audits (issue #608)

SPEC 18.0.0 KAUD-1 to KAUD-9. A Supervisor or Administrator sets up audit programs on Administration, "Kit and cabinet audits" (`/administration/seal-audits/`, policy actions `manage_kit_audit_programs` and `exempt_kit_audit`). The commands are in `cya/seals/audit_programs.py`; the job is `cya/seals/audit_selection.py`, run hourly by `manage.py select_kit_audits` (timer `cya-kit-audits`).

| Command | Writes | Rules |
|---|---|---|
| `set_audit_program(program_id=None, subject, kit_definition_id, mode, period_days, select_count, select_percent, min_days)` | a `kit_audit_program` revision (`KIT_AUDIT_PROGRAM_SET`) | `subject` is `KIT_DEFINITION` (an active definition of the organization) or `CABINETS`. `PERIODIC` takes no count; `RANDOM` takes a count (1 to 2000) or a percentage (1 to 100). Period 1 to 365 days; optional `min_days` 1 to 365. A change keeps the subject, the mode and `period_days` (a different period or mode is refused, `KIT_AUDIT_PERIOD_FIXED`: start a new program; the database refuses it too); settings equal to the latest revision are refused (`NO_CHANGE`); an ended program takes no change. At most 200 active programs. |
| `end_audit_program(program_id)` | a revision with `active` false (`KIT_AUDIT_PROGRAM_END`) | Ending an ended program is refused (`NO_CHANGE`). Audits already selected stay outstanding. |
| `exempt_from_audits(kit_id or vehicle_id + slot_id, reason, days)` | a `kit_audit_exemption` (`KIT_AUDIT_EXEMPT`) | The kit or cabinet must be designated sealable now; reason nonblank, at most 4000 characters; 1 to 365 days; at most 5000 in force at once. It ends at its time and is never edited. It keeps the subject out of new selections only; it does not end an audit already selected. The audit snapshot has ids and numbers, never the reason. |

**Periods.** A program's periods run from its first revision's recorded instant. A `RANDOM` program's periods are `period_days` long. A `PERIODIC` program is evaluated daily: its periods are one day long, so every candidate is selected within about `period_days` of its last full inspection (plus up to an hour, the job's interval), never up to twice that. A program keeps its mode and period for life, so the period index never changes meaning. The job selects the current period of each active program at most once: a worker command (service `worker.kit_audit_selection`, command `SEAL_AUDIT_SELECT`, job key `["<program id>","<period index>"]`), unique per (program, period). A period with nothing to select writes nothing, and the next hourly run looks again. A period missed while the job was down is not selected afterwards. The database checks a selection's period against the program (one day for `PERIODIC`). A failure in one program or one organization is logged with a fixed code (`KIT_AUDIT_SELECT_FAILED`, `KIT_AUDIT_SELECT_REFUSED`, `KIT_AUDIT_WITHDRAW_FAILED`, `KIT_AUDIT_ORGANIZATION_FAILED`) and counted; the others still run, and the command then exits with an error.

**Candidates** (KAUD-4), read again under the organization lock with the candidates' vehicles and kits locked: for a kit definition, its active kits on an active vehicle that is not Out of Service, designated sealable, with an intact seal applied under the current designation (below), no outstanding audit and no exemption in force; for cabinets, the current sealable, unretired compartments of such vehicles on the same conditions. Unassigned reserve kits are never candidates. More than 2000 candidates is refused, not truncated.

**Weights and choice** (KAUD-2). A candidate's weight is the whole days since its current seal's reseal (paper performance time, else recorded time), at least 1; that reseal is its last full inspection, or its first seal. With `min_days`, candidates of lower weight are left out. `PERIODIC` selects every candidate whose weight is at least the period. `RANDOM` selects the count, or the percentage rounded up, capped at the number of candidates, by weighted sampling without replacement: each candidate, in recorded order, gets the key `u ** (1 / weight)` with `u` from `random.Random(seed)`, and the highest keys win (Efraimidis and Spirakis). `cya.seals.audit_selection.choose` re-derives the result from the recorded candidates and seed (KAUD-3).

**Records.** One `kit_audit_selection` row holds the program revision, the period, the candidates with their weights, the seed and the result; each selected kit or cabinet gets an `AUDIT_REQUEST` seal event naming the selection, with no actor user and no roles, and a `seal_audit.selected` notice ([notifications](notifications.md#kit-and-cabinet-audits)). From then the seal cannot substitute (SEAL-7, KAUD-6); a full inspection and reseal records `AUDIT_FULFILLED` exactly as for a manual audit, and also notifies `seal_audit.fulfilled` (KAUD-7, KAUD-9). An audit has no due date and never changes a vehicle's status (KAUD-8). The seal page shows whether an outstanding audit was selected by a program or requested manually. Each recent selection on the administration page links to a page that shows how it was made: the program revision, the period, every candidate with its weight, the seed and the result.

**Withdrawal** (KAUD-4). Each run also finds, in SQL, every outstanding audit, manual or selected, whose kit or cabinet is no longer designated sealable (or the cabinet is retired), paging by recorded time (at most 2000 withdrawals a run). A fulfilment that is a paper record of an invalidated batch does not end an audit, here as in the seal state. For each, a worker command (`SEAL_AUDIT_WITHDRAW`, job key `["<request event id>"]`) appends `AUDIT_WITHDRAWN` with reason "no longer sealable", which ends the audit. The database refuses a withdrawal while the subject is still sealable. A kit that has left every vehicle, or is inactive, cannot carry a seal event (the seal stream needs the kit on the event's vehicle), so its audit stays outstanding until it is back on a vehicle and the next run withdraws it.

**A seal from before the current designation** (SEAL-10, CAB-7; review of #608). A seal is relied on only if its reseal (paper performance time, else recorded time) is at or after the start of the current sealable designation: for a kit, its latest `kit_seal_designation` row, when that row is sealable; for a cabinet, the earliest revision of the unbroken run of sealable, unretired revisions ending at the current one. Otherwise turning the designation off (which withdraws an outstanding audit) and on again would bring the old seal back. Such a seal is not a candidate, `verify_seal` refuses it (`SEAL_PREDATES_DESIGNATION`), a nested kit seal in a cabinet is invalid, and the seal page shows it as "reseal required": break it, then fully inspect and reseal. `cya/seals/reliance.py` holds the rule.

## Kit definitions

[Issue #129](https://github.com/JustApu/CheckYourAmbulance/issues/129) part 2 adds the kit definitions of [SPEC §4.6](../SPEC.md) (KDEF-1 to KDEF-8, amendment 1.34.0): a kit type whose contents are versioned like a checklist template. The commands are in `cya/kits/definitions.py`. Each needs the policy action `manage_kit_definitions` (Supervisors and Administrators; §3.3, PERM-41) and runs through `run_command` (operation-id receipt and replay, success or failure audit). The administration screens generate stable machine keys from the name and operation ID; users need those keys only when working directly with kit-library or vehicle configuration files. File imports and exports retain the key so references remain stable when a definition is renamed.

| Command | Writes | Rules |
|---|---|---|
| `create_kit_definition(key, label)` | `kit_definition` | The key is permanent (the database refuses a change): 1 to 100 characters, a lowercase letter or digit first, then `a-z 0-9 . _ -`, unique in the organization. |
| `save_kit_definition_draft(definition_id, contents)` | the next `kit_definition_version` and its `kit_definition_item` rows | The complete content set, 1 to 500 entries, one per active item. A kit holds items only (KDEF-5): any kind except `VEHICLE_READING`, a quantity only for `QUANTITY`, a unit only for `MEASUREMENT`, outcomes including `PASSED`, and an `expiration_tracked` flag. Errors name `contents[i]`. Refused for an inactive definition. Optional inputs (issue #130 part 7), each in the request digest only when given: a content entry may give `new_item` (a label) in place of `item_id`, and the command creates the item, with the organization lock; `base_revision` refuses a save started from an older revision. |
| `publish_kit_definition_version(version_id, effective_at=None)` | `kit_definition_publication` | Effective when recorded, or later; never earlier, and strictly later than the definition's latest publication. Refused for an inactive definition, a version already published, and any revision but the working draft (CHK-2a). The database then freezes the version and its contents. |
| `restore_kit_definition_version(version_id, token)` | the next `kit_definition_version` and its rows | SPEC 23.4.0 CHK-2b: copies an earlier revision into a new working draft, leaving out inactive items. `token` comes from its preview; refused if anything changed since. |
| `discard_kit_definition_draft(version_id)` | `kit_definition_draft_discard` | SPEC 23.4.0 CHK-2c: only the working draft. The revision stays in the history and can be restored. |
| `duplicate_kit_definition(source_version_id, key, label)` | a new definition and its first draft | Copies that version's contents, with none of the original's history. |
| `set_kit_definition_active(definition_id, active)` | `kit_definition.active` | A deactivated definition cannot be drafted, published or given to a new kit; kits that have it keep it. |

`add_kit_instance` takes an optional `definition_id`. Given one, it records `kit_instance_definition` (append-only, one row per kit, fixed for the kit's life, KDEF-3) in the same command; the definition must exist and be active (the command checks under a row lock and the database insert guard checks again), and the database accepts the row only from the command that created the kit (its first `kit_assignment_event`) and only for the definition that command's receipt recorded as requested (`definition_id` in the `KIT_ADDED` body), so an existing kit can never be given a definition later, even by reusing its creation receipt. A vehicle file import (`VEHICLE_IMPORT`) that adds kits is accepted the same way: its receipt body lists each new kit with its definition, and the guard accepts only those pairs. Kits added without one, and every kit made before this part, have no definition (KDEF-8).

`version_effective_at(organization_id, definition_id, at)` answers which published version is in force at an instant.

Kit definitions now drive inspection obligations through checklist placements and physical kit assignments. Kit-library import and export is documented in [kit-library files](kit-library-files.md). The following sections describe checklist placement, assignment-based presence and content obligations, and compatibility with historical vehicle kit lists.

## Kits placed by definition and historical kit lists

[Issue #129](https://github.com/JustApu/CheckYourAmbulance/issues/129) part 4a implements checklist placements for kit definitions ([SPEC §4.6](../SPEC.md) KDEF-4). A placement names which definition to inspect, not a vehicle location or expected count.

- **Placements.** A checklist template version names the kit definitions it inspects, stored in `checklist_kit_placement`: a definition and a display order, with no compartment and no count. Placements are frozen with their version once it is published, like `checklist_item_def`.
  - **Draft:** `save_template_draft(..., placements=[{definition_id, display_order}])` validates each placement (`cya/kits/placements.py`). The definition must exist in the organization and be active and it may appear only once. Omitting `placements` keeps an existing request's digest.
  - **Publish:** `publish_template_version` refuses a placed definition that is inactive or has no published version. It locks the placed definitions until the publication commits, so a concurrent deactivation waits for it.
- **Historical vehicle kit lists.** The versioned `vehicle_kit_list_*` tables and commands remain for historical records and compatibility with older checks. They do not define current expectations, and the current administration workflow does not create or edit required-count lines. New expectations come from physical assignment history (KDEF-9 to KDEF-12 below).
- **Resolve.** `resolve_checklist` returns `placements`, one `ResolvedPlacement` per placed definition, with:
  - `lines`: legacy kit-list lines, when resolving a historical record;
  - `kits`: every instance of the definition on the vehicle at `as_of`, in any compartment, with the compartment it is in.

  Kits come from the kit assignment history (`cya/kits/history.py`, with the same `recorded_before` cutoff), never from the current kit rows, so a later move, deactivation or kit list does not change a past resolution.

## Inspections of placed kits

Issue #129 parts 4b and 4c make kits placed by definition drive inspections ([SPEC §4.6](../SPEC.md) KDEF-4, KDEF-7). Every slot-placed kit item keeps working exactly as before (KDEF-8). Each record below names exactly one content source: a `checklist_item_def`, or a placed definition's `kit_definition_item`. The database checks this.

- **Requirements and obligations** (`cya/obligations/requirements.py`, migration cya_obligations 0015):
  - For each placement at due instant `D`, every instance of the placed definition on the vehicle, in any compartment (SPEC 2.0.0 KDEF-4), owes one requirement per content entry.
  - The content comes from the definition version in force at `D`, as the records stood.
  - As for any kit item, an instance added after the window opened waits for the next due instant (TIME-1a). A version published later never changes an obligation already created (§5.7).
  - `requirement_version` pins `kit_definition_item` and `placement` instead of `item_def`. Its insert guard checks:
    - the placement belongs to the pinned publication's version;
    - the content belongs to a published version of the placed definition, for the same item;
    - the kit has the placed definition and is active on the vehicle at its pinned assignment event.
  - The pinned assignment event starts the instance's uninterrupted stay on the vehicle, so moving it between compartments starts no new requirement, while leaving and returning does (TIME-1a).
- **Checks** (`cya/checks/commands.py`, migration cya_checks 0012):
  - A check on placed content names the kit. The command resolves the content from the placement holding that kit, using the version in force when the session opened, and stores `kit_definition_item`.
  - The insert guard requires the content to belong to a definition the check's checklist version places, and the kit to have that definition and be on the vehicle, in any compartment.
  - Corrections keep the original content source. Publishing a template with placements, or a definition version, creates the item locks a check needs.
- **Deficiencies** (cya_deficiencies 0020):
  - Affected items, verification scope rows, scope expansions and check suspensions carry the same alternative.
  - A deficiency on a kit covers all of that kit's content. Compartment, item and report-time scopes include placed content too.
  - Instances come from the assignment history, kept when their fixed definition matches.
- **Crew checklist and printouts:**
  - The checklist query lists one row per kit of a placed definition for each content entry, under the compartment that kit is in; the row's `definition_id` is the content entry.
  - The outage sheet lists those kits.
  - The kit reference prints each placed definition's contents for its version in force.
- **Ad hoc requests:** a request naming a placed kit and one of its content items pins that content entry.


The obligations, checks, checklist screen, deficiency workflow and printouts now read checklist placements and physical assignments. Publishing a placement makes each assigned unit's presence and definition contents inspectable. A checklist version still needs at least one ordinary item because of the existing database publication guard.

## Kit presence

Issue #273 implements the assignment-based kit presence checks in [SPEC §4.6](../SPEC.md) (KDEF-9 to KDEF-12). Each assigned physical unit has one presence row and one presence obligation when a checklist places its definition.

- **Presence item** (`cya/kits/presence.py`, cya_kits 0009 and 0010):
  - Every kit definition has its own presence item, "<label> (present)". It is created with the definition, renamed with it, and never changes.
  - The database refuses it as kit content, and the kit-library importer never matches it by label.
- **Obligations** (`cya/obligations/requirements.py`, migration `cya_obligations 0020`):
  - For a due instant D, every instance assigned to the vehicle whose definition is placed on that checklist owes one presence obligation and one obligation per definition content item.
  - A presence requirement pins the kit instance, the event beginning its current assignment run, and the checklist placement. Its `kit_key` is the physical kit id. An unassigned stock kit creates no expectation; a unit assigned after the window opened waits until the next due instant.
- **Checks** (`cya/checks/commands.py`, migration `cya_checks 0020`):
  - The row is a Quantity check with expected quantity 1 and names its physical kit via `kit_id` plus `kit_presence=True`. Count 1 passes; count 0 fails as a missing kit. Corrections preserve the same unit.
- **Deficiencies and verification** (`cya/deficiencies`, migration `0028`):
  - A failed presence check creates a deficiency tied to the physical kit and presence item. Correction-time verification and check suspensions retain that same kit instance; the database guard checks that the presence item belongs to the instance's definition and that the instance is assigned to the vehicle.
- **Reading:** obligation, state, attention and readiness lookups key presence by the physical kit id. Historical kit-list checks remain readable under their old line key.
- **Crew screen and printouts:** the checklist shows one row per assigned kit under its physical label and current compartment; the outage sheet lists the same units.

Tests: `cya/obligations/tests/test_kit_presence.py`.
