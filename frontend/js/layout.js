// Shared header and footer for the app pages (spec 15.1). The landing page keeps its own
// copy in index.html. The markup below is constant (no user data), so building it from a
// template string is safe. Links are root-relative so nested pages (host/, admin/) work.
// Signed in, the header's "Log in" becomes "Log out" (built with DOM calls, not markup), and
// "My bookings" appears: in the navigation on wide screens, as an icon button on phones. A
// bell links to the notifications page and shows how many are unread (spec 8.13). Below
// 1100 px the links (and Log in or Log out) move into a Menu panel (js/menu.js).
import { apiAuthed } from './api.js';
import { loginUrl, signOut, signedInUser } from './auth.js';
import { initMenu } from './menu.js';

const HEADER = `
<header class="site-header site-header--app">
  <div class="site-header__inner">
    <a class="brand" href="/">
      <svg class="brand__mark" viewBox="0 0 32 32" aria-hidden="true" focusable="false">
        <rect x="1.5" y="1.5" width="29" height="29" rx="8" fill="none" stroke="currentColor" stroke-width="2.2"/>
        <path d="M12 23.5V8.5h5.6a4.6 4.6 0 0 1 0 9.2H12" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <span class="brand__name">ParkEase</span>
    </a>
    <nav class="site-nav" aria-label="Main">
      <ul class="site-nav__list">
        <li><a class="site-nav__link" href="/search.html" data-nav="search">Find parking</a></li>
        <li data-signed-in hidden><a class="site-nav__link" href="/bookings.html" data-nav="bookings">My bookings</a></li>
        <li><a class="site-nav__link" href="/host/dashboard.html" data-nav="host">Host a space</a></li>
        <li><a class="site-nav__link" href="/#how-it-works">How it works</a></li>
        <li data-signed-in hidden><a class="site-nav__link" href="/account.html" data-nav="account">Account</a></li>
        <li data-admin-only hidden><a class="site-nav__link" href="/admin/" data-nav="admin">Admin</a></li>
      </ul>
    </nav>
    <div class="site-header__actions">
      <a class="icon-button site-header__bell" href="/notifications.html" aria-label="Notifications" title="Notifications" data-nav="notifications" data-signed-in hidden>
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 1.5H5z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>
          <path d="M10 20.25a2.1 2.1 0 0 0 4 0" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>
        </svg>
        <span class="site-header__badge" aria-hidden="true" data-unread hidden></span>
      </a>
      <a class="icon-button site-header__bookings" href="/bookings.html" aria-label="My bookings" title="My bookings" data-nav="bookings" data-signed-in hidden>
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M4 7.5A1.5 1.5 0 0 1 5.5 6h13A1.5 1.5 0 0 1 20 7.5V10a2 2 0 0 0 0 4v2.5a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 16.5V14a2 2 0 0 0 0-4z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>
          <path d="M14.5 6v12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2 2"/>
        </svg>
      </a>
      <a class="pill-button" href="/login.html" data-account>Log in</a>
      <button class="icon-button site-header__menu" type="button" aria-label="Menu" aria-expanded="false" aria-controls="site-menu" data-menu-button>
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M4 7h16M4 12h16M4 17h16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
        </svg>
      </button>
    </div>
  </div>
  <div class="site-menu" id="site-menu" data-menu hidden>
    <nav aria-label="Menu">
      <ul class="site-menu__list">
        <li><a class="site-menu__link" href="/search.html" data-nav="search">Find parking</a></li>
        <li data-signed-in hidden><a class="site-menu__link" href="/bookings.html" data-nav="bookings">My bookings</a></li>
        <li><a class="site-menu__link" href="/host/dashboard.html" data-nav="host">Host a space</a></li>
        <li><a class="site-menu__link" href="/#how-it-works">How it works</a></li>
        <li data-signed-in hidden><a class="site-menu__link" href="/account.html" data-nav="account">Account</a></li>
        <li data-admin-only hidden><a class="site-menu__link" href="/admin/" data-nav="admin">Admin</a></li>
        <li><a class="site-menu__link" href="/login.html" data-account-menu>Log in</a></li>
      </ul>
    </nav>
  </div>
</header>`;

const FOOTER = `
<footer class="site-footer">
  <nav aria-label="Footer">
    <ul class="site-footer__links" role="list">
      <li><a class="site-footer__link" href="/about.html">About us</a></li>
      <li><a class="site-footer__link" href="/faq.html">FAQs</a></li>
      <li><a class="site-footer__link" href="/host/dashboard.html">Host a space</a></li>
      <li><a class="site-footer__link" href="/contact.html">Contact us</a></li>
      <li><a class="site-footer__link" href="/terms.html">Terms and conditions</a></li>
      <li><a class="site-footer__link" href="/privacy.html">Privacy policy</a></li>
      <li><a class="site-footer__link" href="/fees.html">Fees and penalties</a></li>
    </ul>
  </nav>
  <p class="site-footer__copy">&copy; 2026 ParkEase. All rights reserved.</p>
</footer>`;

function fragment(markup) {
  const template = document.createElement('template');
  template.innerHTML = markup.trim();
  return template.content;
}

function logOutButton(className) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.textContent = 'Log out';
  button.addEventListener('click', async () => {
    button.disabled = true;
    await signOut();
    window.location.reload();
  });
  return button;
}

function accountControl(header, current) {
  const links = [header.querySelector('[data-account]'), header.querySelector('[data-account-menu]')];
  if (!signedInUser()) {
    // Come back to this page after logging in (not from the sign-in pages themselves).
    if (current !== 'account') for (const link of links) link.href = loginUrl();
    return;
  }
  for (const item of header.querySelectorAll('[data-signed-in]')) item.hidden = false;
  // Only a convenience: the console itself asks the server (spec 3.2).
  if ((signedInUser().roles || []).includes('ADMIN')) {
    for (const item of header.querySelectorAll('[data-admin-only]')) item.hidden = false;
  }
  links[0].replaceWith(logOutButton('pill-button site-header__logout'));
  links[1].replaceWith(logOutButton('site-menu__link'));
}

// The bell's unread count. Pages that change it (notifications.html) call this directly.
export function showUnread(count) {
  const bell = document.querySelector('.site-header__bell');
  if (!bell) return;
  const badge = bell.querySelector('[data-unread]');
  badge.textContent = count > 99 ? '99+' : String(count);
  badge.hidden = count === 0;
  bell.setAttribute('aria-label', count ? `Notifications, ${count} unread` : 'Notifications');
}

async function refreshUnread() {
  try {
    const page = await apiAuthed('GET', '/notifications', { params: { limit: 1 } });
    showUnread(page.unread_count);
  } catch {
    // The count is a convenience: if it cannot be had, the bell stays plain.
  }
}

export function initLayout({ current = '' } = {}) {
  const headerSlot = document.querySelector('[data-site-header]');
  if (headerSlot) {
    const header = fragment(HEADER);
    for (const link of header.querySelectorAll(`[data-nav="${current}"]`)) {
      link.setAttribute('aria-current', 'page');
    }
    accountControl(header, current);
    headerSlot.replaceWith(header);
    initMenu(document.querySelector('.site-header--app'));
    if (signedInUser() && current !== 'notifications') {
      refreshUnread();
      // Back and Forward may restore the page from memory: count again then.
      window.addEventListener('pageshow', (event) => {
        if (event.persisted) refreshUnread();
      });
    }
  }
  const footerSlot = document.querySelector('[data-site-footer]');
  if (footerSlot) footerSlot.replaceWith(fragment(FOOTER));
}
