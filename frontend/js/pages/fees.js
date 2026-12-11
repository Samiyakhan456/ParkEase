// fees.html: what drivers and hosts pay, from the current platform settings
// (GET /config/public; DECISIONS D86, F10). The HTML holds the sentences; the numbers go into
// their [data-fee] slots through textContent. If the settings cannot be loaded, the terms are
// hidden rather than shown with guessed numbers.
import { initLayout } from '../layout.js';
import { apiGet } from '../api.js';
import { formatPaise, plural } from '../format.js';
import { pageState } from '../ui.js';

initLayout();

const main = document.querySelector('[data-fees]');
const terms = document.querySelector('[data-terms]');
const problem = document.querySelector('[data-problem]');

const percent = (bps) => `${Number((bps / 100).toFixed(2))}%`;

function values(config) {
  const { booking, hosting } = config;
  const { cancellation, overstay } = booking;
  return {
    hold: plural(booking.hold_minutes, 'minute'),
    fullRefund: plural(cancellation.full_refund_hours_before, 'hour'),
    partialRefund: percent(cancellation.partial_refund_bps),
    grace: plural(overstay.grace_minutes, 'minute'),
    blockFee: formatPaise(overstay.fee_per_block_paise),
    block: plural(overstay.block_minutes, 'minute'),
    commission: percent(hosting.commission_bps),
    hostEarns: percent(10_000 - hosting.commission_bps),
    minPayout: formatPaise(hosting.min_payout_paise),
    lateFeeShare: percent(hosting.late_fee_host_share_bps),
  };
}

async function load() {
  main.setAttribute('aria-busy', 'true');
  problem.replaceChildren();
  problem.hidden = true;
  try {
    const filled = values(await apiGet('/config/public'));
    for (const slot of document.querySelectorAll('[data-fee]')) {
      slot.textContent = filled[slot.dataset.fee] ?? '';
    }
    terms.hidden = false;
  } catch {
    terms.hidden = true;
    problem.append(pageState({
      title: 'We could not load the current fees',
      text: 'Check your connection and try again.',
      actions: [{ label: 'Try again', onClick: load }],
      tone: 'error',
    }));
    problem.hidden = false;
  } finally {
    main.setAttribute('aria-busy', 'false');
  }
}

load();
