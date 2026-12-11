// login.html (AUTH-F3): email or phone and password; afterwards back to ?next= (the booking
// the driver was making, or the page that needed a sign-in), else the admin console for
// admins and the search page for everyone else.
import { initLayout } from '../layout.js';
import { apiPost } from '../api.js';
import { saveSession } from '../auth.js';
import {
  SIGNED_OUT_REASONS, carryNext, formMessages, identifierValue, nextPage, setBusy,
} from '../account-form.js';

initLayout({ current: 'account' });

const form = document.querySelector('[data-form]');
const identifier = form.querySelector('[data-identifier]');
const password = form.querySelector('[data-password]');
const submit = form.querySelector('[data-submit]');
const messages = formMessages(form);
carryNext(document.querySelector('[data-switch]'));

const query = new URLSearchParams(window.location.search);
if (SIGNED_OUT_REASONS[query.get('reason')]) {
  document.querySelector('[data-lead]').textContent = SIGNED_OUT_REASONS[query.get('reason')];
} else if (query.has('next')) {
  const booking = /^\/(listing|checkout)\.html/.test(query.get('next'));
  document.querySelector('[data-lead]').textContent = booking
    ? 'Log in to finish your booking. We will bring you back to it.'
    : 'Log in to continue. We will bring you back to the page you were on.';
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  messages.clear();
  const missing = [
    [identifier, 'identifier', 'Enter your email address or mobile number.'],
    [password, 'password', 'Enter your password.'],
  ].filter(([input]) => !input.value.trim());
  if (missing.length) {
    for (const [, name, text] of missing) messages.show(name, text);
    missing[0][0].focus();
    return;
  }
  setBusy(submit, true, 'Logging in…');
  try {
    const result = await apiPost('/auth/login', {
      identifier: identifierValue(identifier.value),
      password: password.value,
    });
    saveSession(result);
    const admin = !query.has('next') && (result.user.roles || []).includes('ADMIN');
    window.location.assign(admin ? '/admin/' : nextPage());
  } catch (error) {
    // The API gives one message for a wrong identifier or password (it never says which).
    messages.problem(error.message);
    password.value = '';
    password.focus();
    setBusy(submit, false);
  }
});
