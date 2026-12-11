# Production deployment and rollback plan (first production release)

**Non-normative. A plan for the owner to accept; it authorizes nothing.** Every deployment step
below still needs the owner's go-ahead at the time, and every database restore needs the owner's
authorization (SPEC DEP-7). It orders work whose normative home is [SPEC.md](../SPEC.md) (§17.8
deployment and recovery, DEP-1 to DEP-13; §17.9 agencies, TEN-1 to TEN-16) and whose procedures are
in the [deployment runbook](deployment-runbook.md). It links them rather than restating them:
**where this plan and SPEC.md or the runbook differ, they win; fix this plan.**

M6 ([issue #3](https://github.com/JustApu/CheckYourAmbulance/issues/3)) lists this plan and the
owner's acceptance as its remaining release gates. Tracked in
[issue #511](https://github.com/JustApu/CheckYourAmbulance/issues/511).

Throughout, "the host" is the production host the owner selected on 2026-11-30 (the Ubuntu 26.04
host, [issue #6](https://github.com/JustApu/CheckYourAmbulance/issues/6)). Record evidence without
host names, addresses, account names or people's names (runbook, "Record").

## 1. What "released" means

Production is released when the **first real agency** is served from the host with its backups
running, its alerts reaching the operator, and the owner's dated "go live"
([issue #386](https://github.com/JustApu/CheckYourAmbulance/issues/386), item 5). A **second**
production agency is a later step and is not part of this release. The launch gate
([issue #372](https://github.com/JustApu/CheckYourAmbulance/issues/372)) had to pass before the
owner says "go live" for the first agency (#386 item 5; P9); it passed on 2026-12-10.

Real agencies start with fresh databases (SPEC TEN-12, amendment 10.0.0): nothing from the
synthetic data becomes an agency's records.

## 2. Preconditions

Each is closed by the person named, with its evidence linked in its issue. Status as of 2026-12-10.

| # | Precondition | Where | Who closes it | Status |
|---|---|---|---|---|
| P1 | Every M6 engineering issue merged (#500, #509 and #511 are the last open ones) | #3 | Claude writes, Codex reviews | #500, #509 and #511 merged 2026-12-10; the #372 gate change is the last |
| P2 | Default mail relay: DMARC moved from `p=none` to `p=quarantine` after reviewing aggregate reports | [#338](https://github.com/JustApu/CheckYourAmbulance/issues/338) | Owner (DNS) | Not a release precondition: the owner decided on 2026-12-10 that #338 closes after go-live and does not block M6, because too little mail has been sent for aggregate reports |
| P3 | Privacy tracker closed; published policy matches the service | [#324](https://github.com/JustApu/CheckYourAmbulance/issues/324) | Owner | Done: closed 2026-12-10 on owner direction |
| P4 | Custody register complete (recovery custodian, backup custodian, operator, deputy recipient), names outside the repository | #386 item 1 | Owner | Template made 2026-12-07 |
| P5 | Backup store lifecycle rules set; the three B2 keys created exactly as the runbook's key table specifies (every earlier key was deleted on 2026-12-07) | #386 item 2, [#370](https://github.com/JustApu/CheckYourAmbulance/issues/370) | Owner with the operator | Not started |
| P6 | Accountable operator named (DEP-3, DEP-12) | #386 | Owner | Not started |
| P7 | Pinned release: one commit on main, with release notes saying which runbook release steps apply and whether the previous release runs on its schema (it cannot, across the migration reset) | This plan, §3 | Claude, reviewed by Codex | After P1 |
| P8 | Release operator named for the window (runbook: "Name one release operator for this procedure") | §3 | Owner | Not started |
| P9 | Launch gate passed, including the public website's move to Cloudflare and the Google OAuth External audience. Needed **before go-live** (stage D step 5), not before stages A to D's earlier steps | [#372](https://github.com/JustApu/CheckYourAmbulance/issues/372), #386 item 5, #3 | Owner | Done 2026-12-10: website on Cloudflare, Google External audience In production with branding verified (#365), owner confirmed a second agency may be enabled; #372 closes when the gate change merges |

**The launch gate (#372, P9) and the first agency.** The gate passed on 2026-12-10. While it
was closed, provisioning refused a second active production agency, but not the first, so stage D's provisioning, sign-in,
backups and DEP-12 check may run before the gate passes. The owner's go-live may not: #386 item 5
lists #372 having passed among its conditions, and tracker #3 puts first-agency go-live after
#372. Its last item was the Google OAuth External audience, which waited on the public website's
move to Cloudflare; both were done on 2026-12-10
([#372](https://github.com/JustApu/CheckYourAmbulance/issues/372)).

## 3. The release

1. **Freeze.** From the pinned commit (P7) until stage C passes, nothing else merges into the
   release and no other deployment runs.
2. **Release notes**, in the release PR or issue:
   - the commit, and the runbook release steps it carries;
   - the migration plan (`migrate --database routing --plan` and each agency's) as run on the
     test host;
   - the grants that change (`audit_runtime_grants --dry-run` output, names removed);
   - the timers and services to install or update;
   - **rollback:** whether the previous release runs on the new schema. Across the migration reset
     ([issue #501](https://github.com/JustApu/CheckYourAmbulance/issues/501)) it does not: going back
     means restoring the databases (§6).
3. **Rehearse on the test host first.** The same commit, the same steps, the same checks, recorded.

   **Exception for the first release (owner, 2026-12-11).** The first pinned release, `1f8bcdd`
   ([issue #516](https://github.com/JustApu/CheckYourAmbulance/issues/516)), was not rehearsed on
   the test host. It was built on the newly rebuilt, empty go-live host, and its migration plan and
   checks were run there. The owner accepted this as a dated exception for that release only
   ([#516 comment](https://github.com/JustApu/CheckYourAmbulance/issues/516#issuecomment-7636140017)).
   Every later release follows step 3 as written, unless the owner records another dated exception
   in that release's notes.

## 4. Stages

Each stage lists what is done, then what must be true before the next stage starts. Stop at the
first failed check and use that stage's rollback (§6).

### Stage A: the host before the release

- **A restore rehearsal of what exists.** Take a full backup (or a consistent dump) of every
  database on the host (the routing database and each agency's) and confirm it restores. This
  proves the method; the recovery point that stage B can be undone to is taken in stage B, after
  writes stop.
- **Decide what stays on the host** (owner decisions D1 and D2, §7): the synthetic test agency, the
  rehearsal databases and the test assets now on it.
- **Network and hardening checks.** Repeat them as the runbook lists them: listeners, IPv4 and IPv6
  firewall, key-only SSH, fail2ban, certificate renewal dry run.

*Done when:* the rehearsal restore is verified, and D1 and D2 are answered and applied.

### Stage B: deploy the release

Follow the runbook's [Upgrade, failure and recovery](deployment-runbook.md#upgrade-failure-and-recovery):
1. Announce the outage and the paper procedure (DEP-11).
2. Run the stop-and-check script (checks A to D). From here no request or job writes.
3. **The recovery point.** With writes stopped and before any migration, take a consistent full
   backup (or dump) of every database to be migrated, by the method stage A proved. Check that it
   is complete (every database, taken after the stop) and record its instant: this is what stage B
   rolls back to (§6). The runbook's "check backup freshness" step is met by this backup.
4. **Across the migration reset**
   ([Database setup and migrations](deployment-runbook.md#database-setup-and-migrations), "Moving a
   database from before the reset"): if the host is on a release before the reset, first finish the
   old chain with the last release before it, then deploy the reset release. A host with no data to
   keep may instead start with fresh databases (D2).
5. Install the grants, then run the verifications: `migrate --check`, `verify_audit_schema` (with
   the routing database and each agency), `verify_audit_runtime`, and `check --deploy`.
6. Install or update the timers and services the release notes name.
7. Start the application and the timers **from this release only**.

*Done when:* every check passes; a request is served (not 503); `cya-alerts send-test` reaches the
operator and the deputy recipient.

### Stage C: production configuration (no agency yet)

- **Backups installed but off** until the first agency exists (#386 item 2): the lifecycle rules
  and the keys (P5), the units installed and not enabled.
- **Alerts** delivered to the real operator and the deputy recipient (#386 item 3;
  [Operations alerts](deployment-runbook.md#operations-alerts-spec-dep-13-issue-8)).
- **The provisioning job** installed, with the owner's deployment go-ahead: it creates databases and
  accounts ([Requests from the console](deployment-runbook.md#requests-from-the-console-spec-1500-ten-10-issue-478)).
  Each request still waits for an operator's approval.
- **The mail relay** sends with SPF, DKIM and DMARC passing (P2).

*Done when:* each item above has its evidence linked in its issue.

### Stage D: the first agency

1. A system administrator submits the agency in the console; the operator approves it; the job
   provisions it. Alternatively, an operator runs `provision_agency` on the server
   ([Provisioning an agency](deployment-runbook.md#provisioning-an-agency-spec-900-ten-10-issue-364)).
2. Its first administrator signs in, binding the account; its domain is verified (#49).
3. Backups enabled. The first nightly full backup runs and ships; log shipping follows it.
4. **Live DEP-12 check** (#386 item 4): production backups run, ship and can be restored, and
   `cya-backup-retention-check` passes.
5. **Go-live:** once the launch gate has passed (P9) and every other condition of #386 item 5
   holds, the owner's dated "go live".

*Done when:* the owner has said "go live".

## 5. Verification at a glance

| After stage | Check |
|---|---|
| A | The rehearsal backup restores; the network checks pass |
| B | The recovery point taken after the stop covers every database; migrations current, audit schema and runtime verified, `check --deploy`, a request served, alerts delivered |
| C | Backup units installed (off), alerts delivered to both recipients, the provisioning job's first pass clean, mail authentication passing |
| D | Sign-in and an application write by the agency's administrator; backup and log shipping run; DEP-12 check; retention check; #372 passed before go-live |

## 6. Rollback by stage

General rules, from SPEC and the runbook:
- Keep traffic closed while deciding.
- Revert code only when the previous release runs on the current schema. Across the reset it
  does not.
- **Any database restore needs the owner's authorization (DEP-7)** and follows
  [Backup and point-in-time recovery](deployment-runbook.md#backup-and-point-in-time-recovery). Its
  loss is bounded by RPO 15 minutes; its time by RTO 24 hours (DEP-6).
- Never prune or recreate audit tables to recover. After a restore, resume backups under a new
  `BACKUP_SOURCE_ID`.
- Run one live copy only.

| Stage | Trigger | Who decides | Rollback | Data at risk |
|---|---|---|---|---|
| A | The rehearsal backup fails to restore | Release operator | Stop; fix the backup method first. Nothing has changed yet. | None |
| B, before traffic reopens | A migration, grant or verification fails | Release operator | An interrupted migration: the runbook's "An interrupted `migrate`" steps, then continue. Otherwise keep traffic closed, and either fix forward with a reviewed fix, or (owner-authorized) restore the stage B recovery point and start the previous release. If the recovery point is missing or incomplete, do not restore: fix forward. | None, provided the recovery point was taken after writes stopped (stage B step 3) |
| B, after traffic reopens, no real agency yet | A defect found in use (test or synthetic data only) | Owner | Fix forward with a new release (the usual path), or restore the stage B recovery point with the previous release (owner-authorized). | Every write since the reopen (test or synthetic data only) |
| C | A backup, alert, job or mail check fails | Release operator | Disable the failing unit, fix it, repeat the check. No agency data exists yet. | None |
| D, before "go live" | Provisioning, sign-in, the backup or DEP-12 check fails | Owner | A failed provisioning run removes what it created, or marks the request Needs operator for an audited cleanup command (TEN-10); a new request is then submitted, or the Failed one retried. An agency already provisioned is fenced (`agency_maintenance --agency <id> --on`) while it is fixed. It holds no records yet, so a restore is not needed. | The agency's first administrator's setup only |
| D, after "go live" | A defect affecting the agency | Owner | **Fix forward** with a new release. If records are at risk: fence the agency, then restore only that agency to a chosen instant (TEN-13; owner-authorized), with the paper procedure meanwhile. | Up to the RPO, 15 minutes, for that agency |

## 7. Open owner decisions

- **D1. The synthetic test agency on the production host.** TEN-12 keeps it, marked synthetic,
  until a retirement date the owner sets, and then removes it as under TEN-14. Keep it on the
  production host until then, or retire it before go-live?
- **D2. Test databases and assets on the production host.** For example, the rehearsal database and
  the measurement snapshots on the host today. Remove them before stage B (recommended: production
  holds production data only), or keep them, and until when?
- **D3. The window.** A time with no inspection in progress (runbook, cutover step 1), and the
  outage announcement.
- **D4. The release operator** for the window (P8), and the accountable operator (P6).
- **D5. Accepting this plan:** M6's remaining gate "owner acceptance".

## 8. Evidence to record

In #386 and #3, with no host names, addresses, account names or people's names:
- the pinned commit and its release notes;
- the window's start and end;
- each stage's checks and their results;
- the restore test of stage A;
- the first agency's provisioning (request id and outcome, not its administrator's address);
- the first backup and log-shipping run;
- the DEP-12 check;
- the owner's dated "go live".
