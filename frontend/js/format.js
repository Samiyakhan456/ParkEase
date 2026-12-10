// Display formatting (spec 15.1): money arrives in paise, distances in metres.

const wholeRupees = new Intl.NumberFormat('en-IN', {
  style: 'currency', currency: 'INR', minimumFractionDigits: 0, maximumFractionDigits: 0,
});
const rupeesAndPaise = new Intl.NumberFormat('en-IN', {
  style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2,
});

export function formatPaise(paise) {
  return (paise % 100 === 0 ? wholeRupees : rupeesAndPaise).format(paise / 100);
}

export function formatDistance(metres) {
  if (metres < 10) return 'under 10 m';
  if (metres < 1000) return `${Math.round(metres / 10) * 10} m`;
  if (metres < 10_000) return `${(metres / 1000).toFixed(1).replace(/\.0$/, '')} km`;
  return `${Math.round(metres / 1000)} km`;
}

export const UNITS = { HOURLY: 'hour', DAILY: 'day', MONTHLY: 'month' };

const RATE_FIELDS = [
  ['HOURLY', 'price_hourly_paise'],
  ['DAILY', 'price_daily_paise'],
  ['MONTHLY', 'price_monthly_paise'],
];

// The rate a listing shows: the chosen booking type's, or its first offered rate.
export function displayRate(listing, bookingType = '') {
  for (const [type, field] of RATE_FIELDS) {
    if ((!bookingType || bookingType === type) && listing[field] != null) {
      return { paise: listing[field], unit: UNITS[type], type };
    }
  }
  return null;
}

export function offeredRates(listing) {
  return RATE_FIELDS.filter(([, field]) => listing[field] != null)
    .map(([type, field]) => ({ type, unit: UNITS[type], paise: listing[field] }));
}

export const TYPE_LABELS = { OPEN: 'Open', COVERED: 'Covered', UNDERGROUND: 'Underground' };

export const VEHICLE_LABELS = { BIKE: 'Bike', CAR: 'Car', SUV: 'SUV', VAN: 'Van' };

export const FEATURE_LABELS = {
  CCTV: 'CCTV',
  LIGHTING: 'Lighting',
  SECURITY: 'Security',
  GUARD: 'Guard',
  GATED_ACCESS: 'Gated access',
  EV_CHARGING: 'EV charging',
  COVERED: 'Covered',
};

export function plural(count, one, many = `${one}s`) {
  return `${count.toLocaleString('en-IN')} ${count === 1 ? one : many}`;
}
