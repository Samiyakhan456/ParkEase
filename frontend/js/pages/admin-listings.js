// admin/listings.html (spec 15.4, LIST-F8, ADMIN-F3, REV-R4): listing moderation, and in a
// second tab the reviews people reported (owner's choice at Gate 9b). An admin opens a listing
// to see its place on the map, photos, prices and status, then approves, rejects or suspends
// it; a reported review is hidden, kept up or restored. Every action is audited.
import { apiAuthed } from '../api.js';
import {
  LISTING_STATUS, actionButton, adminHref, bindFilters, block, createList, createPane, facts, frame,
  initAdmin, note, readQuery, tabs, withReason, writeQuery,
} from '../admin.js';
import { FEATURE_LABELS, TYPE_LABELS, VEHICLE_LABELS, formatPaise, offeredRates } from '../format.js';
import { createMap, placePin } from '../map.js';
import { formatDate, formatDateTime } from '../time.js';
import { confirmAction, element, link, statusChip, toast } from '../ui.js';

const REVIEW_STATUS = { VISIBLE: 'Showing', HIDDEN: 'Hidden' };
const REPORT_STATUS = { OPEN: 'Waiting', RESOLVED: 'Dealt with' };

if (initAdmin('listings')) start();

function short(text, length = 70) {
  const value = (text || '').trim();
  return value.length > length ? `${value.slice(0, length - 1)}…` : value;
}

function liveText(listing) {
  if (listing.is_live) return 'Live in search';
  return listing.is_active ? 'Switched on, not live' : 'Switched off by the host';
}

function start() {
  const page = frame();
  const query = readQuery();
  const tab = query.tab === 'reports' ? 'reports' : 'listings';
  tabs(document.querySelector('[data-tabs]'), tab, [['listings', 'Listings'], ['reports', 'Reported reviews']]);
  if (tab === 'reports') reports(page, query);
  else listings(page, query);
}

// Shared by both tabs: the filter form, the pane, the address bar.
function setup(form, query, onFilter) {
  form.hidden = false;
  const split = document.querySelector('[data-split]');
  const state = { openId: query.id || null };
  const values = bindFilters(form, query, () => {
    state.openId = null;
    state.pane.close();
    onFilter();
  });
  state.sync = () => writeQuery({ tab: query.tab === 'reports' ? 'reports' : '', ...values(), id: state.openId });
  state.values = values;
  state.split = split;
  state.pane = createPane(split, {
    onClose: () => {
      state.openId = null;
      state.list.select(null);
      state.sync();
    },
  });
  return state;
}

// ---------- listings ----------

function listings(page, query) {
  let map = null;
  const state = setup(document.querySelector('[data-listing-filters]'), query, () => refresh());
  const { pane } = state;

  state.list = createList({
    mount: state.split.querySelector('[data-list]'),
    caption: 'Listings, the least recently changed first',
    firstLabel: 'Listing',
    noun: ['listing', 'listings'],
    openLabel: (listing) => listing.title,
    openSub: (listing) => listing.formatted_address,
    columns: [
      { label: 'Status', cell: (listing) => statusChip(listing.verification_status, LISTING_STATUS[listing.verification_status] || listing.verification_status) },
      { label: 'In search', cell: (listing) => (listing.is_live ? 'Live' : 'No') },
      { label: 'Spaces', cell: (listing) => String(listing.capacity), numeric: true },
      { label: 'Last change', cell: (listing) => formatDate(listing.updated_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/listings', { params: { ...state.values(), limit, offset } }),
    empty: () => ({ title: 'No listings here', text: state.values().status ? 'No listing is in this state right now.' : 'No one has listed a space yet.' }),
    onOpen: (listing, button) => show(listing, button),
  });

  function show(listing, from = null) {
    state.openId = listing.id;
    state.list.select(listing.id);
    state.sync();
    const status = listing.verification_status;
    const actions = element('div', 'admin-actions');
    if (['PENDING', 'REJECTED', 'SUSPENDED'].includes(status)) actions.append(actionButton('Approve', () => approve(listing)));
    if (status === 'PENDING') actions.append(actionButton('Reject', () => reject(listing), { tone: 'danger' }));
    if (['PENDING', 'VERIFIED', 'REJECTED'].includes(status)) actions.append(actionButton('Suspend', () => suspend(listing), { tone: 'danger' }));

    const links = element('div', 'admin-actions');
    if (listing.is_live) links.append(link(`/listing.html?id=${encodeURIComponent(listing.id)}`, 'Public page'));
    links.append(
      link(adminHref('hosts.html', { id: listing.host_id }), 'Its host'),
      link(adminHref('bookings.html', { listing_id: listing.id }), 'Bookings'),
      link(adminHref('access-logs.html', { listing_id: listing.id }), 'Access logs'),
      link(adminHref('audit.html', { entity_type: 'listing', entity_id: listing.id }), 'Audit trail'),
    );

    const mapBox = element('div', 'admin-map');
    mapBox.setAttribute('role', 'img');
    mapBox.setAttribute('aria-label', `Map of ${listing.formatted_address}`);
    const photos = element('ul', 'admin-photos');
    photos.setAttribute('role', 'list');
    for (const image of [...listing.images].sort((a, b) => a.position - b.position)) {
      const item = element('li');
      const img = element('img');
      img.src = image.url;
      img.alt = `Photo ${image.position + 1} of ${listing.title}`;
      img.loading = 'lazy';
      item.append(img);
      photos.append(item);
    }
    const rates = offeredRates(listing).map((rate) => `${formatPaise(rate.paise)} a ${rate.unit}`).join(', ');

    pane.open(listing.title, [
      (status === 'REJECTED' || status === 'SUSPENDED') && listing.moderation_reason
        ? note(`${LISTING_STATUS[status]}: ${listing.moderation_reason}`, 'warning')
        : null,
      status === 'PENDING' && listing.is_active ? note('The host switched it on; it goes live in search once approved.') : null,
      facts([
        ['Status', statusChip(status, LISTING_STATUS[status] || status)],
        ['In search', liveText(listing)],
        ['Address', listing.formatted_address],
        ['Prices', rates],
        ['Kind', TYPE_LABELS[listing.parking_type] || listing.parking_type],
        ['Vehicles', listing.supported_vehicle_types.map((type) => VEHICLE_LABELS[type] || type).join(', ')],
        ['Spaces', String(listing.capacity)],
        ['Features', listing.features.length ? listing.features.map((feature) => FEATURE_LABELS[feature] || feature).join(', ') : 'None listed'],
        ['Rating', listing.rating_count ? `${Number(listing.rating_avg).toFixed(1)} of 5 (${listing.rating_count})` : 'No reviews yet'],
        ['Listed', formatDateTime(listing.created_at)],
        ['Last change', formatDateTime(listing.updated_at)],
        ['Id', listing.id],
      ]),
      block('Location', mapBox),
      listing.description ? block('Description', element('p', 'admin-quote', listing.description)) : null,
      block(`Photos (${listing.images.length})`, listing.images.length ? photos : element('p', 'muted', 'No photos.')),
      actions.childElementCount ? block('Actions', actions) : null,
      block('More about it', links),
    ], { from });

    if (map) map.remove();
    map = null;
    if (window.L) {
      map = createMap(mapBox, { latitude: listing.latitude, longitude: listing.longitude, zoom: 16, scrollWheelZoom: false });
      window.L.marker([listing.latitude, listing.longitude], { icon: placePin(), keyboard: false }).addTo(map);
    }
  }

  function moderate(listing, action, reason) {
    return apiAuthed('POST', `/admin/listings/${listing.id}/moderate`, { body: reason ? { action, reason } : { action } });
  }

  function after(updated, message) {
    toast(message);
    state.list.replace(updated);
    show(updated, state.list.opener(updated.id));
  }

  async function approve(listing) {
    const updated = await confirmAction({
      title: `Approve “${listing.title}”?`,
      text: 'It shows in search while the host keeps it switched on and stays verified.',
      confirmLabel: 'Approve',
      onConfirm: () => moderate(listing, 'verify'),
    });
    if (updated) after(updated, 'Listing approved');
  }

  async function reject(listing) {
    const updated = await withReason({
      title: `Reject “${listing.title}”?`,
      text: 'It stays out of search. The host sees the reason and can correct the listing.',
      confirmLabel: 'Reject',
      destructive: true,
      label: 'Reason the host will see',
      run: (reason) => moderate(listing, 'reject', reason),
    });
    if (updated) after(updated, 'Listing rejected');
  }

  async function suspend(listing) {
    const updated = await withReason({
      title: `Suspend “${listing.title}”?`,
      text: 'It leaves search at once. The host sees the reason.',
      confirmLabel: 'Suspend',
      destructive: true,
      label: 'Reason the host will see',
      run: (reason) => moderate(listing, 'suspend', reason),
    });
    if (updated) after(updated, 'Listing suspended');
  }

  async function refresh() {
    state.sync();
    await state.list.reload();
  }

  page.show();
  refresh();
  if (state.openId) {
    apiAuthed('GET', `/listings/${state.openId}`)
      .then((listing) => show(listing, state.list.opener(listing.id)))
      .catch((error) => pane.open('Listing', [note(error.message || 'We could not load this listing.', 'warning')]));
  }
}

// ---------- reported reviews ----------

function reports(page, query) {
  const state = setup(document.querySelector('[data-report-filters]'), query, () => refresh());
  const { pane } = state;

  state.list = createList({
    mount: state.split.querySelector('[data-list]'),
    caption: 'Reported reviews, the oldest report first',
    firstLabel: 'Why it was reported',
    noun: ['report', 'reports'],
    openLabel: (report) => short(report.reason, 60),
    openSub: (report) => (report.review.comment ? `Review: ${short(report.review.comment, 60)}` : 'Review with a rating only'),
    columns: [
      { label: 'Rating', cell: (report) => `${report.review.rating} of 5`, nowrap: true },
      { label: 'Review', cell: (report) => statusChip(report.review.status, REVIEW_STATUS[report.review.status] || report.review.status) },
      { label: 'Report', cell: (report) => statusChip(report.status, REPORT_STATUS[report.status] || report.status) },
      { label: 'Reported', cell: (report) => formatDate(report.created_at), nowrap: true },
    ],
    fetchPage: ({ limit, offset }) => apiAuthed('GET', '/admin/review-reports', { params: { ...state.values(), limit, offset } }),
    empty: () => ({ title: 'No reports here', text: state.values().status === 'OPEN' ? 'No review is waiting for a decision.' : 'No review has been reported yet.' }),
    onOpen: (report, button) => show(report, button),
  });

  function show(report, from = null) {
    state.openId = report.id;
    state.list.select(report.id);
    state.sync();
    const { review } = report;
    const actions = element('div', 'admin-actions');
    if (review.status === 'VISIBLE') {
      actions.append(actionButton('Hide the review', () => decide(report, 'hide'), { tone: 'danger' }));
      if (report.status === 'OPEN') {
        const keep = actionButton('Keep it up', () => decide(report, 'restore'));
        keep.classList.add('button--secondary');
        actions.append(keep);
      }
    } else {
      actions.append(actionButton('Show it again', () => decide(report, 'restore')));
    }
    const links = element('div', 'admin-actions');
    links.append(
      link(adminHref('listings.html', { id: review.listing_id }), 'The listing'),
      link(adminHref('bookings.html', { id: review.booking_id }), 'The booking'),
      link(adminHref('users.html', { id: report.author_id }), 'Who wrote it'),
      link(adminHref('users.html', { id: report.reporter_id }), 'Who reported it'),
      link(adminHref('audit.html', { entity_type: 'review', entity_id: review.id }), 'Audit trail'),
    );
    pane.open('Reported review', [
      block('The review', facts([
        ['Rating', `${review.rating} of 5`],
        ['Status', statusChip(review.status, REVIEW_STATUS[review.status] || review.status)],
        ['Written', formatDateTime(review.created_at)],
      ]), review.comment ? element('p', 'admin-quote', review.comment) : element('p', 'muted', 'No comment, a rating only.')),
      block('The report', element('p', 'admin-quote', report.reason), facts([
        ['Status', statusChip(report.status, REPORT_STATUS[report.status] || report.status)],
        ['Reported', formatDateTime(report.created_at)],
        ['Dealt with', report.resolved_at ? formatDateTime(report.resolved_at) : null],
      ])),
      block('Decision', actions,
        element('p', 'field__hint', 'Either decision closes every open report about this review. Hiding it takes it out of the listing’s rating.')),
      block('More about it', links),
    ], { from });
  }

  async function decide(report, action) {
    const hide = action === 'hide';
    const keep = !hide && report.review.status === 'VISIBLE';
    const review = await withReason({
      title: hide ? 'Hide this review?' : keep ? 'Keep this review up?' : 'Show this review again?',
      text: hide
        ? 'Drivers no longer see it, and the listing’s rating is worked out again without it.'
        : keep
          ? 'It stays on the listing and the reports about it are closed.'
          : 'Drivers see it again and it counts in the listing’s rating again.',
      confirmLabel: hide ? 'Hide it' : keep ? 'Keep it up' : 'Show it',
      destructive: hide,
      max: 300,
      run: (reason) => apiAuthed('POST', `/admin/reviews/${report.review.id}/moderate`, { body: { action, reason } }),
    });
    if (!review) return;
    toast(hide ? 'Review hidden' : keep ? 'Review kept up' : 'Review shown again');
    const updated = { ...report, review, status: 'RESOLVED', resolved_at: report.resolved_at || new Date().toISOString() };
    state.list.replace(updated);
    show(updated, state.list.opener(updated.id));
  }

  async function refresh() {
    state.sync();
    await state.list.reload();
    if (state.openId) {
      const found = state.list.find(state.openId);
      if (found) show(found, state.list.opener(found.id));
    }
  }

  page.show();
  refresh();
}
