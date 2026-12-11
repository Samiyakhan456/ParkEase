// Shared interface pieces (spec 15.1, 15.5): building elements, toasts, a confirm dialog that
// can run its action and show its error in place, and the empty, error and sign-in states a
// page shows instead of its content. Everything is built with DOM calls and textContent.

export function element(tag, className = '', text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

export function link(href, text, className = 'text-link') {
  const anchor = element('a', className, text);
  anchor.href = href;
  return anchor;
}

// ---------- Toasts ----------
// One polite live region for the page, created up front so screen readers are watching it
// before the first message arrives. Toast words match the button that caused them
// ("Cancel booking" -> "Booking cancelled").

const toasts = element('div', 'toasts');
toasts.setAttribute('role', 'status');
toasts.setAttribute('aria-live', 'polite');
document.body.append(toasts);

export function toast(message, { tone = 'success', seconds = 6 } = {}) {
  const item = element('p', `toast toast--${tone}`, message);
  toasts.append(item);
  window.setTimeout(() => item.remove(), seconds * 1000);
}

// ---------- Confirm dialog ----------
let dialogCount = 0;

// Asks before an action. `content` adds nodes under the text (a refund amount, a list).
// `reason` adds a required text field ({label, hint, minLength}). With `onConfirm`, the
// dialog stays open while the action runs and shows its error in place, so the user can try
// again or cancel; it resolves with the action's result, or null when cancelled.
export function confirmAction({
  title,
  text = '',
  content = [],
  confirmLabel,
  cancelLabel = 'Cancel',
  destructive = false,
  reason = null,
  onConfirm = null,
}) {
  dialogCount += 1;
  const id = `confirm-${dialogCount}`;
  const opener = document.activeElement;
  const dialog = element('dialog', 'form-dialog');
  dialog.setAttribute('aria-labelledby', `${id}-title`);
  const form = element('form', 'form-dialog__form');
  form.method = 'dialog';
  form.noValidate = true;

  const bar = element('div', 'form-dialog__bar');
  bar.append(Object.assign(element('h2', 'form-dialog__title', title), { id: `${id}-title` }));

  const body = element('div', 'form-dialog__body');
  if (text) body.append(element('p', 'form-dialog__text', text));
  body.append(...content);

  let reasonInput = null;
  let reasonMessage = null;
  if (reason) {
    const field = element('div', 'field');
    const label = element('label', 'field__label', reason.label);
    label.htmlFor = `${id}-reason`;
    reasonInput = element('textarea', 'input textarea');
    reasonInput.id = `${id}-reason`;
    reasonInput.name = 'reason';
    reasonInput.maxLength = reason.maxLength || 500;
    reasonInput.required = true;
    reasonMessage = element('p', 'field__message field__message--error');
    reasonMessage.id = `${id}-reason-message`;
    reasonInput.setAttribute('aria-describedby', reasonMessage.id);
    field.append(label);
    if (reason.hint) field.append(element('p', 'field__hint', reason.hint));
    field.append(reasonInput, reasonMessage);
    body.append(field);
  }

  const problem = element('p', 'form-dialog__problem');
  problem.setAttribute('role', 'alert');
  body.append(problem);

  const actions = element('div', 'form-dialog__actions');
  const cancel = element('button', 'button button--secondary', cancelLabel);
  cancel.type = 'button';
  const confirm = element('button', `button${destructive ? ' button--danger' : ''}`, confirmLabel);
  confirm.type = 'submit';
  actions.append(cancel, confirm);

  form.append(bar, body, actions);
  dialog.append(form);
  document.body.append(dialog);

  let busy = false;
  return new Promise((resolve) => {
    let result = null;
    const close = () => dialog.close();
    cancel.addEventListener('click', close);
    // Escape closes too, except while the action runs.
    dialog.addEventListener('cancel', (event) => {
      if (busy) event.preventDefault();
    });
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (opener && opener.isConnected && typeof opener.focus === 'function') opener.focus();
      resolve(result);
    });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      problem.textContent = '';
      let typed = null;
      if (reasonInput) {
        typed = reasonInput.value.trim();
        const minimum = reason.minLength || 1;
        if (typed.length < minimum) {
          reasonMessage.textContent = minimum > 1
            ? `Write at least ${minimum} characters.`
            : 'Write a reason.';
          reasonInput.setAttribute('aria-invalid', 'true');
          reasonInput.focus();
          return;
        }
        reasonMessage.textContent = '';
        reasonInput.removeAttribute('aria-invalid');
      }
      if (!onConfirm) {
        result = { reason: typed };
        close();
        return;
      }
      busy = true;
      confirm.disabled = true;
      cancel.disabled = true;
      confirm.setAttribute('aria-busy', 'true');
      try {
        result = (await onConfirm(typed)) ?? { reason: typed };
        busy = false;
        close();
      } catch (error) {
        busy = false;
        problem.textContent = error.message || 'Something went wrong. Please try again.';
        confirm.disabled = false;
        cancel.disabled = false;
        confirm.removeAttribute('aria-busy');
        // An error may name the field to correct (admin.js fieldError); otherwise try again.
        (error.field || confirm).focus();
      }
    });
    dialog.showModal();
    (reasonInput || cancel).focus();
  });
}

// ---------- Page states ----------
// A block shown instead of a page's content: nothing yet, something went wrong, sign in
// needed. `actions` are links ({href, label}) or buttons ({label, onClick}); the first is
// the main one.
export function pageState({ title, text = '', actions = [], tone = 'plain' }) {
  const box = element('div', `page-state page-state--${tone}`);
  if (tone === 'error') box.setAttribute('role', 'alert');
  box.append(element('h2', 'page-state__title', title));
  if (text) box.append(element('p', 'page-state__text', text));
  if (actions.length) {
    const row = element('div', 'page-state__actions');
    actions.forEach((action, index) => {
      const className = `button${index === 0 ? '' : ' button--secondary'}`;
      if (action.href) {
        row.append(link(action.href, action.label, className));
      } else {
        const button = element('button', className, action.label);
        button.type = 'button';
        button.addEventListener('click', action.onClick);
        row.append(button);
      }
    });
    box.append(row);
  }
  return box;
}

// A data table in a box that scrolls sideways on narrow screens. The box is a labelled region
// that takes focus, so keyboard users can scroll it with the arrow keys.
export function scrollTable(caption) {
  const wrap = element('div', 'table-wrap');
  wrap.tabIndex = 0;
  wrap.setAttribute('role', 'region');
  wrap.setAttribute('aria-label', caption);
  const table = element('table', 'data-table');
  table.append(element('caption', 'visually-hidden', caption));
  wrap.append(table);
  return { wrap, table };
}

// A status chip: the words always, colour only adds to them.
export function statusChip(status, label) {
  return element('span', `status-chip status-chip--${status.toLowerCase().replaceAll('_', '-')}`, label);
}

// Shows or hides a button's busy state while its action runs.
export function busy(button, isBusy, busyLabel = '') {
  if (!button.dataset.label) button.dataset.label = button.textContent;
  button.disabled = isBusy;
  button.setAttribute('aria-busy', String(isBusy));
  button.textContent = isBusy && busyLabel ? busyLabel : button.dataset.label;
}
