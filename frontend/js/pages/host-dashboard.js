// host/dashboard.html (spec 15.4): a banner while verification is not done, stat cards (ready
// for payout, active bookings, occupancy now, live listings) and the latest bookings. A
// signed-in user who is not a host yet is offered to become one (HOST-F1).
//
// Occupancy now = bookings checked in right now ÷ all spaces on live listings (DECISIONS D82).
import { apiAuthed } from '../api.js';
import { VEHICLE_LABELS, formatPaise, plural } from '../format.js';
import {
  BOOKING_STATUS, HOST_STATUS, allMyListings, initHostPage, loadFailed, loadHost,
} from '../host.js';
import { bookingReference } from '../pass.js';
import { formatPeriod } from '../time.js';
import { busy, element, link, pageState, scrollTable, statusChip, toast } from '../ui.js';

initHostPage('dashboard');


const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  body: $('[data-body]'),
  lead: $('[data-lead]'),
  introActions: $('[data-intro-actions]'),
};

function done() {
  dom.loading.hidden = true;
  dom.main.setAttribute('aria-busy', 'false');
}

// ---------- not a host yet ----------

function offer() {
  dom.lead.textContent = 'Earn from a parking space you do not use all the time.';
  const state = pageState({
    title: 'Become a host',
    text: 'List a driveway, a building slot or a garage. Drivers book and pay online, and '
      + 'you get paid every week. First we check who you are and that you may rent the space '
      + 'out; then you add your listings.',
    actions: [{ label: 'Become a host', onClick: (event) => become(event.currentTarget) }],
  });
  dom.body.replaceChildren(state);
}

async function become(button) {
  busy(button, true, 'Setting up…');
  try {
    await apiAuthed('POST', '/hosts', { body: {} });
    window.location.assign('/host/verification.html');
  } catch (error) {
    busy(button, false);
    toast(error.message, { tone: 'error' });
  }
}

// ---------- the dashboard ----------

const BANNERS = {
  NOT_SUBMITTED: {
    tone: 'info',
    title: 'Finish verification to go live',
    text: 'Add your identity document, bank account and ownership details. You can prepare '
      + 'listings meanwhile; drivers see them once you are verified.',
    action: 'Finish verification',
  },
  PENDING: {
    tone: 'info',
    title: 'We are checking your details',
    text: 'It usually takes a working day. Your listings go live once you are verified.',
    action: 'See your verification',
  },
  UNDER_REVIEW: {
    tone: 'info',
    title: 'We are checking your details',
    text: 'Someone from our team is looking at them now.',
    action: 'See your verification',
  },
  REJECTED: {
    tone: 'warning',
    title: 'Your verification was not approved',
    text: 'Update the details below and send them again.',
    action: 'Update your details',
  },
  SUSPENDED: {
    tone: 'danger',
    title: 'Your hosting is suspended',
    text: 'Your listings are offline and take no bookings. Contact us to sort it out.',
    action: 'See your verification',
  },
};

function banner(host) {
  const facts = BANNERS[host.verification_status];
  if (!facts) return null;
  const box = element('section', `banner banner--${facts.tone}`);
  box.setAttribute('aria-labelledby', 'banner-title');
  const title = element('h2', 'banner__title', facts.title);
  title.id = 'banner-title';
  box.append(title);
  if (host.rejection_reason && ['REJECTED', 'SUSPENDED'].includes(host.verification_status)) {
    box.append(element('p', 'banner__text', `Reason: ${host.rejection_reason}`));
  }
  box.append(element('p', 'banner__text', facts.text));
  const actions = element('div', 'banner__actions');
  actions.append(link('/host/verification.html', facts.action, 'button'));
  box.append(actions);
  return box;
}

function statCard(label, value, hint, accent = false) {
  const card = element('li', `stat-card${accent ? ' stat-card--accent' : ''}`);
  card.append(
    element('span', 'stat-card__label', label),
    element('strong', 'stat-card__value', value),
    element('span', 'stat-card__hint', hint),
  );
  return card;
}

const countBookings = (status) => apiAuthed('GET', '/hosts/me/bookings', { params: { status, limit: 1 } })
  .then((page) => page.total);

function stats({ earnings, confirmed, parked, listings }) {
  const live = listings.filter((listing) => listing.is_live);
  const spaces = live.reduce((sum, listing) => sum + listing.capacity, 0);
  const section = element('section', 'host-dashboard__stats');
  section.setAttribute('aria-labelledby', 'stats-title');
  const title = element('h2', 'visually-hidden', 'At a glance');
  title.id = 'stats-title';
  const cards = element('ul', 'stat-cards');
  cards.setAttribute('role', 'list');
  const { balances } = earnings;
  cards.append(
    statCard(
      'Ready for payout',
      formatPaise(balances.available_paise),
      balances.pending_paise > 0
        ? `${formatPaise(balances.pending_paise)} more once current stays end.`
        : 'Paid to your bank account every Monday.',
      true,
    ),
    statCard(
      'Active bookings',
      String(confirmed + parked),
      `${plural(parked, 'driver')} parked now, ${confirmed} still to arrive.`,
    ),
    statCard(
      'Occupancy now',
      spaces ? `${Math.round((parked / spaces) * 100)}%` : '–',
      spaces
        ? `${parked} of ${plural(spaces, 'space')} on your live listings in use.`
        : 'No live listings yet.',
    ),
    statCard(
      'Live listings',
      String(live.length),
      !listings.length ? 'No listings yet.' : listings.length === live.length
        ? 'Every listing is live.'
        : `${listings.length - live.length} of ${listings.length} not live yet or switched off.`,
    ),
  );
  section.append(title, cards);
  return section;
}

function recentBookings(page) {
  const section = element('section', 'host-section');
  section.setAttribute('aria-labelledby', 'recent-title');
  const head = element('div', 'host-section__head');
  const title = element('h2', 'host-section__title', 'Latest bookings');
  title.id = 'recent-title';
  head.append(title);
  if (page.total > page.items.length) head.append(link('/host/bookings.html', `All ${page.total} bookings`));
  section.append(head);
  if (!page.items.length) {
    section.append(element('p', 'host-section__text', 'No bookings yet. They appear here as soon as a driver books one of your spaces.'));
    return section;
  }
  const { wrap, table } = scrollTable('Latest bookings of your spaces, latest start first');
  const headRow = element('tr');
  for (const [text, numeric] of [['Booking'], ['When'], ['Vehicle'], ['Status'], ['Amount', true]]) {
    const th = element('th', numeric ? 'num' : '', text);
    th.scope = 'col';
    headRow.append(th);
  }
  const thead = element('thead');
  thead.append(headRow);
  const tbody = element('tbody');
  for (const booking of page.items) {
    const row = element('tr');
    const what = element('td');
    what.append(
      element('span', 'data-table__primary', booking.listing_title),
      element('span', 'data-table__sub', bookingReference(booking.id)),
    );
    const status = element('td');
    status.append(statusChip(booking.status, BOOKING_STATUS[booking.status] || booking.status));
    row.append(
      what,
      element('td', '', formatPeriod(booking.start_time, booking.end_time)),
      element('td', '', VEHICLE_LABELS[booking.vehicle_type] || booking.vehicle_type),
      status,
      element('td', 'num', formatPaise(booking.amount_paise)),
    );
    tbody.append(row);
  }
  table.append(thead, tbody);
  section.append(wrap);
  return section;
}

async function start() {
  let host;
  try {
    host = await loadHost();
  } catch (error) {
    done();
    dom.body.replaceChildren(loadFailed(error));
    return;
  }
  if (!host) {
    done();
    offer();
    return;
  }
  try {
    const [earnings, confirmed, parked, listings, recent] = await Promise.all([
      apiAuthed('GET', '/hosts/me/earnings', { params: { limit: 1 } }),
      countBookings('CONFIRMED'),
      countBookings('CHECKED_IN'),
      allMyListings(),
      apiAuthed('GET', '/hosts/me/bookings', { params: { limit: 6 } }),
    ]);
    done();
    dom.lead.textContent = `Your spaces, bookings and money at a glance. Verification: ${HOST_STATUS[host.verification_status]}.`;
    dom.introActions.hidden = host.verification_status === 'SUSPENDED';
    const parts = [banner(host), stats({ earnings, confirmed, parked, listings }), recentBookings(recent)];
    if (!listings.length) {
      parts.push(pageState({
        title: 'Add your first listing',
        text: 'Pin the space on the map, set its prices and add a photo or two.',
        actions: [{ href: '/host/listing-edit.html', label: 'Add a listing' }],
      }));
    }
    dom.body.replaceChildren(...parts.filter(Boolean));
  } catch (error) {
    done();
    dom.body.replaceChildren(loadFailed(error));
  }
}

start();
