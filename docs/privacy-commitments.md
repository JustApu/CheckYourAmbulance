# Privacy commitments: what is in place and how it is verified

Non-normative. Records, for [issue #333](https://github.com/JustApu/CheckYourAmbulance/issues/333), how the application meets the privacy commitments in the CheckYour Privacy Policy and Terms (CheckYourWebsite PR #13) that the current design already intends. The commitments that conflict with the approved SPEC or need new features are tracked separately (see [#324](https://github.com/JustApu/CheckYourAmbulance/issues/324)): offboarding (#335), backup expiry (#336), redaction (#337), the default mail relay (#338), and privacy operations (#339). `SPEC.md` remains authoritative.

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

The SPEC forbids patient-identifying data (§1.3, §16.5; NOT-4 for email bodies; OQ-23 for attachments, which do not exist yet). No form asks for patient, patient-care, billing or payment-card data, and the application makes no HIPAA or PCI DSS claim and offers no business associate agreement.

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
| Outgoing mail (`notifications/mail_relay.html`) | operator and deputy addresses (operational contacts, not free text) |

**The warning (owner decision, 2026-11-29):** one notice on the home screen, shown to every signed-in user: "Do not enter patient information, payment details or other confidential information anywhere in CheckYour. Describe equipment and vehicle problems only." The free-text fields carry no per-field hints, which keeps screen-reader announcements short. **Verified by** `HomeScreenTests.test_home_warns_against_confidential_information`.

Removing such data after it was saved by mistake is not possible today: these records are append-only. That is tracked in #337.

## Age eligibility

Users must be at least 16. The agency enforces this, because it decides who has an agency Google account and which roles they get. The Organization users page states it ("Everyone who uses CheckYour must be at least 16. Your agency is responsible for this…; CheckYour does not check anyone's age."). The application does not verify age and makes no claim that it does. **Verified by** `RoleAdministrationHttpTests.test_the_user_list_states_the_agency_age_responsibility`.

## Agency isolation

Each agency's data is visible and changeable only by that agency's own users. Every view and command takes the organization from the signed-in user (`user.organization_id`), never from the request, and looks objects up within that organization; composite organization foreign keys enforce the same boundary in the database. Another agency's id therefore gets exactly the answer an id that does not exist gets (usually 404 `NOT_FOUND`; session reopen and end answer 403 for both).

**Verified by** `cya/tests/test_cross_organization_isolation.py`, in which a user of a second agency holding every role calls the application with the first agency's ids:

| What | How it is checked |
|---|---|
| Every route with an id in its path (more than 70, read from the URL resolver, so new routes are covered automatically) | A's real id answers exactly like a random id, the answer is a refusal (status 400 or higher), and none of A's organization-owned rows change |
| Writes that validate the body before the lookup | 13 deficiency writes are sent well-formed bodies and must answer 404 `NOT_FOUND` for A's id and for an unknown id alike |
| Path parameters | Every id parameter must be filled with a real object of A, or be listed as a known gap |

Remaining gaps, each still covered by the route walk (no disclosure, no change) but not yet by a real object or a well-formed body:

- No real object of A yet for `batch_id`, `reading_id`, `request_id` and `determination_id`; these routes are probed with random ids.
- No well-formed body yet for 17 body-first writes: ad hoc inspections, check corrections and invalidations, paper-entry batch invalidations, reading corrections and invalidations, status-request decisions, vehicle status changes and requests, obligation determination invalidations and unable completions, and the deficiency added verifications, check-suspension ends, dependency revisions, empty-scope closures, escalation acknowledgements and scope expansions. The code review found these organization-scoped; a body-specific test would prove it.
