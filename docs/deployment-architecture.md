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
