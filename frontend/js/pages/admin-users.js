// admin/users.html (spec 15.4, ADMIN-F1, AUTH-F8, AUTH-R4): find accounts by name, email,
// mobile number or id, role and status; open one to see its details, its bookings and
// payments, and suspend or reactivate it (audited). Suspending signs the person out at once.
import { apiAuthed } from '../api.js';
import {
  ROLE_LABELS, USER_STATUS, actionButton, adminHref, bindFilters, block, createList, createPane,
  facts, frame, initAdmin, note, readQuery, withReason, writeQuery,
} from '../admin.js';
import { formatDate, formatDateTime } from '../time.js';
import { confirmAction, element, link, statusChip, toast } from '../ui.js';

if (initAdmin('users')) start();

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
    caption: 'Users, newest first',
    firstLabel: 'Name',
    noun: ['user', 'users'],
    openLabel: (user) => user.name,
    openSub: (user) => user.email || user.phone || '',
    columns: [
      { label: 'Roles', cell: (user) => user.roles.map((role) => ROLE_LABELS[role] || role).join(', ') },
      { label: 'Status', cell: (user) => statusChip(user.status, USER_STATUS[user.status] || user.status) },
      { label: 'Mobile verified', cell: (user) => (!user.phone ? 'No number' : user.phone_verified_at ? 'Yes' : 'No') },
      { label: 'Joined', cell: (user) => formatDate(user.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/users', { params: { ...values(), limit, offset } }),
    empty: () => ({ title: 'No one matches', text: 'Try part of the name, email or number, or another role or status.' }),
    onOpen: (user, button) => show(user, button),
  });

  function show(user, from = null) {
    openId = user.id;
    list.select(user.id);
    sync();
    const actions = element('div', 'admin-actions');
    if (user.status === 'ACTIVE') {
      actions.append(actionButton('Suspend', () => suspend(user), { tone: 'danger' }));
    } else if (user.status === 'SUSPENDED') {
      actions.append(actionButton('Reactivate', () => reactivate(user)));
    }
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('bookings.html', { user_id: user.id }), 'Their bookings'),
      link(adminHref('payments.html', { user_id: user.id }), 'Their payments'),
      link(adminHref('audit.html', { entity_type: 'user', entity_id: user.id }), 'Audit trail'),
    );
    pane.open(user.name, [
      user.status === 'SUSPENDED' && user.suspended_reason ? note(`Suspended: ${user.suspended_reason}`, 'warning') : null,
      facts([
        ['Status', statusChip(user.status, USER_STATUS[user.status] || user.status)],
        ['Roles', user.roles.map((role) => ROLE_LABELS[role] || role).join(', ')],
        ['Email', user.email],
        ['Mobile', user.phone],
        ['Mobile verified', user.phone_verified_at ? formatDateTime(user.phone_verified_at) : 'No'],
        ['Joined', formatDateTime(user.created_at)],
        ['Id', user.id],
      ]),
      user.status === 'DEACTIVATED' ? note('The person closed this account themselves; it cannot be reactivated here.') : null,
      actions.childElementCount ? block('Actions', actions) : null,
      block('More about them', links),
    ], { from });
  }

  async function suspend(user) {
    const updated = await withReason({
      title: `Suspend ${user.name}?`,
      text: 'They are signed out at once and cannot log in until reactivated. Their listings go offline if they host.',
      confirmLabel: 'Suspend',
      destructive: true,
      max: 500,
      run: (reason) => apiAuthed('POST', `/admin/users/${user.id}/suspend`, { body: { reason } }),
    });
    if (!updated) return;
    toast(`${user.name} suspended`);
    after(updated);
  }

  async function reactivate(user) {
    const updated = await confirmAction({
      title: `Reactivate ${user.name}?`,
      text: 'They can log in again. Listings stay off until the host switches them back on.',
      confirmLabel: 'Reactivate',
      onConfirm: () => apiAuthed('POST', `/admin/users/${user.id}/reactivate`),
    });
    if (!updated) return;
    toast(`${user.name} reactivated`);
    after(updated);
  }

  function after(updated) {
    list.replace(updated);
    show(updated, list.opener(updated.id));
  }

  async function refresh() {
    sync();
    await list.reload();
    if (openId) {
      const found = list.find(openId);
      if (found) show(found, list.opener(openId));
    }
  }

  page.show();
  // A link with ?id= but no search: look the user up by id.
  if (openId && !values().q) {
    const box = document.querySelector('[data-filter="q"]');
    box.value = openId;
  }
  refresh();
}
