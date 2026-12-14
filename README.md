# ParkEase

**Find a parking space, book it in advance, and drive in with a QR pass.**

**Live demo:** [parkease-nu-vert.vercel.app](https://parkease-nu-vert.vercel.app). It runs on
free plans, so the first visit after a quiet spell can take about a minute while the API wakes
up. Payments are simulated: no real money moves.

ParkEase is a parking marketplace with built-in gate access. Drivers find parking on a map,
book a time slot and pay online. Hosts list their spaces and get paid, and a guard at the gate
checks drivers in and out by scanning a signed QR code.

## Overview

In busy cities, drivers circle the block looking for parking, while driveways, society lots
and commercial car parks sit empty for part of the day. ParkEase connects the two: hosts list
spaces with their own prices and opening hours, and drivers book them for exactly the time
they need.

A driver searches the map for spaces free at a chosen time, sees a live price, reserves the
space and pays at checkout. A paid booking comes with a signed QR entry pass. At the gate, the
host's guard scans it with a phone to record entry and exit. If the driver stays past the
booking, the late fee is charged automatically, and the host's earnings are paid out on a
schedule.

ParkEase is a modular FastAPI application on PostgreSQL with PostGIS. A background worker
handles payments, refunds, notifications and scheduled jobs, and an admin console covers host
verification, moderation, disputes and risk review. It was built from a detailed technical
specification, with each requirement traced to code and tests.

## Key features

**Drivers**
- Search by area (suggested as you type), landmark, pincode, current location or visible map
  area, by type and time, as a list or on a map, showing only spaces free at the chosen time
- Live price quotes, and a short hold on the space during checkout so nobody else can take it
- A QR entry pass for every confirmed booking, with booking history
- Cancellation with the refund shown before you confirm
- Ratings and reviews, problem reports, and in-app notifications

**Hosts**
- Verification with identity documents; bank and identity numbers are stored encrypted
- Listings with photos, pricing, opening hours and blocked dates
- Bookings, gates, scanner devices and access logs for each listing
- An earnings dashboard and scheduled payouts

**Gate access**
- The guard's phone scans the pass with its camera, or the code is typed in
- Signed, revocable passes, with entry and exit times recorded
- Automatic late fees for overstays, and manual overrides for the host or an admin

**Admins**
- Host verification, listing moderation and reported reviews
- Bookings, payments, late fees, payouts and disputes
- Risk flags, access logs, an audit log, platform settings and metrics

**Payments (simulated)**
- A mock payment provider with signed webhooks, an append-only ledger, refunds and payouts.
  Checkout can simulate a successful or a failed payment.

## Screenshots

No screenshots are in the repository yet. To see every screen, run the project locally and
follow the [demo guide](docs/DEMO.md), a 15–20 minute walkthrough as a driver, a guard, a host
and an admin.

## Tech stack

| Area | Technologies |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy 2, Alembic |
| Data | PostgreSQL 16 with PostGIS, Redis 7 (optional: caching, locks and rate limits) |
| Frontend | HTML, CSS and JavaScript (ES modules, no build step), Leaflet with OpenStreetMap, jsQR |
| Security | Argon2id passwords, short-lived JWT access tokens, Fernet field encryption, HMAC-signed QR passes and webhooks |
| Operations | Docker Compose, a background worker with a transactional outbox, Prometheus metrics, Mailpit for development email |
| Quality | pytest and Hypothesis against real PostgreSQL and Redis, Ruff, strict mypy, import-linter, GitHub Actions |

## Getting started

You need a Docker runtime with Docker Compose and `make`. To run the tests, you also need
Python 3.12.

```bash
git clone https://github.com/Samiyakhan456/ParkEase.git
cd ParkEase
make up      # creates .env with your own secrets, then starts the database, Redis, Mailpit, API and worker
make seed    # demo data: 20 hosts, 10,000 listings around Mumbai, demo accounts and four weeks of activity
make demo    # asks for one password for the three demo accounts
```

| What | Address |
|---|---|
| The app | http://localhost:8000 |
| API docs (Swagger UI) | http://localhost:8000/docs |
| Development email and text messages (Mailpit) | http://localhost:8025 |

The demo accounts are `demo.driver@parkease.test`, `demo.host@parkease.test` and
`demo.admin@parkease.test`, with the password you chose at `make demo`. If port 8000 is
taken, use `API_PORT=8001 make up`. To open the app from another device on the same Wi-Fi, start
it with `API_BIND=0.0.0.0 make up` and browse to `http://<this computer's IP>:8000` (plain HTTP:
the camera and "use my location" work only on the computer running it).

```bash
make venv    # once: a virtual environment with the development tools
make check   # lint, type checks, module boundaries and the full test suite
make down    # stop the stack (your data is kept)
```

`make help` lists every command. For more detail, see the [demo guide](docs/DEMO.md), the
[technical specification](ParkEase_Technical_Specification.md), the
[design decisions](docs/DECISIONS.md) and the [requirements traceability](docs/TRACEABILITY.md).

## Deployment (demo)

The live demo, [parkease-nu-vert.vercel.app](https://parkease-nu-vert.vercel.app), runs on
free plans (decision D91):

- **Vercel** serves the pages in `frontend/` (`vercel.json`) and forwards `/api` and `/media`
  to the API, so the site works from one address.
- **Render** runs the API, the worker and PostgreSQL with PostGIS from `render.yaml`. One web
  service applies the migrations, starts the API, seeds the demo data on its first start, and
  runs the worker beside it (`scripts/render_start.sh`). Render generates every secret; the
  only value typed by hand is `DEMO_PASSWORD`, the password of the three demo accounts.
- `DEMO_PAYMENTS=true` keeps the mock checkout on in production. No real money can move.
- Free-plan limits: the API sleeps after 15 idle minutes, so the first visit after a quiet
  spell takes about a minute. Uploaded photos are lost when the service restarts. Email and
  SMS are not delivered. The free database expires 30 days after it was created unless it is
  upgraded.

## Important notes

- **Payments are simulated.** ParkEase uses a mock payment provider and a mock payout provider.
  No real money is charged, refunded or paid out, and no card details are collected. Late fees
  are charged automatically to a saved payment method, which is regulated in India: check the
  card-on-file and recurring-payment rules before any real-money use.
- **Messages are not delivered.** Email and text messages, such as phone codes and password
  resets, are captured by Mailpit in development and never sent to anyone.
- **The demo data is synthetic.** Hosts, addresses, reviews and bookings are generated. The
  footer's Terms, Privacy and Contact pages say that this is a demo without legal terms.
- **Other limits:**
  - Barriers are opened by hand: the hardware controller is only an interface.
  - Uploads are stored on local disk.
  - Push notifications are a stub.
  - Place search and map tiles use OpenStreetMap's public services, which are meant for light
    use only.
  - The scanner's camera needs HTTPS or `localhost`.

## License

[MIT](LICENSE). The libraries in `frontend/vendor/` keep their own licences
([details](frontend/vendor/README.md)).
