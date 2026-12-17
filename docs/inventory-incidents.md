# Property conditions and incidents

SPEC 10.13 PROP-12, 10.5 IAZ-2 and IAZ-5, OQ-110; [issue #617](https://github.com/JustApu/CheckYourAmbulance/issues/617) parts A, B1 and B2.

Code:
- `cya/inventory/conditions.py` and `cya/inventory/condition_views.py`: the agency's condition values;
- `cya/inventory/incidents.py` and `cya/inventory/incident_views.py`: reporting and resolving incidents;
- `cya/inventory/property.py` and `cya/inventory/assignment.py`: recording an asset's condition;
- migrations `0054_property_conditions_incidents` and `0055_property_condition_incident_rules`;
- `cya/inventory/incident_files.py`, `cya/inventory/incident_file_views.py` and `cya/inventory/incident_file_lifecycle.py`: an incident's files, with migrations `0056_property_incident_files`, `0057_property_incident_file_rules` and `cya_deficiencies` `0011_stored_file_documents`.
- `cya/inventory/incident_file_purge.py`: replaying a purge after a restore, with migrations `0058_property_incident_file_purge`, `cya_deficiencies` `0012_incident_file_purge_outbox` and `cya_routing` `0008_routing_purge_owner`.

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

## Files

An open incident takes photos and PDF documents (SPEC PHO-10), from the incident page.

**Who.** Those who may view the asset's property record: a user with **property** at the subject's home, and the holder of the incident's assignment. A reporter who is neither sees no files. The uploader, or a user with property at the subject's home, removes a file, with a reason. An uploader who can still see the incident but no longer its files sees only their own files, each with a remove form and no link.

**What is kept.**
- A photo (JPEG, PNG or HEIC) is scanned and processed as a deficiency photo is (PHO-3, PHO-4): metadata stripped, re-encoded as JPEG, at most 2048 pixels on its longest edge.
- A document is a PDF, recognized by its `%PDF-` signature, not its name or declared type. It is scanned the same way, failing closed, and kept unaltered.
- Each file is at most 20 MB. An incident holds at most ten files that are not removed; removing one frees a place.
- A removed file keeps its record, its stored file and its archive copy. The page lists who removed it, when and why.

**Serving.** A photo is shown inline or downloaded. A PDF is always downloaded, never shown in the browser. Every response sends `nosniff` and a sandboxing content security policy. A file outside the user's audience reads as not found; a removed file answers `410`.

**View-as and offboarding.** Under view-as the page lists only who added each file and when, with no links, and the file route refuses (`403`). While an agency offboards, its Administrators can still download a file whose server copy is kept. A file read only from the archive is refused then (`503`), with no call to the archive, because offboarding refuses outbound calls and file writes (TEN-14). Adding and removing are POSTs, refused in both.

**Copies.** The archive job copies each file from upload, as for deficiency photos, under an object name ending `.jpg` or `.pdf`. The server copy is kept while the incident is open and for 30 days after it is resolved; then the retention command removes it (`PROPERTY_INCIDENT_FILE_SERVER_COPY_REMOVE`, a `SERVER_COPY_REMOVED` event). `prune_closed_deficiency_photo_copies` runs this as well. After that the file is read from the archive. The archive and retention commands are core housekeeping (TEN-7): they run whatever modules the agency has, so an Inventory-only agency's files are archived and a copy is still removed on schedule after the agency ends Inventory.

**Purging** (PHO-7, PHO-10). An Administrator can purge a removed file, with a reason, from the incident page; it can't be undone, and a file is purged once. The purge is not offered under view-as and is refused there (`403`). It uses the deficiency photo purge pipeline (FS-6), whose outbox row now names exactly one owner, a deficiency photo or an incident file:
- the purge command writes the file's `PURGE` event, the stored file's `PURGED` event and an outbox row in one transaction;
- `export_deficiency_photo_purges`, `record_deficiency_photo_purges` and `acknowledge_deficiency_photo_purges` carry it to a routing marker (`RoutingPhotoPurge`, with `owner_kind` `PROPERTY_INCIDENT_FILE` and `file_kind` `JPEG` or `PDF`) and back as a delivery;
- the purge cleanup then deletes the server copy, and the operator deletes the archive object (`delete_deficiency_photo_archive_copy`, which uses the marker's file kind to name the `.jpg` or `.pdf` object).

The page lists who purged the file, when and why. The routing audit action is `PROPERTY_INCIDENT_FILE_PURGE`; the operator's archive deletion is `PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE` (or `_RETRY`), with the owner kind, the incident file's id and the file kind in its snapshot. Spool records keep the owner's id in `photo_id`; a record written before this change has no owner fields and reads as a deficiency photo's JPEG.

**After a restore** (FS-8). The routing marker survives a restore of the agency database. Before users return, `apply_deficiency_photo_purges_before_restore_release` replays each incident file's marker as the service `worker.photo_purge_restore`, with no user:
- an outbox row already present is checked against the marker and confirmed delivered;
- a file the restored database shows as removed gets the purge, the `PURGED` event, an outbox row naming the original requester and source operation, and its delivery;
- a file it still shows as current is first marked removed by the same service;
- when it holds no such file (the backup predates the upload), any restored local copy is deleted and nothing is recorded.

Then `restore_open_deficiency_photo_copies` fetches from the archive the missing or damaged server copies of files on open incidents and on incidents resolved within the last 30 days (`PROPERTY_INCIDENT_FILE_SERVER_COPY_RESTORE`, a `SERVER_COPY_RESTORED` event), under the incident's row lock. A purged file, or one whose copy the retention command removed, is never fetched. Its timer runs through `for_agencies`, which skips a fenced agency, so copies come back only after the agency command has replayed every purge and the operator has released the fence. Each run reads a bounded page and keeps its own cursor in the restore state folder, beside the deficiency photo job's, so repeated runs reach every file.

The purge cleanup, the late archive cleanup, the purge replay and the copy restore are core housekeeping too (TEN-7): they run whatever modules the agency has now, so the replay finishes and the fence can come down after an agency ends Inventory. The user's add, remove and purge commands stay Inventory commands. The deficiency photo retention, copy restore and purge replay commands are marked core the same way (amendment 17.0.0), so they run after an agency ends Ambulance checks.

Adding, removing and purging are audited commands (`PROPERTY_INCIDENT_FILE_ADD`, `PROPERTY_INCIDENT_FILE_REMOVE`, `PROPERTY_INCIDENT_FILE_PURGE`; audit target `PROPERTY_INCIDENT_FILE`, and `STORED_FILE` for a replayed purge). The database admits a file only from its add command, to an open incident with fewer than ten files, as the stored file that command wrote, next in sequence; a removal only from its remove command, once; a purge only from its purge command, after the removal. A removal or purge is a user's, or the restore service's with no user. An outbox row and its delivery are admitted only from their owner's purge command. All these tables are append-only.

Refusal codes: `INVALID_FILE`, `INCIDENT_NOT_FOUND`, `INCIDENT_RESOLVED`, `FILE_LIMIT_REACHED`, `FILE_NOT_FOUND`, `FILE_REMOVED`, `FILE_NOT_REMOVED`, `FILE_PURGED`, `REASON_REQUIRED`, `REASON_TOO_LONG`.
