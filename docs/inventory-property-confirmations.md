# Property acknowledgment and possession verification

SPEC 10.13 PROP-7 and PROP-8, 10.5 IAZ-2 and IAZ-5, INVM-5, OQ-99; [issue #614](https://github.com/JustApu/CheckYourAmbulance/issues/614). Assignments themselves are in [property assignments](inventory-assignments.md).

Code:
- `cya/inventory/confirmations.py`: policies, commands, state and the job;
- `cya/inventory/confirmation_views.py`: the policy page, and what My property and the assignment page show;
- `request_property_confirmations`: the job's command;
- migrations `0007_property_confirmations` and `0008_property_confirmation_rules`.

## The two needs

| | Acknowledgment | Possession verification |
|---|---|---|
| The recipient says | "I received this property" | "I still have this property" |
| Asked for | Once, when the property is assigned | Every period while the property is outstanding |
| Permanent issue | Included | Left out: it is not outstanding (PROP-6) |
| Setting a policy | Applies to assignments made afterwards | Applies to open assignments too; the first period runs from when the policy was set or the property was assigned, whichever is later |
| One assignment | Staff may require it or exempt it, with a reason | Follows the policy |

Only an assignment to a recipient is confirmed, an asset or a returnable quantity. Nothing here changes an assignment, custody, a status or the ledger: property waiting for acknowledgment is still assigned.

## Policies

`set_policy` (`PROPERTY_CONFIRMATION_POLICY_SET`) needs *inventory settings* at the agency root. A policy belongs to a category (its exact text) or a returnable or individually tracked item. An item's policy wins over its category's; *no policy* on an item falls back to its category's. Each change is a new version with the scope's next revision.

A policy has the days to answer (1 to 365; the page suggests 7, OQ-99) and the days between reminders (1 to 365; the page suggests 3). Possession verification also has its period: 1 to 365 days, weeks or months. The days to answer must be shorter than the period (`DEADLINE_AFTER_NEXT`; a month counts as 28 days). Months keep the day of the month, or take the last day of a shorter month.

## Requests

Each need has its own append-only history per assignment, `property_acknowledgment` and `possession_verification`:

| Step | Written by | Meaning |
|---|---|---|
| `REQUESTED` | The assign command, `set_acknowledgment`, or the job | Asks, and keeps the due date, reminder interval and policy version in force then. Changing the policy does not change an open request. |
| `REMINDED` | The job | A reminder, each interval after the last notice, until it is confirmed or closed |
| `MISSED` | The job | The due date passed. The request stays open. |
| `CONFIRMED` | `confirm` | A late confirmation follows the missed one, and both are kept |
| `CLOSED` | The return or permanent issue of the property (only possession verification for a permanent issue), or the job when a possession policy was removed | No longer needed. A request whose policy was removed is closed, not recorded as missed, even if its deadline has passed when the job runs. |
| `EXEMPTED` | `set_acknowledgment` | Staff exempted this assignment, with a reason |

If a possession request is still unanswered when the next period begins, a new request replaces it; the missed one stays in the history and can no longer be confirmed.

## Who confirms

- **A recipient linked to a user account** confirms their own property on My property, or on the assignment page if they may open it. They need no grant. Nobody can confirm for them (`THEIR_ACCOUNT_CONFIRMS`).
- **For any other recipient**, staff with property at the asset's home, or at the quantity's source, record it with the date it was confirmed and written evidence. The date cannot be in the future, or before the request; for an acknowledgment it can go back to the day the property was assigned.

A linked user whose account is inactive cannot sign in, so their request stays open and is recorded as missed (PROP-8: they keep the obligation). Whether staff should be able to answer for them is an open question for the owner on issue #614.

`set_acknowledgment` (`PROPERTY_ACKNOWLEDGMENT_SET`) needs the same property grant. An assignment that was already confirmed can be neither required nor exempted (`ALREADY_CONFIRMED`).

## The job

`request_property_confirmations` runs hourly (`deploy/rocky9/cya-property-confirmations.timer`, at 35 minutes past) through `for_agencies`, only for agencies with Inventory. Dates are in the agency's time zone. For each open assignment and need it writes at most one step per pass, each as its own audited worker command (`PROPERTY_CONFIRMATION_JOB`), with its notices in the same transaction. A pass writes at most `--limit` steps (50); the rest wait for the next.

- It is **idempotent**: what is due is read from the history, so a repeated or interrupted run neither repeats nor loses a step.
- A step is written only if the history, and for possession verification the policy, is still what the pass read, under the lock every property command takes. If someone confirmed meanwhile, the step is counted as `skipped`.
- One assignment's failure is logged and counted as an error and the others still run; the command then exits with an error, and the step is tried again on the next pass.
- After a long gap it opens one possession request, not one per missed period.
- **Inventory switched off and on again (INVM-5):** nothing is created for the time it was off. A deadline that passed meanwhile is recorded as missed without a notice, reminders count from the day it came back, and a possession period that ended meanwhile is skipped.

It has no `--dry-run`. It changes no assignment, stock or custody.

## Notices

Three events, in [inventory notifications](inventory-notifications.md#events): requested, reminder and missed. The recipient's linked user gets them (`ASSIGNEE`). Staff with property at the location get a request or reminder only when the recipient has no active account to answer with, and every missed deadline.

## Pages

- **My property** (`/inventory/my-property/`) shows a button for each open request of the signed-in user's property.
- **An assignment** (`/inventory/assignments/<assignment id>/`) shows both histories, with forms to record a confirmation and to require or exempt acknowledgment.
- **Property confirmations** (`/inventory/confirmation-policies/`) sets the policies; it is linked from the Inventory page. A refusal is audited as `MANAGE_PROPERTY_CONFIRMATIONS`.

All are readable under view-as and while an agency offboards. Their changes are POSTs, refused there.

## What the database enforces

- Policy versions and steps are never changed or deleted.
- A policy version comes from its command and is its scope's next revision.
- A step comes from a running command of the matching type whose response names the assignment; a job step comes from the job's service identity.
- Steps are numbered in order and follow the table above: for example, nothing is confirmed without an open request, and a missed deadline is recorded once per request.
- Every reference stays in the agency.

Both migrations reverse exactly, and refuse to while any of the three tables holds rows.

## Refusal codes

`INVALID_NEED`, `INVALID_POLICY`, `INVALID_RESPOND_DAYS`, `INVALID_REMINDER_DAYS`, `INVALID_INTERVAL`, `DEADLINE_AFTER_NEXT`, `INVALID_SCOPE`, `INVALID_CATEGORY`, `INVALID_REVISION`, `ITEM_NOT_FOUND`, `ITEM_NOT_ASSIGNABLE`, `STALE_REVISION`, `NO_CHANGE`, `ASSIGNMENT_NOT_FOUND`, `ASSIGNMENT_RETURNED`, `NOT_A_RECIPIENT`, `REQUEST_NOT_FOUND`, `REQUEST_CLOSED`, `ALREADY_CONFIRMED`, `THEIR_ACCOUNT_CONFIRMS`, `EVIDENCE_REQUIRED`, `EVIDENCE_NOT_ALLOWED`, `INVALID_CONFIRMED_ON`, `REASON_REQUIRED`.
