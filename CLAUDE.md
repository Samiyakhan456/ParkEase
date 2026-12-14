# ParkEase: working notes for Claude Code

The specification is `ParkEase_Technical_Specification.md` (repository root). Read it before
changing behaviour. Record anything that departs from it in `docs/DECISIONS.md`, and map every
requirement ID to code and tests in `docs/TRACEABILITY.md`.

## Working with the owner
- Build gate by gate (spec section 20). After each gate: lint, types, boundaries and the full
  test suite green; README and this checklist updated; commit `gate-N: <summary>`; then **stop
  and wait for the owner's approval** before the next gate.
- Give a short breakdown before building; ask when a reference or requirement is unclear.
- Never claim something works without having run it. Report skipped or failing tests plainly.
- Frontend: the owner's reference images and design choices win over spec 15.2/15.3 (see
  `docs/DECISIONS.md` F1). The blue car is intentional; never recolour it.
- Commits stay local; nothing is pushed unless the owner asks.

## Commands
| What | Command |
|---|---|
| Create `.env` and fill in its empty secrets (never changes a set one, prints no value, mode 600) | `make env` (`make up`, `make worker`, `make makemigrations` and `make loadtest` run it first) |
| Start everything (db, redis, mailpit, api, worker) | `make up` (API on http://localhost:8000, or `API_PORT=8001 make up`) |
| Open the API to other devices on the same network (db, redis, Mailpit stay local) | `API_BIND=0.0.0.0 make up`, then `http://<Mac's IP>:<port>`; plain `make up` closes it again |
| Stop | `make down` |
| Logs | `make logs` |
| Only db + redis (for tests) | `make services` |
| Create the virtualenv | `make venv` (Python 3.12) |
| Tests with coverage | `make test` |
| Lint / format | `make lint` / `make format` |
| Types (strict: `app/` and the seed, demo and benchmark scripts) | `make typecheck` |
| Module boundaries | `make imports` |
| All CI checks | `make check` |
| Apply migrations | `make migrate` (the api container also migrates on start) |
| New migration | `make makemigrations name="add users"` (review it; add triggers by hand) |
| First admin | `make create-admin email=ops@example.com` (asks for the password) |
| Scanner key for a listing's gate (printed once) | `make create-scanner listing=<id> [gate="Main gate"] [name="Guard phone"]` |
| Seed data (20 hosts, 10,000 listings, demo accounts, four weeks of activity; prints the demo gate's scanner key once) | `make seed` (stack running; stops the worker meanwhile) |
| Demo passwords and a car parked past its booking (asks for one password) | `make demo` (after `make seed`; then follow `docs/DEMO.md`) |
| Search latency benchmark | `SEARCH_REQUESTS_PER_MINUTE=100000 make up`, `make seed`, then `make bench` |
| Load test (50 users, 70/20/10; writes test drivers, scanners, bookings) | as for the benchmark, then `make loadtest` (pass the same `API_PORT`) |
| Prometheus (scrapes api and worker) | `docker compose --profile observability up -d prometheus`, http://127.0.0.1:9090 |
| Worker in the foreground | `make worker` |
| Demo deployment (Vercel pages, Render API + worker + database; D91) | `vercel.json`, `render.yaml`, `scripts/render_start.sh`; push to `main` and both redeploy |

Tests need `make services` running (db, redis, mailpit). They use the database
`parkease_test` (created and migrated automatically, emptied before each test that uses it) and
Redis db 15. They get fixed test-only secrets from `tests/fixed_secrets.py`, which
`tests/conftest.py` imports before anything imports the app; nothing in `app/` has a built-in
secret (D89), and production refuses the test-only ones. Docker runs in Colima: `colima start`
if it is down. Port 8000 may be taken by another project on this Mac: use
`API_PORT=8001 make up`. Under Colima the API's auto-reload may miss code changes:
`docker compose restart api worker` (the worker never reloads).

## Module boundary rules (spec 6.2, enforced by `lint-imports`)
1. Each table is owned by exactly one module. Only Booking changes booking lifecycle state;
   only Payment writes `payments`, `payment_events`, `ledger_entries`; only Access writes
   `entry_logs`, `qr_credentials`.
2. A module never imports another module's `models.py` or queries its tables. Cross-module
   calls go through the other module's `service.py` (or `schemas.py`), or domain events.
3. Routers contain no business logic; services contain no HTTP concepts.
4. External providers (payment, SMS, email, push, LLM, geocoding) sit behind interfaces so
   they can be swapped and faked in tests.
`app/core` is shared infrastructure and imports no domain module.

## Conventions
- Money: integer paise, never floats. Time: UTC `timestamptz`; display Asia/Kolkata. Request
  times use `app.core.clock.UtcDatetime` (offset required, converted to UTC); the frontend
  reads and writes India time through `js/time.js`.
- Errors: raise `app.core.errors.AppError(code, message, status, details)`; never return ad hoc
  error bodies. Codes are listed in spec 14.2.
- Logs: `app.core.logging.get_logger(__name__)`, structured key-value events. Never log tokens,
  OTPs, passwords, QR secrets, bank references or identity documents.
- Time: read it through `app.core.clock.now()`, never `datetime.now()`; tests freeze it with
  the `frozen_clock` fixture.
- Idempotent creates: `app.core.idempotency` (`check_key`, `begin`, `finish`) in the same
  transaction as the effect; store only successes (D38).
- Routers: use the dependencies in `app.core.deps` (`SessionDep`, `PrincipalDep`,
  `require(Capability.X)`, `AdminDep`, `MetaDep`). Permissions come only from the matrix in
  `app/core/auth.py`; never check role names in a router or service.
- Services: one business operation = one transaction; write the audit row
  (`app.core.audit.record`) and outbox event (`app.core.outbox.publish`) in the same
  transaction, then `commit()`. Send email/SMS only after the commit, never inside it, and never
  put secrets in an outbox payload.
- Rate limits: `RateLimiter.enforce(Rule(...), subject)` in the router; values go in
  `docs/DECISIONS.md`.
- Secrets are required settings with no built-in value, in every environment (D89). A new one
  goes in `Settings._check_secrets`, blank in `.env.example`, in `scripts/make_env.py` and in
  `tests/fixed_secrets.py` (and its fingerprint in `_TEST_ONLY_SHA256`).
- Sensitive fields (bank, identity numbers): encrypt with `FieldCipherDep`
  (`app.core.crypto`), return only `mask(...)`, put field names (never values) in audit rows.
- Uploads: read with `read_limited`, validate with `app.core.uploads` (`clean_photo`,
  `check_document`), store under a `random_key` in `PublicStorageDep` (served at /media) or
  `PrivateStorageDep` (never served statically); delete the file if the commit fails. Upload
  routes declare their body cap with `openapi_extra=max_body(n)`.
- Payment providers are called with no database transaction open: commit (or claim the row),
  call, then apply the answer in a new transaction (spec 16.2; `payment/service.py`
  `create_intent`, `pay_refund`). Money moves only through `payment/ledger.py` entries.
- Cross-module reactions go through outbox handlers registered in `app/worker.py`
  (e.g. `listing/handlers.py`); handlers never commit and must be idempotent.
- Frontend pages: one entry module per page, `js/layout.js` for header and footer,
  `js/api.js` for every API call, user text only through `textContent`; no inline scripts,
  styles or event handlers (the CSP blocks them, `tests/unit/test_frontend_files.py` checks).
  New third-party files go in `frontend/vendor/` with their hash in its README.
  Reuse `js/ui.js` (elements, toasts, `confirmAction` dialogs, page states, status chips,
  `scrollTable`) and, on host pages, `js/host.js`; on admin pages, `js/admin.js` (sidebar,
  `createList` with a detail pane, filters kept in the address, `withReason` dialogs); site
  files are served `no-cache` (D81).
- Tests run against real PostgreSQL/PostGIS and Redis, never SQLite or mocks for anything with
  constraints, locks or geography. Rule tests carry the rule ID in their name.
  `tests/factories.py` creates users and bearer headers quickly.

## Gate checklist
| Gate | Scope | Status |
|---|---|---|
| G0 | Scaffold: layout, compose, config, logging, request IDs, error envelope, health/ready/metrics, Alembic baseline, CI, lint/types, import-linter, this file | Done (approved) |
| G1 | Identity, RBAC, audit logs, outbox + worker, rate limiting | Done (approved) |
| G2 | Host onboarding, listings, uploads, admin verification, field encryption | Done (approved) |
| G3 | Geo discovery, seed (10k listings), first app pages | Done (approved) |
| G4 | Availability, bookings, reservation expiry, quotes (100-parallel concurrency test) | Done (approved) |
| G5 | Payments: provider interface, mock checkout, webhooks, ledger, refunds | Done (approved) |
| G6 | QR credentials, gates/devices, scan endpoint, scanner UI | Done (approved) |
| G7 | Penalties, notifications, scheduled jobs | Done (approved) |
| G8a | Reviews, earnings/payouts, disputes, risk, admin API, metrics summary; rating, problem report, listing reviews and host earnings screens | Done (approved) |
| G8b | Redis features, observability, Redis-degradation tests, load test | Done (approved) |
| G9a | Account pages (forgot/reset password, verify phone, account), cancel with refund preview, shared UI module, the 8 host pages | Done (approved) |
| G9b | Admin console (navy sidebar, light content), review Report button | Done (approved) |
| G9c | Demo seed and `docs/DEMO.md`, footer pages, README diagrams, Lighthouse and accessibility pass, traceability complete | Done (approved) |
| G10 | Optional AI track | Not started |
