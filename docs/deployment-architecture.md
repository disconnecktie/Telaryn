# Telaryn — Deployment Architecture (Public Overview)

This is a **portable design reference**, not an inventory of any running
Telaryn environment. It intentionally omits resource identifiers, operator
identities, subscription or tenant values, direct administrative endpoints,
recovery identifiers, and environment-specific commands.

## Components

```text
 Browser
    |
    | HTTPS (public gateway, authenticated application routes)
    v
 Reverse proxy / frontend static assets
    |
    +--- /api --> FastAPI application
                        |
                        +--> PostgreSQL (private network)
                        |
                        +--> AI provider (optional; controlled disclosure)
                        |
                        +--> Email delivery (managed identity)
```

One possible deployment uses managed container hosting, private PostgreSQL,
managed identities, a secrets manager, centralized diagnostics, and
infrastructure-as-code. The exact services and names are environment-owned
configuration, not application source.

## Security principles

1. **Separate environments.** Development, staging, and production have
   independent data, sessions, secrets, network boundaries, and operational
   identities. Never import staging users or backups into production.
2. **No credentials in source.** Runtime secrets are obtained through approved
   secret management, preferably without long-lived static cloud credentials.
3. **Enforce authorization on the server.** Workspace access checks apply to
   read and write operations, including search and exports.
4. **Keep data and telemetry bounded.** Avoid user-authored work content,
   credentials, cookies, and AI raw payloads in operational logs.
5. **Preserve human control of AI changes.** A model can propose updates, but
   authoritative changes require explicit, reviewed user action.
6. **Validate recovery.** Backups without verified clean-environment restores
   do not establish a usable recovery posture.
7. **Use immutable release references.** Deploy tested image versions with
   a documented, tested rollback plan.

## Public access and private data

A deployment may expose public product and sign-in pages while keeping
workspace data behind Telaryn authentication and authorization. A public-facing
product does not imply public user data or permissive API access.

Applications must explicitly configure allowed origins, cookie security,
authentication, email invitation behavior, audit retention, private-feedback
access, and external AI-provider disclosure for each environment.

## Operational separation

The original private repository maintains deploy-specific environment runbooks
and infrastructure automation. Those are deliberately **excluded** from the
public source preview. Keep actual tenant/resource identifiers, privileged
identities, incident-response procedures, secret rotation evidence, and
recovery targets in an access-controlled operational system.

See [Operations overview](operations-overview.md) for a generic deployment
review checklist.


## Proposed MCP architecture — TKT-137 (design review, not approved)

### Decision and boundaries

Prefer an optional Streamable HTTP MCP adapter integrated with the Telaryn
application service boundary, with a separately configurable route and explicit
enablement (disabled by default). Keep the local synthetic experiment isolated.
Do not expose a second database API, reuse browser session cookies as MCP
credentials, or issue a global service-account token. A separately deployed
adapter remains an option if it can invoke the same authenticated application
services without token passthrough or privileged database credentials.
Deployment topology and authorization-server selection require review before
implementation. No production routing, resources, migrations or authentication
changes are authorized by this proposal.

### Delegated authorization

Use an established OAuth authorization-server implementation or provider after
evaluating compatibility with existing Telaryn identities and consent. Avoid
building a bespoke OAuth protocol implementation. The MCP resource server
validates access tokens, while Telaryn remains authoritative for grant state
and workspace membership. Implement authorization-code + PKCE S256, exact
registered redirect URI validation, issuer/resource binding, protected resource
metadata and appropriate HTTP authentication challenges. Evaluate client
registration (CIMD, DCR or pre-registration) against actual supported clients;
verify current ChatGPT tool security metadata and authentication error
requirements. Never forward a received access token to a downstream service
unless that token was issued for that service; prefer internal service calls
with validated context.

Consent must require an authenticated Telaryn user, explicit workspace selection
from current memberships, and an explicit set of requested permissions. The
connection is permanently bound to one user, one workspace, one client and one
environment/resource. Switching workspaces requires a new grant. Propose
independent grant revocation, short-lived access tokens, refresh rotation/reuse
detection if refresh is supported, and no tokens or authorization codes in logs.
A persisted grant or equivalent server-side authoritative state must be checked
on each operation; signature verification alone is insufficient for immediate
revocation or membership changes. Check the client identity, issuer, audience,
expiry, grant state, current active user, current membership, role and scopes.
Never infer a workspace from a missing claim or select the first membership.
Reject unauthenticated, invalid and insufficiently scoped calls by default.

Initial permission proposal: projects:read, tickets:read, tickets:write,
journal:read and journal:write. Default to read-only, grant write separately,
and map each tool to the minimum scopes; verify current role and resource policy
as well. No administrative, export-all, delete, workspace-switch or privacy
policy modification tools in the MVP. A connected applications interface
should display client, selected workspace, scopes and revocation controls.
Revoking an MCP grant must not revoke the normal browser session.

### Existing source review and required refactoring

- app/services/auth.py: AuthContext currently contains User, Workspace and
  AuthSession; browser authentication checks session validity, active account
  and membership. Its optional session workspace selection can fall back to
  the first membership. An MCP grant must never use that fallback.
- app/services/workspaces.py: request_workspace currently falls back to
  get_or_create_bootstrap_workspace for objects that are not AuthContext.
  activity_actor likewise has a legacy local-user fallback. Do not pass a new
  MCP context to these helpers without an explicit fail-closed refactor.
  Introduce a validated principal/context shared by service entry points or
  explicit authenticated adapters; do not fabricate a browser AuthSession.
  Preserve legitimate browser behavior; isolate legacy test/bootstrap paths.
- app/api/projects.py, app/api/tickets.py and app/api/search.py already
  constrain ordinary queries to a workspace. They are not automatically safe
  for AI disclosure: the manual export paths can include private work.
  Extract reusable application service operations where needed, rather than
  calling route functions with dummy dependency objects or duplicating writes.
- app/models/project.py and app/models/ticket.py store workspace-local numbers,
  opaque public identifiers and ai_context_enabled. Both local and public
  identifiers must be resolved within the grant workspace. Children must be
  resolved through their authorized parent; public identifiers are not access
  credentials. Do not accept workspace/user identity as tool arguments.
- app/models/workspace_membership.py stores membership roles; the model
  documents owner as the initial role. Do not assume future collaboration
  roles or infer permissions from possession of a workspace ID.
- app/services/project_review_context.py already filters AI-excluded tickets
  in project review. Apply an explicit external-AI disclosure policy to every
  MCP read/write, including titles, counts, pagination, search, child records,
  historical snapshots, journals and derived summaries. Deny AI-disabled
  projects and tickets (including tickets under disabled projects) by default;
  ordinary UI access does not override this restriction. Verify journal
  ownership and visibility before implementing journal tools. Return
  indistinguishable not-found errors for foreign/private resource identifiers.

### Writes, human approval and audit

All authoritative mutations use existing validation, transaction and lifecycle
rules; archived work remains view-only. A write scope is necessary but not
sufficient: preserve Telaryn's human approval principle. Use a server-enforced
proposal/approval mechanism for authoritative changes, bound to user, grant,
workspace, exact payload and resource version, with expiry and single-use
execution or idempotent replay. A model-supplied approval flag is not consent.
Evaluate a Telaryn-hosted confirmation flow before implementing real writes;
client confirmation UX alone is not a server authorization boundary.
Use transactional idempotency keyed by workspace, grant/user, operation and
request key; reject conflicting payload reuse, prevent duplicate mutations
under concurrent retry and keep mutation and idempotency/audit persistence
consistent. Record actor identity, workspace, connector/grant identifier,
operation, resource and outcome using existing activity semantics or an
explicitly reviewed extension. No raw secrets or private payloads in diagnostic
logs. Apply request size, rate and pagination limits; isolate caches and
sessions by authorization context and recheck policy before disclosure.

### Verification gates and negative tests

1. Local POC verified separately (PR #29); keep it loopback-only.
2. Review design, select OAuth implementation and confirm client registration
   and callback support; use a separate synthetic authenticated experiment
   with two or more users/workspaces, no real application data.
3. Verify unauthenticated/expired/revoked/wrong-issuer/wrong-resource tokens,
   missing scope, disabled user, removed membership and role changes fail
   closed. Verify browser sessions are neither accepted as MCP credentials nor
   revoked by disconnecting MCP. Prove no bootstrap fallback.
4. Test overlapping local numbers, foreign opaque IDs, child IDs, foreign
   project assignment, workspace override attempts, disabled AI context at
   project and ticket level, search/summary/count leaks, archived mutation,
   grant-specific caches, approval replay and concurrent idempotency. Include
   the same user authorized for two workspaces with a grant for only one.
5. Only after local security review, evaluate isolated HTTPS exposure with
   authenticated synthetic data, strict host/origin checks, rate limiting,
   separate environment credentials and a shutdown/revocation plan. No
   public tunnel to the unauthenticated local server.
6. Verify ChatGPT OAuth login, consent, discovery, read, write and revocation.
   DeepWiki proves anonymous tool connectivity on the owner's Plus account;
   it does not establish OAuth or write support on that account.
7. Implement real reads after isolation review; implement controlled writes
   only after approval design and transactional tests. Require exact-head CI,
   security review and owner approval before production deployment.

### Client compatibility review — 2026-12-12

The current OpenAI plugin authentication documentation describes OAuth 2.1
with authorization code + PKCE S256, protected resource discovery, issuer
metadata, and resource-bound tokens. Prefer CIMD where supported; evaluate
pre-registration as a controlled alternative for the initial test and DCR
only when required. Register the exact redirect URI shown in the actual
ChatGPT connection management UI, not a guessed static callback. Advertise
issuer-response support only if implemented for both successful and failed
authorization responses. Validate issuer, audience/resource, token lifetime,
scope and current local grant state. Use established OAuth libraries/provider
primitives and SDK token verification interfaces.

For tool-level linking, advertise per-tool OAuth security schemes and return
the documented authentication challenge metadata when applicable. Distinguish
HTTP-level 401 discovery from tool-level linking challenges; verify the chosen
custom-server connection mode with an actual client. No anonymous work-data
tools. The installed local SDK v1.30.0 is only a verified POC baseline; evaluate
the current maintained SDK and dependency/security compatibility before remote
deployment.

For multi-account support, consider an authenticated profile tool whose opaque
stable identifier distinguishes a Telaryn user/workspace pair, without
disclosing unrelated memberships or relying on an email address as identity.
The actual authorization grant remains the authority; a profile ID, tool
argument, conversation, or transport session ID cannot select a workspace.

First implementation increment (after design review): an isolated loopback-only
synthetic resource-server experiment with locally generated short-lived test
bearer credentials, two users and two workspaces, scoped tool calls, explicit
grant revocation, and membership change tests. This increment is not an OAuth
authorization server and does not establish browser consent, provider selection,
or ChatGPT authentication compatibility. Do not expose it remotely. Keep the
existing verified unauthenticated POC separate; avoid changes to production
auth, database schema, or runtime dependencies until the reviewed design calls
for them. Follow with a real standards-compliant OAuth test using a reviewed
provider, then external HTTPS synthetic verification.

### References and traceability

- OpenAI plugin authentication: https://developers.openai.com/plugins/build/auth
- MCP Python SDK authorization: https://py.sdk.modelcontextprotocol.io/run/authorization/
- MCP specification: https://modelcontextprotocol.io/specification/
- TKT-137: ST-003 design candidate; ST-010 authorization implementation and
  ST-006 security tests remain open. AC-003 and AC-014 through AC-021 remain
  unverified; AC-001, AC-004 through AC-013 likewise are not completed by
  this document. AC-002/ST-002 represent local connectivity only.

### OAuth provider feasibility decision (13 December 2026)

Owner selected Authlib for the local experiment, deferring Keycloak unless
future identity-management needs justify its separate infrastructure. This is
not approval to adopt a production authorization server. Authlib 1.9.11 is
the pinned feasibility candidate; its documented Flask server integration is
used only in the test experiment, not installed in the FastAPI application.
Keep grant, membership, permission and privacy policy provider-independent.

The isolated experiment under experiments/mcp_poc uses a predefined public
client, an exact callback, S256 PKCE, resource binding, explicit consent,
one-time expiring authorization codes, opaque access tokens and the existing
synthetic MCP resource server. Flask test fixtures inject authenticated
synthetic sessions; there is deliberately no runnable listener, real login,
OAuth refresh, dynamic registration, production migration or external
connection. The consent fixture endpoint is not a real Telaryn consent UI.
Code replay invalidates the corresponding synthetic access grant. Revocation
is exercised through the existing synthetic store, not an OAuth revocation
endpoint. Both authorization and resource stores are process-local.

Create a separate local Python virtual environment for the OAuth experiment
and run the three explicit test modules from experiments/mcp_poc:

```powershell
python -m venv "$env:TEMP\telaryn-mcp-oauth-venv"
$oauthPy = "$env:TEMP\telaryn-mcp-oauth-venv\Scripts\python.exe"
& $oauthPy -m pip install -r requirements-oauth.txt
& $oauthPy -m pytest check_mcp.py check_auth_mcp.py check_oauth_poc.py -v
```

The new test suite exercises metadata, code issuance, state/redirect binding,
PKCE, consent tampering/replay, resource and scope enforcement, code expiry
and replay, live membership checks and MCP token use. Owner-reported local verification at PR #33 implementation head
`45b5a23f7ea057ec88299279ec322e13cc71db54`: all 37 tests passed (15 prior
regression cases and 22 OAuth cases), with only the previously observed
Starlette TestClient dependency deprecation warning. Exact-head Source
Review CI (49105945716) and Private History Secret Audit (49105945708)
both passed. The explicit experiment tests were run locally, not by
ordinary root pytest discovery. The evidence update is documentation-only
and requires refreshed repository checks. All production acceptance criteria remain subject to their
original gates. A later increment must evaluate a supported FastAPI/ASGI
integration or separate reviewed authorization adapter, real authenticated
consent, durable transactional grants, refresh/revocation, safe logging,
TLS and current ChatGPT client registration/compatibility.

References: https://docs.authlib.org/en/stable/ and
https://developers.openai.com/plugins/build/auth .

### External synthetic OAuth verification gate (13 December 2026)

Baseline: PR #34 merged at `38aadeffc82f0a309608c81294ec3b78ba03669b`. Owner confirmed all 47
local regression cases and both live synthetic browser workflows. Post-merge
Source Review CI 49113359101 and Private History Secret Audit 49113359157
passed. Local authorization feasibility does not authorize remote exposure.

#### Candidate topology

Evaluate a temporary named Cloudflare Tunnel with a dedicated experimental
HTTPS hostname, a single loopback-bound gateway, and an isolated in-memory
synthetic OAuth/resource server. The hostname is operator-owned configuration,
not an identifier to commit to this public repository. Use a path allowlist
for OAuth metadata, protected-resource metadata, authorization/login/consent,
token exchange, revocation and /mcp. All other paths fail closed. Do not attach
the tunnel to the production gateway, existing unauthenticated POC or current
local OAuth launcher. Do not modify production DNS routes, identities,
database, credentials or infrastructure. No public access before review and
owner approval. An OpenAI Secure MCP Tunnel is an alternative for private
resource-server transport, but its OAuth authorization server still requires
separate reachability; it also requires appropriate Platform permissions
and an associated workspace.

#### Registration and protocol compatibility

Use the actual custom-plugin UI's OAuth configuration. Prefer a single
pre-registered client, with the exact callback copied from that connection's
management page, and a token authentication method supported by the client.
If the UI requires a confidential client, use independently generated
client credentials held outside source and Authlib's established client
authentication implementation. If a public-client registration is supported,
require PKCE S256. Require S256 in either case. Do not enable arbitrary
redirects, anonymous registration, broad client metadata fetching or
unverified callback URLs as a convenience. If the chosen mode is not
supported, stop and review CIMD or DCR separately. Do not advertise RFC 9207
issuer identification until every applicable success and error redirect
returns the exact configured issuer.

Replace hardcoded loopback identifiers with explicit validated HTTPS
configuration in a separate experimental launcher. The resource identifier,
authorization-server issuer and discovery URLs must agree exactly, including
paths and trailing slashes. Bind token grants to the configured client and
resource rather than the synthetic fixture defaults. Keep the current local
test behavior intact. Advertise exact supported methods, scopes and per-tool
OAuth security metadata; validate actual HTTP-level 401 challenge handling
with ChatGPT. Start in full OAuth mode rather than mixed anonymous discovery.
Keep refresh disabled for the first short-lived experiment; if the actual
client requires refresh, implement and test it separately rather than
silently widening the grant. Do not infer compatibility from local tests.

#### Pre-exposure review and tests

The current launcher uses the Werkzeug development server, fixed loopback
URLs, a local-only cookie configuration, and a synthetic bounded store.
These are not suitable for direct external publication. Before creating a
public route, implement and verify:

- Reviewed serving stack (no development server or debugger), single worker
  for shared ephemeral state, no public bind, explicit process lifetime and
  shutdown. Review maintained dependency versions and advisory results for
  the actual resolved experimental environment, including transitive packages.
- Exact host, path and method allowlists; controlled external HTTPS URL
  reconstruction independent of arbitrary forwarding headers. Reject
  unexpected Origin headers on MCP and cross-origin form submissions;
  enforce transport security and body/URL/concurrency/rate limits.
- Secure HttpOnly host-only cookies; no browser cookies accepted as MCP
  tokens. Require expiring server-side single-use login and consent
  transactions, nonce binding, exact redirect validation, and temporary
  random synthetic identity credentials. Prevent stale cookie replay.
  Bound credential attempts and all in-memory stores. No real login routes.
- TLS at edge, explicit origin configuration; no cache of auth or MCP
  responses; no diagnostic recording of codes, credentials, query strings,
  cookies or bearer tokens. Disable verbose OAuth and access logging.
- Authenticated MCP tools only. Resource/client/scope binding, current
  membership/role checks, independent revocation, private-resource filtering,
  overlapping identifiers and idempotent synthetic writes must remain
  effective under external URL configuration. Include rejection tests for
  wrong host/origin, wrong issuer/resource/client/callback, missing PKCE,
  invalid/expired/replayed grants and concurrent requests.
- Explicit operator-controlled lifetime, tested stop/cleanup procedure,
  no background service installation. Revoke grants by discarding the
  isolated process, stop tunnel, remove dedicated route and disconnect
  the test plugin. Never expose the local POC merely to troubleshoot.

Keep the existing 47-case regression suite and add external-configuration
and ingress tests. Perform a dependency audit and exact-head review before
any remote connection. Review the new launcher with local simulated HTTPS
requests first; TLS and actual proxy behavior must subsequently be checked
using the approved experimental route.

#### External acceptance evidence

1. Dedicated endpoint serves matching public metadata and rejects
   unauthenticated work-data calls; wrong origin/host and forbidden paths
   fail closed. No production routing or data changes.
2. Actual ChatGPT plugin links with OAuth, exact callback and workspace
   consent; discovery and authenticated identity/read tools succeed.
3. Two independent workspace grants return only their own visible synthetic
   records, including overlapping references. Verify negative foreign-ID
   and write-permission cases.
4. Explicit synthetic write scope permits a bounded test mutation and
   idempotent retry if the account/client supports it. Read-only grant
   cannot mutate. Never equate a client confirmation prompt with approval
   of an authoritative Telaryn write.
5. Revocation rejects later requests with the old grant. Record actual
   client errors/limitations, check disconnect behavior, stop experiment
   and remove route. Do not claim full ChatGPT compatibility until observed.

This is a design-only gate, not an externally runnable implementation or
deployment approval. No actual endpoint, tunnel, registration credentials
or account-specific callback has been created or collected. ST-001/AC-001
client feasibility remains open pending actual ChatGPT verification;
ST-010/ST-006 and authoritative application acceptance criteria remain open.

References (reviewed 13 December 2026):
- https://developers.openai.com/plugins/build/auth
- https://developers.openai.com/api/docs/guides/custom-mcp-server
- https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
- https://developers.cloudflare.com/tunnel/get-started/
- https://developers.cloudflare.com/tunnel/reference/origin-parameters/

### Phase 2: authoritative MCP authorization boundary (PR #43 candidate)

PR #42 merged at `fa5a5d39514b4a19368eadcc2eacbde4ff77e796`; both
post-merge workflows passed (Source Review CI 49163896068 and Private
History Secret Audit 49163896067). The owner confirmed the synthetic
origin and tunnel were stopped, the test plugin disconnected, and the
temporary public route and edge credential rule removed. Cleanup is
owner-reported; no independent infrastructure inspection was performed.

The first application integration increment introduces an internal
read-only membership policy using existing authoritative User,
Workspace and WorkspaceMembership tables. It requires explicit user
and workspace IDs derived from a future verified server-side grant,
a nonempty subset of supported read scopes and the required operation
scope. Current active account and exact workspace membership are
checked against the database each time, using scalar role selection
rather than cached relationships. Only the application's currently
implemented owner role is allowed; unknown roles and all write scopes
fail closed. Denials do not distinguish missing, foreign or disabled
identities. No bootstrap workspace fallback or fabricated AuthSession
is used. Existing browser session behavior is unchanged.

The new helper is not a credential verifier or an HTTP dependency and
does not itself prove that a supplied user ID was authenticated.
Never call it using client-controlled identity/workspace arguments.
It has no routes or production call sites yet. A later increment must
implement persistent, independently revocable grants, verify issuer,
client, resource, expiry and revocation before resolving this policy,
and bind service access to the resulting principal in the same request
transaction. Existing request_workspace legacy fallback must not be
used for MCP. Do not expose actual project/ticket tools until shared
service authorization and AI-context filtering are implemented and
tested. No new dependencies, migration, runtime configuration or
deployment changes in this increment.

New isolated application database tests (20 expected cases) exercise
explicit multi-workspace binding, foreign workspace denial, malformed
identity and scope rejection, read-only scope enforcement and current
account/membership/role changes. Owner-reported local verification at implementation head
`affc4a39e25bb1757882d6de41ccecda3c1ea5c6`: all 20 targeted authorization tests passed.
Full application suite: 282 passed, 4 subtests passed, 4 warnings,
91.96 seconds. Warnings concern the deprecated Python 3.12 SQLite
datetime adapter in existing workspace migration tests. No failures.
Exact-head CI passed: Telaryn Private History Secret Audit (49164512568); Telaryn Source Review CI (49164512621).
Refreshed checks are required for this evidence-only commit.
The existing 110-case synthetic suite remains separate evidence.

### Phase 2: persistent MCP grant foundation (PR #44 candidate)

PR #43 merged at `07fadf173ef914ec5a5b7ebd899bb65b5e03f1e1`;
post-merge Source Review CI 49167283857 and Private History Secret
Audit 49167283889 passed. The owner reported the successful 282-test
backend regression and 20 targeted policy tests.

Add a separate mcp_grants table and internal service. Each record
contains an exact user/workspace, issuer/client/resource, a nonempty
read-only scope subset, SHA-256 digest of a distinct high-entropy
opaque credential, issuance time, fixed 15-minute expiry and optional
revocation time. No raw token is persisted. The raw credential may
only be returned externally after successful transaction commit and
a future authenticated OAuth consent/code exchange. Never pass
client-controlled identities or binding configuration to issuance.
Verification resolves identity and workspace exclusively from the
stored grant; validates exact configured binding, timestamps, digest
and revocation; then reuses the authoritative read policy to verify
current membership, active account and permitted scope. Revocation
is idempotent and does not revoke browser sessions or other grants.
There are no routes, feature exposure, refresh credentials or new
dependencies. The internal token-based revoke helper is not a
public revocation endpoint or an account management UI.

The initial candidate migration reused revision a109b010c003 and
incorrectly targeted a108b010c002. Owner's local Alembic heads check
reported the duplicate revision and actual existing head a116b010c005.
Replace only our new migration with unique revision c7e137a94d62,
chained to a116b010c005, and update upgrade/downgrade tests. Existing
migrations remain unchanged. Verify the corrected single head locally
before merging. Downgrade removes only
the new table and invalidates all associated grants; no production
migration is authorized by this PR.

Twenty-three expected new test cases cover persisted digest-only
credentials, independent revocation, browser session separation,
binding mismatches, malformed/unknown credentials, scope ceilings,
expiry boundaries, current membership changes, denied and rolled-back
issuance, and disposable upgrade/downgrade/re-upgrade. Extend the
existing disposable PostgreSQL CI verification with issuance,
verification in a fresh session and revocation in a subsequent
session. Owner-reported full backend verification at corrected implementation head
`597697b861210a1b3530af378d453a996c8d9030`: 305 passed, 4 warnings,
4 subtests passed in 109.68 seconds, including all 23 new grant cases.
Warning details were not supplied. Exact-head CI passed (Source Review
49182182127; Private History Secret Audit 49182182124). PR #44 merged
at `e11e4d05cd923dd7592770b463a84d6e1c5e601f`; both post-merge workflows
passed (Source Review 49182347983; Private History Secret Audit
49182348090).

This increment checks current authorization on every verification,
but it does not permanently invalidate a grant when an account or
membership is temporarily disabled/removed and later restored before
expiry. Add durable revocation on authoritative account/membership
changes before external use, along with lifecycle cleanup, grant
management, audited issuance and revocation, authenticated consent,
client registration and code/PKCE verification, and an explicit
feature gate. The future adapter must use a fresh request transaction
and bind service access to its verified principal; concurrency and
in-flight revocation semantics require separate review. Read
projections, privacy filtering and production service integration
remain open. No live migration or deployment performed.

### Phase 2: permanent lifecycle invalidation (PR #45 candidate)

Integrate grant revocation into the existing deployment administrator
account disable/reactivate, membership role change and removal routes.
Disable/reactivate revoke all grants of the affected user; actual role
changes and removals revoke only that user's grants in the affected
workspace. Revocation timestamps are not cleared on restoration or
regrant. No-op role updates and rejected admin actions do not revoke.
The existing browser-only session revocation endpoint and browser
logout retain their existing separate semantics. The account lifecycle
event and grant changes commit or roll back together. No grant secret
or digest is added to the account audit record.

Issuance and these lifecycle mutation routes take the same subject
lock before checking current authorization or mutating account state.
The no-change UPDATE preserves the account updated_at value while
taking the PostgreSQL user-row write lock or SQLite writer lock until
transaction end. Refresh existing ORM identity/membership objects
after locking on the lifecycle paths. This guards the supported
application paths against an issuance/revocation ordering race.
A new PostgreSQL CI probe attempts a NOWAIT row lock from a second
transaction while issuance remains uncommitted.

Six expected new local tests cover disable/reactivate, role demotion
and restoration, membership removal and re-creation, unaffected
users/workspaces, rejected/no-op changes, browser session independence
and rollback. Expected full backend count: 311. Local and CI
verification remain pending.

This is an application-path guarantee, not a database trigger: direct
SQL or future lifecycle writers that bypass the lock and revocation
service could evade durable invalidation. Every future authorization
mutation path must adopt this contract before external exposure;
review concurrent owner-management operations, verification/in-flight
request semantics, transaction isolation and code/consent lifecycle
before enabling the adapter. The current grant issuance function still
requires trusted authenticated consent; no public MCP route or token
endpoint exists. No additional migration or dependency is introduced;
the prior MCP grants migration must be applied in a separately reviewed
deployment before these lifecycle routes are used. No production
migration or deployment has occurred.

### Phase 2: internal authorization-code foundation (PR #46 candidate)

PR #45 merged at `6bb00bf1715318d5b981bda1b373cc08968b604e`. Its
implementation-head backend CI reported 311 passed, 4 warnings, 4
subtests passed in 45.64 seconds; disposable PostgreSQL integration
and the secret audit passed. The initial unrelated frontend test
failure was cleared by rerunning the failed job. The merged commit's
secret audit passed; post-merge Source Review CI was still running
when this branch was created.

Add an independent, digest-only authorization code table with a
two-minute lifetime, exact registered HTTPS redirect URI, issuer,
client, resource, user, explicit workspace, approved read scopes,
approving browser session and canonical PKCE S256 challenge. Only
a future trusted server-side consent adapter may call issuance.
The internal service revalidates the live browser session and
current workspace authorization, and never accepts identity or
workspace overrides during exchange. The code digest and exact
binding are checked again after taking the same user-row lock
as lifecycle changes. Successful exchange consumes the code and
creates the 15-minute grant in one caller-owned transaction.
Replay, wrong verifier, expired or revoked code and invalid
binding are rejected. Existing account/membership lifecycle
revocation invalidates unconsumed codes as well as grants.

Migration b46e137c9a21 follows c7e137a94d62; verify the single-head
graph locally. The prior migration round-trip test remains scoped
to its own revision. The new migration test checks code-table
upgrade/downgrade without dropping existing grants. Thirty expected
new tests cover the RFC 7636 S256 test vector, scope and workspace
binding, exact callback, wrong client/resource/issuer/verifier,
replay, expiry, session and membership changes, pending-code
revocation, atomic rollback and migration. The disposable
PostgreSQL verification now also exercises code exchange and replay.
Owner-reported local verification at implementation head
`7688bc9e41d08e00e6992658288ee2c65d11789a`: single Alembic head
`b46e137c9a21`, 341 passed, 4 warnings and 4 subtests passed in
117.05 seconds. Warnings are the existing SQLite datetime adapter
notices in workspace migration tests. Exact-head CI passed (Source
Review 49191554818; Private History Secret Audit 49191554864); backend
CI reported 341 passed, 4 warnings and 4 subtests in 28.58 seconds.
PR #45 post-merge Source Review CI 49191214595 passed. PR #46 merged at
`27c97febb7de5bb2801481d00d9b31b70252624a`; both post-merge checks
passed (Source Review 49275629091; Private History Secret Audit
49275629059).

This is an internal persistence/exchange layer, not a public OAuth
authorization server or a completed consent workflow. Actual login,
server-bound approval nonce/state handling, OAuth protocol response
and error handling, supported Authlib integration, client registration,
session-logout race review, replay-triggered token-family revocation,
audit, cleanup and rate limits remain to be reviewed before exposure.
No new runtime dependency, public route, production migration or
deployment. Do not deliver code/token values until a successful commit.

### Phase 2: authenticated consent transaction (PR #47 candidate)

Persist a five-minute pending consent transaction only after the
existing browser identity has been verified. Bind it to the exact
user and browser session, server-owned registration, issuer, client,
resource, HTTPS callback, requested read scopes, bounded client OAuth
state and S256 challenge. Return separate random 384-bit handle and
CSRF nonce once; persist only their SHA-256 digests. The view contains
eligible workspace names and IDs, the configured client/resource and
the frozen scopes; it never exposes another user's workspace. No
workspace is selected implicitly. OAuth state is retained for the
eventual exact redirect, not used as the server's CSRF credential.

Approval requires the original live browser session, both secrets
and explicit currently permitted workspace. Denial requires the same
binding and nonce with no workspace selection. A terminal decision
cannot be replayed. Approval and code creation share one transaction;
a rolled-back decision produces no redeemable code. Return the
frozen redirect/state and code or access_denied only after commit.
Do not accept callback, scope, challenge, identity or state overrides
on the decision operation. The existing lifecycle revocation now
invalidates all pending consent for the affected user, even on a
workspace-specific change, because an unapproved request has not yet
selected a workspace. Established codes and grants retain the prior
workspace-scoped revocation semantics. Live session lookup takes a
PostgreSQL row lock to serialize against session revocation; SQLite
uses the existing subject writer lock.

Migration d47e137c9a22 follows verified b46e137c9a21. Prior migration
round-trip tests target their own revisions, while the new test
checks the current single head and consent table round-trip.
Expected 31 new local cases (372 backend total) covering approved and
denied requests, filtered workspace choices, frozen bindings,
malformed requests, cross-user/session access, nonce and decision
validation, expiry, lifecycle revocation, rollback and migration.
Disposable PostgreSQL integration now exercises the persisted
consent-to-code-to-grant flow across separate sessions.
Owner-reported local verification at implementation head
`971660ea554a1f8921707ffa36d700a9e25c284e`: 31 targeted consent tests
passed in 8.53 seconds; full backend suite 372 passed, 4 warnings,
4 subtests passed in 132.52 seconds. The four warnings are existing
SQLite datetime adapter deprecations in workspace migration tests.
The successful consent migration test verifies the single-head graph
and the disposable upgrade/downgrade round trip.
Exact-head CI passed: Telaryn Source Review CI (49277017096); Telaryn Private History Secret Audit (49277017172).
Refresh exact-head CI for this documentation-only commit.

This increment implements the internal authenticated consent state
machine, not the browser page, login handoff or OAuth HTTP adapter.
The future adapter must resolve registration from trusted server
configuration; authenticate the real browser cookie; keep the raw
handle and CSRF nonce out of logs and URLs; render escaped values;
enforce exact Origin, POST-only decisions, no-store and appropriate
referrer policy; never issue a redirect to an unvalidated callback;
and commit before delivery. A new pending request is required if the
original nonce is lost; do not recover it from its digest. Do not
present the client ID as an independently verified organization name.
Protocol integration, bounded pending-request creation/cleanup, audit,
replay-family revocation and concurrency testing remain external-use
gates. No public route, new runtime dependency, live database migration
or deployment in this increment.

### Phase 2: development-only browser OAuth adapter (PR #48 candidate)

PR #47 merged at `c131ef7c0ec64ce608f4b87c1297f0e0f0222d69`.
Post-merge Source Review CI 49279020156 and Private History Secret
Audit 49279020053 passed. Local consent verification (31 targeted;
372 full) is recorded above.

Expose a deliberately restricted development HTTP fixture through
the application composition, excluded from OpenAPI. The feature flag
`mcp_oauth_dev_enabled` defaults false, and the fixture rejects every
environment except development. Configuration is server-owned:
`mcp_oauth_issuer` (canonical HTTPS origin without trailing slash),
`mcp_oauth_client_id` (one registered public client), and
`mcp_oauth_redirect_uri` (exact HTTPS callback with no query or
fragment on another origin). Resource is issuer + /mcp.
Require secure session cookies, issuer in configured frontend
origins, exact request Host and HTTPS scheme. Never enable these
settings on a deployed host. No environment file or deployment
configuration is changed by this PR.

GET /mcp-oauth/authorize accepts only bounded, singleton OAuth
parameters for authorization code + S256 and an optional bounded
ui_locales hint. Reject unknown parameters, duplicate keys,
malformed encoding, write scopes and incorrect binding without
redirecting. Authenticate with the existing Telaryn browser cookie;
if not signed in, return a local 401 page instructing the user to
sign in separately and restart authorization. No credential form
or automatic login handoff yet. Bound new consent creation to eight
per user per rolling five minutes under the subject lock. Render
escaped workspace choices, read permissions, registered client ID
and resource. No default workspace or raw secret in URL. Separate
approval/denial forms keep the handle and CSRF nonce in POST bodies.

POST /mcp-oauth/decision requires exact issuer Origin (including
rejection of missing or null Origin), bounded URL-encoded body,
current browser session, handle and nonce. Only decision and
explicit workspace can change. Commit before returning the 303
to the registered callback with encoded state and code or
access_denied. Preserve strict-origin referrer policy on consent
HTML to permit browser Origin generation; use no-referrer elsewhere.
Apply no-store, nosniff, deny framing and restrictive CSP to the
adapter responses, including early application middleware errors.

POST /mcp-oauth/token is a public-client PKCE-only code exchange
fixture: no browser cookies, Origin or HTTP Authorization accepted,
no refresh, no client secret, no scope/workspace overrides. Bounded
URL-encoded form, exact registered client/resource/callback, atomic
code consumption and grant issuance before response. Replayed
codes are denied; token-family revocation on replay remains open.
Development-only authorization-server metadata advertises only
implemented code/PKCE support. It is not MCP protected-resource
discovery and /mcp is not implemented. No new dependency or
database migration. The existing consent migration is required
for any later disposable browser integration.

Expected 46 new HTTP tests (418 backend total) using the existing
FastAPI application with real cookie login and disposable SQLite
dependency override; avoid starting application lifespan workers.
Cover default-off and environment/host gates, login, escaped and
filtered choices, exact consent and token flow, denial, replay,
headers, request pollution/size, CSRF, cross-session denial,
registration and PKCE mismatch, scope escalation, rate bound,
and token transport.
Initial local HTTP execution at `b08f8b0bc535a7f62ccb833b39107d55e892104c`
reported 14 passed and 32 failures at the shared login fixture (HTTP
422). The fixture used reserved .test email addresses rejected by the
existing EmailStr login validation. Test-only correction
`3421c280d6e123ce477606e69447cb00124a00df` changes synthetic login
addresses to example.com; application security controls are unchanged.
Owner-reported verification of the corrected revision: 46 targeted
HTTP tests passed in 17.32 seconds; full backend suite 418 passed,
4 warnings and 4 subtests passed in 134.43 seconds. The warnings are
existing SQLite datetime adapter deprecations in workspace migration
tests. Exact-head CI passed: Telaryn Source Review CI (49314926007); Telaryn Private History Secret Audit (49314925626).
Refresh exact-head CI for this documentation-only commit.

This is not a standards-complete authorization server or a
production-ready Authlib integration. Automatic login handoff,
Authlib protocol integration, real browser verification, exact
proxy/ingress routing and log redaction, client compatibility,
resource metadata, revocation endpoint, replay-family invalidation,
grant audit and management, cleanup and broader rate limiting,
and actual privacy-filtered MCP reads remain external-use gates.
Do not expose this development fixture to ChatGPT or real work
data. No live database migration or deployment performed.

### Phase 2: disposable real-browser validation (PR #49 candidate)

PR #48 merged at `5b90cc9e7f934f3016dc853ae4c3b95b5270e98d`;
post-merge Source Review CI 49318410487 and Private History Secret
Audit 49318410501 passed. The 418-test owner regression and
test-only login fixture correction are recorded above.

Run the opt-in script from the repository root in a dedicated
development environment:

```powershell
python -m pip install -r tests/requirements-browser.txt
python -m playwright install chromium
python tests/mcp_browser_smoke.py
# Optional visible Chromium window:
python tests/mcp_browser_smoke.py --headed
```

Playwright 1.66.0 is pinned only in the browser test requirements.
The default browser cache location is used. The standard runtime
and pytest dependency files are unchanged. A separate CI job installs
the browser and OS dependencies and executes the same smoke script.
The normal backend regression remains 418 tests.

The standalone process pre-binds an OS-assigned port on 127.0.0.1,
creates a new temporary working directory, clears inherited
application/provider/proxy configuration, creates a disposable
SQLite database via Alembic, seeds synthetic users and workspaces,
and generates a short-lived local TLS certificate/key. The issuer
uses 127.0.0.1 and the independent callback uses localhost on that
loopback listener. The harness exposes only the reviewed auth/OAuth
routes and harness-only local login/callback pages. It does not
start the application's background workers or serve its normal
frontend. The login test page submits credentials to the actual
existing /auth/login endpoint. It does not synthesize cookie or
Origin headers. The browser profile is fresh, with nonlocal
page requests blocked, and neither a public tunnel nor a real
account is used. No existing repository .env or database is read
by the fixture. The server access log is disabled; report only
stage labels and categorical transport assertions, never raw codes,
tokens, cookie values or callback URLs. Browser and server close
and temporary database and certificate files are removed on normal
completion or handled failure.

The browser context accepts the generated self-signed certificate
for the two local origins only in this disposable test; no system
trust store is modified. The independent httpx token client
verifies TLS against the generated certificate and ignores
environment proxy settings. Browser certificate trust, production
TLS/ingress and ChatGPT compatibility are not tested here.

Five expected smoke checkpoints: unauthenticated rejection;
real login and secure HttpOnly SameSite=Lax cookie with cross-site
navigation and filtered workspace choices; actual consent form POST
with correct Origin, origin-only Referer and exact callback;
independent token exchange with replay denial, exact workspace and
scope verification; and real denial even with a selected radio.
No application routes, migration, production configuration or
runtime dependency change. Owner-reported Windows local verification
at implementation head `627d991ad4249fc6b62105e59d651dbba0b4552a`:
all five headless Chromium checkpoints passed, including fresh SQLite
migration through d47e137c9a22, real cookie login and form submission,
independent TLS-verified code exchange, replay rejection and scope
binding, denial, and reported temporary-file cleanup. Full backend
regression: 418 passed, 4 warnings and 4 subtests passed in 126.91
seconds. Warnings are the existing SQLite datetime adapter
notices in workspace migration tests. Exact-head CI passed: Telaryn Source Review CI (49320056682); Telaryn Private History Secret Audit (49320056662).
Refresh exact-head CI for this documentation-only commit. This is a development adapter test, not a
production protocol sign-off. No public exposure or deployment.

### Phase 2: code replay and independent OAuth revocation (PR #50 candidate)

PR #49 merged at `15289adb1904f550defbec07f6fa39fef298079f`.
Post-merge Source Review CI 49324983026 and Private History Secret
Audit 49324983124 passed. All five Windows Chromium checkpoints and
418 backend tests are recorded above.

Migration e50e137c9a23 follows d47e137c9a22 and creates the
mcp_code_grants table: a code ID primary key and unique grant ID,
both foreign keys. Persist the link in the same transaction as
code consumption and grant issuance. No historical linkage is
inferred. Upgrade and downgrade conservatively revoke existing
unrevoked MCP codes and grants rather than leave credentials whose
lineage cannot be established. Browser sessions and workspace data
are not changed. Existing MCP credentials require reauthorization
after either migration direction. No real application MCP
credentials are known to have been issued in production.

A replay with the exact configured client, issuer, resource, callback
and matching S256 verifier revokes only the grant linked to the
consumed code, under the existing subject lock. Wrong verifier or
binding never triggers revocation. Consumed-code replay remains
detectable after the original code expiry while the issued grant
may still be live. Repeated replay preserves the initial revocation
timestamp. The special MCPCodeReplay exception is handled separately
at the dedicated token request boundary: commit the revocation,
then return the same invalid_grant response as an ordinary denial.
All other access denials roll back. Do not call the exchange service
from a transaction containing unrelated mutations. There is no refresh
token or token family beyond this single linked access token.
Future cleanup must not remove a consumed code or its link while its
grant remains live.

POST /mcp-oauth/revoke implements a bounded development-only
access-token revocation endpoint with the existing public-client
registration and fixed resource/issuer. Require client_id and token,
accept optional advisory token_type_hint; no cookies, browser Origin,
Basic authentication, query parameters or arbitrary scope/workspace
overrides. Unknown, malformed and already-revoked tokens receive the
same empty 200 response. This is an unauthenticated public client,
not proof of confidential client identity. The presented token
identifies the revocation target; other credentials and browser
sessions are untouched. Metadata advertises the revocation endpoint.
The prior default-off development-only gate remains unchanged.

Eight additional service/migration cases and eleven HTTP cases are
expected (437 total backend tests). Updated existing code, HTTP,
Chromium and disposable PostgreSQL proofs now verify durable replay
revocation. Migration regression tests target historical revisions
without invoking current exchange against a pre-link schema. New
migration round-trip checks prove old unlinked credentials and
downgraded credentials cannot revive. Owner-reported local verification
at implementation head `b8f319af36405590f36ea81b2961c06196daa9df`:
all requested tests passed, with the same previously reported warnings.
Exact local test counts, timings and individual checkpoint output were
not supplied in this report. Exact-head CI passed: Telaryn Private History Secret Audit (49326340591); Telaryn Source Review CI (49326340590).
Refresh exact-head CI for this documentation-only commit.

This increment intentionally isolates replay and revocation from the
larger Authlib protocol integration, browser login handoff, credential
retention cleanup, audit and external ingress work. Those remain
subsequent review gates. No production exposure or database migration.

### Phase 2: bounded MCP credential retention (PR #51 candidate)

PR #50 merged at `4c87a5d897c681f924ca140c6ba35b1dac1b170a`.
Post-merge Source Review CI 49331503119 and Private History Secret
Audit 49331503237 passed. Owner-reported local regression passed
with existing warnings, as recorded above.

Internal maintenance service cleanup_mcp_credentials takes a trusted
user ID and a batch size from 1 through 100. The default development
retention grace is 24 hours after expiration and after any applicable
consumption, revocation or consent-decision timestamp. In particular,
revocation immediately denies use, but does not delete a credential
before both its expiry and retention grace have elapsed. This policy
is provisional pending the audit and production retention review.

Each invocation acquires the existing subject write lock before
selecting candidates, uses a fresh dedicated transaction, and removes
at most batch_size expired grants, codes and consents per type, plus
one link per removed grant. Explicitly delete grant links before
grant rows (including SQLite without foreign-key enforcement); never
delete a code with a retained linkage. Even an old expired code
remains available for verified replay while its linked grant remains
usable. Recent decisions/revocations, live grants, unexpired
consents, browser sessions, account/workspace data and other users'
records are untouched. Preserve inconsistent cross-subject links
rather than guess ownership. Independent token revocation now
takes the same user lock before mutation to serialize with cleanup.
No raw credential values returned; only aggregate removal counts.
Caller must commit or roll back the entire batch. No automatic
cleanup during issuance, token exchange, or request handling.

Twenty-two expected new SQLite cases (459 total backend tests)
exercise both enabled and disabled foreign-key enforcement, live
replay preservation, expiry/retention boundaries, scoped deletion,
recent decisions and revocations, batching, repeat execution,
rollback, malformed inputs and inconsistent cross-subject linkage.
Extend the disposable PostgreSQL proof to retain an artificially
aged code while its token is live, revoke on replay, and then remove
the aged grant/link/code atomically without changing the browser
session. No new database migration or runtime dependency.
Local and CI execution pending.

This is an internal maintenance primitive, not an enabled scheduler,
CLI or public endpoint. Future deployment maintenance must select
subjects from trusted server state, use separate bounded transactions,
enforce an appropriate job cadence and authorization, monitor
failures, and coordinate with durable audit policy. Automatic
maintenance scheduling, audit retention policy, Authlib integration,
login handoff, and external-use review remain pending. Do not run
cleanup against the existing production database. No deployment.

### Phase 2: Authlib protocol validation (PR #52 candidate)

PR #51 merged at `db3afea7516c16b505e78ea6e68e0a65aa00218a`.
Post-merge Source Review CI 49340234782 and Private History Secret
Audit 49340234677 passed. Local test timings/counts for PR #51
were not separately reported.

Pin Authlib 1.9.11 in the runtime requirements, matching the
previous synthetic OAuth POC. Source reviewed at upstream
9e8ec0f504b02c5f27f599f83da5438409176369. The existing FastAPI
adapter stays development-only and disabled by default. No Flask
or WSGI integration is introduced.

Use Authlib's AuthorizationServer, registered authorization-code
grant, public-client validation, and S256 CodeChallenge extension
through a bounded parsed-request bridge. Existing transport bounds,
duplicate/unknown parameter rejection, fixed resource, explicit
callback, canonical S256 challenge, browser cookie and Origin/CSRF
checks remain in force. Authlib receives only singleton parameters
after the existing HTTP gate; its exceptions map to generic local
errors and never supply an untrusted redirect or error description.
The registered client cannot obtain other scopes, response types,
grant types or authentication methods.

Token validation looks up a read-only code-proof snapshot by digest
and exact configured registration, including consumed codes so
correctly proved replay still reaches the authoritative revocation
transaction. Authlib S256 verification uses a constant-time
comparison; the existing exchange service independently rechecks
binding, proof, subject lock, session, code state and membership.
No token or code generation, persistence, consumption or revocation
is delegated to Authlib. Authlib response creation is explicitly
disabled; Telaryn remains the only credential writer. The revocation
route uses Authlib public-client validation before the existing
exact-token revocation service.

Ten expected new protocol/HTTP tests (469 expected backend total):
invalid registered client, callback, scope, response type, plain
PKCE and malformed challenge; resolved read scopes; read-only
validation before consumption and during replay; wrong verifier
cannot revoke a consumed code's token; and library errors cannot
provide redirect targets or disclose details. Existing real Chromium,
PostgreSQL, retention, lifecycle and full backend checks remain in
place. Owner-reported local verification at implementation head
`9a5932cfa28cc81dfd26bd0445b6220bb9838c46`: all tests passed
successfully. Exact local test counts, timings and separate dependency
check output were not supplied. Exact-head CI passed: Telaryn Private History Secret Audit (49341640965); Telaryn Source Review CI (49341641095).
Refresh exact-head CI for this documentation-only commit.

Run `python -m pip install -r requirements-dev.txt`,
`python -m pip check`, `python scripts/audit_python_licenses.py`,
`python -m pytest tests/test_mcp_oauth.py -q`,
`python tests/mcp_browser_smoke.py`, and `python -m pytest -q`.
Authlib has transitive cryptography/joserfc dependencies; inspect
resolved versions and perform dependency vulnerability review before
external deployment. Third-party notice updated. No new database
migration, public resource endpoint, automatic login handoff, audit,
scheduler or deployment. This is protocol validation integration,
not a full OAuth conformance certification.

### Phase 2: authenticated OAuth login handoff (PR #53 candidate)

PR #52 merged at `a9f7e274fb3a8092eb360d1c310173763d426dbe`;
post-merge Source Review CI 49353466233 and Private History Secret
Audit 49353465017 passed. Authlib integration owner regression
passed as recorded above.

Add migration f53e137c9a24 after e50e137c9a23: a bounded anonymous
login handoff table and seeded singleton capacity-lock table.
No existing account, session, grant, project or ticket is modified.
A valid authorization request without an authenticated session
creates a five-minute browser-bound handoff. Freeze only validated
OAuth parameters on the server, after strict transport, Authlib and
Telaryn checks, including state syntax. Generate two independent
opaque random secrets: the form handle and a browser secret carried
by a Secure HttpOnly SameSite=Strict host-only __Host- cookie.
Store only their digests. No passwords or raw browser session
credentials are persisted in handoff records. A database singleton
write lock serializes anonymous creation; prune expired records
before inserting, with a global maximum of 64 outstanding records.
Exhaustion fails closed with 429. A new handoff replaces the
browser's prior handoff cookie, so parallel unsigned-in flows in the
same browser are intentionally not supported. Expired abandoned
records are pruned on subsequent creation; no scheduled cleanup.

The development login page submits to the existing /auth/login JSON
endpoint using same-origin fetch and the normal session cookie.
No new password authentication API or frontend/gateway route is
introduced. A per-response CSP nonce permits only the inline
first-party login script; no external script or arbitrary return URL.
Use origin-only Referrer-Policy on the form page and no-store.
Password inputs have no native form names; the script clears the
password after the login request. The original OAuth state, scope,
callback and challenge never travel in the resume form. The script
submits a same-origin POST /mcp-oauth/resume containing only the
handle after successful login. Require the exact Origin, browser
secret, live authenticated session created after the handoff, and
current registration. Consume the handoff and create explicit
workspace consent in one transaction; rollback preserves the
handoff on failed consent creation. Remove the handoff cookie after
success. No code or grant exists until consent and exchange complete.

Twelve additional expected HTTP/migration cases (79 targeted and
481 total backend tests) cover successful resume and frozen scope/
state, replay, wrong handle/browser/Origin, parameter overrides,
expiry, capacity, old session, registration change, disabled route,
and migration round-trip. The previous unauthenticated HTTP test
now checks the login page, security headers and absence of consent/
code/grant. The Chromium smoke begins from an unauthenticated
cross-site navigation, uses the real development login page and
existing login endpoint, resumes the original request, approves an
explicit workspace and verifies its original state and PKCE proof.
It also exercises already-authenticated authorization for denial.

This is a default-off development adapter, not external ingress
approval. The global capacity cap bounds stored requests but is not
a substitute for ingress rate limiting or password-abuse protection
on the existing login route; a hostile caller could exhaust the
handoff slots temporarily. No public exposure, production migration,
gateway change, frontend integration, scheduler or deployment.
Full conformance, real deployment routing and login abuse review,
dependency audit and durable audit attribution remain open.
Owner-reported local verification at implementation head
`013f099da5563b13e1ecc41622c2c16d749ecfbb`: all requested checks
and tests ran as expected and passed. Exact local counts, timings
and individual browser checkpoint output were not separately supplied.
Exact-head CI passed: Telaryn Private History Secret Audit (49389113008); Telaryn Source Review CI (49389113024).
Refresh exact-head CI for this documentation-only commit.

### Phase 2: durable security audit attribution (PR #54 candidate)

PR #53 merged at `65d41f8b4d1bf3839cea01dc4db74ee40eaf9c7e`;
post-merge Source Review CI 49394330801 and Private History Secret
Audit 49394331190 passed. Owner-reported local login handoff tests
passed, as recorded above.

Add migration a54e137c9a25 after f53e137c9a24. A separate
mcp_security_events table records allowlisted security outcomes,
actor kind, authenticated actor ID when applicable, affected user,
optional workspace and registered client ID, optional internal
consent/code/grant row references, affected row count and UTC time.
No free-form request bodies, passwords, raw credentials, credential
digests, PKCE values, state, callback URLs, IP addresses, session
secrets, or workspace content. Client IDs are public registration
identifiers from trusted configuration or persisted binding, not
client-provided free-form descriptions. The writer accepts typed
event and actor classifications and validates metadata bounds.

The authoritative services append audit outcomes for consent
approval/denial, code issuance, grant issuance, proof-verified
code replay, actual independent grant revocation, subject lifecycle
invalidation, and nonempty credential cleanup. Administrator
account disable/reactivate and workspace role/remove operations
attribute the authenticated administrator separately from the
affected account. Repeated independent revocations and no-op role
changes do not create extra events. Repeated verified replay is
recorded with an affected count of zero if nothing was revoked.
Maintenance records count removed artifacts including link rows.
Public-client attribution identifies the registered client and
credential subject, not a verified human identity or confidential
client authentication. Internal direct issuance is classified as
internal rather than as a client request.

The event writer flushes in the caller's transaction. Credential
mutations, audit outcomes and existing admin events commit or roll
back together. If the audit write fails during verified replay,
the token endpoint must not report successful durable revocation;
the transaction rolls back and returns a server failure. The
previously issued grant may remain valid until revocation is
retried or it expires. Operational alerting and emergency
invalidation procedures remain external-release gates.

Security history is independent of credential retention: no foreign
keys cascade from credential, user or workspace records into the
audit table. Numeric references are historical snapshots and are
not globally unique correlation identifiers (SQLite can reuse
deleted row IDs). The table has no application read/update/delete
endpoint; it is not a tamper-proof external audit sink. Explicit
schema downgrade destroys these events, so archive and authorize
before operational downgrade. No automatic audit deletion policy
is established. Final access controls, retention, storage capacity,
abuse limits, external audit/alert delivery, and privacy review
are required before production. Unauthenticated/malformed requests,
wrong proof, unsuccessful consent attempts, browser login failures
and ordinary bearer reads are not persisted by this increment;
future ingress and tool-call auditing must cover the appropriate
events without trusting unauthenticated identity claims.

Fourteen additional expected backend cases (495 total) cover
HTTP attribution and absence of secret fields, denial/revocation,
audit failure rollback, cleanup history and rollback on both
SQLite FK settings, administrator attribution, invalid metadata,
and additive migration/downgrade. Historical migration-only tests
temporarily stub the audit writer solely when seeding credentials
in a schema that predates it; current-schema tests use the real
writer. Extend the disposable PostgreSQL smoke to verify committed
audit outcomes survive credential deletion. Existing browser
regression remains unchanged. Owner-reported full backend regression at implementation head
`0d04ac0d23053682b64a05bafcd839840b2df56a`: 495 passed,
4 warnings, 4 subtests passed in 176.45 seconds. Separate local
browser smoke output and targeted timings were not supplied.
Exact-head CI passed: Telaryn Private History Secret Audit (49395735870); Telaryn Source Review CI (49395735801).
Refresh exact-head CI for this documentation-only commit.
No new runtime dependency, production migration, external
exposure, maintenance scheduler or deployment.

### Phase 2: optional bounded credential maintenance worker (PR #55 candidate)

PR #54 merged at `911915c1006466a13c33c49d13600825b9f82b0d`.
Post-merge Source Review CI 49398015526 and Private History Secret
Audit 49398015543 passed. Owner-reported 495 backend tests passed,
4 warnings and 4 subtests passed in 176.45 seconds.

Migration b55e137c9a26 follows a54e137c9a25 and seeds one
mcp_maintenance_state row containing next_due_at and a round-robin
user cursor. No existing credential, audit or workspace records
are modified. A conditional UPDATE claims a due tick and holds
the schedule-row lock through the entire bounded cleanup transaction.
No expiring lease or unlocked interval exists between claiming
and committing. One transaction processes at most one eligible
existing subject, with 1-100 rows per credential artifact type
and at most one link per removed grant; it also removes at most
64 expired anonymous handoffs under the existing capacity lock.
The persisted cursor advances to the processed subject and wraps
when no larger eligible user ID exists. Candidate queries exclude
retained code links and inconsistent cross-subject links, and
respect the original 24-hour credential grace window. Existing
subject locking and audit writes remain authoritative. No audit
records or browser sessions are deleted. Anonymous handoff cleanup
has no verified subject and does not create attributed audit events.

The worker is explicitly disabled by default; configure only on
disposable development databases:
- MCP_MAINTENANCE_DEV_ENABLED=false (default)
- MCP_MAINTENANCE_INTERVAL_SECONDS=60 (range 10-3600)
- MCP_MAINTENANCE_BATCH_SIZE=100 (range 1-100 per artifact type)

The independent maintenance gate also requires environment=development.
It does not expose or require enabling OAuth routes. The application
lifespan starts the optional worker only when enabled at startup;
a restart is required to start it after changing that setting.
Each tick uses a fresh session; success commits schedule, cursor,
deletions and audit together, and failure rolls everything back.
Concurrent instances serialize through the database, and failed
batches remain due for retry. Worker exceptions produce sanitized
diagnostic events (exception type only, no SQL or values); successful
committed batches emit a completion event and attributed deletion
counts are stored in existing audit records. Stop wakes the sleep
immediately and waits for an in-flight transaction to finish.
PostgreSQL uses transaction-local 5-second lock and 15-second
statement timeouts. SQLite uses its normal busy timeout. These
are not an absolute total shutdown deadline; connection failures
or a hung driver can still delay shutdown. Instance clocks must
be synchronized. Candidate selection may scan eligible indexes;
throughput and query plans must be reviewed under real load.
A single subject per interval deliberately bounds work, but may
not keep up with a large backlog.

Thirteen expected new SQLite tests (508 total backend tests)
cover due gating, cursor fairness, active-record preservation,
concurrent claims, transactional rollback, default-off and
non-development gates, missing singleton, invalid configuration,
worker retry/shutdown, and migration round-trip. Extend the
disposable PostgreSQL proof to run concurrent independent
sessions against the migrated singleton and verify one committed
batch and persisted deletion. Existing Chromium regression
remains unchanged. Owner-reported full backend regression at implementation head
`ae42ae7a5c770eea7fb7d1dc2e30126823eca07a`: all 508 tests passed.
Separate local browser output, warning counts and timings were not supplied.
Exact-head CI passed: Telaryn Source Review CI (49399042060); Telaryn Private History Secret Audit (49399042138).
Refresh exact-head CI for this documentation-only commit.

No new runtime dependency, public endpoint, production cleanup
activation, or deployment. Production retention, external
alerting, ingress and dependency security review remain gates.
Next: authoritative privacy-filtered MCP project/ticket read
services, initially independent of the public MCP transport.

### Phase 2: privacy-filtered project read services (PR #56 candidate)

PR #55 merged at `274963ee56abfd9ed63f04289f4cb2ab9ebb21fa`;
post-merge Source Review CI 49422012532 and Private History Secret
Audit 49422012541 passed. Owner-reported all 508 backend tests passed.

Implement internal list_mcp_projects and get_mcp_project on the
authoritative Project model. Share the explicit workspace query
predicate with ordinary browser project queries; preserve browser
visibility and never invoke the legacy request_workspace fallback
for MCP. Every operation takes the bearer credential and server-owned
registration binding from a future trusted adapter, verifies the
current projects:read grant, and uses its immutable workspace.
Repeat live credential, account and membership predicates in the
actual scalar projection query. AI-context eligibility and exact
workspace are mandatory SQL predicates, not post-query redaction.
A concurrent authorization change visible to that statement cannot
return project fields. This does not prevent an already completed
read from being transmitted after a subsequent revocation; transport
delivery semantics remain a separate review gate.

Return only public reference, name, target date and archive status
in list entries. Detail additionally includes description, purpose,
and why-it-matters, each limited to 2000 characters in the returned
result with explicit truncated-field names. The query selects only
these bounded fields, never a full ORM object or relationship.
No internal IDs, local sequential reference numbers, owner metadata,
ticket counts, histories, archive notes or hidden totals. Names
are bounded to the existing 200-character schema limit.
Default to active projects; explicit include_archived=true permits
only AI-enabled archived projects. Private, foreign, absent and
excluded archived detail requests produce the same not-found
outcome. Archived access does not override AI privacy.

List pages default to 20 rows with a maximum of 50. Use the
existing opaque public reference as a lexical keyset boundary;
fetch one extra eligible row to decide whether a next cursor exists.
No offset, global count, cursor existence lookup or hidden-row
metadata. Cursors are not authorization tokens and do not require
the referenced row to exist; every request reapplies all predicates.
Concurrent inserts, archive changes and privacy changes can alter
later pages; no immutable multi-request snapshot is promised.

Twenty-six expected new SQLite cases (534 expected backend total)
cover workspace separation even with overlapping local numbers,
AI-private data, eligible-only pagination, archive opt-in, explicit
bounded projection, indistinguishable hidden detail requests, live
credential and membership changes, invalid inputs and privacy
changes. Include a test changing grant state between initial
verification and data selection. Disposable PostgreSQL proof
checks privacy, bounded detail, and credential revocation.
No new migration, runtime dependency, external transport,
production activation, or deployment. Owner-reported full backend regression at implementation head
`7009a292722779f9592e16f55e3a6e624ffcbe4c`: 534 tests passed.
Separate local browser output, warnings and timings were not supplied.
Exact-head CI passed: Telaryn Private History Secret Audit (49422977193); Telaryn Source Review CI (49422977300).
Refresh exact-head CI for this documentation-only commit.
Ticket reads, child records, filtered aggregates,
transport-level input schemas, tool audit attribution and
end-to-end external compatibility remain separate increments.

### Phase 3: credential-bound ticket listing and detail (PR candidate)

Internal read services `list_mcp_tickets` and `get_mcp_ticket` require a
fresh, trusted binding and a live grant with `tickets:read`. Project-only
credentials cannot read tickets. Browser ticket resolution and MCP share
the explicit workspace statement boundary; existing browser behavior is
unchanged. The project and ticket MCP services share the statement-time
grant, account, and membership predicate.

Assigned tickets require both the ticket and its parent project to allow AI
context and the parent to belong to the same workspace. A missing or
inconsistent parent fails closed. Unassigned tickets are eligible only
when their own AI context flag permits it. Active projects are the default;
archived project tickets require explicit opt-in, which does not override
privacy. A ticket's eligible parent public reference is relationship
metadata; no parent description, name, or private metadata is returned.

List results use opaque public-reference keyset pagination (20 default,
50 maximum), optional exact project public reference and status filters,
and no hidden totals or internal identifiers. Detail projects only
approved scalar fields and bounds description to 2,000 characters with
an explicit truncation marker. Foreign, private, archived-by-default,
inconsistent and absent ticket references share a generic not-found result.
Queries recheck the grant and privacy predicates in the data statement;
changes visible to that statement deny disclosure. Revocation after the
data statement but before transport delivery remains outside this
increment's guarantee.

Disposable SQLite coverage exercises authorization, filters, pagination,
projection, privacy changes, and simulated changes between verification
and data selection. The existing migrated PostgreSQL verification runner
adds a ticket-read proof. Local and CI execution must be confirmed before
merge. No child records, full-text search, activity history, write
capabilities, MCP transport, production enablement, dependencies, or
schema migrations in this increment.

### Phase 3: credential-bound acceptance criterion and subtask reads (PR candidate)

PR #60 merged at `e47dfcc3e22ae5fddbcce05cb76fecfa87d2f2fb`.
Owner-reported full backend regression: 573 tests passed.
Post-merge Source Review CI 49533860815 and Private History Secret
Audit 49533860622 passed.

Four internal services list and retrieve acceptance criteria and subtasks
using a live `tickets:read` grant. They reuse the guarded ticket statement
from the previous increment. The eligible-ticket CTE and child projection
are executed as one data statement, so no separate cached parent lookup
can authorize disclosure. Exact workspace, AI-enabled ticket and eligible
same-workspace parent project, and archive opt-in remain mandatory.
An authorized empty or exhausted list returns an empty page; private,
foreign, missing, inconsistent or excluded archived parents all return
the same ticket-not-found result. Individual child lookups return the
same child-not-found result for hidden parents and absent children.

Use the existing full public references (TKT-…-AC-001 and TKT-…-ST-001).
Cursors are canonical, bound to the requested ticket and child kind,
and use immutable positive numeric reference numbers rather than mutable
display sort order. Numeric gaps, references beyond 999 and display
reordering do not invalidate the keyset. The cursor need not refer to
an existing child. Pages default to 10 and are capped at 20; display
sort order is included for reconstruction. No hidden totals, internal
identifiers or full ORM records are returned. Content and deferral
reason are individually limited to 2,000 characters, with explicit
truncated-field names. Subtask title is bounded to 200 characters.
Completion and deferral states are preserved as stored. There is no
unbounded full-text retrieval in this increment.

Forty-two expected additional SQLite test cases (615 expected total)
cover scalar projections, live authorization, inherited privacy,
numeric cursor behavior, empty pages, archive opt-in, malformed input
and grant/ticket/project changes between verification and data
selection. The existing disposable PostgreSQL runner adds child
pagination, truncation, privacy, archive and revocation checks.
Execution is required before merge. A concurrent change visible to the
data statement denies disclosure; an already completed read cannot be
recalled. No snapshot across pages is promised. No new schema migration,
dependency, browser route, MCP transport, write capability or production
activation.

### Phase 3: bounded ticket progress and history reads (PR candidate)

PR #61 merged at `f3f81cad0f9937b39210b4d11be1318262a64f6d`.
Owner reported all local tests passed; exact count was not supplied.
Post-merge Source Review CI 49575970599 and Private History Secret
Audit 49575970606 passed.

Three internal read services expose ticket progress updates, authoritative
status transitions, and automatic activity metadata as separate streams.
Each requires a fresh live `tickets:read` grant and reuses the guarded
ticket statement in the same SQL data query. Current workspace, ticket
AI eligibility, parent project eligibility, and explicit archive opt-in
are enforced. Hidden/missing parents share ticket-not-found; eligible
empty or exhausted history yields an empty page.

Progress notes expose timestamp, imported provenance flag, and content
bounded to 2,000 characters with explicit truncation. Status transitions
expose timestamp, imported flag and recognized from/to status only.
Automatic activity exposes timestamp, imported flag, allowlisted event
type and allowlisted field name only. Unknown event types become "other";
unknown fields and statuses become null. Historical JSON snapshots,
free-text status and activity notes, actor identity, imported author,
source actor, attachment metadata/content and internal identifiers are
not exposed. This is deliberately not the browser's deduplicated unified
timeline; sources may represent the same action and should not be
counted as unique actions. Historical free-text progress notes remain
user-authored context governed by current ticket visibility, not a
guarantee of historical privacy or secret detection. No historical
relationship reconstruction or content-level redaction is claimed.

Newest-first pages default to 10 and cap at 20. Cursors carry the ticket
public reference, stream kind, UTC timestamp and within-timestamp ordinal.
Internal IDs are used only as deterministic descending tie breakers,
never returned. Cursor boundaries are validated and authorization is
reapplied every time; cursors are not access credentials. Newer timestamp
appends do not shift older cursor pages. Inserts/removals at an identical
timestamp or backdated imports may affect subsequent pages; no immutable
snapshot is promised. Window ranking may scan eligible history for the
requested ticket; evaluate query plans and latency before external
transport activation. Statement-time authorization does not recall
previously returned data.

Sixty expected additional SQLite test cases cover projection/redaction,
unknown imported values, tied timestamps, newer appends, empty history,
scope and membership changes, inherited privacy, cursor validation and
simulated revocation before the data statement. Expected full regression
is 675 based on the previous expected 615; actual execution is required.
The migrated PostgreSQL verification runner also exercises the history
streams. No new migration, dependency, route, transport, write capability
or production activation. Development journal access remains separate.


### TKT-137: development-only resource transport

The resource transport is separately default-off (`MCP_TRANSPORT_DEV_ENABLED`),
requires the existing development OAuth fixture and its canonical HTTPS
configuration, and must not be enabled on production or a deployed public
host. It creates a fresh SDK manager per application lifespan; enabling
after startup requires a restart. Disabling or changing the trusted binding
closes the request gate. The canonical paths are `/mcp` and
`/.well-known/oauth-protected-resource/mcp`. The metadata advertises only
the existing read scopes. No client-selected issuer, workspace, resource,
session or browser cookie can act as a bearer credential.

This increment pins the POC's official MCP SDK v1.30.0 (MIT, upstream v1
maintenance line), explicitly checks the SDK resource audience and DNS
rebinding settings, and delegates stateless JSON protocol exchanges to
the SDK. A fresh database session validates stored grant and current
membership on each SDK-authenticated request. Discovery authorization
does not confer any particular tool scope. Subsequent tools must verify
their own scope again in a fresh session and retain the guarded data
statement. No tools, prompts, resources, writes or data access are
registered yet. The boundary accepts only initialization, ping, empty
discovery, and initialized notifications, rejects standalone GET streams
and session termination, and bounds bodies to 16 KiB, concurrent exchanges
to eight per process, and body reads to ten seconds. The SDK's JSON
responses are non-cacheable. Invalid input is rejected without reflecting
validation details. This is not a global rate limiter or a database query
timeout; those remain exposure gates. No gateway or deployment configuration
changes are included.

Before any remote activation: verify dependency resolution, license and
security review (including transitives), actual external client protocol
compatibility, gateway forwarding and trusted proxy TLS/Host, per-client
rate limiting, timeouts, OAuth client registration and token lifetime,
and tool input/output validation and error sanitization. The supported v1
handshake is a deliberate compatibility baseline, not a claim of support
for the newer 2026-07-28 protocol; evaluate maintained SDK v2 before
production. No production rollout is authorized by this increment.


### TKT-137: read-only MCP tool registration

PR #64 merged at `5d2ec91274a39eb40e9816220374001ddd28bd4d`.
Owner-reported local regression: 701 passing tests. Pre-merge CI and
owner-reported post-merge checks passed.

The development-only transport now advertises exactly eleven read
adapters. The project grant exposes `telaryn_list_projects` and
`telaryn_get_project`. The ticket grant exposes list/get tickets,
list/get acceptance criteria, list/get subtasks, and the three
ticket progress/status/activity streams. Both scopes together expose
all eleven. The SDK discovery cache is not an authority for dispatch:
the authenticated request context must match the configured binding
and the required scope; the selected service independently verifies
the live grant and uses its existing guarded data query in a fresh
database session. The database session is closed before serialization
and never selected by client arguments.

Input schemas are strict, forbid additional properties, and preserve
existing pagination, reference and archive semantics. The adapter
rejects unknown tool names before SDK cache lookup, rejects task
augmentation, and does not expose arbitrary parameters, database
identifiers, or credentials. Structured results and compatibility
text are serialized only from the explicit service response models.
User-authored content remains untrusted data. Tool failures are
generic invalid-argument, unavailable/permission, not-found, or
execution-failure messages; raw exceptions, SQL, arguments and
credential values are not logged or returned. Diagnostic events for
authorized-scope dispatch record the allowlisted operation and
categorical outcome only; durable subject-attributed tool auditing
remains an external activation gate.

Thirty-seven expected additional HTTP-level regression cases exercise
all adapters, advertised output schemas, strict inputs, scope-specific
discovery, SDK cache isolation, cross-workspace and private-resource
denials, archive and cursor behavior, revocation between transport
authentication and service invocation, and sanitized unexpected errors.
Expected total is 738; execution remains required. Existing PostgreSQL
service verification remains in CI. No new dependencies, migrations,
write tools, prompts, resources, gateway changes, refresh flow or
production activation. The public engineering journal is editorial
content and intentionally excluded; project summaries can be composed
by clients from these bounded reads without a separate aggregate tool.
External OAuth/client compatibility, dependency security review, rate
limits, timeouts and deployment approval remain outstanding.


### TKT-137: durable MCP read-tool audit attribution

PR #65 merged at `d82f48b8e334188e66cfbc26011e19b30f58e60f`.
Owner-reported regression: 738 passing tests; pre-merge CI and owner-reported
post-merge checks passed.

The existing metadata-only MCP security event table gains nullable tool
name and outcome fields. Existing event rows remain intact. The authenticated
SDK context carries internal subject, workspace and grant identifiers derived
from the same persisted grant verification. These identifiers are never
returned as tool output and are not a substitute for independent per-call
authorization. Completed calls to known tools by authenticated clients record
the allowlisted tool name, categorical outcome, registered client, subject,
workspace and grant. This includes scope denials, invalid arguments, hidden
or absent resources, and sanitized execution failures. No arguments,
references, content, credentials or raw errors are stored. Unknown methods,
unknown tool names and failed transport authentication are not attributable
tool calls. A success is an operation outcome, not confirmation of delivery.

The tool result is withheld if its audit transaction fails; diagnostics
record only the fixed operation and audit-failure category. Attribution
remains available if a verified grant is revoked between authentication and
service execution. Cancellation before the audit commit may prevent a record;
no successful data result is deliberately released before that commit.
The migration is additive; downgrade loses the tool classification but
preserves event rows. Audit retention policy, storage/rate bounds and
database timeouts remain external activation gates. No new tool, write
capability for MCP clients, dependency, gateway change or production
activation is introduced.

Fourteen expected new backend cases cover audit writer validation, migration
preservation, durable HTTP-level attribution, registry consistency,
revocation and audit failure. Expected regression: 752. Migrated PostgreSQL
verification also checks durable attribution after revocation. Execution and
review remain required before merge.


### TKT-137: bounded MCP request and database resource consumption

PR #66 merged at `91ffe8d508aa624c421d6d3f3f5b8cd1bf1f2f4d`.
Owner-reported local regression: 752 passing tests. Both post-merge
workflows passed.

The development resource transport now has a process-wide token bucket
(30 burst, 120 requests/minute refill) before parsing credentials or
accessing the database. It covers canonical resource and protected-resource
metadata requests, including invalid credentials. Exhaustion returns HTTP
429 with a conservative Retry-After. The existing eight-exchange admission
limit and 16 KiB/10-second request-body bounds remain. Known authenticated
tool calls also share a budget keyed only by the verified user identifier
(20 burst, 60 calls/minute refill across that user's workspaces and grants).
A denied tool budget returns a sanitized MCP tool error with retry guidance;
it does not execute the service or amplify audit storage. At most 1024
subject buckets exist; only fully replenished buckets can be evicted.
There are no attacker-selected credential or address keys. Both budgets
are process-local and reset at restart; neither is a distributed or
persistent quota. An initial external fixture must use one process/replica.
An ingress limit and OAuth route protections are separate deployment gates;
a shared global quota alone does not prevent intentional starvation.

PostgreSQL MCP authentication, reads and audit commits use a distinct
connection pool (four connections, zero overflow, two-second pool wait,
three-second connect timeout). Server-side connection startup options
set a three-second per-statement timeout, one-second lock timeout and
ten-second idle-in-transaction timeout. The ordinary browser application
pool remains unchanged. Verify the actual deployment connection/proxy
supports these startup options; SQLite is only a local test fixture and
does not get these PostgreSQL bounds. Database pool checkout and server
timeouts are not a guaranteed total network or wall-clock timeout.
The tool adapter also applies a 15-second soft deadline from admitted tool
dispatch: it withholds successful data if the read or audit runs late.
No worker thread is deliberately abandoned to release capacity early;
a stalled network or driver may still delay a response. A late audit
commit can retain an operation-success event even when the result is
withheld, since success does not assert response delivery. SQL statement,
lock and pool timeout outcomes are sanitized and audited; credential
lookup database outages return a retryable HTTP 503 rather than a false
invalid-token response.

Fifteen expected additional backend regression cases (767 total) cover
atomic refill, bounded eviction, invalid identities, local SQLite fixture
behavior, pre-auth and subject throttling, deadline handling, sanitized
SQL/pool errors and authentication outages. The migrated PostgreSQL smoke
also exercises actual statement cancellation, lock timeout, recovery,
pool capacity and unchanged browser timeout settings. Execution is required
before merge. No new dependencies, migration, exposed write tools, gateway
configuration or production activation. Audit retention/storage policy,
dependency vulnerability review, OAuth/ingress protections and external
client/deployment compatibility remain release gates. Escalate to a shared
limiter only when multiple replicas or measured demand justify it.


### TKT-137: audit expiration and dependency review

PR #67 merged at `8cf4480a4b6ac8c35a0b1c8d91d196b34f3d0b14`.
Owner-reported regression: 767 passing tests. Both post-merge workflows passed.

The proposed development-fixture audit policy retains known read-tool events
for 90 days and known credential/authorization lifecycle events for 365 days.
Exact cutoff timestamps, recent events and unrecognized event categories
remain untouched. Existing expired credential cleanup remains separate.
Audit expiration is independently default-off and requires both
`MCP_MAINTENANCE_DEV_ENABLED=true` and
`MCP_AUDIT_RETENTION_DEV_ENABLED=true` in development. Do not enable
until the owner approves the policy and any preservation/incident/legal
hold requirements are resolved. Disabling the retention flag stops future
expiration ticks (an in-flight transaction may complete). There is no
request-controlled deletion or retention duration.

The existing maintenance worker claims its persistent schedule row and
deletes at most 500 eligible audit rows oldest-first per tick in the same
transaction as other maintenance. Selection and deletion apply the cutoff;
rollback restores rows and schedule together. No separate worker, schema
migration or recursive audit event per deletion. After commit, operational
diagnostics record only the aggregate number expired. This is a bounded
cleanup workload, not a hard database size limit or backup purge. At the
default one-minute cadence it can remove up to 720,000 eligible rows per
day, subject to availability and workload. A single-process tool rate
budget permits at most approximately 172,800 accepted resource requests
per day sustained (not all create audits). Monitor row counts, storage,
cleanup backlog and failures before changing capacity. Backups and
external log retention require their own approved lifecycle policy.
Unknown event types require explicit classification before expiration.

An independent GitHub workflow runs Python runtime and frontend dependency
advisory scans on pull requests, source-candidate pushes, weekly on the
default branch and manual dispatch. The Python scan resolves the runtime
requirements on Linux/Python 3.12, checks dependency consistency, and
uses a separately installed pinned PyPA pip-audit 2.10.1 against OSV,
including resolved transitive dependencies. It fails on known findings
or audit errors; no automatic upgrades or ignored advisory IDs. Frontend
npm audit uses the committed lockfile, including development dependencies;
high/critical findings fail the job and lower severities remain reviewable.
The scanner is CI-only, with read-only repository permissions and no
persisted checkout credentials. Review actual reports, skipped packages,
advisories, affected versions and remediation before external activation;
a green scan is not a guarantee of zero vulnerabilities. No OS image,
container base, runtime deployment artifact, experimental POC or separate
browser-test dependency scan is claimed. Actual deployment dependencies
must be checked at release. If a vulnerability requires an exception,
document applicability, mitigation, owner and expiry explicitly; no
blanket suppression. Configure required checks before external exposure
where repository branch protection permits. Weekly failures need owner
review even when no source changes occur.

Ten expected new backend cases (777 total) cover cutoff boundaries,
unknown events, bounded oldest-first batches, invalid parameters,
separate opt-in, transaction rollback and concurrent worker coordination.
PostgreSQL verification exercises audit expiration in the existing
maintenance claim. Local execution, CI and advisory results remain
pending. No new application dependency, schema migration, public exposure,
or automatic activation. Retention approval, dependency remediation if
needed, OAuth/ingress safeguards and external connector validation remain
release gates.


### TKT-137: isolated external ingress preparation (no public activation)

PR #68 merged at `d0c95da1cbee5ec5e97b314e0e8e4315ade5af98`.
Owner reported 777 backend and 241 frontend passing tests. All pre- and
post-merge workflows, including both dependency audits, passed. Audit
retention remains disabled pending explicit policy approval.

A separate `compose.mcp-fixture.yaml` stack builds the same backend
image but uses its own named project, database service, volume, private
bridge network, synthetic owner, one-day secure host-only session cookie,
and no AI provider. It publishes only `127.0.0.1:18765`, never a public
interface. No production gateway, standard Compose stack, deployment
configuration, database or environment file is modified. No existing data
may be imported. The entry point validates explicit approval, a dedicated
PostgreSQL host/database/user, unique random database password, exact
mcp-test-prefixed HTTPS hostname and callback-specific registration.
Seed requires an empty database; start checks migrated schema and
synthetic owner/foreign identity and project/ticket counts. The fresh seed
has eligible, private and foreign records plus child/history data. Only
the synthetic owner has a login credential; choose a unique password
interactively, not a production password.

The loopback-only fixture ASGI ingress is not installed in the standard
application. It requires an exact canonical Host and single HTTPS
forwarded-proto value and accepts only exact raw reviewed MCP metadata,
resource, authorization, login, consent, token, revocation and session
paths/methods. Other application paths, encoded aliases, query strings
outside authorization and compression are denied. It strips proxy
identity headers, disables Uvicorn proxy-header trust and access logs,
and fixes the downstream scheme for this dedicated listener. The
listener is not a standalone TLS endpoint or proof of authenticated
tunnel provenance; trust is limited to the same trusted local host,
Docker binding and verified Cloudflare HTTPS edge. Never bind it to a
LAN/public interface, share a tunnel with production, or accept HTTP
from the internet. Ordinary deployment routes are unchanged.

OAuth requests get a process-local 12-request burst and 30/minute
refill, with separate login burst 3 and refill 6/minute, four concurrent
OAuth exchanges, 8 KiB body and ten-second body-read bounds. Resource
requests retain their previously implemented budgets. PostgreSQL
fixture server settings apply statement/lock/idle transaction timeouts
to OAuth and ordinary login as well as resource calls; resource pool
remains isolated. No untrusted IP or token keys, raw credential logs or
public administrative route. These bounds do not replace edge abuse
protection, prevent quota starvation, or provide hard total network
deadlines. The fixture runs one worker/replica. Audit expiration stays off.

#### Local-only validation and later external activation gate

The current OpenAI custom MCP server documentation supports supplied
static OAuth client credentials. This fixture supports the existing
pre-registered public client and PKCE S256 only, not DCR, CIMD, client
secret authentication, refresh tokens, or stable callback mode
requiring issuer-response validation. Copy the exact callback-specific
redirect from the new private ChatGPT connection management screen;
do not guess an ID or relax the callback restriction. The current
15-minute access-token lifetime requires reauthorization; actual
ChatGPT compatibility and the need for refresh support are unverified.

Use Docker Desktop/local Docker, an explicitly separate env file outside
the repository (never the ordinary .env), and a fresh fixture project.
Set MCP_FIXTURE_APPROVED=yes, MCP_FIXTURE_DB_PASSWORD to a random 64
hex-character value, MCP_FIXTURE_ISSUER to the approved test hostname
(e.g. https://mcp-test.example.test for local validation),
MCP_FIXTURE_CLIENT_ID to a dedicated public ID, and
MCP_FIXTURE_REDIRECT_URI to the exact callback-specific URL. For CI only,
the synthetic callback is never contacted. Avoid printing the env file
or interpolated Compose config. Example commands, from repository root,
with the actual fixture env-file path substituted:

```
docker compose --env-file <fixture-env> -f compose.mcp-fixture.yaml config --quiet
docker compose --env-file <fixture-env> -f compose.mcp-fixture.yaml build mcp-fixture
docker compose --env-file <fixture-env> -f compose.mcp-fixture.yaml up -d --wait mcp-fixture-db
docker compose --env-file <fixture-env> -f compose.mcp-fixture.yaml run --rm mcp-fixture python -m app.mcp_external_fixture seed
docker compose --env-file <fixture-env> -f compose.mcp-fixture.yaml up -d mcp-fixture
```

Before any public exposure, independently verify the local listener
only binds loopback, exact host/proto routing, anonymous 401,
metadata, consent/token/revocation and all read tools. Configure a
separate named Cloudflare tunnel to http://127.0.0.1:18765 with the
exact public HTTPS hostname and fallback http_status:404; force HTTPS,
bypass cache, ensure correct Host and trusted forwarded proto,
edge rate limits and no request query/body/credential logging.
Do not require Cloudflare Access browser or service-token authentication
on ChatGPT protocol endpoints. Verify the edge policy and public behavior
before authenticating a synthetic account. Keep no other tunnel routes
and do not connect production. Stop the tunnel and disconnect the
private plugin first, then explicitly destroy the fixture's volume using
the same standalone Compose file and env path with down --volumes
--remove-orphans. Delete fixture env and dedicated DNS/tunnel route.
Only after synthetic external validation review actual deployment
artifact vulnerabilities, token lifetime/refresh, audit policy and
production activation separately.

References:
- https://developers.openai.com/api/docs/guides/custom-mcp-server
- https://developers.openai.com/plugins/build/auth
- https://developers.cloudflare.com/tunnel/get-started/
- https://developers.cloudflare.com/tunnel/reference/origin-parameters/

Thirty-six expected additional backend cases (813 total) exercise
allowlist, host/proto, privacy-safe forwarding, rate/body limits, login
validation and startup configuration. Container CI builds the distinct
fixture, seeds fresh PostgreSQL with CI-only passwords, and proves the
actual OAuth handoff/PKCE exchange, all eleven tool calls, privacy
filtering and revocation through loopback, without following any external
redirect. Local/CI execution pending; no Cloudflare changes, actual
ChatGPT registration, public exposure, dependency or schema migration.
