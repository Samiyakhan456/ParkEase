// host/listing-edit.html (spec 15.4, LIST-F1..F3, LIST-F9, LIST-R3/R4): add a listing or change
// one. A map pin picker (search the address through /search/places, drag the pin, click the
// map, or type the coordinates), the type, vehicles, features, spaces and prices, the photos,
// and switching the listing on or off (with the choice to cancel bookings not started yet).
// Changes to what drivers rely on to find and trust a place go back to our team first
// (DECISIONS D19): the page says so before saving them.
import { ApiError, apiAuthed, apiGet } from '../api.js';
import { formMessages, setBusy, showFieldErrors } from '../account-form.js';
import { initHostPage, listingStatus, loadFailed, loadHost, notAHost } from '../host.js';
import { createMap, placePin } from '../map.js';
import { confirmAction, element, link, pageState, statusChip, toast } from '../ui.js';

initHostPage('listings');

const DEFAULT_CENTRE = { latitude: 19.076, longitude: 72.8777, zoom: 11 }; // Mumbai
const PHOTO_MAX_BYTES = 5 * 1024 * 1024;
const PHOTO_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp']);
const MAX_PHOTOS = 8;
const PRICE_FIELDS = ['price_hourly_paise', 'price_daily_paise', 'price_monthly_paise'];
// Edits to these send an approved listing back to our team (listing service, D19).
const REVIEWED = new Set(['title', 'description', 'latitude', 'longitude', 'formatted_address']);

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  problemSlot: $('[data-problem-slot]'),
  content: $('[data-content]'),
  title: $('[data-title]'),
  lead: $('[data-lead]'),
  stateSection: $('[data-state-section]'),
  stateChip: $('[data-state-chip]'),
  stateNote: $('[data-state-note]'),
  stateActions: $('[data-state-actions]'),
  form: $('[data-form]'),
  titleInput: $('[data-title-input]'),
  description: $('[data-description]'),
  place: $('[data-place]'),
  placeButton: $('[data-place-button]'),
  placeMessage: $('[data-place-message]'),
  placeResults: $('[data-place-results]'),
  map: $('[data-map]'),
  lat: $('[data-lat]'),
  lng: $('[data-lng]'),
  address: $('[data-address]'),
  capacity: $('[data-capacity]'),
  photosSection: $('[data-photos-section]'),
  photosTitle: $('#photos-title'),
  photos: $('[data-photos]'),
  photoForm: $('[data-photo-form]'),
  photoFile: $('[data-photo-file]'),
};

let listing = null; // null while adding a new one
let map;
let marker = null;

// ---------- the map pin ----------

function coordinates() {
  const lat = Number(dom.lat.value.trim());
  const lng = Number(dom.lng.value.trim());
  const valid = dom.lat.value.trim() !== '' && dom.lng.value.trim() !== ''
    && Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180;
  return valid ? { lat, lng } : null;
}

function placeMarker(lat, lng, { pan = true, fill = true } = {}) {
  const pinMessage = dom.form.querySelector('[data-message-for="latitude"]');
  if (pinMessage.textContent) {
    pinMessage.textContent = '';
    dom.lat.removeAttribute('aria-invalid');
  }
  if (fill) {
    dom.lat.value = lat.toFixed(6);
    dom.lng.value = lng.toFixed(6);
  }
  if (!marker) {
    marker = window.L.marker([lat, lng], {
      icon: placePin(), draggable: true, keyboard: false, title: 'Your space: drag to move',
    }).addTo(map);
    marker.on('dragend', () => {
      const point = marker.getLatLng();
      dom.lat.value = point.lat.toFixed(6);
      dom.lng.value = point.lng.toFixed(6);
    });
  } else {
    marker.setLatLng([lat, lng]);
  }
  if (pan) map.setView([lat, lng], Math.max(map.getZoom(), 17));
}

function setUpMap(start) {
  map = createMap(dom.map, start
    ? { latitude: start.latitude, longitude: start.longitude, zoom: 17 }
    : DEFAULT_CENTRE);
  if (start) placeMarker(start.latitude, start.longitude, { pan: false });
  map.on('click', (event) => placeMarker(event.latlng.lat, event.latlng.lng, { pan: false }));
  for (const input of [dom.lat, dom.lng]) {
    input.addEventListener('change', () => {
      const point = coordinates();
      if (point) placeMarker(point.lat, point.lng, { fill: false });
    });
  }
}

// ---------- address search (/search/places) ----------

function choosePlace(place) {
  placeMarker(place.latitude, place.longitude);
  dom.address.value = place.label.slice(0, 300);
  dom.placeResults.hidden = true;
  dom.placeMessage.textContent = `Pin moved to ${place.name}. Drag it onto the entrance if needed.`;
}

async function searchPlace() {
  const query = dom.place.value.trim();
  dom.placeResults.hidden = true;
  if (query.length < 2) {
    dom.placeMessage.textContent = 'Type at least 2 characters.';
    return;
  }
  dom.placeMessage.textContent = 'Looking up the address…';
  try {
    const centre = map.getCenter();
    const page = await apiGet('/search/places', { q: query, lat: centre.lat.toFixed(4), lng: centre.lng.toFixed(4) });
    if (!page.items.length) {
      dom.placeMessage.textContent = `We could not find “${query}”. Try the area or a 6-digit pincode, then place the pin on the map.`;
      return;
    }
    if (page.items.length === 1) {
      choosePlace(page.items[0]);
      return;
    }
    dom.placeMessage.textContent = `${page.items.length} places found. Choose one.`;
    dom.placeResults.replaceChildren(...page.items.map((place) => {
      const item = element('li');
      const button = element('button', 'place-results__button');
      button.type = 'button';
      button.append(element('strong', '', place.name), element('span', 'muted', place.label));
      button.addEventListener('click', () => {
        choosePlace(place);
        dom.place.focus();
      });
      item.append(button);
      return item;
    }));
    dom.placeResults.hidden = false;
  } catch (error) {
    dom.placeMessage.textContent = error.status === 503
      ? 'Address search is not available right now. Place the pin on the map instead.'
      : error.message;
  }
}

dom.placeButton.addEventListener('click', searchPlace);
dom.place.addEventListener('keydown', (event) => {
  if (event.key === 'Enter') {
    event.preventDefault(); // search, not save the listing
    searchPlace();
  }
});

// ---------- reading and filling the form ----------

const messages = formMessages(dom.form);
const checked = (name) => [...dom.form.querySelectorAll(`[name="${name}"]:checked`)].map((input) => input.value);

function paiseFrom(text) {
  const value = text.trim().replace(/,/g, '');
  if (!value) return null;
  if (!/^\d{1,6}(\.\d{1,2})?$/.test(value)) return NaN;
  return Math.round(Number(value) * 100);
}

function rupees(paise) {
  if (paise == null) return '';
  return paise % 100 ? (paise / 100).toFixed(2) : String(paise / 100);
}

// The form as an API body, and the problems found on the way.
function read() {
  const errors = [];
  const body = {
    title: dom.titleInput.value.trim(),
    description: dom.description.value.trim() || null,
    formatted_address: dom.address.value.trim() || null,
    parking_type: checked('parking_type')[0] || null,
    supported_vehicle_types: checked('vehicle'),
    features: checked('feature'),
    capacity: Number(dom.capacity.value),
  };
  if (body.title.length < 3) errors.push(['title', 'Give the listing a title of at least 3 characters.']);
  const point = coordinates();
  if (!point) {
    errors.push(['latitude', 'Put the pin on your space: search for the address or click the map.']);
  } else {
    body.latitude = Number(point.lat.toFixed(6));
    body.longitude = Number(point.lng.toFixed(6));
  }
  if (!body.parking_type) errors.push(['parking_type', 'Choose the type of space.']);
  if (!body.supported_vehicle_types.length) errors.push(['vehicle', 'Choose at least one kind of vehicle.']);
  if (!Number.isInteger(body.capacity) || body.capacity < 1 || body.capacity > 500) {
    errors.push(['capacity', 'Enter the number of spaces: 1 to 500.']);
  }
  let anyPrice = false;
  for (const field of PRICE_FIELDS) {
    const paise = paiseFrom(dom.form.elements[field].value);
    if (Number.isNaN(paise) || paise === 0 || paise > 10_000_000) {
      errors.push([field, 'Enter an amount in rupees, for example 60 or 60.50 (at most ₹1,00,000).']);
    } else {
      body[field] = paise;
      if (paise) anyPrice = true;
    }
  }
  if (!anyPrice && !errors.some(([name]) => name.startsWith('price_'))) {
    errors.push(['price_hourly_paise', 'Set at least one price: per hour, per day or per month.']);
  }
  return { body, errors };
}

function fill(current) {
  dom.titleInput.value = current.title;
  dom.description.value = current.description || '';
  dom.address.value = current.formatted_address || '';
  dom.capacity.value = String(current.capacity);
  for (const input of dom.form.querySelectorAll('[name="parking_type"]')) input.checked = input.value === current.parking_type;
  for (const input of dom.form.querySelectorAll('[name="vehicle"]')) input.checked = current.supported_vehicle_types.includes(input.value);
  for (const input of dom.form.querySelectorAll('[name="feature"]')) input.checked = current.features.includes(input.value);
  for (const field of PRICE_FIELDS) dom.form.elements[field].value = rupees(current[field]);
}

// Only what changed, for PATCH; null clears an optional field.
function changes(body) {
  const changed = {};
  for (const [name, value] of Object.entries(body)) {
    const before = listing[name];
    const same = Array.isArray(value)
      ? [...value].sort().join() === [...before].sort().join()
      : name === 'latitude' || name === 'longitude'
        ? Math.abs(value - before) < 0.0000005
        : (value ?? null) === (before ?? null);
    if (!same) changed[name] = value;
  }
  return changed;
}

// ---------- status: switch on or off (LIST-F9, LIST-R3/R4) ----------

function drawState() {
  const status = listingStatus(listing);
  dom.stateChip.replaceChildren(statusChip(status.chip, status.label));
  dom.stateNote.textContent = status.note;
  const actions = [];
  if (listing.is_active) {
    const off = element('button', 'button button--secondary', 'Switch off');
    off.type = 'button';
    off.addEventListener('click', switchOff);
    actions.push(off);
  } else if (listing.verification_status !== 'SUSPENDED') {
    const on = element('button', 'button', 'Switch on');
    on.type = 'button';
    on.addEventListener('click', () => switchOn(on));
    actions.push(on);
  }
  actions.push(link(`/host/availability.html?listing=${listing.id}`, 'Opening hours and blocked dates', 'button button--secondary'));
  if (listing.is_live) actions.push(link(`/listing.html?id=${listing.id}`, 'See it as drivers do', 'text-link'));
  dom.stateActions.replaceChildren(...actions);
  dom.stateSection.hidden = false;
}

async function switchOn(button) {
  setBusy(button, true, 'Switching on…');
  try {
    listing = await apiAuthed('POST', `/listings/${listing.id}/activate`);
    drawState();
    toast(listing.is_live ? 'Listing switched on: drivers can book it' : 'Listing switched on');
    dom.stateSection.querySelector('button')?.focus();
  } catch (error) {
    setBusy(button, false);
    toast(error.message, { tone: 'error', seconds: 10 });
  }
}

async function switchOff() {
  const choice = element('label', 'check-row');
  const box = element('input');
  box.type = 'checkbox';
  choice.append(box, element('span', '', 'Also cancel the bookings that have not started yet. Drivers get a full refund.'));
  const result = await confirmAction({
    title: 'Switch off this listing?',
    text: 'Drivers can no longer find or book it. Bookings already made are kept unless you cancel them below. You can switch it on again at any time.',
    content: [choice],
    confirmLabel: 'Switch off',
    cancelLabel: 'Keep it on',
    destructive: true,
    onConfirm: () => apiAuthed('POST', `/listings/${listing.id}/deactivate`, { body: { cancel_existing: box.checked } }),
  });
  if (!result) return;
  listing = result;
  drawState();
  toast(box.checked ? 'Listing switched off and its upcoming bookings cancelled' : 'Listing switched off');
  dom.stateSection.querySelector('button')?.focus();
}

// ---------- saving ----------

async function confirmReview(changed) {
  if (!listing || listing.verification_status !== 'VERIFIED') return true;
  const reviewed = Object.keys(changed).filter((name) => REVIEWED.has(name));
  if (!reviewed.length) return true;
  const answer = await confirmAction({
    title: 'Send the changes for approval?',
    text: 'Changes to the title, description, location or address are checked by our team. '
      + 'Until we approve them, drivers cannot find this listing; bookings already made are kept.',
    confirmLabel: 'Save and send',
    cancelLabel: 'Go back',
  });
  return Boolean(answer);
}

dom.form.addEventListener('submit', async (event) => {
  event.preventDefault();
  messages.clear();
  const { body, errors } = read();
  if (errors.length) {
    const inputs = errors.map(([name, text]) => messages.show(name, text)).filter(Boolean);
    inputs[0]?.focus();
    messages.problem(errors.length > 1 ? `${errors.length} things to fix before saving.` : '');
    return;
  }
  const button = dom.form.querySelector('[data-submit]');
  try {
    if (!listing) {
      setBusy(button, true, 'Saving…');
      listing = await apiAuthed('POST', '/listings', { body });
      window.history.replaceState(null, '', `/host/listing-edit.html?id=${listing.id}`);
      setBusy(button, false);
      showListing();
      toast('Listing saved. Add a photo or two; our team checks it next.');
      dom.photosTitle.focus();
      return;
    }
    const changed = changes(body);
    if (!Object.keys(changed).length) {
      toast('Nothing has changed');
      return;
    }
    if (!(await confirmReview(changed))) return;
    setBusy(button, true, 'Saving…');
    const wasLive = listing.is_live;
    listing = await apiAuthed('PATCH', `/listings/${listing.id}`, { body: changed });
    setBusy(button, false);
    showListing();
    toast(wasLive && !listing.is_live ? 'Changes saved and sent for approval' : 'Changes saved');
  } catch (error) {
    setBusy(button, false);
    if (error instanceof ApiError && error.status === 401) {
      window.location.reload();
      return;
    }
    const fields = { supported_vehicle_types: 'vehicle', features: 'feature' };
    if (!showFieldErrors(messages, error, fields)) messages.problem(error.message);
  }
});

// ---------- photos (LIST-F3) ----------

const photoMessages = formMessages(dom.photoForm);

function drawPhotos() {
  dom.photos.replaceChildren(...listing.images.map((image, index) => {
    const item = element('li', 'photo-grid__item');
    const img = element('img', 'photo-grid__image');
    img.src = image.url;
    img.alt = `Photo ${index + 1} of ${listing.title}`;
    img.loading = 'lazy';
    const remove = element('button', 'text-button text-button--danger', 'Remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', `Remove photo ${index + 1}`);
    remove.addEventListener('click', () => removePhoto(image, index));
    item.append(img, remove);
    return item;
  }));
  const full = listing.images.length >= MAX_PHOTOS;
  dom.photoForm.hidden = full;
  dom.photosSection.hidden = false;
}

async function removePhoto(image, index) {
  const done = await confirmAction({
    title: `Remove photo ${index + 1}?`,
    text: 'Drivers will no longer see it. This cannot be undone; you can upload it again.',
    confirmLabel: 'Remove photo',
    destructive: true,
    onConfirm: () => apiAuthed('DELETE', `/listings/${listing.id}/images/${image.id}`).then(() => true),
  });
  if (!done) return;
  listing = await apiAuthed('GET', `/listings/${listing.id}`);
  showListing();
  toast('Photo removed');
  dom.photosTitle.focus();
}

dom.photoForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  photoMessages.clear();
  const file = dom.photoFile.files[0];
  let problem = '';
  if (!file) problem = 'Choose a photo to upload.';
  else if (!PHOTO_TYPES.has(file.type)) problem = 'Upload a JPEG, PNG or WebP photo.';
  else if (file.size > PHOTO_MAX_BYTES) problem = 'This photo is larger than 5 MB. Upload a smaller one.';
  if (problem) {
    photoMessages.show('file', problem);
    dom.photoFile.focus();
    return;
  }
  const button = dom.photoForm.querySelector('[data-submit]');
  const body = new FormData();
  body.append('file', file);
  setBusy(button, true, 'Uploading…');
  try {
    await apiAuthed('POST', `/listings/${listing.id}/images`, { body });
    listing = await apiAuthed('GET', `/listings/${listing.id}`);
    dom.photoForm.reset();
    showListing();
    toast(listing.verification_status === 'PENDING' ? 'Photo uploaded; our team checks it' : 'Photo uploaded');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      window.location.reload();
      return;
    }
    photoMessages.show('file', error.message);
    dom.photoFile.focus();
  } finally {
    setBusy(button, false);
  }
});

// ---------- start ----------

function showListing() {
  document.title = `${listing.title} | ParkEase`;
  dom.title.textContent = listing.title;
  dom.lead.textContent = 'Prices, spaces, type, vehicles and features change at once. Changes to the title, description, location, address and photos are checked by our team first.';
  fill(listing);
  drawState();
  drawPhotos();
}

async function start() {
  const id = new URLSearchParams(window.location.search).get('id');
  try {
    const host = await loadHost();
    if (!host) {
      dom.problemSlot.replaceChildren(notAHost());
      return;
    }
    if (host.verification_status === 'SUSPENDED' && !id) {
      dom.problemSlot.replaceChildren(pageState({
        title: 'Your hosting is suspended',
        text: 'You cannot add listings while it is suspended. Contact us to sort it out.',
        actions: [{ href: '/host/verification.html', label: 'See your verification' }],
      }));
      return;
    }
    if (id) listing = await apiAuthed('GET', `/listings/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      dom.problemSlot.replaceChildren(pageState({
        title: 'We could not find this listing',
        text: 'It may have been removed, or the link is not complete.',
        actions: [{ href: '/host/listings.html', label: 'See your listings' }],
      }));
    } else {
      dom.problemSlot.replaceChildren(loadFailed(error));
    }
    return;
  } finally {
    dom.loading.hidden = true;
    dom.main.setAttribute('aria-busy', 'false');
  }
  dom.content.hidden = false;
  setUpMap(listing);
  if (listing) {
    showListing();
  } else {
    for (const input of dom.form.querySelectorAll('[name="vehicle"][value="CAR"]')) input.checked = true;
    dom.capacity.value = '1';
  }
}

start();
