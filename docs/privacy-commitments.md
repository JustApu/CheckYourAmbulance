# Privacy commitments: what is in place and how it is verified

Non-normative. Records, for [issue #333](https://github.com/JustApu/CheckYourAmbulance/issues/333), how the application meets the privacy commitments in the CheckYour Privacy Policy and Terms (CheckYourWebsite PR #13) that the current design already intends. The commitments that conflict with the approved SPEC or need new features are tracked separately (see [#324](https://github.com/JustApu/CheckYourAmbulance/issues/324)): offboarding (#335), backup expiry (#336), redaction (#337), the default mail relay (#338), and privacy operations (#339, recorded in [privacy operations](privacy-operations.md)). `SPEC.md` remains authoritative.

## Google identity data

- Sign-in requests only `openid email profile`, using the authorization-code flow with PKCE (`cya/accounts/oidc.py`). It asks for no offline access, no incremental grants and no other Google scope.
- The verified identity keeps the issuer and subject (the stable identity), the email and the display name (profile attributes), and the hosted domain, which is checked against the agency's configured domain (`cya/integrations.VerifiedIdentity`, `cya/accounts/google.py`).
- Application code contacts Google only at the three sign-in endpoints: authorization, token and signing keys. It does not call Drive, Gmail, Calendar, People or any other Google API.
- **Verified by** `cya/tests/test_google_data_scope.py`, which fails if the scope, the query parameters, the identity attributes, or the set of Google addresses in application code ever widen.

## Cookies and browser storage

| Name | Kind | Purpose | Attributes |
|---|---|---|---|
| `cya_session` | cookie | Signed session (`signed_cookies` engine); ends at `CYA_SESSION_MAX_AGE` | Secure, HttpOnly, SameSite=Strict |
| `csrftoken` | cookie | Django CSRF protection for form and API posts | Secure, SameSite=Strict |
| `cya_signin` | cookie | One-time signed sign-in transaction (state, nonce, PKCE verifier), path-scoped to sign-in; deleted on every callback | Signed, short-lived |
| `cya-theme`, shortcuts setting | `localStorage` | Display preferences (theme, keyboard shortcuts on or off) | Browser only, never sent |
| `cya.inspection.navigation.v1:<user>:<session>` | `localStorage` | Where the person was in a checklist (layout mode, group and anchor ids; no free text) | Browser only, never sent |

There are no analytics, advertising, tracking or third-party scripts: the templates load no external script, font or style, and the application sends nothing to third parties other than Google sign-in and the agency's configured mail relay. Nothing is sold, used for targeted advertising, or used to profile users.

## Prohibited information

The SPEC forbids patient-identifying data (§1.3, §16.5; NOT-4 for email bodies; OQ-23 for attachments, which do not exist yet). No form asks for patient, patient-care, billing or payment-card data. The application makes no HIPAA or PCI DSS claim and offers no business associate agreement. **Verified by** `cya/tests/test_privacy_text.py`, which scans every template, script and application string for such a claim.

**Free-text fields** where a person could still type such data:

| Screen (template) | Fields |
|---|---|
| Check history (`inspections/check_history.html`) | correction and invalidation explanations |
| Deficiency (`inspections/deficiency.html`) | explanations, reason, note, action plan |
| Checklist outcome dialog (`inspections/session.html`) | outcome explanation (Fail, Unable to Inspect) |
| Report a problem (`inspections/report_fields.html`) | description |
| Paper entries (`inspections/paper_entries.html`) | invalidation explanation |
| Readings (`inspections/readings_form.html`) | correction reason |
| Operations panel and vehicle status (`operations/panel.html`, `operations/vehicle.html`) | explanations, reason |
| Checklist and requirement administration (`operations/admin_template_item.html`, `operations/admin_item_requirements.html`, `kits/admin_definition_content.html`) | item instructions |
| Server mail, system-administration console (`routing/server_mail.html`; #445) | operator and deputy addresses (operational contacts, not free text) |

**Every other input and output path** (audited 2026-11-30):

| Path | What exists | Can it carry typed text? |
|---|---|---|
| Imports | Two administrator uploads, previewed before they are confirmed: the kit library (CSV or JSON, `kits/views.py`, `kits/library_import.py`) and the vehicle file (`kits/vehicle_views.py`, `kits/vehicle_import.py`). Both are parsed into structured rows; the uploaded file is not kept. No management command imports data. | Only in the names and labels of the structured rows (kits, items, vehicles). The home-screen warning covers these. |
| Uploads and attachments | None besides the two imports above. There is no `FileField` or `ImageField`, and no attachment feature (OQ-23). | No |
| Paper entries | Structured: date, time, performers and kit versions (`paper/api.py`). | Only the invalidation explanation, listed in the table above. |
| Support, contact or feedback | None in the application. | No |
| Email notifications | Every email has a fixed subject and a body of one fixed sentence and a link (`notifications/senders.py`). The relay test email is also fixed (`notifications/relay.py`). | No; nothing a person typed is put in an email (NOT-4). |
| In-app notifications | Each notice's payload holds ids and enum values only (the builders in `deficiencies/notices.py`, `deficiencies/overdue.py`, `operations/check_due.py`, `operations/expiry_notices.py`, `operations/commands.py`, `operations/assignments.py`, `checks/commands.py` and `inspections/commands.py`). | No. No builder passes an explanation, description or reason; note that the payload validator (`notifications/rules.py`) would accept a short string, so a new builder must keep to this. |

**The warning (owner decision, 2026-11-29):** one notice on the home screen, shown to every signed-in user: "Do not enter patient information, payment details or other confidential information anywhere in CheckYour. Describe equipment and vehicle problems only." The free-text fields carry no per-field hints, which keeps screen-reader announcements short. **Verified by** `HomeScreenTests.test_home_warns_against_confidential_information`.

Removing such data after it was saved by mistake is not possible today: these records are append-only. That is tracked in #337.

## Age eligibility

Users must be at least 16. The agency enforces this, because it decides who has an agency Google account and which roles they get. The Organization users page states it ("Everyone who uses CheckYour must be at least 16. Your agency is responsible for this…; CheckYour does not check anyone's age."). The application does not verify age and makes no claim that it does. **Verified by** `RoleAdministrationHttpTests.test_the_user_list_states_the_agency_age_responsibility`.

## Agency isolation

Each agency's data is visible and changeable only by that agency's own users. Requests take the organization from the signed-in user (`user.organization_id`), never from the request, and look objects up within that organization. Composite organization foreign keys enforce the same boundary in the database. Another agency's id therefore gets exactly the answer an id that does not exist gets: usually 404 `NOT_FOUND`, while session reopen and end answer 403 for both.

`cya/tests/test_cross_organization_isolation.py` (below, "the isolation suite") signs in a user of a second agency who holds every role, and has them try to reach the first agency's data.

| Service | How it is scoped | Cross-organization denial test |
|---|---|---|
| Pages and administration screens | Organization from the signed-in user; objects looked up within it | Isolation suite: every route with an id (more than 70, read from the URL resolver) answers A's id exactly like a random id, refuses it, and changes none of A's rows (every organization-owned row's contents are compared before and after, not just counted); every route without an id shows none of A's ids or names |
| JSON API, reads and writes | The same; commands receive the user's organization | Isolation suite: the same two walks. All 30 writes that validate their body first get well-formed bodies, and another agency's id gets the same answer as an unknown id: `NOT_FOUND` for 29, and `FORBIDDEN` for reading corrections (below). The paper-entry batch invalidation is tested on the paper fixture. |
| Reports and exports (vehicle print, check history, paper entries, role history, kit library export, vehicle file export, fleet readiness) | The same; exports are audited in the user's organization | Isolation suite: the id walk covers print, histories and the vehicle file export; the no-id walk covers the kit library export, the templates and readiness |
| Live updates: polled panels | Ordinary routes, scoped as above | Isolation suite (readiness panel, status panel, checklist, verification items, seal reads) |
| Live updates: WebSocket (`ws/v1/vehicles/<id>/live/`) | The vehicle must be active and in the user's organization, checked again periodically; groups are keyed by organization; joining a session group requires being a participant | `live_updates/tests.py`: `test_inactive_and_cross_organization_vehicles_are_denied` |
| Shared readiness cache | Keyed by organization | `attention/tests/test_shared_picture.py`: `test_another_organization_never_gets_the_picture` |
| Notifications | Recipients only from the notice's organization; delivery checks the recipient's organization again (`notifications/delivery.py`, tightened in this change); the inbox shows the user's own notices | `notifications/tests/test_enqueue.py`: `test_foreign_organization_users_are_not_recipients`; the isolation suite's no-id walk covers the inbox and failure lists |
| Management commands that take `--organization` | Every query filters by that organization; actors must belong to it | Isolation suite, `test_commands_given_the_other_agency_touch_none_of_this_agencys_rows`:<br>• `rebuild_obligation_projection` and `bind_requirement` refuse A's vehicle under B's organization.<br>• `migrate_vehicle_checklists`, `migrate_item_requirements` and `publish_schedule` refuse B's administrator naming A.<br>• Run for B, those commands plus `generate_obligations`, `record_vehicle_activity_baseline` and `seed_default_schedules` leave A unchanged.<br>• `export_mail_relay` reads only the currently designated host-alert relay agency from routing; its deprecated `--organization` argument must match that selection or export is refused.<br>• `bootstrap_administrator`: `authorization/tests/test_interfaces.py`. |
| Timer commands over every organization (`deliver_notifications`, `notify_check_due`, `notify_expiration_warnings`, `notify_overdue`, `close_inactive_sessions`, `select_kit_audits`) | One organization at a time, or the organization taken from each row | `cya/tests/test_cross_organization_jobs.py`. Each job runs with a second agency whose user holds every role:<br>• A's check-due, expiration warning and overdue notices reach only A's crew, assignee and supervisors.<br>• Each agency's email goes through its own relay to its own people.<br>• Closing A's inactive session changes none of B's rows. |
| Database | Composite organization foreign keys | `checklists/tests/test_tenancy_constraints.py`, `obligations/tests/test_guards.py`, `operations/tests/test_guards.py` and the other guard suites |

**Notes.**
- **Refused commands are audited in the organization they name.** For example, `publish_schedule` naming the first agency with the second agency's administrator is refused, and leaves one `FAILED` audit event in the first agency. That row records nothing of the second agency: no actor, roles, target or snapshot. The isolation suite pins this.
- **One sender override.** If `CYA_NOTIFICATION_SENDER` is set, that one sender serves every organization.
- **`seed_synthetic_fleet`** refuses to run when more than one organization exists.
- **Every id parameter now gets a real object of the first agency.** The routes that take a paper-entry `batch_id` are probed on the paper fixture (`cya/tests/test_cross_organization_paper.py`), because a batch needs a vehicle-owned checklist.
- **Reading corrections answer `FORBIDDEN`, not `NOT_FOUND`.** Correcting a reading is allowed only for your own readings, in every role. The author is looked up within your own organization, so another agency's reading, like an unknown one, is refused before any lookup. Nothing is disclosed, and the test pins this answer.

**Remaining gaps:** none known. Every route with an id has a real object of the first agency, every body-first write has a well-formed body, and every command and timer job has a test with two organizations.
