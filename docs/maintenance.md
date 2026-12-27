# Maintenance rules and due state

[Issue #807](https://github.com/JustApu/CheckYourAmbulance/issues/807) adds rule templates, rules,
warning margins and the due list of the Vehicle maintenance module, and templates and margins of
Equipment maintenance (SPEC 19.0.0 §11.3, §11.4). Equipment gets rules with its shared assets (issues
#811 and #812). Work records, which complete a rule, come with issue #808.

Code, all in `cya/maintenance/`: `rules.py` (commands), `due_state.py` (the calculation),
`due_list.py` (reading what is due), `rule_pages.py` and `rule_forms.py` (pages). The two module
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

## Reading what is due

Nothing about being due is stored (MDUE-1). `due_items(organization)` reads the current rule
versions, the margins and the newest effective readings, and computes each rule in the agency's
time zone. It takes the same number of queries for any number of vehicles; a test compares two fleet
sizes.

`completed_work()` returns nothing until issue #808 adds work records. Until then a rule counts from
its starting point, and only a change of the rule moves it.

A usage part that cannot be computed is **Unknown**, and the page says what to enter (MDUE-4).

## Pages

| Page | Permission |
|---|---|
| What is due, with filters by state, vehicle and rule; Vehicles; one vehicle's rules; one rule with its history | view |
| Add, change, end or restart a rule | manage rules |
| Templates and warnings; apply a template | manage rules |

Daily work and setup are separate entries of the module's navigation, and setup is shown only to
those who may use it (MDUE-7). The filter by place comes with equipment (issue #811): a vehicle has
no place.
