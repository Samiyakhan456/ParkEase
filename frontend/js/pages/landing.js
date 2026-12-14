// Landing page entry module.
// The hero card: Find parking (a Where? box that only fills in) and Host a space. Pressing
// Find parking drives the car out of its bay, then opens the search page with the place, where
// the person picks the type, the time and filters (F12).
import { createCarDeparture } from '../hero/car-departure.js';
import { initMenu } from '../menu.js';
import { createPlaceField, findArea, passLocation } from '../place-field.js';

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
const LEAVE_AFTER_MS = 1300;

// ---------- Find parking / Host a space tabs ----------

function initTabs(card) {
  const tabs = [...card.querySelectorAll('[data-tab]')];

  function select(tab, { focus = false } = {}) {
    for (const other of tabs) {
      const selected = other === tab;
      other.setAttribute('aria-selected', String(selected));
      other.tabIndex = selected ? 0 : -1;
      document.getElementById(other.getAttribute('aria-controls')).hidden = !selected;
    }
    if (focus) tab.focus();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => select(tab));
    tab.addEventListener('keydown', (event) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      select(tabs[(index + step + tabs.length) % tabs.length], { focus: true });
    });
  });
  return { showParking: () => select(tabs[0]) };
}

// ---------- The search page address for what the box holds ----------

function searchAddress(place) {
  const params = new URLSearchParams();
  params.set('lat', place.latitude.toFixed(5));
  params.set('lng', place.longitude.toFixed(5));
  params.set('place', place.name);
  return `search.html?${params}`;
}

// What to open, or null after showing a message. A typed place that is not an area with
// parking goes over as ?q= and the search page looks it up (and offers other matches).
async function destination(field) {
  const chosen = field.chosen();
  if (chosen && chosen.kind === 'location') {
    if (passLocation(chosen)) return 'search.html?near=me';
    field.setMessage('Your browser is not letting this page keep your location. Type a place instead.', true);
    return null;
  }
  if (chosen) return searchAddress(chosen);
  const query = field.typed();
  if (query.length < 2) {
    field.setMessage(query === ''
      ? 'Type an area, landmark or pincode, or use your current location.'
      : 'Type at least 2 characters.', true);
    return null;
  }
  const area = await findArea(query);
  return area ? searchAddress(area) : `search.html?${new URLSearchParams({ q: query })}`;
}

// ---------- Hero ----------

function initHero() {
  const card = document.querySelector('[data-hero-card]');
  const form = card && card.querySelector('[data-park-form]');
  const cta = form && form.querySelector('[data-hero-cta]');
  if (!card || !form || !cta) return;

  const tabs = initTabs(card);
  const input = form.querySelector('.where__input');
  const field = createPlaceField({
    input,
    list: form.querySelector('[data-suggestions]'),
    message: form.querySelector('[data-place-message]'),
    locate: form.querySelector('[data-locate]'),
  });

  const scene = document.querySelector('[data-scene]');
  const car = document.querySelector('[data-car]');
  const body = document.querySelector('[data-car-body]');
  const headlights = [...document.querySelectorAll('[data-headlight]')];
  const departure = scene && car && body ? createCarDeparture({ scene, car, body, headlights }) : null;
  let busy = false;

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return; // ignore repeat presses while the car is leaving
    field.close();
    const address = await destination(field);
    if (!address) {
      input.focus();
      return;
    }
    busy = true;
    cta.setAttribute('aria-disabled', 'true');
    try {
      if (departure && !reducedMotion.matches && typeof car.animate === 'function') {
        // The car pulls away; the search page opens once it is under way (it keeps driving
        // while the next page loads), so the animation never holds the person up for long.
        await Promise.race([departure.play(), new Promise((done) => { window.setTimeout(done, LEAVE_AFTER_MS); })]);
      }
    } catch (error) {
      // The animation is decoration: never let it block the way forward.
      console.error('Car departure animation failed:', error);
    } finally {
      window.location.assign(address);
    }
  });

  // Back from the search page (bfcache): the car is parked again and the button works.
  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) return;
    busy = false;
    cta.removeAttribute('aria-disabled');
    departure?.reset();
  });

  // "Find parking" further down the page brings the person back to the box.
  for (const link of document.querySelectorAll('[data-to-search]')) {
    link.addEventListener('click', (event) => {
      event.preventDefault();
      tabs.showParking();
      card.scrollIntoView({ behavior: reducedMotion.matches ? 'auto' : 'smooth', block: 'center' });
      input.focus({ preventScroll: true });
    });
  }
}

initHero();
initMenu(document.querySelector('.site-header'));
