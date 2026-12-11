// admin/metrics.html (spec 20.3, ADMIN-F11): the MVP success metrics for a period, as counts and
// rates (supply, demand, revenue, trust), and the busiest search areas right now (owner's choice
// at Gate 9b; they come from Redis and are missing while it is down).
import { apiAuthed } from '../api.js';
import { RULE_LABELS, bindFilters, dayRange, frame, initAdmin, miniTable, note, percent, readQuery, writeQuery } from '../admin.js';
import { formatPaise, plural } from '../format.js';
import { formatDate, toLocalValue } from '../time.js';
import { element, link } from '../ui.js';

const DAY_MS = 24 * 60 * 60 * 1000;

if (initAdmin('metrics')) start();

const count = (value) => value.toLocaleString('en-IN');
const money = (paise) => (paise === null ? '–' : formatPaise(paise));

function rateNote(rate, nouns) {
  return rate.of ? `${count(rate.count)} of ${plural(rate.of, nouns[0], nouns[1])}` : `No ${nouns[1]} in this period`;
}

function figure(label, value, noteText = '') {
  const item = element('li', 'figure');
  item.append(element('p', 'figure__label', label), element('p', 'figure__value', value));
  if (noteText) item.append(element('p', 'figure__note', noteText));
  return item;
}

function section(title, figures, ...extra) {
  const box = element('section', 'admin-section');
  const id = `metrics-${title.toLowerCase().replace(/\W+/g, '-')}`;
  const heading = element('h2', 'admin-section__title', title);
  heading.id = id;
  box.setAttribute('aria-labelledby', id);
  const list = element('ul', 'figures');
  list.setAttribute('role', 'list');
  list.append(...figures);
  box.append(heading, list, ...extra);
  return box;
}

function duration(seconds) {
  if (seconds === null) return '–';
  if (seconds < 90) return `${Math.round(seconds)} seconds`;
  if (seconds < 90 * 60) return `${Math.round(seconds / 60)} minutes`;
  return `${(seconds / 3600).toLocaleString('en-IN', { maximumFractionDigits: 1 })} hours`;
}

function summaryView(summary) {
  const { supply, demand, revenue, trust } = summary;
  const byRule = Object.entries(trust.risk_flags_by_rule).sort((a, b) => b[1] - a[1]);
  return [
    section('Supply', [
      figure('Live listings', count(supply.active_listings), 'Right now'),
      figure('Verified hosts', count(supply.verified_hosts), 'Right now'),
      figure('Spaces per live listing', supply.average_capacity === null ? '–' : supply.average_capacity.toLocaleString('en-IN', { maximumFractionDigits: 1 })),
      figure('New listings now live', percent(supply.listing_activation.rate), rateNote(supply.listing_activation, ['new listing', 'new listings'])),
    ]),
    section('Demand', [
      figure('Searches', count(demand.searches)),
      figure('Booking attempts', count(demand.booking_attempts), 'Bookings made, and requests that found no space'),
      figure('Booking conversion', percent(demand.booking_conversion.rate), rateNote(demand.booking_conversion, ['attempt', 'attempts'])),
      figure('Drivers who booked again', percent(demand.repeat_booking.rate), rateNote(demand.repeat_booking, ['driver', 'drivers'])),
      figure('Search to booking', duration(demand.search_to_booking_median_seconds), demand.search_sessions_measured ? `Median of ${plural(demand.search_sessions_measured, 'search session')}` : 'No search led to a booking yet'),
    ]),
    section('Revenue', [
      figure('Bookings paid for', money(revenue.gmv_paise), 'Gross booking value captured'),
      figure('Commission', money(revenue.commission_paise), 'After refunds'),
      figure('Average booking', money(revenue.average_booking_value_paise)),
      figure('Per live listing', money(revenue.revenue_per_listing_paise)),
      figure('Late fees collected', money(revenue.penalty_revenue_paise), `ParkEase’s share ${money(revenue.platform_penalty_paise)}`),
    ]),
    section('Trust', [
      figure('Gate scans allowed', percent(trust.qr_scans.rate), rateNote(trust.qr_scans, ['scan', 'scans'])),
      figure('Refused gate scans', count(trust.failed_access_attempts)),
      figure('Booking conflicts', count(trust.booking_conflicts), 'Requests that found no free space'),
      figure('Payment failures', percent(trust.payment_failure.rate), rateNote(trust.payment_failure, ['settled payment', 'settled payments'])),
      figure('Bookings refunded', percent(trust.refund.rate), `${rateNote(trust.refund, ['paid booking', 'paid bookings'])}; ${money(trust.refunded_paise)} in all`),
      figure('Disputes', percent(trust.dispute.rate), rateNote(trust.dispute, ['confirmed booking', 'confirmed bookings'])),
      figure('Risk flags raised', count(trust.risk_flags)),
    ], byRule.length
      ? miniTable('Risk flags raised, by rule', ['Rule', 'Flags'], byRule.map(([rule, flags]) => [
        link(`/admin/risk.html?status=ALL&rule=${encodeURIComponent(rule)}`, RULE_LABELS[rule] || rule), count(flags),
      ]), [1])
      : null),
  ];
}

function hotZonesView(zones) {
  const box = element('section', 'admin-section');
  box.setAttribute('aria-labelledby', 'hot-zones-title');
  const heading = element('h2', 'admin-section__title', 'Busiest search areas');
  heading.id = 'hot-zones-title';
  box.append(heading);
  const hours = Math.round(zones.window_seconds / 3600);
  box.append(element('p', 'admin-section__text', `Where drivers searched most in the last ${hours === 1 ? 'hour' : plural(hours, 'hour')}, whatever the period above. Each area is about 1.2 by 0.6 km.`));
  if (!zones.available) {
    box.append(note('These counts live in Redis, which is not answering right now. Everything else on this page still works.', 'warning'));
    return box;
  }
  if (!zones.items.length) {
    box.append(element('p', 'muted', 'No searches in this window yet.'));
    return box;
  }
  box.append(miniTable('Busiest search areas', ['Area (centre)', 'Searches', ''], zones.items.map((zone) => [
    `${zone.lat.toFixed(4)}, ${zone.lng.toFixed(4)}`,
    count(zone.searches),
    link(`/search.html?lat=${zone.lat.toFixed(5)}&lng=${zone.lng.toFixed(5)}`, 'See listings there'),
  ]), [1]));
  return box;
}

function start() {
  const page = frame();
  const mount = document.querySelector('[data-metrics]');
  const form = document.querySelector('[data-filters]');
  const query = readQuery();
  const period = form.querySelector('[data-filter="period"]');
  const fromInput = form.querySelector('[data-filter="from"]');
  const toInput = form.querySelector('[data-filter="to"]');
  const today = () => toLocalValue(new Date()).slice(0, 10);
  const daysBack = (days) => toLocalValue(new Date(Date.now() - (days - 1) * DAY_MS)).slice(0, 10);
  let loaded = false;

  // Typing a date makes the period "Choose dates"; a preset fills in its dates.
  for (const input of [fromInput, toInput]) input.addEventListener('change', () => { period.value = 'custom'; });
  const values = bindFilters(form, query, () => load());
  if (!query.period && (query.from || query.to)) period.value = 'custom';

  async function load() {
    if (period.value !== 'custom') {
      fromInput.value = daysBack(Number(period.value));
      toInput.value = today();
    }
    const { from, to } = values();
    if (from && to && from > to) {
      mount.replaceChildren(note('The first date is after the last one.', 'warning'));
      return;
    }
    writeQuery(period.value === 'custom' ? { period: 'custom', from, to } : { period: period.value });
    const range = dayRange(from, to);
    mount.setAttribute('aria-busy', 'true');
    try {
      const [summary, zones] = await Promise.all([
        apiAuthed('GET', '/admin/metrics/summary', { params: range }),
        apiAuthed('GET', '/admin/metrics/hotzones', { params: { limit: 10 } }).catch(() => ({ window_seconds: 0, available: false, items: [] })),
      ]);
      const caption = element('p', 'admin-count', `${formatDate(summary.from)} to ${formatDate(new Date(new Date(summary.to).getTime() - 1))}, India time`);
      caption.setAttribute('role', 'status');
      mount.replaceChildren(caption, ...summaryView(summary).filter(Boolean), hotZonesView(zones));
      if (!loaded) page.show();
      loaded = true;
    } catch (error) {
      if (!loaded) page.fail(error);
      else mount.replaceChildren(note(error.message || 'We could not load the metrics.', 'warning'));
    } finally {
      mount.setAttribute('aria-busy', 'false');
    }
  }

  load();
}
