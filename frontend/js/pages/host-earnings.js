// host/earnings.html: a host's money (spec 8.12, EARN-F1..F8). Balances as they stand now
// (ready for payout, waiting for stays to end, on hold while a reported problem is looked
// into, paid out), the chosen period's figures and the same per booking, and the payouts made
// to the host's bank account. Payouts go out every Monday once enough is ready (DECISIONS D68).
import { initLayout } from '../layout.js';
import { ApiError, apiAuthed } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { formatPaise, plural } from '../format.js';
import { formatDate, formatPeriod } from '../time.js';

initLayout({ current: 'host' });

const BOOKINGS_PAGE = 20;
const PAYOUTS_PAGE = 10;
const DAY_MS = 24 * 60 * 60 * 1000;
const PERIOD_TITLES = {
  7: 'Last 7 days', 30: 'Last 30 days', 90: 'Last 90 days', 365: 'Last 12 months',
};
const BOOKING_STATUS = {
  CONFIRMED: 'Confirmed',
  CHECKED_IN: 'Parked',
  COMPLETED: 'Completed',
  CANCELLED: 'Cancelled',
};
// Where a booking's money is now.
const STATES = {
  PENDING: { label: 'Waiting', hint: 'until the stay ends' },
  HELD: { label: 'On hold', hint: 'a problem was reported' },
  AVAILABLE: { label: 'Next payout', hint: '' },
  PAID: { label: 'Paid out', hint: '' },
  NONE: { label: 'Nothing to pay', hint: '' },
};
const PAYOUT_STATUS = {
  PENDING: 'On its way',
  PROCESSING: 'On its way',
  COMPLETED: 'Sent',
  FAILED: 'Not sent',
};

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-earnings]'),
  loading: $('[data-loading]'),
  problem: $('[data-problem]'),
  content: $('[data-content]'),
  periodField: $('[data-period-field]'),
  period: $('[data-period]'),
  periodTitle: $('[data-period-title]'),
  report: $('[data-report]'),
  availableHint: $('[data-available-hint]'),
  held: $('[data-held]'),
  bookingsTable: $('[data-bookings-table]'),
  bookings: $('[data-bookings]'),
  bookingsEmpty: $('[data-bookings-empty]'),
  bookingsMore: $('[data-bookings-more]'),
  bookingsMoreButton: $('[data-bookings-more-button]'),
  payouts: $('[data-payouts]'),
  payoutsEmpty: $('[data-payouts-empty]'),
  payoutsMore: $('[data-payouts-more]'),
  payoutsMoreButton: $('[data-payouts-more-button]'),
};

const report = { from: null, to: null, loaded: 0, total: 0 };
const payouts = { loaded: 0, total: 0 };
let minimum = 0;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// A deduction shown with a minus sign; nothing as a dash.
function minus(paise) {
  return paise ? `−${formatPaise(paise)}` : '–';
}

function renderBalances(balances) {
  minimum = balances.min_payout_paise;
  for (const name of ['available', 'pending', 'held', 'paid']) {
    $(`[data-balance="${name}"]`).textContent = formatPaise(balances[`${name}_paise`]);
  }
  dom.held.hidden = balances.held_paise === 0;
  const short = balances.min_payout_paise - balances.available_paise;
  dom.availableHint.textContent = short > 0
    ? `Paid out on Mondays once ${formatPaise(balances.min_payout_paise)} is ready: ${formatPaise(short)} to go.`
    : 'Paid out to your bank account next Monday.';
}

function renderTotals(totals) {
  const values = {
    gross: formatPaise(totals.gross_paise),
    commission: minus(totals.commission_paise),
    refunds: minus(totals.refunds_paise),
    penalty: formatPaise(totals.penalty_share_paise),
    net: formatPaise(totals.net_paise),
  };
  for (const [name, text] of Object.entries(values)) $(`[data-figure="${name}"]`).textContent = text;
}

function cell(label, text, className = '') {
  const td = element('td', className, text);
  td.dataset.label = label;
  return td;
}

function bookingRow(row) {
  const tr = element('tr');
  const booking = element('th', 'earning-table__booking');
  booking.scope = 'row';
  booking.append(
    element('span', 'earning-table__title', row.listing_title || 'A space you no longer list'),
    element('span', 'earning-table__when', formatPeriod(row.start_time, row.end_time)),
    element('span', 'earning-table__status', BOOKING_STATUS[row.booking_status] || row.booking_status),
  );
  const state = STATES[row.state] || { label: row.state, hint: '' };
  const where = cell('Where it is', '');
  where.append(element('span', `money-state money-state--${row.state.toLowerCase()}`, state.label));
  if (state.hint) where.append(element('span', 'money-state__hint', state.hint));
  tr.append(
    booking,
    cell('Paid', formatPaise(row.gross_paise), 'earning-table__money'),
    cell('Fee', minus(row.commission_paise), 'earning-table__money'),
    cell('Refunds', minus(row.refunds_paise), 'earning-table__money'),
    cell('Late fees', row.penalty_share_paise ? formatPaise(row.penalty_share_paise) : '–', 'earning-table__money'),
    cell('You earn', formatPaise(row.net_paise), 'earning-table__money earning-table__net'),
    where,
  );
  return tr;
}

async function loadReport() {
  const page = await apiAuthed('GET', '/hosts/me/earnings', {
    params: { from: report.from, to: report.to, limit: BOOKINGS_PAGE, offset: report.loaded },
  });
  if (report.loaded === 0) {
    renderBalances(page.balances);
    renderTotals(page.totals);
    dom.bookings.replaceChildren();
  }
  report.total = page.total;
  report.loaded += page.bookings.length;
  dom.bookings.append(...page.bookings.map(bookingRow));
  dom.bookingsTable.hidden = report.loaded === 0;
  dom.bookingsEmpty.hidden = report.loaded !== 0;
  dom.bookingsMore.hidden = report.loaded >= report.total;
}

function payoutItem(payout) {
  const item = element('li', 'payout');
  const top = element('div', 'payout__top');
  const when = payout.completed_at || payout.created_at;
  top.append(
    element('span', 'payout__amount', formatPaise(payout.net_paise)),
    element('span', `status-chip payout__status payout__status--${payout.status.toLowerCase()}`, PAYOUT_STATUS[payout.status] || payout.status),
  );
  const facts = [formatDate(when), plural(payout.items.length, 'booking')];
  if (payout.provider_reference) facts.push(`Transfer ${payout.provider_reference}`);
  item.append(top, element('p', 'payout__facts', facts.join(' · ')));
  if (payout.status === 'FAILED') {
    item.append(element('p', 'payout__failed',
      'The transfer did not go through. The money stays ready and goes out with the next payout; check your bank details if this happens again.'));
  }
  return item;
}

async function loadPayouts() {
  const page = await apiAuthed('GET', '/hosts/me/payouts', {
    params: { limit: PAYOUTS_PAGE, offset: payouts.loaded },
  });
  payouts.total = page.total;
  payouts.loaded += page.items.length;
  dom.payouts.append(...page.items.map(payoutItem));
  dom.payouts.hidden = payouts.loaded === 0;
  dom.payoutsEmpty.hidden = payouts.loaded !== 0;
  dom.payoutsEmpty.textContent = `No payouts yet. They go out every Monday once ${formatPaise(minimum)} is ready.`;
  dom.payoutsMore.hidden = payouts.loaded >= payouts.total;
}

function choosePeriod() {
  const days = Number(dom.period.value);
  const to = new Date();
  report.to = to.toISOString();
  report.from = new Date(to.getTime() - days * DAY_MS).toISOString();
  report.loaded = 0;
  dom.periodTitle.textContent = PERIOD_TITLES[days];
}

function showProblem(content) {
  dom.loading.hidden = true;
  dom.problem.replaceChildren(...content);
  dom.problem.hidden = false;
  dom.main.setAttribute('aria-busy', 'false');
}

function handle(error) {
  if (error instanceof ApiError && error.status === 401) {
    window.location.replace(loginUrl());
    return;
  }
  if (error instanceof ApiError && error.status === 403) {
    showProblem([
      element('strong', '', 'This page is for hosts.'),
      element('p', '', 'Once you list a parking space with ParkEase, what it earns appears here.'),
    ]);
    dom.problem.classList.add('earnings__problem--info');
    dom.problem.removeAttribute('role');
    return;
  }
  showProblem([element('p', '', error.message)]);
}

async function start() {
  if (!signedInUser()) {
    window.location.replace(loginUrl());
    return;
  }
  choosePeriod();
  try {
    await loadReport();
    await loadPayouts();
  } catch (error) {
    handle(error);
    return;
  }
  dom.loading.hidden = true;
  dom.periodField.hidden = false;
  dom.content.hidden = false;
  dom.main.setAttribute('aria-busy', 'false');
}

dom.period.addEventListener('change', async () => {
  choosePeriod();
  dom.period.disabled = true;
  dom.report.setAttribute('aria-busy', 'true');
  try {
    await loadReport();
  } catch (error) {
    handle(error);
  } finally {
    dom.period.disabled = false;
    dom.report.setAttribute('aria-busy', 'false');
  }
});

async function more(button, load, list, firstNew) {
  button.disabled = true;
  try {
    await load();
    const next = list.children[firstNew];
    if (next) {
      const target = next.querySelector('th') || next;
      target.tabIndex = -1;
      target.focus();
    }
  } catch (error) {
    handle(error);
  } finally {
    button.disabled = false;
  }
}

dom.bookingsMoreButton.addEventListener('click', () => more(dom.bookingsMoreButton, loadReport, dom.bookings, report.loaded));
dom.payoutsMoreButton.addEventListener('click', () => more(dom.payoutsMoreButton, loadPayouts, dom.payouts, payouts.loaded));

start();
