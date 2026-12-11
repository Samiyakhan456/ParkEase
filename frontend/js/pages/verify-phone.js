// verify-phone.html (AUTH-F2): texts a 6-digit code to the signed-in user's mobile number and
// checks it. Afterwards back to ?next= (a page on this site), or to the account page.
import { initLayout } from '../layout.js';
import { ApiError, apiAuthed } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { formMessages, nextPage, setBusy, showFieldErrors } from '../account-form.js';
import { element, link, toast } from '../ui.js';

initLayout({ current: 'account' });

const $ = (selector) => document.querySelector(selector);
const main = $('[data-main]');
const lead = $('[data-lead]');
const state = $('[data-state]');
const sendForm = $('[data-send-form]');
const sendButton = $('[data-send]');
const sendProblem = $('[data-send-problem]');
const codeForm = $('[data-code-form]');
const code = $('[data-code]');
const codeHint = $('[data-code-hint]');
const verifyButton = $('[data-verify]');
const resend = $('[data-resend]');
const messages = formMessages(codeForm);
const afterwards = nextPage() === '/search.html' ? '/account.html' : nextPage();

function para(...nodes) {
  const paragraph = element('p');
  paragraph.append(...nodes);
  return paragraph;
}

function showState(...nodes) {
  state.replaceChildren(...nodes);
  state.hidden = false;
}

async function send(button) {
  sendProblem.textContent = '';
  messages.clear();
  setBusy(button, true, 'Sending…');
  try {
    const answer = await apiAuthed('POST', '/auth/otp/request');
    const minutes = Math.round(answer.expires_in_seconds / 60);
    codeHint.textContent = `It works for ${minutes} minutes.`;
    sendForm.hidden = true;
    codeForm.hidden = false;
    code.value = '';
    code.focus();
    toast('Code sent');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.assign(loginUrl());
      return;
    }
    if (codeForm.hidden) sendProblem.textContent = error.message;
    else messages.problem(error.message);
  } finally {
    setBusy(button, false);
  }
}

async function load() {
  if (!signedInUser()) {
    window.location.assign(loginUrl());
    return;
  }
  try {
    const me = await apiAuthed('GET', '/users/me');
    if (!me.phone) {
      lead.textContent = 'Your account has no mobile number yet.';
      showState(para('Add one on your account page, then come back here.'),
        para(link('/account.html', 'Add a mobile number', 'button')));
    } else if (me.phone_verified_at) {
      lead.textContent = `${me.phone} is verified.`;
      showState(para('There is nothing more to do.'), para(link(afterwards, 'Continue', 'button')));
    } else {
      lead.textContent = `We will text a 6-digit code to ${me.phone}.`;
      sendForm.hidden = false;
    }
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.assign(loginUrl());
      return;
    }
    showState(element('p', 'account-form__problem', error.message));
  } finally {
    main.setAttribute('aria-busy', 'false');
  }
}

sendForm.addEventListener('submit', (event) => {
  event.preventDefault();
  send(sendButton);
});

resend.addEventListener('click', () => send(resend));

codeForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  messages.clear();
  const typed = code.value.replace(/\s/g, '');
  if (!/^\d{6}$/.test(typed)) {
    messages.show('code', 'Type the 6 digits from the text message.').focus();
    return;
  }
  setBusy(verifyButton, true, 'Checking…');
  try {
    await apiAuthed('POST', '/auth/otp/verify', { body: { code: typed } });
    codeForm.hidden = true;
    lead.textContent = 'Your mobile number is verified.';
    showState(para(link(afterwards, 'Continue', 'button')));
    state.querySelector('a').focus();
  } catch (error) {
    if (!showFieldErrors(messages, error)) {
      messages.show('code', error.message);
      code.select();
      code.focus();
    }
  } finally {
    setBusy(verifyButton, false);
  }
});

load();
