// bookings.html: the driver's bookings, newest first, each with its status. A confirmed or
// parked booking opens its QR entry pass in a dialog (QR-F1). A booking left late shows its
// late fee and whether it was charged, is still due, or was waived (PEN-F7). A completed stay
// can be rated once (REV-F1), and a paid booking can be reported as a problem up to 7 days
// after it ends (spec 8.15 disputes); the card then shows where the report stands. A booking
// not yet started can be cancelled (BOOK-F6): the dialog first shows what cancelling now
// refunds under the booking's own terms, read afresh from the server.
import { initLayout } from '../layout.js';
import { ApiError, apiAuthed } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { VEHICLE_LABELS, formatPaise } from '../format.js';
import { PASS_STATUSES, bookingReference, showPass } from '../pass.js';
import { formatDate, formatDateTime, formatPeriod } from '../time.js';
import { cancellationText } from '../terms.js';
import { confirmAction, toast } from '../ui.js';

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

// Problems can be reported about a paid booking until 7 days after it ends (the server checks).
const DISPUTABLE = new Set(['CONFIRMED', 'CHECKED_IN', 'COMPLETED', 'CANCELLED']);
const ACTIVE_DISPUTE = new Set(['OPEN', 'UNDER_REVIEW']);
const DISPUTE_WINDOW_MS = 7 * 24 * 60 * 60 * 1000;
const RATING_WORDS = ['', 'Poor', 'Fair', 'Good', 'Very good', 'Excellent'];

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
  reviewDialog: $('[data-review-dialog]'),
  reviewForm: $('[data-review-form]'),
  reviewPlace: $('[data-review-place]'),
  reviewComment: $('#review-comment'),
  reviewMessage: $('[data-review-message]'),
  reviewSubmit: $('[data-review-submit]'),
  stars: $('[data-stars]'),
  starsLabel: $('[data-stars-label]'),
  disputeDialog: $('[data-dispute-dialog]'),
  disputeForm: $('[data-dispute-form]'),
  disputePlace: $('[data-dispute-place]'),
  disputeReason: $('#dispute-reason'),
  disputeMessage: $('[data-dispute-message]'),
  disputeSubmit: $('[data-dispute-submit]'),
};

let loaded = 0;
let total = 0;
let opener = null;
let fees = null; // booking id -> its late-fee payment, read once when a card needs it
let reviews = null; // booking id -> the driver's review of it
let disputes = null; // booking id -> the newest problem report about it
let editing = null; // { booking, item, opener } while a review or report form is open
let focusAfter = null; // where focus goes when a form closes after it was sent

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

function reviewable(booking) {
  return booking.status === 'COMPLETED' && reviews !== null && !reviews.has(booking.id);
}

function reportable(booking) {
  const dispute = disputes?.get(booking.id);
  return DISPUTABLE.has(booking.status)
    && disputes !== null
    && !(dispute && ACTIVE_DISPUTE.has(dispute.status))
    && Date.now() <= new Date(booking.end_time).getTime() + DISPUTE_WINDOW_MS;
}

function reviewNote(booking) {
  const review = reviews?.get(booking.id);
  if (!review) return null;
  let text = `You rated this stay ${review.rating} out of 5 (${RATING_WORDS[review.rating].toLowerCase()}).`;
  if (review.status === 'HIDDEN') text += ' Our team has hidden your review from the space\'s page.';
  return element('p', 'booking-card__note', text);
}

function disputeNote(booking) {
  const dispute = disputes?.get(booking.id);
  if (!dispute) return null;
  const note = element('div', `booking-card__report booking-card__report--${dispute.status.toLowerCase().replace('_', '-')}`);
  const heading = {
    OPEN: `Problem reported on ${formatDate(dispute.created_at)}`,
    UNDER_REVIEW: 'Our team is looking into your report',
    RESOLVED: 'Your report was resolved',
    REJECTED: 'Your report was closed',
  }[dispute.status];
  note.append(element('strong', 'booking-card__report-title', heading));
  if (ACTIVE_DISPUTE.has(dispute.status)) {
    note.append(element('p', '', 'We will reply here and by email.'));
  } else {
    if (dispute.resolution) note.append(element('p', '', dispute.resolution));
    if (dispute.refund_paise > 0) {
      note.append(element('p', '', `A refund of ${formatPaise(dispute.refund_paise)} is on its way to your payment method.`));
    }
  }
  return note;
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
  const notes = [reviewNote(booking), disputeNote(booking)].filter(Boolean);
  item.append(...notes);

  const actions = element('div', 'booking-card__actions');
  if (reviewable(booking)) {
    const rate = element('button', 'button booking-card__action', 'Rate your stay');
    rate.type = 'button';
    rate.addEventListener('click', () => openReview(booking, item, rate));
    actions.append(rate);
  }
  actions.append(action(booking));
  if (booking.refund_if_cancelled_paise !== null && booking.refund_if_cancelled_paise !== undefined) {
    const cancel = element('button', 'text-button text-button--danger', 'Cancel booking');
    cancel.type = 'button';
    cancel.addEventListener('click', () => openCancel(booking, item, cancel));
    actions.append(cancel);
  }
  if (reportable(booking)) {
    const report = element('button', 'text-button', 'Report a problem');
    report.type = 'button';
    report.addEventListener('click', () => openReport(booking, item, report));
    actions.append(report);
  }
  item.append(actions);
  return item;
}

// ---------- cancelling (BOOK-F6, BOOK-R7) ----------

function refundText(booking) {
  const refund = booking.refund_if_cancelled_paise;
  const paid = booking.price.amount_paise;
  if (booking.status === 'PENDING') {
    return 'You have not paid for this booking, so there is nothing to refund. The space is released at once.';
  }
  if (refund >= paid) return `You get a full refund of ${formatPaise(refund)} to your payment method.`;
  if (refund > 0) return `You get ${formatPaise(refund)} back of the ${formatPaise(paid)} you paid.`;
  return `You get no refund of the ${formatPaise(paid)} you paid.`;
}

// The card is drawn again from the cancelled booking and takes the focus.
function redraw(item, booking) {
  const fresh = card(booking);
  item.replaceWith(fresh);
  fresh.tabIndex = -1;
  fresh.focus();
}

async function openCancel(booking, item, button) {
  let current;
  button.disabled = true;
  try {
    current = await apiAuthed('GET', `/bookings/${booking.id}`);
  } catch (error) {
    toast(error.message, { tone: 'error' });
    button.disabled = false;
    return;
  }
  button.disabled = false;
  if (current.refund_if_cancelled_paise === null) {
    toast('This booking can no longer be cancelled.', { tone: 'error' });
    redraw(item, current);
    return;
  }
  const refund = element('p', 'form-dialog__text form-dialog__emphasis', refundText(current));
  const terms = element('p', 'form-dialog__text muted', cancellationText(current.cancellation));
  const cancelled = await confirmAction({
    title: 'Cancel this booking?',
    text: place(current),
    content: current.status === 'PENDING' ? [refund] : [refund, terms],
    confirmLabel: 'Cancel booking',
    cancelLabel: 'Keep booking',
    destructive: true,
    onConfirm: () => apiAuthed('POST', `/bookings/${booking.id}/cancel`, { body: {} }),
  });
  if (!cancelled) return;
  redraw(item, cancelled);
  toast(cancelled.refund_paise > 0
    ? `Booking cancelled. ${formatPaise(cancelled.refund_paise)} is on its way to your payment method.`
    : 'Booking cancelled');
}

// ---------- rating a stay (REV-F1) and reporting a problem (disputes) ----------

function place(booking) {
  return `${booking.listing.title} · ${formatPeriod(booking.start_time, booking.end_time)}`;
}

function showStars() {
  const rating = Number(new FormData(dom.reviewForm).get('rating')) || 0;
  for (const [index, star] of [...dom.stars.querySelectorAll('.stars__star')].entries()) {
    star.classList.toggle('stars__star--on', index < rating);
  }
  dom.starsLabel.textContent = rating ? `${rating} of 5: ${RATING_WORDS[rating]}` : 'Choose 1 to 5 stars';
}

function setMessage(target, text, field) {
  target.textContent = text;
  if (field) field.setAttribute('aria-invalid', text ? 'true' : 'false');
}

function openReview(booking, item, opener) {
  editing = { booking, item, opener };
  dom.reviewForm.reset();
  showStars();
  setMessage(dom.reviewMessage, '');
  dom.reviewPlace.textContent = place(booking);
  dom.reviewDialog.showModal();
}

function openReport(booking, item, opener) {
  editing = { booking, item, opener };
  dom.disputeForm.reset();
  setMessage(dom.disputeMessage, '', dom.disputeReason);
  dom.disputePlace.textContent = place(booking);
  dom.disputeDialog.showModal();
}

// The card is drawn again with its new note, which takes the focus when the dialog closes.
function finish(dialog) {
  const { booking, item } = editing;
  const fresh = card(booking);
  item.replaceWith(fresh);
  focusAfter = fresh.querySelector('.booking-card__note, .booking-card__report') || fresh;
  focusAfter.tabIndex = -1;
  dialog.close();
}

async function send(button, request) {
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  try {
    return await request();
  } finally {
    button.disabled = false;
    button.removeAttribute('aria-busy');
  }
}

dom.stars.addEventListener('change', () => {
  showStars();
  setMessage(dom.reviewMessage, '');
});

dom.reviewForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const rating = Number(new FormData(dom.reviewForm).get('rating'));
  if (!rating) {
    setMessage(dom.reviewMessage, 'Choose a rating from 1 to 5 stars.');
    dom.stars.querySelector('.stars__input').focus();
    return;
  }
  const comment = dom.reviewComment.value.trim();
  const { booking } = editing;
  try {
    const review = await send(dom.reviewSubmit, () => apiAuthed(
      'POST',
      `/bookings/${encodeURIComponent(booking.id)}/review`,
      { body: { rating, comment: comment || null } },
    ));
    reviews.set(booking.id, review);
    finish(dom.reviewDialog);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.assign(loginUrl());
    } else if (error instanceof ApiError && error.code === 'ALREADY_REVIEWED') {
      setMessage(dom.reviewMessage, 'You have already rated this stay.');
    } else {
      setMessage(dom.reviewMessage, error.message);
    }
  }
});

dom.disputeForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const reason = dom.disputeReason.value.trim();
  if (reason.length < 10) {
    setMessage(dom.disputeMessage, 'Tell us a little more: at least 10 characters.', dom.disputeReason);
    dom.disputeReason.focus();
    return;
  }
  const { booking } = editing;
  try {
    const dispute = await send(dom.disputeSubmit, () => apiAuthed(
      'POST',
      `/bookings/${encodeURIComponent(booking.id)}/disputes`,
      { body: { reason } },
    ));
    disputes.set(booking.id, dispute);
    finish(dom.disputeDialog);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.assign(loginUrl());
    } else if (error instanceof ApiError && error.code === 'DISPUTE_ALREADY_OPEN') {
      setMessage(dom.disputeMessage, 'You have already reported a problem with this booking. Our team is looking into it.', dom.disputeReason);
    } else if (error instanceof ApiError && error.details?.reason === 'window_closed') {
      setMessage(dom.disputeMessage, 'Problems can be reported up to 7 days after a booking ends.', dom.disputeReason);
    } else {
      setMessage(dom.disputeMessage, error.message, dom.disputeReason);
    }
  }
});

dom.disputeReason.addEventListener('input', () => {
  if (dom.disputeReason.getAttribute('aria-invalid') === 'true') setMessage(dom.disputeMessage, '', dom.disputeReason);
});

// Cancel and the close button leave without sending. A click outside does not close these
// forms, so typed text is not lost by accident; Escape still does.
for (const dialog of [dom.reviewDialog, dom.disputeDialog]) {
  for (const button of dialog.querySelectorAll('[data-form-close]')) {
    button.addEventListener('click', () => dialog.close());
  }
  dialog.addEventListener('close', () => {
    const target = focusAfter || editing?.opener;
    focusAfter = null;
    editing = null;
    target?.focus();
  });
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

// The driver's reviews and problem reports (the newest 100 of each), keyed by booking. Without
// them a card offers no rating or report: the server would refuse a second one anyway.
async function loadReviews() {
  try {
    const list = await apiAuthed('GET', '/reviews/mine', { params: { limit: 100 } });
    reviews = new Map(list.items.map((review) => [review.booking_id, review]));
  } catch {
    reviews = null;
  }
}

async function loadDisputes() {
  try {
    const list = await apiAuthed('GET', '/disputes/mine', { params: { limit: 100 } });
    disputes = new Map();
    for (const dispute of list.items) { // newest first: keep the newest per booking
      if (!disputes.has(dispute.booking_id)) disputes.set(dispute.booking_id, dispute);
    }
  } catch {
    disputes = null;
  }
}

async function loadPage() {
  const page = await apiAuthed('GET', '/bookings', { params: { limit: PAGE_SIZE, offset: loaded } });
  const extra = [];
  if (fees === null && page.items.some((booking) => booking.late_fee_paise > 0)) extra.push(loadFees());
  if (reviews === null && page.items.some((booking) => booking.status === 'COMPLETED')) extra.push(loadReviews());
  if (disputes === null && page.items.some((booking) => DISPUTABLE.has(booking.status))) extra.push(loadDisputes());
  await Promise.all(extra);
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
