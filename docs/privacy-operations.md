# Privacy operations: mail logs, privacy requests and providers

Non-normative. Records, for [issue #339](https://github.com/JustApu/CheckYourAmbulance/issues/339), how CheckYour operates the privacy commitments in the CheckYour Privacy Policy (CheckYourWebsite `privacy.html`, last updated December 1, 2026) that are operational rather than application features. `SPEC.md` remains authoritative; application-side commitments are in [privacy commitments](privacy-commitments.md).

Where the Privacy Policy or Terms of Service answer a question, this document follows them (owner direction, 2026-12-01). What they leave open is listed under [open questions](#open-questions-saved-for-later); do not fill those in from this document's wording.

## Mail logs and queues

**Hosts covered.** Every mail host CheckYour runs:

| Host | Mail software | Status |
|---|---|---|
| Website contact-form host (www.checkyour.org) | Postfix, loopback only, plus the contact handler | Interim host; limits applied 2026-12-01 |
| Application host, which is also the default relay (#338, SPEC 8.7.0 DEP-13) | Postfix and OpenDKIM, loopback only | The Ubuntu host the owner selected as the initial production server ([#6](https://github.com/JustApu/CheckYourAmbulance/issues/6), 2026-11-30); limits applied 2026-12-01. Apply them again on any replacement host (runbook, "Moving to a replacement host") |

Mailboxes that receive mail (the team inbox for the contact form, operator and deputy mailboxes) are on CheckYour's own mail server (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)), not on the two hosts above; see the provider inventory below.

**What is logged.** Postfix logs, per message: a queue id, sender and recipient addresses, size, relay, delay and delivery status (`from=`, `to=`, `relay=`, `status=`, `dsn=`, `size=`, `delay=`). OpenDKIM logs signing results. Neither logs subjects or bodies. Keep it that way: never set `header_checks` or `body_checks` actions that log content (`WARN`, `INFO`), `always_bcc`, `debug_peer_list`, or OpenDKIM debug options on these hosts. The contact handler does not log the form contents or the sender's address (CheckYourWebsite PR #9).

**Retention (owner decision, 2026-11-30).**
- Persistent systemd journal: no entry older than **90 days**, plus a size cap that preserves free space. journald removes only archived files and rotates only when it writes, so its own settings cannot bound a quiet host ([journald.conf](https://www.freedesktop.org/software/systemd/man/latest/journald.conf.html#MaxRetentionSec=)). Two pieces together give the bound:
  - [`deploy/mail/cya-journal-retention.service`](../deploy/mail/cya-journal-retention.service) and its [timer](../deploy/mail/cya-journal-retention.timer) force a rotation every day and then remove archived files older than 87 days. Daily files mean the oldest entry stays under 90 days, with a day's margin. `Persistent=true` runs a missed pass at the next boot.
  - [`deploy/mail/60-cya-retention.conf`](../deploy/mail/60-cya-retention.conf), installed as `/etc/systemd/journald.conf.d/60-cya-retention.conf`, applies the same 87-day limit and daily files whenever journald rotates on its own, and caps disk use.
- Rotated syslog files, where the host writes them (Rocky writes `/var/log/maillog` and `/var/log/messages` through rsyslog; Ubuntu 26.04 is journal-only): no entry older than **90 days**. Rocky rotates these weekly and keeps 4 old files (`weekly`, `rotate 4` in `/etc/logrotate.conf`), so the oldest entry is about 5 weeks old. `maxage 82` in the rsyslog logrotate block is a backstop if the rotation count is raised: a rotated file is removed 82 days after its last write, and it holds at most a week of entries.
- Mail queue: undelivered mail and bounces expire after **5 days** (`maximal_queue_lifetime` and `bounce_queue_lifetime`, already in [`main.cf.example`](../deploy/mail/main.cf.example)).
- This is separate from the five-year default discussed for agency records, and from backup retention (SPEC DEP-8).

Steps and verification commands: the runbook's [mail-host log retention](deployment-runbook.md#mail-host-log-retention-issue-339).

**Verified on the test hosts, 2026-12-01 UTC.** Both hosts had persistent journals of about 240 MB, no retention limit, and Postfix queue lifetimes of 5 days. After the change, `systemd-analyze cat-config systemd/journald.conf` shows `Storage=persistent`, `MaxRetentionSec=87day`, `MaxFileSec=1day`, `SystemMaxUse=1G` and `SystemKeepFree=15%` on both (first applied with 90 days and weekly files, tightened the same day after review). `cya-journal-retention.timer` is enabled on both, and a manual run of its service rotated the journal and completed successfully. On the Rocky host, `logrotate -d` accepts `maxage 82` for the rsyslog files, and `/etc/logrotate.conf` has `weekly` and `rotate 4`. In the last 30 days of Postfix, OpenDKIM and contact-handler logs on both hosts, only envelope keys appear, and no line contains a subject or body. Neither host has `header_checks`, `body_checks`, `always_bcc` or `debug_peer_list` set. The oldest journal entries (2026-11-02 and 2026-11-09) were still inside 90 days, so nothing was deleted yet.

## Privacy requests

**What the Privacy Policy commits to.** Agency users direct requests about agency records to their agency administrator. Anyone may send a privacy request to CheckYour through the CheckYour contact form. CheckYour will "verify and respond to requests and provide an appeal process as required by law". In attributed agency history, corrections are new entries and the originals remain. Nothing below adds to those commitments.

**Roles.** The owner adopted the working procedure below on 2026-12-05 ([#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)), with the changes that SPEC TEN-16 requires.

| Role | Who | Does |
|---|---|---|
| Privacy contact | the CheckYour **Technical Support team** (owner decision, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)), reached through the CheckYour contact form (Privacy Policy, "Your choices and requests" and "Contact") | Manages privacy requests sent through the contact form, including appeals, and verifies, responds and provides an appeal process as required by law (Privacy Policy). The request log is the support tickets classified *privacy* (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)), kept in the application's system-administration console (SPEC 12.1.0 TEN-16, [#425](https://github.com/JustApu/CheckYourAmbulance/issues/425)). Only system administrators can work tickets, so the team members who handle requests need system-administrator access (TEN-8). Not in operation until TEN-16 is in production |
| Agency administrator | Each agency's designated administrator | Receives requests about that agency's records (Privacy Policy) and manages the agency's users, roles and records (Terms). Points the requester to the CheckYour contact form for any request about data the agency does not control, rather than forwarding it (owner decision, 2026-12-06) |
| Operator | Whoever runs the hosts | Carries out host-side actions the privacy contact asks for (for example, finding mail-log lines for an address), and reports what was done |

**Working procedure (adopted by the owner, 2026-12-05, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)).** These steps are how the Policy is met in practice. They are internal practice, not a commitment to requesters beyond the Policy.
1. **Receive.** Privacy requests are accepted only through the CheckYour contact form, as the Privacy Policy says (owner decision, 2026-12-06). A message sent through the form becomes a ticket on its own (TEN-16 intake). Classify it *privacy* the same day. The ticket keeps the date received, the requester and the message; record the request type, and the agency if one is involved, in a note. Tickets live in the application's system-administration console, never in GitHub. A request that arrives another way, for example by email or forwarded by an agency administrator, is not logged as a request: reply to whoever sent it, asking that the requester submit it through the contact form (for a forwarded request, that reply goes to the agency administrator, who passes the form link on), and handle it once it arrives there.
2. **Sort.** Decide whose data it is:
   - *Agency records* (vehicles, checks, deficiencies, explanations, audit history, and the user's role history within an agency): the agency controls these. Refer the requester to their agency administrator and tell the administrator, unless the request is the administrator's own. CheckYour acts on agency records only at the agency's direction or as required by law.
   - *CheckYour's own data* (contact-form correspondence, mail-host logs, website access logs, and support records): the privacy contact handles the request.
   - *Both*: split it and say so in the reply.
3. **Verify.** Confirm the requester controls the email address involved, by replying to that address. For a request about an agency user account, also confirm with the agency administrator. Do not disclose anything before verification.
4. **Act**, by type:
   - *Access or copy*: for CheckYour data, send what is held: correspondence, and mail-log lines for the address (sender, recipient, time and status only) while they still exist under the 90-day limit. For agency records, the agency administrator provides reports.
   - *Correction*: CheckYour data is corrected directly. In agency records that form attributed history, a correction is a new entry and the original stays (Privacy Policy; SPEC append-only history rules). The agency administrator makes it.
   - *Deletion*: correspondence is kept for its ticket's retention period, three years from the ticket's last event unless the *privacy* classification's period is changed (TEN-16). Once a reply has been sent on a ticket, which every privacy request receives, neither the ticket nor its content can be deleted before that period ends; say so in the reply. Only a ticket classified *spam* with no reply sent can be deleted. Mail-host logs expire on their own within 90 days; deleting individual lines early is not done. Attributed agency history cannot be deleted while the agency's service continues (Privacy Policy; for prohibited information entered by mistake, see the last item below, #337). Closed agencies follow offboarding (#335) and backup expiry (#336).
   - *Withdraw consent or opt out*: CheckYour sends only transactional email and does no profiling, sale or targeted advertising. An agency user who no longer wants an account asks the agency administrator to end their roles.
   - *Prohibited information entered by mistake*: follow the Privacy Policy. Tell the agency administrator, restrict further disclosure where possible, and make no promise of removal or of a response deadline.
5. **Reply** to the requester with what was done, what was not and why, and how to appeal.
6. **Appeal.** The requester replies to say they disagree. Someone other than the person who made the first decision reviews it where possible, and replies with the result and, where the law requires, how to contact the relevant authority.
7. **Close.** Record the outcome and dates in a note on the request's *privacy* ticket, then close it. The ticket stays for the *privacy* classification's retention period (three years from its last event by default) and is then removed by the retention job (TEN-16).

**Response times and appeals.** The Privacy Policy sets no fixed deadline. CheckYour verifies, responds and provides an appeal process "as required by law", so the deadline and the appeal follow the law that applies to each requester. Target times stay vague on purpose (owner decision, 2026-12-02): no internal acknowledgement or answer targets are set, and requesters are not given dates beyond what the law requires. For prohibited information entered by mistake, the Policy and Terms promise no response deadline.

## Provider inventory

The Privacy Policy names these provider functions: identity and authentication, hosting, backup storage, security, uptime monitoring and email delivery. Each provider handles data under its own terms. Keep this table and the Privacy Policy consistent: when a provider is added, changed or chosen, update both. Do not record account names, IPs, keys or contracts here.

| Function | Provider | Data it handles | Where | Status |
|---|---|---|---|---|
| Sign-in (identity) | Google (OpenID Connect) | Stable account id, email, display name, hosted domain at sign-in; scopes `openid email profile` only | Google's infrastructure | In use |
| Application hosting | CheckYour, for now (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)): the Ubuntu host selected as the initial production server ([#6](https://github.com/JustApu/CheckYourAmbulance/issues/6), owner, 2026-11-30) | Everything the application stores, its logs, mail logs and queue (the app host is also the default relay) | United States (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)) | Selected; production use begins at M6 launch |
| Website hosting | Interim host run by CheckYour; Cloudflare Pages is the intended later host | Website access logs; contact-form messages in transit | United States, and wherever the provider operates (Privacy Policy) | Interim |
| Backup storage | Backblaze B2 (#328) | Encrypted database backups and binary logs (DEP-7: separate account, write-only operator key) | B2 region `us-east-005` (United States) (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)) | Bucket created; production backups start after the first real agency is created (owner, 2026-12-02) |
| Uptime monitoring | UptimeRobot (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)), plus the probe on an agency-controlled host (runbook, operations alerts) | The site address, response status and timing; operator and deputy alert addresses | United States, and wherever the provider operates (Privacy Policy) | In use for the website and the application test host |
| Email delivery (application) | CheckYour's own MTA on the app host (default, #338); an agency's own relay if it saves one | Recipient addresses and the fixed notification text; mail logs as above | The app host; the agency's relay where it chose one | Default path on test host |
| Email delivery and mailboxes (team inbox, contact form, alert mailboxes) | CheckYour's own mail server (owner, 2026-12-02, [#339](https://github.com/JustApu/CheckYourAmbulance/issues/339)) | Contact-form messages and replies; alert mail | United States, and wherever the provider operates (Privacy Policy) | In use |
| Support tickets (the privacy request log) | The CheckYour application itself: the system-administration console (SPEC 12.1.0 TEN-16, [#425](https://github.com/JustApu/CheckYourAmbulance/issues/425)); no outside provider | Contact-form messages, sender name and address, notes, replies, outcomes and appeals | The application host (United States) | Being built ([#425](https://github.com/JustApu/CheckYourAmbulance/issues/425)) |
| DNS | Cloudflare | Domain names and mail-authentication records (SPF, DKIM, DMARC); no personal data | Cloudflare's network | In use |

The Privacy Policy names providers by function only and says provider identities and processing locations may change, so a provider change needs no Policy edit unless it adds a new function or a new kind of data.

## Open questions (saved for later)

None open. A question that the Privacy Policy, the Terms or SPEC TEN-16 does not answer is listed here until the owner settles it.
