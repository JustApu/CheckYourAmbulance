# R1 data model and command contracts

[issue #20](https://github.com/JustApu/CheckYourAmbulance-archive/issues/20). Design baseline: approved [SPEC 1.3.0](../SPEC.md), particularly
§3.3, §7.2, §17.7–§19 and §23. The owner approved the [issue #31](https://github.com/JustApu/CheckYourAmbulance-archive/issues/31)
clarification in SPEC 1.3.0 on 2026-10-20 (approval record: SPEC §25.6).
This document specifies interfaces to implement in subsequent issues; it is
neither application code nor a migration. SPEC wins if the documents disagree.

## 1. Physical conventions

Use MariaDB InnoDB tables (11.8, SPEC §17.5). Every organization-owned table has a non-null
`organization_id`. IDs are server-generated UUIDs stored as `CHAR(36)` with
ASCII binary collation; wire IDs use canonical lowercase UUID strings. Server
IDs are random version 4 UUIDs, except the rows a check save writes
(`check_record`, `check_obligation_link`, `command_receipt`, `audit_event`), whose
IDs are time-ordered version 7 UUIDs (RFC 9562), so that IDs created close together sort
together and consecutive new rows go to the same few recently used pages of the indexes
holding those IDs, not to random pages ([issue #278](https://github.com/JustApu/CheckYourAmbulance/issues/278)).
Where older rows keep random version 4 IDs, that range is not necessarily the end of the index.
A version 7 ID reveals its creation time to the millisecond, which the row already
records as `recorded_at`; its other 74 bits are random. Never order, compare or
classify rows by an ID's version or embedded time; client and worker operation IDs
keep their own version rules (below). User
identity is unique on `(organization_id, idp_issuer, idp_subject)`, never email.
Foreign keys include organization: each referenced table has a unique
`(organization_id, id)` key and children reference that pair. This prevents
accidental cross-organization joins without claiming multi-tenant support.
Use `ON DELETE RESTRICT ON UPDATE RESTRICT`; never cascade historical deletion.

Notation below: `id` is the primary key; `?` means nullable; `ref` is a foreign
key, not unvalidated text. All other columns are non-null. `A` tables are
append-only; `V` tables have immutable published revisions; `M` tables are
mutable headers or rebuildable projections. Names below are proposed physical
names, not existing tables. Django model names may differ; table names must be
mapped explicitly. No generic unvalidated entity-type/id pair substitutes for
a foreign key in business evidence.

Store instants in `DATETIME(6)` UTC; dates (content expiration) in `DATE`.
Server-assigned `recorded_at` and any separate effective instant are distinct.
Use a per-aggregate sequence for deterministic ordering when timestamps tie;
never order a correction chain by UUID. Histories order by `(recorded_at,
aggregate_sequence)`; child rows in one command have a deterministic ordinal.
An as-of instant includes the complete atomic command, never part of it.
Client observation times do not determine compliance. Decimal measurements use
`DECIMAL(18,6)` with a configured unit; quantities use nonnegative integers.
No floating point comparison determines exact stocking compliance.

Closed values use bounded `VARCHAR` plus `CHECK` membership constraints, not
free-form executable expressions. Booleans have `CHECK (value IN (0,1))`.
Nonempty reasons use both server validation and a trimmed-length DB check.
Text defaults: labels 200 characters, explanations 4000, notes 10000; explicit
validation rejects overflow rather than truncating it. JSON holds bounded,
schema-versioned snapshots only; relational keys, outcomes and event types
remain typed columns. Payload limits are implementation defaults, not product
decisions. Reject unknown fields and unsupported schema versions.

## 2. Table catalogue

Common historical columns: `id`, `organization_id`, `command_id` ref,
`recorded_at`, `actor_user_id` ref (nullable only for named system jobs), and
`actor_roles_at_time` JSON array. Jobs additionally identify a bounded action
and service identity. Event tables add `sequence BIGINT UNSIGNED`, unique per
aggregate. An event's command identifies its correlation ID and operation ID.
Every mutable change has an audit entry in the same transaction.

`deficiency_category` and `deficiency_severity` revisions predate these common columns. Their
configuration commands append a same-transaction `audit_event` targeted at the organization;
its new snapshot names the exact revision id, while the event's command links the receipt,
actor, roles and `recorded_at`.

### Identity and fleet

| Table | Kind | Columns and keys beyond common identity |
|---|---|---|
| `organization` | M | name, station IANA zone, active; audit all configuration revisions |
| `user` | M | idp_issuer, idp_subject, email, display_name, active; identity tuple unique; no hard delete |
| `role_grant` | A | user_id ref, role (canonical: `CREW`, `SUPERVISOR`, `SUPPLY_OFFICER`, `ADMINISTRATOR`; legacy `EMT` accepted for historical evidence and read as Crew, not for new grants), action (`GRANT`, `REVOKE`), prior_grant_id? ref; revocation is a new row, never a filled-in revoked_at |
| `custom_role` | M | name (unique per organization), active; id and organization are immutable; soft retirement preserves history |
| `custom_role_event` | A | custom_role_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence, event_type (`CREATED`, `RENAMED`, `RETIRED`), name, active, recorded_at; update/delete refused |
| `custom_role_assignment` | A | custom_role_id ref, user_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (per user and role), action (`GRANT`, `REVOKE`), prior_grant_id? ref, recorded_at; revocation is a new row, never a filled-in revoked_at |
| `maintenance_grant` | A | module (`vehicle_maintenance`, `equipment_maintenance`), group (`view`, `record_work`, `manage_rules`, `costs`, `contracts`, and `manage_equipment`, `check_equipment` and `manage_checks` for Equipment maintenance only), exactly one built-in role or custom_role_id ref, effect (`ALLOW`, `NONE` tombstone; there is no deny), revision (consecutive per role, module and group), prior_grant_id? ref, command_id ref, actor_user_id? ref, actor roles and custom role IDs at time, recorded_at; every revision is append-only |
| `maintenance_template` | A | template_key (the template's identity), module (kept by every revision; Equipment maintenance has time intervals only), name, instructions, time_amount? with time_unit (`days`, `weeks`, `months`, `years`) and time_margin_days?, distance_amount? with distance_unit (`mi`, `km`) and distance_margin?, hours_amount? and hours_margin? (at least one interval; a margin is shorter than its interval; null means the agency margin), fixed_calendar, active, reason?, revision (consecutive per template_key), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; every revision is append-only (MRL-1) |
| `maintenance_rule` | A | exactly one of vehicle_id ref and asset_id ref (a `property_asset`; both keys are in `cya_module_links`; [issue #812](https://github.com/JustApu/CheckYourAmbulance/issues/812)), command_id ref, actor_user_id ref, recorded_at; the identity only, never changed |
| `maintenance_rule_version` | A | rule_id ref, event (`CREATED`, `CHANGED`, `ENDED`, `RESTARTED`; an ended rule can only be restarted), source_template_id? ref (history only), name, instructions, time_amount? with time_unit (`days`, `weeks`, `months`, `years`) and time_margin_days?, distance_amount? with distance_unit (`mi`, `km`) and distance_margin?, hours_amount? and hours_margin? (at least one interval; a margin is shorter than its interval; null means the agency margin), fixed_calendar, active, reason?, starting point: start_on, start_odometer? with start_odometer_unit, start_hours?; revision (consecutive per rule), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; due state is derived and never stored (MDUE-1). An asset's rule has no distance, engine hours or starting reading (MRL-2), and a rule names a template of its own module only |
| `maintenance_work` | A | exactly one of vehicle_id ref and asset_id ref (both keys are in `cya_module_links`), command_id ref, actor_user_id ref, recorded_at; the identity of a posted work record only, never changed ([issue #808](https://github.com/JustApu/CheckYourAmbulance/issues/808)) |
| `maintenance_work_version` | A | work_id ref, revision (consecutive per work), event (`POSTED` first, then `CORRECTED`, `VOIDED`; nothing follows a void), reason (none when posted), kind (`PREVENTIVE`, `REPAIR`, `OTHER`), performed_at (never after recorded_at), description, either performed_by or vendor_id ref (a supplier; the key is in `cya_module_links`), odometer_reading_id? and hours_reading_id? refs to the first entry of a reading of the same vehicle (keys and rule in `cya_module_links`), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; the newest revision is in effect |
| `maintenance_completion` | A | version_id ref, rule_id ref (a rule of the work's own vehicle or asset), unique together; the rules a work version completes (MWK-5), written with the version |
| `maintenance_work_line` | A | version_id ref (the newest version), position (unique in the version), kind (`PART`; and at most one each of `LABOR`, `OTHER`, `TAX`, `TOTAL`, `INVOICE`), description (the part, or the invoice number), quantity? (of a part, or hours of labor), unit_cost? (of a part), amount? (never of a part: it is quantity times unit cost); null means unknown, not zero; read only by the costs group (MCS-1, MCS-2; [issue #809](https://github.com/JustApu/CheckYourAmbulance/issues/809)) |
| `maintenance_work_draft` | M | exactly one of vehicle_id ref and asset_id ref (never changed; no readings for an asset), revision (raised by one on each save), state (`OPEN`, `POSTED` with work_id ref, `CANCELLED`; a closed draft never changes), the work's text, vendor_id? ref, readings and costs (read only by the costs group) as typed so far, rule_ids, created_by ref, created_at, and actor_user_id ref, recorded_at and command_id ref of the last save; never deleted, and it changes nothing until posted (MWK-2) |
| `maintenance_problem_link` | A | work_id ref, problem_id ref (a problem of the work's vehicle; for an asset's work, of that asset or of any vehicle; key and rule in `cya_module_links`), revision (consecutive per pair), event (`LINKED` and `UNLINKED` in turn), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at (MWK-7) |
| `maintenance_file` | A | one of draft_id ref, work_id ref and contract_id ref, about (`vehicle`, `asset` or `both` for a contract's file, else empty; it decides who knows of the file, MCO-6), stored_file_id ref unique (a `JPEG` photo or `PDF` document its command wrote), sequence (next among the files of the work and of its draft, or of the contract; no page shows a contract's), invoice (as added; the newest `INVOICE` or `NOT_INVOICE` event says what it is now, and only the costs group opens an invoice), command_id ref, operation_id, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; only to an open draft or to work that is not voided, at most ten that are not removed (PHO-11, [issue #809](https://github.com/JustApu/CheckYourAmbulance/issues/809)) |
| `maintenance_file_event` | A | file_id ref, sequence (consecutive per file), event_type (`INVOICE`, `NOT_INVOICE`; `REMOVE` once; then `PURGE` at most once, and nothing else after a removal), reason (of a removal or purge), command_id ref, operation_id, actor_user_id ref? (null only for the restore service), service_identity and job_key (set only for `worker.photo_purge_restore`), actor roles and custom role IDs at time, recorded_at (PHO-7, PHO-11, issue #809) |
| `maintenance_setting` | A | module, time_margin_days, margin_mi?, margin_km?, margin_hours? (all three for Vehicle maintenance, none for Equipment maintenance), revision (consecutive per module), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; no row means the starting margins (MRL-8) |
| `maintenance_alert_event` | A | module (`vehicle_maintenance` or `equipment_maintenance`), rule_id ref, due-cycle key, stage (`DUE_SOON` or `OVERDUE`), outcome (`SENT`, `BASELINE`, or `BACKDATED`), command_id ref, recorded_at; unique per module, rule, cycle and stage, append-only even when no user receives an email (MAL-1, MAL-3, MAL-4) |
| `maintenance_alert` | A | event_id ref, recipient_user_id ref, unique notification_outbox_id ref; one row per recipient and event, append-only; delivery rechecks current module/view access and current rule stage and cycle (MAL-3, MAL-4) |
| `maintenance_contract` | A | id, command_id ref, actor_user_id ref, recorded_at: the identity of one warranty or service contract, shared by both maintenance modules (MCO-1, MCO-6, [issue #813](https://github.com/JustApu/CheckYourAmbulance/issues/813)) |
| `maintenance_contract_version` | A | contract_id ref, revision (consecutive), event (`CREATED`, `CHANGED`, `ENDED`; nothing follows `ENDED`), kind (`WARRANTY`, `SERVICE`), name, number, vendor_id ref (key in `cya_module_links`), ended_on? (only of `ENDED`), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; what *contracts* in either module shows |
| `maintenance_contract_reason` | A | version_id ref unique (an `ENDED` version), reason; needs *contracts* in both modules while the contract covers both (MCO-6) |
| `maintenance_contract_term` | A | contract_id ref, number (the next one for a renewal), revision (consecutive per term), start_on, end_on?, removed (final), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; not after the contract ended. Terms do not overlap: the command checks it (MCO-2) |
| `maintenance_contract_cost` | A | contract_id ref, number (of an existing term), revision (consecutive per term), amount? (NULL or no row is unknown), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; allowed after the contract ended (MCS-1) |
| `maintenance_contract_coverage` | A | contract_id ref, subject_kind (`vehicle`, `asset`), revision (consecutive per kind), text, command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at |
| `maintenance_contract_subject` | A | contract_id ref, exactly one of vehicle_id ref and asset_id ref (keys in `cya_module_links`), revision (consecutive per subject), event (`ADDED` and `REMOVED` in turn), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; the rows date the subject's cover (MCO-4) |
| `maintenance_contract_link` | A | work_id ref, contract_id ref (a contract that has or had the work's subject), revision (consecutive per pair), event (`LINKED` and `UNLINKED` in turn), command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at (MCO-5) |
| `maintenance_contract_alert_event` | A | module, contract_id ref, number and end_on of the term its cover ends with, days (the warning interval entered, 0 once expired), unique together; outcome (`SENT`, `BASELINE` for what happened while the module was off, `BACKDATED` for a term that had already ended when it was entered), command_id ref, recorded_at (MAL-1, MAL-3) |
| `maintenance_contract_alert` | A | event_id ref, recipient_user_id ref, unique notification_outbox_id ref; one row per person and event, also when the person has both modules |
| `purchasing_list_value` | A | kind (`CATEGORY`, `COST_CENTER`, `PROJECT`, `LOCATION`), command_id ref, actor_user_id ref, recorded_at; the identity of one value of an agency's Purchasing list only, never changed ([issue #622](https://github.com/JustApu/CheckYourAmbulance/issues/622)) |
| `purchasing_list_value_version` | A | value_id ref, revision (consecutive per value), event (`CREATED` first, then `CHANGED`, `RETIRED`, `RESTORED`; a retired value can only be restored, and retiring or restoring changes nothing else), name, parent_id? ref (another value of the same list, never one beneath it; at most five levels; one in use stands under one in use), address (a purchasing location always has one, no other value does), storage_location_id? ref (purchasing locations only; the key is in `cya_module_links`), active, command_id ref, actor_user_id ref, actor roles and custom role IDs at time, recorded_at; at most 1,000 values of a list are in use, and two in use in one place never have the same name without regard to capitals; the newest revision is in effect (PAL-1, PAL-3, PAL-4) |
| `purchase_allocation` | A | basis (`PERCENT`, `AMOUNT`), total (100, or the amount of the line), part_count (1 to 50), command_id ref, actor_user_id ref, actor roles at time, recorded_at; written once, after its parts, and refused unless all of them are there and add up (PAL-2) |
| `purchase_allocation_part` | A | allocation_id (no foreign key, as the parts are written first; parts without their allocation are none), ordinal (1 to 50, written in order, none after the allocation), share (more than zero; the shares add up to the total); category_id?, cost_center_id?, project_id? and location_id? refs to a value of that list, each with its name at that time; vehicle_id?, asset_id? and storage_location_id? refs (keys in `cya_module_links`), each with its name at that time, or a name alone; a part may name nothing (PAL-1, PAL-3) |
| `inventory_grant` | A | exactly one built-in role or custom_role_id ref, location_id? ref (NULL is the agency root), permission, effect (`ALLOW`, `DENY`, `NONE` tombstone), revision (consecutive per role/location/permission), prior_grant_id? ref, command_id ref, actor_user_id? ref, actor roles and custom role IDs at time, recorded_at; every revision is append-only |
| `user_preference` | M | user_id ref unique, preferred_view, needs_attention_only; per crew member across devices |
| `vehicle` | M | display_name, number?, active, key? (the VIN: 17 characters without I, O or Q, uppercase, unique per organization, set once and then immutable; SPEC 2.1.0 IMP-6); operational status is not stored here as authority |
| `compartment`, `vehicle_system` | V | stable_slot_id, vehicle_id ref, revision, label, effective_at; unique slot/revision; compartment also has sealable (SPEC 10.2 CAB-1, [issue #131](https://github.com/JustApu/CheckYourAmbulance/issues/131)), changed only by a new revision; display_order (null or ≥ 1) and retired (boolean) per revision (SPEC 4.8 CFG-2, [issue #130](https://github.com/JustApu/CheckYourAmbulance/issues/130)). Every new revision copies the fields it does not change (sealable, display_order, retired). Rows from before CFG-2 keep a null order |
| `kit_instance` | M | label, active, vehicle_id? ref, compartment_id? ref; identity retained on checks; R1 has assignment, no movement workflow |
| `kit_assignment_event` | A | kit_id ref, vehicle_id? ref, compartment_id? ref, active, effective_at, recorded_at, actor, command_id ref (SPEC amendment 1.10.0, OQ-54; implemented by [issue #92](https://github.com/JustApu/CheckYourAmbulance-archive/issues/92)); effective_at is never before recorded_at; `kit_instance`'s vehicle, compartment and active become a rebuildable projection of the latest event; `kit_movement` extends it |
| `kit_movement` | A | event_id ref (unique), kit_id ref, storage_place? (≤ 200, nonblank; only on an event with no vehicle; the command also refuses one on a deactivation), note? (≤ 500, nonblank), at least one of them, actor, command_id ref (the `KIT_ADD` or `KIT_ASSIGNMENT_RECORD` receipt that wrote the event); written by the same command as its event; the kit's current storage place is the one on its latest event; never read by obligation generation (SPEC 18.0.0 KMV-1, KMV-2, [issue #607](https://github.com/JustApu/CheckYourAmbulance/issues/607)) |
| `kit_audit_program` | V | program_id (stable), revision (consecutive from 1), subject (`KIT_DEFINITION` with kit_definition ref, or `CABINETS`), mode (`PERIODIC` or `RANDOM`), period_days 1..365, select_count 1..2000 or select_percent 1..100 (exactly one for `RANDOM`, neither for `PERIODIC`), min_days? 1..365, active, actor, command_id ref (`KIT_AUDIT_PROGRAM_SET` or `KIT_AUDIT_PROGRAM_END`). Append-only revisions: a change appends a revision, ending appends one with active false; the subject, mode and period_days are fixed by revision 1, a revision follows only an active one, and periods count from revision 1's recorded_at (one day long for `PERIODIC`, which is evaluated daily; period_days long for `RANDOM`) (SPEC 18.0.0 KAUD-1, KAUD-2, [issue #608](https://github.com/JustApu/CheckYourAmbulance/issues/608)) |
| `kit_audit_selection` | A | program_revision ref (the revision in force), program_id, period_index, period_start and period_end (checked against revision 1 and the period length), seed (32 hex), candidates (≤ 2000: subject `kit` or `slot`, id, vehicle_id, weight_days), selected (subject, id, vehicle_id), command_id ref (`SEAL_AUDIT_SELECT` by `worker.kit_audit_selection`), actor_user (always null); unique (program_id, period_index), so a period is selected once (KAUD-2, KAUD-3, [issue #608](https://github.com/JustApu/CheckYourAmbulance/issues/608)) |
| `kit_audit_exemption` | A | exactly one of kit ref, or vehicle ref with compartment_slot_id; reason (nonblank, ≤ 4000), ends_at (after recorded_at, at most 365 days later), actor, command_id ref (`KIT_AUDIT_EXEMPT`); in force while recorded_at ≤ now < ends_at; never edited, it ends at its time (KAUD-4, [issue #608](https://github.com/JustApu/CheckYourAmbulance/issues/608)) |
| `kit_seal_designation` | A | kit_id ref, sequence, prior_designation_id? ref, sealable, effective_at = recorded_at, actor, command_id ref; the latest row recorded by an instant is the kit's sealed designation then, none = not sealed (SPEC 10.1 SEAL-1, [issue #131](https://github.com/JustApu/CheckYourAmbulance/issues/131)) |
| `kit_definition` | M | key (immutable; lowercase, unique per organization), label, active, presence_item_id ref (unique, immutable; never kit content; KDEF-12); a kit type whose contents live in versions (SPEC 4.6 KDEF-1, KDEF-2, [issue #129](https://github.com/JustApu/CheckYourAmbulance/issues/129)) |
| `kit_definition_version` | V | definition_id ref, revision, created_at; unique definition/revision; published iff a `kit_definition_publication` names it, then frozen |
| `kit_definition_item` | V | version_id ref, item_id ref, display_order, instructions, kind (not `VEHICLE_READING`), expected_quantity (QUANTITY only), unit (MEASUREMENT only), measurement_rules? (JSON: lowest, highest, step or choices; MEASUREMENT only; SPEC MSL-1, MSL-2), allowed_outcomes, expiration_tracked; unique version/item; frozen with its version |
| `kit_definition_publication` | A | version_id ref (unique), effective_at ≥ recorded_at, actor, command_id ref (`KIT_DEFINITION_PUBLISH`); refused for an empty version; one definition's publications are strictly ordered by effective_at |
| `kit_instance_definition` | A | kit_id ref (unique), definition_id ref (active at insert), actor, command_id ref (the `KIT_ADD` receipt of the kit's own first `kit_assignment_event`, whose response records this definition_id as requested); the definition a kit instance has, fixed at creation (KDEF-3); none for instances made before kit definitions (KDEF-8) |
| `checklist_kit_placement` | V | checklist_version_id ref, definition_id ref (kit definition the checklist inspects), display_order; unique version/definition; no compartment and no count; frozen with its checklist version once published (SPEC 4.6 KDEF-4, [issue #129](https://github.com/JustApu/CheckYourAmbulance/issues/129)) |
| `vehicle_kit_list_version` | V | legacy vehicle count configuration retained for historical/cabinet evidence and compatibility imports; published versions remain frozen and do not generate new vehicle-presence obligations (SPEC 7.0.0 KDEF-9) |
| `vehicle_kit_requirement` | V | legacy kit-count row retained for historical/cabinet evidence and compatibility imports; it does not generate current vehicle presence obligations (KDEF-9 to KDEF-12) |
| `vehicle_kit_list_publication` | A | historical publication of a vehicle count configuration; retained for historical/cabinet evidence and compatibility imports; no current vehicle expectation is derived from the count (KDEF-9) |
| `position_key` | A | kind (`COMPARTMENT` or `SYSTEM`), stable_slot_id, key (lowercase key format); unique per organization and kind on both the slot and the key; the slot must exist; actor, command_id ref (`POSITION_KEY_SET`, `VEHICLE_IMPORT` or `POSITION_ADD`; the slot row must already exist); one key per position, never changed or removed (SPEC 2.1.0 IMP-6, [issue #129](https://github.com/JustApu/CheckYourAmbulance/issues/129)) |
| `vehicle_status_event` | A | vehicle_id ref, prior_event_id? ref, status, explanation, restrictions?; sequence unique per vehicle |
| `vehicle_activity_event` | A | vehicle_id ref, prior_event_id? ref, active, basis (`CHANGE` or `BASELINE`); sequence unique per vehicle. A baseline is only a vehicle's first event and has no user actor (its receipt names the service identity); active equals the vehicle's flag when written (SPEC 4.8 CFG-1, [issue #130](https://github.com/JustApu/CheckYourAmbulance/issues/130)) |
| `vehicle_assignment_event` | A | person_id ref, vehicle_id ref, from_vehicle_id? ref (`MOVE` only, never the same vehicle), action (`ASSIGN`, `MOVE`, `EXTEND`, `END`), ends_at (after recorded_at; none for `END`), source (`SELF` exactly when the actor is the person, `CREW`, `SUPERVISOR`), end_reason (`ENDED` or `VEHICLE_INACTIVE`, `END` only); sequence unique per person, one linear chain per person. `ASSIGN` only without a current assignment; `MOVE`, `EXTEND` and `END` only on a current one; `EXTEND` only later; `ASSIGN`, `MOVE` and `EXTEND` only to an active vehicle. Expiry writes no event (SPEC 15.4 ASG-3 to ASG-8, [issue #202](https://github.com/JustApu/CheckYourAmbulance/issues/202)) |
| `vehicle_assignment_limit` | A | revision (consecutive from 1 per organization), max_hours 1 to 168; the latest revision applies, else 24 hours (ASG-4, OQ-79) |
| `session_resume_limit` | A | revision (consecutive from 1 per organization), hours 1 to 24; the latest revision applies, else 6 hours; captured on each inspection session when it opens (SES-8, OQ-81, [issue #256](https://github.com/JustApu/CheckYourAmbulance/issues/256) Part E) |
| `expiry_warning_setting` | A | scope (`DEFAULT`, the agency default, core; `VEHICLE_CHECKS`, the Ambulance checks override; `INVENTORY`, the Inventory override, [issue #601](https://github.com/JustApu/CheckYourAmbulance/issues/601)), revision (consecutive from 1 per organization and scope), days (0 to 5 distinct whole days from 1 to 365, largest first), use_default (an override that returns to the default; never on `DEFAULT`, never with days); the latest revision per scope applies; no default revision means no intervals (SPEC 18.0.0 EXW-1, EXW-4, [issue #609](https://github.com/JustApu/CheckYourAmbulance/issues/609)) |
| `status_request` | A | vehicle_id ref, requested_status, reason, request_id? ref, action (`REQUEST`, `APPROVE`, `DENY`), decision_explanation? |

Role changes lock the affected user before reading grants; concurrent attempts
cannot double-grant or revoke an already-revoked grant. A revocation references
exactly one earlier grant for the same user and role; unique prior_grant_id
prevents duplicate revocations. Initial provisioning appends only CREW. Last-admin
checks serialize on the organization row before locking affected user rows in
ID order. Disabling the last active administrator is subject to the same guard.
No deletion frees an identity for a different person (AUTH-2).

### Checklists and requirements

[issue #55](https://github.com/JustApu/CheckYourAmbulance-archive/issues/55) implemented these tables; [where the physical schema completes or differs from the rows below](checklists-implementation.md#where-the-schema-completes-or-differs-from-the-contract-text) is recorded there.

| Table | Kind | Columns and keys beyond common identity |
|---|---|---|
| `checklist_template` | M | label, active, key? (lowercase key format, unique per organization, set once and then immutable; IMP-6); vehicle_id? ref and precedence? (SPEC 5.0.0: with a vehicle, the row is that vehicle's own checklist, the logical `vehicle_checklist` of SPEC §18, with a stable precedence ordinal ≥ 1 unique per vehicle and no key; without one, a legacy shared template, read-only after the cutover; owner and precedence set at creation, then immutable); version contents stored separately |
| `checklist_version` | V | template_id ref, revision; unique template/revision; publication is identified by its referencing publication row |
| `checklist_publication` | A | checklist_version_id ref unique, effective_at, override_version_id? ref; published versions and children frozen |
| `checklist_cutover` | A | one per organization; command ref (`CHECKLIST_CUTOVER`), recorded_at, actor; the instant the organization moved to vehicle-owned checklists (SPEC 5.0.0 §18.2): legacy templates, overrides and bindings govern only before it and accept no writes after it, vehicle checklists only from it |
| `legacy_checklist_map` | A | written only by the 5.0.0 migration (`CHECKLIST_CUTOVER` receipt): vehicle_id ref, legacy_template_id ref (a template with no owner), checklist_id ref unique (owned by that vehicle); unique vehicle/legacy template; read whenever a record naming a legacy template is read after the cutover (SPEC §18.2) |
| `legacy_version_map` | A | migration-only: checklist_version_id ref unique (a migrated vehicle checklist version), legacy_template_version_id ref, legacy_override_version_id? ref: the legacy versions it was resolved from |
| `legacy_item_def_map` | A | migration-only: item_def_id ref unique (a migrated item row), legacy_item_def_id ref (the template or override row it copies) |
| `legacy_position_map` | A | migration-only: vehicle_id ref, kind, legacy_stable_slot_id, stable_slot_id; unique vehicle/kind/legacy slot; the position must exist on that vehicle. A vehicle-local position is the pair (vehicle, stable slot), so the migration keeps each pair and the two slot ids are equal |
| `vehicle_position_key` | A | vehicle_id ref, kind, stable_slot_id, key (lowercase key format); unique vehicle/kind/slot and vehicle/kind/key; set once, then immutable; the position must exist on that vehicle (SPEC 5.0.0 IMP-6, CFG-2). `position_key` stays as legacy evidence |
| `vehicle_item_requirement` | A | SPEC 6.0.0 CHK-11 (issue #256 C1): vehicle_id ref, item_id ref, command ref (`CHECKLIST_PUBLISH`, `ITEM_REQUIREMENT_CUTOVER` or, for a duplicated vehicle's copy, `VEHICLE_DUPLICATE`), recorded_at, actor; one stock of an item on a vehicle. Its identity holds no place |
| `vehicle_item_requirement_version` | A | requirement_id ref (same vehicle_id and item_id, composite key), revision (next), effective_at (after the requirement's latest), place_kind (`COMPARTMENT`, `SYSTEM`, `NOT_PLACED`), place_slot_id? (stable slot of a position of its vehicle), compartment_id? or system_id? (the revision row named), kind, expected_quantity?, unit?, measurement_rules? (JSON: lowest, highest, step or choices; MEASUREMENT only; SPEC MSL-1, MSL-2), allowed_outcomes, expiration_tracked, bulk_eligible (false), instructions. In force from effective_at until the requirement's next version; at most one requirement in force per vehicle, item and place at any instant (§18.1 item 8, insert trigger) |
| `item_requirement_cutover` | A | one per organization; command ref (`ITEM_REQUIREMENT_CUTOVER`); the instant the organization moved to item requirements (§18.3). From it, a vehicle checklist version publishes only when each of its rows has an `item_requirement_map` row |
| `item_requirement_map` | A | written at publication of a vehicle checklist version after the cutover (`CHECKLIST_PUBLISH`) and by the migration (`ITEM_REQUIREMENT_CUTOVER`): vehicle_id ref, checklist_version_id ref, item_def_id ref unique (a row of that vehicle's checklist version), kit_content (exactly when the row is in a kit), requirement_id? ref, requirement_version_id? ref (both null exactly for kit content; otherwise a version of the row's vehicle, item and place with equal requirements, AC-42 (1)). The link of an item row to its requirement: item rows are versioned and never updated. An earlier record resolves its requirement through the row it pinned (§18.3 item 2) |
| `item` | M | stable logical item/slot identity, label, active; used across versions |
| `item_alias` | A | SPEC 15.4.0 §4.9 LOC-3 ([issue #203](https://github.com/JustApu/CheckYourAmbulance/issues/203)): item_id ref, name (1 to 60 characters), action `ADD` or `REMOVE`, sequence (1, 2, 3, ... per item; unique per item and written under the organization row lock), command ref (`ITEM_ALIAS_CHANGE`), recorded_at, actor and roles; the names in force are those added and not since removed, replayed in sequence order (two changes can share an instant); unique per item ignoring case and accents, never the item's own name, at most 10 (kept by the command under the organization row lock) |
| `checklist_item_def` | V | checklist_version_id ref, item_id ref, compartment_id? ref, system_id? ref, kit_id? ref, asset_id? ref, display_order, instructions, kind, expected_quantity?, unit?, measurement_rules? (JSON: lowest, highest, step or choices; MEASUREMENT only; SPEC MSL-1, MSL-2), allowed_outcomes, na_rule_id? ref; unique version/item; bulk_eligible reserved false |
| `vehicle_override_version` | V | vehicle_id ref, template_version_id ref, revision, publication ref? |
| `vehicle_override_item` | V | override_version_id ref, item_id ref, action (`ADD`, `REMOVE`, `REPLACE`), definition_id? ref; unique override_version/item; `REMOVE` iff definition is null, while `ADD`/`REPLACE` require one; frozen with its published override version |
| `schedule_rule` | V | revision, zone, closed recurrence type and typed parameters, early_seconds, grace_seconds, effective_at; nonnegative windows |
| `schedule_slot_name` | A | [issue #878](https://github.com/JustApu/CheckYourAmbulance/issues/878): slot (the key of `schedule_rule` rows of the organization; must exist), revision (consecutive from 1 per slot; unique per organization, slot and revision), name (1 to 100 characters), command ref (`SCHEDULE_PUBLISH` for a new slot, `SCHEDULE_RENAME`), recorded_at, actor and roles; the newest row is the name in force, and a slot without one shows a readable form of its key; no two slots of an organization show the same name, ignoring case and accents (kept by the commands under the organization row lock) |
| `conditional_rule` | V | revision, type (`CARRY_OVER_FROM_PRIOR_SHIFT`, `SEAL_SUBSTITUTION`), typed inputs, effective_at |
| `na_rule` | V | revision, administrator-defined applicability parameters, effective_at; closed validated conditions |
| `shared_satisfaction_rule` | V | revision, approver, effective_at; membership rows explicitly name source and additional requirement versions |
| `shared_satisfaction_rule_member` | A | rule_id ref, source_requirement_version_id ref, additional_requirement_version_id ref; same vehicle/item/kit scope; matches the rule's command attribution |
| `requirement_version` | A | vehicle_id ref, item_id ref, item_def_id ref, publication_id ref, override_version_id? ref, schedule_rule_id? ref, conditional_rule_id? ref, na_rule_id? ref; fully resolved version; binding/schedule are null only for an explicit ad hoc command (ADH-1) Exactly one content source: item_def_id ref, or kit_definition_item_id ref plus placement_id ref (placed kit content, requiring kit_instance_id), or kit_instance_id ref plus placement_id ref (physical kit-presence obligation, with `kit_presence=true` and the assignment event pinned); legacy kit_requirement_id ref plus placement_id ref remains readable. Item-requirement-version rows outside a kit continue to use `item_requirement_version_id` and its requirement id as `kit_key` (CHK-11). |
| `stocking_deviation` | V | vehicle_id ref, item_id ref, revision, normal_quantity, alternate_quantity, valid_from, valid_until, approver ref, explanation, prior_revision_id? ref; start < end; each extension/termination appends |

Publishing validates the complete resolved item set, freezes the version and
its definitions, and creates missing item lock rows **before** any check can
use it. Old lock rows remain for reopened sessions. Published data cannot be
edited through either Django admin or generic ORM updates. Migrations implement
freeze enforcement on the parent and its children with triggers in addition to
command validation; publication and lock preparation are one atomic command.
Draft editing is allowed only before publication and is audited.

`requirement_version` pins resolved template, overlay, schedule and rule inputs.
Obligations bind the version effective at their due instant, not the session's
version. No silent migration of old obligations on publish. The SPEC §5.7
"apply to open obligations" option is not offered (owner-decided 2026-10-23,
OQ-52); this design does not enable it.

Generation retains TIME-1's default 48-hour horizon. Pre-created obligations
can therefore need replacement **before** their early window opens. Under the
vehicle/item anchors, append the old obligation's `SUPERSEDED` determination,
the replacement obligation and an `obligation_selection` event in one atomic
command. Generation and publication use the same reconciliation: resolve the
requirement effective at D and select one obligation per
`(organization_id, vehicle_id, item_id, kit_key, due_at)`. A routine obligation is
effective only when named by the latest selection; archived rows never become additional
missed inspections. As-of queries use only selections recorded by T. ADH-1 orders
are separate non-routine obligations effective from their recorded request, with
no selection row, even when the same item/kit/due anchor has a routine obligation.
`kit_key` is the kit instance for an item inside a kit and NO_KIT otherwise, except for a kit
legacy kit-list presence obligation (SPEC 2.0.0 KDEF-12): it has no kit instance and carries its
kit list line's unit key (`cya.kits.presence.line_unit_key`: vehicle, definition and compartment
slot), so two lines of one definition are separate historical anchors. Current physical-kit
presence obligations instead key by the assigned kit instance and its assignment run (KDEF-9 to
KDEF-12); legacy rows remain readable but do not generate new expectations.

`obligation_selection` has unique keys on
`(organization_id, vehicle_id, item_id, kit_key, due_at, sequence)` and on non-null
previous_selection_id. A BEFORE INSERT trigger verifies the selected row has
the same vehicle/item/kit/D, the first selection has sequence 1 and no predecessor,
and replacements reference the current tail, increment sequence by 1, and
reference the old obligation's SUPERSEDED determination from the same command
when the predecessor selected an obligation. If it was a RETIRE event, a new
selection still follows that tail but has no supersession determination.
Handler locking plus these keys/trigger checks prevent branching: concurrent
losers roll back the whole command and rerun reconciliation. The latest event
selects at most one effective obligation even though immutable history retains
multiple requirement versions. No mutable effective flag is authoritative.

An agency's zone change (SPEC TIME-5 "Changing the zone", issue #481) retires, in its one
`SCHEDULE_ZONE_CHANGE` command, each selected routine obligation due after the instant that no one
has acted on (no determination, no check link, no seal inspection or substitution link) and whose
due instant is not an occurrence of its slot's new revision: a `SUPERSEDED` determination
(`evaluated_inputs.reason` `ZONE_CHANGED`) and a `RETIRE` selection that references it. Generation
then selects the new revision's instants. Generation's freeze rule judges a retired anchor as of
the retirement, so a retirement inside the early window is not revived
(`cya.obligations.planning._after_zone_change`).

Publication reconciles affected pre-created **pre-window** obligations in its
own transaction. Future-effective versions affect only D at or after their
effective instant. Generation re-reads publications after taking the same
locks, preventing an old generator from selecting an obsolete version after
publish. Already-created in-window or past obligations retain their selection
because the apply-to-open option is not offered (SPEC §5.7, OQ-52). A removed future
occurrence gets a RETIRE event (null selected obligation, required supersession
determination), not an invented replacement. Initial selections cannot retire;
the trigger checks nullability by event type. Reconciliation of an already
selected publication/slot is a no-op. This preserves §5.7 and TIME-1 together.

#### Equipment asset checklists (issue #833, SPEC §11.12 EQC-2 to EQC-5)

`equipment_checklist` is created with its first published version and pins one asset. The mutable
`equipment_checklist_open` row is the one-current-checklist pointer for `(organization_id,
asset_id)`. Ending a checklist appends `equipment_checklist_end` with its reason and removes the
pointer; neither checklist identity nor its history is deleted. A later checklist for the same
asset receives a new identity.

`equipment_checklist_draft` holds one mutable draft per agency and asset. Its JSON is validated
against the four flat item kinds on every save. Its optional checklist and source-version keys
must be both null for a first checklist, or both present and pinned to the current open checklist
and its latest version. Removed item identities are remembered for the life of the draft. A kind
change is a new item identity. A rename, reorder, instruction or limit change keeps the identity.

`equipment_checklist_item` is an append-only stable item identity whose kind cannot change.
`equipment_checklist_version` and `equipment_checklist_version_item` are immutable revision rows
with an effective instant and unique one-based positions. `equipment_checklist_version_publication`
is the append-only seal that makes a revision visible after it has at least one item; the database
then refuses later item inserts. The version-item keys pin its version and item to the same
organization, checklist and asset. The open pointer and draft are mutable; checklist, end, item
identity and publication rows are append-only; versions and their contents are versioned tables.

The equipment module's initial migration creates these tables. Its `0002_database_rules` migration
installs the internal composite foreign keys, including the item-kind identity pin, and the
immutable-history triggers. `cya_module_links` adds only the three composite foreign keys from
checklist, open pointer and draft to `property_asset`. Published versions can be
scheduled only after publication and a new revision cannot be scheduled at or before the latest
revision's effective instant.

#### Equipment check schedules (issue #834, SPEC §11.12 EQC-8)

`equipment_check_schedule` is a versioned table: one line of revisions for each checklist, numbered
from 1, each with the one before it (`prior_id`) and an `effective_at` later than that one's. The
event is `SET` or `ENDED`. A set schedule has a repetition (`daily`, `days_of_week`, `days` or
`months`), its first date, local due time, window and grace in seconds, and the agency's zone; only
`days_of_week` has `weekdays` (a bit for each day, Monday the lowest) and only `days` and `months`
have `every`. An end has a reason and none of these. CHECKs hold these rules. The insert trigger
holds the order, refuses a revision of an ended checklist, and ties each row to the receipt of its
own command (`EQUIPMENT_CHECK_SCHEDULE_SET`, `EQUIPMENT_CHECK_SCHEDULE_END`). No row is updated or
deleted. Composite keys with `organization_id` tie a row to its checklist and asset, and to the
revision before it.

A change of the agency's zone (issue #839, SPEC TIME-5) writes the only revisions without an
`actor_user`. The trigger accepts one only from the receipt of `SCHEDULE_ZONE_CHANGE` with the
service identity `operator.zone_change`, and only as a `SET` with the values of the revision before
it in the agency's current zone. Its `effective_at` is the change's instant, which may be before
`recorded_at`.

#### Emails about equipment checks (issue #843, SPEC MAL-1, MAL-3, EQC-16)

`equipment_check_alert_event` holds each thing that the daily email tells once, also when nobody
gets an email. It names the asset and its checklist, and either `due_at`, the due time of a check
that became overdue, or `item_id`, `observed_date` and `days`: an expiration date with the warning
interval that it reached, 0 once it passed. A CHECK allows only one of the two kinds, and a unique
key for each keeps it to one row. The outcome is `SENT`, or `BASELINE` for what happened while the
module was off. `equipment_check_alert` has one row for each person and event with its held email.

Both are append-only. Composite keys with `organization_id` tie an event to its command, checklist,
asset and item, and an alert to its event, person and email. The insert triggers accept an event
only from the receipt of `EQUIPMENT_CHECK_ALERT_DAILY` of `worker.maintenance_alerts`, with no
user, and an alert only with the held email of the same command, person and event. The migration
cannot be reversed while there is an event.

#### Equipment check templates and copies (issue #835, SPEC §11.12 EQC-6)

`equipment_check_template` is a versioned table: each row is one revision of a template, named by
`template_key` and numbered from 1. It holds the name, whether the template is in use, the items as
JSON (as a draft keeps them, without an identity) and an optional schedule as JSON without a first
date. The commands validate both with the functions that check a draft and a schedule. The insert
trigger holds the order of revisions, needs at least one item, and ties each row to the receipt of
`EQUIPMENT_CHECK_TEMPLATE_SAVE` or `EQUIPMENT_CHECK_TEMPLATE_SET_ACTIVE`. No row is updated or
deleted. No other table refers to a template: the receipt and audit record of
`EQUIPMENT_CHECK_TEMPLATE_APPLY` name the revision that was applied.

That one receipt writes the checklist, open pointer, item identities, version 1, its publication
and the first schedule revision of every asset. `EQUIPMENT_CHECKLIST_COPY` writes only a first
draft. `equipment_checklist_draft.schedule` holds the schedule that a copy brings, with its first
date; a CHECK allows it only while the draft has no checklist. Publishing that draft writes
schedule revision 1 under the `EQUIPMENT_CHECKLIST_PUBLISH` receipt. The schedule trigger accepts
the receipts of publishing and applying for revision 1 only.

#### Problems about an asset (issue #836, SPEC §11.12 EQC-11)

An asset's problem uses the tables of a vehicle's. `deficiency` names exactly one of a vehicle and
an asset, and never changes it. `deficiency_affected_item`, `verification_scope_row`,
`check_suspension` and the rows of a scope expansion each hold either the vehicle's item columns or `asset_id`, `asset_item_id` and
`asset_item_version_id`, always of the kind and the asset of their problem. The version pins the item
as its checklist held it: a correction takes the items in force then, and a row carried on from an
earlier scope keeps its version. An asset has no kits and no compartments.

The composite keys to `property_asset` and `equipment_checklist_version_item` and the rules that
need more than one module's tables are in `cya_module_links` (`0010_asset_problems`); the other
rules are in `cya_deficiencies` (`0005_asset_problem_rules`). The database asks for no built-in role
on an asset's event, because Equipment maintenance's groups decide (MAZ-6), except that only an
administrator closes or reopens a problem without verification. The events that a check causes are
accepted from a check of the same asset (`0006_asset_verification`, issue #837). Undoing the
migrations is refused while a problem about an asset exists.

#### Sessions and checks about an asset (issue #837, SPEC §11.12 EQC-1 to EQC-11)

An asset's sessions and checks use the tables of a vehicle's, and each row is about exactly one of
the two for good. No row about a vehicle was copied or rewritten.

- `inspection_session` names either `vehicle_id` and `checklist_version_id`, or `asset_id`,
  `equipment_checklist_id` and `equipment_version_id`, all immutable. The version is the one in
  force when the session opens, and the checklist has not ended. At most one session is in progress
  for one `equipment_checklist_id`, by the same end instant as for a vehicle (SES-7, SES-9).
- `check_record` names either the vehicle's item with its content source, or `asset_id`,
  `asset_item_id` and `asset_item_version_id`, the version that it is judged by. A check of an
  asset has no kit, paper entry or *Not Applicable*. It holds the place of the asset as recorded at
  the save (`place_kind`, `place_location_id`, `place_vehicle_id`, `place_name`; EQC-10) and, for an
  expiration date item, `observed_date`. Its corrections repeat all of this except the result.
- The database checks that the value and the outcome fit the kind and limits of the item (EQC-3). It
  cannot judge a date, because the day depends on the agency's time zone; the command does that.
- A first check is refused for a retired or written-off asset, after the end of the checklist, or
  with a version that is neither the session's nor in force. A correction is not (EQC-5, EQC-13).

Every such insert locks the `property_asset` row before it reads anything, so checks, starts and
ends for one asset wait for each other. The keys and rules that need another module's tables are in
`cya_module_links` (`0011_asset_checks`), the others in `cya_inspections` (`0004_asset_sessions`) and
`cya_checks` (`0005_asset_checks`). Undoing them is refused while such a row exists.

### Obligations of an asset (SPEC EQC-9, issue #838)

An `obligation` and an `obligation_selection` are about exactly one vehicle or one asset. An asset's
has no vehicle, item, requirement version, kit or `late_seconds`, and is always routine.

- `obligation` then holds `asset_id`, `asset_item_id`, `asset_item_version_id` (the version that
  governs it), `check_schedule_id` (the `equipment_check_schedule` revision) and `next_opens_at?`
  (when the next window of that revision opens). Unique by asset, item, due time, version and
  revision. early_at ≤ due_at, and grace_at is before next_opens_at; a clock change can put grace_at
  before due_at.
- `obligation_selection` holds `asset_id` and `asset_item_id`; its stream is per asset, item and due
  time. A row that was replaced can be selected again.
- The late limit is not stored. It is when the next window opens under the history of the schedule,
  so [the state](obligation-state.md#an-assets-obligation-issue-838) computes it.
- `check_obligation_link` of an asset's check has ordinal 0 only: a check counts for at most one due
  time. The database refuses a link to another asset or item, to an obligation that is not selected,
  before the window, from the next window on, and after the schedule or checklist ended or the item
  was removed. The time of the first check of the chain counts.
- A check of an asset that was recorded before its obligation existed, after a failed run, has no link and
  gets none. It counts by the time of its first check: inside the window as it opened, before the
  obligation was recorded and before the due time ended (`asset_links.made_before`). A
  `determination_check` accepts it on the same terms, and the database refuses it when it is too late, as
  it does for a link. A read as of a moment before the obligation was
  recorded shows neither.
- Both database rules know one limit only in part. Which window a later schedule opened first follows
  from its calendar and time zone, which SQL cannot compute, so they read it from the obligations of
  that schedule. While a failed run has left those out, only the command decides, from the history of
  the schedule (`asset_links.open_obligation`). The database does not refuse when they are missing: the
  first window can lie weeks ahead, and a valid check would be lost.
- `obligation_determination` of an asset has no vehicle. The roles that may complete one are a policy
  (MAZ-6), so the command decides and the trigger's role test is for vehicles only.

Each such insert locks the `property_asset` row first. The rules that need another module's tables
are in `cya_module_links` (`0012_asset_obligations`), the others in `cya_obligations`
(`0004_asset_obligations`), `cya_checks` (`0006_asset_links`) and `cya_conditions`
(`0003_asset_determinations`). Undoing them is refused while such a row exists. Since issue #841 both
rules also refuse a due time from before the asset was last restored (`cya_module_links`
`0013_asset_status`, SPEC EQC-13).

### Obligations, sessions and readings

[issue #59](https://github.com/JustApu/CheckYourAmbulance-archive/issues/59) implemented `requirement_version`, `obligation`, `obligation_selection` and `odometer_obligation`; [where the physical schema completes or differs from the rows below](obligation-generation.md#where-the-schema-completes-or-differs-from-the-contract-text) is recorded there. The `requirement_binding` table row was added by [issue #168](https://github.com/JustApu/CheckYourAmbulance/issues/168).

[issue #78](https://github.com/JustApu/CheckYourAmbulance-archive/issues/78) Part A implements the session header, participant and event tables
and a rebuildable projection; [the implemented command and storage boundary](inspection-sessions.md)
documents the Part A scope. Activity-based auto-close and session-linked checks
remain in Part B after [issue #73](https://github.com/JustApu/CheckYourAmbulance-archive/issues/73).

| Table | Kind | Columns and keys beyond common identity |
|---|---|---|
| `obligation` | A | vehicle_id ref, item_id ref, requirement_version_id ref, due_at, early_at, grace_at, late_seconds (the w_late captured at creation, never changed; SCH-2/SCH-3, [issue #80](https://github.com/JustApu/CheckYourAmbulance/issues/80)), late_limit_at (stored generated grace_at + late_seconds, indexed for late linking), late_seconds ≤ 604800 (the setting's 0–168 h range), routine flag, explanation? (required for non-routine ADH-1 orders); kit_instance_id? ref (SPEC 1.8.0, OQ-53: set for an item inside a kit, null otherwise; implemented by [issue #92](https://github.com/JustApu/CheckYourAmbulance-archive/issues/92)); unique `(vehicle_id,item_id,kit_instance_id,due_at,requirement_version_id)` with a missing kit instance compared as a value, because MariaDB `UNIQUE` treats NULLs as distinct; early_at ≤ due_at ≤ grace_at |
| `obligation_selection` | A | vehicle_id ref, item_id ref, due_at, selected_obligation_id? ref, previous_selection_id? ref, supersession_determination_id? ref, type (`SELECT`, `REPLACE`, `RETIRE`); sequence and keys as above; latest selection determines routine effectiveness; explicit non-routine orders have no selection stream |
| `obligation_determination` | A | obligation_id ref, type (waive/reinstate/supervisor-complete/invalidate/supersede), rule_id? ref, prior_determination_id? ref, explanation?, immutable evaluated-input snapshot |
| `requirement_binding` | A | vehicle_id ref, template_id ref, slot, revision, action (`BIND`, `UNBIND`), effective_at; unique vehicle/template/slot/revision; consecutive append-only revisions with strictly increasing effective instants; human actor attributed by an authorized command; latest revision in force decides whether the template is bound (SPEC §5; CFG-2, CFG-4) |
| `determination_check` | A | organization_id, receipt/time and human actor attribution; determination_id and check_id refs; unique pair; UTI completion references its supporting Unable check(s) |
| `inspection_session` | M | vehicle_id? ref with pinned checklist_version_id? ref, or asset_id? ref with equipment_checklist_id? ref and pinned equipment_version_id? ref (SPEC EQC-1), opened_at, resume_limit_hours (1 to 24, the organization's limit captured at open, SES-8); immutable header protected by trigger; cached state/activity only in separate `session_projection` |
| `session_participant` | A | session_id ref, user_id ref; unique pair |
| `session_event` | A | session_id ref, type, effective_at, persisted_activity_command_id? ref; the job's ending is stamped at the end instant E = min(A + 6h, R*), R* = max(opened_at + resume_limit_hours, A): `AUTO_INCOMPLETE` at A + 6h when that is not after R*, else `DEADLINE_INCOMPLETE` at R* (SES-9); no JOIN or REOPEN at or after R* |
| `roster_snapshot` | A | provider, fetched_at, availability, shift_start, shift_end, vehicle_id ref; normalized synthetic/stub inputs until integration is authorized |
| `roster_member` | A | snapshot_id ref, person identity ref, assignment; unique snapshot/person/assignment |
| `session_roster_correction` | A | session_id ref, snapshot_id? ref, covers_from, covers_until, resolves_correction_id? ref; member rows retain actual membership |
| `odometer_entry`, `engine_hours_entry` | A | vehicle_id ref, session_id? ref, value, unit, prior_entry_id? ref, root_entry_id ref, anomaly_confirmed, confirmation_explanation?, performed_at? (a paper reading's performance time, or with no batch the taken-at time of a reading entered in Vehicle maintenance), replaces_entry_id? ref (unique; the first entry of the maintenance reading this one replaces, MTR-3); operation_id unique per org |
| `reading_event` | A | reading type and exactly one odometer/engine_hours FK, replacement entry FK? of same kind, type (`CORRECTION`, `INVALIDATION`, or `REPLACEMENT` for a maintenance reading with a wrong taken-at time), explanation?; author/chain rules match checks |
| `odometer_obligation` | A | vehicle_id ref, scheduled inspection key, due/early/grace instants, late_seconds and generated late_limit_at as for `obligation`; unique vehicle/scheduled inspection key |
| `odometer_obligation_link` | A | obligation_id ref, entry_id ref; at most one *effective* link per obligation (an invalidated chain's link remains historical); same vehicle, eligible time; invalidation voids derived satisfaction |
| `odometer_threshold` | A | operation_id, unit (`mi` or `km`), revision, positive `max_increase` below the reading limit; unique organization/unit/revision and organization/operation; consecutive append-only revisions; latest revision per unit applies, with the configured default when none exists (ODO-3) |

State is always derived. Determination input references include all roster
corrections considered, the scheduled snapshot and fetched age, supporting
checks, rule version and decision reason. Disagreement between concurrent
session rosters fails closed until supervisor resolution; every reevaluation
appends. No roster is written back to Humanity. Vehicle-wide scope changes and
session auto-close use a precreated `vehicle_lock`; persisted session activity
and auto-close compare under the same lock so a delayed job cannot erase work.

### Checks and deficiencies

[issue #73](https://github.com/JustApu/CheckYourAmbulance-archive/issues/73) implemented `check_record` and the record-check command; [issue #76](https://github.com/JustApu/CheckYourAmbulance-archive/issues/76) adds its append-only author-correction chain and `check_event`. [Where the schema completes or differs from the contract](check-records.md#where-the-schema-completes-or-differs-from-the-contract) is recorded in the feature documentation.

[issue #80](https://github.com/JustApu/CheckYourAmbulance-archive/issues/80) implemented `deficiency_category`, `deficiency_severity`, `deficiency`, `deficiency_lock`, `deficiency_projection`, `deficiency_affected_item`, `deficiency_event`, `deficiency_evidence` and `deficiency_link` and enabled Failed and Unable to Inspect checks; [where the schema completes or differs from the contract](deficiencies.md#where-the-schema-completes-or-differs-from-the-contract) is recorded in the feature documentation.

[issue #150](https://github.com/JustApu/CheckYourAmbulance-archive/issues/150) added the `EXTENSION_REQUESTED` and `EXTENSION_DECIDED` `deficiency_event` types with `decision` and `request_event_id`, and the append-only `deficiency_age_rule` table; see [Deadline extensions, overdue and age](deficiencies.md#deadline-extensions-overdue-and-age).
[issue #152](https://github.com/JustApu/CheckYourAmbulance-archive/issues/152) added the `ADMINISTRATOR_CLOSED` and `ADMINISTRATOR_REOPENED` `deficiency_event` types with a `suspensions_ended` JSON array.

[issue #13](https://github.com/JustApu/CheckYourAmbulance/issues/13) implemented `check_suspension` and the `CHECKS_SUSPENDED` `deficiency_event` type; the four closing event types (`VERIFICATION_CLOSED`, `ADMINISTRATOR_CLOSED`, `EMPTY_SCOPE_CLOSED`, `REPORTED_IN_ERROR`) list in `suspensions_ended` exactly the suspensions in force that they end, and every other event lists none; see [Supervisor check suspension](deficiencies.md#supervisor-check-suspension) and [where the schema completes or differs](deficiencies.md#where-the-schema-completes-or-differs-from-the-contract).

[issue #32](https://github.com/JustApu/CheckYourAmbulance/issues/32) added the `SUSPENSION_ENDED` `deficiency_event` type (SPEC SUS-5): written by its own command (`DEFICIENCY_CHECK_SUSPENSION_END`) by a Supervisor or Administrator on an active deficiency, it keeps the status and lists exactly one `check_suspension` START still in force in `suspensions_ended`; that command writes the START's `END` row.

[issue #153](https://github.com/JustApu/CheckYourAmbulance-archive/issues/153) adds the `EMPTY_SCOPE_CLOSED` event and `CLOSED_UNVERIFIABLE` projection status. The distinct command may be used by a Supervisor or Administrator only when the current correction-time verification scope resolves empty; it records an explanation and no correction event. The existing Administrator-only general closure remains unchanged. The Administrator reopen event may reopen either explicit-closure status.

[issue #81](https://github.com/JustApu/CheckYourAmbulance-archive/issues/81) added the `REPORTED_IN_ERROR`, `CORRECTION_NOTICE` and `REOPENED` `deficiency_event` types (each naming its check chain in `correction_ref`) and relaxed the evidence guard so one Failed check may support several deficiencies of its vehicle; see [Corrections and invalidations](deficiencies.md#corrections-and-invalidations).

[issue #123](https://github.com/JustApu/CheckYourAmbulance-archive/issues/123) added the `SEVERITY_CHANGED` `deficiency_event` type with `previous_severity_version_id` and `severity_version_id`, and `severity_version_id` on `deficiency_projection`; see [Re-grading severity](deficiencies.md#re-grading-severity).

[issue #154](https://github.com/JustApu/CheckYourAmbulance-archive/issues/154) added `check_record.verification_for_deficiency_id` and `verification_scope_revision` (both set exactly when `purpose` is `VERIFICATION`) and the `VERIFICATION_CLOSED` and `VERIFICATION_FAILED` `deficiency_event` types with `verification_check_id`; see [Verification and automatic closure](deficiencies.md#verification-and-automatic-closure) and [Verification checks](check-records.md#verification-checks).

[issue #149](https://github.com/JustApu/CheckYourAmbulance-archive/issues/149) added the `DEPENDENCY_ENTERED`, `DEPENDENCY_REVISED`, `DEPENDENCY_ENDED` and `PROGRESS_NOTE` `deficiency_event` types with no new column (the note text is the event's `explanation`, the follow-up instant its `follow_up_at`, the status it returns to the entering event's `from_status`); see [Awaiting External Dependency and progress notes](deficiencies.md#awaiting-external-dependency-and-progress-notes).

[issue #83](https://github.com/JustApu/CheckYourAmbulance-archive/issues/83) implemented `user_preference` (one row per user: `preferred_view` NORMAL or PRIORITY, `needs_attention_only`, `updated_at`) with an audited `SAVE_VIEW_PREFERENCES` command; item attention and the checklist views are derived on demand and have no table. See [Item attention, checklist views and the view preference](attention-views.md).

[issue #79](https://github.com/JustApu/CheckYourAmbulance-archive/issues/79) implemented `odometer_entry`, `engine_hours_entry`, `odometer_obligation_link`, `reading_event` and a new `odometer_threshold` table; [where the schema completes or differs from the contract](odometer.md#where-the-schema-completes-or-differs-from-the-contract) is recorded there.

| Table | Kind | Columns and keys beyond common identity |
|---|---|---|
| `check_record` | A | operation_id, vehicle_id? ref, item_id? ref, item_def_id? ref, checklist_version_id? ref, session_id? ref, kit_id? ref, `kit_presence` boolean, asset_id? ref, asset_item_id? ref, asset_item_version_id? ref, place_kind?, place_location_id? ref, place_vehicle_id? ref, place_name?, outcome, quantity?, measurement?, observed_date?, date_reading? (`DATED`, `UNREADABLE` or `NO_UNITS`; a vehicle check only, null before SPEC 23.2.0), explanation?, client_observed_at?, roster_snapshot_id? ref, root_check_id ref, predecessor_check_id? ref, basis_check_id? ref, acknowledges_check_id? ref, purpose, verification_for_deficiency_id? ref, bulk_group_id? (must be null in R1); exactly one source: item_def_id, kit_definition_item_id (placed kit content with kit_id), physical kit presence (`kit_presence=true` with kit_id), or legacy kit_requirement_id (historical kit-list count). Physical presence checks link to obligations for that same instance. Item-requirement-version checks outside kits retain their place pin (CHK-11). |
| `check_event` | A | root_check_id ref, selected_check_id ref, type (`CORRECTION`, `INVALIDATION`), replacement_check_id? ref, explanation?, replacement_paper_entry_batch_id? ref (only on an invalidation of a check mistakenly saved in Normal mode, SPEC 8.0.0 INV-8); correction replacement unique; invalidation unique per root |
| `check_obligation_link` | A | check_id ref, obligation_id ref, ordinal, shared_rule_id? ref; unique check/obligation and check/ordinal |
| `deficiency_category` | V | stable_category_id, revision, label, supply_related, active, effective_at; admin revisions link to receipt-backed audit snapshots |
| `deficiency_severity` | V | code, revision, label, description (concise criteria), rank, active, effective_at; admin revisions link to receipt-backed audit snapshots (SPEC DEF-8) |
| `deficiency` | M | creation command/operation_id, reported_at, reporter ref, category_version_id ref, severity_version_id ref, summary, description, exactly one of vehicle_id ref and asset_id ref, item_id? ref, kit_id? ref, compartment_id? ref (a vehicle's only), asset_item_id? ref with asset_item_version_id? ref (an asset's only, a published item of its checklist); immutable creation header protected by trigger; current state only in separate `deficiency_projection` |
| `deficiency_affected_item` | A | deficiency_id ref, item_id ref, definition_id ref; materialized affected scope, unique deficiency/item/definition. Legacy kit-list presence rows may use kit_requirement_id. A failed physical kit-presence check instead records the item and kit on the immutable deficiency header; correction-time scope resolves that unit from its definition and assignment. |
| `deficiency_event` | A | deficiency_id ref, predecessor_event_id? ref, type, from_status?, to_status?, explanation?, assignee_id? ref, deadline?, proposed_deadline?, follow_up_at?, decision? (`APPROVED`, `DENIED`, `DIFFERENT_DATE`), request_event_id? ref (one decision per request), acknowledgement_until?, action_plan? (required with explanation for ESCALATION_ACKNOWLEDGED; [issue #151](https://github.com/JustApu/CheckYourAmbulance-archive/issues/151)), `suspensions_ended` (the `check_suspension` START ids a closing event ended, [issue #13](https://github.com/JustApu/CheckYourAmbulance/issues/13), or the one id an early `SUSPENSION_ENDED` ended, [issue #32](https://github.com/JustApu/CheckYourAmbulance/issues/32); empty on every other event), correction_ref?, previous_severity_version_id? ref, severity_version_id? ref (re-grade only), verification_check_id? ref (only `VERIFICATION_CLOSED` and `VERIFICATION_FAILED`, written by the verification check's own command, [issue #154](https://github.com/JustApu/CheckYourAmbulance-archive/issues/154); and `VERIFICATION_REOPENED`, naming the verification chain whose invalidation or non-Pass correction left the closing scope revision unsatisfied, [issue #155](https://github.com/JustApu/CheckYourAmbulance-archive/issues/155)); administrator close/reopen events require an explanation and have distinct event types ([issue #152](https://github.com/JustApu/CheckYourAmbulance-archive/issues/152)); `EMPTY_SCOPE_CLOSED` requires an explanation, its own receipt and Supervisor/Administrator actor ([issue #153](https://github.com/JustApu/CheckYourAmbulance-archive/issues/153)); the assignment events `ASSIGNED` (assignee only), `DEADLINE_SET` (deadline only) and `WORK_STARTED` (neither) are written by their own command types ([issue #146](https://github.com/JustApu/CheckYourAmbulance-archive/issues/146)), and `DEPENDENCY_ENTERED`, `DEPENDENCY_REVISED` (explanation and optional follow_up_at), `DEPENDENCY_ENDED` (neither) and `PROGRESS_NOTE` (the note in explanation) likewise ([issue #149](https://github.com/JustApu/CheckYourAmbulance-archive/issues/149)); unique deficiency/sequence and predecessor successor |
| `deficiency_age_rule` | A | revision, age_thresholds_days (up to five ascending), long_running_age_days?, long_running_extensions?, operation_id; administrator-set age-highlighting revisions, newest recorded by an instant applies, no defaults (SPEC DEF-6, AUD-4) |
| `deficiency_acknowledgement_rule` | A | revision, maximum_days (1–30 days, [issue #20](https://github.com/JustApu/CheckYourAmbulance/issues/20)), operation_id; administrator-set bound for acknowledgement periods; no default (SPEC DEF-7, [issue #151](https://github.com/JustApu/CheckYourAmbulance-archive/issues/151)) |
| `stored_file` | A | One immutable, non-shared processed image or PDF document record: random id, content_hash, kind (`JPEG`, a processed photo with width and height of 1 to 2048; or `PDF`, a document kept unaltered, without either, written only by `PROPERTY_INCIDENT_FILE_ADD` or `MAINTENANCE_FILE_ADD`, issues #617 and #809), size_bytes, width?, height?; never stores file bytes, client file names or filesystem paths (SPEC FS-2, PHO-10) |
| `deficiency_photo` | A | deficiency_id ref, stored_file_id ref unique, operation_id, sequence; one record per upload, including identical image bytes; immutable |
| `deficiency_photo_event` | A | photo_id ref, operation_id, sequence, type (`REMOVE`, `PURGE`), required reason; removal and purge history is retained |
| `stored_file_event` | A | stored_file_id ref, operation_id, sequence, type (`ARCHIVED`, `SERVER_COPY_REMOVED`, `SERVER_COPY_RESTORED`, `PURGED`), archive_file_id? (ending `.jpg` or `.pdf` by the file's kind); copy lifecycle only, no file bytes or local path. A file on a property incident is archived from upload and its server copy removed 30 days after the incident is resolved (`PROPERTY_INCIDENT_FILE_SERVER_COPY_REMOVE`, issue #617); after a restore its server copy is fetched again while the incident is open or resolved within 30 days (`PROPERTY_INCIDENT_FILE_SERVER_COPY_RESTORE`); `PURGED` comes from `DEFICIENCY_PHOTO_PURGE`, or from `PROPERTY_INCIDENT_FILE_PURGE` or `MAINTENANCE_FILE_PURGE` for that owner's stored file. A maintenance file's server copy is kept while its draft is open and for 30 days after it was posted or cancelled (`MAINTENANCE_FILE_SERVER_COPY_REMOVE`, `MAINTENANCE_FILE_SERVER_COPY_RESTORE`, issue #809) |
| `photo_purge_outbox` | A | exactly one owner: photo_id ref unique, incident_file_id ref unique (issue #617) or maintenance_file_id ref unique (issue #809), stored_file_id ref unique, operation_id, reason; agency-only durable purge intent, written only by its owner's purge command (`DEFICIENCY_PHOTO_PURGE`, `PROPERTY_INCIDENT_FILE_PURGE` or `MAINTENANCE_FILE_PURGE`) |
| `photo_purge_delivery` | A | outbox_id ref unique, command and time; agency-side append-only confirmation of the routing purge marker, from its outbox owner's purge command |
| `deficiency_evidence` | A | deficiency_id ref, check_id? ref, seal_inspection_item_id? ref, seal_kit_count_id? ref, note?; exactly one evidence source; evidence never removed on invalidation |
| `deficiency_link` | A | two deficiency FKs in canonical ID order, type (`ADD`, `REMOVE`), prior_link_event_id? ref; no self-link; no transferred responsibility |
| `verification_scope_row` | A | deficiency_id, correction_event_id, item_id, nullable definition_id/kit_definition_item_id/kit_requirement_id, nullable kit_instance_id, non-null instance_key (physical kit UUID or all-zero UUID for no-kit), required_after, scope_revision; unique deficiency/scope_revision/item/instance_key; a physical presence row uses only kit_instance_id; legacy kit-list presence rows use kit_requirement_id. |
| `deficiency_scope_expansion` | A | deficiency_id, event_id (SCOPE_EXPANDED or VERIFICATION_ADDED), item_id, nullable content-source ids, nullable kit_instance_id, non-null instance_key; physical presence expansions identify the instance alone, while content expansions may identify both content and instance. Included in every later correction's scope ([issue #156](https://github.com/JustApu/CheckYourAmbulance-archive/issues/156), SPEC 1.22.0). |
| `check_suspension` | A | deficiency_id ref, vehicle_id ref, item_id ref, action (`START`, `END`), starts_at, prior_suspension_id? ref, ending_deficiency_event_id? ref; exact selected scope. A physical presence suspension identifies the kit instance; legacy kit-list suspensions retain kit_requirement_id. |
| `deficiency_requirement_map` | A | SPEC 6.0.0 §18.3 item 2 (issue #256 C3): deficiency_id ref unique (a loose-item deficiency with a `deficiency_place` and no `item_requirement_version` of its own), vehicle_id ref, item_id ref, requirement_id ref, requirement_version_id ref (a version of that requirement, vehicle and item), command ref (`ITEM_REQUIREMENT_CUTOVER`). The requirement kept at the recorded place; per-place readers take the header's version first and this row otherwise |
| `deficiency_place` | A | SPEC 6.0.0 §18.3 item 2 (issue #256 C3): deficiency_id ref unique (a deficiency naming an item outside a kit: item set, kit and compartment null), vehicle_id ref and item_id ref (the deficiency's), place_kind (`COMPARTMENT`, `SYSTEM`, `NOT_PLACED`), place_slot_id? (stable slot of a position of its vehicle), compartment_id? or system_id? (the revision row named), explanation, command ref (`DEFICIENCY_PLACE_ASSIGN`, Supervisor or Administrator). The place of the stock a loose-item deficiency concerns, recorded once; the item-requirement migration refuses while a deficiency on an item kept in more than one place has none, and maps the place to the requirement kept there |

First records self-reference their root; corrections reference the same root
and the current chain tip. Enforce unique non-null predecessor_check_id so the
chain cannot fork. Corrections preserve the root's vehicle, item, author,
session and checklist identity. DB insert triggers verify root/predecessor
identity and author equality; the handler additionally rejects invalidated
chains. Invalidation requires an administrator, a nonblank reason, and a root
author different from the actor; it affects the whole chain. Do not modify
original outcome/state columns or revive predecessors.

A check links to every eligible obligation of its item (SPEC 6.0.0 SCH-5,
SCH-6): on-time links first, then late ones within `L`, each by due instant
(stable ID tie-break); ordinal 0 is the primary link and never carries a rule
(DB CHECK). The handler locks item scope and inserts ordinal 0 first; an insert
trigger rejects additional links without an existing primary, verifies the same
vehicle/item/kit scope, and refuses a shared_rule_id on a new link. Links
recorded before 6.0.0 keep their rule; no new shared-satisfaction rule can be
created (SCH-5). Only a currently
selected routine obligation or an explicit non-routine ADH-1 order for the same
vehicle/item/kit may receive a new primary link;
superseded or retired rows cannot receive one and are excluded from current
missed/overdue determination. Historical links remain available as-of T.
Checks with no eligible
obligation have zero links. Correction chains recompute links together from
the root's recorded time; correcting later does not turn an early check into
a later inspection. Historical link rows remain; effectiveness is derived.

Failed/Unable writes create a deficiency or add evidence to an explicitly
selected one atomically; the server does not silently pick a suggested match.
Unable additionally requires a reason. Deficiency category scope is evaluated
on the referenced category revision, never a client-supplied supply flag.
Assignment/deadline may be supplied only by roles authorized in SPEC §3.3;
reporting does not grant crew members assignment rights. Unassigned reports remain
visible for supervisor assignment; the UI must not manufacture an assignee.

`deficiency_event` has a closed type-specific schema. Under a deficiency lock,
validate the predecessor, actor permission and SPEC §8.2 transition before
append. DB checks enforce nonblank explanations for dependency/admin close,
and typed required fields; cross-row transition checks are backed by an insert
trigger, not a CHECK containing a subquery. Assignment, extensions, dependency
details and acknowledgement revisions remain events, never overwritten notes.

Verification materializes correction-time kit/compartment membership and the
report-time vehicle-system affected-item snapshot, including supervisor
expansions. Kit rows preserve the physical instance; passing an identical item
in another kit does not satisfy the row. Only effective Passed checks with
`purpose=VERIFICATION`, the matching deficiency and time strictly after the
correction satisfy scope. Closure, suspension-end events, audit and outbox
intent commit with the last qualifying check. Locking the deficiency serializes
concurrent last-item passes and scope expansion. Invalidation of verification
reopens in the same command and notifies assignee plus supervisors. Added scope
after closure requires a new deadline and notifies only current assignee.

The approved [issue #31](https://github.com/JustApu/CheckYourAmbulance-archive/issues/31) rule reopens a Reported-in-Error deficiency when its
COR-3/COR-4 correction chain is invalidated; evidence remains marked invalid.
It neither restores the original Failed outcome nor implies a repair. This
edge follows INV-7; other transitions follow approved §8.2.

### Sealed kits and cabinets

| Table | Kind | Columns and keys beyond common identity |
|---|---|---|
| `seal_event` | A | vehicle and exactly one kit or compartment slot; sequence, prior event, type (`BREAK`, `RESEAL`, `AUDIT_REQUEST`, `AUDIT_FULFILLED`, `AUDIT_WITHDRAWN`), marking, expiration or no-expiration flag, reason and audit request as applicable; audit_selection? ref (only on an `AUDIT_REQUEST` an audit program selected). The actor is null exactly on a selected `AUDIT_REQUEST` (receipt `SEAL_AUDIT_SELECT`) and on `AUDIT_WITHDRAWN` (receipt `SEAL_AUDIT_WITHDRAW`), both written by the `worker.kit_audit_selection` service with no roles; `AUDIT_WITHDRAWN` names the stream's pending request, has the reason "no longer sealable", and is refused while the kit or compartment is still designated sealable ([issue #608](https://github.com/JustApu/CheckYourAmbulance/issues/608); SPEC 18.0.0 KAUD-3, KAUD-4) |
| `seal_inspection` | A | reseal event, optional break and start receipt, fresh-entry and written-marking attestations |
| `seal_inspection_item` | A | inspection, item, optional kit, content source, outcome, fresh count, expiration and measurement as applicable; unique physical item per inspection; item_requirement_version_id? ref (SPEC 6.0.0 CHK-11: a loose item's requirement version; its links follow the requirement's stream like a check's) |
| `seal_inspection_obligation` | A | inspected item and obligation, with shared-satisfaction evidence when applicable |
| `seal_inspection_kit_count` | A | inspection, legacy kit-list line, attributed fresh check and count; unique inspection/line; retained for existing cabinet-seal behavior and history |
| `seal_inspection_kit_presence` | A | inspection, assigned kit, exact assignment event, presence item, attributed fresh check and count (0 or 1); unique inspection/kit |
| `seal_inspection_kit_instance` | A | certified count, kit and assignment event |
| `seal_inspection_kit_verification` | A | inspection, nested kit and its seal substitution |
| `seal_substitution` | A | vehicle, reseal event, entered marking and intact attestation |
| `seal_substitution_obligation` | A | substitution, obligation and item scope, with conditional/shared-satisfaction evidence when applicable |

Seal commands serialize on the vehicle and lock current scope, item and deficiency
inputs. A full inspection covers each current physical item, applicable legacy cabinet
kit-list lines, and assigned physical-kit presence obligations. Quantity items require
fresh counts and expiration-tracked items require dates; untracked contents do not. A
physical kit presence check must be made by the inspecting actor after the inspection
start and remain effective at reseal, and is pinned to the assignment event. A mismatch
opens a deficiency atomically while allowing reseal. The
seal expiration is the earliest tracked date, including verified nested kit seals;
if none is tracked it is marked no expiration. Substitution requires an intact,
matching, unexpired seal, no pending audit or blocking deficiency, and current
certified configuration and assignments. Evidence names the satisfied obligations;
it does not create fabricated item checks. An ordinary cabinet reseal may use a
fresh verification of an intact nested kit seal, but a pending full-content audit
requires direct inspection of every nested kit item; nested seal substitution
cannot fulfill the audit. Event-tip conflicts fail without writing.

### Paper entry

[issue #9](https://github.com/JustApu/CheckYourAmbulance/issues/9) Part B1 implements the paper-entry batch header of SPEC 8.0.0 §18.4 (LATE-1 to LATE-4); see [Paper entry](paper-entry.md). Part B2 adds `check_record.paper_entry_batch_id` and `check_record.performed_at` (both null for a live check; see [paper item checks](paper-entry.md#paper-item-checks-part-b2)). Part B3 adds the same two columns to `odometer_entry` and `engine_hours_entry` (see [paper readings](paper-entry.md#paper-readings-part-b3)). Part B4 adds them to `seal_event` (paper breaks, reseals and audit fulfilments) and `seal_substitution` (see [paper seal records](paper-entry.md#paper-seal-records-part-b4)); a paper reseal's `seal_inspection` and child rows gain no columns and reach the batch through their reseal event, and its kit-count and kit-presence rows name paper checks of the same batch (SPEC 8.5.0 LATE-7). Part B5 adds `paper_entry_invalidation_event` and `check_event.replacement_paper_entry_batch_id` (see [batch invalidation](paper-entry.md#batch-invalidation-part-b5)).

| Table | Kind | Columns and keys beyond common identity |
|---|---|---|
| `paper_entry_batch` | A | vehicle_id ref, checklist_version_id ref (the printed vehicle-checklist version: of that vehicle's own checklist, published by the entry instant and in force at the performance instant), performed_at (UTC, not after recorded_at), performed_local_date, performed_local_time, performed_zone, performed_utc_offset_minutes, performed_resolution (`EXACT`, `GAP_FORWARD`, `AMBIGUOUS_FIRST`); recorded_at and actor are the separate server entry instant and entry actor; one receipt (`PAPER_ENTRY_BATCH_RECORD`) per batch |
| `paper_entry_performer` | A | batch_id ref, performer_id ref (any user of the organization, active or not); unique batch/performer; same receipt as its batch; a performer other than the entry actor needs a Supervisor or Administrator role snapshot |
| `paper_entry_kit_version` | A | batch_id ref, kit_definition_version_id ref (printed on the kit reference: published by the entry instant, in force at the performance instant, placed by the batch's checklist version); unique batch/version; same receipt as its batch |
| `paper_entry_invalidation_event` | A | batch_id ref (unique: a batch is invalidated at most once, INV-6), explanation (mandatory, non-blank); actor a Supervisor or Administrator other than the batch's entry actor; one receipt (`PAPER_ENTRY_BATCH_INVALIDATION`) whose response body names the batch; appended only once every check, odometer and engine-hours chain of the batch is invalidated |

### Inventory storage locations

SPEC §10.4 STO-1 to STO-4 ([issue #578](https://github.com/JustApu/CheckYourAmbulance/issues/578)). The current location row is a stable-ID projection; each create, rename, move, retirement and restoration appends a receipt-linked event snapshot. Names are unique among siblings; application commands serialize hierarchy changes on the organization row, including top-level names whose nullable parent cannot be covered by MariaDB's ordinary unique index semantics. Current and historical parent references are constrained to the same organization. The event row also has same-organization references to its location, actor and command receipt, and database guards refuse event updates and deletes.

`cya.inventory` owns the model and writes. Location commands run through `run_command` and require current `manage_storage` at the parent scope whose children are changed (agency root for a top-level location); moves require it at both the old and new parent. This follows STO-2's rule that a manager controls locations beneath their scope. IAZ-7 bootstrap runs in the tenant database before the routing database records the first Inventory subscription. Its deterministic worker receipt seeds all Administrator root grants exactly once; a routing failure can leave only those harmless grants, and retry reuses that receipt. Existing subscribers created before IAZ-7 are backfilled on their first routed Inventory request when the successful bootstrap receipt is absent; a recorded receipt prevents the baseline from restoring grants after an Administrator changes them. Invalid names/kinds, duplicate sibling names, cross-agency or retired parents, cycles, and retirement of a location with active children are refused and failure-audited. Restoration requires an active parent and an available sibling name. Stock, holds, open counts and property-home occupancy are not modeled by #578; later Inventory writers must add those retirement checks before enabling those records.

### Scoped Inventory authorization

SPEC §10.5 IAZ-1 to IAZ-7 ([issue #579](https://github.com/JustApu/CheckYourAmbulance/issues/579)). TEN-7 makes custom-role identity and §10.5 grant changes core, so `cya.authorization` owns the role identity/membership commands and `cya.inventory` marks grant commands as core. Custom roles add no Crew or Ambulance-check rights. The Administrator role page exposes custom roles, and the core Inventory-access route exposes grants. The access page lists only active locations where the caller has effective `manage_access`; location names and pagination counts outside that scope are not exposed. Attempts to use the grant or explanation actions outside the caller's scope are denied and audited. When Inventory is unsubscribed, that page permits agency-root grant changes only and hides all location data; location-scoped grant commands and Inventory data routes remain unavailable. The six operational permissions are `view_stock`, `withdraw`, `manage_stock`, `adjust`, `manage_storage` and `manage_access`; catalog, financial, property, directory, settings and backdate permissions remain distinct. `resolve_access` decides `view_stock` and `manage_stock` together, within each role ([issue #686](https://github.com/JustApu/CheckYourAmbulance/issues/686)): where the role has no `view_stock` entry on the path, its `view_stock` follows its `manage_stock`; where its nearest `view_stock` entry is a DENY, it has neither. Allow still wins across roles, and the explanation names the other permission when it decided. Grant writes require scoped `manage_access`; ALLOW and a NONE that changes the target role's decision from denied to allowed additionally require the actor to hold the permission there, and a `view_stock` or `manage_stock` change that gives the target role the other one also requires the actor to hold that one there. A change is refused if it would leave no active user with root `manage_access`, including custom-role retirement/revocation, built-in role revocation and account deactivation. Each surface must resolve current roles and grants from tenant data on every request, with default deny; transfer writers use `require_transfer_access` to require `manage_stock` at both source and destination. Inventory failures to verify access fail closed and the page reports that access is unavailable. Stock, catalog, finance and property surfaces are not implemented by this foundation slice; their writers must call these helpers before exposing rows or performing writes.

| Table | Kind | Columns and keys |
|---|---|---|
| `storage_location` | M | stable id, parent? ref, name (unique among siblings), kind (`ORDINARY`, `QUARANTINE`, `IN_TRANSIT`), state (`ACTIVE`, `RETIRED`), transfer? ref (the two-stage transfer whose dispatch made the location: set exactly when the kind is `IN_TRANSIT`, never changed, tenant constrained); `IN_TRANSIT` is system-managed for two-stage transfers and cannot be selected by the location create command: one is created, active and at the top level, only by its transfer's running `INVENTORY_TRANSFER_DISPATCH`, whose transfer, which the location names, must be a two-stage draft of the same agency with no in-transit location yet (`cya_storage_location_transit_bi`); the transfer then refuses any write that does not make that location its in-transit location (`cya_inv_transfer_bu`), its name, parent and kind never change, no location is placed in it, and it is retired once, empty, by its transfer's receive or close command (`cya_storage_location_transit_bu`); the storage commands refuse it as `LOCATION_IN_TRANSIT` (issue #592); parent and organization pair are tenant constrained |
| `storage_location_event` | A | location_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per location), event_type (`CREATED`, `RENAMED`, `MOVED`, `RETIRED`, `RESTORED`), name, parent_id_at_time? ref, kind, state, recorded_at; all entity references remain in the organization; update/delete refused |
| `catalog_item` | M | stable id, internal_id (unique in the agency, in one namespace with `catalog_variant.internal_id`; enforced by command under the agency lock and by triggers), name, base_unit, optional description, category, alternate names (JSON list, at most 20) and notes, kind (`INVENTORY`, `NON_STOCK`, `SERVICE`), tracking_mode (`CONSUMABLE`, `RETURNABLE`, `INDIVIDUAL`) and lot_policy/expiry_policy (`NOT_TRACKED`, `OPTIONAL`, `REQUIRED`) present exactly for `INVENTORY` items, expiry_warning_days (null to use Inventory's intervals, or a JSON list of at most five distinct whole days from 1 to 365, largest first, enforced by a CHECK; only on `INVENTORY` items, issue #601), active, revision (optimistic concurrency); shared record (INVM-2), never deleted (CAT-1, CAT-5) |
| `catalog_variant` | M | stable id, item_id ref (tenant-paired), internal_id (shared namespace above), attributes (JSON object, 1 to 10 name/value pairs, distinct among the item's variants), optional lot_policy/expiry_policy overrides (NULL inherits the item's; only for `INVENTORY` items), notes, active, revision; stock is held as a variant or an item without variants, never a parent (CAT-2); never deleted |
| `catalog_barcode` | M | stable id, item_id ref, variant_id? ref (a variant of that item), code (printable ASCII, no spaces; compared byte for byte, so case-sensitive), state (`ACTIVE`, `RETIRED`), active_code (equals code while active, NULL once retired; unique per agency, so one active assignment per code, CAT-9), unit_conversion_id? ref (issue #581: the packaging unit the code identifies, an active unit the item or variant uses; NULL for the base unit); only ACTIVE to RETIRED is allowed, never edited or deleted |
| `catalog_event` | A | item_id ref, variant_id? ref, barcode_id? ref, supplier_item_id? ref (issue #582), unit_conversion_id? ref (issue #581), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per item), event_type (`ITEM_CREATED`, `ITEM_UPDATED`, `ITEM_DEACTIVATED`, `ITEM_REACTIVATED`, `VARIANT_CREATED`, `VARIANT_UPDATED`, `VARIANT_DEACTIVATED`, `VARIANT_REACTIVATED`, `BARCODE_ADDED`, `BARCODE_RETIRED`, and for an item's suppliers `SOURCE_ADDED`, `SOURCE_UPDATED`, `SOURCE_DEACTIVATED`, `SOURCE_REACTIVATED`, and for packaging units `UNIT_ADDED`, `UNIT_RETIRED`; retiring a unit also writes `BARCODE_RETIRED` for its barcodes in the same command), snapshot (complete post-change record), recorded_at; all references stay in the organization; update/delete refused (CAT-5) |
| `supplier` | M | stable id, name (required; name_key, its whitespace-collapsed, NFC-normalized, case-folded form, compared byte for byte and unique in the agency, the IRP-4 import match key), optional supplier_type, contact_person, email, phone, address, website, account_number and notes, service_vendor (does maintenance work, MVN-1; [issue #809](https://github.com/JustApu/CheckYourAmbulance/issues/809)), active, revision (optimistic concurrency; starts at 1, moves by one per change); shared record (INVM-2); never deleted (CAT-8), so references survive deactivation; inserted only by its running `SUPPLIER_CREATE` command, active at revision 1 (`cya_supplier_bi`: the agency's receipt whose response `supplier_id` is the row's id and that has no event yet; issue #675); id and agency never change, and any other change must move the revision by one and leave the row equal to the snapshot of its supplier's latest `supplier_event` (`cya_supplier_bu`: the update and set-active commands write the event first, then the row; issue #675) |
| `supplier_event` | A | supplier_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per supplier), event_type (`CREATED`, `UPDATED`, `DEACTIVATED`, `REACTIVATED`), snapshot (complete post-change record: exactly the nine supplier fields, service_vendor, name_key, active and revision; a snapshot from before issue #809 has no service_vendor; a `CREATED` snapshot, sequence 1 only, equals the live row; any other is at the live revision plus one, keeps what its event type does not change, and follows an event the row already took), recorded_at; all references stay in the organization; a supplier's first event, and only it, is `CREATED`; update/delete refused (issue #675) |
| `catalog_supplier_item` | M | item_id ref, optional variant_id ref (the item's own variant), variant_key (variant id or empty; unique with supplier and item, so a supplier is listed once per item or variant), supplier_id ref, supplier_item_code, active, revision; never deleted; item, variant and supplier never change; a link is added, or made active again, only while its supplier is active (command, and the `cya_catalog_source_bi`/`_bu` triggers under a share lock on the supplier row); history is the item's `catalog_event` rows (`SOURCE_*`, CATALOG_ITEM target). Quoted prices are not stored here: issue #586 adds them as dated append-only rows behind the financial grants (CAT-8, IAZ-2) |
| `unit_conversion` | M | stable id, item_id ref, variant_id? ref (the item's own variant), variant_key (variant id or empty), unit (name as entered), unit_key (whitespace-collapsed, NFC-normalized, case-folded; never the item's base unit), active_unit_key (equals unit_key while active, NULL once retired; unique with item and variant_key, so one active unit of a name per item or variant), base_quantity (whole base units in one unit, 1 to 1,000,000), base_unit (the item's base unit when added), state (`ACTIVE`, `RETIRED`); a variant uses its own units and, for a name it does not define, the item's (CAT-2, CAT-6); only ACTIVE to RETIRED is allowed, never edited or deleted (CAT-7), and retiring retires its barcodes; the item's base unit cannot change while it has an active unit; history is the item's `catalog_event` rows (`UNIT_*`, CATALOG_ITEM target). A transaction line keeps the quantity, unit, conversion id and base quantity as entered (`cya.inventory.units.entered_quantity`, LED-2; at most 1,000,000 per line, so a base quantity is at most 10^12 and fits a signed 64-bit column), so retiring or replacing a unit never changes a posted line |
| `recipient` | M | stable id, kind (`PERSON` or `ORGANIZATION`), external (an outside individual or organization; otherwise an agency member), user_id? ref (the member's user account in the same agency: set when the entry is added for an existing user, or linked later once, never changed or removed; only a member person may have one; unique in the agency), name (name_key, its whitespace-collapsed, NFC-normalized, case-folded form, flags likely duplicates and is not unique), optional email (email_key, its NFC-normalized case-folded form, compared byte for byte and unique in the agency; NULL without an email), phone and address, active, revision (optimistic concurrency); issue #612, SPEC 10.13 PROP-4; the directory permission at the agency root (IAZ-2); not a personnel or HR record; never deleted, so an inactive recipient keeps their history and outstanding property |
| `stock_balance` | M | stable id, item_id ref, variant_id? ref (a variant of the item; NULL only for an item without variants), location_id ref, lot (blank when none; binary collation, so lots differing only in case are different groups), expiry? (date), group_key (SHA-256 of item, variant, location, expiry and lot, recomputed by the `cya_stock_balance_bi` trigger; unique in the agency), quantity (base units, never negative); issue #584, SPEC 10.7 LED-3, LOT-2: one row per stock group, a projection of the ledger. Created empty by a posting for an inventory item that is consumable or returnable (never an individually tracked asset, PROP-5); its identity never changes, it is never deleted, and `cya_stock_balance_bu` refuses any quantity other than the sum of the group's `ledger_line` rows, so only a posting (`cya_ledger_txn_ai`, when the transaction seals its lines) moves it |
| `inventory_receipt` | M | stable id, status (`DRAFT`, `POSTED`, `DISCARDED`; starts `DRAFT` at revision 1), source_type (`SUPPLIER`, `OTHER`), supplier_id? ref (exactly for `SUPPLIER`), source_text (required exactly for `OTHER`, up to 200), receipt_type_id ref (a receipt type of the agency, issue #668: active when the receipt is created or its type changes; a draft keeps, and may post, a type deactivated since; the `cya_inv_receipt_bi`/`_bu` triggers check it under a share lock on the type row), received_on (document date, not after the agency's date; informational), reference, notes, receiver_id ref (an active user when saved), created_by_id ref, created_at (the creator and creation time are the creating command's actor and recorded_at, and never change; issue #684), revision (moves by one per change), posted_transaction_id? ref (unique; exactly when posted: a `RECEIPT` transaction of the `INVENTORY_RECEIPT_POST` command, or of the `INVENTORY_IMPORT` command whose `receipt_transactions` map names it for this receipt, whose lines and cost layers match the receipt's lines), posted_at? (exactly when posted; the transaction's recorded_at); inserted only by its running `INVENTORY_RECEIPT_CREATE` command (`cya_inv_receipt_bi`: the agency's receipt whose response `receipt_id` is the row's id, whose actor and recorded_at are the row's creator and creation time, and that has no `inventory_receipt_event` yet; issue #684), or by an `INVENTORY_IMPORT` whose response names it; changes only while `DRAFT`, posting and discarding change no other detail; never deleted (issue #587, SPEC 10.8 MOV-1, 10.7 LED-5) |
| `receipt_type` | M | stable id, name (up to 100; name_key, its whitespace-collapsed, NFC-normalized, case-folded form, compared byte for byte and unique in the agency), sort_order (0 to 1,000,000; the list is ordered by sort order, then name), active, seed_key? (`PURCHASE`, `DONATION` or `OTHER` on the three seeded rows, compared byte for byte (binary collation), unique in the agency; NULL for types the agency added; never changes), revision (optimistic concurrency; starts at 1, moves by one per change); inserted only by its `RECEIPT_TYPE_CREATE` command (a row without seed_key needs that command's receipt in the agency naming its id, active at revision 1) or as a seeded default (exactly its key's name, name_key and sort order, active, at revision 1) (`cya_receipt_type_bi`); id, agency and seed_key never change, and any other change must move the revision by one and leave the row equal to the snapshot of its type's latest `receipt_type_event` (`cya_receipt_type_bu`: the update and set-active commands write the event first, then the row); every agency is seeded with Purchase, Donation and Other, matched by seed_key so seeding again neither duplicates nor overwrites; managed by catalog management at the agency root; deactivated, never deleted, so receipts keep their type (issue #668, SPEC 10.8 MOV-1, 10.5 IAZ-2) |
| `inventory_receipt_line` | M | stable id, receipt_id ref, line_number (from 1, unique per receipt), item_id ref, variant_id? ref (of the item), unit_conversion_id? ref (of the item or that variant; NULL is the base unit), quantity (entered units, at least 1), location_id ref, lot (binary), expiry?, unit_cost? (per entered unit, not negative; NULL is unknown, CST-1), cost_author_id? ref (a user of the agency: who entered or last changed the known cost, with financial manage at the line's location then; NULL for an unknown cost and for costs saved before issue #667), cost_stale (a cost-affecting field, item or variant, unit, quantity, location, lot or expiry, changed after the cost was given, even back to its old value; cleared by giving the cost again, or by the cost becoming unknown; false for an unknown cost); a user without financial manage at the line's location may post its known cost only when it has an author and is not stale (MOV-1, CST-3, issue #667); a direct update never sets, changes or clears a cost author, clears a stale cost only by making the cost unknown (possible only for a cost without an author, saved before issue #667), and marks a costed line stale when a cost-affecting field or the cost changes (`cya_inv_receipt_line_bu`); written, changed and removed only while its receipt is `DRAFT` (issue #587) |
| `ledger_transaction` | A | stable id, transaction_type (`RECEIPT`, `OPENING_BALANCE`, `RETURN`, `WITHDRAWAL`, `TRANSFER`, `DISPOSITION`, `TRANSIT_SHORTFALL` (a two-stage transfer's write-off of what never arrived, negative lines at its in-transit location only, issue #592), and `PROPERTY_ASSIGN` out of and `PROPERTY_RETURN` into a location for a returnable quantity's assignment, issue #613, and `CORRECTION`, a guided correction's reversal, issue #596, and `COUNT_ADJUSTMENT`, a reconciled count line's adjustment, issue #599), effective_at (never after recorded_at; earlier than the agency's backdating window only with the *backdate beyond window* permission at every affected location and a reason, LCR-3, issue #597), recorded_at, command_id ref (the operation's receipt: its actor and recorded_at), actor_user_id ref, actor built-in and custom role snapshots, destination (MOV-4, withdrawals only: `AMBULANCE`, `TRAINING`, `STATION`, `EVENT`, `DONATION`, `CUSTOM`, `OTHER`; `OTHER` needs destination_text; a withdrawal document's posting records a custom destination's name or the vehicle's name in destination_text, issue #590), reason (required for a disposal, MOV-11, and for a backdated posting), line_count; written after its lines, it seals them: `cya_ledger_txn_bi` refuses it unless exactly line_count lines numbered from 1 are present, each in its agency, at its instant and in the direction its type allows (a transfer's lines come in opposite legs, same item, variant, lot and expiry with the ends swapped and the opposite quantity, and sum to zero for each), and then no line can be added or removed, corrects_id? ref (LCR-1, issue #596: set exactly on a `CORRECTION` and on its replacement, a transaction of the corrected one's type, both posted by `INVENTORY_CORRECT` at the corrected transaction's effective_at with a reason; never on two-stage transfer legs, transit shortfalls, property issues and returns or count adjustments, SPEC 18.6.0), count_line_id? ref (unique; set exactly on a `COUNT_ADJUSTMENT`, which has one line of the latest result's difference, no counterpart, a reason and effective_at = recorded_at, CHECK `ledger_txn_count_adjustment`, issue #599, CNT-4); issue #584, SPEC 10.7 LED-1, LED-2; written by `cya.inventory.ledger.post_transaction` with its lines; update/delete refused |
| `ledger_line` | A | stable id, ledger_transaction_id (not a foreign key: a posting writes its lines first and its transaction seals them; a line is refused once its transaction exists, and a line no transaction sealed was never posted and counts nowhere), line_number (unique in its transaction, at most its line_count), balance_id ref (its stock group; item, variant, location, lot and expiry repeat the group's, checked by `cya_ledger_line_bi`), counterpart_location_id? ref (the other end of a transfer), base_quantity (signed base units: positive into the location for receipts, opening balances and returns, negative for withdrawals, disposals and transit shortfalls, one of each for a transfer; a line at an in-transit location belongs only to that location's own transfer's dispatch, receipt or close, issue #592), quantity, unit, unit_conversion_id? ref and base_per_unit as entered (CAT-7), effective_at (the transaction's); issue #584, SPEC 10.7 LED-2, LED-3, LED-6; update/delete refused. No posting leaves a group negative at any effective instant: the stock_balance CHECK at the current instant, and the posting engine for every later instant of a backdated line (LCR-2). property_assignment_id? ref (exactly on the lines of a `PROPERTY_ASSIGN` or `PROPERTY_RETURN` transaction, all naming the one assignment its command's response names: a quantity of the line's item and variant, an assignment line at its source; checked by `cya_ledger_txn_bi` when the transaction seals its lines; issue #613). Cost layers (#586) add their references here. reverses_line_id? ref (exactly on a `CORRECTION` line, issue #596: a line of the corrected transaction in the same stock group with the opposite sign and the same counterpart_location_id, a transfer leg taken back with its pair at the same quantity; what a line's reversals take back never exceeds it; tenant-composite; checked by `cya_ledger_txn_bi` when the transaction seals its lines) |
| `cost_layer` | A | stable id, balance_id ref, ledger_line_id ref (unique: the whole of one posted receipt, opening-balance or return line of that group), origin (`RECEIPT`, `OPENING_BALANCE`, `RETURN`; the line's transaction type), quantity (the line's base quantity), entered_unit_cost? and unit_cost? (per entered and per base unit; NULL is unknown, never zero; a return has none); what each group holds and what each withdrawal, disposition or transfer took are derived by replaying the ledger in effective order, first in, first out (issue #586, CST-1, CST-2) |
| `cost_correction` | A | stable id, layer_id ref, sequence (per layer, from 1), entered_unit_cost? and unit_cost? (NULL is unknown), reason (required), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, recorded_at; the latest is the layer's cost (issue #586, CST-3, LCR-1) |
| `catalog_supplier_quote` | A | stable id, supplier_item_id ref, sequence (per link, from 1), price (per base unit, not negative), quoted_on (not after the agency's date), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, recorded_at; a new quote is a new entry; read with financial view and added with financial manage at the agency root (issue #586, CAT-8, IAZ-2) |
| `receipt_type_event` | A | stable id, receipt_type_id ref, command_id ref (unique: one command writes one event), actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per type, from 1), event_type (`CREATED`, `UPDATED`, `DEACTIVATED`, `REACTIVATED`), snapshot (exactly name, sort_order, active and revision after the change; a `CREATED` snapshot, sequence 1 only, equals the live row; any other is at the live revision plus one, keeps what its event type does not change, and follows an event the row already took), recorded_at; all references stay in the organization; seeded rows have no event until their first change, which is sequence 1 at revision 2; update/delete refused (issue #668) |
| `inventory_receipt_event` | A | stable id, receipt_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (per receipt, from 1; 1 exactly for `CREATED`), event_type (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`), command_id (one event of each type per command and receipt; one `INVENTORY_IMPORT` can write `CREATED` and `POSTED` for several receipts), snapshot (the header after the change and all its lines ordered by line number, each with its cost, cost author and staleness, in a fixed shape; `receipt_type` is the type's id, or the old fixed value in events written before issue #668; events written before issue #667 have no cost author or staleness; on insert every header field and every line field, cost, cost author and staleness included, must equal the live receipt and its lines, the line count must match, and a current cost whose author is not the event's actor must appear unchanged, with that author and not stale, in the receipt's previous event), recorded_at; one per receipt command, or per imported receipt for one import command, written after the command's receipt and line changes, so each change's before and after are consecutive events; costs and their authors are shown only with financial view at the line's location, and the command's audit snapshots omit costs and staleness but name each line's cost author; update/delete refused (issue #587, AUD-1, CST-3, issue #667) |
| `inventory_discrepancy` | M | stable id, kind (`OVERDRAW`, `TRANSFER_SHORT`, `COUNT_DIFFERENCE`, `REVERSAL_IMPOSSIBLE`, `PROPERTY_FINDING`), status (`OPEN`, `INVESTIGATING`, `RESOLVED`, `DISMISSED`; opens `OPEN`), location_id ref, item_id? ref, variant_id? ref (of the item), lot (binary), expiry?, quantity? (base units, positive), summary, source_transaction_id? ref, source_count_line_id? ref (exactly for `COUNT_DIFFERENCE`, never with a source transaction; issue #599), source_audit_finding_id? ref (exactly for `PROPERTY_FINDING`: a current finding of a finished audit that needs attention, at its home location, never with another source; issue #616), assignee_id? ref (opens unassigned), dismissal_reason (present exactly when dismissed), opened_at, revision (moves by one per change); kind, location, item, variant, lot, expiry, quantity, summary, source and opened_at are fixed; never deleted (issue #589, DSC-1, DSC-2: no deadline, not a deficiency) |
| `inventory_discrepancy_event` | A | discrepancy_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; only the first is `OPENED`), event_type (`OPENED`, `STATUS_CHANGED`, `ASSIGNED`, `NOTE_ADDED`, `CORRECTION_LINKED`), status and assignee after the change (match the header), note (required for `NOTE_ADDED`; the reason of a status change), correction_transaction_id? ref (exactly for `CORRECTION_LINKED`; a transaction that corrects another, or a count adjustment, issue #599; never on a `PROPERTY_FINDING` discrepancy, issue #616), recorded_at (issue #589) |
| `scan_label` | A | stable id, code (`CYA` and eight base32 characters, unique in the agency, ASCII binary; never a catalog barcode), kind (`ITEM`, `VARIANT`, `PACKAGING`, `LOCATION`, `STOCK_GROUP`), item_id? ref, variant_id? ref (a variant of the item), unit_conversion_id? ref (a packaging unit of the item or of that variant), location_id? ref, lot (blank when none; binary collation), expiry? (date); only a stock-group label has a lot or an expiry; the references each kind needs, and no others (CHECK `scan_label_shape`); target_key (SHA-256 of kind and target, recomputed by `cya_scan_label_bi`; unique in the agency, so one target has one label), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, recorded_at; all references stay in the organization; update/delete refused (SPEC 10.6 CAT-9, issue #583) |
| `recipient_event` | A | recipient_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per recipient), event_type (`CREATED`, `UPDATED`, `DEACTIVATED`, `REACTIVATED`, `LINKED`), snapshot (complete post-change record), recorded_at; all references stay in the organization; update/delete refused |
| `property_asset` | M | stable id, asset_tag (the shared asset id: required, unique in the agency), name and category, optional serial_number, make and model_name (not unique; same make/model duplicate serial is surfaced for confirmation, EQA-2), optional item_id ref and home_location_id ref (both present for an Inventory asset, both absent for equipment-only; adding to Inventory attaches them without a place event, PROP-2/EQA-5), variant_id? ref (only with an Inventory item; required when it has variants), barcode? (printable ASCII, unique among the agency's assets, ASCII binary; never an active catalog barcode in any of its GTIN forms and never a label-form code), acquisition_cost? (not negative; NULL is unknown; read only with *financial view* and changed only with *financial manage* at the home location, CST-3), acquired_on? (date, not after the agency's date), condition_id? ref (an active `property_condition` of the agency when recorded; changed only by a `CONDITION_CHANGED` event, PROP-12, #617), status (`IN_SERVICE`, `OUT_OF_SERVICE`, `PERMANENTLY_ISSUED` (needs a custodian), `RETIRED`, `WRITTEN_OFF`; only the first two are outstanding, CST-5), place_kind (`STORAGE`, `VEHICLE`, `NAMED`, `UNKNOWN`), location_id? ref for STORAGE, place_vehicle_id? plain id for VEHICLE (same-agency integrity in `cya_module_links`), place_name for NAMED, and no extra place value for UNKNOWN; custodian_id? ref and responsible_id? ref (Inventory only, each separate from the place, PROP-2), parent_id? ref (the asset it is attached to; a chain that would contain the asset itself, through attachments and open assignments to an asset (#613), is refused by command and by `cya_property_asset_bu`, PROP-3), revision; `cya_property_asset_bi` inserts a row only for its same-organization create receipt, at revision 1, and `cya_property_asset_bu` lets the row change only to its latest event (columns and snapshot equal, at the next revision): each command writes its event first and then the row, so no change is left out of the history; identity, organization and established Inventory association are preserved; all references stay in the organization; never deleted (SPEC 10.13 PROP-1 to PROP-3, 19.0.0 §11.7 EQA-1 to EQA-8, issue #811) |
| `property_asset_event` | A | asset_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per asset, from 1; `CREATED` exactly at 1), event_type (`CREATED`, `ADDED_TO_INVENTORY`, `UPDATED`, `MOVED`, `CUSTODY_CHANGED`, `RESPONSIBILITY_CHANGED`, `REHOMED`, `ATTACHED`, `DETACHED`, `STATUS_CHANGED`, `COST_CORRECTED`, `CONDITION_CHANGED` (#617)), status, home_location_id? ref, place_kind (`STORAGE`, `VEHICLE`, `NAMED`, `UNKNOWN`), location_id? ref, place_vehicle_id? plain id (same-agency integrity in `cya_module_links`), place_name?, custodian_id? ref, responsible_id? ref, parent_id? ref, acquisition_cost? and condition_id? ref (a `CREATED` event equals the row as inserted; any other equals the row at its next revision, changing only what its kind changes; `ADDED_TO_INVENTORY` changes only the Inventory association and records no place movement), snapshot (identity and descriptive fields, legacy nine-key snapshots retained; new snapshots have eleven keys including name and category, never the cost or condition), reason, recorded_at; one event of each kind per command (`property_asset_evt_command_type`; an assignment command may write a `CUSTODY_CHANGED` and a `STATUS_CHANGED` event, issue #613); all references stay in the organization; update/delete refused (SPEC 19.0.0 §11.7 EQA-2/EQA-3/EQA-5, issue #811) |
| `property_assignment` | A | stable id, the subject: asset_id? ref (an asset) or item_id? ref with variant_id? ref and quantity (at least 1 base unit of a returnable inventory item, #613 part B), exactly one, home_location_id ref (the asset's home when assigned, or the quantity's source location), assignee_kind (`RECIPIENT`, `VEHICLE`, `LOCATION`, `ASSET`) with exactly one of recipient_id? ref, vehicle_id? ref (when the agency has Ambulance checks) or vehicle_text (otherwise), location_id? ref and target_asset_id? ref (not the asset itself), kind (`TEMPORARY` with expected_return_on, `INDEFINITE`, `PERMANENT` only to a recipient), return_policy? and return_policy_days? (the default in force when assigned), policy_overridden with override_reason, prior_status? (the asset's status before a permanent issue); `cya_property_assignment_bi` inserts a row only while its `PROPERTY_ASSIGNMENT_ASSIGN` command naming it has no assignment event yet, for an in- or out-of-service asset at that home, with a permanent issue's prior status equal to the asset's (a quantity has none, and names a returnable inventory item and a variant of it), refuses a second open (not returned) assignment of the asset, and refuses an assignment to an asset that already holds the asset through attachments (PROP-3) and open assignments to an asset; all references stay in the organization; update/delete refused (SPEC 10.13 PROP-5, PROP-6, issue #613) |
| `property_assignment_event` | A | assignment_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (unique per assignment; `ASSIGNED` exactly at 1), event_type (`ASSIGNED`, `RETURNED`, `CONVERTED`, `POLICY_OVERRIDDEN`), kind, expected_return_on?, policy_overridden, prior_status? (the assignment's terms after the event), reason (required for `CONVERTED` and `POLICY_OVERRIDDEN`; an `ASSIGNED` event's is the override reason), quantity?, outstanding_quantity? and issued_quantity? (a quantity assignment's only: what the event moved, and what is outstanding and permanently issued after it; `ASSIGNED` and `RETURNED` match their command's ledger lines for the assignment, `CONVERTED` moves stock between the two with no ledger transaction), snapshot (the assignment's fixed record, thirteen keys), recorded_at; nothing follows a `RETURNED` that leaves nothing outstanding or issued; all references stay in the organization; update/delete refused (issue #613) |
| `property_return_policy` | V | stable id, scope (`CATEGORY` with category, its exact text in binary collation, or `ITEM` with item_id ref to a returnable or individually tracked inventory item), revision (from 1, consecutive per scope key), policy (`DAYS` with days 1 to 3650, `INDEFINITE`, `NEVER_RETURNED`, or `NONE`, which removes the scope's default), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; the newest version of a scope is in force, and an item's wins over its category's; `cya_property_return_policy_bi` inserts a version only for its `PROPERTY_RETURN_POLICY_SET` receipt whose response names it; update/delete refused (PROP-6, IAZ-2, issue #613) |
| `property_confirmation_policy` | V | stable id, need (`ACKNOWLEDGMENT`, `POSSESSION`), scope (`CATEGORY` with category, its exact text in binary collation, or `ITEM` with item_id ref to a returnable or individually tracked inventory item), revision (from 1, consecutive per need and scope key), policy (`REQUIRED` with respond_days and reminder_days, 1 to 365, and for `POSSESSION` only interval_count, 1 to 365, and interval_unit `DAYS`, `WEEKS` or `MONTHS`; or `NONE`, which removes the scope's policy), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; the newest version of a scope is in force, and an item's wins over its category's; update/delete refused (PROP-7, PROP-8, issue #614) |
| `property_acknowledgment` | A | stable id, assignment_id ref (to a recipient), sequence (unique per assignment, from 1), event_type (`REQUESTED`, `REMINDED`, `MISSED`, `CONFIRMED`, `CLOSED`, `EXEMPTED`), request_id? ref (the `REQUESTED` row every other step but `EXEMPTED` belongs to), policy_id? ref, due_on? and reminder_days? (a `REQUESTED` row's terms), occurred_on (agency date; a staff-recorded confirmation's documented date), evidence (of a staff-recorded confirmation), reason (required for `EXEMPTED`), command_id ref (unique per assignment), actor_user_id? ref (NULL for the job) and role snapshots, recorded_at; the trigger enforces the order of steps; update/delete refused (PROP-7, issue #614) |
| `possession_verification` | A | as `property_acknowledgment`, without `EXEMPTED`; a new `REQUESTED` each period once the last was confirmed, missed or closed (PROP-8, issue #614) |
| `property_recovery` | A | stable id, recipient_id ref, sequence (unique per recipient, from 1), event_type (`STARTED`, `FINISHED`, `CANCELLED`), start_id? ref (the `STARTED` row an ending belongs to, unique), cause (a `STARTED` row's: `LEAVING` or `INACTIVE`, agreeing with whether the recipient is active), leaves_on? (only `LEAVING`), reason (required for `CANCELLED` only), command_id ref (unique), actor_user_id ref and role snapshots, recorded_at; a recipient has at most one open, `FINISHED` needs every line settled and `CANCELLED` an active recipient; update/delete refused (PROP-9, issue #615) |
| `property_recovery_item` | A | stable id, recovery_id ref (an open recovery's `STARTED` row), assignment_id ref (to the recovery's recipient), sequence (unique per recovery and assignment, from 1), event_type (`LISTED`, `RECOVERED`, `REMOVED`, `EXCEPTION`), outstanding (what the assignment's latest event leaves outstanding: base units of a quantity, 1 or 0 for an asset; `LISTED` raises it, `RECOVERED` and `REMOVED` lower it, `EXCEPTION` leaves it), disposition (`STILL_OWED`, `LOST`, `AGREED_TO_KEEP`, `OTHER`) and reason (an `EXCEPTION` only, required), command_id ref (unique per assignment), actor_user_id ref and role snapshots, recorded_at; update/delete refused (PROP-9, issue #615) |
| `eligibility_group` | V | stable id, series_id? ref (the first version; NULL on it), revision (from 1, consecutive per series), name (up to 200; no two active groups share one, ignoring case), description, active, command_id ref, actor_user_id ref and role snapshots, recorded_at; update/delete refused (PROP-13, issue #618) |
| `eligibility_membership` | A | stable id, group_id ref (a first version), recipient_id ref, sequence (unique per group and recipient, from 1), member (always a change from the row before), command_id ref, actor_user_id ref and role snapshots, recorded_at; update/delete refused (PROP-13, issue #618) |
| `issuance_template` | V | stable id, series_id? ref and revision as `eligibility_group`, name, description, group_id? ref (a group's first version; NULL is everyone), active, command_id ref, actor_user_id ref and role snapshots, recorded_at; update/delete refused (PROP-13, issue #618) |
| `issuance_template_line` | V | stable id, template_id ref (the version it belongs to), line_number (1 to 100), item_id ref (a returnable or individually tracked inventory item), variant_id? ref (of that item), required, quantity (1 to 10,000), replacement_days? (1 to 36,500), return_policy? (`DAYS`, `INDEFINITE`, `NEVER_RETURNED`; NULL keeps the item's default) and return_days? (1 to 3,650, only `DAYS`), command_id ref, actor_user_id ref and role snapshots, recorded_at; update/delete refused (PROP-13, issue #618) |
| `issuance_exception` | A | stable id, grant_id? ref (set on a revocation, which repeats that row's terms; unique), recipient_id ref, template_id ref (a first version), item_id ref, variant_id? ref, kind (`EXTRA` with quantity, `WAIVED`, `EARLY`), ends_on?, reason (required), command_id ref, actor_user_id ref and role snapshots, recorded_at; update/delete refused (PROP-13, issue #618) |
| `size_preference` | M | stable id, recipient_id ref, item_id ref (unique together, never changed), variant_id? ref (of that item) or size (up to 100), revision, updated_at; readable only by property managers and the person, and its audit rows leave the value out (PROP-13, AC-52, issue #618) |
| `property_condition` | M | stable id, name (up to 100; name_key as for disposition reasons, unique in the agency), seed_key? (`GOOD`, `FAIR`, `DAMAGED` or `UNSERVICEABLE` on the four seeded rows, unique in the agency; NULL for agency-added values; never changes), active, sort_order (0 to 1,000,000), revision; inserted only by its `PROPERTY_CONDITION_CREATE` command or as an exact seeded default (`cya_property_condition_bi`), changed only to its latest event (`cya_property_condition_bu`); every agency is seeded once with the four values; managed with inventory settings at the agency root (IAZ-2), deactivated and never deleted (SPEC 10.13 PROP-12, OQ-110, issue #617) |
| `property_condition_event` | A | condition_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence, event_type (`CREATED`, `UPDATED`, `DEACTIVATED`, `REACTIVATED`), snapshot (exactly name, name_key, seed_key, sort_order, active and revision), recorded_at; the same rules as `inventory_disposition_reason_event`; all references stay in the organization; update/delete refused (issue #617) |
| `property_incident` | M | stable id, asset_id? ref or assignment_id? ref (an open assignment of a returnable quantity, or of the named asset), kind (`LOSS`, `DAMAGE`, `MALFUNCTION`; a quantity takes loss or damage only), description (required, up to 2,000), reported_condition_id? ref (an active condition value; assets only), reported_by_id ref, reported_at, status (`OPEN`, `RESOLVED`), outcome? (`AVAILABLE`, `UNAVAILABLE`, `RECOVERED` (after a loss only, with recovered_status `IN_SERVICE` or `OUT_OF_SERVICE`), `RETIRED`, `WRITTEN_OFF`, `RECORDED`), resolution_reason (required for retired, written off and recorded), resolved_by_id? ref, resolved_at?, revision; inserted at revision 1 and `OPEN` only while its `PROPERTY_INCIDENT_REPORT` command runs, by that command's actor at its instant, for an asset that is not retired or written off (`cya_property_incident_bi`); the report never changes, and it is resolved once, to its `RESOLVED` event (`cya_property_incident_bu`); an outcome other than `RECORDED` needs an asset in or out of service, whose status the same command changes to the outcome's (`cya_property_asset_evt_bi`); all references stay in the organization; never deleted (SPEC 10.13 PROP-12, OQ-110, issue #617) |
| `property_incident_event` | A | incident_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (`REPORTED` at 1, `RESOLVED` at 2), event_type (`REPORTED`, `RESOLVED`), snapshot (the incident's ten keys: the report, status, outcome, recovered status, resolution reason and revision; `REPORTED` equals the new row; `RESOLVED` keeps the report at the next revision), recorded_at; all references stay in the organization; update/delete refused (issue #617) |
| `property_incident_file` | A | incident_id ref, stored_file_id ref unique (a `JPEG` photo or `PDF` document its command wrote), command_id ref (unique), operation_id, sequence (next in the incident), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; inserted only by `PROPERTY_INCIDENT_FILE_ADD`, by its actor at its instant, to an open incident holding fewer than ten files that are not removed (`cya_property_incident_file_bi`); all references stay in the organization; update/delete refused (SPEC PHO-10, issue #617) |
| `property_incident_file_event` | A | file_id ref, command_id ref (unique), sequence (1 `REMOVE`, 2 `PURGE`), event_type (`REMOVE`, `PURGE`), reason (required), actor_user_id ref? (null only for the restore service), service_identity and job_key (set only for `worker.photo_purge_restore`), actor built-in and custom role snapshots, recorded_at; one removal per file, by its uploader or by property at the incident's home location, which keeps the stored file and its archive copy; one purge after it, by an Administrator, which deletes both through the purge pipeline (PHO-7); update/delete refused (SPEC PHO-10, issue #617) |
| `inventory_destination` | M | stable id, name (up to 100; unique per agency ignoring case, compared through name_key, its NFKC case fold), active (starts true), sort_order (0 to 9999), revision (starts at 1, each change adds 1); an agency's own withdrawal destination (MOV-4), managed with *inventory settings* at the agency root (IAZ-2), deactivated and never deleted (issue #590) |
| `inventory_destination_event` | A | destination_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; 1 exactly for `CREATED`), event_type (`CREATED`, `UPDATED`), snapshot (the destination's name, active, sort_order and revision after the change, equal to the live row), recorded_at (issue #590) |
| `inventory_withdrawal` | M | stable id, status (`DRAFT`, `POSTED`, `DISCARDED`; starts `DRAFT` at revision 1), destination (as `ledger_transaction`), custom_destination_id? ref (exactly for `CUSTOM`), vehicle_id? ref (for `AMBULANCE` when the agency has vehicle checks, otherwise destination_text names the ambulance), destination_text (the `OTHER` explanation or the ambulance's name; empty otherwise), notes, created_by ref, created_at (the creator and creation time are the `INVENTORY_WITHDRAWAL_CREATE` command's actor and recorded_at, and never change; issue #684), revision, posted_transaction_id? ref (the posting command's `WITHDRAWAL` transaction to the same destination; NULL when no line removed anything), posted_at (exactly when posted), deficiency_id? ref (the problem the withdrawal restocks, tenant foreign key `cya_inv_withdrawal_deficiency_org_fk`; set only on create, then never changed or cleared; when set the destination is `AMBULANCE` and vehicle_id is the problem's vehicle, check `inv_withdrawal_link_vehicle` and triggers `cya_inv_withdrawal_bi` and `cya_inv_withdrawal_bu`, migration `0049_withdrawal_deficiency_link_rules`; INT-3, INT-4, issue #610); inserted only by its running `INVENTORY_WITHDRAWAL_CREATE` command (`cya_inv_withdrawal_bi`: the agency's receipt whose response `withdrawal_id` is the row's id, whose actor and recorded_at are the row's creator and creation time, and that has no `inventory_withdrawal_event` yet; issue #684); only a draft changes and posting or discarding changes no detail; never deleted (MOV-3, MOV-4, MOV-6, issue #590) |
| `inventory_withdrawal_line` | M | stable id, withdrawal_id ref, line_number (from 1, unique per withdrawal), item_id ref, variant_id? ref (of the item), unit_conversion_id? ref (of the item or that variant), quantity (actually taken, entered units, at least 1), base_quantity, location_id ref (the source), physical_override (the confirmed groups differ from the suggestion, MOV-2), removed? and overdrawn? (set once on posting; removed is what the line's picks removed and removed + overdrawn = base_quantity), overdraw_discrepancy_id? ref (the `OVERDRAW` discrepancy for exactly the overdrawn quantity at the line's location, item and variant; set exactly when overdrawn is positive); written and removed only in a draft (MOV-6, DSC-1, issue #590) |
| `inventory_withdrawal_pick` | M | stable id, line_id ref, pick_number (from 1, unique per line), balance_id ref (a stock group of the line's item or variant at its location, once per line), quantity (base units, at least 1), removed? (set once on posting: the quantity, or what the group held by then, MOV-6); written and removed only in a draft (MOV-2, issue #590) |
| `inventory_withdrawal_event` | A | withdrawal_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; 1 exactly for `CREATED`), event_type (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`), snapshot (the header after the change, eleven keys with `deficiency_id` since issue #610, its lines ordered by line number with their posting results and overdraw discrepancy, and each line's picks ordered by pick number, equal to the live rows), recorded_at (issue #590) |
| `inventory_disposition_reason` | M | stable id, name (up to 100; name_key, its whitespace-collapsed, NFC-normalized, case-folded form, compared byte for byte and unique in the agency), seed_key? (`EXPIRED`, `DAMAGED`, `DISCARDED` or `RETURNED_TO_SUPPLIER` on the four seeded rows, unique in the agency; NULL for agency-added reasons; never changes), active, sort_order (0 to 1,000,000), revision (starts at 1, moves by one per change); inserted only by its `INVENTORY_DISPOSITION_REASON_CREATE` command or as an exact seeded default (`cya_inv_disposition_reason_bi`), id, agency and seed_key never change, and any other change must move the revision by one and match the latest event's snapshot including the derived name_key (`cya_inv_disposition_reason_bu`); every agency is seeded once with the four reasons, matched by seed_key so seeding never overwrites; managed with inventory settings at the agency root (IAZ-2), deactivated and never deleted (MOV-11, issue #594) |
| `inventory_disposition_reason_event` | A | reason_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; 1 exactly for `CREATED` on an agency-created reason, or for the first change to a seeded reason), event_type (`CREATED`, `UPDATED`, `DEACTIVATED`, `REACTIVATED`), snapshot (exactly name, name_key, seed_key, sort_order, active and revision; a `CREATED` snapshot equals the live row; any other is at the live revision plus one and keeps what its type does not change, following an event the row already took), recorded_at; all references stay in the organization; update/delete refused (issue #594) |
| `inventory_disposition` | M | stable id, status (`DRAFT`, `POSTED`, `DISCARDED`; starts `DRAFT` at revision 1), reason_id ref (active for a new or changed choice; a draft keeps a reason deactivated later), supplier_id? ref (exactly for the `RETURNED_TO_SUPPLIER` reason, active when chosen; a draft keeps a supplier deactivated later), notes, created_by ref, created_at, revision, posted_transaction_id? ref (exactly when posted: the posting command's `DISPOSITION` transaction), posted_at? (exactly when posted); only a draft changes and posting or discarding changes no detail; never deleted (MOV-3, MOV-11, issue #594) |
| `inventory_disposition_line` | M | stable id, disposition_id ref, line_number (from 1, unique per disposition), item_id ref, variant_id? ref (of the item), unit_conversion_id? ref (of the item or that variant), quantity (entered units, at least 1), base_quantity (base units, at least 1), location_id ref (the source), physical_override (the confirmed groups differ from the suggestion, MOV-2), removed? (set once on posting to base_quantity, which the picks sum to); written, changed and removed only in a draft; a variant belongs to its item and a unit to the item or variant (issue #594) |
| `inventory_disposition_pick` | M | stable id, line_id ref, pick_number (from 1, unique per line), balance_id ref (a stock group of the line's item or variant at its location, once per line and once per disposition), quantity (base units, at least 1), removed? (set once on posting to quantity); written and removed only in a draft (MOV-2, issue #594) |
| `inventory_disposition_event` | A | disposition_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; 1 exactly for `CREATED`), event_type (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`), snapshot (the header after the change with reason_id/name and supplier_id/name, its lines ordered by line number, and each line's picks ordered by pick number, equal to the live rows), recorded_at; all references stay in the organization; update/delete refused (issue #594) |
| `stock_hold` | A | stable id, batch_id (one placement request, shared by a multi-group quantity hold), scope (`AGENCY`, `LOCATION`; location_id ref exactly for location scope, covering its subtree), target_kind (`ITEM`, `LOT`, `QUANTITY`), item_id ref, variant_id? ref (NULL on an item/lot hold means all variants; a quantity hold names one variant where the item has variants), lot (binary; an item hold's is empty, a lot hold's is exact, and a quantity hold repeats its group's), expiry? (a quantity hold repeats its group's), quantity? (positive exactly for a quantity hold), balance_id? ref (exactly for a quantity hold: the stock group whose quantity it reserves, which may be part of the group), reason (required), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, recorded_at; inserted only by its running `STOCK_HOLD_PLACE` command, whose response names its batch, with that command's actor and instant, before any hold event (`cya_stock_hold_bi`); update/delete refused (MOV-12, issue #595) |
| `stock_hold_event` | A | stable id, hold_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1, unique per hold), event_type (`PLACED`, `RELEASED`, `DISPOSED`, and from issue #596 `RESTORED` and `UNRESTORED`), quantity? (required positive for a quantity hold's release/disposal and equal to the hold quantity at placement; NULL for an item/lot hold), reason, snapshot, recorded_at; PLACED only at sequence 1 for the hold's own placement command, RELEASED only for `STOCK_HOLD_RELEASE` naming the hold in its response, DISPOSED only for a posted disposition (or the direct posting path) and only for quantity holds; a quantity hold's released plus disposed quantities may not exceed its placement; restores_event_id? ref (issue #596, tenant-composite, exactly on RESTORED and UNRESTORED): RESTORED names a DISPOSED event of the same hold, only for a running `INVENTORY_CORRECT` whose `CORRECTION` line in the hold's stock group takes back (through its chain of reversals) that disposal's line, never after a RELEASED event, and per DISPOSED event restored less unrestored never exceeds what it disposed; UNRESTORED names a RESTORED event of the same hold, only for a running `INVENTORY_CORRECT` whose `CORRECTION` line in the group takes back a line of that restoring correction, at most what it restored; outstanding = placed − released − disposed − unrestored + restored, never below zero; a hold's current state is derived from these events (released for an item/lot hold, or outstanding quantity zero for a quantity hold), never stored on the placement; update/delete refused (MOV-12, issue #595) |
| `stock_threshold` | V | stable id, scope (`DIRECT`, `SUBTREE`, `AGENCY`; location_id ref exactly for `DIRECT` and `SUBTREE`, an active ordinary location when written), item_id ref (a stock item: inventory, not individually tracked), variant_id? ref (a variant of that item; NULL means the whole item, summing its variants), threshold_key (stored generated `scope:location:item:variant` with `-` for NULL, unique per agency, so one threshold per key, agency and whole-item ones included), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, recorded_at; inserted only by its running `STOCK_THRESHOLD_SET` command, whose response names it, with that command's actor and instant, before any threshold event (`cya_stock_threshold_bi`); update/delete refused (RPL-1, RPL-2, issue #600) |
| `stock_threshold_event` | V | stable id, threshold_id ref, command_id ref, actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1, consecutive per threshold), event_type (`SET`, `CLEARED`), minimum?, target?, maximum? (whole base units, at least 0, minimum ≤ target ≤ maximum where set; at least one on `SET`, none on `CLEARED`), reason, snapshot, recorded_at; one event of each type per running command per threshold (`STOCK_THRESHOLD_SET` for `SET`, `STOCK_THRESHOLD_CLEAR` for `CLEARED`, whose response names the threshold; one `INVENTORY_IMPORT` may write one `SET` for each of several thresholds); the first is the creating command's `SET`, `CLEARED` follows only a `SET`, and a `SET` needs the location still active and ordinary; the levels in force are the latest `SET`'s, and a later `SET` revives a cleared threshold; update/delete refused (RPL-1, AUD-4, issue #600) |
| `inventory_backdating_window` | V | stable id, revision (from 1, consecutive per agency), window_hours (whole hours, 0 to 720), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, each custom role's name as it was then (an array as long as the custom role ids), recorded_at; a posting uses the newest revision recorded at or before its own recorded instant, and with none the window is 0; `cya_inv_backdating_window_bi` inserts a revision only for its running `INVENTORY_BACKDATING_WINDOW_SET` receipt whose response names it; update/delete refused (LCR-3, OQ-99, issue #597) |
| `inventory_archive_rule` | A | stable id, record_type, revision (from 1 per type), after_months (1 to 600, NULL keeps records), command_id ref, actor_user_id? ref and role snapshots, recorded_at; unique per agency, type and revision (issue #606) |
| `archive_event` | A | stable id, record_type, record_id, sequence, event_type (ARCHIVED or RESTORED), command_id ref, actor_user_id? ref (NULL for the archive job) and role snapshots, recorded_at; unique per agency, record and sequence (IRP-5, issue #606) |
| `legal_hold` | A | stable id, hold_id, sequence (1 PLACED, 2 RELEASED), record_type, record_id (empty holds every record of the type), reason, command_id ref, actor_user_id? ref and role snapshots, recorded_at (IRP-5, issue #606) |
| `inventory_import_record` | A | stable id, kind (`catalog`, `variants`, `locations`, `suppliers`, `units`, `barcodes`, `opening_balances`, `thresholds`, `receipts`, `counts`, `supplier_prices`), key (the row's stable import key as canonical JSON), key_digest (SHA-256 of the key, unique with the agency and kind), payload_digest (SHA-256 of the canonical typed row), public_payload_digest (the same digest with cost fields omitted, used for a viewer who cannot see costs), target_type, target_id (the created or matched record), ledger_transaction_id? ref (only when this import created that transaction), command_id ref, actor_user_id ref (the command's actor), recorded_at; inserted only while its `INVENTORY_IMPORT` command runs, by that command's actor at its instant (`cya_inv_import_record_bi`); update/delete refused. The same key and payload is an idempotent replay; the same key with another payload is a conflict (issue #605, SPEC 10.12 IRP-4) |
| `inventory_alert_state` | M | stable id, kind (`STOCK_BELOW_MINIMUM`, `STOCK_ABOVE_MAXIMUM`, `EXPIRY_WARNING`, `STOCK_EXPIRED`, `PROPERTY_AUDIT_DUE`, `PROPERTY_AUDIT_OVERDUE`, `COUNT_REVIEW`), subject_key (the threshold, stock group and interval, schedule and due date, or count), state (`ACTIVE`, `INACTIVE`), fingerprint (SHA-256 of what an active condition covers, empty while inactive), revision (from 1, one more on each change), since, command_id ref; unique per agency, kind and subject; inserted `ACTIVE` and changed only by its running `INVENTORY_CONDITION_ALERT` command, never deleted (IRP-1, issue #602) |
| `saved_filter` | M | stable id, owner_user_id ref, name (unique among the owner's active definitions, checked by the save command), report_kind, definition (the report filters, columns, grouping and sort as JSON), shared_roles (JSON role IDs the owner holds; empty is private), active, created_at, updated_at, revision; saved Inventory report definitions (IRP-3, RPT-3, issue #604), written only by `INVENTORY_SAVED_FILTER_SAVE`/`INVENTORY_SAVED_FILTER_REMOVE`; removal deactivates, never hard-deletes (IRP-6) |
| `inventory_transfer` | M | stable id, status (`DRAFT`, `POSTED`, `DISCARDED`, `IN_TRANSIT`, `RECEIVED`, `CLOSED`; starts `DRAFT` at revision 1), mode (`IMMEDIATE` or `TWO_STAGE`, fixed once not a draft; `POSTED` only for `IMMEDIATE`, the last three only for `TWO_STAGE`, issue #592), source_location_id ref and destination_location_id ref (two different locations of the agency; while picks exist the source does not change), notes, created_by ref, created_at, revision, posted_transaction_id? ref (the posting command's `TRANSFER` transaction: two ledger lines per pick, out of the pick's group at the source and into the destination, each naming the other end), posted_at (exactly when posted), transit_location_id? ref (unique: the `IN_TRANSIT` location its dispatch created), dispatch_transaction_id? ref (unique: the dispatch's `TRANSFER` transaction, from the source into transit), dispatched_at (all three exactly once dispatched), closed_at (exactly when `RECEIVED` or `CLOSED`), close_reason (required exactly when `CLOSED`); a two-stage draft becomes `IN_TRANSIT` by its `INVENTORY_TRANSFER_DISPATCH`, then `RECEIVED` by the `INVENTORY_TRANSFER_RECEIVE` that takes in the last of it or `CLOSED` by its `INVENTORY_TRANSFER_CLOSE` (MOV-8, issue #592); inserted only by its running `INVENTORY_TRANSFER_CREATE` command, created by that command's actor at its recorded time, and the command then writes the `CREATED` event; only a draft changes and posting or discarding changes no detail; never deleted (MOV-3, MOV-7, issue #591) |
| `inventory_transfer_line` | M | stable id, transfer_id ref, line_number (from 1, unique per transfer), item_id ref, variant_id? ref (of the item), unit_conversion_id? ref (of the item or that variant), quantity (entered units, at least 1), base_quantity (its picks add up to it when posted), physical_override (the confirmed groups differ from the suggestion, MOV-2); written and removed only in a draft, never changed (issue #591) |
| `inventory_transfer_pick` | M | stable id, line_id ref, pick_number (from 1, unique per line), balance_id ref (a stock group of the line's item or variant at the transfer's source, once per line), quantity (base units, at least 1); written and removed only in a draft, never changed (MOV-2, issue #591) |
| `inventory_transfer_event` | A | transfer_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; 1 exactly for `CREATED`), event_type (`CREATED`, `UPDATED`, `DISCARDED`, `POSTED`, `DISPATCHED`, `RECEIVED`, `CLOSED`), snapshot (the header after the change, its lines ordered by line number and each line's picks ordered by pick number with what of each was received and written off, equal to the live rows; fourteen header keys and five per pick since issue #592, eight and three before), recorded_at (issue #591) |
| `inventory_transfer_receipt` | A | stable id, transfer_id ref, receipt_number (from 1, unique per transfer, the next one), ledger_transaction_id ref (unique: the receive command's `TRANSFER` transaction, from the in-transit location to the destination; its actor and recorded_at are who received and when), notes; inserted only by its transfer's running `INVENTORY_TRANSFER_RECEIVE` while the transfer is `IN_TRANSIT`; update/delete refused (MOV-8, issue #592) |
| `inventory_transfer_receipt_line` | A | stable id, receipt_id ref, pick_id ref (a pick of the receipt's transfer, once per receipt), quantity (base units, at least 1; with the pick's earlier receipts at most its quantity, and moved by an equal line of the receipt's transaction); update/delete refused (MOV-8, issue #592) |
| `inventory_transfer_shortfall` | A | stable id, transfer_id ref, pick_id ref (unique), quantity (all of the pick not received), ledger_line_id ref (unique: the close command's `TRANSIT_SHORTFALL` line that removed it from the in-transit location), discrepancy_id ref (unique: the `TRANSFER_SHORT` discrepancy it opened at the destination, same group and quantity); inserted only by its transfer's running `INVENTORY_TRANSFER_CLOSE` while the transfer is `IN_TRANSIT`; update/delete refused (MOV-8, DSC-1, issue #592) |
| `inventory_count` | M | stable id, kind (`SPOT`, `SESSION`), status (`OPEN`, `FINISHED`, `CANCELLED`; a session starts `OPEN`, a spot count is created `FINISHED` by its opener at opening; a finished count stays finished and changes only its revision, by `INVENTORY_COUNT_RECONCILE`, `INVENTORY_COUNT_LINE_ADJUST` and `INVENTORY_COUNT_LINE_RECOUNT`, issue #599), location_id ref (the scope location, covering its subtree; active and not in transit when opened), category (the items' category text, binary; empty for none), item_id? ref and variant_id? ref (of the item; a category or an item, never both), title, note, opened_by ref, opened_at, finished_by? ref and finished_at?, cancelled_by? ref, cancelled_at? and cancel_reason (required exactly when cancelled), revision (starts at 1, each change adds 1); inserted only by `INVENTORY_COUNT_OPEN` or `INVENTORY_SPOT_COUNT` whose receipt names it, or by an `INVENTORY_IMPORT` whose response names it (`cya_inv_count_bi`); only an open session changes, once, to `FINISHED` or `CANCELLED` by its command, and the scope, title, note and opening never change (`cya_inv_count_bu`); while a session is open its scope's membership is frozen: no location joins or leaves its subtree: none is created in it, moved into or out of it, or retired or restored in it (`cya_storage_location_count_bi`, `cya_storage_location_count_bu`, refused by `create_location`, `move_location`, `retire_location` and `restore_location` as `LOCATION_HAS_OPEN_COUNT`) and no item's category moves into or out of its category, nor does an item it covers (all items, that item, or its category) change kind or tracking mode (`cya_catalog_item_count_bu`, refused by `CATALOG_ITEM_UPDATE` as `ITEM_IN_OPEN_COUNT`), and no variant is created for an item it covers (`cya_catalog_variant_count_bi`, refused by `CATALOG_VARIANT_CREATE` as `ITEM_IN_OPEN_COUNT`); no countable item is created while it counts all items or that item's category (`cya_catalog_item_count_bi`, refused by `CATALOG_ITEM_CREATE` as `ITEM_IN_OPEN_COUNT`); never deleted (issue #598, SPEC 10.10 CNT-1, CNT-2) |
| `inventory_count_group` | A | stable id, count_id ref, group_number (from 1, unique per count), balance_id ref (unique per count) and its location_id, item_id, variant_id?, lot (binary) and expiry? (repeated, checked equal); a session's blind worklist: the stock groups in scope that held stock when it opened, **with no quantity**; a membership snapshot, not a reconciliation baseline (#599 computes each line's expected quantity from the ledger at the line's counted_at, CNT-4); inserted only by `INVENTORY_COUNT_OPEN` of its open session or by an `INVENTORY_IMPORT` whose response names the count (`cya_inv_count_group_bi`); update/delete refused (issue #598, CNT-1) |
| `inventory_count_line` | A | stable id, count_id ref, line_number (from 1, unique per count), command_id ref, location_id ref, item_id ref, variant_id? ref, lot (binary), expiry?, counted_quantity (0 to 10,000,000 base units), finding (`COUNTED`, `UNEXPECTED`, `NOT_FOUND`: quantity 0 and a worklist group), group_id? ref (the worklist group; NULL exactly for `UNEXPECTED` in a session), balance_id? ref (the stock group, when one exists), actor_user_id ref (the counter) and recorded_at (counted_at: the command's actor and instant), replaces_id? ref (an earlier line of the same count, replaced at most once, with the same location, item, variant, lot, expiry, group and balance; the finding may change between `COUNTED` and `NOT_FOUND`); inserted only by `INVENTORY_COUNT_RECORD` of an open session, as a spot count's one line, or by an `INVENTORY_IMPORT` whose response names the count (`cya_inv_count_line_bi`); never edited: update/delete refused (issue #598, CNT-1 to CNT-3) |
| `inventory_count_event` | A | count_id ref, command_id ref (one event of each type per command and count; one `INVENTORY_IMPORT` can write `OPENED` and `FINISHED` for several counts), actor_user_id ref, actor built-in and custom role snapshots, sequence (from 1; 1 exactly for `OPENED`, or `FINISHED` of a spot count), event_type (`OPENED`, `LINES_RECORDED`, `FINISHED`, `CANCELLED`, and `RECONCILED`, `ADJUSTED`, `RECOUNT_REQUESTED`, issue #599), snapshot (the header after the change; the whole worklist on `OPENED`; the lines that command recorded, ordered by line number; never a quantity on hand; review events add `results`, a reconciliation's results in line order, and `line_id`, the adjusted or marked line), recorded_at (issue #598, CNT-3, AUD-1) |
| `inventory_count_reconciliation` | A | stable id, count_id ref, run_number (from 1, unique per count), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; one run of `INVENTORY_COUNT_RECONCILE` of a finished count (`cya_inv_count_rec_bi`); update/delete refused (issue #599, CNT-4) |
| `inventory_count_line_result` | A | stable id, reconciliation_id ref, count_id ref, line_id ref (unique per run), expected_quantity (the line's stock group's balance from the ledger at the line's counted_at), difference (counted − expected), discrepancy_id? ref (only when the difference is not 0; an open `COUNT_DIFFERENCE` of the line, newly opened or kept from the previous run); inserted only within its running reconciliation (`cya_inv_count_res_bi`); update/delete refused (issue #599, CNT-4, DSC-1) |
| `inventory_count_recount_request` | A | stable id, count_id ref, line_id ref (unique: a current line of a finished count), reason (not blank), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; inserted only by `INVENTORY_COUNT_LINE_RECOUNT` (`cya_inv_count_rcr_bi`); satisfied, on read, by a later finished count of the same stock group; update/delete refused (issue #599, CNT-4) |
| `property_audit_schedule` | M | stable id, scope (home_location_id? ref (NULL: the whole agency), category (binary), location_id? ref, vehicle_id? ref, vehicle_text (binary), custodian_id? ref, responsible_id? ref; at most one narrowing), scope_key (stored generated hash of the scope; unique per organization), title, interval_unit (`DAYS`, `WEEKS`, `MONTHS`), interval_count (1 to 365), anchor_on, active, created_by ref, created_at, revision; inserted active at revision 1 only by `PROPERTY_AUDIT_SCHEDULE_SET` (`cya_prop_audit_sched_bi`); changes only by `PROPERTY_AUDIT_SCHEDULE_SET` or `_STOP`, keeping its scope and creation, revision moving by one (`cya_prop_audit_sched_bu`); never deleted (SPEC 10.13 PROP-10, issue #616) |
| `property_audit_schedule_event` | A | schedule_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence, event_type (`SET`, `STOPPED`), snapshot (the schedule after the change), recorded_at; update/delete refused (issue #616) |
| `property_audit` | M | stable id, schedule_id? ref and due_on? (both or neither; the schedule's scope), scope (as a schedule's), title, status (`OPEN`, `FINISHED`, `CANCELLED`, `RECONCILED`), opened_by ref, opened_at, finished_by? ref and finished_at? (finished and reconciled), cancelled_by? ref, cancelled_at? and cancel_reason (cancelled only), revision; inserted `OPEN` at revision 1 only by `PROPERTY_AUDIT_OPEN` (`cya_prop_audit_bi`); changes `OPEN` to `FINISHED` or `RECONCILED` by `PROPERTY_AUDIT_FINISH`, to `CANCELLED` by `PROPERTY_AUDIT_CANCEL`, and `FINISHED` to `RECONCILED` by `PROPERTY_AUDIT_RECONCILE_FINDING` once no current finding that needs attention is unresolved, keeping its scope, schedule, due date, title and opening (`cya_prop_audit_bu`); never deleted (PROP-10, PROP-11, issue #616) |
| `property_audit_expected` | A | stable id, audit_id ref, entry_number (from 1), asset_id? ref or assignment_id? ref (exactly one, each once per audit), home_location_id, item_id, variant_id?, location_id?, custodian_id?, responsible_id?, vehicle_id?, vehicle_text, open_assignment_id? (an asset's), outstanding_quantity (an assignment's, positive; NULL for an asset); inserted only while its audit's open command runs, matching the live asset or assignment (`cya_prop_audit_exp_bi`); update/delete refused (issue #616) |
| `property_audit_finding` | A | stable id, audit_id ref, finding_number (from 1), command_id ref, actor_user_id ref, actor built-in and custom role snapshots, recorded_at, expected_id? ref (NULL exactly for `UNEXPECTED`), asset_id? ref or assignment_id? ref, home_location_id ref, kind (`FOUND_OK`, `UNEXPECTED`, `DAMAGED`, `WRONG_ASSIGNMENT`, `QUANTITY_SHORT`, `QUANTITY_OVER`, `MISSING`), counted_quantity? (an assignment's), found_location_id?, found_recipient_id? or found_vehicle_id?, damaged, note, condition_id? and condition_event_id? (unique: that command's `CONDITION_CHANGED` asset event; assets only), replaces_id? (unique: a current finding of the same subject); inserted only by `PROPERTY_AUDIT_RECORD`, or `PROPERTY_AUDIT_FINISH` for `MISSING`, on an open audit (`cya_prop_audit_fnd_bi`); update/delete refused (PROP-10, PROP-12, issue #616) |
| `property_audit_resolution` | A | stable id, audit_id ref, finding_id ref (unique), outcome (`CONFIRMED_RECORD`, `RECORDS_CORRECTED`, `NO_ACTION`), reason (required for `NO_ACTION`), asset_event_id?, assignment_event_id? or incident_id? (exactly one for `RECORDS_CORRECTED`, of the finding's subject; none otherwise), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; inserted only by `PROPERTY_AUDIT_RECONCILE_FINDING` (`cya_prop_audit_res_bi`); update/delete refused (PROP-11, issue #616) |
| `property_audit_event` | A | audit_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (`OPENED` exactly at 1), event_type (`OPENED`, `FINDINGS_RECORDED`, `FINISHED`, `CANCELLED`, `FINDING_RECONCILED`), snapshot (the header after the change, its status and revision checked equal to the audit; adds the finding ids, counts or outcome), recorded_at; update/delete refused (AUD-1, issue #616) |
| `inventory_return` | A | stable id, source (as a withdrawal's destination, MOV-4: `AMBULANCE`, `TRAINING`, `STATION`, `EVENT`, `DONATION`, `CUSTOM`, `OTHER`), custom_destination_id? ref (exactly for `CUSTOM`), vehicle_id? ref (only for `AMBULANCE`), source_text (the `OTHER` explanation or the ambulance's name; empty otherwise), notes, withdrawal_id? ref (a `POSTED` withdrawal), posted_transaction_id ref (unique: the posting command's `RETURN` transaction, recorded at posted_at by posted_by), posted_by ref, posted_at; inserted only by its `INVENTORY_RETURN_POST` command, once, with no draft; update/delete refused (MOV-9, issue #593) |
| `inventory_return_line` | A | stable id, return_id ref, line_number (from 1, unique per return), item_id ref, variant_id? ref (of the item), unit_conversion_id? ref (of the item or that variant), quantity (entered units, at least 1), base_quantity, location_id ref, lot (binary), expiry?, withdrawal_line_id? ref (exactly when the return names a withdrawal: a line of it, same item and variant), withdrawal_pick_id? ref (only with a line: a pick of that line that removed stock, with its group's lot and expiry; all returns of the pick at most what it removed), ledger_line_id ref (unique: the equal line of the return's transaction), transfer_shortfall_id? ref (only on a return that names no withdrawal: stock a closed two-stage transfer wrote off and that was found later, of the shortfall's item or variant, lot and expiry; all returns of the shortfall at most its quantity, checked with the shortfall row locked; issue #592); a linked line without a pick returns the line's overdrawn part, all such returns at most its overdrawn quantity; update/delete refused (MOV-9, LED-2, issue #593) |
| `inventory_return_event` | A | return_id ref, command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, sequence (always 1), event_type (`POSTED`), snapshot (the header and its lines ordered by line number, equal to the live rows), recorded_at (the return's posted_at); update/delete refused (AUD-1, issue #593) |
| `inspection_item_catalog_map` | A | stable id, inspection_item_id ref (`item`), catalog_item_id ref, catalog_variant_id? ref (a variant of that catalog item; NULL maps the whole item), variant_key (the variant id, or empty), effect (`MAPPED`, `UNMAPPED`), revision (from 1, consecutive per inspection item, catalog item and variant key; one revision number each), prior_map_id? ref (NULL exactly for revision 1, otherwise the series' latest revision), command_id ref (unique), actor_user_id ref, actor built-in and custom role snapshots, recorded_at; the series alternates from a first `MAPPED`, and a `MAPPED` revision names a stocked item (`INVENTORY`, not `INDIVIDUAL`); the latest `MAPPED` revision of a series is a current mapping; inserted only by `INSPECTION_ITEM_CATALOG_MAP_SET` while it runs (`cya_item_catalog_map_bi`); update/delete refused (issue #610, SPEC 10.16 INT-1, INT-2; §18 kind V, kept as append-only revisions like `inventory_grant`) |
| `inventory_dashboard_preference` | M | stable id, user_id ref (unique per organization; the composite organization/user foreign key keeps the user in that agency), layout (validated JSON object with the complete currently available widget order and a subset of hidden widgets), updated_at; inserted and changed only by the user's audited `SAVE_INVENTORY_DASHBOARD` command, which records prior and new layout snapshots; id, organization and user are immutable, no delete command is exposed and the runtime account has no `DELETE` privilege; layout is presentation state only and every read filters it against current permissions (issue #603, SPEC 10.12 IRP-2) |

### Command, audit and delivery infrastructure

| Table | Kind | Columns and keys |
|---|---|---|
| `command_receipt` | A | id, organization_id, operation_id, actor_user_id? ref, service_identity?, job_key?, command_type, request_digest, result_schema_version, response_status, response_body, recorded_at, correlation_id; unique org/operation_id; human/system CHECK below |
| `audit_event` | A | command_id? ref, request_attempt_id, actor_user_id?, roles_at_time, action, typed target refs?, recorded_at, correlation_id, outcome, reason_code, prior/new snapshot or immutable row refs; no raw requests/tokens |
| `notification_outbox` | A | command_id ref, source event ref (typed name and id), event_type, channel (`IN_APP`/`EMAIL`), recipient_user_id ref, template_key, minimal payload, same-site deep_link, mandatory flag at enqueue, digest_due_at? (an email held for a daily or weekly inventory digest; email only, [inventory notifications](inventory-notifications.md)); unique source event/channel/recipient |
| `notification_delivery_event` | A | outbox_id ref, attempt_number, outcome, safe error_code? (`NOT_VISIBLE` and `PREFERENCE_DISABLED` mark a digest row dropped, not failed; issue #602), recorded_at; unique outbox/attempt |
| `notification_requeue` | A | outbox_id ref (an email), after_attempt (its latest attempt, which gave up), actor_user_id ref (the Administrator), command_id ref, recorded_at; unique outbox/after_attempt; delivery counts attempts again after it (issue #224) |
| `notification_read` | A | outbox_id ref (in-app item), user_id ref (the recipient), command_id ref, recorded_at; unique outbox; "unread" is the absence of a row |
| `attachment` | A | typed parent FK, object key, media type, byte size, digest, validation result; no uploaded bytes in DB; access derives from parent |
| `notification_pref` | M | user_id ref, event/channel, enabled, frequency (`IMMEDIATE`, `DAILY` or `WEEKLY`; anything but `IMMEDIATE` only for `EMAIL` of an inventory event, issue #602); unique user/event/channel; cannot override mandatory organization policy |
| `mail_relay` | M | organization_id (unique), host, port, tls_mode (`STARTTLS` or `TLS`; plaintext refused), auth_mode (`PASSWORD` or `IP`), username, password_ciphertext (Fernet under the root-held `CYA_MAIL_RELAY_KEY`; empty with IP authentication), sender, revision (no alert recipients since SPEC 13.0.0; the old operator_addresses and deputy_addresses columns were dropped in #452); administrator-set through the audited `MAIL_RELAY_SET` command, whose snapshots record only whether a password is set (SPEC 4.2.0 DEP-13, issue #8) |
| `notification_policy` | M | organization_id, event_type, channel, mandatory; unique organization/event/channel; administrator-set through an audited command; no default rows |
| `notification_recipient_rule` | M | organization_id, event_type, recipient kind (`ASSIGNEE`, `REPORTER`, `REQUESTER`, `PARTICIPANTS`, `SUPERVISORS`, `ADMINISTRATORS`, `VEHICLE_CREW`, `PERSON`, `LOCATION_PERMISSION`), enabled; unique organization/event/recipient; an administrator override of the documented default recipients, set through an audited command ([issue #14](https://github.com/JustApu/CheckYourAmbulance/issues/14)) |
| `notification_recipient_target` | M | organization_id, event_type, kind (`ROLE`, `CUSTOM_ROLE`, `USER`), exactly one of built_in_role, custom_role_id ref or user_id ref matching the kind (same-agency FKs), enabled; unique organization/event/reference; a role, custom role or user an Administrator named for an inventory event, set through the audited `NOTIFICATION_RECIPIENT_TARGET_SET` command; removal switches it off ([inventory notifications](inventory-notifications.md), issue #602) |
| `item_lock`, `vehicle_lock`, `deficiency_lock` | M | organization_id and target FK unique; no business state; prepared at publication/entity creation |
| `session_projection`, `deficiency_projection` | M | session_id/deficiency_id ref unique, cached state/activity/end instant (`ends_at`) or status/assignee/deadline/severity_version_id, last applied event ref; disposable, rebuildable, never historical authority |
| `obligation_projection` | M | obligation_id ref primary key, organization_id ref, vehicle_id denormalized UUID (no mutable-vehicle FK), due_at, routine, selected, effective evidence JSON, refreshed_at; disposable current-read acceleration, indexed by organization/vehicle/due; historical authority remains the event rows |

#### Cross-database photo purge markers (routing database)

These rows are in the routing database, separate from agency photo and file metadata. They contain
identifiers and reasons only, never image bytes. `routing_photo_purge` is append-only and unique
per agency/operation and agency/file identifier; it records the agency's purge for replay after an
agency restore. `routing_photo_purge_archive_deletion` is append-only and unique per purge; it
records the operator's audited deletion from the off-host archive. Both require their routing audit
event and reject updates and deletes.

| Table | Kind | Columns and keys |
|---|---|---|
| `routing_photo_purge` | Routing A | agency ref, file identifier, photo id (the owner's id), owner_kind (`DEFICIENCY_PHOTO` with file_kind `JPEG`, or `PROPERTY_INCIDENT_FILE` or `MAINTENANCE_FILE` with `JPEG` or `PDF`; issues #617 and #809), file_kind, operation id, reason, recorded_at, routing audit event ref whose action matches the owner; unique agency/operation and agency/file identifier |
| `routing_photo_purge_archive_deletion` | Routing A | purge ref unique, routing audit event ref whose action matches the purge's owner (`DEFICIENCY_PHOTO_ARCHIVE_DELETE`, `PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE` or `MAINTENANCE_FILE_ARCHIVE_DELETE`; issues #617 and #809), recorded_at |

The receipt reserves a client operation across **all** command kinds. A check,
reading, deficiency creation or seal command also carries the same operation_id
on its primary created row, unique per organization as §18.1 requires. Rows
generated as side effects refer to the command and ordinal; they are not
independent client creates. One receipt may describe several atomic effects.
Unknown/failed/warning operations leave no receipt. System jobs use deterministic
job keys plus business uniqueness (e.g. obligation natural key), not random IDs
on every rerun. A receipt CHECK permits exactly two cases: human actor non-null
and service_identity/job_key both null, or human actor null and both nonempty
service_identity and nonempty job_key. System role snapshots are an empty array;
service_identity is an allowlisted worker action, not a user. Business/event
actor columns and audit attribution must match the receipt; job events copy its
service identity. Anonymous denied-attempt audit rows have no receipt and remain
distinct from authenticated service commands. No fabricated user is needed.

Client and worker operation IDs occupy disjoint UUID keyspaces. Every HTTP
write requires an RFC 4122-layout **version 4** operation_id; internal job
receipts require **version 5**. Validate the parsed UUID's variant and version
without coercing its bits (never pass a version override to the UUID parser).
Reject noncanonical strings, other variants/versions and client service fields
as `400 MALFORMED_REQUEST` before receipt lookup or insertion. The receipt's
DB CHECK also requires v4 in the human case and v5 in the service case, with
canonical format/variant checks. Keep UNIQUE(organization_id, operation_id):
changing a job's version nibble to 4 produces a different key, not a collision.

Jobs derive operation_id using Python `uuid.uuid5(UUID(organization_id), name)`
where name is compact ASCII JSON of the ordered string array
`["cya-job-v1", service_identity, command_type, job_key]`, encoded with
`ensure_ascii=True, separators=(",", ":")`. job_key is itself a compact JSON
array of canonical string components (UUIDs lowercase, instants UTC RFC3339),
so concatenation cannot collide at field boundaries. It identifies a
business unit, not wake time: generation uses vehicle/item/D plus requirement
revision; reconciliation includes publication and prior selection; auto-close
uses session plus last persisted activity command; delivery uses outbox ID plus
attempt ordinal. Retries reuse the key; new activity/revision or a new delivery
attempt defines a new unit. Reject client-supplied service fields. Replay
compares complete human/service identity and command key; a UUID collision with
a different identity/key fails closed, never returns the other principal's
result, and records a separate service-failure audit plus an operator-visible
failed-job alert. Use the audit-only failure path if that audit cannot commit;
never describe a failed audit as persisted. The alert must not depend solely
on the colliding job's receipt/outbox, and must identify the blocked job safely
for recovery without deleting its competing immutable receipt.
Receipt payloads contain the stable committed acknowledgement,
not mutable current statuses. Read current status separately on replay.

## 3. Enforcement and transaction boundary

Runtime grants: `SELECT, INSERT` on **every A table** listed above; no UPDATE,
DELETE, DDL, TRIGGER, GRANT OPTION, REPLACE or upsert path. Schema owner creates
tables, constraints and BEFORE UPDATE/DELETE rejection triggers. It is never
the runtime connection. Runtime may update M headers/preferences and lock
anchors under audit; no blanket database-wide UPDATE grant. V draft tables
have narrowly scoped write grants plus publication-freeze triggers. Rebuildable
projections are separate tables, never the historical source. Keep an explicit
A/V/M table manifest in migrations for [issue #23](https://github.com/JustApu/CheckYourAmbulance-archive/issues/23) privilege enumeration tests.

M does **not** permit editing historical columns inside a header. Each M table
has a BEFORE UPDATE trigger rejecting changes to id, organization_id and any
creation command/actor/time columns it carries. Additional protected columns:

| M header | Additional immutable columns |
|---|---|
| `user` | idp_issuer, idp_subject; email/display_name/active remain audited mutable attributes |
| `inspection_session` | vehicle_id, checklist_version_id, asset_id, equipment_checklist_id, equipment_version_id, opened_at, resume_limit_hours (all header facts) |
| `deficiency` | operation_id, reported_at, reporter, category_version_id, severity_version_id, summary, description, vehicle_id, item_id, kit_id, compartment_id (all creation facts) |
| lock anchors | target IDs; locking must not retarget an anchor |

Use null-safe comparisons so null-to-value changes cannot evade a trigger.
Runtime has no DELETE on headers. Wholly immutable headers get SELECT/INSERT
only; triggers additionally protect against accidental future UPDATE grants.
Projection tables alone hold cached session/deficiency fields with restrictive
FKs to headers. Mutable attributes still require atomic audit. Django must
explicitly INSERT preallocated UUID rows (UUID-field default or
`force_insert=True`), not save via an UPDATE attempt. Published V rows **and
their children** reject UPDATE/DELETE. Test these boundaries beyond A tables.

The [spike](spikes/oq24-architecture-spike.md) demonstrated that INSERT succeeds
with UPDATE/DELETE denied on its three append-only tables, including through
Django. That is evidence for the mechanism, **not proof for these unbuilt
tables**. Every future table must pass positive append and negative mutation
tests using the actual runtime account; include malformed inserts and triggers.
DB checks do not authenticate an actor supplied by a compromised application;
server authentication and authorization are still mandatory. Schema-owner abuse
is outside runtime immutability and needs separate operational logging.

On every connection enforce UTC, strict SQL mode, foreign-key and check
enforcement, with startup refusal on mismatch. Use READ COMMITTED and explicit
row locks so reads after acquiring a lock see preceding commits. Verify actual
settings in MariaDB, not only Django configuration. All writers touching a
resource follow the same lock protocol, including jobs and corrections.

Command sequence:

1. For HTTP commands, authenticate, enforce CSRF and body/field limits, derive
   organization and actor from the session; never accept client role, service
   identity or server-time claims. Internal workers instead derive the fixed
   service identity, organization and deterministic job key from trusted job
   configuration and validate the allowed command type. They do not create a
   browser session or impersonate a role-bearing human.
2. Enter an explicit outer `transaction.atomic()` (not a surrounding
   `ATOMIC_REQUESTS` transaction). Lock actor/affected users in ID order and
   recheck active state and roles. Role changes follow the organization guard
   described above before user locks. Replays also require current access.
   Jobs have no actor user to lock; they validate their service command policy
   and then take the same resource anchors as human commands.
3. Look up the receipt and return a permitted replay if it exists. If absent,
   continue without a committed reservation; receipt-insert arbitration below
   resolves concurrent operations even when they target different resources.
4. Acquire existing anchors in order: vehicles, kits, items (vehicle/item
   order), deficiencies; sort IDs within each group. Discover all affected
   resources first and revalidate after locking. If scope grew, roll back and
   restart with the expanded set, bounded by the retry limit; never acquire a
   newly discovered earlier-order lock mid-transaction. A missing anchor is a
   configuration failure, never lazily created during a check.
   Deficiency reports and correction-time scope resolution also lock the
   organization's checklist-template rows in ID order after the vehicle and
   before deficiency rows, serializing scope snapshots with template publication.
5. Re-read the receipt after acquiring resource locks: a concurrent identical
   command may have committed while this request waited. Return that committed
   result before conflict validation. Resolve eligible obligations and chain state, compare concurrency bases,
   validate permissions, type rules, deficiency transitions and scope. Warnings
   or rejection roll back the entire command.
6. Preallocate result/event IDs and construct the complete acknowledgement.
   INSERT the complete receipt, then append business rows, related events,
   audit and notification intents referencing it in the same transaction.
   The receipt's JSON result references the allocated IDs; it has no reverse
   FK to not-yet-inserted business rows. Any later failure rolls it all back.
   Never update an append-only receipt.
7. Exit atomic successfully before acknowledging Saved. Publish live hints
   only after commit. A durable outbox preserves notification intent if the
   process dies before publication; clients reconcile authoritative queries.

**Receipt arbitration:** step 3 performs only a lookup. Step 6 INSERTs the
complete receipt under its unique key before any row references it. If two
transactions with different resource locks use the same operation ID, the
losing transaction rolls back, then reads and returns the winner after leaving
atomic. Catch `IntegrityError` outside atomic, and recognize only a confirmed
duplicate receipt key as replay; other integrity errors are failures. No update
to an A receipt and no separately committed reservation is needed. Preallocated
UUIDs from a rolled-back attempt are discarded; the winning result is returned.
Never `INSERT IGNORE`, `REPLACE`, or `ON DUPLICATE KEY UPDATE`.

Reuse of an operation ID by its original human actor or identical service/job
identity returns its original committed
result; it cannot execute a different command. Compare command type, actor and
digest to detect misuse; a different actor receives a generic conflict without
another user's result. A changed request from the same actor receives the
original acknowledgement with an operation-reuse indicator; clients must issue
a new UUID for a new decision. Canonical digest includes command/path and
validated semantic fields, not CSRF token or transport headers.

Retry a **fully rolled-back** deadlock at most three attempts with bounded
jitter; exhaustion returns `503 RETRY_LATER`. Scope rediscovery shares that
budget. Never blindly retry a timeout/disconnect with an ambiguous commit:
discard the connection and resolve using the same operation ID. All independent
commands remain possible; database critical sections are brief serialization,
not human-held inspection locks (CON-1).

### Command type insert guards

Per SPEC §17.7 item 4 and §16.1 (AUD-1, AUD-3), database triggers protect
append-only and versioned tables on `INSERT` to guarantee that every row
references a command receipt with an authorized `command_type`:

| Table | Trigger Name | Authorized `command_receipt.command_type` |
|---|---|---|
| `role_grant` | `cya_role_integrity_bi` | `'ROLE_CHANGE'`, `'ROLE_CHANGES'` (one role-page Save, issue #236), `'INITIAL_CREW'`, `'BOOTSTRAP_ADMINISTRATOR'`, `'INITIAL_EMT'`, `'USER_ACCOUNTS_CREATE'` (the Crew grant of each account an Administrator adds, issue #365) |
| `custom_role_event` | `cya_custom_role_event_bi` | `'CUSTOM_ROLE_CREATE'`, `'CUSTOM_ROLE_RENAME'`, `'CUSTOM_ROLE_RETIRE'` |
| `custom_role_assignment` | `cya_custom_assign_bi` | `'CUSTOM_ROLE_ASSIGN'`, `'CUSTOM_ROLE_REVOKE'` |
| `maintenance_grant` | `cya_maintenance_grant_bi` | `'MAINTENANCE_GRANT_SET'`; `'MAINTENANCE_ACCESS_BOOTSTRAP'` from service identity `maintenance.access.bootstrap` |
| `maintenance_template` | `cya_maintenance_template_bi` | `'MAINTENANCE_TEMPLATE_SAVE'`, `'MAINTENANCE_TEMPLATE_SET_ACTIVE'` |
| `maintenance_rule` | `cya_maintenance_rule_bi` | `'MAINTENANCE_RULE_CREATE'`, `'MAINTENANCE_TEMPLATE_APPLY'` |
| `maintenance_rule_version` | `cya_maintenance_rule_version_bi` | `'MAINTENANCE_RULE_CREATE'` or `'MAINTENANCE_TEMPLATE_APPLY'` (`CREATED`), `'MAINTENANCE_RULE_CHANGE'`, `'MAINTENANCE_RULE_END'`, `'MAINTENANCE_RULE_RESTART'`, each matched to its event |
| `maintenance_work` | `cya_maintenance_work_bi` | `'MAINTENANCE_WORK_POST'` |
| `maintenance_work_version` | `cya_maintenance_work_version_bi` | `'MAINTENANCE_WORK_POST'` (`POSTED`), `'MAINTENANCE_WORK_CORRECT'`, `'MAINTENANCE_WORK_VOID'` |
| `maintenance_work_draft` | `cya_maintenance_work_draft_bi`, `cya_maintenance_work_draft_bu` | `'MAINTENANCE_WORK_DRAFT_SAVE'`, `'MAINTENANCE_WORK_DRAFT_CANCEL'`, `'MAINTENANCE_WORK_POST'` |
| `maintenance_problem_link` | `cya_maintenance_problem_link_bi` | `'MAINTENANCE_WORK_PROBLEM_LINK'`, `'MAINTENANCE_WORK_PROBLEM_UNLINK'` |
| `maintenance_file` | `cya_maintenance_file_bi` | `'MAINTENANCE_FILE_ADD'`, whose response names the file, with its operation_id |
| `maintenance_file_event` | `cya_maintenance_file_event_bi` | `'MAINTENANCE_FILE_MARK'` (`INVOICE`, `NOT_INVOICE`), `'MAINTENANCE_FILE_REMOVE'`, `'MAINTENANCE_FILE_PURGE'`, whose response names the file; the last two also for `worker.photo_purge_restore`, with no user and the receipt's service and job key |
| `maintenance_setting` | `cya_maintenance_setting_bi` | `'MAINTENANCE_MARGINS_SET'` |
| `maintenance_contract` | `cya_maintenance_contract_bi` | `'MAINTENANCE_CONTRACT_CREATE'` |
| `maintenance_contract_version` | `cya_maintenance_contract_version_bi` | `'MAINTENANCE_CONTRACT_CREATE'` (`CREATED`), `'MAINTENANCE_CONTRACT_CHANGE'` (`CHANGED`), `'MAINTENANCE_CONTRACT_END'` (`ENDED`) |
| `maintenance_contract_term` | `cya_maintenance_contract_term_bi` | `'MAINTENANCE_CONTRACT_CREATE'`, `'MAINTENANCE_CONTRACT_TERMS'` |
| `maintenance_contract_cost` | `cya_maintenance_contract_cost_bi` | `'MAINTENANCE_CONTRACT_CREATE'`, `'MAINTENANCE_CONTRACT_TERMS'` |
| `maintenance_contract_coverage` | `cya_maintenance_contract_coverage_bi` | `'MAINTENANCE_CONTRACT_CREATE'`, `'MAINTENANCE_CONTRACT_COVER'` |
| `maintenance_contract_subject` | `cya_maintenance_contract_subject_bi` | `'MAINTENANCE_CONTRACT_CREATE'`, `'MAINTENANCE_CONTRACT_COVER'` |
| `maintenance_contract_link` | `cya_maintenance_contract_link_bi` | `'MAINTENANCE_WORK_POST'` or `'MAINTENANCE_WORK_CONTRACT_LINK'` (`LINKED`), `'MAINTENANCE_WORK_CONTRACT_UNLINK'` (`UNLINKED`) |
| `maintenance_contract_alert_event` | `cya_maintenance_contract_alert_event_bi` | `'MAINTENANCE_CONTRACT_ALERT_DAILY'`, of `worker.maintenance_alerts` with no user |
| `maintenance_contract_alert` | `cya_maintenance_contract_alert_bi` | its event's, through the held email that it names |
| `purchasing_list_value` | `cya_purchasing_list_value_bi` | `'PURCHASING_LIST_VALUE_CREATE'` |
| `purchasing_list_value_version` | `cya_purchasing_list_value_version_bi` | `'PURCHASING_LIST_VALUE_CREATE'`, `'PURCHASING_LIST_VALUE_CHANGE'`, `'PURCHASING_LIST_VALUE_RETIRE'`, `'PURCHASING_LIST_VALUE_RESTORE'`, each matched to its event |
| `purchase_allocation` | `cya_purchase_allocation_bi` | `'PURCHASE_ALLOCATION_SET'`; the commands of requests and orders are added with their tables (issues #627 and #629) |
| `inventory_grant` | `cya_inventory_grant_bi` | `'INVENTORY_GRANT_SET'`; `'INVENTORY_ACCESS_BOOTSTRAP'` from service identity `inventory.access.bootstrap` |
| `catalog_event` | `cya_catalog_evt_bi` | `INVENTORY_IMPORT` for the item ids in its response; otherwise `'CATALOG_ITEM_CREATE'`, `'CATALOG_ITEM_UPDATE'`, `'CATALOG_ITEM_SET_ACTIVE'`, `'CATALOG_VARIANT_CREATE'`, `'CATALOG_VARIANT_UPDATE'`, `'CATALOG_VARIANT_SET_ACTIVE'`, `'CATALOG_BARCODE_ADD'`, `'CATALOG_BARCODE_RETIRE'`, `'CATALOG_SOURCE_ADD'`, `'CATALOG_SOURCE_UPDATE'`, `'CATALOG_SOURCE_SET_ACTIVE'` (issue #582), each matched to its event type |
| `supplier` | `cya_supplier_bi` | `'SUPPLIER_CREATE'` of the row's agency, whose response `supplier_id` is the row's id, while it runs (no `supplier_event` names it yet); the row starts active at revision 1 (issue #675). `INVENTORY_IMPORT` may insert each supplier its response names, active at revision 1, while it runs |
| `supplier_event` | `cya_supplier_evt_bi` | `INVENTORY_IMPORT` for each event type of the suppliers its response names, while it runs; `'SUPPLIER_CREATE'`, `'SUPPLIER_UPDATE'`, `'SUPPLIER_SET_ACTIVE'`, each matched to its event type, with the command's response `supplier_id` naming the event's supplier; the snapshot is bound to the live row (issue #675) |
| `ledger_transaction` | `cya_ledger_txn_bi` | `INVENTORY_IMPORT` for a `RECEIPT`/`OPENING_BALANCE` whose id is in its `transaction_ids`, with a posted receipt's transaction bound by `receipt_transactions`; `'LEDGER_POST'` (issue #584), or `'INVENTORY_RECEIPT_POST'` for a `RECEIPT` transaction whose id is the command's response `transaction_id` (issue #587), or `'INVENTORY_WITHDRAWAL_POST'` likewise for a `WITHDRAWAL` transaction (issue #590), or `'INVENTORY_RETURN_POST'` likewise for a `RETURN` transaction (issue #593), or `'INVENTORY_TRANSFER_POST'` likewise for a `TRANSFER` transaction (issue #591), or `'INVENTORY_TRANSFER_DISPATCH'` or `'INVENTORY_TRANSFER_RECEIVE'` for a `TRANSFER` transaction and `'INVENTORY_TRANSFER_CLOSE'` for a `TRANSIT_SHORTFALL` transaction, whose response names the transfer (issue #592), or `'INVENTORY_DISPOSITION_POST'` likewise for a `DISPOSITION` transaction (issue #594), or `'PROPERTY_ASSIGNMENT_ASSIGN'` likewise for a `PROPERTY_ASSIGN` transaction and `'PROPERTY_ASSIGNMENT_RETURN'` for a `PROPERTY_RETURN` one (issue #613; `LEDGER_POST` never posts these two), or `'INVENTORY_CORRECT'` for a `CORRECTION` whose id is the response `correction_id` or a replacement whose id is the response `replacement_id`, each naming the corrected transaction (issue #596; `LEDGER_POST` never posts a `CORRECTION` or sets corrects_id), or `'INVENTORY_COUNT_LINE_ADJUST'` for a `COUNT_ADJUSTMENT` whose id is the response `transaction_id` and whose count line is the response `line_id` (issue #599; `LEDGER_POST` never posts one), matched to the transaction's actor and recorded_at |
| `cost_correction` | `cya_cost_corr_bi` | `'COST_CORRECT'` (issue #586) |
| `catalog_supplier_quote` | `cya_supplier_quote_bi` | `'CATALOG_QUOTE_ADD'` (issue #586); `INVENTORY_IMPORT` for each quote its response names, while it runs |
| `receipt_type_event` | `cya_receipt_type_evt_bi` | `'RECEIPT_TYPE_CREATE'`, `'RECEIPT_TYPE_UPDATE'`, `'RECEIPT_TYPE_SET_ACTIVE'`, each matched to its event type, with the command's response `receipt_type_id` naming the event's type; the snapshot is bound to the live row (issue #668) |
| `inventory_receipt` | `cya_inv_receipt_bi` | `INVENTORY_IMPORT` for each receipt its response names; `'INVENTORY_RECEIPT_CREATE'` of the row's agency, whose response `receipt_id` is the row's id, while it runs (no `inventory_receipt_event` names it yet), whose actor and recorded_at are the row's created_by_id and created_at (issue #684) |
| `inventory_receipt_event` | `cya_inv_receipt_evt_bi` | `INVENTORY_IMPORT` for `CREATED`/`POSTED` of each receipt its response names, while it runs; `'INVENTORY_RECEIPT_CREATE'`, `'INVENTORY_RECEIPT_UPDATE'`, `'INVENTORY_RECEIPT_DISCARD'`, `'INVENTORY_RECEIPT_POST'`, each matched to its event type; the snapshot must equal the live receipt and its lines (issue #587) |
| `inventory_discrepancy_event` | `cya_inv_disc_evt_bi` | `OPENED`: the source command's receipt (the source transaction's command when one is named); `'INVENTORY_DISCREPANCY_SET_STATUS'`, `'INVENTORY_DISCREPANCY_ASSIGN'`, `'INVENTORY_DISCREPANCY_NOTE'`, `'INVENTORY_DISCREPANCY_LINK_CORRECTION'`, each matched to its event type, actor and recorded_at (issue #589); `OPENED` of a count difference: `'INVENTORY_COUNT_RECONCILE'` of its line's count; `OPENED` of a property finding: `'PROPERTY_AUDIT_FINISH'` of its finding's audit (issue #616); `CORRECTION_LINKED` also `'INVENTORY_COUNT_LINE_ADJUST'` for its own adjustment of the line (issue #599); `CORRECTION_LINKED` never on a property finding (issue #616) |
| `scan_label` | `cya_scan_label_bi` | `'SCAN_LABEL_ISSUE'` |
| `recipient_event` | `cya_recipient_evt_bi` | `'RECIPIENT_CREATE'`, `'RECIPIENT_UPDATE'`, `'RECIPIENT_SET_ACTIVE'`, `'RECIPIENT_LINK_USER'`, each matched to its event type |
| `property_asset_event` | `cya_property_asset_evt_bi` | `'PROPERTY_ASSET_CREATE'`, `'PROPERTY_ASSET_UPDATE'`, `'PROPERTY_ASSET_MOVE'`, `'PROPERTY_ASSET_CUSTODY'`, `'PROPERTY_ASSET_RESPONSIBILITY'`, `'PROPERTY_ASSET_REHOME'`, `'PROPERTY_ASSET_ATTACH'`, `'PROPERTY_ASSET_STATUS'`, `'PROPERTY_ASSET_COST_CORRECT'`, each matched to its event type, whose receipt names the event's asset; one event per command (issue #611). Also `'PROPERTY_ASSIGNMENT_ASSIGN'` and `'PROPERTY_ASSIGNMENT_RETURN'` for `CUSTODY_CHANGED` (to or from the assignment's recipient) and those two and `'PROPERTY_ASSIGNMENT_CONVERT'` for `STATUS_CHANGED` (issuing permanently with the asset's status as the prior status, or restoring exactly that prior status), each bound to the same command's assignment event; `'PROPERTY_ASSET_STATUS'` never sets or clears `PERMANENTLY_ISSUED` (issue #613). Since issue #617, `CONDITION_CHANGED` comes from `'PROPERTY_ASSET_CONDITION'`, or from `'PROPERTY_ASSET_MOVE'`, `'PROPERTY_ASSIGNMENT_ASSIGN'` `'PROPERTY_ASSIGNMENT_RETURN'` or `'PROPERTY_AUDIT_RECORD'` (whose response `condition_asset_ids` names the asset, issue #616) after that command's own event for the asset, always to another active condition value and never on a retired or written-off asset; `'PROPERTY_ASSET_STATUS'` never retires or writes off, and `'PROPERTY_INCIDENT_RESOLVE'` changes the status only to its incident's outcome, with its reason. Since issue #841, `'EQUIPMENT_ASSET_STATUS'` puts an asset in or out of service, with a reason, only from the other of these two statuses |
| `property_assignment_event` | `cya_property_assignment_evt_bi` | `'PROPERTY_ASSIGNMENT_ASSIGN'` for `ASSIGNED`, `'PROPERTY_ASSIGNMENT_RETURN'` for `RETURNED`, `'PROPERTY_ASSIGNMENT_CONVERT'` for `CONVERTED`, `'PROPERTY_ASSIGNMENT_OVERRIDE'` for `POLICY_OVERRIDDEN`, whose response names the event's assignment (issue #613) |
| `property_return_policy` | `cya_property_return_policy_bi` | `'PROPERTY_RETURN_POLICY_SET'`, whose response names the version (issue #613) |
| `property_confirmation_policy` | `cya_property_confirmation_policy_bi` | `'PROPERTY_CONFIRMATION_POLICY_SET'`, whose response names the version (issue #614) |
| `property_acknowledgment` | `cya_property_acknowledgment_bi` | `'PROPERTY_ASSIGNMENT_ASSIGN'` for `REQUESTED`, `'PROPERTY_ACKNOWLEDGMENT_SET'` for `REQUESTED` and `EXEMPTED`, `'PROPERTY_CONFIRMATION_RECORD'` for `CONFIRMED`, `'PROPERTY_ASSIGNMENT_RETURN'` and `'PROPERTY_ASSIGNMENT_CONVERT'` for `CLOSED`, and `'PROPERTY_CONFIRMATION_JOB'` from service identity `worker.property_confirmations`, with no actor, for `REMINDED` and `MISSED`; the response names the assignment and the command is still running (issue #614) |
| `possession_verification` | `cya_possession_verification_bi` | `'PROPERTY_CONFIRMATION_RECORD'` for `CONFIRMED`, `'PROPERTY_ASSIGNMENT_RETURN'` and `'PROPERTY_ASSIGNMENT_CONVERT'` for `CLOSED`, and `'PROPERTY_CONFIRMATION_JOB'`, as above, for `REQUESTED`, `REMINDED`, `MISSED` and `CLOSED` (issue #614) |
| `property_recovery` | `cya_property_recovery_bi` | `'PROPERTY_RECOVERY_START'`, whose response names the recovery and its recipient, or `'RECIPIENT_SET_ACTIVE'`, whose response names the recipient, for `STARTED`; `'PROPERTY_RECOVERY_FINISH'` for `FINISHED` and `'PROPERTY_RECOVERY_CANCEL'` for `CANCELLED`, whose response names the recovery; the command is still running (issue #615) |
| `property_recovery_item` | `cya_property_recovery_item_bi` | `'PROPERTY_RECOVERY_START'` and `'RECIPIENT_SET_ACTIVE'` (the command that started the recovery), `'PROPERTY_ASSIGNMENT_ASSIGN'` and `'PROPERTY_ASSIGNMENT_CONVERT'` for `LISTED`, `'PROPERTY_ASSIGNMENT_RETURN'` for `RECOVERED`, `'PROPERTY_ASSIGNMENT_CONVERT'` for `REMOVED`, `'PROPERTY_RECOVERY_EXCEPTION'` for `EXCEPTION`; the response names the assignment, except at a start; the command is still running (issue #615) |
| `eligibility_group` | `cya_eligibility_group_bi` | `'ELIGIBILITY_GROUP_SET'`, whose response names the version; the command is still running (issue #618) |
| `eligibility_membership` | `cya_eligibility_membership_bi` | `'ELIGIBILITY_MEMBER_SET'`, whose response names the row; the command is still running (issue #618) |
| `issuance_template` | `cya_issuance_template_bi` | `'ISSUANCE_TEMPLATE_SET'`, whose response names the version; the command is still running (issue #618) |
| `issuance_template_line` | `cya_issuance_template_line_bi` | `'ISSUANCE_TEMPLATE_SET'`, whose response names the line's version; the command is still running (issue #618) |
| `issuance_exception` | `cya_issuance_exception_bi` | `'ISSUANCE_EXCEPTION_GRANT'` for an exception and `'ISSUANCE_EXCEPTION_REVOKE'` for its end, whose response names the row; the command is still running (issue #618) |
| `property_condition_event` | `cya_property_condition_evt_bi` | `'PROPERTY_CONDITION_CREATE'`, `'PROPERTY_CONDITION_UPDATE'`, `'PROPERTY_CONDITION_SET_ACTIVE'`, each matched to its event type, whose response names the event's condition value; the snapshot must equal the live value, including name_key, or its next revision (issue #617) |
| `property_incident` | `cya_property_incident_bi` | `'PROPERTY_INCIDENT_REPORT'` of the row's agency, whose response `incident_id` is the row's id, while it runs, whose actor and recorded_at are the row's reported_by_id and reported_at (issue #617) |
| `property_incident_event` | `cya_property_incident_evt_bi` | `'PROPERTY_INCIDENT_REPORT'` for `REPORTED`, `'PROPERTY_INCIDENT_RESOLVE'` for `RESOLVED`, whose response names the event's incident (issue #617) |
| `property_incident_file` | `cya_property_incident_file_bi` | `'PROPERTY_INCIDENT_FILE_ADD'` of the row's agency, whose response names the row and its incident, with the row's actor, recorded_at and operation_id, and the stored file that command wrote (issue #617) |
| `property_incident_file_event` | `cya_property_incident_fevt_bi` | `'PROPERTY_INCIDENT_FILE_REMOVE'` for `REMOVE` and `'PROPERTY_INCIDENT_FILE_PURGE'` for `PURGE`, whose response `file_id` names the event's file, with the event's recorded_at and operation_id, next in sequence; its actor is the receipt's user, or for `worker.photo_purge_restore` no user and the receipt's service and job key (issue #617) |
| `inventory_destination_event` | `cya_inv_destination_evt_bi` | `'INVENTORY_DESTINATION_CREATE'`, `'INVENTORY_DESTINATION_UPDATE'`, each matched to its event type, whose response names the event's destination (issue #590) |
| `inventory_withdrawal` | `cya_inv_withdrawal_bi` | `'INVENTORY_WITHDRAWAL_CREATE'` of the row's agency, whose response `withdrawal_id` is the row's id, while it runs (no `inventory_withdrawal_event` names it yet), whose actor and recorded_at are the row's created_by_id and created_at (issue #684) |
| `inventory_withdrawal_event` | `cya_inv_withdrawal_evt_bi` | `'INVENTORY_WITHDRAWAL_CREATE'`, `'INVENTORY_WITHDRAWAL_UPDATE'`, `'INVENTORY_WITHDRAWAL_DISCARD'`, `'INVENTORY_WITHDRAWAL_POST'`, each matched to its event type, whose response names the event's withdrawal; the snapshot must equal the live withdrawal, its lines and picks (issue #590); since issue #610 the header has eleven keys and its `deficiency_id` must equal the withdrawal's |
| `inventory_disposition_reason_event` | `cya_inv_disposition_reason_evt_bi` | `'INVENTORY_DISPOSITION_REASON_CREATE'`, `'INVENTORY_DISPOSITION_REASON_UPDATE'`, `'INVENTORY_DISPOSITION_REASON_SET_ACTIVE'`, each matched to its event type, whose response names the event's reason; the snapshot must equal the live reason, including name_key, or its next revision (issue #594) |
| `inventory_disposition_event` | `cya_inv_disposition_evt_bi` | `'INVENTORY_DISPOSITION_CREATE'`, `'INVENTORY_DISPOSITION_UPDATE'`, `'INVENTORY_DISPOSITION_DISCARD'`, `'INVENTORY_DISPOSITION_POST'`, each matched to its event type, whose response names the event's disposition; the snapshot must equal the live disposition, its reason/supplier names, lines and picks (issue #594) |
| `inventory_transfer_event` | `cya_inv_transfer_evt_bi` | `'INVENTORY_TRANSFER_CREATE'`, `'INVENTORY_TRANSFER_UPDATE'`, `'INVENTORY_TRANSFER_DISCARD'`, `'INVENTORY_TRANSFER_POST'` (issue #591), `'INVENTORY_TRANSFER_DISPATCH'`, `'INVENTORY_TRANSFER_RECEIVE'`, `'INVENTORY_TRANSFER_CLOSE'` (issue #592), each matched to its event type, whose response names the event's transfer; the snapshot must equal the live transfer, its lines and picks |
| `inventory_transfer_receipt` | `cya_inv_transfer_rcpt_bi` | `'INVENTORY_TRANSFER_RECEIVE'` of the row's transfer while it runs (no `inventory_transfer_event` names it yet), recording that command's `TRANSFER` transaction (issue #592) |
| `inventory_transfer_receipt_line` | `cya_inv_transfer_rcpt_line_bi` | `'INVENTORY_TRANSFER_RECEIVE'` of the receipt's transfer while it runs (issue #592) |
| `inventory_transfer_shortfall` | `cya_inv_transfer_short_bi` | `'INVENTORY_TRANSFER_CLOSE'` of the row's transfer while it runs, whose `TRANSIT_SHORTFALL` line and `TRANSFER_SHORT` discrepancy it records (issue #592) |
| `storage_location` (kind `IN_TRANSIT`) | `cya_storage_location_transit_bi` | `'INVENTORY_TRANSFER_DISPATCH'` whose response `transit_location_id` is the row's id and whose response `transfer_id` is the row's transfer, a two-stage draft of the row's agency with no in-transit location yet, while it runs (issue #592) |
| `inventory_count_event` | `cya_inv_count_evt_bi` | `INVENTORY_IMPORT` for `OPENED`/`FINISHED` of each count its response names, while it runs; `'INVENTORY_COUNT_OPEN'` (`OPENED`), `'INVENTORY_COUNT_RECORD'` (`LINES_RECORDED`), `'INVENTORY_COUNT_FINISH'` (`FINISHED` of a session), `'INVENTORY_SPOT_COUNT'` (`FINISHED` of a spot count), `'INVENTORY_COUNT_CANCEL'` (`CANCELLED`), `'INVENTORY_COUNT_RECONCILE'` (`RECONCILED`), `'INVENTORY_COUNT_LINE_ADJUST'` (`ADJUSTED`), `'INVENTORY_COUNT_LINE_RECOUNT'` (`RECOUNT_REQUESTED`), whose response names the event's count; the snapshot must equal the live count, its worklist, the command's lines and its results (issues #598, #599) |
| `inventory_count_reconciliation` | `cya_inv_count_rec_bi` | `'INVENTORY_COUNT_RECONCILE'` whose response `count_id` and `reconciliation_id` name the row, with no event yet, matched to actor and recorded_at (issue #599) |
| `inventory_count_recount_request` | `cya_inv_count_rcr_bi` | `'INVENTORY_COUNT_LINE_RECOUNT'` whose response `count_id` and `line_id` name the row, with no event yet, matched to actor and recorded_at (issue #599) |
| `property_audit_schedule` | `cya_prop_audit_sched_bi`, `cya_prop_audit_sched_bu` | `'PROPERTY_AUDIT_SCHEDULE_SET'` (and `'PROPERTY_AUDIT_SCHEDULE_STOP'` for a change) whose response `schedule_id` is the row's id, with no event yet (issue #616) |
| `property_audit` | `cya_prop_audit_bi`, `cya_prop_audit_bu` | `'PROPERTY_AUDIT_OPEN'` to insert; `'PROPERTY_AUDIT_FINISH'`, `'PROPERTY_AUDIT_CANCEL'`, `'PROPERTY_AUDIT_RECONCILE_FINDING'` to change; whose response `audit_id` is the row's id, with no event yet (issue #616) |
| `property_audit_finding` | `cya_prop_audit_fnd_bi` | `'PROPERTY_AUDIT_RECORD'`, or `'PROPERTY_AUDIT_FINISH'` for `MISSING`, whose response names the audit, with no event yet, matched to actor and recorded_at (issue #616) |
| `property_audit_resolution` | `cya_prop_audit_res_bi` | `'PROPERTY_AUDIT_RECONCILE_FINDING'` whose response `audit_id` and `finding_id` name the row, with no event yet, matched to actor and recorded_at (issue #616) |
| `property_audit_event` | `cya_prop_audit_evt_bi` | each audit command for its event type, whose response names the event's audit (issue #616) |
| `property_audit_schedule_event` | `cya_prop_audit_sevt_bi` | `'PROPERTY_AUDIT_SCHEDULE_SET'` for `SET`, `'PROPERTY_AUDIT_SCHEDULE_STOP'` for `STOPPED`, whose response names the schedule (issue #616) |
| `inventory_count_line` | `cya_inv_count_line_bi` | `'INVENTORY_COUNT_RECORD'` for an open session, `'INVENTORY_SPOT_COUNT'` for a spot count's one line, whose response names the count and which has no event yet, matched to the line's actor_user_id and recorded_at (issue #598); `INVENTORY_IMPORT` may write the lines of each open count its response names, while it runs |
| `inventory_return_event` | `cya_inv_return_evt_bi` | `'INVENTORY_RETURN_POST'` for `POSTED`, whose response names the event's return; the snapshot must equal the live return and its lines (issue #593) |
| `inspection_item_catalog_map` | `cya_item_catalog_map_bi` | `'INSPECTION_ITEM_CATALOG_MAP_SET'`, whose response `map_id` is the row's id, while it runs (no mapping row names the receipt yet), matched to the row's actor_user_id and recorded_at (issue #610) |
| `stock_threshold` | `cya_stock_threshold_bi` | `INVENTORY_IMPORT` for each threshold its response names, while it runs; `'STOCK_THRESHOLD_SET'` of the row's agency, whose response `threshold_id` is the row's id, while it runs (no audit row and no `stock_threshold_event` names it yet), with the row's actor and recorded_at (issue #600) |
| `stock_threshold_event` | `cya_stock_threshold_event_bi` | `INVENTORY_IMPORT` for one event per threshold its response names, while it runs; `'STOCK_THRESHOLD_SET'` for `SET`, `'STOCK_THRESHOLD_CLEAR'` for `CLEARED`, whose response names the event's threshold, while it runs (no audit row yet), one event per command per threshold (issue #600) |
| `inventory_backdating_window` | `cya_inv_backdating_window_bi` | `'INVENTORY_BACKDATING_WINDOW_SET'` of the row's agency, whose response `window_id` is the row's id, while it runs (no audit row yet), with the row's actor and recorded_at (issue #597)|
| `checklist_publication` | `cya_checklist_publication_bi` | `'CHECKLIST_PUBLISH'`, `'OVERRIDE_PUBLISH'`, `'CHECKLIST_CUTOVER'` (the 5.0.0 migration publishes migrated vehicle checklist versions) |
| `stocking_deviation` | `cya_stocking_deviation_bi` | `'STOCKING_DEVIATION_RECORD'` |
| `status_request` | `cya_status_request_bi` | `'STATUS_REQUEST'`, `'STATUS_REQUEST_DECIDE'` |
| `vehicle_status_event` | `cya_vehicle_status_event_bi` | `'VEHICLE_STATUS_SET'`, `'STATUS_REQUEST_DECIDE'` |
| `vehicle_activity_event` | `cya_vehicle_activity_event_bi` | `CHANGE`: `'VEHICLE_CREATE'`, `'VEHICLE_IMPORT'`, `'VEHICLE_ACTIVE_SET'`, `'VEHICLE_DUPLICATE'`; `BASELINE`: `'VEHICLE_ACTIVITY_BASELINE'` |
| `vehicle_assignment_event` | `cya_vehicle_assignment_event_bi` | `ASSIGN`, `MOVE`: `'VEHICLE_ASSIGN'`; `EXTEND`: `'VEHICLE_ASSIGNMENT_EXTEND'`; `END` with reason `ENDED`: `'VEHICLE_ASSIGNMENT_END'`; `END` with reason `VEHICLE_INACTIVE`: `'VEHICLE_ACTIVE_SET'` |
| `vehicle_assignment_limit` | `cya_vehicle_assignment_limit_bi` | `'VEHICLE_ASSIGNMENT_LIMIT_SET'` |
| `session_resume_limit` | `cya_session_resume_limit_bi` | `'SESSION_RESUME_LIMIT_SET'` |
| `expiry_warning_setting` | `cya_expiry_warning_setting_bi` | `'EXPIRY_WARNING_SET'` |
| `item_alias` | `cya_item_alias_bi` | `'ITEM_ALIAS_CHANGE'` |
| `notification_requeue` | `cya_notification_requeue_bi` | `'NOTIFICATION_REQUEUE'` |
| `schedule_rule` | `cya_schedule_rule_bi` | `'SCHEDULE_PUBLISH'`, `'SCHEDULE_SEED'`; also `'SCHEDULE_ZONE_CHANGE'` from the service identity `operator.zone_change` with no actor (schedules 0004, SPEC TIME-5, issue #481: an agency's zone change appends each slot's next revision in the new zone) |
| `schedule_slot_name` | `cya_schedule_slot_name_bi` | `'SCHEDULE_PUBLISH'`, `'SCHEDULE_RENAME'` |
| `requirement_binding` | `cya_requirement_binding_bi` | `'REQUIREMENT_BIND'`, `'VEHICLE_IMPORT'`, `'VEHICLE_DUPLICATE'`, `'CHECKLIST_CUTOVER'` (migrated assignments) |
| `checklist_cutover`, `legacy_checklist_map`, `legacy_version_map`, `legacy_item_def_map`, `legacy_position_map` | `cya_<table>_bi` | `'CHECKLIST_CUTOVER'` |
| `vehicle_item_requirement`, `vehicle_item_requirement_version`, `item_requirement_map` | `cya_<table>_bi` | `'CHECKLIST_PUBLISH'`, `'ITEM_REQUIREMENT_CUTOVER'`; the version table also `'ITEM_REQUIREMENT_PUBLISH'` (0015); the requirement and version tables also `'VEHICLE_DUPLICATE'` (0016, issue #256 C4: a duplicated vehicle's copied requirements) |
| `item_requirement_cutover` | `cya_item_requirement_cutover_bi` | `'ITEM_REQUIREMENT_CUTOVER'` |
| `deficiency_place` | `cya_deficiency_place_bi` | `'DEFICIENCY_PLACE_ASSIGN'` (actor holds Supervisor or Administrator) |
| `deficiency_requirement_map` | `cya_deficiency_requirement_map_bi` | `'ITEM_REQUIREMENT_CUTOVER'` |
| `vehicle_position_key` | `cya_vehicle_position_key_bi` | `'CHECKLIST_CUTOVER'`, `'POSITION_ADD'`, `'POSITION_KEY_SET'`, `'VEHICLE_DUPLICATE'`, `'VEHICLE_IMPORT'` |
| `requirement_version` | `cya_requirement_version_bi` | `'OBLIGATIONS_RECONCILE'` or `'AD_HOC_INSPECTION_REQUEST'` by binding origin |
| `obligation` | `cya_obligation_bi` | `'OBLIGATIONS_RECONCILE'` or `'AD_HOC_INSPECTION_REQUEST'` by routine flag; for an asset `'ASSET_OBLIGATIONS_RECONCILE'` (issue #838) |
| `obligation_selection` | `cya_obligation_selection_bi` | `'OBLIGATIONS_RECONCILE'`; for an asset `'ASSET_OBLIGATIONS_RECONCILE'` (issue #838); also `'SCHEDULE_ZONE_CHANGE'`, for a `RETIRE` only (obligations 0021, issue #481) |
| `obligation_determination` | `cya_obligation_determination_bi` | the commands that record determinations (last rewritten by conditions 0003, which adds `'ASSET_OBLIGATIONS_RECONCILE'`), plus `'SCHEDULE_ZONE_CHANGE'`, only for a first `SUPERSEDED` determination with an explanation, of an obligation with no other determination and no check or seal link (obligations 0021, issue #481) |
| `odometer_obligation` | `cya_odometer_obligation_bi` | `'OBLIGATIONS_RECONCILE'` |
| `audit_event` | `cya_audit_attribution_bi` | When `command_id` is non-null: `NEW.action = r.command_type` (or auxiliary actions `'ROSTER_CONFLICT_DETECTED'`, `'ROSTER_CONFLICT_NOTIFICATION_DELIVERED'`, `'ROSTER_CONFLICT_NOTIFICATION_FAILED'` when `r.command_type = 'RECORD_SESSION_ROSTER_CORRECTION'`) |

Attempted insertions referencing an unauthorized command type or mismatched
receipt attributes are refused at the database level with `SIGNAL SQLSTATE '45000'`.
A database-backed schema test (`inspect_command_receipt_guards` in `cya.core.audit_schema`)
dynamically enumerates all tables with a `command_id` column from `information_schema` to verify
that every such table possesses an active `BEFORE INSERT` receipt attribution guard (`IF NOT EXISTS`
check against `command_receipt` on `NEW.command_id` that raises `SIGNAL SQLSTATE '45000'`) strictly
matching organization, actor, recorded instant, authorized command type(s), and worker identity (where
applicable), with `audit_event` explicitly allowed as a specialized attribution guard.

### Failed and denied attempts

After leaving/rolling back the business transaction, open a separate atomic
audit-only transaction for `DENIED` or `FAILED`. Retain a server-generated
attempt UUID and correlation ID, safe action/target IDs only if visible, actor
and current roles if known, and a fixed error code. No rejected business rows,
untrusted body, exception SQL, token or forged actor are persisted. A missing
identity is anonymous, never a fabricated user. Conflict warnings may be
audited as attempts here; they consume no operation ID and create no business
events, activity timestamps or delivery intents.

If the audit-only write fails, return `503 AUDIT_UNAVAILABLE` (never success),
raise a sanitized operational alert, and keep business writes rolled back.
Do not claim a DB outage was successfully audited. If commit outcome is
unknown, record `OUTCOME_UNKNOWN` rather than falsely asserting rollback; replay
by operation ID resolves it. A committed business command whose response is
lost is not a failed business event. Outbox/network failure after commit does
not turn Saved into an uncommitted write. Notifications are at-least-once
delivery attempts with deduplication; no exactly-once SMTP claim is made.

## 4. Wire contracts

Proposed routes use authenticated same-origin JSON POST, `Content-Type:
application/json`. All HTTP writes include `operation_id`, a canonical lowercase
RFC 4122-layout version 4 UUID; all client endpoint schemas below inherit this
requirement. Version 5 IDs are reserved for internal jobs. The server returns
`correlation_id`. IDs below are schema fields, not literal synthetic placeholders
accepted by validation. A nullable field is sent as null or omitted; do not
coerce blank strings to IDs. `client_observed_at` is an optional RFC3339 instant.
Body cap: 256 KiB; lists cap: 1000, pagination default 50/max 200; oversize writes
reject wholly. Attachment bytes use a separately bounded validated upload path.

### Record a check

`POST /api/v1/checks`

Required: `operation_id`, `vehicle_id`, `item_id`, `checklist_version_id`,
`outcome` (`PASSED`, `FAILED`, `UNABLE_TO_INSPECT`, `NOT_APPLICABLE`),
`purpose` (`ROUTINE`, `VERIFICATION`). Optional: `session_id`,
`basis_check_id`, `acknowledges_check_id`, `quantity`, `measurement` (decimal
string plus unit), `expiration_date` (`YYYY-MM-DD`) or `no_date_reason`
(`UNREADABLE`, `NO_UNITS`; SPEC EXD-1, EXD-3), `explanation`, `client_observed_at`,
`verification_for_deficiency_id`, `deficiency`.

`deficiency` is exactly one of `{existing_id}` or `{create: {category_id,
severity, summary, description}}`; required for Failed/Unable. NA applicability
is server-derived from the published rule. Quantity/measurement must match item
kind and allowed outcomes. Verification requires its deficiency ID; routine
forbids it. Kit/asset presence at check time is resolved server-side and frozen.
Session and definition must match the selected vehicle/version; inactive or
absent items are not silently substituted with a newer version.

Success HTTP 201:

```json
{
  "status": "COMMITTED",
  "operation_id": "11223344-5566-4788-99aa-bbccddeeff00",
  "correlation_id": "aabbccdd-1122-4344-8566-778899aabbcc",
  "result": {
    "check_id": "12345678-1234-4234-8234-123456789abc",
    "server_recorded_at": "2026-10-20T12:00:00.000000Z",
    "obligation_links": [
      {
        "obligation_id": "abcdefab-cdef-4abc-8def-abcdefabcdef",
        "shared_rule_id": null,
        "timing": "ON_TIME"
      }
    ],
    "deficiency_ids": [],
    "event_ids": []
  }
}
```

Result arrays contain actual created IDs; each obligation link is
`{obligation_id, shared_rule_id, timing: ON_TIME|LATE}`. A link is written to
every currently selected eligible obligation of the item (SCH-6);
`shared_rule_id` is null on new links. Empty links mean the check was recorded
without satisfying an obligation. Replay returns the stored status/body
(including original correlation ID), never an extra check.

HTTP 409 `CHECK_CONFLICT`: `{status: "CONFLICT", code, operation_id,
correlation_id, newest_check: {check_id, actor: {user_id, display_name},
server_recorded_at, outcome}, obligation_id}`. Only authorized visible fields
are returned. The comparison scope is the resolved item+obligation, not merely
the session. If no obligation is eligible, compare the unlinked item scope.
The newest effective row uses chain state and aggregate order. Same-actor
newest check is not a warning. Cancel creates nothing; proceed uses a **new**
operation UUID and `acknowledges_check_id` from this warning. If a further check
arrives, return a fresh warning; retain all committed failures and passes.

### Correct an entry

`POST /api/v1/checks/{check_id}/corrections`

Required: `operation_id`, `expected_tip_check_id`, `outcome`; optional typed
observation fields and explanation/deficiency selection as above. The target
identifies the chain; the expected tip must still be current. Author comes
from authentication. Never accept `actor_user_id` or a replacement author.
Success 201 uses the check acknowledgement plus `root_check_id`,
`supersedes_check_id`, and `deficiency_event_ids`.

Non-author: 403 `AUTHOR_REQUIRED`. Invalidated chain: 409
`CHAIN_INVALIDATED`. Stale tip: 409 `CHAIN_CHANGED` with authorized current tip.
Failed→Passed uses COR-4 atomically under all supporting deficiency locks: only
the Correct-entry flow, no other effective failed evidence and no corrective
action/verification can emit Reported in Error. Otherwise retain the deficiency
and enqueue supervisor notification. This endpoint never means repair.

[issue #82](https://github.com/JustApu/CheckYourAmbulance-archive/issues/82) implements UTI-3 for the supporting Unable chain: correction to Passed or Failed
appends a `SUPERSEDED` child to its current supervisor completions in the same transaction.
The corrected outcome governs, historical completions remain visible before the event, and
the existing linked deficiency is unchanged. Unable-to-Failed uses the chain's existing
deficiency evidence; other Failed correction paths requiring new deficiency handling remain
deferred. Whole-chain invalidation appends `INVALIDATED` children and reports their original
completion IDs in `voided_determination_ids`. Replays append no additional effects.

### Invalidate a chain

`POST /api/v1/checks/{check_id}/invalidations`

Required: `operation_id`, `explanation`. Any selected chain row resolves to its
root. Success 201 result: `root_check_id`, `invalidation_event_id`,
`affected_obligation_ids`, `reopened_deficiency_ids`, `voided_determination_ids`.
Nonadministrator: 403 `ADMINISTRATOR_REQUIRED`; own chain: 403
`SELF_INVALIDATION_FORBIDDEN`; empty reason: 422 `EXPLANATION_REQUIRED`.
An already-invalidated root with a different operation ID returns 409
`CHAIN_INVALIDATED`; replay of the successful operation still returns success.
Whole-chain exclusion, determination voiding, verification reopening, audit and
notification intents are atomic. No earlier outcome revives. The additional
Reported-in-Error reopening case follows INV-7 in approved SPEC 1.3.0.

### Report a deficiency independently

`POST /api/v1/deficiencies`

Required: `operation_id`, `vehicle_id`, `target` (exactly one of `{item_id}`,
`{kit_id}`, `{compartment_id}`, `{vehicle: true, system_ids: [...]}`),
`category_id`, `severity`, `summary`, `description`. Optional `session_id`,
`related_deficiency_ids`; assignments/deadlines only if permitted by §3.3.
Resolve target scope and category revision on the server, snapshot affected
items, and append the initial Open event. Success 201 result:
`deficiency_id`, `creation_event_id`, `related_link_event_ids`. Related links
are informational and explicitly chosen; no implicit merging or closure.

Repair uses a separate `POST /api/v1/deficiencies/{id}/corrective-actions`:
`operation_id`, `expected_event_id`, `description`, optional evidence refs.
It creates a corrective-action event and scope revision and moves to Pending
Verification along the allowed §8.2 transitions. It does not rewrite checks.
Verification uses `/checks` with the explicit purpose and deficiency reference.
Other lifecycle handlers consume the event schemas above and the same
authorization, expected-predecessor and transaction rules; new actions absent
from §3.3 are denied rather than inferred from HTTP verbs.

### Seal commands and query results

`POST /api/v1/seals/{action}` supports `break`, `audit`, `start`, `verify`, and
`reseal`, with an operation ID, vehicle and exactly one kit or compartment slot.
Commands compare the expected event tip; verification requires the entered marking
and intact attestation. Reseal supplies fresh observations, attestations and, for a
cabinet, inspection-start and line-check evidence. Audit requests require Supervisor
or Administrator and an intact seal; an already open subject requires a full inspection
before resealing. `GET /api/v1/vehicles/{vehicle}/seals` lists seal subjects (a cabinet
also names every revision of its compartment in `compartment_ids`, because a checklist
row names the revision it was published with), and
`GET /api/v1/vehicles/{vehicle}/seals/{kit|slot}/{subject}` supplies the current
inspection scope. Stale tips give 409; invalid requests give 422 and unavailable
configuration fails closed. Seal commands never claim to resolve a deficiency.

Query DTOs expose `obligation_state`, `item_attention`, `deficiency_status` and
`operational_status` separately, with evidence IDs, server time and projection
version. They distinguish Passed, Failed, NA, carried-over, suspended, exempt,
Unable, supervisor-completed, superseded, invalidated and late completion.
Seal-substituted obligations name substitution evidence, never a Passed check.
Live hints contain vehicle ID and changed evidence IDs; query authorization
is reapplied on refresh and WebSocket subscription/revalidation.

### Common errors and authorization

| HTTP | Code | Meaning/effect |
|---|---|---|
| 400 | `MALFORMED_REQUEST` | invalid JSON/UUID/schema or unknown field; no business write |
| 401 | `AUTHENTICATION_REQUIRED` | no valid active session; no token details exposed |
| 403 | `FORBIDDEN`, `AUTHOR_REQUIRED`, `ADMINISTRATOR_REQUIRED` | deny per matrix/ownership; audit independently |
| 403 | `CSRF_REJECTED` | origin/token validation failed; safe attempt audit only |
| 404 | `NOT_FOUND` | absent or inaccessible target; no existence leak |
| 409 | `CHECK_CONFLICT`, `CHAIN_CHANGED`, `CHAIN_INVALIDATED`, `KIT_CHANGED`, `OPERATION_OWNED_BY_ANOTHER_ACTOR` | no new business commit or receipt; the operation ID may already belong to another principal |
| 413 | `REQUEST_TOO_LARGE` | bounded parser/list rejection |
| 422 | `INVALID_OUTCOME`, `EXPLANATION_REQUIRED`, `INVALID_TRANSITION`, `INVALID_LINK`, `SEAL_NOT_ELIGIBLE` | field/rule failure, whole command rolled back |
| 503 | `RETRY_LATER`, `AUDIT_UNAVAILABLE`, `CONFIGURATION_UNAVAILABLE` | no success acknowledgement; retry same operation ID |

Errors use `{status: "REJECTED", code, correlation_id, field_errors: [...]}`;
field errors name safe schema paths and fixed codes, not raw user content.
Conflict warnings use their dedicated shape. Authorization is evaluated before
revealing target details and again while holding relevant identity/resource
locks. Union-of-roles applies, including Supply Officer conditional scope;
no roster participation prerequisite. Replays do not bypass revocation.

## 5. Later-release references

Reserve the same UUID/organization key convention and typed extension points:
`equipment_asset(id, organization_id)` registry stub for nullable check asset
FKs; `vendor`, `service_contract`, `reg_requirement` and
their immutable version/event identities for later releases. Only the asset
identity stub is needed in R1. Maintenance rules came later (issue #807, section 2).
Future links point **to** immutable R1 checks, deficiencies, vehicles and audit
events using their existing IDs; do not add/update backlinks in old records.
Kit movement and asset assignment histories append effective intervals and
retain identity-at-check-time. Inventory movement, purchase orders/receipts,
maintenance and regulatory histories remain separate streams, not reused check
outcomes. Reserved bulk_group_id remains null and bulk_eligible unused in R1.
Report schedules/saved filters receive IDs later with explicit permission policy;
this issue does not implement R2–R4 or invent export privileges.

## 6. Acceptance and verification handoff

These are implementation test obligations, **not passing application tests**.
Use local synthetic fixtures and injected providers; no network in tests. The
existing [scenario library](../tests/TRACEABILITY.md) predates SPEC 1.2.0;
AC-11 is now deferred and AC-33–35 still need scenario/runner follow-up. Do not
reinterpret its symbolic steps or old permission row counts as runtime proof.

| SPEC criteria | Contract evidence and required tests |
|---|---|
| AC-1, AC-2 | independent check/obligation links; session close never creates satisfaction |
| AC-3, AC-4 | UTC windows, due-version binding, early/late precedence; DST gap/fold fixtures; pre-window replacement with one selected obligation |
| AC-5, AC-23 | immutable roster inputs/determinations; stale/missing/disagreeing fail closed for new determinations; an existing waiver is reinstated only by a newer change, unavailability, conflict or check invalidation, never by unchanged roster data aging (CND-7) |
| AC-6 | pinned session version, activity events and delayed auto-close race |
| AC-7, AC-8 | commit-only acknowledgement, lost response/replay, no partial effects |
| AC-9, AC-10, AC-31 | two actual DB connections, basis/ack race, failure survives Pass, warnings consume no UUID |
| AC-11 | deferred; reject R1 bulk writes |
| AC-12, AC-13 | author enforcement, fork refusal, COR-4 evidence/repair race under locks |
| AC-14, AC-15, AC-32 | whole-chain invalidation, explanation/admin checks, no revival, deficiency independent; [issue #31](https://github.com/JustApu/CheckYourAmbulance-archive/issues/31) edge follows INV-7 |
| AC-16, AC-17 | materialized complete scope, last-two-pass race, added-scope race, new deadline and recipient rules |
| AC-18, AC-29 | suspension and supervisor UTI events distinct from Pass; void supporting check tests |
| AC-19, AC-20 | manual status event only; OOS intervals exempt rather than Passed |
| AC-21 | one odometer obligation per inspection, anomaly confirmation, reading history |
| AC-22, AC-24 | stable identity, inactive attribution, all matrix allow/deny/scope cases, direct forbidden POSTs |
| AC-25 | enumerate all A tables: append allowed, UPDATE/DELETE/DDL denied; test immutable columns of every M header and published V rows/children, including null changes, with positive authorized mutable-field updates |
| AC-26, AC-27 | replay randomized histories and compare projection/as-of results before/after correction/invalidation |
| AC-28 | no-network providers and isolated throwaway DB; never runtime data |
| AC-30 | primary ordinal plus ruled additional links, no eligible link, rejected unruled second link |
| AC-33–35 | seal/date boundaries, all item observations, short/extra counts, open deficiencies, audit/break/reseal races |

Additional failure tests: duplicate operation UUID across command types/actors;
invalid cross-organization FKs; audit insertion failure rolls back all business
rows; failure audit survives rollback; audit-only DB failure returns 503;
deadlock retry exhaustion; disconnect after commit; process death after commit
before notification; missing anchors; role revocation concurrent with commands;
verification invalidation and reseal concurrently changing deficiency eligibility.
Add direct stale ORM/header UPDATE attempts against reporter/reported_at,
category revision, session pinned version and provider subject: each must fail
at the DB boundary without altering history. Test root self-referencing INSERT
with the author/root trigger under actual runtime grants, followed by valid
correction INSERT and rejected root/author changes.

Publish/generation tests must race two real connections with pre-created
pre-window obligations: after replacement there is one selected obligation,
the prior row has a supersession determination, replay adds nothing, and as-of
before publish shows the old selection. Include future-effective publication,
removed/reintroduced occurrences, generator starting before publish but taking
locks afterward, and in-window obligations preserved without apply-to-open.
Attempt a second selection tail/sequence directly and assert DB rejection.

Job tests cover obligation generation, inactivity auto-close and delivery with
null actor_user_id, correct service attribution and receipt linkage. Reject
missing/partial/mixed human/service attribution; verify same-key UUID/replay
across restarts, distinct revision/activity/attempt keys, no duplicated effects,
and collision with another identity refused without returning its receipt.
Compute a future job's UUIDv5 using known organization/business IDs, submit it
as a human command's operation_id, and assert `400 MALFORMED_REQUEST` with no
receipt or business rows. Then run the job and assert its v5 receipt/effects
commit normally. Include every HTTP write path, malformed/noncanonical UUIDs,
wrong variants, other versions and direct DB inserts violating human-v4 and
service-v5 CHECKs. Verify genuine v4 replay still returns its committed result.
Inject an internal same-key/different-identity collision and assert independent
service-failure audit and operator alert, without receipt deletion or disclosure.
Database tests must use MariaDB 11.8 and its real runtime grants. SQLite or
mocked ORM tests cannot establish locking or privilege behavior.

## 7. Sources and remaining gates

The [architecture spike report](spikes/oq24-architecture-spike.md) is the
repository's observed evidence for MariaDB 10.11 and the Django prototype.
Official documentation consulted 2026-10-20:

- [Django transactions](https://docs.djangoproject.com/en/6.0/topics/db/transactions/):
  atomic rollback, catch database errors outside atomic/savepoint blocks,
  post-commit callbacks. Callbacks alone are not durable delivery.
- [Django database notes](https://docs.djangoproject.com/en/6.0/ref/databases/):
  MariaDB backend, isolation and strict-mode configuration. The tooling issue
  chooses/pins the actual Django version; verify that version again at coding.
- [Django INSERT selection](https://docs.djangoproject.com/en/6.0/ref/models/instances/#how-django-knows-to-update-vs-insert):
  UUID defaults and force_insert must preserve insert-only command writes.
- [MariaDB constraints](https://mariadb.com/docs/server/reference/sql-statements/data-definition/constraint):
  primary/unique/foreign keys and CHECKs. Cross-row state rules need handler
  serialization/triggers, not an invented cross-table CHECK.
- [MariaDB grants](https://mariadb.com/docs/server/reference/sql-statements/account-management-sql-statements/grant):
  table-scoped privileges and trigger execution. Test actual accounts rather
  than assuming framework model flags enforce database immutability.
- [Python UUIDs](https://docs.python.org/3/library/uuid.html): `uuid5` derives a
  stable UUID from a namespace UUID and name string; jobs use the encoding above.
- [MariaDB trigger limitations](https://mariadb.com/docs/server/server-usage/triggers-events/triggers/trigger-limitations):
  triggers run per row, cannot return result sets or explicitly commit; the
  described guards validate rows inside the caller's transaction.

Owner gates retained: the pilot gates in SPEC §17.8 DEP-12
(operator and deputy named, restore rehearsal, trigger setting confirmed on the
production host); real checklist definitions; Workspace claim/revocation
verification before sign-in implementation; applicable BBP decisions before
production.
No production permission, migration execution or merge authorization is implied.


## Current obligation materialization (issue #67)

The [current projection](current-obligation-projection.md) stores one row per
obligation, preserving readiness's window counts (including missed obligations)
while the checklist independently selects its item/physical-kit winner. Effective
check evidence, determinations, status/suspension boundaries and de-duplicable
chain counters are rebuilt from immutable events. Clock-driven states use the
existing evaluator at read time; past `as_of` reads never use this cache.
Audited writers refresh affected rows within their own transactions, using a
final, ordered projection lock group. The [rebuild/compare command](deployment-runbook.md#obligation-projection-rebuild-and-comparison)
repairs missing/stale rows, supports a read-only `--dry-run` and `--verify`, and
fails visibly on differences or event-replay mismatches. Existing source tables
and their append-only guards are unchanged.
