// admin/disputes.html (spec 15.4, DISP-F*, ADMIN-F7): problems drivers and hosts reported. An
// admin starts looking into one, then resolves it (with a refund to the driver if one is due)
// or rejects it, with an answer both sides read. Every change is audited.
import { apiAuthed } from '../api.js';
import {
  DISPUTE_STATUS, actionButton, adminHref, bindFilters, block, createList, createPane, facts, frame,
  initAdmin, note, readQuery, rupeesField, withReason, writeQuery,
} from '../admin.js';
import { BOOKING_STATUS } from '../host.js';
import { formatPaise } from '../format.js';
import { bookingReference } from '../pass.js';
import { formatDate, formatDateTime } from '../time.js';
import { confirmAction, element, link, statusChip, toast } from '../ui.js';

const SIDES = { DRIVER: 'The driver', HOST: 'The host' };

if (initAdmin('disputes')) start();

function short(text, length = 70) {
  const value = (text || '').trim();
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}

function disputeStatus(status) {
  return statusChip(status, DISPUTE_STATUS[status] || status);
}

function start() {
  const page = frame();
  const split = document.querySelector('[data-split]');
  const query = readQuery();
  let openId = query.id || null;

  const values = bindFilters(document.querySelector('[data-filters]'), query, () => {
    openId = null;
    pane.close();
    refresh();
  });
  const sync = () => writeQuery({ ...values(), id: openId });

  const pane = createPane(split, {
    onClose: () => {
      openId = null;
      list.select(null);
      sync();
    },
  });

  const list = createList({
    mount: split.querySelector('[data-list]'),
    caption: 'Disputes, the oldest first',
    firstLabel: 'Booking',
    noun: ['dispute', 'disputes'],
    openLabel: (dispute) => bookingReference(dispute.booking_id),
    openSub: (dispute) => short(dispute.reason),
    columns: [
      { label: 'Opened by', cell: (dispute) => SIDES[dispute.opened_as] || dispute.opened_as },
      { label: 'Status', cell: (dispute) => disputeStatus(dispute.status) },
      { label: 'Booking cost', cell: (dispute) => formatPaise(dispute.booking_amount_paise), numeric: true },
      { label: 'Opened', cell: (dispute) => formatDate(dispute.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/disputes', { params: { ...values(), limit, offset } }),
    empty: () => ({ title: 'No disputes here', text: values().status === 'OPEN' ? 'Nobody is waiting for an answer.' : 'No dispute is in this state.' }),
    onOpen: (dispute, button) => open(dispute.id, button),
  });

  async function open(id, from = null) {
    openId = id;
    list.select(id);
    sync();
    pane.loading('Dispute', from);
    try {
      show(await apiAuthed('GET', `/admin/disputes/${id}`), from);
    } catch (error) {
      pane.open('Dispute', [note(error.message || 'We could not load this dispute.', 'warning')], { from });
    }
  }

  function show(dispute, from) {
    const settled = dispute.status === 'RESOLVED' || dispute.status === 'REJECTED';
    const actions = element('div', 'admin-actions');
    if (dispute.status === 'OPEN') {
      const review = actionButton('Start looking into it', () => startReview(dispute));
      review.classList.add('button--secondary');
      actions.append(review);
    }
    if (!settled) {
      actions.append(actionButton('Resolve', () => settle(dispute, 'RESOLVED')), actionButton('Reject', () => settle(dispute, 'REJECTED'), { tone: 'danger' }));
    }
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('bookings.html', { id: dispute.booking_id }), 'The booking'),
      link(adminHref('payments.html', { booking_id: dispute.booking_id }), 'Its payments'),
      link(adminHref('users.html', { id: dispute.driver_id }), 'The driver'),
      link(adminHref('users.html', { id: dispute.host_user_id }), 'The host'),
      link(adminHref('listings.html', { id: dispute.listing_id }), 'The listing'),
      link(adminHref('audit.html', { entity_type: 'dispute', entity_id: dispute.id }), 'Audit trail'),
    );
    pane.open(`Dispute on ${bookingReference(dispute.booking_id)}`, [
      !settled ? note('While it is open, the host’s earnings from this booking are held.') : null,
      facts([
        ['Status', disputeStatus(dispute.status)],
        ['Opened by', SIDES[dispute.opened_as] || dispute.opened_as],
        ['Booking', `${bookingReference(dispute.booking_id)} (${BOOKING_STATUS[dispute.booking_status] || dispute.booking_status})`],
        ['Booking cost', formatPaise(dispute.booking_amount_paise)],
        ['Opened', formatDateTime(dispute.created_at)],
        ['Settled', dispute.resolved_at ? formatDateTime(dispute.resolved_at) : undefined],
        ['Refund', settled ? formatPaise(dispute.refund_paise) : undefined],
        ['Id', dispute.id],
      ]),
      block('What they said', element('p', 'admin-quote', dispute.reason)),
      dispute.resolution ? block('The answer both sides read', element('p', 'admin-quote', dispute.resolution)) : null,
      actions.childElementCount ? block('Actions', actions) : null,
      block('More about it', links),
    ], { from });
  }

  function update(dispute, body) {
    return apiAuthed('PATCH', `/admin/disputes/${dispute.id}`, { body });
  }

  async function after(updated, message) {
    toast(message);
    list.replace(updated);
    show(updated, list.opener(updated.id));
  }

  async function startReview(dispute) {
    const updated = await confirmAction({
      title: 'Start looking into this dispute?',
      text: 'Both sides see that someone is on it.',
      confirmLabel: 'Start',
      onConfirm: () => update(dispute, { status: 'UNDER_REVIEW' }),
    });
    if (updated) after(updated, 'Dispute being looked into');
  }

  async function settle(dispute, status) {
    const resolve = status === 'RESOLVED';
    const refund = resolve
      ? rupeesField({
        id: 'dispute-refund',
        label: 'Refund to the driver (₹, optional)',
        max: dispute.booking_amount_paise,
        optional: true,
        hint: `Up to the booking cost, ${formatPaise(dispute.booking_amount_paise)}, less anything already refunded. Leave it empty for no refund.`,
      })
      : null;
    const updated = await withReason({
      title: resolve ? 'Resolve this dispute?' : 'Reject this dispute?',
      text: resolve
        ? 'The host’s held earnings are released, less any refund. Both sides are told.'
        : 'Nothing is refunded and the host’s held earnings are released. Both sides are told.',
      confirmLabel: resolve ? 'Resolve' : 'Reject',
      destructive: !resolve,
      label: 'Answer both sides will read',
      hint: 'What you decided and why. At least 3 characters; it is kept in the audit log.',
      max: 1000,
      content: refund ? [refund.field] : [],
      run: (resolution) => update(dispute, { status, resolution, refund_paise: refund ? refund.value() : 0 }),
    });
    if (!updated) return;
    after(updated, resolve
      ? `Dispute resolved${updated.refund_paise ? `, ${formatPaise(updated.refund_paise)} refunded` : ''}`
      : 'Dispute rejected');
  }

  async function refresh() {
    sync();
    await list.reload();
  }

  page.show();
  refresh();
  if (openId) open(openId);
}
