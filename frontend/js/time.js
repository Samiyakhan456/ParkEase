// Times (spec 15.1): the API speaks UTC; people read and type India time (Asia/Kolkata,
// UTC+05:30 all year, with no daylight saving), whatever zone their device is set to.

export const TIME_ZONE = 'Asia/Kolkata';
const OFFSET = '+05:30';
const OFFSET_MS = 330 * 60 * 1000;
const HALF_HOUR_MS = 30 * 60 * 1000;
const LOCAL_VALUE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/;

// A datetime-local value ("2026-12-11T17:30", India time) as a Date; null if malformed.
export function fromLocalValue(value) {
  if (!LOCAL_VALUE.test(value || '')) return null;
  const date = new Date(`${value}:00${OFFSET}`);
  return Number.isNaN(date.getTime()) ? null : date;
}

// A Date as a datetime-local value in India time.
export function toLocalValue(date) {
  return new Date(date.getTime() + OFFSET_MS).toISOString().slice(0, 16);
}

// The next half hour on the clock, at least a minute away.
export function nextHalfHour(now = new Date()) {
  return new Date(Math.ceil((now.getTime() + 60_000) / HALF_HOUR_MS) * HALF_HOUR_MS);
}

export function addHours(date, hours) {
  return new Date(date.getTime() + hours * 3_600_000);
}

// Calendar months in India time; a date that does not exist becomes the month's last day
// (31 January + 1 month = 28 or 29 February), as the API counts them.
export function addMonths(date, months) {
  const local = new Date(date.getTime() + OFFSET_MS); // its UTC fields read as India time
  const year = local.getUTCFullYear();
  const month = local.getUTCMonth() + months;
  const lastDay = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const shifted = Date.UTC(
    year, month, Math.min(local.getUTCDate(), lastDay),
    local.getUTCHours(), local.getUTCMinutes(),
  );
  return new Date(shifted - OFFSET_MS);
}

const dateTime = new Intl.DateTimeFormat('en-IN', {
  timeZone: TIME_ZONE, weekday: 'short', day: 'numeric', month: 'short',
  hour: 'numeric', minute: '2-digit',
});
const timeOnly = new Intl.DateTimeFormat('en-IN', {
  timeZone: TIME_ZONE, hour: 'numeric', minute: '2-digit',
});
const dayKey = new Intl.DateTimeFormat('en-CA', { timeZone: TIME_ZONE });
const dateOnly = new Intl.DateTimeFormat('en-IN', {
  timeZone: TIME_ZONE, day: 'numeric', month: 'short', year: 'numeric',
});

// "11 Dec 2026" in India time.
export function formatDate(value) {
  return dateOnly.format(new Date(value));
}

// "Fri, 11 Dec, 5:30 pm" in India time.
export function formatDateTime(value) {
  return dateTime.format(new Date(value));
}

// "Fri, 11 Dec, 5:30 pm to 7:30 pm", with both dates when it spans days, or
// "From Fri, 11 Dec, 5:30 pm onwards" when it has no end.
export function formatPeriod(start, end) {
  if (end === null || end === undefined) return `From ${formatDateTime(start)} onwards`;
  const from = new Date(start);
  const until = new Date(end);
  const sameDay = dayKey.format(from) === dayKey.format(until);
  return `${formatDateTime(from)} to ${sameDay ? timeOnly.format(until) : formatDateTime(until)}`;
}
