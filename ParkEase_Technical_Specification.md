# ParkEase — Technical Specification & Build Guide

**Product:** ParkEase — geo-native parking marketplace and physical access-control platform
**Document type:** Product & functional requirements + technical design (build-ready for Claude Code)
**Version:** 1.0
**Stack:** Python 3.12 / FastAPI / PostgreSQL + PostGIS / Redis / vanilla HTML-CSS-JavaScript

---

## 0. How to use this document (instructions for Claude Code)

1. **Read the whole document before writing code.** Every requirement has an ID (for example `BOOK-R7`). Keep `docs/TRACEABILITY.md` mapping each ID to the code that implements it and the test that proves it.
2. **Build gate by gate** (Section 20). Do not start a gate until the previous gate's tests pass. After each gate: run lint and the full test suite, update the README and `CLAUDE.md` checklist, and commit with the message `gate-N: <summary>`.
3. **Create `CLAUDE.md`** at the repository root on day one. It must contain: how to run, test, lint and migrate; the module-boundary rules (Section 6.2); the gate checklist with status.
4. **When the document is ambiguous**, use the default in Section 2.3. If the question is not covered there, pick the simplest option that satisfies the Product Principles (Section 19) and record it in `docs/DECISIONS.md` (decision, alternatives, reason). Do not stop to ask unless you are blocked by something only the owner can provide.
5. **Do not invent scope.** Do not implement anything in Section 2.2 ("Outside the MVP"). The optional AI track (Section 17) starts only after Gate 9 passes.
6. **No secrets in the repository.** Provide `.env.example` only. Never log tokens, OTP codes, passwords, QR secrets, bank references, or identity documents.
7. **MUST / SHOULD / MAY** are used as in RFC 2119.
8. **Design reference:** the owner will place the reference image at `docs/design/reference.jpg`. Use it for layout, typography and colour only. Do **not** copy any third-party brand name, logo, or copy. The product name everywhere is **ParkEase**.
9. **Honest reporting.** Never mark a gate done if a test is skipped, mocked away, or failing. If something cannot be completed, say so in the README "Known limitations" section.

---

## 1. Product overview

### 1.1 Vision

ParkEase is a geo-native parking marketplace that connects parking space owners (**Hosts**) with drivers looking for parking. Unlike conventional parking discovery applications, ParkEase provides an **enforcement-grade parking experience** where discovery, booking, payment, and physical access are connected through a single platform. Hosts monetize underutilized parking spaces; drivers get guaranteed availability and controlled physical access.

### 1.2 Core proposition

- Discover parking spaces through an interactive map.
- Book parking for a defined time period.
- Complete mandatory online payment.
- Gain access through a secure QR-based entry system.
- Automatically calculate and collect overstay penalties.
- Give hosts control over inventory, pricing, and availability.

### 1.3 Positioning

ParkEase is not simply a parking discovery application. It is a **geo-commerce and physical access control platform**. The long-term vision is to make physical spaces programmable, bookable, monetizable, and accessible through APIs.

Potential future categories: parking spaces, storage facilities, EV charging spaces, loading bays, commercial docking spaces, fleet parking facilities. (The data model and module boundaries MUST NOT hard-code "parking" where a generic "space" would cost nothing extra, but only parking is built.)

---

## 2. Scope, journey, and defaults

### 2.1 The one journey the MVP must prove

**Discover → Book → Pay → Enter → Park → Exit → Settle.**

### 2.2 Outside the MVP (do not build in Gates 0–9)

Automated physical gates · ANPR · AI-powered pricing · fleet and corporate parking · multi-city operational dashboards · advanced machine-learning fraud detection · third-party infrastructure APIs · automated smart-city integrations.

(Extension points for gates, vehicle matching and hardware APIs are defined as interfaces only. Optional, clearly-labelled AI prototypes live in Section 17 and start only after Gate 9.)

### 2.3 Assumptions and defaults (the source requirements left these open)

All values below are configurable through `platform_config` or environment variables unless marked fixed. Record any change in `docs/DECISIONS.md`.

| Topic | Default |
|---|---|
| Currency / money | INR, stored as integer **paise** everywhere. Never use floats for money. |
| Time | All timestamps stored as UTC `timestamptz`. The UI displays Asia/Kolkata. Server clock is the only clock used for access and penalty decisions. |
| Reservation hold (TTL) | 10 minutes from booking creation (`reservation_ttl_minutes`). |
| Booking types | HOURLY (1–24 h, billed per started hour), DAILY (1–30 days, billed per started 24 h), MONTHLY (1–12 calendar months). Minimum duration 1 hour. |
| Vehicle types | `BIKE`, `CAR`, `SUV`, `VAN`. |
| Entry window | Entry allowed from 15 minutes before `start_time` until `end_time`. |
| Exit allowance | The QR stays valid for **exit** until `end_time + 24 h` so an overstaying driver can always leave (and be charged). |
| Commission | 10% (`commission_bps = 1000`), configurable per host through `hosts.commission_bps` with platform default. |
| Cancellation policy | Free cancellation (100% refund) if cancelled ≥ 2 h before `start_time`; 50% refund if < 2 h before start; no refund after start. Snapshotted into each booking. |
| Overstay policy | Grace 10 min · block 15 min · ₹50 (5000 paise) per block. Snapshotted into each booking. |
| Penalty revenue split | 80% host / 20% platform (`penalty_host_share_bps = 8000`). |
| Minimum payout | ₹100 (`min_payout_paise = 10000`). A booking's earnings become payable only after the booking is `COMPLETED` and has no open dispute. |
| Passwords | Minimum 10 characters, hashed with Argon2id. |
| OTP | 6 digits, 5-minute expiry, max 5 attempts, hashed at rest. SMS goes through a provider interface; the dev provider writes to the log. |
| JWT | Access token 15 minutes, refresh token 7 days (rotating, stored hashed). |
| Search | Default radius 1,000 m, maximum 20,000 m; default page size 20, maximum 100. |
| Uploads | Images: JPEG/PNG/WebP, ≤ 5 MB each, ≤ 8 per listing. Verification documents: JPEG/PNG/PDF, ≤ 8 MB, stored privately (never served statically). |
| Cache TTLs | Nearby search 60 s (configurable 30–120 s). |

---

## 3. User roles and permissions

Roles: `DRIVER`, `HOST`, `ADMIN`. A user may hold several roles (a user can be both Driver and Host). A **scanner device** is a separate machine credential tied to a gate (Section 12.4), not a user role.

### 3.1 Responsibilities

**Driver** — search for available parking · compare options · make bookings · complete payments · access parking through QR verification · manage bookings and payments · submit reviews.

**Host** — register and verify identity · create parking listings · configure pricing · manage availability · define parking features · monitor bookings and earnings · manage access arrangements (gates and scanner devices).

**Platform Administrator** — verify hosts and listings · manage users and disputes · monitor transactions · investigate suspicious activity · manage platform configuration · suspend listings or accounts.

### 3.2 Permission matrix (enforce in a single dependency layer; test every cell)

| Capability | Anonymous | DRIVER | HOST | ADMIN |
|---|---|---|---|---|
| Search / view active verified listings and ratings | ✔ | ✔ | ✔ | ✔ |
| Register, log in | ✔ | ✔ | ✔ | ✔ |
| Create bookings, pay, view own bookings, review own completed bookings | ✘ | ✔ | ✔ (as driver) | ✔ |
| Become host, manage own host profile and verification | ✘ | ✔ (becomes HOST) | ✔ | ✔ |
| Create/edit own listings, availability, gates, scanner devices | ✘ | ✘ | ✔ (verified) | ✔ |
| View bookings/earnings/payouts of own listings | ✘ | ✘ | ✔ | ✔ |
| Manual access override on own gates | ✘ | ✘ | ✔ | ✔ |
| Verify hosts/listings, suspend users, refunds, disputes, risk review, config, audit logs | ✘ | ✘ | ✘ | ✔ |

---

## 4. Technology stack

The owner works in Python, so the stack is Python-first. Use the **latest stable releases available at build time**, pin them in `requirements.txt` / `pyproject.toml`, and record the versions in the README.

| Component | Technology |
|---|---|
| Language | Python 3.12 |
| Web framework | **FastAPI** + Uvicorn |
| Validation / settings | Pydantic v2, pydantic-settings |
| Database | **PostgreSQL 16 + PostGIS** (`postgis/postgis` image) with `btree_gist` |
| ORM / migrations | SQLAlchemy 2.0 (**synchronous**, `psycopg` v3) + GeoAlchemy2 + **Alembic** |
| Cache / locks / rate limit | **Redis 7** (`redis-py`) — optional at runtime, never the source of truth |
| Authentication | PyJWT (HS256), argon2-cffi, role-based dependencies |
| Field encryption | `cryptography` (Fernet) for bank references and identity numbers |
| QR | stdlib `hmac`/`hashlib`/`secrets` + `segno` (or `qrcode`) for rendering |
| Background work | A separate **worker process** (`python -m app.worker`): outbox dispatcher, reservation expiry, retries, scheduled jobs. Uses `SELECT … FOR UPDATE SKIP LOCKED`. |
| Messaging (later phase) | Outbox pattern now; a Kafka adapter behind the same `EventBus` interface later |
| Payments | `PaymentProvider` interface · `MockProvider` (default) · optional `RazorpayProvider` in test mode (verify against Razorpay's current docs before implementing) |
| Notifications | Channel interfaces: IN_APP (DB), EMAIL (SMTP → MailHog in dev), SMS (log provider), PUSH (stub provider) |
| API documentation | OpenAPI / Swagger UI (FastAPI) at `/docs`, plus `docs/API.md` generated from the schema |
| Logging | `structlog` JSON logs with `request_id` |
| Metrics | `prometheus-client` at `/metrics` |
| Rate limiting | Redis token bucket with an in-process fallback |
| Frontend | **HTML + CSS + vanilla JavaScript (ES modules), no build step.** Leaflet + OpenStreetMap tiles, Leaflet.markercluster, vendored locally. |
| Testing | pytest, pytest-cov, httpx, Hypothesis, `locust` (load) |
| Quality | ruff (lint + format), mypy (strict on `app/`) |
| Containers / CI | Docker, docker-compose, GitHub Actions |
| AI track (optional, Section 17) | scikit-learn, pandas, numpy; provider-agnostic `LLMClient` (OpenAI-compatible endpoints incl. Ollama; Anthropic API); pytest-based evaluation harness |

**Why synchronous SQLAlchemy:** the hard problems here are transactional (inventory, idempotency, state transitions). Synchronous sessions in FastAPI's threadpool keep transaction boundaries and row locks simple to reason about and test. Document this in `docs/DECISIONS.md`.

---

## 5. Repository layout

```
parkease/
├─ CLAUDE.md                     # conventions, commands, gate checklist (create first)
├─ README.md                     # architecture, how to run, results tables, limitations
├─ docker-compose.yml            # db, redis, mailhog, api, worker (+ optional prometheus profile)
├─ Makefile                      # up, down, migrate, seed, test, lint, eval, load-test
├─ pyproject.toml  requirements*.txt  .env.example  .github/workflows/ci.yml
├─ alembic/                      # migrations (versions/…)
├─ app/
│  ├─ main.py                    # FastAPI app factory, middleware, static mount
│  ├─ worker.py                  # worker entrypoint
│  ├─ core/                      # config, db, security, errors, logging, redis, clock, ids, audit, outbox, idempotency, metrics
│  ├─ modules/
│  │  ├─ identity/     (router.py service.py models.py schemas.py)
│  │  ├─ host/
│  │  ├─ listing/
│  │  ├─ geo/
│  │  ├─ availability/
│  │  ├─ booking/
│  │  ├─ payment/       (providers/ mock.py razorpay.py base.py)
│  │  ├─ access/        (qr.py scan service, gates, scanner devices, entry logs)
│  │  ├─ penalty/
│  │  ├─ review/
│  │  ├─ earnings/
│  │  ├─ notification/  (channels/ templates/)
│  │  ├─ risk/
│  │  └─ admin/
│  └─ ai/                        # optional track (Section 17)
├─ frontend/
│  ├─ index.html search.html listing.html checkout.html bookings.html login.html register.html …
│  ├─ host/  admin/  scanner/
│  ├─ css/   tokens.css base.css components.css pages/*.css
│  ├─ js/    api.js auth.js ui.js map.js format.js layout.js pages/*.js
│  ├─ assets/ img/ fonts/ icons/
│  └─ vendor/ leaflet/ markercluster/ qr-scanner/
├─ scripts/                      # seed.py, synth_fraud.py, simulate_bookings.py, load tests
├─ evals/                        # AI-track evaluation sets and reports
├─ tests/                        # unit/ integration/ concurrency/ e2e/
└─ docs/                         # DECISIONS.md TRACEABILITY.md API.md ARCHITECTURE.md design/reference.jpg
```

---

## 6. Architecture

### 6.1 Modular monolith

The MVP is a **modular monolith**: one deployable API process plus one worker process, strong domain boundaries, and no microservices. This is a deliberate decision to reduce infrastructure complexity while preserving clear boundaries so modules can be extracted later.

Logical modules: Identity · Host · Listing · Geo · Availability · Booking · Payment · Access Control · Notification · Administration (plus Penalty, Review, Earnings, Risk as sub-domains with their own services).

### 6.2 Boundary rules (enforce with an import-linter test)

1. **Single ownership of business state.** Each table is owned by exactly one module. **Only the Booking module may change booking lifecycle state.** Only the Payment module writes `payments`, `payment_events`, `ledger_entries`. Only Access writes `entry_logs`, `qr_credentials`.
2. **No direct database access across domain boundaries.** A module may not import another module's `models.py` or run queries against its tables. Cross-module calls go through the other module's `service.py` public functions (explicit service interfaces) or through domain events.
3. Routers contain no business logic; services contain no HTTP concepts.
4. External providers (payment, SMS, email, push, LLM, geocoding) are behind interfaces in `core` or the owning module so they can be swapped and faked in tests.

### 6.3 Architectural principles

Clear domain boundaries · single ownership of business state · explicit service interfaces · idempotent operations · event-driven integration where appropriate (outbox) · centralized authentication and authorization · consistent error handling · structured logging · observable business transactions · external provider abstraction.

### 6.4 Cross-cutting design

- **Transactions:** one DB transaction per business operation. State change + audit/history row + outbox event are committed atomically.
- **Outbox:** `outbox_events` rows are written in the same transaction as the state change. The worker polls with `FOR UPDATE SKIP LOCKED`, dispatches to handlers, and retries with exponential backoff. Handlers MUST be idempotent. The `EventBus` interface leaves room for a Kafka adapter.
- **Idempotency:** HTTP mutating endpoints that create money or inventory effects accept an `Idempotency-Key` header, stored in `idempotency_keys` (and fast-pathed through Redis when available). Payment webhooks dedupe on `(provider, provider_event_id)`.
- **Errors:** one error envelope (Section 14.2) and a central exception handler. Never leak stack traces.
- **Request IDs:** middleware sets `X-Request-ID`, binds it to the log context, and writes it to audit logs and `entry_logs.request_id` where relevant.
- **Clock:** all code reads time through `core.clock.now()` so tests can freeze and advance time.
- **Configuration:** `pydantic-settings` from environment; runtime-tunable business policy in `platform_config`, cached briefly.
- **Audit:** every administrative operation, and every operation affecting financial records, bookings, or access, writes an `audit_logs` row (actor, action, entity, before/after, request_id, IP).

---

## 7. Data model (PostgreSQL + PostGIS)

Implement with SQLAlchemy models and Alembic migrations that produce exactly this schema. Conventions: UUID primary keys (`gen_random_uuid()`), `created_at`/`updated_at` as `timestamptz` (updated via trigger or ORM hook), money in integer paise, enumerations stored as `text` with `CHECK` constraints (Alembic-friendly).

### 7.1 Enumerations

| Name | Values |
|---|---|
| `role` | DRIVER, HOST, ADMIN |
| `user_status` | ACTIVE, SUSPENDED, DEACTIVATED |
| `verification_status` | NOT_SUBMITTED, PENDING, UNDER_REVIEW, VERIFIED, REJECTED, SUSPENDED |
| `parking_type` | OPEN, COVERED, UNDERGROUND |
| `parking_feature` | CCTV, SECURITY, EV_CHARGING, LIGHTING, GUARD, COVERED, GATED_ACCESS |
| `vehicle_type` | BIKE, CAR, SUV, VAN |
| `booking_type` | HOURLY, DAILY, MONTHLY |
| `booking_status` | PENDING, CONFIRMED, CHECKED_IN, COMPLETED, CANCELLED, EXPIRED, FAILED |
| `payment_status` | CREATED, PENDING, AUTHORIZED, CAPTURED, FAILED, REFUNDED, PARTIALLY_REFUNDED |
| `payment_type` | BOOKING, PENALTY, REFUND |
| `scan_action` | ENTRY, EXIT, OVERRIDE_ENTRY, OVERRIDE_EXIT |
| `scan_failure_reason` | INVALID_SIGNATURE, EXPIRED_QR, BOOKING_NOT_CONFIRMED, ALREADY_CHECKED_IN, NOT_CHECKED_IN, BOOKING_NOT_FOUND, QR_REVOKED, INVALID_ACCESS_WINDOW, DUPLICATE_REQUEST |
| `qr_status` | ACTIVE, REVOKED |
| `notification_channel` | EMAIL, SMS, PUSH, IN_APP |
| `notification_status` | QUEUED, SENT, FAILED, READ |
| `payout_status` | PENDING, PROCESSING, COMPLETED, FAILED |
| `dispute_status` | OPEN, UNDER_REVIEW, RESOLVED, REJECTED |
| `risk_status` | OPEN, REVIEWED, DISMISSED, ACTIONED |

### 7.2 Schema

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- ---------- Identity ----------
CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  email text UNIQUE,                             -- stored lowercased; at least one of email/phone required
  phone text UNIQUE,                               -- E.164
  password_hash text NOT NULL,
  status text NOT NULL DEFAULT 'ACTIVE',           -- user_status
  verification_status text NOT NULL DEFAULT 'NOT_SUBMITTED',  -- contact verification (phone OTP / email)
  phone_verified_at timestamptz,
  email_verified_at timestamptz,
  suspended_reason text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (email IS NOT NULL OR phone IS NOT NULL)
);
CREATE TABLE user_roles (user_id uuid REFERENCES users(id), role text NOT NULL, PRIMARY KEY (user_id, role));
CREATE TABLE otp_codes (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid REFERENCES users(id), phone text NOT NULL,
  code_hash text NOT NULL, expires_at timestamptz NOT NULL, attempts int NOT NULL DEFAULT 0, consumed_at timestamptz, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE refresh_tokens (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users(id),
  token_hash text NOT NULL UNIQUE, expires_at timestamptz NOT NULL, revoked_at timestamptz, replaced_by uuid, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE password_reset_tokens (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users(id),
  token_hash text NOT NULL UNIQUE, expires_at timestamptz NOT NULL, used_at timestamptz, created_at timestamptz NOT NULL DEFAULT now());

-- ---------- Hosts ----------
CREATE TABLE hosts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL UNIQUE REFERENCES users(id),
  verification_status text NOT NULL DEFAULT 'NOT_SUBMITTED',
  bank_account_reference_enc bytea,                -- Fernet-encrypted; never returned in full by the API
  identity_number_enc bytea,                       -- Fernet-encrypted
  ownership_declaration boolean NOT NULL DEFAULT false,
  ownership_declaration_text text,
  commission_bps int,                              -- NULL = platform default
  rejection_reason text,
  verified_at timestamptz, verified_by uuid REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE host_documents (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), host_id uuid NOT NULL REFERENCES hosts(id),
  doc_type text NOT NULL,                          -- IDENTITY | OWNERSHIP | OTHER
  storage_path text NOT NULL, content_type text NOT NULL, size_bytes int NOT NULL, uploaded_at timestamptz NOT NULL DEFAULT now());

-- ---------- Listings ----------
CREATE TABLE parking_spots (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  host_id uuid NOT NULL REFERENCES hosts(id),
  title text NOT NULL, description text,
  location geography(Point,4326) NOT NULL,         -- (longitude, latitude)
  place_ref text,                                  -- external place reference (optional)
  formatted_address text, address_components jsonb,
  price_hourly_paise int, price_daily_paise int, price_monthly_paise int,   -- at least one required
  currency text NOT NULL DEFAULT 'INR',
  parking_type text NOT NULL,
  supported_vehicle_types text[] NOT NULL,
  features text[] NOT NULL DEFAULT '{}',
  capacity int NOT NULL CHECK (capacity >= 1),
  is_active boolean NOT NULL DEFAULT false,
  verification_status text NOT NULL DEFAULT 'PENDING',
  rating_avg numeric(3,2) NOT NULL DEFAULT 0, rating_count int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (price_hourly_paise IS NOT NULL OR price_daily_paise IS NOT NULL OR price_monthly_paise IS NOT NULL)
);
CREATE INDEX parking_spots_location_gix ON parking_spots USING gist (location);                 -- radius search
CREATE INDEX parking_spots_location_geom_gix ON parking_spots USING gist ((location::geometry)); -- bounding-box search
CREATE INDEX parking_spots_active_idx ON parking_spots (is_active, verification_status);
CREATE TABLE parking_spot_images (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), spot_id uuid NOT NULL REFERENCES parking_spots(id) ON DELETE CASCADE,
  storage_path text NOT NULL, position int NOT NULL DEFAULT 0, created_at timestamptz NOT NULL DEFAULT now());

-- ---------- Availability ----------
CREATE TABLE availability_rules (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), spot_id uuid NOT NULL REFERENCES parking_spots(id) ON DELETE CASCADE,
  day_of_week smallint NOT NULL CHECK (day_of_week BETWEEN 0 AND 6),   -- 0 = Monday
  start_time time NOT NULL, end_time time NOT NULL,                     -- local time in `timezone`; 00:00–24:00 allowed for all-day
  timezone text NOT NULL DEFAULT 'Asia/Kolkata');
CREATE TABLE availability_blocks (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), spot_id uuid NOT NULL REFERENCES parking_spots(id) ON DELETE CASCADE,
  period tstzrange NOT NULL, reason text, created_at timestamptz NOT NULL DEFAULT now());
-- If a spot has NO availability_rules rows it is available 24x7 (default).

-- ---------- Gates / scanners ----------
CREATE TABLE gates (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), spot_id uuid NOT NULL REFERENCES parking_spots(id), name text NOT NULL,
  is_active boolean NOT NULL DEFAULT true, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE scanner_devices (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), gate_id uuid NOT NULL REFERENCES gates(id), name text NOT NULL,
  api_key_hash text NOT NULL UNIQUE, is_active boolean NOT NULL DEFAULT true, last_seen_at timestamptz, created_at timestamptz NOT NULL DEFAULT now());

-- ---------- Bookings ----------
CREATE TABLE bookings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id),
  spot_id uuid NOT NULL REFERENCES parking_spots(id),
  slot_index int NOT NULL CHECK (slot_index >= 1),                   -- inventory is managed per capacity slot
  booking_type text NOT NULL,
  start_time timestamptz NOT NULL, end_time timestamptz NOT NULL,
  status text NOT NULL DEFAULT 'PENDING',
  vehicle_type text NOT NULL,
  amount_paise int NOT NULL,                                          -- price at booking time
  pricing_snapshot jsonb NOT NULL,                                    -- rates, computation, cancellation policy, overstay policy, commission
  payment_intent_id uuid,                                             -- FK to payments added after table creation
  qr_credential_id uuid,                                              -- FK to qr_credentials
  reserved_until timestamptz,                                         -- hold expiry while PENDING
  checked_in_at timestamptz, checked_out_at timestamptz,
  late_minutes numeric(10,2) NOT NULL DEFAULT 0, late_fee_paise int NOT NULL DEFAULT 0,
  cancel_reason text, cancelled_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (end_time > start_time)
);
-- THE double-booking guard: no two inventory-holding bookings may overlap on the same slot.
ALTER TABLE bookings ADD CONSTRAINT bookings_no_overlap
  EXCLUDE USING gist (spot_id WITH =, slot_index WITH =, tstzrange(start_time, end_time, '[)') WITH &&)
  WHERE (status IN ('PENDING','CONFIRMED','CHECKED_IN'));
CREATE INDEX bookings_user_idx ON bookings (user_id, created_at DESC);
CREATE INDEX bookings_spot_time_idx ON bookings USING gist (spot_id, tstzrange(start_time, end_time, '[)'));
CREATE INDEX bookings_pending_expiry_idx ON bookings (reserved_until) WHERE status = 'PENDING';
CREATE TABLE booking_status_history (id bigserial PRIMARY KEY, booking_id uuid NOT NULL REFERENCES bookings(id),
  from_status text, to_status text NOT NULL, actor text NOT NULL, reason text, request_id text, created_at timestamptz NOT NULL DEFAULT now());

-- ---------- Payments & ledger ----------
CREATE TABLE payments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  booking_id uuid NOT NULL REFERENCES bookings(id), user_id uuid NOT NULL REFERENCES users(id),
  amount_paise int NOT NULL CHECK (amount_paise > 0), currency text NOT NULL DEFAULT 'INR',
  payment_type text NOT NULL,                                         -- BOOKING | PENALTY | REFUND
  provider text NOT NULL, provider_transaction_id text,
  status text NOT NULL DEFAULT 'CREATED',
  idempotency_key text NOT NULL UNIQUE,
  original_payment_id uuid REFERENCES payments(id),                   -- refunds link to the original transaction
  failure_reason text, next_retry_at timestamptz, retry_count int NOT NULL DEFAULT 0,  -- used for penalty collection retries
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (provider, provider_transaction_id),
  CHECK (payment_type <> 'REFUND' OR original_payment_id IS NOT NULL)
);
ALTER TABLE bookings ADD FOREIGN KEY (payment_intent_id) REFERENCES payments(id);
CREATE TABLE payment_events (                                          -- append-only
  id bigserial PRIMARY KEY, payment_id uuid NOT NULL REFERENCES payments(id), provider text NOT NULL, provider_event_id text NOT NULL,
  event_type text NOT NULL, from_status text, to_status text, raw_payload jsonb, anomaly text, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (provider, provider_event_id));                               -- webhook de-duplication
CREATE TABLE ledger_entries (                                          -- append-only, immutable financial record
  id bigserial PRIMARY KEY, payment_id uuid REFERENCES payments(id), booking_id uuid REFERENCES bookings(id),
  account text NOT NULL,                                               -- PLATFORM_COMMISSION | HOST_PENDING:<host_id> | HOST_AVAILABLE:<host_id> | HOST_PAID:<host_id> | PLATFORM_PENALTY
  entry_type text NOT NULL,                                            -- CAPTURE | COMMISSION | RELEASE | REFUND | PENALTY | PAYOUT | ADJUSTMENT
  amount_paise int NOT NULL, ref text, created_at timestamptz NOT NULL DEFAULT now());

-- ---------- QR & access ----------
CREATE TABLE qr_credentials (id uuid PRIMARY KEY DEFAULT gen_random_uuid(),                -- this id is the Unique Token ID
  booking_id uuid NOT NULL REFERENCES bookings(id), valid_from timestamptz NOT NULL, valid_until timestamptz NOT NULL,
  kid text NOT NULL, status text NOT NULL DEFAULT 'ACTIVE', revoked_at timestamptz, revoke_reason text,
  issued_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE bookings ADD FOREIGN KEY (qr_credential_id) REFERENCES qr_credentials(id);
CREATE TABLE entry_logs (                                              -- append-only; every scan attempt is logged
  id bigserial PRIMARY KEY, booking_id uuid REFERENCES bookings(id), gate_id uuid REFERENCES gates(id), scanner_id uuid REFERENCES scanner_devices(id),
  actor_user_id uuid REFERENCES users(id),                             -- set for manual overrides
  scanned_at timestamptz NOT NULL DEFAULT now(),                       -- server time
  action text NOT NULL, success boolean NOT NULL, reason_if_failed text, token_id uuid,
  request_id text NOT NULL, override_reason text, response jsonb);
CREATE UNIQUE INDEX entry_logs_one_success_per_action ON entry_logs (booking_id, action) WHERE success AND action IN ('ENTRY','EXIT');  -- no duplicate entry/exit events
CREATE INDEX entry_logs_scanner_request_idx ON entry_logs (scanner_id, request_id);

-- ---------- Reviews ----------
CREATE TABLE reviews (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), booking_id uuid NOT NULL UNIQUE REFERENCES bookings(id),   -- one review per completed booking
  spot_id uuid NOT NULL REFERENCES parking_spots(id), user_id uuid NOT NULL REFERENCES users(id),
  rating smallint NOT NULL CHECK (rating BETWEEN 1 AND 5), comment text, status text NOT NULL DEFAULT 'VISIBLE',  -- VISIBLE | HIDDEN
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE review_reports (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), review_id uuid NOT NULL REFERENCES reviews(id), reporter_id uuid NOT NULL REFERENCES users(id),
  reason text NOT NULL, status text NOT NULL DEFAULT 'OPEN', resolved_by uuid REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (review_id, reporter_id));

-- ---------- Payouts ----------
CREATE TABLE payouts (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), host_id uuid NOT NULL REFERENCES hosts(id), period_start timestamptz, period_end timestamptz,
  gross_paise int NOT NULL, commission_paise int NOT NULL, refunds_paise int NOT NULL, penalty_share_paise int NOT NULL, net_paise int NOT NULL,
  status text NOT NULL DEFAULT 'PENDING', provider_reference text, failure_reason text, created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz);
CREATE TABLE payout_items (payout_id uuid NOT NULL REFERENCES payouts(id), booking_id uuid NOT NULL REFERENCES bookings(id), amount_paise int NOT NULL, PRIMARY KEY (payout_id, booking_id));

-- ---------- Notifications, risk, disputes ----------
CREATE TABLE notifications (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users(id), channel text NOT NULL, type text NOT NULL,
  payload jsonb NOT NULL, status text NOT NULL DEFAULT 'QUEUED', attempts int NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text, dedupe_key text UNIQUE, created_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz, read_at timestamptz);
CREATE TABLE risk_flags (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), subject_type text NOT NULL, subject_id uuid NOT NULL, rule_code text NOT NULL,
  score int NOT NULL DEFAULT 0, details jsonb, status text NOT NULL DEFAULT 'OPEN', reviewed_by uuid REFERENCES users(id), review_note text,
  source text NOT NULL DEFAULT 'RULE',                               -- RULE | ML (AI track)
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE disputes (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), booking_id uuid NOT NULL REFERENCES bookings(id), opened_by uuid NOT NULL REFERENCES users(id),
  reason text NOT NULL, status text NOT NULL DEFAULT 'OPEN', resolution text, resolved_by uuid REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(), resolved_at timestamptz);

-- ---------- Platform plumbing ----------
CREATE TABLE audit_logs (id bigserial PRIMARY KEY, actor_id uuid, actor_role text, action text NOT NULL, entity_type text NOT NULL, entity_id text,
  before jsonb, after jsonb, request_id text, ip inet, created_at timestamptz NOT NULL DEFAULT now());           -- append-only
CREATE TABLE outbox_events (id bigserial PRIMARY KEY, topic text NOT NULL, payload jsonb NOT NULL, status text NOT NULL DEFAULT 'PENDING',
  attempts int NOT NULL DEFAULT 0, available_at timestamptz NOT NULL DEFAULT now(), last_error text, created_at timestamptz NOT NULL DEFAULT now(), processed_at timestamptz);
CREATE INDEX outbox_pending_idx ON outbox_events (available_at) WHERE status = 'PENDING';
CREATE TABLE idempotency_keys (key text NOT NULL, scope text NOT NULL, request_hash text NOT NULL, response_code int, response_body jsonb,
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL, PRIMARY KEY (scope, key));
CREATE TABLE platform_config (key text PRIMARY KEY, value jsonb NOT NULL, updated_by uuid REFERENCES users(id), updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE search_events (id bigserial PRIMARY KEY, session_id text, user_id uuid, lat double precision, lng double precision, radius_m int, filters jsonb, results_count int, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE analytics_events (id bigserial PRIMARY KEY, event_type text NOT NULL, user_id uuid, session_id text, payload jsonb, created_at timestamptz NOT NULL DEFAULT now());  -- e.g. BOOKING_CONFLICT

-- ---------- Immutability ----------
CREATE FUNCTION forbid_mutation() RETURNS trigger AS $$ BEGIN RAISE EXCEPTION 'table % is append-only', TG_TABLE_NAME; END; $$ LANGUAGE plpgsql;
-- Attach BEFORE UPDATE OR DELETE ... EXECUTE FUNCTION forbid_mutation() to:
--   ledger_entries, audit_logs, payment_events, booking_status_history, entry_logs
```

### 7.3 `platform_config` keys (seed with defaults)

`penalty_policy` `{grace_minutes:10, block_minutes:15, fee_per_block_paise:5000}` · `commission_bps_default` · `penalty_host_share_bps` · `reservation_ttl_minutes` · `cancellation_policy` `{full_refund_hours_before:2, partial_refund_bps:5000}` · `entry_early_minutes` · `exit_allowance_hours` · `nearby_cache_ttl_seconds` · `min_payout_paise` · `risk_rules` (thresholds, Section 8.14) · `qr_active_kid`.

### 7.4 Inventory model (important)

A listing with `capacity = N` has slots `1..N`. Every active booking is assigned a `slot_index`. The exclusion constraint guarantees **no two inventory-holding bookings overlap on the same slot**, whatever the capacity. Inventory is therefore managed at the capacity level, and double-booking is impossible at the database layer even if application code or Redis misbehaves. Statuses that hold inventory: `PENDING`, `CONFIRMED`, `CHECKED_IN`.

A listing is **available for [start, end)** iff `capacity − (number of distinct slot_index values that have an overlapping inventory-holding booking in that window) > 0`, the window lies inside the host's availability rules, and it does not intersect an availability block.

---

## 8. Functional requirements by module

Module list (14 product modules): 1 Authentication & User Management · 2 Host Onboarding & Verification · 3 Parking Listing Management · 4 Geo-native Discovery · 5 Availability Management · 6 Booking Management · 7 Payment Management · 8 QR Access Control · 9 Overstay & Penalty Management · 10 Reviews & Ratings · 11 Host Earnings & Payouts · 12 Notifications · 13 Risk & Fraud Management · 14 Administration & Operations. Entry & Exit Management (8.9) is specified separately because it owns the access log.

Each requirement ID: `F` = feature, `R` = business rule. Every `R` MUST have at least one automated test.

### 8.1 Authentication & User Management (`AUTH`)

**Objective:** secure account registration and role-based platform access.

- **AUTH-F1** Registration using email or phone number.
- **AUTH-F2** OTP-based phone verification.
- **AUTH-F3** Login and logout (logout revokes the refresh token).
- **AUTH-F4** JWT-based authentication (access + rotating refresh token).
- **AUTH-F5** Password reset (single-use, expiring token delivered by email/SMS channel).
- **AUTH-F6** User profile management (name, email, phone; changing email/phone re-triggers verification).
- **AUTH-F7** Role-based permissions (`DRIVER`, `HOST`, `ADMIN`) enforced by one dependency layer (matrix in Section 3.2).
- **AUTH-F8** Account suspension and deactivation (admin suspends; user may deactivate self).
- **AUTH-R1** A user can act as both Driver and Host.
- **AUTH-R2** A suspended user cannot create new bookings or listings (and cannot log in to refresh tokens; existing access tokens are rejected through a status check on each request or a short TTL + status check on sensitive routes).
- **AUTH-R3** Sensitive account operations require authentication — password change, deactivation, changing phone/email, and changing bank details require a valid session **and** the current password.
- **AUTH-R4** Administrative actions are audited.
- Security details: Argon2id hashes; login rate limit per IP + identifier; OTP rate limit; generic error messages that do not reveal whether an account exists; refresh-token rotation with reuse detection (reuse revokes the whole family and raises a risk flag).

**Endpoints:** `POST /auth/register` · `POST /auth/otp/request` · `POST /auth/otp/verify` · `POST /auth/login` · `POST /auth/refresh` · `POST /auth/logout` · `POST /auth/password/forgot` · `POST /auth/password/reset` · `GET|PATCH /users/me` · `POST /users/me/deactivate` · `POST /admin/users/{id}/suspend` · `POST /admin/users/{id}/reactivate`.

### 8.2 Host Onboarding & Verification (`HOST`)

**Objective:** establish trust in inventory before it becomes publicly bookable.

- **HOST-F1** Host registration (an existing user opts in; role `HOST` added, host record created in `NOT_SUBMITTED`).
- **HOST-F2** Identity verification (identity document upload + identity number, encrypted).
- **HOST-F3** Contact verification (phone OTP and/or email must be verified before submission).
- **HOST-F4** Bank account details (stored encrypted; the API returns only a masked form such as `XXXX1234`).
- **HOST-F5** Listing ownership or authorization declaration (boolean + free-text, required to submit).
- **HOST-F6** Verification status tracking with states `NOT_SUBMITTED → PENDING → UNDER_REVIEW → VERIFIED | REJECTED`, and `SUSPENDED` (admin) from any state. Rejection stores a reason and the host may resubmit.
- **HOST-R1** Unverified hosts cannot publish listings (listing creation as draft is allowed; activation requires `VERIFIED`).
- **HOST-R2** Verification documents are stored securely: private directory outside the static mount, random file names, served only to the owner and admins through an authorised endpoint, size/type validated.
- **HOST-R3** Changes to sensitive host details (identity number, bank account, ownership declaration) may trigger re-verification: set status to `PENDING`, keep existing listings active unless an admin suspends them, and notify the admin queue.
- **HOST-R4** Administrators can suspend previously verified hosts (suspension deactivates their listings for new bookings; existing bookings are handled per 8.3-R4).

**Endpoints:** `POST /hosts` · `GET /hosts/me` · `PUT /hosts/me/verification` (details) · `POST /hosts/me/documents` · `GET /admin/hosts?status=` · `POST /admin/hosts/{id}/verification` (`start_review|verify|reject`) · `POST /admin/hosts/{id}/suspend`.

### 8.3 Parking Listing Management (`LIST`)

**Objective:** allow hosts to create and manage parking inventory.

- **LIST-F1** Create parking listing. **F2** Update listing information. **F3** Upload parking photographs. **F4** Set location using map pin selection. **F5** Configure parking type (`OPEN`, `COVERED`, `UNDERGROUND`). **F6** Configure supported vehicle types. **F7** Configure parking features (`CCTV`, `SECURITY`, `EV_CHARGING`, `LIGHTING`, `GUARD`, `COVERED`, `GATED_ACCESS`). **F8** Configure pricing (hourly / daily / monthly rates). **F9** Enable or disable listings.
- **Listing attributes:** title · description · location · formatted address · coordinates · parking type · supported vehicle types · features · capacity · pricing · availability · images · host reference · verification status · active status.
- **LIST-R1** Every listing must have a valid geographic location (latitude −90..90, longitude −180..180).
- **LIST-R2** Only verified hosts can publish (activate) listings. Listings also pass admin moderation (`verification_status` on the listing: `PENDING → VERIFIED | REJECTED | SUSPENDED`); only `is_active AND verified listing AND verified host` appear in search.
- **LIST-R3** Inactive listings cannot receive new bookings.
- **LIST-R4** Existing confirmed bookings are handled according to their booking agreements when a listing is deactivated: by default they are **honoured** (QR stays valid); the host may choose `cancel_existing=true`, which cancels them with a full refund and records a host-cancellation risk event.
- **LIST-R5** Pricing changes must not retroactively alter existing confirmed bookings (price is snapshotted in `pricing_snapshot`).
- **LIST-R6** Capacity cannot be reduced below the highest `slot_index` held by any future inventory-holding booking (`409 CAPACITY_CONFLICT`).
- **LIST-R7** Create/update/activate/deactivate/moderate actions are audited.

**Endpoints:** `POST /listings` · `PATCH /listings/{id}` · `POST /listings/{id}/images` · `DELETE /listings/{id}/images/{image_id}` · `POST /listings/{id}/activate|deactivate` · `GET /listings/{id}` · `GET /hosts/me/listings` · `POST /admin/listings/{id}/moderate` (`verify|reject|suspend`).

### 8.4 Geo-native Parking Discovery (`GEO`)

**Objective:** let drivers discover nearby parking using geographic search. **The map is the primary discovery interface.**

- **GEO-F1** Current-location discovery (browser geolocation → `lat/lng`). **F2** Search by map viewport. **F3** Radius-based search. **F4** Bounding-box search. **F5** Map pin clustering (client-side with Leaflet.markercluster; server returns up to `limit` pins). **F6** Price-based filtering (`min_price`, `max_price` against the rate for the requested booking type). **F7** Parking type filtering. **F8** Feature-based filtering (all requested features must be present). **F9** Vehicle compatibility filtering. **F10** Availability filtering (`start`, `end` → only listings with a free slot, Section 7.4). **F11** Distance-based ranking. **F12** Price-based ranking.
- **Location model:** the platform does **not** maintain manually managed City / Area / Sector / Lane tables. Location is represented by coordinates and external place references: latitude, longitude, place ID (`place_ref`), formatted address, address components.
- **Search requirements:** nearby search by geographic radius (`ST_DWithin` on `geography`); bounding-box search from the map viewport (`location::geometry && ST_MakeEnvelope(...)`); results exclude inactive or unavailable listings; pagination or map-based result limits; distance computed relative to the search origin (`ST_Distance`, returned in metres); results reflect current pricing and availability.
- **Performance requirements:** PostGIS geospatial indexes (Section 7.2) · Redis caching of frequently accessed geographic regions (Section 13) · cache invalidation when listing availability or pricing changes · configurable cache TTL.
- **GEO-R1** Cache keys include a geohash cell and a hash of all filters; the cache is invalidated (by cell, via a version counter) when a listing's price, availability, activation, or capacity changes, and when a booking changes the free-slot count for a cached window. Search correctness MUST NOT depend on the cache; the cache stores candidate listing ids, and price/availability are re-validated before the response is built (or the TTL is short enough that staleness is documented in the README).
- **GEO-R2** Each search writes a `search_events` row (session id from the `X-Search-Session` header) for the funnel metrics in Section 20.3.

**Endpoints:** `GET /search/nearby?lat&lng&radius_m&…` · `GET /search/bbox?min_lng&min_lat&max_lng&max_lat&…` · common filters: `parking_type`, `features`, `vehicle_type`, `min_price`, `max_price`, `booking_type`, `start`, `end`, `sort=distance|price`, `limit`, `offset`.

### 8.5 Availability Management (`AVAIL`)

**Objective:** prevent conflicting bookings and ensure accurate inventory.

- **AVAIL-F1** Host-configurable availability. **F2** Recurring availability schedules (weekly rules). **F3** Blocked dates and time periods. **F4** Real-time availability checks. **F5** Capacity management (slot model, Section 7.4). **F6** Temporary inventory reservation (PENDING hold with `reserved_until`).
- **AVAIL-R1** A parking space cannot be double-booked — guaranteed by the exclusion constraint.
- **AVAIL-R2** Availability is checked during booking creation, inside the booking transaction.
- **AVAIL-R3** Concurrent booking requests are handled safely (Section 10).
- **AVAIL-R4** Expired reservations release inventory (worker marks `PENDING` bookings past `reserved_until` as `EXPIRED`; a request-time check also ignores expired holds so a stale hold never blocks a booking).
- **AVAIL-R5** Existing confirmed bookings are respected when availability changes: a new block or rule change that overlaps existing inventory-holding bookings is rejected with `409 AVAILABILITY_CONFLICT` and lists the conflicting booking ids.
- For capacity-based facilities, inventory is managed at the capacity level, not assuming one slot per listing.

**Endpoints:** `PUT /listings/{id}/availability/rules` · `POST /listings/{id}/availability/blocks` · `DELETE /listings/{id}/availability/blocks/{block_id}` · `GET /listings/{id}/availability?start&end` (returns free slot count and the next free windows).

### 8.6 Booking Management (`BOOK`)

**Objective:** manage the complete parking reservation lifecycle.

- **Booking types:** `HOURLY`, `DAILY`, `MONTHLY`.
- **BOOK-F1** Create booking. **F2** Select start and end time. **F3** Calculate estimated price (quote endpoint and inside creation). **F4** Reserve inventory. **F5** Confirm booking after successful payment. **F6** Cancel booking. **F7** View booking details. **F8** View booking history. **F9** Check booking status. **F10** Handle booking expiration.
- **Lifecycle:** `PENDING → CONFIRMED → CHECKED_IN → COMPLETED`; additional states `CANCELLED`, `EXPIRED`, `FAILED`.
- **Allowed transitions (enforce in one table; test exhaustively):**

| From | To | Triggered by |
|---|---|---|
| PENDING | CONFIRMED | payment captured/authorized (Payment → Booking service call) |
| PENDING | FAILED | payment failed |
| PENDING | EXPIRED | reservation timeout (worker) |
| PENDING | CANCELLED | driver cancels before paying |
| CONFIRMED | CHECKED_IN | successful ENTRY scan / authorised override |
| CONFIRMED | CANCELLED | driver/admin cancel (refund per policy) |
| CHECKED_IN | COMPLETED | successful EXIT scan / authorised override |
| any terminal (COMPLETED, CANCELLED, EXPIRED, FAILED) | — | no further transitions |

- **BOOK-R1** Only the Booking domain mutates booking lifecycle state (Section 6.2).
- **BOOK-R2** A booking must have valid start and end times. **R3** End must be later than start (also a DB CHECK). Start must not be in the past (60-second leeway); duration limits per Section 2.3.
- **BOOK-R4** Confirmation requires successful payment authorization or capture, according to the payment policy (`PAYMENT_POLICY=capture_on_success` by default; `AUTHORIZED` is supported).
- **BOOK-R5** Inventory is reserved atomically (Section 10).
- **BOOK-R6** Failed payments must not create confirmed bookings.
- **BOOK-R7** Cancellation and refund eligibility follow the applicable cancellation policy snapshotted at booking time.
- **BOOK-R8** Booking state transitions are validated against the table above (`409 INVALID_TRANSITION`).
- **BOOK-R9** Every transition is auditable (`booking_status_history` + audit log for admin/override transitions).
- **Pricing rules:** HOURLY = `ceil(duration_hours) × price_hourly`; DAILY = `ceil(duration_days) × price_daily`; MONTHLY = `months × price_monthly` with `end_time = start_time + N calendar months`. A booking type is only offered if the listing has that rate. `pricing_snapshot` stores rates, units, computed amount, commission bps, cancellation policy, and overstay policy.

**Endpoints:** `POST /bookings/quote` · `POST /bookings` (header `Idempotency-Key` required) · `GET /bookings/{id}` · `GET /bookings?status=&limit=&offset=` · `POST /bookings/{id}/cancel` · `GET /hosts/me/bookings`.

### 8.7 Payment Management (`PAY`)

**Objective:** ensure bookings are paid before access is granted.

- **PAY-F1** Payment intent creation. **F2** Payment initiation. **F3** Payment confirmation. **F4** Payment status tracking. **F5** Payment failure handling. **F6** Refund processing. **F7** Late penalty collection. **F8** Transaction history. **F9** Host payout tracking.
- **Payment lifecycle:** `CREATED → PENDING → AUTHORIZED → CAPTURED`, with `FAILED`, `REFUNDED`, `PARTIALLY_REFUNDED`.
- **PAY-R1** Payment confirmation is verified through trusted gateway responses only — a verified webhook (HMAC signature) or a server-to-server provider lookup. The browser's "I paid" message is never trusted.
- **PAY-R2** Payment webhooks are idempotent.
- **PAY-R3** Duplicate payment callbacks must not create duplicate transactions (unique `(provider, provider_event_id)` and unique `idempotency_key`).
- **PAY-R4** Booking confirmation is coordinated with payment status and is **recoverable** if payment succeeds but confirmation fails (Section 11.3).
- **PAY-R5** Refunds are linked to the original transaction (`original_payment_id`) and cannot exceed the captured amount in total.
- **PAY-R6** Financial transactions are immutable and auditable (append-only `ledger_entries`, `payment_events`; status changes are new events, never edits to history).
- **Provider abstraction:** the MVP targets a payment gateway supporting the Indian market through the `PaymentProvider` interface (Section 11.1); the platform is never coupled to one gateway.

**Endpoints:** `POST /payments/intents` (usually created implicitly by `POST /bookings`) · `GET /payments` · `GET /payments/{id}` · `POST /webhooks/payments/{provider}` · `POST /admin/payments/{id}/refund` · dev-only mock gateway endpoints (Section 11.2).

### 8.8 QR-based Physical Access Control (`QR`)

**Objective:** connect digital bookings with physical access. Every confirmed booking receives a time-bound QR access credential.

- **QR payload:** Booking ID · Valid From · Valid Until · Unique Token ID · Signature (format in Section 12).
- **QR-F1** QR generation. **F2** QR scanning. **F3** QR signature validation. **F4** Booking validation. **F5** Entry verification. **F6** Exit verification. **F7** QR revocation. **F8** Replay attack prevention. **F9** Entry and exit logging.
- **Access rules:**
  - **QR-R1** Only confirmed bookings are eligible for access.
  - **QR-R2** QR credentials are valid only inside the booking's permitted access window.
  - **QR-R3** QR credentials are cryptographically signed (HMAC-SHA256).
  - **QR-R4** Invalid signatures are rejected.
  - **QR-R5** Expired credentials are rejected.
  - **QR-R6** Entry is not granted to a booking already checked in.
  - **QR-R7** Exit is not granted without a valid check-in, except through an authorised exception workflow (manual override by host/admin with a mandatory reason, logged and audited).
  - **QR-R8** Repeated scans must not create duplicate entry or exit events (partial unique index + request-id idempotency).
  - **QR-R9** Revoked credentials are not accepted.
- **The QR is a credential, not proof of identity.** Say so in the driver UI and in the scanner UI ("Check the vehicle matches the booking").
- The MVP supports **guard-operated scanning through a dedicated scanner interface**. Automated gates are future work: define a `GateController` interface (`open(gate_id)`, `status(gate_id)`) with a no-op implementation and do not build hardware integration.

### 8.9 Entry & Exit Management (`ACCESS`)

**Objective:** maintain an auditable record of physical access.

- **ACCESS-F1** Entry scan. **F2** Exit scan. **F3** Booking validation. **F4** Access decision. **F5** Entry timestamp. **F6** Exit timestamp. **F7** Gate identification. **F8** Failed scan recording. **F9** Manual override by authorised personnel.
- **Entry log attributes:** booking ID · gate ID · scan timestamp · action · success status · failure reason · scanner identity (plus `request_id`).
- **Failure reasons:** `INVALID_SIGNATURE`, `EXPIRED_QR`, `BOOKING_NOT_CONFIRMED`, `ALREADY_CHECKED_IN`, `NOT_CHECKED_IN`, `BOOKING_NOT_FOUND`, `QR_REVOKED`, `INVALID_ACCESS_WINDOW`, `DUPLICATE_REQUEST`.
- **ACCESS-R1** **Every scan attempt, including unsuccessful attempts, is logged**, including malformed tokens (log with `booking_id = NULL`).
- **ACCESS-R2** Scan timestamps are server-side.
- **ACCESS-R3** A scanner may only scan for its own gate's listing (`WRONG_GATE` is reported as `BOOKING_NOT_FOUND` for that listing to avoid leaking booking existence).

**Endpoints:** `POST /access/scan` (scanner device key) · `POST /access/override` (HOST/ADMIN) · `POST /bookings/{id}/qr/revoke` (HOST/ADMIN) · `GET /bookings/{id}/qr` (owner) · `GET /hosts/me/access-logs` · `GET /admin/access-logs` · gates and devices: `POST|GET /hosts/me/gates`, `POST /hosts/me/gates/{id}/devices` (returns the API key once), `POST /hosts/me/devices/{id}/revoke`.

### 8.10 Overstay & Penalty Management (`PEN`)

**Objective:** automatically enforce parking duration agreements.

- **Default policy:** grace period 10 minutes · penalty block 15 minutes · ₹50 per block.
- **Calculation (server-side timestamps only):**

```
late_seconds = max(0, (actual_exit_time − scheduled_end_time).total_seconds() − grace_minutes × 60)
late_minutes = late_seconds / 60                       (stored with 2 decimals)
late_blocks  = ceil(late_seconds / (block_minutes × 60))
late_fee     = late_blocks × fee_per_block_paise
```

Examples (grace 10, block 15, ₹50): exit 10 min 00 s after end → 0 blocks · 10 min 01 s → 1 block (₹50) · 25 min 00 s → 1 block · 25 min 01 s → 2 blocks (₹100).

- **PEN-F1** Calculate overstay duration. **F2** Apply grace period. **F3** Calculate penalty. **F4** Initiate automatic payment collection. **F5** Record penalty transaction. **F6** Notify driver. **F7** Handle failed penalty collection (retry with backoff; the debt stays `PENDING_COLLECTION` and is visible to the driver and admin).
- **PEN-R1** Penalty calculations use **server-side** timestamps; device time is never used.
- **PEN-R2** Penalty policies are configurable (`platform_config.penalty_policy`).
- **PEN-R3** The applicable policy is **snapshotted** against the booking at creation.
- **PEN-R4** Duplicate exit requests must not create duplicate penalties (idempotency key `penalty:{booking_id}` + unique constraint).
- **PEN-R5** A failed penalty charge must not erase the exit record.
- **PEN-R6** Payment collection and booking completion are independently recoverable (separate transactions; retry job for uncollected penalties).
- **PEN-R7** **Physical exit is distinct from penalty collection.** The scan response grants exit as soon as the credential and state are valid. Payment is attempted afterwards. A driver must never be trapped in a facility because an electronic payment failed.
- **Regulatory note for the README:** automatically charging a stored payment method after the fact is regulated in India (card-on-file/recurring-payment rules). The MVP uses the mock provider's `charge_saved_method`; before any real-money use, verify the applicable rules and consider recording the penalty as a payable debt collected through a normal payment link instead.

### 8.11 Reviews & Ratings (`REV`)

**Objective:** build marketplace trust and improve listing quality.

- **REV-F1** Submit review. **F2** Rate parking experience (1–5). **F3** View listing ratings. **F4** View host ratings (average across the host's listings, weighted by review count). **F5** Report inappropriate reviews.
- **REV-R1** Only drivers with **completed** bookings can review a listing. **R2** One review per completed booking (unique `booking_id`). **R3** Reviews are associated with the relevant booking. **R4** Administrators can moderate reported reviews (hide/restore); ratings aggregates (`rating_avg`, `rating_count`) are recomputed in the same transaction.

**Endpoints:** `POST /bookings/{id}/review` · `GET /listings/{id}/reviews` · `GET /hosts/{id}/ratings` · `POST /reviews/{id}/report` · `GET /admin/review-reports` · `POST /admin/reviews/{id}/moderate`.

### 8.12 Host Earnings & Payouts (`EARN`)

**Objective:** give hosts financial visibility.

- **EARN-F1** Total earnings. **F2** Booking-wise earnings. **F3** Platform commission. **F4** Refund deductions. **F5** Penalty revenue allocation. **F6** Pending payouts. **F7** Completed payouts. **F8** Payout history.
- **EARN-R1** Host earnings are calculated from **completed and eligible** transactions (booking `COMPLETED`, payment captured, no open dispute).
- **EARN-R2** Commission rates are configurable (platform default; per-host override).
- **EARN-R3** Payout calculations are auditable (ledger entries + `payout_items`).
- **EARN-R4** Refunds and disputes are reflected in financial reporting.
- **Ledger events** (all rows append-only; amounts in paise; `H` = host id):

| Event | Entries |
|---|---|
| Booking payment captured (amount A, commission c) | `HOST_PENDING:H` +(A−c) · `PLATFORM_COMMISSION` +c |
| Booking `COMPLETED` and no open dispute | `HOST_PENDING:H` −(A−c) · `HOST_AVAILABLE:H` +(A−c) |
| Refund R before completion | `HOST_PENDING:H` −R×(A−c)/A · `PLATFORM_COMMISSION` −R×c/A |
| Refund after completion | same proportions against `HOST_AVAILABLE:H` (may go negative and is netted from the next payout) |
| Penalty P collected | `HOST_AVAILABLE:H` +P×host_share · `PLATFORM_PENALTY` +P×(1−host_share) |
| Payout N | `HOST_AVAILABLE:H` −N · `HOST_PAID:H` +N |

Round proportional splits with a documented rule (host gets the remainder) so entries always sum correctly; test with a property-based test that the ledger balances.

**Endpoints:** `GET /hosts/me/earnings?from&to` · `GET /hosts/me/payouts` · `POST /admin/payouts/process` (also run weekly by the worker) · `GET /admin/payouts`. The payout transfer goes through a `PayoutProvider` interface with a mock implementation.

### 8.13 Notifications (`NOTIF`)

**Objective:** keep drivers and hosts informed about important events.

- **Channels:** Email · SMS · Push notifications · In-app notifications (each behind a channel interface; dev implementations: MailHog, log, stub, DB).
- **NOTIF-R1** Notifications are asynchronous (created from outbox events, sent by the worker) and **retryable** (up to 5 attempts, exponential backoff, then `FAILED`; `dedupe_key` prevents duplicates).
- **Driver notifications:** booking confirmed · booking cancelled · payment successful · payment failed · booking starting soon (scheduled job, 30 minutes before start) · QR credential available · entry successful · overstay detected (scheduled job when `now > end + grace` while `CHECKED_IN`) · penalty charged · booking completed.
- **Host notifications:** new booking · booking cancellation · listing verification update · payout processed · listing performance updates (weekly digest: bookings, earnings, rating change).
- Users can read and mark in-app notifications.

**Endpoints:** `GET /notifications` · `POST /notifications/{id}/read` · `POST /notifications/read-all`.

### 8.14 Risk & Fraud Management (`RISK`)

**Objective:** prevent misuse of inventory, payment systems, and access credentials. **Risk scoring starts with deterministic rules before any machine-learning model** (the optional ML stage is Section 17.1).

Initial capabilities, each implemented as a named rule with thresholds in `platform_config.risk_rules` and a unit test:

| Rule code | Capability | Default trigger |
|---|---|---|
| `RISK_FAILED_QR_SCANS` | Repeated failed QR scans detection | ≥ 5 failed scans for one booking/credential or one scanner within 10 min |
| `RISK_DUPLICATE_BOOKING` | Duplicate booking detection | same user, same listing, overlapping or identical window attempted ≥ 3 times in 10 min |
| `RISK_SUSPICIOUS_BOOKING_PATTERN` | Suspicious booking patterns | > 10 bookings created by one user within 1 h, or many very short bookings followed by cancellations |
| `RISK_PAYMENT_FAILURES` | Repeated payment failures | ≥ 3 failed payments for one user within 30 min |
| `RISK_QR_REPLAY` | QR replay detection | a used/revoked credential presented again, or the same credential presented at two different gates within 5 min |
| `RISK_CANCELLATION_PATTERN` | Unusual cancellation patterns | cancellation rate > 50% over the last 10 bookings (min. 5) |
| `RISK_HOST_LISTING_ABUSE` | Host listing abuse detection | > 5 listings created in 24 h, duplicate coordinates/titles across hosts, or ≥ 3 rejected listings |

- **RISK-F1** Detection rules run from outbox events (near real time). **F2** Each hit creates a `risk_flags` row (rule code, score, details). **F3** **Manual risk review** queue for admins (`OPEN → REVIEWED | DISMISSED | ACTIONED`). **F4** **Account suspension** from the review screen (audited).
- **RISK-R1** Rules never suspend automatically in the MVP; they only flag. **R2** Rules must be idempotent (one open flag per rule + subject within a window).

**Endpoints:** `GET /admin/risk/flags?status=` · `POST /admin/risk/flags/{id}/review` (`dismiss|confirm|suspend_subject`).

### 8.15 Administration & Operations (`ADMIN`)

**Objective:** give operators visibility and control.

- **ADMIN-F1** User management. **F2** Host verification. **F3** Listing moderation. **F4** Booking lookup. **F5** Payment lookup. **F6** Refund management. **F7** Dispute management. **F8** Fraud investigation. **F9** Access log inspection. **F10** Platform configuration. **F11** Audit log access.
- **ADMIN-R1** All administrative operations that affect financial records, bookings, or access are auditable (`audit_logs` with before/after).
- **Disputes:** drivers or hosts open a dispute on a booking (`POST /bookings/{id}/disputes`); while a dispute is `OPEN`/`UNDER_REVIEW`, the booking's earnings are not released to `HOST_AVAILABLE`; admin resolves with an optional refund.
- **Configuration:** admin can read/update the `platform_config` keys in Section 7.3; every change is audited and takes effect within the config cache TTL.
- **Metrics summary:** `GET /admin/metrics/summary` returns the MVP success metrics (Section 20.3).

**Endpoints:** `GET /admin/users` · `GET /admin/bookings/{id}` · `GET /admin/bookings?…` · `GET /admin/payments/{id}` · `POST /admin/payments/{id}/refund` · `GET|PATCH /admin/disputes` · `GET /admin/access-logs` · `GET /admin/audit-logs` · `GET|PUT /admin/config` · `GET /admin/metrics/summary`.

---

## 9. Critical business workflows

### 9.1 Booking workflow

1. Driver searches for parking (`/search/nearby` or `/search/bbox`).
2. Driver selects a parking spot.
3. Driver selects the parking duration (booking type, start, end, vehicle type).
4. Platform calculates the estimated amount (`POST /bookings/quote`).
5. Booking service checks availability.
6. Inventory is temporarily reserved (`PENDING`, slot assigned, `reserved_until = now + ttl`).
7. Payment intent is created (status `CREATED`; `PENDING` once the provider accepts it).
8. Driver completes payment (provider checkout; mock checkout page in dev).
9. Payment confirmation is verified (signed webhook, Section 11.3).
10. Booking becomes `CONFIRMED`.
11. QR credential is generated (Section 12).
12. Driver receives booking confirmation (in-app, email, optional SMS/push).

**Failure handling**
- Payment failure releases the reservation (`PENDING → FAILED`; slot is free immediately because the constraint only covers inventory-holding statuses).
- Reservation expiry releases inventory (`PENDING → EXPIRED`).
- Duplicate payment callbacks are ignored safely (200 OK, no second transaction).
- Booking confirmation is recoverable if payment succeeds but the confirmation request fails (inline attempt + outbox retry + reconciliation job, Section 11.3).
- Payment succeeds after the reservation expired: try to re-reserve a slot for the same window; if none is free, **auto-refund in full** and notify the driver.

### 9.2 Entry workflow

1. Driver presents QR.
2. Scanner submits the QR credential (`POST /access/scan`, action `ENTRY`, with a unique `request_id`).
3. Platform validates the signature.
4. Platform validates credential validity (kid known, not expired, credential `ACTIVE`, entry window).
5. Booking status is checked (`CONFIRMED`).
6. Duplicate entry is prevented (`ALREADY_CHECKED_IN`; partial unique index).
7. Booking changes to `CHECKED_IN` (under a row lock on the booking).
8. Entry event is recorded in `entry_logs`.
9. Access is approved (response `access_granted: true`).

### 9.3 Exit workflow

1. Driver presents QR.
2. Platform validates the credential.
3. Platform verifies the active booking (`CHECKED_IN`).
4. Exit timestamp is recorded (server time).
5. Overstay duration is calculated.
6. Penalty is calculated if applicable.
7. Penalty payment is initiated (**after** the access decision, as an outbox job).
8. Booking becomes `COMPLETED`.
9. Exit event is recorded.
10. Driver receives a completion notification.

**The physical exit decision remains independent of payment collection success.** Steps 3–6, 8, 9 commit in one transaction and the response grants exit; step 7 and the notifications run from the outbox afterwards.

---

## 10. Concurrency and inventory algorithm (booking creation)

All inside **one database transaction**:

1. Validate: user is `ACTIVE`; listing `is_active`, listing verified, host verified; vehicle type supported; booking type has a rate; duration limits; window inside availability rules and not blocked; `Idempotency-Key` handling (same key + same body → return the stored response; same key + different body → `422 IDEMPOTENCY_KEY_REUSED`).
2. Lock the listing row: `SELECT … FROM parking_spots WHERE id = :id FOR SHARE` (blocks deactivation/capacity change races).
3. Compute busy slots: distinct `slot_index` of overlapping inventory-holding bookings (ignore `PENDING` bookings whose `reserved_until` has passed).
4. For each free slot `s` in `1..capacity`: `SAVEPOINT`, `INSERT` the booking with `slot_index = s`; on `ExclusionViolation` (SQLSTATE `23P01`), roll back to the savepoint and try the next slot. If none succeeds → `409 NO_AVAILABILITY` and write an `analytics_events` row `BOOKING_CONFLICT`.
5. Create the `BOOKING` payment row (`CREATED`) with its idempotency key; write `booking_status_history` and an outbox event `booking.created`.
6. Commit. Return booking id, amount, `reserved_until`, and payment details.

**Rules**
- Correctness depends only on the database constraint. A Redis lock `booking_lock:{spotId}` MAY be taken first to reduce contention; if Redis is down the flow still works.
- **Mandatory test:** fire 100 concurrent `POST /bookings` for the same slot window on a capacity-1 listing (use threads against the real database): exactly 1 succeeds, 99 receive `409 NO_AVAILABILITY`, and the table holds exactly one inventory-holding booking. Repeat for capacity 3 (exactly 3 succeed with distinct `slot_index`). Record the result in the README.

---

## 11. Payments and ledger design

### 11.1 Provider interface

```python
class PaymentProvider(Protocol):
    name: str
    def create_intent(self, *, amount_paise: int, currency: str, reference: str,
                      idempotency_key: str, metadata: dict) -> ProviderIntent: ...
    def verify_webhook(self, *, headers: Mapping[str, str], body: bytes) -> ProviderEvent: ...   # raises InvalidSignature
    def refund(self, *, provider_transaction_id: str, amount_paise: int,
               idempotency_key: str) -> ProviderRefund: ...
    def charge_saved_method(self, *, user_id: UUID, amount_paise: int, currency: str,
                            reference: str, idempotency_key: str) -> ProviderCharge: ...   # penalties
```

Implementations: `MockProvider` (default, enabled by `PAYMENT_PROVIDER=mock`) and an optional `RazorpayProvider` (test mode; check the provider's current API and webhook-signature docs before implementing). Provider selection is by configuration; business code only sees the interface.

### 11.2 Mock provider behaviour (so the real webhook path is exercised)

- `create_intent` returns a `checkout_url` pointing at the ParkEase mock checkout page and a `provider_transaction_id`.
- Dev-only endpoint `POST /api/v1/dev/mock-gateway/{provider_transaction_id}/complete` with `outcome=success|failure|duplicate|out_of_order` builds a **signed webhook body** (HMAC with `MOCK_WEBHOOK_SECRET`) and POSTs it to `/api/v1/webhooks/payments/mock` (and, for `duplicate`, posts it twice). These endpoints exist only when `ENV != production` and `PAYMENT_PROVIDER=mock`.
- `charge_saved_method` succeeds by default; tests and a dev toggle can force failure (`MOCK_PENALTY_FAIL=1` or a per-user flag).
- Mock refunds and payouts succeed immediately.

### 11.3 Webhook processing and confirmation recovery

`POST /webhooks/payments/{provider}`:

1. Verify the signature over the **raw body** with a constant-time compare. Invalid → `401`, logged, risk counter incremented.
2. Parse to a normalised event: `provider_event_id`, `provider_transaction_id`, type (`authorized | captured | failed | refunded`), amount, timestamp.
3. In one transaction: `INSERT INTO payment_events … ON CONFLICT (provider, provider_event_id) DO NOTHING`. If nothing was inserted → duplicate → return `200` without side effects.
4. `SELECT … FOR UPDATE` the payment. Apply the transition only if legal (`CREATED/PENDING → AUTHORIZED → CAPTURED`, `CREATED/PENDING → FAILED`, `CAPTURED → REFUNDED/PARTIALLY_REFUNDED`). An event that would regress state (for example `failed` after `captured`) is stored with `anomaly='OUT_OF_ORDER'` and does not change status.
5. On `CAPTURED`: write ledger entries (Section 8.12) and an outbox event `payment.captured`. Commit.
6. After commit, **try inline** to confirm the booking by calling the Booking service (`confirm_from_payment`, idempotent). If it raises, the outbox event stays `PENDING` and the worker retries with backoff.
7. **Reconciliation job** (every minute): find payments `CAPTURED` whose booking is still `PENDING` (or whose booking is `EXPIRED/CANCELLED/FAILED`) and run the same idempotent logic (confirm, re-reserve, or auto-refund).
8. Always respond `200` quickly for verified events, including duplicates.

`confirm_from_payment(payment_id)`: lock the booking `FOR UPDATE`; if already `CONFIRMED` → no-op; if `PENDING` → `CONFIRMED`, issue the QR credential, write history, enqueue notifications; if terminal → follow the "payment succeeded after expiry" rule in Section 9.1.

### 11.4 Refunds

Refund eligibility comes from the booking's snapshotted cancellation policy (Section 2.3) or an admin decision. A refund creates a `payments` row of type `REFUND` linked to the original, calls `provider.refund` with an idempotency key, updates the original payment to `REFUNDED` or `PARTIALLY_REFUNDED`, writes negative ledger entries, and notifies the driver. Total refunds never exceed the captured amount.

### 11.5 Penalty collection

On exit, if `late_fee_paise > 0`: create a `PENALTY` payment with idempotency key `penalty:{booking_id}`; the outbox job calls `charge_saved_method`. Success → `CAPTURED` + ledger split (host/platform) + notification "penalty charged". Failure → payment `FAILED`, `next_retry_at = now + backoff`, `retry_count++` (max 5, then flagged for admin); the booking stays `COMPLETED` and the exit record is untouched. Admins can waive or manually collect (audited).

---

## 12. QR credential and access control specification

### 12.1 Token format

```
token = b64url(payload_json) + "." + b64url(HMAC_SHA256(secret[kid], b64url(payload_json)))
payload_json = {"v":1, "bid":"<booking uuid>", "tid":"<unique token id = qr_credentials.id>",
                "vf":<valid_from epoch s>, "vu":<valid_until epoch s>, "kid":"k1"}
```

- Secrets come from environment (`QR_SECRETS={"k1":"…"}`), with `qr_active_kid` selecting the signing key; old kids remain valid for verification until their credentials expire (key rotation).
- Compare signatures with `hmac.compare_digest`. Never log the token or secrets.
- `valid_from = start_time − entry_early_minutes`; `valid_until = end_time + exit_allowance_hours`.
- Render the token as a QR image (`segno`) server-side (`GET /bookings/{id}/qr` returns the token string and an SVG/PNG). The QR is shown only to the booking owner.

### 12.2 Validation order (`POST /access/scan`)

Request: `{ "token": "...", "action": "ENTRY" | "EXIT", "request_id": "<uuid from scanner>" }`, authenticated by the scanner device key (which determines gate and listing).

1. Look up `(scanner_id, request_id)` in `entry_logs`. If it exists → return the **original decision** with `duplicate: true` and log a new row with reason `DUPLICATE_REQUEST` (no state change).
2. Parse the token; malformed → log (`booking_id NULL`) → `INVALID_SIGNATURE`.
3. Verify the signature with the secret for `kid` → else `INVALID_SIGNATURE`.
4. Now > `valid_until` → `EXPIRED_QR`.
5. Load the credential by `tid`; `REVOKED` → `QR_REVOKED`; missing or booking not at this gate's listing → `BOOKING_NOT_FOUND`.
6. Lock the booking row (`FOR UPDATE`).
7. **ENTRY:** booking `CHECKED_IN` → `ALREADY_CHECKED_IN`; booking not `CONFIRMED` → `BOOKING_NOT_CONFIRMED`; now outside `[start − entry_early, end]` → `INVALID_ACCESS_WINDOW`; else set `CHECKED_IN`, `checked_in_at = now`.
8. **EXIT:** booking not `CHECKED_IN` → `NOT_CHECKED_IN` (`BOOKING_NOT_CONFIRMED` if never confirmed); else compute the penalty (Section 8.10), set `COMPLETED`, `checked_out_at = now`, `late_minutes`, `late_fee_paise`.
9. Write the `entry_logs` row (success or failure) and the status history in the **same transaction**, enqueue outbox events (notifications, penalty collection, risk rules), commit, respond.

Response: `{ access_granted: bool, action, reason?, booking: {id, spot_title, start, end, vehicle_type}, late?: {minutes, fee_paise}, duplicate?: bool }`. Replayed screenshots are handled by state: a second ENTRY fails `ALREADY_CHECKED_IN`; a second EXIT fails `NOT_CHECKED_IN`; the unique partial index makes this hold even under concurrent scans (test with parallel scans).

### 12.3 Revocation and manual override

- **Revocation:** `POST /bookings/{id}/qr/revoke` (host of the listing or admin, reason required) sets the credential `REVOKED`; cancelling a booking also revokes. Audited.
- **Manual override:** `POST /access/override` (`action = OVERRIDE_ENTRY | OVERRIDE_EXIT`, `booking_id`, mandatory `reason`) by an authorised HOST/ADMIN. It follows the same state transitions where possible, writes an `entry_logs` row with `actor_user_id` and `override_reason`, and writes an audit log. Override exit still computes the overstay penalty.

### 12.4 Gates and scanner devices

A host creates gates for a listing, then scanner devices per gate. The device API key is shown once, stored hashed, sent as `X-Scanner-Key`, and revocable. The scanner interface (Section 15.6) authenticates with this key. Scan endpoints are rate-limited per device.

---

## 13. Redis strategy

Redis is used for caching, concurrency control, and short-lived access state. **Redis is never the sole source of truth for bookings, payments, or access history, and concurrency-sensitive operations stay safe if Redis is unavailable or loses data.**

| Key | Purpose |
|---|---|
| `nearby:{geohash}:{filtersHash}` | Nearby search cache (candidate listing ids + version) |
| `qr:{credentialId}` | Short-lived QR credential state (revoked/used flag) for fast reject |
| `entry_lock:{bookingId}` | Prevent concurrent entry operations (best effort; DB row lock is authoritative) |
| `booking_lock:{spotId}` | Inventory concurrency control (best effort; exclusion constraint is authoritative) |
| `hotzone:{geohash}` | Popular geographic region data |
| `idempotency:{key}` | Request deduplication fast path (DB table is authoritative) |

**TTL policies:** nearby search 30–120 s (default 60 s) · QR state = credential validity window · operation locks = short lease with safe release (unique value + Lua compare-and-delete) · hot-zone data configurable by usage · idempotency records per operation and retry policy (default 24 h).

**Fallback requirements (test them):** with Redis stopped, search still works (cache bypassed), booking and scan flows still work (DB constraints/locks), rate limiting degrades to the in-process limiter with a warning, and `/readyz` reports Redis as `degraded`, not `down`. Cache invalidation: bump a per-cell version counter when a listing's price/availability/activation/capacity changes.

---

## 14. API conventions and catalogue

### 14.1 Conventions

- Base path `/api/v1`; JSON; OpenAPI at `/docs`. Static frontend served from `/`.
- Auth: `Authorization: Bearer <access JWT>`; refresh token in an `HttpOnly; SameSite=Lax` cookie (`Secure` outside dev). Scanners use `X-Scanner-Key`.
- Lists use `limit` / `offset` and return `{ "items": [...], "limit": n, "offset": n }` (`total` only where cheap).
- Money fields end in `_paise` (integers). Timestamps are ISO-8601 UTC.
- `Idempotency-Key` header required on `POST /bookings`, `POST /admin/payments/{id}/refund`, and any payout trigger.
- `X-Request-ID` is accepted or generated and echoed on every response. `X-Search-Session` carries the client's search session id.

### 14.2 Error envelope and codes

```json
{ "error": { "code": "NO_AVAILABILITY", "message": "No free slot for the selected time.", "details": {}, "request_id": "…" } }
```

| HTTP | Codes |
|---|---|
| 400/422 | `VALIDATION_ERROR`, `IDEMPOTENCY_KEY_REUSED`, `INVALID_TIME_RANGE`, `INVALID_LOCATION` |
| 401 | `UNAUTHENTICATED`, `TOKEN_EXPIRED`, `INVALID_SIGNATURE` |
| 403 | `FORBIDDEN`, `ACCOUNT_SUSPENDED`, `HOST_NOT_VERIFIED` |
| 404 | `NOT_FOUND` |
| 409 | `NO_AVAILABILITY`, `INVALID_TRANSITION`, `CAPACITY_CONFLICT`, `AVAILABILITY_CONFLICT`, `ALREADY_REVIEWED`, `REFUND_EXCEEDS_CAPTURED` |
| 429 | `RATE_LIMITED` |
| 5xx | `INTERNAL_ERROR`, `PROVIDER_UNAVAILABLE` |

(Scan failures are **not** HTTP errors: `/access/scan` returns `200` with `access_granted:false` and a `reason` from the failure-reason enum, so guard UIs can show the reason; malformed requests still return `422`.)

### 14.3 Catalogue

Each module's endpoints are listed in Section 8. Cross-cutting: `GET /healthz` (liveness) · `GET /readyz` (DB required; Redis optional → `degraded`) · `GET /metrics` (Prometheus; restrict in production) · `GET /api/v1/config/public` (public client config: map defaults, currency, penalty policy text, booking limits).

---

## 15. Frontend specification (HTML + CSS + vanilla JavaScript)

### 15.1 Technical rules

- Static multi-page site in `frontend/`, served by FastAPI (`StaticFiles(directory="frontend", html=True)` mounted at `/`, API under `/api/v1`). **No framework, no bundler, no build step.** ES modules (`<script type="module">`), one entry module per page.
- Third-party libraries are **vendored** under `frontend/vendor/` (Leaflet, Leaflet.markercluster, a QR-scanning library) so the app runs offline. Map tiles come from OpenStreetMap (respect the tile usage policy; show attribution). Address search (optional) may use Nominatim with debounce, a descriptive `User-Agent`/referrer and a hard rate cap; if it is unavailable, hosts fall back to dropping a pin manually.
- Shared modules: `js/api.js` (fetch wrapper: base URL, bearer token from memory, automatic refresh once on 401, error-envelope normalisation, `Idempotency-Key` generation with `crypto.randomUUID()`, `X-Search-Session` header from `sessionStorage`), `js/auth.js` (access token held **in memory**, refresh through the HttpOnly cookie, role-aware route guards that redirect), `js/ui.js` (toasts, modal, confirm dialog, skeleton/empty/error states), `js/map.js` (Leaflet helpers, pins, clustering, pin picker), `js/format.js` (₹ from paise, IST date/time, distance, relative time), `js/layout.js` (injects the shared header and footer).
- All user-controlled text is inserted with `textContent` or escaped; never `innerHTML` with unsanitised data. Add a strict CSP header from the API (`default-src 'self'`; allow OSM tile hosts for images).
- Responsive from 360 px upward; keyboard operable; visible focus; `prefers-reduced-motion` respected; WCAG AA contrast for text (see 15.2 contrast note).

### 15.2 Visual design system (from the reference image)

The reference image (`docs/design/reference.jpg`) is a one-page ride-booking landing page. **Reproduce its structure, typography and colour treatment for ParkEase; do not reuse its brand name, logo, or copy.** Colours below were estimated by eye from the screenshot: if you can open the image, sample the actual pixels and adjust the tokens in `css/tokens.css`, keeping the names.

**Colour tokens**

| Token | Hex (estimate) | Use |
|---|---|---|
| `--lime` | `#B2D235` | Primary accent: main buttons, "Now"/active toggle, selected states, map pins, estimate circle |
| `--lime-dark` | `#9BBA28` | Hover/pressed for lime |
| `--slate` | `#2E3138` | Dark brand colour: pin shape, header text, dark sections, scanner UI, admin sidebar |
| `--slate-900` | `#23262C` | Text on lime, footers, deepest overlays |
| `--white` | `#FFFFFF` | Page background, form fields, text on photos |
| `--grey-50` | `#F6F7F8` | Alternate section background |
| `--grey-200` | `#E3E5E8` | Borders, dividers, thin skyline line-art |
| `--grey-500` | `#6B7078` | Body text (the reference uses a lighter grey; darken to meet AA on white) |
| `--taxi-yellow` | `#F4B400` | Rare illustrative accent only (vehicle illustration), never for UI controls |
| `--danger` | `#D64545` | Errors, denied scans, CANCELLED/EXPIRED/FAILED chips |
| `--overlay` | `rgba(35,38,44,.55)` | Dark photo overlay with a cool tint |

Contrast rules: lime is used as a **background with `--slate-900` text** (never lime text on white). Body copy uses `--grey-500` or darker. Large light-weight headings may use `--slate`.

**Typography** — the reference uses a geometric sans in the Gotham family (heavy uppercase display, very light body). Use **Montserrat** as the free equivalent (self-host the WOFF2 files in `frontend/assets/fonts/` or load from Google Fonts), weights 300, 400, 600, 700, 800. Fallback stack: `"Montserrat", "Gotham", "Helvetica Neue", Arial, sans-serif`.

| Role | Style |
|---|---|
| Hero H1 | 800, uppercase, white, line-height 1.05, tracking −0.01em, `clamp(2.25rem, 6vw, 4.5rem)` |
| Hero subline | 300, uppercase, white, letter-spacing .04em, `clamp(1rem, 2vw, 1.4rem)` |
| Section label ("HOW IT WORKS") | 400, 0.8rem, uppercase, letter-spacing .18em, `--grey-500`, with thin horizontal rules on both sides |
| Section title | 300, uppercase, letter-spacing .04em, `--slate`, `clamp(1.5rem, 3vw, 2.25rem)` |
| Body | 300 (400 for dense admin tables), 0.95–1rem, line-height 1.7, `--grey-500` |
| Nav / small caps links | 700, 0.75rem, uppercase, letter-spacing .06em, `--slate` |
| Buttons | 600–700, uppercase, letter-spacing .05em |
| Dark-band heading ("Find parking near you") | 300, sentence case, white, ~2rem; sub-line 400, ~1rem |

Inside the app (forms, tables, dashboards) keep the same family but use sentence-case labels, 400/600 weights and normal tracking for legibility. Only the marketing landing page and big section headings use the uppercase display treatment.

**Shape, spacing, motion**
- Radius: inputs and buttons 6 px; cards 10 px; the pin, phone frame and estimate circle are bespoke shapes. Do not put identical shadows on everything: use a flat white card with a `--grey-200` hairline by default and one soft shadow (`0 12px 32px rgba(35,38,44,.18)`) only for the floating pin widget and modals.
- Spacing scale 4/8/12/16/24/32/48/72/96 px; sections have 72–96 px vertical padding on desktop, 48 px on mobile.
- Motion: **one** orchestrated landing moment (the pin widget drops/settles once on first paint, ≤ 600 ms). Otherwise motion only answers an action (toggle slide, modal open, toast, hover colour change ≤ 150 ms). No scroll-triggered fade-ups on every section. Respect `prefers-reduced-motion`.
- Focus: 3 px `--lime` outline with a 2 px `--slate-900` offset ring on every focusable element.

### 15.3 Landing page (`index.html`) — follows the reference top to bottom

1. **Header (sticky, white, ~56 px).** Left: ParkEase logo (dark `--slate` square with a lime "P"/pin glyph, then the wordmark in light weight). Right: `SIGN UP / LOG IN` (700, small caps; becomes the account menu when logged in) and a hamburger icon that opens the full navigation drawer (Search, My bookings, Host a space, Help, Log out). Optional decorative lime diagonal ribbon in the top-right corner (like the reference) with the tag `#JustParkEase`.
2. **Hero (full-bleed, ~85 vh).** A cool-toned, darkened city/traffic photograph (royalty-free, stored locally; if no photo is available use a `--slate` → `#3B4350` gradient with a subtle road-line SVG). Centred white H1: **"BOOK A GUARANTEED PARKING SPOT IN SECONDS"** with the light uppercase subline **"NEAR YOU, WHEN YOU NEED IT"**. The bottom edge of the hero is a **curved white wave** (SVG) that resembles a curving road.
3. **Booking widget in a map-pin shape (the memorable element).** A large `--slate` teardrop/pin (inline SVG background) overlapping the wave, containing a light circular panel with: a two-segment toggle **Now | Later** (active segment lime with `--slate-900` text; "Later" reveals start/end date-time pickers), a white input "Where do you need parking?" with a locate-me button, a second row for duration/vehicle type (select), and a lime circle button at the pin's lower edge labelled **FIND SPOTS** (the reference's "fare estimate" circle). Submitting navigates to `search.html` with the query parameters. A yellow illustrative car sits at the base of the circle (illustration only).
4. **How it works.** Two columns: left, a phone mock-up (CSS-drawn frame) showing a booking-confirmation screen with a QR and two large lime buttons labelled NOW and LATER; right: small label **HOW IT WORKS** (with side rules), title **PARK EASILY** (light, uppercase), and a short paragraph describing the journey. Under it, the seven steps as a single horizontal sequence (this content really is a sequence, so numbering is appropriate): Discover · Book · Pay · Enter · Park · Exit · Settle.
5. **City line-art strip.** A thin grey (`--grey-200`) skyline illustration (inline SVG) with several map pins; one pin is lime and larger with a small car icon, the others grey. Beneath it, small carousel dots (decorative pager).
6. **The spaces** (the reference's "The Fleet"). Label **THE SPACES**, grey sub-line "Pick the kind of space that matches your needs and budget". Five illustrated items in a row (stack to two columns on mobile) with centred grey labels: **Open · Covered · Underground · EV charging · Gated**. Each links to `search.html?parking_type=…` (or the matching feature filter).
7. **Dark "find nearby" band.** Full-bleed night-street photograph under `--overlay`. Centred light-weight heading **"Find your nearest parking"**, sub-line "Safe, signed-in, pay-before-you-park", one white input "Enter pincode or landmark" and an **outlined white** Submit button (fills lime on hover).
8. **Footer (white).** Link row separated by thin pipes: About us | FAQs | Host a space | Contact us | Terms and conditions | Privacy policy | Fees and penalties. Small social icon row (optional, brand-coloured). Copyright line. (There are no app-store badges: the product is a web app.)

### 15.4 Pages

| Page | Purpose and key behaviour |
|---|---|
| `search.html` | Map-first discovery. Left panel: filter bar (price range, parking type, features chips, vehicle type, start/end, sort distance/price) and a scrollable result list (photo, title, distance, rate for the chosen booking type, feature chips, rating). Right: Leaflet map with lime price pins, clustering, selected pin in `--slate`; "Search this area" button runs a bbox search when the user pans; "Use my location" runs a radius search. Hover/focus syncs list ↔ pin. Empty and error states explain what to change. |
| `listing.html?id=` | Gallery, details, features, address, reviews and rating summary, availability hint, and a sticky booking panel (booking type, start, end, vehicle type) that calls `/bookings/quote` live and shows the price breakdown, the cancellation policy, and the overstay policy in plain words. Primary button **Reserve and pay**. |
| `checkout.html?booking=` | Order summary; countdown to `reserved_until`; payment step (mock checkout: **Pay ₹X** / **Simulate failure**; real provider redirect when configured); polls booking status every 2 s up to a limit; on `CONFIRMED` shows success and the QR; on `FAILED`/`EXPIRED` explains and offers to search again. |
| `bookings.html` | History with status chips; detail drawer with QR (large, white card), validity window text, cancel button with the computed refund shown before confirming, review form for completed bookings, dispute button, penalty status. |
| `login.html`, `register.html`, `forgot.html`, `reset.html`, `verify-phone.html` | Auth flows with inline validation and OTP entry. |
| `account.html` | Profile, security (change password, deactivate), "Become a host". |
| `notifications.html` | In-app notifications list with read/unread. |
| `host/dashboard.html` | Stat cards (earnings, active bookings, occupancy), recent bookings, verification banner. |
| `host/verification.html` | Identity, contact, bank, ownership declaration, document upload, status timeline. |
| `host/listings.html`, `host/listing-edit.html` | Listings table; editor with map pin picker, address, photos, type, vehicle types, features, rates, capacity, activate/deactivate (with the `cancel_existing` choice). |
| `host/availability.html` | Weekly rule grid and block-out calendar, with conflict messages. |
| `host/bookings.html`, `host/earnings.html`, `host/gates.html`, `host/access-logs.html` | Bookings of own listings; earnings and payout history; gate and scanner-device management (key shown once); access logs with filters and override action. |
| `scanner/index.html` | Guard interface (Section 15.6). |
| `admin/index.html` (+ `users`, `hosts`, `listings`, `bookings`, `payments`, `disputes`, `risk`, `access-logs`, `audit`, `config`, `metrics`) | Operations console: dark `--slate` sidebar, white content, dense tables with filters, detail panes, action buttons with confirmation and mandatory reason where audited. |

### 15.5 Component rules

- **Buttons:** primary = lime background, `--slate-900` text, 6 px radius, uppercase on marketing pages; secondary = white with slate outline; destructive = `--danger`. Disabled states are visibly different and have `aria-disabled`.
- **Inputs:** white, 6 px radius, 1 px `--grey-200` border, label above, inline error text under in `--danger`, never colour alone.
- **Status chips:** PENDING grey, CONFIRMED lime, CHECKED_IN slate, COMPLETED light slate, CANCELLED/EXPIRED/FAILED `--danger` tint.
- **Tables:** sticky header, row hover, empty/skeleton/error states, pagination.
- **Toasts:** action names match button names ("Reserve and pay" → "Reserved"). Errors state what went wrong and how to fix it, using the API `message`.
- **Microcopy:** plain verbs, sentence case in the app, no jargon ("hold expires in 08:41", not "reservation TTL").

### 15.6 Scanner interface (`scanner/index.html`)

Full-screen `--slate` UI for a guard on a phone or tablet. Sign-in with the scanner device key (stored in `sessionStorage` only). Large **ENTRY | EXIT** toggle. Camera viewfinder using the browser `BarcodeDetector` API when available, otherwise the vendored QR library; manual token paste as a fallback. Each scan sends a fresh `request_id` (UUID) and shows a full-width result panel: lime **ACCESS GRANTED** with booking summary (spot, window, vehicle type, overstay minutes and fee on exit) or `--danger` **ACCESS DENIED** with the human-readable reason mapped from the failure enum. Always show "Check that the vehicle matches the booking: the QR is a credential, not proof of identity." A **Manual override** button (host/admin session required) asks for a mandatory reason. A scan history list shows the last 20 results. Disable the button briefly after each scan to avoid accidental double submits (the server is idempotent anyway).

### 15.7 Frontend acceptance checks

Lighthouse accessibility ≥ 90 on landing, search, listing, and checkout · no horizontal scroll at 360 px · every interactive element reachable by keyboard · landing page visually matches the reference's structure (section order, centred pin widget over a wave, light-weight uppercase section titles, lime + slate palette) · all pages work with Redis stopped.

---

## 16. Non-functional requirements

### 16.1 Performance (initial engineering targets, not production SLAs)

- Standard API response: **p95 < 300 ms**, excluding external provider latency.
- Nearby search: **p95 < 500 ms** under expected MVP load.
- QR validation (`/access/scan`): **p95 < 300 ms** under expected MVP load.
- "Expected MVP load" for the load test: 10,000 seeded listings, 50 concurrent virtual users (Locust), 70% search / 20% listing detail / 10% booking+scan. Record the measured p50/p95/p99 and the machine spec in the README; if a target is missed, say so and list the profiling findings.

### 16.2 Reliability

Payment operations are idempotent · booking transitions are atomic · failed asynchronous operations are retryable (outbox + backoff) · external provider failures must not corrupt internal state (provider calls happen outside DB transactions, results applied in new transactions) · critical operations have audit trails · worker is safe to run in multiple instances (`SKIP LOCKED`) · graceful shutdown finishes in-flight outbox rows.

### 16.3 Security

JWT authentication · role-based access control · **HMAC-based QR signatures** · secure credential storage (Argon2id passwords; hashed refresh tokens, OTPs, scanner keys; secrets only in environment) · input validation (Pydantic everywhere; reject unknown fields on write models) · **rate limiting** (auth, OTP, search, scan, booking) · webhook signature verification · protection against replay attacks (Section 12) · **sensitive data encryption** (Fernet field encryption for bank references and identity numbers; masked in responses; key from `FIELD_ENCRYPTION_KEY`) · administrative audit logs · upload validation (type sniffing, size caps, random names) · secure headers (CSP, `X-Content-Type-Options`, `Referrer-Policy`) · parameterised SQL only · authorisation checks on every object (host sees only own listings/bookings; driver only own bookings).

### 16.4 Observability

Capture and expose through `/metrics` and structured logs: API latency histogram · error rates · booking conversion · payment success rates · failed QR scans · entry and exit success rates · overstay frequency · Redis performance (hit/miss, latency, availability) · database query performance (SQLAlchemy event timing histogram) · outbox lag (oldest pending age) · worker job durations. Provide an optional `docker compose --profile observability up` that starts Prometheus with a scrape config (and a Grafana dashboard JSON if time allows). Every log line carries `request_id`; business events log `booking_id`/`payment_id` where relevant.

---

## 17. AI engineering track (OPTIONAL — start only after Gate 9)

The product principle is **infrastructure before intelligence**: nothing here may delay or alter the MVP. Every module in this track is advisory, switchable by config, fails closed (feature off if disabled or unavailable), and is **evaluated against a baseline** with the results written to `evals/`. Models trained on data generated by this repository's own scripts are **synthetic-data prototypes**: the README must say so plainly and must not present their metrics as real-world performance.

### 17.1 Risk scoring v2 (extends Section 8.14; PRD roadmap "risk scoring")

- Build features per user/booking from existing tables (counts and rates in rolling windows: failed payments, cancellations, scan failures, booking velocity, listing creation velocity).
- `scripts/synth_fraud.py` generates a labelled synthetic dataset by simulating normal behaviour and injecting documented fraud patterns (seeded, reproducible).
- Train a baseline (logistic regression) and an anomaly detector (IsolationForest) with scikit-learn; keep the deterministic rules as the comparison baseline.
- **Evaluation:** precision, recall, F1, and PR-AUC at the chosen threshold, time-based split, compared against the rules-only baseline; report in `evals/risk_report.md`.
- Integration: the model may only create `risk_flags` with `source='ML'` for human review. It never suspends accounts or blocks bookings.

### 17.2 Natural-language parking search assistant

- Endpoint `POST /api/v1/ai/search-assistant` with `{ "query": "covered parking near Dadar tomorrow 9 to 5 under ₹300 for an SUV", "lat"?, "lng"? }`.
- An `LLMClient` interface (OpenAI-compatible HTTP endpoints including local Ollama, and the Anthropic API; selected by env, no key → feature disabled) converts the text into a **strictly validated Pydantic filter object** (the same filters as `/search/nearby`). The model never calls booking, payment, or access endpoints and never writes data, so prompt injection can at worst produce a bad filter, which validation rejects or the user sees and edits. Unparseable or out-of-scope queries return a clear "I can only help search for parking" response.
- The parsed filters are shown back to the user in the UI as editable chips before results are displayed.
- **Evaluation set:** `evals/nl_search/cases.jsonl` with ≥ 60 labelled queries (including ambiguous, multilingual-Hinglish, adversarial, and out-of-scope cases). Metrics: JSON-validity rate, per-field exact-match accuracy, full-filter exact match, correct-refusal rate. CI runs the harness with a deterministic `FakeLLM` (tests the plumbing); `make eval-nl` runs it against a real model and writes `evals/nl_search/report.md` with the model name and date.

### 17.3 Demand forecasting and price suggestion (PRD Phase 4: dynamic pricing, predictive demand analytics)

- `scripts/simulate_bookings.py` simulates hourly occupancy with documented daily/weekly seasonality and noise (seeded).
- Compare a seasonal-naive baseline to a gradient-boosting regressor (scikit-learn `HistGradientBoostingRegressor`) with time-based train/test split; report MAE and MAPE in `evals/forecast_report.md`.
- Surface a **suggested hourly rate** to hosts in the listing editor as advice only; the host decides. Never auto-change prices.

### 17.4 Extension points only (no implementation)

ANPR and vehicle registration matching, IoT gate controllers, and hardware access APIs (PRD Phase 3) are represented only by the `GateController` interface and a documented plug-in contract in `docs/ARCHITECTURE.md`.

---

## 18. Testing strategy

Use pytest with a real PostgreSQL/PostGIS database (docker-compose service or GitHub Actions service container). Do not replace the database with SQLite or mocks for anything involving constraints, locks, or geography. Use a frozen/advanceable clock. Aim for ≥ 85% line coverage on `app/modules/*/service.py` and `app/core`, and 100% of business rules (`*-R*`) covered by at least one test whose name contains the rule ID.

**Mandatory tests (each must exist and pass before the gate that introduces it closes):**

1. **Concurrency:** 100 parallel bookings on one slot → exactly one success; capacity-3 → exactly three with distinct slots; no double booking after expiry/cancel races.
2. **Exhaustive state machine:** every (from, to) pair in the transition table; illegal pairs raise `INVALID_TRANSITION`.
3. **Webhooks:** valid signature accepted; invalid signature rejected; duplicate event is a no-op; out-of-order event does not regress status; payment success after reservation expiry → re-reserve or auto-refund; confirmation failure is recovered by the worker/reconciliation job.
4. **Ledger:** property-based (Hypothesis) test that ledger entries balance for random sequences of capture/complete/refund/penalty/payout; UPDATE/DELETE on append-only tables raises.
5. **QR:** forged signature, tampered payload, expired, revoked, wrong gate, malformed; ENTRY twice, EXIT without ENTRY, repeated `request_id` (idempotent), parallel duplicate scans create exactly one success row.
6. **Penalty:** boundary examples from Section 8.10; Hypothesis property: fee is non-decreasing in exit time and zero within grace; duplicate exits create one penalty; failed charge leaves the booking `COMPLETED` and the exit logged; retry succeeds later; policy changes do not affect an existing booking's snapshot.
7. **Geo:** radius and bbox correctness against known coordinates; distance ordering; inactive/unverified/unavailable listings excluded; filters; pagination; availability filter agrees with the booking algorithm.
8. **RBAC matrix:** every cell of Section 3.2 for representative endpoints; suspended user blocked; unverified host cannot activate; driver cannot see others' bookings.
9. **Pricing/snapshot:** quote equals booked amount; later price change leaves existing bookings unchanged; cancellation refund amounts at each policy boundary.
10. **Redis degradation:** stop Redis → search, booking, scan, and rate limiting still behave (with documented degradation).
11. **Idempotency:** same `Idempotency-Key` + same body returns the same response; different body → `422`.
12. **Security:** OTP expiry/attempts; refresh-token reuse detection; upload type/size rejection; encrypted fields not present in API responses or logs.
13. **Frontend smoke (optional Playwright, otherwise a documented manual script):** register → host verification (admin approves) → create listing → driver searches on the map → books → mock-pays → sees QR → scanner grants entry → scanner grants exit with overstay → penalty recorded → review submitted.
14. **Import-linter** test enforcing the module boundary rules in Section 6.2.

CI (GitHub Actions): checkout → set up Python → install → `ruff check` + `ruff format --check` → `mypy app` → start Postgres/PostGIS + Redis services → `alembic upgrade head` → `pytest --cov` → upload coverage summary. The build must fail on any of these.

---

## 19. Product principles and long-term vision

**Principles**

1. **Location is fundamental:** geographic coordinates are the foundation of discovery.
2. **Availability must be trustworthy:** never advertise inventory that cannot be booked.
3. **Payments are mandatory:** a booking is not confirmed without successful payment authorization.
4. **Access is enforceable:** QR credentials are time-bound, signed, and replay-resistant.
5. **Financial records are immutable:** payment history remains auditable.
6. **Booking state has one owner:** only the Booking domain controls booking lifecycle transitions.
7. **Physical safety comes first:** payment failures must never prevent a driver from physically exiting.
8. **Modular before distributed:** strong domain boundaries first; microservices only when justified.
9. **Infrastructure before intelligence:** reliable operational workflows before AI-driven optimisation.

**Long-term vision.** ParkEase aims to become a platform for monetizing and controlling physical spaces. The same infrastructure can eventually support: discovering physical resources · reserving time-bound access · processing payments · issuing access credentials · verifying physical usage · enforcing usage policies · settling financial transactions.

> **ParkEase: every physical space becomes bookable, monetizable, and API-controllable.**

---

## 20. Roadmap, build gates, and success metrics

### 20.1 Product roadmap (from the requirements)

**Phase 1 — MVP (objective: validate the complete digital parking transaction):** user authentication · driver registration · host registration · parking listing creation · geo-native discovery · availability management · hourly and daily bookings · payment integration · QR credential generation · guard-operated QR scanning · entry and exit management · overstay calculation · automated penalty collection · booking history.

**Phase 2 — Marketplace expansion (improve supply acquisition and marketplace operations):** host dashboard · earnings and payouts · reviews and ratings · advanced availability schedules · monthly bookings · advanced search filters · notifications · administrative dashboard · dispute management · risk scoring.

**Phase 3 — Physical access infrastructure (reduce manual intervention):** automated gate integrations · IoT device management · ANPR · vehicle registration and matching · hardware access APIs · offline access handling · gate health monitoring. *(Interfaces only in this build.)*

**Phase 4 — Infrastructure platform (programmable physical spaces):** enterprise parking · fleet management · corporate accounts · EV charging marketplace · storage marketplace · loading bay reservations · third-party infrastructure APIs · dynamic pricing · predictive demand analytics. *(Only the advisory prototypes in Section 17 are in scope; the rest is out.)*

Because the implementation plan uses build gates rather than phases, **the whole of Phases 1 and 2 is built** (Gates 0–9); monthly bookings, reviews, payouts, notifications, admin dashboard, disputes, and risk rules are all part of this specification.

### 20.2 Build gates (each ends with tests green, README/CLAUDE.md updated, commit)

| Gate | Scope | Exit criteria |
|---|---|---|
| **G0** | Scaffold: repo layout, docker-compose (db, redis, mailhog, api, worker), config, logging, request IDs, error envelope, health/ready/metrics, Alembic baseline, CI, lint/type checks, import-linter, `CLAUDE.md` | `make up` works from a clean clone; `/healthz` ok; CI green |
| **G1** | Identity (8.1), RBAC dependency layer, audit-log infrastructure, outbox + worker skeleton, rate limiting | Auth flows and RBAC matrix tests pass; audit and immutability tests pass |
| **G2** | Host onboarding (8.2), listings (8.3), image/document uploads, admin verification and moderation endpoints, field encryption | Host → verified → active listing flow tested end-to-end |
| **G3** | Geo discovery (8.4) with PostGIS, filters, ranking, pagination, `search_events`, seed script (≥ 10,000 listings), first frontend pages (landing, search map, listing) | Geo tests pass; search p95 measured |
| **G4** | Availability (8.5), booking creation and lifecycle (8.6), reservation expiry worker, quote and pricing | **Concurrency test (100 parallel) passes**; state-machine tests pass |
| **G5** | Payments (8.7): provider interface, mock provider + mock checkout, webhooks, ledger, refunds, confirmation recovery and reconciliation, checkout page | Webhook/ledger/recovery tests pass |
| **G6** | QR + access (8.8, 8.9): credentials, gates/devices, scan endpoint, entry logs, revocation, override, scanner interface, driver QR display | QR/replay/duplicate tests pass |
| **G7** | Penalties (8.10), notifications (8.13), scheduled jobs (starting soon, overstay), penalty retry job | Penalty and notification tests pass |
| **G8** | Reviews (8.11), earnings/payouts (8.12), risk rules (8.14), disputes + admin console (8.15), metrics summary, Redis caching/locks/rate limiting (Section 13), observability | All module tests pass; Redis-degradation tests pass; load test recorded |
| **G9** | Frontend polish to the reference design (Section 15), accessibility checks, full demo seed and script, README with architecture/ER diagrams (Mermaid), results tables and known limitations, TRACEABILITY complete | Demo script runs end-to-end; every `R` requirement traced to a test |
| **G10 (optional)** | AI track (Section 17) | Each module has an evaluation report and honest labelling |

**Minimum showcase (if time is short): G0–G6 plus the README.** That slice covers the full journey Discover → Book → Pay → Enter → Park → Exit with the concurrency proof, and is the part to put on a resume first.

### 20.3 MVP success metrics (`GET /admin/metrics/summary`, shown on `admin/metrics.html`)

- **Supply:** active parking listings · verified hosts · average capacity per listing · listing activation rate (active ÷ total created).
- **Demand:** search volume (`search_events`) · booking conversion rate (confirmed bookings ÷ booking attempts) · repeat booking rate (users with ≥ 2 bookings ÷ users with ≥ 1) · search-to-booking time (median time from a session's first search to booking creation, by `X-Search-Session`).
- **Revenue:** GMV (sum of captured booking payments) · platform commission · average booking value · revenue per parking spot · penalty revenue.
- **Trust and reliability:** successful QR scans (rate) · failed access attempts · booking conflicts (`BOOKING_CONFLICT` events) · payment failure rate · refund rate · dispute rate · fraud attempts (risk flags).

Metrics accept a date range and return both counts and rates; each has a unit test against a small fixture dataset.

---

## 21. Seed data, demo, README, and definition of done

### 21.1 Seed and demo

`scripts/seed.py` (idempotent) creates: 1 admin, ~20 hosts (verified), ~10,000 listings scattered around a configurable city centre (default: Mumbai, 19.0760° N, 72.8777° E, `SEED_CENTER_LAT/LNG`) with realistic types/features/prices/capacities, ~50 drivers, bookings in every status, reviews, a few disputes and risk flags, and one **demo host with a gate and scanner device** whose key is printed once. Provide `docs/DEMO.md`: a click-by-click script covering the full journey, including an overstay exit and a failed penalty charge that does not block exit.

### 21.2 README must contain

Product summary · architecture diagram (Mermaid: modules, DB, Redis, worker, outbox) · ER diagram (Mermaid) · state-machine diagram · how to run (`make up`, `make seed`, test commands) · design decisions (link to `docs/DECISIONS.md`) · **results tables** (concurrency test outcome, load-test p50/p95/p99 vs targets, coverage, Lighthouse scores) · security notes · the regulatory note on automatic penalty charging · AI-track labelling (if built) · **Known limitations** (honest) · licence.

### 21.3 Definition of done (whole project)

- `make up && make seed` gives a working app at `http://localhost:8000` from a clean clone.
- All gates G0–G9 closed; CI green; no skipped tests without a documented reason.
- Every requirement ID in this document appears in `docs/TRACEABILITY.md` with code and test references, or an explicit "not implemented" with a reason.
- The landing page and main flows match the reference design's structure, typography, and colours.
- No secrets, tokens, or personal data in the repository or logs.

---

## Appendix A — Environment variables (`.env.example`)

```
ENV=development
DATABASE_URL=postgresql+psycopg://parkease:parkease@db:5432/parkease
REDIS_URL=redis://redis:6379/0            # optional; leave empty to run without Redis
JWT_SECRET=change-me
JWT_ACCESS_MINUTES=15
JWT_REFRESH_DAYS=7
FIELD_ENCRYPTION_KEY=change-me            # Fernet key
QR_SECRETS={"k1":"change-me"}
QR_ACTIVE_KID=k1
PAYMENT_PROVIDER=mock                      # mock | razorpay
PAYMENT_POLICY=capture_on_success          # or authorize_then_capture
MOCK_WEBHOOK_SECRET=change-me
MOCK_PENALTY_FAIL=0
SMTP_HOST=mailhog
SMTP_PORT=1025
SMS_PROVIDER=log
PUSH_PROVIDER=stub
STORAGE_DIR=/data/uploads                   # public images; private docs in /data/private
SEED_CENTER_LAT=19.0760
SEED_CENTER_LNG=72.8777
LLM_PROVIDER=                               # empty disables the AI search assistant
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
```

## Appendix B — docker-compose services

`db` (`postgis/postgis` with `btree_gist` enabled by the first migration) · `redis` (`redis:7`) · `mailhog` · `api` (Uvicorn, runs `alembic upgrade head` on start in dev) · `worker` (`python -m app.worker`) · optional profile `observability` (Prometheus, Grafana). Health checks on `db` and `redis`; `api` and `worker` wait for `db`. A named volume for uploads.

## Appendix C — Makefile targets

`up` · `down` · `logs` · `migrate` · `makemigrations name=…` · `seed` · `test` · `test-concurrency` · `lint` · `typecheck` · `load-test` · `eval` · `eval-nl` · `worker`.

## Appendix D — What this build demonstrates (for the owner's resume; do not put in the README verbatim)

Python/FastAPI service design · relational modelling with PostGIS and exclusion constraints · concurrency-safe inventory · idempotent payment webhooks, outbox and reconciliation · immutable ledger and audit design · signed-credential access control with replay protection · Redis caching with graceful degradation · structured logging and Prometheus metrics · test strategy (property-based, concurrency, constraint-level) · CI · accessible vanilla-JS frontend · and, in the optional track, evaluation-driven LLM and ML prototypes. Only claim items that exist and are tested, and quote the real numbers from your README results tables.
