// admin/risk.html (spec 15.4, RISK-F3, RISK-F4, ADMIN-F8): flags the fraud rules raised, the
// highest score first. Nothing is suspended automatically: an admin dismisses a flag, confirms
// it, or suspends its subject (a user, a host, or a booking's driver), with a note (audited).
import { apiAuthed } from '../api.js';
import {
  FLAG_STATUS, RULE_LABELS, actionButton, adminHref, bindFilters, block, createList, createPane,
  facts, frame, initAdmin, jsonBlock, note, readQuery, shortId, withReason, writeQuery,
} from '../admin.js';
import { formatDate, formatDateTime } from '../time.js';
import { element, link, statusChip, toast } from '../ui.js';

const SUBJECTS = { user: 'Account', host: 'Host', booking: 'Booking', scanner: 'Gate scanner' };
const SUSPEND_LABEL = { user: 'Suspend the account', host: 'Suspend the host', booking: 'Suspend the driver' };

if (initAdmin('risk')) start();

function subjectLink(flag) {
  const pages = { user: 'users.html', host: 'hosts.html', booking: 'bookings.html' };
  const page = pages[flag.subject_type];
  const label = `${SUBJECTS[flag.subject_type] || flag.subject_type} ${flag.subject_id.slice(0, 8).toUpperCase()}`;
  return page ? link(adminHref(page, { id: flag.subject_id }), label) : element('span', '', label);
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
    caption: 'Risk flags, the highest score first',
    firstLabel: 'Rule',
    noun: ['flag', 'flags'],
    openLabel: (flag) => RULE_LABELS[flag.rule_code] || flag.rule_code,
    openSub: (flag) => `${SUBJECTS[flag.subject_type] || flag.subject_type} ${flag.subject_id.slice(0, 8).toUpperCase()}`,
    columns: [
      { label: 'Score', cell: (flag) => String(flag.score), numeric: true },
      { label: 'Times seen', cell: (flag) => String(flag.hits), numeric: true },
      { label: 'Status', cell: (flag) => statusChip(flag.status, FLAG_STATUS[flag.status] || flag.status) },
      { label: 'Raised', cell: (flag) => formatDate(flag.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/risk/flags', { params: { ...values(), limit, offset } }),
    empty: () => ({ title: 'No flags here', text: values().status === 'OPEN' ? 'Nothing is waiting for a decision.' : 'No flag matches these filters.' }),
    onOpen: (flag, button) => show(flag, button),
  });

  function show(flag, from = null) {
    openId = flag.id;
    list.select(flag.id);
    sync();
    const actions = element('div', 'admin-actions');
    if (flag.status === 'OPEN') {
      const dismiss = actionButton('Dismiss', () => review(flag, 'dismiss'));
      dismiss.classList.add('button--secondary');
      actions.append(dismiss, actionButton('Confirm', () => review(flag, 'confirm')));
      if (SUSPEND_LABEL[flag.subject_type]) {
        actions.append(actionButton(SUSPEND_LABEL[flag.subject_type], () => review(flag, 'suspend_subject'), { tone: 'danger' }));
      }
    }
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('risk.html', { status: 'ALL', rule: flag.rule_code }), 'Other flags from this rule'),
      link(adminHref('audit.html', { entity_type: 'risk_flag', entity_id: flag.id }), 'Audit trail'),
    );
    pane.open(RULE_LABELS[flag.rule_code] || flag.rule_code, [
      flag.status === 'OPEN' && flag.subject_type === 'scanner'
        ? note('A scanner is not an account: if its key is misused, revoke it on the listing’s gates.')
        : null,
      facts([
        ['Status', statusChip(flag.status, FLAG_STATUS[flag.status] || flag.status)],
        ['Subject', subjectLink(flag)],
        ['Score', String(flag.score)],
        ['Times seen', String(flag.hits)],
        ['Raised by', flag.source === 'RULE' ? 'A rule' : 'The model'],
        ['Rule code', flag.rule_code],
        ['Raised', formatDateTime(flag.created_at)],
        ['Last seen', formatDateTime(flag.updated_at)],
        ['Decided', flag.reviewed_at ? formatDateTime(flag.reviewed_at) : undefined],
        ['Decided by', flag.reviewed_by ? shortId(flag.reviewed_by) : undefined],
        ['Id', flag.id],
      ]),
      flag.review_note ? block('Decision note', element('p', 'admin-quote', flag.review_note)) : null,
      flag.details ? block('What the rule saw', jsonBlock(flag.details)) : null,
      actions.childElementCount ? block('Decision', actions) : null,
      block('More about it', links),
    ], { from });
  }

  async function review(flag, action) {
    const copy = {
      dismiss: ['Dismiss this flag?', 'It was a false alarm. Nothing else changes.', 'Dismiss', false],
      confirm: ['Confirm this flag?', 'It is marked as real fraud or abuse, without suspending anyone. The subject stays as they are.', 'Confirm', false],
      suspend_subject: [
        `${SUSPEND_LABEL[flag.subject_type]}?`,
        flag.subject_type === 'host'
          ? 'The host’s listings go offline at once. They see your note as the reason.'
          : 'They are signed out at once and cannot log in until reactivated. Their listings go offline if they host.',
        'Suspend',
        true,
      ],
    }[action];
    const updated = await withReason({
      title: copy[0],
      text: copy[1],
      confirmLabel: copy[2],
      destructive: copy[3],
      label: 'Note',
      max: 300,
      run: (noteText) => apiAuthed('POST', `/admin/risk/flags/${flag.id}/review`, { body: { action, note: noteText } }),
    });
    if (!updated) return;
    toast({ dismiss: 'Flag dismissed', confirm: 'Flag confirmed', suspend_subject: 'Suspended' }[action]);
    list.replace(updated);
    show(updated, list.opener(updated.id));
  }

  async function refresh() {
    sync();
    await list.reload();
    if (openId) {
      const found = list.find(openId);
      if (found) show(found, list.opener(found.id));
    }
  }

  page.show();
  refresh();
}
