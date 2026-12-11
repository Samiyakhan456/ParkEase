// admin/bookings.html (spec 15.4, ADMIN-F4): look up bookings by status, start date, driver or
// listing, and open one to see its price, the terms it was made with and every change of status.
import { apiAuthed } from '../api.js';
import {
  adminHref, bindFilters, block, createList, createPane, dayRange, facts, frame, initAdmin,
  linkedFilters, miniTable, note, readQuery, writeQuery,
} from '../admin.js';
import { BOOKING_STATUS } from '../host.js';
import { VEHICLE_LABELS, formatPaise, plural } from '../format.js';
import { bookingReference } from '../pass.js';
import { formatDate, formatDateTime, formatPeriod } from '../time.js';
import { element, link, statusChip } from '../ui.js';

const ACTORS = { driver: 'Driver', host: 'Host', admin: 'Admin', system: 'ParkEase', payment: 'Payment', scanner: 'Gate scanner' };
// Reasons the system writes as codes; people's own reasons show as they wrote them.
const REASONS = {
  hold_expired: 'Not paid in time',
  payment_received: 'Payment received',
  payment_failed: 'Payment failed',
  late_payment: 'Paid after the hold ended',
  booking_unavailable: 'The space was no longer free',
  listing_deactivated: 'Listing taken offline',
  dispute_resolved: 'Dispute settled',
};
const LINKED = [
  { name: 'user_id', label: 'Driver' },
  { name: 'listing_id', label: 'Listing' },
];

if (initAdmin('bookings')) start();

function bookingStatus(status) {
  return statusChip(status, BOOKING_STATUS[status] || status);
}

function start() {
  const page = frame();
  const split = document.querySelector('[data-split]');
  const chips = document.querySelector('[data-chips]');
  const query = readQuery();
  let openId = query.id || null;
  const linked = Object.fromEntries(LINKED.map(({ name }) => [name, query[name] || '']));

  const values = bindFilters(document.querySelector('[data-filters]'), query, () => {
    openId = null;
    pane.close();
    refresh();
  });
  const sync = () => writeQuery({ ...linked, ...values(), id: openId });
  const params = () => {
    const { status, from, to } = values();
    return { ...linked, status, ...dayRange(from, to) };
  };

  const pane = createPane(split, {
    onClose: () => {
      openId = null;
      list.select(null);
      sync();
    },
  });

  const list = createList({
    mount: split.querySelector('[data-list]'),
    caption: 'Bookings, the latest start first',
    firstLabel: 'Booking',
    noun: ['booking', 'bookings'],
    openLabel: (booking) => bookingReference(booking.id),
    openSub: (booking) => booking.listing.title,
    columns: [
      { label: 'Status', cell: (booking) => bookingStatus(booking.status) },
      { label: 'When', cell: (booking) => formatPeriod(booking.start_time, booking.end_time) },
      { label: 'Amount', cell: (booking) => formatPaise(booking.price.amount_paise), numeric: true },
      { label: 'Made', cell: (booking) => formatDate(booking.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/bookings', { params: { ...params(), limit, offset } }),
    empty: () => ({ title: 'No bookings match', text: 'Try another status or dates, or remove a filter.' }),
    onOpen: (booking, button) => open(booking.id, button),
  });

  function drawChips() {
    linkedFilters(chips, LINKED.map((filter) => ({ ...filter, value: linked[filter.name] })), (name) => {
      linked[name] = '';
      drawChips();
      refresh({ focusCount: true });
    });
  }

  async function open(id, from = null) {
    openId = id;
    list.select(id);
    sync();
    pane.loading(bookingReference(id), from);
    try {
      show(await apiAuthed('GET', `/admin/bookings/${id}`), from);
    } catch (error) {
      pane.open(bookingReference(id), [note(error.message || 'We could not load this booking.', 'warning')], { from });
    }
  }

  function show(booking, from) {
    const { price, cancellation, overstay } = booking;
    const history = miniTable('Status history', ['When', 'Change', 'By', 'Reason'], booking.history.map((change) => [
      formatDateTime(change.at),
      `${change.from_status ? `${BOOKING_STATUS[change.from_status] || change.from_status} → ` : ''}${BOOKING_STATUS[change.to_status] || change.to_status}`,
      ACTORS[change.actor] || change.actor,
      REASONS[change.reason] || change.reason,
    ]));
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('users.html', { id: booking.user_id }), 'The driver'),
      link(adminHref('listings.html', { id: booking.listing.id }), 'The listing'),
      link(adminHref('payments.html', { booking_id: booking.id }), 'Payments'),
      link(adminHref('access-logs.html', { booking_id: booking.id }), 'Access logs'),
      link(adminHref('audit.html', { entity_type: 'booking', entity_id: booking.id }), 'Audit trail'),
    );
    pane.open(bookingReference(booking.id), [
      booking.status === 'CANCELLED' && booking.cancel_reason ? note(`Cancelled: ${booking.cancel_reason}`) : null,
      facts([
        ['Status', bookingStatus(booking.status)],
        ['Listing', booking.listing.title],
        ['Space', `Space ${booking.slot_index}`],
        ['Vehicle', VEHICLE_LABELS[booking.vehicle_type] || booking.vehicle_type],
        ['When', formatPeriod(booking.start_time, booking.end_time)],
        ['Price', `${plural(price.units, price.unit)} × ${formatPaise(price.unit_price_paise)} = ${formatPaise(price.amount_paise)}`],
        ['Late fee', booking.late_fee_paise ? formatPaise(booking.late_fee_paise) : undefined],
        ['Hold ends', booking.status === 'PENDING' && booking.reserved_until ? formatDateTime(booking.reserved_until) : undefined],
        ['Entered', booking.checked_in_at ? formatDateTime(booking.checked_in_at) : null],
        ['Left', booking.checked_out_at ? formatDateTime(booking.checked_out_at) : null],
        ['Cancelled', booking.cancelled_at ? formatDateTime(booking.cancelled_at) : undefined],
        ['Made', formatDateTime(booking.created_at)],
        ['Id', booking.id],
      ]),
      block('Terms it was made with', facts([
        ['Full refund until', formatDateTime(cancellation.full_refund_until)],
        ['Then refunded', `${cancellation.partial_refund_bps / 100}% until ${formatDateTime(cancellation.no_refund_from)}`],
        ['Refund if cancelled now', booking.refund_if_cancelled_paise === null ? 'Cannot be cancelled now' : formatPaise(booking.refund_if_cancelled_paise)],
        ['Late fee', `${formatPaise(overstay.fee_per_block_paise)} per ${overstay.block_minutes} minutes, after ${overstay.grace_minutes} minutes’ grace`],
      ])),
      block(`Status history (${booking.history.length})`, history),
      block('More about it', links),
    ], { from });
  }

  async function refresh(options = {}) {
    sync();
    await list.reload(options);
  }

  drawChips();
  page.show();
  refresh();
  if (openId) open(openId);
}
