# Inventory notifications and digests

SPEC IRP-1, IAZ-5, NOT-1, NOT-4 to NOT-6; [issue #602](https://github.com/JustApu/CheckYourAmbulance/issues/602). Code: `cya/inventory/notices.py` (who gets each event), `cya/inventory/condition_notices.py` and the `notify_inventory_conditions` command (the condition job), `cya/notifications/recipients.py` and `commands.py` (named recipients, frequency), `enqueue.py` (held emails), `digests.py` and the `send_inventory_digests` command (the digest job), and `views.py` (the My notifications page). The general mechanism is in [notifications](notifications.md).

## Events

All twenty-one belong to the Inventory module. An agency without Inventory writes none of them (its inventory commands are refused), and while it lacks the module the existing ones are neither listed nor delivered.

| Event | Fired by | Read check (IAZ-5) | Deep link | Default permission |
|---|---|---|---|---|
| `inventory.discrepancy_opened` | Any command that opens a discrepancy, transfer shortfalls included | View stock at its location | The discrepancy | adjust |
| `inventory.discrepancy_assigned` | Assigning (not unassigning) a discrepancy | View stock at its location | The discrepancy | adjust |
| `inventory.count_opened` | Opening a count session | `counts.may_view` (view stock at the scope location) | The count | manage stock |
| `inventory.count_awaiting_review` | Finishing a count, or a spot count, with a line that differs | `counts.may_view` | The count | manage stock |
| `inventory.hold_placed` | Placing a hold (one notice per placement) | `holds.may_view` for any hold of the placement | The first hold it may see | manage stock |
| `inventory.hold_released` | Releasing a hold | `holds.may_view` | The hold | manage stock |
| `inventory.transfer_dispatched` | Dispatching a two-stage transfer | `transfers.may_view`, else `transfers.may_receive` | The transfer, else its incoming delivery | manage stock |
| `inventory.transfer_received_short` | Closing an in-transit transfer with a shortfall | `transfers.may_view`, else the shortfall's discrepancy | The transfer, else the discrepancy | manage stock |
| `inventory.asset_assigned` | Assigning an asset or a quantity | Property at the asset's home or the quantity's source, else the assignee's own | The assignment, else My property | property |
| `inventory.assignment_returned` | Returning an assignment | As above | As above | property |
| `inventory.incident_reported` | Reporting a property incident | `incidents.may_view` | The incident | property |
| `inventory.incident_resolved` | Resolving a property incident | `incidents.may_view` | The incident | property |
| `inventory.stock_below_minimum`, `inventory.stock_above_maximum` | The condition job: a threshold's usable stock crossed its minimum or maximum | View stock at the threshold's location, or at the agency root for an agency threshold | The threshold | manage stock |
| `inventory.expiry_warning`, `inventory.stock_expired` | The condition job: a stock group entered a warning interval, or expired | View stock at its location | The stock list, at that location and item | manage stock |
| `inventory.property_audit_due`, `inventory.property_audit_overdue` | The condition job: an active audit schedule reached, or passed, its due date | Property at the schedule's scope home (`property_audits.may_view`) | The audit schedules | property |
| `inventory.property_confirmation_requested`, `inventory.property_confirmation_reminder`, `inventory.property_confirmation_missed` | Property to acknowledge or verify was asked for, is still unanswered, or passed its deadline ([property confirmations](inventory-property-confirmations.md)) | Property at the asset's home or the quantity's source, else the assignee's own | The assignment, else My property | property |

A count awaits review while any of its current lines differs from the ledger balance of its stock group when it was counted (zero for stock that had no group). The condition job sends the same event when a count that was already reconciled needs review again.

Payloads carry identifiers, kinds and counts only (for example `discrepancy_id`, `kind`, `location_id`, `difference_count`, `hold_count`, `short_count`): never descriptions, names, lot numbers or quantities on hand. Each notice's source is the history row of the event (`inventory_discrepancy_event`, `inventory_count_event`, `stock_hold_event`, `inventory_transfer_event`, `property_assignment_event`, `property_incident_event`, `property_acknowledgment`, `possession_verification`). A condition alert has no history row: its source type is `inventory_condition_alert`, its id is the receipt of the job's command, and its payload names the subject its read check uses.

## Who gets an event

1. **Candidates.** The event's recipient kinds are on by default and an Administrator may switch them off per event, as for every event. Inventory events have the kind `LOCATION_PERMISSION`: the agency's active users who hold the event's default permission at its location, read from live grants (`effective_access`). The three property confirmation events also have `ASSIGNEE`, the recipient's linked user; for a request or reminder `LOCATION_PERMISSION` then applies only when that user is missing or inactive. The location is the discrepancy's, the count's scope, the hold's (the held stock group's location for a quantity hold, the agency root for an agency hold), the transfer's destination, or the asset's home or quantity's source. For a condition alert it is the threshold's or the stock group's location, the audit scope's home, or the count's scope; the agency root where a threshold or audit scope has none.
2. **Named recipients.** An Administrator may add built-in roles, custom roles and users to any inventory event (below).
3. **Visibility.** Every candidate must pass the event's read check. Each gets the deep link of the first audience they belong to; anyone in none gets nothing, whoever named them. The two transfer events have two audiences each, so a destination receiver who cannot see the source end gets the incoming-delivery page (which shows what OQ-108 allows) and never the full transfer.
4. **Once each, never the actor.** A user reached several ways gets one notice per channel. The person who caused the event gets none.

Preferences and mandatory policy then apply as for every event: an optional pair a user switched off writes nothing for them; a mandatory pair always writes.

## Conditions

Some events have no command to report them: usable stock falls below a minimum when a lot expires, an audit comes due at midnight. `notify_inventory_conditions` runs hourly (`deploy/rocky9/cya-notify-inventory-conditions.timer`, at 20 minutes past) through `for_agencies`, only for agencies with Inventory, reads the current state of each condition and alerts the ones that have **begun**.

| Condition | One per | Begins when |
|---|---|---|
| `STOCK_BELOW_MINIMUM`, `STOCK_ABOVE_MAXIMUM` | Threshold | The threshold's status (`thresholds.Book`, usable stock only) is below its minimum or above its maximum. Below target sends nothing. |
| `EXPIRY_WARNING` | Stock group and interval | The stock is within one of the item's, or else Inventory's, warning intervals: stock crossing into 30 days and later into 7 is alerted twice |
| `STOCK_EXPIRED` | Stock group | Its expiration date has passed |
| `PROPERTY_AUDIT_DUE`, `PROPERTY_AUDIT_OVERDUE` | Schedule and due date | The due date is today, or has passed, in the agency's time zone |
| `COUNT_REVIEW` | Reconciled count | A backdated posting changed what a reconciled line was expected to find (CNT-4); sent as `inventory.count_awaiting_review` |

Expiry covers stock on hand in ordinary locations; quarantined and in-transit stock is left out.

`inventory_alert_state` keeps one row per condition, `ACTIVE` while it is in force:

- **Begins** (no row, or `INACTIVE`): the row becomes `ACTIVE` and the notices are written, together, in one audited worker command (`INVENTORY_CONDITION_ALERT`). If it fails, neither is kept and the next pass tries again.
- **Lasts:** nothing is sent. If what it covers changes (other lines of a count need review), only the row's fingerprint is updated.
- **Ends:** the row becomes `INACTIVE`, silently. The condition alerts again if it returns.

An alert counts as given even when nobody may see it or everyone switched it off, as for every other inventory event; someone who gains access later is not told about conditions that began before.

One pass sends at most `--limit` alerts (50) per agency and leaves the rest for the next, so the first pass after installation works through an agency's existing conditions 50 an hour. Its output line counts them as `waiting`. A group of conditions that cannot be read (for example, more thresholds than `MAX_THRESHOLDS`) keeps its states, the other groups still run, and the command exits with an error.

**Inventory off and on again (INVM-5).** While an agency lacks Inventory the job skips it. The first pass after it subscribes again records everything then in force as `ACTIVE` without alerting, once per group of conditions. A condition that begins between subscribing and that pass, at most about an hour, is therefore recorded and not alerted; it shows on its page as always.

## Named recipients

Table `notification_recipient_target`: organization, event type, kind (`ROLE`, `CUSTOM_ROLE` or `USER`), exactly one reference matching the kind, and `enabled`. Only events marked `"targets": true` in `default_recipients.json` accept them, which today is the inventory events.

- `GET /api/v1/notification-recipient-targets` (Administrator) lists each visible inventory event with its targets; each target shows `kind`, `reference`, `name` and `active`.
- `POST` with `{operation_id, event_type, kind, reference, enabled}` adds (`true`) or removes (`false`) one target (`set_recipient_target`, audited as `NOTIFICATION_RECIPIENT_TARGET_SET`, permission `configure_notifications`). A new target must name a built-in role, an active custom role or an active user of the agency (`404 NOT_FOUND` otherwise); an event without targets, an unknown role or more than 50 targets is `400`. Repeating a change returns `NO_CHANGE`.
- Removing switches the row off: the runtime database account deletes nothing.
- A user who became inactive, or a custom role that was retired, names nobody but stays listed with `active: false` until removed.

## Email frequency and digests

A preference for an inventory event's **email** may carry `frequency`: `IMMEDIATE` (the default), `DAILY` or `WEEKLY`. Any other event or channel is `400 INVALID_FREQUENCY`. Omitted on a change, the stored frequency is kept; a new preference starts `IMMEDIATE`. A mandatory pair may change its frequency but not be switched off. In-app notices are always immediate.

When an email is written for a daily or weekly recipient, its outbox row gets `digest_due_at`: the next 07:00 in the agency's time zone (daily) or the next Monday at 07:00 (weekly). The frequency in force then decides; a later change affects only later emails. Immediate delivery (`deliver_notifications`) skips held rows and does not count them as pending.

`send_inventory_digests` runs hourly (`deploy/rocky9/cya-notify-inventory-digests.timer`) through `for_agencies` as a shared core job. It processes visible events from every module the agency currently has, including Inventory and Vehicle maintenance. For each recipient and due time it takes the held rows that are due and not yet resolved, and looks at each again:

- the recipient switched that optional email off since: `GAVE_UP` with `PREFERENCE_DISABLED` (never for a row or pair that is mandatory);
- the recipient may no longer see the event (the read check runs again from the row's source): `GAVE_UP` with `NOT_VISIBLE`.

The rest go out as one email with a fixed subject and a link to the recipient's My notifications
page. Events may include explicitly declared details. Otherwise, the digest gives event counts.
Only allowlisted digest fields are rendered, never arbitrary payload text. Maintenance due alerts
name the vehicle, rule and state, and never include costs. Each row gets its delivery event through
the delivery worker's own command, so attempts, job keys and the database's attribution checks
match immediate delivery. A failed send is retried by the next run until the attempts run out. A
rerun finds the rows resolved and sends nothing. `NOT_VISIBLE` and `PREFERENCE_DISABLED` are not
failures. They are not listed in failed notifications and cannot be sent again.

## My notifications

`/notifications/` (any role holder) lists the user's newest in-app notifications with their links, and one form per visible event and channel with the user's switch and, for an inventory email, its frequency. Each save goes through `set_preference`. Mandatory pairs show as required. Under view-as the page is readable and every save is refused.

## Migration

`cya_notifications.0003_inventory_notifications` adds `notification_pref.frequency` (CHECK: a known value, and anything but `IMMEDIATE` only on `EMAIL`), `notification_outbox.digest_due_at` (CHECK: email only), the two new delivery error codes, the `LOCATION_PERMISSION` recipient kind, and the target table with same-agency foreign keys to `user` and `custom_role`. It reverses exactly; its last operation refuses to reverse while any target, digest frequency, held email, new delivery code or `LOCATION_PERMISSION` rule exists.

`cya_inventory.0005_inventory_alert_state` and `0006_inventory_alert_state_rules` add `inventory_alert_state`. Triggers let only the running `INVENTORY_CONDITION_ALERT` command insert or change a row, one revision at a time, and refuse deletes. They reverse exactly, and refuse to while the table holds rows.
