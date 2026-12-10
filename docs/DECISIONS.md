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

### D11. Identity details the spec left open (Gate 1)
- **Sessions:** the refresh token lives only in an HttpOnly, SameSite=Lax cookie scoped to
  `/api/v1/auth`; `Secure` is added in production only, because development and tests run on
  plain HTTP. Every authenticated request reloads the user by primary key, so suspension and
  deactivation take effect immediately (spec AUTH-R2 allowed a short TTL instead).
- **Reuse detection:** "reuse" means presenting a refresh token that was already rotated. The
  family is the chain of `replaced_by` links from that token, walked with a recursive query, so
  no extra column is needed. Reuse revokes the chain and publishes
  `identity.refresh_token_reused`; the risk flag itself is created by the Risk module from that
  event (Gate 8, RISK-F1). Logged-out or otherwise revoked tokens are simply refused.
- **What each answer reveals:** login and forgot-password answer identically whether or not the
  account exists, and an unknown login takes as long as a wrong password (a dummy Argon2 check).
  Registration cannot hide that an email or phone is taken; it answers `409 ACCOUNT_EXISTS` and
  is rate limited per IP.
- **Phone verification:** the OTP endpoints act on the signed-in user's own phone.
  `users.verification_status` tracks it: NOT_SUBMITTED, then PENDING once a code is sent, then
  VERIFIED. A new code or a phone change invalidates earlier codes. Email verification is not
  built: the spec lists no endpoint for it, so `email_verified_at` stays empty for now.
- **Password reset:** links last 30 minutes (the spec gives no value) and go to the channel the
  user typed (email or phone). A new link invalidates earlier ones. Password change, password
  reset and deactivation revoke every refresh token (all devices sign in again).
- **Hashing:** Argon2id with argon2-cffi's RFC 9106 defaults (64 MiB, 3 passes); weaker hashes
  are upgraded at the next login. Passwords are 10 to 128 characters. Refresh and reset tokens
  are 256-bit random values stored as SHA-256. OTPs are stored as an HMAC keyed with a key
  derived from `JWT_SECRET`, so a database copy alone cannot brute-force the 6 digits.
- **Admin rules:** an admin cannot suspend their own account; reactivation works from SUSPENDED
  or DEACTIVATED. The first admin is created with `make create-admin` (the password is typed at
  a prompt, never passed as an argument); there is no sign-up path to ADMIN.
- **Error codes added to spec 14.2:** `ACCOUNT_EXISTS` (409), `OTP_INVALID` (400),
  `RESET_TOKEN_INVALID` (400), `PHONE_ALREADY_VERIFIED` (409). A missing or wrong current
  password is `403 FORBIDDEN` with `details.field = "current_password"`.
- **Schema additions:** indexes on the `user_id` columns of `otp_codes`, `refresh_tokens` and
  `password_reset_tokens` (look-ups by user); no columns were added or changed.

### D12. Development SMS goes to Mailpit (Gate 1, owner's choice)
- **Decision:** the development SMS provider sends each text as an email to
  `<digits>@sms.parkease.invalid` in Mailpit (http://localhost:8025). Logs record only that a
  message was sent and its purpose.
- **Alternatives:** the spec's log provider (would write OTP codes to the log, which the spec
  also forbids), or a log line with the code masked (codes unreadable, so phone verification
  could not be tried by hand).
- **Reason:** owner's choice on 2026-12-10, resolving the conflict between spec 2.3 ("the dev
  provider writes to the log") and spec 0 item 6 ("never log OTP codes").

### D13. Rate limits (Gate 1)
- **Decision:** token buckets (capacity, refilled evenly over the period) in Redis via one Lua
  script, keyed by an HMAC of the subject so no email, phone or IP is stored in Redis. When
  Redis is missing or fails, a per-process limiter takes over, one warning is logged, and Redis
  is retried after 30 seconds. Limits:

  | Endpoint | Limit |
  |---|---|
  | register | 10 per hour per IP |
  | login | 20 per minute per IP, and 10 per 15 minutes per identifier |
  | refresh | 30 per minute per IP |
  | OTP request | 3 per 10 minutes per user, and 10 per hour per IP |
  | OTP verify | 10 per 10 minutes per user (each code also allows only 5 attempts) |
  | forgot password | 10 per hour per IP, and 3 per hour per identifier |
  | reset password | 10 per 15 minutes per IP |
- **Trade-off:** the per-identifier login limit lets someone slow down logins to another
  person's account. It is short (15 minutes) and the alternative, no per-account limit, allows
  distributed password guessing.
- **Known gap:** the client IP is the direct peer. Behind a reverse proxy, Uvicorn's proxy
  headers must be configured or every request shares the proxy's IP.

### D14. Outbox and worker (Gate 1)
- **Decision:** statuses PENDING, DONE, FAILED. The worker claims one event at a time with
  `FOR UPDATE SKIP LOCKED` and runs its handlers inside a savepoint in the same transaction as
  the DONE mark, so a handler's writes commit exactly once and a failure rolls them back while
  keeping the claim. Retries back off 2 s, 4 s, 8 s ... up to 5 minutes; after 10 attempts
  (`OUTBOX_MAX_ATTEMPTS`) the event is FAILED and left for inspection. Events with no handler
  yet are marked DONE. SIGTERM finishes the event in flight.
- **Messages for sign-in flows do not go through the outbox:** OTP codes and reset links are
  sent right after their transaction commits. Putting them in the outbox would store the code
  or link in plain text in `outbox_events.payload`.

### D15. Audit rows for self-service actions (Gate 1)
- **Decision:** besides admin actions (AUTH-R4), changes that affect account access are
  audited: password change and reset, email/phone change, deactivation, admin creation. For a
  user acting on their own account `actor_role` is empty; for admins it is `ADMIN`. Snapshots
  never include password hashes or tokens.

### D16. Tests (Gate 1)
- **Decision:** each database test starts by truncating every application table (TRUNCATE is
  not blocked by the append-only triggers, which guard UPDATE and DELETE). Mailpit joins
  `make services` and the CI services so email/SMS delivery is tested for real. Request
  handlers are tested with a message recorder in place of SMTP.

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
