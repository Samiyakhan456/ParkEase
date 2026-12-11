// reset.html?token= (AUTH-F5): the link from the reset message. The token is read once and
// taken out of the address bar and history at once (the page also sends no Referer), then
// the new password is saved, which signs out every device; the user logs in again.
import { initLayout } from '../layout.js';
import { apiPost } from '../api.js';
import { clearSession } from '../auth.js';
import { formMessages, setBusy, showFieldErrors } from '../account-form.js';

initLayout({ current: 'account' });

const MIN_PASSWORD = 10;
const token = new URLSearchParams(window.location.search).get('token') || '';
window.history.replaceState(null, '', window.location.pathname);

const form = document.querySelector('[data-form]');
const password = form.querySelector('[data-password]');
const again = form.querySelector('[data-again]');
const submit = form.querySelector('[data-submit]');
const messages = formMessages(form);

if (token.length < 20) {
  document.querySelector('[data-missing]').hidden = false;
} else {
  form.hidden = false;
  password.focus();
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  messages.clear();
  if (password.value.length < MIN_PASSWORD) {
    messages.show('new_password', `Use at least ${MIN_PASSWORD} characters.`).focus();
    return;
  }
  if (again.value !== password.value) {
    messages.show('again', 'The two passwords are not the same.').focus();
    return;
  }
  setBusy(submit, true, 'Saving…');
  try {
    await apiPost('/auth/password/reset', { token, new_password: password.value });
    clearSession();
    window.location.assign('/login.html?reason=reset');
  } catch (error) {
    if (!showFieldErrors(messages, error)) messages.problem(error.message);
    setBusy(submit, false);
  }
});
