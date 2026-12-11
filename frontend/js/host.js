// Shared by the host pages (spec 15.4): the site header plus a host navigation bar, and the
// signed-in host's profile. A visitor who is signed out goes to log in; a signed-in user who
// has not become a host is offered to (only the dashboard does that, the other pages send
// them there).
import { initLayout } from './layout.js';
import { ApiError, apiAuthed } from './api.js';
import { loginUrl, signedInUser } from './auth.js';
import { confirmAction, element, link, pageState, toast } from './ui.js';

const PAGES = [
  ['dashboard', '/host/dashboard.html', 'Dashboard'],
  ['listings', '/host/listings.html', 'Listings'],
  ['bookings', '/host/bookings.html', 'Bookings'],
  ['earnings', '/host/earnings.html', 'Earnings'],
  ['gates', '/host/gates.html', 'Gates and scanners'],
  ['access-logs', '/host/access-logs.html', 'Access logs'],
  ['verification', '/host/verification.html', 'Verification'],
];

export const BOOKING_STATUS = {
  PENDING: 'Awaiting payment',
  CONFIRMED: 'Confirmed',
  CHECKED_IN: 'Parked',
  COMPLETED: 'Completed',
  CANCELLED: 'Cancelled',
  EXPIRED: 'Hold ended',
  FAILED: 'Payment failed',
};

// What an access log entry records, and why a scan was refused (shared with the admin console).
export const ACCESS_ACTIONS = {
  ENTRY: 'Entry scan',
  EXIT: 'Exit scan',
  OVERRIDE_ENTRY: 'Let in by hand',
  OVERRIDE_EXIT: 'Let out by hand',
};
export const ACCESS_REASONS = {
  INVALID_SIGNATURE: 'Not a ParkEase pass',
  EXPIRED_QR: 'Pass has expired',
  BOOKING_NOT_CONFIRMED: 'Booking not paid, or cancelled',
  ALREADY_CHECKED_IN: 'Already inside',
  NOT_CHECKED_IN: 'Never came in',
  BOOKING_NOT_FOUND: 'Booking not found here',
  QR_REVOKED: 'Pass was cancelled',
  INVALID_ACCESS_WINDOW: 'Outside the booking time',
  DUPLICATE_REQUEST: 'Same scan sent twice',
};

export const HOST_STATUS = {
  NOT_SUBMITTED: 'Not submitted',
  PENDING: 'Waiting for review',
  UNDER_REVIEW: 'Being reviewed',
  VERIFIED: 'Verified',
  REJECTED: 'Not approved',
  SUSPENDED: 'Suspended',
};

// The header, then the host navigation in the page's [data-host-nav] slot.
export function initHostPage(current) {
  initLayout({ current: 'host' });
  const slot = document.querySelector('[data-host-nav]');
  if (!slot) return;
  const nav = element('nav', 'host-nav');
  nav.setAttribute('aria-label', 'Host');
  const list = element('ul', 'host-nav__list');
  list.setAttribute('role', 'list');
  for (const [key, href, label] of PAGES) {
    const item = element('li');
    const anchor = link(href, label, 'host-nav__link');
    if (key === current) anchor.setAttribute('aria-current', 'page');
    item.append(anchor);
    list.append(item);
  }
  nav.append(list);
  slot.replaceWith(nav);
  const active = nav.querySelector('[aria-current="page"]');
  if (active) active.scrollIntoView({ block: 'nearest', inline: 'center' });
}

export function goToLogin() {
  window.location.assign(loginUrl());
}

// The host profile, or null when the user is not a host yet. Signed out: off to log in
// (returns a promise that never settles, so the page does nothing more meanwhile).
export async function loadHost() {
  if (!signedInUser()) {
    goToLogin();
    return new Promise(() => {});
  }
  try {
    return await apiAuthed('GET', '/hosts/me');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      goToLogin();
      return new Promise(() => {});
    }
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

// Shown by pages other than the dashboard when the user is not a host.
export function notAHost() {
  return pageState({
    title: 'This page is for hosts',
    text: 'List your parking space on ParkEase first: it takes a few minutes.',
    actions: [{ href: '/host/dashboard.html', label: 'Become a host' }],
  });
}

// What any host page shows when its first load fails: 401 sends the visitor to log in.
export function loadFailed(error) {
  if (error instanceof ApiError && error.status === 401) {
    goToLogin();
    return element('span');
  }
  if (error instanceof ApiError && error.status === 403) {
    return pageState({
      title: 'This page is for hosts',
      text: error.message,
      actions: [{ href: '/host/dashboard.html', label: 'Go to the dashboard' }],
    });
  }
  return pageState({
    tone: 'error',
    title: 'We could not load this page',
    text: error.message || 'Please try again.',
    actions: [{ label: 'Try again', onClick: () => window.location.reload() }],
  });
}

// Whether drivers can see a listing, in words (LIST-R2): live, or why not. `chip` picks the
// status chip colour; `note` says what happens next.
export function listingStatus(listing) {
  if (listing.is_live) return { chip: 'live', label: 'Live', note: 'Drivers can find and book it.' };
  if (listing.verification_status === 'PENDING') {
    return {
      chip: 'pending',
      label: 'Waiting for approval',
      note: 'Our team checks new listings and changes to the title, description, location, address and photos, usually within a working day.',
    };
  }
  if (listing.verification_status === 'REJECTED') {
    return {
      chip: 'rejected',
      label: 'Not approved',
      note: listing.moderation_reason ? `Reason: ${listing.moderation_reason}. Change what it says and save: we check it again.` : 'Change it and save: we check it again.',
    };
  }
  if (listing.verification_status === 'SUSPENDED') {
    return {
      chip: 'suspended',
      label: 'Suspended',
      note: listing.moderation_reason ? `Reason: ${listing.moderation_reason}. Contact us to sort it out.` : 'Contact us to sort it out.',
    };
  }
  if (!listing.is_active) return { chip: 'off', label: 'Switched off', note: 'Switch it on to take bookings.' };
  return { chip: 'off', label: 'Offline', note: 'It goes live once your host verification is done.' };
}

// Lets a driver in or out by hand when the pass cannot be scanned (QR-R7, ACCESS-F9). The
// reason is required and goes in the access log. Resolves with the scan result, or null.
export async function overrideAccess({ bookingId, reference, entry, gateId = null }) {
  const result = await confirmAction({
    title: entry ? `Let ${reference} in by hand?` : `Let ${reference} out by hand?`,
    text: entry
      ? 'Check that the vehicle matches the booking first. This is recorded with your name and reason.'
      : 'Any late fee is worked out as for a scanned exit. This is recorded with your name and reason.',
    confirmLabel: entry ? 'Let in' : 'Let out',
    reason: {
      label: 'Reason',
      hint: 'For example "Driver\'s phone battery was flat". At least 3 characters.',
      minLength: 3,
      maxLength: 300,
    },
    onConfirm: async (reason) => {
      const answer = await apiAuthed('POST', '/access/override', {
        body: { booking_id: bookingId, action: entry ? 'OVERRIDE_ENTRY' : 'OVERRIDE_EXIT', reason, gate_id: gateId },
      });
      if (!answer.access_granted) throw new Error(answer.message);
      return answer;
    },
  });
  if (result) toast(entry ? `${reference} let in` : `${reference} let out`);
  return result;
}

// All of the host's listings, 100 at a time (the API's offset stops at 10,000).
export async function allMyListings() {
  const items = [];
  for (let offset = 0; offset <= 10_000; offset += 100) {
    const page = await apiAuthed('GET', '/hosts/me/listings', { params: { limit: 100, offset } });
    items.push(...page.items);
    if (page.items.length < 100) break;
  }
  return items;
}

// <option>s for a listing filter or picker.
export function listingOptions(listings) {
  return listings.map((listing) => {
    const option = element('option', '', listing.title);
    option.value = listing.id;
    return option;
  });
}
