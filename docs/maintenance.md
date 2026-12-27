# Maintenance rules, due state and work

[Issue #807](https://github.com/JustApu/CheckYourAmbulance/issues/807) adds rule templates, rules,
warning margins and the due list of the Vehicle maintenance module, and templates and margins of
Equipment maintenance (SPEC 19.0.0 §11.3, §11.4). Equipment gets rules with its shared assets (issues
#811 and #812). [Issue #808](https://github.com/JustApu/CheckYourAmbulance/issues/808) adds readings
and work records (§11.5).

Code, all in `cya/maintenance/`: `rules.py` (commands), `due_state.py` (the calculation),
`due_list.py` (reading what is due), `readings.py`, `work.py` and `problems.py` (commands of issue
#808), and the pages: `rule_pages.py`, `rule_forms.py`, `work_pages.py` and `work_forms.py`. The two module
packages hold their routes and first page. Vehicles and readings come from Ambulance checks through the
`VEHICLE_RECORDS` hooks (`vehicles.py`), and `cya_module_links` holds a rule's key to its vehicle
([modules](modules.md)). Tables: [data model contracts](data-model-contracts.md).

## Changing something

| Command | What it does |
|---|---|
| `MAINTENANCE_TEMPLATE_SAVE`, `MAINTENANCE_TEMPLATE_SET_ACTIVE` | Add or change a template; take it out of use and back. Rules made from it never change |
| `MAINTENANCE_TEMPLATE_APPLY` | Give 1 to 100 vehicles their own rule: all of them, or none |
| `MAINTENANCE_RULE_CREATE`, `MAINTENANCE_RULE_CHANGE` | Write a rule for one vehicle; change what it says or counts from |
| `MAINTENANCE_RULE_END`, `MAINTENANCE_RULE_RESTART` | End a rule with a reason; restart an ended one from a new starting point |
| `MAINTENANCE_MARGINS_SET` | The agency's warning margins for one module |

- Each needs the **manage rules** group of the module (MAZ-1), checked again under lock. A refusal
  is audited. Without the module, every command is refused and every page answers 404.
- Each adds rows and changes none. The newest revision is the current one; the database refuses an
  update, a delete, a skipped revision, a change of an ended rule other than a restart, and a row
  whose command or actor does not match.
- The caller sends the revision its page showed. If there is a newer one, nothing changes. A repeat
  of an operation id returns the first result.
- Rule changes lock the vehicle. Template and margin changes lock the agency's row, which rule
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
| `MAINTENANCE_WORK_PROBLEM_LINK`, `MAINTENANCE_WORK_PROBLEM_UNLINK` | Link the work to a problem of the same vehicle, or remove the link |

- Each needs the **record work** group, checked again under lock, holds the vehicle's row, and is
  idempotent by operation id. There is no `--dry-run`.
- A work record names its reading by the reading's first entry, so a later correction or replacement
  is followed. Correcting when the work was done leaves its reading where it is, unless its author
  replaces it in the same step.
- Work that names a rule with a distance or engine hours, and has no such reading, is posted only
  after a warning. That part is Unknown until a correction adds the reading (MWK-5).
- Problems exist only with Ambulance checks. Without that module nothing can be linked, and earlier
  links are not shown. A link changes neither the problem nor the work (MWK-7).

## Reading what is due

Nothing about being due is stored (MDUE-1). `due_items(organization)` reads the current rule
versions, the margins and the newest effective readings, and computes each rule in the agency's
time zone. It takes the same number of queries for any number of vehicles; a test compares two fleet
sizes.

`completed_work()` gives each rule the work in effect that names it, with what that work's readings
say now. So a correction, a void, or a corrected reading gives the due state that would have followed
had it been entered so. Without such work a rule counts from its starting point.

A usage part that cannot be computed is **Unknown**, and the page says what to enter (MDUE-4).

## Pages

| Page | Permission |
|---|---|
| What is due, with filters by state, vehicle and rule; Vehicles; one vehicle's rules; one rule with its history | view |
| Work: open drafts and posted work; one work record; a vehicle's readings and one reading | view |
| Record, draft, correct or void work; link a problem; add, correct or replace a reading | record work |
| Invalidate another person's reading | view, and the Administrator role |
| Add, change, end or restart a rule | manage rules |
| Templates and warnings; apply a template | manage rules |

Daily work and setup are separate entries of the module's navigation, and setup is shown only to
those who may use it (MDUE-7). The filter by place comes with equipment rules (issue #812): a vehicle has
no place.
