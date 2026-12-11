// admin/access-logs.html (spec 15.4, ACCESS-F8, ADMIN-F9): every pass scanned at every gate and
// every driver let in or out by hand, newest first. A refused scan with a booking can be
// overridden by hand from its detail, with a reason (QR-R7, ACCESS-F9), as hosts can.
import { apiAuthed } from '../api.js';
import {
  actionButton, adminHref, bindFilters, block, createList, createPane, dayRange, facts, frame,
  initAdmin, linkedFilters, note, readQuery, shortId, writeQuery,
} from '../admin.js';
import { ACCESS_ACTIONS, ACCESS_REASONS, overrideAccess } from '../host.js';
import { bookingReference } from '../pass.js';
import { formatDateTime } from '../time.js';
import { element, link, statusChip } from '../ui.js';

const LINKED = [
  { name: 'listing_id', label: 'Listing' },
  { name: 'gate_id', label: 'Gate' },
  { name: 'booking_id', label: 'Booking' },
];

if (initAdmin('access-logs')) start();

function result(entry) {
  return entry.success ? statusChip('confirmed', 'Allowed') : statusChip('failed', 'Refused'); // as on the host page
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
    const { action, success, from, to } = values();
    const range = dayRange(from, to);
    return { ...linked, action, success, since: range.from, until: range.to };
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
    caption: 'Access log, newest first',
    firstLabel: 'When',
    noun: ['entry', 'entries'],
    openLabel: (entry) => formatDateTime(entry.scanned_at),
    openSub: (entry) => ACCESS_ACTIONS[entry.action] || entry.action,
    columns: [
      { label: 'Result', cell: result },
      { label: 'Why', cell: (entry) => (entry.reason ? ACCESS_REASONS[entry.reason] || entry.reason : entry.override_reason || '') },
      { label: 'Booking', cell: (entry) => (entry.booking_id ? bookingReference(entry.booking_id) : ''), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/access-logs', { params: { ...params(), limit, offset } }),
    empty: () => ({ title: 'Nothing logged', text: 'No scans or manual entries match these filters.' }),
    onOpen: (entry, button) => show(entry, button),
  });

  function drawChips() {
    linkedFilters(chips, LINKED.map((filter) => ({ ...filter, value: linked[filter.name] })), (name) => {
      linked[name] = '';
      drawChips();
      refresh({ focusCount: true });
    });
  }

  function show(entry, from = null) {
    openId = entry.id;
    list.select(entry.id);
    sync();
    const refusedScan = !entry.success && entry.booking_id && (entry.action === 'ENTRY' || entry.action === 'EXIT');
    const actions = element('div', 'admin-actions');
    if (refusedScan) {
      const entering = entry.action === 'ENTRY';
      actions.append(actionButton(entering ? 'Let in by hand' : 'Let out by hand', async () => {
        const done = await overrideAccess({
          bookingId: entry.booking_id,
          reference: bookingReference(entry.booking_id),
          entry: entering,
          gateId: entry.gate_id,
        });
        if (done) refresh({ focusCount: true });
      }));
    }
    const links = element('div', 'admin-actions');
    if (entry.booking_id) links.append(link(adminHref('bookings.html', { id: entry.booking_id }), 'The booking'));
    links.append(link(adminHref('listings.html', { id: entry.listing_id }), 'The listing'));
    if (entry.gate_id) links.append(link(adminHref('access-logs.html', { gate_id: entry.gate_id }), 'Everything at this gate'));
    if (entry.actor_user_id) links.append(link(adminHref('users.html', { id: entry.actor_user_id }), entry.success ? 'Who let them through' : 'Who tried'));
    pane.open(ACCESS_ACTIONS[entry.action] || entry.action, [
      refusedScan ? note('The pass was refused. If the driver should get through, let them through by hand with a reason.') : null,
      facts([
        ['When', formatDateTime(entry.scanned_at)],
        ['Result', result(entry)],
        ['Why refused', entry.reason ? ACCESS_REASONS[entry.reason] || entry.reason : undefined],
        ['Reason given', entry.override_reason || undefined],
        ['Booking', entry.booking_id ? bookingReference(entry.booking_id) : null],
        ['Gate', shortId(entry.gate_id)],
        ['Scanner', entry.scanner_id ? shortId(entry.scanner_id) : 'By hand'],
        ['Request id', entry.request_id],
        ['Id', entry.id],
      ]),
      actions.childElementCount ? block('Actions', actions) : null,
      block('More about it', links),
    ], { from });
  }

  async function refresh(options = {}) {
    sync();
    await list.reload(options);
    if (openId) {
      const found = list.find(openId);
      if (found) show(found, list.opener(found.id));
    }
  }

  drawChips();
  page.show();
  refresh();
}
