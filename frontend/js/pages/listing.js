// listing.html?id=: one live listing (spec 15.4). Photos (or the line art of its kind of
// space), details, features, prices, a small map and the booking panel (js/booking-panel.js).
// A search with a time window passes start, end, booking_type and vehicle_type along.
import { apiGet } from '../api.js';
import { spaceArt } from '../art.js';
import { initBookingPanel } from '../booking-panel.js';
import {
  FEATURE_LABELS, TYPE_LABELS, VEHICLE_LABELS, formatPaise, offeredRates, plural,
} from '../format.js';
import { initLayout } from '../layout.js';
import { createMap, placePin } from '../map.js';

initLayout();

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const $ = (selector) => document.querySelector(selector);

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// "Back to results" returns to the exact search the driver came from.
function setUpBackLink() {
  const link = $('[data-back]');
  try {
    const from = new URL(document.referrer);
    if (from.origin === window.location.origin && from.pathname.endsWith('/search.html')) {
      link.href = from.href;
      $('[data-back-label]').textContent = 'Back to results';
    }
  } catch {
    // no referrer: keep the plain link to search
  }
}

function renderGallery(listing) {
  const gallery = $('[data-gallery]');
  const main = element('div', 'gallery__main');
  if (listing.images.length === 0) {
    main.classList.add('gallery__main--art');
    main.append(spaceArt(listing.parking_type));
    gallery.append(main, element('p', 'gallery__note', 'The host has not added photos yet.'));
    return;
  }
  const photo = element('img');
  photo.decoding = 'async';
  main.append(photo);
  const thumbs = element('div', 'gallery__thumbs');
  const show = (index) => {
    photo.src = listing.images[index].url;
    photo.alt = `Photo ${index + 1} of ${listing.images.length} of ${listing.title}`;
    for (const [i, thumb] of [...thumbs.children].entries()) {
      thumb.setAttribute('aria-pressed', String(i === index));
    }
  };
  if (listing.images.length > 1) {
    listing.images.forEach((image, index) => {
      const thumb = element('button', 'gallery__thumb');
      thumb.type = 'button';
      thumb.setAttribute('aria-label', `Show photo ${index + 1}`);
      const img = element('img');
      Object.assign(img, { src: image.url, alt: '', loading: 'lazy', width: 88, height: 66 });
      thumb.append(img);
      thumb.addEventListener('click', () => show(index));
      thumbs.append(thumb);
    });
  }
  gallery.append(main);
  if (thumbs.children.length) gallery.append(thumbs);
  show(0);
}

function renderRates(listing) {
  const list = $('[data-rates]');
  for (const rate of offeredRates(listing)) {
    const item = element('li', 'rates__item');
    item.append(element('span', 'rates__unit', `Per ${rate.unit}`),
      element('span', 'rates__price', formatPaise(rate.paise)));
    list.append(item);
  }
}

function renderMap(listing) {
  const map = createMap($('[data-map]'), {
    latitude: listing.latitude, longitude: listing.longitude, zoom: 16, scrollWheelZoom: false,
  });
  window.L.marker([listing.latitude, listing.longitude], {
    icon: placePin(), interactive: false, keyboard: false,
  }).addTo(map);
  const { latitude: lat, longitude: lng } = listing;
  $('[data-osm-link]').href = `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lng}#map=17/${lat}/${lng}`;
}

function render(listing) {
  document.title = `${listing.title} | ParkEase`;
  const type = TYPE_LABELS[listing.parking_type];
  $('[data-type]').textContent = `${type} parking`;
  $('[data-title]').textContent = listing.title;
  const address = listing.formatted_address || '';
  $('[data-address]').textContent = address;
  $('[data-location-address]').textContent = address || 'The host has not added an address.';
  $('[data-rating]').textContent = listing.rating_count > 0
    ? `★ ${listing.rating_avg.toFixed(1)} from ${plural(listing.rating_count, 'review')}`
    : 'No reviews yet';
  $('[data-description]').textContent = listing.description || 'The host has not added a description.';
  $('[data-fact-type]').textContent = type;
  $('[data-fact-capacity]').textContent = String(listing.capacity);
  $('[data-fact-vehicles]').textContent = listing.supported_vehicle_types
    .map((vehicle) => VEHICLE_LABELS[vehicle] || vehicle).join(', ');

  const features = listing.features
    .filter((feature) => listing.parking_type === 'OPEN' || feature !== 'COVERED')
    .map((feature) => FEATURE_LABELS[feature] || feature);
  $('[data-features-section]').hidden = features.length === 0;
  $('[data-features]').replaceChildren(...features.map((label) => element('li', 'tag', label)));

  renderGallery(listing);
  renderRates(listing);
  initBookingPanel(listing);
  $('[data-content]').hidden = false;
  renderMap(listing); // after the section is shown, so Leaflet can measure it
}

function showProblem(title, text, retry) {
  const box = $('[data-problem]');
  const actions = element('div', 'listing__actions');
  const search = element('a', 'button', 'Find parking');
  search.href = 'search.html';
  if (retry) {
    const again = element('button', 'button button--secondary', 'Try again');
    again.type = 'button';
    again.addEventListener('click', () => window.location.reload());
    actions.append(again);
  }
  actions.append(search);
  const heading = element('h1', 'listing__problem-title', title);
  heading.tabIndex = -1;
  box.replaceChildren(heading, element('p', '', text), actions);
  box.hidden = false;
  document.title = `${title} | ParkEase`;
}

async function start() {
  setUpBackLink();
  const id = new URLSearchParams(window.location.search).get('id') || '';
  const main = $('[data-listing]');
  try {
    if (!UUID.test(id)) {
      showProblem('We could not find this space', 'The link looks incomplete. Search for parking instead.');
      return;
    }
    const listing = await apiGet(`/listings/${encodeURIComponent(id)}`);
    render(listing);
  } catch (error) {
    if (error.status === 404) {
      showProblem('This space is not available',
        'The host may have taken it off ParkEase. Search for another space nearby.');
    } else {
      showProblem('We could not load this space', error.message, true);
    }
  } finally {
    $('[data-loading]').hidden = true;
    main.setAttribute('aria-busy', 'false');
  }
}

start();
