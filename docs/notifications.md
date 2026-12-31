# Notifications: outbox, in-app inbox and email delivery

The outbox, inbox and delivery mechanism (`SPEC.md` §13, NOT-1, NOT-4, NOT-5, AC-28), and since
[issue #14](https://github.com/JustApu/CheckYourAmbulance/issues/14) the minimal notification set that the lifecycle and status commands emit
([below](#which-events-notify-and-whom)). Which events are mandatory, escalation timings and email
safety rules stay open (OQ-20): no event is mandatory and there is no escalation beyond the single
overdue notice until the owner decides.

## Tables (`docs/data-model-contracts.md`)

| Table | Kind | Purpose |
|---|---|---|
| `notification_outbox` | A | One row per source event, channel (`IN_APP`, `EMAIL`) and recipient; written in the causing command's transaction. |
| `notification_delivery_event` | A | One row per email attempt: outcome `SENT`, `RETRY` or `GAVE_UP` and a fixed safe `error_code`. |
| `notification_requeue` | A | An Administrator sent a given-up email again, after its `GAVE_UP` attempt (issue #224). |
| `notification_read` | A | The recipient marked an in-app item read; at most one per item. |
| `notification_pref` | M | A user's optional on/off switch per event type and channel. |
| `notification_policy` | M | Administrator policy: which event/channel pairs are mandatory. |
| `notification_recipient_rule` | M | Administrator override of one default recipient row (issue #14). |

All append-only tables have database triggers: no update or delete, and each insert must match
its command receipt. Delivery attempts must come from a worker receipt; read marks from the
recipient's own receipt. Foreign keys are organization-pair keys.

## Enqueueing (for the issues that feed the outbox)

Call `cya.notifications.enqueue.enqueue(receipt, ...)` from the command's `Plan.apply`. It
requires the command's transaction, so the intent commits or rolls back with the event, and a
replayed command (which never reaches `apply`) enqueues nothing. Arguments: the typed source
event (`source_event_type`, `source_event_id`), `event_type`, `template_key`, a minimal `payload`,
a same-site `deep_link`, recipients by `roles` and/or `user_ids`, optional `exclude_user_ids`
(usually the actor) and `channels`. Recipients are merged and de-duplicated; only active users of
the organization qualify; an unknown or foreign user rejects the whole command. Every active user is considered when
resolving a role; more than 500 distinct recipients rejects the command (`400`) rather than
silently dropping anyone.

A recipient who switched off an event type and channel receives nothing there, unless the
administrator made that pair mandatory: mandatory policy wins at enqueue even over a stale
off-switch, and a user cannot set an off-switch for a mandatory pair (`409 MANDATORY_EVENT`).

Payloads are bounded (12 keys, short strings, integers, booleans) and are for the in-app item.
They must hold identifiers and short labels only, never patient data or free text from a record.

## Which events notify, and whom

SPEC NOT-3's minimal configurable set, plus the correction and chain-invalidation notices. Each
notification is written by the command that causes it, in its transaction, through
`cya.notifications.recipients.notify`. The default recipients are documented data in
`cya/notifications/default_recipients.json`, approved by the owner on 2026-10-27 and 2026-11-01:

| Event type | Caused by | Default recipients |
|---|---|---|
| `deficiency.assigned` | `ASSIGNED` (assign or reassign) | the new assignee |
| `deficiency.reopened_verification_added` | `VERIFICATION_ADDED` | the **current** assignee only (SPEC §8.7, AC-17) |
| `deficiency.reopened_verification_invalidated` | `VERIFICATION_REOPENED` (INV-4) | the assignee and all supervisors |
| `deficiency.reopened_by_administrator` | `ADMINISTRATOR_REOPENED` | the assignee and the reporter |
| `deficiency.reopened_reported_in_error` | `REOPENED` (INV-7 chain invalidation) | all supervisors |
| `deficiency.correction_notice` | `CORRECTION_NOTICE` (COR-4) | all supervisors |
| `deficiency.extension_requested` | `EXTENSION_REQUESTED` | all supervisors |
| `deficiency.extension_decided` | `EXTENSION_DECIDED` | the requester and the assignee |
| `deficiency.deadline_overdue` | the overdue job ([below](#overdue-deadlines)) | the assignee and all supervisors |
| `deficiency.administrator_closed` | `ADMINISTRATOR_CLOSED` | the assignee and the reporter |
| `check.supervisor_completion_voided` | chain invalidation voiding a supervisor completion | all supervisors |
| `vehicle.status_changed` | a status set directly or by an approved request | all supervisors and administrators |
| `vehicle.status_change_requested` | a crew status-change request | all supervisors |
| `vehicle.status_request_decided` | the decision on a request | the requester |
| `session.reopened` | a session reopened | the other recorded participants |
| `deficiency.reported` | `REPORTED`, a new problem (issue #202) | the vehicle's current crew and all supervisors |
| `vehicle.check_due` | the check-due job ([below](#checks-coming-due)) | the vehicle's current crew |
| `vehicle.expiration_warning` | the expiration warning job ([below](#expiration-warnings)) | the vehicle's current crew and all supervisors |
| `vehicle_assignment.changed` | someone else assigned, moved, extended or ended a person's vehicle assignment, including by deactivating the vehicle | the person |
| `vehicle_assignment.moved_off` | a person moved from one vehicle to another | nobody by default; the crew left on the vehicle they left can be switched on |
| `equipment_problem.reported` | `REPORTED`, a new problem about an asset (issue #836) | everyone who manages checks of equipment |
| `equipment_problem.assigned` | `ASSIGNED` on an asset's problem | the new assignee |
| `equipment_problem.extension_requested` | `EXTENSION_REQUESTED` on an asset's problem | everyone who manages checks of equipment |
| `equipment_problem.extension_decided` | `EXTENSION_DECIDED` on an asset's problem | the requester and the assignee |
| `equipment_problem.deadline_overdue` | the overdue job, for an asset's problem | the assignee and everyone who manages checks of equipment |
| `equipment_problem.administrator_closed` | `ADMINISTRATOR_CLOSED` on an asset's problem | the assignee and the reporter |
| `equipment_problem.reopened_by_administrator` | `ADMINISTRATOR_REOPENED` on an asset's problem | the assignee and the reporter |
| `equipment_asset.status_changed` | an asset put out of service or back in service in Equipment maintenance (NOT-9, issue #841) | everyone who manages checks of equipment, and administrators who may see them |

The `equipment_problem.*` and `equipment_asset.*` events belong to Equipment maintenance, so an agency gets them without
Vehicle checks; the `deficiency.*` events stay with Vehicle checks and are only about vehicles. For
an asset's problem "supervisors" are the holders of *manage checks*, and "administrators" are the
Administrators who may see it (SPEC MAZ-6). Someone who may no longer see the problem
is not told, and no longer sees an earlier notice of it. No crew is told of a report, because an
asset has none.

| `seal_audit.selected` | an audit program selected a kit or cabinet for a full-content audit ([below](#kit-and-cabinet-audits)) | the vehicle's current crew and all supervisors (administrators can be switched on) |
| `seal_audit.fulfilled` | a full inspection and reseal fulfilled an audit that an audit program selected | all supervisors (the crew and administrators can be switched on) |

Recipient kinds: `ASSIGNEE` (the deficiency's assignee after the event), `REPORTER`, `REQUESTER`
(of the extension or status request), `PARTICIPANTS` (of the session), `SUPERVISORS` and
`ADMINISTRATORS` (every active holder of that role), `PERSON` (the person whose vehicle assignment
changed) and `VEHICLE_CREW` (the active people assigned to the vehicle when the event is recorded,
SPEC 15.4 ASG-7; for a move, the vehicle left). Each event lists the kinds it can name. The
reopened-problem events can also name the vehicle's crew; it is off by default. The crew-notice
defaults are the owner's decisions of 2026-11-18 on [issue #202](https://github.com/JustApu/CheckYourAmbulance/issues/202).

- **Never the actor.** The person whose action caused the event is not told about it, so assigning
  yourself or reopening your own solo session notifies nobody.
- **Inactive people are skipped.** A named person who is no longer an active user of the
  organization receives nothing and the command still succeeds; roles resolve to active users.
- **De-duplicated.** One notification per recipient and channel for each source event, even when a
  person is both requester and assignee.
- **Both channels.** In-app and email, subject to each user's optional switches and the mandatory
  policy (above). Email carries a fixed sentence and a deep link only (NOT-4).
- **Payload.** Identifiers and codes only: the deficiency, vehicle, session or obligation id, the
  event and status codes and, for decisions, the decision. Never free text from a record.
- **Not notified.** Every other event, including empty-scope closure, scope expansion, a failed
  verification, dependency and progress updates and the acknowledgement itself. Each is a
  configuration addition when the owner wants it.

**Failure.** Resolving recipients or writing the outbox happens inside the causing command, so a
failure there rolls the whole command back (nothing is saved and the caller sees the error; a retry
with the same operation id is safe). Delivery happens after commit: an email that fails is retried
or given up as described below, and never undoes the command (NOT-5).

### Administering recipients

`GET /api/v1/notification-recipients` (administrator) lists every event with its available kinds,
the default, this organization's overrides and the effective recipients. `POST` with
`{operation_id, event_type, recipient, enabled}` turns one kind on or off for one event, overriding
the default (`set_recipient_rule`, audited as `NOTIFICATION_RECIPIENT_SET`, permission
`configure_schedules_thresholds_notifications`). An unknown event is `404`; a kind the event cannot
name, a non-boolean `enabled` or an unknown field is `400`. A replay returns the stored answer.

Inventory events add named roles, custom roles and users as recipients, a visibility check every
recipient must pass, and daily or weekly email digests: see
[inventory notifications](inventory-notifications.md) (issue #602).

### Overdue deadlines

An overdue deadline has no event, so `manage.py notify_overdue` runs a bounded pass per active
organization (cron or a timer, like `deliver_notifications`; `--limit`, default 50 notices). The
passes for vehicles' and for assets' problems are separate: each runs for an agency that has its
module, with that module's resume time and its own limit (issue #836). A retired or written-off asset's problem is skipped. A
deficiency still being worked whose governing deadline (SPEC DEF-5) has passed is notified **once
per governing deadline**: a later deadline revision or extension decision that also passes is a new
notice. While an escalation acknowledgement is active (SPEC §8.4) the notice is suppressed; a later
pass sends it once the acknowledgement has expired, if the deficiency is still overdue.

Each notice is a worker command (service `worker.deficiency_overdue`, command
`DEFICIENCY_OVERDUE_NOTICE`, job key `["<deficiency id>","<governing event id>"]`) whose operation id
is derived from the key, so a repeat or a second worker replays without writing. It locks the
deficiency and checks again; one that stopped being overdue or was acknowledged meanwhile is
skipped without a receipt. One deficiency's failure is logged and counted and never blocks the
others. Candidates are chosen by the governing deadline itself (the newest event carrying a
deadline), not the stored base deadline, so an extended deficiency is not a candidate until its new
date passes. The pass pages through them oldest governing deadline first, 200 per query, and
recognizes those already notified with one receipt query per page; neither they nor suppressed
ones count toward the limit, so a backlog cannot keep a newly overdue deficiency from being reached.

### Checks coming due

A check coming due has no event, so `manage.py notify_check_due` runs a bounded pass per active
organization (cron or a timer, like `notify_overdue`; `--limit`, default 50 notices). It finds
selected routine obligations whose window opened within the last two hours and whose grace has not
passed, on active vehicles, and sends **one notice per vehicle per due instant** with the number of
checks (owner, 2026-11-18). By default it goes to the vehicle's current crew when the notice is
written. A vehicle out of service at the due instant is skipped, because those obligations are
exempt. A window opened more than two hours ago is not announced, so a job that was down sends
nothing stale. A vehicle with nobody assigned has its notice recorded with no recipients, and it is
not sent again when someone is assigned later.

Each notice is a worker command (service `worker.vehicle_check_due`, command
`VEHICLE_CHECK_DUE_NOTICE`, job key `["<vehicle id>","<due instant>"]`) whose operation id is
derived from the key, so a repeat or a second worker replays without writing. One vehicle's failure
is logged and counted and never blocks the others.

### Expiration warnings

SPEC 10.15 AEX-1 to AEX-4 and EXW-4 ([issue #609](https://github.com/JustApu/CheckYourAmbulance/issues/609),
[issue #880](https://github.com/JustApu/CheckYourAmbulance/issues/880)).

**Intervals.** An Administrator sets them on *Administration → Expiration warnings*. Five scopes
are stored as revisions in `expiry_warning_setting`:
- the agency default (core, permission `configure_notifications`);
- the Ambulance checks override (permission `configure_schedules_thresholds_notifications`). It
  can also be set to use the default.
- the Inventory override (permission `configure_inventory_expiry_warnings`, issue #601). Its
  cells are the Administrator-only cells of the schedules and notifications row, and the
  Inventory module must be subscribed. It can also be set to use the default.
- the override of each maintenance module, for its warranties and service contracts (permissions
  `configure_vehicle_maintenance_expiry_warnings` and
  `configure_equipment_maintenance_expiry_warnings`, issue #813), under the same rules.

An override replaces the default set for its module. Each scope holds up to five whole days from
1 to 365. With no default set, nothing is warned.

**Inventory items** ([issue #601](https://github.com/JustApu/CheckYourAmbulance/issues/601)).
An inventory catalog item may carry its own intervals (`catalog_item.expiry_warning_days`, up to
five days, or an empty list for no warnings), set on the item page; otherwise it uses
Inventory's effective intervals. The *Stock* page marks each lot or group with a known
expiration "expiring within N days" by the same rule as below. An unknown expiration is never
warned. Stock warnings are shown only; they send no notice.

**What is warned** (`cya/seals/expiry.py`):
- the marked earliest expiration of each current seal that still counts (SEALED or
  AUDIT_PENDING), for both kit seals and cabinet seals;
- the date in use (EXD-6, `cya/seals/dates_in_use.py`) of each item that the vehicle's checklists
  require with an expiration date, loose or in a kit. It comes from the latest check or completed
  seal inspection with a date.

Seals marked "no expiration", open seals and expired seals are never warned. From the day after
its date an item is *Expired* (AEX-3), even with no intervals set. An entry is "expiring within N days" for the smallest interval N
with 0 ≤ days left ≤ N, in the station's zone. The expiration day itself is 0 days left, because
an item is usable on its expiration date (OQ-46).

The reader only reads. Seal verification, substitution, obligations and readiness never call it,
so a warning never invalidates a seal or changes readiness (AEX-3).

**Where it shows.** Home's *Expiring soon* section lists every warning, soonest first, with the
user's own vehicle at the top. Every user may see every vehicle.

**Bounds.** One read covers at most 500 active vehicles and 100,000 stocks of dated items (one
item in one kit, or loose on one vehicle). Beyond that it is refused, never cut: Home says that
expiration warnings are unavailable, and the job reports the agency on standard error, sends it
nothing and goes on with the others.

**The job.** `manage.py notify_expiration_warnings` runs hourly (`--limit`, default 50) and
sends **one notice per seal, marked expiration and interval**. A seal crossing 30 days and later
7 days gets two notices. A reseal is a new seal and starts again.
- Each notice is a worker command: service `worker.expiration_warning`, command
  `EXPIRATION_WARNING_NOTICE`, job key `["<seal event id>","<expiration>","<days>"]`. A repeat
  replays.
- While the seal whose inspection recorded an item's date still counts, the seal's notices cover
  the item; its date is the earliest of them, and Home lists each item.
- Any other item gets one notice per date and interval, and one when it is *Expired* (AEX-4). Its
  job key is `["<kit, item requirement or vehicle id>","<item id>","<expiration>","<days>"]`, with
  `expired` in place of the days for the last one.
- After the agency subscribes to Ambulance checks again, an interval entered before that day
  gets no notice. Home still shows it.
- The payload holds ids, the subject's kind, the date, the interval and whether the item is
  expired. A value that does not apply is left out.

### Kit and cabinet audits

`manage.py select_kit_audits` runs hourly (issue #608). For each audit program period it selects
once, it writes one `AUDIT_REQUEST` seal event per selected kit or cabinet and one
`seal_audit.selected` notice for each, payload `program_id`, `vehicle_id` and `kit_id` or
`slot_id` (ids only), deep link to the vehicle's seal page. The selection is a worker command
(service `worker.kit_audit_selection`, command `SEAL_AUDIT_SELECT`, job key
`["<program id>","<period index>"]`), so a rerun replays without writing. When a full
inspection and reseal fulfils a selected audit, the reseal's own transaction adds
`seal_audit.fulfilled` with the same payload. A manual audit (SEAL-7) sends neither notice.

## Email delivery

`deliver_pending(organization_id, sender)` is the bounded job (default 50 sends per pass). It pages through unresolved rows, so messages
waiting out a retry delay never keep newer messages from being reached.
`manage.py deliver_notifications` runs one pass per active organization from cron or a timer, and
`hooks.register_dispatcher` lets a deployment also wake delivery right after commit. Both are
best effort: the outbox row is the durable intent.

- **Injected sender.** Any object with `send(message)`. Tests use `cya.testing.notifications.StubSender`;
  nothing in the suite touches the network. `SmtpSender` sends through Django's email backend.
- **Message.** A fixed subject, a deep link and a fixed sentence. Payload text is never in an email.
- **Retries.** Each failed attempt is a `RETRY` row; the next attempt is due after
  `CYA_NOTIFICATION_RETRY_SECONDS` doubled per earlier attempt, up to
  `CYA_NOTIFICATION_MAX_ATTEMPTS`, then `GAVE_UP`. `REJECTED` and `INVALID_ADDRESS` give up at once.
  An inactive recipient is `GAVE_UP` with `INVALID_ADDRESS` and is not emailed.
- **Sending given-up email again.** A given-up email stays given up until an Administrator sends it
  again from **Administration → Outgoing mail** ("Email not sent", then **Try again**), usually
  after fixing the relay. The audited `requeue_email` command (`NOTIFICATION_REQUEUE`) writes one
  `notification_requeue` row per given-up email, at most 200 per request, oldest first. Each row
  reopens the email after its `GAVE_UP` attempt: the next delivery pass sends it, and attempts and
  the retry delay count again from there (attempt numbers keep rising). Its insert trigger refuses
  a row that does not match an Administrator's `NOTIFICATION_REQUEUE` receipt, or that reopens an
  email whose latest attempt did not give up; the unique key allows one reopening per given-up
  attempt.
- **Safe errors.** Only a fixed code is stored (`TRANSIENT`, `REJECTED`, `INVALID_ADDRESS`,
  `UNAVAILABLE`, `UNKNOWN`). Exception text, addresses and provider detail are never persisted.
  `delivery.failures(organization_id)` lists intents that failed and are not yet sent, for
  administrators.
- **Job identity.** The attempt is a worker command: service `worker.notifications`, command
  `NOTIFICATION_DELIVERY_ATTEMPT`, job key `["<outbox id>","<attempt number>"]`. Recording the same
  attempt twice is one row. If a second worker reaches the same attempt with a different outcome it
  collides: the stored row wins, an error is logged and the report counts a collision.

### What delivery does not promise

Delivery is **at-least-once**; no exactly-once SMTP claim is made. The sender is called before the
attempt row is written (a command callback may not use the network). A crash after the transport
accepted a message but before the row committed is an ambiguous outcome: the next pass repeats the
same attempt number and the message may be sent again. The intent is never lost, and that case is
tested with the injected sender. A real transport's own idempotency guarantee, if any, belongs in
that adapter and is described and tested there. `SmtpSender` has none; it passes the outbox id in
an `X-CYA-Reference` header so a recipient or relay can recognize a repeat.

## Outgoing-mail relay (SPEC 4.2.0 DEP-13, issue #8)

There are two kinds of relay (SPEC 13.0.0, [issue #445](https://github.com/JustApu/CheckYourAmbulance/issues/445)):
an agency's own relay, for its notification email only, and the **server relay** with the
operations-alert recipients, for host alerts. They share the rules below (`cya/notifications/relay.py`).

**The agency relay.** An Administrator (`configure_schedules_thresholds_notifications`) sets the organization's relay on
**Administration → Outgoing mail** (`/administration/mail-relay/`, `cya/notifications/relay_views.py`):
- host and port;
- encryption: STARTTLS or TLS from the start. A plaintext relay is refused;
- authentication: a username and password, or this server's IP address alone (the relay operator
  allows it, as Google Workspace's SMTP relay can). IP authentication stores no credential;
- the sender address.

The page has no alert recipients. The settings live in `mail_relay`, one row per organization (its
old `operator_addresses` and `deputy_addresses` columns, unused since #445, were dropped by agency
migration `cya_notifications 0008`, #452):
- **The password** is stored only as Fernet ciphertext under `CYA_MAIL_RELAY_KEY`, from the
  root-owned secrets file (the DEP-10 exception). It is never rendered back; a blank field keeps it.
- **Saving** runs the audited `configure_mail_relay` (`MAIL_RELAY_SET`). Its snapshots and request
  digest record only whether a password is set or replaced. `base_revision` refuses a save over a
  change made since the page was shown.
- **Send test email** records an audited `MAIL_RELAY_TEST` request, then sends one message through
  the saved relay to the Administrator who asked for it. The page shows a fixed safe result (`SENT`,
  `CONNECT_FAILED`, `TLS_FAILED`, `AUTH_FAILED`, `REJECTED`, `DEFERRED`, `TIMEOUT`, `KEY_MISSING`,
  `UNKNOWN`). No provider reply or exception text is stored or shown. Any SMTP reply is classified
  by its code, whatever the phase (greeting, HELO, STARTTLS, sender, recipient or data; RFC 5321
  §4.2.1): 5xx is permanent (`REJECTED`), 4xx is temporary (`DEFERRED`). A failed login keeps
  `AUTH_FAILED`; a relay without STARTTLS, or a TLS error, is `TLS_FAILED`; a reply without a
  valid code, a dropped connection or a network error is `CONNECT_FAILED`.

**The server relay** (SPEC 13.0.0). An active system administrator sets it on the console's
**Server mail** page (`/system-admin/server-mail/`, `cya/routing/server_relay_views.py`): the same
fields as an agency relay, plus the operator and deputy recipient addresses for operations alerts,
1 to 10 each. It lives in the routing database (`routing_server_relay`, one row):
- **Who.** Only an active system administrator, never during troubleshooting access of either form:
  the page and both actions are refused while the administrator has an access open, and the
  view-as resolver refuses every console route during view-as access.
- **Saving** runs `cya.routing.server_relay.set_server_relay`, one routing audit event
  `SERVER_RELAY_CHANGED` in the same transaction. Its snapshots name every field and the fields
  changed, and record only whether a password is set. The password is encrypted under
  `CYA_MAIL_RELAY_KEY` before the transaction, as for an agency relay; `base_revision` refuses a
  save over a newer change.
- **Send test email** records `SERVER_RELAY_TEST_REQUESTED`, then sends through that revision to
  every operator and deputy address, with the same safe result codes.
- **The move.** Routing migration `0013` copied the relay and recipients of the organization
  designated before 13.0.0, encrypting the password again, and dropped the designation
  (see the [deployment runbook](deployment-runbook.md)).
- **The host copy.** `manage.py export_mail_relay --output <file>` reads the server relay from the
  routing database only, never an agency's, and writes the settings the host alerts need,
  including the decrypted password, as JSON (`schema_version` 2). It writes mode 0600
  through a temporary file and an atomic rename. On any failure, such as a missing or wrong key, it
  exits nonzero and leaves the previous copy untouched. It runs as root from a timer (see the
  [deployment runbook](deployment-runbook.md)), so host alerts still send while the app or database
  is down.

**Notification email uses the app-host MTA when configured** (DEP-13, issue #338).
`deliver_notifications` picks each organization's sender with `senders.sender_for`: the
`CYA_NOTIFICATION_SENDER` override when set, otherwise a `RelaySender` for that organization's
saved relay, otherwise Django's SMTP backend connected to the app host's local MTA when
`CYA_MAIL_DEFAULT_FROM` is non-empty. A relay-less organization with no configured default sender
is skipped and its email stays queued. The organization relay therefore overrides the default.
Production config points Django only at loopback; the MTA is sending-only and applies opportunistic
TLS to outbound SMTP. The app submits locally without SMTP credentials, and the MTA accepts relay
submission only from the local host. It sends one message per recipient with the `X-CYA-Reference`
header. SMTP is at-least-once: if the message is accepted but its attempt row is not committed,
the next run may send it again. Relay outcomes map to delivery codes as follows:
- `REJECTED` (a 5xx reply in any phase) is permanent: the email gives up at once and waits on
  "Email not sent" until an Administrator sends it again;
- `DEFERRED` (a 4xx reply), `CONNECT_FAILED` and `TIMEOUT` are `TRANSIENT`;
- `TLS_FAILED`, `AUTH_FAILED` and `KEY_MISSING` are `UNAVAILABLE`, retried until the operator fixes
  the relay or the attempts run out;
- anything else is `UNKNOWN`.

The default Django SMTP backend maps SMTP 4xx replies and connection failures to `TRANSIENT`, 5xx
replies to `REJECTED`, and other errors to `UNAVAILABLE`. A `REJECTED` email waits for an
Administrator to send it again; retryable failures use the bounded schedule. The MTA's own queue
is separate from the application outbox and expires after five days in the production profile. A
successful SMTP submission means Postfix accepted the message into its queue, not that the recipient
mailbox delivered it.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `CYA_NOTIFICATION_SENDER` | unset | Optional override: dotted path to a zero-argument factory returning a sender, used instead of agency or default transport (for example in tests). Unset: a saved agency relay is used; otherwise mail goes through the app host's local MTA only if `CYA_MAIL_DEFAULT_FROM` is configured. |
| `CYA_PUBLIC_BASE_URL` | unset | Prefix for email deep links, e.g. `https://cya.example`. Unset sends the bare path. |
| `CYA_MAIL_DEFAULT_FROM` | empty | Default From address for the app-host MTA path. Empty disables that route and leaves relay-less email queued; set only after the MTA is verified and the queued-email dry run has been reviewed. |
| `CYA_NOTIFICATION_MAX_ATTEMPTS` | 5 | Attempts before `GAVE_UP` (1 to 20). |
| `CYA_NOTIFICATION_RETRY_SECONDS` | 60 | Base retry delay, doubled per attempt (1 to 86400). |
| `CYA_MAIL_RELAY_KEY` | unset | Fernet key for the relay password (root-owned secrets file). Unset: a password cannot be saved or used; IP authentication still works. |
| `CYA_MAIL_RELAY_TRANSPORT` | `cya.notifications.relay.SmtpTransport` | Dotted path to the test-email transport factory; tests inject a stub. |

The email provider, sender identity and credentials are deployment configuration. They need the
owner's input before production, not before this mechanism merges.

## Audited commands

`cya.notifications.commands`: `set_policy` (administrator only,
`configure_schedules_thresholds_notifications`), `set_preference` (own preference, any role holder)
and `mark_read` (recipient only; another user's item looks absent). Reads are `inbox.inbox`,
`inbox.unread_summary` (and `inbox.unread_count`, its count alone) and `delivery.failures`; each filters by the caller's own user and
organization server-side.

## HTTP endpoints

Authenticated same-origin JSON; actor, organization and roles come from the signed-in user, never
the body or query. Reads need a built-in role (401 signed out, 403 without one); unknown or
repeated query parameters are `400`. Writes carry a version 4 `operation_id` and are idempotent on
it (a replay returns the first result; reuse with different content is `409 OPERATION_REUSED`).

| Route | Who | Meaning |
|---|---|---|
| `GET /api/v1/notifications?limit=&unread=1` | any role holder | The caller's own in-app items, newest first (default 50, maximum 200), each with a deep link and read flag, plus `unread_count` and `unread_count_capped`. Inventory items are re-checked against the reader's current access on every read, over at most the newest 1,000 rows; when `unread_count_capped` is true, `unread_count` is a lower bound and must be shown as N or more. |
| `POST /api/v1/notifications/{id}/reads` | the recipient | Mark one item read. Another user's or an email item is `404`; repeating returns `ALREADY_READ`. |
| `GET`/`POST /api/v1/notification-preferences` | any role holder | Own optional switches, each with its `frequency`; an inventory email may take `DAILY` or `WEEKLY` (optional `frequency` field). Setting a mandatory pair off is `409 MANDATORY_EVENT`. |
| `GET`/`POST /api/v1/notification-policy` | Administrator | List or set mandatory event/channel pairs; audited. |
| `GET`/`POST /api/v1/notification-recipient-targets` | Administrator | List or set the roles, custom roles and users named for inventory events; audited ([inventory notifications](inventory-notifications.md)). |
| `GET /api/v1/notification-failures` | Administrator | Email intents that failed and are not yet sent: attempts, last outcome and safe error code only. |

Malformed input (bad event code, channel, boolean or identifier, unknown field) is `400
MALFORMED_REQUEST` and writes nothing.

## Not yet built

No recipient-administration screen. The only inbox screen is My notifications (`/notifications/`,
issue #602), which lists recent items and the user's own switches. Mandatory events,
escalation timings beyond the single overdue notice and email safety rules wait for OQ-20.
