// admin/audit.html (spec 15.4, 13.3, ADMIN-F9): who changed what, newest first, filtered by action
// (a trailing "." matches every action that starts with it), kind of record, record, person
// and dates. Each entry opens with the values before and after the change.
import { apiAuthed } from '../api.js';
import {
  ROLE_LABELS, adminHref, bindFilters, block, createList, createPane, dayRange, facts, frame,
  initAdmin, jsonBlock, linkedFilters, readQuery, shortId, writeQuery,
} from '../admin.js';
import { formatDateTime } from '../time.js';
import { element, link } from '../ui.js';

const KINDS = {
  booking: 'Booking',
  dispute: 'Dispute',
  gate: 'Gate',
  host: 'Host',
  listing: 'Listing',
  payment: 'Payment',
  payout_run: 'Payout run',
  platform_config: 'Setting',
  review: 'Review',
  risk_flag: 'Risk flag',
  scanner_device: 'Scanner',
  user: 'User',
};
// Where a record of each kind opens in the console.
const PAGES = {
  booking: (id) => adminHref('bookings.html', { id }),
  dispute: (id) => adminHref('disputes.html', { status: 'ALL', id }),
  host: (id) => adminHref('hosts.html', { id }),
  listing: (id) => adminHref('listings.html', { id }),
  payment: (id) => adminHref('payments.html', { id }),
  risk_flag: (id) => adminHref('risk.html', { status: 'ALL', id }),
  user: (id) => adminHref('users.html', { id }),
  gate: (id) => adminHref('access-logs.html', { gate_id: id }),
  platform_config: () => '/admin/config.html',
  payout_run: () => adminHref('payments.html', { tab: 'payouts' }),
};
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

if (initAdmin('audit')) start();

function record(entry) {
  const kind = KINDS[entry.entity_type] || entry.entity_type;
  if (!entry.entity_id) return kind;
  return UUID.test(entry.entity_id) ? `${kind} ${entry.entity_id.slice(0, 8).toUpperCase()}` : `${kind}: ${entry.entity_id}`;
}

function who(entry) {
  if (!entry.actor_id) return 'ParkEase (automatic)';
  return `${ROLE_LABELS[entry.actor_role] || entry.actor_role || 'Someone'} ${entry.actor_id.slice(0, 8).toUpperCase()}`;
}

function start() {
  const page = frame();
  const split = document.querySelector('[data-split]');
  const chips = document.querySelector('[data-chips]');
  const query = readQuery();
  let openId = query.id || null;
  const linked = { actor_id: query.actor_id || '' };

  const values = bindFilters(document.querySelector('[data-filters]'), query, () => {
    openId = null;
    pane.close();
    refresh({ focusCount: true });
  });
  const sync = () => writeQuery({ ...linked, ...values(), id: openId });
  const params = () => {
    const { from, to, ...rest } = values();
    return { ...linked, ...rest, ...dayRange(from, to) };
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
    caption: 'Audit log, newest first',
    firstLabel: 'Action',
    noun: ['entry', 'entries'],
    openLabel: (entry) => entry.action,
    openSub: record,
    columns: [
      { label: 'Who', cell: who },
      { label: 'When', cell: (entry) => formatDateTime(entry.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/audit-logs', { params: { ...params(), limit, offset } }),
    empty: () => ({ title: 'No entries match', text: 'Try a shorter action (such as "host.") or other dates.' }),
    onOpen: (entry, button) => show(entry, button),
  });

  function drawChips() {
    linkedFilters(chips, [{ name: 'actor_id', label: 'Person', value: linked.actor_id }], () => {
      linked.actor_id = '';
      drawChips();
      refresh({ focusCount: true });
    });
  }

  function show(entry, from = null) {
    openId = entry.id;
    list.select(entry.id);
    sync();
    const opens = PAGES[entry.entity_type];
    const links = element('div', 'admin-actions');
    if (opens && entry.entity_id) links.append(link(opens(entry.entity_id), `Open the ${(KINDS[entry.entity_type] || 'record').toLowerCase()}`));
    if (entry.entity_id) links.append(link(adminHref('audit.html', { entity_type: entry.entity_type, entity_id: entry.entity_id }), 'Every change to it'));
    if (entry.actor_id) {
      links.append(
        link(adminHref('users.html', { id: entry.actor_id }), 'Who did it'),
        link(adminHref('audit.html', { actor_id: entry.actor_id }), 'Everything they did'),
      );
    }
    pane.open(entry.action, [
      facts([
        ['Record', record(entry)],
        ['Who', who(entry)],
        ['When', formatDateTime(entry.created_at)],
        ['From address', entry.ip],
        ['Request id', entry.request_id],
        ['Record id', entry.entity_id ? (UUID.test(entry.entity_id) ? shortId(entry.entity_id) : entry.entity_id) : null],
        ['Id', String(entry.id)],
      ]),
      block('Before', entry.before ? jsonBlock(entry.before) : element('p', 'muted', 'Nothing: the record was new.')),
      block('After', entry.after ? jsonBlock(entry.after) : element('p', 'muted', 'Nothing recorded.')),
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
