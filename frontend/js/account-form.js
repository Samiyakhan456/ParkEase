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
