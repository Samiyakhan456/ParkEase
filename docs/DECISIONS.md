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
  and newest first (MultiFernet): old rows stay readable while a key is rotated. Production
  refuses a missing key or the development key; development and tests use a fixed development
  key when none is set. A value that no key can decrypt fails closed with a 500 and an error
  log, never with wrong data.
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
is booked.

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
  ignored.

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
gates that build them.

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
  Gate 8 (cards show a rating only once a listing has reviews).
- **Search page details:** the page URL keeps the place and filters, so a search can be
  reloaded or shared, but a position from "Use my location" is never written to the URL.
  Pins show the bare price for the usual unit (per hour, or the chosen booking type) and name
  the unit otherwise ("Rs 530/day"). "Covered" is not repeated as a feature tag on covered
  and underground spaces.
