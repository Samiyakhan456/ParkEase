# ParkEase

A geo-native parking marketplace with physical access control: drivers discover parking on a
map, book a time slot, pay online, and enter and leave through signed QR codes; hosts list
their spaces and get paid; overstays are charged automatically.

**Discover → Book → Pay → Enter → Park → Exit → Settle.**

Status: **Gate 2 of 9** (hosts, verification, listings, uploads, field encryption) on top of
accounts and roles (Gate 1), the scaffold and the landing page. See `CLAUDE.md` for the gate checklist and
`ParkEase_Technical_Specification.md` for the full specification.

## Stack

Python 3.12 · FastAPI 0.166 · Pydantic 2.14 · SQLAlchemy 2.1 (synchronous, psycopg 3.3) ·
Alembic 1.20 · PostgreSQL 16 + PostGIS 3.7 · Redis 7 (optional) · structlog 26 ·
prometheus-client 0.26 · PyJWT 2.15 (HS256) · argon2-cffi 25.1 (Argon2id) ·
email-validator 2.4 · GeoAlchemy2 0.21 · cryptography 51 (Fernet) · Pillow 13 ·
python-multipart 0.0.34 · vanilla HTML/CSS/JavaScript (ES modules, no build step).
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
- Listing photos: `/media/...`; verification documents are never served statically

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
| `POST /hosts` | Become a host (adds the HOST role) |
| `GET /hosts/me` | Your host profile: status, what is still missing, masked bank and identity numbers |
| `POST /hosts/me/documents`, `GET /hosts/me/documents/{id}` | Upload (JPEG, PNG or PDF, 8 MB) and download your verification documents |
| `PUT /hosts/me/verification` | Submit identity number, bank account and ownership declaration for review |
| `POST /listings`, `PATCH /listings/{id}` | Create and edit listings (drafts allowed before verification) |
| `POST /listings/{id}/images`, `DELETE .../images/{image_id}` | Photos: JPEG, PNG or WebP, 5 MB, 8 per listing; metadata removed |
| `POST /listings/{id}/activate`, `/deactivate` | Switch a listing on (verified hosts only) or off |
| `GET /listings/{id}` | A live listing (owners and admins also see listings that are not live) |
| `GET /hosts/me/listings` | Your listings |
| `GET /admin/hosts`, `/admin/hosts/{id}`, `.../documents/{id}` | Verification queue, details, document download (audited) |
| `POST /admin/hosts/{id}/verification`, `/suspend` | start_review, verify, reject; suspend (listings go offline) |
| `GET /admin/listings`, `POST /admin/listings/{id}/moderate` | Moderation queue; verify, reject, suspend |

Access tokens last 15 minutes, refresh tokens 7 days. Every request re-checks the account, so a
suspension takes effect at once. Roles follow the spec's permission matrix (section 3.2), held
in one place: `app/core/auth.py`.

**A listing is live** (visible to drivers) when the host switched it on, an admin approved it,
and the host is verified (or being re-verified after changing their bank or identity details).
After approval, changes to the title, description, location, address or photos go back to an
admin; price, capacity, type, vehicles and features change at once. Bank and identity numbers
are encrypted at rest and only ever shown masked (`XXXX1234`).

## Layout

```
app/core/        shared infrastructure: config, logging, errors, request context, db, redis,
                 metrics, clock, auth (roles, tokens), deps (the permission layer), audit,
                 outbox, rate limiting, messaging (email/SMS), field encryption, file
                 storage, upload checks, request body limits
app/modules/     domain modules, added gate by gate (boundaries enforced by import-linter)
  identity/      accounts, roles, phone codes, sessions, password reset, suspension
  host/          host profiles, verification documents, admin verification
  listing/       listings, photos, moderation; takes listings offline when a host is suspended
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

| Check | Result (Gate 2) |
|---|---|
| Tests | 387 passed (Gate 1: 202, Gate 0: 37); about 100 s with coverage, 40 s without |
| Coverage (`app/`) | 99% |
| Permission matrix (spec 3.2) | all 32 cells tested |
| State machines | every host verification transition (18 pairs) and listing moderation transition (12 pairs) tested |
| Lint, format, mypy strict, import contracts (3), `alembic check` | all pass |
| Live stack: driver verifies phone → becomes host → uploads ID → submits → admin verifies → listing with photo approved and switched on → visible to the public; photo served without its EXIF data; document not reachable at `/media`; host suspended → listing hidden at once and switched off by the worker; no password, token, code, bank or identity number in the logs | pass |
| `make up` + `make check` from a clean clone (fresh virtualenv and volumes) | pass |
| CI | workflow written; not yet run on GitHub (no remote) |

Concurrency, load-test and Lighthouse results are added by the gates that produce them.

## Known limitations

- Search, availability, bookings and payments come in later gates. Until bookings exist, the
  listing rules about existing bookings (cancel on deactivation, price snapshots, capacity
  against booked slots) are not implemented.
- There are no login, registration, host or admin pages yet (the API works; try it at
  `/docs`). Pages the landing page links to (search, login, footer pages, ...) answer with a
  JSON 404.
- Files are stored on local disk (a Docker volume); there is no object storage or virus scan.
- Reinstating a suspended host or account does not switch their listings back on; the host
  does that.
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
