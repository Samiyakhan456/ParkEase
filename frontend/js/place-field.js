// The "Where?" box shared by the landing page and the search page (D90, F11, F12).
// Typing shows areas that have parking (GET /search/areas), then "Search for ...". Choosing a
// suggestion, or "Use my current location", only fills the box: the page decides what to do
// when the person presses Find parking (`chosen()` says what the box holds).
import { apiGet } from './api.js';
import { plural } from './format.js';

const SUGGEST_DELAY_MS = 200;

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
// Shown in the box for a position from the browser; never written to an address.
export const CURRENT_LOCATION = 'Your current location';

// An area with parking named exactly as typed (case ignored), else null.
export async function findArea(query) {
  try {
    const page = await apiGet('/search/areas', { q: query });
    const wanted = query.toLowerCase();
    return page.items.find((place) => place.name.toLowerCase() === wanted
      || place.label.toLowerCase() === wanted) || null;
  } catch {
    return null; // the caller falls back to the place lookup
  }
}

// The browser's position as { latitude, longitude }. Rejects with a message to show.
export function currentPosition() {
  return new Promise((resolve, reject) => {
    if (!('geolocation' in navigator)) {
      reject(new Error('This browser cannot share your location. Type a place instead.'));
      return;
    }
    if (!window.isSecureContext) {
      reject(new Error('Your location can only be used on a secure (https) address. Type a place instead.'));
      return;
    }
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => resolve({ latitude: coords.latitude, longitude: coords.longitude }),
      (error) => reject(new Error(error.code === error.PERMISSION_DENIED
        ? 'Location access is off. Allow it in your browser settings, or type a place.'
        : 'We could not find your location. Type a place instead.')),
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 },
    );
  });
}

// input: the combobox <input>; list: its role="listbox" <ul>; message: a live <p> for
// "Finding your location..." and problems; locate: the "Use my current location" button.
// lookupEnabled(): whether to offer "Search for ..." (the place lookup is switched on).
export function createPlaceField({ input, list, message, locate, lookupEnabled = () => true }) {
  const suggest = { items: [], active: -1, timer: 0, controller: null };
  let chosen = null; // { kind: 'area' | 'place' | 'location', name, label, latitude, longitude }
  let locating = false;

  function typed() {
    return input.value.trim().replace(/\s+/g, ' ');
  }

  function setMessage(text, isError = false) {
    message.textContent = text;
    message.classList.toggle('field__message--error', isError);
  }

  function close() {
    window.clearTimeout(suggest.timer);
    if (suggest.controller) suggest.controller.abort();
    suggest.controller = null;
    suggest.items = [];
    suggest.active = -1;
    list.hidden = true;
    list.replaceChildren();
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }

  // Fills the box with a place (or the current location) without searching.
  function fill(place) {
    close();
    chosen = place;
    input.value = place.kind === 'location' ? CURRENT_LOCATION : place.name;
  }

  function option(entry, index) {
    const item = element('li', `suggestion suggestion--${entry.kind}`);
    item.id = `${list.id}-${index}`;
    item.setAttribute('role', 'option');
    item.setAttribute('aria-selected', 'false');
    if (entry.kind === 'area') {
      item.append(
        element('span', 'suggestion__name', entry.place.label),
        element('span', 'suggestion__detail', `${plural(entry.place.spaces, 'space')} on ParkEase`),
      );
    } else {
      item.append(
        element('span', 'suggestion__name', `Search for “${entry.query}”`),
        element('span', 'suggestion__detail', 'Any area, landmark or pincode'),
      );
    }
    item.addEventListener('mousedown', (event) => event.preventDefault()); // keep the focus
    item.addEventListener('click', () => pick(index));
    return item;
  }

  function show(places, query) {
    suggest.items = places.map((place) => ({ kind: 'area', place }));
    if (lookupEnabled()) suggest.items.push({ kind: 'lookup', query });
    suggest.active = -1;
    list.replaceChildren(...suggest.items.map(option));
    const open = suggest.items.length > 0 && document.activeElement === input;
    list.hidden = !open;
    input.setAttribute('aria-expanded', String(open));
    input.removeAttribute('aria-activedescendant');
  }

  async function load(query) {
    if (suggest.controller) suggest.controller.abort();
    const controller = new AbortController();
    suggest.controller = controller;
    try {
      const page = await apiGet('/search/areas', { q: query }, { signal: controller.signal });
      if (controller !== suggest.controller || typed() !== query) return;
      show(page.items, query);
    } catch (error) {
      if (error.name === 'AbortError' || controller !== suggest.controller) return;
      show([], query); // suggestions failed: still offer the place lookup
    }
  }

  function highlight(index) {
    suggest.active = index;
    [...list.children].forEach((item, i) => item.setAttribute('aria-selected', String(i === index)));
    const item = list.children[index];
    if (item) {
      input.setAttribute('aria-activedescendant', item.id);
      item.scrollIntoView({ block: 'nearest' });
    } else {
      input.removeAttribute('aria-activedescendant');
    }
  }

  // An area fills the box; "Search for ..." keeps the typed text (looked up on Find parking).
  function pick(index) {
    const entry = suggest.items[index];
    if (entry && entry.kind === 'area') {
      fill({ kind: 'area', ...entry.place });
      setMessage('');
    } else {
      close();
    }
  }

  input.addEventListener('input', () => {
    chosen = null; // edited: no longer the chosen place
    window.clearTimeout(suggest.timer);
    setMessage('');
    const query = typed();
    if (query.length < 2) {
      close();
      return;
    }
    suggest.timer = window.setTimeout(() => load(query), SUGGEST_DELAY_MS);
  });

  input.addEventListener('keydown', (event) => {
    const count = suggest.items.length;
    if (list.hidden || count === 0) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      highlight((suggest.active + 1) % count);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      highlight(suggest.active <= 0 ? count - 1 : suggest.active - 1);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation(); // closes the list, not a panel around it
      close();
    } else if (event.key === 'Enter' && suggest.active >= 0) {
      event.preventDefault(); // choose, do not submit
      pick(suggest.active);
    }
  });

  input.addEventListener('blur', close);

  locate.addEventListener('click', async () => {
    if (locating) return;
    locating = true;
    locate.setAttribute('aria-disabled', 'true');
    setMessage('Finding your location…');
    try {
      const position = await currentPosition();
      fill({ kind: 'location', name: CURRENT_LOCATION, label: CURRENT_LOCATION, ...position });
      setMessage('Your location is set. Press Find parking.');
    } catch (error) {
      setMessage(error.message, true);
    } finally {
      locating = false;
      locate.removeAttribute('aria-disabled');
    }
  });

  return {
    chosen: () => chosen,
    typed,
    fill,
    close,
    setMessage,
  };
}

// ---------- Handing the current location to the search page ----------
// A position never goes in an address (it would land in history and logs), so the landing
// page keeps it in this tab's sessionStorage and opens search.html?near=me, which takes it
// once. It is good for five minutes.
const PASSED_LOCATION = 'parkease.location';
const PASSED_LOCATION_MS = 5 * 60 * 1000;

export function passLocation({ latitude, longitude }) {
  try {
    sessionStorage.setItem(PASSED_LOCATION, JSON.stringify({ latitude, longitude, at: Date.now() }));
    return true;
  } catch {
    return false; // storage switched off
  }
}

export function takePassedLocation() {
  if (new URLSearchParams(window.location.search).get('near') !== 'me') return null;
  try {
    const saved = JSON.parse(sessionStorage.getItem(PASSED_LOCATION) || 'null');
    sessionStorage.removeItem(PASSED_LOCATION);
    const fresh = saved && Date.now() - saved.at < PASSED_LOCATION_MS;
    const valid = fresh && Number.isFinite(saved.latitude) && Number.isFinite(saved.longitude)
      && Math.abs(saved.latitude) <= 90 && Math.abs(saved.longitude) <= 180;
    return valid ? { latitude: saved.latitude, longitude: saved.longitude } : null;
  } catch {
    return null;
  }
}
