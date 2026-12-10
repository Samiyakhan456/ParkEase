// register.html (AUTH-F1): name, email or mobile number, password; signed in at once and sent
// back to ?next= (the booking the driver was making) or to the search page.
import { initLayout } from '../layout.js';
import { apiPost } from '../api.js';
import { saveSession } from '../auth.js';
import { carryNext, formMessages, nextPage, setBusy } from '../account-form.js';

initLayout({ current: 'account' });

const MIN_PASSWORD = 10;
const form = document.querySelector('[data-form]');
const name = form.querySelector('[data-name]');
const contact = form.querySelector('[data-contact]');
const password = form.querySelector('[data-password]');
const submit = form.querySelector('[data-submit]');
const messages = formMessages(form);
carryNext(document.querySelector('[data-switch]'));

// An email address, or a mobile number in the E.164 form the API stores (+91 when 10 digits).
function contactFields(value) {
  const text = value.trim();
  if (text.includes('@')) return { email: text };
  const digits = text.replace(/[\s()-]/g, '');
  if (/^\d{10}$/.test(digits)) return { phone: `+91${digits}` };
  if (/^\+[1-9]\d{7,14}$/.test(digits)) return { phone: digits };
  return null;
}

// The API's field names, mapped to this form's fields.
const API_FIELDS = { name: 'name', email: 'contact', phone: 'contact', password: 'password' };

function check() {
  const problems = [];
  if (!name.value.trim()) problems.push(['name', 'Enter your name.']);
  if (!contactFields(contact.value)) {
    problems.push(['contact', 'This is not an email address or a full mobile number.']);
  }
  if (password.value.length < MIN_PASSWORD) {
    problems.push(['password', 'This password is too short.']);
  }
  return problems;
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  messages.clear();
  const problems = check();
  if (problems.length) {
    const inputs = problems.map(([field, text]) => messages.show(field, text));
    inputs[0].focus();
    return;
  }
  setBusy(submit, true, 'Creating your account…');
  try {
    const result = await apiPost('/auth/register', {
      name: name.value.trim(),
      ...contactFields(contact.value),
      password: password.value,
    });
    saveSession(result);
    window.location.assign(nextPage());
  } catch (error) {
    const fieldErrors = (error.details && error.details.errors) || [];
    const shown = fieldErrors
      .map((item) => messages.show(API_FIELDS[item.loc[item.loc.length - 1]], item.msg.replace(/^Value error, /, '')))
      .filter(Boolean);
    if (shown.length) shown[0].focus();
    else messages.problem(error.message);
    setBusy(submit, false);
  }
});
