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

### D17. Gate 2 scope: modules, permissions and extra endpoints (Gate 2)
- **Modules:** `host` owns `hosts` and `host_documents`; `listing` owns `parking_spots` and
  `parking_spot_images`. Becoming a host adds the HOST role through
  `identity.service.grant_role`, inside the host module's transaction. Listing asks the host
  module about a host's standing through `host.service`; the host module never calls listing.
- **Permission matrix row "Create/edit own listings ... HOST (verified)":** read together with
  HOST-R1, which allows drafts. Any host may create and edit draft listings; switching a
  listing on needs a VERIFIED host (`403 HOST_NOT_VERIFIED`).
- **Listings follow their host:** when a host is suspended or rejected, or their account is
  suspended or closed, the worker switches all their listings off (outbox handlers in
  `listing/handlers.py`; each change is audited with no actor). After a host suspension or
  rejection the listings are hidden at once, because public reads check the host's standing;
  after an account suspension or closure they go when the worker runs (a few seconds).
  Reinstating a host or account does not switch listings back on: the host does that.
- **Endpoints the spec does not list:** `GET /admin/hosts/{id}`,
  `GET /hosts/me/documents/{id}`, `GET /admin/hosts/{id}/documents/{id}` (HOST-R2 says
  documents are served only through authorised endpoints) and `GET /admin/listings?status=`
  (the moderation queue ADMIN-F3 needs). Admins cannot review their own host profile or
  moderate their own listings.

### D18. Host verification details (Gate 2)
- **Submission:** `PUT /hosts/me/verification` carries all details (identity number, bank
  account, ownership declaration) and submits them. It needs a verified phone or email and at
  least one IDENTITY document; otherwise `409 VERIFICATION_INCOMPLETE` lists what is missing.
  An admin cannot verify an incomplete profile either.
- **States:** start_review from PENDING (or SUSPENDED, to lift a suspension); verify and
  reject only from UNDER_REVIEW; suspend from any state but SUSPENDED. Rejection and suspension
  clear `verified_at`. Resubmitting unchanged details while PENDING, UNDER_REVIEW or VERIFIED
  changes nothing.
- **HOST-R3:** a verified host who changes the identity number, bank account or ownership
  declaration goes back to PENDING (audited with the names of the changed fields, never the
  values). Their live listings stay live while they are re-verified, but they cannot switch on
  more until verified again.
- **Formats:** identity number 6-20 letters or digits (spaces and dashes removed, uppercased);
  bank account number 9-18 digits; IFSC `AAAA0XXXXXX`; account holder name. The bank details
  are stored as one encrypted JSON value; responses show the holder name, the IFSC and
  `XXXX` plus the last four digits.
- **`rejection_reason`** holds the reason for the latest REJECTED or SUSPENDED status (the spec
  schema has one column for it). Admin reads of identity documents are audited.

### D19. Listing moderation (Gate 2, owner's choice for re-review)
- **Live** means: switched on by the host, approved by an admin (`verification_status =
  VERIFIED`) and the host in good standing (verified, or re-verifying after a change).
- **Re-review (owner's choice, "content edits only"):** after approval, changing the title,
  description, location, address or photos sends a listing back to PENDING, hidden until an
  admin approves it again. Price, capacity, parking type, vehicle types and features change
  live. Editing a rejected listing resubmits it.
- **Moderation transitions:** verify from PENDING, REJECTED or SUSPENDED; reject from PENDING;
  suspend from anything but SUSPENDED. Suspension also switches the listing off. Reject and
  suspend need a reason.
- **Schema addition:** `parking_spots.moderation_reason` (not in spec 7.2) shows the host why a
  listing was rejected or suspended.

### D20. Uploads and storage (Gate 2, owner's choice for photo cleaning)
- **Type from content:** the first bytes decide the type (JPEG, PNG, WebP, PDF); the file name
  and the client's Content-Type are ignored. Images must also decode with Pillow, and images
  over 40 megapixels are refused (decompression bombs).
- **Photos (owner's choice, Pillow added):** re-encoded with orientation applied and all
  metadata (EXIF GPS, camera, time) dropped; the long edge is capped at 2560 px. Verification
  documents are checked but kept byte-for-byte, so admins see exactly what was uploaded.
- **Storage:** random 128-bit file names, written atomically. Photos live under STORAGE_DIR and
  are served at `/media`; documents live under PRIVATE_STORAGE_DIR, which is never mounted,
  and are downloaded only through the owner and admin endpoints (`Cache-Control: private,
  no-store`, as attachments). A failed database commit deletes the file just written.
- **Body size limits:** every request body is capped at 1 MB; the upload routes declare their
  own cap (file limit plus 64 KB of form framing) and publish it in the OpenAPI document as
  `x-max-body-bytes`. Our own middleware enforces both, because FastAPI's built-in
  `max_body_size` answered some oversized uploads in plain text and logged them as server
  errors.

### D21. Upload rate limits (Gate 2)
| Endpoint | Limit |
|---|---|
| verification document upload | 30 per hour per user |
| listing photo upload | 60 per hour per user |

### D22. Field encryption (Gate 2)
- **Decision:** Fernet (`cryptography`) with keys from FIELD_ENCRYPTION_KEY, comma-separated
  and newest first (MultiFernet): old rows stay readable while a key is rotated. A missing or
  malformed key stops the start-up in every environment (until Gate 9c development and tests
  used a fixed key when none was set; removed by D89). A value that no key can decrypt fails
  closed with a 500 and an error log, never with wrong data.
- **Never exposed:** plain values exist only inside the host service. Responses carry masks,
  audit rows carry field names, and logs carry neither (tested).

### D23. New error codes (Gate 2)
`VERIFICATION_INCOMPLETE` (409, `details.missing`), `DOCUMENT_LIMIT_REACHED` (409, 20 per
host), `IMAGE_LIMIT_REACHED` (409, 8 per listing), `UNSUPPORTED_FILE_TYPE` (415,
`details.allowed`) and `PAYLOAD_TOO_LARGE` (413, `details.max_bytes`). The spec's
`HOST_NOT_VERIFIED`, `INVALID_LOCATION` and `INVALID_TRANSITION` are used as listed.

### D24. Listing rules that wait for bookings (Gate 2)
LIST-R4 (the host's `cancel_existing` option on deactivation), LIST-R5 (price snapshots) and
LIST-R6 (capacity against booked slots) need bookings, which arrive in Gate 4. Until then,
deactivation takes no options, and price or capacity changes need no checks because nothing
is booked. *Built in Gate 4: see D35, D41 and D44.*

### D25. Search parameters and results (Gate 3)
- **Who is shown:** live listings only (D19), checked in the query itself: switched on,
  approved, and the host not suspended, rejected, or under review without ever having been
  verified.
- **Price parameters are `min_price_paise` and `max_price_paise`** (the spec says `min_price`
  and `max_price`), following the project rule that money is integer paise everywhere.
- **Which rate:** with `booking_type`, only listings offering that booking type are returned
  and the price filter and price sort use its rate. Without it, the price filter and sort use
  the hourly rate; listings with no hourly rate still appear (sorted last by price) unless a
  price filter is set, which they cannot match. `rate_paise` in each result is that rate.
- **Filters:** `parking_type` and `features` may be repeated; a listing must have one of the
  types and all of the features (GEO-F8). Price sort is rate, then distance, then id, so pages
  never overlap.
- **Limits (settings):** radius 1 km by default, at most 20 km; a box at most 1 degree on each
  side and never across the antimeridian; `limit` 1-100 (default 20); `offset` up to 10,000.
  Bbox distances are measured from the box centre, which is the response's `origin`.
- **Unknown parameters are refused** with `VALIDATION_ERROR`, so `start` and `end` (GEO-F10,
  availability) give an error until bookings exist in Gate 4 rather than being silently
  ignored. *Gate 4 accepts them: see D42.*

### D26. Search cache (GEO-R1, Gate 3)
- **What is cached:** for nearby searches, the ids of candidate listings in a circle around the
  searcher's geohash-6 cell (radius + the cell's corner distance, plus a margin), filtered only
  by attributes that change through listing edits (type, vehicles, features, offering the
  booking type), whatever their live status. Key: `nearby:{geohash6}:{sha1 of radius and
  those filters}`, TTL `NEARBY_CACHE_TTL_SECONDS` (60 s; 30-120 allowed).
- **Correctness never depends on it:** every hit is re-run against the database with the
  candidates as an extra condition, so live status, prices and distances are always current.
- **Invalidation:** each entry is signed with the version counters of the geohash-5 cells its
  circle touches (`nearby:ver:{geohash5}`). Listing created, updated, activated, deactivated or
  moderated events bump the listing's cell through the outbox worker; a bumped cell makes
  every entry touching it a miss. Staleness is therefore limited to a listing that newly
  matches being missing until the worker handles its event (normally under a second, never
  longer than the TTL). Booking-driven invalidation (free slots) arrives with availability in
  Gate 4.
- **Not cached:** bbox searches (viewports rarely repeat), circles touching more than 400
  cells or holding more than 2,000 candidates, and circles across the antimeridian.
- **Without Redis** search goes straight to the database; after a Redis error it waits 30 s
  before trying Redis again. `parkease_cache_lookups_total{cache,result}` counts hits, misses,
  bypasses and skips.

### D27. Search events (GEO-R2, Gate 3)
One `search_events` row per search, written in the search's transaction: only for the first
page (`offset=0`), so paging through results does not count as more searches. The origin is
rounded to 3 decimals (about 110 m) so precise locations are not stored. `X-Search-Session`
is kept only if it is 8-64 letters, digits, `-` or `_` (the frontend sends a random id per
browser tab); anything else is stored as null. `filters` holds the kind of search, the
filters actually used and, for bbox searches, the box.

### D28. Search rate limits (Gate 3)
| Endpoint | Limit |
|---|---|
| `GET /search/nearby`, `GET /search/bbox` | 120 per minute per IP (`SEARCH_REQUESTS_PER_MINUTE`) |
| `GET /search/places` | 30 per minute per IP |
| Lookups sent to Nominatim (cache misses) | 1 per second for the whole app (Nominatim's usage policy); per process if Redis is down |

### D29. Place search (Gate 3, owner's choice "OpenStreetMap lookup")
- **Endpoint (not in the spec):** `GET /api/v1/search/places?q=&lat=&lng=` turns a typed
  area, landmark or pincode into up to 5 places. The browser never calls a third party; our
  server asks Nominatim (spec 15.1 allows it for address search) behind a `Geocoder`
  interface, so it can be swapped and is faked in tests.
- **Nominatim usage policy:** India only (`countrycodes=in`), a descriptive User-Agent
  (`GEOCODER_USER_AGENT`), at most 1 request per second (D28), results cached for 24 hours,
  no autocomplete (the page looks up only on submit). Six-digit pincodes use the structured
  `postalcode` query. Results near the map centre rank first.
- **Privacy:** the typed text is never logged (only its length and the result count).
- **Switching it off:** `GEOCODER=none` (the tests' default); the endpoint then answers 503
  `PROVIDER_UNAVAILABLE` and the page explains how to search without it.

### D30. Public client configuration (Gate 3)
`GET /api/v1/config/public` (spec 14.3) returns the currency, the map's starting centre and
zoom (`MAP_CENTER_LAT`, `MAP_CENTER_LNG`, `MAP_ZOOM`, Mumbai by default), the search limits
and whether place search is on. The penalty policy text and booking limits join it in the
gates that build them. *Gate 4 adds `booking`: the duration limits, hold minutes, and the
current cancellation and overstay policies (D37).*

### D31. Seed data (spec 21.1, Gate 3)
- `make seed` adds 20 verified hosts and 10,000 listings around `SEED_CENTER_LAT/LNG`. Around
  Mumbai (the default) the listings cluster on 38 real neighbourhoods; elsewhere on 30 random
  areas within about 12 km. Titles, addresses, descriptions and hosts are synthetic.
- **Mix:** open 45%, covered 35%, underground 20%; vehicle mixes, features by type, prices in
  Rs 5 steps scaled by neighbourhood (Rs 10-200 an hour), some daily- or monthly-only
  listings, capacities from 1 to 120; about 95% live, the rest pending, switched off or
  rejected.
- **Idempotent and deterministic:** a fixed random seed and name-based ids; a second run
  inserts nothing. Listings are bulk-inserted without audit rows or outbox events (no person
  did anything); the seed bumps the search cache cells itself.
- **Seed accounts cannot sign in:** `seed-host-NN@seed.parkease.invalid` with a password hash
  of a random value nobody knows; their identity and bank details are fake and encrypted like
  real ones.
- **On land:** each neighbourhood's area (out to 2.1 times its spread) was sampled against the
  water colour of OpenStreetMap's standard map, and centres were moved inland until no sample
  was water. Checking all generated listings the same way, about 0.3% sit on small ponds or
  pools inside neighbourhoods; none are in the sea, creeks, rivers or lakes.
- Drivers, bookings, reviews and the demo gate join the seed in the gates that build them.

### D32. Search benchmark (Gate 3 exit criterion)
`make bench` (`scripts/bench_search.py`) measures search latency over HTTP against the seeded
stack. It needs the per-IP limit raised (`SEARCH_REQUESTS_PER_MINUTE=100000 make up`), since
one client sends thousands of searches a minute. Results are in the README. The full load test
with Locust (spec 16.1) is part of Gate 8.

### D33. Module wiring without import cycles (Gate 4)
Booking calls the Listing and Availability services, so those two cannot import Booking
back. Where they need a booking fact, their router passes the Booking function in:
`update_listing(..., highest_booked_slot=booking_service.highest_booked_slot)` (LIST-R6) and
`put_rules`/`add_block(..., holding=booking_service.holding_windows)` (AVAIL-R5). LIST-R4 runs
the other way round, through the outbox: Booking's handler reacts to `listing.deactivated`.

### D34. Opening hours (AVAIL-F1/F2, Gate 4)
- **Stored as minutes after local midnight** (`start_minute`, `end_minute`, 0-1440) instead of
  `time` columns: PostgreSQL accepts `24:00` as a time, but psycopg cannot read it back. The
  API uses `"HH:MM"`, with `"24:00"` for the end of the day.
- **India time.** Rules are local to Asia/Kolkata, the MVP's only time zone (the column is
  there for later). No rules means open around the clock. Overnight hours are two rules
  (Monday 20:00-24:00 and Tuesday 00:00-06:00), which join into one open period.
- `PUT .../availability/rules` replaces the whole week; `GET` is public for live listings so
  drivers can see the hours.

### D35. Booking times and prices (spec 2.3, 8.6; Gate 4)
- **Times** must carry an offset; they are stored and returned in UTC (`Z`), whatever offset the
  client sent. The start may be up to 60 seconds in the past (BOOK-R3) and at most 365 days
  ahead (the spec gives no limit; a year covers monthly bookings and annual planning).
- **Durations:** at least 1 hour for every type. HOURLY up to 24 hours, billed per started hour.
  DAILY from 1 hour to 30 days, billed per started 24 hours (a 5-hour daily booking costs one
  day). MONTHLY 1-12 whole calendar months in India time; a date that does not exist moves to
  the month's last day (31 January + 1 month = 28 or 29 February). A monthly end that is not a
  whole number of months gets `INVALID_TIME_RANGE` with `details.one_month_end`.
- **Snapshot (LIST-R5, BOOK-R7):** `pricing_snapshot` (version 1) keeps the rates, units, unit
  price, amount, commission (the host's own rate or the default), the cancellation and
  overstay policies, the penalty host share, entry and exit allowances, hold minutes and when
  it was priced. Later price or policy changes never touch it.
- **Refunds (BOOK-R7):** full until exactly `full_refund_hours_before` before the start, the
  partial share (rounded down to the paisa) until the start, nothing from the start. A
  host-side cancellation (LIST-R4) refunds in full. An unpaid booking refunds 0.
- **Other rules:** hosts cannot book their own listings (403; they block the time instead). An
  admin cancelling someone else's booking must give a reason. Quotes need no sign-in, so the
  listing page can price before sign-in exists.

### D36. Rate limits (Gate 4)
| Endpoint | Limit |
|---|---|
| `POST /bookings/quote` | 60 per minute per IP |
| `POST /bookings` | 20 per minute per user |
| `GET /listings/{id}/availability` | 60 per minute per IP |

### D37. Platform configuration (spec 7, Gate 4)
`platform_config` holds one JSONB value per key, filled by migration 0005 with the spec 2.3
defaults. The code has the same defaults and uses them when a key is missing or does not
validate (logged as `platform_config.invalid`), so a bad row cannot stop bookings and tests
can empty every table. Booking limits that are not tunable (durations, 365-day advance,
60-second leeway) are constants in `app/core/platform_config.py`. `/config/public` publishes
both. Editing values through an admin API comes with the admin work in Gate 8.

### D38. Idempotency (spec 10, 13; Gate 4)
- `Idempotency-Key` is required on `POST /bookings`: 8-128 characters of `A-Z a-z 0-9 _ . : -`.
  Keys belong to one user and one operation (`booking.create:{user_id}`).
- The key row is claimed in the booking's own transaction (`INSERT ... ON CONFLICT DO
  NOTHING`). A parallel retry with the same key waits for the first and then gets its stored
  response, so one booking is made (tested with 10 parallel retries).
- Only a success is stored. A refused or failed attempt stores nothing, so the same key can be
  retried later (for example after a space frees up). Keys expire after 24 hours.
- Same key, same body: the stored 201 body with `Idempotent-Replayed: true`. Same key,
  different body: `422 IDEMPOTENCY_KEY_REUSED`.
- **No Redis fast path yet** (the spec allows one): the lookup is one primary-key read inside
  the transaction the booking needs anyway. Expired rows are not purged yet; the clean-up joins
  the scheduled jobs in Gate 7. *Gate 7: the worker's `idempotency.purge_expired` job deletes
  expired keys every hour (`IDEMPOTENCY_PURGE_INTERVAL_SECONDS`), 1,000 at a time with
  `SKIP LOCKED`.*

### D39. Holds and expiry (AVAIL-R4, BOOK-F10; Gate 4)
A new booking is a `PENDING` hold for `reservation_ttl_minutes` (10). A lapsed hold never
blocks anyone: booking creation marks lapsed holds overlapping its window `EXPIRED` before it
picks a space (they still count for the exclusion constraint until then), and quotes,
availability answers and search ignore them. The worker also runs `booking.expire_holds`
every `HOLD_EXPIRY_INTERVAL_SECONDS` (30 s), 500 at a time with `SKIP LOCKED`, so several
workers can run. History rows say actor `system`, reason `hold_expired`. No Redis lock
`booking_lock:{spotId}` (the spec says MAY): the exclusion constraint alone is correct, and the
100-parallel test shows contention costs little.

### D40. Until payments exist (Gate 4 to Gate 5)
Bookings stay unpaid `PENDING` holds in Gate 4. The Payment module (Gate 5) will create the
payment row of spec 10 step 5, move bookings to `CONFIRMED` or `FAILED`, and pay refunds; the
transition table and its tests are already in place. The cancel response's `refund_paise` and
the `booking.cancelled` event carry the amount due under the snapshot, and booking responses
show `refund_if_cancelled_paise` (what cancelling now would return). The 201 response has no
payment details yet. "Reserve and pay" on the listing page stays disabled until sign-in and
checkout pages exist (owner's choice "Booking panel, button waits").
*Gate 5: done; see D46-D53 and F4.*

### D41. Availability changes (AVAIL-R5, Gate 4)
Changing hours or adding a block locks the listing `FOR UPDATE` (bookings hold it `FOR
SHARE`), so a booking in progress is either seen by the conflict check or waits for the change.
Conflicts are inventory-holding bookings (lapsed holds excluded) that the new hours would not
cover or the block would overlap; `409 AVAILABILITY_CONFLICT` lists their ids. A listing has at
most 200 upcoming blocks; a block must end in the future and last at most 366 days. Both
changes publish `availability.changed`, which refreshes the search cache. Lowering capacity
below the highest slot still held (a checked-in car counts until it leaves) gets `409
CAPACITY_CONFLICT` with `details.highest_booked_slot` (LIST-R6).

### D42. Availability answers and the search window (AVAIL-F4, GEO-F10; Gate 4)
- `GET /listings/{id}/availability?start&end` gives the free spaces, whether the window can be
  booked and why not (`BLOCKED`, then `OUTSIDE_HOURS`, then `FULL`), and up to 5 free periods
  in the 14 days from the requested start (or from now, if that is later): inside opening
  hours, not blocked, with a space free. A period still free where the 14 days end has `end:
  null`. A window may be at most 400 days.
- Search takes `start` and `end` together (nearby and bbox): not in the past (60 s leeway), at
  most 400 days, else `INVALID_TIME_RANGE`. It keeps only listings where a booking for the
  window would get a space, using the Booking module's own rules (hours, blocks, holding
  bookings, capacity); a randomised test checks that search and booking agree. It does not
  apply booking-type duration limits: a 3-day window still lists an hourly-only space. The
  window is saved in `search_events.filters`.

### D43. Host booking list (BOOK-F8, Gate 4)
`GET /hosts/me/bookings` (all the host's listings, or one with `listing_id`, filtered by
`status`) shows times, space, vehicle type, status and amount, but no driver name or contact
details. The spec does not require them, and hosts do not need them until access control
(Gate 6).

### D44. Deactivation with `cancel_existing` (LIST-R4, Gate 4)
`POST /listings/{id}/deactivate` takes an optional body `{"cancel_existing": true}`. The
Booking module's outbox handler then cancels the listing's `PENDING` and `CONFIRMED` bookings
with a full refund (actor `host`). Checked-in cars are left alone. It may be sent again on a
listing that is already off. Without it, existing bookings are honoured.

### D45. Pool deadlock found by the concurrency test (Gate 4)
FastAPI runs sync dependencies and the endpoint on separate worker-thread hops. The principal
dependency read the user in the request's session and kept that connection while the request
waited for a thread to run the endpoint. With 100 parallel bookings, requests holding all 30
pool connections waited for a thread while the 40 threads waited for a connection, until the
pool's 30-second timeout failed them. `optional_principal` now ends its read transaction
straight after loading the user (`app/core/deps.py`). The same test then completes 100
bookings in about 0.8 seconds. A session still open when an endpoint returns is safe: FastAPI
closes it outside the thread limit.

### D46. Payment provider and the mock gateway (spec 11.1-11.2, Gate 5)
- **Only the mock provider is built.** `PAYMENT_PROVIDER=mock` is the only accepted value. The
  optional Razorpay provider of spec 11.1 is not built (said at the start of Gate 5); the
  `PaymentProvider` interface and the per-provider webhook route
  (`/webhooks/payments/{provider}`) leave room for it.
- **Mock provider:** stateless. An intent's transaction id is `mock_txn_` plus a hash of its
  idempotency key (`booking:<id>`), so asking twice gives the same intent. Refunds
  (`mock_rfnd_...`) succeed at once; saved-method charges (`mock_chrg_...`, for penalties in
  Gate 7) succeed unless `MOCK_PENALTY_FAIL=1`.
- **Signature:** `X-Mock-Signature: sha256=<hex HMAC-SHA256 of the raw body>` with
  `MOCK_WEBHOOK_SECRET`, compared in constant time. An empty, short or placeholder secret is
  refused in every environment, and production also refuses the public test-only one (D89).
- **Dev gateway:** `POST /dev/mock-gateway/{provider_transaction_id}/complete?outcome=` is
  registered only when `ENV != production` and the provider is mock. It plays the provider's
  payment page: it posts signed webhooks over HTTP to `INTERNAL_API_URL` (the API itself), so
  the real route, signature check and middleware run. Outcomes: `success` (captured; under
  `authorize_then_capture`, authorized then captured), `failure` (failed, `card_declined`),
  `duplicate` (each event twice with the same id), `out_of_order` (captured, then authorized).
  Like a provider's page it needs no sign-in; it never exists in production.
- **Columns added to the spec's `payments` table:** `checkout_url` (where the driver pays) and
  `reason` (why a refund was made).

### D47. Payment after the hold expired (spec 9.1, owner's choice "Revive same booking")
- A capture for an `EXPIRED` booking revives it to `CONFIRMED` if the window has not ended,
  the listing is live and not closed for that time, and a space is free: its own space first,
  otherwise another free one (each tried in a savepoint against the exclusion constraint).
  History: actor `payment`, reason `late_payment`.
- This is the one exception to the spec 8.6 table. `transition(..., revival=True)` allows
  EXPIRED -> CONFIRMED and nothing else (tested against every forbidden pair), and only
  `confirm_from_payment` passes it.
- Otherwise (space taken, window over, booking cancelled, listing off) the payment is refunded
  in full at once (reason `booking_unavailable`) and the booking stays as it is.
- A `PENDING` booking whose hold lapsed but which is not yet marked `EXPIRED` is confirmed
  normally: nobody else can have its space until it is marked.

### D48. Booking and payment rows (spec 10 step 5, Gate 5)
The booking is inserted with `payment_intent_id` already set, and its `CREATED` payment row
follows in the same transaction; the foreign key is `DEFERRABLE INITIALLY DEFERRED`, so it is
checked at commit. A first version inserted the booking, then the payment, then updated the
booking with the payment's id: with that, four of the five concurrency tests failed (in the
one examined, the parallel requests timed out after 60 seconds). With the insert-only order
all five pass again, and 100 parallel bookings take 0.70-0.76 s.

### D49. Webhook processing (spec 11.3)
- The payment is locked first (`SELECT ... FOR UPDATE` by provider and transaction id), then
  the event is inserted with `ON CONFLICT (provider, provider_event_id) DO NOTHING`. The
  effect is the spec's; parallel deliveries of one event wait for each other (20 at once: 1
  applied, 19 duplicates).
- Answers: `200 {"status": "applied" | "duplicate" | "ignored"}` for verified events.
  **Departure:** an unknown transaction id gets `404`, not `200`, so the provider delivers it
  again later instead of the event being lost.
- An amount or currency that differs from the payment is stored with anomaly
  `AMOUNT_MISMATCH`; a move the transition table forbids (for example `failed` after
  `captured`) with `OUT_OF_ORDER`. Neither changes the status.
- `refunded` webhooks, and events for refund rows, are recorded only: refunds are settled from
  the provider's answer to `provider.refund` (the mock answers at once). A provider with
  asynchronous refunds would need that path.
- An invalid signature gets `401`, is logged and counted
  (`parkease_payment_webhooks_total{outcome="rejected"}`). The risk counter of spec 11.3 step
  1 comes with the Risk module (Gate 8).
- ParkEase's own changes (intent created, refund steps, booking settled) are `payment_events`
  rows too, with `provider_event_id = internal:<uuid>`, so the history is complete (PAY-R6).

### D50. Confirmation recovery (PAY-R4, spec 11.3 steps 6-7)
A capture (or, under `authorize_then_capture`, an authorization) sets `next_retry_at` to 30
seconds ahead and publishes `payment.captured` (or `payment.authorized`). After the commit the
webhook request confirms the booking inline and clears `next_retry_at`. If that fails, the
outbox handler retries with backoff, and the `payment.reconcile` job (every
`PAYMENT_RECONCILE_INTERVAL_SECONDS`, 60) settles every payment whose `next_retry_at` is due:
`SKIP LOCKED`, one savepoint each, a failing one retried 5 minutes later. Settling is
idempotent. `next_retry_at` is also the queue of refunds to pay.

### D51. Refunds (spec 11.4, PAY-R5, ADMIN-F6)
- A refund is a `REFUND` payment linked to the original, requested in the transaction that
  decides it: the `booking.cancelled` outbox handler (the amount the snapshot allows),
  late-payment settlement (D47), or an admin. Each cause has its own key:
  `refund:cancel:{booking}`, `refund:unavailable:{payment}`,
  `refund:admin:{admin}:{Idempotency-Key}`.
- **Cap:** refunds requested and not failed may not exceed the captured amount, checked with
  the original locked (10 parallel admin refunds of 30%: 3 succeed, 7 get `409
  REFUND_EXCEEDS_CAPTURED`). A failed refund no longer counts.
- **Paying out:** with no transaction open while the provider works. A refund is claimed
  (with a 2-minute lease, so one whose worker died is retried), the provider is called, and
  the answer applied. Admin and late-payment refunds are paid inline after their commit;
  cancellation refunds by the `payment.process_refunds` job (every `REFUND_INTERVAL_SECONDS`,
  10). A provider failure is retried with backoff (30 s, doubling); after 5 attempts the
  refund is `FAILED` and logged as an error for an admin.
- **When paid:** the refund is `REFUNDED`, the original `PARTIALLY_REFUNDED` or `REFUNDED`,
  ledger entries are written and `payment.refunded` is published (the driver's notification
  comes in Gate 7).
- **Admin refunds:** `POST /admin/payments/{id}/refund` with `amount_paise` and a `reason`
  (3-300 characters), `Idempotency-Key` required, audited as `payment.refund`. The stored
  idempotent answer is updated after the inline payout, so a retry gets the refund as it then
  stood (`REFUNDED`, or `PENDING` if the provider failed).
- Cancelling a booking whose payment was not captured refunds nothing. If the capture arrives
  afterwards, it is refunded in full (D47).

### D52. Ledger (spec 8.12)
- **Accounts:** `HOST_PENDING:<host>`, `HOST_AVAILABLE:<host>`, `HOST_PAID:<host>`,
  `PLATFORM_COMMISSION`, `PLATFORM_PENALTY`.
- **Capture of A:** host pending +(A - c) and commission +c, where c = A x bps / 10000 rounded
  down: the host gets the remainder.
- **Refund of R after `before` was refunded:** the platform's share is
  c x (before + R) / A - c x before / A (each rounded down), the host's the rest. Several
  partial refunds therefore give back exactly c and A - c. A refund after completion comes
  from `HOST_AVAILABLE`, which may go negative until the next payout nets it (Gate 8).
- No zero entries (the table refuses them). Every event's entries add up to the money that
  moved. Property-tested with Hypothesis, on the pure functions and against the database
  (random sequences of admin refunds).
- Release (pending to available when a booking completes) and payout entries have their
  functions and tests now; Gate 6 (completion) and Gate 8 (payouts) write them.

### D53. Payment API details (Gate 5)
- `POST /payments/intents`: 30 per minute per user. A booking already paid or failed returns
  its payment, so checkout can show the outcome; a hold that has ended gets `409
  INVALID_TRANSITION`; a provider failure gets `503 PROVIDER_UNAVAILABLE` and the payment
  stays `CREATED` (try again).
- The provider is never called with a database transaction open (spec 16.2).
- `GET /payments` lists the caller's payments and refunds (filters `payment_type`, `status`);
  `GET /payments/{id}` shows one of the caller's, or any for an admin; `refunded_paise` is
  what has been paid back.
- Booking responses now carry `payment_id`. The idempotency messages no longer mention
  bookings, since admin refunds use the same keys.

### D54. QR passes (spec 12.1, QR-F1, QR-R3; Gate 6)
- **One credential per booking** (`qr_credentials.booking_id` is unique), issued by the
  `booking.confirmed` outbox handler, or by the first `GET /bookings/{id}/qr` if that event
  has not been processed yet. A revoked pass is never replaced automatically.
- **Validity:** from `start - entry_early_minutes` (15) to `end + exit_allowance_hours` (24),
  both taken from the booking's snapshot (added to it in this gate; older bookings get the
  defaults). Entry is still only allowed from 15 minutes before the start to the end (QR-R2);
  the 24 hours let a late car out.
- **Keys:** `QR_SECRETS` (JSON, key id to secret) and `QR_ACTIVE_KID` come from the
  environment and are required everywhere (D89): the start-up stops without the active key or
  with a secret under 32 characters, and production also refuses the public test-only secret.
  To rotate, add a key and make it active: existing passes keep verifying
  under their own key. If a key is removed while passes signed with it are still valid, the
  next `GET /bookings/{id}/qr` signs the pass again with the active key; an old screenshot then
  stops working.
- The token is never stored or logged. It is rebuilt from the credential row each time it is
  shown, and rendered on the server by segno as an SVG data URI (`qr_svg`), dark navy on
  white, error correction M.
- `GET /bookings/{id}/qr` is the driver's own (404 for anyone else) and works for `CONFIRMED`
  and `CHECKED_IN` bookings. Otherwise it answers `409 BOOKING_NOT_CONFIRMED` with a message
  for the booking's status, or `409 QR_REVOKED` for a cancelled pass. These two codes are
  borrowed from the scan failure reasons; spec 14.2 does not list them for 409.

### D55. Scan order and answers (spec 12.2, ACCESS-R1-R3)
- Steps as in spec 12.2, with one change: **a pass for another listing is `BOOKING_NOT_FOUND`
  even if it was revoked**. The gate check comes before the revocation check, so a scanner can
  never learn anything about a booking elsewhere (ACCESS-R3). Such a row is logged at the
  scanner's listing with `booking_id` NULL; only the credential id is kept, for the Risk
  module's replay rule in Gate 8. Host log answers never include it.
- A repeated `request_id` from the same scanner waits on a transaction-level advisory lock for
  the first attempt, then returns that attempt's stored answer with `duplicate: true` and logs
  a `DUPLICATE_REQUEST` row. The same id from another scanner is a new scan.
- Every attempt is logged, refusals included, in the transaction that decides it (with the
  booking's transition and outbox events). `entry_logs` is append-only (trigger). The partial
  unique index allows one successful ENTRY and one EXIT per booking; tested with 20 parallel
  entries (1 granted) and 10 parallel retries of one exit (1 answered, 9 duplicates).
- A second exit, or an entry after exit, keeps the spec's codes (`NOT_CHECKED_IN`,
  `BOOKING_NOT_CONFIRMED`) but the message says "This car has already left: the booking is
  complete.", so the guard is not told that the car never entered.
- `/access/scan` always answers 200 (spec 14.2). The response adds `message` (plain words for
  the guard) and, in `booking`, a reference (`PE-` and the first 8 characters of the id).

### D56. Access tables (spec 5)
- `entry_logs.spot_id` (the listing, NOT NULL) is added so host logs can be filtered by
  listing, including rows without a booking (bad passes) or a gate (overrides without one).
- `entry_logs.response` keeps the answer given, so duplicates return exactly the first answer.
- `scanner_devices.revoked_at` records when a key was switched off; `is_active` is the switch.
- `bookings.qr_credential_id` points at the booking's credential; the foreign key is added
  after both tables exist (circular reference).

### D57. Manual override (spec 12.3, QR-R7, ACCESS-F9)
- `POST /access/override`: the listing's host (a verified host's own listing) or an admin,
  with a reason of 3 to 300 characters; anyone else gets 404. An optional `gate_id` must be a
  gate of that listing.
- It follows the scan rules without the entry window: an entry needs a `CONFIRMED` booking,
  an exit a `CHECKED_IN` one. One exception: an **override exit of a `CONFIRMED` booking** (the
  car got in without a scan) records the check-in and then the completion, so the state
  machine is never skipped. The overstay fee is computed as for a scan.
- A revoked pass does not block an override: it is a deliberate decision by the host or
  admin. Each override writes an `entry_logs` row (with `actor_user_id` and
  `override_reason`) and an audit row. A refused override is logged and audited too.
- Overrides do not call the gate controller: the guard opens the barrier by hand.

### D58. Gates, scanner keys and rate limits (spec 12.4, 16.3)
- Only a verified host adds gates (`403 HOST_NOT_VERIFIED` otherwise), to their own listings.
- A scanner key is `pek_` plus 32 random bytes (URL-safe base64), shown once and stored as
  SHA-256 (the key is long and random, so a slow hash is not needed). Revoking a device
  takes effect on its next request.
- `GET /access/device` (not in the spec) lets the scanner page check a key and show its gate
  and listing.
- **Owner's choice "API + make command":** there is no host page for gates yet.
  `make create-scanner listing=<id> [gate=...] [name=...]` creates a gate (or reuses one with
  that name) and a device, and prints the key once; it is audited as an operator action.
- Rate limits: scans 60 per minute per device (`SCANS_PER_DEVICE_PER_MINUTE`); failed key
  checks 30 per minute per IP; overrides 30 per minute per user; pass views 60 per minute per
  user.
- The `GateController` interface (`open`, `status`) is called after a granted scan has
  committed, never for a duplicate or a refusal; its only implementation does nothing. A
  controller error is logged and never undoes the decision.

### D59. Completion, overstay and the host's earnings (spec 8.10, 8.12; Gate 6)
- At exit, the fee is worked out from the booking's snapshot of the penalty policy (grace 10
  minutes, blocks of 15 minutes, ₹50 a block) using server time only, and stored on the
  booking (`late_minutes`, `late_fee_paise`, `checked_out_at`). `booking.completed` carries
  it. **Charging the fee is Gate 7** (PEN-F4 to F7). *Gate 7: see D63.*
- On `booking.completed`, the Payment module releases the host's share of the booking
  (`HOST_PENDING` to `HOST_AVAILABLE`), once. A refund after that comes out of
  `HOST_AVAILABLE`. Holding the release while a dispute is open comes with disputes in Gate 8.

### D60. Left for later gates
- **The Redis `qr:{credentialId}` fast-reject key (spec 13) is not built; it is Gate 8
  ("Redis features").** A scan reads PostgreSQL only (one indexed lookup per credential), so
  scans need no Redis; a test stops Redis and scans still work.
- The scan's outbox events (`booking.checked_in`, `booking.completed`, `access.denied`) are
  published now. Notifications use them in Gate 7, and the risk rules in Gate 8.

### D61. Notifications: channels, types and delivery (spec 8.13, NOTIF-R1; owner's choices at Gate 7)
- **Channels ("Key events also by email/SMS"):** every notification is stored in-app. Key
  events also go out by email, or by SMS for an account with a phone and no email:
  booking confirmed, booking cancelled (with the refund), starting in 30 minutes, overstay,
  late fee charged, late fee not charged, the host's new booking, the host's cancellation, and
  the host's verification result. A closed (`DEACTIVATED`) account gets in-app rows only.
  Dev email and SMS go to Mailpit through the existing messenger (`app/core/messaging.py`).
- **Types:** `booking_confirmed`, `booking_cancelled`, `refund_paid`, `payment_failed`,
  `booking_starting_soon`, `entry_recorded`, `overstay_detected`, `booking_completed`,
  `penalty_charged`, `penalty_failed`, `penalty_waived`, `host_new_booking`,
  `host_booking_cancelled`, `host_verification`, `listing_moderated`. The spec's "payment
  successful" and "QR credential available" are one message, `booking_confirmed` ("We
  received ₹X. Your entry pass is ready in My bookings"): the pass exists the moment payment
  is captured, so two messages a second apart would say the same thing. A cancelled hold that
  was never paid tells nobody.
- **Created from events (NOTIF-R1):** `notification/handlers.py` reacts to
  `booking.confirmed`, `booking.cancelled`, `booking.checked_in`, `booking.completed`,
  `payment.failed`, `payment.refunded`, `payment.penalty_*`, `host.verified`,
  `host.rejected` and `listing.moderated`; two worker jobs add `booking_starting_soon` (a
  confirmed booking starting within 30 minutes) and `overstay_detected` (checked in, and
  `end + grace < now` with the booking's own snapshot grace), every
  `SCHEDULE_INTERVAL_SECONDS` (60 s).
- **Never twice:** `dedupe_key = {type}:{subject id}:{user id}:{channel}`, unique, inserted
  with `ON CONFLICT DO NOTHING`. The subject is the booking, or the payment for fees and
  refunds, or the outbox event for host and listing reviews (a host can be reviewed again).
- **Payloads** hold ids, names, times and amounts, never an email address, phone number or
  secret; the address is looked up when sending. Texts are rendered when read
  (`notification/templates.py`), in India time and rupees with Indian digit grouping.
- **Sending:** in-app rows are `SENT` when stored. The worker's `notification.send` job
  (every `NOTIFICATION_INTERVAL_SECONDS`, 5 s) claims due email and SMS rows with
  `SKIP LOCKED` and a 2-minute lease, commits, sends with no transaction open, then records
  `SENT`, or a retry after 30 s, 1, 2 and 4 minutes, or `FAILED` after the fifth attempt. A
  row claimed by a worker that died is retried when the lease runs out (so a message can be
  sent twice, never lost); one already tried five times is given up (`no_answer`). An account
  without the address is `FAILED` at once (`no_address`). `parkease_notifications_total`
  counts outcomes by channel. Logs carry the id, type and channel, never the address or text.
- **Reading:** `GET /notifications` (in-app only, newest first, `unread=true`, `limit` up to
  100, with `unread_count`), `POST /notifications/{id}/read` (own rows only, otherwise 404;
  repeating it changes nothing), `POST /notifications/read-all`. 120 requests a minute per
  user for each.
- **Deferred to Gate 8 (owner's choice "Both in Gate 8"):** "payout processed" (payouts are
  Gate 8) and the host's weekly digest.

### D62. Push notifications are a stub
Spec 8.13 lists push behind an interface with a stub in development. `notification/channels.py`
has the `PushSender` interface and `LogPushSender`, which only logs `push.stub_sent` with the
user id and type. No notification type is routed to push yet: there is no app to receive it,
and storing push rows that go nowhere would only fill the table.

### D63. Late fees (spec 8.10, PEN-F4 to F7, PEN-R4 to R7, PAY-F7; owner's choice "Waive or retry now, via API")
- **One fee per booking (PEN-R4):** on `booking.completed` with `late_fee_paise > 0`, the
  Payment module inserts a `PENALTY` payment with idempotency key `penalty:{booking_id}`
  (`ON CONFLICT DO NOTHING` on the unique key), with the booking payment's provider. Replayed
  events and duplicate exits make one row (tested with two threads at once).
- **Collected after the exit (PEN-R5 to R7):** the exit and completion are already committed
  when the fee is opened; the charge happens later in the worker's
  `payment.collect_penalties` job (every `PENALTY_INTERVAL_SECONDS`, 30 s). A failed charge
  never touches the booking or the entry log, and the gate never waits for it.
- **Charging:** claim the fee with `SKIP LOCKED` and a 2-minute lease, commit, call
  `charge_saved_method` with no transaction open, then record the answer in a new
  transaction (spec 16.2, like refunds in D51). Each attempt has its own provider key
  `penalty:{booking_id}:{attempt}`; a charge cut short by a dead worker is asked again with
  the same key, so the provider never charges twice. Success: `CAPTURED`, ledger
  `HOST_AVAILABLE` + host share and `PLATFORM_PENALTY` + the rest (the share comes from the
  booking's snapshot, `penalty_host_share_bps`), `payment.penalty_charged`.
- **Failure (PEN-F7):** `FAILED` with the provider's reason, retried after 30 minutes, 1, 2
  and 4 hours; after the fifth failed attempt it waits for an admin ("needs attention"). For a
  `PENALTY`, `FAILED` is not final: the money is still owed. Each failure publishes
  `payment.penalty_failed` (with `final` on the fifth). A provider outage counts as a failed
  attempt.
- **`PENDING_COLLECTION`** is shown, not stored: the spec's word for a fee still owed.
  Penalty answers carry `collection_status` (`PENDING_COLLECTION`, `COLLECTED`, `WAIVED`),
  `retry_count` and `next_retry_at`; the payment statuses stay the ones the state machine uses.
- **New status `WAIVED`** (migration `0008` widens `ck_payments_status`): a fee an admin
  cancelled. No ledger entries, since nothing was collected.
- **Admin endpoints (no admin page until Gate 8):** `GET /admin/penalties?state=owed|
  needs_attention|collected|waived|all`, `POST /admin/penalties/{id}/retry` (charges once now,
  whatever the backoff; if that fails, the automatic retries carry on where they were, or the
  fee waits for an admin again after the fifth attempt), `POST /admin/penalties/{id}/waive` with a
  reason (3 to 300 characters). Both are audited (`payment.penalty_retry`,
  `payment.penalty_waive` with the reason) and refuse a fee already collected, waived or being
  charged at that moment (`409`). Waiving twice changes nothing.
- **The driver sees it (PEN-F6, PEN-F7):** `GET /payments?booking_id=&payment_type=PENALTY`,
  the notifications in D61, and the fee line on My bookings (F6).
- **Regulatory note (spec 8.10):** charging a saved payment method after the fact is
  regulated in India. The MVP uses the mock provider; see the README.

### D64. Booking answers show the exit and the fee
`BookingResponse` gains `checked_in_at`, `checked_out_at` and `late_fee_paise`, so My bookings
can show the fee without asking the Payment module for every booking. Two partial indexes
serve the scheduled jobs: `bookings_confirmed_start_idx` (start time of confirmed bookings)
and `bookings_checked_in_end_idx` (end time of checked-in bookings).

### D65. API answers are never cached by the browser
Every `/api/` answer carries `Cache-Control: no-store` unless a route sets its own. Found in the
Gate 7 browser check: after opening a notification and pressing Back, the browser rebuilt the
list from its cached answer and showed the notification as unread. The answers are personal or
change by the second, so storing them gains nothing. Pages and static files are unchanged.

### D66. Reviews (spec 8.11, REV-F1 to F5, REV-R1 to R4; Gate 8a)
- **Who and when:** the driver of a `COMPLETED` booking reviews it once (`POST
  /bookings/{id}/review`, rating 1 to 5, comment up to 1000 characters, blank stored as none).
  Another user's booking answers `404`; a booking not completed `409 INVALID_TRANSITION`; a
  second review `409 ALREADY_REVIEWED` (the unique `booking_id`, inserted with `ON CONFLICT DO
  NOTHING`, so two tabs at once make one). The spec sets no deadline, so there is none.
- **Ratings (REV-R4):** every new, hidden or restored review recomputes the listing's
  `rating_avg` (2 decimals) and `rating_count` from its visible reviews in the same
  transaction, with the listing row locked first so reviews arriving together are all
  counted. A host's rating (REV-F4) is the average over all their listings' visible reviews,
  so it is weighted by review count.
- **What others see:** `GET /listings/{id}/reviews` gives visible reviews newest first with
  the reviewer's **first name only**, the average, the count and how many gave 1 to 5 stars.
- **Reports and moderation (REV-F5, R4):** a signed-in user reports a review with a reason
  (reporting again returns the same report); admins list open reports (`GET
  /admin/review-reports`) and hide or restore a review with a reason, audited
  (`review.hide`, `review.restore`), which settles its open reports. The report button on
  the listing page and the admin screens came in Gate 9b (F9).
- **Rate limits:** 20 reviews and 20 reports an hour per user; 120 review reads a minute per
  IP address.

### D67. Disputes (spec 8.15, ADMIN-F7; Gate 8a)
- **Opening:** the booking's driver or its listing's host (`opened_as` DRIVER or HOST);
  anyone else gets `404`. Only a booking that was paid for (`CONFIRMED`, `CHECKED_IN`,
  `COMPLETED`, `CANCELLED`) and only until **7 days after its end** (the spec gives no window);
  otherwise `409 INVALID_TRANSITION` (with `reason: window_closed` for the window). One active
  dispute (`OPEN` or `UNDER_REVIEW`) per booking, by a partial unique index; a second answers
  `409 DISPUTE_ALREADY_OPEN`. After one is settled, another may be opened within the window.
  10 a day per user.
- **Settling:** admins list the queue oldest first (`GET /admin/disputes?status=`), read one,
  and `PATCH` it to `UNDER_REVIEW`, `RESOLVED` or `REJECTED`; settling needs a resolution text
  that both sides read. `RESOLVED` may carry `refund_paise` (at most the booking's amount).
  Each change is audited (`dispute.<status>`, before and after).
- **Money (EARN-R1, R4):** while a dispute is active the booking's earnings are not released
  to `HOST_AVAILABLE` (the release on completion is skipped and logged
  `payment.earnings_held`) and the booking is left out of payouts. `dispute.resolved` makes the
  Payment module pay the refund once (key `refund:dispute:{id}`, capped at what is left to
  refund, reason `dispute_resolved`) and then release what is left if the booking is
  completed. A refund after a payout comes out of `HOST_AVAILABLE` and is netted from the
  next payout (D68).
- **Notices:** `dispute_opened` in-app to both sides; `dispute_resolved` (with the answer and
  any refund) is a key type, so it also goes by email or SMS (D61).

### D68. Earnings and payouts (spec 8.12, EARN-F1 to F8, EARN-R1 to R4; Gate 8a)
- **The host's view:** `GET /hosts/me/earnings?from&to` (default the last 30 days, at most
  366) gives the period's figures (gross, commission after refunds, refunds, late-fee share,
  net), balances now (pending, held by a dispute, available, paid, and the payout minimum) and
  the period per booking with where its money is (`PENDING`, `HELD`, `AVAILABLE`, `PAID`,
  `NONE`). Amounts count on the day the ledger entry was made. `GET /hosts/me/payouts` lists
  payouts with their items. Non-hosts get `403`.
- **When:** every Monday from 10:00 India time (worker job `earnings.weekly_payouts`, once a
  week, D69), and whenever an admin calls `POST /admin/payouts/process` (Idempotency-Key
  required, audited `payout.process`). A host is paid when their eligible available money
  reaches `min_payout_paise` (default ₹100, `platform_config`).
- **What is paid (EARN-R1):** money in `HOST_AVAILABLE` from completed bookings with no
  active dispute, plus the host's late-fee shares. A refund that took `HOST_AVAILABLE` below
  zero after a payout is netted (EARN-R4). A **suspended host's money waits** (not in the spec:
  paying a host under investigation would be hard to undo).
- **How:** one payout in flight per host (partial unique index). Claim under a per-host
  advisory lock: a `PENDING` payout with one `payout_items` row per booking (amount, and the
  gross, commission, refunds and late-fee share since the last completed payout of that
  booking), committed. Then the transfer is asked of the `PayoutProvider` with no transaction
  open (key `payout:{id}`, so a retry never pays twice), and the answer is applied in a new
  transaction under the same lock: `COMPLETED` with ledger entries `HOST_AVAILABLE` to
  `HOST_PAID`, `payout.completed` and a `payout_processed` notice (key type), or `FAILED` with
  the provider's reason; the money then stays available for the next run. A payout whose
  worker died is sent again after a 10-minute lease (job `earnings.send_payouts`, every
  minute). `parkease_payouts_total` counts outcomes. Development uses `MockPayoutProvider`
  (`MOCK_PAYOUT_FAIL=true` makes it refuse).
- **Auditable (EARN-R3):** every payout is ledger entries plus `payout_items`; admins list
  payouts (`GET /admin/payouts?status=&host_id=`).
- **Commission (EARN-R2):** the platform default is `commission_bps_default` (D72); a host's
  own rate is set with `PUT /admin/hosts/{id}/commission {"commission_bps": n | null,
  "reason"}` (0 to 10,000; null for the default), audited `host.commission_set` with the
  reason. The spec names the column but no endpoint. Only bookings made afterwards use it:
  each booking keeps its rate in the pricing snapshot.

### D69. Weekly jobs run once a week
`app/core/jobs.py` gains `weekly(weekday, hour, timezone)`: from that hour on the given day it
names the week (`2026-W51`), otherwise nothing. A job with a period claims `(job, period)` in
the new `job_runs` table inside its own transaction, so however many workers run, each week
runs once; a run that fails before committing is tried again on the next tick.

### D70. The host's weekly digest (spec 8.13; deferred from Gate 7)
Mondays from 09:00 India time, each host with listings gets `host_weekly_digest` about the
week before: paid bookings, earnings (net), and their rating with its change and the number of
new reviews. A week with no bookings, no earnings and no new reviews sends nothing. It goes
**by email only**, never SMS (too long for a text), once per host and week (dedupe subject
`{host}:{year}-W{week}`).

### D71. Risk rules (spec 8.14, RISK-F1 to F4, RISK-R1, R2; Gate 8a)
- **From events (RISK-F1):** `risk/handlers.py` reacts to `booking.created`,
  `booking.cancelled`, `payment.failed`, `access.denied`, listing events (created; changed only
  when the title or location changed; rejected) and `identity.refresh_token_reused`. Each event
  is first stored as a `risk_signals` row (unique per event and subject, so a replayed event
  counts once); rules count signals in their window. Signals older than 2 days are deleted by
  the worker (`risk.purge_signals`).
- **Rules** (thresholds in `platform_config.risk_rules`, defaults below; pure functions in
  `risk/rules.py` with a unit test each):
  `RISK_FAILED_QR_SCANS` 5 refused scans of one pass, or at one scanner, in 10 minutes;
  `RISK_DUPLICATE_BOOKING` 3 bookings of one listing for overlapping times in 10 minutes;
  `RISK_SUSPICIOUS_BOOKING_PATTERN` more than 10 bookings in an hour, or 5 bookings of at most
  60 minutes cancelled by the driver in 24 hours; `RISK_PAYMENT_FAILURES` 3 failed payments in
  30 minutes; `RISK_QR_REPLAY` a pass shown again after use or revocation (a pass that entered
  and is shown at any gate is refused `ALREADY_CHECKED_IN`, which covers the spec's "two gates
  within 5 minutes"); `RISK_CANCELLATION_PATTERN` more than half of the last 10 paid bookings
  cancelled, once there are 5; `RISK_HOST_LISTING_ABUSE` more than 5 listings in a day,
  another host's older listing within 10 m or with the same title, or 3 rejected listings.
- **Added:** `RISK_REFRESH_TOKEN_REUSE` (score 90), the hook D11 promised. A bad webhook
  signature has no user to flag; it stays a Prometheus counter.
- **Flags (RISK-F2, R2):** one open flag per rule and subject (partial unique index); a new hit
  adds to `hits` and keeps the highest score. After a flag is reviewed its window starts again,
  so old signals do not raise it at once.
- **Never automatic (RISK-R1):** rules only flag. Admins list flags (`GET
  /admin/risk/flags?status=&rule=`, highest score first) and review them (`dismiss`,
  `confirm`, `suspend_subject`) with a note, audited `risk.<action>`. Suspending a user or a
  host goes through the Identity or Host module (audited there too); a booking flag suspends
  its driver; a scanner flag cannot suspend anyone (`409`).

### D72. Administration API (spec 8.15; owner's choice "Driver + host now, admin in G9")
- **No admin pages yet:** admins use the API until the admin console in Gate 9.
- **Lookups stay with their module:** `GET /admin/users?status&role&q` (Identity; `q` matches
  part of the name, email or phone, wildcards taken literally), `GET /admin/bookings?status&
  user_id&listing_id&from&to` and `GET /admin/bookings/{id}` with its status history
  (Booking), `GET /admin/payments?booking_id&user_id&payment_type&status` and `GET
  /admin/payments/{id}` with its webhook history and ledger entries (Payment). The new
  `admin` module owns no table: it serves the audit log, configuration and metrics.
- **Audit log (ADMIN-F11):** `GET /admin/audit-logs?action&entity_type&entity_id&actor_id&
  from&to`, newest first; an `action` ending in `.` matches every action starting with it.
- **Configuration (ADMIN-F10):** `GET /admin/config` shows every spec 7.3 key with the value
  in force, its default and who set it. `PUT /admin/config {"values": {key: value}}` checks
  each value on its own, writes nothing if any is wrong (`422` with the fields or unknown
  keys), replaces a nested setting whole (missing fields from the defaults), and `null` sets a
  key back to its default. One audit row per key that changed (`config.update`, value before
  and after). Policies are read per operation and not cached, so a change applies to the next
  booking at once; existing bookings keep their snapshot.

### D73. Metrics summary (spec 20.3)
- `GET /admin/metrics/summary?from&to`: the period `[from, to)`, by default the last 30 days,
  at most 366. Counts and rates (`count`, `of`, `rate` to 4 decimals, null when `of` is 0).
- **Definitions:** active listings, verified hosts and average capacity are **now**. Listing
  activation: listings created in the period that are live now ÷ listings created in it.
  Booking attempts: bookings made plus requests that found no space (`BOOKING_CONFLICT`);
  conversion: bookings made in the period that were ever confirmed ÷ attempts. Repeat
  booking: drivers with 2 or more of those confirmed bookings ÷ drivers with 1 or more.
  GMV: booking payments captured in the period (ledger `CAPTURE` + `COMMISSION`); commission
  after refunds; average booking value: GMV ÷ bookings captured; revenue per listing: GMV ÷
  active listings. Penalty revenue: late fees collected (all shares) and the platform's
  share. QR scans: granted ÷ all `ENTRY`/`EXIT` scans (a repeated request is not counted);
  failed access attempts: the refused ones. Payment failure: failed ÷ settled booking
  payments made in the period. Refund rate: bookings with a refund paid in the period ÷
  bookings captured. Dispute rate: disputes opened ÷ bookings confirmed. Fraud attempts: risk
  flags raised, by rule.
- **Search to booking:** a new booking records a `BOOKING_CREATED` analytics row with the
  browser tab's `X-Search-Session` (the booking panel now sends it; an unusable value is
  stored as null, as in D27). The metric is the median, over search sessions that booked in
  the period, of the time from the session's first search to its first booking.

### D74. Questions left for the owner (Gate 8a)
- A **cancelled** booking's kept share (the part not refunded) stayed in `HOST_PENDING`: EARN-R1
  pays only completed bookings, so it was never paid out.
- A **no-show** booking (paid, never entered) stays `CONFIRMED`, so its earnings were never
  released either. *Answered at Gate 8b: see D75.*

### D75. Cancelled and no-show bookings are paid out (owner's choice at Gate 8b: "Pay both out")
A departure from EARN-R1, which pays only completed bookings.
- **Cancelled:** what the host keeps of a cancelled booking (the part its policy does not
  refund) is released to `HOST_AVAILABLE` once no refund of it is on its way: at once if
  nothing is refunded, otherwise when the refund is paid, or when it fails for good (an admin
  then settles it; a later refund is netted from the next payout, like any refund after a
  payout).
- **No-show:** a confirmed booking whose pass expired unused (its end time plus the booking's
  own exit allowance, 24 hours by default) is marked once by the worker (`booking.mark_no_shows`,
  every `SCHEDULE_INTERVAL_SECONDS`; new column `bookings.no_show_at`, migration `0013`) and
  announced as `booking.no_show`; the Payment module then releases its earnings. The status
  stays `CONFIRMED`: the spec has no no-show status.
- **Both:** never while a dispute is open (settling it releases them, after its refund is
  paid); released money joins the next payout like a completed booking's
  (`payment/service.py` `release_due_booking`).
- Still not released: a booking checked in and never checked out (it stays `CHECKED_IN`; the
  overstay notice goes out, and the guard's manual exit completes it).

### D76. The Redis keys of spec 13 (Gate 8b; hot zones: owner's choice "Count + admin list")
Redis stays optional and never decides anything: every key below mirrors or speeds up what
PostgreSQL decides, is written only after the deciding transaction commits
(`app/core/after_commit.py`), and every flow gives the same answers with Redis off, failing or
wiped (`tests/integration/test_redis_degradation.py`). The new keys share one `RedisGuard`
(`app/core/redis.py`): after a failure they take their database path for 30 seconds, so a dead
Redis costs one 0.5 s timeout, not one per request.
- **`booking_lock:{spotId}`** (`app/core/locks.py`): `SET NX PX` with a random value, released
  by a Lua compare-and-delete after the booking's commit. Lease 5 s; a request waits at most
  2 s, then goes ahead without it and the exclusion constraint decides, as it always does. It
  only makes requests for one spot take turns in Redis instead of colliding in PostgreSQL.
- **`entry_lock:{bookingId}`**: the same lock around a scan of a live pass (lease 5 s, wait
  1 s); the booking row lock stays authoritative.
- **`qr:{credentialId}`** (`app/modules/access/qr_state.py`): only final states are kept (a
  revoked pass, or a pass whose booking is COMPLETED or CANCELLED), until the pass's validity
  ends. A scan of such a pass answers from the copy without reading the pass or the booking row
  or taking its lock; the same steps decide it, so the answer is identical, and the attempt is
  still logged in `entry_logs`. A pass in use is never cached. The spec's "revoked/used flag".
- **`idempotency:{hash of scope and key}`**: a copy of each final stored response (booking
  create, admin refund, payout run), written after the commit and expiring with the row; a
  retry is answered from it, and a different body is refused there exactly as the table
  refuses it. Provisional answers (a refund or payout run stores one before calling the
  provider) are never copied, so Redis never holds an answer the table replaced.
- **Hot zones**: the spec's `hotzone:{geohash}` became one sorted set per time bucket,
  `hotzones:{bucket start}` (buckets of a twelfth of `HOT_ZONE_WINDOW_SECONDS`, default one
  hour, at least a minute), counting first-page searches per precision-6 geohash cell (about
  1.2 x 0.6 km). The busiest list is then one `ZUNION`, where per-cell keys would need a scan.
  `GET /api/v1/admin/metrics/hotzones?limit=20` lists them with each cell's centre and box;
  `available: false` and no items while Redis is off. Counts are approximate (the oldest
  bucket counts whole) and lost with Redis: `search_events` stays the record (GEO-R2).
- **Documented degradation** (spec 18 item 10): with Redis stopped or failing, searches skip
  the cache, bookings and scans skip the locks and copies, rate limits fall back to each
  process's own buckets (D27), `/readyz` says `degraded`, hot zones are empty. A wipe loses
  the caches, the hot-zone counts and the rate-limit buckets (limits start afresh); nothing
  else changes.

### D77. Observability (spec 16.4; Gate 8b; Prometheus: owner's choice "Download Prometheus")
- **New metrics:** `parkease_bookings_total{event}` (created, then every status change:
  confirmed, failed, expired, cancelled, checked_in, completed; and no_show), `parkease_overstays_total`, counted after the commit so a
  rolled-back change never counts; `parkease_redis_command_duration_seconds{command}`,
  `parkease_redis_errors_total{command}` and `parkease_redis_up` (every command through the
  timed client; refreshed by a PING at each `/metrics` scrape and every 5 s in the worker);
  `parkease_locks_total{lock,result}`; `parkease_db_query_duration_seconds{kind}` (SELECT,
  INSERT, UPDATE, DELETE, OTHER: never the statement text); `parkease_outbox_lag_seconds` and
  `parkease_outbox_due_events` (sampled by the worker every 5 s; 0 in the API);
  `parkease_outbox_event_duration_seconds{topic,result}`; `parkease_job_duration_seconds{job,
  result}`. Cache lookups gained the `idempotency`, `qr` and `hot_zones` caches.
- **The worker's own `/metrics`:** its counters (outbox, jobs, payouts, notifications, risk)
  live in its process, so it serves them on `WORKER_METRICS_HOST:WORKER_METRICS_PORT`
  (127.0.0.1:9101; 0.0.0.0 inside Docker, port not published), under the API's rule:
  `Authorization: Bearer METRICS_TOKEN` when set, not served in production without one. A
  taken port is logged and the worker runs on without metrics. Prometheus
  (`docker compose --profile observability up -d prometheus`, `prom/prometheus:v3.16.0`)
  scrapes `parkease-api` and `parkease-worker`; no Grafana.
- **One request id from the API through the worker:** an outbox event stores the `request_id`
  of the request (or job run) that published it (`outbox_events.request_id`, migration
  `0014`); the worker binds it, with `event_id` and `topic`, to every line logged while it runs
  the event's handlers, and to the events they publish. Each periodic job run gets its own
  request id and logs with `job`.

### D78. Upserts on partial unique indexes name the index condition as literal SQL (Gate 8b)
Found by the load test: under load, `booking.created` handlers failed now and then with "there
is no unique or exclusion constraint matching the ON CONFLICT specification" (28 of 870, each
done on its retry). The risk flag upsert named its index condition as `status = %(param)s`.
psycopg prepares a statement after its fifth run on a connection, and PostgreSQL may then plan
it generically, without the value, and can no longer prove the partial unique index applies.
The dispute and payout upserts had the same flaw. Each model now keeps its partial index's
condition as one literal string (`OPEN_CONDITION`, `ACTIVE_CONDITION`, `IN_FLIGHT_CONDITION`),
used by the index and by the upsert. Tests force every statement to be prepared and planned
generically (`tests/factories.py` `generic_plan_sessions`); each failed before the fix.

### D79. The load test is our own script, not Locust (Gate 8b)
Spec 16.1 names Locust; as with the search benchmark (owner's choice at Gate 8: "Our own
script, no download"), `scripts/load_test.py` uses only the standard library and the app's
own code for its set-up. 50 virtual users (threads with one keep-alive connection each) pick
70% search (nearby repeated, nearby new and map-area searches, as in `bench_search.py`), 20%
listing detail and 10% booking + payment + scan, and wait 0.5-1.5 s between tasks. The set-up
writes 50 load-test drivers (emails on parkease.test, unknown passwords) and a scanner at each
of 1,200 free live listings straight into the stack's database, as `make create-scanner` does;
each booking takes a listing of its own so it can be scanned in at once. The mock gateway's
"pay" stands in for the provider and is left out of "standard API" (spec 16.1 excludes
provider latency). The run leaves its users, bookings, passes and scanners in the database.

### D80. No comment after an empty value in `.env.example` (found at Gate 8b)
Docker Compose's `env_file` reads `METRICS_TOKEN=   # optional ...` as the value "# optional
...", while pydantic-settings and the shell read it as empty. A `.env` copied from the example
therefore protected `/metrics` with that comment as its token, and Prometheus was refused
(401) on both targets; present since Gate 0, hidden because the development checkout has no
`.env`. Comments for empty values now sit on the line above (`METRICS_TOKEN`,
`LLM_PROVIDER`), and `tests/unit/test_config.py` refuses the pattern. Values with text keep
their trailing comments, which Compose strips.

### D81. The site's own files are checked for changes on every load (found at Gate 9a)
Pages, scripts and styles had no `Cache-Control`, so browsers reused them by their own rules.
After an update, a browser could therefore run a new page with an old script or stylesheet:
the new header menu showed on wide screens under a cached `app.css`. The site's files now
answer with `Cache-Control: no-cache`, so the browser keeps them but asks each time; an
unchanged file answers 304 by its ETag. API answers keep `no-store` (D65); uploaded photos
under /media have random, never-reused names and keep the browser's own caching. A browser
that cached files before this change keeps using them until they expire or the cache is
cleared; reloading the page does not always clear them.

### D82. "Occupancy now" on the host dashboard (spec 15.4, Gate 9a)
Spec 15.4 lists occupancy without defining it. The dashboard shows bookings checked in right
now ÷ all spaces (capacity) on the host's live listings, with "N of M spaces on your live
listings in use" under it, and a dash when no listing is live. It is a snapshot, not an
average over a period; the period figures stay on the earnings page.

### D83. The verification history comes from the profile's dates (spec 15.4, Gate 9a)
Spec 15.4 asks for a verification timeline, but there is no history table to read it from.
The page builds it from what the host's profile and documents already record: when the
profile was created, each document's upload, the last change (submitted, or the outcome with
its reason) and, once verified, the verification date. Earlier outcomes are not kept: a host
rejected and then verified sees only the latest. A history table can come later if the
admin console (Gate 9b) needs one.

### D84. Seeded activity is replayed through the services (spec 21.1, Gate 9c)
Spec 21.1 asks for bookings in every status, reviews, disputes and risk flags. Writing those
rows directly would let payments, ledger entries, passes, access logs, earnings and flags
disagree with what the code writes, so `scripts/seed_activity.py` replays four weeks through
the real services instead.
- **Clock and outbox:** each step runs with `app.core.clock` frozen at its time (a booking
  made, paid through the mock gateway, scanned in and out, cancelled, reviewed, disputed), and
  the seed then dispatches the outbox itself, so handlers run at the replayed time too. The
  worker must not run meanwhile: `make seed` stops it and starts it again afterwards.
- **No messages:** the notification handlers are left out of the replay, so the history sends
  no email or text and Mailpit shows only what happens during a demo.
- **Mix** (`--drivers 50`, `--days 28`; `--no-activity` skips it): per booking, completed 64,
  late exit with its fee 9, cancelled 10, no-show 4, never paid 8, card refused 5 (weights).
  The last four drivers act out the risk rules (a duplicate booking, three refused payments,
  frequent cancelling) and five bad scans hit the demo gate. Today: three monthly bookings
  parked now, ten for the coming days and one hold waiting for payment. A booking the services
  refuse (no space free) is skipped and listed in the output.
- **Weekly payouts** run on each Monday of the replay. The seed records the week's run in
  `job_runs` as the worker would: without it the running worker paid the current week again
  after the seed (found on the development stack, with "Payout sent" emails).
- **Disputes and reports:** three disputes (open, under review, resolved with half the amount
  refunded) and one report of a low review, at least two days after the stay.
- **Demo listing:** the demo host's listing sits in Bandra Kurla Complex where a place search
  for "Bandra Kurla Complex" lists it first (about 50 m from the point OpenStreetMap returns),
  so `docs/DEMO.md` can start from a typed place.
- **Times:** audit rows take their time from the database (`server_default now()`), so seeded
  audit entries show when the seed ran, not the replayed time. Everything else carries the
  replayed time.
- **Runs once:** when seeded drivers already have bookings, the activity step only reports.
  Re-running a replay on top of four weeks of history would double it.

### D85. Demo passwords are typed at `make demo` (Gate 9c; owner's choice "You type one")
The demo admin, host and driver are made without a usable password, like every seed account
(D31). `make demo` asks for one password (hidden, twice, at least 10 characters) and sets it on
the three accounts through `identity_service.set_password`: one transaction, one audit row
(`user.password_set`, by the system), and their refresh tokens revoked. It is written nowhere
else. Alternatives: a fixed password in the docs (a known password on any copy left running)
or a printed random one (it would sit in terminal scroll-back and logs).
`make demo` also parks the demo driver's car past its booking (booked 2 h 50 min ago, ending
40 min ago), so the guard can show a late exit at once. The scanner key is stored only as a
hash, so the car goes in by the host's override with a reason, as a guard would let in a driver
whose phone is flat; the host's access log shows it as "Let in by hand". Running `make demo`
again changes the password and keeps a car that is still parked.

### D86. The hosting terms are in the public configuration (Gate 9c)
The Fees page (F10) shows current numbers instead of typed ones, so `GET /config/public` adds
`hosting`: the standard commission (`commission_bps_default`), the minimum payout and the
host's share of late fees, read from platform settings like the booking terms (D30, D37).
Per-host or per-listing commission rates are not public; the page says a host may have its own
rate and that Earnings shows the commission on each booking.

### D87. Lighthouse findings fixed at Gate 9c (spec 15.7)
Lighthouse 13.8.0 (run with `npx` against the installed Chrome; nothing added to the project)
scored accessibility 100 on every page. Two other findings were fixed: every page asked for
`/favicon.ico` and logged a 404 (now the header's mark, drawn as a 16, 32 and 48 px icon), and
on app pages the footer jumped down while content loaded (layout shift 0.32 on the listing
page), so the main area now fills the screen below the header. Left as they are: SEO "not
crawlable" on signed-in pages, the scanner and the reset page (they carry `noindex` on purpose),
OpenStreetMap tiles shown at 256 px on high-density screens (the tile server's size), and the
search page's largest paint waiting for the map.

### D88. Licence (Gate 9c; owner's choice "MIT")
The project is under the MIT licence (`LICENSE`). Vendored libraries keep their own licences
(`frontend/vendor/README.md`).

### D89. No built-in secrets; `make env` generates them (before publishing; owner's request)
- **Why:** until Gate 9c, `app/core/config.py` held a development value for each of
  `JWT_SECRET`, `FIELD_ENCRYPTION_KEY`, `MOCK_WEBHOOK_SECRET` and `QR_SECRETS`, used whenever
  the setting was empty outside production. Gitleaks found the encryption key in the Git
  history. The other three were a bigger risk: `ENV` defaults to `development`, so a
  deployment that forgot `ENV=production` would have signed sign-in tokens, QR passes and
  payment webhooks with values anyone can read in a public repository.
- **Decision:** the four values are removed. Each secret is required in every environment and
  checked the same way everywhere: set, at least 32 characters (the encryption key: valid
  Fernet keys), no `change-me`. A missing or weak secret stops the start-up with a message
  that names the setting and says how to fix it; no value is ever echoed
  (`hide_input_in_errors`). The old values stay public in the history, so `config.py` keeps
  their SHA-256 fingerprints (never the values) and refuses them in every environment.
- **`make env`** (`scripts/make_env.py`, standard library, Python 3.9+): copies `.env.example`
  to `.env` when there is none and generates only the secrets that are missing or empty
  (an empty value, empty quotes or a comment only). Values already set are never changed, so a
  second run changes nothing. Formats follow their use: JWT and webhook secrets are 48 random
  bytes in URL-safe base64 (64 characters; HMAC-SHA256 keys); the field key is a Fernet key
  (32 random bytes, URL-safe base64); `QR_SECRETS` is JSON with one 64-character secret under
  `QR_ACTIVE_KID` (default `k1`), in single quotes so Docker Compose and pydantic-settings read
  it alike. The file is written through a new 0600 file and a rename, and an existing `.env`
  is set back to 0600; only setting names are printed. `make up`, `make worker`,
  `make makemigrations` and `make loadtest` run it first, so `make up && make seed` still
  works from a clean clone (spec 21.3). CI runs it before the migrations.
- **Tests:** `tests/fixed_secrets.py` holds fixed test-only values (readable phrases, the
  Fernet key the base64 of a 32-byte sentence), which `tests/conftest.py` imports before
  anything imports the app (`app/main.py` builds the app at import time); they go into
  `os.environ`, so the worker started as a separate process and the CLI tests get them too.
  They are public, so production refuses them (fingerprints again).
- **Changing a key:** host bank and identity numbers encrypted under a key that is no longer
  listed cannot be read (a 500, D22): a development database seeded under the old built-in key
  must be emptied and seeded again (`docker compose down -v`, `make up`, `make seed`,
  `make demo`). A new `JWT_SECRET` signs everyone out and voids pending one-time codes; a new
  QR secret voids issued passes until they are fetched again (D54).

### D90. "Where?" suggestions from ParkEase's own areas (owner's choice "ParkEase areas")
- **Why:** the redesigned search page (F11) suggests places as the person types. D29's
  geocoder cannot do that: Nominatim's usage policy forbids search-as-you-type.
- **Endpoint (not in the spec):** `GET /api/v1/search/areas?q=` (2 to 100 characters) returns
  up to 6 areas that have live listings (LIST-R2: switched on, approved, host in good
  standing), each with its name, a label ("Andheri East, Mumbai"), the average position of its
  live listings and how many there are. Text matches the start of the area's name, the start
  of a later word in it ("west"), or the start of its city; digits match the start of the
  pincode, and the label then names it. Areas named with the text come first, then those with
  the most spaces. `%`, `_` and `\` in the text are matched literally.
- **Where the areas come from:** a listing's `address_components`: `area` (the seed's key) or
  `locality` (the key in the API's examples), with `city` and `postcode`. The host listing form
  saves only the free-text address, so a host's own listing appears in suggestions only if a
  client sent those parts; it is still found by the place lookup and by map search.
- **Owned by the Listing module** (`listing/service.py` `suggest_areas`), reached from the Geo
  service, like every other search (spec 6.2). No third party is called, nothing is cached
  (about 13 ms over the 10,000 seeded listings), and the typed text is never logged.
- **Rate limit:** 120 a minute per IP (`area_suggest_ip`); the page asks 200 ms after typing
  stops and cancels the previous request.
- **Unchanged:** pressing Find parking with text that is not an area name still uses D29's
  place lookup, once, on submit.

### D91. Demo deployment: Vercel for the pages, Render's free plan for the API, worker and database (owner's choices "Free only", "Demo switch", "No delivery")
- **Where:** Vercel serves `frontend/` as static files (`vercel.json`) and forwards `/api`,
  `/media`, `/healthz` and `/readyz` to the Render web service, so the browser sees one origin:
  the CSP (`connect-src 'self'`), the refresh cookie and the page code work unchanged. Vercel
  sends the same page headers as the API (CSP, nosniff, referrer, permissions, `no-cache`);
  `tests/unit/test_config.py` fails if the two drift apart. API answers keep the API's own.
- **One container on Render's free plan** (`render.yaml`, `scripts/render_start.sh`): free plans
  have no background workers, shell or disks, so the web service applies the migrations, starts
  the API on `$PORT` with proxy headers trusted, then runs the worker beside it (restarted if
  it stops). Free services sleep after 15 idle minutes, and the worker sleeps with them: holds,
  penalties and notifications due meanwhile are handled on the next start (the jobs already
  catch up). The free database is deleted 30 days after it was made unless upgraded.
- **Secrets** are generated by Render and never written down. Render makes plain random
  strings, so the start script turns `FIELD_ENCRYPTION_SEED` into the Fernet key (SHA-256,
  URL-safe base64; the same every start) and `QR_SECRET_K1` into `QR_SECRETS`. Every D89 check
  runs as in any production start. `DATABASE_URL` from a host (`postgres://...`) is given the
  psycopg driver name in `Settings`.
- **Demo payments:** `DEMO_PAYMENTS=true` lets the mock provider's checkout run under
  `ENV=production` (off by default). The mock is the only provider, so no real money can move,
  the checkout says "Test checkout. No real money moves", and the API logs
  `api.demo_payments_on` at start. Secure cookies, the secret checks and the CSP are unchanged.
- **Demo data:** with `SEED_DEMO_DATA=true` the first start runs `scripts.seed` in the background
  (never printing the scanner key: the host makes one on `host/gates.html`), then
  `scripts.demo --password-from-env` with `DEMO_PASSWORD`, typed by the owner in Render.
  Later starts skip it (`scripts/deploy_seeded.py` asks what the seed itself asks).
- **Not on the free plan:** uploads live on the container's disk and are lost on a restart or
  deploy (seeded listings use line art, so the demo is unaffected); email and SMS are not
  delivered (no Mailpit), so only the seeded, already verified accounts can do the host flow;
  no Redis (caches off, `/readyz` says degraded, as designed).

## Frontend (decided with the owner)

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

Still open: spec item 3, the map-pin booking widget, has no place on the page yet.

### F2. App pages follow the landing theme (owner's choices at Gate 3)
- **Theme ("Landing theme"):** search and listing pages use the landing page's light
  background, navy text, deep sky blue (#0b5cad) buttons, Exo 2, header and footer. Map price
  pins are blue instead of lime; the hovered or selected pin turns navy instead of slate.
- **Listings without photos ("Your line art"):** the landing page's navy line drawing of the
  listing's kind of space (open, covered, underground), with the blue car parked in it.
- **Map library ("Yes, download them"):** Leaflet 1.9.4 and Leaflet.markercluster 1.5.3,
  downloaded from the npm registry and checked against its sha512 values; only the built files
  and licences are kept in `frontend/vendor/`, with their SHA-256 hashes in
  `frontend/vendor/README.md` (checked by a test).
- **Shared header and footer:** `js/layout.js` adds them to the app pages; the landing page
  keeps its own copy in `index.html`.
- **What waits:** the start/end filters and the "Reserve and pay" panel come with bookings in
  Gate 4 (the listing page says "Online booking is coming soon"); reviews and ratings come in
  Gate 8 (cards show a rating only once a listing has reviews). *Gate 4: see F3.*
- **Search page details:** the page URL keeps the place and filters, so a search can be
  reloaded or shared, but a position from "Use my location" is never written to the URL.
  Pins show the bare price for the usual unit (per hour, or the chosen booking type) and name
  the unit otherwise ("Rs 530/day"). "Covered" is not repeated as a feature tag on covered
  and underground spaces.

### F3. Booking panel and search window (owner's choice at Gate 4: "Booking panel, button waits")
- **Listing page:** a "Book this space" panel under the prices: booking type (only the ones the
  listing offers), From and Until (or From and a number of months), and vehicle (only the
  supported ones). It asks `/bookings/quote` as soon as something changes and shows the free
  spaces, the price breakdown, the cancellation and overstay terms in plain words, and the hold
  time. When the time is taken it offers up to three free periods to pick from. "Reserve and
  pay" is shown but disabled, with a note, until sign-in and checkout exist. *Gate 5: see F4.*
- **Search page:** a "When (India time)" filter with From and Until. Choosing From fills in
  Until two hours later. The window is kept in the URL and passed to the listing page, and
  the result count says "free spaces".
- **Time zone:** times are typed and shown in India time whatever the device's time zone
  (`js/time.js`); the API receives UTC.

### F4. Sign-in and checkout pages (owner's choice at Gate 5: "Checkout + sign-in")
- **login.html and register.html:** one card each in the site's theme. Register asks for one
  "Email or mobile number" field (10 digits become +91...). Both return to `?next=` (a path on
  this site only) or to the search page.
- **Tokens:** the access token (15 minutes) is kept in localStorage so tabs share it; the
  refresh token stays an HttpOnly cookie. Refreshes are serialised across tabs with Web Locks,
  because the API treats a reused refresh token as theft. Trade-off: a script injected into
  the page could read the access token; the CSP allows only the site's own scripts, and pages
  insert user text with `textContent` only.
- **Header:** "Log in" (with `?next=` back to the page) or "Log out".
- **Listing page:** "Reserve and pay" is active when the quote says the time is free. Signed
  out, it goes to log in and comes back with the same choices in the URL. Signed in, it
  creates the booking with an `Idempotency-Key` kept for retries of the same choice, then
  opens `checkout.html?booking=<id>`.
- **checkout.html:** the order summary, a countdown of the hold (announced at two minutes and
  at the end), "Pay" and "Simulate a failed payment" with a "Test checkout" note (development
  only), then the booking's status read every 2 seconds for up to a minute. Outcomes: booked,
  payment failed (nothing charged, space released), hold ended (with any refund), cancelled.
  The page never decides that a payment worked (PAY-R1).
- **Not in this gate:** a "My bookings" page, the password-reset and phone-verification
  pages, and the QR entry pass (Gate 6). The confirmation asks the driver to keep the booking
  reference.

### F5. Driver pass, My bookings and the gate scanner (owner's choices at Gate 6)
- **"Checkout + My bookings":** after payment, checkout shows the entry pass (QR,
  reference, when entry opens, when the booking ends, the identity notice). The new
  `bookings.html` lists the driver's bookings (20 at a time) with their status, opens a
  confirmed booking's pass in a dialog, and links to "Finish paying" for a held booking. It is
  linked from the header when signed in; on phones, as a ticket icon. Cancelling, reviews and
  disputes on this page come later.
- **"Dark navy full-screen":** `scanner/index.html` is the one dark page. It uses spec 15.6's
  layout in the site's deep navy and blue (the find-nearby band's `#0a2b5c` family) instead of
  slate and lime, with green ACCESS GRANTED, red ACCESS DENIED and amber "Not checked" when
  the server could not be asked (no connection, or an error). Every other page stays light (F2).
- **Scanner behaviour:** the key is kept in `sessionStorage` only. The camera is read with
  `BarcodeDetector` where the browser has it, otherwise with jsQR (vendored, loaded only
  then); typing or pasting a pass is the fallback. Each scan gets a new `request_id`, and a
  network failure retries twice with the same one. A pass held in front of the camera is sent
  once; it is read again only after it has been out of view for 3 seconds, so one car does
  not turn its own entry into "already entered". Controls rest for 1.5 seconds after each
  scan. On a phone the camera box is shorter, so the answer shows without scrolling. The last
  20 results are listed. A revoked key returns the scanner to its sign-in.
- **Override on the scanner:** shown after a refusal that names a booking; it needs a host or
  admin logged in on that device (otherwise a "Log in as host" link) and a reason.

### F6. Notifications and late fees on screen (owner's choice at Gate 7: "Bell, notifications page, fee on My bookings")
- **Bell:** signed in, the header shows a bell before My bookings, with the unread count on a
  small blue badge (`99+` above 99); its label reads "Notifications, N unread". It links to the
  new `notifications.html`. On narrow phones the header gaps and the Log out pill tighten so
  logo, bell, bookings and Log out stay on one line at 360 px.
- **Notifications page:** newest first, 20 at a time with "Show older notifications". Unread rows have a
  4 px blue left border, a bold title and an "Unread" label. Opening one marks it read and
  follows its link (driver notices open My bookings; host notices have no page yet, so they
  only mark read). "Mark all as read" updates the list and the bell. Returning with Back
  shows the current state (D65).
- **My bookings:** a completed booking with a late fee shows "Late fee ₹X" and its state:
  being charged, charged, waived ("you owe nothing"), or still due with the next attempt's
  time, or "our team will contact you" once the attempts ran out. A fee still owed (being
  charged or still due) is tinted brown; charged and waived are grey.
- Waiving and retrying fees have no screen: they are admin API calls until the admin pages in
  Gate 8.


### F7. Ratings, problem reports and host earnings on screen (owner's choice at Gate 8: "Driver + host now, admin in G9")
- **My bookings:** a completed stay offers "Rate your stay" until it is rated, then shows "You
  rated this stay N out of 5". A paid booking offers "Report a problem" until 7 days after it
  ends while no report is active; the card then shows where the report stands (reported, being
  looked into, resolved with the answer and any refund, or closed). Both open a form in a
  dialog: five star radio buttons and an optional comment, or the problem in at least 10
  characters. A click outside does not close the forms, so typed text is not lost; Escape and
  Cancel do. After sending, the card is drawn again and its new note takes the focus.
- **Listing page:** under the map, the rating, how many reviews gave each number of stars
  (bars), and the reviews newest first, five at a time, with the reviewer's first name. Stars
  use the accent blue of the theme rather than a new gold colour.
- **Host earnings (`host/earnings.html`):** balances as tiles (ready for payout with how much
  is left to the minimum, waiting for stays to end, on hold only when something is held, paid
  out), the period's figures (7 days, 30 days, 90 days or 12 months), earnings by booking (a
  table on wide screens, one card per booking under 760 px) and payouts. A signed-in user who
  is not a host is told the page is for hosts. The page is reached from the "payout
  processed" notice; the host dashboard that will link to it is Gate 9 (the header's "Host a
  space" already points there).
- The status chip style moved from `bookings.css` to `app.css`, since payouts use it too.

### F8. Account and host pages (Gate 9a; owner's choices: "Three parts", "Menu button below 1100 px")
- **Gate 9 in three parts:** 9a the account pages and the eight host pages, 9b the admin
  console (navy sidebar, light content), 9c the demo seed, footer pages, diagrams and the
  Lighthouse and accessibility pass.
- **Header menu:** below 1100 px the app header's links (and Log in or Log out) move into a
  Menu panel under the header; the landing page does this below 900 px, where its own
  navigation runs out of room. Escape and a click outside close it, focus returns to the
  button, and it closes on its own when the window grows past the breakpoint. The bell and
  the ticket icon stay in the header. Signed in, the header gains an Account link. Below 480 px
  the landing header hides its search icon so "Log in" stays on one line (search is in the
  menu and the hero).
- **Account pages:** `forgot.html` (send a reset link by email or mobile number; the answer is
  the same whether or not an account exists), `reset.html` (the link in the email and text
  now opens this page instead of `reset-password.html`, which never existed; the token is
  removed from the address bar at once and the page sends no referrer), `verify-phone.html`
  (send a code, enter it, or ask for a new one; the API's limits apply and its message shows) and `account.html` (profile,
  password change, phone verification status, deactivation behind a confirmation). After a
  password change, a reset or a deactivation the user is signed out and the sign-in page says
  why. Sign-in accepts a 10-digit mobile number without +91, as registration stores it with
  +91.
- **Cancel on My bookings:** "Cancel booking" shows for bookings that can still be cancelled.
  The dialog first asks the API what would be refunded now (all, part or nothing, or "nothing
  to refund" for an unpaid hold) and shows the cancellation terms; "Keep booking" is the
  default focus. After cancelling, the card is drawn again and a toast says what is on its
  way back.
- **Shared pieces:** `js/ui.js` (elements, links, toasts, confirmation dialogs with an optional
  reason field, page states, status chips, busy buttons, scrolling tables) and `js/host.js`
  (host navigation, labels for statuses, loading the host profile, the "let in or out by
  hand" dialog, listing options). Confirmation dialogs return focus to the button that opened
  them.
- **Host pages:** a second row of navigation under the header (Dashboard, Listings, Bookings,
  Earnings, Gates and scanners, Access logs, Verification), scrolling sideways on phones with
  the current page kept in view. A signed-in user who is not a host sees "Become a host" on the
  dashboard and a note on the others. Until a host is verified, the dashboard shows a banner
  (with the reason when rejected or suspended) and gates cannot be added.
- **Listing editor:** one page for new and existing listings. The map pin can be dragged or
  placed by a click, or set from an address search through our own place search. Prices are
  typed in rupees and sent in paise. Editing sends only what changed; changing the title,
  description, location, address or photos of a live listing first asks, since it goes back
  for approval. Switching a listing off asks whether to cancel its upcoming bookings
  (default: keep them). Photos: JPEG, PNG or WebP up to 5 MB, at most 8.
- **Opening hours:** "Open around the clock" or set hours per day, with several periods a day
  and "Use Monday's hours every day". Midnight is 00:00 at the end of a period. When saved
  hours or a blocked period would leave existing bookings outside, the API refuses and the
  page lists those bookings with a link to them.
- **Gates and scanners:** a scanner's key is shown once, in a dialog with Copy and a link to
  the scanner page, and is cleared from the page when the dialog closes. Switching a scanner
  off asks first.
- **Letting a driver in or out by hand** (spec QR-R7, ACCESS-F9) is offered on the host's
  bookings page (in for a confirmed booking, out for a parked one) and on refused scans in the
  access log. It always needs a reason of 3 to 300 characters; the server decides, and a
  refusal shows inside the dialog.
- **Tables:** on narrow screens a table keeps a minimum width and scrolls sideways inside its
  box, with a soft shadow on the side that has more; the box takes keyboard focus so it can be
  scrolled with the arrow keys.

### F9. Admin console (Gate 9b; owner's choices: "Navy sidebar, light content", extra areas "Inside related pages", "Report a review" included)
- **Layout:** twelve pages under `/admin/` (spec 15.4): Overview, Users, Hosts, Listings,
  Bookings, Payments, Disputes, Risk, Access logs, Audit log, Settings, Metrics. The site's
  navy (not spec 15.2's `--slate`) colours a sidebar beside light content, as the owner chose.
  Below 900 px the sidebar becomes a bar with a Menu button (Escape closes it, focus returns).
  The pages share `js/admin.js` and `css/pages/admin.css`, plus `js/ui.js` and `js/host.js`.
- **Who sees it:** the server checks every call (the `ADMIN` role, spec 3.2). The page only
  decides what to show: a visitor who is not signed in goes to the sign-in page and returns,
  a signed-in non-admin sees "This console is for admins". After signing in with no page to
  return to, an admin lands on `/admin/`. Signed in, an admin's site header gains an Admin
  link; the six header links stay on one line down to 1100 px. The sign-in page no longer
  says "finish your booking" when the page that needed a sign-in was not a booking.
- **Tables and detail panes:** each list is a dense table with filters kept in the address
  bar (`?status=...`, `?id=...` reopens a row), so a filtered list or an open row can be
  bookmarked or linked. A row opens a detail pane beside the list (above it on narrow screens)
  with focus on its title; closing it returns focus to the row. Lists page by 50 ("Show
  more"). Linked filters (a user's bookings, a booking's payments, a gate's scans) show as
  removable chips.
- **Actions:** every state-changing action asks first in a dialog. Where the API audits a
  reason (suspend, reject, refund, waive, hide or keep up a review, settle a dispute, override
  a scan), the dialog requires one and checks its length before sending. A refusal from the
  server shows inside the dialog, with focus on the field it concerns (`error.field`, used by
  `ui.js`). Amounts are typed in rupees and sent in paise; a refund dialog keeps one
  Idempotency-Key, so a retry after a network failure cannot refund twice.
- **Extra areas inside related pages** (owner's choice): late fees (retry, waive) and payouts
  ("Pay hosts now") are tabs on Payments; reported reviews (hide, keep it up, show again) are
  a tab on Listings; Metrics shows the busiest search areas of the last hour (spec 13 hot
  zones, empty while Redis is down) with a link to search there. The overview shows a card per
  queue (hosts, listings, disputes, risk flags, reported reviews, late fees needing attention,
  failed payouts) linking to that filtered list, and the last seven days' figures.
- **Settings:** grouped, in the units people use (minutes, hours, rupees, per cent), each with
  its default and when it last changed. Only changed keys are sent; the confirm dialog lists
  each change as "old → new"; "Use the default" clears one key.
- **Documents:** a host's identity documents download through the API with the admin's token
  (each download is audited), never by a public address.
- **Report a review** (REV-F5, owner's choice): under each review on `listing.html`, a
  signed-in visitor sees "Report", which asks for a reason of 3 to 300 characters. The server
  refuses a report of your own review (shown in the dialog); a second report of the same review
  returns the first. The button then reads "Reported".
- **User search by id:** the admin user search also matches a whole user id, so links from
  other pages (a booking's driver, an audit entry's actor) open that user.
- The access-log action and reason labels moved from the host access-log page to `js/host.js`
  so the admin access-log page uses the same words.

### F10. Footer pages (Gate 9c; owner's choice "Short honest pages")
- **About, FAQ and Fees** have real content. Fees is filled from the current platform settings
  (D86): hold time, refund policy, grace period and late fee, commission, minimum payout and the
  host's share of late fees. Its sentences are in the page and only the figures are filled in;
  if the settings cannot be loaded the figures are hidden and a "Try again" panel shows, rather
  than guessed numbers.
- **Terms, Privacy and Contact** say plainly that this is a demo project without legal terms,
  a privacy policy or a contact address yet, and describe what the demo does with data.
- The pages use the app header and footer, a narrow reading column and the landing theme; the
  FAQ uses native disclosure elements, so it needs no script and works with the keyboard.

### F11. Search page as a ride-app flow (owner's request; choices "ParkEase areas", "Toggle on desktop too")
- **Panel:** three labelled steps and one main button: **Where?** (suggestions, D90; Use my
  location), **What type of parking?** (Any, Open, Covered, Underground: the data model's only
  types, so no "driveway" or "garage"), **When?** (Arrive and Leave, India time), then
  **Find parking**. Large filled fields (56 px), one type at a time; a link carrying several
  types (from the old page) is still searched as sent.
- **What applies when:** a type, a time and every filter apply at once. The place applies only
  on Find parking (changed by F12): a chosen suggestion or "Use my current location" fills the
  Where? box, and typed text is matched to an area name, else the place lookup.
- **List | Map toggle above the results, on every screen size:** one view at a time. Both
  views draw the same search (one request, one set of results), so switching loads nothing
  and keeps the filters; the view is kept in the address (`view=map`). The map has its own
  "Show more" (it shows the loaded results, 50 at a time, like the list).
- **Other filters** (features, vehicle, booking type, price, distance, sort) moved into a
  Filters sheet (a bottom sheet on phones); the button counts the ones that are on.
- **Phones (below 900 px):** the panel opens over the results (first visit, or Edit on the
  one-line trip summary: place, type, time); after a search it closes and the results take the
  screen under the summary and the compact toggle; the map fills the rest. Escape or the close
  button returns to the results with the focus on the summary.

### F12. Landing page: Find parking / Host a space card, place on Find parking only (owner's request; choices "Same on both", "Play it on Find parking")
- **Hero card** in place of "Let's get started": two tabs, **Find parking** (a Where? box with
  the area suggestions of D90 and "Use my current location", then a Find parking button) and
  **Host a space** (three points and "Start hosting", to `host/dashboard.html`). Tabs follow
  the ARIA tab pattern (arrow keys move between them).
- **The place applies only on Find parking**, here and on the search page: choosing a
  suggestion or the current location only fills the box. Find parking plays the car's
  departure (skipped for reduced motion; the page moves on after 1.3 s even if the car is
  still driving) and opens `search.html` with `lat`, `lng` and `place`; typed text that is not
  an area name goes as `?q=` and the search page looks it up (and offers other matches). The
  type, time and filters are chosen on the search page. Without JavaScript the card is a plain
  GET form to `search.html?q=`.
- **Current location:** asked only when the person presses the button. Denied, unavailable or
  an insecure address (a plain-http LAN address) each show a message in the card and nothing
  else changes. The position is never put in an address (history, logs): the landing page keeps
  it in this tab's `sessionStorage` for up to five minutes and opens `search.html?near=me`,
  which takes it once and searches near it. The shared code is `js/place-field.js` and
  `css/place-field.css`, used by both pages.
- **New sections**, in the light theme: **Why ParkEase** (four cards: a guaranteed space, QR
  entry and exit, prices shown and paid online, cancelling with the refund shown first) and
  **Host a space** (copy, Start hosting, four steps the host pages really have). Only things
  the product does are claimed; no figures or testimonials.
- **Closing band:** the deep-blue sky band keeps its look but now holds "Find parking" (back
  to the hero card, focused) and "Host a space" buttons instead of a second search box.
- **Phones:** the card sits under the headline and above the car, full width; the new sections
  become one column with icon-beside-text cards.
