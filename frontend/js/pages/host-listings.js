// host/listings.html (spec 15.4, LIST-F1..F9): the host's listings with whether drivers can
// see them (and why not), spaces, prices and rating, and links to edit each one and to set
// its opening hours.
import { apiAuthed } from '../api.js';
import { formatPaise, offeredRates } from '../format.js';
import { initHostPage, listingStatus, loadFailed, loadHost, notAHost } from '../host.js';
import { element, link, pageState, scrollTable, statusChip } from '../ui.js';

initHostPage('listings');

const PAGE_SIZE = 50;

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  body: $('[data-body]'),
  introActions: $('[data-intro-actions]'),
  more: $('[data-more]'),
  moreButton: $('[data-more-button]'),
};

let loaded = 0;
let tbody;

function rates(listing) {
  return offeredRates(listing).map((rate) => `${formatPaise(rate.paise)} / ${rate.unit}`).join(', ');
}

function row(listing) {
  const status = listingStatus(listing);
  const tr = element('tr');
  const what = element('td');
  what.append(
    link(`/host/listing-edit.html?id=${listing.id}`, listing.title, 'text-link data-table__primary'),
    element('span', 'data-table__sub', listing.formatted_address || `${listing.latitude.toFixed(5)}, ${listing.longitude.toFixed(5)}`),
  );
  const state = element('td');
  state.append(statusChip(status.chip, status.label));
  if (!listing.is_live) {
    const note = status.chip === 'pending' ? 'Usually within a working day.' : status.note;
    state.append(element('span', 'data-table__sub', note));
  }
  const actions = element('td');
  const links = element('div', 'row-actions');
  links.append(
    link(`/host/listing-edit.html?id=${listing.id}`, 'Edit'),
    link(`/host/availability.html?listing=${listing.id}`, 'Opening hours'),
  );
  if (listing.is_live) links.append(link(`/listing.html?id=${listing.id}`, 'View'));
  actions.append(links);
  tr.append(
    what,
    state,
    element('td', 'num', String(listing.capacity)),
    element('td', '', rates(listing) || '–'),
    element('td', '', listing.rating_count ? `${listing.rating_avg.toFixed(1)} (${listing.rating_count})` : 'No ratings yet'),
    actions,
  );
  return tr;
}

function table() {
  const section = element('section', 'host-section');
  section.setAttribute('aria-label', 'Your listings');
  const { wrap, table: tableEl } = scrollTable('Your listings');
  const head = element('tr');
  for (const [text, numeric] of [['Listing'], ['Status'], ['Spaces', true], ['Prices'], ['Rating'], ['Actions']]) {
    const th = element('th', numeric ? 'num' : '', text);
    th.scope = 'col';
    head.append(th);
  }
  const thead = element('thead');
  thead.append(head);
  tbody = element('tbody');
  tableEl.append(thead, tbody);
  section.append(wrap);
  return section;
}

async function loadMore() {
  const page = await apiAuthed('GET', '/hosts/me/listings', { params: { limit: PAGE_SIZE, offset: loaded } });
  const rows = page.items.map(row);
  tbody.append(...rows);
  loaded += page.items.length;
  dom.more.hidden = page.items.length < PAGE_SIZE;
  return { page, rows };
}

dom.moreButton.addEventListener('click', async () => {
  dom.moreButton.disabled = true;
  try {
    const { rows } = await loadMore();
    rows[0]?.querySelector('a')?.focus(); // every row starts with its listing's link
  } catch (error) {
    dom.body.append(loadFailed(error));
  } finally {
    dom.moreButton.disabled = false;
  }
});

async function start() {
  try {
    const host = await loadHost();
    if (!host) {
      dom.body.replaceChildren(notAHost());
      return;
    }
    dom.introActions.hidden = host.verification_status === 'SUSPENDED';
    dom.body.replaceChildren(table());
    const { page } = await loadMore();
    if (!page.items.length) {
      dom.body.replaceChildren(pageState({
        title: 'No listings yet',
        text: 'Add your first space: pin it on the map, set its prices and add a photo or two.',
        actions: [{ href: '/host/listing-edit.html', label: 'Add a listing' }],
      }));
    }
  } catch (error) {
    dom.body.replaceChildren(loadFailed(error));
  } finally {
    dom.loading.hidden = true;
    dom.main.setAttribute('aria-busy', 'false');
  }
}

start();
