# Deployment runbook and server hardening

[issue #6](https://github.com/JustApu/CheckYourAmbulance/issues/6). **Draft; the selected Ubuntu host hardening audit and Rocky rehearsal are recorded below. Remaining M5 checks and first-agency operations are listed explicitly; this document does not authorize the pilot.** Implements the operator procedure for [SPEC §17.8](../SPEC.md#178-deployment-secrets-and-recovery-oq-24-issue-16),
DEP-1–DEP-5 and DEP-10. SPEC remains authoritative. This document does not
authorize procurement, production changes, restores or a pilot.

## Readiness and scope

[issue #25](https://github.com/JustApu/CheckYourAmbulance-archive/issues/25)'s M1 implementation and real-Workspace verification are complete.
The historical Docker diagnostics below do not verify the current source or a host deployment. The selected Ubuntu host audit and Rocky Linux rehearsal are recorded in the profiles below. The table identifies which application behaviors have been exercised on a host and which checks remain.

| Gate | Current baseline and required completion |
|---|---|
| Production application server | Built ([issue #24](https://github.com/JustApu/CheckYourAmbulance/issues/24)): uvicorn 0.54.0 with its pure-Python `wsproto` WebSocket protocol is pinned in `requirements/base.txt`, and [Proxy and application service](#proxy-and-application-service) gives the one-process launch command. Do not use Django `runserver` publicly. Rehearsed on Rocky Linux 9 (2026-11-02): one process after restart and reboot, socket reachable only by the proxy. |
| HTTPS recognition | Built ([issue #25](https://github.com/JustApu/CheckYourAmbulance/issues/25)): `CYA_TRUST_PROXY_SSL_HEADER`, `CYA_SSL_REDIRECT` and `CYA_HSTS_SECONDS` (below) recognize HTTPS behind the proxy, redirect to it and send HSTS. All are off by default; enable them only with the proxy rule in [Proxy and application service](#proxy-and-application-service). Rehearsed on Rocky Linux 9 (2026-11-02): HTTPS recognized behind nginx, spoofed forwarding headers overwritten, HSTS observed. |
| Application rate limits | Built for sign-in ([issue #26](https://github.com/JustApu/CheckYourAmbulance/issues/26)): `/auth/login/` and `/auth/callback/` are limited in the application per client address (`CYA_SIGNIN_RATE_LIMIT`, `CYA_SIGNIN_RATE_WINDOW_SECONDS`), in addition to the proxy. Configuration export and template downloads (kit library and vehicle files) are limited in the application too, per route and client address (`CYA_EXPORT_RATE_LIMIT`, default 12, and `CYA_EXPORT_RATE_WINDOW_SECONDS`, default 60; issue #378), using the same limiter, key and shared store as sign-in. If the shared store is unavailable, each process counts on its own, as for sign-in, and the proxy limit still applies. Failing closed instead would block every administrator download whenever the store is down. The proxy also limits them per client address (`cya_export`, 12 requests a minute, burst 10, answering 429; #377). Every export route must apply both layers before it ships. **Evidence, by route:** (1) **sign-in**: rehearsed on Rocky Linux 9 (2026-11-02); both layers answer 429, and spoofed client-address headers do not reset the count. (2) **Export and template downloads, application layer**: #379 tests cover 429 on all four routes, route-isolated counters, spoofed headers, the shared store across limiter instances, and store failure. On 2026-12-03, a throwaway current-main instance on the Ubuntu host tested kit export and template routes over two processes: 12 unauthenticated requests redirected to sign-in (302), then the next three returned 429; the same client shared one count across processes, while another route and client had separate counts ([evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7363686017)). The throwaway app used `CYA_DATABASE_ROLE=schema_owner` because the runtime role cannot yet connect to the routing database (#371); requests were unauthenticated and the limiter ran before the view. No real data or live service was used. The vehicle-file routes remain covered by automated tests. (3) **Export and template downloads, proxy layer**: verified on the Ubuntu app host on 2026-12-02 against the kit-library export endpoint itself: 15 rapid requests gave 11 passes and then 429; the vehicle-file export shares the zone (#377). |
| Rehearsal | Rehearsals on Rocky Linux 9 and the Ubuntu 26.04 host are recorded in the linked [profiles and evidence](#rocky-linux-9-host-profile-rehearsed-2026-11-02). Before the pilot, name the accountable operator (DEP-3), load agency rules and checklists after M6 multi-agency support, and complete production alert-job setup and delivery checks (DEP-12) after first-agency backup go-live. Certificate renewal was rehearsed against ACME staging on the Ubuntu host (2026-12-03): `certbot renew --dry-run --no-random-sleep-on-renew` succeeded in 7 seconds with the certificate unchanged and no hook side effects; the timer and first-failure alert are active. An earlier staging run with `--run-deploy-hooks` exercised the nginx reload successfully and confirmed the served certificate matched the on-disk certificate ([evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7363437983), [hook rehearsal](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7291894476)). The next normal production renewal is routine follow-up, not an M5 completion gate. Issue #8's throwaway-host alert implementation and delivery rehearsal are complete. The owner has decided that key-only SSH with password and keyboard-interactive authentication disabled plus active fail2ban/equivalent repeated-attempt blocking satisfies DEP-10 “restricted SSH” for now; source-network restrictions are optional, periodically reconsidered, and not a release blocker. The deputy may be appointed after the pilot in M7 and is not a pilot or M6 release gate. The owner selected the Ubuntu 26.04 host as the initial production server (2026-11-30; [issue #6 decision](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7284141391)). The project-controlled host firewall is the required enforcement boundary. The Ubuntu audit confirmed UFW denies inbound by default and allows only 22, 80 and 443 on IPv4 and IPv6; external IPv4 checks confirmed only those required ports answered and database/other tested ports did not ([network audit](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7291894476), [host-hardening audit](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336584562)). The host has no global IPv6 address, so external IPv6 reachability could not be tested; its IPv6 firewall rules were verified locally. If the host later receives a global IPv6 address, repeat the external reachability check against the host. Provider-side filtering is optional defense in depth and is not a gate. Keep provider-specific instructions replaceable, with the [replacement-host migration path](#moving-to-a-replacement-host) available for future moves. The Ubuntu host is retained by owner decision; teardown is deferred. |

This issue's runbook scope does not include changing application files; the
application changes above were made under their own issues. Backup jobs and restore measurements
belong to [issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7) ([backup and point-in-time recovery](#backup-and-point-in-time-recovery)), alert delivery to [issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8), paper fallback to [issue #9](https://github.com/JustApu/CheckYourAmbulance/issues/9),
and load/hot-backup/high-availability evaluation to [issue #10](https://github.com/JustApu/CheckYourAmbulance/issues/10).

## Operator preparation and cost envelope

M5 keeps the general procedure provider-neutral. Provider selection and production
deployment approval are deferred to M6; record the selected host as a replaceable
profile so the provider can change without redesigning the application or rewriting
the general procedure. Keep operator and deputy identities private. Name the accountable
operator before the pilot. The deputy may be appointed after the pilot in M7; it is not
a pilot or M6 release gate. Use a supported Linux release with security updates, MariaDB
11.8 (SPEC §17.5, amendment 8.8.0), Python compatible with the pinned Django release, a reverse
proxy and a service manager. Record exact versions privately, including the time-zone rules
(`head -1 /usr/share/zoneinfo/tzdata.zi`, issue #482), and sanitized version/build evidence in the
rehearsal result.

DEP-4 is a **planning figure, not a ceiling**. Initial allocation for evaluating
quotes: VPS USD 15/month, off-host storage USD 7/month, monitoring USD 3/month,
total USD 25/month. These are allocation estimates, not vendor prices or a
capacity guarantee. Before procurement obtain current quotes including tax,
backup/log retention (30 daily and 12 monthly full backups plus associated
logs), transfer/restore charges, DNS and any certificate automation cost. Size
storage using measured growth and [issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7)'s rehearsal, not the allocation.
Account for donations explicitly; ask the owner to decide material differences.
No provider or paid service is selected by this draft.

## Host and network preparation

Perform the first installation only on an isolated throwaway host with
synthetic data. Host package installation and firewall/service changes are
operator actions; this draft has not performed them on the developer machine.

1. Establish individually attributable, key-based administrative SSH. Disable
   password and keyboard-interactive authentication. Require fail2ban or an
   equivalent control against repeated authentication attempts, and verify it is
   active. Do not share private keys. Source-IP, VPN or bastion restrictions are
   deferred by owner decision, are not a release blocker, and should be reconsidered
   periodically. Use a separate synthetic deputy account for rehearsal; appointment
   of a human deputy is deferred to M7. Verify a second key login before changing access. A provider recovery console may be documented as an optional fallback, but host hardening must not depend on provider-managed firewall or access-control settings.
2. Apply supported OS security updates before deploying. Schedule subsequent
   patch review, reboot windows and a deputy check. Rehearse updates before
   production, retaining the prior release and an owner-authorized recovery path.
3. Run the application as a dedicated non-login, unprivileged service identity.
   Keep release code and the virtual environment unwritable by that identity;
   do not give it sudo, database administration or container-host control.
4. Synchronize the host clock and check UTC timestamps after restart. Application
   connections also enforce UTC and strict database modes; do not disable them.
5. Bind the app upstream to loopback or a permission-restricted Unix socket and
   MariaDB to `127.0.0.1`. Deny remote database/app ports, including IPv6. When
   containers are eventually selected, verify actual published ports and firewall
   behavior; the development compose file is not a production deployment.
6. Keep a verified recovery path, such as a provider console or an owner-authorized rollback timer, while changing host firewall or SSH settings. This is an operational precaution, not a firewall security control or completion gate. Enforce the inbound policy on the project-controlled host firewall: deny
   inbound by default and allow only HTTPS (443), SSH (22), and HTTP (80) solely
   for ACME HTTP-01 challenges (step 7). Apply the host rules to IPv4 and IPv6
   where enabled. Provider-side filtering is optional defense in depth and is
   never a substitute for host controls or a completion gate. Verify the
   effective host firewall rules and externally reachable services; record the
   tested address family. If the host has no global IPv6 address, record that
   and keep the host's IPv6 firewall rules configured for any later assignment.
7. Use automated certificate renewal. DEP-10 (SPEC 1.23.0, [issue #48](https://github.com/JustApu/CheckYourAmbulance/issues/48)) admits
   port 80 solely for ACME HTTP-01: the proxy answers only
   `/.well-known/acme-challenge/` there and permanently redirects every other request
   to HTTPS, never serving application content over HTTP. DNS-01 with narrowly scoped
   DNS credentials, protected like other secrets, keeps port 80 closed instead.
   The M5 ACME staging renewal rehearsal passed on the Ubuntu host (2026-12-03):
   `certbot renew --dry-run --no-random-sleep-on-renew` succeeded in 7 seconds,
   leaving the certificate unchanged; the timer and first-failure alert are
   active ([evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7363437983)).
   An earlier staging run with `--run-deploy-hooks` reloaded nginx cleanly and
   confirmed the served certificate matched the file ([hook rehearsal](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7291894476)).
   Do not wait for a normal production renewal to close M5; observe it when due
   during routine operations. Repeat the staging rehearsal if the renewal
   configuration or hooks change. Certbot's dry-run uses staging and does not
   save the test certificate; pre/post hooks run by default, while deploy hooks
   require an explicit flag. Check the installed Certbot help before testing
   deploy hooks. [Certbot documentation](https://eff-certbot.readthedocs.io/en/stable/man/certbot.html).

**DNS filtering on crew devices and networks (owner phone check, 2026-11-17).** Ad- and
threat-blocking DNS can refuse the agency's app domain, most often because the domain is
newly registered or uncategorized. On a phone with such a filter, the app simply does not
load. Before go-live, ask the agency whether its phones or station networks use DNS
filtering. If they do, have the app's domain allowlisted in each filter (or in the managed
device profile) and test from one filtered phone. Turning the filter off is not the fix.

Use the chosen distribution's versioned installation and firewall documentation
when making a concrete host profile; do not guess package names, firewall commands or
unit names. The [Rocky Linux 9 host profile](#rocky-linux-9-host-profile-rehearsed-2026-11-02)
below was verified on a throwaway host, and the [Ubuntu 26.04 host profile](#ubuntu-2604-host-profile-rehearsed-2026-11-03-and-on-a-rebuilt-host-2026-11-09)
on another (with MariaDB 11.8, allowed by SPEC §17.5 since 1.25.0).

## Secrets and service configuration

Use a root-owned directory outside the checkout and web root, for example
`/etc/check-your-ambulance/` (0700), with separate mode-0600 runtime and migration
environment files owned by root. Do not put credentials in command arguments,
shell history, source, screenshots, logs or GitHub. Populate through the
operator's secure credential channel. Use different secrets on the rehearsal
host and production. Do not read or copy the repository's runtime `data/`.

The service manager may load the runtime file for a service running as the
unprivileged application identity; for systemd this is `EnvironmentFile=`.
The application cannot read a root-only file directly. Environment values are
still available to the child process: restrict process inspection and service
administration, disable diagnostic environment dumps and protect crash reports.
Use the service manager's documented file syntax; do not shell-source the file
or share it with the reverse proxy. The application does not load dotenv files.

systemd recommends its credential facilities instead of environment variables
for secrets. The current app consumes environment variables only; a reviewed
credential-loading integration is preferable before production. Never place
secret values in a world-readable unit's `Environment=` directive. This draft
does not claim a root-only source file prevents exposure by the running process.

| Setting read by current application | Required deployment value |
|---|---|
| `CYA_SECRET_KEY` | Unique, long random production key, generated privately |
| `CYA_DEBUG` | `0` |
| `CYA_ALLOWED_HOSTS` | Exact approved hostname(s), comma-separated; no wildcard |
| `CYA_DB_HOST`, `CYA_DB_PORT` | `127.0.0.1`, selected local port (normally `3306`) |
| `CYA_ROUTING_DB_NAME` | The routing database (default `cya_routing`). Agency databases are not configured here: each is named `cyaa<32 hex>` and selected per request (SPEC TEN-4) |
| `CYA_DB_USER`, `CYA_DB_PASSWORD` | Runtime file: the routing database's own runtime login, which holds `SELECT` on `routing_agency`, `SELECT`, `INSERT` on the append-only routing audit tables `routing_audit_event`, `routing_audit_outbox` and `routing_audit_delivery` and the append-only troubleshooting tables `routing_troubleshoot_access`, `routing_troubleshoot_end` and `routing_troubleshoot_request`, and `SELECT`, `INSERT`, `UPDATE` on `routing_system_administrator` for audited lifecycle commands (see [Routing runtime login](#routing-runtime-login-issue-371)). Each agency's login comes from `CYA_AGENCY_CREDENTIALS_DIR`. Owner credentials only in protected maintenance context |
| `CYA_DATABASE_ROLE` | `runtime` for the app; `schema_owner` only for maintenance commands |
| `CYA_GOOGLE_CLIENT_ID`, `CYA_GOOGLE_CLIENT_SECRET`, `CYA_GOOGLE_HOSTED_DOMAIN`, `CYA_GOOGLE_REDIRECT_URI` | Organization-owned OAuth configuration; exact HTTPS callback `/auth/callback/`. `CYA_GOOGLE_HOSTED_DOMAIN` is optional and only a hint to Google's account chooser; since email-first sign-in ([issue #549](https://github.com/JustApu/CheckYourAmbulance/issues/549), AUTH-7) agency sign-in sends the typed address's domain instead, so the setting no longer affects it: since [issue #365](https://github.com/JustApu/CheckYourAmbulance/issues/365), an agency user can sign in only with a Workspace domain verified for an active agency in the system-administration console (TEN-5), so verify each agency's domain before deploying #365 |
| `CYA_SYSTEM_ADMIN_DOMAIN` | The Google Workspace domain for the separately configured system-administrator identity |
| `CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_ID`, `CYA_SYSTEM_ADMIN_GOOGLE_CLIENT_SECRET` | OAuth Web application client for system-administrator sign-in. It may be the agency sign-in client itself, with user type External and both callbacks registered (owner decision 2026-12-11; the go-live host runs this way). Each sign-in keeps its own callback and its own account checks |
| `CYA_SYSTEM_ADMIN_GOOGLE_REDIRECT_URI` | Exact HTTPS callback `/system-admin/callback/` registered on that client |
| `CYA_SYSTEM_ADMIN_OIDC_PROVIDER` | Optional provider factory; defaults to `cya.routing.admin_signin.system_admin_google_provider` |
| `CYA_SESSION_MAX_AGE` | Explicitly chosen revocation bound in seconds; current range 300–86400, default 28800 |
| `CYA_LATE_COMPLETION_HOURS` | `w_late` (SPEC SCH-2/SCH-3): hours after an obligation's grace deadline that a late check may still complete it; default 12, allowed 0–168 (0 turns late completion off) |
| `CYA_CURRENT_FACTS_CACHE_ROWS` | Decoded obligation-projection rows each worker process keeps for current checklist and readiness reads (issue #99); default 50000, allowed 0–1000000 (0 turns it off). About 2.6 KB per row on the local synthetic set, so the default bounds it near 130 MB per worker; a page with more rows than this still answers correctly but gains less. On the Rocky rehearsal set a worker's peak memory under 1× load fell from about 1.2 GB to 0.6–0.7 GB with the cache, because rows are no longer decoded on every read (issue #99) |
| `CYA_CURRENT_STATES_CACHE_ROWS` | Evaluated states of those rows each worker process keeps for the readiness picture (issue #278 Part I); default 50000, allowed 0–1000000 (0 turns it off). An entry is used only while its state cannot change, so the setting bounds memory, never correctness. Entries share the facts cache's evidence objects; on the Rocky rehearsal set (about 24,000 rows per picture) the application's peak memory under 1× load did not grow with the cache (issue #278 Part I) |
| `CYA_READINESS_SHARED_PICTURE_SECONDS` | How old a shared fleet-readiness picture a live panel re-read may show (SPEC 8.4.0 §17.3, issue #278 Part J); default 15, allowed 0–15 (0 turns sharing off). With `CYA_SHARED_STORE_URL` set, the picture lives in the shared store, so every process shares it; otherwise each process keeps its own. A shared-store failure only means each read computes its own picture |
| `CYA_PUBLIC_BASE_URL` | Public HTTPS base URL used for email deep links; unset sends a bare path |
| `CYA_NOTIFICATION_SENDER` | Optional override for the email sender (a dotted path to a factory). Unset: an organization's saved Outgoing-mail relay takes precedence; otherwise a configured app-host default MTA is used (DEP-13, issue #338) |
| `CYA_MAIL_DEFAULT_FROM` | Optional From address for the default MTA path. Unset or empty disables that path and leaves relay-less email queued; set only after the local MTA is verified and the queued-email dry run is reviewed |
| `CYA_NOTIFICATION_MAX_ATTEMPTS` | Attempts before `GAVE_UP`; default 5, allowed 1–20 |
| `CYA_NOTIFICATION_RETRY_SECONDS` | Base retry delay, doubled per attempt; default 60 seconds, allowed 1–86400 |
| `CYA_ROUTING_AUDIT_ALERT_MINUTES` | How long a routing audit event may wait for its agency's audit log before `deliver_routing_audit` fails its run and alerts (TEN-9, issue #368); default 60 minutes, allowed 1–10080 |
| `CYA_MAIL_RELAY_KEY` | Fernet key for the outgoing-mail relay password (SPEC DEP-10 exception, DEP-13). Generate privately with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` and keep it only in the root-owned runtime file, and in the schema owner's environment where a release step or a schema-owner job needs it (the server relay migration; the zone-change notices of `apply_zone_changes`). Rotating it means re-entering the relay password on **Administration → Outgoing mail**. Not needed when the relay authenticates by IP address |
| `CYA_LIVE_MAX_CONNECTIONS_PER_USER` | WebSocket connection limit per user per process; default 4, allowed 1–32 |
| `CYA_LIVE_AUTH_RECHECK_SECONDS` | WebSocket authorization recheck interval; default 60 seconds, allowed 10–300 |
| `CYA_VIEW_AS_LIVE_RECHECK_SECONDS` | The bound within which a view-as WebSocket closes when its close message is dropped (TEN-15): it checks its access every half of this, and a check that takes longer than the other half closes the connection; default 2 seconds, allowed 1–2, the bound SPEC TEN-15 sets for a lost close message |
| `CYA_TRUST_PROXY_SSL_HEADER` | `1`, only with the proxy rule below (the proxy overwrites `X-Forwarded-Proto` and the app is reachable only through it); default `0` |
| `CYA_SSL_REDIRECT` | `1`; needs `CYA_TRUST_PROXY_SSL_HEADER=1` (startup refuses it otherwise); default `0` |
| `CYA_SIGNIN_RATE_LIMIT` | Sign-in requests allowed per route and client address per window; default 30, allowed 1–1000. Size it for a whole crew signing in from one station address |
| `CYA_SIGNIN_RATE_WINDOW_SECONDS` | The limit's window; default 60 seconds, allowed 1–3600 |
| `CYA_CONTACT_INTAKE_KEY` | Secret (TEN-16, [issue #425](https://github.com/JustApu/CheckYourAmbulance/issues/425)): the key the website's contact handler sends as `Authorization: Bearer <key>` to `POST /intake/contact/`; the same value is held in the website host's own configuration, never in the repository. At least 32 characters. Unset or empty, the intake refuses every request |
| `CYA_CONTACT_INTAKE_RATE_LIMIT` | Contact intake requests allowed per client address per window; default 20, allowed 1–1000 |
| `CYA_CONTACT_INTAKE_RATE_WINDOW_SECONDS` | The intake limit's window; default 60 seconds, allowed 1–3600 |
| `CYA_SUPPORT_SENDER` | From address of a reply to a contact ticket, sent through the app host's local sending-only MTA (DEP-13). Unset or empty, replies are refused with `REPLY_SENDER_NOT_CONFIGURED` |
| `CYA_CONTACT_INTAKE_URL` | The in-app contact form's target (SPEC 15.7.0 TEN-16, [issue #539](https://github.com/JustApu/CheckYourAmbulance/issues/539)): this app's own `https://…/intake/contact/` address. The app's server posts each in-app message there with `CYA_CONTACT_INTAKE_KEY`, in a request of its own (TEN-4). Must start with `https://`. All in-app messages come from this one server, so they share the intake's per-address limit (`CYA_CONTACT_INTAKE_RATE_LIMIT`). Unset, in-app messages reach only the team inbox, and no ticket is created |
| `CYA_CONTACT_TEAM_INBOX` | The team inbox that receives each in-app contact message by email, as the website's handler does (SPEC 15.7.0). It still goes when the intake fails. Unset, no team email is sent |
| `CYA_CONTACT_USER_RATE_LIMIT` | In-app contact messages one user may send per hour (default 5, 1–100) |
| `CYA_HSTS_SECONDS` | Start at `300`, raise only after HTTPS sign-in, callback and form posts are checked; allowed 0–63072000, default 0 (off); needs `CYA_TRUST_PROXY_SSL_HEADER=1`. Subdomains and preload stay off unless the owner approves them |

Register the callback and verify managed-account behavior using the
[sign-in procedure](google-workspace-signin.md#configuration) and [issue #25](https://github.com/JustApu/CheckYourAmbulance-archive/issues/25).
System-administrator sign-in uses its own callback, with its own OAuth client or the agency
sign-in client (see the table above); see the
[system-administrator procedure](google-workspace-signin.md#separate-system-administrator-mode-ten-8-issue-366).
Do not substitute offline identity stubs for real-Workspace verification.

System-administrator recovery only adds a new administrator entry; it refuses an
email that already has an entry. If a Workspace account is recreated with a new
Google subject, that existing email cannot be rebound through recovery. Rebinding
requires a separately reviewed, owner-authorized procedure; do not delete or
rewrite the administrator row as an ad hoc recovery step.

Rotate secrets yearly, on operator change and on suspected exposure (DEP-10).
Privately inventory OAuth, database, session-signing, DNS, backup-store and selected
notification-transport credentials. Include the shared-store password (`CYA_SHARED_STORE_PASSWORD`),
the relay encryption key (`CYA_MAIL_RELAY_KEY`), and the provider-issued off-host backup-store
access key/secret wherever each is held. `CYA_NOTIFICATION_SENDER` selects a factory; it is not
itself a credential. The repository defines no provider-specific email credential variables, so
document the chosen sender's exact settings and put its credentials in the protected runtime
configuration. Stage new values through
their owning service, update the protected files,
restart affected services to clear old connections, verify sign-in and audited
writes, then revoke superseded credentials. Never log values to prove rotation.
Changing the Django signing key without retaining old keys invalidates sessions;
plan reauthentication. Rotate the schema-owner **password**, never drop or
rename the trigger DEFINER account. On suspected compromise, contain access
first and involve the owner; do not retain a compromised signing key for comfort.

### Routing runtime login (issue #371)

The runtime file's `CYA_DB_USER` connects to the routing database (`CYA_ROUTING_DB_NAME`). It
reads `routing_agency`: which agency a session belongs to, the agency's fence, and the shared
lease every request holds on its agency's row (`SELECT … LOCK IN SHARE MODE`, which needs no more
than `SELECT`). It may also append to the routing audit log, `routing_audit_event`, its outbox,
`routing_audit_outbox`, and the outbox's delivery records, `routing_audit_delivery`
([issue #368](https://github.com/JustApu/CheckYourAmbulance/issues/368)), whose triggers refuse
any update or delete. It also records system administrators' troubleshooting access and its end
in `routing_troubleshoot_access` and `routing_troubleshoot_end`
([issue #369](https://github.com/JustApu/CheckYourAmbulance/issues/369)), and the requests made
while viewing as a user in `routing_troubleshoot_request`
([issue #415](https://github.com/JustApu/CheckYourAmbulance/issues/415)), which are append-only
in the same way. Agency offboarding ([issue #335](https://github.com/JustApu/CheckYourAmbulance/issues/335)) records each start in
`routing_agency_offboarding` and its end in `routing_agency_offboarding_end`, also append-only,
whose triggers (not the login) change the agency's state. So it holds `SELECT` on
`routing_agency`, `SELECT` and `INSERT` on those eight
append-only tables, and `SELECT`, `INSERT` and `UPDATE` on `routing_system_administrator`
for audited TEN-8 lifecycle changes, and nothing else:

- **Install:** the DBA creates the account, then runs
  `manage.py audit_runtime_grants --routing --user <account> --host <account host>` in the
  schema-owner role, with `--dry-run` first to print the `GRANT` statements. It grants only
  those privileges, never revokes, and refuses (granting nothing) an account that is missing or already
  holds anything else. Rerunning it changes nothing.
- **Verified on every connection:** in `CYA_DATABASE_ROLE=runtime` the application refuses a
  connection to the routing database whose login holds any other privilege, a grant on any other
  database, a role or `WITH GRANT OPTION`. `manage.py verify_audit_runtime` runs the same check.
- **Never an agency's login:** an account named like an agency's runtime account (`cyar` and 32
  hex characters) is refused as the routing login, both by `--routing` and on connect. Keep the
  two kinds of login separate.
- Without `--routing` and without an agency selected, `audit_runtime_grants` now refuses. For an
  agency's own runtime account, run it through `for_agencies` (see
  [Database setup and migrations](#database-setup-and-migrations)).

### Agency runtime credentials (SPEC 9.0.0 TEN-10, issue #363)

`manage.py provision_agency` writes these files for new agencies, and
`manage.py copy_synthetic_database` for the synthetic test agency (#371) (see [Provisioning an agency](#provisioning-an-agency-spec-900-ten-10-issue-364)). Each
agency database has its own runtime account, so the application reads that account's login per
agency instead of from `runtime.env`. Set `CYA_AGENCY_CREDENTIALS_DIR` in the runtime environment
file to a directory such as `/etc/cya-agencies`. Not a folder inside the root-only `0700`
configuration directory: the service user must be able to reach the file, and cannot traverse
that directory (the #371 cutover's first copy was refused for this). For each agency database, put
the file `<database name>.env` in it, for example `cyaa<32 hex>.env`. The file holds exactly two
lines, `CYA_DB_USER=<account>` and `CYA_DB_PASSWORD=<password>`.

- **Directory:** a real directory owned by `root` (or the service user), with no group or other
  write permission. For example: `install -d -o root -g <service group> -m 0750 <dir>`.
- **Root readers:** a process run as root that opens an agency database reads that agency's
  file (#439). A root process may read a file the service user owns, but only when the directory
  is owned by root, as in the example above. (Since #445 the host-alert relay export reads only
  the routing database.)
- **Each file:** a regular file (not a symlink), owned by the **service user**, mode `0400` or
  `0600`. For example: `install -o <service user> -g <service group> -m 0400 <file> <dir>/`.
- **Fails closed:** the application refuses the agency's connection if the directory or the file
  is missing, a symlink, owned by anyone else, writable by group or others, or holds anything
  other than those two keys (`cya.routing.context.runtime_credentials`).
- **Separation:** the schema-owner environment keeps its single login, used only for migrations.
  Credentials never go in the routing database.

### Provisioning an agency (SPEC 9.0.0 TEN-10, issue #364)

`manage.py provision_agency` creates a new agency. It runs only with `CYA_DATABASE_ROLE=schema_owner`,
from the protected maintenance environment, never from the web interface. In order, it:

1. refuses the agency if the launch gate is closed (#372) and another production agency that is not
   closed exists, so suspended agencies still count. Synthetic agencies never count. The gate is the code constant
   `cya.routing.launch_gate.MULTI_AGENCY_GATE_PASSED`; it changes only through a reviewed change.
   **The gate passed on 2026-12-10** (#372: every gate has its evidence and the owner confirmed
   that a second agency may be enabled), so this refusal no longer applies.
   It also refuses any new agency once the host already holds **50 agencies that are not
   closed**, synthetic ones included (`cya.routing.capacity.MAX_SUPPORTED_AGENCIES`; owner
   decision 2026-12-03, [#370](https://github.com/JustApu/CheckYourAmbulance/issues/370)). The
   binary-log prune job was sized for that many; see
   [Retention and pruning](#retention-and-pruning-dep-8-ten-14). The dry run checks both rules,
   and the routing write checks the cap again;
2. creates the database `cyaa<32 hex>` with `utf8mb4_unicode_ci`, and refuses one that already exists;
3. runs its migrations;
4. writes its one organization row, whose id is the agency id, and the first agency
   administrator as an **unbound** account: it holds the email you name and cannot sign in until
   its first verified sign-in binds it (#365);
5. creates the agency's own runtime account `cyar<32 hex>@<runtime host>`, refusing one that
   already exists, with table grants on that database only;
6. checks that the account reaches no other database, both from its grants (and the `PUBLIC`
   role's) and by logging in as it: `SHOW DATABASES` must list only its own database;
7. writes its credentials file `<database name>.env` in `CYA_AGENCY_CREDENTIALS_DIR`, owned by the
   service user, mode `0600`, created exclusively, then reads it back **as the service user**
   with the application's own reader;
8. writes the routing entry last, so the application never sees a partial agency.

One provisioning runs at a time (a MariaDB named lock). If any step fails, everything the run
created is removed in reverse and the command says so. A database or account that already
existed is never adopted or dropped. If cleanup itself fails, the command names what is left;
remove those by hand before retrying. Errors are reported by type only, never with their text.

**Before the first run:**
- **Schema-owner privileges.** Beyond what migrations need, the schema owner needs:
  - on `` `cyaa%`.* ``, the privileges its migrations use on the existing database, plus
    `GRANT OPTION`, so it can create agency databases and grant the runtime tables. `%` is
    intended here: TEN-4 names are `cyaa` and 32 hex characters, with no `_`;
  - global `CREATE USER`, to create, and on failure drop, the runtime account;
  - read access to the `mysql` system tables that `SHOW GRANTS FOR` another account requires.

  CI runs these tests as MariaDB `root`. The first production agency (2026-12-11) was
  provisioned with exactly this set; the schema owner held, besides `ALL PRIVILEGES` on the
  routing database:

  ```sql
  GRANT ALL PRIVILEGES ON `cyaa%`.* TO <schema owner> WITH GRANT OPTION;
  GRANT CREATE USER ON *.* TO <schema owner>;
  GRANT SELECT ON `mysql`.* TO <schema owner>;
  ```
- **Credentials directory.** It is owned by `root`, not writable by group or others, and the
  service user must be able to traverse it. For example: `install -d -o root -g <service group> -m 0750 <dir>`.
  Provisioning refuses if the service user cannot read the file back.
- **As root, name the service user** with `--service-user <service user>`. Root is refused
  without it, and the service user may not be root. Run as the service user itself, the option
  is not needed.

**Run it.** Dry run first; it checks the request, the names and the launch gate, and writes nothing:

```sh
local/venv/bin/python manage.py provision_agency --name "<agency name>" --time-zone <IANA zone> \
    --runtime-host <host the application connects from> --admin-email <administrator email> \
    --module vehicle_checks --service-user <service user> --dry-run
```

Name each of the agency's modules with `--module` (SPEC 16.0.0 TEN-7): `vehicle_checks` is
Ambulance checks and `inventory` is Inventory. At least one is required, and there is no default.

Then run the same command without `--dry-run`. It prints the agency id, database and runtime
account. A synthetic test agency takes `--synthetic`, and its name must start with
"Synthetic test agency"; a production agency's name must not.

Choose `--time-zone` carefully: it is the agency's IANA zone (SPEC TIME-5, issue #477), and every
page its users see shows times in it (TIME-6). Neither the console nor the agency's Administrators can
change it; a later change needs the operator procedure below
([Changing an agency's time zone](#changing-an-agencys-time-zone-spec-1510-time-5-issue-481)). The
routing entry keeps a copy of it (issue #484), so the agency's page in the system-administration
console shows it, read-only, in every state, closed included.

**Time-zone rules** (issue #482). A change in daylight-saving law reaches the app through the IANA
time-zone database, not by changing an agency's zone. Python reads the operating system's rules
(`/usr/share/zoneinfo`, the `tzdata` package), so keep that package current with security updates.
Obligations already generated within the 48-hour horizon (TIME-1) were computed under the rules in
force when they were generated. After an update that changes the rules of an agency's zone, run
`generate_obligations` for that agency; it revisits the due instants in its window
([obligation generation](obligation-generation.md)), retires the pending occurrences computed under
the old rules and creates them at the same local wall time under the new ones (a test proves it,
issue #482). Run it with `--dry-run` first and read what it would change. Each deploy records the
installed rules' version, the first line of `/usr/share/zoneinfo/tzdata.zi` (for example
`# version 2026f`), with the other versions in the private record. The host monitor alerts when
those rules are more than a year old (see [Operations alerts](#operations-alerts-spec-dep-13-issue-8)).
Browsers convert times on agency pages with their own copy of the rules; server-rendered pages are
authoritative. Each agency page carries the zone's offsets under the server's rules over the past
and next year (`cya/shell/zone_rules.py`); a browser whose rules disagree converts no time on the
page, refuses entered times with "This browser's time-zone rules are out of date", and logs one
console warning (TIME-6). A user who reports that message needs an updated browser, not a server
change.

**Setting up an agency is two steps** ([issue #49](https://github.com/JustApu/CheckYourAmbulance/issues/49)).
Provisioning alone lets no one in: an agency user can sign in only with a Google Workspace domain
verified for that agency (TEN-5). Do both steps, in this order:

1. **Provision the agency** (the operator, in the schema-owner role). Run `provision_agency` as
   above, dry run first. In `--admin-email`, name the first administrator's address on the
   agency's own Workspace domain. Note the agency id it prints.
2. **Verify the agency's Workspace domain** (a system administrator, in the console). On
   **Agencies** (`/system-admin/agencies/`), open the new agency, add its domain under
   **Sign-in domains**, publish the TXT record the page shows, then check it; see
   [Agency domain registration](google-workspace-signin.md#agency-domain-registration-ten-2ten-8-issue-367).

Until step 2 passes, every sign-in to the agency is refused, the first administrator's included.
Then the first administrator signs in with Google, and that first verified sign-in binds their
account. From the agency's own administration pages they add the agency's users or turn on
auto-enrollment; see
[Agency accounts and auto-enrollment](google-workspace-signin.md#agency-accounts-and-auto-enrollment-ten-6-issue-365).
Google Workspace is the only identity provider for agencies in this release.

### Requests from the console (SPEC 15.0.0 TEN-10, issue #478)

From SPEC 15.0.0, a system administrator may also request a new agency in the
system-administration console: **Agencies**, then **Request a new agency**
(`/system-admin/agencies/requests/`). The form takes the agency's name, its IANA time zone, the
first administrator's email and whether it is a synthetic test agency, and checks them as the dry
run does, launch gate and capacity included; a refused request is recorded and nothing is
queued. The page lists the requests as Queued (awaiting an operator's approval, or approved),
Running, Done, Refused, Failed, Needs operator or Cancelled. A Queued request can be cancelled, and a Failed one retried (the same request, so the
same agency id). A Done request links to the new agency's page for its domains. The web
application only
records the request; it never runs a provisioning step and gains no right to create databases or
accounts, grant privileges or read the credentials directory. The **provisioning job**,
`manage.py run_provisioning`, runs requests with the same steps as `provision_agency`, one at a
time, as root in the schema-owner role, but only requests an operator has approved (SPEC 15.3.0,
below). Each pass:

1. finishes every cleanup *intent* a stop left without an *outcome* (below);
2. reconciles each request it left **Running**: **Done** if the agency's routing entry exists;
   otherwise it removes what the interrupted run left (credentials file, runtime account,
   database, each only if present) and marks the request **Failed** ("the run was
   interrupted"), or **Needs operator** if a removal fails;
3. runs approved queued requests, oldest first, and records **Done**, **Refused** (a check failed at
   that time), **Failed** (with a short reason; everything the run created was removed) or
   **Needs operator** (a removal failed).

**Cleanup records.** Every removal of something a run created is recorded in the routing audit
log in two steps, each committed before the next action: `PROVISIONING_CLEANUP_INTENT` (target
the request) before it, written only for an item that is present, and
`PROVISIONING_CLEANUP_OUTCOME` (target the intent: `REMOVED`, `REMOVED_AFTER_STOP` or
`NOT_REMOVED`) after it. The job's start and outcome are `PROVISIONING_REQUEST_START` and
`PROVISIONING_REQUEST_FINISH`. None of these name the administrator's email or hold an error's
text; the job's log names errors by class and, for a failed run, gives a correlation id.

**Approve a request** (SPEC 15.3.0). The job runs a queued request only once an operator has
approved it on the server. The web application's database login can read an approval but never
record one, so a request that reached the routing database any other way than through the console
still never runs. Before approving, confirm the request with the system administrator who made it,
outside the console. As root with `owner.env`, like the job:

```sh
local/venv/bin/python manage.py approve_provisioning_request --list
local/venv/bin/python manage.py approve_provisioning_request --request <request id> --show
local/venv/bin/python manage.py approve_provisioning_request --request <request id>     --operator "<your name>: <why>"
```

`--list` and `--show` change nothing. Approving records `PROVISIONING_REQUEST_APPROVE` (actor
kind operator, with the `--operator` text) in the routing audit log with the approval, and the
console then shows the request as approved; the job runs it at its next pass. Only a Queued
request can be approved, once. The approval stays with the request: a Failed request a system
administrator retries runs again without a new approval. A request never approved stays Queued
until it is approved or cancelled in the console.

**Install the job** (owner's deployment go-ahead first). On the application host, as root:

```sh
install -m 0600 /dev/null /etc/check-your-ambulance/provisioning.env
printf 'CYA_PROVISION_RUNTIME_HOST=%s\nCYA_PROVISION_SERVICE_USER=%s\n' \
    '<host the application connects from>' '<service user>' \
    > /etc/check-your-ambulance/provisioning.env
install -m 0644 deploy/rocky9/cya-provisioning.service deploy/rocky9/cya-provisioning.timer \
    /etc/systemd/system/
systemctl daemon-reload
systemctl start cya-provisioning.service
journalctl -u cya-provisioning.service -n 20 --no-pager   # "no requests" on a quiet host
systemctl enable --now cya-provisioning.timer
```

The values are the ones `provision_agency` takes as `--runtime-host` and `--service-user`, and
the schema owner needs the privileges listed under "Before the first run" above. Add
`cya-provisioning.service` to the `jobs` in `monitor.json` (the example lists it): the unit fails,
and DEP-13 alerts, when a request was marked Needs operator or a cleanup removal failed in that
run. The timer runs a pass every minute; the command holds a MariaDB named lock, so passes never
overlap.

**The unit sets no `User=`.** It runs as root by default. On systemd 259 (Ubuntu 26.04), an
explicit `User=root` together with `NoNewPrivileges=yes` and `PrivateDevices=yes` starts the
service without `CAP_SETUID`. The credentials read-back (step 7 above) then cannot drop to the
service user, and every request fails at "credentials file" and is cleaned up
([#517](https://github.com/JustApu/CheckYourAmbulance/pull/517)). Keep the line out when adapting the unit. While a pass runs,
`grep CapEff /proc/<job pid>/status` must show bit 7 (`0x80`) set.

**Duration.** A request takes about as long as the new agency's migrations, and shows
**Running** meanwhile: about 12 minutes on the go-live host's network-backed database disk
(2026-12-11), against under 3 minutes on local disk in the [#501](https://github.com/JustApu/CheckYourAmbulance/issues/501) rehearsal.

**A request marked Needs operator.** Read the job's log for the request id and the correlation
id, fix the cause, then remove what remains and mark the request Failed:

```sh
local/venv/bin/python manage.py clean_up_provisioning_request --request <request id> \
    --operator "<your name>: <why>"
```

Run it as root with `owner.env`, like the job; it waits for no job, but refuses while a pass
holds the lock. It completes any open intent first, records each removal the same way, and marks
the request Failed only when nothing remains, so a system administrator can retry it. If
something still remains, the request stays Needs operator and the command exits non-zero.

### Changing an agency's time zone (SPEC 15.1.0 TIME-5, issue #481)

Only this procedure changes an agency's zone after setup. Run it on the server, in the schema-owner
role, like `provision_agency`. Every command takes the agency id; `--reason` is required (1 to 500
characters) and is kept in both audit logs.

1. **Dry run first.** Example (synthetic agency id):

   ```bash
   python manage.py change_agency_zone --agency 00000000-0000-4000-8000-000000000000 \
       --zone America/New_York --effective-at 2027-01-05T09:00:00+00:00 \
       --reason "The station moved to Eastern time." --dry-run
   ```

   It writes nothing. It prints a `revision:` line for each schedule slot and for the check schedule
   of each asset (the next revision, at the same local wall time in the new zone, effective at the
   instant) and a `retire:` line for each obligation that would be retired as things stand now: a routine obligation due after the
   instant that no one has acted on (no determination, check or seal link) and whose due instant
   is not an occurrence of its slot's new revision. The next generation run creates the
   inspections again under the new revisions.
2. **Record the change.** Run the same command without `--dry-run`. `--effective-at` is `now` or
   an ISO 8601 instant with a UTC offset, not in the past. The command refuses a name that is not
   an IANA zone, the agency's current zone, an agency that is not active or suspended, an agency
   that already has a pending change (at most one), a routing entry whose zone differs from the
   agency's (inspect it first), and an instant at or before which a slot or an asset's check
   schedule already has a later revision: publish no future revision, or choose a later instant. The
   refusal names the first 20 of them. The change is recorded as Pending in the routing database, with its operation id, audited
   (`AGENCY_ZONE_CHANGE_RECORDED`).
   - With `now` the command then applies it at once and prints `applied at ...`.
   - With a later instant, `apply_zone_changes` applies it at that instant (below).
3. **Cancel** a pending change, until its fence is raised:
   `change_agency_zone --agency <id> --cancel --reason "..."` (audited,
   `AGENCY_ZONE_CHANGE_CANCELLED`). Once its fence is up, or once the agency's database has the
   change, it can no longer be cancelled; the run completes it. A cancellation waits up to 60
   seconds for a zone-change run (or a notice being sent) to finish, so it never lands while the
   change's notice is going out; if a run is still in progress, it is refused
   (`zone_job_busy`) and nothing changes: run it again.

**What applying does.** The run raises the agency's maintenance fence for the change (holder
`ZONE` with its operation id, audited `AGENCY_ZONE_FENCE_ON`) and waits out the drain, as before a
migration. While the fence is up the agency's users are refused and recurring jobs skip it, so do
it at a quiet time; it normally takes seconds. Under the agency's lock it then commits one
transaction in the agency's database (command `SCHEDULE_ZONE_CHANGE`, service identity
`operator.zone_change`: the zone, each schedule's new revision, the retirements and an audit event
naming the operation, both zones, the instant, the reason and the revisions), and then one routing
transaction that copies the zone to the routing entry, marks the change Applied
(`AGENCY_ZONE_CHANGE_APPLIED`) and lowers the fence. It applies nothing, and the change stays
Pending, when the fence is held by a migration, a restore or an operator, or a job or migration
still holds the agency's lock after 15 minutes. The change's fence, whichever run raised it, is
then lowered (`AGENCY_ZONE_FENCE_OFF`) if the agency's lock is free and the agency's transaction
has not committed, and otherwise stays raised for the next run. Before raising the fence the run
checks that the agency is still in the old zone and that no slot or asset has since gained a schedule
revision effective at or after the instant; if either fails it alerts without raising the fence,
and the operator cancels the change.

**`apply_zone_changes`** is the recurring job: each run applies every Pending change now due and
resumes every agency whose fence is held for a zone change (a run stopped after raising the fence,
or after the agency's transaction: that transaction is never applied twice). It prints
`applied=N pending=N alerts=N`, writes each alert to standard error and exits non-zero on any
alert. One run at a time; a second prints that a run is in progress and does nothing. The
`cya-zone-changes` timer runs it every 5 minutes in the schema-owner role (see
[Scheduled application jobs](#scheduled-application-jobs)), so a later change is applied within
minutes of its instant; to apply one at once after its instant, run
`/usr/local/sbin/cya-manage owner apply_zone_changes`.

**Notice.** Recording a change, and cancelling one, emails the agency's active Administrators
through the server relay, one message per recipient: the old and new zones and the effective
instant (in the old zone, the new zone and UTC). The reason is not included. The command sends it
right after it records or cancels the change and prints `recorded notice sent ...` or
`cancelled notice sent ...`; if any recipient was not reached (no server relay, the relay key
missing from the schema owner's environment, the agency's database unreadable, no active
Administrator with an address, or a send failure), it says so on standard error, still succeeds,
and the job retries. Each run of `apply_zone_changes` sends every notice of the last 7 days to
the agency's current active Administrators it has not reached (an Administrator added since is
told too), retrying a recipient at most once an hour; a notice not yet sent to every one of them
is an alert. A recipient already reached is not sent it again. A refusal is retried too: the
relay reports any refusal the same way, including one of every message. The change notice is not
sent once the change was cancelled, and the cancellation notice only if a change notice reached
someone. Recipients are recorded only as a keyed digest of the
address. Each batch is recorded in the routing audit log (`ZONE_CHANGE_NOTICE_SENT` or
`ZONE_CHANGE_NOTICE_FAILED`) and copied to the agency's. After 7 days the job stops retrying;
tell the Administrators another way if it never got through.

**Console.** The agency's page in the system-administration console lists its past and pending
zone changes, read-only, under **Time zone**: the old and new zones, the effective instant (UTC),
the reason and whether it is Pending, Applied or Cancelled. It reads them from the routing audit
log.

**Paper times.** A time written on a paper sheet is stored as written, with the zone it was
written in. After a change, the paper-entry banner of a sheet written before it shows that time
followed by its zone's name (for example `2027-01-04 06:15 America/Chicago`), while every instant,
the banner's "saved as" included, is shown in the new zone.

**Recovery.** If an apply fails or stops, run `apply_zone_changes`; it completes the change. An
alert that the agency's fence is held for a zone change that is not pending means the fence names
an ended change: inspect the agency, then lower the fence with `agency_maintenance --off`. An
operator's `agency_maintenance --off` lowers a Pending zone change's fence, as an override, only
while the change's agency transaction has not committed: the change stays Pending, and the next
run raises its fence again. Once that transaction has committed, `--off` refuses and leaves the
fence up, because the agency would be seen with one database changed and not the other; run
`apply_zone_changes` to finish the change. `agency_maintenance --on` leaves a zone change's fence
as the change's (it is already up). Only `--on --restore` takes it over, and only once it holds the
agency's lock, so never while a run is applying the change; if the change's agency transaction has
committed it refuses and leaves the fence the change's: run `apply_zone_changes`, then rerun
`--on --restore`. Agency migrations under a zone change's fence record the applied migrations and
leave the fence up.

### Copying the synthetic database into a synthetic test agency (SPEC 10.0.0 TEN-12, issue #371)

The database the single-organization releases used (`cya` in the examples) holds only synthetic
test data; it is not any agency's records. It is kept as a **synthetic test agency** until the
owner retires it. `manage.py copy_synthetic_database` copies it into a new database named by
TEN-4, gives the copy a new runtime account of its own, and registers it in the routing database
with a name that starts with "Synthetic test agency" and the synthetic mark. Every real agency,
the first included, is provisioned fresh with `provision_agency` instead.

**What the command does,** in the schema-owner role, one run at a time (the provisioning lock):

1. checks the request and the source, writing nothing (this is also the dry run):
   - the source is neither the routing database nor any agency database (`cyaa` + 32 hex), so no
     agency's data can be copied in;
   - it holds exactly one organization, whose id becomes the agency id (TEN-3), and that id is
     the one passed as `--source-organization`: the organization the owner designated as the
     synthetic test data on [#371](https://github.com/JustApu/CheckYourAmbulance/issues/371).
     Nothing in the data itself proves it is synthetic, so a source with any other organization
     is refused;
   - no routing entry, database `cyaa<32 hex>` or credentials file exists for that agency yet;
   - the launch gate and the 50-agency cap allow it (a synthetic agency never counts toward the
     gate, but counts toward the cap);
2. records the row count and `CHECKSUM TABLE … EXTENDED` of every source table;
3. creates the copy with `utf8mb4_unicode_ci` and loads it from `mariadb-dump --single-transaction
   --triggers` streamed straight into the `mariadb` client. No dump file is written to disk, and
   the password travels in the clients' environment, never on a command line;
4. compares the copy with step 2: the same tables, row counts and checksums, so the stored
   obligation projection matches too;
5. applies any migration of this release the copy lacks (TEN-11), then checks that the copy
   holds exactly one organization and that its id is the agency id (TEN-3), which agency
   sign-in relies on;
6. creates the copy's runtime account `cyar<32 hex>@<runtime host>` with table grants on the copy
   only, and checks, exactly as provisioning does (TEN-10), that it reaches no other database: its
   grants and the `PUBLIC` role's, and, logged in as it, `verify_audit_runtime`'s privilege check
   and `SHOW DATABASES`;
7. runs `verify_audit_schema` on the copy and the AC-26 projection comparison,
   `rebuild_obligation_projection --organization <agency id> --verify`;
8. records the source again: it must be unchanged, which shows that no write reached it while the
   copy was made;
9. writes the credentials file `<database>.env`, read back as the service user, and last the
   routing entry, `ACTIVE`, synthetic, with the copy's migrations as its TEN-11 record.

The source database and the previous release's runtime account are only read, never changed. If
any step fails, everything the run created is removed in reverse, the command exits nonzero
saying which step failed (by type only, never with names or values), and nothing else changes.
A rerun after success prints `Already done` and changes nothing; a rerun after a failure starts
again from step 1.

**Configuration.**
- **Where it runs:** the protected maintenance environment of the **new** release, with
  `CYA_DATABASE_ROLE=schema_owner`, `CYA_ROUTING_DB_NAME` and `CYA_AGENCY_CREDENTIALS_DIR`, on a host
  with the MariaDB client tools (`mariadb-dump` and `mariadb`, from the server's major version).
  As root, pass `--service-user <service user>`, as for provisioning.
- **Schema-owner privileges:** what [provisioning](#provisioning-an-agency-spec-900-ten-10-issue-364)
  needs on `` `cyaa%`.* `` and globally, plus `SELECT` and `TRIGGER` on the source database (the
  migration account of the previous release already holds them). The dump keeps each trigger's
  `DEFINER`, which is the schema owner that installed it. Loading a trigger whose definer is
  another account needs MariaDB's `SET USER` privilege, so run the copy as the account that owns
  the source's triggers. Record the grants used the first time; CI runs the tests as `root`.
- **The new release's runtime environment:** `CYA_AGENCY_CREDENTIALS_DIR` set (see
  [Agency runtime credentials](#agency-runtime-credentials-spec-900-ten-10-issue-363)) and the
  [routing runtime login](#routing-runtime-login-issue-371) installed.
- **Name:** `--name` must start with `Synthetic test agency`, for example
  `"Synthetic test agency (shared test data)"`. The organization row inside the copy keeps its old
  name; only the routing entry's name is the agency's name.

**The cutover,** in an owner-approved window (a deployment needs the owner's go-ahead):

0. **Designate the source.** Before the window, read the source's one organization id
   (`SELECT id FROM organization;` in the source database) and record it on #371, where the owner
   confirms that it is the synthetic test data. Pass that id as `--source-organization`.
1. **Stop writes.** Stop the previous release's application service, its timers and any running
   management command, as in [Upgrade, failure and recovery](#upgrade-failure-and-recovery)
   steps A, B and D. Leave the database server running.
2. **Back up** the source with the normal full backup and confirm it completed (DEP-6).
3. **Install the new release without starting it.** Migrate the routing database
   (`manage.py migrate --database routing`) and install the routing runtime login.
4. **Dry run.** It prints the table and row counts, the agency id, the database and the account:

   ```sh
   local/venv/bin/python manage.py copy_synthetic_database --source cya \
       --source-organization <organization id designated on #371> \
       --name "Synthetic test agency (shared test data)" \
       --runtime-host <host the application connects from> \
       --service-user <service user> --dry-run
   ```

5. **Copy.** Run the same command without `--dry-run`. Expect it to take about as long as a
   restore of the source plus its projection comparison; time it on the rehearsal host first and
   record the time.
6. **Verify again with the release's own commands**, before starting the application:

   ```sh
   # runtime environment, the copy's own login from its credentials file:
   local/venv/bin/python manage.py for_agencies --agency <agency id> -- verify_audit_runtime
   # schema-owner environment:
   local/venv/bin/python manage.py for_agencies --agency <agency id> -- verify_audit_schema
   ```

7. **Start the new release.** A system administrator adds the synthetic agency's test domain and
   verifies it (TEN-8; DNS TXT record). Then, through the router, a test account signs in to the
   synthetic agency and records a check.
8. **Record** the agency id, database name, timings and the outputs of steps 4–7 on issue #371.

**If anything fails.** Do not start the new release. The command has already removed what it
created; if it names leftovers, remove exactly those by hand. Restart the previous release: its
database, runtime account and configuration are unchanged. Fix the cause and repeat from step 1
of the cutover in a new window. A failure at **"source unchanged"** means a write reached the
source during the copy: find what was still running before retrying.

**Rollback after the new release has started.** The previous release can still run against the
unchanged source until the source is dropped (retirement, below). Writes made in the synthetic
agency since the cutover are not in the source; they are synthetic, so nothing real is lost.

**Using it.** Only synthetic data and test accounts are entered in the synthetic agency. Never
load, import or copy a real agency's data into it, and never give it a real agency's domain. It
does not count toward the launch gate (#372) but counts toward the 50-agency cap.

**Retiring it (TEN-14), on the date the owner sets.** The date is recorded on issue #371 first.
Changing an agency's state needs an audited operator path; until the offboarding command of
[#335](https://github.com/JustApu/CheckYourAmbulance/issues/335) exists, there is none, so
retirement waits for it (or for an owner-approved audited procedure). The steps:

1. **Close sign-in.** Suspend the synthetic agency through the audited path, so every request
   for it is refused (TEN-4).
2. **Drop the copy.** As the schema owner, `DROP DATABASE cyaa<32 hex>`. Record the drop instant
   in the offboarding record; TEN-14's deletion clock starts there.
3. **Remove its access.** `DROP USER 'cyar<32 hex>'@'<runtime host>'`, and delete
   `<CYA_AGENCY_CREDENTIALS_DIR>/cyaa<32 hex>.env`.
4. **Delete its full backups** from the store at the same time (the custodian, DEP-7): the
   `daily/` and `monthly/` objects of that database. Its binary-log entries expire with the logs
   within 30 days ([Retention and pruning](#retention-and-pruning-dep-8-ten-14)).
5. **Close the routing entry.** It stays, marked `CLOSED`, with only the agency's name, domains and
   dates; it then no longer counts toward the cap. A system administrator may later remove one of
   its domains from the agency's console page, so that another agency can add and verify it
   (SPEC TEN-14, amendment 14.2.0); the removal is in the routing audit log.
6. **Drop the source.** Once no release can be rolled back to it, drop the previous release's
   database (`cya`) and its runtime account, take the source out of the backup configuration
   (`DATABASES=`), and delete its full backups as in step 4.
7. **Check 31 days later** that no copy of either database from before its drop remains in the
   store or in host binary logs, and record the check in the offboarding record.

### Troubleshooting access (SPEC TEN-8, TEN-9, issue #369)

A system administrator reads one agency's data only through troubleshooting access, from
`/system-admin/troubleshoot/` or from the agency's console page, which opens the form with that
agency chosen (only its id is in the address). The form asks only for what the chosen scope
needs: vehicles for named vehicles, the user's email for one user's account or view-as, and the
reason for every scope. Opening it needs:
- one active agency;
- a scope:
  - the agency's configuration;
  - 1 to 10 named vehicles;
  - or one named user;
- a reason of 10 to 500 characters.

Access ends after 4 hours at the latest, or earlier when the administrator ends it. Each
administrator can hold one open access at a time.

There is no lookup or search before opening. The open form names each vehicle by its exact
number (case ignored) or its VIN, or one user by exact email (case ignored), in the form body,
never in a URL. The open matches them read-only in the agency's database and opens the access with
their ids. Each name must match exactly one record: if any matches none, or more than one (a
number shared by two vehicles), nothing opens. The refused attempt is still recorded, with the
administrator, agency and reason, in both audit logs, but without the names or email tried. So is
an open refused for any other reason after the names were read (for example, a reused form). Each
attempt gets its own fresh random operation id, never derived from the names or email (TEN-15
keeps no hash of them either), so every attempt is recorded, a resubmitted form included. A vehicle with neither a number nor a VIN (only possible
before SPEC 2.1.0) cannot be named.

**The agency's view.** Opening, ending and refused attempts are recorded in the routing audit
log and copied into the agency's own audit log. The agency's Administrators see them under **Administration → System
administrator access**.

**What an open access can do.** Only read-only pages under
`/system-admin/troubleshoot/<access id>/`. Each request:
- checks again that the access is the administrator's own, open, unexpired, and covers the
  requested object; anything else answers 404;
- takes the agency's TEN-11 lease and checks the fence and migrations, as agency requests do;
- reads through a new agency connection whose MariaDB session is `READ ONLY`, so any write fails.

**What it shows.** Fixed field lists only, at most 50 history rows each. It never shows:
- the relay password: only whether one is set;
- free text: deficiency summaries and descriptions, check explanations, status explanations and
  restrictions, odometer notes;
- audit snapshots.

These scoped pages do not support search, exports or downloads. A separate view-as access shows
the ordinary application as the target user sees it: target-visible on-screen search, filters and
sorting are allowed, while exports and downloads remain refused ([SPEC.md §17.9 TEN-15](../SPEC.md)).
`cya.routing.test_troubleshoot_scope` fails if search, export or download routes are added here.

No release step beyond the troubleshooting-access step above. The read-only pages add no table,
grant or job.

### Recovering an agency's administrator access (issue #453)

When none of an agency's own Administrators can act (all have left, lost their accounts or been
deactivated), a system administrator can add one. The owner decided on 2026-12-06 that one system
administrator is enough, and that the action goes to the logs only: no email is sent to the
agency's Administrators.

**What it does.** The email must be on a domain verified for the agency. If no account has the
email, a new unbound account gets Crew and Administrator and binds at its first verified sign-in.
If exactly one active account has it, that account is granted Administrator. It is refused, and
writes nothing, when the account is already an Administrator; when only inactive accounts, or
several active accounts, have the email; when the agency is not active, is under maintenance or
is behind on migrations; or when the reason is empty or longer than 120 characters. The routing
audit log records who did it and why, and its copy is delivered to the agency's own audit log,
normally within a minute. The agency's Administrators see it under **Administration → System
administrator access**, with the system administrator's email (or "The server operator" for a
run from the server), the account and the reason. Role history shows the grant.

**From the console.** An active agency's page (open it from **Agencies**) links **Recover
administrator access** under **Administrators**. The form takes the email and a reason and lists the agency's verified domains. If a
submission is refused or fails, the form comes back with the same operation id; submit it again.
An id already used for a different request comes back fresh instead. For a suspended agency, only
a retry of a recovery the agency already committed is accepted; anything else is not found.

**From the server,** as the service user or under `sudo`. Dry run first:

```sh
local/venv/bin/python manage.py recover_agency_administrator --agency <agency id> \
    --email <address> --reason '<why>' --dry-run
```

Then run it without `--dry-run`. It records the operator as `recover_agency_administrator by
<sudo user>` and prints an operation id. To retry after a failure, run it again as the same user,
with `--operation-id <id>` and the same email and reason: a retry never grants twice. The
operator's label is part of the request, so a retry by another user, or without `sudo`, is refused
as a different request.

**If the routing record was lost.** A retry by the same actor restores a routing event the agency
committed but the routing log lost, even if the agency was suspended, the domain removed or the
administrator deactivated since. When that actor cannot retry (for example, a deactivated system
administrator), record it from the server:

```sh
local/venv/bin/python manage.py recover_agency_administrator --agency <agency id> \
    --complete-operation <operation id> --reason '<why>'
```

It needs the agency's committed recovery, changes nothing in the agency and grants nothing. The
event names the original actor, plus who repaired it and why. Running it again changes nothing.

**Release step:** none of its own. The role-grant guard that accepts recovery receipts is part of
the agency schema (`cya_authorization` 0007 added it to the old chain; the reset migrations of
[issue #501](https://github.com/JustApu/CheckYourAmbulance/issues/501) include it).

## Database setup and migrations

Use the [audit operator procedure](audit-implementation-notes.md#operator-procedure)
for the exact grants and guard contract. A DBA creates the database and separate
password-authenticated owner and runtime accounts using a secure local channel.
Create the database explicitly with `CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci`
(SPEC §17.5), as development and CI do, on either MariaDB version; never rely on the
server default, which differs between 10.11 and 11.8. Confirm it before migrating:
`SELECT DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA
WHERE SCHEMA_NAME = 'cya_routing'` (the routing database) must return `utf8mb4` and
`utf8mb4_unicode_ci`.
Do not use development passwords or CI's root account. The schema owner needs
schema migration privileges and the authorized grant-installation capability;
the runtime account must have no broad grants, roles, delegation, SUPER or DDL.

Size `innodb_buffer_pool_size` in the same configuration to the **measured warm working
set plus headroom**, not to the database's size, and keep it to no more than about half of memory.
- **For issue #10's 1× agency, use at least 2 GB.** That's 5 vehicles of 150 items, 15 crew and 2 supervisors, with a database of about 4.7 GB. Once warm, a 2 GB pool kept 97.7% of pages and saves under 1 s, and 3 GB gave 99.0%.
- **Smaller pools are not shown to suffice.** 1 GB and 1.5 GB were measured only partly cold, at 79–81%. See [the performance record](issue-67-performance.md#issue-278-buffer-pool-size-and-the-deployed-build-2026-11-29-and-2026-11-30).
- **The template default is too small for that agency.** `mariadb-cya.cnf`'s 1G suits a host of about 4 GB. Under the half-of-memory rule, a 1× agency's database host needs at least about 4 GB, and 6 GB for a 3 GB pool.
- **The 128 MiB server default is far too small:** it made the issue #7 rehearsal's year of history wait on disk for about half of its time.
- **After a restart, the pool is partly cold.** Latency stays worse until traffic, or MariaDB's saved buffer-pool list (`innodb_buffer_pool_dump_at_shutdown` and `innodb_buffer_pool_load_at_startup`, on by default), refills it.
- **Re-measure as the database grows.** Only one database size was measured.

`SET GLOBAL innodb_buffer_pool_size` grows it
online only up to the read-only `innodb_buffer_pool_size_max`, which before MariaDB
10.11.17 and 11.8.7 defaults to the startup size; Ubuntu 26.04's 11.8.6 needed a restart
to grow it, Rocky's 10.11.18 grew online.

Persist `log_bin_trust_function_creators=1` and binary logging in MariaDB's
server configuration; do not set them in a migration or disable logging to get
past error 1419. Persist `bind-address=127.0.0.1`. Determine the actual loaded
configuration path from the selected MariaDB installation and verify after a
restart/rebuild. With a DBA connection, these queries read state only:

```sql
SELECT VERSION(), @@GLOBAL.log_bin,
       @@GLOBAL.log_bin_trust_function_creators, @@GLOBAL.binlog_format,
       @@GLOBAL.bind_address;
SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE, DEFINER
FROM information_schema.TRIGGERS
WHERE TRIGGER_SCHEMA = DATABASE();
```

Select the application database before the trigger query. Check every definer
against the retained owner account, privately; publish no account identifiers.
MariaDB's variable reference says the trust setting removes the extra creator
restriction for functions/triggers; its routines page describes the restriction
under statement logging. SPEC DEP-5 records a pinned-10.11 experiment. The
documentation is consistent with enabling the setting, but is not a substitute
for reproducing the non-SUPER migration on the chosen 10.11 build and logging
format. Record any discrepancy on [issue #16](https://github.com/JustApu/CheckYourAmbulance-archive/issues/16); do not expand runtime privileges.

Use an immutable reviewed release, install hash-checked dependencies into its
`local/venv`, and run from that release directory. The following commands assume
the selected protected maintenance environment is already loaded by the service
manager/operator runner, not by placing secrets on the command line:

```sh
local/venv/bin/python manage.py migrate --database routing --plan
local/venv/bin/python manage.py migrate --database routing --noinput
local/venv/bin/python manage.py migrate_agencies
local/venv/bin/python manage.py verify_audit_schema
local/venv/bin/python manage.py for_agencies --all-agencies --include-suspended -- verify_audit_schema
```

The routing database is migrated with `--database routing`, and the agency databases with
`migrate_agencies`, which fences, migrates and records each agency in turn (see the per-agency
paragraph of [Scheduled application jobs](#scheduled-application-jobs)). A bare `migrate` with no
agency selected is refused (`migrate on 'default' needs a selected agency`), because it would
record agency migrations in the routing database. A bare `migrate --plan` is not refused, but it
plans against the routing database and so lists every agency migration as unapplied: plan the
routing database with `--database routing`. There is no read-only plan for agency databases;
`for_agencies -- migrate --plan` would fence each agency first. `provision_agency` migrates a new
agency's database itself. With no agency selected, `verify_audit_schema` checks the routing
database: every table there is classified, and the routing audit log, its outbox and their
delivery records (`routing_audit_event`, `routing_audit_outbox`, `routing_audit_delivery`;
[issue #368](https://github.com/JustApu/CheckYourAmbulance/issues/368)) have their append-only
triggers. An agency database's audit tables and guards are checked through `for_agencies`.

Stop application traffic before schema changes; confirm the backup/recovery
procedure from [issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7) before touching a populated production schema.
`--plan` reads the plan, not a migration rehearsal. Migrations write schema/data;
MariaDB DDL can leave partial changes on failure. Stop on a nonzero exit and
inspect the migration record and schema; do not fake completion, blindly reverse
or repeatedly restart. Rehearse the recovery on a copy first.

**Migrations reset (issues #501 and #720).** [Issue #501](https://github.com/JustApu/CheckYourAmbulance/issues/501)
(owner decision, 2026-12-08) replaced every app's migrations with an initial migration and a
`database_rules` migration, which recreates what the models cannot express: organization-pair keys
and foreign keys, CHECK constraints, triggers in their firing order, and the routing database's
default contact-ticket retention periods. [Issue #720](https://github.com/JustApu/CheckYourAmbulance/issues/720)
did the same again for `cya_inventory` and `cya_deficiencies`: their 82 migrations became 7, in
those two apps and the new `cya_stored_files` and `cya_module_links` ([modules](modules.md#shared-records-and-links-between-modules)).
A new database built from them has the same tables, columns, indexes, keys, CHECK constraints and
triggers (text, order and SQL mode) as one migrated to the end of the old chain. The notes on
individual old migrations are in the history before each issue.

**Moving a database from before the reset.** Every existing database (the routing database, each
agency database, the synthetic test agency, and any restored from an earlier backup) records the
old migrations. The reset release's `migrate` moves such a record itself: when a database records
exactly the 82 old migrations of the two apps and its whole schema has a fingerprint frozen in
`cya/routing/migration_reset.py`, `migrate` replaces those rows of `django_migrations` with the 7
reset migrations, in one transaction, and prints `replaced the record of the 82 migrations before
the reset`. It changes no schema and no other data. Before the move, `migrate --plan` prints that it
would move the record and plans nothing else, and `migrate --check` prints the same and exits 1;
after it, both report nothing to apply. So the usual commands move each database as they reach it:

1. **First, finish the old chain.** With the last release before the reset (`main` at `eb944a78`), run
   `migrate --database routing` and `migrate_agencies` as usual, so every database records all 82.
2. **Then deploy the reset release** and run, as the schema owner, `migrate --database routing`,
   then `migrate_agencies`. Each agency's `migrate` moves its record, and lowering the fence
   records the reset migrations in its routing row, so the agency is current (TEN-11). Then run
   the usual checks: `migrate --database routing --check`, `verify_audit_schema`,
   `for_agencies --all-agencies --include-suspended -- verify_audit_schema`, and the runtime
   checks.

Any other old database is refused with its record and schema unchanged; for an agency, its fence
stays on, as for any failed migration. `migrate_agencies` prints the reason under the agency it
failed for, and `--plan` and `--check` report it too:

- `records 74 of the 82 migrations before the reset (issue #720); the first missing is ...`:
  migrate it to the end of the old chain with the last release before the reset, then run the
  reset release's `migrate` again.
- `its schema is not the one the reset migrations build`: compare it with a database the last
  release before the reset built (`manage.py schema_fingerprint --compare`) and find the cause.
- `records migrations from before the reset of issue #501`: it is never moved two resets at once.
  Migrate it with the last release before the issue #720 reset first, which moves it over the first
  reset and to the end of the chain.

A backup taken before the reset is restored the same way: restore it, finish its old chain if
needed, then release it as for any restore, with the reset release:
`agency_maintenance --agency <id> --restore-done`, then `for_agencies --agency <id> -- migrate`
(which moves the record), then `deliver_routing_audit --reconcile-agency <id>`, then
`agency_maintenance --agency <id> --off`.

**The synthetic source database.** `copy_synthetic_database` migrates each copy it makes (step
5), and its source (`cya`) is never migrated itself, so its record stays where the release that
last wrote it left it, part way along the old chain. From the reset release on, the copy refuses
such a source in step 1, before writing anything (`the source does not record every migration
before the reset`). A synthetic test agency copied before the reset is an agency
database like any other and moves in step 2. To make a new copy after the reset, the source must
first record the whole old chain; otherwise copy it with the last release before the reset, then
deploy the reset release.

**Differences from a new database.** An agency database that the issue #501 reset moved keeps two
harmless differences, both left by the old chain's workarounds for changing existing tables. Its
fingerprint therefore differs from a newer database's, and the issue #720 move accepts either:
- `kit_definition.presence_item_id` is nullable, with the CHECK
  `cya_kit_definition_presence_item_set` requiring a value; a new database declares it `NOT NULL`
  and has the same CHECK.
- `session_event.actor_user_id`'s single-column foreign key is named
  `cya_session_event_actor_user_fk`; a new database has Django's name for it. Both reference
  `user (id)`, and both tables also have the organization-pair key.

**Rebuilding instead.** All current data is test data (owner, 2026-11-23), so a test agency
database may instead be dropped and created again with `provision_agency` (a synthetic copy only
as described above). Moving
or rebuilding the test VMs' databases needs the owner's go-ahead, like every deploy there.

A record of the reset's initial migrations alone, without their `database_rules` migrations, is
what both an old-chain database whose `migrate` stopped after its first migrations and a new
database part way through its own `migrate` record. `migrate` then compares the database's tables
and columns with the ones those initial migrations build, continues if they match, and otherwise
refuses (`its table … does not match them`) and changes nothing: rebuild such a database, or
restore it and finish the old chain with the last release before the reset.

**Reversing.** Each app's `database_rules` migration ends with a guard that refuses to reverse it
while any of the app's tables holds a row, so no reversal through the reset migrations drops data
(it replaces the old chain's 55 refuse-reverse guards, each of which refused while particular rows
existed). Reversing an app's initial migration needs its rules migration reversed first, so the
guard covers it too.

**No rollback by code alone.** Once a database's record is moved, a release from before the reset
refuses it: that release's code expects the old migrations, so every agency is behind (503) and
its `migrate` would try to create tables that exist. To go back, restore the backup taken before
the move (or rebuild), then deploy the earlier release. Take a backup of every database before
step 2.

After the DBA creates the runtime accounts, preview grants, inspect the target
and apply using the actual account name and account host. These synthetic
examples assume the DBA created exactly these accounts; the host is the MariaDB
account host, not necessarily the application's `CYA_DB_HOST` value. The routing
database's login gets `SELECT` on `routing_agency`,
`SELECT`, `INSERT` on the append-only offboarding tables (`routing_agency_offboarding`,
`routing_agency_offboarding_end`) and on the
append-only routing audit tables (`routing_audit_event`, `routing_audit_outbox`,
`routing_audit_delivery`) and troubleshooting tables (`routing_troubleshoot_access`,
`routing_troubleshoot_end`, `routing_troubleshoot_request`), `SELECT`, `INSERT`, `UPDATE` on
`routing_system_administrator` for audited TEN-8 lifecycle changes, and, for contact tickets
(TEN-16), `SELECT`, `INSERT`, `UPDATE` on `routing_contact_ticket`, `SELECT`, `INSERT`, `DELETE`
on `routing_contact_ticket_entry` and `SELECT`, `UPDATE` on `routing_contact_retention`, and,
for provisioning requests (TEN-10, issue #478), `SELECT`, `INSERT`, `UPDATE` on
`routing_provisioning_request` and only `SELECT` on `routing_provisioning_approval`, and, for
agency modules (SPEC 16.0.0 TEN-7, issue #541), `SELECT`, `INSERT` on `routing_agency_module_change`
(the console's changes; its insert trigger requires each change's audit event) (see
[Routing runtime login](#routing-runtime-login-issue-371)):

```sh
local/venv/bin/python manage.py audit_runtime_grants --routing --user cya_app --host localhost --dry-run
local/venv/bin/python manage.py audit_runtime_grants --routing --user cya_app --host localhost
```

Each agency's runtime account (`cyar<32 hex>`, in that agency's credentials file) gets its
agency's grants through `for_agencies`, one agency at a time. `provision_agency` installs them
for a new agency; run this after a migration adds tables:

```sh
local/venv/bin/python manage.py for_agencies --agency <agency id> -- audit_runtime_grants --user <agency account> --host localhost --dry-run
local/venv/bin/python manage.py for_agencies --agency <agency id> -- audit_runtime_grants --user <agency account> --host localhost
```

Without `--routing` and outside `for_agencies`, the command refuses.

The preview reads schema/grants and writes nothing. Apply adds narrow grants
to an existing account, does not revoke unsafe grants, and auto-commits each
GRANT. A partial failure requires inspection; reapplying safe missing grants is
idempotent. Keep its private administrative record separate from app audit.

Every real agency, the first included, is created with `provision_agency`, which writes the agency's
organization row and its first administrator; then verify its domain. See
[Provisioning an agency](#provisioning-an-agency-spec-900-ten-10-issue-364) and its two-step setup.
`create_organization` and `bootstrap_administrator` belong to the single-organization releases.
They act on the one database those releases used, which now holds only synthetic test data
([TEN-12](#copying-the-synthetic-database-into-a-synthetic-test-agency-spec-1000-ten-12-issue-371)).
Do not use them to set up an agency. For that database only: `create_organization` takes
`--name` and `--time-zone`, previewing with `--dry-run` first, and creates the organization only
when none exists; it does not rename an existing one. The
[first-administrator procedure](authorization-implementation.md#sign-in-and-first-administrator-operator-procedure)
applies after an authorized managed user signs in. Bootstrap has a preview, and refuses a repeat
after any prior administrator grant; it is not a recovery bypass.

Create the agency's schedule rules and publish its checklist before binding
vehicles. If the illustrative initial schedule seed is appropriate, run
`seed_default_schedules` while `CYA_DATABASE_ROLE=schema_owner`, before switching
to the runtime file. It uses the organization's configured station time zone; its
demonstration times are not universal defaults. Otherwise publish the agency's
own rules. Follow [the schedule setup procedure](schedule-engine.md#illustrative-schedule-seed)
and [the obligation setup procedure](obligation-generation.md#operator-commands).
Then switch to the runtime file and fresh runtime connections. With an authorized administrator, use
`bind_requirement` to bind each deployed vehicle to its checklist template
and schedule slot. Run `generate_obligations` once per active organization
under the runtime role; inspect failures and confirm the run reports all units
already current on a repeat. Never use the schema-owner role for runtime
bindings, scheduled jobs or the application.

Run these read-only verification commands with fresh runtime connections
before starting the app:

```sh
local/venv/bin/python manage.py verify_audit_runtime
local/venv/bin/python manage.py for_agencies --all-agencies -- verify_audit_runtime
local/venv/bin/python manage.py check --fail-level WARNING
local/venv/bin/python manage.py check --deploy
```

Schema inspection uses owner credentials; never grant TRIGGER to runtime to
make it inspect guards. Resolve failed checks before enabling traffic.
`check --deploy` prints warnings without failing. Before the proxy settings in
[Proxy and application service](#proxy-and-application-service) are enabled it
reports `security.W004` and `security.W008`; after them, it reports nothing.
`security.W005` and `security.W021` still apply, because HSTS subdomains and
preload stay off unless the owner approves them, but the settings list those
two in `SILENCED_SYSTEM_CHECKS`: a clean result reads "System check identified
no issues (2 silenced)". Any other warning must be resolved, and no other
check may be silenced to claim readiness. After any grant change restart app
connections and repeat runtime verification. Never run the app as schema owner.

## Obligation projection rebuild and comparison

After the issue #67 migration and grant installation, and after restoring a
populated database, rebuild the disposable `obligation_projection` for each
organization before reopening traffic. Use the protected runtime maintenance
environment (SELECT/INSERT/UPDATE on this mutable table suffice). The source
events are read only; no DELETE, DDL or schema-owner privilege is required.

```sh
local/venv/bin/python manage.py rebuild_obligation_projection --organization <org-uuid> --dry-run
local/venv/bin/python manage.py rebuild_obligation_projection --organization <org-uuid>
local/venv/bin/python manage.py rebuild_obligation_projection --organization <org-uuid> --verify
```

The preview reports differing/verified counts without writing. Both `--dry-run`
and `--verify` exit nonzero on missing/stale rows or replay mismatches; differences
are expected on first installation. The rebuild writes only the projection,
checks it against a repeat recomputation and independent event replay, and is
idempotent. `--vehicle <vehicle-uuid>` narrows the organization scope. Each
vehicle/due-instant group commits separately; a failed group rolls back while
previous groups remain committed. Inspect the failure and rerun after fixing it;
never alter immutable evidence to make verification pass. Do not ignore evidence
row-limit errors or reopen traffic after a failed verification. Current readers
fall back to replay for a missing/partial cache; historical reads always replay.
No projection timer is required for clock transitions. See [projection design,
writer coverage and recovery](current-obligation-projection.md).

Plan a pre-reopen maintenance window from the history size and a rehearsal on the
chosen host. A cross-family rehearsal of 129,000 synthetic obligations on Rocky 9
with MariaDB 10.11 and 2 vCPUs completed the full runtime-role rebuild in 4,872
seconds (about 26 obligations per second), wrote 113,258 projection rows, and
verified 129,000 obligations without evidence-cap errors. This is a measured
planning reference, not a throughput guarantee; database size, hardware and
contention can change the duration. The separate verify-only pass had not
completed when this result was recorded. Keep traffic closed until the actual
rebuild and `--verify` both complete successfully; if either fails, inspect the
reported group and rerun the command after resolving the cause.

The migrations of issue #80 also require this rebuild: projection facts move to
version 2, which carries each obligation's pinned late limit. In the 5-vehicle synthetic
rehearsal on the same Rocky host, one 25,800-obligation vehicle rebuilt in 952 seconds,
consistent with the rate above.

If application code is rolled back to a version that does not refresh this
projection, the event records may advance while cached facts remain stale. On a
later forward deployment, rebuild each organization and complete `--verify`
before reopening traffic.

## Scheduled application jobs

**Per agency (SPEC 9.0.0 TEN-11, issue #363).** Every scheduled job runs once per active agency
through `manage.py for_agencies --all-agencies -- <command> [args]`. Inside each run, the agency's
database is selected, and `{agency}` in the arguments becomes the agency id (the obligations job
passes `--organization {agency}`). An agency that is fenced or behind on migrations is skipped,
and the job exits non-zero naming it; the other agencies still run. "Behind" means that the
agency's migration record in its routing row lacks a migration the running code has, or that
there is no record. The schema owner writes the record at the end of each migration and when it unfences the agency
([issue #392](https://github.com/JustApu/CheckYourAmbulance/issues/392); see
[Upgrade, failure and recovery](#upgrade-failure-and-recovery)), so the runtime never reads
`django_migrations`. Run without the wrapper, a job
touching agency data fails closed. Migrate agencies with `manage.py migrate_agencies` (each agency
is fenced, waits `CYA_MIGRATION_DRAIN_SECONDS`, then migrates, and is unfenced only on success. The fence records who holds it: a migration, an operator (`agency_maintenance --on`) or a restore (`agency_maintenance --on --restore`). A migration lowers only a fence a migration holds, including one a failed earlier migration left up, so a retry finishes the job. Under an operator's fence it migrates and records the agency but leaves it fenced until `agency_maintenance --off`. While a restore holds the fence, it refuses the agency and runs nothing for it: it checks before it starts and again once it holds the agency's lock, before its first operation. If the fence changed while it waited for that lock (another migration of the agency finished and lowered it, `--off` ran, or a restore claimed it), it raises the fence again, or refuses a restore's, and waits the drain again before its first operation. Every request holds a shared lease on its agency's routing row while it runs, and raising the fence waits until all of them have finished (up to 15 minutes; if that times out, the fence is not raised and the migration does not start). The wait after it is the larger of `CYA_MIGRATION_DRAIN_SECONDS` and one live-update reauthorization interval plus 5 s, so it cannot be configured away. Live-update callbacks take the same lease around their database work and re-read the fence under it, refusing or closing a fenced agency's sockets. Each wrapped job holds the agency's MariaDB named lock while it runs, and re-reads the fence once it has the lock; the migration waits for that lock before it starts. MariaDB's metadata locks also make each schema change wait for any open transaction on its table),
and the routing database with `manage.py migrate --database routing`. Before restoring an agency's
database, fence it with `manage.py agency_maintenance --agency <id> --on --restore`. It raises the fence,
waits for in-flight requests, then waits for the agency's lock and raises the fence again while
holding it, so it reports success only when every wrapped job or migration that started before
the fence has ended and the fence is up. If it fails, the fence is on but a job
may still be writing: do not start the restore; rerun `--on --restore` until it succeeds. While
the restore holds the fence, no migration runs for the agency. Once the restore has exited, run
`agency_maintenance --agency <id> --restore-done`, which keeps the fence up but hands it to the
operator. Until then `agency_maintenance --off` refuses the agency and changes nothing, and
`--on` without `--restore` leaves the fence the restore's: only this order unfences it. Then run `for_agencies --agency <id> -- migrate`, which brings the restored database to
this release's schema and records its migrations but leaves the fence on, then
`agency_maintenance --agency <id> --off`, which records the database again and unfences it. The
command lines
below show each job's own command, which the unit templates wrap this way.

Run recurring management commands with the protected runtime environment,
`CYA_DATABASE_ROLE=runtime`, and the unprivileged application service identity.
Do not use the schema-owner account for recurring work, except in the two jobs that write what
only the schema owner may: offboarding (`cya-offboarding`) and agency time-zone changes
(`cya-zone-changes`), each described below or in its release step. Configure the host
service manager or cron only after testing the command manually on synthetic
data; keep output and logs private. Verify that each schedule remains enabled
and runs after a host reboot. Failed runs of these jobs alert through [operations alerts](#operations-alerts-spec-dep-13-issue-8)
(issue #8); until that is installed, operators must inspect each job's result.

- **Obligations:** invoke `manage.py generate_obligations --organization
  <org-uuid>` for each active organization at least hourly. It is restart-safe,
  idempotent, and locks/replans each vehicle and due instant; failures produce a
  nonzero exit after reporting the failed units. If a run is missed longer than
  the configured lookback, increase `--lookback-hours` for the recovery run.
- **Notification delivery:** run
  `manage.py deliver_notifications --limit 50`; each pass covers every active
  organization. The host profiles run it every minute (`cya-notify-delivery`); the
  product rules set no delivery cadence. Prevent
  overlapping delivery runs: SMTP can accept a message before its attempt row is
  written, so an overlapping/repeated attempt can send a duplicate. Check the
  printed `errors` and `collisions` counts even if the process exits successfully.
  Email goes through the organization's Outgoing-mail relay when configured;
  otherwise it goes through the app host's local sending-only MTA. In-app
  notices continue to appear regardless of email delivery. See
  [notification delivery](notifications.md).
- **Troubleshooting expiry** (TEN-8, TEN-9, [issue #369](https://github.com/JustApu/CheckYourAmbulance/issues/369)):
  run `manage.py close_troubleshooting_access` every 5 minutes (`cya-troubleshooting`). A system
  administrator's troubleshooting access stops working at its expiry; this job records the end
  (`TROUBLESHOOT_ACCESS_ENDED`, how `EXPIRED`) in the routing audit log, from which the routing
  audit delivery copies it to the agency. Each end has a fixed operation id and is recorded once,
  so a rerun or an overlapping run is safe. It prints `closed=… already_ended=…`; `--dry-run`
  lists the accesses it would close and writes nothing. A failed run fails the unit, and DEP-13
  alerts.
- **Contact-ticket retention** (TEN-16, [issue #425](https://github.com/JustApu/CheckYourAmbulance/issues/425)):
  run `manage.py contact_ticket_retention` daily (`cya-contact-retention`). Once a ticket's
  classification's retention period (or the default, for an unclassified ticket) has passed since
  its last event, it removes the ticket's message, sender details and entries, keeps
  its id, received instant and routing audit events, and records `CONTACT_TICKET_RETENTION_REMOVED`
  with the system (operator label `contact-ticket-retention`) as actor. Each removal is recorded
  once, so a rerun or an overlapping run is safe. It prints `removed=…`; `--dry-run` prints
  `expired=…` and changes nothing. It is not wrapped in `for_agencies`. A failed run fails the
  unit, and DEP-13 alerts. A system administrator sets the periods on **Retention settings**
  (`/system-admin/tickets/retention/`, linked from Contact tickets): one form, one Save, each
  changed period recorded as its own `CONTACT_RETENTION_CHANGED` event with the old and new
  periods.
- **Agency time-zone changes** (SPEC 15.1.0 TIME-5, [issue #481](https://github.com/JustApu/CheckYourAmbulance/issues/481)):
  run `manage.py apply_zone_changes` every 5 minutes (`cya-zone-changes`). Unlike the jobs above,
  it runs in the schema-owner role (`owner.env`, as `cya-manage owner` runs a command), as the
  unprivileged service identity: it writes an agency's schedule revisions and the routing
  zone-change records, which only the schema owner may write. It is not wrapped in
  `for_agencies`. It applies each pending change once due, resumes one a stopped run left, and
  sends any Administrators' notice not yet sent; see
  [Changing an agency's time zone](#changing-an-agencys-time-zone-spec-1510-time-5-issue-481).
  It prints `applied=… pending=… alerts=…` and exits non-zero, so the unit fails and DEP-13
  alerts, on any alert. One run at a time (a MariaDB named lock shared with `change_agency_zone`);
  another run prints that one is in progress and exits 0.
- **Routing audit delivery** (TEN-9, [issue #368](https://github.com/JustApu/CheckYourAmbulance/issues/368)):
  run `manage.py deliver_routing_audit --limit 200` every minute (`cya-routing-audit`). It is
  not wrapped in `for_agencies`: it copies each routing audit event that affects an agency (a
  system administrator's change, an operator's `agency_maintenance`) into that agency's own audit
  log, selecting each agency itself. One run at a time (a MariaDB named lock; another run prints
  that one is in progress and exits 0). Like a wrapped job, it skips an agency that is busy,
  fenced, behind on migrations or unreachable, and retries it next run. It prints
  `delivered=… present=… mismatched=… skipped=…`. It exits non-zero, so the unit fails and
  alerts, when an agency already holds a different row under an event's id (`mismatched`, named
  by agency and event; nothing is overwritten), or when a row has waited longer than
  `CYA_ROUTING_AUDIT_ALERT_MINUTES` (default 60, allowed 1–10080), naming each agency and its
  oldest row's age. Other agencies are still delivered in that run. A long fence (a restore, say)
  therefore alerts once it passes the threshold. `--dry-run` reports pending rows by agency and
  writes nothing.
- **Deficiency photo archive** (PHO-8, issue #343): run
  `manage.py for_agencies --all-agencies -- archive_deficiency_photos
  --organization-id {agency} --limit 25` every 5 minutes (`cya-photo-archive`). The wrapper
  selects one agency database at a time and observes its maintenance fence and lock; each agency
  gets at most 25 files per pass. The service reads the private server photo store and a dedicated
  rclone config, and writes immutable objects to the configured archive plus append-only lifecycle
  receipts. The archive credential must not permit object deletion. A transfer or receipt failure
  fails the service and triggers DEP-13 alerts; the next timer pass retries. It also alerts when
  the oldest unarchived file reaches 15 minutes, as required by FS-3. The archive operation is
  idempotent. There is no dry-run because it copies data and records a receipt; enable it only
  after verifying the owner-approved separate-decoder import boundary, configuring a photo-specific
  archive credential, and rehearsing transfer and read-back on synthetic files.
  This job does not implement retention deletion, archive purge, or restore.
- **Photo decoder sandbox** (PHO-4, issue #343): uploads require the socket-activated
  `cya-photo-decode.socket` and its `cya-photo-decode@.service` template. The worker has a transient
  systemd identity, private network, no environment file, bounded memory/time/concurrency, and
  cannot read the application secrets or private photo store. Do not enable uploads until the
  decoder import-boundary check passes and the host rehearsal verifies the sandbox and negative
  access probes.
- **Photo orphan sweep** (FS-3, issue #343): run
  `manage.py for_agencies --all-agencies -- sweep_deficiency_photo_orphans
  --organization-id {agency} --limit 100` every 15 minutes (`cya-photo-orphan-sweep`). It deletes
  at most 100 UUID-named files per agency per pass. Files with no stored-file record are removed
  only when their modification time is at least one hour old; the grace avoids racing the upload's
  file-write/database-commit window. Files with a `PURGED` event and a `SERVER_COPY_REMOVED` event
  from the acknowledged purge-cleanup command are eligible immediately. This is a recovery path
  for a file left behind after the routing delivery and physical deletion were recorded; it does
  not remove a local copy before purge delivery is acknowledged.
  A pass reports orphan and purged-file counts separately, then exits nonzero if either count is
  nonzero so operators investigate; subsequent passes retry remaining work.
- **Photo server-copy retention** (FS-4, issue #343): run
  `manage.py for_agencies --all-agencies -- prune_closed_deficiency_photo_copies
  --organization-id {agency} --limit 100` every 15 minutes (`cya-photo-retention`). It removes at most 100
  server copies per agency per pass only when the deficiency has remained closed for 30 days and
  an archive lifecycle event confirms the off-host copy. Deletion and its `SERVER_COPY_REMOVED`
  event are tied to an audited worker receipt while the deficiency lock is held, so a concurrent
  reopen cannot race the removal. Missing archive confirmation or a failed unlink leaves the
  event absent and retries on the next run. The service can write only the private photo store.
  The same pass also removes the server copies of files on property incidents resolved 30 days
  ago or more, once archived (`PROPERTY_INCIDENT_FILE_SERVER_COPY_REMOVE`, PHO-10, issue #617),
  and of files on maintenance work posted, or drafts cancelled, 30 days ago or more
  (`MAINTENANCE_FILE_SERVER_COPY_REMOVE`, PHO-11, issue #809), up to `--limit` more of each per
  agency per pass.
- **Photo server-copy restoration** (FS-4, issue #343): run
  `manage.py for_agencies --all-agencies -- restore_open_deficiency_photo_copies
  --organization-id {agency} --limit 100` every 5 minutes (`cya-photo-restore`). For active
  deficiencies whose latest copy event is `SERVER_COPY_REMOVED`, it fetches from the archive,
  checks the SHA-256 and JPEG envelope, writes the private file, then appends
  `SERVER_COPY_RESTORED`. Each pass is bounded to 100 files per agency. A missing archive or
  failed write/receipt leaves the lifecycle event unchanged and alerts; the next pass retries.
  The job keeps its rotating page cursor in `/var/lib/cya/photo-restore-state` and can write only
  that folder and the private photo store, never the purge spool (issue #558).
  The same pass also fetches the missing server copies of files on open property incidents and on
  incidents resolved within the last 30 days, checked by SHA-256 and their JPEG or PDF signature
  (`PROPERTY_INCIDENT_FILE_SERVER_COPY_RESTORE`, FS-8, issue #617), and those of maintenance
  drafts that are open and of work posted within 30 days
  (`MAINTENANCE_FILE_SERVER_COPY_RESTORE`, issue #809), up to `--limit` more of each per agency
  per pass. A purged file is never fetched.
- **Photo purge replay during restore** (PHO-7, issue #343): before a restored agency is
  reachable, keep its routing maintenance reason at `MANUAL` for the entire replay. From the
  routing deployment, export that agency's committed purge markers to the private shared spool;
  this command reads routing data only:

  ```sh
  manage.py export_deficiency_photo_purges_for_restore --agency-id <agency-uuid> --limit 10000
  ```

  Then, from the agency deployment connected to that restored database, apply the spool while
  the routing fence is still `MANUAL`:

  ```sh
  manage.py apply_deficiency_photo_purges_before_restore_release \
    --organization-id <agency-uuid> --limit 10000
  ```

  The agency command refuses to run without the manual fence. It records any missing purge
  receipt, confirms delivery, removes the local server copy, and consumes each spool record only
  after cleanup succeeds. `--limit` is a page size: each command pages until every marker is
  exported or applied, and the agency command checks the fence again for each page and fails if
  any spool record remains. If either command fails, or the export count differs from the
  agency's routing purge markers or from the apply count, keep the fence in place, investigate,
  and run the agency command again; do not expose the restored agency. Release the fence only after
  checking the export/apply counts and logs. These are one-time restore steps, not timers.
  The same commands carry purges of property incident files (issue #617): the agency command
  replays them as the service `worker.photo_purge_restore`, first marking a file the backup
  still shows as current removed, and deletes a restored local copy whose file the backup
  predates.
- **Overdue problem notices:** run `manage.py notify_overdue --limit 50` every
  5 minutes (`cya-notify-overdue`). Each pass covers every active organization and
  notifies each overdue deficiency once per governing deadline, so a late or
  repeated pass sends nothing twice. It needs no sender: it writes notices, and
  delivery emails them.
- **Check-due notices:** run `manage.py notify_check_due --limit 50` every
  5 minutes (`cya-notify-check-due`). It notifies each vehicle's crew once per due
  instant (issue #202). Releases before issue #202 part 3 do not have the command;
  the host profiles' unit skips the run on such a release instead of failing.
- **Expiration warning notices:** run `manage.py notify_expiration_warnings --limit 50`
  every hour (`cya-notify-expiration-warnings`). It notifies once per seal or item, expiration
  and warning interval, and once when an item is expired (SPEC 10.15 AEX-4, issues #609 and
  #880); releases before #609 skip the run.
- **Kit and cabinet audits:** run `manage.py select_kit_audits` every hour
  (`cya-kit-audits`, at minute 17). For each active audit program it selects the current
  period once (a rerun replays, so a late or repeated pass selects nothing twice), and it
  withdraws outstanding audits whose kit or cabinet is no longer sealable (SPEC 18.0.0 KAUD-2
  to KAUD-4, issue #608). A periodic program is looked at every hour and selects at most once a
  day; a period with nothing to select writes nothing. `--dry-run` lists the due periods and
  writes nothing. A failure in one program or organization is logged with a fixed code
  (`KIT_AUDIT_SELECT_FAILED`, `KIT_AUDIT_ORGANIZATION_FAILED` and the like) and the rest still
  run; the pass then exits with an error, so the unit's failure alert fires. Releases before
  issue #608 do not have the command; the unit skips the run on such a release.
- **Session cleanup:** run `manage.py close_inactive_sessions --limit 200` on an
  operator-selected cadence. It is idempotent and ends at most 200 sessions per
  pass, earliest end instant first. A session ends at its end instant: six idle
  hours after its last activity, or its resume deadline (opened_at plus the
  organization's resume limit, default 6 hours, captured at open) when that comes
  first (SPEC SES-8, SES-9). Each ending is stamped at that instant, not when the
  job runs: `AUTO_INCOMPLETE` for inactivity, `DEADLINE_INCOMPLETE` at the
  deadline. Enforcement never waits for the job: past its end instant a session
  already reads as ended and refuses checks, and past its deadline it refuses
  reopen and join. The command prints `closed= at_deadline= skipped= failed=` and
  exits nonzero if any close fails. `--dry-run` lists the sessions due
  (`due session=… ends_at=…`, then `due=N`) and writes nothing; use it to check a
  backlog before the first run after an upgrade.

The scheduler must not make application startup depend on job success. Alert on
missed or failed runs through the approved operational path; do not silently
ignore nonzero exits or positive notification `errors`/`collisions`; the
notification commands exit successfully when only some notices fail, so read
those counts in the journal. The exact frequency for notification jobs and
session cleanup is a deployment choice, not a new product default. See
[obligation generation](obligation-generation.md), [notification delivery](notifications.md)
and [session cleanup](inspection-sessions.md).

## Proxy and application service

Keep the public listener closed until the readiness gaps above are resolved.
Run the pinned uvicorn from the release directory's `local/venv` (where the
hash-checked dependencies were installed above), with the release directory as
working directory so `cya` imports, the runtime-only environment and the
unprivileged service identity:

```sh
local/venv/bin/uvicorn cya.asgi:application \
    --uds /run/cya/app.sock --workers 1 --loop asyncio --http h11 --ws wsproto \
    --lifespan off --no-proxy-headers --no-access-log --no-server-header \
    --timeout-graceful-shutdown 10
```

Each flag is checked against `uvicorn --help` for 0.54.0, and
`cya/tests/test_asgi_server.py` parses this exact block with uvicorn's own
command line and serves HTTP and the live-update WebSocket through it:

- `--workers 1` and no `--reload`: one process, the default (DEP-2). Setting the count
  explicitly stops a `WEB_CONCURRENCY` variable from raising it. For several processes,
  see [several application processes](#several-application-processes-spec-dep-2-amendment-820).
- `--uds`: a Unix socket for the proxy (DEP-10). uvicorn creates a new socket
  file with mode 0666 (0.54.0 `Server.startup`; a file already at that path
  keeps its mode), so the directory controls access. Create it owned by the
  service identity, mode 0750, with a group only the proxy's identity shares,
  and check that other local accounts cannot connect. If loopback is used
  instead, replace `--uds` with `--host 127.0.0.1 --port <port>`; any local
  process can then reach the application.
- `--loop asyncio --http h11 --ws wsproto`: the pinned pure-Python
  implementations, so installing an optional accelerator later cannot change
  them.
- `--lifespan off`: the application's Channels router has no lifespan handler
  and refuses lifespan events.
- `--no-proxy-headers`: otherwise uvicorn trusts `X-Forwarded-For` and
  `X-Forwarded-Proto` from loopback and rewrites the client address and scheme,
  bypassing `CYA_TRUST_PROXY_SSL_HEADER` and the `X-Real-IP` rule below.
- `--no-access-log`: uvicorn's access log records full request lines, including
  OAuth codes in `/auth/callback/` query strings; keep access logging at the
  proxy under the log rules below.
- `--timeout-graceful-shutdown 10`: without it, a restart waits indefinitely for
  open WebSockets to close.

Bound the service's resources and restarts in its supervisor and recheck the
process count after restart. No service unit is installed by this draft.

At the proxy, terminate TLS, reject unknown hosts and forward only to the local
upstream. Overwrite client-supplied forwarded protocol/host headers: set
`X-Forwarded-Proto` to the real scheme on every request (with nginx,
`proxy_set_header X-Forwarded-Proto $scheme;`) and forward the client's `Host`
(`proxy_set_header Host $host;`), which Django compares with the HTTPS `Origin` of
form and API posts. Only then set `CYA_TRUST_PROXY_SSL_HEADER=1`, and only while
the app is unreachable except through the proxy (DEP-10): otherwise a client could
claim HTTPS. Then set `CYA_SSL_REDIRECT=1` and `CYA_HSTS_SECONDS=300`; startup
refuses either without the trust setting, because behind the proxy every request
would look like plain HTTP. Check HTTPS POST/CSRF and the sign-in callback before
increasing the HSTS duration. `manage.py check --deploy` then no longer reports
`security.W004`/`W008`; `W005`/`W021` remain while subdomains and preload are off. Do not expose generic private files,
configuration directories or database dumps through a catch-all file server.

Rate-limit sign-in at the proxy and in the application. With nginx,
`limit_req_zone` defines the key/rate in the HTTP context and `limit_req` applies
it to locations; use a bounded burst and intentional rejection status. Configure
all `/auth/` entry points, especially login and callback, without blocking
legitimate shared-IP crew sign-ins. Tune and record rates on the rehearsal host.
The application limit (`cya/accounts/ratelimit.py`) counts the sign-in page (`GET /auth/login/`),
starting sign-in (`POST /auth/login/`) and `/auth/callback/` separately per client address and answers 429 with
`Retry-After` before any sign-in cookie, session, audit record or call to Google.
Behind the proxy it keys on `X-Real-IP` only when `CYA_TRUST_PROXY_SSL_HEADER=1`,
so the proxy must overwrite that header on every request
(`proxy_set_header X-Real-IP $remote_addr;`). A missing or malformed value falls
back to the connection's address, which every client shares: the proxy's
loopback address, or an empty key over the Unix socket, where uvicorn reports
no client address. With one process the counters live in that process and reset on
restart; with several they live in the shared store (DEP-2, amendment 8.2.0). Pages that re-read a
panel in the background get 401 when signed out and stop, instead of following a
redirect to `/auth/login/` ([issue #37](https://github.com/JustApu/CheckYourAmbulance/issues/37)), so a tab left open past its
session does not count against the limit; check this on the rehearsal host. Do not trust arbitrary
client IP headers for limiting. Protect exports at both layers before adding their
routes; do not invent a current `/export/` endpoint.

The shell currently includes its stylesheet/script inline; there is no current
static collection step to assume. The application also exposes the authenticated
WebSocket route `/ws/v1/vehicles/<uuid>/live/` through `cya.asgi:application`.
The launch command above serves HTTP and WebSocket in the same process: the
current in-memory Channels layer is process-local, and splitting HTTP
publishing from the socket consumer loses updates. Configure the proxy to
forward WebSocket upgrade/connection headers for this route and set bounded
handshake, read and idle timeouts using the selected proxy's documentation. The
Origin allow-list comes from `CYA_ALLOWED_HOSTS`; the consumer also checks the
signed session, current role, organization and vehicle access, then rechecks
authorization at the configured interval. These messages are identifier-only
hints, except the rows a check changed, which go only to that session's
participants (SPEC 8.3.0); clients must reread authoritative state after
reconnect. See [live updates](live-updates.md) for the event and recovery
contract. Run several application processes only with the shared store configured
([several application processes](#several-application-processes-spec-dep-2-amendment-820));
the per-user socket limit is then counted per process.

Keep access/error logs private and bounded. Exclude OAuth codes/query strings,
authorization headers, cookies, tokens and request bodies from logs and error
reports; verify at both proxy and app server, including errors. Do not publish
raw logs. [issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8) completed throwaway-host induction and delivery tests for unreachable site, certificate expiry within 14 days, disk space, stale backup/log shipping, refused DB connections and repeated 5xx errors, delivered to the operator and deputy-role recipient. Before the pilot, install the approved alert jobs on the selected Ubuntu host and confirm production delivery and clearing as part of DEP-12. Until a human deputy is appointed in M7, the configured synthetic deputy mailbox satisfies DEP-12 and AC-38(4)’s deputy-recipient requirement. After appointment, alerts must reach the operator and appointed human deputy. The synthetic mailbox is not the human deputy and must not be represented as one.

### Several application processes (SPEC DEP-2, amendment 8.2.0)

One process with the in-memory layer, as above, stays a supported configuration. To run several
([issue #278](https://github.com/JustApu/CheckYourAmbulance/issues/278)), add a Redis-compatible
server on the same host (Redis 6 or later, or Valkey) and point the application at it. The
server holds no record of work: only live-update messages in flight and the sign-in counters,
both of which expire. It needs no backup.

**Rehearsed on Rocky Linux 9.8 (2026-11-26); not yet on Ubuntu.** On the Rocky rehearsal host
the distribution's AppStream package `valkey` 8.1.10 (`dnf install valkey`) was configured as
below. Its unit runs as the `valkey` identity with `/run/valkey` as runtime directory, so the
socket was `/run/valkey/valkey.sock`. The settings went in a root:valkey 0640 file included
from `/etc/valkey/valkey.conf`, and the application identity was added to the `valkey` group.
Checks made there:
- no TCP listener;
- a client without the password is refused (`NOAUTH`);
- the application identity connects and an unrelated account is refused at the socket;
- `CONFIG GET save` is empty;
- through the application's own code, the shared layer was selected and carried a group message,
  and two sign-in limiters shared one limit;
- in 3-process load runs, every client received pushes published by other processes
  ([performance record](issue-67-performance.md#issue-278-several-processes-the-readiness-floor-and-pushed-rows-2026-11-26)).

The failure path (step 5) and the browser checks (step 4) are not yet rehearsed. On Ubuntu, record
the package, version and evidence here when they are run.

*2026-12-11, go-live host (Ubuntu 26.04):* the package is `valkey-server` 9.0.6 from Ubuntu's
repositories. Its unit also uses `/run/valkey`, so the socket is `/run/valkey/valkey.sock`: use
that path, not step 1's `/run/cya-store/store.sock`, in the server's settings and in
`CYA_SHARED_STORE_URL`. Step 1's settings went in `/etc/valkey/cya.conf` (root:valkey, 0640),
included at the end of `/etc/valkey/valkey.conf`, and the application identity joined the
`valkey` group. The application still runs one process and is not yet pointed at the store,
so steps 2 to 5 have not been run on Ubuntu.

**A drop-in that resets `EnvironmentFile=`.** Put the store settings in a drop-in whose name sorts
after every other drop-in of the application's service. On the rehearsal host another drop-in
cleared `EnvironmentFile=` before naming its own file, and because it sorted later it silently
removed the store settings. The application then ran its processes with the in-memory layer;
Valkey's own `INFO stats` (`total_commands_processed`) showed it. Check `systemctl cat` for the
service, and confirm the store's command count rises during use.

1. **Install and confine the server.** Use the distribution's package. Configure it so that
   only the application can reach it:
   ```text
   port 0                                   # no TCP listener
   unixsocket /run/cya-store/store.sock
   unixsocketperm 770                       # owner and group only
   requirepass <from the root-only secrets file>
   save ""                                  # no snapshots: nothing to keep
   appendonly no
   maxmemory 128mb
   maxmemory-policy volatile-lru            # every key the application writes expires
   ```
   Run it as its own service identity. Put the application's identity in the socket's group
   and no other account. If a loopback listener is used instead of the socket, bind it to
   127.0.0.1 only; the application refuses any other host at startup.
2. **Configure the application.** Add these to the runtime environment file. The password goes
   only in the root-only secrets file, never in a URL:
   ```text
   CYA_SHARED_STORE_URL=unix:///run/cya-store/store.sock
   CYA_SHARED_STORE_PASSWORD=<the same password>
   ```
   Startup refuses a URL with another scheme, a host other than loopback, credentials inside
   the URL, or no password (`cya/core/shared_store.py`).
3. **Choose the process count.** Replace `--workers 1` with `--workers N`. Leave at least one
   core for the database. Each process holds its own caches, so allow about 250 MB of memory
   per process; raise the service's `MemoryMax` to match. With a store configured, start the
   store first (`Wants=` and `After=` the store's unit). The application still starts without
   the store, but has no live updates until the store is available.
4. **Check delivery across processes.** Open one vehicle's checklist in two browser sessions.
   Record a check in one and confirm the other shows it within SPEC §17.3's targets. Repeat a
   few times with fresh sessions, because each connection lands on any process. Then sign in
   repeatedly from one address past `CYA_SIGNIN_RATE_LIMIT`: the limit must hold across
   processes.
5. **Check the failure path.** Stop the store. Recording and reading must continue: screens
   show their live-update banner and catch up when the store returns. Sign-in is then counted
   in each process (logged as "shared sign-in counters unavailable") and the proxy's limit
   still applies. Start the store again and confirm live updates resume.

## Operations alerts (SPEC DEP-13, issue #8)

Alerts go by email through the **server relay** to the operator and deputy-role addresses. A system administrator sets both on the console's **Server mail** page (`/system-admin/server-mail/`; SPEC 13.0.0, [issue #445](https://github.com/JustApu/CheckYourAmbulance/issues/445)). They are stored in the routing database, never in an agency's, and an agency's own **Administration → Outgoing mail** relay serves only that agency's notification email. Until a human deputy is appointed in M7, the configured synthetic deputy mailbox satisfies DEP-12 and AC-38(4)’s deputy-recipient requirement. After appointment, alerts must reach the operator and appointed human deputy. The synthetic mailbox is not the human deputy and must not be represented as one.
(see [notifications](notifications.md#outgoing-mail-relay-spec-420-dep-13-issue-8)). The host side
is `deploy/monitoring/`. It uses the standard library only, so it keeps working while the
application, its virtual environment or the database is down.

| File | Install as | Purpose |
|---|---|---|
| `cya-alerts` | `/usr/local/sbin/cya-alerts`, root, mode 0755 | `check`, `probe URL` and `send-test` |
| `cya-mail-relay-export.service` and `.timer` | `/etc/systemd/system/` | Root runs `manage.py export_mail_relay` every 5 minutes. It reads the server relay and recipients from the routing database only (no agency database) and writes `/etc/check-your-ambulance/mail-relay.json` (root, 0600), the host copy |
| `cya-monitor.service` and `.timer` | `/etc/systemd/system/` | Root runs `cya-alerts check` every 5 minutes. No dependency on MariaDB or the application |
| `monitor.json.example` | `/etc/check-your-ambulance/monitor.json` (root, 0644; no secrets) | Certificate paths (replace `__HOSTNAME__`), disks and their thresholds, the jobs to watch |
| `cya-probe.service` and `.timer` | On **another** host the agency controls (replace `__SITE_URL__`) | `cya-alerts probe https://…` every 5 minutes. It alerts after 2 failures in a row |

**Setup:**
1. Set `CYA_MAIL_RELAY_KEY` in the runtime environment file, if the relay uses a password.
2. As a system administrator, open **Server mail** in the console. Save the server relay and the
   operator and deputy addresses, then use **Send test email** there. The page is refused while you
   have troubleshooting access open; end it first. The password is never shown back; leave the
   field blank to keep it.
3. Run `systemctl start cya-mail-relay-export.service` once.
4. Run `/usr/local/sbin/cya-alerts send-test`. This checks the host path end to end.
5. Enable both timers.
6. On the probe host:
   - copy the relay host copy, root-owned and mode 0600, to the path in its `monitor.json`;
   - re-copy it after any relay change;
   - enable `cya-probe.timer`.
7. Set up the hosted uptime monitor as well. The owner holds the account and sets its recipients to the operator and deputy-role recipient described above. Until a human deputy is appointed in M7, use the configured synthetic deputy mailbox; after appointment, use the appointed human deputy. Set its re-notification interval to no less than 6 hours. It counts toward the DEP-12 delivery gate (owner decision 2026-11-16).

**What alerts** (DEP-10 and DEP-13):
- a certificate expiring within 14 days, or one that cannot be read;
- low free space, under 10% or under 2 GB, on each watched file system (see **Disks** below);
- a full backup not completed within 26 hours, or binary-log shipping not completed within 10 minutes.
  A job's last run is the finish time systemd holds for it; after a reboot, or once systemd
  unloads the idle unit, that is empty, and the check reads the newest successful run from
  the journal instead ([#520](https://github.com/JustApu/CheckYourAmbulance/issues/520)). Keep
  the journal's retention longer than the longest `stale_after` (26 hours).
  Shipping runs every 5 minutes, so 10 minutes keeps the alert inside the DEP-6 15-minute RPO
  (owner decision 2026-12-03). A host's `monitor.json` that sets `stale_after` replaces the
  default, so on an existing host change `cya-backup-binlog.service` there from 1200 to 600;
- `mariadb-admin ping` failing;
- 20 or more 5xx responses in the last 10 minutes of the nginx access log. Only the last 4 MB is read;
- a watched job whose last run failed: obligations, sessions, the three notification jobs, both backups, the relay export, and the certificate renewal (`certbot.service` on Ubuntu, `certbot-renew.service` on Rocky; a unit that isn't installed is skipped). Without the renewal job, a failed renewal is reported only by the 14-day expiry alert, about 16 days after renewal first fails;
- a missing host copy, or one more than 2 hours old;
- from the probe host, the site unreachable.

**Disks** ([issue #348](https://github.com/JustApu/CheckYourAmbulance/issues/348)):
- **What is watched:**
  - each path in `disks` (the example lists `/`);
  - with `database_disks` on (the default), also the file systems holding MariaDB's data directory and binary logs, as MariaDB reports them (`@@datadir`, `@@log_bin_basename`).

  The database's directories are found whatever the distribution calls them (`/var/lib/mysql` on Rocky, `/var/lib/mariadb` on Ubuntu 26.04), and also when they are on a separate disk or bind mount. If MariaDB can't be queried, the database alert covers it and those directories are skipped for that run.
- **A listed path that doesn't exist is a condition** ("The watched disk path … does not exist"), not skipped. When upgrading from an older `monitor.json`, remove paths that don't exist on the host, such as `/var/lib/mysql` on Ubuntu. The database lookup now covers them.
- **Thresholds:** a file system is low when its free space is under `disk_min_free_percent` (10) **or** under `disk_min_free_gb` (2). A percentage alone is too little on a small data disk; size the floor to at least what a restore copy, snapshot or dump would need there. A `disks` entry can instead be an object with its own thresholds, for example `{"path": "/srv/backups", "min_free_gb": 20}`.
- **Each file system is reported once,** under the first path that reaches it, using the strictest thresholds of the paths that reach it.
- **After a storage change** (a new disk, a moved data directory or binary logs, a bind mount), check where each directory really lives with `findmnt -T <path>`. Run `cya-alerts check` once and read the journal.

**Time-zone rules** ([issue #482](https://github.com/JustApu/CheckYourAmbulance/issues/482)). The check alerts when the installed IANA rules (`tzdata_file`, by default `/usr/share/zoneinfo/tzdata.zi`) are older than `tzdata_max_age_days` (365, owner decision 2026-12-08), or can't be read. Their age is the file's time, which the package manager keeps from the package, and the alert names the version from its first line. Rules a year old mean the `tzdata` package isn't getting security updates, and a change in daylight-saving law would not reach the application. Update the package, then follow the time-zone rules note under [Provisioning an agency](#provisioning-an-agency-spec-900-ten-10-issue-364).

**Timing.** Each condition is emailed once when it starts, at most every 6 hours while it lasts,
and once when it clears. A send that fails is retried on the next run. The state is kept in
`/var/lib/cya-monitor/state.json` (0600).

**What alerts contain.** The host name and the condition. They never include settings or secrets.
Output goes only to the journal, as short lines without addresses. Keep the journal's retention
short and separate from audit records.

**Before the pilot (DEP-12):** induce each condition on a throwaway server, then record that the
operator and configured deputy-role recipient received the start and the clear. Until a human deputy
is appointed in M7, the configured synthetic deputy mailbox satisfies the deputy-recipient requirement;
after appointment, alerts must reach the operator and appointed human deputy. The synthetic mailbox is
not the human deputy and must not be represented as one. Suggested ways to induce each one:
- a short-lived certificate in `certificates`;
- a disk-fill file, or a temporary configuration copy with a raised `disk_min_free_gb` and its own `state_file` (on the database's file system too);
- stopping a backup timer;
- stopping MariaDB;
- a burst of requests to a route that returns 502;
- a failing job;
- deleting the host copy;
- stopping the proxy, as seen from both the probe host and the hosted monitor; confirm both deliver the outage and recovery to the operator and the configured deputy-role recipient defined above.

## Mail-host log retention (issue #339)

Every CheckYour-run mail host keeps no journal or rotated syslog entry older than 90 days (owner decision, 2026-11-30), with a size cap that preserves free space. That means the application host, which is also the default relay, and the website contact-form host. Mail logs hold envelope addresses and delivery status only, never message bodies. The policy and the privacy-request workflow are in [privacy operations](privacy-operations.md).

1. Install [`deploy/mail/60-cya-retention.conf`](../deploy/mail/60-cya-retention.conf) as `/etc/systemd/journald.conf.d/60-cya-retention.conf` (root, 0644), then `systemctl restart systemd-journald`. Confirm with `systemd-analyze cat-config systemd/journald.conf`: the effective values are `Storage=persistent`, `MaxRetentionSec=87day`, `MaxFileSec=1day`, `SystemMaxUse=1G` and `SystemKeepFree=15%`.
   Then install [`cya-journal-retention.service`](../deploy/mail/cya-journal-retention.service) and [`.timer`](../deploy/mail/cya-journal-retention.timer) in `/etc/systemd/system/` (root, 0644), run `systemctl daemon-reload` and `systemctl enable --now cya-journal-retention.timer`, then `systemctl start cya-journal-retention.service` once and check that it succeeded (`systemctl status`). journald rotates only when it writes and vacuums only archived files, so the timer's daily forced rotation and 87-day vacuum are what keep a quiet host's oldest entry under 90 days.
2. Where rsyslog writes files (Rocky: `/var/log/maillog`, `/var/log/messages` and the others in `/etc/logrotate.d/rsyslog`), confirm `/etc/logrotate.conf` keeps `weekly` and `rotate 4` (about 5 weeks of files), add `maxage 82` to that block as a backstop, and check it with `logrotate -d /etc/logrotate.d/rsyslog`. Ubuntu 26.04 hosts are journal-only and need no logrotate change.
3. Confirm the queue lifetimes: `postconf maximal_queue_lifetime bounce_queue_lifetime` prints `5d` for both.
4. Confirm nothing logs content: `postconf -h header_checks body_checks always_bcc debug_peer_list` prints four empty lines, and OpenDKIM has no debug options. Then send one synthetic message and check that its journal lines (`journalctl -t postfix/cleanup -t postfix/smtp -t postfix/qmgr -t opendkim --since -10min`) hold only envelope keys (`from=`, `to=`, `relay=`, `status=`, `dsn=`, `size=`, `delay=`) and no subject or body.
5. Record the check in the host evidence: the date, the effective values, and the oldest journal entry (`journalctl -q -o short-iso | head -1`), which must be less than 90 days old. Never paste addresses or log lines into GitHub. `systemctl list-timers cya-journal-retention.timer` shows the next run.

## Upgrade, failure and recovery

Rehearse OS/database/app updates on the synthetic host first, review dependency
changes, and pin the reviewed release. During maintenance keep the prior code
and protected configuration available to the operator. Check backup freshness,
announce the outage/paper procedure, stop writes, apply the reviewed migration
plan, verify guards/grants and repeat the authorized/denied/replay checks before
reopening. Restart after OS patches when required and repeat network checks.

If app startup or verification fails, keep traffic closed. Revert code only when
it is compatible with the current schema; do not assume a schema downgrade is
safe. A database restore can lose accepted writes and requires owner approval
(DEP-7), followed by the [backup and point-in-time recovery](#backup-and-point-in-time-recovery) procedure and verification. Preserve
audit history and binary logs; do not prune or recreate tables to recover.
After a restore, rebuild, reinstall or `RESET MASTER` on the database server, or when it is
uncertain whether its binary-log numbering continues, resume backups only under a new
`BACKUP_SOURCE_ID`, starting with a full backup (restore step 6 under
[Backup and point-in-time recovery](#backup-and-point-in-time-recovery)).
The RPO is 15 minutes, RTO 24 hours; provider snapshots alone do not prove either.

**An interrupted `migrate`** (a dropped session, a killed process, a reboot). MariaDB makes some single DDL statements atomic, but others are only crash-safe, and a Django migration can run several statements and data steps. So an interrupted migration can leave **some of its operations applied** and the migration itself unrecorded. Keep traffic closed, take a backup if none is current, and:
1. **Find where it stopped:** for the routing database, `migrate --database routing --plan` (or `showmigrations --database routing`) shows the first unrecorded migration. For an agency, the failed `for_agencies -- migrate` or `migrate_agencies` run names the agency and leaves its fence up, and `for_agencies` refuses every other command for a fenced agency: read that agency database's `django_migrations` table in a DBA or schema-owner SQL session and compare it with the release's migrations. Read that migration's operations and compare each one with the schema (`SHOW CREATE TABLE`, `information_schema`).
2. **If none of its operations is present,** rerun the same command: `migrate --database routing --noinput`, or `for_agencies --agency <id> -- migrate --noinput` for an agency.
3. **If some are present,** don't rerun blindly and don't fake it. Recover that migration operation by operation: finish or undo the remaining operations as the migration and its release notes describe, then rerun. Ask for review when unsure. A migration's own checks may refuse to run on a partly changed schema, which is intended.
4. **Fake only when every operation is confirmed present** (`migrate --database routing <app> <migration> --fake`, or `for_agencies --agency <id> -- migrate <app> <migration> --fake` for an agency), then rerun the command from step 2.
5. **When it completes,** run the usual post-migration checks: `migrate --database routing --check`, `verify_audit_schema` (the routing database), `for_agencies --all-agencies --include-suspended -- verify_audit_schema`, runtime grants for the routing login and each agency, then `verify_audit_runtime` and `for_agencies --all-agencies -- verify_audit_runtime` (see [Database setup and migrations](#database-setup-and-migrations)).

**What was tested.** This covers only the [PR #330](https://github.com/JustApu/CheckYourAmbulance/pull/330) chain (`cya_checks 0024`, `0025`, `cya_core 0007`), on 2026-11-30, on a throwaway database (MariaDB 10.11, synthetic schema). `0024` drops its keys and indexes in **one** `ALTER TABLE` statement, and `0025` and `cya_core 0007` change no SQL, so each of these is applied whole or not at all.
- Nine `migrate` runs were killed with `kill -9` at different moments. They had applied none, two or all three migrations. Each rerun completed, and `migrate --check` and `verify_audit_schema` were clean.
- I simulated `0024` applied but unrecorded by removing its record after it ran. The rerun refused with `expected one single-column foreign key, found []`. After confirming that `check_obligation_link` had only its organization-pair foreign keys, `migrate cya_checks 0024 --fake` and then `migrate` recovered it.

Other migrations need their own check before release.

**Running the previous release on the new schema.** Reverting code without reversing the schema is the normal rollback. The release notes must say whether the previous release runs on the new schema. For the [PR #330](https://github.com/JustApu/CheckYourAmbulance/pull/330) migrations (`cya_checks 0024`, `0025`, `cya_core 0007`), the previous release `34ba743` was checked on the new schema (2026-11-30, throwaway database on MariaDB 10.11): `check`, `migrate --check` and `verify_audit_schema` were clean, and its check-save and obligation-link tests passed (64 tests).

**Release step: Inventory dashboard preferences** (issue #603, SPEC 10.12 IRP-2). Agency migrations `cya_inventory 0009_inventory_dashboard_preference` and `0010_inventory_dashboard_preference_rules` add the per-user layout table, organization/user constraints and immutable identity trigger. The agency runtime account gains `SELECT, INSERT, UPDATE` on `inventory_dashboard_preference`; it gets no `DELETE`, and the table's rows are written through the audited `SAVE_INVENTORY_DASHBOARD` command. With traffic and scheduled jobs stopped, as the schema owner run `migrate --database routing`, then `migrate_agencies`. As the DBA, for each agency preview `for_agencies --agency <agency id> -- audit_runtime_grants --user <agency account> --host <account host> --dry-run`, then run it without `--dry-run`. Before restarting traffic, run `for_agencies --all-agencies --include-suspended -- verify_audit_schema` and `for_agencies --all-agencies -- verify_audit_runtime`. Reversing migration `0010` is refused while any dashboard preference row exists; do not remove saved preferences to make a rollback succeed.

**Release steps and the migrations reset.** The release steps below were written for the old
migration chain, and the migration numbers they name are that chain's (for example
`cya_routing 0019`). Since the reset ([issue #501](https://github.com/JustApu/CheckYourAmbulance/issues/501)),
those tables, triggers and seeds are built by the reset migrations, and a database from before
the reset moves to them as described in [Database setup and migrations](#database-setup-and-migrations).
Each step's other actions (runtime grants, timers, settings, commands such as
`record_agency_zone`) still apply to a host that had not had that release: carry them out at
the deploy that moves it. A step's rollback note (a migration that refuses to reverse) describes
the old chain; after the reset, going back to an earlier release means restoring the databases.

**Release step: private deficiency photo storage** ([issue #343](https://github.com/JustApu/CheckYourAmbulance/issues/343), SPEC 17.10). Routing migration `cya_routing 0005` adds the append-only purge marker and archive-deletion receipt. Agency migrations `cya_deficiencies 0005`–`0009` add six append-only photo tables and their organization fences. With traffic and scheduled jobs stopped, as the schema owner run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview and apply `audit_runtime_grants --routing --user <routing account> --host <account host>`; this grants `SELECT, INSERT` on `routing_photo_purge` and `SELECT` on `routing_photo_purge_archive_deletion`. For every agency, preview then apply `for_agencies --all-agencies --include-suspended -- audit_runtime_grants --user <agency account> --host <account host>`; this grants `SELECT, INSERT` on the six photo tables. Before restarting traffic, run `verify_audit_schema`, `for_agencies --all-agencies --include-suspended -- verify_audit_schema`, `verify_audit_runtime`, and `for_agencies --all-agencies -- verify_audit_runtime`. This release step applies even where photo storage is not configured: the deficiency photo-list GET still queries the agency tables. Uploads remain unavailable until the scanner, isolated decoder, private store, archive read-back and timers are configured as described below.
**Release step: agency modules** ([issue #541](https://github.com/JustApu/CheckYourAmbulance/issues/541), SPEC 16.0.0 TEN-7, §3.3a). Routing migration `cya_routing 0004_agency_modules` adds `routing_agency_module_change`, each agency's module subscriptions, append-only; an insert trigger requires each change's routing audit event (copied to the agency's audit log), whatever its source. The migration subscribes every agency that already exists to Ambulance checks (`vehicle_checks`) before it installs that trigger, so those are the only rows without an event, and no user's pages or rights change. It also adds `modules` to `routing_provisioning_request` (a request made before it names Ambulance checks) and keeps it fixed in the request's update trigger. A route of a module the agency does not have answers 404, its actions and commands are refused, and its recurring jobs skip the agency (`for_agencies` prints `skipped, it does not have <module>`); shared notification delivery is core, but queued notices owned by an inactive module pause until it is resubscribed. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`. As the DBA, preview `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run` (it now lists only `SELECT` on `routing_agency_module_change`), then run it without `--dry-run`. Until the routing login holds that grant, every agency request fails, so install it before restarting the application. Then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. From this release on, `provision_agency` needs at least one `--module` value, and a console request needs at least one module selected. Reversing the migration removes the table and the column; the release before it has no module gate.

**Release step: changing an agency's modules in the console** ([issue #541](https://github.com/JustApu/CheckYourAmbulance/issues/541), SPEC 16.0.0 TEN-7). An agency's console page gains **Modules**: an active system administrator subscribes the agency to a module or ends a subscription, with a reason. Each change records its routing audit event, copied to the agency's audit log, and an append-only `routing_agency_module_change` row (source `CONSOLE`); the table's insert trigger refuses a row without its event. An agency keeps at least one module. Inventory is now subscribable; while off, its route and navigation are hidden and its data is retained. Shared notification delivery filters events by their owning module, pausing queued email and hiding inbox/failure rows until resubscription. There is no migration. The routing runtime login gains `INSERT` on `routing_agency_module_change`. As the DBA, preview `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run` (it now lists `SELECT, INSERT` on that table), then run it without `--dry-run`, and run `verify_audit_runtime` in the runtime role. Until the grant is installed, a change on the **Modules** page fails with "could not be confirmed" and changes nothing; every other page works.

**Release step: vehicle activity baseline** ([issue #130](https://github.com/JustApu/CheckYourAmbulance/issues/130) part 2). The release that adds `vehicle_activity_event` needs one extra step, run before traffic reopens:
1. Apply the migration plan and install the runtime grants as usual (each agency's through `for_agencies`, see [Database setup and migrations](#database-setup-and-migrations)).
2. In the protected runtime environment, record each existing vehicle's current active flag as its activity baseline:

   ```sh
   local/venv/bin/python manage.py record_vehicle_activity_baseline --organization <org-uuid> --dry-run
   local/venv/bin/python manage.py record_vehicle_activity_baseline --organization <org-uuid>
   ```

   The dry run reports how many vehicles, and how many inactive ones, would get a baseline. The real run is one audited command attributed to a service identity, with a fixed operation id, so rerunning it replays the first result and writes nothing.

Until it has run, deactivating or reactivating a vehicle is refused. Obligation projections need no rebuild for this release: activity is attached at read time, like operational status.

**Release step: the groups for equipment checks** ([issue #845](https://github.com/JustApu/CheckYourAmbulance/issues/845), SPEC 22.0.0 MAZ-2). The release that opens equipment checks gives *check equipment* and *manage checks* once to every agency that already has Equipment maintenance. There is no migration. After `migrate_agencies`, and before traffic reopens, run in the protected runtime environment:

```sh
local/venv/bin/python manage.py for_agencies --all-agencies --include-suspended -- grant_equipment_check_groups
```

It prints the number of grants for each agency and skips one without the module. It is one audited command for each agency with a fixed operation id, so rerunning it replays the first result and writes nothing, and what an Administrator changed since stays. Until it has run, nobody in such an agency can check equipment unless an Administrator gives the groups on the permissions page.

The release notes of that release tell agencies with Equipment maintenance:

> Equipment can now be checked in Equipment maintenance: each asset can have its own checklist, a schedule, checks, problems and reports. Two permission groups are new. *Check equipment* went to Crew, Supply Officers, Vehicle Officers, Supervisors and Administrators. *Manage checks* went to Supervisors and Administrators. Any other role that held every other group of the module got both. An Administrator can change this on the permissions page. Nothing is due and no email is sent until someone gives an asset a checklist with a schedule or an expiration date.

The [guide to equipment checks](equipment-checks.md) can go with them.

**Release step: the routing audit log** ([issue #368](https://github.com/JustApu/CheckYourAmbulance/issues/368)). The release that adds `routing_audit_event` (migration `cya_routing 0005`) changes the routing login's grants: from it on, the routing login must also hold `SELECT` and `INSERT` on that table, and the application refuses a routing connection whose login lacks them, so until they are installed every request fails. With traffic and the scheduled jobs stopped, as the schema owner: `migrate --database routing`, then `migrate_agencies` (each agency's record must list the new migration, or the agency is refused as behind). Then, as the DBA, `audit_runtime_grants --routing --user <routing account> --host <account host>`, with `--dry-run` first; rerunning it adds only the missing privilege. Then `verify_audit_runtime` in the runtime role, and `verify_audit_schema` as the schema owner with no agency selected, which from this release checks the routing database's audit log and its append-only triggers. Start traffic only after these pass.

**Release step: inventory archive** ([issue #606](https://github.com/JustApu/CheckYourAmbulance/issues/606), SPEC 10.12 IRP-5). Inventory migrations `0003` and `0004` add the append-only tables `inventory_archive_rule`, `archive_event` and `legal_hold`. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate_agencies`; as the DBA, for each agency database, `audit_runtime_grants --user <agency account> --host <account host>` with that agency selected (`--dry-run` first; rerunning adds only what is missing); then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. Install `cya-archive-inventory-records.service` and `.timer` from `deploy/rocky9` in `/etc/systemd/system/`, run `systemctl daemon-reload`, run one pass by hand and read its lines (`systemctl start cya-archive-inventory-records.service`, then `journalctl -u cya-archive-inventory-records.service -n 20 --no-pager`), then `systemctl enable --now cya-archive-inventory-records.timer`, and add `cya-archive-inventory-records.service` to the `jobs` in `monitor.json` (the example lists it). Nothing is archived until an agency sets a rule.

**Release step: inventory condition alerts** ([issue #602](https://github.com/JustApu/CheckYourAmbulance/issues/602), SPEC 10.12 IRP-1). Inventory migrations `0005` and `0006` add the table `inventory_alert_state`. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate_agencies`; as the DBA, for each agency database, `audit_runtime_grants --user <agency account> --host <account host>` with that agency selected (`--dry-run` first; rerunning adds only what is missing); then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. Install `cya-notify-inventory-conditions.service` and `.timer` from `deploy/rocky9` in `/etc/systemd/system/`, run `systemctl daemon-reload`, run one pass by hand and read its lines (`systemctl start cya-notify-inventory-conditions.service`, then `journalctl -u cya-notify-inventory-conditions.service -n 20 --no-pager`), then `systemctl enable --now cya-notify-inventory-conditions.timer`, and add `cya-notify-inventory-conditions.service` to the `jobs` in `monitor.json` (the example lists it). The first passes alert the conditions each agency already has, at most 50 an hour ([inventory notifications](inventory-notifications.md#conditions)).

**Release step: property confirmations** ([issue #614](https://github.com/JustApu/CheckYourAmbulance/issues/614), SPEC 10.13 PROP-7, PROP-8). Inventory migrations `0007` and `0008` add the append-only tables `property_confirmation_policy`, `property_acknowledgment` and `possession_verification`. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate_agencies`; as the DBA, for each agency database, `audit_runtime_grants --user <agency account> --host <account host>` with that agency selected (`--dry-run` first; rerunning adds only what is missing); then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. Install `cya-property-confirmations.service` and `.timer` from `deploy/rocky9` in `/etc/systemd/system/`, run `systemctl daemon-reload`, run one pass by hand and read its lines (`systemctl start cya-property-confirmations.service`, then `journalctl -u cya-property-confirmations.service -n 20 --no-pager`), then `systemctl enable --now cya-property-confirmations.timer`, and add `cya-property-confirmations.service` to the `jobs` in `monitor.json` (the example lists it). Nothing is requested until an agency sets a policy or requires an acknowledgment ([property confirmations](inventory-property-confirmations.md)).

**Release step: property recovery** ([issue #615](https://github.com/JustApu/CheckYourAmbulance/issues/615), SPEC 10.13 PROP-9). Inventory migrations `0011` and `0012` add the append-only tables `property_recovery` and `property_recovery_item`. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate_agencies`; as the DBA, for each agency database, `audit_runtime_grants --user <agency account> --host <account host>` with that agency selected (`--dry-run` first; rerunning adds only what is missing); then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. There is no job. A recipient who was already inactive gets no recovery by itself: start one from what they have ([property recovery](inventory-property-recovery.md)).

**Release step: issuance policies** ([issue #618](https://github.com/JustApu/CheckYourAmbulance/issues/618), SPEC 10.13 PROP-13). Inventory migrations `0013` and `0014` add the append-only tables `eligibility_group`, `eligibility_membership`, `issuance_template`, `issuance_template_line` and `issuance_exception`, and `size_preference`, on which the runtime login also needs `UPDATE`. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate_agencies`; as the DBA, for each agency database, `audit_runtime_grants --user <agency account> --host <account host>` with that agency selected (`--dry-run` first; rerunning adds only what is missing); then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. There is no job, and nothing changes until an agency adds a template ([issuance policies and entitlements](inventory-property-entitlements.md)).

**Release step: the routing audit outbox** ([issue #368](https://github.com/JustApu/CheckYourAmbulance/issues/368), part B). The release that adds `routing_audit_outbox` and `routing_audit_delivery` (migration `cya_routing 0006`) changes the routing login's grants again: it must also hold `SELECT` and `INSERT` on both tables, and until it does every request fails. Follow the same order as the routing audit log step above: with traffic and the scheduled jobs stopped, as the schema owner, `migrate --database routing`, then `migrate_agencies`; as the DBA, `audit_runtime_grants --routing --user <routing account> --host <account host>` (`--dry-run` first; rerunning adds only what is missing); then `verify_audit_runtime` in the runtime role and `verify_audit_schema` with no agency selected, which now checks all three routing audit tables. Then install `cya-routing-audit.service` and `.timer` from `deploy/rocky9` (both host profiles) in `/etc/systemd/system/`, run `systemctl daemon-reload`, run one pass by hand and read its counts (`systemctl start cya-routing-audit.service`, then `journalctl -u cya-routing-audit.service -n 20 --no-pager`), and `systemctl enable --now cya-routing-audit.timer` with the other timers. Add `cya-routing-audit.service` to the `jobs` in `monitor.json` (the example lists it), so a failed run alerts. From this release, each `agency_maintenance --on`, `--restore-done` and `--off` is recorded as an operator event for the agency, labelled with who ran it (`$SUDO_USER`, else the login) and, optionally, `--reason "<why>"` (at most 120 characters; never a secret).

**Release step: system-administrator access** ([issue #366](https://github.com/JustApu/CheckYourAmbulance/issues/366)). The release adds `routing_system_administrator` in the next routing migration and extends the routing runtime login with `SELECT`, `INSERT` and `UPDATE` on that table; it still has no `DELETE`. With traffic stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, first preview the new grants with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`; then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` with no agency selected. Configure the separate system-administrator OAuth variables in the protected runtime file and register the exact `/system-admin/callback/` URI on its OAuth client. After the migration and grants are verified, seed the first invitation with `/usr/local/sbin/cya-manage runtime bootstrap_system_administrator --email <address-on-system-admin-domain>`; the command refuses if any system-administrator entry already exists. Keep at least two active administrators. If none can sign in, use `/usr/local/sbin/cya-manage runtime recover_system_administrator --email <address-on-system-admin-domain> --reason '<why>'`; the reason and operator identity are audited. For account binding, deactivation and sign-in verification, follow the [system-administrator procedure](google-workspace-signin.md#separate-system-administrator-mode-ten-8-issue-366). These system-administrator lifecycle events affect the routing database only, so they remain in the routing audit log; agency-affecting routing changes use the outbox delivery job installed in the preceding release step.

**Release step: troubleshooting access** ([issue #369](https://github.com/JustApu/CheckYourAmbulance/issues/369)). The release adds `routing_troubleshoot_access` and `routing_troubleshoot_end` (migration `cya_routing 0008`), both append-only, and extends the routing runtime login with `SELECT` and `INSERT` on each; until it holds them, opening troubleshooting access and the expiry job fail. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`. Then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner, which checks the new tables' append-only triggers. Install the `cya-troubleshooting` service and timer (see [Recurring jobs](#scheduled-application-jobs)) and add `cya-troubleshooting.service` to the `jobs` in `monitor.json`. Start traffic only after these pass.

**Release step: agency domains and host-alert relay selection** ([issue #367](https://github.com/JustApu/CheckYourAmbulance/issues/367)). Migration `cya_routing 0009` adds the agency-domain registry and singleton host-alert relay selection. With traffic and scheduled jobs stopped, as the schema owner run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then apply it without `--dry-run`. Run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner before restarting traffic. Runtime DELETE on `routing_agency_domain` supports audited domain removal; the append-only routing audit event and its outbox-delivered agency copy retain the removal history.

**Release step: server relay in the console** ([issue #445](https://github.com/JustApu/CheckYourAmbulance/issues/445), SPEC 13.0.0). Migration `cya_routing 0012` adds `routing_server_relay`, one row holding the server relay and the alert recipients. Migration `0013` copies the relay, the operator and deputy addresses and the stored password of the organization designated before 13.0.0 into it, encrypting the password again under `CYA_MAIL_RELAY_KEY`, and then drops `routing_host_alert_relay_agency` (AC-38(7)). Nothing is copied when no organization was designated, when it had no relay saved, or when it is closed.
1. **Before:** note the designated agency's relay host, sender and recipients on its **Outgoing mail** page.
2. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies` (no agency migration in this release). The schema owner's environment must have `CYA_MAIL_RELAY_KEY` when the designated relay has a password: without it, or with a key that cannot read the password, `0013` stops before changing anything. Set the key and run it again.
3. As the DBA, revoke the old table's grant, which dropping the table does not remove: `REVOKE SELECT, INSERT, UPDATE ON <routing database>.routing_host_alert_relay_agency FROM <routing account>@<account host>`. Then preview `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run` (it adds `SELECT`, `INSERT` and `UPDATE` on `routing_server_relay`) and apply it without `--dry-run`.
4. Run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner, then restart traffic.
5. **After:** as a system administrator, open **Server mail** and check that the relay and recipients equal what step 1 noted. Run `systemctl start cya-mail-relay-export.service` and check that it prints `revision 1`, then run `cya-alerts send-test`. Alerts keep sending throughout: the host copy is unchanged until the export runs again.
6. The agency's **Outgoing mail** page now has no recipient fields; its relay still sends that agency's notification email, and its test email goes to the Administrator who sends it.

**Release step: the agency relay's old recipient columns** ([issue #452](https://github.com/JustApu/CheckYourAmbulance/issues/452)). Agency migration `cya_notifications 0008` drops `operator_addresses` and `deputy_addresses` from `mail_relay`, unused since the server relay step above. Deploy it only after that step's release, so the routing database already records `cya_routing 0013`. If any agency's relay still holds an address and the routing database does not record `0013`, the migration stops for that agency before dropping anything (`RecipientsNotMoved`); a relay with no addresses never needs the check. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. The runtime grants do not change: `mail_relay` keeps its table grants and has no column grants. Then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner, then restart traffic. Reversing the migration adds both columns back, empty.

**Release step: zone-change notices, console list and timer** ([issue #481](https://github.com/JustApu/CheckYourAmbulance/issues/481), part 2, SPEC 15.1.0 TIME-5). Routing migration `cya_routing 0021` follows the provisioning requests' `cya_routing 0020` (release step below), so it is deployed with or after that release. It adds `routing_agency_zone_change_notice` (append-only: each attempt to email one of an agency's Administrators about a zone change, the recipient named only by a keyed digest). Only the schema owner writes it; the runtime grants do not change (the console reads the zone changes from the routing audit log, which the runtime login may already read). With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `verify_audit_schema` (with both releases it counts 20 append-only routing tables). The schema owner's environment needs `CYA_MAIL_RELAY_KEY` to send the notices, as for the server relay step. Install `cya-zone-changes.service` and `.timer` from `deploy/rocky9` in `/etc/systemd/system/`, run `systemctl daemon-reload`, run one pass by hand and read its line (`systemctl start cya-zone-changes.service`, then `journalctl -u cya-zone-changes.service -n 20 --no-pager`, `applied=… pending=… alerts=0`), then `systemctl enable --now cya-zone-changes.timer`, and add `cya-zone-changes.service` to the `jobs` in `monitor.json` (the example lists it). Rolling back: `cya_routing 0021` refuses to reverse once any notice has been recorded; stop and disable the timer first.

**Release step: changing an agency's time zone** ([issue #481](https://github.com/JustApu/CheckYourAmbulance/issues/481), SPEC 15.1.0 TIME-5). Routing migration `cya_routing 0019` adds the zone-change tables `routing_agency_zone_change` and `routing_agency_zone_change_end` (append-only, each insert guarded by its routing audit event, at most one pending change per agency), the `ZONE` fence holder and `routing_agency.maintenance_operation` (the change that holds a `ZONE` fence). Agency migrations `cya_schedules 0004` and `cya_obligations 0021` let the `SCHEDULE_ZONE_CHANGE` command of the service identity `operator.zone_change` append schedule revisions and retire untouched obligations. The runtime grants do not change: only the schema owner writes the new tables. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`, then `verify_audit_schema` (it checks the new routing triggers too). Nothing needs filling in. The procedure is [Changing an agency's time zone](#changing-an-agencys-time-zone-spec-1510-time-5-issue-481); the recurring `apply_zone_changes` timer is installed by the next release step (part 2). Rolling back: `cya_routing 0019` refuses to reverse once any zone change has been recorded or a `ZONE` fence is held.

**Release step: the agency time zone in the routing entry** ([issue #484](https://github.com/JustApu/CheckYourAmbulance/issues/484)). Migration `cya_routing 0018` adds `station_zone` to `routing_agency`, a copy of the agency's IANA zone (SPEC TIME-5), so the console shows it for a suspended, offboarding or closed agency too. Provisioning and the synthetic copy write it from this release on. The runtime grants do not change. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`, then fill the entries made before this release with `for_agencies --all-agencies --include-suspended -- record_agency_zone {agency}`. It prints `recorded <zone>` or `already recorded <zone>` for each agency, and running it again changes nothing. It fails for an agency whose database has no single organization with a valid zone, or whose recorded zone differs from the organization's, and changes nothing for it; `for_agencies` names the agency and exits non-zero. A closed agency's database is gone, so its zone can't be recorded, and its page says "Not recorded for this agency." Until the command has run, an active agency's page reads the zone from its database as before.

**Release step: viewing as a user, records** ([issue #415](https://github.com/JustApu/CheckYourAmbulance/issues/415)). Migration `cya_routing 0010` adds the view-as form of troubleshooting access (`target_roles` on `routing_troubleshoot_access`, four more ways an access ends) and the append-only `routing_troubleshoot_request`, and extends the routing runtime login with `SELECT` and `INSERT` on that table; until it holds them, ending a view-as access fails, and so does signing out while one is open. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`. Run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner, which checks the new table's append-only triggers, before restarting traffic.

**Release step: contact tickets** ([issue #425](https://github.com/JustApu/CheckYourAmbulance/issues/425)). Migration `cya_routing 0011` adds `routing_contact_ticket`, `routing_contact_ticket_entry` and `routing_contact_retention` (seeded with a three-year period for each classification and the default). With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`; until the routing login holds the new grants, every request fails. Then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. Set `CYA_CONTACT_INTAKE_KEY` (the same value in the website host's contact handler configuration) and `CYA_SUPPORT_SENDER` in the root-owned runtime file. Install the `cya-contact-retention` service and timer (see [Recurring jobs](#scheduled-application-jobs)) and add `cya-contact-retention.service` to the `jobs` in `monitor.json`. Start traffic only after these pass.

**Release step: agency offboarding, part A** ([issue #335](https://github.com/JustApu/CheckYourAmbulance/issues/335)). Migration `cya_routing 0015` adds the `OFFBOARDING` agency state, the append-only `routing_agency_offboarding` and `routing_agency_offboarding_end`, triggers on those two tables that move the agency's state (a start to `OFFBOARDING`, a cancellation back to the earlier state) and refuse a start or cancellation that has no matching audit event and outbox copy from an active system administrator in the same operation, and a trigger on `routing_agency` that refuses any state change the offboarding records do not back (a closed agency's state never changes). The triggers run with the privileges of their definer, the schema owner that runs the migration, so the routing runtime login gains only `SELECT`, `INSERT` on the two new tables and still cannot change `routing_agency`; until it holds them, starting or cancelling offboarding in the console fails, and nothing else does. Every other state change stays an operator command in the schema-owner role. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`. Then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner, which checks the new tables' append-only triggers and the state trigger. While an agency is offboarding, every user is refused and the recurring jobs skip it; `migrate_agencies` and `for_agencies --include-suspended` still include it.

**Release step: agency offboarding, part B** ([issue #335](https://github.com/JustApu/CheckYourAmbulance/issues/335)). Migration `cya_routing 0016` lets the routing audit log name an agency user as the actor (`AGENCY_USER`, always with the user's id): an offboarding agency's Administrator whose read-only request was refused. The runtime grants do not change. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`, then `verify_audit_schema`. From this release, an offboarding agency's Administrators can sign in until the drop is due and read every agency page, export and download, through a read-only agency connection; any other request, and any attempt to send email, notify or write a file, is refused (403) and recorded in the routing audit log as `OFFBOARDING_DENIED`. Every other user of the agency is signed out on their next request and refused at sign-in with the reason `agency_service_ended`. Nothing is written to an offboarding agency's database by its users' requests: an Administrator's sign-in and sign-out are recorded in the routing audit log as `OFFBOARDING_SIGN_IN` and `OFFBOARDING_SIGN_OUT` (actor `AGENCY_USER`), and refused sign-ins as `AGENCY_SIGN_IN`, each copied to the agency's own audit log by audit delivery. Live updates stay off for an offboarding agency.

**Release step: agency offboarding, part C** ([issue #335](https://github.com/JustApu/CheckYourAmbulance/issues/335), SPEC 14.0.0 TEN-14). Migration `cya_routing 0017` adds the append-only tables for the warnings (`routing_agency_offboarding_notice`, `routing_agency_offboarding_warning`), the drop (`routing_agency_drop` when it begins, `routing_agency_drop_confirmed` once the database is gone and the marker uploaded), backup-deletion receipts and their check (`routing_backup_deletion_receipt`, `routing_backup_deletion_check`) and undeliverable audit copies (`routing_audit_undeliverable`). It replaces the `routing_agency` state trigger so that an offboarding agency becomes `CLOSED` only once its drop is confirmed, and adds a trigger that refuses a cancellation once the drop has begun and a `DROPPED` end before the drop is confirmed. The runtime login gets no privilege on `routing_agency_drop_confirmed`, so only the schema owner's job can end an offboarding as dropped. From this release, a request, a `for_agencies` job or audit delivery never reaches an agency whose drop has begun, even if it selected the agency earlier: each checks for the drop-begun record under its lock, and the drop-begun record is committed only under the agency's lock, so a job, migration or delivery still running in the agency finishes first (the run alerts and retries next hour if the lock stays taken). The routing runtime login gains `SELECT` on `routing_agency_drop` and `routing_audit_undeliverable`; until it holds them, cancelling offboarding, `for_agencies` jobs and routing audit delivery fail. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`; then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. Install the new `cya-backup-upload` (it now also accepts removal markers, `removed/<database>--<UTC stamp>`), `cya-backup-full-all` and `cya-backup-full` into `/usr/local/sbin`, and the new `cya-backup-retention-check` on the restore host. An agency whose drop has begun is never backed up and is counted as `dropping=`. Its backups and the drop share a per-database barrier, `/var/lib/cya-backup/agency/<database>.lock`: a full backup holds it from its fresh log to its last upload and re-reads the drop-begun records once it has it, and the drop-begun record is committed only while `run_offboarding` holds it (Codex on #463). So no backup of the agency is uploaded after its drop begins: one already running finishes first, and one that the night's cycle reaches later backs nothing up, although the cycle read its list hours earlier. If a backup holds the barrier when the drop is due, the run alerts (`the drop waits for the agency's full backup to finish`) and retries the next hour. `run_offboarding` finds the barrier in `CYA_BACKUP_STATE` (default `/var/lib/cya-backup`, the backup scripts' state directory), so it must run on the database host, as the unit does. The retention check stops expecting a database once its removal marker is in the store, even if the newest cycle, recorded before the drop began, names it, and counts the markers as `removed=`. A marked database's objects can still appear after the custodian's deletion run, for example from an upload retried by hand. The #336 deletion command deletes every version of a marked database each time it runs, so run it again after any such upload, and before the day-31 check relies on the receipt. Install `cya-offboarding.service` and `.timer` from `deploy/backup` in `/etc/systemd/system/`, run `systemctl daemon-reload`, run one pass by hand and read its line (`systemctl start cya-offboarding.service`, then `journalctl -u cya-offboarding.service -n 20 --no-pager`), then `systemctl enable --now cya-offboarding.timer`, and add `cya-offboarding.service` to the `jobs` in `monitor.json` (the example lists it). The unit runs `manage.py run_offboarding` hourly as root with `owner.env`: root, because the removal marker is uploaded with the backup upload key, and the schema owner, because it drops the agency database. It needs `STORE_TYPE=rclone` in `backup.conf`: the legacy SSH store cannot hold `removed/`, so a drop there stops after the database is dropped and alerts until the store is changed.

**Release step: provisioning request trigger** ([issue #506](https://github.com/JustApu/CheckYourAmbulance/issues/506)). Migration `cya_routing 0003_provisioning_change_actor` recreates the trigger `cya_routing_provisioning_request_bu` without a comparison of the audit event's actor with itself, which was always true. Nothing it accepts or refuses changes, and no grant changes. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `verify_audit_schema`. Reversing it restores the earlier text.

**Release step: default deficiency categories** ([issue #523](https://github.com/JustApu/CheckYourAmbulance/issues/523)). Migration `cya_deficiencies 0003_default_categories` gives each agency that has no deficiency category the four defaults (Equipment, Supplies / stock, Vehicle, Other); an agency with any category is left alone. It inserts only those category rows (four per agency that had none); no table, trigger or grant changes. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing` (it only records the migration there: the routing database holds no category table, so it gains none), then `migrate_agencies`, then `migrate --check` for routing and each agency, `verify_audit_schema`, and check the agency's categories (four rows, or its own unchanged). Without the routing step, routing's `migrate --check` reports the migration as unapplied (found in the test-host rehearsal, 2026-12-12). Reversing it removes nothing: category revisions are immutable and a deficiency may already name one.

**Release step: active deficiency categories** (issue #526, owner-approved SPEC amendment 15.5.0 (approval recorded in PR #530 comment 7654034738)). Migration `cya_deficiencies 0004_category_active` adds `active` to category revisions, defaulting existing rows to active, and adds its boolean check. It does not change deficiency headers, audit grants or immutable-row triggers. With traffic and scheduled jobs stopped, as the schema owner, run `migrate --database routing` (it records the migration there; routing holds no category table, so gains none), then `migrate_agencies`, then `migrate --check` for routing and each agency, and `verify_audit_schema`. Reversal drops the active state and would discard category lifecycle history; do not reverse after any category has been retired or restored. After a category is retired, do not roll application code back to a release predating this migration: that code does not read the category's active state and would offer the retired category again.


**Release step: Vehicle Officer role** ([issue #535](https://github.com/JustApu/CheckYourAmbulance/issues/535), owner-approved SPEC 15.6.0). Thirteen migrations admit the new role code `VEHICLE_OFFICER`:
- `cya_deficiencies 0010_vehicle_officer` adds `vehicle_related` to category revisions (false on every existing row), rewrites the deficiency role CHECKs (the photo records' too) and recreates the trigger `cya_deficiency_event_bi` with the Vehicle Officer rules.
- `cya_authorization 0003_vehicle_officer_roles` lets role grants name the role.
- `cya_schedules 0003_vehicle_officer_roles` recreates `cya_schedule_rule_bi`.
- `*_vehicle_officer_roles` in checklists, checks, core, inspections, kits, obligations, odometer, operations, paper and seals widen each table's role CHECK from the text its own migration installed (`cya/core/role_widening.py`).

No table is added and no grant changes. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing` (it only records the migrations there), then `migrate_agencies`, then `migrate --check` for routing and each agency, and `verify_audit_schema`.

**After the deploy, an Administrator of each existing agency marks its Vehicle category vehicle-related** on *Administration → Deficiency categories and severity* (owner decision 2026-12-13). The migration does not mark it: a category change is an audited revision by a person. Until then a Vehicle Officer acts only as Crew. Agencies provisioned after the release get Vehicle marked already.

Reversing is refused while any role grant names a Vehicle Officer or any category revision is vehicle-related, and the widened CHECKs refuse while any row names the role.

**Release step: item alternate names** ([issue #203](https://github.com/JustApu/CheckYourAmbulance/issues/203)). Migration `cya_checklists 0003_item_alias` adds the append-only table `item_alias` (SPEC 15.4.0 §4.9 LOC-3) with its organization keys, CHECKs, append-only triggers and receipt guard. It writes no rows. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing` (it only records the migration there: the routing database holds no checklist table, so it gains none), then `migrate_agencies`, install the runtime grants for the new table with `audit_runtime_grants`, then run `migrate --check` for routing and each agency, `verify_audit_schema` and `verify_audit_runtime`. Reversing it drops the table and is refused while the table holds a row.

**Release step: discarded drafts** ([issue #885](https://github.com/JustApu/CheckYourAmbulance/issues/885)). Migrations `cya_checklists 0006_draft_discard` and `cya_kits 0006_draft_discard` add the append-only tables `checklist_draft_discard` and `kit_definition_draft_discard` with their organization keys, CHECKs, append-only triggers and insert guards, and a trigger on each publication table that refuses a discarded version. They also add the nullable column `saved_by_id` to `checklist_version` and `kit_definition_version`, and fill it for unpublished revisions from the command that saved them; no published revision changes. Follow the same order as the schedule slot names step below: stop traffic and the scheduled jobs; as the schema owner, run `migrate --database routing`, then `migrate_agencies`; as the DBA, preview and apply `audit_runtime_grants` for every agency, which grants `SELECT, INSERT` on both new tables; then run `migrate --check`, `verify_audit_schema` and `verify_audit_runtime` before restarting. Check that every agency's runtime account holds both grants: the checks do not notice a missing one, and every checklist and kit definition page then fails. The previous release refuses an account that holds a grant on a table it does not know, so to go back to it, first revoke both grants. It then shows a discarded draft as an ordinary draft, which the new trigger refuses to publish. Reversing either migration drops its table and the column, and is refused while the table holds a row. This step has not been rehearsed yet.

**Release step: schedule slot names** ([issue #878](https://github.com/JustApu/CheckYourAmbulance/issues/878)). Migration `cya_schedules 0004_slot_names` adds the append-only table `schedule_slot_name` with its organization keys, CHECKs, append-only triggers and insert guard. It writes no rows: an existing slot shows a readable form of its key until an Administrator renames it. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing` (it only records the migration there), then `migrate_agencies`. As the DBA, preview and apply `audit_runtime_grants` for every agency; it grants `SELECT, INSERT` on the new table. Install it before restarting the application, and check that every agency's runtime account holds it: `verify_audit_runtime` and the application's own check when it connects refuse a grant too many but do not notice that this one is missing, and every page that shows a slot name then fails. Then run `migrate --check` for routing and each agency, `verify_audit_schema` and `verify_audit_runtime`. The previous release refuses an account that holds a grant on a table it does not know. To go back to it, first revoke this grant from every agency's runtime account; its `verify_audit_schema` still reports the table as unclassified while the table exists. Slot names are then not shown, and the keys are. The upgrade, the grant and this return were rehearsed on a synthetic agency on 2026-12-31. Reversing the migration drops the table and is refused while the table holds a row.

**Release step: provisioning requests** ([issue #478](https://github.com/JustApu/CheckYourAmbulance/issues/478), SPEC 15.0.0 TEN-10). Migration `cya_routing 0020` adds `routing_provisioning_request`, a system administrator's request for a new agency. Its triggers keep every column but the state, its time, its reason and the id of its latest change fixed (the runtime host is set once, when a run starts), allow only TEN-10's transitions and refuse a delete. They also refuse any row or change without its routing audit event: a new request needs its submission's event by an active system administrator, a cancel or retry needs its own event by an active system administrator (any one, not only the one who submitted the request), and the job's start and finish need its own events. The runtime login can still record routing audit events, so the migration also adds `routing_provisioning_approval` (SPEC 15.3.0): an operator's approval, append-only, recorded only for a Queued request with its own `PROVISIONING_REQUEST_APPROVE` event, and required by the trigger before a request becomes Running; and `routing_provisioning_job_change`, the job's own record of each change it makes (append-only, written with its operator event), which the trigger requires for every job transition, so the runtime login cannot forge the job's start or outcome. The routing runtime login gains `SELECT, INSERT, UPDATE` on `routing_provisioning_request`, for the console's submit, cancel and retry, and only `SELECT` on `routing_provisioning_approval`, and nothing on `routing_provisioning_job_change`; until it holds them, the console's **New agencies** page fails. With traffic and the scheduled jobs stopped, as the schema owner, run `migrate --database routing`, then `migrate_agencies`. As the DBA, preview with `audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run`, then run it without `--dry-run`; then run `verify_audit_runtime` in the runtime role and `verify_audit_schema` as the schema owner. Then install the provisioning job (see [Requests from the console](#requests-from-the-console-spec-1500-ten-10-issue-478)): it needs the owner's deployment go-ahead, since it creates databases and accounts. Until the job is installed, requests made in the console stay Queued; once it is, each still waits for an operator's approval (`approve_provisioning_request`, in [Requests from the console](#requests-from-the-console-spec-1500-ten-10-issue-478)).

  - **Warnings.** Each run sends any warning whose time has come (30, 14, 7 and 1 days before the drop is due) through the server relay, one message per recipient, to the agency's active Administrators and the active system administrators. A missed warning is sent at the next run. A recipient already reached is not sent the warning again; the routing database records each recipient only by a keyed digest of the address (derived from `CYA_SECRET_KEY`), never the address. A warning counts as sent once every recipient was reached or refused it permanently (`REJECTED`, which alerts once).
  - **The drop.** Once the drop is due and the 1-day warning was sent at least 24 hours earlier, the run commits the drop-begun record (its instant is the drop instant), drops the database, confirms it is gone, uploads the empty marker with `cya-backup-upload`, and then records the drop done: the agency becomes `CLOSED`, and every routing audit copy not yet delivered to its audit log is recorded as undeliverable. If any step fails the run alerts, and the next run continues from the drop-begun record with the same instant and marker. The run also alerts while a due drop waits on its 1-day warning, and every run once a drop is 30 days late. The agency's own runtime account and credentials file are not removed: as the DBA, `DROP USER '<cyar account>'@'<account host>'`, and as root, remove `<CYA_AGENCY_CREDENTIALS_DIR>/<database name>.env`, after the drop is done.
  - **Backup deletion.** The agency's full backups are deleted by the backup-deletion process ([issue #336](https://github.com/JustApu/CheckYourAmbulance/issues/336)) from the custodian host, which finds them by the marker, and must finish within 30 days of the drop instant. Before the first receipt, set `CYA_BACKUP_BUCKET_ID` and `CYA_BACKUP_STORE_PREFIX` in `owner.env` to the bucket ID and store prefix of this deployment's backups (the bucket ID is in the custodian's expiry config; the bucket name is not needed). A receipt naming any other store is refused (`store_mismatch`), and every receipt is refused while either is unset (`store_not_configured`). Copy its receipt (schema `cya.backup-deletion-receipt/2`) to this host and record it as the schema owner: `/usr/local/sbin/cya-manage owner record_backup_deletion --receipt <file> --operator '<who>'`. The receipt must name the agency's database, drop instant and marker. A partial receipt is recorded too, and so is a complete one that finished more than 30 days after the drop instant (the command then says `late`). From 31 days after the drop instant, each run records the check once a complete receipt is recorded, and alerts until then. If the only complete receipt finished late, the check is recorded as late and that run alerts: TEN-14 requires the deletion to be complete within 30 days.
  - **The custodian's receipt directory.** `cya-backup-expire-agency` keeps a journal of each run (`agency-expiry-<UTC stamp>-<run id>.jsonl`) and its spooled receipt (`agency-expiry-receipt-<run id>.json`) in its receipt directory (`--receipt-dir`, by default `/var/lib/check-your-ambulance/backup-expiry`, owned by the user that runs it, mode `0700`). Give each store location (bucket and store prefix) its own receipt directory, for example a rehearsal store and the production store. A run refuses to start if any journal or spooled receipt in its directory belongs to another store location, or was written before the tool recorded the bucket ID. Move such files by hand to their own location's directory, or to the archive below.
  - **Archiving journals and receipts.** A run refuses to start once its directory holds more than 4096 journals or 4096 spooled receipts, or more than 64 MiB of either, so archive them well before that. Archive only while no run can start: stop any timer that runs the tool, and hold its lock while moving files: `flock -n <receipt dir>/agency-expiry.lock -c '<mv commands>'`. If it says the lock is busy, a run is in progress; try again later. Move a run's pair (its journal and the receipt with the same run id) only once a complete receipt for the same database has been recorded on the database host (`record_backup_deletion` accepted it). From then on, the pairs of every run for that database may be moved, partial ones included. Never move a journal that has no spooled receipt: it holds delete attempts that the next run must reconcile. Move them to an archive directory outside the receipt directory, owned by the same user with mode `0700`, and keep the files `0600`. Keep the archived receipts: they are the evidence that the backups were deleted.

**Release step: the agency migration record** ([issue #392](https://github.com/JustApu/CheckYourAmbulance/issues/392)). From this release on, the TEN-11 check does not read an agency's `django_migrations` table, which its runtime login is not granted. It compares the code's migrations with a record in the agency's routing row (`routing_agency.applied_migrations`). Only the schema owner writes that record: it reads the agency database's applied migrations and stores them in the same update that lowers the agency's fence. This happens at the end of a successful `for_agencies --agency <id> -- migrate` or `migrate_agencies` (under an operator's fence the record is written but the fence stays on; while a restore holds the fence, the migration refuses the agency and writes nothing), when `agency_maintenance --off` runs (it first takes the agency's lock, the one a migration holds while it runs, so it never records a migration in progress or unfences under one; if the lock stays busy for 15 minutes it refuses and the fence stays on), and when `provision_agency` registers a new agency. An agency is served only when the record holds every migration in the running code. A record that has migrations the code lacks still passes, so a rollback release keeps working. With no record, the agency is refused (503, and `for_agencies` jobs fail with `SchemaBehind`). The runtime grants do not change.

**Release step: agency accounts and auto-enrollment** ([issue #365](https://github.com/JustApu/CheckYourAmbulance/issues/365)). Each agency's runtime account gains one column privilege, `UPDATE (auto_enroll)` on its `organization` table, so its Administrators can turn auto-enrollment on or off; it still has no other `UPDATE` on that table, and the runtime check now refuses one. Migration `cya_authorization 0006` lets an Administrator's account creation record each new account's Crew grant. With traffic and the scheduled jobs stopped, as the schema owner run `migrate_agencies`. Then, as the DBA, for each agency preview `for_agencies --agency <agency id> -- audit_runtime_grants --user <agency account> --host <account host> --dry-run` (it now lists `SELECT, UPDATE (auto_enroll)` on `organization`), then run it without `--dry-run`. Run `verify_audit_runtime` in the runtime role. Until an agency's grant is installed, turning its auto-enrollment on or off fails with "could not be completed" and changes nothing; sign-in and adding accounts do not need it. Auto-enrollment stays off for every agency until its Administrators turn it on.

Before step 1, no process of the previous release may still be running. This release renames the agency and provisioning locks (MariaDB named locks are server-wide, so their names now carry a hash of the routing database's name), so a job of the previous release would not exclude a migration of this one. Stopping a timer does not stop a job it already started, and `systemctl` does not show a command started by hand. First freeze such commands. Name one release operator for this procedure. Until step 3 of the release order below has passed, no one else starts a `manage.py` command (for example `for_agencies` or `provision_agency`), and the release operator starts none beyond those this procedure prescribes. The release operator runs, from this release and in this order: the stop-and-check script below (checks A to D), then steps 1 to 3 of the release order, starting step 1 only once checks C and D pass. The script, as root:

```sh
JOBS="cya-notify-check-due cya-notify-expiration-warnings cya-notify-delivery cya-notify-overdue cya-obligations cya-sessions cya-mail-relay-export cya-routing-audit cya-troubleshooting cya-contact-retention"
# A. No new runs, and no new requests.
for job in $JOBS; do systemctl stop "$job.timer"; done
systemctl stop cya.service
# B. Let each job already running finish (up to 15 minutes, the agency lock's own wait);
#    stop it only if it is still running then.
for job in $JOBS; do
  for attempt in $(seq 180); do
    case "$(systemctl show -p ActiveState --value "$job.service")" in
      inactive|failed) continue 2 ;;
    esac
    sleep 5
  done
  systemctl stop "$job.service"
done
# C. Verify before migrating.
systemctl list-units 'cya*' --all --state=active,activating,deactivating,reloading --no-legend
# D. No management command started by hand, from any release, is still running.
pgrep -af 'manage\.py|/srv/cya/'
```

A one-shot job is `activating` while it runs, so check B waits for `inactive` (or `failed`) rather than using `systemctl is-active`. On a host that does not have a listed job yet (for example `cya-routing-audit` before its release step), `systemctl` reports that unit as not loaded; that is expected. Check C must list no unit named in `JOBS` and not `cya.service`. Only these may remain: the backup units (`cya-backup-full-all`, `cya-backup-binlog`, `cya-binlog-prune`, `cya-backup-retention-check-host`), the monitoring units (`cya-monitor`, `cya-probe`, which will report the outage) and `cya-journal-retention`. Check D must print nothing. Run it after the freeze and before step 1 of the release order below, while none of this procedure's own commands is running, so anything it lists was started by someone else. Each process it lists is an application command that `systemctl` does not manage, for example a `for_agencies` or `provision_agency` run from the previous release: let it finish, or stop it, then run check D again. Step 1 of the release order below starts only once check D prints nothing. None of the units that may remain runs application code or takes a MariaDB named lock: the backup, binary-log and prune scripts serialize on their own `flock` lock files, and the retention check only reads. So the rename does not affect them, and they keep running. If check B had to stop a job, it was interrupted mid-run: record which one, and check its output and its next run once this release is up. Start `cya.service` and the timers again only from this release, after step 3 of the release order below.

The release order: the release that adds the record needs this order, before traffic reopens:
1. As the schema owner, `migrate --database routing` adds the empty column. From then on every agency is refused until step 2 has run for it.
2. As the schema owner, `migrate_agencies`. Each agency is fenced, migrated and unfenced, and unfencing writes its record. An agency whose migration fails stays fenced and has no record. Its fence is still the migration's, so once it is fixed, `for_agencies --agency <id> -- migrate` (or `migrate_agencies` again) migrates, records and unfences it. An agency an operator fenced before step 2 (`agency_maintenance --on`) is migrated and recorded but stays fenced (the command says so) until `agency_maintenance --agency <id> --off`. An agency fenced for a restore is refused: `migrate_agencies` runs nothing for it, names it with `RestoreInProgress` and exits non-zero once the other agencies have run. Finish the restore as below.
3. Run the post-deploy checks. As the runtime, `for_agencies --all-agencies -- verify_audit_runtime` passes for every agency and names none as `SchemaBehind`. A request to each agency is served, not answered with 503. An agency named as `SchemaBehind` has no current record (for example, one a previous-release `provision_agency` registered after step 2 had listed the agencies); it is refused, not served. As the schema owner, run `for_agencies --agency <id> -- migrate` for it, which migrates, records and unfences it, then repeat this check.

The same rule applies after any later restore of an agency database (see [Backup and point-in-time recovery](#backup-and-point-in-time-recovery)): the record describes the database as it was when the fence was last lowered. Fence the agency for the restore (`agency_maintenance --agency <id> --on --restore`); no migration runs for it, and `agency_maintenance --off` refuses it, until the restore is released. Once the restore has exited, run `agency_maintenance --agency <id> --restore-done`, then `for_agencies --agency <id> -- migrate`, which records the restored database but leaves the fence on, then `deliver_routing_audit --reconcile-agency <id>` (below), then `agency_maintenance --agency <id> --off`, which records it again and unfences it.

**Restoring an agency's copy of the routing audit log** ([issue #368](https://github.com/JustApu/CheckYourAmbulance/issues/368)). A restored agency database lacks the routing audit events delivered to it after the restore's stop instant, while the routing database still records them as delivered. `manage.py deliver_routing_audit --reconcile-agency <id>`, as the schema owner or in the runtime role, writes every one of the agency's routing audit events into its audit log again, delivered or not, oldest first: an event whose row is already there is compared, one that is missing is written, and one still pending is written and recorded as delivered. It prints `present=… rewritten=… delivered=… mismatched=…` and exits non-zero on a mismatch (a row with the event's id but other content), naming the events and overwriting nothing. It runs only while an operator holds the agency's fence (after `--restore-done`) and the agency's recorded migrations are current (after `for_agencies --agency <id> -- migrate`); it refuses under a restore's fence or on an unfenced agency. If the routing database was restored as well, the routing log itself lacks the events after its own stop instant, and reconciliation cannot recreate them: for those, each agency's audit log is the record.

## Moving to a replacement host

The owner selected the Ubuntu host as the initial production server (2026-11-30, [issue #6](https://github.com/JustApu/CheckYourAmbulance/issues/6)) and asked for a repeatable path to a replacement host later, whether for a provider change, a larger server or recovery. Keep provider-specific details in a replaceable host profile. The move is a restore onto a new host plus a controlled switch of the name. A database restore, the cutover window and any rollback after the new host has accepted writes all need the owner's authorization (DEP-7).

Run only one live copy at a time. The application, its timers and the alert checks run on exactly one host. Two hosts sending reminders, running the obligation jobs or shipping binary logs to the same store would duplicate notices and mix backup histories.

### 1. Build and validate the new host (no downtime)

1. **Build** it from the host profile: OS updates, SSH (key-only, fail2ban), firewall (22, 443, and 80 only for ACME), MariaDB of the same version family with `mariadb-cya.cnf` (binary logging, `log_bin_trust_function_creators=1`, buffer pool sized as in [Database setup and migrations](#database-setup-and-migrations)), the data directory on the storage class the owner chose, nginx, the application release that is live on the old host, and the service units. Record the new SSH host keys out of band.
2. **Accounts.** Create the schema-owner account with the **same name and host** as on the old host, because restored triggers keep it as their DEFINER. Create the runtime account and install its grants after the data is loaded.
3. **Secrets.** Copy the protected environment files over an administrative SSH session, root to root, mode `0600`. Never send them through the repository, an issue, chat or email. If the move follows a suspected exposure of the old host, rotate instead of copying (see [Secrets and service configuration](#secrets-and-service-configuration)).
4. **Rehearse with a restore.** Restore the latest backup into the new host's database with `cya-restore` and run every check in [Backup and point-in-time recovery](#backup-and-point-in-time-recovery), step 3. Check the site before any DNS change by pinning the name to the new address on a test client (`curl --resolve <name>:443:<new address> https://<name>/`, or a hosts-file entry): sign-in redirect, a page, and an application write as a test user. Record how long the restore and projection comparison took. The cutover takes about that long again.
5. **Prepare the name and mail** at least one DNS TTL before the window:
   - lower the TTL of the site's A/AAAA records (for example to 300 s);
   - set the new address's reverse DNS (PTR) to the mail host name at the new provider, and check that the provider allows outbound port 25;
   - make sure the SPF record will cover the new address. An `a:` mechanism follows the A record automatically; an `ip4:`/`ip6:` literal or a provider `include:` needs editing;
   - either copy the DKIM private key (same selector, root-only, `0600`), or publish a new selector's public key now and switch the signer to it at cutover;
   - **certificate:** HTTP-01 cannot validate the name until DNS points at the new host. Choose one, and record which:
     - **Copy Certbot's whole state:** the entire `/etc/letsencrypt` directory, root-only, with its symlinks (`tar` or `rsync -a`). That includes `accounts/` (the ACME account key that the renewal file's `account =` names), `archive/`, `live/` and `renewal/`. Copying only the certificate's own directories serves the certificate but leaves renewal pointing at an account the new host does not have. Copy it close to the window, after the last renewal on the old host, and keep the old host's Certbot timer stopped from then on.
     - **Issue anew on the new host after the switch:** with `certbot certonly --webroot` (staging first) and the reload hook, accepting a short gap; or use DNS-01 before the switch.

     Either way, renewal on the new host is not relied on until `certbot renew --dry-run --run-deploy-hooks` has succeeded there after the switch (cutover step 7).
6. **OAuth.** The Google callback is `https://<name>/auth/callback/`. If the name stays the same, nothing changes at Google. If the name changes, add the new exact callback to the OAuth client before the window, set `CYA_GOOGLE_REDIRECT_URI` on the new host, and remove the old callback only after the old name is retired.

### 2. Cutover (downtime window, owner-approved)

1. Announce the outage and the paper procedure ([issue #9](https://github.com/JustApu/CheckYourAmbulance/issues/9)). Pick a time with no inspection in progress.
2. **Old host:** stop and disable the application and **every** timer (application jobs, backups, alert checks, relay export). Leave MariaDB running.
3. **Final copy:** take a consistent dump with writes stopped (`mariadb-dump --single-transaction --routines --triggers --events --hex-blob` of the application database). Record table counts and `CHECKSUM TABLE` for the audit and check tables. Copy the dump to the new host over SSH, load it into a fresh database, and compare the counts and checksums. A run of the full backup plus log shipping followed by `cya-restore` to the stop instant also works, and tests the recovery path as well.
4. **New host:** as the schema owner, run `migrate_agencies` so that each agency's routing row records its loaded database's migrations ([issue #392](https://github.com/JustApu/CheckYourAmbulance/issues/392)). An agency that was fenced in the copied routing database stays fenced; one fenced for a restore is refused, so release it with `agency_maintenance --agency <id> --restore-done` and run `for_agencies --agency <id> -- migrate` for it. Lower each fenced agency with `agency_maintenance --agency <id> --off` once it checks out. Then install runtime grants (the routing login and each agency, as in [Database setup and migrations](#database-setup-and-migrations)) and run `migrate --database routing --check`, `verify_audit_schema` (the routing database), `for_agencies --all-agencies --include-suspended -- verify_audit_schema`, `verify_audit_runtime`, `for_agencies --all-agencies -- verify_audit_runtime`, `check --deploy` and the guard checks from the restore procedure. Run the [obligation projection rebuild and comparison](#obligation-projection-rebuild-and-comparison) if the projection was not carried in the dump.
5. **Switch the name:** change the A/AAAA records to the new address. Point the hosted uptime monitor and the probe host at the new address if they use it directly.
6. **Start on the new host only:** the application, then the timers. For the rclone backup store, set a new `BACKUP_SOURCE_ID` (a new binary-log history; never the old host's, which stays with its historical chain, as under [Backup and point-in-time recovery](#backup-and-point-in-time-recovery)) and run the first full backup at once, so log shipping has a chain to follow. Before that, once the application has stopped on the old host, run `cya-backup-binlog` there once more and confirm it succeeds: it closes the current log and ships every closed log not yet shipped. The store's retention check cannot tell whether an old source's last logs arrived.
7. **Verify from outside:** HTTPS with a valid chain, port 80 serving only ACME challenges, a real sign-in, an application write, `cya-alerts send-test` delivered to the operator and deputy, an application notice delivered with SPF, DKIM and DMARC passing, `certbot renew --dry-run --run-deploy-hooks` succeeding on the new host (if it fails, fix the account or re-issue before the certificate's renewal window), and a successful backup and log-shipping run. Repeat the network exposure checks (listeners, IPv4 and IPv6 firewall, key-only SSH, fail2ban).

### 3. Rollback

- **Before the new host accepts a write**, switch the DNS records back and start the old host's application and timers. Its database was never changed.
- **After the new host has accepted writes**, rolling back means moving that data back with the same procedure in reverse, with the owner's authorization. Never reopen the old host on its stale database, and never run both.
- Keep the old host stopped but intact (application and timers disabled, data untouched) until the owner signs off, then destroy its data under DEP-9. Restore the DNS TTL afterwards.

### 4. Record

Record the evidence without real host names, addresses or identities:
- the window's start and end;
- the restore and comparison times;
- the counts and checksums;
- the checks above;
- the DNS, PTR, SPF, DKIM and OAuth changes made;
- the old host's disposal date.

## Upgrade to SPEC 6.0.0 (issue #256)

[Issue #256](https://github.com/JustApu/CheckYourAmbulance/issues/256) implements SPEC 6.0.0:
item requirements per place, one session in progress per vehicle checklist, and the session
resume limit. It ships in parts A to F. This section covers the migrations of Parts A to E, including
C4 ([C4 deploy impact](#c4-deploy-impact)), and the item-requirement cutover (SPEC §18.3). It was first run on the Ubuntu 26.04 test host, on synthetic data, on 2026-11-24 ([test-host run](#test-host-run-2026-11-24-utc)).
No production upgrade has been done.
Deploying it, or rehearsing it on a VM, needs the owner's explicit go-ahead. The general steps in
[Upgrade, failure and recovery](#upgrade-failure-and-recovery) and
[Database setup and migrations](#database-setup-and-migrations) still apply. This section adds
only what is specific to this release.

**This is a historical procedure.** It was written for a release from before
[issue #363](https://github.com/JustApu/CheckYourAmbulance/issues/363), when the application had
one database, and it records what was run then. Its database commands no longer work as written:
a bare `migrate --noinput` (step 3) is refused, a bare `migrate --plan` (step 2, the dry runs
and post-deploy check 2) plans against the routing database, and a bare `verify_audit_schema`
(step 3 and post-deploy check 1) checks only the routing database, not the agencies. To upgrade a current
release, use the commands in [Database setup and migrations](#database-setup-and-migrations):
`migrate --database routing`, then `migrate_agencies`, then
`for_agencies --all-agencies --include-suspended -- verify_audit_schema`. The migrations it
names, and its reversal steps, are those of the old chain, which the reset of
[issue #501](https://github.com/JustApu/CheckYourAmbulance/issues/501) replaced: no database can
now be upgraded or reversed through them.

### Before the window

1. Confirm that a fresh backup exists and that the restore procedure in
   [Backup and point-in-time recovery](#backup-and-point-in-time-recovery) works. Several reversals
   below are refused or lose data. After the cutover, a restore with owner approval (DEP-7) is the
   only full way back.
2. The item-requirement cutover needs each organization to have already moved to vehicle-owned
   checklists (`migrate_vehicle_checklists`, SPEC §18.2). If it has not, its dry run reports
   `move the organization to vehicle checklists first (SPEC 18.2)`.
3. Choose a **quiet time** (below), and announce the outage and the paper procedure.

### Quiet time

Deploy when **no inspection is in progress**. Run the cutover in the same quiet time, or in a
later one.

- **Why the migrations need it.** `cya_inspections 0007` gives every existing session a captured
  resume limit of 6 hours (SPEC §18.3 item 3). A session's end instant is
  `E = min(A + 6 h, R*)`, where:
  - `A` is the last activity;
  - `R* = max(opened_at + 6 h, A)`.

  So any session opened more than 6 hours before the upgrade reads as **ended from the
  migration's commit**. This holds even if a crew is still recording into it: their next check
  is refused with `SESSION_DEADLINE_PASSED`, and they must start a new inspection. Their records
  are kept. A session opened less than 6 hours before is cut off at its sixth hour, which can be
  earlier than it would have ended under the old rule.
- **Why the cutover needs it.** `migrate_item_requirements` takes the organization lock and then
  locks **every vehicle row of the organization** (`SELECT … FOR UPDATE`) for its whole run.
  Check recording, session start, join, reopen and end, and checklist publication all take the
  vehicle lock first, so all of them wait until the run commits or fails. Its duration on real
  data has not been measured.
- **Checking it before the window.** The release you are upgrading from has no
  `close_inactive_sessions --dry-run`. Read the session projection directly, read only, with a DBA
  or runtime connection on the application database. Times are stored in UTC.

  ```sql
  SELECT COUNT(*) AS open_sessions,
         SUM(last_activity_at > UTC_TIMESTAMP() - INTERVAL 6 HOUR) AS active_in_last_6h
  FROM session_projection WHERE state = 'OPEN';
  ```

  Wait for `active_in_last_6h` to reach 0, then stop traffic. Sessions still `OPEN` but idle are
  harmless. After the upgrade the session job ends each one at its own end instant (see post-deploy
  check 3).
- **Several sessions of one checklist already open.** If several sessions of one vehicle
  checklist are open at the upgrade, `cya_inspections 0006` leaves them open. Each finishes under
  SES-1, SES-8 and SES-9, and none is ended early (SPEC §18.3 item 3). From the upgrade on, a new
  start joins the session in progress instead (SES-7).

### Order of steps

1. **Stop traffic and the scheduled jobs.** Stop the application and every timer in
   [Scheduled application jobs](#scheduled-application-jobs), so that no job runs half-way through
   the schema change.
2. **Read the plan.** As the schema owner, run `local/venv/bin/python manage.py migrate --plan` and confirm that it
   lists exactly these migrations (in dependency order, interleaved by app):
   - `cya_checklists` 0013 to 0016;
   - `cya_obligations` 0018 and 0019;
   - `cya_checks` 0015 to 0019;
   - `cya_seals` 0007 and 0008;
   - `cya_deficiencies` 0024 to 0027;
   - `cya_inspections` 0006 and 0007;

   Also confirm that `cya_deficiencies 0023` is shown as applied. Its trigger text did not change in
   #256, only a helper the reversal test reads (#265).
3. **Migrate**, as the schema owner: `migrate --noinput`, then `verify_audit_schema`.
4. **Runtime grants.** The release adds append-only tables, so install their grants:
   - `session_resume_limit`;
   - `vehicle_item_requirement`, `vehicle_item_requirement_version`, `item_requirement_cutover`
     and `item_requirement_map`;
   - `deficiency_place` and `deficiency_requirement_map`.

   These tables are in each agency's database, so install them for each agency's runtime
   account: `for_agencies --agency <id> -- audit_runtime_grants --user <agency account> --host
   <account host> --dry-run`, then the same without `--dry-run`, once per agency. Then run
   `verify_audit_runtime` (the routing login), `for_agencies --all-agencies --
   verify_audit_runtime` (every agency), `check --fail-level WARNING` and `check --deploy`, with
   fresh runtime connections, as in [Database setup and migrations](#database-setup-and-migrations).
5. **Settle the sessions** (post-deploy check 3) before reopening traffic.
6. **Reopen traffic and the jobs.** The release works before the cutover: checklist rows,
   obligations and checks keep their per-item behaviour until it runs.
7. **Cutover, per organization, in a quiet time** (below). It can be the same window or a later
   one.
8. **Post-deploy checks** (below).

### Dry runs

Run each of these first. Each one writes nothing.

| Command | What it reports | Run it |
|---|---|---|
| `manage.py migrate --plan` | The migrations that would apply. It is not a rehearsal. | Before step 3. |
| `manage.py for_agencies --agency <id> -- audit_runtime_grants --user <agency account> --host <account host> --dry-run` | The grants that agency's runtime account is missing for the new tables. | Step 4, once per agency. |
| `manage.py close_inactive_sessions --dry-run [--limit N]` | One `due session=<id> ends_at=<instant>` line per session at or past its end instant, earliest first, then `due=N`. `--limit` defaults to 200. This command exists only from this release on. | After step 3, before the real run. |
| `manage.py migrate_item_requirements --organization <org-uuid> --actor-user-id <administrator-uuid> --dry-run` | What the cutover would create (`requirements`, `requirement versions`, `mapped item rows`, `kit content rows`, `ambiguous deficiencies`, `placed deficiencies`). It prints a `problem:` line for each refusal and a `place needed:` line for each deficiency on an item kept in more than one place, saying whether its place is recorded. It exits nonzero if any problem would refuse the run. | Before the cutover. Repeat until it is clean. |
| `manage.py generate_obligations --organization <org-uuid> --dry-run` | What the next generation would write. After the cutover, rows outside kits are owed per item requirement. | After the cutover. |
| `manage.py rebuild_obligation_projection --organization <org-uuid> --verify` | Missing or stale projection rows and replay mismatches. It exits nonzero on any. | Post-deploy. |

Problems found by the cutover dry run:

- The dry run lists at most 50 problems (`MAX_PROBLEMS`). Fix them and run it again until it is
  clean.
- A **conflict** means two checklists keep the same item at the same place with different
  requirements. A Supervisor publishes matching versions of the checklists named.
- A **possible move or split** means a later version moves the item while another checklist still
  keeps it at the old place. The migration cannot tell which it is, so a Supervisor publishes
  versions that make it unambiguous.
- An **ambiguous place** is the blocker below.

### Blocker: deficiencies whose place is ambiguous (#265)

SPEC §18.3 item 2. A deficiency that names an item outside a kit has item set, and kit and
compartment null. If its vehicle keeps that item in more than one place, the cutover cannot tell
which stock the deficiency concerns. It refuses the whole migration, writes nothing, and lists the
deficiency (`problem: ambiguous place, deficiency <id> names …`). It never attaches the deficiency
to every place.

- **This applies to every status.** Closed and resolved deficiencies block exactly as open ones
  do. That is the SPEC-literal rule; see the [revisit list](#revisit-before-production).
- **The fix** is to record the deficiency's place once, with an explanation. The place is a
  compartment or system of the deficiency's vehicle, or Not placed, where a published checklist of
  the vehicle keeps the item outside a kit. A Supervisor or Administrator records it through
  `assign_deficiency_place` (`cya/deficiencies/places.py`, command `DEFICIENCY_PLACE_ASSIGN`).
- **There is no page, API endpoint or management command for it yet.** It is a Python function,
  so today it can only be called from `manage.py shell`. It takes the deficiency, place kind,
  position, explanation, organization and actor ids, an operation id and correlation ids. This is
  on the [revisit list](#revisit-before-production).
- **Refusals.** It is refused for a deficiency that is not a loose item (`NOT_A_LOOSE_ITEM`),
  one that already has a place (`PLACE_ALREADY_ASSIGNED`), a place where no published checklist
  keeps the item (`PLACE_NOT_KEPT`), and after the organization's cutover (`CUTOVER_DONE`).
- **What the cutover does with it.** It maps a recorded place to the item requirement kept there
  when the deficiency was reported, or else to the latest one kept there, and writes
  `deficiency_requirement_map`. If no requirement is kept there, that is a problem and the
  cutover refuses.

### The cutover

In the protected runtime environment, as an active Administrator of the organization:

```sh
local/venv/bin/python manage.py migrate_item_requirements --organization <org-uuid> --actor-user-id <administrator-uuid> --dry-run
local/venv/bin/python manage.py migrate_item_requirements --organization <org-uuid> --actor-user-id <administrator-uuid>
```

- It is one audited `ITEM_REQUIREMENT_CUTOVER` command (policy action `import_configuration`),
  all or nothing. It re-plans under the locks and refuses with nothing written if anything
  changed.
- It prints `Operation id <uuid>` before it starts. If the run is interrupted, rerun it with
  `--operation-id <uuid>`, which replays the first result. Any other run after a successful one
  is refused.
- It changes no existing row. Checklist versions, obligations, checks, links and deficiencies
  stay as they are, and earlier records read through the source-row map (§18.3 item 2).
- Checks recorded before it are not re-linked (§18.3 item 4). An obligation created before the
  cutover keeps the per-item unit, and a new check links it only while it is not past its late
  limit and its pinned row resolves to the same requirement. Obligations generated after the
  cutover are owed per item requirement.
- From the cutover on:
  - publishing a vehicle checklist version links each row to its requirement, and is refused if
    a row has no map row;
  - `assign_deficiency_place` is refused (`CUTOVER_DONE`);
  - deficiency targets, verification scope, suspension and attention are per place for rows
    recorded after it. Rows recorded before it keep the per-item rule.

### What each migration does to existing rows

"Reverses" says what reversing the migration does on its own, read from its code. CI runs the
`migration_rollback` tests on synthetic data for the C1 and C4 (0013 to 0016), C3 (deficiencies), D and E
migrations. Reversal on a populated database has not been rehearsed.

| Migration | Existing rows | Reverses |
|---|---|---|
| `cya_checklists 0013_item_requirements` | Creates four tables (`vehicle_item_requirement`, `…_version`, `item_requirement_cutover`, `item_requirement_map`). No existing row changes. | Drops the tables. After a cutover, that discards every requirement and the source-row map. Other apps' later migrations reference them and must be reversed first. |
| `cya_checklists 0014_item_requirement_guards` | Triggers, keys and indexes only. | Yes. It drops the guards and keeps the per-key indexes, so reapplying works. Tested. |
| `cya_checklists 0015_item_requirement_publish` | Lets the version guard accept `ITEM_REQUIREMENT_PUBLISH`. | Yes. Restores the 0014 guard. |
| `cya_checklists 0016_item_requirement_duplicate` (C4) | Lets the requirement and version guards accept `VEHICLE_DUPLICATE`. Triggers only. | Yes. Restores the 0015 and 0014 guards. Tested. |
| `cya_obligations 0018_item_requirement_units` | Adds a nullable `requirement_version.item_requirement_version_id` and replaces the `reqversion_kit_key` CHECK. Existing rows stay null and pass the new CHECK. | Before the cutover, yes. After it, re-adding the old CHECK fails on obligation requirement versions keyed by an item requirement, because MariaDB checks existing rows against an added CHECK. |
| `cya_obligations 0019_item_requirement_unit_guard` | Trigger only. | Yes. Restores the previous trigger. |
| `cya_checks 0015_link_every_eligible_obligation` | No row changes. Links recorded under a shared-satisfaction rule keep it. **Every new shared-satisfaction rule is refused from now on** (SCH-5: history only). | Yes (#259). |
| `cya_checks 0016_check_item_requirement` | Adds a nullable `check_record.item_requirement_version_id`. Existing checks stay null. | Drops the column. After the cutover, that discards which requirement each later check inspected. |
| `cya_checks 0017_item_requirement_link_scope` | Rewrites the check and link insert guards. | Yes. Restores the previous text. |
| `cya_checks 0018_verification_place` | Rewrites the check insert guard (VER-3 per place). | Yes. Restores 0017's text. |
| `cya_checks 0019_check_session_deadline` | Rewrites the check insert guard: no check into a session at or after `R*`. | Yes. Restores 0018's text. Tested. |
| `cya_seals 0007_inspection_item_requirement` | Adds a nullable `seal_inspection_item.item_requirement_version_id`. | Drops the column. Data loss after the cutover, as for checks 0016. |
| `cya_seals 0008_item_requirement_link_scope` | Rewrites the seal inspection link guards. | Yes. Restores the previous text. |
| `cya_deficiencies 0024_deficiency_place` and `0025_deficiency_place_guards` | Creates `deficiency_place` and its guards. No existing row changes. | Drops the table, which discards every recorded place. |
| `cya_deficiencies 0026_item_requirement_places` | Adds a nullable `item_requirement_version_id` to `deficiency`, `deficiency_affected_item`, `verification_scope_row`, `deficiency_scope_expansion` and `check_suspension`, and creates `deficiency_requirement_map`. Existing rows stay null and keep their per-item meaning. | Drops the columns and the table. Reached only once 0027 has reversed. |
| `cya_deficiencies 0027_item_requirement_place_guards` | Keys, indexes and triggers only. | **Refused** while `deficiency_requirement_map` has a row or any of the five tables has a row naming a requirement version (`cannot reverse per-place deficiency guards while rows name a place`). In practice that is from the cutover on, whenever a deficiency had a recorded place or anything was reported per place. |
| `cya_inspections 0006_one_session_per_checklist` | Trigger only. Parallel sessions already open are left open. | Yes. Restores 0005's trigger. Tested. |
| `cya_inspections 0007_session_resume_limit` | Creates `session_resume_limit` (empty, so every organization uses the 6 h default). Adds `inspection_session.resume_limit_hours = 6` to every existing session (§18.3 item 3). Adds `session_projection.ends_at`, filled by one `UPDATE` from each projection row's own `last_activity_at`. Adds `DEADLINE_INCOMPLETE` to the event CHECKs and rewrites the session and session-event insert guards. | **Refused while any `DEADLINE_INCOMPLETE` event exists** (`a session ended at its resume deadline; reversing would discard that record`). Otherwise it drops the table, both columns and the new event type, and restores 0006's triggers. Tested. |

### Rollback limits

- **Code and schema go back together, or not at all.** Pre-6.0.0 code cannot open a session on
  the 6.0.0 schema: it does not write `resume_limit_hours`, which is NOT NULL with no default, and
  the insert guard requires it. The old session job writes `AUTO_INCOMPLETE` at `A + 6 h`, which
  the new guard refuses whenever the deadline comes first. Do not run old code against the
  migrated schema.
- **The session rollback window closes at the first deadline ending.** `cya_inspections 0007`
  refuses to reverse once the session job has recorded a `DEADLINE_INCOMPLETE`. With the 6 h
  default, any session that is still being worked on when it reaches its sixth hour ends that
  way. Expect the first job run after the upgrade, or after reopening, to close the window.
- **The per-place rollback window closes at the cutover.** `cya_deficiencies 0027` refuses to
  reverse while any row names a place. `cya_obligations 0018` cannot reverse once obligations are
  keyed per requirement. Reversing the checklist, check and seal migrations would discard
  requirement data. After an organization's cutover, treat Parts C1 to C3 as not reversible.
- **Before the cutover and before any `DEADLINE_INCOMPLETE`**, every #256 migration reverses on
  synthetic data. Reverse in dependency order with `migrate <app> <previous migration>`:
  - first `cya_inspections` to 0005 and `cya_checks` to 0014;
  - then `cya_deficiencies` to 0023, `cya_seals` to 0006 and `cya_obligations` to 0017;
  - last `cya_checklists` to 0012.

  Rehearse it on a copy first, as for every reversal.
- **Otherwise** the way back is a restore with owner approval (DEP-7), which loses the writes
  accepted since the backup.

### Post-deploy checks

A release candidate always gets the full validation below. `tools/host_check_plan.py` prints the narrower advisory plan for a pull request, which holds only what CI does not cover, and `--release` prints this full one; neither replaces these checks for a release.

1. `verify_audit_schema` (schema owner), then `verify_audit_runtime`,
   `for_agencies --all-agencies -- verify_audit_runtime`, `check --fail-level WARNING` and `check --deploy` (runtime), as in
   [Database setup and migrations](#database-setup-and-migrations). All are clean, except that
   `check --deploy` still reports `security.W005` and `security.W021` while HSTS subdomains and
   preload are off. Any other warning must be resolved.
2. As the **schema owner**, `migrate --plan` lists nothing left to apply. Run it with owner
   credentials: the runtime account has no access to the `django_migrations` table, so in
   runtime mode the command lists every migration as unapplied. The application's own TEN-11
   check does not read that table: it reads the migration record that the owner's
   `migrate_agencies` wrote to each agency's routing row (see the
   [release step for issue #392](#upgrade-failure-and-recovery)). So in the runtime role,
   `for_agencies --all-agencies -- verify_audit_runtime` passing is the check that every agency's
   record is current.
3. **Sessions.**
   1. Run `close_inactive_sessions --dry-run`. The `due=` line counts the sessions already past
      their end instant, including every session the upgrade ended.
   2. Run `close_inactive_sessions --limit 200` until it reports `closed=0` and `failed=0`. Each
      ending is stamped at its end instant, not the run time. `at_deadline=` counts the
      `DEADLINE_INCOMPLETE` endings, and the first one closes the
      [session rollback window](#rollback-limits).
   3. Run `--dry-run` again: `due=0`.
   4. Re-enable the session timer.
4. **Resume limit.** As an Administrator, open `/administration/inspection-sessions/`. It shows the
   current limit: 6 hours, since no revision exists yet. Change it only if the organization wants a different limit (1 to 24 whole hours, SES-8).
   The new limit applies only to sessions opened after the change.
5. **Crew smoke test** on a synthetic or test vehicle:
   - a start opens a session, and a second start of the same checklist joins it (SES-7);
   - the session page shows its "Ends by" time;
   - an ended session past its deadline is read-only and offers no Reopen.
6. **After each cutover:**
   - the cutover dry run now reports `the organization has already moved to item requirements`
     and exits nonzero. That is expected;
   - `generate_obligations --organization <org-uuid> --dry-run` runs without errors;
   - `rebuild_obligation_projection --organization <org-uuid> --verify` exits 0. If it reports
     stale rows, rebuild as in
     [Obligation projection rebuild and comparison](#obligation-projection-rebuild-and-comparison)
     before relying on the dashboards;
   - a Supervisor publishes a trivial new version of one test vehicle checklist, and it is
     accepted.

### C4 deploy impact

Part C4 ([#269](https://github.com/JustApu/CheckYourAmbulance/pull/269), merged as 964ec40)
carries item requirements into the checklist editor, vehicle files, vehicle duplication and
position retirement. It adds one migration. Everything else it changes is application code.
Except for the CFG-2 rule and the v2 import check below, its behaviour starts only at an
organization's item-requirement cutover.

- **Migration `cya_checklists 0016_item_requirement_duplicate`.**
  - It regenerates the insert guards of `vehicle_item_requirement` and
    `vehicle_item_requirement_version`, so that they also accept a `VEHICLE_DUPLICATE` receipt.
    Every other check of those guards is unchanged.
  - It is triggers only, so no existing row changes. It applies with the other migrations, with
    no order constraint relative to the cutover.
  - It reverses: the reverse restores the 0015 version guard and the 0014 requirement guard.
    CI's `migration_rollback` test reverses `cya_checklists` from 0013 to the leaf, so it covers
    0016.
  - A reverse after a duplicated vehicle got copied requirements leaves those rows in place.
    The restored guards judge only new inserts.
- **Vehicle files.** Export is schema 3 once the organization has cut over to item
  requirements, with a `requirements` list and checklist items that name requirements. Before
  the cutover, export is schema 2 as before. Import accepts schemas 1, 2 and 3, and still writes
  checklist **drafts** only. It never publishes a requirement version.
  - **Files exported before the upgrade still import.**
  - One new refusal applies with or without the cutover. A **schema 2 file whose checklists give
    one item at one place different values** is refused at preview: a vehicle has one item
    requirement per item and place, so those drafts could never both be published. A pre-6.0.0
    export of a vehicle whose checklists disagreed about a shared item hits this refusal. Edit the
    file so the values match, or remove one of the checklists, and preview again.
  - For an existing vehicle after the cutover, the preview's "Item requirements" notes say which
    requirements the drafts would add or change. They flag a change that a checklist outside
    the file also inspects: publishing that draft is refused until the requirement itself is
    changed on the item requirements page.
- **Duplication** (CFG-4). After the cutover, a duplicated vehicle also gets a copy of each
  source item requirement, written under the `VEHICLE_DUPLICATE` receipt that 0016 allows:
  - each copy gets a new id;
  - its one version takes effect at the copy's creation;
  - its place is remapped by stable slot.

  A requirement in a retired position is copied as Not placed. If the item already has a Not
  placed requirement, only one is kept, and the preview lists the other as left out. The result
  adds `item_requirements`, the number copied. Before the cutover, duplication is unchanged.
- **Position retirement** (CFG-2). A compartment or system can no longer be retired while an
  item requirement version in force now, or published for a later instant, keeps an item
  there. This holds even when no checklist inspects that requirement any more. Before
  retiring the position, move the requirement: publish a version at another place, or Not
  placed. Before the cutover no requirements exist, so nothing changes.
- **New page `/administration/vehicles/<vehicle>/item-requirements/`** (policy action
  `publish_template`, linked from a vehicle checklist's page).
  - It lists each item requirement with its version in force or first scheduled, any later
    versions, its place and values, and the checklists that inspect it.
  - Changing a requirement publishes a new version through `publish_item_requirement_version`,
    now or at a station-local time.
  - This page is the **way out of the rule (b) deadlock**. When checklists that share a
    requirement each need it changed, none of their drafts may change it alone (AC-42 (1)):
    each publication is refused because the other checklist still uses the old values. Edit the
    requirement here, and both drafts then link to it under rule (a).
- **The editor.** A fresh draft from a published version takes each row's place and values from
  its requirement's latest version, so it never reverts a requirement edited since. The
  publication preview lists requirement changes, moves and refusals. A draft saved before a
  requirement edit is kept as saved, and the preview flags it.

C4 post-deploy checks, after a cutover, on a test vehicle:

- the item requirements page lists its requirements;
- an export is schema 3, and previewing that file back for the same vehicle reports no
  requirement changes;
- a duplication preview counts `item_requirements`.

### Test-host run, 2026-11-24 UTC

Main `ace9604` on the Ubuntu 26.04 test host (MariaDB 11.8), synthetic data, one organization,
following the steps above. The owner approved the upgrade and the cutover.

- **Before:** no session had been active in the last 6 hours; 11 sessions were still `OPEN`
  but idle since 2026-11-10 to 2026-11-20. A full database dump was taken first.
- **Plan and migrations:** the owner's `migrate --plan` listed exactly the migrations in
  [Order of steps](#order-of-steps); 19 applied. `verify_audit_schema` verified 71 append-only
  and 75 command-guarded tables. Grants were reapplied; `verify_audit_runtime` and
  `check --fail-level WARNING` were clean, and `check --deploy` reported only W005 and W021.
- **Sessions:** `close_inactive_sessions --dry-run` listed 11 due; the real run reported
  `closed=11 at_deadline=8 skipped=0 failed=0`, a second run `closed=0`, and the dry run then
  `due=0`. The 8 `DEADLINE_INCOMPLETE` endings closed the
  [session rollback window](#rollback-limits), as expected.
- **Cutover:** the dry run was clean (750 requirements, 750 versions, 750 mapped item rows,
  0 ambiguous or placed deficiencies) and the real run created the same. Afterwards the dry run
  refused with `the organization has already moved to item requirements`;
  `rebuild_obligation_projection --verify` reported 0 different.
- **Obligations:** the host had no generation timer, so a backlog had built up since
  2026-11-19. `generate_obligations` wrote 6,750 selections in 45 units with 0 failed, and
  `--verify` then reported 11,250 rows verified, 0 different. Obligations due from 2026-11-20 are
  keyed per item requirement. Those due 2026-11-17 to 2026-11-19 came from an earlier checklist
  publication whose rows the cutover did not map, so they keep the per-item key, as designed.
  The `cya-obligations` and `cya-sessions` timers were then installed and added to the
  monitor's job list.
- **Not yet checked:** the browser checks that need a signed-in user (crew smoke test, resume
  limit page, C4 checks, and a trivial checklist publication).

### Revisit before production

The owner said on 2026-11-23 that all current data is test data. Several #256 choices are
therefore SPEC-literal or liberal in ways that cost nothing now but matter with real records.
Decide each one before the first production upgrade:

1. **Every status blocks the cutover (#265).** Closed and resolved deficiencies on an item kept
   in several places block it too, so a long history means many places to assign by hand. One
   option is to exempt closed ones; that needs a SPEC decision, because §18.3 item 2 sets no
   status limit.
2. **No interface for `assign_deficiency_place`.** Today it can only be called from
   `manage.py shell`. A production cutover needs at least a management command, or a page,
   that takes the deficiency and place, with a dry run.
3. **The fallback for a recorded place.** A recorded place maps to the requirement kept there
   when the deficiency was reported, or else to the latest one kept there. Confirm that the
   fallback is acceptable for real history, or refuse instead.
4. **A 6-hour captured limit on every existing session** (§18.3 item 3, SPEC-mandated). Combined
   with `R* = max(R, A)`, every session older than 6 hours ends at the upgrade. With real crews
   this needs the quiet time above, or an owner decision to accept cut-off inspections.
5. **The `ends_at` backfill.** It is computed by SQL from each projection row's own
   `last_activity_at`, not recomputed from history (the Part E design proposed a
   `fold_session` recompute). The job re-reads history before any close, so a stale row only
   offers a session early. Still, consider rebuilding every session projection from history in
   production. `rebuild_session_projection` exists as a function, but there is no management
   command for it.
6. **Reversal guards.** Only `cya_inspections 0007` (any `DEADLINE_INCOMPLETE`) and
   `cya_deficiencies 0027` (rows naming a place) refuse a lossy reverse. The checklist, check,
   seal and `deficiency_place` reversals drop requirement data with no check. Add guards, or mark
   these migrations irreversible, before production.
7. **Shared-satisfaction rules frozen** (`cya_checks 0015`, SCH-5). Existing rules stay as
   history and no new rule can be made. Confirm that no production organization relies on adding
   rules.
8. **Pre-cutover obligations stay per item** (§18.3 item 4). Late links to them work only until
   their late limit. Confirm that the cutover timing does not strand obligations due near it.
9. **The cutover locks every vehicle of the organization** for its whole run, and its duration on
   real data is unmeasured. Measure it on a copy of production-sized data and plan the quiet
   time from that.
10. **No timing for the schema changes.** Each column added to `check_record`,
    `requirement_version`, `seal_inspection_item`, the five deficiency tables,
    `inspection_session` and `session_projection` may rebuild its table. None has been timed on a
    populated copy, unlike issue #80's migrations above. Rehearse on a copy and record the
    timings here.
11. **The resume-limit lock invariant.** A session open takes the organization row in share mode
    before it reads the limit, and setting the limit takes the same row exclusively. So a change
    waits for every open in flight, and the next open captures the new value
    (`test_a_change_waits_for_an_open_in_flight_and_the_next_open_sees_it`). The `inspection_session`
    insert guard, which requires the captured limit to equal the current one, is only a backstop
    for a writer that skips the command. Nothing to decide here. Any future writer of
    `inspection_session` or `session_resume_limit` must keep this lock order.
12. **Pre-upgrade parallel sessions.** Several sessions of one checklist that were open together
    before the upgrade are left to finish (`cya_inspections 0006`, SPEC-mandated). Check for any
    on the production data before the upgrade, and decide whether to end them by hand first.
13. **C4's choices.** #269 flagged none of its choices as test-data only. Confirm these product
    behaviours against real configuration:
    - a schema 2 file whose checklists disagree about an item at one place is refused, so some
      pre-6.0.0 exports need hand editing before they import;
    - a requirement no checklist inspects any more still blocks retiring its position, and is
      still exported and duplicated. It can be moved, to another place or Not placed, but no
      command ends one;
    - when duplication maps two requirements of one item to Not placed, it keeps one and only
      reports the other;
    - a duplicated vehicle's requirements start at the copy's creation and do not copy the
      source's history or scheduled versions.

## Backup and point-in-time recovery

[issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7) Parts A and B; SPEC DEP-6–DEP-9. Rehearsed on 2026-11-03
([evidence](#backup-and-restore-rehearsal-evidence-2026-11-03-utc)) and again on 2026-11-09 on the current schema, with the
projection comparison ([evidence](#backup-and-restore-rehearsal-evidence-2026-11-09-utc)). The scripts and units are in
[`deploy/backup/`](../deploy/backup/).

**Roles and keys.**
- **Recovery custodian: CheckYourAmbulance management** (DEP-7, SPEC 11.0.0). It holds the off-host store account and the GnuPG private key that decrypts backups. One store holds every agency's backups, so no agency holds the account or the key. The private key never goes on the database host. Restores are performed by authorized CheckYourAmbulance management personnel; a production restore needs the owner's authorization.
- **Operator:** the database host holds only the custodian's public key, so it can encrypt but never read a backup. It holds two store keys and no other: a write-only key for uploads, and a key that can list and delete binary logs alone (DEP-8's deletion). For the SSH store, the upload key is restricted by the store account's `rrsync -wo -no-del -no-overwrite`, so the host can add files but cannot read, delete, overwrite or open a shell.
- **Retention (DEP-8, TEN-14):** 30 daily and 12 monthly full backups for each database, and binary logs deleted from the host and the store within 30 days of being written. Point-in-time recovery is guaranteed for any instant in the last **28 days** while the nightly full backups succeed. How each part is enforced is under [Retention and pruning](#retention-and-pruning-dep-8-ten-14).

**Setup on the database host** (root):
1. **Programs:** install `cya-backup-full-all`, `cya-backup-full`, `cya-backup-binlog`, `cya-backup-upload`, `cya-binlog-prune` and `cya-backup-retention-check` into `/usr/local/sbin`. For `STORE_TYPE=rclone`, install rclone on both the database host (upload) and restore host (download). On the database host use **rclone 1.73.0 or later**: the 2026-12-03 rehearsal installed 1.76.0 from the [official release](https://github.com/rclone/rclone/releases), checked against its published `SHA256SUMS`, as `/usr/local/bin/rclone` (ahead of `/usr/bin` on systemd's `PATH`). Ubuntu 26.04's package, 1.60.1, signs in to native B2 with API version 1 (so do releases up to 1.72.0; 1.73.0 on use version 4), and B2 refused the restricted prune key created for the #370 rehearsal on API versions 1 to 3 ("not currently supported on API version number 1") while accepting it on version 4. Only the prune key uses native B2, but one rclone serves all the scripts. Install `cya-backup-full-all.service` with `cya-backup-full.timer` (the timer starts the whole nightly cycle; there is no `cya-backup-full.service`), the `.service` and `.timer` units of `cya-backup-binlog`, `cya-binlog-prune` and `cya-backup-retention-check-host`, and run `systemctl daemon-reload`. On a host set up before #370 Part 2, first remove `/etc/systemd/system/cya-backup-full.service` and the `DATABASE=` line of `backup.conf`: both scripts refuse to run while `backup.conf` sets `DATABASE`. **Do not enable the timers yet** (step 4). Installing the programs, units and configuration starts nothing.
2. **Configuration:** `/etc/check-your-ambulance/backup/` (root, `0700`) holds:
   - `backup.conf` (`0600`), with no `DATABASE=` (each run names its database): `STORE_TYPE=ssh|rclone`, `STORE=` (SSH destination or rclone remote path), `BACKUP_SOURCE_ID=` (required for rclone; a 32-character lowercase hexadecimal ID, **one per database host**, shared by all its databases), `RCLONE_CONFIG=` when using rclone, `PRUNE_RCLONE_CONFIG=` (the binary-log delete key's config), `ROUTING_DATABASE=` (required: the routing database, backed up first; its `routing_agency` table lists the agency databases to back up, and the host retention check reads it), and `RECIPIENT=<key id>`;
   - for rclone: `rclone.conf` and `rclone-prune.conf`, each root-owned `0600` (see [Retention and pruning](#retention-and-pruning-dep-8-ten-14));
   - for SSH transport only: `id_ed25519`, the write-only store key, and `known_hosts`, with the store's host key recorded after checking it out of band;
   - `gnupg/`, holding only the custodian's public key.
3. **Binary logging:** must already be on (DEP-5), with `mariadb-cya.cnf`'s `binlog_format = ROW`, `binlog_expire_logs_seconds = 2548800` (29 days 12 hours) and `max_binlog_size = 1073741824`. MariaDB purges expired logs at each rotation, which log shipping forces every five minutes; expiry could reach an unshipped log only after weeks of failed shipping, and the stale-shipping alert fires long before that. Shared locking state is in `/var/lib/cya-backup` (root, `0700`). SSH keeps the existing marker and shipped-log list there; rclone stores those files in `/var/lib/cya-backup/<BACKUP_SOURCE_ID>` so a new binary-log history cannot inherit an old history's state. Run the first full backup successfully before expecting the five-minute log-shipping job to have a chain to ship.
4. **Go-live (owner-authorized; when the first real agency goes live):** production backups stay off while the database holds only synthetic data (owner, 2026-12-02). Enable them only after the first real agency is provisioned, configured and verified, and only with the owner's explicit go-ahead.
   - **Configure the agency's real setup first, before crews use it.** Enter, in the agency's own database, what matches its actual fleet, equipment and procedures:
     - its vehicles, and their compartments and systems (positions);
     - its items, kit definitions, and physical kit instances with their vehicle and compartment assignments (and seals where used);
     - each vehicle's checklist and item requirements and places;
     - its schedule rules and the vehicles' schedule-slot assignments;
     - deficiency categories and severities;
     - its users and roles;
     - its outgoing-mail relay, if it has its own.

     Use the administration screens or configuration import (SPEC §4.7, §4.8). Then publish the checklists and generate obligations. Check the result against the agency's inventory and procedures, and get the agency operator's sign-off before any crew records checks.
   - **Then turn on backups:**
     - confirm the agency's `routing_agency` row names its database (`cyaa` and 32 hexadecimal characters) and that the database exists, that `backup.conf` has `ROUTING_DATABASE=`, no `DATABASE=` line, and the production prefix in `STORE=`, and that `gnupg/` holds only the custodian's public key, with its fingerprint confirmed by the custodian;
     - run `cya-backup-full-all` once by hand and confirm the upload: its last line reads `databases=` (the routing database plus each agency database that exists), `failed=0`, `skipped=0` and `open_without_database=0`;
     - then run `systemctl enable --now cya-backup-full.timer cya-backup-binlog.timer cya-binlog-prune.timer cya-backup-retention-check-host.timer`, and record the time and the first scheduled runs;
     - on the custodian's restore host, enable `cya-backup-retention-check.timer` ([Retention and pruning](#retention-and-pruning-dep-8-ten-14)).

**Schedule:**
- **Full backup:** `cya-backup-full.timer` starts `cya-backup-full-all.service` nightly at 02:30. `cya-backup-full-all` backs up the routing database, then every agency database the routing table lists that exists on the server (`CLOSED` agencies included while their database exists; a `CLOSED` agency whose database is gone is only counted, but any other agency without a database fails the cycle), in name order, one at a time, each with `cya-backup-full <database>`. Each database's run, dump and uploads together, is stopped after 6 hours (then killed 10 minutes later) and counts as failed. A database is started only within 17 hours of the cycle's start, so the last one ends before the next night's run; one not started in time is reported as skipped (`skipped=`). The unit's 23.5-hour `TimeoutStartSec` is only a backstop. A database whose backup fails is reported and the others still run; the cycle then exits non-zero, so the unit's failure alerts. A routing row that is not an agency database name is refused and also fails the cycle. For an rclone store the cycle first records the databases it expects, one empty `daily/cycle-<source>-<stamp>-<uuid>.db-<database>` each and then, once all of those uploaded, `.complete-<count>`: the restore host's retention check reads these instead of the routing table. If the routing table could not be read, named an invalid database, or named an agency that is not `CLOSED` without a database, the cycle writes no completion marker, so the check keeps expecting the last complete cycle's databases. Each `cya-backup-full` starts a new binary log and streams `mariadb-dump --single-transaction --master-data=2 --routines --triggers --events --hex-blob` through gzip and GnuPG to the store. Only after the last database does the cycle move where shipping begins, once (`cya-backup-full --advance`, which accepts only a binary log the server has now), to the earliest new log among the databases whose daily full uploaded, so no database's run moves it past a log another still needs. A backup that fails before its daily full is uploaded leaves its database's shipping on the previous backup's complete log chain. One whose daily full uploaded but whose monthly copy then failed still counts for the shipping start (its daily full is complete and restorable); the run fails, so the missing monthly copy alerts, and the next night retries it. If no database's daily full uploaded, the start does not move.
- **Log shipping:** `cya-backup-binlog` runs every five minutes. It closes the current binary log and ships, encrypted, each closed log from that point on that has not yet been shipped. A failed upload is retried on the next run.
- **Worst-case loss:** about one shipping interval plus upload time if the host is lost, inside the 15-minute RPO. Stale backups or shipping must alert ([issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8)).

**Restore** (custodian, on a separate host that holds the private key; production restores need the owner's authorization, DEP-7):
1. **Server:** prepare MariaDB with the same version family and configuration (`mariadb-cya.cnf`: row-based binary logging, `log_bin_trust_function_creators=1`, buffer pool). Create the schema-owner account with the **same name and host** as on the source, because restored triggers keep it as their DEFINER (error 1449 otherwise).
2. **Data:** copy the store's files to the restore host and run:

   ```sh
   cya-restore <store dir> <gnupg home> <source db> <new db> 'YYYY-MM-DD HH:MM:SS'
   ```

   - **Chain check:** before creating anything, it checks that the shipped logs from the backup's starting log on are consecutive, and stops naming the first missing log.
   - **Full-backup integrity:** it completely decrypts the selected full backup and checks the gzip stream before creating the target database. A decryption or compressed-data integrity failure stops without creating the target; database load or replay failures can still leave a partial target.
   - **Load:** it loads the newest full backup whose recorded completion time is at or before the requested stop instant into a new database (`utf8mb4_unicode_ci`). A restore refuses to use a later full backup because it would include state from after the requested point.
   - **Replay:** it replays the shipped logs from the backup's recorded position, applying nothing at or after the stop instant (UTC).
   - **Logging:** restored writes are not binary-logged.
   - **Timings:** it reports the load and replay times and the last log replayed. The replay cannot reach past that log: compare its time with the stop instant.
3. **Verify** before anything uses the restored database:
   - **Traffic:** before `agency_maintenance --off` (in **Migration record** below), stop the application and its job timers with checks A to D of the stop-and-check script in [Upgrade, failure and recovery](#upgrade-failure-and-recovery). Keep them stopped until the **Schema owner**, **Runtime**, **Guards** and **Projection** checks below have passed, then start `cya.service` and the timers again for the **Writes** and **Cutoff** checks. The fence keeps migrations off the database while `cya-restore` runs; once `--off` lowers it, only the stopped application keeps requests and jobs off a database whose guards have not been checked yet. Stopping the application stops every agency on the host.
   - **Definers and setting:** every trigger's DEFINER exists, and `log_bin_trust_function_creators=1` is set.
   - **Schema owner:** run `migrate --database routing --check` and `verify_audit_schema` (with no agency selected) for the routing database. The restored agency's database is brought to the release's schema and recorded by `for_agencies --agency <id> -- migrate` in the next bullet. Run `for_agencies --agency <id> -- verify_audit_schema` after `agency_maintenance --agency <id> --off`, while the application is still stopped (**Traffic**): `for_agencies` refuses a fenced agency, and `verify_audit_schema` with no agency selected checks only the routing database.
   - **Migration record:** the agency is fenced for the restore (`agency_maintenance --agency <id> --on --restore` before it, started only after it reported success, which means the agency's running jobs have ended). While the restore holds the fence, every migration refuses the agency and runs nothing for it ([issue #392](https://github.com/JustApu/CheckYourAmbulance/issues/392)): `cya-restore` runs outside the application and holds no application lock, so this is what keeps a migration off a database still being restored. `agency_maintenance --off` also refuses the agency while the restore holds the fence, and `--on` without `--restore` leaves it the restore's, so the agency cannot be unfenced before the steps below, in this order. Until the steps below, the routing row's record describes the database from before the restore, and only the fence keeps the agency refused. After `cya-restore` has exited, as the schema owner: `agency_maintenance --agency <id> --restore-done`, which keeps the fence up but hands it to the operator; then `for_agencies --agency <id> -- migrate`, which brings the restored database to the release's schema and records its applied migrations in the routing row, leaving the fence on; then `deliver_routing_audit --reconcile-agency <id>`, which writes back the routing audit events the restore removed from the agency's audit log (see [Upgrade, failure and recovery](#upgrade-failure-and-recovery)) and must report `mismatched=0`; then `agency_maintenance --agency <id> --off`, which records the database again and unfences it. The application and its job timers are stopped at that point (**Traffic**), so unfencing admits nothing until the checks below have passed. If the routing database was restored as well, every agency's record dates from that backup, so once the restore has exited, run `--restore-done` for each agency still fenced for it and `agency_maintenance --on` for each restored agency that is not fenced, then `migrate_agencies` instead (it leaves operator-fenced agencies fenced), then `deliver_routing_audit --reconcile-agency <id>` for each restored agency, then `--off` for each agency that was fenced.
   - **Runtime:** install the runtime grants for the distinct runtime accounts, previewing each with `--dry-run` before applying it, then verify them. Run each command from the release as `local/venv/bin/python manage.py ...`, or on a host installed from this runbook as `/usr/local/sbin/cya-manage <role> ...` with the role given below. The routing account is the routing database's runtime login ([Routing runtime login](#routing-runtime-login-issue-371)); the agency account is the `cyar<32 hex>` name in the restored agency's credentials file; `<account host>` is the MariaDB account host, not necessarily `CYA_DB_HOST`. Run the two `for_agencies` commands after `agency_maintenance --agency <id> --off`: `for_agencies` refuses an agency while it is fenced (`SchemaBehind`, a non-zero exit naming the agency), so they are not among the checks that run before `--off`.

     As the DBA (`cya-manage dba`) or the schema owner, install the grants:

     ```sh
     manage.py audit_runtime_grants --routing --user <routing account> --host <account host> --dry-run
     manage.py audit_runtime_grants --routing --user <routing account> --host <account host>
     manage.py for_agencies --agency <id> -- audit_runtime_grants --user <agency account> --host <account host> --dry-run
     manage.py for_agencies --agency <id> -- audit_runtime_grants --user <agency account> --host <account host>
     ```

     Then, in the runtime role (`cya-manage runtime`, which opens fresh connections with the runtime credentials), verify:

     ```sh
     manage.py verify_audit_runtime
     manage.py for_agencies --agency <id> -- verify_audit_runtime
     manage.py check --fail-level WARNING
     ```
   - **Guards:** the runtime account is refused (1142), and the schema owner is refused (1644, append-only), for UPDATE and DELETE on audit and check tables.
   - **Projection:** run the [obligation projection rebuild and comparison](#obligation-projection-rebuild-and-comparison); retain successful replay verification. `--dry-run` compares without writing and also replays the events; it took 48.6 minutes for 129,000 obligations on a 4 vCPU host and prints nothing until it ends ([measured](#backup-and-restore-rehearsal-evidence-2026-11-09-utc)).
   - **Writes:** a new application write succeeds.
   - **Cutoff:** the last changes before the stop instant are present and none after it.
4. **Restoring under a different database name** (a rehearsal) needs two more steps: grant the schema-owner account `ALL PRIVILEGES` on the new name, and give the runtime account a fresh name with no earlier grants, because the grant tool refuses an account that already holds grants on another database. Run the DBA step as the operating-system root user, not as the service user. A recovery under the original name needs neither.
5. **Rehearsal copies** are destroyed afterwards under production rules (DEP-9), never on a developer machine or in CI.
6. **Resuming backups after a production restore** (onto a new, rebuilt or reinstalled server, or the same server after a `RESET MASTER`): the server's binary-log sequence has restarted, or it is uncertain whether it has. Before any backup timer runs there, set a new `BACKUP_SOURCE_ID`, keep the old one for its historical chain, and run `cya-backup-full-all` at once to start the new chain; then enable the timers and confirm a log-shipping run and the retention checks succeed.

**Hot or physical backup tools and a warm spare** ([issue #10](https://github.com/JustApu/CheckYourAmbulance/issues/10); synthetic data, single runs, read from the rehearsals above):
- **Hot or physical backup tools were not evaluated.** The logical restore met the 24-hour RTO with a wide margin (270 s for 129,000 obligations and 2.07 GB; a linear estimate is about 9.5 minutes for a year of that agency and about 38 minutes for four times the agency). Re-evaluate them if a restore ever approaches the RTO.
- **Current schema (171 migrations), 2026-12-02:** two restores, both on the primary's host and both verified with the full check list above:
  - **One month of a five-vehicle agency** (22,500 checks, 23,250 obligations, 490 MB of tables): restored in 83 s (load 81 s, one log 2 s), and the projection dry-run took 338 s ([evidence](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7339225811)).
  - **A smaller database** (3,780 checks, 112.8 MB): restored in 29.5 s, and the dry-run took 43 s ([evidence](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7334321441)).

  **Planning figures (straight-line from the one-month run):**
  - **Restore:** about 17 minutes for a year of that agency, and about 67 minutes for four times that volume.
  - **Projection dry-run:** about 69 minutes for a year, and about 4.6 hours for four times that volume.

  These are higher than the 2026-11-09 restore estimate above (9.5 and 38 minutes). The runs differ in schema, hardware and data layout, so the two are not directly comparable. Use the current-schema figures for planning. Both remain far inside the 24-hour RTO. A separate-host B2 restore was completed on 2026-12-02 using app release `d9170bd` and its 171-migration schema; the current main branch's routing-database schema was not exercised because that setup awaits #364 and #371. The backup scripts were identical at `d9170bd` and main `d67f839`. At one-month synthetic volume, 506 MB of tables restored in 85 s (88 s including the B2 download), with the projection comparison taking 320 s. The full rehearsal record is below.
- **The restore time does not call for a warm spare.** Not covered by those figures: a recovery also needs a new host, its certificate and its configuration (the rebuilt-host rehearsal built one from a fresh image but was not timed as a recovery), and the projection comparison, estimated at about 103 minutes for a year of that agency and about 7 hours for four times that. On these estimates the whole recovery fits in 24 hours, but it has not been timed end to end.
- **The 15-minute RPO** rests on the five-minute shipping interval; the 2026-11-03 run timed a write reaching the store in 3.5 minutes, and the scheduled-timer timing was not repeated on 2026-11-09. A targeted rehearsal on 2026-12-01 lost the host 4.5 minutes after a ship and measured a 4 min 35 s data-loss window ([evidence](#rpo-timing-rehearsal-evidence-2026-12-01-utc)). A separate 2026-12-01 scheduled-timer run exercised the production five-minute binlog timer and missed-full catch-up using a temporary two-minute full schedule; the loss window was 4 min 50 s ([evidence](#scheduled-timer-rehearsal-evidence-2026-12-01-utc)). The exact production timer schedule was exercised on 2026-12-02; its 02:30 full, timed loss window and restore are recorded in [the exact-schedule rehearsal](#exact-schedule-timer-and-rpo-rehearsal-evidence-2026-12-02-utc).

**Backblaze B2 profile (transport rehearsed 2026-12-02; production not enabled).** The current rehearsed SSH transport remains available. For B2, set `STORE_TYPE=rclone`, `STORE=backup:<bucket>/<prefix>` (one prefix for every agency on the host; see [Retention and pruning](#retention-and-pruning-dep-8-ten-14)), and `RCLONE_CONFIG=/etc/check-your-ambulance/backup/rclone.conf` in `backup.conf`. Install and pin a reviewed rclone release on the backup and restore hosts. The config file is root-owned mode `0600`; define an S3-compatible rclone remote named `backup` with `type=s3`, `provider=Other`, the B2 regional endpoint, region, access key ID, and application key. Its basic shape is:

```ini
[backup]
type = s3
provider = Other
access_key_id = <B2 key ID>
secret_access_key = <B2 application key>
endpoint = https://s3.<region>.backblazeb2.com
region = <region>
no_check_bucket = true
no_head = true
```

Set `no_check_bucket=true` and `no_head=true`: the upload key is scoped to the bucket/prefix with B2's `writeFiles` capability and cannot list, read, or delete objects. `no_head=true` means rclone does not issue a post-upload HEAD request to verify the stored object; this is the integrity-check trade-off for an upload-only key. rclone uploads each encrypted artifact directly with `copyto`; no mounted filesystem or asynchronous cache is used. `cya-backup-upload` waits for the transfer command to succeed before the full-backup or shipped-log state advances. Rclone object names include a source ID, timestamp and UUID, so separate backup histories and retry attempts do not replace or mix objects.

For rclone, assign **one `BACKUP_SOURCE_ID` per database host**, shared by all its databases: binary logs are server-wide and are shipped once, and full backups carry the database name as well. Keep it unchanged across routine restarts and upgrades. **Never reuse a source ID for a different or restarted binary-log sequence.** A new, rebuilt or replaced database host, and any `RESET MASTER`, reinstall or restore that restarts binary-log numbering, gets a newly generated ID; so does any case where it is uncertain whether the server continues the same sequence. Set the new ID before the first backup, then run `cya-backup-full-all` at once to start the new full chain (log shipping refuses to run until a full backup has run under that ID). **Keep old source IDs for their historical chains:** never delete, rename or relabel their objects or their local state directories, and never assign a retired ID again. Record each ID with its host and the dates it was in use. The old chain's objects age out under the normal retention rules. The store retention check detects most reuse (log numbers going down in ship order) but can't prove every case, and a restore from a full would replay another history's logs of the same numbers. Full backups, their logs and local shipped-state markers then remain grouped into separate histories. SSH keeps its existing naming and state behavior. Restore chooses the newest full backup completed by the requested stop time and replays only logs carrying that full backup's source ID. Backups made before source IDs were introduced remain in a separate legacy chain.

For recovery, copy a separate rclone config with bucket/prefix-scoped list and read access to the restore host. Do not install that config on the database host. Restore directly from `backup:<bucket>/<prefix>` by passing the recovery config as the final `cya-restore` argument; the restore downloads the latest eligible full backup and only the consecutive, same-source-ID binary-log chain it needs into its temporary work directory. The initial one-table B2 transport check and the follow-up one-month separate-host restore are recorded in [B2 transport rehearsal evidence](#b2-transport-rehearsal-evidence-2026-12-02-utc) and [separate-host B2 restore evidence](#separate-host-b2-restore-at-one-month-volume-2026-12-02-utc). Together they demonstrated full and binary-log upload, separate write and restore keys, and point-in-time restore from B2 on a separate host using synthetic data. The follow-up used five vehicles, 150 checklist items and 30 days (506 MB of tables); restore to the chosen stop instant took 85 s by the script and 88 s including download. All pre-stop row counts and fingerprints matched on `check_record`, `audit_event`, `obligation` and `deficiency_event`, and no post-stop rows were restored. `verify_audit_schema`, `verify_audit_runtime`, `migrate --check`, the warning-level Django check and append-only guards passed; AC-26 reported `Different: 0; verified: 23250; writes: none` in 320 s. The source was app release `d9170bd`; the current main branch's routing-database schema was not included because setup awaits #364 and #371. The backup scripts were identical at `d9170bd` and main `d67f839`. These results do not establish a full-year RTO or complete DEP-12. The B2 rehearsal of retention and pruning (DEP-8; [#370](https://github.com/JustApu/CheckYourAmbulance/issues/370)) passed on 2026-12-04; see [Retention and pruning](#retention-and-pruning-dep-8-ten-14). The real custodian/operator roles and the live DEP-12 gate, including confirming the production backup-age alert once backups are enabled at first-agency go-live (#8's implementation and rehearsal are complete), remain open. A live transfer-failure recovery was not rehearsed. Review and pin the production rclone release before enabling backups; production backup timers/configuration remain off until the first real agency is created. Retention and pruning are set up as [Retention and pruning](#retention-and-pruning-dep-8-ten-14) says: the host's only deletion capability is the binary-log key.
- **Capacity is a separate question.** The worker-count test in the [performance record](issue-67-performance.md#net-benchmark-and-worker-count-test-after-issues-73-to-75-2026-11-09) kept 3.1 to 3.3 of a 4-vCPU host's cores busy with three workers. I have not priced such a server against the DEP-4 planning budget (about USD 25 a month for server, off-host storage and monitoring together). Whether to fund more capacity or a spare is the owner's decision.

### Retention and pruning (DEP-8, TEN-14)

[#370](https://github.com/JustApu/CheckYourAmbulance/issues/370) Part 1, owner decisions of 2026-12-03 in that issue. Applies to the rclone (B2) store; the legacy SSH store is unchanged. Production backups stay off until first-agency go-live (#386).

**Rehearsed on B2 (2026-12-04, under `rehearsal-370/`, synthetic objects only).**
- **Pruning:** `cya-binlog-prune` ran against 25,002 seeded binary-log objects and deleted exactly the 1,500 due ones in 159 s, within the 1,200 s limit. It refused the 2 unrelated objects. A run stopped at its time limit deleted the oldest batches first, left no process or lock behind, and the next run finished the rest. Every database's 28-day restore chain stayed whole, and no hidden versions remained under `binlog/` ([prune rehearsal](https://github.com/JustApu/CheckYourAmbulance/issues/370#issuecomment-7401896769)). The rehearsal prefix was then hard-deleted.
- **DEP-9:** the per-agency restore was rehearsed while another agency kept writing. Agency A was restored consistent at the chosen instant, agency B was unchanged, and none of B's changes were replayed ([result](https://github.com/JustApu/CheckYourAmbulance/issues/370#issuecomment-7402474730)).

**Store layout.** `STORE` is one prefix inside the custodian's bucket, shared by every agency on the host: `rehearsal-370/` for the #370 rehearsal and `prod/` at go-live. Under it the scripts write:

| Prefix | What | Retention |
|---|---|---|
| `daily/` | every full backup, and before it an empty start marker (`<full name without .sql.gz.gpg>.start-<log>`) naming the binary log the full starts from | lifecycle rule: hide 31 days after upload, delete 1 day after hiding |
| `monthly/` | the first full backup of each UTC month, per database and source ID: the same file uploaded a second time. Its local marker (`/var/lib/cya-backup/<source id>/monthly/<database>`) is written only after that upload succeeds, so a failed monthly copy fails the night's run and the next night retries it | lifecycle rule: hide 366 days after upload, delete 1 day after hiding |
| `binlog/` | shipped binary logs | **no lifecycle rule**: `cya-binlog-prune` hard-deletes them |

Object names are as before. `cya-restore` lists the store recursively and matches file names, so it reads this layout unchanged, with its default listing. Never add a lifecycle rule to `binlog/`: a rule hides an object at least a day before deleting it, and a hidden object is invisible to the restore listing but still held, so it either breaks a restore or outlives TEN-14. Nothing a restore needs is ever hidden: a 28-day restore needs fulls at most 29 days 6 hours old.

**The three keys and their configs** (B2 application keys, all scoped to this bucket and prefix):

| Key | Capabilities, name prefix | Config file and where it lives | Remote type |
|---|---|---|---|
| Upload | `writeFiles`, `<prefix>/` | `rclone.conf` on the database host (`RCLONE_CONFIG`) | `s3`, as in the [B2 profile](#backup-and-point-in-time-recovery) |
| Binary-log delete | `listFiles`, `deleteFiles`, `<prefix>/binlog/` | `rclone-prune.conf` on the database host (`PRUNE_RCLONE_CONFIG`), root-owned `0600`; `cya-binlog-prune` refuses a config others can read | **`b2`** (native), so a delete is permanent |
| Restore | `listFiles`, `readFiles` (listing includes versions), `<prefix>/` | the custodian's restore host only, never the database host | `s3` or `b2` |

The prune key's remote has the same name as `STORE`'s (`backup`) and must be native B2, because through B2's S3 interface a delete only hides the object; `cya-binlog-prune` refuses any other type. The key needs no `readFiles`: each delete batch lists `binlog/` and deletes the listed objects by their file IDs. Looking objects up by name instead (rclone's `--no-traverse`) reads each one with a request that needs `readFiles` (the same in rclone 1.60.1 and 1.76.0), so the script does not use it. Its basic shape:

```ini
[backup]
type = b2
account = <B2 key ID>
key = <B2 application key>
hard_delete = true
```

**Units.**

| Unit | Host | Schedule | What it does |
|---|---|---|---|
| `cya-binlog-prune` | database | hourly, `AccuracySec=1min`, `Persistent=true`; oneshot, `TimeoutStartSec=20min` | lists `binlog/` to find what is due, then hard-deletes every log whose ship stamp is 29 days 12 hours old or more, oldest first in batches of 100, each batch walking `binlog/` again (at about 25,000 objects with 1,500 due: 16 walks, about 400 list calls; the full-size run is not yet timed on B2 against the 20-minute timeout, which the #370 B2 rehearsal does); never touches names it cannot parse (it keeps them and fails); logs only counts and elapsed time |
| `cya-backup-retention-check-host` | database | hourly | read-only: fails on `binlog_format` other than `ROW`, `binlog_expire_logs_seconds` other than 2548800, `max_binlog_size` over 1 GiB, a closed host log last written 29 days 15 hours ago or more, a missing `binlog-from` in the shipping state, a closed log from `binlog-from` on that `shipped` does not record 10 minutes after it closed (with the 5 minutes of writes a log holds, DEP-6's 15-minute RPO), more than 50 agencies not CLOSED, or more than 2 × (289 + N) + 50 logs or 50 GiB written in 24 hours (N from the routing table) |
| `cya-backup-retention-check` | custodian's restore host, which must be always on | hourly | read-only, with the restore key: fails on a `binlog/` object 29 days 15 hours old or more, any hidden version under `binlog/`, `binlog/` objects of a source with no full backup in the store, for each daily full a restore in the last 28 days may start from, a missing start marker, its start log not in the store or a broken log chain from it, a newest log (of the newest daily full's source) shipped more than 15 minutes ago (DEP-6's RPO), more than 30 hours between daily fulls or since the newest, fewer than 30 dailies once 31 days old, a missing monthly in the last 12 months, no complete backup cycle record or the newest more than 30 hours old, more than 728 logs shipped in 24 hours, or any unknown object (listed, never deleted). A log stored twice, by an upload retried after its success was lost, is counted (`duplicates=`), not failed: both copies are complete and restore uses one. Configuration: `/etc/check-your-ambulance/backup/retention-check.conf` with `STORE=`, `RCLONE_CONFIG=` (the restore config) and `DATABASES=` (the databases always expected, the routing database at least). The databases checked are those plus the newest complete cycle record's, so an agency database stays expected while its backups keep failing; a cycle whose completion count does not match its records is reported (`incomplete_cycles=`), never trusted. Fulls of a database outside that set, such as a dropped agency's, are counted (`other_database_objects=`), not failed |

The database host's units are in `monitor.json.example`'s `jobs` and `stale_after`, so a failed, timed-out or stopped run alerts ([issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8)). Watch the restore host's check the same way from its own monitor. The check splits in two because the database host holds no key that can read the store (DEP-7), and only the database host can see its own logs and routing table.

**Timing.** A log's ship stamp is taken after it closed, so it is later than all its data.
- A 28-day restore needs logs at most 29 days 6 hours old when nightly fulls are 24 hours apart (plus the 6-hour full-backup limit). Prune age 29 days 12 hours: a 6-hour margin. A late full shrinks the margin by its delay; at the 30-hour gap the check allows, there is none, and the chain check fails along with the gap alert.
- **A missing monthly copy.** If a month's monthly copy never uploaded (its last full backup failed the copy), the store check fails `no monthly full` for 12 months. Before that month's dailies are 31 days old, the custodian copies one of them to `monthly/` under the same name, with the custodian's own key.
- Binary logs keep shipping every 5 minutes while a full backup runs (DEP-6's 15-minute RPO). Full backups run one at a time, under their own lock. `cya-backup-full` holds the shipping lock only to start its log; after the cycle's last upload, `cya-backup-full --advance` takes it to move `binlog-from` once, which never moves backwards or past a log not yet shipped. A full that takes more than 6 hours from taking the lock to its stamp fails without uploading. When it moves `binlog-from`, it also drops the local `shipped` ledger's entries for logs before it (written to a new file, synced and renamed, so a crash leaves the old or the new ledger), so the ledger holds about a day's logs; each shipping run reads it once.
- A log is gone by 29 days 13 hours 21 minutes (the next run starts within 61 minutes and finishes within 20), or by 29 days 14 hours 42 minutes if that run times out.
- The retention checks fail at 29 days 15 hours. TEN-14's limit is 30 days.

**Operator deadline.** A failed or timed-out prune run alerts at once, and the retention check fails at 29 days 15 hours. Either way, **logs must be deleted before they are 30 days old**, about 8 hours after the check first fails. Find the cause (the unit's journal holds counts only), then run the prune by hand on the database host, first as a dry run:

```sh
cya-binlog-prune --dry-run
cya-binlog-prune
```

A run is safe to repeat, and a run that stops early leaves only the youngest of the logs that were due. If the prune cannot run (the key or the store is unavailable), the custodian deletes the due `binlog/` objects with the native B2 tools, permanently (all versions), before the deadline, and records it. A host log past its deadline is purged with `PURGE BINARY LOGS BEFORE NOW() - INTERVAL 29 DAY`.

**Capacity.** The prune job was sized for at most **50 agencies** that are not CLOSED (synthetic included) and **50 GiB of binary log a day**: 2 × (289 + 50) + 50 = 728 logs a day, about 22,000 retained. Provisioning refuses the 51st agency ([Provisioning an agency](#provisioning-an-agency-spec-900-ten-10-issue-364)), and the retention checks fail within the hour if either limit is passed. Raising either limit needs a new prune rehearsal at the new ceiling, then a reviewed change to `cya.routing.capacity` (and the copy in `cya-backup-retention-check`, which a test keeps equal).

## Rocky Linux 9 host profile (rehearsed 2026-11-02)

> **Not a supported app-host profile until re-rehearsed on MariaDB 11.8 (SPEC amendment 8.8.0,
> [issue #352](https://github.com/JustApu/CheckYourAmbulance/issues/352)).** This profile was
> rehearsed with MariaDB 10.11, which is no longer supported. Rocky Linux 9 AppStream now offers a
> `mariadb:11.8` module stream, and Rocky Linux 10 AppStream offers a `mariadb11.8-server` package;
> neither has been rehearsed. Keep the steps below as the record of the 10.11 rehearsal; adapt and
> rehearse them on 11.8 before using Rocky for the application.

Verified on a throwaway Rocky Linux 9.8 (x86_64) host with SELinux enforcing, using
synthetic data and release `036d45c`. The installed files are in
[`deploy/rocky9/`](../deploy/rocky9/); replace `__HOST__` with the public host name and
`__ORG_ID__` with the organization id. Run as root (or with sudo) unless stated. Packages come from Rocky's repositories except Certbot and fail2ban (EPEL).

1. **Packages.** MariaDB 10.11 and nginx 1.26 are AppStream module streams. Python 3.12
   comes from AppStream with vendor security updates; Django 6.1 and the project support
   3.12 or later (CI uses 3.13, which Rocky 9 ships only in EPEL).

   ```sh
   dnf module enable -y mariadb:10.11 nginx:1.26
   dnf install -y epel-release
   dnf install -y mariadb-server nginx python3.12 python3.12-devel python3.12-pip gcc \
       mariadb-connector-c-devel pkgconf-pkg-config policycoreutils-python-utils tar certbot \
       fail2ban fail2ban-firewalld fail2ban-systemd
   ```

2. **SSH, firewall and logs.** Ensure each administrator has a working key and a
   separate recovery-console path before changing SSH. Create
   `/etc/ssh/sshd_config.d/00-cya-hardening.conf` with `PubkeyAuthentication yes`,
   `PermitRootLogin no`,
   `PasswordAuthentication no` and `KbdInteractiveAuthentication no`; validate with
   `sshd -t`, inspect the effective values with `sshd -T`, reload `sshd`, then verify a
   fresh key login and a refused password login. Keep a second session open until both
   checks pass. Create `/etc/fail2ban/jail.d/00-cya-sshd.local` with:

   ```ini
   [sshd]
   enabled = true
   banaction = firewallcmd-rich-rules
   ```

   Enable and start the service with `systemctl enable --now fail2ban`; verify the SSH
   jail with `fail2ban-client status sshd`. Keep the firewalld-provided rich-rule action
   active so repeated SSH authentication failures are blocked. Source-IP, VPN or bastion
   restrictions are optional under DEP-10 and should be reconsidered periodically; they
   are not a release blocker. Confirm the public interface uses the expected public zone
   with `firewall-cmd --get-active-zones`. Remove `cockpit` and `dhcpv6-client` from that
   zone. Keep `ssh` and `https`, and keep `http` only for ACME HTTP-01 (DEP-10; remove it
   when using DNS-01): `firewall-cmd --permanent --remove-service=cockpit;
   firewall-cmd --permanent --remove-service=dhcpv6-client; firewall-cmd --reload`.
   Confirm `firewall-cmd --list-all` shows only intended inbound services. If the provider
   requires DHCPv6 client traffic, replace the broad service with a provider-specific rule
   restricted to the DHCPv6 server and verify it; do not leave the service broadly exposed.
   Make the
   journal persistent (Rocky keeps it in memory by default):
   `install -d -m 2755 -g systemd-journal /var/log/journal; systemctl restart systemd-journald`.
   Then apply the [mail-host log retention](#mail-host-log-retention-issue-339) steps: this host
   runs Postfix for operations alerts and the default relay.
3. **Service identity and release.** `useradd --system --no-create-home --home-dir /srv/cya --shell /sbin/nologin cya`.
   Unpack the reviewed release (`git archive`) into a root-owned
   `/srv/cya/releases/<sha>/`, create `local/venv` with `python3.12 -m venv`, run
   `local/venv/bin/pip install --require-hashes -r requirements/base.txt`, and point
   `/srv/cya/current` at it. SELinux labels `/srv` as `var_t`, which services may not
   execute; label the virtual environments' `bin/` directories as programs, otherwise
   systemd fails with `203/EXEC` and no audit message (SELinux does not audit `access()` checks):

   ```sh
   semanage fcontext -a -t bin_t '/srv/cya/releases/[^/]+/local/venv/bin(/.*)?'
   restorecon -R /srv/cya/releases
   ```

4. **MariaDB.** Install `mariadb-cya.cnf` as `/etc/my.cnf.d/cya.cnf` (loopback bind,
   binary logging, `log_bin_trust_function_creators=1`), then `systemctl enable --now mariadb`
   and run the read-only check in [Database setup and migrations](#database-setup-and-migrations).
   The DBA channel is `sudo mariadb` (root over the local socket). Remove anonymous
   accounts and the `test` database; create the `cya` database with the character set and
   collation in [Database setup and migrations](#database-setup-and-migrations), `cya_owner@127.0.0.1`
   with `ALL PRIVILEGES ON cya.*` only, and `cya_app@127.0.0.1` with no grants. Generate
   passwords and the Django secret key on the host and pass the SQL on standard input,
   never as command arguments (sudo logs full command lines).

5. **Secrets.** `/etc/check-your-ambulance/` (root, `0700`) holds `owner.env`,
   `runtime.env` and `dba.env` (root, `0600`) in systemd `EnvironmentFile=` syntax. `dba.env`
   is `owner.env` with `CYA_DB_USER=root`, `CYA_DB_HOST=localhost` and a placeholder
   password, because MariaDB's root authenticates over the socket as OS root; it is used
   only for grant installation.

6. **Management commands.** Install `cya-manage` as `/usr/local/sbin/cya-manage` (root,
   `0750`) and call it by full path (Rocky's sudo `secure_path` omits `/usr/local/sbin`).
   It starts `manage.py` as a detached transient oneshot unit (`systemd-run --no-block`)
   with the chosen environment file, as `cya` (or root for `dba`), from the read-only
   release, with a 15-minute start timeout; it then follows that unit's journal and exits
   with the command's status. Nothing is attached to the unit's input or output, so a
   dropped SSH session ends only the follower: in the rehearsal an earlier attached
   `systemd-run --wait --pipe` cut off by an SSH timeout stalled new logins until a reboot,
   while this runner, killed mid-command, let the command finish with logins unaffected.
   The unit keeps its result until the runner reads it and then stops and resets the unit.
   If the runner is interrupted (Ctrl+C or a dropped session), it stops its journal follower
   and starts a detached helper unit, `<unit>-cleanup`, that waits for the command to end,
   logs its result (`journalctl -u <unit>-cleanup`) and then stops and resets the unit.
   There is no interactive input; use `sudo mariadb` for a SQL shell.

   ```sh
   /usr/local/sbin/cya-manage owner migrate --database routing --noinput
   /usr/local/sbin/cya-manage owner migrate_agencies
   /usr/local/sbin/cya-manage owner verify_audit_schema
   /usr/local/sbin/cya-manage owner for_agencies --all-agencies --include-suspended -- verify_audit_schema
   /usr/local/sbin/cya-manage dba audit_runtime_grants --routing --user cya_app --host 127.0.0.1 --dry-run
   /usr/local/sbin/cya-manage dba audit_runtime_grants --routing --user cya_app --host 127.0.0.1
   /usr/local/sbin/cya-manage runtime verify_audit_runtime
   /usr/local/sbin/cya-manage runtime for_agencies --all-agencies -- verify_audit_runtime
   /usr/local/sbin/cya-manage owner create_organization --name '<name>' --time-zone '<zone>' --dry-run
   ```

7. **Application service.** Install `cya.service` (the launch command in
   [Proxy and application service](#proxy-and-application-service), as `cya`, with the
   runtime file, bounded restarts and memory, and systemd sandboxing). `/run/cya` is its
   runtime directory (`0750`, `cya:cya`); add nginx to group `cya` (`usermod -aG cya nginx`)
   so only the proxy can reach the socket. SELinux needs the directory labelled for the web
   server and one rule letting nginx connect to a socket owned by a systemd service:

   ```sh
   semanage fcontext -a -t httpd_var_run_t '/var/run/cya(/.*)?'   # /run is an alias of /var/run
   checkmodule -M -m -o cya_nginx_socket.mod cya_nginx_socket.te
   semodule_package -o cya_nginx_socket.pp -m cya_nginx_socket.mod
   semodule -i cya_nginx_socket.pp
   systemctl enable --now cya
   ```

   The module allows `httpd_t` to connect to Unix sockets of any `unconfined_service_t`
   service; the directory permissions and label are what confine it to this socket. A
   dedicated SELinux domain for the application would be narrower and is not built.

8. **nginx and certificate.** Replace `/etc/nginx/nginx.conf` with `nginx.conf` (keep the
   stock file): it logs paths without query strings and, on port 80, serves only
   `/.well-known/acme-challenge/` from `/var/lib/cya-acme` (label `httpd_sys_content_t`)
   and redirects everything else to `https://__HOST__`. Rehearse with Let's Encrypt
   staging, then issue the real certificate with a reload hook and check renewal:

   ```sh
   certbot certonly --staging --webroot -w /var/lib/cya-acme -d __HOST__ -m '<operator email>' --agree-tos --cert-name cya-staging
   certbot delete --cert-name cya-staging
   certbot certonly --webroot -w /var/lib/cya-acme -d __HOST__ -m '<operator email>' --agree-tos --cert-name cya --deploy-hook 'systemctl reload nginx'
   systemctl enable --now certbot-renew.timer
   certbot renew --dry-run --cert-name cya
   ```

   Then install `nginx-cya.conf` as `/etc/nginx/conf.d/cya.conf` and
   `cya_proxy_headers.conf` in `/etc/nginx/`, and add `CYA_TRUST_PROXY_SSL_HEADER=1`,
   `CYA_SSL_REDIRECT=1` and `CYA_HSTS_SECONDS=300` to the environment files. Run
   `nginx -t` before `systemctl reload nginx`, then restart `cya`. Unknown TLS host names
   get no handshake (`ssl_reject_handshake`). The shared
   headers are an include because a location-level `proxy_set_header` replaces every
   inherited one. `/auth/` logs errors at `crit` only, because nginx error lines carry
   the request line, including callback codes.

   The site configuration keeps the request limit at 1m except for the exact photo-upload
   route, where 20m allows a 20,000,000-byte image plus multipart framing. The application
   enforces its 20,064,000-byte request and 20,000,000-byte file limits.

9. **Recurring jobs.** Install the `cya-obligations` and `cya-sessions` service and timer
   units (the obligations unit names the organization) and `systemctl enable --now` both
   timers. A oneshot service never runs twice at once, so a late timer does not overlap.

   The notification jobs are six more pairs, installed the same way. Each runs as `cya`
   with `runtime.env` and the unit's sandboxing; the maintenance alert pass has a 30-minute
   start timeout and the other notification passes use 5 minutes. A failed run is in the
   journal and the next tick runs again.

   | Unit | Runs | Every |
   |---|---|---|
   | `cya-notify-overdue` | `notify_overdue --limit 50` | 5 minutes |
   | `cya-notify-check-due` | `notify_check_due --limit 50`; skipped while the release lacks the command | 5 minutes |
   | `cya-notify-expiration-warnings` | `notify_expiration_warnings --limit 50`; skipped while the release lacks the command | hour |
   | `cya-notify-delivery` | `deliver_notifications --limit 50` | minute |
   | `cya-notify-maintenance-alerts` | `notify_maintenance_due_alerts`; skipped for agencies without either maintenance module and checks each subscribed scope separately | daily |
   | `cya-notify-inventory-digests` | `send_inventory_digests --limit 50`; shared across installed modules | hour |

   ```sh
   install -m 0644 cya-notify-*.service cya-notify-*.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start cya-notify-overdue.service cya-notify-check-due.service cya-notify-expiration-warnings.service cya-notify-maintenance-alerts.service cya-notify-inventory-digests.service   # one pass each now
   systemctl status cya-notify-overdue.service cya-notify-check-due.service cya-notify-expiration-warnings.service cya-notify-maintenance-alerts.service cya-notify-inventory-digests.service
   systemctl enable --now cya-notify-overdue.timer cya-notify-check-due.timer cya-notify-expiration-warnings.timer cya-notify-maintenance-alerts.timer cya-notify-inventory-digests.timer
   ```

   The kit and cabinet audit job (issue #608) is one more pair, installed the same way, with a
   10-minute start timeout; it is skipped while the release lacks the command:

   ```sh
   install -m 0644 cya-kit-audits.service cya-kit-audits.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start cya-kit-audits.service   # one pass now
   systemctl status cya-kit-audits.service
   systemctl enable --now cya-kit-audits.timer
   ```

   An agency relay, when configured, takes precedence. A relay-less agency uses the app host's
   default sending-only MTA only when `CYA_MAIL_DEFAULT_FROM` is configured; otherwise its email
   stays queued and the job reports that no sender is configured. **This Rocky profile does not
   install or verify an MTA. Keep `CYA_MAIL_DEFAULT_FROM` empty here; relay-less agency email stays
   queued until the MTA procedure has been adapted and rehearsed for Rocky.** Install and verify
   the MTA before setting the default sender or enabling delivery for relay-less agencies. Use the
   read-only dry run below to review the pending queue and decide with the owner whether to deliver
   its oldest messages. Run one pass by hand, read its counts and enable the timer:

   ```sh
   /usr/local/sbin/cya-manage runtime deliver_notifications --dry-run
   systemctl start cya-notify-delivery.service
   journalctl -u cya-notify-delivery.service -n 20 --no-pager   # sent=… errors=0 collisions=0
   systemctl enable --now cya-notify-delivery.timer
   ```

   The routing audit delivery (`cya-routing-audit`, every minute, `deliver_routing_audit
   --limit 200`; see [Scheduled application jobs](#scheduled-application-jobs)) is one more pair, installed
   the same way. Read one pass's counts before enabling its timer:

   ```sh
   install -m 0644 cya-routing-audit.service cya-routing-audit.timer /etc/systemd/system/
   systemctl daemon-reload
   /usr/local/sbin/cya-manage runtime deliver_routing_audit --dry-run
   systemctl start cya-routing-audit.service
   journalctl -u cya-routing-audit.service -n 20 --no-pager   # delivered=… mismatched=0
   systemctl enable --now cya-routing-audit.timer
   ```

   The troubleshooting expiry job (`cya-troubleshooting`, every 5 minutes,
   `close_troubleshooting_access`; see [Scheduled application jobs](#scheduled-application-jobs))
   is installed the same way:

   ```sh
   install -m 0644 cya-troubleshooting.service cya-troubleshooting.timer /etc/systemd/system/
   systemctl daemon-reload
   /usr/local/sbin/cya-manage runtime close_troubleshooting_access --dry-run
   systemctl start cya-troubleshooting.service
   journalctl -u cya-troubleshooting.service -n 20 --no-pager   # closed=… already_ended=…
   systemctl enable --now cya-troubleshooting.timer
   ```

   Before accepting photo uploads, install and configure the ClamAV daemon with current signatures
   and a local Unix socket reachable by `cya` (do not expose the scanner on a public TCP port). Set
   `CYA_CLAMD_SOCKET` in `/etc/check-your-ambulance/runtime.env` to that socket path; it defaults to
   empty, which refuses every upload. The application, agency jobs and routing jobs read this
   environment file. Restart the relevant services after changing it.

   clamd creates its socket before it has finished loading signatures (about 30 seconds on the
   4-vCPU go-live host), and a scan sent meanwhile waits and can time out. After installing or
   restarting clamd, wait until a scan of clean data returns `stream: OK` (allow a few minutes)
   before any scanner check or upload. On the Ubuntu test host the daemon would not start until
   `/run/clamav` existed; a drop-in for `clamav-daemon.service` with
   `ExecStartPre=-/bin/mkdir -p /run/clamav` and `ExecStartPre=/bin/chown clamav /run/clamav`
   creates it at each start.

   Configure the photo paths and archive in the same `runtime.env`: `CYA_PHOTO_DECODE_SOCKET`
   defaults to `/run/cya-photo-decode.sock`; `CYA_PHOTO_STORE_ROOT` defaults to
   `/var/lib/cya/photo-store`; `CYA_PHOTO_PURGE_SPOOL_ROOT` defaults to
   `/var/lib/cya/photo-purge-spool`; `CYA_PHOTO_RESTORE_STATE_ROOT` defaults to
   `/var/lib/cya/photo-restore-state`; `CYA_PHOTO_ARCHIVE_REMOTE`
   must be the rclone remote and bucket/prefix (for example `photos:bucket/prefix`);
   `CYA_PHOTO_ARCHIVE_CONFIG` defaults to `/etc/check-your-ambulance/photos/rclone.conf`; and
   `CYA_PHOTO_RCLONE_BINARY` defaults to `/usr/bin/rclone`. Install rclone at the configured path.
   The photo keys are native B2 keys restricted to the archive prefix, so they need **rclone 1.73.0
   or later**, as the backup prune key does (backup step 1): Ubuntu's package at `/usr/bin/rclone`
   (1.60.1) signs in with an API version on which B2 refuses such a key. Where rclone 1.73.0 or
   later is installed as `/usr/local/bin/rclone`, set `CYA_PHOTO_RCLONE_BINARY=/usr/local/bin/rclone`;
   the default would otherwise run the older package.
   Keep these path defaults: systemd sandbox rules are pinned to them; changing a path requires
   matching updates to the relevant application, job or socket units and renewed sandbox checks.
   Create the private store, purge-spool and restore-state directories for the `cya` service
   account with mode `0700`. The restore job keeps only its page cursor in the restore-state
   directory. It cannot write the purge spool, whose records drive server-copy deletion
   ([issue #558](https://github.com/JustApu/CheckYourAmbulance/issues/558)).

   ```sh
   install -d -o cya -g cya -m 0700 /var/lib/cya/photo-store /var/lib/cya/photo-purge-spool \
     /var/lib/cya/photo-restore-state
   ```

   The archive config must be readable by the archive job and its credential must
   support immutable upload and read-back but no deletion. Keep archive-delete credentials separate
   as described below; never put credential contents in `runtime.env`.

   Check each photo key's scope before use. Outside its prefix, a prefix-restricted B2 key gets an
   **empty listing, not an error**, so the test is that the bucket root and another prefix (such
   as the backups') list nothing, while the archive prefix lists without error. Run it as root,
   before the folder permissions below, after setting the three variables from
   `CYA_PHOTO_ARCHIVE_REMOTE` (`photos:<bucket>/<prefix>`) and the backups' prefix:

   ```sh
   BUCKET=example-bucket          # the bucket in CYA_PHOTO_ARCHIVE_REMOTE
   ARCHIVE_PREFIX=photos          # the archive prefix, without a trailing slash
   BACKUP_PREFIX=example-backups  # the backups' prefix
   for conf in rclone.conf archive-delete.conf; do
     rc() { /usr/local/bin/rclone --config "/etc/check-your-ambulance/photos/$conf" "$@"; }
     rc lsf --max-depth 1 "photos:$BUCKET/$ARCHIVE_PREFIX" >/dev/null &&
       echo "$conf lists the archive prefix"
     test -z "$(rc lsf --max-depth 1 "photos:$BUCKET" | grep -vx "$ARCHIVE_PREFIX/")" &&
       echo "$conf sees nothing at the root"
     test -z "$(rc lsf --max-depth 1 "photos:$BUCKET/$BACKUP_PREFIX")" &&
       echo "$conf sees nothing under the backups"
   done
   ```

   B2 lets a key with `writeFiles` **hide** a file (a delete with it succeeds and adds a hide
   marker), but only `deleteFiles` removes a version, so the archive key cannot destroy an archived
   copy: the hidden version stays until an operator removes it with the delete key. When testing the
   archive key's refusal on a synthetic object, check with the delete key's
   `--b2-versions lsf` that the original version is still there, not that the delete failed.

   The archive and restore jobs run as `cya`, so every folder on the path to the archive config
   must let `cya` through. `/etc/check-your-ambulance` is otherwise root-only (0700), and then `cya`
   cannot open `photos/rclone.conf` whatever its own mode: rclone fails with "permission denied"
   ([issue #554](https://github.com/JustApu/CheckYourAmbulance/issues/554)). Set the folder to
   `0710 root:cya`, so `cya` may pass through but cannot list it. Every other file there stays
   `0600 root`, so `cya` can still read nothing else. Give `photos/` mode `0750 root:cya` and the
   archive config `0640 root:cya`. The delete-only config in the same folder stays `0600 root`, so
   `cya` can see its name but not read it. Then check as `cya`:

   ```sh
   chgrp cya /etc/check-your-ambulance
   chmod 0710 /etc/check-your-ambulance
   install -d -o root -g cya -m 0750 /etc/check-your-ambulance/photos
   chown root:cya /etc/check-your-ambulance/photos/rclone.conf
   chmod 0640 /etc/check-your-ambulance/photos/rclone.conf
   find /etc/check-your-ambulance -maxdepth 1 -type f ! -perm 0600   # review any file listed
   setpriv --reuid=cya --regid=cya --init-groups -- \
     test -r /etc/check-your-ambulance/photos/rclone.conf && echo "cya can read the archive config"
   test -f /etc/check-your-ambulance/runtime.env &&   # as root: the file exists, so a refusal below means something
     ! setpriv --reuid=cya --regid=cya --init-groups -- \
       test -r /etc/check-your-ambulance/runtime.env && echo "runtime.env stays root-only"
   ``` Do not accept photo uploads
   until the scanner and decoder rehearsals pass, a synthetic archive upload and read-back succeeds,
   and the archive timer is running; otherwise new images could remain only on the application host.

   During the controlled release cutover, install the updated application unit so the upload
   process can write its private server copy despite `ProtectSystem=strict`. Both Rocky and Ubuntu
   use `deploy/rocky9/cya.service`:

   ```sh
   install -m 0644 /srv/cya/current/deploy/rocky9/cya.service /etc/systemd/system/cya.service
   systemctl daemon-reload
   systemctl restart cya
   systemctl show cya -p ProtectSystem -p ReadWritePaths
   ```

   The owner accepted the GPLv2 pillow-heif wheel for in-house server use on condition that only
   the standalone decoder imports it. Do not distribute the service externally without a fresh
   license review. The decoder socket is not enabled until the import-boundary check and the host's
   confinement rehearsal (including `systemd-analyze security` and negative access probes) pass.
   Then install both units and enable the socket:

   ```sh
   install -m 0644 cya-photo-decode.socket 'cya-photo-decode@.service' /etc/systemd/system/
   systemctl daemon-reload
   systemd-analyze security cya-photo-decode@.service
   systemctl enable --now cya-photo-decode.socket
   systemctl status cya-photo-decode.socket
   ```

   The photo archive job (`cya-photo-archive`, every 5 minutes) is not enabled until its photo
   archive remote and dedicated non-delete credential have been configured, the photo codec's
   decoder import-boundary check passes, and synthetic transfer/read-back has passed. Then install its
   service and timer, reload systemd, run one bounded pass and check its counts and service status:

   ```sh
   install -m 0644 cya-photo-archive.service cya-photo-archive.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start cya-photo-archive.service
   journalctl -u cya-photo-archive.service -n 20 --no-pager
   systemctl status cya-photo-archive.service
   systemctl enable --now cya-photo-archive.timer
   ```

   Install the photo cleanup sweep as a separate service/timer. It requires write access only to
   the private photo-store directory; removed orphan and purged-file counts make the pass fail
   after cleanup so the alert includes the counts and the next pass continues with remaining files.

   ```sh
   install -m 0644 cya-photo-orphan-sweep.service cya-photo-orphan-sweep.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start cya-photo-orphan-sweep.service
   journalctl -u cya-photo-orphan-sweep.service -n 20 --no-pager
   systemctl status cya-photo-orphan-sweep.service
   systemctl enable --now cya-photo-orphan-sweep.timer
   ```

   The server-copy retention job also runs per agency every 15 minutes. It requires a verified
   archive copy and removes only the local file after the 30-day closed interval; an image read
   after this step falls back to the archive. The restore job reinstates files for active (reopened)
   deficiencies every 5 minutes:

   ```sh
   install -m 0644 cya-photo-retention.service cya-photo-retention.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start cya-photo-retention.service
   journalctl -u cya-photo-retention.service -n 20 --no-pager
   systemctl status cya-photo-retention.service
   systemctl enable --now cya-photo-retention.timer
   ```

   ```sh
   install -m 0644 cya-photo-restore.service cya-photo-restore.timer /etc/systemd/system/
   systemctl daemon-reload
   systemctl start cya-photo-restore.service
   journalctl -u cya-photo-restore.service -n 20 --no-pager
   systemctl status cya-photo-restore.service
   systemctl enable --now cya-photo-restore.timer
   ```

   On a test host without B2, an rclone `alias` remote pointing at a local folder can stand in
   for the archive. Both `cya-photo-archive.service` and `cya-photo-restore.service` run under
   `ProtectSystem=strict`, so each needs a drop-in with `ReadWritePaths=<that folder>`; with the
   drop-in on the archive job only, the restore pass fails. The stand-in cannot test key scope,
   the hide behaviour or version deletion, and must never be copied to the go-live host.

   Photo archive deletion is an explicit operator action. The application runtime credential has
   no delete permission and cannot read the separate delete-only rclone config. The `photos`
   remote must use native B2 in the delete config; an S3-compatible remote is not supported by
   this verifier. The command deletes the current object, then deletes each remaining B2 version
   of that exact object by its version name (which also removes a copy the archive key hid), and
   checks that neither the object nor any version remains before recording the receipt. It does
   not rely on `hard_delete` or `rclone cleanup`, which does nothing for a single file on B2. An
   authorized operator creates `/etc/check-your-ambulance/photo-archive-delete.env` (root-owned,
   mode 0600) containing
   `CYA_PHOTO_ARCHIVE_DELETE_CONFIG=/etc/check-your-ambulance/photos/archive-delete.conf` and the
   same `CYA_PHOTO_ARCHIVE_REMOTE` and `CYA_PHOTO_RCLONE_BINARY` values as `runtime.env`. The
   command reads `dba.env` and this file, not `runtime.env`, so without them it has no archive
   remote and runs the default `/usr/bin/rclone`. The
   rclone config itself is root-owned, mode 0600, and has the archive delete permission.
   Before proceeding, verify as root that the file exists with its required owner and mode, then
   check as `cya` that it can traverse to and see the file but cannot read it:

   ```sh
   test -f /etc/check-your-ambulance/photos/archive-delete.conf && \
     test "$(stat -c '%U:%G:%a' /etc/check-your-ambulance/photos/archive-delete.conf)" = root:root:600 && \
     setpriv --reuid=cya --regid=cya --init-groups -- \
       test -e /etc/check-your-ambulance/photos/archive-delete.conf && \
     ! setpriv --reuid=cya --regid=cya --init-groups -- \
       test -r /etc/check-your-ambulance/photos/archive-delete.conf && \
     echo "cya can see but cannot read archive-delete.conf"
   ```

   Use the runtime role to obtain pending purge IDs. This command prints every pending ID and
   exits nonzero when any is older than 15 minutes; the five-minute report timer is included
   in the monitoring job list. Before every archive write, the agency job records a durable upload
   intent. If purge wins or the job stops before recording completion, the next run creates a
   routing audit marker; the report lists that purge again when the marker is newer than the earlier
   deletion receipt, until the operator rechecks and deletes the object (or verifies it absent) below:

   ```sh
   /usr/local/sbin/cya-manage runtime list_pending_deficiency_photo_archive_deletions --max-age-minutes 15
   ```

   Supply a fresh operation UUID and the routing purge marker id from the operator report. The
   agency archive job also reports `late_archive_cleanup` when an upload was intended before a purge
   and its outcome is not yet confirmed. Use that `purge_id` here as well. If a deletion receipt already
   exists, the command rechecks the object; it deletes and separately audits any late reappearance.

   ```sh
   sudo systemd-run --wait --collect --uid=root --working-directory=/srv/cya/current \
     -p EnvironmentFile=/etc/check-your-ambulance/dba.env \
     -p EnvironmentFile=/etc/check-your-ambulance/photo-archive-delete.env \
     /srv/cya/current/local/venv/bin/python manage.py delete_deficiency_photo_archive_copy \
     --purge-id <routing-photo-purge-id> --operation-id "$(uuidgen | tr '[:upper:]' '[:lower:]')" \
     --operator-label "<operator identity and ticket>"
   ```

   The marker's file kind names the object: `.jpg` for a photo, `.pdf` for a document (issue #617). The routing action follows the owner:
   `DEFICIENCY_PHOTO_ARCHIVE_DELETE` for a deficiency photo, `PROPERTY_INCIDENT_FILE_ARCHIVE_DELETE`
   for an incident file and `MAINTENANCE_FILE_ARCHIVE_DELETE` for a maintenance file (issue #809),
   each with `_RETRY` for a recheck. The snapshot of either file also names its owner kind, file id
   and file kind.

   The command deletes one deterministic archive object, verifies that it is absent, then records
   an append-only routing audit event and deletion receipt. A replay after deletion is safe; an
   unknown archive status or failed verification records no new deletion receipt and exits nonzero.

   The purge handoff uses four independent jobs: agency export, routing recording, agency
   acknowledgment, and agency server-copy cleanup. Keep the local spool private and writable by
   the `cya` service account. Do not enable these timers until the purge replay/migration checks
   and the host rehearsal pass. Install the jobs, run each once in order, inspect counts and logs,
   then enable the timers:

   ```sh
   install -m 0644 cya-photo-purge-export.service cya-photo-purge-export.timer \
     cya-photo-purge-record.service cya-photo-purge-record.timer \
     cya-photo-purge-ack.service cya-photo-purge-ack.timer \
     cya-photo-purge-cleanup.service cya-photo-purge-cleanup.timer /etc/systemd/system/
   install -m 0644 cya-photo-archive-deletion-report.service cya-photo-archive-deletion-report.timer /etc/systemd/system/
   install -d -o cya -g cya -m 0700 /var/lib/cya/photo-purge-spool
   systemctl daemon-reload
   systemctl start cya-photo-purge-export.service
   systemctl start cya-photo-purge-record.service
   systemctl start cya-photo-purge-ack.service
   systemctl start cya-photo-purge-cleanup.service
   systemctl start cya-photo-archive-deletion-report.service
   journalctl -u 'cya-photo-purge-*.service' -n 30 --no-pager
   systemctl enable --now cya-photo-purge-export.timer cya-photo-purge-record.timer \
     cya-photo-purge-ack.timer cya-photo-purge-cleanup.timer
   systemctl enable --now cya-photo-archive-deletion-report.timer
   ```

   The contact-ticket retention job (`cya-contact-retention`, daily, `contact_ticket_retention`;
   see [Scheduled application jobs](#scheduled-application-jobs)) is installed the same way:

   ```sh
   install -m 0644 cya-contact-retention.service cya-contact-retention.timer /etc/systemd/system/
   systemctl daemon-reload
   /usr/local/sbin/cya-manage runtime contact_ticket_retention --dry-run
   systemctl start cya-contact-retention.service
   journalctl -u cya-contact-retention.service -n 20 --no-pager   # removed=…
   systemctl enable --now cya-contact-retention.timer
   ```

   Check with `systemctl list-timers 'cya-*'`. Add the services installed above to the `jobs` in
   `monitor.json` (the example lists them) so a failed run alerts. To pause one, use
   `systemctl disable --now <name>.timer`.

10. **Teardown.** Remove any temporary passwordless sudo rule and test credentials, and
    destroy the throwaway host and its certificate when the rehearsal is recorded.

## Ubuntu 26.04 host profile (rehearsed 2026-11-03 and, on a rebuilt host, 2026-11-09)

Verified on a throwaway Ubuntu 26.04.1 LTS (x86_64) host with AppArmor enabled, using
synthetic data and release `05cb656`. It follows the [Rocky Linux 9 host profile](#rocky-linux-9-host-profile-rehearsed-2026-11-02)
step by step and reuses its files from [`deploy/rocky9/`](../deploy/rocky9/), except
[`deploy/ubuntu2604/nginx.conf`](../deploy/ubuntu2604/nginx.conf). Every package comes from
Ubuntu's own repositories. Only the differences are listed here. The profile was repeated on a
freshly reinstalled image on 2026-11-09 ([evidence](#ubuntu-2604-rebuilt-host-rehearsal-evidence-2026-11-09-utc)); the
notes marked *2026-11-09* come from that run.

**MariaDB version.** Ubuntu 26.04 ships MariaDB 11.8. This profile was first rehearsed as a
compatibility test (2026-11-03); SPEC 1.25.0 ([issue #56](https://github.com/JustApu/CheckYourAmbulance/issues/56)) then allowed 11.8 alongside 10.11, and
SPEC 8.8.0 ([issue #352](https://github.com/JustApu/CheckYourAmbulance/issues/352)) made 11.8 the only supported version. The application suite's version check accepts only 11.8.

1. **Firewall and SSH first.** The image has no firewall tool. Run `apt-get update`,
   then `apt-get install -y ufw`. Ensure every administrator has a working key and a
   recovery-console path before applying firewall rules. With console access or
   a scheduled rollback (`systemd-run --on-active=300 /usr/sbin/ufw disable`) in case SSH is
   cut off, set `ufw default deny incoming`, `ufw default allow outgoing`, `ufw allow OpenSSH`,
   `ufw allow 443/tcp`, and `ufw allow 80/tcp` (ACME HTTP-01 only, DEP-10; omit with DNS-01),
   then run `ufw --force enable`. Confirm a fresh key-based SSH login and stop the rollback
   timer. Rules apply to IPv4 and IPv6 where enabled. The host-level rules are the security
   boundary: verify effective UFW rules locally and test externally reachable host services
   over each address family currently assigned to the host. The Ubuntu host has no global
   IPv6 address or default route, so an external IPv6 scan is not applicable; repeat it if
   the host later receives a global IPv6 address. Provider-side filtering is optional and is
   not part of this check. Source-network restrictions are optional under DEP-10 and should
   be reconsidered periodically.

   The stock image allowed password logins (cloud-init drop-in `50-cloud-init.conf`). Create
   `/etc/ssh/sshd_config.d/00-cya-hardening.conf` with `PubkeyAuthentication yes`,
   `PermitRootLogin no`,
   `PasswordAuthentication no`, `KbdInteractiveAuthentication no` and `X11Forwarding no` (the
   stock `sshd_config` turns X11 forwarding on; *2026-12-11*). Validate with `sshd -t`,
   inspect effective values with `sshd -T`, reload `ssh`, then verify a fresh key login and a
   refused password login. Keep a second session open until the checks pass.
2. **Packages.** No module streams or EPEL:

   ```sh
   apt-get install -y mariadb-server nginx python3-venv python3-dev build-essential \
       libmariadb-dev pkg-config certbot fail2ban
   ```

   Create `/etc/fail2ban/jail.d/00-cya-sshd.local` with:

   ```ini
   [DEFAULT]
   banaction = nftables
   banaction_allports = nftables[type=allports]

   [sshd]
   enabled = true
   ```

   Keep this override in the `jail.d/*.local` file: on the rehearsed Ubuntu host, a full
   `/etc/fail2ban/jail.local` overrode the distribution's `jail.d/*.conf`, while this later-loaded
   `.local` override took effect. After restarting Fail2ban, verify the effective SSH jail action
   with `fail2ban-client get sshd actions`; it should include `nftables`.

   Validate the configuration with `fail2ban-client -t`, then enable and start Fail2ban with
   `systemctl enable --now fail2ban`; verify its SSH jail with `fail2ban-client status sshd`.
   Test that the nftables action is active with a temporary reserved test address, confirm
   the address appears in the jail and nftables rules, then unban it immediately:

   ```sh
   fail2ban-client set sshd banip 192.0.2.1
   fail2ban-client status sshd
   nft list ruleset
   fail2ban-client set sshd unbanip 192.0.2.1
   ```

   Never use an administrator or probe address for this test. Python is 3.14 (the project supports 3.12 or later; CI uses 3.13). The
   journal is already persistent, and Certbot's `certbot.timer` is enabled by the package.

   *2026-11-09:* on a new image run `apt-get update` and `apt-get upgrade` first. `upgrade` holds back
   `ubuntu-server-minimal`, which needs one new package (`xxd`); a simulated `apt-get dist-upgrade` showed only that
   change, and applying it left nothing upgradable. The installer's default LVM root volume is half of its volume
   group; if the host needs more room, `lvextend -r -l +100%FREE /dev/ubuntu-vg/ubuntu-lv` extends the volume and
   the ext4 file system online.

3. **Service identity and release.** As on Rocky, with `--shell /usr/sbin/nologin` and
   `python3 -m venv`. No SELinux labels are needed.

4. **MariaDB.** Install `mariadb-cya.cnf` as `/etc/mysql/mariadb.conf.d/60-cya.cnf`. It sets
   `binlog_format = ROW` (MariaDB 11.8 defaults to MIXED); confirm with
   `SELECT @@GLOBAL.binlog_format`. The stock server already binds to `127.0.0.1`. MariaDB 11's default collation for
   `utf8mb4` is `utf8mb4_uca1400_ai_ci`, so the explicit character set and collation in
   [Database setup and migrations](#database-setup-and-migrations) matter here. The DBA
   channel is `sudo mariadb`, as on Rocky.

   Rocky step 4's single `cya` database and `cya_app` account predate the routing database. Create
   instead the routing database (`CYA_ROUTING_DB_NAME`), the schema owner with the privileges
   under [Provisioning an agency](#provisioning-an-agency-spec-900-ten-10-issue-364), and the
   routing runtime login from [Routing runtime login](#routing-runtime-login-issue-371).

   *2026-12-11, go-live host:* the database has a disk of its own, so it can be sized, moved and
   backed up apart from the system. Before the first start of MariaDB (or with it stopped and its
   directory copied across with `rsync -aHAX`): put an LVM volume on the disk (by its
   `/dev/disk/by-id/` name), make an ext4 file system labelled `cya-db`, and mount it by UUID:

   ```text
   UUID=<uuid>      /srv/db           ext4  defaults,noatime  0 2
   /srv/db/mariadb  /var/lib/mariadb  none  bind,x-systemd.requires-mounts-for=/srv/db  0 0
   ```

   Ubuntu 26.04's MariaDB 11.8 package keeps its data in `/var/lib/mariadb` by its built-in
   default (no `datadir` line under `/etc/mysql/`, and no `/var/lib/mysql`); confirm with
   `SELECT @@datadir` before mounting, and bind-mount over whatever directory it names.
   `/srv/db/mariadb` is `mysql:mysql`. A drop-in
   `/etc/systemd/system/mariadb.service.d/zz-cya-datadir.conf` with
   `[Unit]` and `RequiresMountsFor=/srv/db /var/lib/mariadb` keeps MariaDB from starting on the
   empty mount point. After a reboot, `findmnt -T "$(mariadb -N -e 'SELECT @@datadir')"` must
   show the database volume, so the live data is on the new disk. The disk
   there is network-backed: fio measured about 7 ms per commit cycle against about 1.3 ms on
   the host's local disk, which is why provisioning takes longer there (see
   [Provisioning an agency](#provisioning-an-agency-spec-900-ten-10-issue-364)). The owner chose it
   for its durability; the unused local disk was wiped for removal.

5. **Secrets and management commands.** As on Rocky. sudo's `secure_path` includes
   `/usr/local/sbin`; the rehearsal still called `cya-manage` by full path.

6. **Application service.** Install `cya.service` unchanged. nginx runs as `www-data`, so
   `usermod -aG cya www-data`. No AppArmor profile confines nginx or Python, so no socket
   rule is needed.

7. **nginx and certificate.** Keep a copy of the stock `/etc/nginx/nginx.conf` and install
   `deploy/ubuntu2604/nginx.conf` in its place (worker user `www-data`, modules from
   `/etc/nginx/modules-enabled/`); it no longer includes `sites-enabled/`, so the default
   site is not served. Certificate steps are as on Rocky, except the renewal timer is
   `certbot.timer` (already enabled). Then install `nginx-cya.conf` and
   `cya_proxy_headers.conf` and set the HTTPS variables as on Rocky.

   *2026-11-09:* certbot names a certificate after its host name unless told otherwise, while `nginx-cya.conf` expects
   `/etc/letsencrypt/live/cya/`; either issue with `--cert-name cya` or change the two paths. Renewal must use the
   `webroot` authenticator with `/var/lib/cya-acme` (nginx answers the challenge there): a certificate issued with
   certbot's `standalone` authenticator needs port 80 for itself and will fail to renew while nginx holds it. Give the
   renewal a reload hook (`--deploy-hook 'systemctl reload nginx'`, or a script in
   `/etc/letsencrypt/renewal-hooks/deploy/`), or nginx keeps serving the old certificate. A plain
   `certbot renew --dry-run` skips deploy hooks; add `--run-deploy-hooks` to exercise the reload.

8. **Google sign-in.** Besides the client ID, secret and hosted domain, `runtime.env` needs
   `CYA_GOOGLE_REDIRECT_URI=https://__HOST__/auth/callback/`, and the OAuth client must list
   that address; without it, sign-in stays unavailable (503).

   *2026-11-10:* put the four Google values into `runtime.env` with `sudoedit`, so the secret never appears in a
   command line or shell history, then restart the service (requests during the restart get a brief 502). Before using a
   browser, check that `/auth/login/` answers a redirect to Google (code flow, PKCE `S256`, scope `openid email profile`,
   the domain hint and the exact callback) and that Google accepts that request without a client or callback error.

9. **Recurring jobs.** As on Rocky.
10. **Default outbound email (issue #338).** The retained Ubuntu host is the initial production
    server. Its Postfix/OpenDKIM and DNS profile has been externally checked; the application
    default sender and no-agency-relay delivery path still need deployment and verification.
    Repeat this procedure when moving to a replacement host. Install Postfix, OpenDKIM and
    `opendkim-tools` from Ubuntu's repositories. The package prompt may ask for the system mail
    name; use the selected mail FQDN.

    ```sh
    apt-get install -y postfix opendkim opendkim-tools
    ```

    To install without the prompt, preseed its two answers first (*2026-12-11*):

    ```sh
    debconf-set-selections <<'EOF'
    postfix postfix/main_mailer_type select Internet Site
    postfix postfix/mailname string <mail FQDN>
    EOF
    DEBIAN_FRONTEND=noninteractive apt-get install -y postfix opendkim opendkim-tools
    ```

    `opendkim-tools` supplies `opendkim-genkey` and `opendkim-testkey`.

    1. Before enabling mail, confirm with the provider that outbound TCP port 25 is permitted.
       Choose a mail FQDN and a sending domain. Set the provider's PTR for the public sending IP
       to the mail FQDN, and ensure the FQDN resolves back to that IP. Confirm IPv4 and IPv6
       behavior separately; the current Ubuntu profile is IPv4-only. Do not publish an IPv6 SPF
       address unless a later host is configured and verified to send over IPv6. Map the host's
       own address to the mail FQDN in `/etc/hosts` (`127.0.1.1 <mail FQDN> <short name>`): the
       application names each message's `Message-ID` after the host's fully qualified name, and
       with only the short name the IDs end in `@<short name>` (*2026-12-11*).
    2. Preserve Ubuntu's package-installed `/etc/postfix/main.cf`; do not replace it with the
       example, because the package file contains useful defaults such as `smtp_tls_CAfile`.
       Back it up, then apply each setting in
       [`deploy/mail/main.cf.example`](../deploy/mail/main.cf.example) with
       `postconf -e 'name = value'`, replacing `__MAIL_FQDN__` and `__SENDING_DOMAIN__`.
       This binds the SMTP listener to IPv4 loopback, authorizes only loopback clients, uses
       opportunistic TLS for outbound delivery and permits up to 100 client connections and 60
       messages per 60 seconds. The message limit is shared across all loopback app
       submissions; the app's
       `--limit 50` applies separately to each active organization, so a multi-organization pass
       can exceed this Postfix cap. Tune the cap to expected per-minute delivery volume and monitor
       deferred submissions. The queue expires after five days. Empty
       `smtpd_client_event_limit_exceptions` so loopback app submissions remain rate-limited.
       Keep inbound TCP port 25 closed on the project-controlled host firewall; provider-side filtering is optional.
    3. Generate a 2048-bit DKIM key on the host with the chosen sending domain and a selector no
       other host uses, so that two hosts can sign during a
       [move to a replacement host](#moving-to-a-replacement-host): `cya1` was the first host's,
       `cya2` the go-live host's (2026-12-11).
       Ubuntu's OpenDKIM package provides `/etc/dkimkeys` for private keys. Keep that directory
       owned by `opendkim:opendkim`, mode 0700, and generate the key as the service account so the
       key and directory permissions are correct:

       ```sh
       install -d -o opendkim -g opendkim -m 0700 /etc/dkimkeys
       sudo -u opendkim -- sh -c 'umask 077; opendkim-genkey -b 2048 -d <sending-domain> -D /etc/dkimkeys -s <selector>'
       ```

       The private key is `/etc/dkimkeys/<selector>.private`; keep it mode 0600 and owned by
       `opendkim:opendkim`. Configure OpenDKIM from
       [`deploy/mail/opendkim.conf.example`](../deploy/mail/opendkim.conf.example), verifying the
       key path and `UserID` against the installed package. Add the milter lines from
       `main.cf.example`; its milter endpoint is `127.0.0.1:8891`, and
       `milter_default_action=tempfail` prevents unsigned mail when the signer
       is unavailable. OpenDKIM and Postfix may log envelope addresses and delivery status, but
       must not log message bodies. Apply the [mail-host log retention](#mail-host-log-retention-issue-339)
       steps to this host.
    4. In DNS, merge the sending IP into the domain's existing SPF record; publish only one SPF
       TXT record for the domain. Publish the generated public key at
       `<selector>._domainkey.<sending-domain>`. Add a DMARC TXT record at
       `_dmarc.<sending-domain>` with `p=none` and a monitored `rua` report mailbox for the initial
       observation period. Do not move to `quarantine` or `reject` until reports confirm every
       legitimate sender for the domain and the owner approves that policy.
    5. Validate both files before enabling/restarting the services: `postfix check`,
       `opendkim-testkey -d <sending-domain> -s <selector> -k /etc/dkimkeys/<selector>.private`,
       `systemctl status postfix opendkim`, and `ss -ltnp` showing SMTP bound only to loopback.
       Confirm port 25 is closed from outside, and that OpenDKIM and Postfix both start after a
       reboot. Submit a synthetic message through the local MTA and verify receipt, SPF, DKIM and
       DMARC results in the receiver's message headers. Also send to the configured external mail
       test service, verify a report arrives at `rua`, and confirm no body text appears in the
       journal. Never paste message headers, DNS account details, public IPs or operational output
       into GitHub.

       On Ubuntu, `postfix check` warns that `/var/spool/postfix/etc/resolv.conf` is not owned by
       root. Postfix copies systemd-resolved's file into its chroot with that file's owner, so a
       `chown` is undone at the next copy; Postfix itself cannot write the copy. Expect this one
       warning; resolve every other warning `postfix check` reports (*2026-12-11*).
    6. Only after the MTA checks above pass, run
       `/usr/local/sbin/cya-manage runtime deliver_notifications --dry-run` with
       `CYA_MAIL_DEFAULT_FROM` still unset. Review each organization's pending count and oldest
       timestamp with the owner. The first enabled pass attempts all due email in oldest-first
       order, up to `--limit`; do not enable the default route until the owner has decided whether
       that queued mail should be delivered. If approved, set
       `CYA_MAIL_DEFAULT_FROM=notifications@<sending-domain>` in the root-owned runtime file and
       restart the app service. Replace the placeholder with a monitored address in the
       authenticated sending domain because it receives bounces; keep the value out of repository
       files. A saved agency relay still overrides it. On hosts without a verified local MTA, keep
       this setting empty; relay-less email will remain queued. Finally, send one synthetic app
       notification through the default path, confirm delivery, then enable the delivery timer.
       The release has no command that queues a test notification. A message sent with Django's
       `EmailMessage` from `/usr/local/sbin/cya-manage runtime shell -c '…'` uses the same From
       address, mail settings and headers (*2026-12-11*).
    7. Rotate DKIM by generating a new selector in `/etc/dkimkeys` while the old selector remains
       published, update the OpenDKIM key path and DNS record, restart the signer, verify a newly
       signed message, then retain the old public record until its DNS TTL and the five-day maximum
       queue lifetime have both elapsed. Keep each private key source owned by the OpenDKIM service
       account, mode 0600, and remove retired private keys after that window. Record external
       delivery checks and
       blocklist status in the sanitized host-rehearsal evidence; fix reputation or authentication
       failures before enabling production notification delivery.

## Throwaway-server verification record

Run the procedure on a disposable host using the current source with synthetic
data only. Record the full source SHA, tested component versions, date, tester,
pass/fail and sanitized explanation for each row. Do not commit hostnames,
addresses, account IDs, credentials or raw output. No row below is claimed fully
passed by the earlier Docker subset. The Rocky Linux 9 rehearsal on 2026-11-02
([evidence](#rocky-linux-9-rehearsal-evidence-2026-11-02-utc)) passed, partly passed or left
pending each row as stated. The statuses below are Rocky's. The Ubuntu 26.04 rehearsal
([evidence](#ubuntu-2604-rehearsal-evidence-2026-11-03-utc)), on MariaDB 11.8 (approved
afterwards, SPEC 1.25.0), repeated the build, firewall, TLS, MariaDB, runtime-isolation,
recurring-job, restart, sign-in, proxy-trust/CSRF, rate-limit and WebSocket-origin checks
listed there, with the same results.

| Check | Required evidence | Status |
|---|---|---|
| Build and dependency installation | Hash-checked install and selected server command/unit verified against installed help; one app process after reboot | Passed (2026-11-02) |
| SSH/host firewall | Key-only SSH works, root SSH login is disabled, and password and keyboard-interactive authentication are disabled; fail2ban or equivalent blocks repeated attempts; only HTTPS and SSH (and HTTP only for ACME HTTP-01) are exposed; DB/upstream denied externally over IPv4/IPv6 where assigned | Pass for the Ubuntu host's current address families: on the selected Ubuntu host, the 2026-12-02 hardening audit confirmed effective sshd settings (public-key login enabled, root/password/keyboard-interactive login disabled), successful key login and refused password login; fail2ban's active sshd jail and test ban work, with 5 failures in 600 seconds triggering a 600-second ban ([network audit](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7291894476), [hardening fixes](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336584562)). UFW denies incoming by default, allows only 22, 80 and 443, denies database/upstream ports, and uses matching IPv4/IPv6 rules. The host has no global IPv6 address or default route, so external IPv6 reachability is not testable on this host; UFW's IPv6 rules remain configured. If a global IPv6 address is later assigned to the host, test externally against those host rules. Provider-side filtering is optional defense in depth and is not a release gate. Source-network restrictions are optional. Name the accountable operator before pilot; the human deputy may be appointed after the pilot in M7. |
| TLS/renewal | Trusted certificate, host rejection, staging renewal and timer/failure handling; port 80 closed, or serving only ACME HTTP-01 and redirecting everything else (DEP-10) | Pass: trusted certificate, unknown-name rejection, port-80 behavior, timer and first-failure alert are verified. ACME staging dry-run passed on 2026-12-03 with no certificate or service side effects; an earlier staging run exercised the nginx deploy hook successfully ([current evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7363437983), [hook rehearsal](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7291894476)). The next normal production renewal is routine follow-up, not an M5 gate. |
| Proxy trust/CSRF | Spoofed forwarding headers do not change trust; HTTPS POST works, missing/invalid CSRF refused; secure cookie flags and HSTS observed | Passed (2026-11-02): spoofed headers overwritten; a signed-in HTTPS form POST (role change) succeeded; missing token and `http` Origin refused; HSTS observed; session cookie Secure, HttpOnly and SameSite=Strict confirmed in the owner's browser |
| Secrets/rotation | Root-only files, runtime identity cannot read owner file, no secret-bearing logs; rotation/restart/reauthentication tested | Pass across the recorded Rocky and Ubuntu rehearsals: on Rocky, rotating database passwords for both accounts preserved runtime access, schema and trigger definers; on Ubuntu, signing-key rotation with service restart immediately invalidated the old session and a new audited Google sign-in passed ([Rocky rehearsal](#rocky-linux-9-rehearsal-evidence-2026-11-02-utc), [Ubuntu rotation](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-6593940923)). The retained Ubuntu host's root-owned secret directory and mode-0600 env files were verified on 2026-12-02 ([host audit](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336584562)). The owner's silent Google reauthentication is not user-visible; do not rely on users noticing rotation. |
| MariaDB/DEP-5 | MariaDB 11.8 binary logging in ROW format, trust=1 persistent; owner has no SUPER; migration/guard checks pass and definers preserved | Pass on the selected Ubuntu host: the 2026-12-02 audit verified binary logging, `log_bin_trust_function_creators=1`, `binlog_format=ROW`, 301 trigger DEFINER accounts, `verify_audit_runtime`, `verify_audit_schema`, and `migrate --check` ([host audit](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336584562)). The exact schema-owner grant set recorded during synthetic on-host provisioning contains no `SUPER` privilege ([#364 provisioning evidence](https://github.com/JustApu/CheckYourAmbulance/issues/364#issuecomment-7363686429)). The separate rebuild/restore rehearsal also passed (2026-11-03). The Ubuntu configuration file sets `binlog_format=ROW` and `log_bin_trust_function_creators=1`, and both persist across a server restart: an owner-approved MariaDB restart on 2026-12-03 found `log_bin=1`, `binlog_format=ROW` and `log_bin_trust_function_creators=1` unchanged, and `verify_audit_runtime`, `verify_audit_schema` and `migrate --check` passed afterwards ([restart evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7382259237)). |
| Runtime isolation | Fresh runtime verification and system/deploy checks pass; negative UPDATE/DELETE tests use synthetic disposable rows only | Read-only `manage.py check --deploy` through the runtime channel against the live Ubuntu release (2026-12-03) identified only `security.W005` and `security.W021` (2 issues, 0 silenced); the live release predates the #377 silencing, and the owner's disposition is recorded in #377 and [issue #6 comment 7336661930](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336661930). No settings or backup configuration/timers changed ([sanitized result](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7380325063)). The earlier 2026-11-24 test-host `check --deploy` also reported only W005/W021 ([test-host run](#test-host-run-2026-11-24-utc)). The 2026-12-03 runtime-isolation rehearsal after PR #395 did not itself rerun `check --deploy`. It did run `verify_audit_runtime`, `for_agencies --all-agencies -- verify_audit_runtime`, and `manage.py check --fail-level WARNING`, all passing. The 2026-11 rehearsal verified agency runtime grants and negative UPDATE/DELETE/DDL refusals on synthetic disposable rows ([Rocky rehearsal evidence](#rocky-linux-9-rehearsal-evidence-2026-11-02-utc)). On 2026-12-03, using a throwaway Ubuntu test-VM release, routing database and synthetic agency, routing `SELECT` succeeded and routing `INSERT`/`UPDATE`/`DELETE` each failed with MariaDB 1142; the agency login could not read routing data or its own `django_migrations`, and had no cross-database or schema-level grants (112 of 113 tables granted). The runtime app returned 302 for `/`; disallowed `Host` returned 400; spoofed forwarding headers had no effect; maintenance, a suspended agency and a stale migration record returned 503; owner migration restored 302. Teardown left no throwaway units, databases or logins, and live before/after snapshots were identical. No production backup configuration or timer was changed ([sanitized evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7379444174)). |
| Schedule and bindings | Agency schedule rules and checklist bindings are present; initial obligation generation succeeds and is idempotent | Deferred to first-agency go-live after M6 multi-agency support. The current synthetic-only host has no agency rules or real checklists; this is not an issue #6/M5 closeout gate. |
| Recurring jobs | All three jobs use runtime identity, survive reboot, report/alert failures, and notification delivery cannot overlap | Partial by design: obligation and session jobs run as the runtime identity and survive reboot. Production notification and backup jobs, backup-age alert delivery, and DEP-12 production checks are first-agency go-live work under #386; production backup timers stay off while only synthetic data is present. |
| WebSocket proxy | ASGI serves HTTP and WebSocket in one process; proxy upgrade, origin rejection, authorization recheck and reconnect recovery are verified | Pass on the selected Ubuntu host (2026-12-03): one process serves both, upgrades reach the application through nginx and an unknown Origin is refused. With the owner signed in, an authorized connection opened through nginx; after a `cya.service` restart the page reconnected on its own and re-read its panel; and removing every role from a synthetic account closed its open connection with code 4403 at the next 60-second recheck ([connection and reconnect](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7383172913), [recheck](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7383456281)). |
| Integration | [issue #25](https://github.com/JustApu/CheckYourAmbulance-archive/issues/25) authorized action persists and appears in history/audit; denial recorded; same operation ID produces one result | Partial: real Workspace sign-in provisioned Crew; first-administrator bootstrap (dry run writes nothing, repeat refused and audited); a Supervisor grant and revoke from the Administration page each wrote a receipt, role row and audit record; a denied sign-in was audited. Same-operation replay passed on both rehearsal hosts (2026-11-03): a repeated command with the same operation ID returned the stored answer and wrote nothing, and a changed body under it got the original answer flagged as reused (the API's `409 OPERATION_REUSED`) |
| Rate limits | Authentication and all four export/template routes are limited at application and proxy layers; bounded 429 responses; client-address spoofing cannot reset counts; shared-store behavior is covered | Pass for M5: #379 tests cover all four application routes, route-isolated counters, spoofed headers, shared-store behavior across limiter instances and store-failure fallback; the proxy returned 429 after 11 successful rapid requests on the Ubuntu host ([host evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336661930)). A throwaway current-main instance exercised kit export/template routes across two processes on the Ubuntu host; the instance's schema-owner role was a documented setup limitation. Vehicle-file routes are covered by #379 tests. The live host release predates #379, so its app-layer deployment remains part of the later M6 release. |
| Restart/failure | App/DB restart, interrupted migration recovery plan and prior-code compatibility examined; failure keeps traffic closed | Pass for the tested #330 migration chain: app/database/host restarts recover; nine interrupted migration runs recovered cleanly, the applied-but-unrecorded case was recovered with reviewed `--fake`, and the prior release passed 64 tests on the new schema (throwaway synthetic DB; MariaDB 10.11). Other migrations need their own release checks ([evidence](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7291894476)). |
| Data/log hygiene | Reviewed logs omit tokens, callback query and cookies; synthetic host artifacts/credentials destroyed at completion | Partial: on the retained Ubuntu host, marked callback/session values did not appear in app/nginx logs, and the synthetic rehearsal database, account, env files and failed transient unit/work directory were removed on 2026-12-02 ([audit](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7336584562)). The Rocky test VM still retains synthetic rehearsal snapshots, wrappers and results related to #70 and #278; their disposition is pending owner confirmation ([current review](https://github.com/JustApu/CheckYourAmbulance/pull/387#issuecomment-7366433713)). No real-agency data is involved. |

Issue #6 closes after its M5 host-hardening checks are verified and the required independent security review passes. Agency schedules and checklists, production notification and backup timers, backup-age alert delivery, and live DEP-12 checks are first-agency go-live tasks after M6 multi-agency support, tracked in #386; they are not gates for this issue. Keep production backups disabled while the database contains only synthetic data. The restore, chosen-timestamp recovery and realistic-size timing rehearsal is complete under #7. Monitoring, paper fallback and load evidence retain their own issue gates.

## Rocky Linux 9 rehearsal evidence, 2026-11-02 UTC

Tester: Claude (Anthropic), as operator on an owner-provided throwaway host, with synthetic
data and source `036d45c4c130b85ee05384a5c7973cc7ffabd300` (main after issue #19). Host
names, addresses, accounts and raw output stay with the owner.

| Component | Version |
|---|---|
| Operating system | Rocky Linux 9.8, x86_64, SELinux enforcing, systemd 252 |
| MariaDB | 10.11.18 (AppStream `mariadb:10.11` stream) |
| nginx | 1.26.3 (AppStream `nginx:1.26` stream) |
| Python | 3.12.15 (AppStream) |
| Application | Django 6.1.2, uvicorn 0.54.0, from a fresh `pip install --require-hashes` |
| Certificate client | Certbot 3.1.0 (EPEL), Let's Encrypt |

Results:

- **Passed:** hash-checked install (mysqlclient built against Connector/C); 74 migrations
  by a schema owner without SUPER or global privileges, with binary logging on (MIXED) and
  `log_bin_trust_function_creators=1`; `verify_audit_schema` (40 append-only and 44
  command-guarded tables); all 166 triggers defined by the schema owner; DBA grant preview
  (69 statements), apply and repeat apply; `verify_audit_runtime`;
  `check --fail-level WARNING`; `check --deploy` reports W004/W008 before the proxy settings
  and only W005/W021 after.
- **Passed:** one uvicorn process on the Unix socket; another local account cannot reach
  the socket; HTTPS through nginx with a Let's Encrypt certificate; unknown TLS host
  names refused; port 80 redirects to HTTPS; HSTS (300 s) and security headers present;
  a client-supplied `X-Forwarded-Proto: http` is overwritten; CSRF passes with the HTTPS
  Origin and refuses a missing token or an `http` Origin; 40 rapid sign-in requests with
  rotating spoofed `X-Real-IP` gave 30 application answers, then the application's 429
  with `Retry-After`, then nginx's 429; WebSocket upgrades reach the application, which
  refuses an unknown Origin.
- **Passed:** after a reboot every service and timer started, with one application
  process, the socket's label and permissions, the database settings and firewall rules
  intact, fresh runtime verification, and no SELinux denials. Database password
  rotation for both accounts kept runtime access, the schema and all trigger definers.
  The runtime account was refused (error 1142) for UPDATE, DELETE, CREATE TABLE and CREATE
  TRIGGER. Certbot's staging issuance and renewal dry run passed.
- **Found and fixed during the rehearsal** (now in the host profile): the minimal image
  lacks `tar`; SELinux blocks executing the virtual environment's scripts until they are
  labelled `bin_t`; nginx needs the socket directory labelled `httpd_var_run_t` and one
  local policy rule to connect; Rocky's journal is not persistent by default; sudo's
  `secure_path` omits `/usr/local/sbin`; a `systemd-run --wait --pipe` cut off by an SSH
  timeout left new logins hanging until a reboot, so `cya-manage` now always runs the
  command as a detached unit and only follows its journal (re-tested by killing the
  session mid-command: the command finished and logins were unaffected).
- **Passed with real Google sign-in** (the owner's internal OAuth client; synthetic
  organization): sign-in redirects to Google with a `Secure`, `HttpOnly`, `SameSite=Lax`
  sign-in cookie limited to `/auth/`; the owner's session cookie is `Secure`, `HttpOnly`
  and `SameSite=Strict`; first sign-in provisioned Crew; `bootstrap_administrator` with
  the runtime role wrote nothing on `--dry-run`, granted Administrator, and refused and
  audited a repeat; a Supervisor grant and revoke from the Administration page each
  committed a receipt, role row and audit record; the schema owner was refused (1644)
  for UPDATE and DELETE on those real rows; no server errors after sign-in was configured.
- **Pending:** an authorized WebSocket connection, recheck and reconnect (no vehicles
  loaded); signing-key rotation and reauthentication (done on Ubuntu instead);
  agency rules and real checklists; alert delivery (issue #8); deputy access (SSH source
  restriction deferred by owner decision); interrupted-migration recovery and prior-code
  compatibility; host teardown. The port-80 rule is now DEP-10 (SPEC 1.23.0, issue #48).

## Ubuntu 26.04 rehearsal evidence, 2026-11-03 UTC

Tester: Claude (Anthropic), as operator on an owner-provided throwaway host, with synthetic
data and source `05cb656051dee42df56d42672f3180564152831d` (PR #47 at the time) for the
deployment and the full suite; `cya-manage` was later replaced by the PR #47 version with
interrupt cleanup. Host names, addresses, accounts and raw output stay with the owner.

| Component | Version |
|---|---|
| Operating system | Ubuntu 26.04.1 LTS, x86_64, AppArmor enabled, systemd 259, sudo-rs 0.2.13 |
| MariaDB | 11.8.6 (Ubuntu package; outside the SPEC §17.5 pin at the time, allowed since 1.25.0) |
| nginx | 1.28.3 (Ubuntu package) |
| Python | 3.14.4 (Ubuntu package) |
| Application | Django 6.1.2, uvicorn 0.54.0, from a fresh `pip install --require-hashes` |
| Certificate client | Certbot 4.0.0 (Ubuntu package), Let's Encrypt |
| Firewall | ufw 0.36.2 |

Results:

- **Passed:** firewall admits only 22, 80 and 443 over IPv4 and IPv6, with database, DNS
  and other ports dropped from outside; hash-checked install (mysqlclient built against the
  11.8 client library); 74 migrations in 141 s by a schema owner without SUPER, with
  binary logging on and `log_bin_trust_function_creators=1`; `verify_audit_schema` (40
  append-only and 44 command-guarded tables); all 166 triggers defined by the schema owner;
  DBA grant preview, apply and `verify_audit_runtime`; `check --deploy` reports only
  W005/W021 with the proxy settings.
- **Passed:** one uvicorn process on the Unix socket, reachable by nginx and refused to
  another local account; HTTPS with a Let's Encrypt certificate (staging first, then
  production, then a renewal dry run); unknown TLS names and requests by address get no
  handshake; port 80 serves only ACME challenges and redirects the rest; HSTS (300 s) and
  security headers present; obligation and session jobs run and their timers are set.
- **Passed:** after a reboot the firewall, MariaDB (same settings), nginx, the application
  and all three timers started with no failed units; the database and upstream ports stayed
  closed from outside.
- **Passed with real Google sign-in** (the owner's internal OAuth client; synthetic
  organization): the sign-in redirect uses PKCE (S256), the hosted-domain hint and the
  configured redirect address, with a `Secure`, `HttpOnly`, `SameSite=Lax` sign-in cookie
  limited to `/auth/`; first sign-in provisioned Crew; `bootstrap_administrator` wrote
  nothing on `--dry-run`, granted Administrator and refused and audited a repeat; a
  Supervisor grant and revoke each committed a receipt, role row and audit record; the
  owner confirmed the session cookie is `Secure`, `HttpOnly` and `SameSite=Strict`; the
  runtime account was refused (1142) and the schema owner (1644) for UPDATE and DELETE on
  real audit rows and on deficiency severities, inside rolled-back transactions; no
  application or nginx errors and no callback codes in nginx logs. One earlier sign-in
  attempt was refused and audited as expired.
- **Passed (2026-11-03, from outside the host):** client-supplied `X-Forwarded-Proto: http`,
  `X-Forwarded-Host` and `X-Forwarded-Port` changed nothing (the normal redirect to sign-in);
  a `Host` other than the TLS name got nginx's 421; an unauthenticated API POST with the HTTPS
  Origin and a CSRF token reached the application (401), while a missing token or an `http`
  Origin was refused (403 `CSRF_REJECTED`); WebSocket upgrades reached the application, which
  refused an unknown Origin (and an unauthenticated one) with 403; 40 rapid sign-in requests with
  rotating spoofed `X-Real-IP` and `X-Forwarded-For` gave 30 application answers, then the
  application's 429 with `Retry-After`, then nginx's 429. Same-operation replay through
  `cya-manage` on both hosts: a repeated command returned the stored answer and wrote nothing;
  a changed body under the same operation ID got the original answer flagged as reused (409 at
  the API) and wrote nothing. Signing-key rotation: a new key generated on the host replaced
  the shared key in the three root-only files and the application restarted; the owner's
  existing session cookie was refused at once (302 to sign-in) and Google signed the owner in
  again within a second without showing a page, so the rotation was not visible to the user;
  the new sign-in was audited and no key value appeared in any output or log.
- **Found during the rehearsal** (now in the profile): no firewall tool in the image;
  MariaDB 11's default collation; the nginx worker user and modules path; the
  redirect-address setting.
- **Full test suite (2026-11-03, source `05cb656`)**, run on each rehearsal host as a detached
  unit under an unprivileged test identity with a temporary DBA-level test account (dropped
  afterwards), `--parallel 8`, durability relaxed as in CI and restored afterwards:
  - Rocky Linux 9 (MariaDB 10.11.18, Python 3.12): 1,825 tests ran: 1,766 passed and 59 skipped; the
    helper and authorization-policy tests passed; 77 minutes in all, 74 for the suite.
  - Ubuntu 26.04 (MariaDB 11.8.6, Python 3.14): of 1,825, 1,761 passed and 59 skipped; 101 minutes in all,
    98.5 for the suite. Failures: the deliberate `test_server_is_mariadb_10_11` version check,
    and four network-guard tests, because on Python 3.14 parallel workers start by
    `forkserver` and do not install the test network guard
    ([issue #53](https://github.com/JustApu/CheckYourAmbulance/issues/53); CI's Python 3.13
    forks and is unaffected). Every database test, including the migration-reversal,
    trigger and database-security tests, passed on 11.8. A first attempt stopped at the
    version check because a parallel worker could not report it; `tblib` was added to that
    throwaway test environment only.
  - The slowest tests on both hosts are migration reversals (the kit migration test took 923 s
    on Rocky and 1,116 s on Ubuntu).
- **Pending:** the same host-specific checks as for Rocky. The MariaDB 11.8
  compatibility decision is no longer pending: SPEC 1.25.0 permits 11.8
  alongside 10.11; production version selection remains a host decision.

## Ubuntu 26.04 rebuilt-host rehearsal evidence, 2026-11-09 UTC

Tester: Claude (Anthropic), as operator, on an Ubuntu 26.04 host that the owner reinstalled from a fresh image for [issue #6](https://github.com/JustApu/CheckYourAmbulance/issues/6), with synthetic data only and release `5147c01`. It follows the [Ubuntu 26.04 host profile](#ubuntu-2604-host-profile-rehearsed-2026-11-03-and-on-a-rebuilt-host-2026-11-09) from an unconfigured image. The certificate was obtained by the owner (see the findings). No real production server or data was in scope.

| Component | Value |
|---|---|
| Operating system | Ubuntu 26.04.1 LTS, kernel 7.0.0-43, AppArmor enabled, 4 vCPU, 7.4 GB RAM |
| Disk | the installer's default root volume (half of its volume group, 19 GB) was extended online to the whole group (38 GB) |
| Packages | MariaDB 11.8.6, nginx 1.28.3, Certbot 4.0.0, Python 3.14.4, Django 6.1.2, uvicorn 0.54.0 |
| Starting state | up for minutes; fail2ban active; no firewall tool; SSH password logins enabled; 31 packages upgradable; only ports 22 and 53 listening; `/srv` and `/usr/local/sbin` empty |

**Steps and results** (every command exited 0 unless a finding says otherwise):

| Step | Result |
|---|---|
| `apt-get update`, `upgrade`, then `dist-upgrade` | 30 packages upgraded, then the held-back `ubuntu-server-minimal` and its new dependency; nothing upgradable; no reboot required |
| Firewall | `ufw` with default deny in and allow out; OpenSSH, 443 and 80 allowed on IPv4 and IPv6; rollback timer armed first, a fresh login confirmed, timer stopped |
| SSH password logins | disabled on this host (and on the Rocky host) with a drop-in; a fresh key login worked and a password attempt was refused on both |
| Profile packages | 108 packages installed; MariaDB bound to loopback only |
| Service identity, release, environment | `cya` system account without a login shell; release root-owned; the virtual environment built with hash-checked requirements and not writable by `cya` |
| MariaDB | `60-cya.cnf` installed: binary logging on, `log_bin_trust_function_creators=1`, loopback bind, 1 GiB buffer pool; database `utf8mb4` / `utf8mb4_unicode_ci`; no anonymous users and no test database; owner and runtime accounts with generated passwords (never printed) in 0600 root files |
| Migrations through `cya-manage` | `migrate --plan`, then `migrate --noinput`: 81 migrations in 145 s with binary logging on and the non-SUPER owner; `verify_audit_schema` (40 append-only and 44 guarded tables); grants installed; `verify_audit_runtime`; `check --fail-level WARNING`; `migrate --check` |
| Application service | `cya.service` (uvicorn on a Unix socket, directory 0750 `cya:cya`); nothing else listens on a TCP port for the application |
| nginx and HTTPS | per the Ubuntu profile: port 80 serves only the challenge path and redirects the rest; HTTPS from outside: certificate chain valid, HTTP/2, TLS 1.2 and 1.3 only (1.1 refused), an unknown host name gets no handshake, HSTS 300, `X-Frame-Options: DENY`, `nosniff`, `no-store`, unauthenticated requests redirected to sign-in |
| Synthetic agency | `tools/rehearsal_history.py` with its default seed (7), 5 days: 5 vehicles × 150 items, 15 crew, 3,750 checks, 4,500 obligations and projection rows |
| Projection comparison | `rebuild_obligation_projection --dry-run`: `Different: 0; verified: 4500`, 28 s |
| Client through nginx over TLS | the project's load client (15 crew and 1 supervisor, 150 s, sessions minted in the runtime environment): 18 WebSocket connections accepted, 193 saves, 665 live pushes, no errors. The latencies came from one saturated worker and are not claimed |
| WebSocket authorization | no session, a foreign Origin and no Origin were each refused (HTTP 403); a valid session was accepted up to four connections per user and a fifth was refused at the handshake; deactivating the user while four sockets were open closed all four with code 4403 after about 59 s (recheck interval 60 s); a reconnect was refused |
| Prior-code compatibility | the release before migration 0011 (`b4cec1e`) against the migrated schema: `check`, `verify_audit_runtime`, owner `migrate --check` (nothing planned), a 150-row checklist, fleet readiness over 5 vehicles and an audited write all succeeded. `migrate --check` exits 1 for the runtime role on old and new code alike (a privilege limit), so it is not a compatibility difference |
| Interrupted migration, rehearsed on a database copy | after rewinding the copy to before 0011, an index planted where the second operation would create it made the migration fail halfway: the first index was created, the second failed with error 1061 (duplicate key name), 0011 was not recorded, and a blind rerun failed again at the first index. Dropping exactly the leftover indexes and rerunning succeeded; `migrate --check` and `verify_audit_schema` passed and the row counts were unchanged. The copy was dropped |
| Synthetic deputy | a separate account with its own SSH key (never the operator's), the password locked, and its key restricted to one source with `from=`: a login through the allowed source worked; the same key from another address was refused (the log shows "Refused by key options"); the operator and deputy keys were refused for each other's accounts; a read-only deputy check (services, updates, certificate days left, disk, memory, errors) ran; the logs attribute logins and sudo commands to each user with distinct key fingerprints; both logins survived `ufw reload`. **Revocation:** removing the key refused new logins, but an already open session kept running until `loginctl terminate-user`; the account was then locked and deleted |
| Reboot | back in 47 s; every service started on its own (the `ufw` unit became active), the same six firewall rules, listening ports, MariaDB settings, SSH hardening and data were unchanged, time synchronized in UTC, and `/run/cya` was recreated 0750 `cya:cya` |
| Real Workspace sign-in (2026-11-10) | with the owner's Internal OAuth client and two test accounts: the start of sign-in sends the expected authorization request (code flow with PKCE S256, scope `openid email profile`, domain hint, this site's callback) and Google accepts it; a managed account signs in and is provisioned with Crew only; a session ends at the configured bound; Google refuses a non-organization account and a suspended account; in-application deactivation signs the user out and refuses the next sign-in; reactivation restores it. Details and operator notes are in the [sign-in procedure](google-workspace-signin.md#manual-verification-with-real-accounts-owner-decision-option-b) |
| Renewal hook | `certbot renew --dry-run --run-deploy-hooks` (run with the owner's authorization): simulated renewal succeeded; nginx reloaded afterwards; certificate and HTTPS unchanged |
| Exposure from outside | From outside over IPv4 (TCP ports 1 to 1024 plus 3306, 5432, 6379, 8000, 8080, 8099, 8443, 9000, 9090, 11211 and 27017) only ports 22, 80 and 443 answered; the `Server` header shows `nginx` without a version; plain HTTP to any path or to the bare address redirects to HTTPS; HTTPS by bare address gets no handshake; unauthenticated application paths redirect to sign-in or return 404. The host has no global IPv6 address, so IPv6 exposure could not be tested from outside; the firewall carries the IPv6 rules |

**Findings for the runbook** (changes are in the profile steps above):
- **Certificate renewal.** The owner's certificate used certbot's `standalone` authenticator and its default name (the host name, not `cya`). Standalone renewal needs port 80 and fails while nginx holds it, and there was no reload hook. The nginx file was pointed at the actual path for this run. The owner then reconfigured the lineage to `webroot` with a reload hook, and a `certbot renew --dry-run` run by the owner simulated a successful renewal (see below).
- **Password SSH logins** were on in the image; the cloud-init drop-in sets them, so the hardening drop-in must sort first.
- **The `ufw` unit** stays inactive until the next boot after `ufw enable`; monitoring should use `ufw status`.
- **Revocation** must end open sessions as well as remove the key.
- **Updates:** `apt-get upgrade` holds back `ubuntu-server-minimal`; the default root volume is half the volume group.

**Not done or not verified here.**
- **Routine operations, not an M5 gate: observing a normal certificate renewal.** The owner reconfigured the renewal and ran a plain dry run (all simulated renewals succeeded); I read the renewal file back (authenticator `webroot`, web root `/var/lib/cya-acme`, `renew_hook = systemctl reload nginx`). A plain `renew --dry-run` skips deploy hooks, so with the owner's authorization I then ran `certbot renew --dry-run --run-deploy-hooks` (Certbot 4.0.0's help: it runs the saved hooks only if the dry run succeeds, with the current certificate): the simulation succeeded in 127 s, the reload ran afterwards (the nginx master process kept its process ID, all four workers were replaced, the journal shows the reload, `nginx -t` passes), the certificate serial was unchanged, and HTTPS from outside still returned the sign-in redirect with a valid chain on the same certificate. What remains untested is a real renewal: certbot starts about 30 days before the certificate expires, and nginx picking up a new certificate has not been seen.
- **Google client secret.** Keep the current rehearsal OAuth client secret until the sign-in process switches to an External OAuth audience. Remove the old secret only after that switch is complete; issue [#325](https://github.com/JustApu/CheckYourAmbulance/issues/325) tracks the M6 audience and agency-mapping work. Do not put secret values in GitHub or repository files.
- **Owner decisions (2026-11-29–30, [issue #6 record](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7259118628), [initial-host decision](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7284141391)).** The owner selected the Ubuntu host as the initial production server and requested a repeatable path to a replacement host; provider-specific details remain replaceable. Name the accountable operator before the pilot. The deputy may be appointed after the pilot in M7 and is not a pilot or M6 release gate. DEP-10 restricted SSH is satisfied by key-only access, disabled password/keyboard-interactive authentication and active fail2ban or equivalent repeated-attempt blocking. Source-IP, VPN or bastion restrictions are optional and should be reconsidered periodically. The Ubuntu host remains retained as the selected initial server; teardown is deferred.
- **Owner direction (2026-12-03; [project-controlled firewall decision](https://github.com/JustApu/CheckYourAmbulance/issues/6#issuecomment-7362856658)).** Do not assume or rely on provider-managed firewall/network controls. Enforce inbound policy on the project-controlled host firewall; provider-side filtering is optional defense in depth. Verify the host firewall and externally reachable services for any address family assigned to the host before first-agency go-live.
- **Owner direction (2026-12-03, [confirmation](https://github.com/JustApu/CheckYourAmbulance/pull/387#issuecomment-7366474653)).** After the successful ACME staging renewal rehearsal, observing the next normal certificate renewal is routine operations, not an M5 completion gate; do not force an early renewal. Agency schedules and checklists, production backup timers, and production alert delivery are first-agency go-live work after M6 multi-agency support, as tracked in #386.
- **Other pending evidence/work:** observing a normal certificate renewal is routine operations when it comes due, not an M5 gate; production alert-job setup and delivery confirmation remain part of DEP-12 at first-agency go-live (#8's implementation and throwaway-host delivery tests are complete); load testing is tracked in [issue #10](https://github.com/JustApu/CheckYourAmbulance/issues/10); backup rehearsal results are in [issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7).

## Backup and restore rehearsal evidence, 2026-11-03 UTC

Tester: Claude (Anthropic), as operator and as stand-in custodian, on the two owner-provided throwaway hosts, with synthetic data only. The Rocky host was the database host and the Ubuntu host was the off-host store and restore host. The scripts are from the [issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7) branch, with the application at release `2c7012f`. Host names, addresses, accounts, keys and raw output stay with the owner.

| Component | Database host | Store and restore host |
|---|---|---|
| Operating system | Rocky Linux 9.8, 2 vCPU, 3.6 GB | Ubuntu 26.04.1 LTS, 2 vCPU, 3.4 GB |
| MariaDB | 10.11.18, buffer pool 1.5 GiB (raised at run time) | 11.8.6, buffer pool 1 GiB |
| Tools | GnuPG 2.3.3, rsync 3.2.7 | GnuPG 2.4.8, rsync 3.4.1 with `rrsync` |

**Data.** `tools/rehearsal_history.py` built a synthetic agency of 5 vehicles × 150 items with 15 crew. It recorded daily inspections through the real audited commands, about 750 checks a day, 1.2% failed and 0.3% unable to inspect, with deficiencies closed weekly. The year was stopped at 149 days by owner decision, because each check reads the whole history ([issue #61](https://github.com/JustApu/CheckYourAmbulance/issues/61)). Result: 111,951 checks, 113,250 obligations, 114,360 audit events and 1,687 deficiencies; 1.9 GB in InnoDB.

**Store isolation** (checked first, with a probe):
- **Allowed:** the database host's key could upload.
- **Refused:** reading, deleting and opening a shell.
- **Silently ignored:** an overwrite.
- **Decryption:** a file encrypted on the database host decrypted on the restore host; the database host holds only the public key.

**Timeline (UTC):**

| Time | Event |
|---|---|
| 15:17:29 | `cya-backup-full` started; shipping to begin at log `000006` |
| 15:19:05 | full backup uploaded: 95.0 MB encrypted, 99 s |
| 15:19:35–15:20:15 | **phase A:** 150 checks on vehicle 1, through the application's command |
| 15:21:00 | **chosen stop instant** |
| 15:21:32–15:22:04 | **phase B:** 150 checks on vehicle 2 |
| 15:22:07 | log `000006` (phases A and B) shipped |
| 15:22:33–15:25:51 | restore to 15:21:00: load 180 s, replay 18 s, **total 198 s** |
| 15:29:36–15:39:52 | three more copies restored into the same server: 204, 207 and 205 s |
| 15:45:08, 15:50:08 | `cya-backup-binlog.timer` ran on schedule; checks recorded at 15:46:03–15:46:35 were off-host at 15:50:07 |

**Restored data.**
- **Counts:** the restored database holds 112,101 checks, every generated check plus all of phase A and nothing of phase B.
- **Row hashes:** for `check_record`, `audit_event`, `obligation` and `deficiency_event`, the count and a SHA-256 over every row's ID and key fields recorded before the stop instant match the source exactly.

**Verification on the restored database** (MariaDB 11.8):
- **Definers:** all 166 triggers have the schema-owner DEFINER, which exists on the restore host.
- **Settings:** binary logging and `log_bin_trust_function_creators=1` are on from the configuration file, and the collation is `utf8mb4_unicode_ci`.
- **Schema owner:** `migrate --check` passes (75 migrations), and `verify_audit_schema` passes (40 append-only and 44 command-guarded tables).
- **Runtime:** grants were installed for a distinct runtime account; `verify_audit_runtime` and `check --fail-level WARNING` pass.
- **Guards:** UPDATE and DELETE on `check_record` and `audit_event`, and TRUNCATE on `audit_event`, were refused for the runtime account (1142). UPDATE and DELETE were refused for the schema owner (1644, append-only).
- **Writes:** three new checks recorded through the application succeeded, so the restored triggers execute.

**Results against the objectives.**
- **RTO 24 hours: met with a wide margin.** 198 s for 149 days of a 5-vehicle agency (1.9 GB). Restore time stayed flat while the server held up to four copies (7.5 GB against a 1 GiB buffer pool), so time per database scales about linearly. Extrapolating:
  - a full year of this agency: about 4.7 GB, about 8 minutes;
  - four times the agency for a year: about 32 minutes.

  This scaling is an estimate, not a measured single 4× database. Logical restore is enough, so hot or physical backup tools were not evaluated.
- **RPO 15 minutes: met.** The restore lost nothing before the chosen instant. On schedule, the newest write was off-host within 3.5 minutes. If the host is lost, the worst case is one shipping interval (5 minutes) plus upload time.
- **Found and fixed:**
  - the default 128 MiB buffer pool made the generator wait on disk about half the time; [Database setup](#database-setup-and-migrations) now sizes it;
  - `mariadb-binlog --database` filters on the **source** name before `--rewrite-db` renames it, so the first probe replayed nothing; `cya-restore` passes the source name;
  - `cya-restore` stopped silently on an empty store under `pipefail`, and printed a harmless broken-pipe message while reading the backup's position. Both are fixed.
- **Not done here:**
  - projection rebuild comparison (Part B, AC-26);
  - the nightly full-backup timer firing at 02:30 (the same script ran on demand);
  - custodian-side retention pruning (DEP-8);
  - stale-backup alerts ([issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8));
  - real custodian and operator roles.

**Teardown.** See the PR for issue #7: the restored databases, store files, rehearsal keys and accounts are destroyed. The synthetic source database is kept on the Rocky host for the [issue #10](https://github.com/JustApu/CheckYourAmbulance/issues/10) load test and destroyed after it.

## Backup and restore rehearsal evidence, 2026-11-09 UTC

Tester: Claude (Anthropic), as operator and as stand-in custodian, on the two owner-provided throwaway hosts, with synthetic data only ([issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7) Part B). It repeats the 2026-11-03 restore on the current schema and adds the projection comparison (AC-26). The Rocky host was the database host and the Ubuntu host was the off-host store and restore host, as before. The temporary keys were created for this run: a GnuPG key pair without a passphrase (RSA 3072, two-day expiry) whose private half existed only on the restore host, and an SSH key restricted to write-only uploads (`rrsync -wo -no-del -no-overwrite`). Both were destroyed with the data.

| Component | Database host | Store and restore host |
|---|---|---|
| Operating system | Rocky Linux 9.8, 2 vCPU, 3.6 GB | Ubuntu 26.04, 4 vCPU, 7.4 GB (it had 2 vCPU and 3.4 GB on 2026-11-03, so restore times are not comparable with that run) |
| MariaDB | 10.11.18, buffer pool 1 GiB | 11.8.6, buffer pool 1 GiB |
| Application | `main` at a7da994 (81 migrations) | same |

**Data.** The synthetic agency of the issue #70 rehearsals, built earlier by `tools/rehearsal_history.py` (the organization, user and item names in the database are the ones that generator creates; the invocation and seed were not recorded, and the generator's default seed is 7): 5 vehicles × 150 items, 15 crew and 2 supervisors, 129,000 obligations and projection rows (860 vehicle-and-due-instant groups, 172 per vehicle), 114,504 checks at the start, 2.07 GB of data and indexes. Before the backup the source database was migrated from 80 to 81 migrations (the issue #74 indexes, 33 s). Two phases of 150 checks each were then recorded through the application's audited command (the runtime account), with the stop instant between them: phase A on one vehicle, phase B on another. Almost every check (146 of 150 in phase A, all 150 in phase B) first drew the conflict warning for a newer check on its item and was repeated naming that check as its basis, as a client does.

**Store isolation** (probed with the host's write-only key first): upload allowed; overwrite silently ignored (the original content stayed); read, delete and shell access refused.

**Timeline and sizes:**

| Step | Result |
|---|---|
| Full backup (`cya-backup-full.service`) | 126,120,901 bytes encrypted, 60 s |
| Phase A, 150 checks | 83 s |
| **Stop instant** | 18:31:10 UTC |
| Phase B, 150 checks | 59 s |
| Log shipping (`cya-backup-binlog.service`), started by hand | binary logs `000056` (2,926 bytes) and `000057` (207,098 bytes) shipped; the run started at 18:32:15 UTC, 3 s after phase B's last write (18:32:12) |
| **Restore to the stop instant**, run twice on separate databases | each: full load 231 s, log replay 39 s, **270 s in total** |
| Both timers, run unattended | the five-minute log-shipping timer ran once on schedule (one run observed, at 19:40 UTC) and shipped the pending log, with no write timed against it; the nightly full-backup timer, moved with a temporary drop-in to a time four minutes ahead, uploaded 126,308,162 bytes in 47 s |

**Restored data.** For each of `check_record` (114,659 rows), `audit_event` (117,618), `obligation` (129,000) and `deficiency_event` (3,314), the count and a SHA-256 over every row's ID and recorded instant for rows before the stop instant match the source exactly. The 150 phase B checks recorded after the stop instant are absent from the restore (150 in the source, 0 in the restore). The restore holds 81 migrations.

**Verification on the restored database:**
- **Definers and settings:** all 166 triggers have one DEFINER, the schema owner, which exists on the restore host; binary logging and `log_bin_trust_function_creators=1` are on; the character set is `utf8mb4` with `utf8mb4_unicode_ci`.
- **Schema owner:** `migrate --check` passes, and `verify_audit_schema` passes (40 append-only and 44 command-guarded tables).
- **Runtime:** grants were installed for a distinct runtime account; `verify_audit_runtime` and `check --fail-level WARNING` pass.
- **Guards:** UPDATE, DELETE and TRUNCATE on `check_record` and `audit_event` were refused for the runtime account (1142); UPDATE and DELETE were refused for the schema owner (1644, append-only), each on one real row inside a rolled-back transaction.

**Projection comparison (Part B, AC-26).**
- **Comparison:** `rebuild_obligation_projection --dry-run` for the organization, in the runtime role, recomputed every group from the events and compared it with the restored projection, then replayed the events independently. Result: `Different: 0; verified: 129000; writes: none`, exit 0, in 48.6 minutes (860 vehicle-and-due-instant groups). The command prints only at the end; progress can be estimated from the commit count, one per group.
- **Negative control** (one vehicle, 25,800 obligations): the selected flag of one projection row was flipped. `--dry-run` then failed (`Different: 1; verified: 25650`, exit 1, 532 s). A real rebuild repaired it (`Different: 1; verified: 25800; writes: projection only`, exit 0, 631 s), and a second `--dry-run` passed (`Different: 0; verified: 25800`, 546 s). The flag returned to its original value.
- **Not run:** a full-organization writing rebuild and a separate `--verify` pass on the restored copy; the comparison already includes the replay for every group.

**Results against the objectives.**
- **RTO 24 hours: met with a wide margin.** The logical restore took 270 s for this dataset (172 daily due instants per vehicle, 5 vehicles, 2.07 GB). Scaled linearly by due instants (an estimate, not a measurement), a year of this agency would take about 9.5 minutes and four times the agency for a year about 38 minutes. The projection comparison scales with obligations: by the same estimate about 103 minutes for a year of this agency and about 7 hours for four times that, so it should be planned as the longest step of a recovery.
- **RPO 15 minutes: not demonstrated end to end in this run.** The restore lost nothing before the chosen instant and applied nothing after it, but that shows the restore is correct, not the loss window. The loss window is the shipping interval (five minutes) plus the upload time. Here the shipping after phase B was started by hand 3 s after the last write, and the scheduled five-minute timer was observed once (19:40 UTC), shipping a log in seconds, with no write timed against it. The timed evidence is the [2026-11-03 run](#backup-and-restore-rehearsal-evidence-2026-11-03-utc), where the timer put a write recorded at 15:46:35 off-host by 15:50:07. A rehearsal against the real off-host account should time a write against the scheduled timer again.

**Observations.**
- **The schema owner can TRUNCATE an append-only table.** In an earlier restored copy the schema owner's `TRUNCATE audit_event` was not refused and emptied the table (TRUNCATE is DDL, so the transaction could not undo it). The runtime account is refused. This matches the design in [audit implementation notes](audit-implementation-notes.md) (the schema owner is trusted for migrations), so the protection against it is credential handling: keep the owner credentials out of the application and the recovery copies. That copy was dropped and the restore repeated; the figures above are from the fresh copy.
- **The restore steps in item 4 of the restore procedure** were found during this run.

**Not done here.** Custodian-side retention pruning (DEP-8); stale-backup alerts ([issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8)); real custodian and operator roles and the real off-host account (the rehearsal must be repeated against them before the DEP-12 gate); the production 02:30 time and the timer's catch-up after downtime (the nightly timer ran only at a temporary time); a restore after loss of the whole host; hot or physical backup tools (not needed, the logical restore met the RTO).

**Teardown (DEP-9).** On both hosts the restored databases, runtime accounts, the encrypted store, both temporary key pairs, the environment files, the scripts and units, and the scratch release were deleted, and binary logs were purged. The synthetic source database stays on the Rocky host, migrated to the current schema and with about 305 additional synthetic checks.

## RPO timing rehearsal evidence, 2026-12-01 UTC

Tester: Claude (Anthropic), owner-authorized one-off rehearsal for [issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7), synthetic data and throwaway credentials only ([record](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7312748151)). It measures the data lost when the database host is lost just before a shipping run, the worst case for the five-minute interval.

**Setup.**
- **Primary:** a throwaway MariaDB 11.8.6 instance on the Ubuntu 26.04 host (the host the owner selected as the initial production server, [#6](https://github.com/JustApu/CheckYourAmbulance/issues/6)), separate from the application's database, which was not touched. Binary logging on, socket only, run as a transient unit.
- **Scripts:** this repository's `cya-backup-full` and `cya-backup-binlog`, unchanged, pointed at a throwaway configuration.
- **Store:** a scratch directory on the Rocky Linux 9 test host, reached with a throwaway key that `rrsync` restricted to write-only with no deletes. The store host key was verified out of band.
- **Encryption:** a throwaway custodian GnuPG key; the primary held only its public key.
- **Writes:** one synthetic row committed every 5 seconds.

| Event (UTC) | Time | Result |
|---|---|---|
| Full backup | 13:15:02.1 to 13:15:03.4 | uploaded; shipping starts at log 000002 |
| Ship 1 | 13:20:03.4 to 13:20:04.8 (1.3 s) | log 000002 shipped |
| Ship 2 | 13:25:04.8 to 13:25:06.4 (1.6 s) | log 000003 shipped |
| Host lost (SIGKILL of the primary, 4.5 minutes after ship 2) | 13:29:36.6 | last committed row: 172, at 13:29:35.407 |
| `cya-restore` into a second throwaway instance, stop instant 13:29:37 | 1 s (load 1 s, replay of 2 logs) | rows 1 to 118 present and contiguous; the last written at 13:24:59.956 |

- **RPO 15 minutes: met for this case.** Rows 119 to 172 existed only in the unshipped log and were lost with the host. The data-loss window was **4 min 35 s** (13:24:59.956 to 13:29:35.407). If the five-minute schedule runs on time, the worst case is one shipping interval plus upload time (about 1.6 s here). This run did not exercise `cya-backup-binlog.timer`, so it does not show the timer keeping that schedule.
- **`cya-restore`** reported "Did not reach stop datetime … before end of input": the store held no log past the crash, as expected.

**Deviations from production.**
- The restore instance and the custodian's private key were on the same host as the primary, not on a separate custodian host.
- Shipping ran from a one-off loop at the five-minute interval, not from `cya-backup-binlog.timer`.
- The Rocky host's `rrsync` (rsync 3.2.7) has no `-no-overwrite`, so the store key used `-wo -no-del` only.

**Not covered:** the Backblaze B2 transport, the real custodian and operator roles, stale-backup alerts, and the live DEP-12 gate.

**Clean-up:** both throwaway instances, their data, the keys, the configuration and the store were deleted after the run. The temporary store key was removed, and the store account's authorized keys file was byte-identical to before. No unit, timer or service remained on either host.

## Scheduled-timer rehearsal evidence, 2026-12-01 UTC

Tester: Claude (Anthropic), owner-authorized, synthetic data and throwaway credentials only ([issue #7 record](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7324043018)). This rehearsal exercised the production five-minute binary-log schedule and the full timer's missed-run catch-up, using a temporary two-minute full schedule.

**Setup.** A throwaway MariaDB 11.8.6 primary and restore instance ran on the Ubuntu test host, separate from the application's database, which remained active and untouched. A scratch store on the Rocky test host accepted uploads through a throwaway write-only `rrsync -wo -no-del` key. The custodian GnuPG key was temporary, and one synthetic row was committed every five seconds. The repository's `cya-backup-full`, `cya-backup-binlog` and `cya-restore` were used.

**Timers** (transient units):
- **Binlog:** production settings, `OnCalendar=*:0/5`, `AccuracySec=10s`, `Persistent=false`.
- **Full backup:** `Persistent=true` with `OnCalendar=*:0/2` instead of the production nightly 02:30 schedule.

| Event (UTC) | Result |
|---|---|
| Binlog timer firings | 19:50:02, 19:55:08 and 20:00:04; each shipped the closed log within the 10-second accuracy window |
| Full timer before interruption | Ran at 19:48, 19:50 and 19:52; the 19:54 and 19:56 runs were missed while stopped |
| Full timer restarted at 19:57:32 | Caught up at 19:57:33 (`Persistent=true`), then ran the regular 19:58 slot at 19:58:13 |
| Primary instance stopped by SIGKILL | 20:04:55.5, five seconds before the 20:05 firing; last committed row was 221 at 20:04:52.602 |
| 20:05 binlog firing | Failed after the primary stopped, as expected |
| Restore to stop instant 20:04:56 | Used the newest full (19:58:13) plus log 000009 in 0.65 s; rows 1–164 were contiguous, with the last at 20:00:02.201 |

**Result.** The data-loss window was **4 min 50 s**, within the 15-minute RPO. The store held only logs after each newest full backup (000003, 000006 and 000009), so the restore needed only the newest full and the following log.

**Deviations and limits.** The full timer used a two-minute schedule rather than nightly 02:30, and both timer units were transient rather than installed. The restore instance and custodian private key were on the primary's host. This did not test B2, real custodian/operator roles, or the live DEP-12 gate. Alert conditions were tested separately on throwaway hosts under [issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8); production alert delivery remains part of DEP-12.

**Cleanup.** Both instances, all synthetic data, keys, configuration, timer stamps and the scratch store were removed. The store key was removed, the store host's `authorized_keys` was byte-identical to before, and no `rpo-*` unit or timer remained.

## Exact-schedule timer and RPO rehearsal evidence, 2026-12-02 UTC

Tester: Claude (Anthropic), owner-authorized, synthetic data and throwaway credentials only ([issue #7 record](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7333102739)). This rehearsal used the production timer calendars and measured data loss after stopping the primary instance.

**Setup.** A throwaway MariaDB 11.8.6 primary and restore instance ran on the Ubuntu test host, separate from the application's database, which remained active and untouched. A scratch store on the Rocky test host accepted uploads through a throwaway write-only `rrsync -wo -no-del` key. The custodian GnuPG key was temporary, and one synthetic row was committed every five seconds. The repository's `cya-backup-full`, `cya-backup-binlog` and `cya-restore` were used.

**Timers** (transient units, with the production schedule):
- **Binlog:** `OnCalendar=*:0/5`, `AccuracySec=10s`, `Persistent=false`.
- **Full backup:** `OnCalendar=*-*-* 02:30:00`, `Persistent=true`.

| Event (UTC) | Result |
|---|---|
| Manual full backup to seed the chain | 02:05:58; shipping began at log 000002 |
| Binlog timer firings | 02:10:07, 02:15:07, 02:20:04, 02:25:07, 02:30:07 and 02:35:07; each shipped the closed log within the 10-second accuracy window |
| **Nightly full timer** | **Started 02:30:07 and uploaded at 02:30:09**; shipping then began at log 000008 |
| Primary instance stopped by SIGKILL | 02:39:55.8; last committed row was 400 at 02:39:54.971 |
| 02:40 binlog firing | Failed after the primary stopped, as expected |
| Restore to stop instant 02:39:56 | `cya-restore` used the 02:30 full and log 000008 in 0.76 s; rows 1–343 were contiguous, with the last at 02:35:04.292 |

**Result.** The data-loss window was **4 min 51 s**, within the 15-minute RPO. This directly exercised the scheduled 02:30 full and five-minute shipping timers. The 02:40 failure is expected when the primary is gone; alert delivery was tested separately on throwaway hosts under [issue #8](https://github.com/JustApu/CheckYourAmbulance/issues/8), while production alert delivery remains part of DEP-12.

**Deviations and limits.** The timer units were transient, not installed unit files. The restore instance and custodian private key were on the primary's host. This did not test B2, real custodian/operator roles, custodian-side retention pruning (DEP-8), or loss of the entire host; the live DEP-12 gate still requires the owner-controlled store and real roles.

**Cleanup.** Both instances, all synthetic data, keys, configuration, timer stamps and the scratch store were removed. No rehearsal units or timers remained; the store host's `authorized_keys` was byte-identical to its pre-run contents. The application database stayed active.

## Current-schema application restore rehearsal evidence, 2026-12-02 UTC

Tester: Claude (Anthropic), owner-authorized, using synthetic data and throwaway credentials only ([issue #7 record](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7334321441)). This rehearsal repeats the schema, cutoff, audit and projection checks on current main at `491e6af` (171 migrations). It establishes current-schema correctness at the tested data size; it is not a realistic-volume RTO measurement.

**Source and setup.** A throwaway MariaDB 11.8.6 source and restore instance ran on the Ubuntu test host with binary logging, `ROW`, and `log_bin_trust_function_creators=1`. Both were separate from the application database, which stayed active. The application was extracted from a `git archive` of `491e6af` and run with the deployed release's interpreter. A throwaway DBA account performed the runbook's DBA grant step because the schema owner cannot inspect grants on other accounts. The encrypted backup and restore used a scratch store on the Rocky test host, a temporary write-only `rrsync -wo -no-del` key, and a throwaway custodian GnuPG key. The repository's `cya-backup-full`, `cya-backup-binlog`, and `cya-restore` were unchanged.

**Synthetic history.** `tools.rehearsal_history.generate(vehicles=3, items=60, days=21)` recorded 3,780 checks (3,728 Pass, 40 Fail, 12 Unable to Inspect), 45 closures, and 3,960 obligations. The history occupied 112.8 MB; generation took 13 min 19 s.

| Step (UTC) | Result |
|---|---|
| Full backup | 03:49:00–03:49:03; 3,643,364 bytes encrypted; shipping starts at log 000002 |
| Phase A: 60 checks on vehicle 1 using the runtime account | 03:49:04.4–03:49:10.5 |
| Chosen stop instant | 03:49:12 |
| Phase B: 60 checks on vehicle 2 | 03:49:15.8–03:49:22.2 |
| Binlog ship | 03:49:22.4–03:49:23.6; log 000002 uploaded |
| Restore into a new database to the stop instant | Full load 29 s, log replay under 1 s, 29.5 s total |

**Cutoff and schema checks.** Counts and SHA-256 over each row's id and recorded instant before the stop matched the source exactly. The restored database held 171 migrations and no rows at or after the stop instant; the source had the expected post-stop rows from Phase B.

| Table | Rows before stop, source and restored | Source rows at/after stop | Restored rows at/after stop |
|---|---:|---:|---:|
| `check_record` | 3,840 | 60 | 0 |
| `audit_event` | 3,976 | 60 | 0 |
| `obligation` | 3,960 | 0 | 0 |
| `deficiency_event` | 99 | 2 | 0 |

**Post-restore verification.** All 301 triggers used the existing schema-owner DEFINER; binary logging and `log_bin_trust_function_creators=1` were on, the format was `ROW`, and the database used `utf8mb4_unicode_ci`. `migrate --check` exited 0. `verify_audit_schema` verified 76 append-only and 80 command-guarded tables; `verify_audit_runtime` passed; `check --fail-level WARNING` reported no issues. The runtime account's UPDATE, DELETE and TRUNCATE attempts on `check_record` and `audit_event` were refused with 1142. Schema-owner UPDATE and DELETE attempts were refused with 1644 inside rolled-back transactions; row counts stayed unchanged.

`rebuild_obligation_projection --dry-run` reported `Different: 0; verified: 3960; writes: none` (43 s). A subsequent write of 60 checks through the audited command succeeded on the restored database.

**What this does not establish.** The 29.5 s result is not a realistic-size RTO measurement. The realistic-size result remains the 2026-11-09 run documented above: 2.07 GB, 129,000 obligations, 81 migrations, and 270 s to restore. This current-schema rehearsal did not test B2 transport, the real custodian/operator roles, a restore host separate from the primary, custodian-side retention pruning (DEP-8), or the live DEP-12 gate.

**Cleanup (DEP-9).** Both instances, all data and accounts, environment files, keys, scratch code and store were removed. No `rr-*` unit remained, the store host's `authorized_keys` was byte-identical to before, and the application's database and service stayed active.

## B2 transport rehearsal evidence, 2026-12-02 UTC

Tester: Claude (Anthropic), owner-authorized, using synthetic data and throwaway database and GnuPG credentials only ([issue #7 record](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7335059037)). This was the first live run of the `STORE_TYPE=rclone` profile against the owner-controlled Backblaze B2 account.

**Setup.** A throwaway MariaDB 11.8.6 primary and restore instance, with row-based binary logging, ran on the same Ubuntu test host and were separate from the application's database; the application database and service stayed active. The synthetic database had one table. A throwaway custodian GnuPG key encrypted the backups. The owner's write and restore keys were in separate root-only mode-`0600` rclone configs; the keys were not displayed or copied. The restore key was restricted to listing and reading. rclone 1.60.1 came from Ubuntu's repository. The repository's `cya-backup-full`, `cya-backup-binlog`, `cya-backup-upload` and `cya-restore` at `2a3ce5e` were used unchanged with `STORE_TYPE=rclone`, a fresh `BACKUP_SOURCE_ID` and a rehearsal-only prefix.

| Step (UTC) | Result |
|---|---|
| Full backup with write key | 04:33:50.0–04:33:50.8; 1,493 bytes uploaded; shipping starts at log 000002 |
| Ship 1 and ship 2 | 04:33:56.4–04:33:58.4 (log 000002) and 04:34:04.2–04:34:05.1 (log 000003) |
| Chosen stop instant | 04:34:06; rows 1–60 were committed before it |
| Ship 3 | 04:34:13.8–04:34:15.3 (log 000004, containing rows 61–80) |
| Restore from B2 with restore config to the stop instant | Full load 2 s; replayed logs 000002–000004; 2.6 s total; rows 1–60 present and contiguous, with none after the stop |

**Key separation.**
- The write key could not list or read the rehearsal prefix; listing outside the prefix was also refused (403). An rclone delete attempt failed during its object lookup and left the object in place. Because rclone looks up an object before deleting, this was not a direct test of a raw `DeleteObject` request.
- The restore key could list and read the rehearsal prefix, but a delete attempt was refused (403).
- Object names included the source ID, timestamp and UUID; restore selected the newest full backup and only that source's consecutive log chain.

**Limits.** This one-table run measured transport and cutoff correctness, not realistic-volume RTO. The restore ran on the same host as the throwaway primary. It did not test transfer-failure recovery, real custodian/operator roles, custodian-side retention pruning (DEP-8), production stale-backup alerts, or the live DEP-12 gate. The observed rclone 1.60.1 was not selected as the production pin; review and pin a production release before enabling backups.

**Cleanup.** The local instances, data, temporary GnuPG key and rehearsal files were removed; no rehearsal unit remained and the application's database and service stayed active. The owner removed the dedicated B2 rehearsal prefix and its four objects; a restore-key listing then returned zero objects. The restore config and rehearsal write-config copy were removed from the backup host. A root-only production write config remains staged, but no production `backup.conf`, service or timer is enabled. The restore config is held off the backup host.

## Separate-host B2 restore at one-month volume, 2026-12-02 UTC

Tester: Claude (Anthropic), owner-authorized. Synthetic data and throwaway database, storage and GnuPG credentials only. See the full [rehearsal and teardown record on issue #7](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7356135811) and [cleanup confirmation](https://github.com/JustApu/CheckYourAmbulance/issues/7#issuecomment-7356486536).

**Procedure.**

1. On the Ubuntu source host, start an isolated MariaDB 11.8.6 instance using row-based binary logging and a socket separate from the application database. Generate synthetic data for five vehicles, 150 checklist items and 30 days. Do not change the application database or its service.
2. On the separate Rocky restore host, install MariaDB 11.8.9 in an isolated directory and socket, leaving the website's MariaDB 10.11, nginx and contact handler untouched. Generate a throwaway GnuPG custodian key on this restore host and place only its public key on the source. For this run, the restore host used rclone 1.75.2 (EPEL); the Ubuntu source used 1.60.1 (Ubuntu repository).
3. Use a rehearsal-only B2 prefix and source ID. Upload with a staged write-only rclone config on the source; use the distinct owner-supplied list/read restore config only on the restore host. The write key's listing attempt is expected to be refused. Run `cya-backup-full`, write synthetic checks before and after a recorded stop instant, then run `cya-backup-binlog` to ship the closed log.
4. From the separate restore host, run `cya-restore backup:<bucket>/<prefix> <throwaway-GnuPG-home> <source-db> <new-target-db> '<stop-UTC>' <restore-rclone-config>`. Validate the point-in-time cutoff and row fingerprints, schema/runtime verifiers, migration check, append-only guards, projection comparison and a new audited write.
5. Tear down both isolated database instances, synthetic data, accounts, configs and throwaway keys. Have the bucket owner delete the rehearsal prefix; use the restore key to confirm the prefix and bucket are empty, then remove the restore config and rclone from the restore host. Keep production backup config and timers disabled until first-real-agency go-live.

**Measured run.** The dataset contained 22,174 Pass, 260 Fail and 66 Unable to Inspect checks, plus 262 closures; the tables occupied 506 MB. Generation took 6,556 s. The full encrypted backup uploaded 22,344,907 bytes in 15 s. After 150 checks on vehicle 1, the stop instant was recorded at 19:16:07 UTC. Another 150 checks on vehicle 2 were written and binary log 000002 shipped. Restoring from B2 on the Rocky host took 85 s by the script (88 s wall clock including download).

Before the stop instant, row counts and SHA-256 fingerprints over each row's id and recorded instant matched exactly across all four tables. No rows recorded at or after the stop instant appeared in the restored database:

| Table | Rows before stop | Source rows at/after stop | Restored rows at/after stop |
|---|---:|---:|---:|
| `check_record` | 22,650 | 150 | 0 |
| `audit_event` | 23,094 | 150 | 0 |
| `obligation` | 23,250 | 0 | 0 |
| `deficiency_event` | 593 | 6 | 0 |

All 301 triggers had the expected schema-owner DEFINER. Binary logging, `log_bin_trust_function_creators=1`, `ROW`, `utf8mb4` and `utf8mb4_unicode_ci` were confirmed. `migrate --check`, `verify_audit_schema` (76 append-only and 80 command-guarded tables), `verify_audit_runtime` and `check --fail-level WARNING` passed. Runtime and schema-owner update/delete attempts were refused (1142 and 1644); row counts were unchanged. `rebuild_obligation_projection --dry-run` returned `Different: 0; verified: 23250; writes: none` in 320 s. A further 150 audited checks succeeded.

**Limits and teardown.** This is a one-month synthetic restore, not a full-year measurement. Real custodian/operator roles, B2-side retention/pruning (DEP-8), and the live DEP-12 gate, including confirming the production backup-age alert once backups are enabled at first-agency go-live (#8's implementation and rehearsal are complete), remain untested. The owner deleted the rehearsal prefix; the restore-key listing confirmed zero objects in the prefix and bucket. Both hosts' rehearsal instances, data, keys and configs were removed. The application and website services remained active, and production backup timers/configuration stayed off.

## Docker diagnostic evidence, 2026-10-22 UTC

Tester: Codex (OpenAI). The owner authorized as much verification as possible
in Docker after checking [PR #54](https://github.com/JustApu/CheckYourAmbulance-archive/pull/54). Tested **[PR #54](https://github.com/JustApu/CheckYourAmbulance-archive/pull/54) candidate head
[`27acdb62713c3911b0404dd874fa00f825a2a962`](https://github.com/JustApu/CheckYourAmbulance-archive/commit/27acdb62713c3911b0404dd874fa00f825a2a962)**, based on main
[`3b3c3ec51f0bff5d2472a22b0293eac5dc54c5f9`](https://github.com/JustApu/CheckYourAmbulance-archive/commit/3b3c3ec51f0bff5d2472a22b0293eac5dc54c5f9). [issue #25](https://github.com/JustApu/CheckYourAmbulance-archive/issues/25)'s real-Workspace
verification and M1 exit are now complete, but this older candidate evidence
does not verify current main or the deployment host requirements in this issue.

The isolated network had Python, MariaDB and nginx containers and **no published
host ports**. Only synthetic identities, credentials and records were used.
The source was extracted into a private temporary directory; no runtime `data/`
was read. All lab containers, anonymous database volumes, network, temporary
dependencies/source, synthetic sessions and generated certificate/key were
destroyed afterwards. Downloaded image cache layers remain reusable and contain
no lab data.

| Component | Version / immutable image |
|---|---|
| Python image | `python:3.13-bookworm@sha256:073ffebb96ae4d0ed73ccad59f08c47bd84af8a79f5258130f8458ac50ad9ff4` |
| MariaDB | 10.11.19; `mariadb:10.11@sha256:0d0945c57f75b3a3b9ebe71aedaaad005fa5305054e8fca3d2e42a8c92b43b5e` |
| nginx | 1.30.6; `nginx@sha256:a7675fcee220f59b4a99f7098c06a0d5d999c2c0ee37c0211efb780536e5cb20` |
| Django | 6.1.2 from hash-checked `requirements/dev.txt` and `base.txt` |

Results:

- **Passed:** `ruff check .`, `ruff format --check .` (140 files), Django system
  checks and `makemigrations --check --dry-run`. The full offline Django suite
  ran **295 tests, OK, 54 skipped**, with `CYA_DB_SECURITY_TESTS=1` against the
  disposable DBA server. The skip count includes pending scenario contracts;
  it is not a production-readiness count. Tool tests: 55 OK. Offline audit and
  authorization helper discovery under `tests/`: 29 OK.
- **Passed:** migrations with a separate schema-scoped owner without SUPER,
  with binary logging and `log_bin_trust_function_creators=1`; schema verifier
  confirmed three existing guarded append-only tables. No global creator
  privilege was granted to the runtime account.
- **Observed and handled:** the schema owner's grant preview failed because
  that narrow account could not inspect another account's grants. The separate
  disposable DBA channel performed preview/apply, then repeated apply safely.
  Both owner-mode selection and actual DBA capabilities are needed for grant
  installation; do not broaden the application account to make it work.
- **Passed:** fresh runtime privilege verification and ordinary Django checks.
  Runtime UPDATE and DELETE on synthetic audit rows were refused with error
  1142; the owner's corresponding attempts were rejected by the append-only
  guards with error 1644. Runtime verification passed again after DB restart.
- **Passed:** database restart preserved binary logging, trust=1 and MIXED log
  format; zero missing trigger definers. Repeated migrations found no work and
  schema verification passed. Rotating the synthetic schema-owner password
  without changing its identity preserved guards and runtime access.
- **Passed with diagnostic fixtures:** nginx configuration validation, HTTPS
  using a locally trusted one-day synthetic certificate, unknown-host rejection,
  and bounded proxy rate limiting (429 observed). No public certificate issuance,
  automated renewal or application-level rate limiting was demonstrated.
- **Baseline gap reproduced:** through a TLS-terminating proxy the unchanged
  app reported the request as insecure and rejected an HTTPS-origin form POST
  with 403. Deployment checks also reported missing HSTS and HTTPS redirect
  (security.W004/W008). A short synthetic lab signing key additionally triggered
  W009; this is a fixture limitation, not evidence about a production secret.
- **Passed with an explicit test-only settings overlay:** setting
  `SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https")`,
  `SECURE_SSL_REDIRECT=True` and `SECURE_HSTS_SECONDS=300`, with nginx overwriting
  forwarded protocol, made HTTPS recognition and CSRF work; spoofed client
  protocol was overwritten and HSTS was observed. Missing CSRF was refused.
  Runtime credentials served the Administrator form and committed a role change;
  identical replay succeeded and changed-intent replay returned 409. A Crew
  history request was denied and signed-out users were redirected. SQL counts
  confirmed one grant, one receipt and one success audit for the original write.
  These checks passed again after DB restart and owner password rotation.

The diagnostic HTTP instances used Python's standard-library `wsgiref` server
as UID 1000, **not a production server**. They were separate baseline and overlay
instances, not a verification of DEP-2's production process model. Inter-container
listeners used a private bridge, not the prescribed loopback/Unix-socket host
topology. Synthetic sessions were created by the PR's stub HTTP harness; no
real Google calls were made. These distinctions prevent the diagnostic success
from concealing the baseline configuration failures.

The isolated export-limiter rehearsal passed on 2026-12-03 for the kit-library export and template routes using two temporary app processes and a shared Valkey store; the exact scope and schema-owner-role deviation are recorded above. The other two vehicle-file routes are covered by #379's automated tests. The live Ubuntu release predates #379, so applying the app layer to that service remains part of the later M6 release; deploying it now is not required for this M5 runbook. Production alert and backup jobs, agency schedule rules and checklists remain first-agency go-live work under #386. The certificate staging rehearsal, host-only firewall checks and #7 restore/recovery evidence are complete. At PR head `8d6240d5290cceb110238662e4c88cbbdb2e28af`, the documentation-only gate and independent security review passed; the review identified data/log hygiene scope and decision-attribution corrections ([review](https://github.com/JustApu/CheckYourAmbulance/pull/387#issuecomment-7366433713)). This follow-up addresses those factual findings; the revised head needs the exact-head docs gate and review before handoff. This
diagnostic pass changes no approved SPEC requirement and installs no overlay
or new dependency in the repository.

## Documentation consulted

Official documentation consulted 2026-10-21; confirm installed versions when
turning this draft into an executable host profile:

- [Django 6.1 deployment checklist](https://docs.djangoproject.com/en/6.1/howto/deployment/checklist/)
  and [ASGI deployment](https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/).
- [Django proxy SSL trust settings](https://docs.djangoproject.com/en/6.1/ref/settings/#secure-proxy-ssl-header).
- [MariaDB InnoDB buffer pool](https://mariadb.com/docs/server/server-usage/storage-engines/innodb/innodb-buffer-pool)
  (consulted 2026-11-03): online resizing and `innodb_buffer_pool_size_max`.
- [MariaDB binary logging of routines](https://mariadb.com/docs/server/server-usage/stored-routines/binary-logging-of-stored-routines)
  and [trust variable reference](https://mariadb.com/docs/server/ha-and-performance/standard-replication/replication-and-binary-log-system-variables#log_bin_trust_function_creators).
- [MariaDB server variables](https://mariadb.com/docs/server/server-management/variables-and-modes/server-system-variables#bind_address).
- [ACME challenge types](https://letsencrypt.org/docs/challenge-types/).
- [nginx request limiting](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html)
  and [WebSocket proxying](https://nginx.org/en/docs/http/websocket.html).
- uvicorn 0.54.0: the installed `uvicorn --help` and package source, checked
  2026-11-02, for every launch flag and the Unix-socket mode.
- [systemd environment and execution](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html).
- [Postfix basic configuration](https://www.postfix.org/BASIC_CONFIGURATION_README.html),
  [configuration parameters](https://www.postfix.org/postconf.5.html) and
  [TLS support](https://www.postfix.org/TLS_README.html) (checked 2026-11-30).
- [OpenDKIM upstream setup guide](https://github.com/trusteddomainproject/OpenDKIM/blob/master/opendkim/README)
  and [sample configuration](https://github.com/trusteddomainproject/OpenDKIM/blob/master/opendkim/opendkim.conf.sample)
  (checked 2026-11-30).
- Ubuntu 26.04 [OpenDKIM package](https://packages.ubuntu.com/resolute/opendkim),
  [installed file list](https://packages.ubuntu.com/resolute/all/opendkim/filelist), and
  [`opendkim-genkey` manual](https://manpages.ubuntu.com/manpages/resolute/man8/opendkim-genkey.8.html)
  (checked 2026-11-30); EPEL 9
  [OpenDKIM tools package](https://packages.fedoraproject.org/pkgs/opendkim/opendkim-tools/epel-9.html)
  (checked 2026-11-30).
