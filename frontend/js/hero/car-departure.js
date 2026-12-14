// The hero's car pulls out of its bay and drives out of the scene.
//
// The car is backed in, nose out. It switches its headlights on, settles on its
// suspension, then accelerates straight ahead along its own heading. Position and
// size come from the floor perspective of the photo, so it grows as it nears the
// camera and leaves past the scene's left edge instead of fading or sliding flat.
import { CAR } from './scene-geometry.js';
import { poseAfter } from './perspective.js';

const PRE_ROLL_MS = 450; // headlights on + engine settle before the car moves
const MIN_DRIVE_MS = 1800;
const MAX_DRIVE_MS = 2800;
const SAMPLES = 48; // keyframes along the path (perspective is not linear)
const EXIT_MARGIN_PX = 24; // the car must be this far past the scene edge
const MAX_DISTANCE_M = 40;

// Speed profile: constant acceleration for the first ACCEL share of the drive,
// then constant speed. Normalised so that travelled(1) === 1.
const ACCEL = 0.55;
const ACCEL_RATE = 1 / (ACCEL * (1 - ACCEL / 2));
function travelled(t) {
  if (t < ACCEL) return 0.5 * ACCEL_RATE * t * t;
  return 0.5 * ACCEL_RATE * ACCEL * ACCEL + ACCEL_RATE * ACCEL * (t - ACCEL);
}

const { sprite } = CAR;
const anchorInSprite = CAR.anchor[0] - sprite.x; // photo units from sprite left edge
const reachRight = sprite.width - anchorInSprite; // anchor to the car's rear extent

/**
 * @param {object} parts
 * @param {HTMLElement} parts.scene  clipping box the car must leave
 * @param {HTMLElement} parts.car    the car rig (sprite box)
 * @param {HTMLElement} parts.body   car body inside the rig (pitches on take-off)
 * @param {HTMLElement[]} parts.headlights
 */
export function createCarDeparture({ scene, car, body, headlights }) {
  let departure = null;
  let running = [];

  /** Metres the car must drive until its rear is past the scene's left edge. */
  function exitDistance() {
    const unit = car.offsetWidth / sprite.width; // CSS px per photo unit
    const anchorPx = car.getBoundingClientRect().left + anchorInSprite * unit;
    const limit = scene.getBoundingClientRect().left - EXIT_MARGIN_PX;
    for (let d = 0; d <= MAX_DISTANCE_M; d += 0.05) {
      const { du, scale } = poseAfter(d);
      if (anchorPx + (du + reachRight * scale) * unit < limit) return d;
    }
    return MAX_DISTANCE_M;
  }

  function driveKeyframes(distance) {
    const frames = [];
    for (let i = 0; i <= SAMPLES; i += 1) {
      const { du, dv, scale } = poseAfter(distance * travelled(i / SAMPLES));
      const x = ((du / sprite.width) * 100).toFixed(3);
      const y = ((dv / sprite.height) * 100).toFixed(3);
      frames.push({ transform: `translate(${x}%, ${y}%) scale(${scale.toFixed(4)})` });
    }
    return frames;
  }

  function bodyKeyframes(total, drive) {
    const at = (ms) => ms / total;
    const pose = (lift, pitchDeg) => `translateY(${lift}%) rotate(${pitchDeg}deg)`;
    return [
      { offset: 0, transform: pose(0, 0) },
      { offset: at(120), transform: pose(0.7, 0) }, // engine catches
      { offset: at(380), transform: pose(0, 0) },
      { offset: at(PRE_ROLL_MS + drive * 0.25), transform: pose(0, 0.45) }, // nose lifts as it pulls away
      { offset: at(PRE_ROLL_MS + drive * 0.6), transform: pose(0, 0) },
      { offset: 1, transform: pose(0, 0) },
    ];
  }

  /**
   * Run the departure once. Resolves when the car has completely left the scene;
   * later calls return the same promise.
   * @returns {Promise<void>}
   */
  function play() {
    if (departure) return departure;

    const distance = exitDistance();
    const drive = Math.min(MAX_DRIVE_MS, Math.max(MIN_DRIVE_MS, 1300 + 140 * distance));
    const total = PRE_ROLL_MS + drive;

    const animations = [
      car.animate(driveKeyframes(distance), {
        duration: drive,
        delay: PRE_ROLL_MS,
        easing: 'linear', // speed profile is baked into the keyframes
        fill: 'forwards',
      }),
      body.animate(bodyKeyframes(total, drive), { duration: total, easing: 'ease-in-out', fill: 'forwards' }),
      ...headlights.map((light) =>
        light.animate(
          [{ opacity: 0 }, { opacity: 0.9, offset: 0.3 }, { opacity: 0.35, offset: 0.45 }, { opacity: 1 }],
          { duration: PRE_ROLL_MS, easing: 'ease-out', fill: 'forwards' },
        ),
      ),
    ];

    running = animations;
    departure = Promise.all(animations.map((animation) => animation.finished)).then(() => {
      car.classList.add('is-departed'); // the bay stays empty
      animations.forEach((animation) => animation.cancel());
    });
    return departure;
  }

  /** Park the car again (the page came back from the browser's back-forward cache). */
  function reset() {
    running.forEach((animation) => animation.cancel());
    running = [];
    car.classList.remove('is-departed');
    departure = null;
  }

  return { play, reset };
}
