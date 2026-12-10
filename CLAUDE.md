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
| Start everything (db, redis, mailpit, api, worker) | `make up` (API on http://localhost:8000, or `API_PORT=8001 make up`) |
| Stop | `make down` |
| Logs | `make logs` |
| Only db + redis (for tests) | `make services` |
| Create the virtualenv | `make venv` (Python 3.12) |
| Tests with coverage | `make test` |
| Lint / format | `make lint` / `make format` |
| Types (strict, `app/`) | `make typecheck` |
| Module boundaries | `make imports` |
| All CI checks | `make check` |
| Apply migrations | `make migrate` (the api container also migrates on start) |
| New migration | `make makemigrations name="add users"` |
| Worker in the foreground | `make worker` |

Tests need `make services` running. They use the database `parkease_test` (created and
migrated automatically) and Redis db 15. Docker runs in Colima: `colima start` if it is down.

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
- Money: integer paise, never floats. Time: UTC `timestamptz`; display Asia/Kolkata.
- Errors: raise `app.core.errors.AppError(code, message, status, details)`; never return ad hoc
  error bodies. Codes are listed in spec 14.2.
- Logs: `app.core.logging.get_logger(__name__)`, structured key-value events. Never log tokens,
  OTPs, passwords, QR secrets, bank references or identity documents.
- Tests run against real PostgreSQL/PostGIS and Redis, never SQLite or mocks for anything with
  constraints, locks or geography. Rule tests carry the rule ID in their name.

## Gate checklist
| Gate | Scope | Status |
|---|---|---|
| G0 | Scaffold: layout, compose, config, logging, request IDs, error envelope, health/ready/metrics, Alembic baseline, CI, lint/types, import-linter, this file | Done (awaiting owner approval) |
| G1 | Identity, RBAC, audit logs, outbox + worker, rate limiting | Not started |
| G2 | Host onboarding, listings, uploads, admin verification, field encryption | Not started |
| G3 | Geo discovery, seed (10k listings), first app pages | Not started |
| G4 | Availability, bookings, reservation expiry, quotes (100-parallel concurrency test) | Not started |
| G5 | Payments: provider interface, mock checkout, webhooks, ledger, refunds | Not started |
| G6 | QR credentials, gates/devices, scan endpoint, scanner UI | Not started |
| G7 | Penalties, notifications, scheduled jobs | Not started |
| G8 | Reviews, earnings/payouts, risk, disputes/admin, metrics, Redis features, load test | Not started |
| G9 | Frontend polish, accessibility, demo seed, README diagrams, traceability complete | Not started |
| G10 | Optional AI track | Not started |
