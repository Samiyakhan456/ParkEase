// admin/payments.html (spec 15.4, ADMIN-F5, PAY-F*, PEN-F7, EARN-F*): three tabs (owner's choice at
// Gate 9b). Payments: every payment with its provider events and ledger entries, and refunds
// of booking payments. Late fees: retry or waive one that could not be collected. Payouts:
// what each host was paid, and "Pay hosts now" to run the payout job at once.
import { apiAuthed, newIdempotencyKey } from '../api.js';
import {
  PAYMENT_STATUS, PAYMENT_TYPE, actionButton, adminHref, bindFilters, block, createList, createPane,
  facts, frame, initAdmin, linkedFilters, miniTable, note, readQuery, rupeesField, tabs, withReason,
  writeQuery,
} from '../admin.js';
import { formatPaise, plural } from '../format.js';
import { bookingReference } from '../pass.js';
import { formatDate, formatDateTime } from '../time.js';
import { confirmAction, element, link, statusChip, toast } from '../ui.js';

const COLLECTION = { PENDING_COLLECTION: 'Owed', COLLECTED: 'Collected', WAIVED: 'Waived' };
const PAYOUT_STATUS = { PENDING: 'Pending', PROCESSING: 'Being paid', COMPLETED: 'Paid', FAILED: 'Failed' };
const ACCOUNTS = {
  HOST_PENDING: 'Host, not yet released',
  HOST_AVAILABLE: 'Host, ready to pay out',
  HOST_PAID: 'Host, paid out',
  PLATFORM_COMMISSION: 'ParkEase commission',
  PLATFORM_PENALTY: 'ParkEase share of late fees',
};
const REFUNDABLE = new Set(['CAPTURED', 'PARTIALLY_REFUNDED']);

if (initAdmin('payments')) start();

function words(code) {
  if (!code) return '';
  const text = code.replaceAll('_', ' ').replaceAll('.', ': ').toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function account(name) {
  const [kind, id] = name.split(':');
  const label = ACCOUNTS[kind] || words(kind);
  if (!id) return label;
  const wrap = element('span', '', `${label} `);
  wrap.append(link(adminHref('hosts.html', { id }), id.slice(0, 8).toUpperCase(), 'text-link ref'));
  return wrap;
}

function start() {
  const page = frame();
  const query = readQuery();
  const tab = ['fees', 'payouts'].includes(query.tab) ? query.tab : 'payments';
  tabs(document.querySelector('[data-tabs]'), tab, [['payments', 'Payments'], ['fees', 'Late fees'], ['payouts', 'Payouts']]);
  ({ payments, fees, payouts })[tab](page, query, tab);
}

// Shared by the tabs: filters, links' filters as chips, the pane and the address bar.
function setup(form, query, tab, linkedNames) {
  form.hidden = false;
  const split = document.querySelector('[data-split]');
  const chips = document.querySelector('[data-chips]');
  const state = { openId: query.id || null, split };
  state.linked = Object.fromEntries(linkedNames.map(({ name }) => [name, query[name] || '']));
  state.values = bindFilters(form, query, () => {
    state.openId = null;
    state.pane.close();
    state.refresh();
  });
  state.sync = () => writeQuery({ tab: tab === 'payments' ? '' : tab, ...state.linked, ...state.values(), id: state.openId });
  state.params = () => ({ ...state.linked, ...state.values() });
  state.pane = createPane(split, {
    onClose: () => {
      state.openId = null;
      state.list.select(null);
      state.sync();
    },
  });
  const drawChips = () => linkedFilters(chips, linkedNames.map((filter) => ({ ...filter, value: state.linked[filter.name] })), (name) => {
    state.linked[name] = '';
    drawChips();
    state.refresh({ focusCount: true });
  });
  drawChips();
  state.refresh = async (options = {}) => {
    state.sync();
    await state.list.reload(options);
    if (state.openId && state.reopen) state.reopen(state.openId);
  };
  return state;
}

// A payment's events and ledger entries, shared by the Payments and Late fees tabs.
function paymentRecords(detail) {
  return [
    block(`Provider events (${detail.events.length})`, detail.events.length
      ? miniTable('Provider events', ['When', 'Event', 'Change', 'Problem'], detail.events.map((event) => [
        formatDateTime(event.at),
        words(event.event_type),
        event.to_status && event.to_status !== event.from_status
          ? `${event.from_status ? `${PAYMENT_STATUS[event.from_status] || event.from_status} → ` : ''}${PAYMENT_STATUS[event.to_status] || event.to_status}`
          : '',
        words(event.anomaly),
      ]))
      : element('p', 'muted', 'No events yet.')),
    block(`Ledger entries (${detail.ledger.length})`, detail.ledger.length
      ? miniTable('Ledger entries', ['When', 'Account', 'Entry', 'Amount'], detail.ledger.map((entry) => [
        formatDateTime(entry.at), account(entry.account), words(entry.entry_type), formatPaise(entry.amount_paise),
      ]), [3])
      : element('p', 'muted', 'No money has moved for this payment.')),
  ];
}

// ---------- payments ----------

function payments(page, query, tab) {
  const state = setup(document.querySelector('[data-payment-filters]'), query, tab, [
    { name: 'booking_id', label: 'Booking' },
    { name: 'user_id', label: 'Payer' },
  ]);
  const { pane } = state;

  state.list = createList({
    mount: state.split.querySelector('[data-list]'),
    caption: 'Payments, newest first',
    firstLabel: 'Payment',
    noun: ['payment', 'payments'],
    openLabel: (payment) => `${PAYMENT_TYPE[payment.payment_type] || payment.payment_type} · ${formatPaise(payment.amount_paise)}`,
    openSub: (payment) => bookingReference(payment.booking_id),
    columns: [
      { label: 'Status', cell: (payment) => statusChip(payment.status, PAYMENT_STATUS[payment.status] || payment.status) },
      { label: 'Refunded', cell: (payment) => (payment.refunded_paise ? formatPaise(payment.refunded_paise) : ''), numeric: true },
      { label: 'Provider', cell: (payment) => payment.provider },
      { label: 'Made', cell: (payment) => formatDate(payment.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/payments', { params: { ...state.params(), limit, offset } }),
    empty: () => ({ title: 'No payments match', text: 'Try another type or status, or remove a filter.' }),
    onOpen: (payment, button) => open(payment.id, button),
  });

  async function open(id, from = null) {
    state.openId = id;
    state.list.select(id);
    state.sync();
    pane.loading('Payment', from);
    try {
      show(await apiAuthed('GET', `/admin/payments/${id}`), from);
    } catch (error) {
      pane.open('Payment', [note(error.message || 'We could not load this payment.', 'warning')], { from });
    }
  }

  function show(payment, from) {
    const actions = element('div', 'admin-actions');
    const left = payment.amount_paise - payment.refunded_paise;
    if (payment.payment_type === 'BOOKING' && REFUNDABLE.has(payment.status) && left > 0) {
      actions.append(actionButton('Refund', () => refund(payment, left)));
    }
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('bookings.html', { id: payment.booking_id }), 'The booking'),
      link(adminHref('users.html', { id: payment.user_id }), 'Who paid'),
    );
    if (payment.original_payment_id) links.append(link(adminHref('payments.html', { id: payment.original_payment_id }), 'The payment refunded'));
    links.append(link(adminHref('audit.html', { entity_type: 'payment', entity_id: payment.id }), 'Audit trail'));
    pane.open(`${PAYMENT_TYPE[payment.payment_type] || payment.payment_type} ${formatPaise(payment.amount_paise)}`, [
      payment.failure_reason ? note(`Failed: ${words(payment.failure_reason)}`, 'warning') : null,
      facts([
        ['Status', statusChip(payment.status, PAYMENT_STATUS[payment.status] || payment.status)],
        ['Booking', bookingReference(payment.booking_id)],
        ['Amount', formatPaise(payment.amount_paise)],
        ['Refunded', payment.payment_type === 'BOOKING' ? formatPaise(payment.refunded_paise) : undefined],
        ['Reason', payment.reason || undefined],
        ['Late fee', payment.collection_status ? COLLECTION[payment.collection_status] || payment.collection_status : undefined],
        ['Attempts', payment.retry_count ? String(payment.retry_count) : undefined],
        ['Next attempt', payment.next_retry_at ? formatDateTime(payment.next_retry_at) : undefined],
        ['Provider', payment.provider],
        ['Provider reference', payment.provider_transaction_id],
        ['Made', formatDateTime(payment.created_at)],
        ['Last change', formatDateTime(payment.updated_at)],
        ['Id', payment.id],
      ]),
      actions.childElementCount ? block('Actions', actions) : null,
      ...paymentRecords(payment),
      block('More about it', links),
    ], { from });
  }

  async function refund(payment, left) {
    const amount = rupeesField({ id: 'refund-amount', label: 'Amount to refund (₹)', max: left, initial: String(left / 100), hint: `Up to ${formatPaise(left)}, what is left of this payment. The driver is refunded to the way they paid.` });
    const key = newIdempotencyKey(); // one per dialog: trying again cannot refund twice
    const done = await withReason({
      title: `Refund booking ${bookingReference(payment.booking_id)}?`,
      confirmLabel: 'Refund',
      destructive: true,
      max: 300,
      content: [amount.field],
      run: (reason) => apiAuthed('POST', `/admin/payments/${payment.id}/refund`, {
        body: { amount_paise: amount.value(), reason },
        headers: { 'Idempotency-Key': key },
      }),
    });
    if (!done) return;
    toast(`Refund of ${formatPaise(done.amount_paise)} started`);
    // The refund is a payment of its own: reload the list so it shows, then the payment again.
    await state.list.reload();
    const updated = await apiAuthed('GET', `/admin/payments/${payment.id}`).catch(() => null);
    if (updated) {
      state.list.select(updated.id);
      show(updated, state.list.opener(updated.id));
    }
  }

  page.show();
  state.refresh();
  if (state.openId) open(state.openId);
}

// ---------- late fees ----------

function fees(page, query, tab) {
  const state = setup(document.querySelector('[data-fee-filters]'), query, tab, []);
  const { pane } = state;

  state.list = createList({
    mount: state.split.querySelector('[data-list]'),
    caption: 'Late fees, newest first',
    firstLabel: 'Late fee',
    noun: ['late fee', 'late fees'],
    openLabel: (fee) => formatPaise(fee.amount_paise),
    openSub: (fee) => bookingReference(fee.booking_id),
    columns: [
      { label: 'Collection', cell: (fee) => statusChip(fee.collection_status || fee.status, COLLECTION[fee.collection_status] || PAYMENT_STATUS[fee.status] || fee.status) },
      { label: 'Attempts', cell: (fee) => String(fee.retry_count), numeric: true },
      { label: 'Next attempt', cell: (fee) => (fee.needs_attention ? 'Needs you' : fee.next_retry_at ? formatDateTime(fee.next_retry_at) : ''), nowrap: true },
      { label: 'Made', cell: (fee) => formatDate(fee.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/penalties', { params: { ...state.params(), limit, offset } }),
    empty: () => ({ title: 'No late fees here', text: 'Nothing is in this state right now.' }),
    onOpen: (fee, button) => open(fee, button),
  });

  async function open(fee, from = null) {
    state.openId = fee.id;
    state.list.select(fee.id);
    state.sync();
    pane.loading('Late fee', from);
    try {
      show(fee, await apiAuthed('GET', `/admin/payments/${fee.id}`), from);
    } catch (error) {
      pane.open('Late fee', [note(error.message || 'We could not load this late fee.', 'warning')], { from });
    }
  }
  state.reopen = (id) => {
    const found = state.list.find(id);
    if (found) open(found, state.list.opener(id));
  };

  function show(fee, detail, from) {
    const owed = ['CREATED', 'FAILED'].includes(fee.status);
    const actions = element('div', 'admin-actions');
    if (owed) {
      actions.append(actionButton('Try to collect now', () => retry(fee)));
      const waive = actionButton('Waive it', () => waiveFee(fee), { tone: 'danger' });
      actions.append(waive);
    }
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('bookings.html', { id: fee.booking_id }), 'The booking'),
      link(adminHref('users.html', { id: fee.user_id }), 'The driver'),
      link(adminHref('audit.html', { entity_type: 'payment', entity_id: fee.id }), 'Audit trail'),
    );
    pane.open(`Late fee ${formatPaise(fee.amount_paise)}`, [
      fee.needs_attention ? note('Every automatic attempt to collect it failed. Try again now, or waive it.', 'warning') : null,
      facts([
        ['Collection', statusChip(fee.collection_status || fee.status, COLLECTION[fee.collection_status] || PAYMENT_STATUS[fee.status] || fee.status)],
        ['Payment status', PAYMENT_STATUS[fee.status] || fee.status],
        ['Booking', bookingReference(fee.booking_id)],
        ['Amount', formatPaise(fee.amount_paise)],
        ['Last failure', fee.failure_reason ? words(fee.failure_reason) : undefined],
        ['Attempts', String(fee.retry_count)],
        ['Next attempt', fee.next_retry_at ? formatDateTime(fee.next_retry_at) : null],
        ['Reason', fee.reason || undefined],
        ['Made', formatDateTime(fee.created_at)],
        ['Id', fee.id],
      ]),
      actions.childElementCount ? block('Actions', actions) : null,
      ...paymentRecords(detail),
      block('More about it', links),
    ], { from });
  }

  async function after(updated, message) {
    toast(message);
    state.list.replace(updated);
    open(updated, state.list.opener(updated.id));
  }

  async function retry(fee) {
    const updated = await confirmAction({
      title: `Try to collect ${formatPaise(fee.amount_paise)} now?`,
      text: 'ParkEase charges the driver’s saved payment again straight away.',
      confirmLabel: 'Try now',
      onConfirm: () => apiAuthed('POST', `/admin/penalties/${fee.id}/retry`),
    });
    if (updated) after(updated, updated.status === 'CAPTURED' ? 'Late fee collected' : 'Collection attempted');
  }

  async function waiveFee(fee) {
    const updated = await withReason({
      title: `Waive this ${formatPaise(fee.amount_paise)} late fee?`,
      text: 'The driver no longer owes it and it is not collected again.',
      confirmLabel: 'Waive',
      destructive: true,
      max: 300,
      run: (reason) => apiAuthed('POST', `/admin/penalties/${fee.id}/waive`, { body: { reason } }),
    });
    if (updated) after(updated, 'Late fee waived');
  }

  page.show();
  state.refresh();
}

// ---------- payouts ----------

function payouts(page, query, tab) {
  const state = setup(document.querySelector('[data-payout-filters]'), query, tab, [{ name: 'host_id', label: 'Host' }]);
  const { pane } = state;
  const headActions = document.querySelector('[data-head-actions]');
  headActions.hidden = false;
  const payButton = headActions.querySelector('[data-pay-hosts]');

  // A host's first payout covers everything before it: it has no period start.
  const period = (payout) => (!payout.period_start
    ? `Up to ${formatDate(payout.period_end)}`
    : `${formatDate(payout.period_start)} – ${formatDate(payout.period_end)}`);
  state.list = createList({
    mount: state.split.querySelector('[data-list]'),
    caption: 'Payouts, newest first',
    firstLabel: 'Payout',
    noun: ['payout', 'payouts'],
    openLabel: (payout) => formatPaise(payout.net_paise),
    openSub: period,
    columns: [
      { label: 'Status', cell: (payout) => statusChip(payout.status, PAYOUT_STATUS[payout.status] || payout.status) },
      { label: 'Bookings', cell: (payout) => String(payout.items.length), numeric: true },
      { label: 'Attempts', cell: (payout) => String(payout.attempts), numeric: true },
      { label: 'Made', cell: (payout) => formatDate(payout.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/payouts', { params: { ...state.params(), limit, offset } }),
    empty: () => ({ title: 'No payouts here', text: 'Payouts appear once hosts have earnings ready to be paid.' }),
    onOpen: (payout, button) => show(payout, button),
  });
  state.reopen = (id) => {
    const found = state.list.find(id);
    if (found) show(found, state.list.opener(id));
  };

  function show(payout, from = null) {
    state.openId = payout.id;
    state.list.select(payout.id);
    state.sync();
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('hosts.html', { id: payout.host_id }), 'The host'),
      link(adminHref('audit.html', { entity_type: 'payout_run' }), 'Payout runs in the audit log'),
    );
    pane.open(`Payout ${formatPaise(payout.net_paise)}`, [
      payout.status === 'FAILED' && payout.failure_reason ? note(`Failed: ${words(payout.failure_reason)}`, 'warning') : null,
      facts([
        ['Status', statusChip(payout.status, PAYOUT_STATUS[payout.status] || payout.status)],
        ['Earnings from', period(payout)],
        ['Bookings', formatPaise(payout.gross_paise)],
        ['Commission', `− ${formatPaise(payout.commission_paise)}`],
        ['Refunds', payout.refunds_paise ? `− ${formatPaise(payout.refunds_paise)}` : formatPaise(0)],
        ['Late fees (host share)', `+ ${formatPaise(payout.penalty_share_paise)}`],
        ['Paid to the host', formatPaise(payout.net_paise)],
        ['Attempts', String(payout.attempts)],
        ['Provider reference', payout.provider_reference],
        ['Made', formatDateTime(payout.created_at)],
        ['Paid', payout.completed_at ? formatDateTime(payout.completed_at) : null],
        ['Id', payout.id],
      ]),
      block(`Bookings in it (${payout.items.length})`, miniTable('Bookings in this payout', ['Booking', 'Amount'], payout.items.map((item) => [
        link(adminHref('bookings.html', { id: item.booking_id }), bookingReference(item.booking_id)),
        formatPaise(item.amount_paise),
      ]), [1])),
      block('More about it', links),
    ], { from });
  }

  payButton.addEventListener('click', async () => {
    const key = newIdempotencyKey();
    const result = await confirmAction({
      title: 'Pay hosts now?',
      text: 'This runs the weekly payout at once: every host with released earnings of at least the minimum payout is paid. It cannot be undone.',
      confirmLabel: 'Pay hosts',
      onConfirm: () => apiAuthed('POST', '/admin/payouts/process', { headers: { 'Idempotency-Key': key } }),
    });
    if (!result) return;
    if (result.created === 0) toast('No host was due a payout');
    else if (result.completed === result.created) toast(`${plural(result.created, 'host')} paid`);
    else toast(`${plural(result.created, 'payout')} made: ${result.completed} paid, ${result.failed} failed`, { tone: result.failed ? 'error' : 'success' });
    state.refresh({ focusCount: true });
  });

  page.show();
  state.refresh();
}
