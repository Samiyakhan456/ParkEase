// The landing page's line drawings of each kind of space ("The spaces", index.html), with the
// owner's blue car parked in it. Used where a listing has no photo (owner's choice, Gate 3).
// The car image is never recoloured.

const NS = 'http://www.w3.org/2000/svg';
const CAR_URL = new URL('../assets/img/hero/car-blue.webp', import.meta.url).href;

const DRAWINGS = {
  OPEN: {
    faint: ['M96 138V114M96 114c-8 0-12-6-10-12 1-5 5-8 10-8s9 3 10 8c2 6-2 12-10 12Z',
      'M150 138V104h44v34M150 116h44M160 104v-8h24v8'],
    detail: ['M26 46h34a7 7 0 0 0 0-14 9 9 0 0 0-16-5 7 7 0 0 0-11 5 7 7 0 0 0-7 14Z',
      'M54 138l-10 14M194 138l10 14M24 152h196'],
    main: ['M8 138h224M34 138V80M216 138V56M216 56h-12M199 56h9l-1.6 4h-5.8Z'],
    accent: [{ x: 23, y: 58, width: 22, height: 22, rx: 5 }, 'M31 75V63h4.4a3.4 3.4 0 0 1 0 6.8H31'],
    carX: 64,
  },
  COVERED: {
    faint: ['M58 132V62M206 132V62M40 132h182'],
    detail: ['M76 50l-8 10M108 50l-8 10M140 50l-8 10M172 50l-8 10M204 50l-8 10',
      'M54 138l-10 14M194 138l10 14M24 152h196'],
    main: ['M8 138h224M30 60h184l12-10H42ZM30 60v4h184v-4M44 138V64M200 138V64'],
    accent: ['M84 69h10M128 69h10M172 69h10'],
    carX: 64,
  },
  UNDERGROUND: {
    faint: ['M150 46V20h28v26M156 28h16M156 36h16M184 46V30h22v16M212 46V36h16v10M118 46V30M118 30c-6 0-9-4-7-9 1-3 4-5 7-5s6 2 7 5c2 5-1 9-7 9Z',
      'M126 58v80M208 58v80'],
    detail: ['M8 58l57.4 80'],
    main: ['M8 46h12M60 46h172M60 58h172M60 46v12M20 46l66 92h146'],
    accent: [{ x: 64, y: 62, width: 15, height: 15, rx: 3 },
      'M71.5 65.5v8M68.5 71l3 3 3-3M136 63h10M178 63h10M216 63h10'],
    carX: 100,
  },
};

function el(tag, attributes = {}, children = []) {
  const node = document.createElementNS(NS, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
  for (const child of children) node.append(child);
  return node;
}

function shape(spec) {
  return typeof spec === 'string' ? el('path', { d: spec }) : el('rect', spec);
}

// The soft shadow under the car, shared by every drawing on the page.
function ensureDefs() {
  if (document.getElementById('space-car-pool')) return;
  const defs = el('svg', { class: 'line-art-defs', width: 0, height: 0, 'aria-hidden': 'true', focusable: 'false' }, [
    el('defs', {}, [
      el('radialGradient', { id: 'space-car-pool' }, [
        el('stop', { offset: 0, 'stop-color': 'rgb(12 35 64)', 'stop-opacity': 0.16 }),
        el('stop', { offset: 1, 'stop-color': 'rgb(12 35 64)', 'stop-opacity': 0 }),
      ]),
      el('filter', { id: 'space-car-contact', x: '-50%', y: '-200%', width: '200%', height: '500%' }, [
        el('feGaussianBlur', { stdDeviation: 5 }),
      ]),
    ]),
  ]);
  document.body.prepend(defs);
}

export function spaceArt(parkingType) {
  ensureDefs();
  const drawing = DRAWINGS[parkingType] || DRAWINGS.OPEN;
  const layers = ['faint', 'detail', 'main', 'accent'].map(
    (layer) => el('g', { class: `l-${layer}` }, drawing[layer].map(shape)),
  );
  const car = el('svg', {
    x: drawing.carX, y: 87, width: 118, height: 52.67, viewBox: '0 0 569 254', overflow: 'visible',
  }, [
    el('g', { filter: 'url(#space-car-contact)', fill: 'rgb(6 10 16 / 0.7)' }, [
      el('ellipse', { cx: 247, cy: 246, rx: 44, ry: 6.5, transform: 'rotate(-9.3 247 246)' }),
      el('ellipse', { cx: 504, cy: 204, rx: 34, ry: 5.5, transform: 'rotate(-9.3 504 204)' }),
      el('ellipse', { cx: 84, cy: 223, rx: 26, ry: 4.5, transform: 'rotate(-9.3 84 223)' }),
    ]),
    el('image', { href: CAR_URL, width: 569, height: 254 }),
  ]);
  return el('svg', {
    class: 'line-art', viewBox: '0 0 240 160', 'aria-hidden': 'true', focusable: 'false',
  }, [
    ...layers,
    el('ellipse', { class: 'line-art__pool', cx: drawing.carX + 62, cy: 140, rx: 64, ry: 7 }),
    car,
  ]);
}
