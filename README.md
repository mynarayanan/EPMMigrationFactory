# Oracle EPM Migration Workbench (v0.5.0)

Gated, auditable Oracle EPM migrations. **Cloud EPM → Cloud EPM (snapshot)** is implemented end to end.

```
frontend/   React + TypeScript (Vite)         → talks only to the REST API
backend/
  api/        FastAPI: auth, routes, schemas   → thin; no business logic
  core/       domain: state machine, gates, readiness, audit, jobs, reports
  connectors/ mock (fault-injecting), live EPM Automate
  alembic/    schema migrations (owned by Alembic, not create_all)
  config/     YAML rules: readiness, compatibility, patterns, validation
```

## Run locally (simulated EPM, no Oracle needed)
```bash
cd backend && pip install -r requirements.txt            # add requirements-dev.txt to run tests
DEV_PASSWORD=choose-one uvicorn api.main:app_factory --factory --port 8000     # migrates SQLite automatically
cd ../frontend && npm install && npm run dev                                   # http://localhost:5173 (proxies /api)
```
Sign in as `olivia` (operator), `alan` / `amy` (approvers), `root` (admin) or `sam` (operator+approver) with `DEV_PASSWORD`.
Click **New demo (clean)** or **(with issues)**.

Single container: `npm run build`, then `STATIC_DIR=../frontend/dist` on the API. See `Dockerfile` / `docker-compose.yml` (PostgreSQL).

## Tests
```bash
cd backend && pytest -q                         # 92 tests: domain, API, auth, OIDC, jobs, recovery, migrations
TEST_PG_URI=postgresql://… pytest -q            # the same suite on PostgreSQL
cd frontend && npm test                         # unit
npm run test:integration                        # real React app ↔ real uvicorn/FastAPI/SQLite, 3 users end to end
```

## Design decisions
- **API first.** All logic is behind FastAPI; the UI is replaceable. Domain code never imports web code.
- **Auth.** `dev` (local users, refused when `APP_ENV=production`, no default password) or `oidc` (RS256/ES256 via JWKS; issuer,
  audience, expiry enforced; `alg=none`/HS256-confusion rejected; roles mapped from a token claim). Roles are never taken from the client.
- **Segregation of duties.** Approver and executor of a step must be different people, even for a combined-role user.
- **Jobs.** Execution is queued in a durable `jobs` table (202 + polling). A partial unique index allows one active job per project
  across any number of API workers. Heartbeats + startup recovery mark crashed work `INTERRUPTED` without touching live workers.
- **Gates are enforced in the domain**, re-checked at every step; failed critical readiness checks force RED regardless of score.
- **Audit.** Hash-chained append-only log; SHA-256 evidence per step; Excel/JSON reports.
- **Secrets.** Only references (env-var name → password-file path). Raw `password` fields are rejected by the API schema.

## Creating projects with real environment details
Use **New project** in the UI. Each side is either *Simulated* or *Oracle Cloud EPM (live)*. For live you enter the environment URL,
service account, optional identity domain and the **name** of a server-side variable (must start with `EPM_`, e.g. `EPM_SOURCE_PWF`) whose
value is the path to an EPM Automate encrypted password file, **plus** the name of a second `EPM_*` variable (`secret_env`) holding the
REST credential (service-account password, or an OAuth 2 access token with `auth_scheme=bearer`). EPM Automate reads the `.epw` file; the
REST API cannot, so both are needed. Optional: `application` (required if the environment has several), `plan_type` (to count dimensions)
and `base_snapshot`. **No password ever goes through the browser or the database.**
Server-side guards (the UI mirrors them, the API enforces them): https only, default port, no credentials in the URL, no IP literals or
localhost, host must end with an allowed suffix (default `.oraclecloud.com`; override with `EPM_ALLOWED_HOST_SUFFIXES`), and only `EPM_*`
variable names are accepted, so a user cannot make the connector read `DATABASE_URL`, `JWT_SECRET` and the like.

## Editing a project
**Edit project** on the project page. Name, client, owner and date can always be changed. Environments can be changed only until execution
starts (and not while a job runs). An environment change deliberately discards everything derived from the old one: the readiness
assessment (shown as out of date), the plan, step approvals, and simulated state; connectivity and inventory must be collected again before
the project can be re-assessed. Every edit is written to the audit log with a before/after diff.

## Live Oracle connector (v0.5.0): what it does and how far it is verified
| Step | Mechanism (from Oracle's documentation) |
|---|---|
| Connectivity | `GET /HyperionPlanning/rest/` (reachability + auth), EPM Automate binary check and `login`/`logout` |
| Inventory | Planning REST v3: applications, substitution variables, dimensions per plan type (paginated); Migration REST v2: artifact categories and artifacts per category |
| Export | `POST /interop/rest/v2/migration/snapshots/repeatexport` (repeats an EXISTING snapshot's export settings, default "Artifact Snapshot"), then polls the Job Status link (status -1 running, 0 success) |
| Transfer | EPM Automate, signed in to the TARGET: `copySnapshotFromInstance SNAPSHOT SRC_USER SRC_PWFILE SRC_URL` |
| Import | EPM Automate, signed in to the TARGET: `importSnapshot SNAPSHOT` |

**Verified:** against documentation-faithful fakes only: a fake Oracle HTTP server (auth, 401/403/404/5xx, retries, job polling,
failed jobs, timeouts, pagination, cross-host link refusal, no secret in messages or commands) and a fake EPM Automate command runner.
**Not verified:** any real Oracle environment. Response shapes were taken from Oracle's docs and may differ in details.
**Not collected (reported as `not_collected`, never as zero):** users, groups, integrations, data-intersection counts and control totals.
Oracle's documentation we found has no REST API for them, so the capacity check and business reconciliation have no live data yet.
**Operational limits:** the API host must have EPM Automate installed (Render's Python service does not; use a container image that
includes it). EPM Automate sessions are serialised process-wide. `copySnapshotFromInstance` fails during daily maintenance.
Repeat export needs an existing snapshot. Source and target must both be live to use the live transfer. Pilot in non-production first.

## Known gaps (read before relying on this)
1. **Never run against a real Oracle EPM instance** (see above). Live data-volume and control-total collection is not implemented.
2. **OIDC is verified with locally generated keys and a stubbed JWKS, not a real IdP.** The browser UI has **no OIDC login flow**
   (authorization-code + PKCE, e.g. `oidc-client-ts`); SSO deployments need that added. Dev login works.
3. **UI verified in jsdom, not a real browser.** Behaviour is tested end to end; visual layout, responsive behaviour and
   cross-browser rendering have not been looked at.
4. `Dockerfile` / `docker-compose.yml` were written but **not built or run** (no Docker in the build environment).
5. Jobs run on in-process threads (durable state, recoverable). Move to Celery/Arq for horizontal scale.
6. All authenticated users can see all projects (no per-project ACL). Only the `cloud_to_cloud` pattern exists.
   No approved-exception workflow for failed validations yet; failures are retried or rerun.

## Deploying (Vercel for the UI, a container host for the API)
- **UI → Vercel:** import the repo and set **Root Directory = `frontend`** (the repo root has no `index.html`; deploying the root gives
  `404 NOT_FOUND`). `frontend/vercel.json` sets build/output and the SPA fallback. Add env var `VITE_API_BASE=https://<your-api-host>`
  *before* building (Vite bakes it in at build time).
- **API → NOT Vercel.** It uses background job threads, heartbeats and (optionally) local files; serverless functions are stateless and
  short-lived. Run the `Dockerfile` on Render / Railway / Fly.io / Azure Container Apps with PostgreSQL, and set
  `CORS_ORIGINS=https://<your-ui>.vercel.app`.
