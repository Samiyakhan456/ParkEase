// Shared by the admin console pages (spec 15.4, 8.15; owner's choice at Gate 9: navy sidebar,
// light content): the sidebar, the admin check, labels for statuses, a table that opens each
// row in a detail pane, and small builders for what the pane shows. The server checks every
// call (spec 3.2); the role stored in the browser only chooses what the page shows.
import { ApiError } from './api.js';
import { loginUrl, signOut, signedInUser } from './auth.js';
import { plural } from './format.js';
import { initMenu } from './menu.js';
import { fromLocalValue } from './time.js';
import { confirmAction, element, link, pageState, scrollTable } from './ui.js';

const PAGES = [
  ['overview', '/admin/', 'Overview'],
  ['users', '/admin/users.html', 'Users'],
  ['hosts', '/admin/hosts.html', 'Hosts'],
  ['listings', '/admin/listings.html', 'Listings'],
  ['bookings', '/admin/bookings.html', 'Bookings'],
  ['payments', '/admin/payments.html', 'Payments'],
  ['disputes', '/admin/disputes.html', 'Disputes'],
  ['risk', '/admin/risk.html', 'Risk'],
  ['access-logs', '/admin/access-logs.html', 'Access logs'],
  ['audit', '/admin/audit.html', 'Audit log'],
  ['config', '/admin/config.html', 'Settings'],
  ['metrics', '/admin/metrics.html', 'Metrics'],
];

// ---------- labels ----------

export const USER_STATUS = { ACTIVE: 'Active', SUSPENDED: 'Suspended', DEACTIVATED: 'Closed by the user' };
export const ROLE_LABELS = { DRIVER: 'Driver', HOST: 'Host', ADMIN: 'Admin' };
export const LISTING_STATUS = {
  PENDING: 'Waiting for review',
  VERIFIED: 'Approved',
  REJECTED: 'Rejected',
  SUSPENDED: 'Suspended',
};
export const PAYMENT_TYPE = { BOOKING: 'Booking', PENALTY: 'Late fee', REFUND: 'Refund' };
export const PAYMENT_STATUS = {
  CREATED: 'Created',
  PENDING: 'Pending',
  AUTHORIZED: 'Authorised',
  CAPTURED: 'Captured',
  FAILED: 'Failed',
  REFUNDED: 'Refunded',
  PARTIALLY_REFUNDED: 'Partly refunded',
  WAIVED: 'Waived',
};
export const DISPUTE_STATUS = {
  OPEN: 'Open',
  UNDER_REVIEW: 'Being looked into',
  RESOLVED: 'Resolved',
  REJECTED: 'Rejected',
};
export const FLAG_STATUS = { OPEN: 'Open', REVIEWED: 'Confirmed', DISMISSED: 'Dismissed', ACTIONED: 'Suspended' };
export const RULE_LABELS = {
  RISK_FAILED_QR_SCANS: 'Many refused scans',
  RISK_DUPLICATE_BOOKING: 'Same booking made again and again',
  RISK_SUSPICIOUS_BOOKING_PATTERN: 'Unusual bookings (very many, or short ones cancelled)',
  RISK_PAYMENT_FAILURES: 'Payments failing',
  RISK_QR_REPLAY: 'Pass shown again after use',
  RISK_CANCELLATION_PATTERN: 'High cancellation rate',
  RISK_HOST_LISTING_ABUSE: 'Suspicious listings',
  RISK_REFRESH_TOKEN_REUSE: 'Sign-in token used twice',
};

// ---------- page frame ----------

function menuIcon() {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  path.setAttribute('d', 'M4 7h16M4 12h16M4 17h16');
  path.setAttribute('fill', 'none');
  path.setAttribute('stroke', 'currentColor');
  path.setAttribute('stroke-width', '1.8');
  path.setAttribute('stroke-linecap', 'round');
  svg.append(path);
  return svg;
}

function sidebar(current, user) {
  const side = element('header', 'admin-side');
  const bar = element('div', 'admin-side__bar');
  const brand = link('/admin/', 'ParkEase', 'admin-side__brand');
  brand.append(element('span', 'admin-side__tag', 'Admin'));
  const menu = element('button', 'icon-button admin-side__menu');
  menu.type = 'button';
  menu.setAttribute('aria-label', 'Menu');
  menu.setAttribute('aria-expanded', 'false');
  menu.setAttribute('aria-controls', 'admin-menu');
  menu.dataset.menuButton = '';
  menu.dataset.menuUntil = '900';
  menu.append(menuIcon());
  bar.append(brand, menu);

  const panel = element('div', 'admin-side__panel');
  panel.id = 'admin-menu';
  panel.dataset.menu = '';
  panel.hidden = true;
  const nav = element('nav');
  nav.setAttribute('aria-label', 'Admin');
  const list = element('ul', 'admin-side__list');
  list.setAttribute('role', 'list');
  for (const [key, href, label] of PAGES) {
    const item = element('li');
    const anchor = link(href, label, 'admin-side__link');
    if (key === current) anchor.setAttribute('aria-current', 'page');
    item.append(anchor);
    list.append(item);
  }
  nav.append(list);

  const foot = element('div', 'admin-side__foot');
  const who = element('p', 'admin-side__who', 'Signed in as');
  who.append(element('strong', '', user.name));
  const logOut = element('button', '', 'Log out');
  logOut.type = 'button';
  logOut.addEventListener('click', async () => {
    logOut.disabled = true;
    await signOut();
    window.location.assign('/login.html');
  });
  foot.append(who, link('/', 'Back to the site'), logOut);
  panel.append(nav, foot);
  side.append(bar, panel);
  return side;
}

export function notAdmin(text = 'Only ParkEase staff with an admin account can use the console.') {
  return pageState({
    title: 'This console is for admins',
    text,
    actions: [{ href: '/', label: 'Back to the site' }],
  });
}

// Builds the sidebar and checks that someone is signed in as an admin. Signed out: off to log
// in. Returns false when the page should show nothing more.
export function initAdmin(current) {
  const user = signedInUser();
  if (!user) {
    window.location.assign(loginUrl());
    return false;
  }
  const slot = document.querySelector('[data-admin-nav]');
  const side = sidebar(current, user);
  slot.replaceWith(side);
  initMenu(side);
  if (!(user.roles || []).includes('ADMIN')) {
    frame().fail(new ApiError({ code: 'FORBIDDEN', message: '', status: 403 }));
    return false;
  }
  return true;
}

// What a page shows instead of its content when it cannot load.
export function adminFailed(error, retry = () => window.location.reload()) {
  if (error instanceof ApiError && error.status === 401) {
    window.location.assign(loginUrl());
    return element('span');
  }
  if (error instanceof ApiError && error.status === 403) return notAdmin(error.message || undefined);
  return pageState({
    tone: 'error',
    title: 'We could not load this',
    text: error.message || 'Please try again.',
    actions: [{ label: 'Try again', onClick: retry }],
  });
}

// The page's loading, content and problem slots ([data-loading], [data-content], [data-gate]).
export function frame() {
  const main = document.querySelector('[data-main]');
  const loading = document.querySelector('[data-loading]');
  const content = document.querySelector('[data-content]');
  const gate = document.querySelector('[data-gate]');
  const settle = () => {
    if (loading) loading.hidden = true;
    main.setAttribute('aria-busy', 'false');
  };
  return {
    show() {
      settle();
      content.hidden = false;
    },
    fail(error) {
      settle();
      content.hidden = true;
      gate.replaceChildren(adminFailed(error));
    },
  };
}

// ---------- the address bar ----------

export function readQuery() {
  return Object.fromEntries(new URLSearchParams(window.location.search));
}

// Keeps filters and the open item in the address, so a view can be reloaded or shared.
export function writeQuery(values) {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) {
    if (value !== undefined && value !== null && value !== '') params.set(name, value);
  }
  const query = params.toString();
  window.history.replaceState(null, '', `${window.location.pathname}${query ? `?${query}` : ''}`);
}

// Fills a filter form from the address and calls `onChange` when a filter changes: lists and
// dates at once, text boxes when the form is sent. Returns a function giving the values.
export function bindFilters(form, query, onChange) {
  const controls = [...form.querySelectorAll('[data-filter]')];
  for (const control of controls) {
    const value = query[control.dataset.filter];
    if (value !== undefined) control.value = value;
    if (control.tagName === 'SELECT' && control.selectedIndex < 0) control.selectedIndex = 0;
  }
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    onChange();
  });
  for (const control of controls) {
    if (control.tagName === 'SELECT' || control.type === 'date') control.addEventListener('change', onChange);
  }
  return () => Object.fromEntries(controls.map((control) => [control.dataset.filter, control.value.trim()]));
}

// Two dates from date inputs as the API's [from, to) in UTC: from the start of the first day to
// the end of the last, India time.
export function dayRange(from, to) {
  const start = from ? fromLocalValue(`${from}T00:00`) : null;
  const end = to ? fromLocalValue(`${to}T00:00`) : null;
  return {
    from: start ? start.toISOString() : null,
    to: end ? new Date(end.getTime() + 24 * 60 * 60 * 1000).toISOString() : null,
  };
}

export function adminHref(page, params = {}) {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value)).toString();
  return `/admin/${page}${query ? `?${query}` : ''}`;
}

// ---------- small builders ----------

// A UUID shortened to its first 8 characters; the whole id is in the title.
export function shortId(id) {
  if (!id) return element('span', '', '–');
  const span = element('span', 'ref', id.slice(0, 8).toUpperCase());
  span.title = id;
  return span;
}

// Terms and values ([term, value]); a value may be text or a node; null shows a dash.
export function facts(pairs) {
  const list = element('dl', 'facts');
  for (const [term, value] of pairs) {
    if (value === undefined) continue;
    const dd = element('dd');
    if (value instanceof Node) dd.append(value);
    else dd.textContent = value === null || value === '' ? '–' : String(value);
    list.append(element('dt', '', term), dd);
  }
  return list;
}

export function block(title, ...children) {
  const box = element('section', 'admin-block');
  box.append(element('h3', 'admin-block__title', title), ...children.filter(Boolean));
  return box;
}

export function note(text, tone = '') {
  return element('p', `admin-note${tone ? ` admin-note--${tone}` : ''}`, text);
}

// A Rate's share as a percentage ("12.5%"); a dash when there was nothing to divide by.
export function percent(rate) {
  if (rate === null || rate === undefined) return '–';
  return `${(rate * 100).toLocaleString('en-IN', { maximumFractionDigits: 1 })}%`;
}

export function jsonBlock(value) {
  return element('pre', 'json-block', JSON.stringify(value, null, 2));
}

// A small table inside the pane: headers, then rows of cells (text or nodes); `numeric`
// lists the indexes of right-aligned columns.
export function miniTable(caption, headers, rows, numeric = []) {
  const table = element('table', 'mini-table');
  table.append(element('caption', 'visually-hidden', caption));
  const head = element('tr');
  headers.forEach((text, index) => {
    const th = element('th', numeric.includes(index) ? 'num' : '', text);
    th.scope = 'col';
    head.append(th);
  });
  const thead = element('thead');
  thead.append(head);
  const tbody = element('tbody');
  for (const cells of rows) {
    const tr = element('tr');
    cells.forEach((cell, index) => {
      const td = element('td', numeric.includes(index) ? 'num' : '');
      if (cell instanceof Node) td.append(cell);
      else td.textContent = cell === null || cell === undefined || cell === '' ? '–' : String(cell);
      tr.append(td);
    });
    tbody.append(tr);
  }
  table.append(thead, tbody);
  return table;
}

export function actionButton(label, onClick, { tone = '' } = {}) {
  const button = element('button', `button${tone ? ` button--${tone}` : ''}`, label);
  button.type = 'button';
  button.addEventListener('click', onClick);
  return button;
}

// Asks before an audited action, with a required reason (min to max characters), and runs it
// in the dialog so an error shows in place. Resolves with the result, or null if cancelled.
export function withReason({
  title, text, confirmLabel, run, destructive = false, label = 'Reason', hint = '', min = 3, max = 500, content = [],
}) {
  return confirmAction({
    title,
    text,
    content,
    confirmLabel,
    destructive,
    reason: { label, hint: hint || `Why, in a few words. At least ${min} characters; it is kept in the audit log.`, minLength: min, maxLength: max },
    onConfirm: run,
  });
}

// An error for a dialog's onConfirm that sends focus back to the field to correct.
export function fieldError(input, message) {
  const error = new Error(message);
  error.field = input;
  return error;
}

// An amount field in rupees for a dialog. `value()` gives paise (0 for an empty optional
// field), or throws an error that sends focus back to the field.
export function rupeesField({ id, label, hint = '', max = null, initial = '', optional = false }) {
  const field = element('div', 'field');
  const labelEl = element('label', 'field__label', label);
  labelEl.htmlFor = id;
  const input = element('input', 'input');
  input.id = id;
  input.inputMode = 'decimal';
  input.autocomplete = 'off';
  input.value = initial;
  field.append(labelEl);
  if (hint) field.append(element('p', 'field__hint', hint));
  field.append(input);
  return {
    field,
    input,
    value() {
      const text = input.value.trim().replace(/[₹,\s]/g, '');
      if (optional && !text) return 0;
      if (!/^\d+(\.\d{1,2})?$/.test(text)) {
        throw fieldError(input, `${label}: enter an amount in rupees, such as 150 or 150.50.`);
      }
      const paise = Math.round(Number(text) * 100);
      if (max !== null && paise > max) {
        throw fieldError(input, `${label}: at most ₹${(max / 100).toLocaleString('en-IN')}.`);
      }
      return paise;
    },
  };
}

// ---------- a list with a detail pane ----------

// The detail pane beside the list (above it on narrower screens). `open` shows a title and
// nodes and moves focus to the title; Close returns focus to the row that opened it.
export function createPane(split, { onClose = () => {} } = {}) {
  const pane = element('aside', 'admin-pane');
  pane.hidden = true;
  pane.setAttribute('aria-labelledby', 'pane-title');
  const head = element('div', 'admin-pane__head');
  const title = element('h2', 'admin-pane__title');
  title.id = 'pane-title';
  title.tabIndex = -1;
  const close = element('button', 'button button--secondary admin-pane__close', 'Close');
  close.type = 'button';
  head.append(title, close);
  const body = element('div', 'admin-pane__body');
  body.setAttribute('aria-live', 'polite');
  pane.append(head, body);
  split.append(pane);
  let opener = null;

  function hide() {
    pane.hidden = true;
    split.classList.remove('admin-split--open');
    onClose();
    if (opener && opener.isConnected) opener.focus();
    opener = null;
  }
  close.addEventListener('click', hide);

  return {
    open(heading, nodes, { from = null, focus = true } = {}) {
      if (from) opener = from;
      title.textContent = heading;
      body.replaceChildren(...nodes.filter(Boolean));
      pane.hidden = false;
      split.classList.add('admin-split--open');
      if (focus) {
        title.focus({ preventScroll: true });
        if (window.matchMedia('(max-width: 1199px)').matches) pane.scrollIntoView({ block: 'start' });
      }
    },
    loading(heading, from = null) {
      this.open(heading, [element('p', 'muted', 'Loading…')], { from, focus: false });
    },
    close: hide,
    get isOpen() {
      return !pane.hidden;
    },
  };
}

// A table of items loaded a page at a time. The first column (headed `firstLabel`) is a button
// that opens the item (onOpen); `columns` ({label, cell, numeric, nowrap}) give the other cells.
// `fetchPage({limit, offset})` returns the API's page; `noun` is [one, many].
export function createList({
  mount,
  caption,
  firstLabel,
  columns,
  fetchPage,
  openLabel,
  openSub = () => '',
  onOpen,
  noun,
  empty,
  pageSize = 50,
}) {
  const count = element('p', 'admin-count');
  count.setAttribute('role', 'status');
  count.tabIndex = -1;
  const body = element('div');
  const more = element('div', 'admin-more');
  more.hidden = true;
  const moreButton = element('button', 'button button--secondary', `Show more ${noun[1]}`);
  moreButton.type = 'button';
  more.append(moreButton);
  mount.append(count, body, more);

  let loaded = 0;
  let tbody = null;
  let selected = null;
  let generation = 0;
  const items = new Map();

  // Ids are compared as text: most are UUIDs, audit entries' are numbers.
  const key = (id) => (id === null || id === undefined ? null : String(id));

  function row(item) {
    items.set(key(item.id), item);
    const tr = element('tr');
    tr.dataset.id = key(item.id);
    const first = element('td');
    const open = element('button', 'row-open', openLabel(item));
    open.type = 'button';
    open.addEventListener('click', () => onOpen(item, open));
    first.append(open);
    const sub = openSub(item);
    if (sub) first.append(element('span', 'sub', sub));
    tr.append(first);
    for (const column of columns) {
      const td = element('td', [column.numeric && 'num', column.nowrap && 'nowrap'].filter(Boolean).join(' '));
      const value = column.cell(item);
      if (value instanceof Node) td.append(value);
      else td.textContent = value === null || value === undefined || value === '' ? '–' : String(value);
      tr.append(td);
    }
    if (key(item.id) === selected) tr.setAttribute('aria-current', 'true');
    return tr;
  }

  function table() {
    const { wrap, table: tableEl } = scrollTable(caption);
    tableEl.classList.add('data-table--dense');
    const head = element('tr');
    for (const column of [{ label: firstLabel }, ...columns]) {
      const th = element('th', column.numeric ? 'num' : '', column.label);
      th.scope = 'col';
      head.append(th);
    }
    const thead = element('thead');
    thead.append(head);
    tbody = element('tbody');
    tableEl.append(thead, tbody);
    return wrap;
  }

  function countText(page) {
    if (typeof page.total === 'number') return plural(page.total, noun[0], noun[1]);
    return `${plural(loaded, noun[0], noun[1])} shown`;
  }

  async function load() {
    const mine = generation;
    const page = await fetchPage({ limit: pageSize, offset: loaded });
    if (mine !== generation) return null; // a newer reload took over
    const rows = page.items.map(row);
    tbody.append(...rows);
    loaded += page.items.length;
    more.hidden = typeof page.total === 'number' ? loaded >= page.total : page.items.length < pageSize;
    count.textContent = countText(page);
    return { page, rows };
  }

  async function reload({ focusCount = false } = {}) {
    generation += 1;
    loaded = 0;
    items.clear();
    more.hidden = true;
    count.textContent = 'Loading…';
    body.replaceChildren(table());
    try {
      const result = await load();
      if (!result) return;
      if (!result.page.items.length) {
        count.textContent = '';
        const state = empty();
        body.replaceChildren(pageState(state));
      }
      if (focusCount) count.focus();
    } catch (error) {
      count.textContent = '';
      body.replaceChildren(adminFailed(error, () => reload()));
    }
  }

  moreButton.addEventListener('click', async () => {
    moreButton.disabled = true;
    try {
      const result = await load();
      const first = result && result.rows[0] && result.rows[0].querySelector('.row-open');
      if (first) first.focus();
    } catch (error) {
      body.append(adminFailed(error, () => reload()));
    } finally {
      moreButton.disabled = false;
    }
  });

  return {
    reload,
    // A loaded item by id, or undefined.
    find(id) {
      return items.get(key(id));
    },
    // Marks the row whose detail is open (or none).
    select(id) {
      selected = key(id);
      if (!tbody) return;
      for (const tr of tbody.rows) {
        if (tr.dataset.id === selected) tr.setAttribute('aria-current', 'true');
        else tr.removeAttribute('aria-current');
      }
    },
    // Draws one item's row again after an action changed it.
    replace(item) {
      if (!tbody) return;
      const old = [...tbody.rows].find((tr) => tr.dataset.id === key(item.id));
      if (old) old.replaceWith(row(item));
    },
    // The button that opens an item, to return focus to after the pane closes.
    opener(id) {
      if (!tbody) return null;
      const tr = [...tbody.rows].find((candidate) => candidate.dataset.id === key(id));
      return tr ? tr.querySelector('.row-open') : null;
    },
  };
}

// Tabs between the views of one page: links that keep the page and change ?tab=.
export function tabs(slot, current, items) {
  const nav = element('nav', 'admin-tabs');
  nav.setAttribute('aria-label', 'Views');
  const list = element('ul', 'admin-tabs__list');
  list.setAttribute('role', 'list');
  for (const [key, label] of items) {
    const item = element('li');
    const anchor = link(key === items[0][0] ? window.location.pathname : `${window.location.pathname}?tab=${key}`, label, 'admin-tabs__link');
    if (key === current) anchor.setAttribute('aria-current', 'page');
    item.append(anchor);
    list.append(item);
  }
  nav.append(list);
  slot.replaceChildren(nav);
}

// Filters that came from a link (user_id=, listing_id=...), each with a button to drop it.
export function linkedFilters(slot, filters, onRemove) {
  const shown = filters.filter((filter) => filter.value);
  slot.hidden = !shown.length;
  slot.replaceChildren(...shown.map((filter) => {
    const item = element('li', 'admin-chip');
    item.append(document.createTextNode(`${filter.label}: `));
    item.append(shortId(filter.value));
    const remove = element('button', '', '×');
    remove.type = 'button';
    remove.setAttribute('aria-label', `Remove the ${filter.label.toLowerCase()} filter`);
    remove.addEventListener('click', () => onRemove(filter.name));
    item.append(remove);
    return item;
  }));
}
