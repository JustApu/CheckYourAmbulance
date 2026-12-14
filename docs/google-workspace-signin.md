# Google Workspace sign-in

[issue #21](https://github.com/JustApu/CheckYourAmbulance-archive/issues/21). Non-normative implementation and operations notes. The product rules are [SPEC §15.1](../SPEC.md#151-google-workspace-sign-in-c--oq-13) (AUTH-1 to AUTH-7), §3.1, §16.2 and AC-22. The data model is in [the R1 contracts](data-model-contracts.md).

## How it works

Agency sign-in uses the OpenID Connect **authorization code flow with PKCE** against Google:

1. **Email first** (SPEC AUTH-7, [issue #549](https://github.com/JustApu/CheckYourAmbulance/issues/549)). `GET /auth/login/` shows a page that asks only for a work email address; it names no provider. A person with an unexpired session skips it: the page redirects to the requested page (or `/auth/status/`), which checks the session in full.
   - **Where sign-in starts:** `POST /auth/login/` (with the CSRF token) finds, in the routing database, the active (or offboarding) agency with the address's verified domain and starts that agency's sign-in (`signin.sign_in_start`): Google Workspace, the only provider in this version, with the agency's domain as the hint. An address whose domain is no agency's takes the same path with its own domain as the hint, and is refused after Google returns (step 3). The same single query runs for every domain, and a routing failure answers 503 for every domain alike, so the response never reveals which domains are customers.
   - **Malformed addresses** are refused on the page with an announced error (400), before any provider is contacted.
   - **Not remembered:** the address is not kept in any cookie, storage or log. The field is `type="email"` with `autocomplete="username"`, so the person's browser or password manager may offer it.
   - **Starting the sign-in:** the POST creates a random `state`, `nonce` and PKCE verifier. It stores them in a signed, HttpOnly, Secure, `SameSite=Lax` cookie limited to `/auth/` for 10 minutes, then redirects to Google with the typed address as `login_hint` and its domain as `hd`. Both are only hints for Google's account chooser: the returned identity is checked as below, never the typed address. A submitted address starts a sign-in even with a session (signing in as someone else); the callback replaces the session.
2. `GET /auth/callback/` checks `state` in constant time. It then exchanges the code once, over HTTPS, with the client secret and PKCE verifier, and verifies the returned ID token (`cya/accounts/google.py`):
   - the signature: RS256 only, using Google's published keys;
   - `iss` is `https://accounts.google.com` or `accounts.google.com`;
   - `aud` is exactly our client ID; `azp`, if present, is our client ID;
   - `exp` and `iat` are present and valid, with 60 s of clock leeway;
   - the `nonce` matches;
   - `email_verified` is true;
   - **`hd` is present** (a Workspace account, not a personal one).
3. **The agency is chosen by the domain** (SPEC TEN-5, [issue #365](https://github.com/JustApu/CheckYourAmbulance/issues/365)): the `hd` claim and the email's domain must be equal, ignoring case, and must be a **verified domain of an active agency** in the routing database (`routing_agency_domain`, verified by DNS TXT in the system-administration console, [issue #367](https://github.com/JustApu/CheckYourAmbulance/issues/367)). Otherwise the sign-in is refused and recorded in the routing audit log. The callback then selects that agency's database itself, under the same schema and fence checks as a request (TEN-11); `/auth/login/` and `/auth/callback/` never use an agency from an earlier session.
4. In that agency's database the user is found by **issuer + subject** (`sub`), never by email; an existing user's email and name are refreshed, and an inactive user is refused. With no account for that identity (first sign-in), the accounts with the same email, compared ignoring case, decide:
   - one **unbound** account (created or imported by the agency's administrator, or the agency's first administrator): it is **bound** to this identity, once (`USER_BOUND`); an inactive one is refused;
   - two or more unbound accounts: refused (`duplicate_email`);
   - an **active account already bound to another subject**: the address was reused; refused (`email_reused`). The administrator deactivates the old account and creates a new one; an inactive bound account does not block;
   - none: if the agency has **auto-enrollment** on (TEN-6, `organization.auto_enroll`, off by default), the person is created with **Crew only** (AUTH-6); otherwise refused (`no_account`).
5. A new session starts and records the agency. The session cookie is signed, Secure, HttpOnly and `SameSite=Strict`, so the callback answers with a page that refreshes to the page that asked for sign-in, or to `/auth/status/` (a redirect would not carry the Strict cookie).

**Returning to the requested page** ([issue #52](https://github.com/JustApu/CheckYourAmbulance/issues/52), `cya/accounts/returns.py`). A page that needs a session redirects to `/auth/login/?next=<its path and query>` (only for `GET`; a form submission starts sign-in plainly, and a background re-read still answers 401, issue #37).
- **Storage:** the sign-in view keeps the path in the signed sign-in transaction cookie (10 minutes, `/auth/` only). The callback checks it again and refreshes to it; otherwise it refreshes to `/auth/status/`.
- **Accepted:** only a path of this application. It must start with a single `/`, with no scheme, host, backslash, whitespace or control character, at most 512 characters, and not under `/auth/`, `/api/` or `/ws/`. Anything else falls back to the status page, so sign-in cannot send anyone to another site.
- **Not recorded:** the path is not logged or audited.
- **One sign-in at a time:** a second tab's sign-in replaces the first tab's transaction, so the first tab's callback is refused rather than landing on the second tab's page.

These rules were checked on 2026-10-20 against Google's [OpenID Connect documentation](https://developers.google.com/identity/openid-connect/openid-connect) (page last updated 2026-06-15) and its [discovery document](https://accounts.google.com/.well-known/openid-configuration). The documentation states that `hd` is "the domain associated with the Google Workspace or Cloud organization of the user", that "you must check this claim when restricting access … to only members of certain domains", and that its absence "indicates that the account does not belong to a Google hosted domain". It also says to "always use the `sub` field" as the identifier, never email. This is the verified organization claim that AUTH-3 and OQ-13 require. Personal accounts, and accounts that only use an address in the domain, have no matching `hd` and are refused (AC-22).

There is no password login (AUTH-5, OQ-13). `POST /auth/logout/` (CSRF-protected) ends the agency session.

## Agency accounts and auto-enrollment (TEN-6, issue #365)

An agency Administrator manages who can sign in on **Administration → Accounts**
(`/administration/accounts/`; SPEC §3.3: only Administrators, and a refused attempt is audited).
The page lists the agency's verified domains, and the active accounts that have not signed in yet.
The rules are in `cya/accounts/administration.py`.

- **Add an account** (email, optional name) or **import accounts** from a CSV file: one account
  per row, the email and then, optionally, the name; a first row starting with `email` is a
  header. At most 500 accounts and 256 KB per file.
- **One request, one audited command** (`USER_ACCOUNTS_CREATE`): every listed account is created,
  or none.
  - Each email must be on one of the agency's **verified domains**, the same check sign-in makes.
    Otherwise the request is refused, the page lists the addresses, and the refusal is audited
    with reason `EMAIL_DOMAIN_NOT_VERIFIED`.
  - An email is also refused (`EMAIL_IN_USE`) when sign-in would refuse it as ambiguous: an
    active account bound to someone has it, or an unbound account (active or not) has it. An
    inactive bound account does not block, so a reused address is retired by deactivating the
    old account and adding a new one.
  - A malformed request (an invalid address, a name with a line break, a duplicate row, a bad
    file) is refused before the command runs and changes nothing.
- **A created account is unbound.** It holds the email and name given, and its first verified
  sign-in with that email binds it (step 4 above). It starts with **Crew only**, granted under
  the Administrator's command receipt, so the role history shows who added it; other roles are
  given on the role page. The audit log has one row per account (target the user) and one for
  the request; it does not copy the emails.
- **Auto-enrollment** is off for every agency until an Administrator turns it on, on the same
  page (`AUTO_ENROLLMENT_SET`, audited with the value before and after; asking for the current
  value is refused as `NO_CHANGE`). When it is on, a first sign-in with no matching account
  creates one with Crew only (AUTH-6).
- **Grants:** the agency's runtime account may update `organization.auto_enroll` and no other
  column of that row (`tools.audit_enforcement.IDENTITY_RUNTIME_PRIVILEGES`). After the release,
  rerun `audit_runtime_grants` for each agency (see the
  [deployment runbook](deployment-runbook.md)).

## Separate system-administrator mode (TEN-8, issue #366)

System administrators start at `/system-admin/sign-in/` and return to
`/system-admin/callback/`. This path is independent of `/auth/`: email and domain
never select a mode, a failure never falls back to agency sign-in, and the admin
request middleware bypasses agency selection. The callback verifies the same OIDC
claims as agency sign-in, then also requires the verified email domain to equal
`CYA_SYSTEM_ADMIN_DOMAIN`. No agency user, role or agency is selected.

The deployer configures the system-administrator callback on an OAuth client: a client of its
own, or the agency sign-in client with user type External and both callbacks registered (owner
decision 2026-12-11; the go-live host uses one client). Either way the two modes keep their
own callbacks, transaction cookies and checks.
The signed, HttpOnly, Secure, `SameSite=Lax` transaction cookie is scoped to
`/system-admin/` for 10 minutes. On a successful callback the signed session is
re-keyed to the administrator identity. Each protected `/system-admin/` request
loads the active entry from the routing database; deactivation therefore removes
access on the next request. Invitations are matched by verified email only until
the first successful binding; afterward only the Google issuer and subject are
used. Every refused sign-in, successful sign-in, and first binding is recorded
through the routing audit log. Sign-outs are recorded before the administrator
session is cleared; even if that audit write fails, access is still removed and
the page reports that sign-out auditing was unavailable. These events target the
system-administrator entry and are not assigned to an agency.

`CYA_SYSTEM_ADMIN_DOMAIN`, `CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID`,
`CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET` and `CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI` are
deployment environment variables. The redirect must be exactly
`https://<host>/system-admin/callback/` (localhost HTTP is for development only).
The admin sign-in routes share the application's `CYA_SIGNIN_RATE_LIMIT` and
`CYA_SIGNIN_RATE_WINDOW_SECONDS` limits.

`python manage.py bootstrap_system_administrator --email <address>` creates the
first unbound invitation and refuses if any administrator entry already exists.
Signed-in system administrators can add invitations and deactivate entries from
the system administration page; the last active administrator cannot be
deactivated. If no administrator can sign in, the operator uses
`python manage.py recover_system_administrator --email <address> --reason <why>`;
the routing audit record contains the operator identity and reason. Both commands
accept only addresses in the configured system-administration domain.

## Agency domain registration (TEN-2/TEN-8, issue #367)

A system administrator adds an agency-owned domain on the agency's own console page: open it
from **Agencies** (`/system-admin/agencies/`, one row per agency). The page shows an unverified
domain's one-time TXT challenge: publish the name `_cya-verify.<domain>`
with the exact value `cya-verification=<token>`, then choose **Check the TXT record**. The console shows the name and the value on separate lines, each with a Copy button where the browser allows copying. Verification
queries the deployment's configured DNS resolver and only then marks the domain usable for agency
sign-in. A failed or unavailable DNS lookup leaves it unverified; retry after the record is
published and visible to that resolver. The domain is globally unique across agencies. Removing
one is an audited change and immediately removes it from the allowed sign-in domains.

For a new agency, verifying its domain is the second of the two setup steps; see
[Provisioning an agency](deployment-runbook.md#provisioning-an-agency-spec-900-ten-10-issue-364).
A system administrator can also request the agency itself in the console, under **Request a new
agency** (`/system-admin/agencies/requests/`); the provisioning job on the server creates it, and
the request links to the agency's page once it is done. See
[Requests from the console](deployment-runbook.md#requests-from-the-console-spec-1500-ten-10-issue-478).

If none of an agency's own Administrators can act, a system administrator can add one whose email
is on a verified domain, with a reason that goes to the audit logs. See
[Recovering an agency's administrator access](deployment-runbook.md#recovering-an-agencys-administrator-access-issue-453).

## Server mail (DEP-13, issue #445)

The **Server mail** page (`/system-admin/server-mail/`, linked from the system administration
page and from Agencies) sets the relay the server uses for its own operations alerts,
and who receives them. Agencies' relays, for their own notification email, stay on each agency's
**Administration → Outgoing mail**.

- **Who.** Any active system administrator. While that administrator has a troubleshooting access
  open, of either form, the page and its actions are refused; end the access first.
- **The relay.** Host and port; STARTTLS or TLS from the start (plaintext is refused); a username
  and password, or this server's IP address alone; and the sender address.
- **Recipients.** 1 to 10 operator addresses and 1 to 10 deputy addresses.
- **The password** is never shown back. It is encrypted under `CYA_MAIL_RELAY_KEY` before it is
  stored. Leave the field blank to keep the saved one.
- **Save** records `SERVER_RELAY_CHANGED` in the routing audit log, naming the fields changed and
  whether a password is set, never the password. A save over a newer change is refused; reload and
  try again. Submitting the same form again changes nothing twice.
- **Send test email** records `SERVER_RELAY_TEST_REQUESTED` and sends through the saved settings to
  every operator and deputy address. The page shows a fixed result, such as sent, connection
  failed or authentication failed. Submitting the same test again sends nothing more and says so.

The host reads these settings through `export_mail_relay`. For the fields and the move from the
earlier agency designation, see [notifications](notifications.md#outgoing-mail-relay-spec-420-dep-13-issue-8)
and the [deployment runbook](deployment-runbook.md).

Google Workspace is the only agency identity provider in this release; its OAuth credentials and
callback settings remain deployment configuration. The vehicle checklist is always subscribed for
every agency, and no optional modules are available in this release.

## Revocation (AUTH-2, AUTH-4)

- **Deactivated in this application** (`user.active = false`): refused at sign-in. An existing session ends on its next request, because every request re-reads the user and organization. The user row is kept, so attribution stays intact.
- **Suspended or deleted in Google Workspace:** the session ends at most `CYA_SESSION_MAX_AGE` seconds after the last Google sign-in (default 8 hours, allowed 300 to 86 400). Signing in again needs Google to issue a new ID token, which a suspended account does not get: **confirmed on 2026-10-21** against real Google ("Your Google Account was disabled by your Google Workspace administrator"; see the manual verification below). Google does not notify the application of suspensions in this design.
- **Signing out:** the browser's session cookie is cleared. Sessions are signed cookies with no server-side session store (SPEC §17.7 item 5), so **a copy of the cookie taken before sign-out stays valid** until `CYA_SESSION_MAX_AGE` expires, or until the user is deactivated. This is a [documented limitation of Django's cookie-based sessions](https://docs.djangoproject.com/en/6.1/topics/http/sessions/#using-cookie-based-sessions). If sign-out must revoke copied cookies, a server-checked revocation marker per user or session has to be added; that is a design change for review, not part of [issue #21](https://github.com/JustApu/CheckYourAmbulance-archive/issues/21).

## Audit and failures

Sign-in reports `AuthAuditEvent`s to the configured audit sink. They never contain tokens or authorization codes.
- **Inside the sign-in transaction** (if auditing fails, the whole sign-in rolls back):
  - `USER_PROVISIONED`;
  - `USER_BOUND`, when a first sign-in binds an account the administrator created;
  - `SIGN_IN` with outcome `SUCCEEDED`;
  - `USER_PROFILE_UPDATED`, which carries each changed field's prior and new value, because email and display name are mutable attributes (SPEC AUD-3).
- **After that transaction has ended:**
  - `SIGN_IN` with outcome `REFUSED` and a reason code;
  - `SIGN_IN` with outcome `FAILED`, for `provider_unavailable`, `not_configured` or `internal_error`.
- **Where a refusal or failure is recorded** (TEN-5): once the agency's organization was read, in that agency's audit log as above. Before that (a bad state or code, an invalid token, a personal account, an email whose domain differs from `hd`, a domain that is not a verified domain of an active agency, or an agency that is unavailable), it is an `AGENCY_SIGN_IN` event in the **routing audit log**, with outcome `DENIED` or `FAILED`, an upper-case reason code and, once the domain matched, the agency as its target. It never holds the token, code, email or name. If the agency's log cannot take a refusal, it is recorded in the routing log instead.

Every callback outcome is a page, never an unhandled error, and every outcome removes the one-time transaction cookie:
- **403:** the sign-in was refused, and the refusal was audited.
- **503:** sign-in is unavailable. This covers Google unreachable, configuration missing, a collaborator or the database failing, and a refusal or sign-out that could not be audited. A sign-out always ends the session, even when its audit record fails.

Failures are logged with the correlation ID that the 403 or 503 page shows as its reference. Logs contain only a fixed description and the exception class names, never exception messages or tracebacks: adapter, collaborator and database errors could contain tokens, credentials or profile data (SPEC §16.2).

## Configuration

All values are environment variables (nothing is committed; SPEC §17.6). If any is missing, sign-in shows "unavailable" (HTTP 503) and the rest of the application still runs.

| Variable | Meaning |
|---|---|
| `CYA_GOOGLE_CLIENT_ID`, `CYA_GOOGLE_CLIENT_SECRET` | OAuth client of type "Web application", owned by the organization |
| `CYA_GOOGLE_HOSTED_DOMAIN` | Optional. Only a hint for Google's account chooser (the `hd` parameter); it decides nothing. Since email-first sign-in ([issue #549](https://github.com/JustApu/CheckYourAmbulance/issues/549)) agency sign-in sends the typed address's domain as `hd` instead, so this setting no longer affects it. Which domains may sign in is the routing database's verified agency domains ([issue #365](https://github.com/JustApu/CheckYourAmbulance/issues/365)) |
| `CYA_GOOGLE_REDIRECT_URI` | Exactly `https://<host>/auth/callback/`, registered on the OAuth client (`http://localhost:<port>/…` is allowed for development) |
| `CYA_SESSION_MAX_AGE` | Session lifetime in seconds, i.e. the Workspace-revocation bound (default 28 800) |
| `CYA_SYSTEM_ADMIN_DOMAIN` | The configured Workspace domain for system-administrator accounts |
| `CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID`, `CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET` | Separate OAuth Web application client for system-administrator sign-in |
| `CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI` | Exactly `https://<host>/system-admin/callback/`, registered on the system-administrator OAuth client (`http://localhost:<port>/…` is allowed for development) |
| `CYA_SYSTEM_ADMIN_OIDC_PROVIDER` | Optional adapter factory path; defaults to `cya.routing.admin_signin.system_admin_google_provider` |

The sign-in page (`GET /auth/login/`), starting sign-in (`POST /auth/login/`) and `/auth/callback/` are rate-limited in the application per client address, each with its own counter ([issue #26](https://github.com/JustApu/CheckYourAmbulance/issues/26)): over `CYA_SIGNIN_RATE_LIMIT` requests in `CYA_SIGNIN_RATE_WINDOW_SECONDS` (default 30 per 60 seconds) answers 429 with `Retry-After`, before any sign-in cookie, session, audit record or call to Google. `/auth/status/` and sign-out are not limited: one only reads the session, the other only ends it. The key and the proxy rule are in the [deployment runbook](deployment-runbook.md#proxy-and-application-service). With several application processes (SPEC DEP-2, amendment 8.2.0) the counters are shared through the shared store; its windows start on the clock rather than at an address's first request, so up to twice the limit can pass across a window boundary, and the proxy's limit still applies.

Behind the TLS-terminating proxy, the application must also recognize HTTPS, or Django refuses HTTPS-origin posts such as sign-out with a CSRF error. Set `CYA_TRUST_PROXY_SSL_HEADER`, `CYA_SSL_REDIRECT` and `CYA_HSTS_SECONDS` as the [deployment runbook](deployment-runbook.md#proxy-and-application-service) describes ([issue #25](https://github.com/JustApu/CheckYourAmbulance/issues/25)).

Each agency database has exactly one active organization row (TEN-3), created when the agency is provisioned. **Before an agency's users can sign in, its Workspace domain must be added and verified** in the system-administration console (TEN-2, TEN-8). Deploying [issue #365](https://github.com/JustApu/CheckYourAmbulance/issues/365) to an existing deployment therefore needs that domain verified first, or every agency sign-in is refused as `domain_not_verified`; existing sessions continue until they expire.

Sign-in collaborators are installed as dotted paths in settings:
- `CYA_INITIAL_ROLE_GRANTER`: `cya.authorization.roles.grant_initial_crew`, backed by `CYA_AUTHORIZATION_BACKEND=cya.authorization.persistence.DatabaseRoleBackend`.
- `CYA_AUTH_AUDIT_SINK`: `cya.core.auth_audit.record_auth_event`, using the current, uncached `CYA_ROLE_LOOKUP=cya.authorization.persistence.current_role_codes`; see the [audit adapter](audit-implementation-notes.md#sign-in-adapter).

Initial provisioning commits the user, Crew role evidence, receipt and audit together.
Missing/failed collaborators or invalid role history fail closed. Tests inject
synthetic providers; the durable integration is described in the
[authorization procedure](authorization-implementation.md#sign-in-and-first-administrator-operator-procedure).

## Tests

`python manage.py test cya` runs everything offline (see [CONTRIBUTING.md](../CONTRIBUTING.md#python-and-django)):
- **Token checks:** `cya/tests/test_google_tokens.py` covers every check above with synthetic RSA keys, including tokens signed by another key, `alg=none` and HS256 key confusion.
- **Full flow:** `cya/tests/test_signin_flow.py` runs on the MariaDB test database. It covers provisioning, refusals, code replay, cookie flags, rollback when a collaborator fails, revocation and CSRF on sign-out.
- **Agency domain, binding and auto-enrollment:** `cya/tests/test_agency_signin.py` covers TEN-5 and TEN-6: both domains must match a verified domain of an active agency (refusals recorded in the routing database), first binding, duplicate and reused addresses, a changed email, inactive accounts, auto-enrollment off and on, and a callback with no agency selected.
- **Accounts and auto-enrollment:** `cya/tests/test_account_administration.py` covers the
  Accounts page: adding and importing accounts, refusals for other domains and ambiguous
  addresses (audited), malformed requests, replay, the Administrator-only rule, binding a created
  account at sign-in, and turning auto-enrollment on and off. The column grant is covered by
  `tests/test_audit_runtime_verify.py`, `tests/test_audit_grants.py` and, with a disposable DBA,
  `cya/tests/test_audit_runtime_db.py`.
- **System administrators:** `cya/routing/test_admin_signin.py` covers separate-domain verification, one-time invite binding, later issuer/subject matching, refusal and successful sign-in auditing, sign-out auditing (including no administrator session), per-request deactivation, first bootstrap, operator recovery attribution and last-admin protection.
- **Database rules:** `cya/tests/test_accounts_db.py` covers the identity-immutability triggers and the setup command.
- **AC-22 scenario:** bound in `cya/accounts/scenario_steps.py`.

The Google side is replaced by `cya.testing.stubs.StubGoogle`; no test reaches Google.

## Google project evidence for agency sign-in (owner-controlled; issue #365)

Agency sign-in for agencies outside the owner's own Workspace needs the Google Cloud project's OAuth consent screen set for an **External** (or production) audience, which Google reviews. App tests are not proof of the console configuration, and Google verification is **not** claimed complete until Google has finished its review. The owner fills in this checklist from the console; record values and dates only, never secrets.

| Item | Owner's record | Date |
|---|---|---|
| Audience: External, publishing status In production (or the stage reached) | External; In production | 2026-12-10 |
| Consent screen app name, support email and developer contact set | Set (Branding page done) | 2026-12-10 |
| Scopes requested: exactly `openid`, `email`, `profile` (the application asks for no others) | Console (owner, 2026-12-10): exactly `openid`, `email` and `profile`, set while the app was in testing. Application: the request asks for exactly `openid email profile` (`cya/accounts/oidc.py`), checked by `cya/tests/test_google_data_scope.py` (`test_sign_in_requests_only_openid_email_and_profile`) | 2026-12-10 |
| Public Privacy Policy link | Entered. The public page answers at `https://www.checkyour.org/privacy` | 2026-12-10 |
| Public Terms of Service link | Entered. The public page answers at `https://www.checkyour.org/terms` | 2026-12-10 |
| Authorized domains | Entered (the public website's domain) | 2026-12-10 |
| Google verification status (submitted, in review, verified) | Branding verified: Google reports "Your branding has been verified and is being shown to users." | 2026-12-10 |
| Rollback: how to return to the Internal client (restore the previous `CYA_GOOGLE_CLIENT_ID`/secret and restart; agency domains stay in the routing database) | Confirmed: the console's Audience page offers "Make internal", which returns the same client to the Internal audience with no server change. Restoring a previous client ID and secret is needed only if the client itself was replaced, and it was not. | 2026-12-10 |

## Manual verification with real accounts (owner decision, option B)

The owner chose dedicated, **non-personal** test accounts in the organization's Workspace for this check ([issue #21](https://github.com/JustApu/CheckYourAmbulance-archive/issues/21), 2026-10-20). No credentials or account details go into the repository, CI or GitHub discussion. Record only pass/fail per step.

1. In the organization's Google Cloud project, create an OAuth client (Web application) with the redirect URI above. Set the variables on a non-production deployment, and configure the [issue #22](https://github.com/JustApu/CheckYourAmbulance-archive/issues/22)/[issue #23](https://github.com/JustApu/CheckYourAmbulance-archive/issues/23) collaborators.
2. Sign in with test account A, a managed account. Expect: signed in; a new user with Crew only; an audit entry.
3. Sign in with a personal Google account. Expect: refused (`not_workspace_account`) and no user created.
4. Suspend test account A in the Workspace Admin console. Within `CYA_SESSION_MAX_AGE`, expect the existing session to end and a new sign-in to be refused by Google. Then restore the account.
5. Deactivate test account A in the application. Expect: the next request is signed out, sign-in is refused (`user_inactive`), and its history is unchanged.
6. Delete the test client secret, or rotate it, after the check.

**Result (2026-10-20/21, also recorded on [PR #43](https://github.com/JustApu/CheckYourAmbulance-archive/pull/43)):**
- **Passed:** sign-in with a managed Workspace account; a signed-in session ending after the bound once the account was suspended (tested with `CYA_SESSION_MAX_AGE=300`); Google refusing the suspended account at sign-in; and in-application deactivation (immediate sign-out, then refusal with attribution kept).
- **Not exercised in this application's code:** sign-in with a personal Google account. The OAuth client's consent screen is "Internal", so Google itself refuses non-organization accounts before the callback. That refusal remains covered by the offline tests (AC-22).
- **Limits:** the check ran with stand-ins for the role granter and audit sink, it does not verify the concrete role/audit adapters now installed by [issue #22](https://github.com/JustApu/CheckYourAmbulance-archive/issues/22)/[issue #23](https://github.com/JustApu/CheckYourAmbulance-archive/issues/23). Those have offline MariaDB coverage; a deployment smoke check with the concrete collaborators remains unperformed here.

**Result (2026-11-10, on the retained Ubuntu 26.04 rehearsal host, with the owner's Internal OAuth client, synthetic data and two dedicated test accounts, A and B; pass or fail only):**
- **Passed:**
  - A managed Workspace account signed in and was provisioned with Crew only, with `USER_PROVISIONED` and `SIGN_IN` `SUCCEEDED` audit entries. The concrete role and audit adapters ran, not stand-ins.
  - The signed-in user used the application through nginx over HTTPS: pages, six saved checks (HTTP 201) and accepted WebSocket connections.
  - The session ended at the bound. With `CYA_SESSION_MAX_AGE=300`, the last request accepted was 298 s after the sign-in and the first rejected one (HTTP 401) was 345 s after it; a save sent after the bound was rejected and not recorded.
  - Google refused a suspended Workspace account, and the account signed in again after it was restored. The refusal is owner-observed (it happens at Google, see below); the later sign-in is in the audit trail.
  - Google refused a personal Google account with its own "can only be used within its organization" page (owner-observed). The application saw a login start and no callback, and created no user and no audit entry.
  - In-application deactivation, through the audited `set_user_active` command: the next request was redirected to sign-in, the next sign-in was refused as `user_inactive`, and the refusal's audit entry carries the correlation ID shown on the refusal page. After the user was reactivated, a sign-in succeeded again (it is in the audit trail), and the user's roles, profile and earlier records were unchanged.
  - A second Workspace account (B) was provisioned in the same way.
- **Found while testing (for operators):**
  - A malformed client secret in `runtime.env` (twice the length of the corrected one) made the code exchange fail; the application recorded a refused sign-in with reason `CODE_REJECTED`, and correcting the value and restarting the service cured it. Check the secret's length and that the line appears once.
  - Requests that arrive while the service restarts get a brief HTTP 502 from nginx, including a sign-in callback.
  - The audit table stores a refusal with outcome `DENIED` (the sink's `REFUSED` is mapped to it) and an upper-case reason code such as `USER_INACTIVE`; the refusal page shows the code in lower case.
  - Google's own refusals (a non-organization account, a suspended account) never reach the application, so they appear in no audit table. A login start without a callback in the proxy log is the only trace.
- **Not recorded here:** rotating or deleting the test client secret (step 6) is the owner's step; the production OAuth client and domain were not verified.
