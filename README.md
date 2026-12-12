# ParkEase

A geo-native parking marketplace with physical access control: drivers discover parking on a
map, book a time slot, pay online, and enter and leave through signed QR codes; hosts list
their spaces and get paid; overstays are charged automatically.

**Discover → Book → Pay → Enter → Park → Exit → Settle.**

Status: **Gate 9c of 9** (demo data made by the real services, `make demo` and the demo
script `docs/DEMO.md`, the footer pages, the diagrams below, the Lighthouse and accessibility
pass and a complete traceability check) on top of Gate 9b (the admin console under `/admin/`:
users, hosts, listings with reported reviews, bookings, payments with late fees and payouts,
disputes, risk flags, access logs, the audit log, settings and metrics, and "Report" under each
review on a listing), Gate 9a (the account pages: forgot and reset password, phone verification and
the account page; cancelling from My bookings with the refund shown first; a header menu on
narrower screens; and the eight host pages: dashboard, verification, listings, the listing
editor, opening hours, bookings, gates and scanners, and access logs), the Redis
keys of spec 13, observability, Redis-degradation tests and the load test (Gate 8b), reviews,
disputes, earnings and payouts, risk rules and the admin API (Gate 8a), late fees and notifications (Gate 7), QR entry passes
and the gate scanner (Gate 6), payments through a mock provider (Gate 5), bookings and
availability (Gate 4), map search and seed data (Gate 3), hosts and listings (Gate 2),
accounts and roles (Gate 1), the scaffold and the landing page. The optional AI track
(Gate 10) is not started. See `CLAUDE.md` for the gate checklist and
`ParkEase_Technical_Specification.md` for the full specification.

## Stack

Python 3.12 · FastAPI 0.166 · Pydantic 2.14 · SQLAlchemy 2.1 (synchronous, psycopg 3.3) ·
Alembic 1.20 · PostgreSQL 16 + PostGIS 3.7 · Redis 7 (optional) · structlog 26 ·
prometheus-client 0.26 · PyJWT 2.15 (HS256) · argon2-cffi 25.1 (Argon2id) ·
email-validator 2.4 · GeoAlchemy2 0.21 · cryptography 51 (Fernet) · Pillow 13 ·
python-multipart 0.0.34 · segno 1.6.6 (QR images) · vanilla HTML/CSS/JavaScript (ES
modules, no build step) with Leaflet 1.9.4, Leaflet.markercluster 1.5.3 and jsQR 1.4.0
(vendored) and OpenStreetMap tiles.
Dev: pytest 9.2, Hypothesis 6.170, ruff 0.17, mypy 2.4 (strict), import-linter 2.17. Versions are pinned in
`requirements*.txt`.

## Run it

Prerequisites: a Docker runtime (on this Mac: Colima, see `docs/DECISIONS.md` D2; keep the
checkout under your home folder, which is all Colima shares) and, for tests and tools,
Python 3.12.

```bash
make env         # once: .env with your own secrets (`make up` also runs it)
make up          # db, redis, mailpit, api and worker; the API migrates the database on start
```

`make env` copies `.env.example` to `.env` (readable and writable by you only) and generates
the four required secrets: `JWT_SECRET`, `FIELD_ENCRYPTION_KEY`, `MOCK_WEBHOOK_SECRET` and
`QR_SECRETS`. Nothing is built in, so the API and worker refuse to start without them. It
fills only secrets that are empty, never changes one that is set, and prints setting names,
never values, so running it again (as `make up` does each time) changes nothing. To set one
by hand, see the comments in `.env.example`. `.env` is ignored by Git: keep it to yourself.

- Site and API: http://localhost:8000 (if port 8000 is taken: `API_PORT=8001 make up`)
- API docs (Swagger UI): http://localhost:8000/docs
- Health: `/healthz` (liveness), `/readyz` (database required, Redis optional), `/metrics`
- Caught email **and text messages** (phone codes, reset links): http://localhost:8025 (Mailpit)
- Listing photos: `/media/...`; verification documents are never served statically

```bash
make seed    # 20 hosts, 10,000 listings around Mumbai, the demo accounts and four weeks of activity
make demo    # asks for one password for the three demo accounts; parks a car past its booking
```

`make seed` stops the worker while it runs and starts it again; the activity is made once
(later runs add nothing) and it prints the demo gate's scanner key once. The demo accounts are
`demo.driver@parkease.test`, `demo.host@parkease.test` and `demo.admin@parkease.test`, with
the password you type at `make demo`. **`docs/DEMO.md` is a click-by-click demo script**: a
booking, a late exit at the gate, a late fee the card refuses, and the host's and admin's
views. Other admins: `make create-admin email=ops@example.com` (asks for the password).

Then open http://localhost:8000/search.html: search a place or pincode, use your location, or
move the map and press "Search this area". Set "When" to see only spaces free at that time,
and open a space to get a live price for your times in its booking panel. "Reserve and pay"
asks you to log in or create an account, then holds the space and opens the checkout page.
There, in development, "Pay" and "Simulate a failed payment" play the provider's side: they
send signed webhooks to the API, which confirms or fails the booking. No real money moves.
Once paid, checkout shows the entry pass (a QR code), and "My bookings" (`bookings.html`)
opens it again.

To try the gate, make a scanner key for the listing you booked (its id is in the listing
page's address) and open the scanner page:

```bash
make create-scanner listing=<listing id>   # prints the key once; gate="..." name="..." optional
```

Open http://localhost:8000/scanner/ (on a phone, the camera needs https or localhost), enter
the key, choose ENTRY or EXIT, and point the camera at the pass, or type or paste the pass
code. Entry opens 15 minutes before the booking starts. "Manual override" needs the listing's
host or an admin logged in on the same browser.

```bash
make venv        # once: .venv with the dev tools
make check       # lint, format check, mypy, module boundaries, tests with coverage
make down        # stop (data volumes are kept)
```

`make help` lists every target. Optional Prometheus (scrapes the API and the worker, D77):
`docker compose --profile observability up -d prometheus`, then http://127.0.0.1:9090 (run it
with the same variables as `make up`, such as `API_PORT`, or Compose recreates the API with
the defaults).
Load test (spec 16.1, D79): `SEARCH_REQUESTS_PER_MINUTE=100000 API_PORT=8001 make up`,
`make seed`, then `API_PORT=8001 make loadtest` (it adds 50 test drivers, scanners and
about 900 bookings to the stack's database).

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
| `GET /payments`, `GET /payments/{id}` | Your payments, refunds and late fees (`payment_type=`, `status=`, `booking_id=`); admins read any |
| `POST /webhooks/payments/{provider}` | The provider's signed events (`mock`: `X-Mock-Signature`, HMAC-SHA256) |
| `POST /admin/payments/{id}/refund` | Admin refund of part or all of a payment, with a reason; needs an `Idempotency-Key` |
| `POST /dev/mock-gateway/{transaction}/complete?outcome=` | Development only: the mock provider's payment page (`success`, `failure`, `duplicate`, `out_of_order`) |
| `GET /bookings/{id}/qr` | The driver's entry pass: signed token, QR as SVG, when entry opens and closes |
| `POST /bookings/{id}/qr/revoke` | The listing's host or an admin cancels a pass, with a reason |
| `POST`/`GET /hosts/me/gates` | A verified host's gates (one listing can have several) |
| `POST /hosts/me/gates/{id}/devices`, `POST /hosts/me/devices/{id}/revoke` | Scanner devices: the key is shown once; revoking switches it off at once |
| `GET /access/device` | The scanner checks its key (`X-Scanner-Key`) and learns its gate and listing |
| `POST /access/scan` | Scanner only: ENTRY or EXIT with a new `request_id` per scan; always 200 with the decision and its reason |
| `POST /access/override` | The listing's host or an admin lets a booking in or out by hand, with a reason |
| `GET /hosts/me/access-logs`, `GET /admin/access-logs` | Every scan attempt, refusals included (filters: listing, gate, booking, action, success, time) |
| `GET /admin/penalties?state=` | Late fees: `owed` (default), `needs_attention`, `collected`, `waived`, `all` |
| `POST /admin/penalties/{id}/retry` | Charge an owed late fee now, even after the automatic attempts ran out (audited) |
| `POST /admin/penalties/{id}/waive` | Cancel an owed late fee, with a reason (audited) |
| `GET /notifications` | Your in-app notifications, newest first (`unread=true`, `limit`, `offset`), with the unread count |
| `POST /notifications/{id}/read`, `POST /notifications/read-all` | Mark one or all as read |
| `POST /bookings/{id}/review`, `GET /reviews/mine` | Rate a completed stay 1 to 5 with an optional comment, once; your reviews |
| `GET /listings/{id}/reviews`, `GET /hosts/{id}/ratings` | A listing's reviews (first names only) with its rating; a host's rating across their listings |
| `POST /reviews/{id}/report` | Report a review, with a reason |
| `GET /admin/review-reports`, `POST /admin/reviews/{id}/moderate` | Reported reviews; hide or restore one (audited; the rating is recomputed) |
| `POST /bookings/{id}/disputes`, `GET /disputes/mine`, `GET /disputes/{id}` | The driver or the host reports a problem with a paid booking, up to 7 days after it ends |
| `GET /admin/disputes`, `GET`/`PATCH /admin/disputes/{id}` | Dispute queue; under review, resolved (with any refund) or rejected (audited) |
| `GET /hosts/me/earnings?from&to`, `GET /hosts/me/payouts` | The host's figures, balances and earnings by booking; payouts with their items |
| `GET /admin/payouts`, `POST /admin/payouts/process` | Payouts; pay every host who is due now (needs an `Idempotency-Key`; also runs every Monday) |
| `PUT /admin/hosts/{id}/commission` | A host's own commission rate, or null for the platform default (audited) |
| `GET /admin/risk/flags`, `POST /admin/risk/flags/{id}/review` | Risk flags, highest score first; dismiss, confirm or suspend the user or host (audited) |
| `GET /admin/users`, `GET /admin/bookings`, `GET /admin/bookings/{id}` | Find users (status, role, name/email/phone); bookings with their status history |
| `GET /admin/payments`, `GET /admin/payments/{id}` | Payments with their webhook history and ledger entries |
| `GET`/`PUT /admin/config` | Platform settings (spec 7.3) with their defaults; changes are checked and audited per key |
| `GET /admin/audit-logs` | The audit log (action, entity, actor, time) |
| `GET /admin/metrics/summary?from&to` | The spec 20.3 success metrics for a period, as counts and rates |
| `GET /admin/metrics/hotzones?limit` | The most searched areas of the last hour (Redis; empty with `available: false` while Redis is off, D76) |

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

**Entry and exit** (spec 12). A confirmed booking gets one entry pass: a token signed with
HMAC-SHA256 (key id and secret from the environment, so keys can be rotated), valid from 15
minutes before the start to 24 hours after the end, shown only to its driver as a QR code.
The guard's scanner page sends each scan with its device key and a fresh request id. The
server checks, in order: a repeated request (same answer again), the signature, expiry, that
the pass belongs to this listing, revocation, then the booking's state and time, and logs
every attempt, refusals included, in the same transaction as the check-in or check-out. A
screenshot passed to a second car fails ("already entered"), and a partial unique index allows
one successful entry and one exit per booking even under parallel scans. At exit the overstay
fee is worked out from the booking's own penalty policy and stored, and the host's earnings
move from pending to available. Hosts and admins can cancel a pass or let a car through by
hand with a reason, which is logged and audited (D54-D60).

**Late fees** (spec 8.10). The gate never waits for money: the exit is granted and recorded
first, and the worker charges the fee afterwards to the driver's saved payment method,
through the provider that took the booking's payment. Each booking has at most one fee
(`penalty:{booking_id}`), however many times the exit or its event is repeated. A failed charge leaves the booking completed and the exit
logged; the fee stays owed (`PENDING_COLLECTION`) and is tried again after 30 minutes, then
1, 2 and 4 hours. After five failed attempts it waits for an admin, who can charge it again or
waive it with a reason (both audited). A collected fee is split between the host and the
platform by the booking's snapshot (D63). The driver sees the fee and its state on My
bookings and gets a notification at each step.

**Regulatory note (spec 8.10).** Automatically charging a stored payment method after the
fact is regulated in India (the Reserve Bank of India's card-on-file tokenisation and
recurring-payment rules). This build only calls the mock provider's `charge_saved_method`.
Before any real money is involved, check the rules that apply and consider recording the fee
as a debt the driver pays through a normal payment link instead.

**Notifications** (spec 8.13). Every notification is stored in-app (the bell in the header and
the Notifications page). The key ones also go out by email, or by SMS for an account with only
a phone: booking confirmed, cancelled (with the refund), starting in 30 minutes, overstay,
late fee charged or not, and for hosts a new booking, a cancellation and the verification
result. They are created from events and two scheduled jobs, never twice (`dedupe_key`), and
sent by the worker with up to five attempts and backoff, then `FAILED`. In development, email
and SMS go to Mailpit (http://localhost:8025); push is a stub that only logs (D61, D62).

**Reviews and disputes** (spec 8.11, 8.15). A driver rates a completed stay once, from My
bookings; the listing's rating is recomputed in the same transaction as each review, and an
admin hiding or restoring a reported review recomputes it again. The listing page shows the
rating, how the stars are spread and the reviews. The driver or the host can report a problem
with a paid booking until 7 days after it ends; while it is open the host's earnings from
that booking are held, and an admin resolves it (with a refund if due) or rejects it (D66,
D67).

**Earnings and payouts** (spec 8.12). Hosts see what they earned, the commission, refunds and
their share of late fees for a period, where each booking's money is, and their payouts, on
`/host/earnings.html`. Every Monday from 10:00 India time (or when an admin runs it), each
verified host with at least ₹100 earned from completed, undisputed bookings is paid out
through a payout provider (a mock here), once even with several workers, with one item per
booking and ledger entries for every rupee. A refund after a payout is taken from the next
one. Hosts also get a weekly digest by email on Mondays (D68-D70).

**Risk** (spec 8.14). Rules run from events: many refused scans, passes shown again after
use, repeated or very frequent bookings, short bookings cancelled, failed payments, a high
cancellation rate, suspicious listings and refresh-token reuse. Each raises one open flag per
rule and person, with a score; nothing is suspended automatically. Admins review the queue and
can suspend from it (D71).

**Pages** (spec 15.4). Drivers: the landing page, search, a listing with its booking panel,
checkout with the entry pass, My bookings (pass, cancel with the refund shown first, rating,
problem reports, late fees), notifications, and the account pages (log in, sign up, forgot
and reset password, verify phone, account). Hosts, under `/host/`: a dashboard (what is ready
for payout, active bookings, occupancy now, live listings, latest bookings), verification
(documents, identity and bank details, where the check stands), listings and the listing
editor (map pin, address search, photos, switching on and off), opening hours and blocked
dates, bookings (with letting a driver in or out by hand), earnings, gates and scanners (a
scanner's key is shown once), and access logs with filters. The guard's scanner is at
`/scanner/`. Admins, under `/admin/`: the console described below. Every page is plain HTML
with one ES module, no framework and no build step (`docs/DECISIONS.md` F1-F9).

**Administration** (spec 8.15). The admin console at `/admin/` (navy sidebar, light content;
F9) has an overview of every queue and the last seven days, and pages to search, suspend and
reactivate users; review hosts (documents, approve, reject, commission); moderate listings and
reported reviews; look up bookings with their history and payments with their events and
ledger entries; refund; retry or waive late fees; see payouts and pay hosts now; settle
disputes (with a refund); review risk flags; inspect access logs (and let a driver in or out
by hand); read the audit log; change the platform settings (checked, audited per key, applied
at once); and see the success metrics of spec 20.3 for any period of up to a year with the
busiest search areas of the last hour (D72, D73). Every action that the API audits asks for a
reason. Make the first admin with `make create-admin`; an admin who signs in lands on the
console.

## Diagrams

**Architecture.** One FastAPI application serves the API and the static site; a worker process
reacts to the outbox and runs the scheduled jobs. Modules talk through services and events,
never each other's tables (spec 6.2, enforced by import-linter).

```mermaid
flowchart LR
  subgraph browser["Browser"]
    site["Site: HTML, CSS, ES modules"]
    scanner["Gate scanner page<br/>(the guard's phone)"]
  end
  subgraph app["FastAPI application"]
    routers["Routers"] --> services["Module services<br/>identity, host, listing, geo, availability,<br/>booking, payment, access, notification,<br/>review, dispute, earnings, risk, admin"]
  end
  site -- "/api/v1, JSON" --> routers
  scanner -- "scan with the device key" --> routers
  services -- "rows, audit and outbox<br/>in one transaction" --> pg[("PostgreSQL 16<br/>+ PostGIS")]
  services -. "search cache, locks,<br/>rate limits (optional)" .-> redis[("Redis 7")]
  worker["Worker: outbox dispatcher<br/>and periodic jobs"] -- "claims events,<br/>runs jobs" --> pg
  worker -.-> redis
  services -- "intents, refunds" --> provider["Payment provider<br/>(mock gateway)"]
  provider -- "signed webhooks" --> routers
  worker -- "late fees, payouts" --> provider
  worker -- "email and SMS" --> mail["Mailpit in development"]
  services -- "place search" --> nominatim["OpenStreetMap Nominatim"]
  site -- "map tiles" --> tiles["OpenStreetMap tiles"]
```

**Data model** (the domain tables and their keys; also `audit_logs`, `outbox_events`,
`idempotency_keys`, `job_runs`, `platform_config`, `risk_signals`, `risk_flags`,
`search_events`, `analytics_events` and the identity tokens).

```mermaid
erDiagram
  USERS ||--o{ USER_ROLES : has
  USERS ||--o| HOSTS : "hosts as"
  HOSTS ||--o{ HOST_DOCUMENTS : uploads
  HOSTS ||--o{ PARKING_SPOTS : lists
  PARKING_SPOTS ||--o{ PARKING_SPOT_IMAGES : shows
  PARKING_SPOTS ||--o{ AVAILABILITY_RULES : "open by"
  PARKING_SPOTS ||--o{ AVAILABILITY_BLOCKS : "closed by"
  PARKING_SPOTS ||--o{ GATES : has
  GATES ||--o{ SCANNER_DEVICES : has
  USERS ||--o{ BOOKINGS : makes
  PARKING_SPOTS ||--o{ BOOKINGS : "booked in"
  BOOKINGS ||--o{ BOOKING_STATUS_HISTORY : records
  BOOKINGS ||--o{ PAYMENTS : "paid by"
  PAYMENTS ||--o{ PAYMENT_EVENTS : logs
  PAYMENTS ||--o{ LEDGER_ENTRIES : posts
  BOOKINGS ||--o| QR_CREDENTIALS : "entry pass"
  BOOKINGS ||--o{ ENTRY_LOGS : "scanned in"
  GATES ||--o{ ENTRY_LOGS : at
  BOOKINGS ||--o| REVIEWS : "rated in"
  REVIEWS ||--o{ REVIEW_REPORTS : "reported in"
  BOOKINGS ||--o{ DISPUTES : "disputed in"
  HOSTS ||--o{ PAYOUTS : receives
  PAYOUTS ||--o{ PAYOUT_ITEMS : includes
  BOOKINGS ||--o{ PAYOUT_ITEMS : "paid out in"
  USERS ||--o{ NOTIFICATIONS : receives
  PARKING_SPOTS {
    uuid id PK
    uuid host_id FK
    geography location "Point, SRID 4326"
    int price_hourly_paise
    int capacity
    text verification_status
  }
  BOOKINGS {
    uuid id PK
    uuid user_id FK
    uuid spot_id FK
    int slot_index
    text status
    timestamptz start_time
    timestamptz end_time
    int amount_paise
    int late_fee_paise
  }
  PAYMENTS {
    uuid id PK
    uuid booking_id FK
    text payment_type "BOOKING, PENALTY, REFUND"
    text status
    int amount_paise
  }
  LEDGER_ENTRIES {
    bigint id PK
    uuid payment_id FK
    text account
    text entry_type
    int amount_paise
  }
```

**Booking states** (spec 8.6; `TRANSITIONS` in `app/modules/booking/service.py`).

```mermaid
stateDiagram-v2
  [*] --> PENDING: reserve (the space is held while the driver pays)
  PENDING --> CONFIRMED: payment captured
  PENDING --> FAILED: payment refused
  PENDING --> EXPIRED: hold ran out unpaid
  PENDING --> CANCELLED: cancelled before paying
  EXPIRED --> CONFIRMED: late payment, a space still free (D47)
  CONFIRMED --> CHECKED_IN: entry scan or override
  CONFIRMED --> CANCELLED: cancelled (refund by the policy; none once started)
  CHECKED_IN --> COMPLETED: exit scan or override (late fee if overstayed)
  COMPLETED --> [*]
  CANCELLED --> [*]
  FAILED --> [*]
  EXPIRED --> [*]
  note right of CONFIRMED
    A no-show stays CONFIRMED and is marked
    once its pass has expired unused (D75).
  end note
```

## Layout

```
app/core/        shared infrastructure: config, logging, errors, request context, db (with
                 query timing), redis (timed client, guard), locks, after-commit hooks,
                 metrics and the worker's metrics server, clock, auth (roles, tokens), deps
                 (the permission layer), audit, outbox, rate limiting, messaging
                 (email/SMS), field encryption, file storage, upload checks, request body
                 limits, idempotency keys (with their Redis copy), platform_config,
                 analytics events, periodic jobs
app/modules/     domain modules, added gate by gate (boundaries enforced by import-linter)
  identity/      accounts, roles, phone codes, sessions, password reset, suspension
  host/          host profiles, verification documents, admin verification
  listing/       listings, photos, moderation; takes listings offline when a host is suspended
  geo/           search (radius, map area, time window), the search cache, place lookup,
                 search events, hot zones
  availability/  opening hours, blocked periods, the AVAIL-R5 conflict check
  booking/       quotes, pricing, the booking algorithm, the state machine, cancellation,
                 reservation expiry
  payment/       provider interface and mock provider, intents, webhooks, refunds, ledger,
                 reconciliation, the development mock gateway, earnings release, late
                 fees
  access/        QR passes (tokens, segno images), gates, scanner devices, the scan
                 endpoint, entry logs, revocation, overrides, the gate controller interface,
                 the create-scanner command, the Redis copy of finished passes
  notification/  in-app, email, SMS and push (stub) notifications: created from events and
                 scheduled jobs, texts, sending with retries, the read API, the weekly digest
  review/        reviews, ratings, reports and moderation
  dispute/       disputes and their settlement
  earnings/      host earnings reports, payouts and the payout provider (mock)
  risk/          risk signals, rules, flags and the review queue
  admin/         audit log, platform configuration and the metrics summary (owns no table)
app/main.py      FastAPI app factory; serves frontend/ at /
app/worker.py    worker process: outbox dispatcher and periodic jobs (reservation expiry,
                 refunds, payment reconciliation, late fees, sending notifications,
                 starting soon, overstay, no-shows, expired idempotency keys, weekly and
                 unfinished payouts, the weekly digest, old risk signals) and its own
                 /metrics
alembic/         migrations
frontend/        static site: landing, search, listing, account pages, checkout, My
                 bookings and Notifications pages, the footer pages (about, faq, contact,
                 terms, privacy, fees), the eight host pages (host/), the admin console
                 (admin/) and the guard's scanner/; js/ui.js, js/host.js and js/admin.js
                 are the shared pieces; vendor/ holds Leaflet and jsQR
tests/           unit/, integration/, architecture/
docs/            DECISIONS.md, TRACEABILITY.md, DEMO.md (the demo script)
docker/          PostGIS image, Prometheus config
scripts/         seed.py and seed_activity.py (make seed), demo.py (make demo),
                 bench_search.py (make bench), load_test.py (make loadtest); hero/ built
                 the landing page's hero images
```

## Results

| Check | Result (Gate 9c) |
|---|---|
| Tests | **Latest verified result: 1,166 passed, none skipped** (`make check`, 11 December 2026, after the built-in secrets were removed, D89; about 1,040 s with coverage). Earlier: Gate 9c: 1,094 (about 1,060 s), Gate 9b: 1,069, Gate 8b: 1,042, Gate 8a: 997, Gate 7: 899, Gate 6: 846, Gate 5: 743, Gate 4: 674, Gate 3: 514, Gate 2: 387, Gate 1: 202, Gate 0: 37 |
| Coverage (`app/`) | 98% (Gate 9c's changes in `app/`: the public configuration 100%, the identity service 99%, the worker 98%. The seed and demo scripts run in their integration tests but are outside `app/`, so outside this figure. Gate 8b's new code: after-commit hooks, the worker's metrics server, the outbox and periodic jobs 100%, Redis client 99%, worker 98%, locks 96%, hot zones 93%, the pass copy 91%: the uncovered lines handle Redis failing between two commands of one operation, an unreadable cached pass, and the worker's shutdown, which runs in a subprocess the coverage does not follow) |
| Reviews (spec 8.11) | only the driver of a completed booking reviews it, once (two racing submissions make one); ratings recomputed with each review, hide and restore; 8 reviews of one listing arriving at the same moment all counted; host rating weighted by review count; first names only in public |
| Disputes and earnings (spec 8.12, 8.15) | an open dispute holds the host's earnings and keeps them out of payouts; resolving with a refund pays it once and releases the rest; rejecting releases it all; disputes close 7 days after the end; one active per booking (racing openers make one) |
| Payouts (EARN-R1, R3) | only completed, undisputed bookings; one item per booking; the minimum; a suspended host waits; a refund after a payout is netted from the next; a refused transfer leaves the money available; a payout whose worker died is sent again with the same provider key; four payout runs at once pay once; weekly jobs run once a week whatever the number of workers |
| Risk (spec 8.14) | every rule from its own events, with thresholds from the platform settings; one open flag per rule and subject, replayed events counted once; nothing suspended automatically; admins dismiss, confirm or suspend from the queue (audited); old signals deleted |
| Admin API and metrics (spec 8.15, 20.3) | admin only (403 for others); user search, booking and payment lookups with history and ledger; settings checked per key with nothing written on a bad value, audited per changed key, reset with null; the metrics summary on a fixture dataset matches values worked out by hand, and each metric's formula has a unit test |
| QR and access (spec 18 item 5) | forged, tampered (every single character, Hypothesis), expired, revoked, wrong-listing (reported as not found, nothing logged about the other booking) and malformed passes refused and logged; entry twice and exit without entry refused; a repeated `request_id` gets the first answer; 20 parallel entries: 1 granted; 10 parallel retries of one exit: 1 answer and 9 duplicates; a second successful entry written straight into the table is refused by the index; logs cannot be changed or deleted; passes survive a key rotation; scans work with Redis stopped; no pass token or scanner key in the logs |
| Overstay (spec 8.10) | the spec's examples (10:00 free, 10:01 one block, 25:00 one, 25:01 two), one microsecond past the grace period is a block, and (Hypothesis) leaving later never costs less and leaving within the grace period costs nothing, whatever the policy |
| Late fees (spec 18 item 6) | leaving on time opens no fee; a late exit opens one fee that the worker charges (ledger split by the booking's snapshot, driver notified); duplicate exits and replayed events (two threads at once) make one fee; a failed charge leaves the booking `COMPLETED` and the exit logged; retried after 30 min, 1 h, 2 h, 4 h and succeeding later; after five failures it waits for an admin; a provider outage counts as a failed attempt; a charge cut short by a dead worker is asked again with the same key; admin waive (with reason, audited, idempotent) and retry; a fee being charged cannot be waived or retried; a policy change does not touch an existing booking |
| Notifications (NOTIF-R1) | each event and job creates its rows once (dedupe key, replayed events); email for key events only, SMS for phone-only accounts, in-app only for closed accounts; sent once; failures back off 30, 60, 120, 240 s then `FAILED`; a dead worker's send retried, then given up; no address fails at once; push only logs; "starting soon" 30 minutes ahead and overstay after each booking's own grace period, once each; users list and mark only their own; no address or text in the logs |
| Concurrency (spec 10) | see below: no double booking in any run |
| Payments | signed webhooks only (bad signature 401); each event applied once; out-of-order and wrong-amount events recorded and ignored; failed payments free the space; late payments revive or are refunded; recovery through the outbox and the reconcile job; refunds by policy, by admin (audited, idempotent), retried and failed after 5 attempts, re-claimed after a dead worker's lease |
| Payment races | the same webhook delivered 20 times at once: applied once; 10 parallel admin refunds of 30% each: 3 succeed, 7 refused with `409 REFUND_EXCEEDS_CAPTURED` |
| Ledger | Hypothesis properties: every capture, refund sequence and penalty balances, and refunds in any parts give back exactly the commission and host share taken; against the database too, with random refund sequences; UPDATE and DELETE refused |
| Bookings | quotes equal the booked amount; every booking type's billing and limits; month ends; refunds at each cancellation boundary; price and policy snapshots; idempotent retries; capacity and hours changes refused over existing bookings; search with a time window agrees with booking on random data |
| Geo search | radius and box contents checked point by point; distances against known Mumbai landmarks; every filter, both sorts, paging; live-listing rules for every host and listing state; the spatial indexes used (`EXPLAIN`) |
| Search cache | cached and uncached searches agree on 250 listings and 40 random searches; listing changes invalidate; works with Redis stopped or failing |
| Redis features (spec 13, D76) | the spot lock makes same-spot bookings take turns and a booking that waits too long goes ahead (the constraint decides); the entry lock around live passes; revoked and used passes refused from Redis with the same answer and the same entry log as from the database, and a cached pass shown at another parking still reads as not found; idempotent retries answered from Redis with the first answer, a changed body refused there, nothing copied before the commit, after a rollback or for a provisional answer; hot zones counted per area and window and listed for admins |
| Redis degradation (spec 18 item 10) | one flow (search, booking with a retry and a reused key, a competing booking, entry and exit scans, a revoked pass, `/readyz`, hot zones) gives the same answers with Redis working, switched off, unreachable, dying at each of 5 steps and wiped at each of 9; 30 parallel bookings for a 2-space listing without Redis: exactly 2 created; rate limits hold without Redis and start afresh after a wipe; everything returns when Redis does |
| Observability (spec 16.4, D77) | booking and overstay counters count committed changes only; Redis commands timed and `parkease_redis_up` refreshed at each scrape and worker sample; database statements timed by kind; outbox lag and per-topic handling time; job durations; the worker serves its own `/metrics` under the API's token rule and keeps running if its port is taken; an API request's id reaches the worker's log lines for its events. Prometheus 3.16 scraped both processes on the running stack |
| Load test (spec 16.1, D79) | 50 users for 180 s: 13,240 requests, 0 errors; p95 search 28.5 ms, standard API 22.6 ms, scans 27.8 ms (targets 500, 300, 300 ms); see below |
| Permission matrix (spec 3.2) | all 32 cells tested |
| State machines | every booking transition (all 49 status pairs, checked against the spec's table), host verification (18 pairs) and listing moderation (12 pairs) tested |
| Lint, format, mypy strict (`app/` and the scripts), import contracts (3), `alembic check` | all pass |
| Seed (Gate 3, activity Gate 9c) | 10,000 listings (about 9,550 live) in under 2 s; a second run adds nothing. With the activity (D84): about 50 drivers and four weeks replayed through the services in about 11 s on the development stack, bookings in every status, with their payments, ledger entries, passes, scans, late fees, refunds, reviews, three disputes, a review report, weekly payouts and risk flags; no email or text sent; a second run adds nothing |
| Pages | search and listing pages checked in the in-app browser at 1280 px and 360 px: no horizontal scroll, no console errors (so nothing blocked by the CSP), keyboard reachable with visible focus (Gate 3); Gate 4: the booking panel (live quotes, free-period suggestions, validation messages, monthly bookings) and the search time window at 1280 px and 360 px with no horizontal scroll and no console errors; the panel's fields keyboard reachable with a visible focus outline. Gate 5: signed out, "Reserve and pay" led to log in, then a new account, then back to the listing with the same choices; checkout paid (booking confirmed through the webhook) and a simulated failure (space released); log out; a wrong password; form errors; at 1280 px and 360 px with no horizontal scroll; focus order skip link, header, back link, Pay, Simulate, footer, each with a visible outline. Gate 6: after paying, checkout showed the pass, and its QR image decoded (jsQR and the browser's BarcodeDetector) to exactly the pass token; My bookings listed both bookings and opened and closed the pass dialog by keyboard, focus returning to its button; at 360 px the header fits with the bookings icon. The scanner (1280, 375 and 360 px): a wrong key refused; the camera loop with a test video stream, through BarcodeDetector and through jsQR, granted an entry and did not resend a pass held in view; pasted passes (garbage, forged, entry, exit, a second exit: "already left"); override shown to a driver as "Log in as host", then done as the host with a reason; a revoked key returned the scanner to sign-in; the only console error was the deliberate wrong key's 401. Gate 7 (a driver with seven late exits: fees charged, one failed with a retry time, one waived): the bell's count on every page; the Notifications page newest first with unread rows marked, opening one marks it read and follows its link, "Mark all as read" clears the list and the bell, and Back shows the current state (a stale cached answer was found here and fixed, D65); My bookings shows each fee as charged, still due with the next attempt's time, or waived; at 1280 px and 360 px with no horizontal scroll (the header's Log out pill wrapped at 360 px and was fixed); the console showed two 401 answers from earlier page loads and no other errors. Gate 8a (a driver with five bookings at one listing, its host, payouts and a resolved problem report): My bookings at 1280 px offers "Rate your stay" and "Report a problem" where they apply; both forms refuse empty input, send, redraw the card with its note ("You rated this stay 5 out of 5", the report's state) and move the focus to it; Escape and Cancel close them. The listing page shows the rating, the star bars and the reviews. The host's earnings page shows figures that add up (₹600 paid, −₹58 fee, −₹20 refund, ₹522 earned; ₹270 on hold; ₹162 paid out), reloads when the period changes, and tells a driver "This page is for hosts". All three at 1280 px and 360 px with no horizontal scroll (the earnings table's phone cards ran a booking's title, dates and status together; fixed). Console: 401 answers from earlier page loads and the driver's expected 403 only. Gate 9c (spec 15.7), scripted in Chrome against the seeded development stack: all 41 pages (public, driver, host, admin, scanner) at 360 px with no horizontal scroll; every visible link, button and field reached by Tab (the FAQ with its answers open); no failed request or console error; the same pages loaded with Redis stopped (`/readyz` degraded) with the same result. The reset page's "needs the link" message is expected without a token. `docs/DEMO.md` followed end to end in the in-app browser: booking and payment, cancel with the refund shown, a late exit charged ₹150, a refused late-fee charge leaving the exit in place, and the host and admin views |
| `make up` + `make seed` + `make demo` + `make check` from a clean copy (fresh virtualenv and volumes) | pass. Latest (D89, 11 December 2026): the files to be committed, exported to a new folder with no `.env` and no virtualenv. `make up` ran `make env` (four secrets generated, `.env` mode 600; a second `make env` and `make up` changed nothing), then `make seed` (10,000 listings, 237 bookings, 91 reviews, three disputes, four risk flags, 33 payouts) and `make demo`. Under the new secrets, sign-in, the host and admin pages that decrypt bank details, a payment confirmed by signed webhook and a signed QR pass all worked; no secret, traceback or 5xx answer in the logs. The full `make check` (1,166 passed) ran on the same files in the main checkout. Gate 9c: the files to be committed, exported to a new folder with `.env` copied from `.env.example`, started with fresh volumes (migrated to 0014 on start). `make seed` made 10,000 listings (9,556 live) and replayed the activity in about 12 s: 237 bookings in every status, 90 reviews, three disputes (open, under review, resolved), one reported review, 33 payouts with this week's run recorded, and flags from all four seeded risk rules; 12 bookings were refused for want of a space and listed. No notification or email was made, and the restarted worker paid nothing again. `make demo` set the typed password (the demo driver then signed in) and parked the car 40 minutes past its booking. No traceback, 5xx answer, email address, token, password or key in the API, worker or seed output. The copy's fresh virtualenv ran `make check`: 1,094 passed. (Gate 8b: the load test against a clean copy, 0 errors, p95 search 30.2 ms; it found D80.) The API ran on port 8001: 8000 is taken by another project on this Mac |
| CI | workflow written; not yet run on GitHub (no remote) |

**Lighthouse** (spec 15.7; Lighthouse 13.8.0 in Chrome, its default mobile emulation, against
the development stack with seed data; signed-in pages audited after logging in through the
page; D87):

| Pages | Accessibility | Performance | Best practices | SEO |
|---|---|---|---|---|
| Landing | 100 | 99 | 100 | 100 |
| Search | 100 | 80 | 96 | 100 |
| Listing | 100 | 87 | 100 | 100 |
| Checkout (signed in) | 100 | 86 | 100 | 60 |
| Log in, register, forgot, reset | 100 | 100 | 100 | 60–100 |
| Footer pages (6) | 100 | 95–100 | 100 | 100 |
| My bookings, notifications, account, verify phone | 100 | 100 | 100 | 60 |
| Host pages (9) | 100 | 99–100 | 100 | 60–63 |
| Admin console (13) | 100 | 98–99 | 100 | 60 |
| Gate scanner | 100 | 99 | 100 | 60 |

SEO 60 is the "not crawlable" audit: signed-in pages, the reset page and the scanner carry
`noindex` on purpose. Search's best-practices 96 is OpenStreetMap's 256 px tiles on a
high-density screen.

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
wide margin. With 8 clients the time is mostly queueing in the single development worker.

**Load test** (Gate 8b, spec 16.1; `make loadtest`, `scripts/load_test.py`, D79). 50 virtual
users for 180 s, each choosing 70% search, 20% listing detail, 10% booking + payment + entry
scan, with 0.5-1.5 s between tasks; 10,000 seeded listings. Same MacBook (Apple M4, 10 cores,
16 GB); the stack in Colima with 4 CPUs and 4 GB, one uvicorn process with `--reload`, one
worker; the load generator on the same Mac; the search rate limit raised for the run.
13,240 requests in 181 s (73 per second), **0 errors**; 878 bookings paid and scanned in.

| Group | Requests | p50 | p95 | p99 | Target (p95) |
|---|---|---|---|---|---|
| Search (nearby repeated and new, map area) | 6,207 | 13.2 ms | 28.5 ms | 56.1 ms | < 500 ms, met |
| Standard API (listing, booking, payment intent, booking status, pass) | 5,277 | 6.7 ms | 22.6 ms | 37.9 ms | < 300 ms, met |
| Entry scan | 878 | 9.8 ms | 27.8 ms | 41.8 ms | < 300 ms, met |

The mock gateway's "pay" (878, p95 25.0 ms) stands in for the provider and is left out of
"standard API". Prometheus over the run: database statements p95 2.4 ms, Redis commands p95
0.9 ms, the outbox's oldest due event never waited more than 2 s, 55% of nearby searches
answered from the cache, every booking and scan got its Redis lock at once. The worker logged
378 `risk.flagged` warnings, expected: each test driver books many times an hour. The first
run found a real fault: 28 of 870 `booking.created` events failed once in the risk module
before their retry succeeded, because the risk flag upsert could not match its partial index
once PostgreSQL planned it generically; the dispute and payout upserts had the same flaw. All
three were fixed (D78) and the run above, made after the fix, had no failed event.

## Security notes

- **Secrets** (D89): none in the repository. Each copy gets its own from `make env`; a
  deployment sets its own with `ENV=production`. Every environment refuses to start with a
  secret that is missing, shorter than 32 characters or a placeholder, and the error names
  the setting without showing a value. Production also refuses the fixed test-only values of
  `tests/fixed_secrets.py`. Development values built in until Gate 9c remain in the Git
  history; the app refuses them everywhere.
- **Sign-in:** passwords hashed with Argon2id; 15-minute access tokens; the refresh token only
  in an HttpOnly, SameSite=Lax cookie, rotated on each use, with reuse detection. Refresh,
  reset and scanner keys are stored as SHA-256 hashes. Permissions come from one role matrix.
- **Sensitive data:** bank and identity numbers encrypted with Fernet keys that can be rotated,
  returned only masked; verification documents are never served statically.
- **Signatures:** QR passes and the payment webhooks are HMAC-SHA256 signed and compared in
  constant time; QR keys can be rotated (D54).
- **Requests:** rate limits on sign-in, sign-up, codes, search, uploads and scans; a Content
  Security Policy with no inline scripts; uploads checked by content, size-capped and renamed.
- **Records:** admin and money actions are written to audit logs; logs never hold tokens,
  codes, passwords, QR secrets, bank references or identity documents.

## Known limitations

- Payments use a mock provider only (no real money; see Payments above). The Razorpay
  provider of spec 11.1 is not built. Refunds are settled from the provider's answer to the
  refund call, which suits the mock; a provider that confirms refunds later by webhook would
  need that path (D49).
- Late fees are charged to the driver's saved payment method through the mock provider only
  (see the regulatory note above).
- Push notifications are a stub that only logs, and no notification uses push yet (D62).
  Host notifications other than payouts (new booking, cancellation, verification result,
  listing review) do not link to the host pages yet; opening one only marks it read.
- Email and SMS are sent at least once: if the worker dies between sending and recording,
  the message is sent again when its lease runs out (D61).
- The barrier controller is an interface with a no-op implementation; the guard opens the
  barrier by hand (D58).
- The scanner's camera needs a secure address (https, or localhost on the same machine); on
  plain http from another device, type or paste the pass instead. The camera was checked with
  a test video stream in the in-app browser (Chromium), not with a real phone camera.
- A bad webhook signature is counted in Prometheus but raises no risk flag: there is no user
  to flag (D71).
- Payouts use a mock payout provider only (no real bank transfer).
- Departing from EARN-R1 by the owner's choice, a cancelled booking's kept share and a
  no-show's earnings are paid out (D75). A booking checked in and never checked out still
  holds its earnings until the guard's manual exit completes it.
- Hot-zone counts are approximate (the oldest of the hour's twelve buckets counts whole) and
  live only in Redis: a Redis wipe or restart loses them, and so does a wipe of the rate-limit
  buckets, which then start afresh (D76).
- The load test ran against the development server (one uvicorn process with `--reload`) on
  a laptop, with the load generator on the same machine; it measures the code, not a
  production deployment (D79).
- The access token is kept in the browser's localStorage so tabs share it; the refresh token
  is an HttpOnly cookie (F4).
- In this Colima setup the API's auto-reload did not pick up changed code during Gate 4;
  `docker compose restart api` (and `worker`) does.
- The footer's Terms, Privacy and Contact pages say plainly that this is a demo project
  without legal terms, a privacy policy or a contact address (F10).
- Seeded history is replayed through the services with the clock set back, but audit rows
  take their time from the database, so seeded entries in the audit log show when the seed
  ran (D84). The demo accounts have no password until `make demo` (D85).
- The admin console's tables are for a desk: on a phone they scroll sideways inside their box.
  Its lists page by 50; the host and listing queues have no total count (the API gives none).
- The verification history on the host's page is built from the dates the profile keeps, so
  only the latest outcome shows (D83). "Occupancy now" is a snapshot of checked-in bookings
  over the spaces of live listings (D82).
- A browser that cached the site's files before Gate 9a may keep using them until they expire
  or its cache is cleared (D81).
- Place search and map tiles use OpenStreetMap's public services (Nominatim, tile servers),
  whose usage policies suit development and light use only; production needs a paid or
  self-hosted provider and a contact address in `GEOCODER_USER_AGENT`.
- The seed data is synthetic. About 0.3% of seeded listings sit on small ponds or pools inside
  neighbourhoods (none in the sea, creeks, rivers or lakes; D31).
- Lighthouse ran in Chrome only (desktop Chrome, mobile emulation), and the pages were checked
  in Chromium at 1280 px and 360 px, not in Safari or Firefox. The 360 px, keyboard and
  Redis-stopped checks of Gate 9c were scripts run against the development stack; they are
  not part of the repository or CI.
- The search page's performance score (80) waits on the map and OpenStreetMap's tiles, which
  are served at 256 px also to high-density screens.
- Files are stored on local disk (a Docker volume); there is no object storage or virus scan.
- Reinstating a suspended host or account does not switch their listings back on; the host
  does that.
- Email addresses are never verified: the spec defines phone verification only.
- Behind a reverse proxy, rate limits need the proxy's client-IP header configured, or all
  clients share one limit.
- Development text messages go to Mailpit; there is no real SMS provider.
- The landing page has not been tested in Safari.
- The CI workflow has not run on GitHub yet.

## Licence

MIT: see `LICENSE`. The vendored libraries keep their own licences (`frontend/vendor/README.md`).
