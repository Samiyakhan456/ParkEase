// host/bookings.html (spec 15.4): bookings of the host's listings, latest start first, filtered
// by listing and status (?listing= and ?status= in the address, so other pages can link to a
// listing's bookings). A booking that is confirmed or parked can be let in or out by hand
// when its pass cannot be scanned (QR-R7, ACCESS-F9). No driver contact details are shown.
import { apiAuthed } from '../api.js';
import { VEHICLE_LABELS, formatPaise, plural } from '../format.js';
import {
  BOOKING_STATUS, allMyListings, initHostPage, listingOptions, loadFailed, loadHost, notAHost,
  overrideAccess,
} from '../host.js';
import { bookingReference } from '../pass.js';
import { formatPeriod } from '../time.js';
import { element, pageState, scrollTable, statusChip } from '../ui.js';

initHostPage('bookings');

const PAGE_SIZE = 20;

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  filters: $('[data-filters]'),
  listing: $('[data-filter-listing]'),
  status: $('[data-filter-status]'),
  count: $('[data-count]'),
  body: $('[data-body]'),
  more: $('[data-more]'),
  moreButton: $('[data-more-button]'),
};

let loaded = 0;
let tbody;

function overrideButton(booking) {
  const entry = booking.status === 'CONFIRMED';
  if (!entry && booking.status !== 'CHECKED_IN') return null;
  const button = element('button', 'text-button', entry ? 'Let in by hand' : 'Let out by hand');
  button.type = 'button';
  button.setAttribute('aria-label', `${entry ? 'Let in' : 'Let out'} ${bookingReference(booking.id)} by hand`);
  button.addEventListener('click', async () => {
    const done = await overrideAccess({ bookingId: booking.id, reference: bookingReference(booking.id), entry });
    if (done) await reload({ focusCount: true });
  });
  return button;
}

function row(booking) {
  const tr = element('tr');
  const what = element('td');
  what.append(
    element('span', 'data-table__primary', booking.listing_title),
    element('span', 'data-table__sub', `${bookingReference(booking.id)} · space ${booking.slot_index}`),
  );
  const status = element('td');
  status.append(statusChip(booking.status, BOOKING_STATUS[booking.status] || booking.status));
  const actions = element('td');
  const button = overrideButton(booking);
  if (button) actions.append(button);
  tr.append(
    what,
    element('td', '', formatPeriod(booking.start_time, booking.end_time)),
    element('td', '', VEHICLE_LABELS[booking.vehicle_type] || booking.vehicle_type),
    status,
    element('td', 'num', formatPaise(booking.amount_paise)),
    actions,
  );
  return tr;
}

function table() {
  const section = element('section', 'host-section');
  section.setAttribute('aria-label', 'Bookings');
  const { wrap, table: tableEl } = scrollTable('Bookings of your spaces, latest start first');
  const head = element('tr');
  for (const [text, numeric] of [['Booking'], ['When'], ['Vehicle'], ['Status'], ['Amount', true], ['Actions']]) {
    const th = element('th', numeric ? 'num' : '', text);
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
  const page = await apiAuthed('GET', '/hosts/me/bookings', {
    params: { listing_id: dom.listing.value, status: dom.status.value, limit: PAGE_SIZE, offset: loaded },
  });
  const rows = page.items.map(row);
  tbody.append(...rows);
  loaded += page.items.length;
  dom.more.hidden = loaded >= page.total;
  dom.count.textContent = page.total ? plural(page.total, 'booking') : '';
  return { page, rows };
}

async function reload({ focusCount = false } = {}) {
  loaded = 0;
  const params = new URLSearchParams();
  if (dom.listing.value) params.set('listing', dom.listing.value);
  if (dom.status.value) params.set('status', dom.status.value);
  const query = params.toString();
  window.history.replaceState(null, '', `${window.location.pathname}${query ? `?${query}` : ''}`);
  dom.main.setAttribute('aria-busy', 'true');
  try {
    dom.body.replaceChildren(table());
    const { page } = await loadMore();
    if (!page.total) {
      const filtered = dom.listing.value || dom.status.value;
      dom.body.replaceChildren(pageState({
        title: filtered ? 'No bookings match' : 'No bookings yet',
        text: filtered ? 'Try another listing or status.' : 'They appear here as soon as a driver books one of your spaces.',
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

dom.listing.addEventListener('change', () => reload());
dom.status.addEventListener('change', () => reload());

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
    dom.listing.append(...listingOptions(await allMyListings()));
  } catch (error) {
    dom.body.replaceChildren(loadFailed(error));
    return;
  } finally {
    dom.loading.hidden = true;
  }
  const query = new URLSearchParams(window.location.search);
  dom.listing.value = query.get('listing') || '';
  dom.status.value = query.get('status') || '';
  for (const select of [dom.listing, dom.status]) {
    if (select.selectedIndex < 0) select.value = ''; // an id or status not on the list: all
  }
  dom.filters.hidden = false;
  await reload();
}

start();
