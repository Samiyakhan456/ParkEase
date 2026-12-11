// host/access-logs.html (spec 15.4, spec 8.9, ACCESS-R1): every scan and manual entry or exit
// at the host's listings, newest first, filtered by listing, gate, action, result and dates
// (India time). A refused scan of a booking can be overridden from its row: let in or out by
// hand, with a reason (QR-R7, ACCESS-F9).
import { apiAuthed } from '../api.js';
import { plural } from '../format.js';
import {
  allMyListings, initHostPage, listingOptions, loadFailed, loadHost, notAHost, overrideAccess,
} from '../host.js';
import { bookingReference } from '../pass.js';
import { formatDateTime, fromLocalValue } from '../time.js';
import { element, pageState, scrollTable, statusChip } from '../ui.js';

initHostPage('access-logs');

const PAGE_SIZE = 50;
const DAY_MS = 24 * 60 * 60 * 1000;
const ACTIONS = {
  ENTRY: 'Entry scan',
  EXIT: 'Exit scan',
  OVERRIDE_ENTRY: 'Let in by hand',
  OVERRIDE_EXIT: 'Let out by hand',
};
const REASONS = {
  INVALID_SIGNATURE: 'Not a ParkEase pass',
  EXPIRED_QR: 'Pass has expired',
  BOOKING_NOT_CONFIRMED: 'Booking not paid, or cancelled',
  ALREADY_CHECKED_IN: 'Already inside',
  NOT_CHECKED_IN: 'Never came in',
  BOOKING_NOT_FOUND: 'Booking not found here',
  QR_REVOKED: 'Pass was cancelled',
  INVALID_ACCESS_WINDOW: 'Outside the booking time',
  DUPLICATE_REQUEST: 'Same scan sent twice',
};

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  filters: $('[data-filters]'),
  controls: [...document.querySelectorAll('[data-filter]')],
  listing: $('[data-filter="listing_id"]'),
  gate: $('[data-filter="gate_id"]'),
  count: $('[data-count]'),
  body: $('[data-body]'),
  more: $('[data-more]'),
  moreButton: $('[data-more-button]'),
};

const names = { listings: new Map(), gates: new Map(), devices: new Map(), gateList: [] };
let loaded = 0;
let tbody;

function params() {
  const values = Object.fromEntries(dom.controls.map((control) => [control.dataset.filter, control.value]));
  const since = values.from ? fromLocalValue(`${values.from}T00:00`) : null;
  const until = values.to ? fromLocalValue(`${values.to}T00:00`) : null;
  return {
    listing_id: values.listing_id,
    gate_id: values.gate_id,
    action: values.action,
    success: values.success,
    since: since && since.toISOString(),
    until: until && new Date(until.getTime() + DAY_MS).toISOString(), // to the end of that day
  };
}

function overrideButton(entry) {
  // Only a refused scan of a known booking; the server decides whether it can be overridden
  // and the dialog shows its answer.
  if (entry.success || !entry.booking_id || !['ENTRY', 'EXIT'].includes(entry.action)) return null;
  const isEntry = entry.action === 'ENTRY';
  const reference = bookingReference(entry.booking_id);
  const button = element('button', 'text-button', isEntry ? 'Let in by hand' : 'Let out by hand');
  button.type = 'button';
  button.setAttribute('aria-label', `${isEntry ? 'Let in' : 'Let out'} ${reference} by hand`);
  button.addEventListener('click', async () => {
    const done = await overrideAccess({ bookingId: entry.booking_id, reference, entry: isEntry, gateId: entry.gate_id });
    if (done) await reload({ focusCount: true });
  });
  return button;
}

function row(entry) {
  const tr = element('tr');
  const where = element('td');
  where.append(
    element('span', 'data-table__primary', names.listings.get(entry.listing_id) || 'A listing'),
    element('span', 'data-table__sub', [
      entry.gate_id ? names.gates.get(entry.gate_id) || 'A gate' : 'No gate',
      entry.scanner_id ? names.devices.get(entry.scanner_id) || 'a scanner' : (entry.actor_user_id ? 'by hand' : ''),
    ].filter(Boolean).join(' · ')),
  );
  const result = element('td');
  result.append(entry.success ? statusChip('confirmed', 'Allowed') : statusChip('failed', 'Refused'));
  if (entry.reason) result.append(element('span', 'data-table__sub', REASONS[entry.reason] || entry.reason));
  if (entry.override_reason) result.append(element('span', 'data-table__sub', `Reason: ${entry.override_reason}`));
  const actions = element('td');
  const button = overrideButton(entry);
  if (button) actions.append(button);
  const when = element('td');
  const time = element('time', '', formatDateTime(entry.scanned_at));
  time.dateTime = entry.scanned_at;
  when.append(time);
  tr.append(
    when,
    where,
    element('td', '', ACTIONS[entry.action] || entry.action),
    result,
    element('td', 'nowrap', entry.booking_id ? bookingReference(entry.booking_id) : '–'),
    actions,
  );
  return tr;
}

function table() {
  const section = element('section', 'host-section');
  section.setAttribute('aria-label', 'Access log');
  const { wrap, table: tableEl } = scrollTable('Access log, newest first');
  const head = element('tr');
  for (const text of ['When', 'Where', 'What', 'Result', 'Booking', 'Actions']) {
    const th = element('th', '', text);
    th.scope = 'col';
    head.append(th);
  }
  const thead = element('thead');
  thead.append(head);
  tbody = element('tbody');
  tableEl.append(thead, tbody);
  section.append(wrap);
  return section;
}

async function loadMore() {
  const page = await apiAuthed('GET', '/hosts/me/access-logs', { params: { ...params(), limit: PAGE_SIZE, offset: loaded } });
  const rows = page.items.map(row);
  tbody.append(...rows);
  loaded += page.items.length;
  dom.more.hidden = loaded >= page.total;
  dom.count.textContent = page.total ? plural(page.total, 'entry', 'entries') : '';
  return { page, rows };
}

async function reload({ focusCount = false } = {}) {
  loaded = 0;
  dom.main.setAttribute('aria-busy', 'true');
  try {
    dom.body.replaceChildren(table());
    const { page } = await loadMore();
    if (!page.total) {
      const filtered = dom.controls.some((control) => control.value);
      dom.body.replaceChildren(pageState({
        title: filtered ? 'Nothing matches' : 'No scans yet',
        text: filtered
          ? 'Try other filters, or a longer period.'
          : 'Scans appear here as soon as a guard scans a pass at one of your gates.',
      }));
    }
    if (focusCount) {
      dom.count.tabIndex = -1;
      dom.count.focus();
    }
  } catch (error) {
    dom.body.replaceChildren(loadFailed(error));
  } finally {
    dom.main.setAttribute('aria-busy', 'false');
  }
}

function gateOptions() {
  const listingId = dom.listing.value;
  const current = dom.gate.value;
  const options = names.gateList
    .filter((gate) => !listingId || gate.listing_id === listingId)
    .map((gate) => {
      const option = element('option', '', listingId ? gate.name : `${gate.name} (${gate.listing_title})`);
      option.value = gate.id;
      return option;
    });
  const all = element('option', '', 'All gates');
  all.value = '';
  dom.gate.replaceChildren(all, ...options);
  dom.gate.value = options.some((option) => option.value === current) ? current : '';
}

for (const control of dom.controls) {
  control.addEventListener('change', () => {
    if (control === dom.listing) gateOptions();
    reload();
  });
}

dom.moreButton.addEventListener('click', async () => {
  dom.moreButton.disabled = true;
  try {
    const { rows } = await loadMore();
    if (rows[0]) {
      rows[0].tabIndex = -1;
      rows[0].focus();
    }
  } catch (error) {
    dom.body.append(loadFailed(error));
  } finally {
    dom.moreButton.disabled = false;
  }
});

async function start() {
  try {
    const host = await loadHost();
    if (!host) {
      dom.body.replaceChildren(notAHost());
      return;
    }
    const [listings, gates] = await Promise.all([allMyListings(), apiAuthed('GET', '/hosts/me/gates')]);
    for (const listing of listings) names.listings.set(listing.id, listing.title);
    names.gateList = gates;
    for (const gate of gates) {
      names.gates.set(gate.id, gate.name);
      for (const device of gate.devices) names.devices.set(device.id, device.name);
    }
    dom.listing.append(...listingOptions(listings));
    gateOptions();
  } catch (error) {
    dom.body.replaceChildren(loadFailed(error));
    return;
  } finally {
    dom.loading.hidden = true;
  }
  dom.filters.hidden = false;
  await reload();
}

start();
