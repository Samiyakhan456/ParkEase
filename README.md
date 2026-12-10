# ParkEase

A geo-native parking marketplace with physical access control: drivers discover parking on a
map, book a time slot, pay online, and enter and leave through signed QR codes; hosts list
their spaces and get paid; overstays are charged automatically.

**Discover → Book → Pay → Enter → Park → Exit → Settle.**

Status: **Gate 5 of 9** (payments through a mock provider: checkout, signed webhooks, the
ledger, refunds, confirmation recovery; sign-in and checkout pages) on top of bookings and
availability (Gate 4), map search and seed data (Gate 3), hosts and listings (Gate 2), accounts
and roles (Gate 1), the scaffold and the landing page. QR entry comes next (Gate 6). See
`CLAUDE.md` for the gate checklist and `ParkEase_Technical_Specification.md` for the full
specification.

## Stack

Python 3.12 · FastAPI 0.166 · Pydantic 2.14 · SQLAlchemy 2.1 (synchronous, psycopg 3.3) ·
Alembic 1.20 · PostgreSQL 16 + PostGIS 3.7 · Redis 7 (optional) · structlog 26 ·
prometheus-client 0.26 · PyJWT 2.15 (HS256) · argon2-cffi 25.1 (Argon2id) ·
email-validator 2.4 · GeoAlchemy2 0.21 · cryptography 51 (Fernet) · Pillow 13 ·
python-multipart 0.0.34 · vanilla HTML/CSS/JavaScript (ES modules, no build step) with
Leaflet 1.9.4 and Leaflet.markercluster 1.5.3 (vendored) and OpenStreetMap tiles.
Dev: pytest 9.2, Hypothesis 6.170, ruff 0.17, mypy 2.4 (strict), import-linter 2.17. Versions are pinned in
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
make seed                                 # 20 hosts and 10,000 listings around Mumbai (idempotent)
make create-admin email=ops@example.com   # first admin account; asks for the password
```

Then open http://localhost:8000/search.html: search a place or pincode, use your location, or
move the map and press "Search this area". Set "When" to see only spaces free at that time,
and open a space to get a live price for your times in its booking panel. "Reserve and pay"
asks you to log in or create an account, then holds the space and opens the checkout page.
There, in development, "Pay" and "Simulate a failed payment" play the provider's side: they
send signed webhooks to the API, which confirms or fails the booking. No real money moves.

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
| `GET /search/nearby?lat&lng&radius_m` | Live listings within a radius, nearest first (or cheapest first) |
| `GET /search/bbox?min_lat&min_lng&max_lat&max_lng` | Live listings in a map area |
| `GET /search/places?q` | Area, landmark or pincode to coordinates (OpenStreetMap Nominatim, India) |
| `GET /config/public` | Map centre, currency, search limits, booking limits and the current cancellation and overstay terms |
| `GET /listings/{id}/availability?start&end` | Free spaces for a time, why it cannot be booked, and the next free periods |
| `GET`/`PUT /listings/{id}/availability/rules` | Weekly opening hours, India time (anyone can read; the host replaces) |
| `GET`/`POST /listings/{id}/availability/blocks`, `DELETE .../blocks/{block_id}` | The host closes a period |
| `POST /bookings/quote` | Price, free spaces and terms for a time (no sign-in needed) |
| `POST /bookings` | Book: needs an `Idempotency-Key` header; holds a space for 10 minutes |
| `GET /bookings`, `GET /bookings/{id}` | Your bookings, newest first (`status=` to filter) |
| `POST /bookings/{id}/cancel` | Cancel; the answer says what is refunded under the booking's policy |
| `GET /hosts/me/bookings` | Bookings of your listings (`listing_id=`, `status=`) |
| `POST /payments/intents` | Start paying a booking: returns the payment with its checkout URL (asking again returns the same one) |
| `GET /payments`, `GET /payments/{id}` | Your payments and refunds (`payment_type=`, `status=`); admins read any |
| `POST /webhooks/payments/{provider}` | The provider's signed events (`mock`: `X-Mock-Signature`, HMAC-SHA256) |
| `POST /admin/payments/{id}/refund` | Admin refund of part or all of a payment, with a reason; needs an `Idempotency-Key` |
| `POST /dev/mock-gateway/{transaction}/complete?outcome=` | Development only: the mock provider's payment page (`success`, `failure`, `duplicate`, `out_of_order`) |

Access tokens last 15 minutes, refresh tokens 7 days. Every request re-checks the account, so a
suspension takes effect at once. Roles follow the spec's permission matrix (section 3.2), held
in one place: `app/core/auth.py`.

**A listing is live** (visible to drivers) when the host switched it on, an admin approved it,
and the host is verified (or being re-verified after changing their bank or identity details).
After approval, changes to the title, description, location, address or photos go back to an
admin; price, capacity, type, vehicles and features change at once. Bank and identity numbers
are encrypted at rest and only ever shown masked (`XXXX1234`).

**Search** filters by parking type, features (all of them), vehicle, booking type and price
in paise (`min_price_paise`, `max_price_paise`), sorts by distance or price, and pages up to 100
results at a time. Repeated searches in the same area are served from a Redis cache of
candidate ids that is always re-checked against the database, so results are never stale; a
listing change invalidates the cache cells around it (`docs/DECISIONS.md` D25-D28). The search
page keeps its place and filters in the URL, so a search can be reloaded or shared. With
`start` and `end`, search lists only spaces a booking for that time would get (GEO-F10).

**Bookings.** A listing with capacity N has N numbered spaces; a booking takes one of them for
a time window. PostgreSQL's exclusion constraint makes a double booking impossible, and the
booking algorithm (spec 10) tries each free space in turn inside one transaction. A new booking
is a 10-minute hold (`PENDING`) that payment confirms; an unpaid hold expires and frees the
space. Each booking keeps a snapshot of its prices and of the cancellation and
overstay policies of the moment it was made, so later changes never touch it. Hosts set weekly
opening hours and block periods; changes that would shut out an existing booking are refused
with that booking's id. Times are stored in UTC and shown in India time.

**Payments** (spec 11). **This build only has a mock payment provider: it moves no money and
connects to no bank, card network or payment company.** Taking real payments needs a licensed
payment provider (for example Razorpay, which spec 11.1 names) and its own review; it is not
built. A booking's payment is created with the booking. Only a webhook with a valid signature
can mark a payment captured (or authorised), and only such a payment confirms a booking; the
browser never can. Each event is applied once, however often it arrives. If a payment is captured but
confirming the booking fails, an outbox handler and a job every minute retry until it is
confirmed. A payment that arrives after the hold expired still gets the booking if a space is
free, otherwise it is refunded in full (D47). Cancelling a paid booking refunds what its
policy allows; admins can refund part or all of a payment, never more than was captured.
Every money movement writes balanced ledger entries (host and platform accounts), and the
ledger and payment history are append-only (`docs/DECISIONS.md` D46-D53).

## Layout

```
app/core/        shared infrastructure: config, logging, errors, request context, db, redis,
                 metrics, clock, auth (roles, tokens), deps (the permission layer), audit,
                 outbox, rate limiting, messaging (email/SMS), field encryption, file
                 storage, upload checks, request body limits, idempotency keys,
                 platform_config, analytics events, periodic jobs
app/modules/     domain modules, added gate by gate (boundaries enforced by import-linter)
  identity/      accounts, roles, phone codes, sessions, password reset, suspension
  host/          host profiles, verification documents, admin verification
  listing/       listings, photos, moderation; takes listings offline when a host is suspended
  geo/           search (radius, map area, time window), the search cache, place lookup,
                 search events
  availability/  opening hours, blocked periods, the AVAIL-R5 conflict check
  booking/       quotes, pricing, the booking algorithm, the state machine, cancellation,
                 reservation expiry
  payment/       provider interface and mock provider, intents, webhooks, refunds, ledger,
                 reconciliation, the development mock gateway
app/main.py      FastAPI app factory; serves frontend/ at /
app/worker.py    worker process: outbox dispatcher and periodic jobs (reservation expiry,
                 refunds, payment reconciliation)
alembic/         migrations
frontend/        static site: landing, search, listing, log in, register and checkout pages;
                 vendor/ holds Leaflet
tests/           unit/, integration/, architecture/
docs/            DECISIONS.md, TRACEABILITY.md
docker/          PostGIS image, Prometheus config
scripts/         seed.py (make seed), bench_search.py (make bench); hero/ built the landing
                 page's hero images
```

## Results

| Check | Result (Gate 5) |
|---|---|
| Tests | 743 passed, none skipped (Gate 4: 674, Gate 3: 514, Gate 2: 387, Gate 1: 202, Gate 0: 37); about 315 s with coverage |
| Coverage (`app/`) | 98% (payment service 96%, payment router, ledger and handlers 100%, booking service 94%) |
| Concurrency (spec 10) | see below: no double booking in any run |
| Payments | signed webhooks only (bad signature 401); each event applied once; out-of-order and wrong-amount events recorded and ignored; failed payments free the space; late payments revive or are refunded; recovery through the outbox and the reconcile job; refunds by policy, by admin (audited, idempotent), retried and failed after 5 attempts, re-claimed after a dead worker's lease |
| Payment races | the same webhook delivered 20 times at once: applied once; 10 parallel admin refunds of 30% each: 3 succeed, 7 refused with `409 REFUND_EXCEEDS_CAPTURED` |
| Ledger | Hypothesis properties: every capture, refund sequence and penalty balances, and refunds in any parts give back exactly the commission and host share taken; against the database too, with random refund sequences; UPDATE and DELETE refused |
| Bookings | quotes equal the booked amount; every booking type's billing and limits; month ends; refunds at each cancellation boundary; price and policy snapshots; idempotent retries; capacity and hours changes refused over existing bookings; search with a time window agrees with booking on random data |
| Geo search | radius and box contents checked point by point; distances against known Mumbai landmarks; every filter, both sorts, paging; live-listing rules for every host and listing state; the spatial indexes used (`EXPLAIN`) |
| Search cache | cached and uncached searches agree on 250 listings and 40 random searches; listing changes invalidate; works with Redis stopped or failing |
| Permission matrix (spec 3.2) | all 32 cells tested |
| State machines | every booking transition (all 49 status pairs, checked against the spec's table), host verification (18 pairs) and listing moderation (12 pairs) tested |
| Lint, format, mypy strict (`app/` and the scripts), import contracts (3), `alembic check` | all pass |
| Seed (Gate 3) | 10,000 listings (about 9,550 live) in under 2 s; a second run adds nothing |
| Pages | search and listing pages checked in the in-app browser at 1280 px and 360 px: no horizontal scroll, no console errors (so nothing blocked by the CSP), keyboard reachable with visible focus (Gate 3); Gate 4: the booking panel (live quotes, free-period suggestions, validation messages, monthly bookings) and the search time window at 1280 px and 360 px with no horizontal scroll and no console errors; the panel's fields keyboard reachable with a visible focus outline. Gate 5: signed out, "Reserve and pay" led to log in, then a new account, then back to the listing with the same choices; checkout paid (booking confirmed through the webhook) and a simulated failure (space released); log out; a wrong password; form errors; at 1280 px and 360 px with no horizontal scroll; focus order skip link, header, back link, Pay, Simulate, footer, each with a visible outline |
| `make up` + `make check` from a clean copy (fresh virtualenv and volumes) | pass: the fresh database migrated to 0006 on start and seeded the same 10,000 listings (9,556 live); over HTTP a booking was paid through the mock gateway and confirmed, a badly signed webhook got 401, and after cancelling, the running worker paid the full refund within 6 s, with the ledger netting to zero; 743 tests in a fresh copy of the files to be committed. (Colima shares only the home folder, so the stack ran from the checkout with its own fresh volumes.) Also on the dev stack: a 50% cancellation refund paid by the worker within 6 s |
| CI | workflow written; not yet run on GitHub (no remote) |

**Concurrency** (spec 10, `tests/integration/test_booking_concurrency.py`). 100 drivers book the
same space for the same time at the same moment: a real uvicorn server and real PostgreSQL, 100
HTTP requests released together by a barrier. Three runs each, same machine as below:

| Test | Result | Time for all 100 |
|---|---|---|
| Capacity 1 | 1 created, 99 refused with `409 NO_AVAILABILITY` (and 99 `BOOKING_CONFLICT` rows) | 0.75-0.77 s |
| Capacity 3 | 3 created on spaces 1, 2 and 3; 97 refused | 0.74-0.81 s |
| 50 bookings racing the expiry job over a lapsed hold | 1 created, 49 refused, the old hold `EXPIRED` | - |
| 50 bookings racing the holder's cancellation | at most 1 created, never two on one space | - |
| 10 parallel retries with one `Idempotency-Key` | one booking, ten identical 201 answers | - |

The first runs found a connection-pool deadlock under this load (D45), fixed before these
results. In Gate 5 these tests caught a slowdown (requests timing out) when the booking row
was updated after insert to link its payment; the payment's id is now set in the insert
(D48), and the capacity tests again run in 0.70-0.76 s.

**Search latency** (measured in Gate 3, before the time-window filter; `make bench`, 10,000 seeded listings, 1,000 searches per scenario over HTTP;
MacBook with Apple M4, 10 cores, 16 GB; the stack in Colima with 4 CPUs and 4 GB; one uvicorn
worker with `--reload`):

| Scenario | 1 client: p50 / p95 / p99 | 8 concurrent clients: p50 / p95 / p99 |
|---|---|---|
| Nearby, repeated areas (mostly cache hits) | 6.7 / 9.2 / 11.8 ms | 35.7 / 62.7 / 69.9 ms |
| Nearby, new areas, radius 0.5-3 km, some filters | 6.3 / 13.9 / 19.3 ms | 40.3 / 74.5 / 89.1 ms |
| Map area (bbox), some filters | 4.4 / 6.4 / 7.8 ms | 26.5 / 46.3 / 56.7 ms |

Target (spec 16.1): nearby search p95 under 500 ms, other API calls under 300 ms; met with a
wide margin. With 8 clients the time is mostly queueing in the single development worker. The
full load test (50 virtual users, bookings and scans) is Gate 8.

## Known limitations

- Payments use a mock provider only (no real money; see Payments above). The Razorpay
  provider of spec 11.1 is not built. Refunds are settled from the provider's answer to the
  refund call, which suits the mock; a provider that confirms refunds later by webhook would
  need that path (D49).
- There is no "My bookings" page yet: after paying, the checkout page shows the booking
  reference, and the API lists bookings. QR entry passes come in Gate 6, payment and refund
  notifications in Gate 7, and a risk flag for bad webhook signatures in Gate 8.
- The access token is kept in the browser's localStorage so tabs share it; the refresh token
  is an HttpOnly cookie (F4).
- Idempotency keys are not yet cleaned up after they expire (Gate 7 scheduled jobs; D38).
- In this Colima setup the API's auto-reload did not pick up changed code during Gate 4;
  `docker compose restart api` (and `worker`) does.
- There are no password-reset, phone-verification, host or admin pages yet (the API works;
  try it at `/docs`). Pages the header and footer link to (host dashboard, footer pages)
  answer with a JSON 404.
- Place search and map tiles use OpenStreetMap's public services (Nominatim, tile servers),
  whose usage policies suit development and light use only; production needs a paid or
  self-hosted provider and a contact address in `GEOCODER_USER_AGENT`.
- The seed data is synthetic. About 0.3% of seeded listings sit on small ponds or pools inside
  neighbourhoods (none in the sea, creeks, rivers or lakes; D31).
- Lighthouse has not been run yet (spec 15.7; Gate 9). The search and listing pages were
  checked by hand in the in-app browser (Chromium) at 1280 px and 360 px, not in Safari or
  Firefox.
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
