// notifications.html: the signed-in user's in-app notifications, newest first (spec 8.13).
// Unread ones are marked; opening one marks it read and follows its link, if it has one.
// "Mark all as read" clears the lot. The header bell's count follows along.
import { initLayout, showUnread } from '../layout.js';
import { ApiError, apiAuthed } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { plural } from '../format.js';
import { formatDateTime } from '../time.js';

initLayout({ current: 'notifications' });

const PAGE_SIZE = 20;

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-notices]'),
  summary: $('[data-summary]'),
  readAll: $('[data-read-all]'),
  loading: $('[data-loading]'),
  problem: $('[data-problem]'),
  empty: $('[data-empty]'),
  list: $('[data-list]'),
  more: $('[data-more]'),
  moreButton: $('[data-more-button]'),
};

let loaded = 0;
let total = 0;
let unread = 0;
const shown = new Map(); // list item -> its notification

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function setUnread(count) {
  unread = Math.max(0, count);
  showUnread(unread);
  dom.readAll.hidden = unread === 0;
  dom.summary.textContent = unread ? `${plural(unread, 'unread notification')}.` : 'You are all caught up.';
}

function markRead(item, notice) {
  item.classList.remove('notice--unread');
  item.querySelector('.notice__state')?.remove();
  notice.read = true;
}

// Only a path on this site is followed (the API gives paths like /bookings.html).
function sitePath(link) {
  return typeof link === 'string' && link.startsWith('/') && !link.startsWith('//') ? link : null;
}

async function open(item, notice, control) {
  const path = sitePath(notice.link);
  if (notice.read) {
    if (path) window.location.assign(path);
    return;
  }
  control.disabled = true;
  try {
    await apiAuthed('POST', `/notifications/${encodeURIComponent(notice.id)}/read`);
    markRead(item, notice);
    setUnread(unread - 1);
    if (path) {
      window.location.assign(path);
      return;
    }
  } catch (error) {
    dom.problem.textContent = error.message;
    dom.problem.hidden = false;
  }
  control.disabled = false;
}

function row(notice) {
  const item = element('li', `notice${notice.read ? '' : ' notice--unread'}`);
  const path = sitePath(notice.link);
  // A link when it leads somewhere, a button when it only marks the notice read.
  const control = path ? element('a', 'notice__control') : element('button', 'notice__control');
  if (path) control.href = path;
  else control.type = 'button';

  const top = element('span', 'notice__top');
  const title = element('span', 'notice__title', notice.title);
  const when = element('time', 'notice__when', formatDateTime(notice.created_at));
  when.dateTime = notice.created_at;
  top.append(title, when);
  const body = element('span', 'notice__body', notice.body);
  control.append(top, body);
  if (!notice.read) {
    const state = element('span', 'notice__state', 'Unread');
    control.prepend(state);
  }
  control.addEventListener('click', (event) => {
    if (notice.read && path) return; // a plain link
    event.preventDefault();
    open(item, notice, control);
  });
  item.append(control);
  shown.set(item, notice);
  return item;
}

function showProblem(message) {
  dom.loading.hidden = true;
  dom.problem.textContent = message;
  dom.problem.hidden = false;
  dom.main.setAttribute('aria-busy', 'false');
}

async function loadPage() {
  const page = await apiAuthed('GET', '/notifications', { params: { limit: PAGE_SIZE, offset: loaded } });
  total = page.total;
  loaded += page.items.length;
  dom.list.append(...page.items.map(row));
  dom.list.hidden = loaded === 0;
  dom.empty.hidden = loaded !== 0;
  dom.more.hidden = loaded >= total;
  setUnread(page.unread_count);
}

async function start() {
  if (!signedInUser()) {
    window.location.replace(loginUrl());
    return;
  }
  try {
    await loadPage();
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.replace(loginUrl());
      return;
    }
    showProblem(error.message);
    return;
  }
  dom.loading.hidden = true;
  dom.main.setAttribute('aria-busy', 'false');
}

dom.readAll.addEventListener('click', async () => {
  dom.readAll.disabled = true;
  try {
    await apiAuthed('POST', '/notifications/read-all');
    for (const [item, notice] of shown) markRead(item, notice);
    setUnread(0);
    dom.summary.focus(); // the button goes away; keep the keyboard on the page
  } catch (error) {
    dom.problem.textContent = error.message;
    dom.problem.hidden = false;
  } finally {
    dom.readAll.disabled = false;
  }
});

dom.moreButton.addEventListener('click', async () => {
  dom.moreButton.disabled = true;
  const firstNew = loaded;
  try {
    await loadPage();
    dom.list.children[firstNew]?.querySelector('.notice__control')?.focus();
  } catch (error) {
    dom.problem.textContent = error.message;
    dom.problem.hidden = false;
  } finally {
    dom.moreButton.disabled = false;
  }
});

// Back and Forward may restore this page from memory, with read states from before: start
// again from the server.
window.addEventListener('pageshow', (event) => {
  if (event.persisted) window.location.reload();
});

start();
