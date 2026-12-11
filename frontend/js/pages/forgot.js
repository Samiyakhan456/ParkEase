// forgot.html (AUTH-F5): asks for a reset link. The API answers the same whether or not an
// account matches, so the page does too.
import { initLayout } from '../layout.js';
import { apiPost } from '../api.js';
import { formMessages, identifierValue, setBusy } from '../account-form.js';

initLayout({ current: 'account' });

const form = document.querySelector('[data-form]');
const identifier = form.querySelector('[data-identifier]');
const submit = form.querySelector('[data-submit]');
const done = document.querySelector('[data-done]');
const doneText = document.querySelector('[data-done-text]');
const messages = formMessages(form);

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  messages.clear();
  if (identifier.value.trim().length < 3) {
    messages.show('identifier', 'Enter the email address or mobile number of your account.').focus();
    return;
  }
  setBusy(submit, true, 'Sending…');
  try {
    const answer = await apiPost('/auth/password/forgot', { identifier: identifierValue(identifier.value) });
    doneText.textContent = answer.detail;
    form.hidden = true;
    done.hidden = false;
    done.focus();
  } catch (error) {
    messages.problem(error.message);
  } finally {
    setBusy(submit, false);
  }
});

document.querySelector('[data-again]').addEventListener('click', () => {
  done.hidden = true;
  form.hidden = false;
  identifier.focus();
});
