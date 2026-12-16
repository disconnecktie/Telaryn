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
Use internal TCP readiness/liveness probes only. Confirm TLS, rate limits,
cache bypass, logging and rollback in the actual environment. Never expose
the listener port directly or use development flags in production.

Remaining gates: production credential maintenance, operational revocation
and shutdown/re-enable procedure, synthetic PostgreSQL production-mode
end-to-end testing (with verified TLS), actual deployment configuration and
explicit owner approval. This PR does not activate production.
