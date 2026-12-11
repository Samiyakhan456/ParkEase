// host/verification.html (spec 15.4, HOST-F2..F6, HOST-R3): where the host's verification
// stands, the steps still open (verified mobile number, identity document, identity number and
// bank account, ownership declaration), document upload, the details form, and a history built
// from the dates on the profile (DECISIONS D83). Identity and account numbers come back only
// masked, so the form asks for them in full each time it is sent.
import { ApiError, apiAuthed } from '../api.js';
import { formMessages, setBusy, showFieldErrors } from '../account-form.js';
import { HOST_STATUS, initHostPage, loadFailed, loadHost, notAHost } from '../host.js';
import { formatDate, formatDateTime } from '../time.js';
import { element, link, statusChip, toast } from '../ui.js';

initHostPage('verification');

const DOCUMENT_MAX_BYTES = 8 * 1024 * 1024;
const DOCUMENT_TYPES = new Set(['image/jpeg', 'image/png', 'application/pdf']);
const DOCUMENT_LABELS = {
  IDENTITY: 'Identity document',
  OWNERSHIP: 'Proof of ownership or permission',
  OTHER: 'Other document',
};
const FILE_KINDS = { 'image/jpeg': 'JPEG', 'image/png': 'PNG', 'application/pdf': 'PDF' };
const REQUIREMENTS = {
  contact_verification: 'a verified mobile number',
  identity_document: 'an identity document',
  identity_number: 'your identity number',
  bank_account: 'your bank account',
  ownership_declaration: 'the ownership declaration',
};
const STATUS_TEXT = {
  NOT_SUBMITTED: 'Complete the steps below, then send your details for review.',
  PENDING: 'Your details are with our team. We usually reply within a working day, by email and here.',
  UNDER_REVIEW: 'Our team is checking your details now.',
  VERIFIED: 'You are verified, so your listings can go live. Changing your identity, bank or '
    + 'ownership details sends them for review again; your listings stay live meanwhile.',
  REJECTED: 'Fix what the reason says and send your details again.',
  SUSPENDED: 'Your listings are offline and you cannot change these details. Contact us to sort it out.',
};
// The last step, "Our check": its state and a line under it.
const CHECK_STEP = {
  NOT_SUBMITTED: ['Not started', 'Starts when you send your details.'],
  PENDING: ['Waiting', 'Your details are in the queue for our team.'],
  UNDER_REVIEW: ['In progress', 'Our team is checking your details now.'],
  VERIFIED: ['Done', ''],
  REJECTED: ['Not approved', 'Send your details again once you have fixed them.'],
  SUSPENDED: ['Suspended', ''],
};
const SUBMIT_LABELS = {
  NOT_SUBMITTED: 'Send for review',
  REJECTED: 'Send for review again',
  PENDING: 'Update details',
  UNDER_REVIEW: 'Update details',
  VERIFIED: 'Send changes for review',
};

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  problemSlot: $('[data-problem-slot]'),
  content: $('[data-content]'),
  statusChip: $('[data-status-chip]'),
  statusText: $('[data-status-text]'),
  steps: $('[data-steps]'),
  documents: $('[data-documents]'),
  documentForm: $('[data-document-form]'),
  docType: $('[data-doc-type]'),
  docFile: $('[data-doc-file]'),
  detailsForm: $('[data-details-form]'),
  detailsText: $('[data-details-text]'),
  identity: $('[data-identity]'),
  identityHint: $('[data-identity-hint]'),
  holder: $('[data-holder]'),
  account: $('[data-account]'),
  accountHint: $('[data-account-hint]'),
  ifsc: $('[data-ifsc]'),
  declarationText: $('[data-declaration-text]'),
  declaration: $('[data-declaration]'),
  timeline: $('[data-timeline]'),
};

let host;
let me;

// ---------- drawing ----------

// One step of the checklist; `state` says where it stands in words (never colour alone).
function step(title, isDone, state, body) {
  const item = element('li', `step${isDone ? ' step--done' : ''}`);
  const head = element('p', 'step__title', title);
  head.append(' ', element('span', 'step__state', `· ${state || (isDone ? 'Done' : 'To do')}`));
  item.append(head);
  if (body) item.append(body);
  return item;
}

function stepBody(text, href, label) {
  if (!text && !href) return null;
  const body = element('p', 'step__body', text);
  if (href) body.append(' ', link(href, label));
  return body;
}

function contactStep(missing) {
  const isDone = !missing.has('contact_verification');
  if (isDone) return step('Verify your mobile number', true, '', stepBody(me.phone ? `Verified: ${me.phone}.` : ''));
  const body = me.phone
    ? stepBody(`We text a 6-digit code to ${me.phone}.`, '/verify-phone.html?next=/host/verification.html', 'Verify it now')
    : stepBody('Add a mobile number to your account first.', '/account.html', 'Go to your account');
  return step('Verify your mobile number', false, '', body);
}

function drawStatus() {
  const status = host.verification_status;
  dom.statusChip.replaceChildren(statusChip(status, HOST_STATUS[status]));
  const text = [];
  if (host.rejection_reason && (status === 'REJECTED' || status === 'SUSPENDED')) {
    text.push(`Reason: ${host.rejection_reason}`);
  }
  text.push(STATUS_TEXT[status]);
  dom.statusText.textContent = text.join(' ');

  const missing = new Set(host.missing_for_submission);
  const [checkState, checkText] = CHECK_STEP[status];
  const verifiedOn = host.verified_at ? `Verified on ${formatDate(host.verified_at)}` : checkState;
  const hasDocument = !missing.has('identity_document');
  const hasDetails = !missing.has('identity_number') && !missing.has('bank_account');
  dom.steps.replaceChildren(
    contactStep(missing),
    step('Upload an identity document', hasDocument, '',
      hasDocument ? null : stepBody('Aadhaar, PAN card, passport or driving licence.', '#documents-title', 'Upload it below')),
    step('Add your identity number and bank account', hasDetails, '',
      hasDetails ? null : stepBody('Payouts go to this account.', '#details-title', 'Add them below')),
    step('Confirm you may rent out your spaces', !missing.has('ownership_declaration'), '', null),
    step('Our check', status === 'VERIFIED', status === 'VERIFIED' ? verifiedOn : checkState, stepBody(checkText)),
  );
}

function drawDocuments() {
  dom.documents.replaceChildren(...host.documents.map((document) => {
    const item = element('li', 'doc-list__item');
    item.append(
      element('span', 'doc-list__type', DOCUMENT_LABELS[document.doc_type] || document.doc_type),
      element('span', 'muted', `${FILE_KINDS[document.content_type] || 'File'} · ${size(document.size_bytes)} · uploaded ${formatDate(document.uploaded_at)}`),
    );
    return item;
  }));
  dom.documents.hidden = host.documents.length === 0;
}

function size(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function drawDetails() {
  const status = host.verification_status;
  const bank = host.bank_account;
  dom.identityHint.textContent = host.identity_number_masked
    ? `On file: ${host.identity_number_masked}. Type the full number again to send your details.`
    : '6 to 20 letters and digits.';
  dom.accountHint.textContent = bank
    ? `On file: ${bank.account_number_masked}. Type the full number again to send your details.`
    : '9 to 18 digits.';
  if (!dom.holder.value) dom.holder.value = bank ? bank.account_holder_name : (me.name || '');
  if (!dom.ifsc.value && bank) dom.ifsc.value = bank.ifsc;
  if (!dom.declarationText.value && host.ownership_declaration_text) {
    dom.declarationText.value = host.ownership_declaration_text;
  }
  dom.declaration.checked = dom.declaration.checked || host.ownership_declaration;
  const button = dom.detailsForm.querySelector('[data-submit]');
  button.textContent = SUBMIT_LABELS[status] || 'Send for review';
  delete button.dataset.label;
  const locked = status === 'SUSPENDED';
  for (const form of [dom.detailsForm, dom.documentForm]) {
    for (const control of form.elements) control.disabled = locked;
  }
}

function drawTimeline() {
  const events = [[host.created_at, 'You became a host']];
  for (const document of host.documents) {
    events.push([document.uploaded_at, `Uploaded: ${DOCUMENT_LABELS[document.doc_type] || 'a document'}`]);
  }
  if (host.verified_at) events.push([host.verified_at, 'Verified']);
  if (host.verification_status !== 'VERIFIED' && host.verification_status !== 'NOT_SUBMITTED') {
    events.push([host.updated_at, `${HOST_STATUS[host.verification_status]} (latest change)`]);
  }
  events.sort((a, b) => new Date(a[0]) - new Date(b[0]));
  dom.timeline.replaceChildren(...events.map(([when, what]) => {
    const item = element('li', 'timeline__item');
    const time = element('time', 'timeline__when', formatDateTime(when));
    time.dateTime = when;
    item.append(element('span', 'timeline__what', what), time);
    return item;
  }));
}

function draw() {
  drawStatus();
  drawDocuments();
  drawDetails();
  drawTimeline();
}

// ---------- uploading a document (HOST-F2) ----------

const documentMessages = formMessages(dom.documentForm);

dom.documentForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  documentMessages.clear();
  const file = dom.docFile.files[0];
  let problem = '';
  if (!file) problem = 'Choose the file to upload.';
  else if (!DOCUMENT_TYPES.has(file.type)) problem = 'Upload a JPEG, PNG or PDF file.';
  else if (file.size > DOCUMENT_MAX_BYTES) problem = `This file is ${size(file.size)}. Upload one of 8 MB or less.`;
  if (problem) {
    documentMessages.show('file', problem);
    dom.docFile.focus();
    return;
  }
  const button = dom.documentForm.querySelector('[data-submit]');
  const body = new FormData();
  body.append('doc_type', dom.docType.value);
  body.append('file', file);
  setBusy(button, true, 'Uploading…');
  try {
    await apiAuthed('POST', '/hosts/me/documents', { body });
    host = await apiAuthed('GET', '/hosts/me');
    dom.documentForm.reset();
    draw();
    toast('Document uploaded');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.reload();
      return;
    }
    documentMessages.show('file', error.message);
    dom.docFile.focus();
  } finally {
    setBusy(button, false);
  }
});

// ---------- sending the details (HOST-F2/F4/F5, HOST-R3) ----------

const detailsMessages = formMessages(dom.detailsForm);
const compact = (text) => text.replace(/[\s-]/g, '').toUpperCase();

function checkDetails() {
  const errors = [];
  if (!/^[A-Z0-9]{6,20}$/.test(compact(dom.identity.value))) {
    errors.push(['identity_number', 'Enter your PAN or Aadhaar number: 6 to 20 letters and digits.']);
  }
  if (dom.holder.value.trim().length < 2) errors.push(['account_holder_name', 'Enter the name on the bank account.']);
  if (!/^\d{9,18}$/.test(compact(dom.account.value))) {
    errors.push(['account_number', 'Enter the account number: 9 to 18 digits.']);
  }
  if (!/^[A-Z]{4}0[A-Z0-9]{6}$/.test(dom.ifsc.value.trim().toUpperCase())) {
    errors.push(['ifsc', 'Enter the 11-character IFSC, for example HDFC0001234.']);
  }
  if (dom.declarationText.value.trim().length < 10) {
    errors.push(['ownership_declaration_text', 'Say in a sentence whose spaces they are (at least 10 characters).']);
  }
  if (!dom.declaration.checked) errors.push(['ownership_declaration', 'Tick the box to confirm.']);
  return errors;
}

function missingText(missing) {
  const words = missing.map((name) => REQUIREMENTS[name] || name);
  const list = words.length > 1 ? `${words.slice(0, -1).join(', ')} and ${words.at(-1)}` : words[0];
  return `Before we can check your details we need ${list}. See the steps at the top of the page.`;
}

dom.detailsForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  detailsMessages.clear();
  const errors = checkDetails();
  if (errors.length) {
    const inputs = errors.map(([name, text]) => detailsMessages.show(name, text)).filter(Boolean);
    inputs[0].focus();
    return;
  }
  const before = host.verification_status;
  const button = dom.detailsForm.querySelector('[data-submit]');
  setBusy(button, true, 'Sending…');
  try {
    host = await apiAuthed('PUT', '/hosts/me/verification', {
      body: {
        identity_number: compact(dom.identity.value),
        bank_account: {
          account_holder_name: dom.holder.value.trim(),
          account_number: compact(dom.account.value),
          ifsc: dom.ifsc.value.trim().toUpperCase(),
        },
        ownership_declaration: true,
        ownership_declaration_text: dom.declarationText.value.trim(),
      },
    });
    setBusy(button, false);
    dom.identity.value = '';
    dom.account.value = '';
    draw();
    toast(host.verification_status === 'PENDING' && before !== 'PENDING' ? 'Sent for review' : 'Details saved');
    dom.statusText.closest('section').scrollIntoView({ block: 'start' });
  } catch (error) {
    setBusy(button, false);
    if (error instanceof ApiError && error.status === 401) {
      window.location.reload();
      return;
    }
    if (error instanceof ApiError && error.code === 'VERIFICATION_INCOMPLETE') {
      detailsMessages.problem(missingText(error.details.missing || []));
      return;
    }
    if (!showFieldErrors(detailsMessages, error)) detailsMessages.problem(error.message);
  }
});

// ---------- start ----------

async function start() {
  try {
    host = await loadHost();
    if (host) me = await apiAuthed('GET', '/users/me');
  } catch (error) {
    dom.problemSlot.replaceChildren(loadFailed(error));
    return;
  } finally {
    dom.loading.hidden = true;
    dom.main.setAttribute('aria-busy', 'false');
  }
  if (!host) {
    dom.problemSlot.replaceChildren(notAHost());
    return;
  }
  draw();
  dom.content.hidden = false;
}

start();
