# MCP production pilot — activation preparation (TKT-137)

## Status

External synthetic validation succeeded with the isolated fixture: all eleven
read tools, direct private/foreign denial, durable tool auditing, natural
credential expiry and explicit reconnection, client disconnect revocation,
and independent revoked-token rejection over HTTPS. These are owner-observed
test results, not production approval. The production routes are still disabled.

This increment adds a bounded exact user/workspace eligibility policy to
consent, code/grant issuance, credential verification and guarded reads. The
existing development-only OAuth, transport and maintenance gates are unchanged.
No production route, secret, DNS, deployment or database change is included.

## Eligibility

`MCP_PRODUCTION_PILOT_PAIRS` is an environment-owned JSON array of exact pairs,
each containing two positive integer IDs: user ID, then workspace ID. The
default is empty; for example `[[2,17]]` is a fictitious configuration.
At most 16 pairs are accepted. Do not commit real IDs or deployment settings.
Development behavior is unchanged; unknown environments deny MCP policy
access. Production still requires live active account, explicit membership,
supported role, read-only scope, credential and data privacy checks. No
cross-product of independently allowed user and workspace IDs is permitted.

This setting is **not an activation flag**. It is a prerequisite for a later
production HTTP adapter. Keep it empty on deployed hosts until approval.
Changing or removing eligibility is not a durable revocation operation:
before re-adding a removed pair, invalidate its grants, unconsumed codes and
pending consents through the authoritative lifecycle service. Apply changes
consistently across all replicas with a controlled rollout, not runtime reload.
Review reactivation and rollback semantics before enabling production.

## Remaining activation gates

- Verify actual private deployment topology, environment label, runtime image,
  PostgreSQL driver/migration alignment, backups/restore and rollback.
- Choose an explicitly separate production MCP host and bounded listener or
  equivalent dedicated path/host boundary. No normal application routes on
  that host beyond required authentication and consent. Verify trusted proxy
  transport, origin bypass prevention, TLS, secure host-only cookies, exact
  client registration/callback, no request/credential logging and no caching.
- Introduce separately gated production OAuth/transport configuration without
  weakening development gates. Review anonymous login/OAuth admission and
  database budgets, per-process limits and replica counts, maintenance and
  retention, monitoring, emergency shutdown and durable revocation.
- Confirm one initial approved subject/workspace, explicit consent and AI
  privacy settings, and a distinct client registration. Do not reuse fixture
  database, secrets, cookies or grants.
- Run exact-head regressions and disposable PostgreSQL end-to-end validation
  through the actual production-mode adapter before approval. Verify denied
  users/workspaces, allowlist removal, expiry, revocation, audit and rollback.
- Obtain separate owner approval before any production routing, migration or
  data access. Writes remain out of scope.


## Dedicated production listener candidate

The normal Telaryn ASGI app cannot activate production MCP even if the
production flag is present. The dedicated `python -m app.mcp_production`
entry point alone installs the production application marker, minimal OAuth
routes, a restricted login route and the read-only MCP transport. It has no
normal API, documentation, reload, health, or AI review endpoints or workers.
The default container entry point is unchanged. No listener is deployed by
this source change.

Separate production configuration (all values are operator-owned, not checked
in): `MCP_PRODUCTION_ENABLED` (default false), `MCP_PRODUCTION_ISSUER`
(canonical HTTPS mcp subdomain), `MCP_PRODUCTION_CLIENT_ID`,
`MCP_PRODUCTION_REDIRECT_URI` (exact callback-specific ChatGPT URI) and
`MCP_PRODUCTION_PILOT_PAIRS`. Require environment production, all development
MCP flags and registration fields off/empty, secure host-only
`__Host-telaryn_mcp_session` cookie, frontend origin exactly the issuer,
local auth, no AI provider/key or access request intake, and
PostgreSQL/psycopg with TLS hostname verification (sslmode=verify-full).
The browser consent session uses a distinct token namespace and ten-minute
expiry; normal browser authentication rejects it, and consent rejects normal
browser tokens. Login only issues a session for a currently eligible owner.
Workspace consent remains explicit.

Startup verifies current migration heads using a bounded OAuth database pool.
The resource transport has its own existing bounded pool. Both have four
connections maximum, no overflow and SQL timeouts. One worker/replica for
the pilot. OAuth ingress reuses the fixture limits and excludes the normal
session endpoint. Access logging is disabled in the entry point; deployment
must also suppress sensitive ingress, exception and database telemetry.

The wrapper checks exact host, HTTPS forwarding marker, method, raw path and
request limits. **It does not authenticate the ingress proxy.** Before any
deployment, demonstrate that only the trusted private ingress can reach the
dedicated listener, and that it overwrites the scheme header and preserves
the canonical Host. Direct access via a public platform hostname must fail.
The production entry point binds only to IPv4 loopback (127.0.0.1:8000).
The trusted tunnel must be a sidecar in the same network namespace, with
platform ingress disabled and no published port. Do not configure platform
probes that target the replica network address on port 8000; they cannot
reach this listener. Verify startup and readiness from the shared namespace
and monitor the tunnel and external metadata endpoint after approval.
Confirm TLS, rate limits, cache bypass, logging and rollback in the actual
environment. Never expose the listener directly or use development flags
in production.

Remaining gates: production credential maintenance, operational revocation
and shutdown/re-enable procedure, synthetic PostgreSQL production-mode
end-to-end testing (with verified TLS), actual deployment configuration and
explicit owner approval. This PR does not activate production.


## Production operations candidate

The dedicated listener can opt into `MCP_PRODUCTION_MAINTENANCE_ENABLED=true`
(default false). It uses the existing transactional schedule and the bounded
OAuth pool; it finishes its current batch on graceful shutdown. Credential
cleanup retains the 24-hour grace period; automatic audit deletion is not
enabled in production. No maintenance route is exposed. Monitor bounded
maintenance success/failure diagnostics and audit storage. Keep the normal
application's development maintenance flags off. Approve retention separately.

Emergency stop or eligibility removal:
1. Block MCP ingress, stop **all** dedicated listener replicas and drain
   in-flight requests. Do not stop the ordinary Telaryn application.
2. With the same verified production listener configuration in a one-shot
   private operator process, run
   `python -m app.mcp_production revoke-subject --user-id <ID> --confirm-listener-stopped`.
   Use the exact reviewed subject ID; this intentionally invalidates all MCP
   grants, unconsumed codes and pending consent for that subject (all workspaces).
   The confirmation is an assertion, not a process-state check. No ordinary
   browser session or workspace membership is changed. Keep the listener
   stopped if the command fails. Repeat for each affected subject, including
   removed pilot subjects; do not rely on the current allowlist to identify
   every affected account. Verify the subject_invalidated audit events and
   credential state using metadata only.
3. Keep ingress blocked and the listener stopped for at least ten minutes
   after the last possible login/request completion, so existing short-lived
   consent browser sessions and handoffs expire. Never restore an old database
   snapshot containing live grants without invalidating them first.
4. Remove affected eligibility and redeploy configuration consistently.
   Re-enable only after review and explicit approval; require fresh consent.
   Existing grants do not become permanently revoked just because a flag
   or allowlist was changed.

The command is a trusted operator CLI, not an authenticated administrator
HTTP endpoint. Its audit actor is internal; record the human operator and
approval in the private deployment runbook. The command never prints raw
credentials or database connection details.

CI production-mode smoke uses the existing disposable synthetic PostgreSQL
stack, switches off its development listener, installs a generated local CA
and hostname-bound server certificate, and starts the actual production
entry point with TLS verify-full. It runs the eleven-tool smoke and revocation
flow using a distinct fictitious client/issuer and confirms encrypted server
connections. It never contacts ChatGPT or production infrastructure. This
does not prove real Azure/Cloudflare origin isolation or edge configuration.

The production-mode CI smoke now models a sidecar sharing the listener's
network namespace, with no published port, and verifies that an independent
container on the same Docker network cannot connect to port 8000. This is
local isolation evidence, not proof of the live Azure deployment.


## Restricted production database identity

The pilot uses a fresh, non-owner login role named `telaryn_mcp_runtime`;
never reuse the database administrator or migration role. The trusted DBA
creates the role with no memberships, administrative privileges, ownership
or schema/database CREATE permission, then reviews and applies
`app/db/mcp_runtime_permissions.sql` in a single transaction. Do not put
passwords in this script, source, logs or command-line arguments. Store the
separate verified-TLS connection in the private secret store.

MCP browser-session digests use a non-hex namespace containing a full
SHA-256 digest. PostgreSQL's restrictive row policy prevents this role
from reading or inserting ordinary session rows; even an older ordinary
backend performs only hex-digest lookups. Other application roles retain
their existing access. No schema migration is needed. The production
listener checks role identity, RLS and selected effective privileges at
startup. CI runs the actual production OAuth/read flow with this role and
negative permission checks. Database table-level SELECT privileges still
allow the role to read all rows in the granted tables (including password
hashes needed by local authentication); per-workspace and AI visibility
are enforced by the application, not database RLS on project data.
The runtime can insert MCP credential/audit rows and lock user/session
records; this is not a read-only PostgreSQL role. Review any further
privilege changes and do not grant blanket schema/table permissions.
