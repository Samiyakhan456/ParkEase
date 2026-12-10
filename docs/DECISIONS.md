# Decisions

Choices the specification left open or that depart from it, with the alternatives and the
reason (spec section 0, item 4). Newest at the bottom of each section.

## Backend

### D1. Synchronous SQLAlchemy (Gate 0)
- **Decision:** SQLAlchemy 2 with synchronous sessions (psycopg 3); FastAPI runs sync endpoints
  in its threadpool.
- **Alternatives:** async SQLAlchemy with asyncpg.
- **Reason:** the hard problems are transactional (inventory, idempotency, state transitions).
  Synchronous sessions keep transaction boundaries and row locks simple to reason about and
  test. Required by spec section 4.

### D2. Docker runtime on the owner's Mac: Colima (Gate 0)
- **Decision:** Colima (Lima VM, Apple Virtualization framework, arm64) with the Docker CLI,
  Compose and Buildx from Homebrew. Started with 4 CPUs, 4 GB RAM; not started at login.
- **Alternatives:** Docker Desktop (licence terms for larger companies), OrbStack, native
  Homebrew PostgreSQL/Redis (would depart from the docker-compose setup).
- **Reason:** owner's choice; free and keeps `make up` exactly as the spec describes.
- **Note:** Colima shares only the home folder with its VM by default. The development
  containers mount `app/`, `alembic/` and `frontend/` from the checkout, so the project must
  live under the home folder (it does: `~/Documents/ParkEase`).

### D3. PostGIS image built from the official postgres image (Gate 0)
- **Decision:** `docker/db/Dockerfile` = `postgres:16-bookworm` + `postgresql-16-postgis-3`
  from the PostgreSQL apt repository (PostGIS 3.7.0 at Gate 0). CI uses
  `postgis/postgis:16-3.5` on GitHub's amd64 runners.
- **Alternatives:** `postgis/postgis` under amd64 emulation; third-party multi-arch images.
- **Reason:** `postgis/postgis` publishes amd64 images only. Emulation on Apple Silicon is
  slow and would distort the concurrency and load-test numbers the README must report. The
  apt packages are the ones the PostGIS images themselves are built from.

### D4. Mailpit instead of MailHog (Gate 0)
- **Decision:** `axllent/mailpit` (SMTP on 1025, web UI on 8025), service name `mailpit`.
- **Alternatives:** `mailhog/mailhog`.
- **Reason:** MailHog's image is amd64-only and unmaintained since 2020. Mailpit is a
  maintained drop-in on the same ports.

### D5. Module boundaries: a custom import-linter contract (Gate 0)
- **Decision:** `tests/architecture/contracts.py` adds a `module_boundaries` contract: a module
  under `app.modules` may import another module only through its `service` or `schemas`
  submodule. A built-in `forbidden` contract keeps `app.core` free of domain imports. A
  "services import no FastAPI/Starlette" contract is added with the first module (Gate 1).
- **Alternatives:** built-in contracts only (they cannot say "except within the same module"
  for every module at once), or a hand-written AST test.
- **Reason:** keeps the spec's "import-linter test" while expressing rule 6.2 exactly. A
  fixture package proves the contract catches a violation.

### D6. Error envelope details (Gate 0)
- **Decision:** framework errors map to codes: 404 `NOT_FOUND`, 405 `METHOD_NOT_ALLOWED` (not
  in the spec's list), 5xx `INTERNAL_ERROR`, other statuses `HTTP_ERROR`. Validation errors
  list `loc`, `msg` and `type` for each field but never echo the submitted values. Logged
  tracebacks carry no local variables.
- **Reason:** one envelope for every failure; submitted values and frame locals can hold
  passwords, tokens or personal data.

### D7. `/readyz` and `/metrics` behaviour (Gate 0)
- **Decision:** `/readyz` returns 503 only when the database is down. Redis unreachable or not
  configured gives `"degraded"` (200), with `redis: "degraded"` or `"disabled"`. `/metrics`
  requires `Authorization: Bearer $METRICS_TOKEN` when that variable is set, and is not served
  in production without it.
- **Reason:** spec 13/14.3 ("Redis optional → degraded"; "restrict in production"). A token is
  the simplest restriction that works behind any proxy.

### D8. Content Security Policy (Gate 0)
- **Decision:** the site gets `default-src 'self'` with no inline scripts or styles, plus
  Google Fonts (the landing page's Exo 2) and OpenStreetMap tiles. `/docs` gets its own policy
  allowing Swagger UI's CDN assets and inline start-up script.
- **Alternatives:** self-host the font and Swagger UI assets.
- **Reason:** works with today's pages without loosening the site policy. Self-hosting the
  font (spec 15.2 allows either) can tighten it later.

### D9. Where things run in development (Gate 0)
- **Decision:** API and worker run in Docker (`make up`); tests, lint, type checks and new
  migrations run from the host virtualenv against the compose database and Redis. The API's
  host port is `API_PORT` (default 8000).
- **Reason:** fast test iterations, same database as the app. `API_PORT` exists because port
  8000 is often taken on a developer machine (it was on the owner's).

### D10. httpx2 for the test client (Gate 0)
- **Decision:** `httpx2` (the successor package to httpx) backs FastAPI's TestClient.
- **Reason:** Starlette deprecates using `httpx` with its TestClient and asks for `httpx2`.
  The library's request logging (full URLs) is turned down to WARNING so query strings never
  reach the logs.

## Frontend (landing page, decided with the owner before the backend)

### F1. Visual design departs from spec 15.2/15.3
The owner treats their reference images and choices as the source of truth over the spec's
design section. The landing page therefore uses:
- a **light theme** built around the owner's sky photos (`sky/`): drifting cloud cut-outs, a
  light concrete ground, navy text, and a **deep sky blue accent (#0b5cad)** instead of lime;
- **Exo 2** instead of Montserrat;
- a hero of the owner's **blue car** (never recoloured) parked in a marked bay, which drives
  off when "Let's get started" is pressed, instead of a darkened city photo with a wave;
- **How it works** with a phone showing the NOW/LATER choice; the 7 steps below it;
- a **Mumbai line-art strip** with the blue car under a blue pin and no carousel dots
  (they would look clickable but do nothing);
- **The spaces** as navy line art with the blue car in each kind of space;
- a **deep-blue sky band** with drifting clouds in place of the night-street photo for
  "Find your nearest parking";
- a **footer** without social icons (there are no ParkEase accounts yet) whose links point at
  planned pages: about.html, faq.html, contact.html, terms.html, privacy.html, fees.html.

Still open: spec item 3, the map-pin booking widget, has no place on the page yet; whether the
app pages (search, listing, ...) follow the landing page's light theme is decided at Gate 3.
