// admin/index.html (spec 15.4, ADMIN-F*): what is waiting for the team, each queue linking to
// its page, and the last seven days from the metrics summary (spec 20.3).
import { apiAuthed } from '../api.js';
import { frame, initAdmin, percent } from '../admin.js';
import { formatPaise, plural } from '../format.js';
import { element, link } from '../ui.js';

const DAY_MS = 24 * 60 * 60 * 1000;

if (initAdmin('overview')) start();

// A queue's size. Lists with a total say so; hosts and listings come a page at a time, so a
// full page of 100 reads "100+".
async function size(path, params) {
  const page = await apiAuthed('GET', path, { params: { ...params, limit: typeof params.limit === 'number' ? params.limit : 1 } });
  if (typeof page.total === 'number') return { count: page.total, more: false };
  return { count: page.items.length, more: page.items.length >= 100 };
}

const QUEUES = [
  { label: 'Hosts waiting for review', path: '/admin/hosts', params: { status: 'PENDING', limit: 100 }, href: '/admin/hosts.html?status=PENDING', hint: 'Check their documents, then approve or reject.' },
  { label: 'Listings waiting for review', path: '/admin/listings', params: { status: 'PENDING', limit: 100 }, href: '/admin/listings.html?status=PENDING', hint: 'New listings and changes to approved ones.' },
  { label: 'Open disputes', path: '/admin/disputes', params: { status: 'OPEN' }, href: '/admin/disputes.html', hint: 'The host’s earnings from these bookings are held.' },
  { label: 'Open risk flags', path: '/admin/risk/flags', params: { status: 'OPEN' }, href: '/admin/risk.html', hint: 'Raised by the fraud rules; nothing is suspended until you decide.' },
  { label: 'Reported reviews', path: '/admin/review-reports', params: { status: 'OPEN' }, href: '/admin/listings.html?tab=reports', hint: 'Keep them up or hide them.' },
  { label: 'Late fees needing attention', path: '/admin/penalties', params: { state: 'needs_attention' }, href: '/admin/payments.html?tab=fees&state=needs_attention', hint: 'Every automatic attempt to collect failed: retry or waive.' },
  { label: 'Failed payouts', path: '/admin/payouts', params: { status: 'FAILED' }, href: '/admin/payments.html?tab=payouts&status=FAILED', hint: 'Payments to hosts the provider refused.' },
];

function queueCard(queue, result) {
  const item = element('li');
  const card = link(queue.href, '', `queue-card${result && result.count ? ' queue-card--due' : ''}`);
  card.append(
    element('span', 'queue-card__count', result ? `${result.count}${result.more ? '+' : ''}` : '–'),
    element('span', 'queue-card__label', queue.label),
    element('span', 'queue-card__hint', result ? queue.hint : 'Could not load this count.'),
  );
  item.append(card);
  return item;
}

function figure(label, value, noteText = '') {
  const item = element('li', 'figure');
  item.append(element('p', 'figure__label', label), element('p', 'figure__value', value));
  if (noteText) item.append(element('p', 'figure__note', noteText));
  return item;
}

function rateNote(rate, of) {
  return rate.of ? `${rate.count} of ${plural(rate.of, of[0], of[1])}` : `No ${of[1]} yet`;
}

async function start() {
  const page = frame();
  const queues = document.querySelector('[data-queues]');
  const figures = document.querySelector('[data-figures]');
  const to = new Date();
  const from = new Date(to.getTime() - 7 * DAY_MS);

  let summary;
  try {
    // The summary decides whether the page loads: a 401 or 403 there means no console at all.
    summary = await apiAuthed('GET', '/admin/metrics/summary', { params: { from: from.toISOString(), to: to.toISOString() } });
  } catch (error) {
    page.fail(error);
    return;
  }
  const counts = await Promise.all(QUEUES.map((queue) => size(queue.path, queue.params).catch(() => null)));
  queues.replaceChildren(...QUEUES.map((queue, index) => queueCard(queue, counts[index])));

  const { supply, demand, revenue, trust } = summary;
  figures.replaceChildren(
    figure('Bookings paid for', formatPaise(revenue.gmv_paise), 'Gross booking value'),
    figure('Commission', formatPaise(revenue.commission_paise), 'After refunds'),
    figure('Booking conversion', percent(demand.booking_conversion.rate), rateNote(demand.booking_conversion, ['attempt', 'attempts'])),
    figure('Searches', demand.searches.toLocaleString('en-IN')),
    figure('Live listings', supply.active_listings.toLocaleString('en-IN'), 'Right now'),
    figure('Refused gate scans', trust.failed_access_attempts.toLocaleString('en-IN'), `${trust.qr_scans.of.toLocaleString('en-IN')} scans in all`),
    figure('Disputes', percent(trust.dispute.rate), rateNote(trust.dispute, ['confirmed booking', 'confirmed bookings'])),
    figure('Risk flags raised', trust.risk_flags.toLocaleString('en-IN')),
  );
  page.show();
}
