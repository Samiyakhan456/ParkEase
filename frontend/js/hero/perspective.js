// Floor perspective of the hero scene: the same pinhole camera that was fitted to
// the reference photo and used to draw the bay markings (scripts/hero/).
import { CAMERA, CAR } from './scene-geometry.js';

const { focal, pitch, height } = CAMERA;
const [principalU, principalV] = CAMERA.principal;
const cosPitch = Math.cos(pitch);
const sinPitch = Math.sin(pitch);

/**
 * Project a point on the floor (x, z in metres) into photo units.
 * @returns {{u: number, v: number, depth: number}}
 */
export function projectFloorPoint(x, z) {
  const yCam = -height * cosPitch + z * sinPitch;
  const depth = height * sinPitch + z * cosPitch;
  return {
    u: principalU + (focal * x) / depth,
    v: principalV - (focal * yCam) / depth,
    depth,
  };
}

const parked = projectFloorPoint(CAR.centre[0], CAR.centre[1]);

/**
 * The car's on-screen pose after driving `distance` metres straight ahead
 * (out of the bay, towards the aisle on the viewer's left).
 * @returns {{du: number, dv: number, scale: number}} offset of the car's ground
 *   anchor in photo units, and its size relative to the parked car.
 */
export function poseAfter(distance) {
  const point = projectFloorPoint(
    CAR.centre[0] + CAR.heading[0] * distance,
    CAR.centre[1] + CAR.heading[1] * distance,
  );
  return {
    du: point.u - parked.u,
    dv: point.v - parked.v,
    scale: parked.depth / point.depth,
  };
}
