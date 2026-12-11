# ParkEase demo script

A 15–20 minute walk through ParkEase as a driver, a guard at the gate, a host and an admin, on
the seeded data. Everything is synthetic: people, addresses, reviews and payments (the mock
gateway moves no money). Email and text messages go to Mailpit, not to anyone.

Commands assume port 8000. If 8000 is taken on your machine, put `API_PORT=8001` in front of
every `make` command and use port 8001 in every address below.

## Before you start

1. Start Docker (`colima start` if you use Colima), then the stack: `make up`.
2. `make seed`. The first run takes a few minutes: 20 hosts, 10,000 listings around Mumbai,
   the demo accounts and four weeks of activity. At the end it prints
   **the scanner key for the demo gate, once**. Copy it for part 2. If you lose it, sign in as
   the demo host, open **Gates and scanners**, and add a scanner to **Main gate**: the new key
   is shown once.
3. `make demo`. Type a password (10 characters or more, hidden as you type) twice. It becomes
   the password of the three demo accounts below and is stored nowhere else. `make demo` also
   parks the demo driver's car at the demo listing, 40 minutes past the end of its booking.
   Run it again whenever you want a fresh overstay (type the same password, or a new one).
4. Open http://localhost:8000 for ParkEase and http://localhost:8025 for Mailpit.

| Who | Email | What they have |
|---|---|---|
| Driver: Rohan Mehta | `demo.driver@parkease.test` | Past bookings (one late, one cancelled), an upcoming booking, and the car parked past its booking |
| Host: Kavya Iyer | `demo.host@parkease.test` | "Covered basement parking near the BKC main road" (4 spaces), a gate called Main gate with a scanner called Guard phone, four weeks of bookings, reviews and payouts |
| Admin | `demo.admin@parkease.test` | The whole console: metrics, risk flags, disputes, late fees, payouts, settings |

What else the seed made: about 50 drivers (they cannot sign in), bookings in every status
(waiting for payment, confirmed, parked, completed, cancelled with refund, expired unpaid,
payment refused, no-show), late fees, reviews (one reported), three disputes (open, being
looked into, resolved with a refund), weekly payouts every Monday, and risk flags raised by the
real rules: the same booking made again and again, cards refused three times in half an hour,
five unreadable passes at the demo gate, and a driver who cancels most bookings.

## 1. Driver: find a space and book it (Rohan)

1. **Log in** as `demo.driver@parkease.test`.
2. **Find parking**, type **Bandra Kurla Complex** in "Area, landmark or pincode" and press
   Enter. (Place search uses OpenStreetMap's geocoder; with `GEOCODER=none`, use the map.)
3. The first result is **Covered basement parking near the BKC main road**, about 50 m away.
   Its page shows the prices, the features and 20-odd reviews from seeded drivers, each with a
   **Report** button.
4. Choose a time, for example tomorrow 10:00 to 12:00. The box shows the price, the free
   spaces and the cancellation terms for that time. **Reserve and pay**.
5. Checkout holds the space for 10 minutes. It is a test checkout: **Pay ₹120** confirms the
   booking (**Simulate a failed payment** shows the other ending). The page then shows the
   entry pass, and Mailpit has the confirmation email.
6. **My bookings**: **Cancel booking** shows the refund before you confirm: the full price up
   to 2 hours before the start, half of it after that. Confirm, and the booking shows as
   cancelled; the email is in Mailpit.

## 2. Guard: a late exit at the gate

1. In a second browser window, open http://localhost:8000/scanner/ and enter the scanner key
   from `make seed`. Choose **Exit**.
2. As Rohan, open **My bookings**. The top booking is **Parked**, and its end time has passed.
   Press **Show entry pass**.
3. Show the pass to the scanner. With one laptop: photograph the QR code on the screen with a
   phone, press **Start camera** on the scanner and hold the phone up to the laptop's camera.
   A USB barcode reader works too: it types into **Type or paste a pass instead**.
4. The scanner shows **Access granted** and the late fee, for example "Overstay: 32.98 minutes
   past the grace period. Fee ₹150, charged to the driver." Fees count in 15-minute blocks
   after 10 minutes of grace, ₹50 a block; the **Fees and penalties** page has the current
   rates.
5. Back in **My bookings**, the booking is completed and the late fee is being charged to the
   payment method used for the booking. The worker collects it within a minute: the card then
   says "Charged to your payment method", and Mailpit has the email.

## 3. A late fee the card refuses

The gate never waits for a late fee: a refused charge leaves the fee owed, for the team to
retry or waive.

1. Restart with the mock refusing late-fee charges: `MOCK_PENALTY_FAIL=true make up`.
2. `make demo` (same password) to park a new overstayed car, then scan it out as in step 2.
3. The gate opens as before. Within a minute Rohan's booking says "Still due. We couldn't
   charge your payment method; we'll try again" at a time half an hour later.
4. Sign in as `demo.admin@parkease.test`, open **Payments**, then **Late fees**, filter
   **Still owed**, and open the fee. **Try to collect now** fails while the flag is on;
   **Waive it** (with a reason) clears it. A fee whose automatic attempts have all failed
   moves to **Needs attention**.
5. `make up` again (the flag is off by default) and **Try to collect now** on another owed
   fee: it is collected.

## 4. Host (Kavya)

Sign in as `demo.host@parkease.test`.

1. **Dashboard**: money ready for payout, drivers parked now and still to arrive, occupancy,
   and the latest bookings.
2. **Bookings**: every booking at the listing, with its status.
3. **Access logs**: every scan at Main gate, newest first. One entry is **Let in by hand**: the
   guard let Rohan in because his phone was flat (the reason is in the entry).
4. **Earnings**: money earned, held and paid, and the weekly payouts (Mondays from 10:00).
5. **Gates and scanners**: Main gate and its scanner. Adding a scanner shows its key once.
6. **Listings**: edit the listing, its prices and its availability (close it for a day).

## 5. Admin

Sign in as `demo.admin@parkease.test`.

1. **Overview** and **Metrics**: bookings, revenue, occupancy and busy areas, by period.
2. **Risk**: the flags the rules raised over the four weeks (see "What else the seed made"
   above). Open one to see what triggered it; confirm or dismiss it with a note. Nothing is
   suspended automatically.
3. **Disputes**: open the one that is **Open**, read both sides, and resolve it with a partial
   refund. The host's earnings from that booking are held until then.
4. **Listings**, tab **Reported reviews**: the review another driver reported. Hide it, or
   keep it up.
5. **Payments**: payments with their webhooks and ledger entries, refunds, late fees and
   payouts. **Pay hosts now** runs the payout run early.
6. **Settings**: the booking, cancellation and late-fee rules. Changes apply to new bookings.
7. **Audit log**: every admin and system action. Seeded entries carry the time the seed ran,
   not the replayed time, because the database stamps them.

## Starting again

- `make demo` again gives a fresh overstay; nothing else changes.
- To wipe everything and start from scratch (this deletes all data in the local database):
  `docker compose down -v`, then `make up`, `make seed`, `make demo`.

## Limits of the demo

- Payments are the mock gateway's: no card details, no money.
- Seeded hosts and drivers have no usable password; only the three demo accounts sign in.
- Seeded audit entries show the seed's time (see Admin step 7).
- `make seed` runs the activity once. Later runs add nothing and print no scanner key.
