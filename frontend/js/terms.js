// A booking's snapshotted terms (BOOK-R7) in plain words, for the booking panel and checkout.
import { formatPaise, plural } from './format.js';
import { formatDateTime } from './time.js';

function percent(bps) {
  return `${(bps / 100).toLocaleString('en-IN', { maximumFractionDigits: 2 })}%`;
}

export function cancellationText(terms) {
  const sentences = [];
  const partial = terms.partial_refund_bps;
  if (new Date(terms.full_refund_until) > new Date()) {
    sentences.push(`Full refund if you cancel by ${formatDateTime(terms.full_refund_until)}.`);
    sentences.push(partial > 0
      ? `${percent(partial)} refund if you cancel after that, before the start.`
      : 'No refund after that.');
  } else if (partial > 0) {
    sentences.push(`${percent(partial)} refund if you cancel before the start.`);
  }
  sentences.push('No refund once the booking has started.');
  return sentences.join(' ');
}

export function overstayText(terms) {
  return `You have ${plural(terms.grace_minutes, 'minute')} of grace after the end time. `
    + `After that, ${formatPaise(terms.fee_per_block_paise)} for every `
    + `${plural(terms.block_minutes, 'minute')} or part of it.`;
}
