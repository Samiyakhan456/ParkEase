// Shared behaviour of the sign-in forms (login.html, register.html): field messages from the
// API's validation errors, a busy submit button, and where to go afterwards.
import { safeNext } from './auth.js';

// The page to return to (?next=, a path on this site only).
export function nextPage() {
  return safeNext(new URLSearchParams(window.location.search).get('next'));
}

// Keep ?next= when switching between login.html and register.html.
export function carryNext(link) {
  const next = new URLSearchParams(window.location.search).get('next');
  if (next) link.href = `${link.getAttribute('href')}?next=${encodeURIComponent(safeNext(next))}`;
}

export function formMessages(form) {
  const problem = form.querySelector('[data-problem]');
  const fields = [...form.querySelectorAll('[data-message-for]')];

  function clear() {
    problem.textContent = '';
    for (const message of fields) {
      message.textContent = '';
      const input = form.querySelector(`[name="${message.dataset.messageFor}"]`);
      if (input) input.removeAttribute('aria-invalid');
    }
  }

  // Shows one field's message; returns its input so the caller can focus the first one.
  function show(name, text) {
    const message = form.querySelector(`[data-message-for="${name}"]`);
    const input = form.querySelector(`[name="${name}"]`);
    if (!message || !input) return null;
    message.textContent = text;
    input.setAttribute('aria-invalid', 'true');
    return input;
  }

  return { clear, show, problem: (text) => { problem.textContent = text; } };
}

export function setBusy(button, busy, busyLabel) {
  if (!button.dataset.label) button.dataset.label = button.textContent;
  button.disabled = busy;
  button.setAttribute('aria-busy', String(busy));
  button.textContent = busy ? busyLabel : button.dataset.label;
}

// A mobile number in the E.164 form the API stores (+91 when 10 digits), or null.
export function phoneValue(text) {
  const digits = text.trim().replace(/[\s()-]/g, '');
  if (/^\d{10}$/.test(digits)) return `+91${digits}`;
  if (/^\+[1-9]\d{7,14}$/.test(digits)) return digits;
  return null;
}

// What to send as a sign-in identifier: an email address as typed, a 10-digit Indian mobile
// number with +91 (registration stores it that way), anything else as typed.
export function identifierValue(text) {
  const value = text.trim();
  if (value.includes('@')) return value;
  return phoneValue(value) || value;
}

// Messages for the API's field errors (422 details.errors); returns true if any was shown.
// `fields` maps the API's field names to this form's.
export function showFieldErrors(messages, error, fields = {}) {
  const items = (error.details && error.details.errors) || [];
  const inputs = items
    .map((item) => {
      const name = item.loc[item.loc.length - 1];
      return messages.show(fields[name] || name, item.msg.replace(/^Value error, /, ''));
    })
    .filter(Boolean);
  if (inputs.length) inputs[0].focus();
  return inputs.length > 0;
}

// A short note at the top of a sign-in page, from ?reason= (after a password change, a reset
// or a deactivation, which all sign the user out).
export const SIGNED_OUT_REASONS = {
  password: 'Your password was changed. Log in with the new one.',
  reset: 'Your new password is set. Log in with it.',
  ended: 'Your sign-in has ended. Please log in again.',
};
