// Landing page entry module.
// LET'S GET STARTED: the car drives out of its bay, and only once it has fully
// left the scene does the page move on to the next section.
import { createCarDeparture } from '../hero/car-departure.js';
import { initMenu } from '../menu.js';

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

function initHero() {
  const cta = document.querySelector('[data-hero-cta]');
  const scene = document.querySelector('[data-scene]');
  const car = document.querySelector('[data-car]');
  const body = document.querySelector('[data-car-body]');
  const headlights = [...document.querySelectorAll('[data-headlight]')];
  const nextSection = cta && document.querySelector(cta.getAttribute('href'));
  if (!cta || !scene || !car || !body || !nextSection) return;

  const nextHeading = nextSection.querySelector('[data-section-heading]') ?? nextSection;
  const departure = createCarDeparture({ scene, car, body, headlights });
  let busy = false;

  function goToNextSection() {
    nextSection.scrollIntoView({ behavior: reducedMotion.matches ? 'auto' : 'smooth', block: 'start' });
    nextHeading.focus({ preventScroll: true });
  }

  cta.addEventListener('click', async (event) => {
    event.preventDefault();
    if (busy) return; // ignore repeat clicks while the car is leaving
    busy = true;
    cta.setAttribute('aria-disabled', 'true');
    try {
      if (!reducedMotion.matches && typeof car.animate === 'function') {
        await departure.play();
      }
    } catch (error) {
      // The animation is decoration: never let it block the way forward.
      console.error('Car departure animation failed:', error);
    } finally {
      goToNextSection();
      cta.removeAttribute('aria-disabled');
      busy = false;
    }
  });
}

initHero();
initMenu(document.querySelector('.site-header'));
