# ParkEase

A geo-native parking marketplace with physical access control: drivers discover parking on a
map, book a time slot, pay online, and enter and leave through signed QR codes; hosts list
their spaces and get paid; overstays are charged automatically.

**Discover → Book → Pay → Enter → Park → Exit → Settle.**

Status: **Gate 1 of 9** (accounts, roles, audit log, outbox, rate limiting) on top of the
scaffold and the landing page. See `CLAUDE.md` for the gate checklist and
`ParkEase_Technical_Specification.md` for the full specification.

## Stack

Python 3.12 · FastAPI 0.166 · Pydantic 2.14 · SQLAlchemy 2.1 (synchronous, psycopg 3.3) ·
Alembic 1.20 · PostgreSQL 16 + PostGIS 3.7 · Redis 7 (optional) · structlog 26 ·
prometheus-client 0.26 · PyJWT 2.15 (HS256) · argon2-cffi 25.1 (Argon2id) ·
email-validator 2.4 · vanilla HTML/CSS/JavaScript (ES modules, no build step).
Dev: pytest 9.2, ruff 0.17, mypy 2.4 (strict), import-linter 2.17. Versions are pinned in
`requirements*.txt`.

## Run it

Prerequisites: a Docker runtime (on this Mac: Colima, see `docs/DECISIONS.md` D2; keep the
checkout under your home folder, which is all Colima shares) and, for tests and tools,
Python 3.12.

```bash
make up          # db, redis, mailpit, api and worker; the API migrates the database on start
```

- Site and API: http://localhost:8000 (if port 8000 is taken: `API_PORT=8001 make up`)
- API docs (Swagger UI): http://localhost:8000/docs
- Health: `/healthz` (liveness), `/readyz` (database required, Redis optional), `/metrics`
- Caught email **and text messages** (phone codes, reset links): http://localhost:8025 (Mailpit)

```bash
make create-admin email=ops@example.com   # first admin account; asks for the password
```

```bash
make venv        # once: .venv with the dev tools
make check       # lint, format check, mypy, module boundaries, tests with coverage
make down        # stop (data volumes are kept)
```

`make help` lists every target. Optional Prometheus: `docker compose --profile observability up -d`.

## API so far (`/api/v1`, try it at `/docs`)

| Endpoint | What it does |
|---|---|
| `POST /auth/register` | Account with email or phone + password; signs in as DRIVER |
| `POST /auth/login` | Email or phone + password; access token in the body, refresh token in an HttpOnly cookie |
| `POST /auth/refresh` | New access token; rotates the refresh token (reusing an old one signs out that whole session chain) |
| `POST /auth/logout` | Revokes the refresh token |
| `POST /auth/otp/request`, `/auth/otp/verify` | Texts a 6-digit code to your phone and verifies it |
| `POST /auth/password/forgot`, `/auth/password/reset` | Reset link by email or text; single use, 30 minutes |
| `GET`/`PATCH /users/me` | Profile; changing email, phone or password needs the current password |
| `POST /users/me/deactivate` | Close your own account |
| `POST /admin/users/{id}/suspend`, `/reactivate` | Admin only, audited |

Access tokens last 15 minutes, refresh tokens 7 days. Every request re-checks the account, so a
suspension takes effect at once. Roles follow the spec's permission matrix (section 3.2), held
in one place: `app/core/auth.py`.

## Layout

```
app/core/        shared infrastructure: config, logging, errors, request context, db, redis,
                 metrics, clock, auth (roles, tokens), deps (the permission layer), audit,
                 outbox, rate limiting, messaging (email/SMS)
app/modules/     domain modules, added gate by gate (boundaries enforced by import-linter)
  identity/      accounts, roles, phone codes, sessions, password reset, suspension
app/main.py      FastAPI app factory; serves frontend/ at /
app/worker.py    worker process: outbox dispatcher (scheduled jobs join it later)
alembic/         migrations
frontend/        static site (landing page so far)
tests/           unit/, integration/, architecture/
docs/            DECISIONS.md, TRACEABILITY.md
docker/          PostGIS image, Prometheus config
scripts/hero/    scripts that built the landing page's hero images
```

## Results

| Check | Result (Gate 1) |
|---|---|
| Tests | 202 passed (Gate 0: 37) |
| Coverage (`app/`) | 99% |
| Permission matrix (spec 3.2) | all 32 cells tested |
| Lint, format, mypy strict, import contracts (3) | all pass |
| Live stack: register → text code in Mailpit → verify → refresh → logout; worker processes the events; no password, code or token in the logs | pass |
| `make up` + `make check` from a clean clone (fresh virtualenv and volumes) | pass |
| CI | workflow written; not yet run on GitHub (no remote) |

Concurrency, load-test and Lighthouse results are added by the gates that produce them.

## Known limitations

- Only accounts exist so far: hosts, listings, search, bookings and payments come in later
  gates.
- There are no login or registration pages yet (the API works; try it at `/docs`). Pages the
  landing page links to (search, login, footer pages, ...) answer with a JSON 404.
- Email addresses are never verified: the spec defines phone verification only.
- Reusing a refresh token revokes the session chain and records an event, but no risk flag is
  raised until the Risk module exists (Gate 8).
- Behind a reverse proxy, rate limits need the proxy's client-IP header configured, or all
  clients share one limit.
- Development text messages go to Mailpit; there is no real SMS provider.
- The landing page has not been tested in Safari.
- The CI workflow has not run on GitHub yet.

## Licence

Not yet chosen.
