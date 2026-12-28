# Acceptance-scenario traceability

Authoritative mappings: `contracts/step-catalog.json` (`cases[*].requirements`); scenarios and this table must match it. Catalog baseline: `SPEC.md` §23 (approved version 1.2.0); the current approved SPEC remains authoritative. **Unbound entries are structured behavioral contracts, not executed tests.** The runner status column and supplemental coverage below identify executable bindings; pending contracts are reported as skipped.

| Criterion | Scenario | SPEC references | Runner status |
|---|---|---|---|
| AC-1 | [AC-01.json](scenarios/AC-01.json) | PRN-1, SCH-1 | Symbolic; unimplemented |
| AC-2 | [AC-02.json](scenarios/AC-02.json) | PRN-1, SCH-1; §6.1 | Symbolic; unimplemented |
| AC-3 | [AC-03.json](scenarios/AC-03.json) | SCH-1, SCH-2, SCH-6 | Symbolic; unimplemented |
| AC-4 | [AC-04.json](scenarios/AC-04.json) | TIME-1, TIME-2, TIME-3 | Symbolic; unimplemented |
| AC-5 | [AC-05.json](scenarios/AC-05.json) | CND-1, CND-2, CND-3 | Symbolic; unimplemented |
| AC-6 | [AC-06.json](scenarios/AC-06.json) | SES-1, SES-2, SES-3, SES-7, SES-8, CHK-4 | Symbolic; unimplemented |
| AC-7 | [AC-07.json](scenarios/AC-07.json) | REC-1, REC-2 | Symbolic; unimplemented |
| AC-8 | [AC-08.json](scenarios/AC-08.json) | REC-4 | Symbolic; unimplemented |
| AC-9 | [AC-09.json](scenarios/AC-09.json) | CON-1, CON-2, CON-3 | Covered by direct tests in `cya/checks/tests/test_conflicts.py` (warning, proceed keeps both, different items unblocked); scenario stays symbolic |
| AC-10 | [AC-10.json](scenarios/AC-10.json) | CON-1, CON-2, CON-4, PRN-6 | Covered by direct tests in `cya/checks/tests/test_conflicts.py` (outcome-independent warning) and `cya/deficiencies/tests/test_from_check.py` (a Pass and a Fail race: both retained, one deficiency); scenario stays symbolic |
| AC-11 | [AC-11.json](scenarios/AC-11.json) | §7.6, §2.1a (deferred from R1; no requirement ID) | Symbolic; unimplemented |
| AC-12 | [AC-12.json](scenarios/AC-12.json) | COR-1, COR-2 | Author-only correction, independent check, stale-tip conflict and as-of effective outcome covered by `cya/checks/tests`; scenario remains symbolic |
| AC-13 | [AC-13.json](scenarios/AC-13.json) | COR-3, COR-4 | Covered by direct tests in `cya/deficiencies/tests/test_effects.py` (Reported in Error with history; another effective Failed or Unable to Inspect chain, recorded repair or status keeps it open with a supervisor-notice event); scenario stays symbolic |
| AC-14 | [AC-14.json](scenarios/AC-14.json) | INV-1, INV-2, INV-3 | Partly covered by direct tests in `cya/checks/tests/test_invalidation.py` (administrator-only invalidation, obligation returns to unsatisfied); the deficiency half (INV-3) is covered by `cya/deficiencies/tests/test_effects.py` and `test_from_check.py` (the deficiency stays Open and keeps its evidence); scenario stays symbolic |
| AC-15 | [AC-15.json](scenarios/AC-15.json) | INV-1, INV-2 | Covered by direct tests in `cya/checks/tests/test_invalidation.py` (nothing modified, explanation mandatory, non-administrator changes nothing); scenario stays symbolic |
| AC-16 | [AC-16.json](scenarios/AC-16.json) | VER-2, VER-3, VER-4 | Symbolic; unimplemented |
| AC-17 | [AC-17.json](scenarios/AC-17.json) | §8.7 (no requirement ID) | Covered by direct tests in `cya/deficiencies/tests/test_notices.py` (added verification reopens and notifies only the current assignee, not an earlier assignee, the reporter or supervisors) and `cya/deficiencies/tests/test_scope_expansion.py` (reopening with the prior deadline retained); scenario stays symbolic |
| AC-18 | [AC-18.json](scenarios/AC-18.json) | SUS-1, SUS-2, SUS-3 | Covered by direct tests in `cya/deficiencies/tests/test_suspension.py` (Known Deficiency — Check Suspended, never Satisfied, out of Needs Attention Only but in the full checklist, ended by verified closure and by every SUS-4 path, as-of replay) and `cya/attention/tests/test_checklist.py`; scenario stays symbolic |
| AC-19 | [AC-19.json](scenarios/AC-19.json) | OPS-1, OPS-2 | Symbolic; unimplemented |
| AC-20 | [AC-20.json](scenarios/AC-20.json) | OPS-5; §5.9 | Symbolic; unimplemented |
| AC-21 | [AC-21.json](scenarios/AC-21.json) | ODO-1, ODO-2, ODO-3 | Part A covered by direct tests in `cya/odometer/tests` (one obligation per inspection satisfied once by any crew member, lower and over-threshold readings need confirmation, engine hours optional); correction and invalidation (Part B) pending; scenario stays symbolic |
| AC-22 | [AC-22.json](scenarios/AC-22.json) | AUTH-1, AUTH-2, AUTH-3 | Bound and run (`cya/accounts/scenario_steps.py`) |
| AC-23 | [AC-23.json](scenarios/AC-23.json) | CND-2, CND-3 | Symbolic; unimplemented |
| AC-24 | [AC-24.json](scenarios/AC-24.json) | §3.2, §3.4 (no requirement ID) | Symbolic; unimplemented |
| AC-25 | [AC-25.json](scenarios/AC-25.json) | AUD-1, AUD-3, ARC-2 | Symbolic; unimplemented |
| AC-26 | [AC-26.json](scenarios/AC-26.json) | AUD-2 | Symbolic; unimplemented |
| AC-27 | [AC-27.json](scenarios/AC-27.json) | REG-4, REG-6, CHK-3 | Symbolic; unimplemented |
| AC-28 | [AC-28.json](scenarios/AC-28.json) | ARC-8 | Symbolic; unimplemented |
| AC-29 | [AC-29.json](scenarios/AC-29.json) | UTI-1, UTI-2, UTI-3 | Direct tests in `cya/checks/tests/test_obligation_links.py` and `cya/obligations/tests/test_state.py`: reason, attribution, self-completion flag, direct and whole-chain invalidation, Unable-to-Passed/Failed supersession, as-of history, replay, rollback, effect bounds, shared obligations and concurrent completion/invalidation; scenario remains symbolic |
| AC-30 | [AC-30.json](scenarios/AC-30.json) | SCH-2, SCH-5, SCH-6, CHK-11, INV-2 | Symbolic; unimplemented |
| AC-31 | [AC-31.json](scenarios/AC-31.json) | REC-4, CON-3 | Covered by direct tests in `cya/checks/tests/test_conflicts.py` (lost response, replay after warning, a check between warning and acknowledgement); scenario stays symbolic |
| AC-32 | [AC-32.json](scenarios/AC-32.json) | INV-2a, COR-2 | Covered by direct tests in `cya/checks/tests/test_invalidation.py` (whole chain excluded, no earlier outcome revives, later correction refused; INV-7 reopening in `cya/deficiencies/tests/test_effects.py`); scenario stays symbolic |
| AC-33 | [AC-33.json](scenarios/AC-33.json) | SEAL-4, STK-B, PRN-1 | Symbolic; unimplemented |
| AC-34 | [AC-34.json](scenarios/AC-34.json) | SEAL-2, SEAL-5, SEAL-6, STK-D | Symbolic; unimplemented |
| AC-35 | [AC-35.json](scenarios/AC-35.json) | SEAL-7, SEAL-8 | Symbolic; unimplemented |
| AC-36 | [AC-36.json](scenarios/AC-36.json) | RPT-5a, SCH-2 | Bound and run (`cya/attention/scenario_steps.py`) |
| AC-37 | [AC-37.json](scenarios/AC-37.json) | AUD-1, REC-4, CFG-1, CFG-2, CFG-7, CFG-8, RPT-5a | Symbolic; unimplemented |
| AC-38 | [AC-38.json](scenarios/AC-38.json) | AUD-1, DEP-10, DEP-12, DEP-13 | Symbolic; unimplemented |
| AC-39 | [AC-39.json](scenarios/AC-39.json) | AUD-1, ASG-2, ASG-3, ASG-4, ASG-5, ASG-6, ASG-7, ASG-8 | Symbolic; unimplemented |
| AC-40 | [AC-40.json](scenarios/AC-40.json) | AUD-1, CHK-1, CHK-2, CHK-3, CHK-4, CHK-5, CHK-8, CHK-9, CHK-10, CFG-2, CFG-4, CFG-7, CFG-8, CFG-9, IMP-2, IMP-6, IMP-7, KDEF-4, KDEF-9, TIME-1a, CAB-2, CAB-4, CAB-5, DEP-11 | Symbolic; unimplemented |
| AC-41 | [AC-41.json](scenarios/AC-41.json) | AUD-1, SES-2, SES-3, SES-7, SES-8, SES-9, CHK-4 | Symbolic; unimplemented |
| AC-42 | [AC-42.json](scenarios/AC-42.json) | AUD-1, CHK-5, CHK-11, SCH-6, VW-5, CON-7 | Symbolic; unimplemented |
| AC-43 | [AC-43.json](scenarios/AC-43.json) | AUD-1, REC-1, REC-4, REC-5, SCH-2, SCH-6, CON-3, COR-1, INV-8, ODO-6, LATE-1, LATE-2, LATE-3, LATE-4, LATE-5, LATE-6, LATE-7, LATE-8, DEP-11 | Symbolic; unimplemented |
| AC-44 | [AC-44.json](scenarios/AC-44.json) | AUD-5, TEN-2, TEN-9, TEN-14, TEN-15, DEP-13 | Symbolic; unimplemented |
| AC-45 | [AC-45.json](scenarios/AC-45.json) | INVM-1, INVM-2, INVM-5, TEN-7, IRP-1 | Symbolic; unimplemented |
| AC-46 | [AC-46.json](scenarios/AC-46.json) | IAZ-1, IAZ-3, IAZ-4, IAZ-5, IAZ-6, IAZ-2 | Symbolic; unimplemented |
| AC-47 | [AC-47.json](scenarios/AC-47.json) | LED-1, LED-2, LED-3, LED-4, LED-5, CAT-7 | Symbolic; unimplemented |
| AC-48 | [AC-48.json](scenarios/AC-48.json) | LOT-1, LOT-2, LOT-3, LOT-4, MOV-2, EXW-2 | Symbolic; unimplemented |
| AC-49 | [AC-49.json](scenarios/AC-49.json) | CST-1, CST-2, CST-3, CST-4, CST-5, CAT-8, PROP-2, PROP-5 | Symbolic; unimplemented |
| AC-50 | [AC-50.json](scenarios/AC-50.json) | MOV-1, MOV-2, MOV-3, MOV-4, MOV-5, MOV-6, MOV-7, MOV-8, MOV-9, MOV-10, MOV-11, MOV-12, INVM-4 | Symbolic; unimplemented |
| AC-51 | [AC-51.json](scenarios/AC-51.json) | LCR-1, LCR-2, LCR-3, LCR-4, CNT-1, CNT-3, CNT-4, DSC-1, DSC-2 | Symbolic; unimplemented |
| AC-52 | [AC-52.json](scenarios/AC-52.json) | PROP-1, PROP-2, PROP-3, PROP-4, PROP-5, PROP-6, PROP-7, PROP-8, PROP-9, PROP-10, PROP-11, PROP-12, PROP-13, PROP-14, PHO-10 | Symbolic; unimplemented |
| AC-53 | [AC-53.json](scenarios/AC-53.json) | KAUD-1, KAUD-2, KAUD-3, KAUD-4, KAUD-5, KAUD-6, KAUD-7, KAUD-8, KAUD-9, SEAL-7, SEAL-10, CAB-1, CAB-7 | Covered by direct tests in `cya/seals/tests/test_audit_selection.py` ((1) weighted random count with candidates, weights, seed and result recorded and re-derivable; (2) outstanding, reserve, Out-of-Service and exempt kits not selected, an exemption ends at its time; (3) no substitution from selection, a full inspection and reseal records audit fulfilled and notifies; (4) no status change; (5) unsealable and unsealed kits never candidates, removing the designation withdraws the audit) and `cya/seals/tests/test_audit_programs.py` (program and exemption commands and database rules); scenario stays symbolic |
| AC-54 | [AC-54.json](scenarios/AC-54.json) | EXW-1, EXW-2, EXW-3, EXW-4, EXW-5, AEX-1, AEX-2, AEX-3, AEX-4 | Partly covered by direct tests in `cya/seals/tests/test_expiry.py`: the Vehicle checks half of (1) (default 30 and 7, override 14), (2) (warnings with Inventory absent) and (3) (no seal, obligation or readiness change); the Inventory half waits for issue #601; scenario stays symbolic |
| AC-55 | [AC-55.json](scenarios/AC-55.json) | INT-1, INT-2, INT-3, INT-4 | Covered by direct tests: the mapping half of (1) in `cya/inventory/tests/test_item_catalog_map.py` and `cya/routing/test_modules.py` (with one module no mapping is offered: the page answers 404 and the command is refused); the stock panel half of (1) in `cya/inventory/tests/test_restocking.py` (`VisibilityTests.test_no_panel_with_one_module`, `PanelTests`, `SuggestionTests`) and `cya/inspections/tests/test_deficiency_restocking.py` (the problem page shows the panel only with both modules); the linked withdrawal in `cya/inventory/tests/test_withdrawals.py` (`LinkedWithdrawalTests`, `LinkedPageTests`, `LinkedVariantTests`, `LinkedBoxUnitTests`, `LinkedUnmatchedUnitTests`, `LinkedWithdrawalDatabaseTests`); (2) in `LinkedWithdrawalTests.test_int4_posting_a_linked_withdrawal_leaves_the_problem_unchanged`; scenario stays symbolic |
| AC-56 | [AC-56.json](scenarios/AC-56.json) | IRP-4, IRP-5, IRP-6 | Symbolic; unimplemented |
| AC-57 | [AC-57.json](scenarios/AC-57.json) | MNT-7, MNT-8, MNT-9, MNT-10, MNT-11, MNT-12 | Symbolic; unimplemented |
| AC-58 | [AC-58.json](scenarios/AC-58.json) | MAZ-1, MAZ-2, MAZ-3, MAZ-4, MAZ-5 | Symbolic; unimplemented |
| AC-59 | [AC-59.json](scenarios/AC-59.json) | MRL-1, MRL-2, MRL-3, MRL-4, MRL-5, MRL-6, MRL-7, MRL-8, MDUE-1, MDUE-2, MDUE-3, MDUE-4, MDUE-5, MDUE-6, MDUE-7, MTR-1, MTR-2, MTR-3 | Symbolic; unimplemented |
| AC-60 | [AC-60.json](scenarios/AC-60.json) | MWK-1, MWK-2, MWK-3, MWK-4, MWK-5, MWK-6, MWK-7, MCS-1, MCS-2, MCS-3, MVN-1, PHO-11 | Symbolic; unimplemented |
| AC-61 | [AC-61.json](scenarios/AC-61.json) | EQA-1, EQA-2, EQA-3, EQA-4, EQA-5, EQA-6, EQA-7, EQA-8, PROP-3 | Symbolic; unimplemented |
| AC-62 | [AC-62.json](scenarios/AC-62.json) | MCO-1, MCO-2, MCO-3, MCO-4, MCO-5, MCO-6, MAL-1, MAL-2, MAL-3, MAL-4 | Symbolic; unimplemented |
| AC-63 | [AC-63.json](scenarios/AC-63.json) | PUR-1, PUR-2, PUR-3, PUR-4, PUR-5, PUR-6, PUR-7 | Symbolic; unimplemented |
| AC-64 | [AC-64.json](scenarios/AC-64.json) | PAZ-1, PAZ-2, PAZ-3, PAZ-4, PAZ-5, PAZ-6, PAZ-7, PAZ-8, PAL-1, PAL-2, PAL-3, PAL-4, PAL-5 | Symbolic; unimplemented |
| AC-65 | [AC-65.json](scenarios/AC-65.json) | PPC-1, PPC-2, PPC-3, PPC-4, PPC-5, PPC-6, PDC-1, PDC-2, PDC-3, PDC-4, PDC-5, PDC-6, PHO-12 | Symbolic; unimplemented |
| AC-66 | [AC-66.json](scenarios/AC-66.json) | PRQ-1, PRQ-2, PRQ-3, PRQ-4, PAP-1, PAP-2, PAP-3, PAP-4, PAP-5, PAP-6, PAP-7, PAP-8, PAP-9, PAP-10, PAP-11, PAP-12 | Symbolic; unimplemented |
| AC-67 | [AC-67.json](scenarios/AC-67.json) | POR-1, POR-2, POR-3, POR-4, POR-5, POR-6, PSG-1, PSG-2, PSG-3, PSG-4, PCM-1, PCM-2, PCM-3, PCM-4, PCM-5, PCM-6, PCM-7, PCM-8 | Symbolic; unimplemented |
| AC-68 | [AC-68.json](scenarios/AC-68.json) | PFL-1, PFL-2, PFL-3, PFL-4, PFL-5, PFL-6, PFL-7, PIV-1, PIV-2, PIV-3, PIV-4, PIV-5, PIV-6, PIV-7, PIV-8, PDS-1, PDS-2, PDS-3, PDS-4 | Symbolic; unimplemented |
| AC-69 | [AC-69.json](scenarios/AC-69.json) | PRC-1, PRC-2, PRC-3, PRC-4, PRC-5, PST-1, PST-2, PST-3, PST-4, PBG-1, PBG-2, PBG-3, PBG-4, PBG-5, PBG-6 | Symbolic; unimplemented |
| AC-70 | [AC-70.json](scenarios/AC-70.json) | PNT-1, PNT-2, PNT-3, PNT-4, PLK-1, PLK-2, PLK-3 | Symbolic; unimplemented |
| AC-71 | [AC-71.json](scenarios/AC-71.json) | PRN-5, VEH-1, VEH-2, IMP-6, IMP-7, CFG-1, CFG-4, ODO-1, ODO-3, ODO-7, MOV-4, MNT-9, MRL-2, EQA-1, EQA-2, EQA-8 | Symbolic; unimplemented |
| AC-72 | [AC-72.json](scenarios/AC-72.json) | VEH-3, VEH-4, VEH-5, VEH-6, RPT-11, MNT-9, MDUE-7, IMP-4, IMP-7, CFG-4, CFG-6, REG-4, REG-6 | Symbolic; unimplemented |
| AC-73 | [AC-73.json](scenarios/AC-73.json) | TEN-7 | Symbolic; unimplemented |
| AC-74 | [AC-74.json](scenarios/AC-74.json) | EQC-1, EQC-2, EQC-3, EQC-4, EQC-5, EQC-6, VEH-1, PROP-3 | Symbolic; unimplemented |
| AC-75 | [AC-75.json](scenarios/AC-75.json) | EQC-7, EQC-8, EQC-9, PRN-1, SCH-1, SCH-6, SCH-7, TIME-3, TIME-5, MRL-6 | Symbolic; unimplemented |
| AC-76 | [AC-76.json](scenarios/AC-76.json) | EQC-11, EQC-12, EQC-13, EQC-15, EQC-18, PRN-5, PRN-6, OPS-2, OPS-7, INV-3, VER-4, MWK-7, MDUE-6 | Symbolic; unimplemented |
| AC-77 | [AC-77.json](scenarios/AC-77.json) | EQC-1, EQC-7, EQC-10, EQC-14, EQC-16, EQC-17, MAZ-1, MAZ-2, MAZ-3, MAZ-6, MNT-9, MNT-11, TEN-7, REC-4, CON-3, COR-1, EQA-5, EQA-6, RPT-12 | Symbolic; unimplemented |

## Supplemental coverage

- 28 adversarial or end-to-end `scenarios/EX-*.json` files: multi-user races, clock boundaries and DST, invalidation/correction, authorization, malformed operation IDs, restore/replay. Four are bound and run: [EX-role-change-end-to-end](scenarios/EX-role-change-end-to-end.json) ([issue #25](https://github.com/JustApu/CheckYourAmbulance-archive/issues/25): sign-in stub, role change through the web interface, denial, replay), [EX-m2-obligation-engine](scenarios/EX-m2-obligation-engine.json) ([issue #61](https://github.com/JustApu/CheckYourAmbulance-archive/issues/61): seven-day fleet generation, publication, outage, carry-over and historical replay), [EX-m3-inspection-deficiency](scenarios/EX-m3-inspection-deficiency.json) ([issue #88](https://github.com/JustApu/CheckYourAmbulance-archive/issues/88): concurrent checks, deficiency effects, session lifecycle, odometer, kit instances, local live delivery and historical replay; see [M3 verification scope](../docs/inspection-integration.md)) and [EX-m4-deficiency-resolution](scenarios/EX-m4-deficiency-resolution.json) ([issue #18](https://github.com/JustApu/CheckYourAmbulance/issues/18): assignment through verification, the concurrent closing race, reopenings, suspensions closed by each path, no automatic status change, notifications through the stub sender, the readiness dashboard and historical replay; see [M4 verification scope](../docs/resolution-integration.md)). The other EX scenarios remain pending contracts.
- [Permission matrix](contracts/permission-matrix.json) and [expanded role-action cases](contracts/permission-cases.json): the [issue #82](https://github.com/JustApu/CheckYourAmbulance-archive/issues/82) administrator-only invalidation policy is supplemental to the approved matrix; PERM-36 and PERM-37 are progress notes and correction (SPEC amendments 1.17.0 and 1.18.0), PERM-38 is empty-scope closure (owner-approved SPEC amendment 1.19.0), PERM-39 is ad hoc inspection (owner-approved SPEC amendment 1.21.0, [issue #158](https://github.com/JustApu/CheckYourAmbulance-archive/issues/158)), PERM-40 is sealable designation of compartments and kits (owner-approved SPEC amendments 1.32.0 and 1.33.0, [issue #131](https://github.com/JustApu/CheckYourAmbulance/issues/131)), PERM-41 is kit-definition management, PERM-42 and PERM-43 are configuration import and export (owner-approved SPEC amendment 1.34.0, [issue #129](https://github.com/JustApu/CheckYourAmbulance/issues/129)), PERM-45 is setting stable keys (owner-approved SPEC amendment 2.1.0), PERM-46 is managing vehicle positions, PERM-47 vehicle lifecycle (with vehicle types from SPEC amendment 21.0.0, [issue #824](https://github.com/JustApu/CheckYourAmbulance/issues/824)) and PERM-48 duplicating a template or vehicle (owner-approved SPEC amendment 2.2.0, [issue #130](https://github.com/JustApu/CheckYourAmbulance/issues/130)); R2 actions are contract-only.
- AC-2 and AC-6 are exercised by direct tests while their symbolic scenarios stay unbound: `cya/inspections/tests/test_activity.py` (persisted activity, six hours of viewing only, a delayed job stamped at last activity + 6 h, idempotence, a check racing the close, database guards, reopen with the original version) and `SessionComplianceTests` in `cya/inspections/tests/test_commands.py` (a closed or auto-closed session leaves item obligations unsatisfied; [issue #78](https://github.com/JustApu/CheckYourAmbulance-archive/issues/78)).
- [Six synthetic event histories](fixtures/event-histories.json): chain invalidation, concurrent Pass/Fail, roster conflict, as-of state, out-of-service and restore/replay.

## Cannot yet be fully executed

- Python/Django and MariaDB are approved, and the offline runner executes bound scenarios against the implemented schema. Unbound semantic step IDs still require real interface bindings; skipped symbolic contracts are not runtime verification.
- No operational checklist data (OQ-01). All vehicles/items/rosters are synthetic.
- The OQ-02 and OQ-25 safe defaults are owner-approved (§24); time-window edge cases and DST rules remain provisional where indicated in §§5.3 and 5.8. Tests follow the current SPEC; changes require its amendment process.
- §3.3 export/saved-filter scope is `role-controlled` but lacks object-level permission detail (OQ-16). Tests require deny by default when no explicit policy is defined; no guessed scope.
- Audit DB permissions, atomic denied-action handling, randomized projection replay and offline stubs have dedicated executable suites. Unbound symbolic cases alone do not prove the remaining feature workflows; see the bound scenarios above and [M2 verification scope](../docs/obligation-integration.md).
