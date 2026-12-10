// checkout.html?booking=<id> (spec 8.7, 11.2): the order summary, how long the space stays
// held, and paying. The page never decides that a payment worked (PAY-R1): it asks the
// server for the booking's status, which changes only when the provider's signed webhook
// arrives. With the mock provider (development), the two buttons play the provider's payment
// page through the dev-only mock gateway.
import { initLayout } from '../layout.js';
import { ApiError, apiAuthed, apiPost } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { VEHICLE_LABELS, formatPaise, plural } from '../format.js';
import { PASS_STATUSES, showPass } from '../pass.js';
import { cancellationText } from '../terms.js';
import { formatPeriod } from '../time.js';

initLayout();

const POLL_MS = 2000;
const POLL_LIMIT = 30; // about a minute, then the driver is told to check back
const PAID = new Set(['CONFIRMED', 'CHECKED_IN', 'COMPLETED']);

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-checkout]'),
  loading: $('[data-loading]'),
  problem: $('[data-problem]'),
  content: $('[data-content]'),
  back: $('[data-back]'),
  backLabel: $('[data-back-label]'),
  title: $('[data-title]'),
  text: $('[data-text]'),
  hold: $('[data-hold]'),
  countdown: $('[data-countdown]'),
  announce: $('[data-announce]'),
  testNote: $('[data-test-note]'),
  actions: $('[data-actions]'),
  pay: $('[data-pay]'),
  fail: $('[data-fail]'),
  status: $('[data-status]'),
  pass: $('[data-pass]'),
  next: $('[data-next]'),
  nextPrimary: $('[data-next-primary]'),
  place: $('[data-place]'),
  address: $('[data-address]'),
  when: $('[data-when]'),
  vehicle: $('[data-vehicle]'),
  space: $('[data-space]'),
  reference: $('[data-reference]'),
  unit: $('[data-unit]'),
  subtotal: $('[data-subtotal]'),
  total: $('[data-total]'),
  cancelTerms: $('[data-cancel-terms]'),
  terms: $('[data-terms]'),
};

const bookingId = new URLSearchParams(window.location.search).get('booking') || '';
let booking = null;
let intent = null;
let countdownTimer = null;

function reference(id) {
  return `PE-${id.slice(0, 8).toUpperCase()}`;
}

function listingUrl() {
  return `listing.html?id=${encodeURIComponent(booking.listing.id)}`;
}

function showProblem(message) {
  dom.loading.hidden = true;
  dom.content.hidden = true;
  dom.problem.textContent = message;
  dom.problem.hidden = false;
  dom.main.setAttribute('aria-busy', 'false');
}

function renderSummary() {
  const price = booking.price;
  dom.place.textContent = booking.listing.title;
  dom.address.textContent = booking.listing.formatted_address || '';
  dom.when.textContent = formatPeriod(booking.start_time, booking.end_time);
  dom.vehicle.textContent = VEHICLE_LABELS[booking.vehicle_type] || booking.vehicle_type;
  dom.space.textContent = `Space ${booking.slot_index}`;
  dom.reference.textContent = reference(booking.id);
  dom.unit.textContent = `${formatPaise(price.unit_price_paise)} × ${plural(price.units, price.unit)}`;
  dom.subtotal.textContent = formatPaise(price.amount_paise);
  dom.total.textContent = formatPaise(price.amount_paise);
  dom.cancelTerms.textContent = cancellationText(booking.cancellation);
  dom.back.href = listingUrl();
  dom.backLabel.textContent = 'Back to the space';
}

function stopCountdown() {
  window.clearInterval(countdownTimer);
  countdownTimer = null;
}

// One of the page's states: what the heading says, what follows it, and the way on.
function showState({ title, text, next = null, focus = true, terms = false }) {
  stopCountdown();
  dom.terms.hidden = !terms; // cancellation terms matter only to a live booking
  dom.pass.hidden = true;
  dom.hold.hidden = true;
  dom.actions.hidden = true;
  dom.testNote.hidden = true;
  dom.status.textContent = '';
  dom.title.textContent = title;
  dom.text.textContent = text;
  dom.next.hidden = !next;
  if (next) {
    dom.nextPrimary.textContent = next.label;
    dom.nextPrimary.href = next.href;
  }
  if (focus) dom.title.focus();
}

async function refundNote() {
  if (!booking.payment_id) return '';
  try {
    const payment = await apiAuthed('GET', `/payments/${encodeURIComponent(booking.payment_id)}`);
    if (payment.refunded_paise > 0) {
      return ` ${formatPaise(payment.refunded_paise)} has been refunded to you.`;
    }
    if (payment.status === 'CAPTURED') return ' Your refund is on its way.';
  } catch {
    // The note is extra: leave it out if it cannot be read.
  }
  return '';
}

async function showOutcome({ focus = true } = {}) {
  const status = booking.status;
  if (PAID.has(status)) {
    showState({
      title: 'You are booked',
      text: `Payment received. ${booking.listing.title} is yours for ${formatPeriod(booking.start_time, booking.end_time)}. Keep the reference ${reference(booking.id)}.`,
      next: { label: 'My bookings', href: 'bookings.html' },
      focus,
      terms: true,
    });
    if (PASS_STATUSES.has(status)) await showPass(dom.pass, booking.id); // QR-F1
  } else if (status === 'FAILED') {
    showState({
      title: 'Your payment did not go through',
      text: 'Nothing was charged, and the space has been released. You can try again with a new booking.',
      next: { label: 'Book again', href: listingUrl() },
      focus,
    });
  } else if (status === 'EXPIRED') {
    showState({
      title: 'Your hold has ended',
      text: `The space was held for you while you paid, and that time is up.${await refundNote()} If it is still free, you can book it again.`,
      next: { label: 'Book again', href: listingUrl() },
      focus,
    });
  } else if (status === 'CANCELLED') {
    showState({
      title: 'This booking was cancelled',
      text: `It can no longer be paid.${await refundNote()}`,
      next: { label: 'Book again', href: listingUrl() },
      focus,
    });
  }
}

function tick() {
  const left = new Date(intent.reserved_until).getTime() - Date.now();
  if (left <= 0) {
    stopCountdown();
    dom.countdown.textContent = '0:00';
    dom.actions.hidden = true;
    dom.announce.textContent = 'Your hold has ended.';
    pollUntilSettled({ expectEnd: true });
    return;
  }
  const seconds = Math.ceil(left / 1000);
  dom.countdown.textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  if (seconds === 120) dom.announce.textContent = 'Two minutes left to pay.';
}

function showPayState() {
  dom.title.textContent = 'Pay for your booking';
  dom.text.textContent = 'Pay now to confirm it. Until then the space is held for you, and nobody else can book it.';
  dom.next.hidden = true;
  dom.hold.hidden = false;
  tick();
  countdownTimer = window.setInterval(tick, 1000);
  if (intent.mock_gateway) {
    dom.testNote.hidden = false;
    dom.pay.textContent = `Pay ${formatPaise(intent.amount_paise)}`;
    dom.actions.hidden = false;
  } else {
    dom.status.textContent = 'Payments are not available on this server yet.';
  }
}

async function readBooking() {
  booking = await apiAuthed('GET', `/bookings/${encodeURIComponent(bookingId)}`);
  return booking;
}

// The provider's answer reaches the server by webhook; this asks the server how it went.
// Once it is confirmed, the page shows the booking's QR entry pass.
async function pollUntilSettled({ expectEnd = false } = {}) {
  for (let attempt = 0; attempt < POLL_LIMIT; attempt += 1) {
    try {
      await readBooking();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        window.location.assign(loginUrl());
        return;
      }
    }
    if (booking.status !== 'PENDING') {
      dom.main.setAttribute('aria-busy', 'false');
      await showOutcome();
      return;
    }
    if (expectEnd && attempt === 0) {
      dom.status.textContent = 'Checking your booking…';
    }
    await new Promise((resolve) => { window.setTimeout(resolve, POLL_MS); });
  }
  dom.main.setAttribute('aria-busy', 'false');
  dom.status.textContent = expectEnd
    ? 'Your hold has ended. Refresh this page in a moment to see the booking.'
    : 'We are still waiting for the payment provider. Refresh this page in a moment.';
}

async function complete(outcome) {
  dom.pay.disabled = true;
  dom.fail.disabled = true;
  dom.status.textContent = 'Processing your payment…';
  dom.main.setAttribute('aria-busy', 'true');
  try {
    // The dev-only mock gateway stands in for the provider's page: it reports the outcome to
    // ParkEase through a signed webhook (spec 11.2).
    await apiPost(`/dev/mock-gateway/${encodeURIComponent(intent.provider_transaction_id)}/complete?outcome=${outcome}`, {});
  } catch (error) {
    dom.status.textContent = error.message;
    dom.pay.disabled = false;
    dom.fail.disabled = false;
    dom.main.setAttribute('aria-busy', 'false');
    return;
  }
  dom.status.textContent = 'Waiting for the payment provider to confirm…';
  await pollUntilSettled();
}

async function start() {
  if (!bookingId) {
    showProblem('There is no booking to pay for here. Find a space and reserve it first.');
    return;
  }
  if (!signedInUser()) {
    window.location.replace(loginUrl());
    return;
  }
  try {
    await readBooking();
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.replace(loginUrl());
      return;
    }
    showProblem(error.status === 404
      ? 'We could not find this booking on your account.'
      : error.message);
    return;
  }
  renderSummary();
  dom.loading.hidden = true;
  dom.content.hidden = false;
  if (booking.status !== 'PENDING') {
    dom.main.setAttribute('aria-busy', 'false');
    await showOutcome({ focus: false });
    return;
  }
  try {
    intent = await apiAuthed('POST', '/payments/intents', { body: { booking_id: booking.id } });
  } catch (error) {
    dom.main.setAttribute('aria-busy', 'false');
    if (error.code === 'INVALID_TRANSITION') {
      // The hold ended a moment ago: show the booking as it now is.
      await pollUntilSettled({ expectEnd: true });
      return;
    }
    showState({ title: 'Pay for your booking', text: error.message, focus: false });
    return;
  }
  dom.main.setAttribute('aria-busy', 'false');
  if (intent.status === 'PENDING' || intent.status === 'CREATED') {
    showPayState();
  } else {
    await pollUntilSettled(); // paid already: the booking is being confirmed
  }
}

dom.pay.addEventListener('click', () => complete('success'));
dom.fail.addEventListener('click', () => complete('failure'));

start();
