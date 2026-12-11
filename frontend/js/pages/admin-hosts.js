// admin/hosts.html (spec 15.4, HOST-F5, ADMIN-F2): the host verification queue. An admin opens a
// host, downloads their documents (each download is audited), starts the review, then approves
// or rejects it; they can also suspend a host and set a commission of their own. Identity and
// bank numbers only ever arrive masked (spec 11.4).
import { apiAuthed, apiDownload } from '../api.js';
import {
  actionButton, adminHref, bindFilters, block, createList, createPane, facts, fieldError, frame,
  initAdmin, miniTable, note, readQuery, withReason, writeQuery,
} from '../admin.js';
import { HOST_STATUS } from '../host.js';
import { formatDate, formatDateTime } from '../time.js';
import { confirmAction, element, link, statusChip, toast } from '../ui.js';

const DOC_TYPES = { IDENTITY: 'Identity document', OWNERSHIP: 'Proof of ownership or permission', OTHER: 'Other document' };
const MISSING = {
  contact_verification: 'a verified mobile number or email',
  identity_document: 'identity document',
  identity_number: 'identity number',
  bank_account: 'bank account',
  ownership_declaration: 'ownership declaration',
};

if (initAdmin('hosts')) start();

function percentOf(bps) {
  return `${(bps / 100).toLocaleString('en-IN', { maximumFractionDigits: 2 })}%`;
}

function sizeText(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function start() {
  const page = frame();
  const split = document.querySelector('[data-split]');
  const query = readQuery();
  let openId = query.id || null;
  let defaultBps = null;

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

  const name = (host) => (host.contact && host.contact.name) || 'Host without an account';
  const list = createList({
    mount: split.querySelector('[data-list]'),
    caption: 'Hosts, the least recently changed first',
    firstLabel: 'Host',
    noun: ['host', 'hosts'],
    openLabel: name,
    openSub: (host) => (host.contact && (host.contact.email || host.contact.phone)) || '',
    columns: [
      { label: 'Verification', cell: (host) => statusChip(host.verification_status, HOST_STATUS[host.verification_status] || host.verification_status) },
      { label: 'Documents', cell: (host) => String(host.documents.length), numeric: true },
      { label: 'Commission', cell: (host) => (host.commission_bps === null ? 'Default' : percentOf(host.commission_bps)) },
      { label: 'Last change', cell: (host) => formatDate(host.updated_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/hosts', { params: { ...values(), limit, offset } }),
    empty: () => ({ title: 'No hosts here', text: values().status ? 'No host is in this state right now.' : 'No one has started hosting yet.' }),
    onOpen: (host, button) => open(host.id, button),
  });

  async function open(id, from = null) {
    openId = id;
    list.select(id);
    sync();
    pane.loading('Host', from);
    try {
      show(await apiAuthed('GET', `/admin/hosts/${id}`), from);
    } catch (error) {
      pane.open('Host', [note(error.message || 'We could not load this host.', 'warning')], { from });
    }
  }

  async function download(host, doc, button) {
    button.disabled = true;
    try {
      const { blob, filename } = await apiDownload(`/admin/hosts/${host.id}/documents/${doc.id}`);
      const url = URL.createObjectURL(blob);
      const anchor = element('a');
      anchor.href = url;
      anchor.download = filename;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (error) {
      toast(error.message || 'We could not download this document.', { tone: 'error' });
    } finally {
      button.disabled = false;
    }
  }

  function documents(host) {
    if (!host.documents.length) return element('p', 'muted', 'No documents uploaded.');
    return miniTable('Documents', ['Document', 'Size', 'Uploaded', ''], host.documents.map((doc) => {
      const button = element('button', 'text-button', 'Download');
      button.type = 'button';
      button.setAttribute('aria-label', `Download the ${(DOC_TYPES[doc.doc_type] || 'document').toLowerCase()}`);
      button.addEventListener('click', () => download(host, doc, button));
      return [DOC_TYPES[doc.doc_type] || doc.doc_type, sizeText(doc.size_bytes), formatDate(doc.uploaded_at), button];
    }));
  }

  function show(host, from = null) {
    const status = host.verification_status;
    const contact = host.contact || {};
    const bank = host.bank_account;
    const actions = element('div', 'admin-actions');
    if (status === 'PENDING' || status === 'SUSPENDED') actions.append(actionButton('Start review', () => startReview(host)));
    if (status === 'UNDER_REVIEW') {
      actions.append(actionButton('Approve', () => approve(host)), actionButton('Reject', () => reject(host), { tone: 'danger' }));
    }
    if (status !== 'SUSPENDED') actions.append(actionButton('Suspend', () => suspend(host), { tone: 'danger' }));
    const commission = actionButton('Change commission', () => changeCommission(host));
    commission.classList.add('button--secondary');
    actions.append(commission);

    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('users.html', { id: host.user_id }), 'Their account'),
      link(adminHref('payments.html', { tab: 'payouts', host_id: host.id }), 'Their payouts'),
      link(adminHref('audit.html', { entity_type: 'host', entity_id: host.id }), 'Audit trail'),
    );

    pane.open(name(host), [
      (status === 'REJECTED' || status === 'SUSPENDED') && host.rejection_reason
        ? note(`${status === 'REJECTED' ? 'Not approved' : 'Suspended'}: ${host.rejection_reason}`, 'warning')
        : null,
      status === 'NOT_SUBMITTED' && host.missing_for_submission.length
        ? note(`Still to send: ${host.missing_for_submission.map((key) => MISSING[key] || key.replaceAll('_', ' ')).join(', ')}.`)
        : null,
      facts([
        ['Verification', statusChip(status, HOST_STATUS[status] || status)],
        ['Email', contact.email],
        ['Mobile', contact.phone ? `${contact.phone}${contact.phone_verified_at ? ' (verified)' : ' (not verified)'}` : null],
        ['Identity number', host.identity_number_masked],
        ['Commission', host.commission_bps === null ? `Platform default${defaultBps === null ? '' : ` (${percentOf(defaultBps)})`}` : percentOf(host.commission_bps)],
        ['Verified', host.verified_at ? formatDateTime(host.verified_at) : null],
        ['Host since', formatDateTime(host.created_at)],
        ['Id', host.id],
      ]),
      block('Bank account', bank
        ? facts([['Account holder', bank.account_holder_name], ['Account number', bank.account_number_masked], ['IFSC', bank.ifsc]])
        : element('p', 'muted', 'Not given yet.')),
      block('Ownership declaration', host.ownership_declaration
        ? element('p', 'admin-block__text', host.ownership_declaration_text || 'Declared.')
        : element('p', 'muted', 'Not declared yet.')),
      block(`Documents (${host.documents.length})`, documents(host),
        host.documents.length ? element('p', 'field__hint', 'Each download is recorded in the audit log.') : null),
      block('Actions', actions),
      block('More about them', links),
    ], { from });
  }

  async function after(updated, message) {
    toast(message);
    list.replace(updated);
    show(updated, list.opener(updated.id));
  }

  async function verification(host, action, reason) {
    return apiAuthed('POST', `/admin/hosts/${host.id}/verification`, { body: reason ? { action, reason } : { action } });
  }

  async function startReview(host) {
    const updated = await confirmAction({
      title: `Start reviewing ${name(host)}?`,
      text: 'The host sees that their details are being checked. Approve or reject them when you have looked at everything.',
      confirmLabel: 'Start review',
      onConfirm: () => verification(host, 'start_review'),
    });
    if (updated) after(updated, 'Review started');
  }

  async function approve(host) {
    const updated = await confirmAction({
      title: `Approve ${name(host)}?`,
      text: 'They can publish listings once each listing is approved too. They are told by email.',
      confirmLabel: 'Approve',
      onConfirm: () => verification(host, 'verify'),
    });
    if (updated) after(updated, `${name(host)} approved`);
  }

  async function reject(host) {
    const updated = await withReason({
      title: `Reject ${name(host)}?`,
      text: 'Their listings go offline. They see the reason and can correct their details and send them again.',
      confirmLabel: 'Reject',
      destructive: true,
      label: 'Reason the host will see',
      run: (reason) => verification(host, 'reject', reason),
    });
    if (updated) after(updated, `${name(host)} not approved`);
  }

  async function suspend(host) {
    const updated = await withReason({
      title: `Suspend ${name(host)}?`,
      text: 'Their listings go offline at once. Existing bookings stay as they are.',
      confirmLabel: 'Suspend',
      destructive: true,
      label: 'Reason the host will see',
      run: (reason) => apiAuthed('POST', `/admin/hosts/${host.id}/suspend`, { body: { reason } }),
    });
    if (updated) after(updated, `${name(host)} suspended`);
  }

  async function changeCommission(host) {
    const id = 'commission-percent';
    const field = element('div', 'field');
    const label = element('label', 'field__label', 'Commission (%)');
    label.htmlFor = id;
    const input = element('input', 'input');
    input.id = id;
    input.inputMode = 'decimal';
    input.autocomplete = 'off';
    input.value = host.commission_bps === null ? '' : String(host.commission_bps / 100);
    const hint = element('p', 'field__hint', `Between 0 and 100. Leave it empty to use the platform default${defaultBps === null ? '' : ` (${percentOf(defaultBps)})`}. Applies to bookings made from now on.`);
    field.append(label, hint, input);
    const updated = await withReason({
      title: `Commission for ${name(host)}`,
      confirmLabel: 'Save commission',
      content: [field],
      run: (reason) => {
        const text = input.value.trim().replace('%', '');
        let bps = null;
        if (text) {
          if (!/^\d{1,3}(\.\d{1,2})?$/.test(text) || Number(text) > 100) {
            throw fieldError(input, 'Commission: enter a percentage between 0 and 100, such as 8 or 8.5.');
          }
          bps = Math.round(Number(text) * 100);
        }
        return apiAuthed('PUT', `/admin/hosts/${host.id}/commission`, { body: { commission_bps: bps, reason } });
      },
    });
    if (updated) after(updated, 'Commission saved');
  }

  async function refresh() {
    sync();
    await list.reload();
  }

  page.show();
  apiAuthed('GET', '/admin/config')
    .then((config) => {
      const item = config.items.find((entry) => entry.key === 'commission_bps_default');
      if (item) defaultBps = item.value;
    })
    .catch(() => {});
  refresh();
  if (openId) open(openId);
}
