// admin/config.html (spec 15.4, 8.15, ADMIN-F10): the platform settings, grouped, each with its
// default and when it last changed. Percentages are stored as basis points and money as paise;
// the form shows % and ₹. Saving sends only what changed (a group is sent whole), after a
// dialog that lists every change; "Use the default" sends null for one key. Audited server-side.
import { apiAuthed } from '../api.js';
import { frame, initAdmin } from '../admin.js';
import { formatPaise, plural } from '../format.js';
import { formatDateTime } from '../time.js';
import { confirmAction, element, toast } from '../ui.js';

const RISK = (key, label, extra = {}) => ({ key, label, unit: 'count', min: 1, ...extra });

const GROUPS = [
  {
    title: 'Bookings and gates',
    fields: [
      { key: 'reservation_ttl_minutes', label: 'Space held while the driver pays', unit: 'minutes', min: 1, max: 60 },
      { key: 'entry_early_minutes', label: 'Gate opens before the start', unit: 'minutes', min: 0, max: 1440 },
      { key: 'exit_allowance_hours', label: 'Pass still lets the driver out after the end', unit: 'hours', min: 0, max: 720, hint: 'Late fees still apply.' },
    ],
  },
  {
    title: 'Commission and payouts',
    fields: [
      { key: 'commission_bps_default', label: 'Commission', kind: 'percent', hint: 'ParkEase’s share of each booking, unless a host has a rate of their own.' },
      { key: 'penalty_host_share_bps', label: 'Host’s share of late fees', kind: 'percent' },
      { key: 'min_payout_paise', label: 'Smallest payout', kind: 'rupees', min: 0, hint: 'Hosts with less ready to pay out wait for the next run.' },
    ],
  },
  {
    title: 'Cancellation',
    group: 'cancellation_policy',
    text: 'For bookings made from now on; existing bookings keep their terms.',
    fields: [
      { key: 'full_refund_hours_before', label: 'Full refund until', unit: 'hours before the start', min: 0, max: 720 },
      { key: 'partial_refund_bps', label: 'Refund after that, until the start', kind: 'percent' },
    ],
  },
  {
    title: 'Late fees',
    group: 'penalty_policy',
    text: 'For bookings made from now on; existing bookings keep their terms.',
    fields: [
      { key: 'grace_minutes', label: 'Grace after the end', unit: 'minutes', min: 0, max: 1440 },
      { key: 'block_minutes', label: 'Charged per started block of', unit: 'minutes', min: 1, max: 1440 },
      { key: 'fee_per_block_paise', label: 'Fee per block', kind: 'rupees', min: 0, max: 10_000_000 },
    ],
  },
  {
    title: 'Risk rules',
    group: 'risk_rules',
    text: 'When each fraud rule raises a flag. Higher counts and shorter windows make a rule less sensitive.',
    fields: [
      RISK('failed_scans', 'Refused scans of one pass, at least'),
      RISK('failed_scans_minutes', 'Refused scans counted over', { unit: 'minutes', max: 1440 }),
      RISK('duplicate_bookings', 'Same booking made again, at least', { min: 2 }),
      RISK('duplicate_booking_minutes', 'Repeated bookings counted over', { unit: 'minutes', max: 1440 }),
      RISK('bookings_per_hour', 'Bookings in an hour, more than'),
      RISK('short_booking_minutes', 'A short booking lasts at most', { unit: 'minutes', max: 1440 }),
      RISK('short_cancellations', 'Short bookings cancelled, at least'),
      RISK('short_cancellation_hours', 'Short cancellations counted over', { unit: 'hours', max: 720 }),
      RISK('payment_failures', 'Failed payments, at least'),
      RISK('payment_failure_minutes', 'Failed payments counted over', { unit: 'minutes', max: 1440 }),
      { key: 'cancellation_rate_bps', label: 'Cancellation rate above', kind: 'percent' },
      RISK('cancellation_sample', 'Cancellation rate over the last', { unit: 'bookings', max: 100 }),
      RISK('cancellation_minimum', 'Cancellation rate once a driver has', { unit: 'bookings', max: 100 }),
      RISK('listings_per_day', 'New listings in a day, more than'),
      RISK('duplicate_listing_metres', 'Another host’s listing closer than', { unit: 'metres', min: 0, max: 1000 }),
      RISK('rejected_listings', 'Host’s listings rejected, at least'),
    ],
  },
];

if (initAdmin('config')) start();

// ---------- values: stored form <-> shown form ----------

function shown(field, value) {
  if (field.kind === 'percent') return String(value / 100);
  if (field.kind === 'rupees') return String(value / 100);
  return String(value);
}

function describe(field, value) {
  if (field.kind === 'percent') return `${(value / 100).toLocaleString('en-IN', { maximumFractionDigits: 2 })}%`;
  if (field.kind === 'rupees') return formatPaise(value);
  if (field.unit === 'count') return value.toLocaleString('en-IN');
  return `${value.toLocaleString('en-IN')} ${field.unit}`;
}

// The typed value as stored, or an error message.
function parse(field, text) {
  const value = text.trim().replace(/[₹,%\s]/g, '');
  if (field.kind === 'percent') {
    if (!/^\d{1,3}(\.\d{1,2})?$/.test(value) || Number(value) > 100) return { error: 'Enter a percentage from 0 to 100, with at most two decimals.' };
    return { value: Math.round(Number(value) * 100) };
  }
  if (field.kind === 'rupees') {
    if (!/^\d+(\.\d{1,2})?$/.test(value)) return { error: 'Enter an amount in rupees, such as 100 or 99.50.' };
    const paise = Math.round(Number(value) * 100);
    if (field.max !== undefined && paise > field.max) return { error: `At most ${formatPaise(field.max)}.` };
    return { value: paise };
  }
  if (!/^\d+$/.test(value)) return { error: 'Enter a whole number.' };
  const number = Number(value);
  if (field.min !== undefined && number < field.min) return { error: `At least ${field.min}.` };
  if (field.max !== undefined && number > field.max) return { error: `At most ${field.max}.` };
  return { value: number };
}

function start() {
  const page = frame();
  const form = document.querySelector('[data-config-form]');
  let items = {};
  const inputs = new Map(); // "group.key" or "key" -> {field, input, message}

  const path = (group, field) => (group ? `${group}.${field.key}` : field.key);
  const current = (group, field) => (group ? items[group].value[field.key] : items[field.key].value);
  const fallback = (group, field) => (group ? items[group].default[field.key] : items[field.key].default);

  function meta(key) {
    const item = items[key];
    return item.stored ? `Changed ${formatDateTime(item.updated_at)}` : 'Using the default';
  }

  function useDefault(key, title) {
    return async () => {
      const done = await confirmAction({
        title: `Put “${title}” back to the default?`,
        text: 'It applies from the next booking on.',
        confirmLabel: 'Use the default',
        onConfirm: () => apiAuthed('PUT', '/admin/config', { body: { values: { [key]: null } } }),
      });
      if (!done) return;
      toast('Default restored');
      draw(done.items);
      form.querySelector('[data-save]').focus();
    };
  }

  function fieldBox(group, field) {
    const id = `cfg-${path(group, field).replace('.', '-')}`;
    const box = element('div', 'field');
    const label = element('label', 'field__label', field.label);
    label.htmlFor = id;
    const unit = field.kind === 'percent' ? '%' : field.kind === 'rupees' ? '₹' : field.unit === 'count' ? '' : field.unit;
    const hint = element('p', 'field__hint', `${unit ? `In ${unit}. ` : ''}Default ${describe(field, fallback(group, field))}.${field.hint ? ` ${field.hint}` : ''}`);
    hint.id = `${id}-hint`;
    const input = element('input', 'input');
    input.id = id;
    input.inputMode = field.kind ? 'decimal' : 'numeric';
    input.autocomplete = 'off';
    input.value = shown(field, current(group, field));
    const message = element('p', 'field__message field__message--error');
    message.id = `${id}-message`;
    input.setAttribute('aria-describedby', `${hint.id} ${message.id}`);
    input.addEventListener('input', () => {
      message.textContent = '';
      input.removeAttribute('aria-invalid');
      status();
    });
    box.append(label, hint, input, message);
    inputs.set(path(group, field), { group, field, input, message });
    return box;
  }

  function groupBox(spec) {
    const set = element('fieldset', 'config-group');
    set.append(element('legend', '', spec.title));
    if (spec.text) set.append(element('p', 'config-group__text', spec.text));
    const fields = element('div', 'config-fields');
    for (const field of spec.fields) {
      const box = fieldBox(spec.group, field);
      if (!spec.group) {
        const line = element('p', 'config-meta', meta(field.key));
        if (items[field.key].stored) {
          const reset = element('button', 'text-button', 'Use the default');
          reset.type = 'button';
          reset.setAttribute('aria-label', `Use the default for ${field.label}`);
          reset.addEventListener('click', useDefault(field.key, field.label));
          line.append(' · ', reset);
        }
        box.append(line);
      }
      fields.append(box);
    }
    set.append(fields);
    if (spec.group) {
      const line = element('p', 'config-meta', meta(spec.group));
      if (items[spec.group].stored) {
        const reset = element('button', 'text-button', 'Use the defaults');
        reset.type = 'button';
        reset.setAttribute('aria-label', `Use the defaults for ${spec.title}`);
        reset.addEventListener('click', useDefault(spec.group, spec.title));
        line.append(' · ', reset);
      }
      set.append(line);
    }
    return set;
  }

  // What the form would change: {values to send, lines describing them, first invalid input}.
  function changes({ showErrors }) {
    const values = {};
    const lines = [];
    let invalid = null;
    for (const spec of GROUPS) {
      const next = spec.group ? { ...items[spec.group].value } : null;
      let groupChanged = false;
      for (const field of spec.fields) {
        const { input, message } = inputs.get(path(spec.group, field));
        const parsed = parse(field, input.value);
        if (parsed.error) {
          if (showErrors) {
            message.textContent = parsed.error;
            input.setAttribute('aria-invalid', 'true');
          }
          invalid = invalid || input;
          continue;
        }
        const before = current(spec.group, field);
        if (parsed.value === before) continue;
        lines.push(`${spec.group ? `${spec.title}: ` : ''}${field.label}: ${describe(field, before)} → ${describe(field, parsed.value)}`);
        if (spec.group) {
          next[field.key] = parsed.value;
          groupChanged = true;
        } else {
          values[field.key] = parsed.value;
        }
      }
      if (groupChanged) values[spec.group] = next;
    }
    return { values, lines, invalid };
  }

  function status() {
    const { lines } = changes({ showErrors: false });
    form.querySelector('[data-changes]').textContent = lines.length ? `${plural(lines.length, 'change')} not saved yet` : 'No changes';
  }

  function draw(list) {
    items = Object.fromEntries(list.map((item) => [item.key, item]));
    inputs.clear();
    const bar = element('div', 'config-bar');
    const save = element('button', 'button', 'Save changes');
    save.type = 'submit';
    save.dataset.save = '';
    const changed = element('p', 'muted', 'No changes');
    changed.dataset.changes = '';
    changed.setAttribute('role', 'status');
    bar.append(save, changed);
    form.replaceChildren(...GROUPS.map(groupBox), bar);
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const { values, lines, invalid } = changes({ showErrors: true });
    if (invalid) {
      invalid.focus();
      return;
    }
    if (!lines.length) {
      toast('Nothing has changed');
      return;
    }
    const list = element('ul', 'admin-change-list');
    list.append(...lines.map((line) => element('li', '', line)));
    const saved = await confirmAction({
      title: `Save ${plural(lines.length, 'change')}?`,
      text: lines.length === 1
        ? 'It applies from the next booking on, and is recorded in the audit log.'
        : 'They apply from the next booking on, and are recorded in the audit log.',
      content: [list],
      confirmLabel: 'Save',
      onConfirm: () => apiAuthed('PUT', '/admin/config', { body: { values } }),
    });
    if (!saved) return;
    toast('Settings saved');
    draw(saved.items);
    form.querySelector('[data-save]').focus();
  });

  apiAuthed('GET', '/admin/config')
    .then((config) => {
      draw(config.items);
      page.show();
    })
    .catch((error) => page.fail(error));
}
