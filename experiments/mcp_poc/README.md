# TKT-137: local MCP proof of concept

Synthetic-only, unauthenticated, single-process experiment. No application
imports, database, real tickets, credentials, infrastructure or deployment
changes. Do not expose this server publicly, including through a tunnel.
All local clients share the same temporary store; it is not user-isolated.
Never send real data. Restart to discard records. Capacity: 64 records;
idempotency keys are retained for the lifetime of those records.

Uses the official Python MCP SDK 1.30.0 maintenance release for the
handshake-era compatibility experiment. Reevaluate the supported SDK version
before authenticated or public deployment. See https://py.sdk.modelcontextprotocol.io/v1/
and https://github.com/modelcontextprotocol/python-sdk/releases.

## Windows setup (Python 3.12+)

From the repository root:

```powershell
cd experiments/mcp_poc
python -m venv "$env:TEMP\telaryn-mcp-poc-venv"
$py = "$env:TEMP\telaryn-mcp-poc-venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py -m pytest check_mcp.py -v
& $py server.py
```

The server listens on http://127.0.0.1:8765/mcp. In a second terminal run
`npx @modelcontextprotocol/inspector`, select Streamable HTTP, enter the URL,
connect, then list tools. Do not disable Inspector's security protections.

Test ping, server_info and echo, then write with message "synthetic record"
and idempotency_key "test-001". Copy the returned record_id into test_read,
verify the message, and repeat the write with the same key and message.
The repeat must return the same identifier and created=false. A different
message with that key must return an error. Stop the server with Ctrl+C.

The explicit pytest check exercises ASGI Streamable HTTP initialization,
tool discovery, annotations, calls, structured results, validation and
write/read/replay behavior. Inspector tests the real listening socket.
Neither proves ChatGPT compatibility.

## Local verification evidence — 2026-12-12

Owner-reported verification at commit `32dad8aae8c9bbb9c9232586333d1e4b23067b19`:

- Python 3.12.0 on Windows, isolated SDK environment: 1 pytest test passed
  in 1.31 seconds; one Starlette TestClient dependency deprecation warning.
- Independent MCP Inspector connection, discovery and invocation of all five tools.
- Synthetic write/read-back and same-key replay returned the same record identifier;
  replay reported `created=false`.
- No real application data or remote endpoint involved.

PR #29 source review CI passed backend, frontend and container/migration jobs;
private history secret audit passed. Source-boundary and publication-gate jobs
reported four new experiment paths outside the explicit allowlist. The proposed
exact-path allowlist is subject to owner review; content and history scans remain
enabled. No production deployment is authorized.

## Subsequent gate

Review authentication, transport security, exposure, abuse limits, isolation
and client compatibility before any remote deployment. A synthetic HTTPS
endpoint may be considered after approval; never expose this local instance.
A real Telaryn integration must reuse authorized application services.

TKT-137: the owner has marked ST-002 and AC-002 complete for local
verification only. External authenticated connectivity remains unverified. ST-001 / AC-001 remain open pending authenticated and write
client feasibility. No other acceptance criteria are claimed complete.

## Separate authenticated synthetic experiment (ST-010 candidate)

`auth_server.py` is a second server, listening only on 127.0.0.1:8766.
Do not tunnel it or connect it to any real application or account.
It uses the existing isolated MCP SDK pin and SDK bearer authentication
with explicit resource validation. The issuer is deliberately nonexistent;
there is no OAuth authorization server, browser login, discovery compatibility,
refresh flow, or production authentication. A token is valid only in the
current synthetic process. No real Telaryn sessions are used.

From the repository root in PowerShell (reuse the isolated venv):

```powershell
cd experiments/mcp_poc
$py = "$env:TEMP\telaryn-mcp-poc-venv\Scripts\python.exe"
& $py -m pytest check_mcp.py check_auth_mcp.py -v
```

The new explicit protocol tests create independent in-memory fixtures. They
exercise missing/invalid/expired/wrong-resource/revoked credentials, two
users and two workspaces, a single user with grants to both workspaces,
overlapping local IDs, foreign opaque IDs, workspace/identity override,
role and scope restrictions, AI-excluded tickets and parent projects,
archive restrictions, live membership and account changes, replay isolation,
privacy revalidation and concurrent retries.

Optional manual launch (PowerShell, from experiments/mcp_poc):
```powershell
$alpha = & $py -c "import secrets; print(secrets.token_urlsafe(32))"
$bravo = & $py -c "import secrets; print(secrets.token_urlsafe(32))"
$env:TELARYN_POC_ALPHA_TOKEN = $alpha
$env:TELARYN_POC_BRAVO_TOKEN = $bravo
try { & $py auth_server.py }
finally {
    Remove-Item Env:TELARYN_POC_ALPHA_TOKEN, Env:TELARYN_POC_BRAVO_TOKEN -ErrorAction SilentlyContinue
}
```
The launcher removes credentials from its own environment and rejects missing,
short, malformed or duplicate values without printing them. The parent shell
retains its variables until cleanup; use only synthetic values and close the
shell after testing. Configure Inspector for Streamable HTTP at
http://127.0.0.1:8766/mcp with the corresponding Bearer authorization header.
Copy the values locally before launch or view them in a separate local terminal
when needed; do not share them or disable security protections.
Both credentials expire after 15 minutes; stop the server to discard all state.
The Alpha token is read/write; Bravo is read-only. Automated tests additionally
exercise a separate Bravo grant for the same user as Alpha. Five launcher
regression cases were added after the initial ten passing tests; rerun all
15 cases after implementation changes. No hidden console input is required.

Tool definitions are discoverable after authentication; each invocation
independently validates its grant, role, scope and workspace. No user or
workspace selection is accepted in tool arguments. The strict argument
guard rejects unexpected top-level fields because the SDK's default argument
model may ignore them. The experimental store is bounded, locked and
process-local. It is not durable, and the synthetic write path is not a
production human-approval mechanism. No journal tools, real application
service reuse, audit persistence, browser-session revocation checks, or
production authorization criteria are claimed verified by these tests.

The original unauthenticated POC remains unchanged and loopback-only.
Review the exact two new source paths; no broad allowlist exception.
Run both explicit test modules locally; ordinary root pytest does not
discover them. Owner-reported Windows verification at the PR #31 implementation head
`7cb545e03fb3dac5e910e751aca26cf583c13030`: all 10 tests passed in 3.38s
(Python 3.12.0, pytest 9.2.0); one existing Starlette TestClient dependency
deprecation warning. Source Review CI (49062514614) and Private History
Secret Audit (49062514573) both passed at that head. These results verify
the isolated synthetic experiment only. Actual OAuth client compatibility remains unverified.


### Final synthetic authorization verification (13 December 2026)

Owner-reported local regression run after launcher changes: 15/15 tests
passed in 2.42 seconds (Windows, Python 3.12.0, pytest 9.2.0), with the
same Starlette TestClient dependency deprecation warning and no failures.
PR #31 was squash-merged at `6b7af61310cb62a335076ac6447e07b810427df9`.
Both pre-merge workflows passed at `026c612a75c161c49d5e4e1bd64e6ae4a07bba4a`
(Source Review CI 49064572259; Private History Secret Audit 49064572271).
Both post-merge workflows passed (49066036687 and 49066036697).

Independent live loopback HTTP verification, using PowerShell rather than
Inspector's automatic OAuth discovery, established:

- Startup with two temporary synthetic bearer credentials and successful
  authenticated MCP initialization with protocol version 2025-03-26.
- Alpha identity: user-a, alpha, projects:read, tickets:read, tickets:write.
  Listing returned only eligible Alpha records (ordinary and archived),
  not the private tickets or private-project tickets.
- Bravo identity: user-b, bravo, projects:read, tickets:read.
  Owner confirmed the Bravo ticket retrieval; full Bravo listing was not
  transcribed. The automated suite verifies complete listing isolation.
- Bravo create attempt returned isError=true and Insufficient permission.
- Initial Inspector attempt returned HTTP 401 and attempted issuer discovery;
  the synthetic issuer is intentionally nonexistent. Direct HTTP with the
  correct credential succeeded. Inspector-specific authenticated linking
  has not been verified.

No real Telaryn data, credentials, OAuth provider, remote exposure or
production access was involved. ST-010 and ST-006 remain in progress;
AC-014 through AC-021 require authoritative application implementation
and verification. The next gate is OAuth provider feasibility and a
separate standards-compliant synthetic authorization flow.

## Live browser OAuth experiment (PR #34 candidate)

This is a separate loopback-only increment following the 37 passing
Authlib feasibility tests. The original test-fixture authorization mode
remains available. Browser mode adds temporary random synthetic user login
codes, an HTML workspace consent form, a predefined public client with
PKCE, callback state validation, and an Authlib RFC 7009 revocation endpoint.
Do not expose these endpoints through a tunnel, proxy or public deployment.
The browser cookie is scoped to the authorization path; it is not a real
Telaryn session. Login and consent use nonce checks; grant decisions and
tokens remain process-local. These are feasibility controls, not production
login or session-hardening approval.

From a clean checkout of the feature branch:

```powershell
cd C:\Dev\Telaryn\experiments\mcp_poc
$oauthPy = "$env:TEMP\telaryn-mcp-oauth-venv\Scripts\python.exe"
& $oauthPy -m pytest check_mcp.py check_auth_mcp.py check_oauth_poc.py check_live_oauth.py -v
```

Expected 47 cases (37 prior, 10 new). Owner confirmed all 47 passed.
Stop any earlier synthetic servers occupying ports 8766 or 8767.
In the first PowerShell terminal run:

```powershell
& $oauthPy live_oauth_server.py
```

The server prints fresh synthetic login codes for user-a and user-b once.
Do not paste these codes into chat, save them, or enter real account
credentials. The same process hosts OAuth on 127.0.0.1:8767 and MCP on
127.0.0.1:8766. No access token is printed by the client. In a second terminal:

```powershell
cd C:\Dev\Telaryn\experiments\mcp_poc
$oauthPy = "$env:TEMP\telaryn-mcp-oauth-venv\Scripts\python.exe"
& $oauthPy live_oauth_client.py --user user-a --workspace alpha --write
```

In the browser, sign in using user-a's temporary code and approve Alpha.
The independent local client opens 127.0.0.1:8768/callback, validates the
returned state, exchanges the code, checks MCP discovery and workspace
visibility, creates one synthetic ticket and retries with the same
idempotency key, then revokes the credential and checks HTTP 401.
The callback listener times out after three minutes. Use the browser
prompt rather than copying access tokens.

Then run the read-only case:

```powershell
& $oauthPy live_oauth_client.py --user user-b --workspace bravo
```

Sign in as user-b and approve Bravo; the client checks read-only write
rejection and independent token revocation. Both commands use only
synthetic fixtures. Stop the launcher with Ctrl+C and close browser tabs
after testing. Restarting the server discards all grants, records,
login credentials and sessions.

The live tests are not ChatGPT compatibility evidence. No remote
HTTPS, refresh-token flow, real user login, persistent grants, production
service reuse, or human approval of real mutations is implemented.

### Live verification evidence

The owner confirmed successful browser-based local OAuth verification,
including the Bravo read-only workflow, at the PR #34 implementation
head `d223a1d04f64e930cb6a51e8c00a6ecff59342ab`. This is an
owner-reported result. The owner subsequently confirmed all 47 explicit
regression cases passed and supplied live server logs showing the session
manager starting and processing tool discovery and invocation requests
for the two client workflows. The supplied excerpt contains no exceptions.
Stateless session termination messages are expected. Individual client
PASS lines were not transcribed; the live result is owner-confirmed. Exact-head Source Review CI (49110560873) and Private History
Secret Audit (49110560857) both passed. This evidence-only update
requires refreshed repository checks. External ChatGPT OAuth
compatibility and production authorization remain unverified.

## Simulated external HTTPS hardening (PR #36 candidate)

PR #35's external security gate was squash-merged at
`581a21b18c709febbe5c139d61441de7ddec7e2e`. Both post-merge workflows passed
(Source Review CI 49116907357; Private History Secret Audit 49116907374).

This increment parameterizes the existing synthetic store's resource and
client identity, Authlib's issuer/registration and cookie security,
and MCP tool-level OAuth scope declarations. It uses an ASGI ingress gate
with an isolated a2wsgi adapter, exact HTTPS host/path/method checks,
bounded requests and body reads, global rate/concurrency/lifetime limits,
no-store responses and rejection of foreign origins. Incoming proxy headers
are ignored; the simulated scope itself must already be HTTPS. Browser-mode
external login and consent are bounded, expiring, server-side transactions.
The simulation uses one in-memory store and no real accounts.

The predefined client accepts one configured auth method (none,
client_secret_basic or client_secret_post); no dynamic client registration
or client metadata fetching is implemented. All three methods require S256
PKCE and an exact callback. The test callback and issuer are reserved
synthetic fixtures, not a real ChatGPT registration. RFC 9207 issuer
response identification is not advertised; the callback-ID-specific
ChatGPT URI must be copied from actual management settings in a later gate.

From the experiment directory:

```powershell
$oauthPy = "$env:TEMP\telaryn-mcp-oauth-venv\Scripts\python.exe"
& $oauthPy -m pip install -r requirements-oauth.txt
& $oauthPy -m pip check
& $oauthPy -m pytest check_mcp.py check_auth_mcp.py check_oauth_poc.py check_live_oauth.py check_external_oauth.py -v
```

Owner-reported local verification at PR #36 implementation head
`87c2dec709da1ae637a8073747d01b97a7eb8503`: 76/76 cases passed (47 prior + 29 new) in 5.36 seconds,
with one previously observed Starlette TestClient dependency deprecation
warning and no failures. This is simulated HTTPS verification, not a live
TLS or ChatGPT connection. The resolved-environment dependency advisory audit was subsequently
completed as recorded below.
The new tests exercise simulated HTTPS, three predefined client methods,
secure cookies, matching metadata, authentication challenges, tool scopes,
workspace isolation, revocation, origin/path/method/size rejection,
proxy-header spoofing, bounded rate/lifetime and stale-login replay.

Do not launch, tunnel or expose this simulation. No external listener is
provided. Before actual external use, review all resolved dependencies
and advisories, verify serving configuration, trusted loopback edge
transport and forwarded HTTPS reconstruction, test concurrency and
shutdown behavior under real sockets, verify logging redaction across
the entire edge/origin chain, and collect the actual client registration
requirements. Those gates remain open. A successful test run establishes
in-process HTTPS configuration feasibility only, not real TLS, remote
transport, ChatGPT compatibility or production readiness.

Reference: https://developers.openai.com/plugins/build/auth

### Dependency advisory audit and post-remediation verification

Owner supplied pip-audit output on 13 December 2026 for the isolated
OAuth virtual environment. Initial scan reported 14 findings in pip
23.2.1 (seven distinct advisory IDs, repeated in the output); no other
package findings were reported. After upgrading pip to 26.3.1, the
follow-up JSON audit reported "No known vulnerabilities found", empty
vulnerability lists for the resolved packages and no fixes required.

Key audited versions: mcp 1.30.0, Authlib 1.9.11, Flask 3.1.3,
a2wsgi 1.10.10, Starlette 1.10.0, Uvicorn 0.56.0, Werkzeug 3.1.9,
cryptography 51.0.1, httpx 0.29.0 and pytest 9.2.0. The explicit five-module
regression suite was rerun under Windows Python 3.12.0: 76 passed,
one known Starlette TestClient deprecation warning, in 5.02 seconds.
Evidence is owner-supplied terminal output, not independently executed
CI. No dependency advisory findings remain in this scan; this is not a
guarantee of absence of vulnerabilities. The supplied transcript does
not include pip check output. PR #36 was merged at
`a0c141928d448f19924171ebd60d5e824a1d842b`; both post-merge workflows passed
(Source Review CI 49118192824 and Private History Secret Audit 49118192821).

## Authenticated loopback origin and socket verification (PR #37 candidate)

The new launcher runs a single Uvicorn worker on 127.0.0.1:18769,
never a public interface. It requires explicit local-edge enablement,
a canonical configured HTTPS issuer, exact registered callback, client
auth method, and a separate random edge credential. Configuration values
are consumed from the process environment. Confidential client and edge
credentials must differ; only digests are retained by the app. No
production identity, session, workspace or database is used.

The edge contract is intentionally narrow: the actual peer must be
IPv4 loopback, with exactly one matching X-Telaryn-Poc-Edge credential,
exact public Host and exactly one X-Forwarded-Proto: https value.
Uvicorn proxy-header handling is disabled. The authenticated wrapper
reconstructs the canonical HTTPS scope, removes the edge credential
and discards caller forwarding headers before the existing ingress
gate. No request can select a different issuer, resource or workspace.
This is a trust contract for a future reviewed TLS-terminating edge;
the header alone is not TLS or proof of Cloudflare provenance.
Do not enable a public route until a separate review establishes that
the edge enforces HTTPS, overwrites (never passes through) the private
edge credential, preserves the expected Host, and prevents the
credential from being returned or logged. Do not put it in source,
a URL, public DNS, or client-visible configuration.

Access logs are disabled and selected application loggers restricted
in the launcher; real edge/origin redaction remains to be verified.
The origin has bounded concurrency, request-body/time limits,
short keep-alive, a 30-minute process acceptance window and a bounded
graceful shutdown. The lifespan handler clears grants on shutdown.
The main entry point also clears grants on exit. Restarting discards
the entire synthetic store. There is no refresh flow and no persistent
credential or ticket store. This remains an experimental server.

Run the expanded suite from the experiment directory:

```powershell
$oauthPy = "$env:TEMP\telaryn-mcp-oauth-venv\Scripts\python.exe"
& $oauthPy -m pip check
& $oauthPy -m pytest check_mcp.py check_auth_mcp.py check_oauth_poc.py check_live_oauth.py check_external_oauth.py check_external_socket.py -v
```

Owner-reported local verification at PR #37 implementation head
`49b8f9a04842adc4020c3df0e1f488067cf77899`: all 92 cases passed (76 prior and 16 new) in 18.48
seconds, with one previously observed Starlette TestClient deprecation
warning and no failures. Real loopback TCP and simulated trusted edge
behavior are verified by the explicit suite; actual Cloudflare and TLS
transport remain unverified.
The new test module starts Uvicorn on a prebound ephemeral loopback
socket, uses a test-only HTTPX transport to emulate the trusted TLS
edge, and checks runtime configuration, OAuth discovery, login,
workspace consent, read-only denial, foreign-ID isolation, concurrent
idempotent writes, revocation, forged edge headers, concurrency and
deadline/shutdown behavior. It performs real TCP requests, not real
TLS or Cloudflare requests. No external network is needed for these
tests. No new package is required by this increment.

Do not launch the origin manually or configure a tunnel as part of this
PR. External client registration, verified edge header injection and
logging controls, actual TLS, final dependency advisory scan and
owner-approved exposure remain separate gates. The socket tests are
not ChatGPT compatibility evidence. No production readiness is claimed.

### Local origin port correction (PR #38 candidate)

During tunnel setup the owner observed an existing Windows HTTP.sys
listener on 127.0.0.1:8769 (PID 4, active request queue associated with
another process). Port 18769 had no TCP entries at the time of inspection.
Use 127.0.0.1:18769 for the experimental origin and the dedicated tunnel
service URL. Do not stop or modify the unrelated Windows service.
Recheck port availability before launch. Keep the tunnel stopped until
the dedicated route points to the corrected port and verify that the
stopped origin produces a tunnel connection error before enabling it.
The 92-case suite previously passed on the PR #37 implementation;
the owner subsequently verified 92/92 cases in 19.67 seconds, with one
known deprecation warning and no failures. PR #38 merged at
`7226f5cd32cf543ff408a51479ece4d6f6960a99`; both post-merge checks passed. Network tests use
ephemeral loopback ports and are independent of the launcher default.

### Live edge verification and ChatGPT locale compatibility (PR #39 candidate)

On 13 December 2026, the owner configured a dedicated Cloudflare Tunnel
and hostname, a scoped static edge-header overwrite and cache bypass.
The previous port returned an unexpected-path HTTP 400 from an existing
local Okta Verify listener; after correcting the route to 18769 the
owner observed the expected Cloudflare 502 with the origin stopped.
The owner subsequently supplied live HTTPS results from the synthetic
origin: OAuth metadata 200, protected resource metadata 200,
unauthenticated MCP 401 with resource metadata challenge, and direct
loopback request without edge authentication 403. Metadata advertised
S256, the configured public client auth method, and the correct resource.
Responses included no-store. These observations are owner-reported;
the header-overwrite spoof test, complete edge logging review, and
final repeat advisory audit results have not been supplied.

The actual ChatGPT Plus custom-plugin UI exposed user-defined OAuth
client registration, a callback-specific HTTPS URI, optional secret,
token auth method none, manual endpoints, PKCE and scope configuration.
The owner confirmed the copied callback matched the existing validator.
Automatic discovery failed in the open configuration dialog; manual
metadata entry was used. The first browser authorization request
returned invalid_request. The owner reported its nine parameter names:
response_type, client_id, redirect_uri, scope, code_challenge,
code_challenge_method, resource, state, ui_locales. The previous
allowlist accepted exactly the first eight.

This increment permits one optional bounded locale preference
(ui_locales, up to 128 characters, space-separated language-tag-shaped
values). It does not localize the synthetic UI or change identity,
workspace, scopes, callback, PKCE, state or resource enforcement.
Duplicates and other unknown parameters remain rejected; the full
request remains bound to login and consent. Eight new regression
cases cover a complete read-only flow, invalid/duplicate/unknown
extensions, missing resource and locale tampering. Test locale
values are synthetic examples, not captured user values.

Owner-reported local verification at PR #39 implementation head
`ebcc92ee781b899a8710030495a76f840870fa2e`: all 100 cases passed (92 prior + 8 new) in 20.91
seconds, with one known Starlette TestClient deprecation warning and
no failures. Actual ChatGPT authorization retry remains pending. Stop the experimental origin before changing branches.
Repeat the dependency audit and live security checks before retrying
with a fresh ChatGPT authorization request. Keep the same exact
registered callback if the dialog is unchanged; a new registration
may generate a new callback. Do not persist actual callback IDs,
login codes, tokens or edge credentials in repository evidence.
Successful ChatGPT token exchange and tool execution remain unverified.

### Browser session handoff compatibility (PR #40 candidate)

PR #39 merged at `bbb2780455d98617e25ce55b3a73a5e22372e208`; both
post-merge workflows passed. Owner confirmed local baseline and the
ui_locales fix. A fresh ChatGPT authorization attempt reached
/authorize/login but returned invalid_request, including after refresh.
The owner observed the synthetic session cookie in browser storage
with the expected attributes, but DevTools reported "No request
cookies were sent" for the failed login request. The server requires
the pending authorization request from that cookie at this endpoint.
Strict SameSite is a leading hypothesis, not a proven exclusion reason.

Set explicit SameSite=Lax only for the external synthetic OAuth mode.
Lax allows top-level cross-site safe-method navigation while limiting
cross-site unsafe-method cookie transmission; it is not SameSite=None.
The local mode stays Strict. Secure, HttpOnly, host-only and
/authorize path scope are retained. Exact-origin POST checks,
single-use login/consent transactions, PKCE, resource and workspace
binding, scope checks and independent revocation remain unchanged.

Six additional tests cover initial redirect cookie attributes,
missing-session denial and absent/foreign Origin on login and consent
POSTs with an established session. Existing external cookie assertions
are updated to Lax. Owner-reported local verification at PR #40 implementation head
`c5025118881a5f6021b7f961c59133195512b3cf`: all 106 cases passed (100 prior + six new).
Execution duration and warning summary were not supplied. Actual
browser session handoff verification remains pending. HTTPX/TestClient do not enforce browser SameSite policy;
successful tests establish the emitted cookie and server-side
validation contract, not actual browser compatibility.

Reference: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie

Stop the origin before updating code. Retry fresh authorization with
the same plugin and exact callback; clear only the experimental
hostname's stale session cookie if needed. The actual browser handoff,
token exchange and authenticated ChatGPT tool execution remain open.

### Browser form Origin compatibility (PR #41 candidate)

PR #40 merged at `47b1e16d2dc269041f5d87a07813a0c42841c882`.
Owner reported reaching the synthetic login flow after the cookie
change, followed by invalid_origin. DevTools confirmed the failing
request carried Origin: null. Both Flask and the ASGI gate previously
forced Referrer-Policy: no-referrer. Browser documentation describes
null Origin on ordinary form POSTs under that policy.

Apply strict-origin only to successful GET HTML login and consent
documents in external mode, at both response-header layers. This
permits origin-only referrers without paths or query parameters.
Keep no-referrer on redirects, metadata, errors and API responses.
Do not accept null, absent or foreign origins for login or consent
POSTs. Exact origin, nonce, workspace, scopes, PKCE and resource
binding remain required.

Four additional regression cases (110 total expected) cover explicit
null-origin rejection for both forms, a full read-only flow verifying
the narrow response policy, and Flask policy consistency. Existing
tests are HTTPX/Flask based and cannot establish real browser Origin
generation. Owner-reported local verification at PR #41 implementation head
`343accd3c8121b11bfaec3e96b3e8186fe3687af`: all 110 cases passed (106 prior + four new).
Execution duration and warning summary were not supplied. A fresh
browser authorization retry remains pending. No new dependencies, credentials, production changes
or Cloudflare configuration changes are introduced.

References:
- https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Referrer-Policy
- https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Origin

Actual ChatGPT token exchange and tool invocation remain unverified.
A future browser-driven regression suite should cover the full
cross-site redirect, cookie, form submission and callback sequence.

### Authenticated ChatGPT end-to-end verification (PR #42 candidate)

On 13 December 2026, the owner successfully connected the custom
Telaryn MCP POC plugin in ChatGPT Plus using the synthetic OAuth
authorization server. PR #41 merged at
`4a785cb917a2a20815792fe031994d309e9545b9`; both post-merge workflows
passed. The owner reported all 110 regression cases passed.

Live browser consent for user-b initially offered no eligible
workspace because ChatGPT requested projects:read, tickets:read
and tickets:write. This is consistent with the synthetic reader
role denying write scope. Why ChatGPT requested the combined
scopes despite the intended read-only defaults remains to be
investigated. The subsequent owner authorization used user-a,
workspace alpha, with all three scopes.

All six MCP tools became discoverable and were successfully
invoked directly from the ChatGPT conversation through the
authenticated plugin, not the independent HTTPX client:

- whoami returned user-a, alpha, and the three requested scopes.
- list_projects returned PRJ-001 alpha project and PRJ-003 alpha archive.
- list_tickets initially returned TKT-001 alpha ticket and TKT-004
  alpha archived ticket. Private fixtures were absent.
- get_ticket retrieved TKT-001 successfully.
- create_ticket created one disposable synthetic ticket TKT-005
  in PRJ-001, with replayed=false. An identical retry returned
  the same opaque identifier and replayed=true.
- update_ticket changed the title of TKT-005, with replayed=false.
  An identical retry returned the same updated record and replayed=true.
- Subsequent get_ticket returned the updated title; list_tickets
  contained exactly one record with the new ticket's identifier.

This establishes actual ChatGPT OAuth authorization, tool discovery,
authenticated reads and synthetic writes, and sequential idempotent
retries. The live reader consent denial is owner-reported; the
successful tool results were directly observed by the assistant.
No real Telaryn data, user accounts, credentials, production
services or database were involved. No live cross-workspace
token switching, revocation or token refresh was demonstrated
in ChatGPT. Automated synthetic isolation and revocation tests
remain separate evidence. Browser-driven automation, final edge
logging review, repeated advisory audit evidence, persistent
authorization, production service reuse and real-write approval
remain open. Stop both experimental processes and remove the
temporary public route and scoped edge credential rule after
testing; revoke/remove the test plugin connection. The in-memory
store and grants are discarded at origin shutdown.

This is proof of authenticated client feasibility, not production
readiness or completion of the entire TKT-137 implementation.
