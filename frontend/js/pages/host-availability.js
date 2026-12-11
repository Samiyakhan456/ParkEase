// host/availability.html?listing= (spec 15.4, AVAIL-F2/F3, AVAIL-R5): a listing's weekly opening
// hours (none = open around the clock) and its blocked dates. Changes that would leave a
// booking outside the hours, or inside a block, are refused; the page then names those
// bookings (reference and time) so the host knows what is in the way.
import { ApiError, apiAuthed } from '../api.js';
import { formMessages, setBusy } from '../account-form.js';
import { initHostPage, loadFailed, loadHost, notAHost } from '../host.js';
import { bookingReference } from '../pass.js';
import { formatPeriod, fromLocalValue } from '../time.js';
import { confirmAction, element, link, pageState, toast } from '../ui.js';

initHostPage('listings');

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const MAX_PERIODS = 10; // 70 rules a week at most
const DEFAULT_PERIOD = { start: '08:00', end: '20:00' };

const $ = (selector) => document.querySelector(selector);
const dom = {
  main: $('[data-main]'),
  loading: $('[data-loading]'),
  problemSlot: $('[data-problem-slot]'),
  content: $('[data-content]'),
  lead: $('[data-lead]'),
  back: $('[data-back]'),
  backLink: $('[data-back-link]'),
  hoursForm: $('[data-hours-form]'),
  modes: [...document.querySelectorAll('[data-mode]')],
  week: $('[data-week]'),
  days: $('[data-days]'),
  copy: $('[data-copy]'),
  hoursProblem: $('[data-hours-problem]'),
  blocks: $('[data-blocks]'),
  blocksTitle: $('#blocks-title'),
  blockForm: $('[data-block-form]'),
  blockStart: $('[data-block-start]'),
  blockEnd: $('[data-block-end]'),
  blockReason: $('[data-block-reason]'),
};

let listing;
// Each day's periods as typed: [{start: "08:00", end: "20:00"}], or null when closed.
let week = DAYS.map(() => null);

const minutes = (time) => {
  const [hours, mins] = time.split(':').map(Number);
  return hours * 60 + mins;
};
// "00:00" as an end time is midnight at the end of the day.
const endMinutes = (time) => (time === '00:00' ? 24 * 60 : minutes(time));

// ---------- naming the bookings in the way ----------

async function describeBookings(ids) {
  const wanted = new Set(ids);
  const found = new Map();
  for (let offset = 0; offset < 1000 && found.size < wanted.size; offset += 100) {
    const page = await apiAuthed('GET', '/hosts/me/bookings', { params: { listing_id: listing.id, limit: 100, offset } });
    for (const booking of page.items) if (wanted.has(booking.id)) found.set(booking.id, booking);
    if (page.items.length < 100) break;
  }
  return ids.map((id) => {
    const booking = found.get(id);
    return booking
      ? `${bookingReference(id)}: ${formatPeriod(booking.start_time, booking.end_time)}`
      : bookingReference(id);
  });
}

async function showConflict(target, error) {
  const box = element('div', 'conflicts');
  box.append(element('p', '', error.message));
  const ids = (error.details && error.details.booking_ids) || [];
  if (ids.length) {
    let lines;
    try {
      lines = await describeBookings(ids.slice(0, 20));
    } catch {
      lines = ids.slice(0, 20).map(bookingReference);
    }
    const list = element('ul', 'conflicts__list');
    list.append(...lines.map((line) => element('li', '', line)));
    if (ids.length > 20) list.append(element('li', '', `and ${ids.length - 20} more`));
    box.append(list, link(`/host/bookings.html?listing=${listing.id}`, 'See this listing\'s bookings'));
  }
  target.replaceChildren(box);
}

// ---------- the weekly hours (AVAIL-F2) ----------

function readWeek() {
  for (const [index, row] of [...dom.days.children].entries()) {
    const open = row.querySelector('[data-open]').checked;
    week[index] = open
      ? [...row.querySelectorAll('.period')].map((period) => ({
        start: period.querySelector('[data-start]').value,
        end: period.querySelector('[data-end]').value,
      }))
      : null;
  }
}

function timeInput(value, label, kind) {
  const input = element('input', 'input');
  input.type = 'time';
  input.step = 300;
  input.value = value;
  input.required = true;
  input.setAttribute('aria-label', label);
  input.dataset[kind] = '';
  return input;
}

function dayRow(name, index) {
  const periods = week[index];
  const row = element('li', 'day');
  const toggle = element('label', 'check-row');
  const open = element('input');
  open.type = 'checkbox';
  open.checked = periods !== null;
  open.dataset.open = '';
  open.addEventListener('change', () => {
    readWeek();
    week[index] = open.checked ? [{ ...DEFAULT_PERIOD }] : null;
    drawWeek();
    dom.days.children[index].querySelector(open.checked ? '[data-start]' : '[data-open]').focus();
  });
  toggle.append(open, element('span', 'day__name', name));
  const body = element('div', 'day__periods');
  if (periods === null) {
    body.append(element('span', 'day__closed', 'Closed'));
  } else {
    periods.forEach((period, number) => {
      const line = element('div', 'period');
      const which = periods.length > 1 ? ` (period ${number + 1})` : '';
      const times = element('span', 'period__times');
      times.append(
        timeInput(period.start, `${name} opens${which}`, 'start'),
        element('span', 'muted', 'to'),
        timeInput(period.end, `${name} closes${which}`, 'end'),
      );
      line.append(times);
      if (periods.length > 1) {
        const remove = element('button', 'text-button', 'Remove');
        remove.type = 'button';
        remove.setAttribute('aria-label', `Remove ${name} period ${number + 1}`);
        remove.addEventListener('click', () => {
          readWeek();
          week[index].splice(number, 1);
          drawWeek();
          dom.days.children[index].querySelector('.day__add').focus();
        });
        line.append(remove);
      }
      body.append(line);
    });
    if (periods.length < MAX_PERIODS) {
      const add = element('button', 'text-button day__add', 'Add a period');
      add.type = 'button';
      add.setAttribute('aria-label', `Add a period on ${name}`);
      add.addEventListener('click', () => {
        readWeek();
        const last = week[index].at(-1);
        week[index].push(last && last.end !== '00:00' ? { start: last.end, end: '00:00' } : { ...DEFAULT_PERIOD });
        drawWeek();
        const starts = dom.days.children[index].querySelectorAll('[data-start]');
        starts[starts.length - 1].focus();
      });
      body.append(add);
    }
  }
  row.append(toggle, body);
  return row;
}

function drawWeek() {
  dom.days.replaceChildren(...DAYS.map(dayRow));
}

function setMode(mode) {
  for (const input of dom.modes) input.checked = input.value === mode;
  dom.week.hidden = mode !== 'hours';
}

for (const input of dom.modes) {
  input.addEventListener('change', () => {
    if (input.value === 'hours' && week.every((day) => day === null)) {
      week = DAYS.map(() => [{ ...DEFAULT_PERIOD }]);
      drawWeek();
    }
    setMode(input.value);
    dom.hoursProblem.replaceChildren();
  });
}

dom.copy.addEventListener('click', () => {
  readWeek();
  const monday = week[0];
  week = DAYS.map(() => (monday ? monday.map((period) => ({ ...period })) : null));
  drawWeek();
  toast("Monday's hours copied to every day");
});

// The rules to send, or a problem to show.
function rulesFromWeek() {
  const rules = [];
  for (const [index, periods] of week.entries()) {
    if (periods === null) continue;
    const sorted = [...periods].sort((a, b) => minutes(a.start || '00:00') - minutes(b.start || '00:00'));
    let previousEnd = -1;
    for (const period of sorted) {
      if (!period.start || !period.end) return { problem: `Fill in both times for ${DAYS[index]}.` };
      const start = minutes(period.start);
      const end = endMinutes(period.end);
      if (start >= end) {
        return { problem: `On ${DAYS[index]}, ${period.start} to ${period.end} ends before it starts. For overnight hours, end the day at 00:00 and start the next day at 00:00.` };
      }
      if (start < previousEnd) return { problem: `Two periods on ${DAYS[index]} overlap. Join them into one.` };
      previousEnd = end;
      rules.push({ day_of_week: index, start: period.start, end: period.end === '00:00' ? '24:00' : period.end });
    }
  }
  if (!rules.length) {
    return { problem: 'Open it on at least one day. To stop taking bookings altogether, switch the listing off instead.' };
  }
  return { rules };
}

dom.hoursForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  dom.hoursProblem.replaceChildren();
  const always = dom.modes.find((input) => input.checked)?.value !== 'hours';
  let rules = [];
  if (!always) {
    readWeek();
    const result = rulesFromWeek();
    if (result.problem) {
      dom.hoursProblem.replaceChildren(element('p', '', result.problem));
      return;
    }
    rules = result.rules;
  }
  const button = dom.hoursForm.querySelector('[data-submit]');
  setBusy(button, true, 'Saving…');
  try {
    const saved = await apiAuthed('PUT', `/listings/${listing.id}/availability/rules`, { body: { rules } });
    showRules(saved);
    toast(saved.always_open ? 'Saved: open around the clock' : 'Opening hours saved');
  } catch (error) {
    if (error instanceof ApiError && error.code === 'AVAILABILITY_CONFLICT') {
      await showConflict(dom.hoursProblem, error);
    } else {
      dom.hoursProblem.replaceChildren(element('p', '', error.message));
    }
  } finally {
    setBusy(button, false);
  }
});

function showRules(saved) {
  week = DAYS.map(() => null);
  for (const rule of saved.rules) {
    (week[rule.day_of_week] ||= []).push({ start: rule.start, end: rule.end === '24:00' ? '00:00' : rule.end });
  }
  drawWeek();
  setMode(saved.always_open ? 'always' : 'hours');
}

// ---------- blocked dates (AVAIL-F3) ----------

const blockMessages = formMessages(dom.blockForm);

function blockItem(block) {
  const item = element('li', 'block-list__item');
  const text = element('div');
  text.append(element('span', 'block-list__when', formatPeriod(block.start, block.end)));
  if (block.reason) text.append(element('span', 'data-table__sub', block.reason));
  const remove = element('button', 'text-button text-button--danger', 'Remove');
  remove.type = 'button';
  remove.setAttribute('aria-label', `Remove the block ${formatPeriod(block.start, block.end)}`);
  remove.addEventListener('click', async () => {
    const done = await confirmAction({
      title: 'Remove this block?',
      text: `${formatPeriod(block.start, block.end)}. Drivers can book these dates again.`,
      confirmLabel: 'Remove block',
      cancelLabel: 'Keep it',
      onConfirm: () => apiAuthed('DELETE', `/listings/${listing.id}/availability/blocks/${block.id}`).then(() => true),
    });
    if (!done) return;
    await loadBlocks();
    toast('Block removed');
    dom.blocksTitle.focus();
  });
  item.append(text, remove);
  return item;
}

async function loadBlocks() {
  const page = await apiAuthed('GET', `/listings/${listing.id}/availability/blocks`, { params: { limit: 100 } });
  dom.blocks.replaceChildren(...page.items.map(blockItem));
}

dom.blockForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  blockMessages.clear();
  const start = fromLocalValue(dom.blockStart.value);
  const end = fromLocalValue(dom.blockEnd.value);
  const errors = [];
  if (!start) errors.push(['start', 'Choose when the block starts.']);
  if (!end) errors.push(['end', 'Choose when it ends.']);
  else if (end <= new Date()) errors.push(['end', 'The block must end in the future.']);
  else if (start && end <= start) errors.push(['end', 'The end must be after the start.']);
  if (errors.length) {
    errors.map(([name, text]) => blockMessages.show(name, text)).filter(Boolean)[0]?.focus();
    return;
  }
  const button = dom.blockForm.querySelector('[data-submit]');
  setBusy(button, true, 'Blocking…');
  try {
    await apiAuthed('POST', `/listings/${listing.id}/availability/blocks`, {
      body: { start: start.toISOString(), end: end.toISOString(), reason: dom.blockReason.value.trim() || null },
    });
    dom.blockForm.reset();
    await loadBlocks();
    toast('Dates blocked');
  } catch (error) {
    if (error instanceof ApiError && error.code === 'AVAILABILITY_CONFLICT') {
      const slot = dom.blockForm.querySelector('[data-problem]');
      await showConflict(slot, error);
    } else {
      blockMessages.problem(error.message);
    }
  } finally {
    setBusy(button, false);
  }
});

// ---------- start ----------

async function chooseListing() {
  const page = await apiAuthed('GET', '/hosts/me/listings', { params: { limit: 100 } });
  if (!page.items.length) {
    return pageState({
      title: 'No listings yet',
      text: 'Add a listing first, then set its opening hours.',
      actions: [{ href: '/host/listing-edit.html', label: 'Add a listing' }],
    });
  }
  const box = pageState({ title: 'Choose a listing', text: 'Opening hours are set for each listing.' });
  const list = element('ul', 'block-list');
  list.setAttribute('role', 'list');
  list.append(...page.items.map((item) => {
    const entry = element('li', 'block-list__item');
    entry.append(link(`/host/availability.html?listing=${item.id}`, item.title));
    return entry;
  }));
  box.append(list);
  return box;
}

async function start() {
  const id = new URLSearchParams(window.location.search).get('listing');
  let rules;
  try {
    const host = await loadHost();
    if (!host) {
      dom.problemSlot.replaceChildren(notAHost());
      return;
    }
    if (!id) {
      dom.problemSlot.replaceChildren(await chooseListing());
      return;
    }
    [listing, rules] = await Promise.all([
      apiAuthed('GET', `/listings/${encodeURIComponent(id)}`),
      apiAuthed('GET', `/listings/${encodeURIComponent(id)}/availability/rules`),
    ]);
    await loadBlocks();
  } catch (error) {
    dom.problemSlot.replaceChildren(error instanceof ApiError && (error.status === 404 || error.status === 422)
      ? pageState({
        title: 'We could not find this listing',
        text: 'It may have been removed, or the link is not complete.',
        actions: [{ href: '/host/listings.html', label: 'See your listings' }],
      })
      : loadFailed(error));
    return;
  } finally {
    dom.loading.hidden = true;
    dom.main.setAttribute('aria-busy', 'false');
  }
  document.title = `Opening hours: ${listing.title} | ParkEase`;
  dom.lead.textContent = `When drivers can book ${listing.title}, in India time.`;
  dom.backLink.href = `/host/listing-edit.html?id=${listing.id}`;
  dom.back.hidden = false;
  showRules(rules);
  dom.content.hidden = false;
}

start();
