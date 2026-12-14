// search.html: discovery (spec 15.4, GEO-F1..F12), laid out like a ride app.
// The panel asks Where? (with suggestions of areas that have parking, D90), What type? and
// When?, then Find parking. The results show as a list or a map (one at a time, switched with
// the List | Map toggle); both views draw the same search, so a change shows in both.
// The page URL keeps the search (place, filters, time window, view), so it can be reloaded or
// shared; a position from "Use my location" is never written to the URL. With a time window
// (GEO-F10) only spaces free for all of it are listed, and listing links carry the window.
import { apiGet } from '../api.js';
import { spaceArt } from '../art.js';
import {
  FEATURE_LABELS, TYPE_LABELS, UNITS, VEHICLE_LABELS,
  displayRate, formatDistance, formatPaise, plural,
} from '../format.js';
import { initLayout } from '../layout.js';
import { circleBounds, clusterGroup, createMap, placePin, pricePin } from '../map.js';
import { addHours, formatPeriod, fromLocalValue, toLocalValue } from '../time.js';

initLayout({ current: 'search' });

const { L } = window;
const PAGE_SIZE = 50;
const RADII = [500, 1000, 2000, 5000, 10000];
const MAX_PRICE_RUPEES = 100000;
const SHOWN_FEATURES = 3;
const ENUMS = {
  parking_type: Object.keys(TYPE_LABELS),
  features: Object.keys(FEATURE_LABELS),
  vehicle_type: Object.keys(VEHICLE_LABELS),
  booking_type: Object.keys(UNITS),
  sort: ['distance', 'price'],
};
const BOX_KEYS = ['min_lat', 'min_lng', 'max_lat', 'max_lng'];
// Used only if /config/public cannot be reached.
const FALLBACK_CONFIG = {
  map: { center_latitude: 19.076, center_longitude: 72.8777, zoom: 13 },
  search: { default_radius_m: 1000, max_radius_m: 20000, max_bbox_degrees: 1, max_page_size: 100 },
  place_search_enabled: false,
};
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
// Phones and small tablets: one view at a time, the panel opens over the results.
const compact = window.matchMedia('(max-width: 899px)');
const SUGGEST_DELAY_MS = 200;
const VIEWS = ['list', 'map'];

const $ = (selector) => document.querySelector(selector);
const dom = {
  finder: $('[data-finder]'),
  finderClose: $('[data-finder-close]'),
  placeInput: $('#place-q'),
  suggestions: $('[data-suggestions]'),
  placeMessage: $('[data-place-message]'),
  placeChoices: $('[data-place-choices]'),
  placeList: $('[data-place-list]'),
  locate: $('[data-locate]'),
  typeOptions: $('[data-type-options]'),
  trip: $('[data-trip]'),
  tripWhere: $('[data-trip-where]'),
  tripDetail: $('[data-trip-detail]'),
  viewOptions: [...document.querySelectorAll('[data-view-option]')],
  filters: $('[data-filters]'),
  filtersDialog: $('[data-filters-dialog]'),
  filtersOpen: $('[data-filters-open]'),
  filtersClose: $('[data-filters-close]'),
  filtersDone: $('[data-filters-done]'),
  filterCount: $('[data-filter-count]'),
  priceUnit: $('[data-price-unit]'),
  priceMessage: $('[data-price-message]'),
  minPrice: $('#min-price'),
  maxPrice: $('#max-price'),
  whenStart: $('#when-start'),
  whenEnd: $('#when-end'),
  whenMessage: $('[data-when-message]'),
  radiusField: $('[data-radius-field]'),
  clearFilters: $('[data-clear-filters]'),
  summary: $('[data-summary]'),
  results: $('[data-results]'),
  state: $('[data-state]'),
  more: $('[data-more]'),
  moreButton: $('[data-more-button]'),
  progress: $('[data-progress]'),
  mapCanvas: $('[data-map]'),
  searchArea: $('[data-search-area]'),
  mapMore: $('[data-map-more]'),
  mapMoreButton: $('[data-map-more-button]'),
  mapProgress: $('[data-map-progress]'),
};
// "Show more" is in both views: it loads the next page into the list and onto the map.
const moreButtons = [dom.moreButton, dom.mapMoreButton];

const emptyFilters = () => ({
  parking_type: [], features: [], vehicle_type: '', booking_type: '',
  min_price: '', max_price: '', start: '', end: '', sort: 'distance',
});
const DEFAULT_WINDOW_HOURS = 2;

const state = {
  config: FALLBACK_CONFIG,
  mode: 'nearby', // 'nearby' (a point and a radius) or 'bbox' (the map area)
  point: null, // { latitude, longitude }
  placeLabel: '',
  fromLocation: false,
  radius: 1000,
  box: null,
  filters: emptyFilters(),
  items: [],
  total: 0,
  controller: null,
  pendingFit: null,
  view: 'list',
};

let map;
let cluster;
let originLayer;
const markers = new Map();
const cards = new Map();
let programmaticMove = false;
let autoPanning = false;

// ---------- URL <-> state ----------

function finiteNumber(value) {
  if (value === null || value.trim() === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function wholeRupees(value) {
  const number = finiteNumber(value);
  return number !== null && Number.isInteger(number) && number >= 0 && number <= MAX_PRICE_RUPEES
    ? number : '';
}

function defaultRadius() {
  const wanted = state.config.search.default_radius_m;
  return RADII.reduce((best, r) => (Math.abs(r - wanted) < Math.abs(best - wanted) ? r : best));
}

function readUrl() {
  const params = new URLSearchParams(window.location.search);
  const one = (name) => (ENUMS[name].includes(params.get(name)) ? params.get(name) : '');
  const many = (name) => [...new Set(params.getAll(name).filter((v) => ENUMS[name].includes(v)))];
  state.filters = {
    parking_type: many('parking_type'),
    features: many('features'),
    vehicle_type: one('vehicle_type'),
    booking_type: one('booking_type'),
    min_price: wholeRupees(params.get('min_price')),
    max_price: wholeRupees(params.get('max_price')),
    ...readWindowParams(params),
    sort: one('sort') || 'distance',
  };
  const radius = Number(params.get('radius_m'));
  state.radius = RADII.includes(radius) ? radius : defaultRadius();
  state.view = VIEWS.includes(params.get('view')) ? params.get('view') : 'list';
  const box = BOX_KEYS.map((key) => finiteNumber(params.get(key)));
  const lat = finiteNumber(params.get('lat'));
  const lng = finiteNumber(params.get('lng'));
  if (box.every((value) => value !== null)) {
    state.mode = 'bbox';
    state.box = Object.fromEntries(BOX_KEYS.map((key, i) => [key, box[i]]));
  } else if (lat !== null && lng !== null) {
    state.point = { latitude: lat, longitude: lng };
    state.placeLabel = (params.get('place') || '').trim().slice(0, 100);
  }
  return (params.get('q') || '').trim().slice(0, 100);
}

// A window from the URL is kept only if it is complete, ordered and not yet started.
function readWindowParams(params) {
  const start = fromLocalValue(params.get('start'));
  const end = fromLocalValue(params.get('end'));
  if (!start || !end || end <= start || start < new Date()) return { start: '', end: '' };
  return { start: toLocalValue(start), end: toLocalValue(end) };
}

function writeUrl() {
  const params = new URLSearchParams();
  if (state.mode === 'bbox') {
    for (const key of BOX_KEYS) params.set(key, state.box[key].toFixed(5));
  } else if (state.point && !state.fromLocation) {
    params.set('lat', state.point.latitude.toFixed(5));
    params.set('lng', state.point.longitude.toFixed(5));
    if (state.placeLabel) params.set('place', state.placeLabel);
  }
  if (state.mode === 'nearby' && state.radius !== defaultRadius()) params.set('radius_m', state.radius);
  const f = state.filters;
  for (const value of f.parking_type) params.append('parking_type', value);
  for (const value of f.features) params.append('features', value);
  for (const name of ['vehicle_type', 'booking_type', 'min_price', 'max_price', 'start', 'end']) {
    if (f[name] !== '') params.set(name, f[name]);
  }
  if (f.sort !== 'distance') params.set('sort', f.sort);
  if (state.view !== 'list') params.set('view', state.view);
  const query = params.toString();
  window.history.replaceState(null, '', query ? `?${query}` : window.location.pathname);
}

// ---------- Filters ----------

// One type is chosen in the panel; an older link may carry several (still searched as sent).
function typeChoice() {
  const types = state.filters.parking_type;
  return types.length <= 1 ? (types[0] || '') : null;
}

function syncForm() {
  const f = state.filters;
  for (const input of dom.filters.querySelectorAll('input[type="checkbox"]')) {
    input.checked = f[input.name].includes(input.value);
  }
  const type = typeChoice();
  for (const input of dom.typeOptions.querySelectorAll('input')) input.checked = input.value === type;
  dom.filters.elements.vehicle_type.value = f.vehicle_type;
  dom.filters.elements.booking_type.value = f.booking_type;
  dom.filters.elements.sort.value = f.sort;
  dom.filters.elements.radius_m.value = String(state.radius);
  dom.minPrice.value = f.min_price;
  dom.maxPrice.value = f.max_price;
  dom.whenStart.value = f.start;
  dom.whenEnd.value = f.end;
  showWindowProblem('');
  dom.priceMessage.textContent = '';
  dom.minPrice.setAttribute('aria-invalid', 'false');
  dom.maxPrice.setAttribute('aria-invalid', 'false');
  updateFilterChrome();
}

// The filters in the Filters sheet (type and time are in the panel).
function sheetFilterCount() {
  const f = state.filters;
  return f.features.length + (f.vehicle_type ? 1 : 0) + (f.booking_type ? 1 : 0)
    + (f.min_price !== '' || f.max_price !== '' ? 1 : 0)
    + (state.mode === 'nearby' && state.radius !== defaultRadius() ? 1 : 0);
}

function activeFilterCount() {
  const f = state.filters;
  return f.parking_type.length + (f.start ? 1 : 0) + sheetFilterCount();
}

function updateFilterChrome() {
  const count = sheetFilterCount();
  dom.filterCount.textContent = count ? `(${count})` : '';
  dom.filtersOpen.setAttribute('aria-label', count ? `Filters, ${plural(count, 'filter')} on` : 'Filters');
  dom.priceUnit.textContent = UNITS[state.filters.booking_type] || UNITS.HOURLY;
  dom.radiusField.hidden = state.mode !== 'nearby';
  updateTrip();
}

// The phone's one-line summary of the search ("Andheri East" / "Covered · Mon, 14 Dec ...").
function whereText() {
  if (state.mode === 'bbox') return 'This map area';
  if (state.fromLocation) return 'Near you';
  return state.placeLabel || 'Where?';
}

function updateTrip() {
  const f = state.filters;
  const types = f.parking_type.map((type) => TYPE_LABELS[type]).join(', ') || 'Any type';
  const when = f.start ? formatPeriod(fromLocalValue(f.start), fromLocalValue(f.end)) : 'Any time';
  dom.tripWhere.textContent = whereText();
  dom.tripDetail.textContent = `${types} · ${when}`;
}

// Returns false (and explains) when the prices cannot be searched.
function readPrices() {
  const min = dom.minPrice.value === '' ? '' : wholeRupees(dom.minPrice.value);
  const max = dom.maxPrice.value === '' ? '' : wholeRupees(dom.maxPrice.value);
  let problem = '';
  if ((dom.minPrice.value !== '' && min === '') || (dom.maxPrice.value !== '' && max === '')
      || !dom.minPrice.validity.valid || !dom.maxPrice.validity.valid) {
    problem = 'Enter whole rupees between ₹0 and ₹1,00,000.';
  } else if (min !== '' && max !== '' && min > max) {
    problem = 'The lowest price is higher than the highest price.';
  }
  dom.priceMessage.textContent = problem;
  dom.minPrice.setAttribute('aria-invalid', String(Boolean(problem)));
  dom.maxPrice.setAttribute('aria-invalid', String(Boolean(problem)));
  if (problem) return false;
  state.filters.min_price = min;
  state.filters.max_price = max;
  return true;
}

function showWindowProblem(problem) {
  dom.whenMessage.textContent = problem;
  dom.whenStart.setAttribute('aria-invalid', String(Boolean(problem)));
  dom.whenEnd.setAttribute('aria-invalid', String(Boolean(problem)));
}

// Returns false (and explains) when the time window cannot be searched. Choosing a start
// with no end (or an end before it) fills in an end two hours later.
function readWindow(changed) {
  let start = fromLocalValue(dom.whenStart.value);
  let end = fromLocalValue(dom.whenEnd.value);
  if (changed === dom.whenStart && start && (!end || end <= start)) {
    end = addHours(start, DEFAULT_WINDOW_HOURS);
    dom.whenEnd.value = toLocalValue(end);
  }
  const startEmpty = dom.whenStart.value === '';
  const endEmpty = dom.whenEnd.value === '';
  let problem = '';
  if (startEmpty && endEmpty) {
    start = null;
    end = null;
  } else if (!start || !end) {
    problem = 'Choose both when you arrive and when you leave.';
  } else if (end <= start) {
    problem = 'The end must be later than the start.';
  } else if (start < new Date(Date.now() - 60_000)) {
    problem = 'The start is in the past. Choose a time from now on.';
  }
  showWindowProblem(problem);
  if (problem) return false;
  state.filters.start = start ? toLocalValue(start) : '';
  state.filters.end = end ? toLocalValue(end) : '';
  return true;
}

function readFilters(changed = null) {
  const form = dom.filters.elements;
  const checked = (name) => [...dom.filters.querySelectorAll(`input[name="${name}"]:checked`)]
    .map((input) => input.value);
  const type = dom.typeOptions.querySelector('input:checked');
  Object.assign(state.filters, {
    // No option checked: an older link's several types, kept until one is picked.
    parking_type: type ? (type.value ? [type.value] : []) : state.filters.parking_type,
    features: checked('features'),
    vehicle_type: form.vehicle_type.value,
    booking_type: form.booking_type.value,
    sort: form.sort.value,
  });
  state.radius = Number(form.radius_m.value);
  const pricesOk = readPrices();
  const windowOk = readWindow(changed);
  updateFilterChrome();
  return pricesOk && windowOk;
}

function onFiltersChanged(changed = null) {
  if (readFilters(changed)) runSearch();
}

let priceTimer;
dom.filters.addEventListener('change', (event) => {
  if (event.target === dom.minPrice || event.target === dom.maxPrice) return; // see 'input'
  onFiltersChanged(event.target);
});
dom.filters.addEventListener('input', (event) => {
  if (event.target !== dom.minPrice && event.target !== dom.maxPrice) return;
  window.clearTimeout(priceTimer);
  priceTimer = window.setTimeout(onFiltersChanged, 500);
});
dom.filters.addEventListener('submit', (event) => event.preventDefault());
// The panel's type and time apply as they change, like the filters.
dom.finder.addEventListener('change', (event) => {
  if (event.target === dom.placeInput) return; // a place applies on choosing or Find parking
  onFiltersChanged(event.target);
});
dom.clearFilters.addEventListener('click', () => clearFilters({ keepTrip: true }));

// Everything, or (from the Filters sheet) all but the panel's type and time.
function clearFilters({ keepTrip = false } = {}) {
  const { parking_type: types, start, end } = state.filters;
  state.filters = keepTrip ? { ...emptyFilters(), parking_type: types, start, end } : emptyFilters();
  if (!keepTrip || state.mode === 'nearby') state.radius = defaultRadius();
  syncForm();
  runSearch();
}

// ---------- Filters sheet ----------

dom.filtersOpen.addEventListener('click', () => dom.filtersDialog.showModal());
for (const button of [dom.filtersClose, dom.filtersDone]) {
  button.addEventListener('click', () => dom.filtersDialog.close());
}
// A click on the backdrop (outside the sheet's box) closes it too.
dom.filtersDialog.addEventListener('click', (event) => {
  if (event.target === dom.filtersDialog) dom.filtersDialog.close();
});
// Back to the Filters button, unless something else has taken the focus meanwhile.
dom.filtersDialog.addEventListener('close', () => {
  const focused = document.activeElement;
  if (!focused || focused === document.body || dom.filtersDialog.contains(focused)) {
    dom.filtersOpen.focus();
  }
});

// ---------- Search ----------

function apiParams(offset) {
  const f = state.filters;
  const params = {
    parking_type: f.parking_type,
    features: f.features,
    vehicle_type: f.vehicle_type,
    booking_type: f.booking_type,
    min_price_paise: f.min_price === '' ? '' : f.min_price * 100,
    max_price_paise: f.max_price === '' ? '' : f.max_price * 100,
    start: f.start ? fromLocalValue(f.start).toISOString() : '',
    end: f.end ? fromLocalValue(f.end).toISOString() : '',
    sort: f.sort,
    limit: PAGE_SIZE,
    offset,
  };
  if (state.mode === 'bbox') return Object.assign(params, state.box);
  return Object.assign(params, {
    lat: state.point.latitude.toFixed(6),
    lng: state.point.longitude.toFixed(6),
    radius_m: state.radius,
  });
}

async function runSearch({ append = false } = {}) {
  if (state.controller) state.controller.abort();
  const controller = new AbortController();
  state.controller = controller;
  const offset = append ? state.items.length : 0;
  writeUrl();
  showLoading(append);
  if (!append && state.mode === 'nearby') showOrigin();
  try {
    const page = await apiGet(
      state.mode === 'bbox' ? '/search/bbox' : '/search/nearby',
      apiParams(offset),
      { signal: controller.signal, searchSession: true },
    );
    if (controller !== state.controller) return;
    if (!append) state.items = [];
    state.items.push(...page.items);
    state.total = page.total;
    renderResults(page.items, append);
    renderMarkers(page.items, append);
  } catch (error) {
    if (error.name === 'AbortError' || controller !== state.controller) return;
    if (append) {
      dom.progress.textContent = error.message; // keep what is loaded; "Show more" retries
      dom.mapProgress.textContent = error.message;
      return;
    }
    showError(error, () => runSearch());
  } finally {
    if (controller === state.controller) {
      dom.results.setAttribute('aria-busy', 'false');
      for (const button of moreButtons) {
        button.removeAttribute('aria-disabled');
        button.textContent = 'Show more';
      }
    }
  }
}

function summaryText() {
  const kind = state.filters.start ? 'free space' : 'space';
  const spaces = state.total === 0 ? `No ${kind}s` : plural(state.total, kind);
  if (state.mode === 'bbox') return `${spaces} in this map area`;
  const where = state.fromLocation ? ' of you' : state.placeLabel ? ` of ${state.placeLabel}` : '';
  return `${spaces} within ${formatDistance(state.radius)}${where}`;
}

// ---------- Rendering: list ----------

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// The listing's booking panel starts from the searched window, booking type and vehicle.
function listingUrl(id) {
  const params = new URLSearchParams({ id });
  for (const name of ['start', 'end', 'booking_type', 'vehicle_type']) {
    if (state.filters[name]) params.set(name, state.filters[name]);
  }
  return `listing.html?${params}`;
}

function rateParts(item) {
  const rate = displayRate(item, state.filters.booking_type);
  return rate ? { price: formatPaise(rate.paise), unit: rate.unit, type: rate.type } : null;
}

// Pins show the bare price for the usual unit (per hour unless a booking type is chosen),
// and name the unit otherwise, e.g. a daily-only space among hourly ones.
const PIN_UNITS = { hour: '/hr', day: '/day', month: '/mo' };
function pinLabel(rate) {
  if (!rate) return 'View';
  const usual = state.filters.booking_type || 'HOURLY';
  return rate.type === usual ? rate.price : `${rate.price}${PIN_UNITS[rate.unit]}`;
}

// "Covered" only repeats the type on covered and underground spaces.
function shownFeatures(item) {
  return item.parking_type === 'OPEN'
    ? item.features : item.features.filter((feature) => feature !== 'COVERED');
}

function resultCard(item) {
  const li = element('li', 'results__item');
  const article = element('article', 'result');
  article.dataset.id = item.id;

  const media = element('div', 'result__media');
  if (item.photo_url) {
    const img = element('img');
    Object.assign(img, { src: item.photo_url, alt: '', loading: 'lazy', decoding: 'async', width: 240, height: 180 });
    media.append(img);
  } else {
    media.append(spaceArt(item.parking_type));
  }

  const body = element('div', 'result__body');
  const title = element('h2', 'result__title');
  const link = element('a', 'result__link', item.title);
  link.href = listingUrl(item.id);
  title.append(link);

  const meta = element('p', 'result__meta',
    `${TYPE_LABELS[item.parking_type]} · ${formatDistance(item.distance_m)} away`);

  const price = element('p', 'result__price');
  const rate = rateParts(item);
  if (rate) price.append(element('strong', '', rate.price), ` / ${rate.unit}`);

  body.append(title, meta, price);

  const features = shownFeatures(item);
  if (features.length) {
    const tags = element('ul', 'tags');
    tags.setAttribute('role', 'list');
    tags.setAttribute('aria-label', 'Features');
    for (const feature of features.slice(0, SHOWN_FEATURES)) {
      tags.append(element('li', 'tag', FEATURE_LABELS[feature] || feature));
    }
    const hidden = features.length - SHOWN_FEATURES;
    if (hidden > 0) tags.append(element('li', 'tag tag--more', `+${hidden} more`));
    body.append(tags);
  }

  if (item.rating_count > 0) {
    const rating = element('p', 'result__rating');
    const visible = element('span', '', `★ ${item.rating_avg.toFixed(1)} (${item.rating_count})`);
    visible.setAttribute('aria-hidden', 'true');
    rating.append(visible, element('span', 'visually-hidden',
      `Rated ${item.rating_avg.toFixed(1)} out of 5 from ${plural(item.rating_count, 'review')}`));
    body.append(rating);
  }

  article.append(media, body);
  li.append(article);

  article.addEventListener('mouseenter', () => setActive(item.id, true));
  article.addEventListener('mouseleave', () => setActive(item.id, false));
  article.addEventListener('focusin', () => setActive(item.id, true));
  article.addEventListener('focusout', () => setActive(item.id, false));
  cards.set(item.id, article);
  return li;
}

function skeletonCard() {
  const li = element('li', 'results__item');
  li.setAttribute('aria-hidden', 'true');
  const article = element('div', 'result result--skeleton');
  article.append(element('div', 'result__media'), element('div', 'result__body'));
  li.append(article);
  return li;
}

function showLoading(append) {
  dom.results.setAttribute('aria-busy', 'true');
  if (append) {
    for (const button of moreButtons) {
      button.setAttribute('aria-disabled', 'true');
      button.textContent = 'Loading…';
    }
    return;
  }
  dom.summary.textContent = 'Finding parking…';
  dom.state.hidden = true;
  dom.more.hidden = true;
  dom.mapMore.hidden = true;
  cards.clear();
  dom.results.replaceChildren(...Array.from({ length: 4 }, skeletonCard));
}

function renderResults(fresh, append) {
  if (!append) dom.results.replaceChildren();
  const newCards = fresh.map(resultCard);
  dom.results.append(...newCards);
  dom.summary.textContent = summaryText();
  dom.state.hidden = true;
  if (state.total === 0) showEmpty();
  const remaining = state.total - state.items.length;
  dom.more.hidden = remaining <= 0 || fresh.length === 0;
  dom.mapMore.hidden = dom.more.hidden;
  dom.progress.textContent = `Showing ${state.items.length.toLocaleString('en-IN')} of ${state.total.toLocaleString('en-IN')}`;
  dom.mapProgress.textContent = `${state.items.length.toLocaleString('en-IN')} of ${state.total.toLocaleString('en-IN')} on the map`;
  if (append && newCards.length && state.view === 'list') newCards[0].querySelector('a').focus();
}

function stateButton(label, onClick, secondary = true) {
  const button = element('button', secondary ? 'button button--secondary' : 'button', label);
  button.type = 'button';
  button.addEventListener('click', onClick);
  return button;
}

function showEmpty() {
  const actions = element('div', 'results__actions');
  if (activeFilterCount()) actions.append(stateButton('Clear filters', () => clearFilters()));
  const wider = RADII.find((r) => r > state.radius);
  if (state.mode === 'nearby' && wider) {
    actions.append(stateButton(`Search within ${formatDistance(wider)}`, () => {
      state.radius = wider;
      syncForm();
      runSearch();
    }));
  }
  const hint = state.mode === 'bbox'
    ? 'Try fewer filters, or move the map and search again.'
    : 'Try fewer filters, a wider distance or another place.';
  const when = state.filters.start ? ' Spaces already booked for your times are not shown.' : '';
  dom.state.replaceChildren(
    element('p', 'results__state-title', 'No spaces match here.'),
    element('p', '', hint + when),
    actions,
  );
  dom.state.hidden = false;
}

function showError(error, retry) {
  dom.summary.textContent = 'Search did not work';
  cards.clear();
  dom.results.replaceChildren();
  cluster.clearLayers();
  markers.clear();
  dom.more.hidden = true;
  dom.mapMore.hidden = true;
  const actions = element('div', 'results__actions');
  actions.append(stateButton('Try again', retry, false));
  dom.state.replaceChildren(element('p', 'results__state-title', error.message), actions);
  dom.state.hidden = false;
}

for (const button of moreButtons) {
  button.addEventListener('click', () => {
    if (button.getAttribute('aria-disabled') === 'true') return;
    runSearch({ append: true });
  });
}

// ---------- Rendering: map ----------

function popupContent(item) {
  const box = element('div', 'pin-popup');
  box.append(element('p', 'pin-popup__title', item.title));
  const rate = rateParts(item);
  const detail = `${rate ? `${rate.price} / ${rate.unit} · ` : ''}${formatDistance(item.distance_m)} away`;
  box.append(element('p', 'pin-popup__meta', detail));
  const link = element('a', 'pin-popup__link', 'View space');
  link.href = listingUrl(item.id);
  box.append(link);
  return box;
}

function renderMarkers(fresh, append) {
  if (!append) {
    cluster.clearLayers();
    markers.clear();
  }
  const layers = fresh.map((item) => {
    const rate = rateParts(item);
    const marker = L.marker([item.latitude, item.longitude], {
      icon: pricePin(pinLabel(rate)),
      title: rate ? `${item.title}, ${rate.price} per ${rate.unit}` : item.title,
      riseOnHover: true,
    });
    marker.bindPopup(() => popupContent(item), { autoPanPadding: [24, 24], maxWidth: 260 });
    marker.on('mouseover', () => setActive(item.id, true));
    marker.on('mouseout', () => setActive(item.id, false));
    marker.on('click', () => revealCard(item.id));
    markers.set(item.id, marker);
    return marker;
  });
  cluster.addLayers(layers);
}

// List <-> pin: hovering or focusing a card highlights its pin (or the cluster holding it).
function setActive(id, on) {
  const card = cards.get(id);
  if (card) card.classList.toggle('is-active', on);
  const marker = markers.get(id);
  if (!marker || !map.hasLayer(cluster)) return;
  const shown = cluster.getVisibleParent(marker);
  const icon = shown && shown.getElement();
  if (icon) icon.classList.toggle('is-active', on);
  if (shown === marker) marker.setZIndexOffset(on ? 1000 : 0);
}

function revealCard(id) {
  const card = cards.get(id);
  if (!card || state.view !== 'list') return; // the list is not on screen
  card.scrollIntoView({ block: 'nearest', behavior: reducedMotion.matches ? 'auto' : 'smooth' });
  card.classList.add('is-flash');
  window.setTimeout(() => card.classList.remove('is-flash'), 1200);
}

function showOrigin() {
  originLayer.clearLayers();
  const { latitude, longitude } = state.point;
  L.circle([latitude, longitude], {
    radius: state.radius, interactive: false,
    color: '#0b5cad', weight: 1.5, opacity: 0.55, fillColor: '#0b5cad', fillOpacity: 0.04,
  }).addTo(originLayer);
  L.marker([latitude, longitude], {
    icon: placePin(), interactive: false, keyboard: false, zIndexOffset: -1000,
  }).addTo(originLayer);
  moveMap(circleBounds(latitude, longitude, state.radius));
}

// Moves made by the page must not offer "Search this area".
function quietly(move) {
  programmaticMove = true;
  try {
    move();
  } finally {
    programmaticMove = false;
  }
}

function moveMap(bounds) {
  if (dom.mapCanvas.clientWidth === 0) {
    state.pendingFit = bounds; // the map is hidden (phone list view): fit when it is shown
    return;
  }
  state.pendingFit = null;
  quietly(() => map.fitBounds(bounds, { animate: false, padding: [12, 12] }));
  dom.searchArea.hidden = true;
}

function updateAreaButton() {
  const bounds = map.getBounds();
  const limit = state.config.search.max_bbox_degrees;
  const tooBig = bounds.getNorth() - bounds.getSouth() > limit
    || bounds.getEast() - bounds.getWest() > limit;
  dom.searchArea.textContent = tooBig ? 'Zoom in to search this area' : 'Search this area';
  dom.searchArea.setAttribute('aria-disabled', String(tooBig));
  dom.searchArea.hidden = false;
}

function searchArea() {
  if (dom.searchArea.getAttribute('aria-disabled') === 'true') return;
  const bounds = map.getBounds();
  const clamp = (value, limit) => Math.max(-limit, Math.min(limit, value));
  state.mode = 'bbox';
  state.box = {
    min_lat: clamp(bounds.getSouth(), 90),
    min_lng: clamp(bounds.getWest(), 180),
    max_lat: clamp(bounds.getNorth(), 90),
    max_lng: clamp(bounds.getEast(), 180),
  };
  state.placeLabel = '';
  originLayer.clearLayers();
  dom.searchArea.hidden = true;
  updateFilterChrome();
  runSearch();
}

// ---------- Place search and location ----------

function setPlaceMessage(text, isError = false) {
  dom.placeMessage.textContent = text;
  dom.placeMessage.classList.toggle('field__message--error', isError);
}

function searchNear(point, { label = '', fromLocation = false } = {}) {
  state.mode = 'nearby';
  state.point = point;
  state.placeLabel = label;
  state.fromLocation = fromLocation;
  updateFilterChrome();
  runSearch();
}

function choosePlace(place) {
  dom.placeChoices.hidden = true;
  dom.placeInput.value = place.name;
  setPlaceMessage(`Showing parking near ${place.label}`);
  searchNear({ latitude: place.latitude, longitude: place.longitude }, { label: place.name });
}

function showChoices(places) {
  dom.placeList.replaceChildren(...places.map((place) => {
    const li = element('li');
    const button = element('button', 'place-choices__button', place.label);
    button.type = 'button';
    button.addEventListener('click', () => choosePlace(place));
    li.append(button);
    return li;
  }));
  dom.placeChoices.hidden = places.length === 0;
}

// Resolves true when a place was found and searched.
async function lookUpPlace(query) {
  dom.placeChoices.hidden = true;
  if (!state.config.place_search_enabled) {
    setPlaceMessage('Place search is switched off here. Move the map and press “Search this area”, or use your location.', true);
    return false;
  }
  setPlaceMessage('Looking up the place…');
  try {
    const centre = map.getCenter();
    const page = await apiGet('/search/places', {
      q: query, lat: centre.lat.toFixed(4), lng: centre.lng.toFixed(4),
    });
    if (page.items.length === 0) {
      setPlaceMessage(`We could not find “${query}”. Try an area, a landmark or a 6-digit pincode.`, true);
      return false;
    }
    choosePlace(page.items[0]);
    showChoices(page.items.slice(1));
    return true;
  } catch (error) {
    setPlaceMessage(error.status === 503
      ? 'Place search is not available right now. Move the map and press “Search this area”, or use your location.'
      : error.message, true);
    return false;
  }
}

// ---------- Where? suggestions: areas with parking (D90), then "Search for ..." ----------

const suggest = { items: [], active: -1, timer: 0, controller: null };

function typedQuery() {
  return dom.placeInput.value.trim().replace(/\s+/g, ' ');
}

function closeSuggestions() {
  window.clearTimeout(suggest.timer);
  if (suggest.controller) suggest.controller.abort();
  suggest.controller = null;
  suggest.items = [];
  suggest.active = -1;
  dom.suggestions.hidden = true;
  dom.suggestions.replaceChildren();
  dom.placeInput.setAttribute('aria-expanded', 'false');
  dom.placeInput.removeAttribute('aria-activedescendant');
}

function suggestionOption(entry, index) {
  const option = element('li', `suggestion suggestion--${entry.kind}`);
  option.id = `place-suggestion-${index}`;
  option.setAttribute('role', 'option');
  option.setAttribute('aria-selected', 'false');
  if (entry.kind === 'area') {
    option.append(
      element('span', 'suggestion__name', entry.place.label),
      element('span', 'suggestion__detail', `${plural(entry.place.spaces, 'space')} on ParkEase`),
    );
  } else {
    option.append(
      element('span', 'suggestion__name', `Search for “${entry.query}”`),
      element('span', 'suggestion__detail', 'Any area, landmark or pincode'),
    );
  }
  option.addEventListener('mousedown', (event) => event.preventDefault()); // keep the focus
  option.addEventListener('click', () => pickSuggestion(index));
  return option;
}

function showSuggestions(places, query) {
  suggest.items = places.map((place) => ({ kind: 'area', place }));
  if (state.config.place_search_enabled) suggest.items.push({ kind: 'lookup', query });
  suggest.active = -1;
  dom.suggestions.replaceChildren(...suggest.items.map(suggestionOption));
  const open = suggest.items.length > 0 && document.activeElement === dom.placeInput;
  dom.suggestions.hidden = !open;
  dom.placeInput.setAttribute('aria-expanded', String(open));
  dom.placeInput.removeAttribute('aria-activedescendant');
}

async function loadSuggestions(query) {
  if (suggest.controller) suggest.controller.abort();
  const controller = new AbortController();
  suggest.controller = controller;
  try {
    const page = await apiGet('/search/areas', { q: query }, { signal: controller.signal });
    if (controller !== suggest.controller || typedQuery() !== query) return;
    showSuggestions(page.items, query);
  } catch (error) {
    if (error.name === 'AbortError' || controller !== suggest.controller) return;
    showSuggestions([], query); // suggestions failed: still offer the place lookup
  }
}

function highlight(index) {
  suggest.active = index;
  [...dom.suggestions.children].forEach((option, i) => {
    option.setAttribute('aria-selected', String(i === index));
  });
  const option = dom.suggestions.children[index];
  if (option) {
    dom.placeInput.setAttribute('aria-activedescendant', option.id);
    option.scrollIntoView({ block: 'nearest' });
  } else {
    dom.placeInput.removeAttribute('aria-activedescendant');
  }
}

function pickSuggestion(index) {
  const entry = suggest.items[index];
  closeSuggestions();
  if (!entry) return;
  if (entry.kind === 'area') {
    choosePlace(entry.place);
    finishFind();
  } else {
    findParking();
  }
}

dom.placeInput.addEventListener('input', () => {
  window.clearTimeout(suggest.timer);
  setPlaceMessage('');
  const query = typedQuery();
  if (query.length < 2) {
    closeSuggestions();
    return;
  }
  suggest.timer = window.setTimeout(() => loadSuggestions(query), SUGGEST_DELAY_MS);
});

dom.placeInput.addEventListener('keydown', (event) => {
  const count = suggest.items.length;
  if (dom.suggestions.hidden || count === 0) return;
  if (event.key === 'ArrowDown') {
    event.preventDefault();
    highlight((suggest.active + 1) % count);
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    highlight(suggest.active <= 0 ? count - 1 : suggest.active - 1);
  } else if (event.key === 'Escape') {
    event.preventDefault();
    event.stopPropagation(); // closes the list, not the phone's search panel
    closeSuggestions();
  } else if (event.key === 'Enter' && suggest.active >= 0) {
    event.preventDefault();
    pickSuggestion(suggest.active);
  }
});

dom.placeInput.addEventListener('blur', closeSuggestions);

// ---------- Find parking ----------

// An area with parking named exactly as typed, else null.
async function exactArea(query) {
  try {
    const page = await apiGet('/search/areas', { q: query });
    const wanted = query.toLowerCase();
    return page.items.find((place) => place.name.toLowerCase() === wanted
      || place.label.toLowerCase() === wanted) || null;
  } catch {
    return null; // fall back to the place lookup
  }
}

// Applies the panel: a typed place is found (an area with parking, else the place lookup);
// the type and time have applied already, but are checked again here.
async function findParking() {
  closeSuggestions();
  if (!readFilters()) {
    dom.finder.querySelector('[aria-invalid="true"]')?.focus();
    return;
  }
  const query = typedQuery();
  const current = state.mode === 'nearby' && !state.fromLocation ? state.placeLabel : '';
  if (query === '' || query === current) {
    runSearch();
    finishFind();
    return;
  }
  if (query.length < 2) {
    setPlaceMessage('Type at least 2 characters.', true);
    dom.placeInput.focus();
    return;
  }
  const area = await exactArea(query);
  if (area) choosePlace(area);
  else if (!(await lookUpPlace(query))) return;
  finishFind();
}

dom.finder.addEventListener('submit', (event) => {
  event.preventDefault();
  findParking();
});

// ---------- Phones: the search panel opens over the results ----------

function setFinder(open, { focus = true } = {}) {
  document.body.dataset.finder = open ? 'open' : 'closed';
  dom.trip.setAttribute('aria-expanded', String(open));
  if (!focus || !compact.matches) return;
  if (open) document.getElementById('finder-title').focus();
  else dom.trip.focus();
}

// After a search from the panel: phones go back to the results, which are read out.
function finishFind() {
  if (!compact.matches) return;
  setFinder(false, { focus: false });
  dom.summary.focus();
}

dom.trip.addEventListener('click', () => setFinder(true));
dom.finderClose.addEventListener('click', () => setFinder(false));
document.getElementById('finder').addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && compact.matches && document.body.dataset.finder === 'open') {
    setFinder(false);
  }
});

dom.locate.addEventListener('click', () => {
  if (!('geolocation' in navigator)) {
    setPlaceMessage('This browser cannot share your location. Search for a place instead.', true);
    return;
  }
  setPlaceMessage('Finding your location…');
  navigator.geolocation.getCurrentPosition(
    (position) => {
      setPlaceMessage('Showing parking near you.');
      dom.placeChoices.hidden = true;
      const { latitude, longitude } = position.coords;
      searchNear({ latitude, longitude }, { fromLocation: true });
    },
    (error) => {
      setPlaceMessage(error.code === error.PERMISSION_DENIED
        ? 'Location access is off. Allow it in your browser settings, or search for a place.'
        : 'We could not find your location. Search for a place instead.', true);
    },
    { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 },
  );
});

// ---------- List or map ----------
// Both views show the same search, so switching keeps the filters and loads nothing.

function setView(view) {
  state.view = view;
  document.body.dataset.view = view;
  for (const option of dom.viewOptions) {
    option.setAttribute('aria-pressed', String(option.dataset.viewOption === view));
  }
}

for (const option of dom.viewOptions) {
  option.addEventListener('click', () => {
    setView(option.dataset.viewOption);
    writeUrl();
  });
}

// ---------- Start ----------

function initMap() {
  const { center_latitude: latitude, center_longitude: longitude, zoom } = state.config.map;
  map = createMap(dom.mapCanvas, { latitude, longitude, zoom });
  originLayer = L.layerGroup().addTo(map);
  cluster = clusterGroup().addTo(map);
  map.on('autopanstart', () => { autoPanning = true; });
  map.on('moveend', () => {
    if (programmaticMove) return;
    if (autoPanning) {
      autoPanning = false; // a popup made room for itself: not a new area
      return;
    }
    updateAreaButton();
  });
  dom.searchArea.addEventListener('click', searchArea);
  new ResizeObserver(() => {
    if (dom.mapCanvas.clientWidth === 0) return;
    quietly(() => map.invalidateSize({ pan: false }));
    if (state.pendingFit) moveMap(state.pendingFit);
  }).observe(dom.mapCanvas);
}

async function start() {
  try {
    state.config = await apiGet('/config/public');
  } catch {
    state.config = FALLBACK_CONFIG; // search itself will report the problem
  }
  const query = readUrl();
  const now = toLocalValue(new Date());
  dom.whenStart.min = now;
  dom.whenEnd.min = now;
  syncForm();
  dom.placeInput.value = state.placeLabel || query;
  setView(state.view);
  // Phones start on the search panel unless the address already holds a search.
  setFinder(!(state.point || state.mode === 'bbox' || query), { focus: false });
  initMap();
  if (state.mode === 'bbox') {
    const { min_lat, min_lng, max_lat, max_lng } = state.box;
    quietly(() => map.fitBounds([[min_lat, min_lng], [max_lat, max_lng]], { animate: false }));
    runSearch();
    return;
  }
  if (!state.point && query && await lookUpPlace(query)) return;
  if (!state.point) {
    state.point = { latitude: state.config.map.center_latitude, longitude: state.config.map.center_longitude };
  }
  runSearch();
}

start();
