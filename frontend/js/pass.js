// The driver's QR entry pass (spec 12.1, QR-F1), shared by checkout.html and bookings.html.
// The server draws the QR code (an SVG data URI for an <img>) and shows it only to the
// booking's driver. Built with DOM calls; every text goes in through textContent.
import { ApiError, apiAuthed } from './api.js';
import { formatDateTime } from './time.js';

// Bookings whose pass can be shown: paid, and not yet ended.
export const PASS_STATUSES = new Set(['CONFIRMED', 'CHECKED_IN']);

export function bookingReference(id) {
  return `PE-${String(id).slice(0, 8).toUpperCase()}`;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function fact(list, label, value) {
  const row = element('div', 'pass__fact');
  row.append(element('dt', '', label), element('dd', '', value));
  list.append(row);
}

let passCount = 0;

// Loads the booking's pass into `slot` (emptied first). Resolves to true when a pass is
// shown, false when the server says there is none (with its reason shown instead).
export async function showPass(slot, bookingId) {
  passCount += 1;
  const titleId = `pass-title-${passCount}`;
  const section = element('section', 'pass');
  section.setAttribute('aria-labelledby', titleId);
  const title = element('h2', 'pass__title', 'Your entry pass');
  title.id = titleId;
  const status = element('p', 'pass__status', 'Loading your pass…');
  status.setAttribute('role', 'status');
  section.append(title, status);
  slot.replaceChildren(section);
  slot.hidden = false;

  let pass;
  try {
    pass = await apiAuthed('GET', `/bookings/${encodeURIComponent(bookingId)}/qr`);
  } catch (error) {
    status.textContent = error instanceof ApiError
      ? error.message
      : 'We could not load your pass. Refresh the page to try again.';
    status.classList.add('pass__status--problem');
    return false;
  }

  const reference = bookingReference(pass.booking_id);
  const lead = element(
    'p',
    'pass__lead',
    'Show this code to the guard at the gate when you arrive and again when you leave.',
  );
  const code = element('div', 'pass__code');
  const image = element('img', 'pass__image');
  image.src = pass.qr_svg;
  image.alt = `QR code of the entry pass for booking ${reference}`;
  image.width = 240;
  image.height = 240;
  code.append(image);

  const facts = element('dl', 'pass__facts');
  fact(facts, 'Reference', reference);
  fact(facts, 'Entry opens', formatDateTime(pass.entry_opens));
  fact(facts, 'Booking ends', formatDateTime(pass.entry_closes));

  const notice = element('p', 'pass__notice', pass.notice);
  const keep = element(
    'p',
    'pass__hint',
    'Keep this page to hand. A screenshot works too, but only once: each pass lets one car in and out.',
  );
  status.remove();
  section.append(lead, code, facts, notice, keep);
  return true;
}
