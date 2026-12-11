// bookings.html: the driver's bookings, newest first, each with its status. A confirmed or
// parked booking opens its QR entry pass in a dialog (QR-F1). A booking left late shows its
// late fee and whether it was charged, is still due, or was waived (PEN-F7). Cancelling,
// reviews and disputes arrive with later gates.
import { initLayout } from '../layout.js';
import { ApiError, apiAuthed } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { VEHICLE_LABELS, formatPaise } from '../format.js';
import { PASS_STATUSES, bookingReference, showPass } from '../pass.js';
import { formatDateTime, formatPeriod } from '../time.js';

initLayout({ current: 'bookings' });

const PAGE_SIZE = 20;
const STATUS_LABELS = {
  PENDING: 'Awaiting payment',
  CONFIRMED: 'Confirmed',
  CHECKED_IN: 'Parked',
  COMPLETED: 'Completed',
  CANCELLED: 'Cancelled',
  EXPIRED: 'Hold ended',
  FAILED: 'Payment failed',
};

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-bookings]'),
  loading: $('[data-loading]'),
  problem: $('[data-problem]'),
  empty: $('[data-empty]'),
  list: $('[data-list]'),
  more: $('[data-more]'),
  moreButton: $('[data-more-button]'),
  dialog: $('[data-dialog]'),
  dialogTitle: $('[data-dialog-title]'),
  dialogWhen: $('[data-dialog-when]'),
  dialogPass: $('[data-dialog-pass]'),
  dialogClose: $('[data-dialog-close]'),
};

let loaded = 0;
let total = 0;
let opener = null;
let fees = null; // booking id -> its late-fee payment, read once when a card needs it

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function openPass(booking, button) {
  opener = button;
  dom.dialogTitle.textContent = booking.listing.title;
  dom.dialogWhen.textContent = formatPeriod(booking.start_time, booking.end_time);
  dom.dialog.showModal();
  showPass(dom.dialogPass, booking.id);
}

function action(booking) {
  if (PASS_STATUSES.has(booking.status)) {
    const button = element('button', 'button booking-card__action', 'Show entry pass');
    button.type = 'button';
    button.addEventListener('click', () => openPass(booking, button));
    return button;
  }
  if (booking.status === 'PENDING') {
    const link = element('a', 'button booking-card__action', 'Finish paying');
    link.href = `checkout.html?booking=${encodeURIComponent(booking.id)}`;
    return link;
  }
  const link = element('a', 'text-button booking-card__action', 'View the space');
  link.href = `listing.html?id=${encodeURIComponent(booking.listing.id)}`;
  return link;
}

// What the driver needs to know about a late fee: its amount and where its collection stands.
function feeState(booking) {
  const fee = fees?.get(booking.id);
  if (!fee || fee.status === 'CREATED' || fee.status === 'PENDING') {
    return { tone: 'due', text: 'Being charged to your payment method.' };
  }
  if (fee.collection_status === 'COLLECTED') {
    return { tone: 'done', text: 'Charged to your payment method.' };
  }
  if (fee.collection_status === 'WAIVED') return { tone: 'done', text: 'Waived: you owe nothing.' };
  if (fee.next_retry_at) {
    return {
      tone: 'due',
      text: `Still due. We couldn't charge your payment method; we'll try again ${formatDateTime(fee.next_retry_at)}.`,
    };
  }
  return { tone: 'due', text: "Still due. We couldn't charge your payment method; our team will contact you." };
}

function feeLine(booking) {
  const { tone, text } = feeState(booking);
  const line = element('p', `booking-card__fee booking-card__fee--${tone}`);
  const label = element('strong', 'booking-card__fee-label', `Late fee ${formatPaise(booking.late_fee_paise)}`);
  line.append(label, document.createTextNode(` ${text}`));
  return line;
}

function card(booking) {
  const item = element('li', 'booking-card');
  const top = element('div', 'booking-card__top');
  const title = element('h2', 'booking-card__title', booking.listing.title);
  const chip = element(
    'span',
    `status-chip status-chip--${booking.status.toLowerCase().replace('_', '-')}`,
    STATUS_LABELS[booking.status] || booking.status,
  );
  top.append(title, chip);

  const when = element('p', 'booking-card__when', formatPeriod(booking.start_time, booking.end_time));
  const facts = element('p', 'booking-card__facts');
  facts.textContent = [
    bookingReference(booking.id),
    VEHICLE_LABELS[booking.vehicle_type] || booking.vehicle_type,
    formatPaise(booking.price.amount_paise),
  ].join(' · ');
  const address = element('p', 'booking-card__address', booking.listing.formatted_address || '');
  item.append(top, when, address, facts);
  if (booking.late_fee_paise > 0) item.append(feeLine(booking));
  item.append(action(booking));
  return item;
}

function showProblem(message) {
  dom.loading.hidden = true;
  dom.problem.textContent = message;
  dom.problem.hidden = false;
  dom.main.setAttribute('aria-busy', 'false');
}

// The driver's late-fee payments (the newest 100), keyed by booking. Without them the cards
// still show each fee, only not its state.
async function loadFees() {
  try {
    const page = await apiAuthed('GET', '/payments', { params: { payment_type: 'PENALTY', limit: 100 } });
    fees = new Map(page.items.map((payment) => [payment.booking_id, payment]));
  } catch {
    fees = new Map();
  }
}

async function loadPage() {
  const page = await apiAuthed('GET', '/bookings', { params: { limit: PAGE_SIZE, offset: loaded } });
  if (fees === null && page.items.some((booking) => booking.late_fee_paise > 0)) await loadFees();
  total = page.total;
  loaded += page.items.length;
  dom.list.append(...page.items.map(card));
  dom.list.hidden = loaded === 0;
  dom.empty.hidden = loaded !== 0;
  dom.more.hidden = loaded >= total;
}

async function start() {
  if (!signedInUser()) {
    window.location.replace(loginUrl());
    return;
  }
  try {
    await loadPage();
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.replace(loginUrl());
      return;
    }
    showProblem(error.message);
    return;
  }
  dom.loading.hidden = true;
  dom.main.setAttribute('aria-busy', 'false');
}

dom.moreButton.addEventListener('click', async () => {
  dom.moreButton.disabled = true;
  const firstNew = loaded;
  try {
    await loadPage();
    const next = dom.list.children[firstNew];
    if (next) next.querySelector('.booking-card__action')?.focus();
  } catch (error) {
    dom.problem.textContent = error.message;
    dom.problem.hidden = false;
  } finally {
    dom.moreButton.disabled = false;
  }
});

dom.dialogClose.addEventListener('click', () => dom.dialog.close());
// A click on the backdrop (outside the panel) closes the dialog too.
dom.dialog.addEventListener('click', (event) => {
  if (event.target === dom.dialog) dom.dialog.close();
});
dom.dialog.addEventListener('close', () => {
  dom.dialogPass.replaceChildren();
  if (opener) opener.focus();
});

start();
