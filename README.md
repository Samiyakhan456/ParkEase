# ParkEase

A geo-native parking marketplace with physical access control: drivers discover parking on a
map, book a time slot, pay online, and enter and leave through signed QR codes; hosts list
their spaces and get paid; overstays are charged automatically.

**Discover → Book → Pay → Enter → Park → Exit → Settle.**

Status: **Gate 0 of 9** (scaffold) and the landing page. See `CLAUDE.md` for the gate
checklist and `ParkEase_Technical_Specification.md` for the full specification.

## Stack

Python 3.12 · FastAPI 0.166 · Pydantic 2.14 · SQLAlchemy 2.1 (synchronous, psycopg 3.3) ·
Alembic 1.20 · PostgreSQL 16 + PostGIS 3.7 · Redis 7 (optional) · structlog 26 ·
prometheus-client 0.26 · vanilla HTML/CSS/JavaScript (ES modules, no build step).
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
- Caught email: http://localhost:8025 (Mailpit)

```bash
make venv        # once: .venv with the dev tools
make check       # lint, format check, mypy, module boundaries, tests with coverage
make down        # stop (data volumes are kept)
```

`make help` lists every target. Optional Prometheus: `docker compose --profile observability up -d`.

## Layout

```
app/core/        shared infrastructure: config, logging, errors, request context, db, redis, metrics
app/modules/     domain modules, added gate by gate (boundaries enforced by import-linter)
app/main.py      FastAPI app factory; serves frontend/ at /
app/worker.py    worker process (outbox and jobs from Gate 1)
alembic/         migrations
frontend/        static site (landing page so far)
tests/           unit/, integration/, architecture/
docs/            DECISIONS.md, TRACEABILITY.md
docker/          PostGIS image, Prometheus config
scripts/hero/    scripts that built the landing page's hero images
```

## Results

| Check | Gate 0 result |
|---|---|
| Tests | 37 passed |
| Coverage (`app/`) | 99% |
| Lint, format, mypy strict, import contracts | all pass |
| `make up` + `make check` from a clean clone | pass (fresh volumes) |
| CI | workflow written; not yet run on GitHub (no remote) |

Concurrency, load-test and Lighthouse results are added by the gates that produce them.

## Known limitations

- Only infrastructure exists: no business endpoints yet (they start in Gate 1).
- Pages the landing page links to (search, login, footer pages, ...) are not built; the server
  answers them with a JSON 404.
- The landing page has not been tested in Safari.
- The CI workflow has not run on GitHub yet.

## Licence

Not yet chosen.
