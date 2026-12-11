// host/gates.html (spec 15.4, spec 12): the host's gates, each with its scanner devices. Adding
// a device shows its key once, in a dialog with a copy button; the API never shows it again.
// A device can be switched off, which stops its key at once. Gates need a verified host.
import { ApiError, apiAuthed } from '../api.js';
import { formMessages, setBusy, showFieldErrors } from '../account-form.js';
import {
  allMyListings, initHostPage, listingOptions, loadFailed, loadHost, notAHost,
} from '../host.js';
import { formatDate, formatDateTime } from '../time.js';
import { confirmAction, element, link, pageState, scrollTable, statusChip, toast } from '../ui.js';

initHostPage('gates');

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  problemSlot: $('[data-problem-slot]'),
  content: $('[data-content]'),
  gateForm: $('[data-gate-form]'),
  gateListing: $('[data-gate-listing]'),
  gateName: $('[data-gate-name]'),
  gates: $('[data-gates]'),
};

let gates = [];

// ---------- the key, once ----------

function showKey(device, gate) {
  return new Promise((resolve) => {
    const dialog = element('dialog', 'form-dialog');
    dialog.setAttribute('aria-labelledby', 'key-title');
    const form = element('form', 'form-dialog__form');
    form.method = 'dialog';
    const bar = element('div', 'form-dialog__bar');
    const title = element('h2', 'form-dialog__title', `Key for ${device.name}`);
    title.id = 'key-title';
    bar.append(title);
    const body = element('div', 'form-dialog__body');
    const label = element('label', 'field__label', 'Scanner key');
    label.htmlFor = 'new-key';
    const box = element('div', 'key-box');
    const input = element('input', 'input');
    input.id = 'new-key';
    input.readOnly = true;
    input.value = device.api_key;
    input.autocomplete = 'off';
    input.spellcheck = false;
    const copy = element('button', 'button button--secondary', 'Copy');
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(input.value);
        copy.textContent = 'Copied';
      } catch {
        input.select(); // the browser refused: select it so it can be copied by hand
        copy.textContent = 'Select and copy';
      }
    });
    box.append(input, copy);
    body.append(
      element('p', 'form-dialog__text', `This is the only time we show it. On the guard's phone at ${gate.name}, open the ParkEase scanner page and enter it.`),
      label,
      box,
      element('p', 'form-dialog__text muted', 'Lost it? Switch this scanner off and add a new one.'),
    );
    const actions = element('div', 'form-dialog__actions');
    const scanner = link('/scanner/', 'Open the scanner page', 'button button--secondary');
    scanner.target = '_blank';
    scanner.rel = 'noopener';
    const done = element('button', 'button', 'Done, I have saved it');
    done.type = 'submit';
    actions.append(scanner, done);
    form.append(bar, body, actions);
    dialog.append(form);
    document.body.append(dialog);
    dialog.addEventListener('close', () => {
      input.value = '';
      dialog.remove();
      resolve();
    });
    dialog.showModal();
    input.focus();
    input.select();
  });
}

// ---------- drawing ----------

function deviceRow(device) {
  const tr = element('tr');
  const state = element('td');
  state.append(device.is_active ? statusChip('verified', 'Active') : statusChip('off', 'Switched off'));
  const actions = element('td');
  if (device.is_active) {
    const off = element('button', 'text-button text-button--danger', 'Switch off');
    off.type = 'button';
    off.setAttribute('aria-label', `Switch off ${device.name}`);
    off.addEventListener('click', () => revoke(device));
    actions.append(off);
  }
  tr.append(
    element('td', 'data-table__primary', device.name),
    state,
    element('td', '', device.last_seen_at ? formatDateTime(device.last_seen_at) : 'Not used yet'),
    element('td', '', device.revoked_at ? `Switched off ${formatDate(device.revoked_at)}` : `Added ${formatDate(device.created_at)}`),
    actions,
  );
  return tr;
}

function gateCard(gate) {
  const section = element('section', 'host-section');
  const titleId = `gate-${gate.id}`;
  section.setAttribute('aria-labelledby', titleId);
  const head = element('div', 'host-section__head');
  const title = element('h2', 'host-section__title', gate.name);
  title.id = titleId;
  title.tabIndex = -1;
  head.append(title, element('span', 'gate__listing', gate.listing_title));
  section.append(head);

  if (gate.devices.length) {
    const { wrap, table } = scrollTable(`Scanners at ${gate.name}`);
    const headRow = element('tr');
    for (const text of ['Scanner', 'Status', 'Last scan', 'Since', 'Actions']) {
      const th = element('th', '', text);
      th.scope = 'col';
      headRow.append(th);
    }
    const thead = element('thead');
    thead.append(headRow);
    const tbody = element('tbody');
    tbody.append(...gate.devices.map(deviceRow));
    table.append(thead, tbody);
    section.append(wrap);
  } else {
    section.append(element('p', 'host-section__text', 'No scanners yet. Add the guard\'s phone below.'));
  }

  const form = element('form', 'device-form');
  form.noValidate = true;
  const field = element('div', 'field');
  const inputId = `device-name-${gate.id}`;
  const label = element('label', 'field__label', 'Scanner name');
  label.htmlFor = inputId;
  const input = element('input', 'input');
  input.id = inputId;
  input.name = 'name';
  input.maxLength = 80;
  input.placeholder = 'Guard phone';
  const message = element('p', 'field__message field__message--error');
  message.id = `${inputId}-message`;
  input.setAttribute('aria-describedby', message.id);
  field.append(label, input, message);
  const add = element('button', 'button button--secondary', 'Add scanner');
  add.type = 'submit';
  form.append(field, add);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    message.textContent = '';
    const name = input.value.trim();
    if (!name) {
      message.textContent = 'Name the scanner, for example "Guard phone".';
      input.focus();
      return;
    }
    setBusy(add, true, 'Adding…');
    try {
      const device = await apiAuthed('POST', `/hosts/me/gates/${gate.id}/devices`, { body: { name } });
      setBusy(add, false);
      await showKey(device, gate);
      device.api_key = '';
      await refresh(gate.id);
      toast(`${device.name} added`);
    } catch (error) {
      setBusy(add, false);
      message.textContent = error.message;
      input.focus();
    }
  });
  section.append(form);
  return section;
}

function draw() {
  dom.gates.replaceChildren(...gates.map(gateCard));
}

async function refresh(focusGateId) {
  gates = await apiAuthed('GET', '/hosts/me/gates');
  draw();
  if (focusGateId) document.getElementById(`gate-${focusGateId}`)?.focus();
}

async function revoke(device) {
  const done = await confirmAction({
    title: `Switch off ${device.name}?`,
    text: 'Its key stops working at once: the phone can no longer scan passes. This cannot be undone; add a new scanner to replace it.',
    confirmLabel: 'Switch off',
    cancelLabel: 'Keep it',
    destructive: true,
    onConfirm: () => apiAuthed('POST', `/hosts/me/devices/${device.id}/revoke`),
  });
  if (!done) return;
  await refresh(device.gate_id);
  toast(`${device.name} switched off`);
}

// ---------- adding a gate ----------

const gateMessages = formMessages(dom.gateForm);

dom.gateForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  gateMessages.clear();
  const name = dom.gateName.value.trim();
  if (!name) {
    gateMessages.show('name', 'Name the gate, for example "Main gate".')?.focus();
    return;
  }
  const button = dom.gateForm.querySelector('[data-submit]');
  setBusy(button, true, 'Adding…');
  try {
    const gate = await apiAuthed('POST', '/hosts/me/gates', { body: { listing_id: dom.gateListing.value, name } });
    dom.gateName.value = '';
    await refresh(gate.id);
    toast(`${gate.name} added. Now add the guard's phone as a scanner.`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.reload();
      return;
    }
    if (!showFieldErrors(gateMessages, error)) gateMessages.problem(error.message);
  } finally {
    setBusy(button, false);
  }
});

// ---------- start ----------

async function start() {
  try {
    const host = await loadHost();
    if (!host) {
      dom.problemSlot.replaceChildren(notAHost());
      return;
    }
    if (host.verification_status !== 'VERIFIED') {
      dom.problemSlot.replaceChildren(pageState({
        title: 'Gates come after verification',
        text: 'Once we have verified you, you can add the gates of your listings and the phones that scan passes there.',
        actions: [{ href: '/host/verification.html', label: 'See your verification' }],
      }));
      return;
    }
    const [listings, list] = await Promise.all([
      allMyListings(),
      apiAuthed('GET', '/hosts/me/gates'),
    ]);
    gates = list;
    if (!listings.length) {
      dom.problemSlot.replaceChildren(pageState({
        title: 'Add a listing first',
        text: 'Gates belong to a listing.',
        actions: [{ href: '/host/listing-edit.html', label: 'Add a listing' }],
      }));
      return;
    }
    dom.gateListing.replaceChildren(...listingOptions(listings));
  } catch (error) {
    dom.problemSlot.replaceChildren(loadFailed(error));
    return;
  } finally {
    dom.loading.hidden = true;
    dom.main.setAttribute('aria-busy', 'false');
  }
  draw();
  dom.content.hidden = false;
}

start();
