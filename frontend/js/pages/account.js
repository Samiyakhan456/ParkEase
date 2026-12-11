// account.html (AUTH-F6, F8, R3; HOST-F1): the signed-in user's details, password, hosting and
// deactivation. Changing the email address, mobile number or password needs the current
// password; a password change logs out every device, this one too.
import { initLayout } from '../layout.js';
import { ApiError, apiAuthed } from '../api.js';
import { clearSession, loginUrl, signedInUser } from '../auth.js';
import { formMessages, phoneValue, setBusy, showFieldErrors } from '../account-form.js';
import { confirmAction, element, link, pageState, toast } from '../ui.js';

initLayout({ current: 'account' });

const MIN_PASSWORD = 10;
const $ = (selector) => document.querySelector(selector);
const main = $('[data-main]');
let me = null;

function toLogin() {
  window.location.assign(loginUrl());
}

// ---------- Your details ----------
const details = $('[data-details-form]');
const detailMessages = formMessages(details);
const nameInput = details.querySelector('[data-name]');
const emailInput = details.querySelector('[data-email]');
const phoneInput = details.querySelector('[data-phone]');
const currentField = details.querySelector('[data-current-field]');
const currentInput = details.querySelector('[data-current]');
const detailsSubmit = details.querySelector('[data-submit]');

function contactChanged() {
  const email = emailInput.value.trim().toLowerCase();
  const phone = phoneValue(phoneInput.value) || phoneInput.value.trim();
  return email !== (me.email || '') || phone !== (me.phone || '');
}

function showPhoneNote() {
  const note = $('[data-phone-note]');
  note.replaceChildren();
  if (!me.phone) return;
  if (me.phone_verified_at) {
    note.append(element('span', 'verified-note__state verified-note__state--yes', 'Verified'));
  } else {
    note.append(
      element('span', 'verified-note__state verified-note__state--no', 'Not verified'),
      link('/verify-phone.html', 'Verify it now'),
    );
  }
}

function fillDetails() {
  nameInput.value = me.name;
  emailInput.value = me.email || '';
  phoneInput.value = me.phone || '';
  currentInput.value = '';
  currentField.hidden = true;
  showPhoneNote();
}

for (const input of [emailInput, phoneInput]) {
  input.addEventListener('input', () => {
    currentField.hidden = !contactChanged();
  });
}

details.addEventListener('submit', async (event) => {
  event.preventDefault();
  detailMessages.clear();
  const body = {};
  const problems = [];
  const name = nameInput.value.trim();
  if (!name) problems.push(['name', 'Enter your name.']);
  else if (name !== me.name) body.name = name;

  const email = emailInput.value.trim().toLowerCase();
  if (!email && me.email) problems.push(['email', 'Your email address can be changed, not removed.']);
  else if (email && !email.includes('@')) problems.push(['email', 'This is not an email address.']);
  else if (email !== (me.email || '')) body.email = email;

  const typedPhone = phoneInput.value.trim();
  const phone = phoneValue(typedPhone);
  if (!typedPhone && me.phone) problems.push(['phone', 'Your mobile number can be changed, not removed.']);
  else if (typedPhone && !phone) problems.push(['phone', 'Type a 10-digit Indian mobile number, or a number starting with +.']);
  else if (phone && phone !== me.phone) body.phone = phone;

  if ((body.email || body.phone) && !currentInput.value) {
    problems.push(['current_password', 'Type your current password to change these.']);
  }
  if (problems.length) {
    problems.map(([field, text]) => detailMessages.show(field, text))[0].focus();
    return;
  }
  if (!Object.keys(body).length) {
    toast('Nothing to save: no details changed.');
    return;
  }
  if (body.email || body.phone) body.current_password = currentInput.value;
  setBusy(detailsSubmit, true, 'Saving…');
  try {
    me = await apiAuthed('PATCH', '/users/me', { body });
    fillDetails();
    toast(body.phone ? 'Changes saved. Verify your new mobile number.' : 'Changes saved');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401 && !body.current_password) {
      toLogin();
      return;
    }
    if (!showFieldErrors(detailMessages, error)) detailMessages.problem(error.message);
  } finally {
    setBusy(detailsSubmit, false);
  }
});

// ---------- Password ----------
const passwordForm = $('[data-password-form]');
const passwordMessages = formMessages(passwordForm);

passwordForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  passwordMessages.clear();
  const current = passwordForm.querySelector('[data-current]');
  const fresh = passwordForm.querySelector('[data-new]');
  const submit = passwordForm.querySelector('[data-submit]');
  if (!current.value) {
    passwordMessages.show('current_password', 'Type your current password.').focus();
    return;
  }
  if (fresh.value.length < MIN_PASSWORD) {
    passwordMessages.show('new_password', `Use at least ${MIN_PASSWORD} characters.`).focus();
    return;
  }
  setBusy(submit, true, 'Changing…');
  try {
    await apiAuthed('PATCH', '/users/me', {
      body: { current_password: current.value, new_password: fresh.value },
    });
    clearSession();
    window.location.assign('/login.html?reason=password');
  } catch (error) {
    if (!showFieldErrors(passwordMessages, error)) passwordMessages.problem(error.message);
    current.value = '';
    setBusy(submit, false);
  }
});

// ---------- Hosting ----------
function showHosting() {
  const text = $('[data-host-text]');
  const actions = $('[data-host-actions]');
  actions.replaceChildren();
  if (me.roles.includes('HOST')) {
    text.textContent = 'You host parking on ParkEase.';
    actions.append(link('/host/dashboard.html', 'Go to your host dashboard', 'button'));
    return;
  }
  text.textContent = 'Let drivers book your parking space. You can publish listings once we have checked your details.';
  const button = element('button', 'button', 'Become a host');
  button.type = 'button';
  button.addEventListener('click', async () => {
    setBusy(button, true, 'Setting up…');
    try {
      await apiAuthed('POST', '/hosts');
      window.location.assign('/host/verification.html');
    } catch (error) {
      toast(error.message, { tone: 'error' });
      setBusy(button, false);
    }
  });
  actions.append(button);
}

// ---------- Deactivate ----------
const deactivateForm = $('[data-deactivate-form]');
const deactivateMessages = formMessages(deactivateForm);

deactivateForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  deactivateMessages.clear();
  const current = deactivateForm.querySelector('[data-current]');
  if (!current.value) {
    deactivateMessages.show('current_password', 'Type your current password.').focus();
    return;
  }
  const done = await confirmAction({
    title: 'Deactivate your account?',
    text: 'You will be logged out everywhere and cannot log in again. This cannot be undone here.',
    confirmLabel: 'Deactivate account',
    cancelLabel: 'Keep my account',
    destructive: true,
    onConfirm: () => apiAuthed('POST', '/users/me/deactivate', {
      body: { current_password: current.value },
    }),
  });
  if (done) {
    clearSession();
    window.location.assign('/');
  }
});

// ---------- Loading ----------
async function load() {
  if (!signedInUser()) {
    toLogin();
    return;
  }
  try {
    me = await apiAuthed('GET', '/users/me');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      toLogin();
      return;
    }
    $('[data-problem-slot]').replaceWith(pageState({
      tone: 'error',
      title: 'We could not load your account',
      text: error.message,
      actions: [{ label: 'Try again', onClick: () => window.location.reload() }],
    }));
    $('[data-loading]').hidden = true;
    main.setAttribute('aria-busy', 'false');
    return;
  }
  fillDetails();
  showHosting();
  $('[data-loading]').hidden = true;
  $('[data-content]').hidden = false;
  main.setAttribute('aria-busy', 'false');
}

load();
