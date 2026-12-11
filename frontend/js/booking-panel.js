// The booking panel of listing.html (spec 15.4): booking type, start, end and vehicle; a live
// quote from /bookings/quote with the price breakdown, free spaces, and the cancellation and
// overstay terms in plain words; the next free periods when the chosen time is taken.
// "Reserve and pay" creates the booking (BOOK-F1, with an Idempotency-Key kept for retries of
// the same choice) and opens checkout; signed out, it goes to log in first and comes back here
// with the same choices.
import { ApiError, apiAuthed, apiGet, apiPost, newIdempotencyKey } from './api.js';
import { loginUrl, signedInUser } from './auth.js';
import { VEHICLE_LABELS, formatPaise, offeredRates, plural } from './format.js';
import { cancellationText, overstayText } from './terms.js';
import {
  addHours, addMonths, formatPeriod, fromLocalValue, nextHalfHour, toLocalValue,
} from './time.js';

const TYPE_CHOICES = { HOURLY: 'By the hour', DAILY: 'By the day', MONTHLY: 'By the month' };
const DEFAULT_HOURS = { HOURLY: 2, DAILY: 24 };
const QUOTE_DELAY_MS = 350;
const SHOWN_WINDOWS = 3;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function option(value, label) {
  const node = element('option', '', label);
  node.value = value;
  return node;
}

export function initBookingPanel(listing) {
  const $ = (selector) => document.querySelector(selector);
  const form = $('[data-booking-form]');
  const dom = {
    type: $('[data-booking-type]'),
    start: $('[data-booking-start]'),
    end: $('[data-booking-end]'),
    endField: $('[data-end-field]'),
    months: $('[data-booking-months]'),
    monthsField: $('[data-months-field]'),
    vehicle: $('[data-booking-vehicle]'),
    message: $('[data-booking-message]'),
    quote: $('[data-quote]'),
    status: $('[data-quote-status]'),
    lines: $('[data-quote-lines]'),
    unit: $('[data-quote-unit]'),
    subtotal: $('[data-quote-subtotal]'),
    total: $('[data-quote-total]'),
    windows: $('[data-quote-windows]'),
    windowsList: $('[data-quote-windows-list]'),
    terms: $('[data-terms]'),
    cancel: $('[data-terms-cancel]'),
    overstay: $('[data-terms-overstay]'),
    hold: $('[data-terms-hold]'),
    submit: form.querySelector('.booking-form__submit'),
    note: $('#reserve-note'),
  };
  const rates = offeredRates(listing);
  if (rates.length === 0) {
    form.hidden = true;
    return;
  }

  // ----- choices, filled from the listing and the search the driver came from -----
  const params = new URLSearchParams(window.location.search);
  for (const rate of rates) {
    dom.type.append(option(rate.type, `${TYPE_CHOICES[rate.type]} · ${formatPaise(rate.paise)}`));
  }
  for (const vehicle of listing.supported_vehicle_types) {
    dom.vehicle.append(option(vehicle, VEHICLE_LABELS[vehicle] || vehicle));
  }
  for (let months = 1; months <= 12; months += 1) {
    dom.months.append(option(String(months), plural(months, 'month')));
  }
  const wanted = (select, value) => {
    if ([...select.options].some((item) => item.value === value)) select.value = value;
  };
  wanted(dom.type, params.get('booking_type') || '');
  wanted(dom.months, params.get('months') || '');
  wanted(dom.vehicle, params.get('vehicle_type') || (listing.supported_vehicle_types.includes('CAR') ? 'CAR' : ''));

  const bookingType = () => dom.type.value;
  const isMonthly = () => bookingType() === 'MONTHLY';

  function setDefaultEnd(start) {
    if (!isMonthly() && start) dom.end.value = toLocalValue(addHours(start, DEFAULT_HOURS[bookingType()]));
  }

  function showTypeFields() {
    dom.endField.hidden = isMonthly();
    dom.monthsField.hidden = !isMonthly();
  }

  const now = new Date();
  const fromSearch = fromLocalValue(params.get('start'));
  const untilSearch = fromLocalValue(params.get('end'));
  const start = fromSearch && fromSearch > now ? fromSearch : nextHalfHour(now);
  dom.start.value = toLocalValue(start);
  if (fromSearch && untilSearch && untilSearch > fromSearch && fromSearch > now && !isMonthly()) {
    dom.end.value = toLocalValue(untilSearch);
  } else {
    setDefaultEnd(start);
  }
  dom.start.min = toLocalValue(now);
  dom.end.min = toLocalValue(now);
  showTypeFields();

  // ----- reading the form -----
  function chosenTimes() {
    const from = fromLocalValue(dom.start.value);
    const until = isMonthly() && from ? addMonths(from, Number(dom.months.value)) : fromLocalValue(dom.end.value);
    if (!from || !until) return { problem: 'Choose when you arrive and when you leave.' };
    if (until <= from) return { problem: 'The end must be later than the start.' };
    if (from < new Date(Date.now() - 60_000)) return { problem: 'The start is in the past. Choose a time from now on.' };
    return { from, until };
  }

  // ----- rendering -----
  function statusText(quote) {
    if (quote.available) {
      if (listing.capacity === 1) return 'Free at this time.';
      if (quote.free_slots >= listing.capacity) return `All ${listing.capacity} spaces are free at this time.`;
      return `${quote.free_slots} of ${listing.capacity} spaces free at this time.`;
    }
    if (quote.reason === 'OUTSIDE_HOURS') return 'Closed at this time.';
    if (quote.reason === 'BLOCKED') return 'The host has closed the space at this time.';
    return 'Fully booked at this time.';
  }

  function renderQuote(quote) {
    const price = quote.price;
    dom.status.textContent = statusText(quote);
    dom.status.dataset.tone = quote.available ? 'ok' : 'no';
    dom.unit.textContent = `${formatPaise(price.unit_price_paise)} × ${plural(price.units, price.unit)}`;
    dom.subtotal.textContent = formatPaise(price.amount_paise);
    dom.total.textContent = formatPaise(price.amount_paise);
    dom.lines.hidden = false;
    dom.cancel.textContent = cancellationText(quote.cancellation);
    dom.overstay.textContent = overstayText(quote.overstay);
    dom.hold.textContent = `After you reserve, the space is held for ${plural(quote.hold_minutes, 'minute')} while you pay.`;
    dom.terms.hidden = false;
    dom.submit.disabled = !quote.available;
  }

  function renderWindows(windows, chosen) {
    const length = chosen.until - chosen.from;
    const items = windows.slice(0, SHOWN_WINDOWS).map((free) => {
      // The fields hold whole minutes: round up so the start is inside the free period.
      const from = new Date(Math.ceil(new Date(free.start).getTime() / 60_000) * 60_000);
      const item = element('li');
      const button = element('button', 'text-button quote__window', formatPeriod(from, free.end));
      button.type = 'button';
      button.addEventListener('click', () => {
        dom.start.value = toLocalValue(from);
        if (!isMonthly()) {
          const freeUntil = free.end ? new Date(free.end).getTime() : Infinity;
          const end = new Date(Math.min(from.getTime() + length, freeUntil));
          dom.end.value = toLocalValue(end);
        }
        requote(0);
        dom.start.focus();
      });
      item.append(button);
      return item;
    });
    dom.windowsList.replaceChildren(...items);
    dom.windows.hidden = items.length === 0;
  }

  function clearQuote(message = '') {
    dom.message.textContent = message;
    dom.status.textContent = '';
    delete dom.status.dataset.tone;
    dom.lines.hidden = true;
    dom.windows.hidden = true;
    dom.terms.hidden = true; // its times belong to the last quote
    dom.submit.disabled = true;
  }

  // ----- quoting -----
  let timer;
  let controller;

  async function quote() {
    if (controller) controller.abort();
    const chosen = chosenTimes();
    const invalid = Boolean(chosen.problem);
    dom.start.setAttribute('aria-invalid', String(invalid));
    dom.end.setAttribute('aria-invalid', String(invalid && !isMonthly()));
    if (invalid) {
      clearQuote(chosen.problem);
      return;
    }
    controller = new AbortController();
    const { signal } = controller;
    dom.quote.setAttribute('aria-busy', 'true');
    const period = { start: chosen.from.toISOString(), end: chosen.until.toISOString() };
    try {
      const result = await apiPost('/bookings/quote', {
        listing_id: listing.id,
        booking_type: bookingType(),
        start_time: period.start,
        end_time: period.end,
        vehicle_type: dom.vehicle.value,
      }, { signal });
      dom.message.textContent = '';
      renderQuote(result);
      dom.windows.hidden = true;
      if (!result.available) {
        const free = await apiGet(`/listings/${encodeURIComponent(listing.id)}/availability`, period, { signal });
        renderWindows(free.next_free_windows, chosen);
      }
    } catch (error) {
      if (error.name === 'AbortError') return;
      clearQuote(error.status === 404 ? 'This space is not taking bookings right now.' : error.message);
    } finally {
      if (!signal.aborted) dom.quote.setAttribute('aria-busy', 'false');
    }
  }

  function requote(delay = QUOTE_DELAY_MS) {
    window.clearTimeout(timer);
    timer = window.setTimeout(quote, delay);
  }

  dom.type.addEventListener('change', () => {
    showTypeFields();
    setDefaultEnd(fromLocalValue(dom.start.value));
    requote(0);
  });
  dom.start.addEventListener('change', () => {
    const from = fromLocalValue(dom.start.value);
    const until = fromLocalValue(dom.end.value);
    if (from && (!until || until <= from)) setDefaultEnd(from); // keep the end after the start
    requote(0);
  });
  for (const field of [dom.end, dom.months, dom.vehicle]) field.addEventListener('change', () => requote(0));
  for (const field of [dom.start, dom.end]) field.addEventListener('input', () => requote());
  // ----- reserving -----
  dom.note.textContent = signedInUser()
    ? 'You pay on the next page.'
    : 'You will log in first, then come back here with these choices.';
  let attempt = { signature: '', key: '' };
  let reserving = false;

  // This page with the current choices, to come back to after logging in.
  function returnUrl(chosen) {
    const back = new URLSearchParams({
      id: listing.id,
      booking_type: bookingType(),
      vehicle_type: dom.vehicle.value,
      start: toLocalValue(chosen.from),
    });
    if (isMonthly()) back.set('months', dom.months.value);
    else back.set('end', toLocalValue(chosen.until));
    return `${window.location.pathname}?${back}`;
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (reserving) return;
    const chosen = chosenTimes();
    if (chosen.problem) {
      dom.message.textContent = chosen.problem;
      return;
    }
    if (!signedInUser()) {
      window.location.assign(loginUrl(returnUrl(chosen)));
      return;
    }
    const body = {
      listing_id: listing.id,
      booking_type: bookingType(),
      start_time: chosen.from.toISOString(),
      end_time: chosen.until.toISOString(),
      vehicle_type: dom.vehicle.value,
    };
    // The same choice keeps its key, so a retry after a lost answer cannot book twice.
    const signature = JSON.stringify(body);
    if (signature !== attempt.signature) attempt = { signature, key: newIdempotencyKey() };
    reserving = true;
    dom.submit.disabled = true;
    dom.submit.setAttribute('aria-busy', 'true');
    dom.submit.textContent = 'Reserving…';
    try {
      const created = await apiAuthed('POST', '/bookings', {
        body,
        headers: { 'Idempotency-Key': attempt.key },
        searchSession: true, // links the booking to this tab's searches (spec 20.3)
      });
      window.location.assign(`/checkout.html?booking=${encodeURIComponent(created.id)}`);
      return;
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        window.location.assign(loginUrl(returnUrl(chosen)));
        return;
      }
      dom.message.textContent = error.message;
      if (error.code === 'NO_AVAILABILITY') requote(0);
    }
    reserving = false;
    dom.submit.removeAttribute('aria-busy');
    dom.submit.textContent = 'Reserve and pay';
    dom.submit.disabled = false;
  });

  requote(0);
}
