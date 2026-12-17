# Property conditions and incidents

SPEC 10.13 PROP-12, 10.5 IAZ-2 and IAZ-5, OQ-110; [issue #617](https://github.com/JustApu/CheckYourAmbulance/issues/617) part A.

Code:
- `cya/inventory/conditions.py` and `cya/inventory/condition_views.py`: the agency's condition values;
- `cya/inventory/incidents.py` and `cya/inventory/incident_views.py`: reporting and resolving incidents;
- `cya/inventory/property.py` and `cya/inventory/assignment.py`: recording an asset's condition;
- migrations `0054_property_conditions_incidents` and `0055_property_condition_incident_rules`.

## Condition values

Each agency has its own list of condition values. Every agency is seeded once with **Good**, **Fair**, **Damaged** and **Unserviceable**, matched by a seed key so seeding never overwrites a rename.

- **Property conditions** (`/inventory/property-conditions/`) adds, renames, reorders, deactivates and reactivates values. It needs **inventory settings** at the agency root (IAZ-2); a refusal is audited as `MANAGE_PROPERTY_CONDITIONS`. It is linked from the Inventory page.
- A value is never deleted. A deactivated value is not offered and cannot be recorded, but the assets and history that name it keep it.
- History shows a value by the name it had when the event was recorded or the incident reported (PROP-12): the seeded name, then the name each of its events left (`conditions.names_at`). An asset's current condition shows the current name.
- Each change is one audited command (`PROPERTY_CONDITION_CREATE`, `PROPERTY_CONDITION_UPDATE`, `PROPERTY_CONDITION_SET_ACTIVE`; audit target `PROPERTY_CONDITION`) with its history event.

## An asset's condition

An asset's condition is one of the agency's active values, or not recorded. It is never free text.

It is recorded by a `CONDITION_CHANGED` event, from:
- the asset page's **Record the condition** form (`PROPERTY_ASSET_CONDITION`);
- a **move**, as the condition on arrival, after the move's own event;
- an **assignment**, as the condition at issue, and a **return**, as the condition on return, each after that command's assignment event.

A returnable quantity has no condition. A retired or written-off asset keeps its last condition.

A create or update form opened before this change still posts the old free-text `condition`. The commands keep it in the request, so a retry of that form replays its first result. A new write refuses it with `CONDITION_FIELD_RETIRED` unless it is empty, so the text is never silently dropped.

## Incidents

An incident reports that an asset, or stock on an open returnable-quantity assignment, was **lost**, **damaged** or, for an asset, **not working**. It names one subject: an asset, or an open assignment. The report can add the condition the reporter saw (assets only).

**Who reports.**
- Staff with **property** at the subject's home (the asset's home location, or the quantity's source location) report on its asset or its open assignment, from the asset page.
- Anyone reports on an open assignment to a recipient record linked to them, from **My property**, with no grant.

**Who resolves.** Only a user with **property** at the subject's home. An incident is resolved once, with one outcome:

| Outcome | The asset becomes | Reason |
|---|---|---|
| Back in service | In service | Optional |
| Out of service | Out of service | Optional |
| Found (a loss only) | In or out of service, as chosen | Optional |
| Retired | Retired | Required |
| Written off | Written off | Required |
| Recorded only | Unchanged | Required |

**Recorded only** is the one outcome for a quantity assignment, a permanently issued asset, and an asset already retired or written off (OQ-110). Retiring and writing off are no longer available from the status form: the status command refuses them (`STATUS_NOT_AVAILABLE`), and the database refuses them from it again.

Reporting and resolving are audited commands (`PROPERTY_INCIDENT_REPORT`, `PROPERTY_INCIDENT_RESOLVE`; audit target `PROPERTY_INCIDENT`). A resolution that changes the asset's status writes the asset's `STATUS_CHANGED` event in the same command, with the resolution's reason.

## Pages

- **Property incidents** (`/inventory/incidents/`): open and resolved incidents the user may see: those whose subject's home grants them property, and their own (reported by them, or about an assignment to them). Others are absent (IAZ-5). It is linked from the Inventory page and My property.
- **Report a problem** (`/inventory/incidents/new/?asset=<id>` or `?assignment=<id>`): linked from the asset page (until the asset is retired or written off) and from each row of My property. A subject the user may not report on reads as not found.
- **An incident** (`/inventory/incidents/<id>/`): the report, its outcome and history, and the resolve form for a user with property at its subject's home. An incident the user may not see reads as not found.

All are readable under view-as and while an agency offboards; their changes are POSTs, refused there.

## Failure behavior

Every command runs under the agency row lock and checks its grants again there. It refuses a stale revision (`STALE_REVISION`) and a second resolution (`INCIDENT_RESOLVED`).

The database repeats the rules that do not depend on grants:
- every reference stays in the agency;
- condition values follow the same rules as disposition reasons: inserted only by their command or as an exact seeded default, changed only to their latest event, never deleted;
- an asset's condition changes only by its `CONDITION_CHANGED` event, from one of the four commands above, to another active value, and never on a retired or written-off asset;
- an incident is inserted only while its report command runs, by that command's actor at its instant, open and at revision 1, for an asset that is not retired or written off and an assignment that is still open;
- the report never changes; the incident is resolved once, to its `RESOLVED` event, with the outcome rules above;
- the status command never retires or writes off, and a resolution changes the asset's status only to its outcome's;
- history is append-only, and incidents and condition values are never deleted.

Refusal codes: `INVALID_SUBJECT`, `INVALID_KIND`, `INVALID_DESCRIPTION`, `DESCRIPTION_REQUIRED`, `INVALID_CONDITION`, `ASSET_NOT_FOUND`, `ASSIGNMENT_NOT_FOUND`, `ASSIGNMENT_RETURNED`, `ASSET_CLOSED`, `INCIDENT_NOT_FOUND`, `INCIDENT_RESOLVED`, `INVALID_OUTCOME`, `INVALID_REASON`, `REASON_REQUIRED`, `INVALID_RECOVERED_STATUS`, `RECOVERY_NEEDS_LOSS`, `OUTCOME_NOT_ALLOWED`, `STALE_REVISION`, `NO_CHANGE`.

## Not here yet

- Attaching photos and documents to an incident: issue #617 part B.
