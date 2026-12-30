# Maintenance rules, due state and work

[Issue #807](https://github.com/JustApu/CheckYourAmbulance/issues/807) adds rule templates, rules,
warning margins and the due list of the Vehicle maintenance module, and templates and margins of
Equipment maintenance (SPEC 19.0.0 §11.3, §11.4).
[Issue #812](https://github.com/JustApu/CheckYourAmbulance/issues/812) lets the same commands work on
the shared assets of Equipment maintenance (below), and adds equipment alerts and reports. [Issue #808](https://github.com/JustApu/CheckYourAmbulance/issues/808) adds readings
and work records (§11.5). [Issue #809](https://github.com/JustApu/CheckYourAmbulance/issues/809) adds
service vendors and costs (§11.6), and photos and documents (PHO-11). Issue #810 adds daily
vehicle-rule alerts and filtered vehicle-maintenance reports with CSV and Excel exports (§11.9,
§11.10, MAL-1 to MAL-4, MRP-1).

Code, all in `cya/maintenance/`: `rules.py` (commands), `due_state.py` (the calculation),
`due_list.py` (reading what is due), `readings.py`, `work.py` and `problems.py` (commands of issue
#808), `costs.py`, `vendors.py` and `files.py` (issue #809), `alerts.py` and `reports.py` (issue
#810), and the pages: `rule_pages.py`, `rule_forms.py`, `work_pages.py`, `work_forms.py`,
`file_pages.py`, `vendor_pages.py` and `report_pages.py`. The two module
packages hold their routes, and Equipment maintenance the pages of its assets. Vehicles and readings come from Ambulance checks through the
`VEHICLE_RECORDS` hooks (`vehicles.py`), and `cya_module_links` holds a rule's key to its vehicle
([modules](modules.md)). Tables: [data model contracts](data-model-contracts.md).

## A vehicle or an asset

A rule, a work record and a draft belong to one vehicle or to one asset; the database refuses both,
neither, and a later change of it. `subjects.py` names the two scopes: Vehicle maintenance with its
vehicles, Equipment maintenance with its assets.

- A command that names the subject takes `vehicle_id` or `asset_id`. Any other takes `scope`, which
  the module's own route passes, never a form value.
- The permission is checked in the scope's module first. Then only that scope's records are looked
  for, so a record of the other module is refused as an unknown id, also for someone with every
  permission in both. The scope is part of the request, so an operation id used in one module is not
  answered in the other.
- An asset's rule counts time only, and its work has no readings (MRL-2).
- Locks are taken in one order: the agency, then the vehicle or asset (several in the order of their
  ids), then the draft, work or rule. Assets come through the `ASSET_RECORDS` hook `subjects`,
  which needs no permission of Inventory and works without it.
- An asset out of use is treated as an inactive vehicle: its past work can still be recorded, and
  its rules ended.

## Changing something

| Command | What it does |
|---|---|
| `MAINTENANCE_TEMPLATE_SAVE`, `MAINTENANCE_TEMPLATE_SET_ACTIVE` | Add or change a template; take it out of use and back. Rules made from it never change |
| `MAINTENANCE_TEMPLATE_APPLY` | Give 1 to 100 vehicles, or assets, their own rule: all of them, or none |
| `MAINTENANCE_RULE_CREATE`, `MAINTENANCE_RULE_CHANGE` | Write a rule for one vehicle or asset; change what it says or counts from |
| `MAINTENANCE_RULE_END`, `MAINTENANCE_RULE_RESTART` | End a rule with a reason; restart an ended one from a new starting point |
| `MAINTENANCE_MARGINS_SET` | The agency's warning margins for one module |

- Each needs the **manage rules** group of the module (MAZ-1), checked again under lock. A refusal
  is audited. Without the module, every command is refused and every page answers 404.
- Each adds rows and changes none. The newest revision is the current one; the database refuses an
  update, a delete, a skipped revision, a change of an ended rule other than a restart, and a row
  whose command or actor does not match.
- The caller sends the revision its page showed. If there is a newer one, nothing changes. A repeat
  of an operation id returns the first result.
- Rule changes lock the vehicle or asset. Template and margin changes lock the agency's row, which rule
  changes read in share mode.
- A distance is in the unit of the vehicle's readings, and is never converted (MRL-3). When a
  template is in the other unit, the user enters that vehicle's distance in its own unit; until
  every chosen vehicle is right, none gets a rule, and the refusal names each one that is not.
- A rule's own margin must be shorter than the shortest its interval can be, so a monthly rule
  allows at most 27 days. An agency margin that is too long for a rule counts as half its interval.
- The command accepts an inactive vehicle, as its rules only stop being listed (MDUE-6). The page
  offers active vehicles.

## Readings

A vehicle has one history for each meter, shared with Ambulance checks (ODO-7). The rules of that
history are in `cya/odometer/`: `maintenance.py` plans what a maintenance command writes, and
`history.py` reads it for the page.

| Command | What it does |
|---|---|
| `MAINTENANCE_READING_RECORD` | Add an odometer reading, engine hours or both, taken now or earlier |
| `MAINTENANCE_READING_CORRECT` | Correct the value of one's own reading. Its time and place stay |
| `MAINTENANCE_READING_REPLACE` | Give one's own reading the right time: a new reading takes its place |
| `READING_INVALIDATION` | An Administrator ends another person's reading |

- A reading takes its place by its taken-at time and is compared with the one before and the one
  after (MTR-3). An anomalous one is refused until its author confirms it. A page confirms one value
  at one time: changing either asks again.
- These readings satisfy no odometer obligation (MTR-2). Ambulance checks cannot correct them, and
  Vehicle maintenance cannot correct those of Ambulance checks.
- A replaced or invalidated reading stays in the history and counts for nothing.

## Work

| Command | What it does |
|---|---|
| `MAINTENANCE_WORK_DRAFT_SAVE`, `MAINTENANCE_WORK_DRAFT_CANCEL` | Keep work that is not posted yet; it changes nothing |
| `MAINTENANCE_WORK_POST` | Post the work, its readings and the rules it completes: all of it, or nothing |
| `MAINTENANCE_WORK_CORRECT`, `MAINTENANCE_WORK_VOID` | A new version with a reason; the earlier ones stay |
| `MAINTENANCE_WORK_PROBLEM_LINK`, `MAINTENANCE_WORK_PROBLEM_UNLINK` | Link the work to a problem of the same vehicle or asset (an asset's work also to a vehicle's problem), or remove the link |

- Each needs the **record work** group, checked again under lock, holds the row of the vehicle or asset, and
  is idempotent by operation id. There is no `--dry-run`.
- A work record names its reading by the reading's first entry, so a later correction or replacement
  is followed. Correcting when the work was done leaves its reading where it is, unless its author
  replaces it in the same step.
- Work that names a rule with a distance or engine hours, and has no such reading, is posted only
  after a warning. That part is Unknown until a correction adds the reading (MWK-5).
- A vehicle's problems exist only with Ambulance checks, and an asset's only while equipment checks
  are open. Without them nothing can be linked, and earlier links are not shown. A link changes neither the problem nor the work (MWK-7).

## Costs and vendors

- A work version may have part lines, labor, other costs, tax, a total and an invoice number
  (MCS-1). What was not entered is unknown, never zero. The entered total is kept. When every line
  that was entered has an amount and they add up to something else, the page shows the difference.
- Costs are lines of their own (`maintenance_work_line`), apart from what the work says, so code
  that reads the work cannot show them by accident. Only the **costs** group sees or changes them,
  also in a draft (MCS-2). For everyone else the page says that costs are not shown, a save sends
  none, and the command keeps what is there. Costs that are sent anyway are refused and audited.
- The audit says that costs were recorded or changed, not what they are: its readers need not have
  the costs group.
- Parts are text. They touch no stock and are no purchase (MCS-3).
- Work is done by the agency, named in text, or by one service vendor: a supplier with that mark
  (MVN-1). The supplier directory is reached through the `VENDOR_RECORDS` hooks. A vendor that is no
  longer in use, or no longer marked, stays on its records and cannot be chosen for new ones; a draft
  that names one can be saved but not posted.
- Everyone with **view** of either module sees the **Vendors** page with contact details. *Check
  equipment* and *manage checks* do not bring view, so they show no vendor. The
  account number and the notes need catalog management (MAZ-5).

## Photos and documents

| Command | What it does | Who |
|---|---|---|
| `MAINTENANCE_FILE_ADD` | Add a photo or a PDF to an open draft or to posted work | record work |
| `MAINTENANCE_FILE_MARK` | Say that a file is an invoice, or is not | record work; for an invoice, costs too |
| `MAINTENANCE_FILE_REMOVE` | Take a file off the record, with a reason | who added it, with record work; or manage rules |
| `MAINTENANCE_FILE_PURGE` | Delete a removed file for good, with a reason (PHO-7) | an Administrator |

- A file belongs to a draft or to posted work. Posted work also shows the files of its draft, and
  the limit of ten that are not removed counts both. A closed draft and voided work take no new file.
- Only the **costs** group sees an invoice (MCS-2, PHO-11). Others read a fixed note that invoices are
  not shown, whether or not there are any. An invoice that someone without costs added stays theirs to
  remove, and an Administrator's to purge; it is listed without that name and cannot be opened. Whoever adds a file must say whether
  it is an invoice; nothing is assumed, because "no" shows it to everyone with view.
- PHO-11 lets *manage rules* remove a file and an Administrator purge one; MAZ-4 says that what a user
  may not see is absent. Together: both also need costs for an invoice someone else added, because a
  listed file that cannot be opened could only be an invoice.
- Receiving, scanning and serving a file, its copies, the restore and the purge are shared with
  property incidents: `cya/deficiencies/record_uploads.py` and `record_files.py`. A record with files
  describes them once, as a `RecordFiles`, and registers it (`stored_file_owners.register_files`).
- The server keeps its copy while the draft is open and for 30 days after it was posted, or after it
  was cancelled. SPEC PHO-11 does not name a cancelled draft; the same 30 days are used. After that
  the file is read from the archive, which has a copy from upload.
- No file is served while an Administrator views as someone else.

## Reading what is due

Nothing about being due is stored (MDUE-1). `due_items(organization)` reads the current rule
versions, the margins and the newest effective readings, and computes each rule in the agency's
time zone. It takes the same number of queries for any number of vehicles; a test compares two fleet
sizes.

`completed_work()` gives each rule the work in effect that names it, with what that work's readings
say now. So a correction, a void, or a corrected reading gives the due state that would have followed
had it been entered so. Without such work a rule counts from its starting point.

A usage part that cannot be computed is **Unknown**, and the page says what to enter (MDUE-4).

## Warranties and service contracts

SPEC 19.0.0 §11.8 ([issue #813](https://github.com/JustApu/CheckYourAmbulance/issues/813)). One
contract may cover vehicles, assets or both, and belongs to neither module.

| File in `cya/maintenance/` | What it holds |
|---|---|
| `contract_state.py` | The state on a day, terms that overlap, and when a detail was shared by both modules. It reads no database. |
| `contracts.py` | What a person may see of a contract (`contract_view`, `contract_list`, `contract_history`, `contracts_in_force`), and the commands that change it. Pages, reports and emails read contracts only through these; the files and the alert job also read the tables for their own checks. |
| `contract_files.py` | The files of a contract. |
| `contract_links.py` | Contracts linked to work. |
| `contract_alerts.py` | The daily emails. |
| `contract_pages.py`, `contract_file_pages.py`, `contract_forms.py` | The pages of both modules: list, new, detail, changes, history and files. The route names the module. |

**Terms and state.** A renewal adds a term; terms never overlap. Terms that follow each other
without a gap are one run, so a renewal entered in time stops the warning. In a gap before a later
term the contract reads *Not started*. *Expiring* uses the warning days of the module whose page
it is (*Administration → Expiration warnings*). Ending is final and takes effect on the day it is
recorded, which is still in force; only costs may be added after it.

**Who sees what (MCO-6).** Pages, lists, reports, emails and files all use the views above, which
leave a withheld detail out:
- the name, number, provider, terms and state: *contracts* in either module that has a subject;
- the subjects, the coverage text and files about one module: *contracts* in that module;
- the reason it ended and files about both: *contracts* in both modules, once it covered both;
- costs and invoices: *costs* as well, in both modules once it covered both.

What was in effect while the contract covered both modules stays withheld after the other
module's last subject is removed. What is recorded later does not. A module that the agency does
not have counts as one the user may not see. The page says only that the contract also covers
others and that some details are not shown. The audit trail records that a cost, a reason or a
coverage text was entered, not what it says.

**Who changes what.** What both modules see needs *contracts* in each module that has a subject,
among those the agency has. A cost needs *contracts* and *costs* in every such module, so someone
who cannot see costs may renew a contract, and the cost of the new term stays unknown. Subjects
and coverage text need *contracts* in their own module; a file needs it in each module it is about.

**Files** are maintenance files whose owner is the contract (`maintenance_file.contract_id`,
`about`). The server keeps its copy until 30 days after the last term or the end. A contract holds
at most ten files, withheld ones included, so the limit can be reached with fewer on the page.

**Emails.** `notify_maintenance_due_alerts` also checks contracts, once a day for each module. An
event is one contract, the term its cover ends with, that date and the interval (0 for expired).
Everyone with *contracts* in the module is told once, also when they have both modules. Not told:
a term that had already ended when it was entered, and what happened while the module was off. Each
line is checked again before the daily email goes out.

**Home.** Expiring and expired contracts are listed with the due rules of their module, to everyone
with *contracts* there, for as long as the state lasts.

## Due alerts

`notify_maintenance_due_alerts` observes each subscribed Vehicle maintenance and Equipment
maintenance scope daily through `cya-notify-maintenance-alerts`. The shared worker checks vehicle
rules and asset rules independently, and skips a scope while its module is off. It appends an
audited event for each due-soon or overdue stage and, for each eligible recipient, writes its email
outbox row in the same transaction. The event ledger also records a resume baseline or a transition
suppressed because newly entered work or readings have past effective dates. A stage is recorded
once per rule and due cycle, including when nobody receives an email. A corrected rule anchor or
due target starts a new cycle. Each agency-local day uses one job identity, so rerunning a completed
pass changes nothing. When either maintenance module resumes after being off, its first pass
baselines that module's rules at its resume instant, then handles any new transition since that
instant.

Recipients are active users who currently have view access to the module that owns the subject.
A named notification recipient still needs that access. Each recipient may switch off the email.
The hourly shared digest worker groups alert rows into one email for the agency's daily boundary.
At send time the event owner checks the user's current access, the rule, and its current due stage
and cycle again. A due-soon event that has become overdue is dropped, then the overdue stage can be
sent separately. The digest names the vehicle or asset, rule and state, includes a same-site link,
and contains no cost. Work or usage readings entered with past effective dates do not start an email
transition.

## Equipment checks: groups, gate and policy

[Issue #832](https://github.com/JustApu/CheckYourAmbulance/issues/832) prepares the checklists,
checks and problems of assets (SPEC 22.0.0 §11.12). Agencies see nothing of it yet.

- **Gate.** `check_gate.py` holds one switch, closed until issue #845. While it is closed the groups
  *check equipment* and *manage checks* do not exist: nobody has them, the permissions page does not
  offer them, a new subscriber is not given them, and they do not count for "someone keeps every
  permission" (MAZ-3). The settings that both kinds of check share (EQC-17) also stay closed for an
  agency with only Equipment maintenance. A page of equipment checks uses `equipment_checks_page` and answers 404. A job,
  list or email asks `equipment_checks_open`. Tests open it with
  `cya.testing.equipment_checks.open_equipment_checks`.
- **Groups.** *Manage checks* includes *check equipment*. Neither brings view, as every other group
  does (`access.with_included`).
- **Agencies that already have the module (issue #845).** `bootstrap.grant_check_groups` gives them the
  two groups once: to the roles of the MAZ-2 table, and to any other active role that holds every
  other group then. A role and group that already have a history are left alone. It has its own fixed
  operation id, because a repeat of the first subscription's command gives nothing. The release that
  opens equipment checks runs it with `grant_equipment_check_groups`, and a new subscription runs it
  too, for an agency that comes back. While the gate is closed it records nothing.
- **Policy.** `check_policy.py` says who may do what with an asset's checks and problems (MAZ-6), by
  the names of the SPEC §3.3 rows. A command or page asks `check_access(user).may(action)`, with
  `author_id` where it matters who made the check or photo. No other code decides this.
- **Migration.** `0018_equipment_check_groups` widens two CHECKs and changes no row. It cannot be
  reversed while a grant names one of the two groups.

## Equipment checklist setup

Issue #833 adds setup for an asset's own flat checklist. A user with *manage checks* can save a
draft, publish an immutable version now or at a later station-local time, discard an unpublished
draft, or end an active checklist with a reason. Each asset owns one open checklist at a time.
Published item identities survive a rename, reorder, instruction or limit change. Changing an
item's kind creates a new identity. A later checklist after ending starts with fresh identities.

The setup page is separate from the day-to-day equipment-checking page. It names the four supported
item kinds and contains no vehicle readings, seals, kits, compartments or *Not Applicable* option.
It repeats VEH-1 so a user can choose the right module for an ambulance, truck, boat or trailer.
Until the global issue-#845 gate opens, its routes and posted forms answer 404. A direct asset URL
is sufficient for browser tests before the later list and attention entry points exist.

`cya.equipment_maintenance.models` owns the checklist, open pointer, end record, stable item
identity, mutable draft and immutable versions. A publication row seals each version after its item
rows exist. The initial migration creates these tables. The follow-on `0002_database_rules`
migration installs their immutable-history guards, internal composite keys and data-preserving
reverse guard. `cya.module_links` adds the three composite keys to `property_asset`.
Checklist commands lock the shared asset first, then the draft or open pointer, and audit invalid,
denied and successful operations.

## Equipment check schedules

[Issue #834](https://github.com/JustApu/CheckYourAmbulance/issues/834) adds the optional repeating
schedule of an asset's checklist (SPEC §11.12 EQC-8). What it owes is in
[obligation generation](obligation-generation.md#what-an-asset-owes-issue-838).

- **Calculator.** `cya/maintenance/check_schedule.py` turns a schedule into due times with their
  windows. It is pure. `cya/core/local_time.py` holds the one rule for local times on a day of a
  clock change (TIME-3), which vehicle schedules use too.
- **Revisions.** `cya/equipment_maintenance/schedules.py` reads and changes the line of revisions of
  a checklist in `equipment_check_schedule`: a schedule is set, changed, ended with a reason and
  set again. Each one applies at once or from a later local time, and always later than the one
  before it. So while a later change waits, an earlier one is refused, and the page shows the one
  that waits. A revision keeps the agency's zone of when it was written.
- **Time zone.** A change of the agency's zone gives each schedule that is set, of a checklist in
  use, a new revision with the same local values in the new zone (issue #839). Core's zone change
  asks for them through the `ZONE_SCHEDULES` registry (`schedule_zone.py`), also while the agency
  does not have the module. It is refused while a schedule has a revision at or after its instant.
- **Starting times.** An empty time before or after is filled by the page with the usual one of
  EQC-8. The command always gets both, and never replaces one that was entered.
- **Limits.** As for maintenance rules, up to 36,500 days or 1,200 months and first dates from 1900
  to 2199. Due times are whole minutes. The command refuses a grace that would reach the next
  window. The database cannot check that, because it needs the calendar.
- **Rights.** The page is for everyone who may see checks of assets; *manage checks* may change the
  schedule. A retired asset's schedule and that of an ended checklist can be read and not changed.
- **Before a change is made (CFG-6, issue #839).** Setting, changing or ending the schedule,
  publishing a next version and ending the checklist have a step of their own (`change_pages.py`). It
  shows what becomes of the checks that are open: how many items stay owed and until when, become
  Missed, are no longer owed or are owed at once, and the next due times. For a change that applies
  later, it is the state at that time if nothing else is checked before. The form carries a digest of
  all that is shown: the change that was asked for, this effect and the next due times. The command
  works it out again under its lock and refuses with `STALE_EFFECT` when the digest is another one;
  the page then shows the change anew. A command without a digest goes through only when nothing
  that is open changes.
- **For later issues.** `next_due_times` and `in_force` answer from the revisions.
  `schedule_values.py` converts between a schedule, its columns and its JSON. Records of issue #838
  pin a revision with its asset or its checklist by the keys `eq_sch_asset_pin` and
  `eq_sch_checklist_pin`.
- **Migrations.** `0003_check_schedule` adds the table and `0004_check_schedule_rules` its keys and
  triggers. They cannot be reversed while the table holds a row.

## An asset in or out of service

An asset has one status, on the shared record (SPEC EQC-12 to EQC-14, issue #841).
`assets.set_equipment_asset_status` (`EQUIPMENT_ASSET_STATUS`) puts it out of service or back in
service. It needs *manage checks* and a reason, and works under the locks of the agency and the asset.
It is refused for an asset in Inventory while the agency has Inventory (`ASSET_IN_INVENTORY`), for a
permanently issued one (`ASSET_PERMANENTLY_ISSUED`) and for a retired or written-off one
(`ASSET_CLOSED`). Nothing else changes the status: no failed check, problem or overdue check does.
The change sends the notice [`equipment_asset.status_changed`](notifications.md#which-events-notify-and-whom).
A change made in Inventory sends none; that module has its own events.

The asset page shows, to who may see equipment checks, the status, the exempt due times, the next due
time and the history of the status. The exempt due times are shown for 31 days at a time, the newest
first, with a link to earlier ones as far back as the asset was out of service; the history shows 20
changes at a time. A reason is shown only of a change made here,
because that of a permanent issue can say to whom. What the status does to the checks that are owed
is in [obligation state](obligation-state.md#out-of-service-issued-and-retired-issue-841).

## Checking an asset

Issue #840 adds the day-to-day checking page at `/equipment-maintenance/assets/{id}/check/`. It is
separate from checklist setup. Everyone who may see equipment checks can read the page and its
read-only schedule link. A user with *check equipment* may start or join a session and record results
for an active asset. A check-only user can open the limited asset page without gaining access to
maintenance details. A user with *manage checks* can change service status there under the existing
status command and permission checks.

The page shows the current item instructions, the latest effective result, due-time state and session
progress. Each item has its own history with the result, actor, recorded time and place at the time.
Histories show ten results per item and offer an “Older checks” link. Corrections and invalidations
remain in the same history; a result that has been corrected stays marked as replaced when its
replacement is on another history page. A user's own unsaved form values stay in place when another
person changes a check. The page announces that updated information is waiting and offers a deliberate
reload while a field is focused or a form is dirty. When no one is editing, it reloads after an
identifier-only live hint, a reconnect or a return to the tab.

While the asset is out of service or permanently issued, an earlier due item can still be completed
late through its displayed deadline, while due labels are suppressed. Exempt, missed and suspended
states remain distinct. The page does not offer vehicle readings, seals, kits, paper entry, QR codes or
Not Applicable. `cya/equipment_maintenance/check_pages.py` owns the page adapter; check and obligation
facts remain behind the Vehicle checks facade.

## State of the checks: list, Home, vehicle page and email

Issues [#842](https://github.com/JustApu/CheckYourAmbulance/issues/842) and
[#843](https://github.com/JustApu/CheckYourAmbulance/issues/843) show and tell what needs someone
(SPEC §11.12 EQC-10, EQC-15, EQC-16; MAL-1 to MAL-4). Nothing of it is stored except which emails
were made, and all of it is off while equipment checks are closed (`check_gate.py`).

| File in `cya/equipment_maintenance/` | What it holds |
|---|---|
| `asset_states.py` | `asset_states`: the state of each of many assets at a moment. The number of queries does not grow with the assets. The other three read it, so they agree. |
| `asset_list.py` | The list of assets with filters by state, place and category. |
| `asset_attention.py` | The section on Home and the equipment on a vehicle's page. |
| `check_alerts.py` | The daily emails. |

- **State.** There is one entry for each asset and due time with the number of items left. An asset
  also says when it was last fully checked (the date of the item checked longest ago), when it is
  next due, and whether it has no checklist or no schedule. Dates use the warning days of Equipment
  maintenance (*Administration → Expiration warnings*).
- **Who sees it.** The list is for *view* or *check equipment*. The section on Home is for *check
  equipment* only. The vehicle's page lists the assets that are recorded on it for those who may
  see both. They are no part of the vehicle's inspection, problems or readiness.
- **When it cannot be worked out,** the list, Home and the vehicle's page still open and say so.
- **Emails.** `notify_maintenance_due_alerts` also checks these, once a day. An event is an asset
  and the due time that became overdue, or an asset, an item, its date and the warning interval (0
  once it passed). Everyone with *manage checks* at that moment is told once.
- **Missed checks are told too.** An overdue check becomes *Missed* when the window of the next due
  time opens (EQC-9), for a daily check often before the job runs and before the email goes out.
  The job therefore also looks for all that became overdue since its last run, however long ago
  that was. The first run tells only of what is overdue then.
- **Not told:** what happened while the module was off, an asset that is retired or permanently
  issued, the checks of one that is out of service, and what a change of the set-up ended.
- **Before sending,** the digest asks again: the person still has *manage checks*, and the check was
  not done and the date not replaced. The line then gives the number of items left at that moment.

## Checklist templates and copies

[Issue #835](https://github.com/JustApu/CheckYourAmbulance/issues/835) starts checklists from a
template for several assets, or from another asset's (SPEC §11.12 EQC-6). These templates are not
the rule templates of `equipment-maintenance/setup/templates/`, which make maintenance rules.

- **Templates.** `check_templates.py` keeps a template as revisions in `equipment_check_template`:
  a name, whether it is in use, items in a set order and an optional schedule without a first date.
  Every change is a new revision, and a template is never deleted.
- **Applying.** One command gives each chosen asset its own checklist: version 1, new item
  identities and, if the template has one, the schedule with the chosen first date, all in force at
  once. It takes the two lists of the preview: the assets that start, and those left out with the
  reason (a checklist, a draft, or retired). Under the locks of the agency and the assets it works
  out the second list again and refuses everything when it differs, when the template changed, or
  when it is out of use. At most 100 assets at a time, as for rule templates.
- **Copying.** `checklist_copies.py` makes the first draft of an asset from the newest version of
  another asset's checklist in use, also one that still waits, and also of a retired asset. An ended
  checklist is no source. If the schedule is kept, the draft holds it with its new first date until
  the draft is published, or until it is left out on the checklist page. It is the schedule in
  force, or the first one that waits. The command refuses when the version or schedule is no longer
  the one that the page showed.
- **Months.** How few days lie between two due dates can depend on the first date. A template is
  checked as if it counted from a 1 January, and applying checks it again with the real date.
- **Rights.** Every page and command needs *manage checks*. Someone with that and without *view* is
  offered no link to a page that would be refused.
- **Migrations.** `0005_check_templates` adds the table and the draft's schedule, and
  `0006_check_template_rules` the triggers. It also lets the triggers of checklists and schedules
  accept the receipts of these commands. They cannot be reversed while a template exists or a draft
  holds a schedule.

## Reports of equipment checks

[Issue #844](https://github.com/JustApu/CheckYourAmbulance/issues/844) lists and exports what was
checked on assets, what was due, and their problems (SPEC RPT-12, MRP-1, EQC-16).

- **A page of its own.** *Check reports* at `equipment-maintenance/check-reports/` needs *check
  equipment* or *view*, so someone who only checks can open it. The reports below need *view* and
  stay as they are. Until issue #845 opens equipment checks, the page and its export answer 404.
- **Four reports.** *Checks* has a row for each saved result, with its correction or invalidation
  named beside it. *Due, late and missed* has a row for each item and due time. *Checks by person*
  counts checks and items for each person and asset, without a quota (RPT-4). *Problems* has a row
  for each problem.
- **States are never put together (RPT-7).** Done on time, done late, missed, overdue, suspended,
  each cause of being exempt, and *Not done, checks paused* for what was left when the asset went
  out of service each have their own words, and so have the results. There is no compliance figure.
  An exempt due time is listed once it has passed, because the asset may be back before that.
- **As of a moment (REG-4, REG-6).** Only what was recorded by then counts. What was corrected or
  invalidated later is shown as it was, and the page and the first line of a file say so. For
  *Checks*, later corrections can be included. Nothing is owed for any time that the agency did not
  have the module (EQC-17).
- **The place at the time.** A check keeps the place where it was made. For a due time without a
  check, and for a problem, it is the last place recorded by that moment. Today's rights decide who
  may see its name, as in the asset's place history, so a filter by place finds no hidden one.
- **Where it is read.** `check_reports.py` adds names and filters to three reads of the shared
  records: `cya/checks/asset_history.py`, `cya/obligations/asset_history.py` and
  `cya/deficiencies/asset_history.py`. `states_of` in `cya/obligations/asset_due.py` works out the
  states of many assets with as many queries as for one. No report, figure or readiness of vehicles
  reads any of it (RPT-5, RPT-5a).
- **Size.** *Due, late and missed* starts 31 days back when no first day is chosen, and says so.
  All reads of a report together take at most 20,000 stored records from one budget
  (`cya/core/row_budget.py`): checks, due times or problems, what was recorded and decided about
  them, and the changes that tell where an asset was. Of these changes it reads the last one before
  the first moment of the report and those after it, so a long history before the chosen days
  doesn't count. The changes of status have the limit of the state calculation, 10,000. More than
  that, or more than 5,000 rows, is refused with a request to narrow the filters; nothing is cut off
  silently.
- **An export asked again.** The same request answers with the file of the first time, as of that
  moment. When a name in it has changed since, it is refused with a request to run the report again.

## Pages

Both modules use the same views and templates. A route passes its module to the view, which works in
that module's scope, and `{% maintenance_url %}` builds a link to a page of the same module, so a page
of one module never leads to a record of the other.

| Page | Permission |
|---|---|
| What is due, with filters by state, vehicle or asset, rule and, for assets, place; the vehicles or assets; the rules of one; one rule with its history | view |
| Work: open drafts and posted work; one work record; a vehicle's readings and one reading (Vehicle maintenance only) | view |
| Record, draft, correct or void work; add a file; link a problem; for a vehicle, add, correct or replace a reading | record work |
| Invalidate another person's reading | view, and the Administrator role |
| Add, change, end or restart a rule | manage rules |
| Templates and warnings; apply a template | manage rules |
| Filtered reports and their CSV/Excel exports | view; costs are included only with costs |
| Check reports of equipment and their CSV/Excel exports | check equipment or view |

Daily work and setup are separate entries of the module's navigation, and setup is shown only to
those who may use it (MDUE-7). The filter by place names a place as the asset pages do, so a
place that the user may not see stays unnamed. A vehicle has no place.

Reports reuse the derived due-state calculation and the effective work-version history. Both
modules have the same reports, each only of its own vehicles or assets. Equipment maintenance also
lists the assets with their places, and its report of what is due can be filtered by place. A costs
report can be filtered by vehicle or asset, service vendor and the agency-local performed date. It uses the
stored total when present, otherwise a complete set of cost lines, and marks an unknown amount as
unknown. Totals are grouped by vehicle or asset, service vendor and agency-local month. Known totals exclude
unknown amounts, which are counted separately. Exports are size-bounded, formula-safe, and audited
without placing cost amounts in the audit record. Scheduled report delivery is separate work in
M13.
