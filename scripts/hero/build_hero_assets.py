#!/usr/bin/env python3
"""Build the ParkEase hero scene assets from the reference car photo.

All geometry is measured in *photo units*: pixels of the 736 x 736 reference
photo ("CAR BACKGROUND.jpg"). A larger version of the same photo can be used
as input; it is mapped back onto this frame, so the page needs no changes.

Outputs (paths relative to the repository root):
  frontend/assets/img/hero/car-blue.webp       car cut-out at 2 px per photo unit
  frontend/assets/img/hero/studio-plate.webp   the studio backdrop with the car removed
                                               (no longer used by the page: the hero now has a daytime
                                               sky and concrete, see build_sky_assets.py)
  frontend/assets/img/hero/bay-markings.svg    parking-bay lines in the photo's perspective
  frontend/js/hero/scene-geometry.js           camera + car constants for the animation

Usage (from the repository root):
  swift scripts/hero/cutout_car.swift "CAR BACKGROUND.jpg" /tmp/car-cutout.png
  python3 scripts/hero/build_hero_assets.py "CAR BACKGROUND.jpg" /tmp/car-cutout.png

Requires numpy, scipy and Pillow (with WebP support).
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.linalg import cg

ROOT = Path(__file__).resolve().parents[2]
OUT_IMG = ROOT / "frontend/assets/img/hero"
OUT_JS = ROOT / "frontend/js/hero/scene-geometry.js"

FRAME = 736  # reference frame size (photo units)

# --- Camera fitted to the photo -------------------------------------------------
# The two visible tyre contact points fix the car's long axis; the bumper's lower
# edge fixes the lateral direction. The eye-level horizon sits at roof height.
PRINCIPAL = np.array([368.0, 368.0])
HORIZON_V = 295.0
LATERAL_VP_U = -1600.0
CONTACT_FRONT = np.array([360.0, 524.0])  # near-side front tyre
CONTACT_REAR = np.array([617.0, 482.0])  # near-side rear tyre
FLOOR_V = 422  # floor/wall junction of the studio backdrop

# --- Real-world dimensions (metres) ---------------------------------------------
WHEELBASE, TRACK = 2.85, 1.60
REAR_OVERHANG = 1.05
BAY_W, BAY_L, LINE_W = 2.60, 5.40, 0.12
BACK_GAP = 0.35  # distance from rear bumper to the bay's back line (car is backed in)

# --- Output framing -------------------------------------------------------------
CANVAS = (-320, -240, 1056, 900)  # plate extent in photo units: x0, y0, x1, y1
SPRITE_PAD = 4  # photo units around the car's bounding box
SPRITE_SCALE = 2  # output px per photo unit for the car sprite
BG = np.array([4, 6, 10], dtype=np.float64)  # --color-bg (#04060A)


class Camera:
    """Pinhole camera above a flat floor; ground points are (x, z) in metres."""

    def __init__(self) -> None:
        slope = (CONTACT_REAR[1] - CONTACT_FRONT[1]) / (CONTACT_REAR[0] - CONTACT_FRONT[0])
        vp_long = np.array([CONTACT_FRONT[0] + (HORIZON_V - CONTACT_FRONT[1]) / slope, HORIZON_V])
        vp_lat = np.array([LATERAL_VP_U, HORIZON_V])
        # Vanishing points of perpendicular floor directions satisfy (a-p).(b-p) = -f^2.
        self.f = math.sqrt(-float(np.dot(vp_long - PRINCIPAL, vp_lat - PRINCIPAL)))
        self.pitch = math.atan((PRINCIPAL[1] - HORIZON_V) / self.f)
        self.height = 1.0
        a, b = self.to_ground(CONTACT_FRONT), self.to_ground(CONTACT_REAR)
        self.height = WHEELBASE / float(np.linalg.norm(b - a))  # metric scale from the wheelbase

    def to_ground(self, uv: np.ndarray) -> np.ndarray:
        x = (uv[0] - PRINCIPAL[0]) / self.f
        y = (uv[1] - PRINCIPAL[1]) / self.f
        c, s = math.cos(self.pitch), math.sin(self.pitch)
        d = np.array([x, -y * c - s, -y * s + c])
        t = self.height / -d[1]
        return np.array([d[0] * t, d[2] * t])

    def project(self, ground: np.ndarray, y: float = 0.0) -> np.ndarray:
        c, s = math.cos(self.pitch), math.sin(self.pitch)
        yv = y - self.height
        yc = yv * c + ground[1] * s
        zc = -yv * s + ground[1] * c
        return np.array([PRINCIPAL[0] + self.f * ground[0] / zc, PRINCIPAL[1] - self.f * yc / zc])


def car_pose(cam: Camera) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    front, rear = cam.to_ground(CONTACT_FRONT), cam.to_ground(CONTACT_REAR)
    heading = (front - rear) / np.linalg.norm(front - rear)
    right = np.array([heading[1], -heading[0]])
    if right[1] < 0:  # the car's right side faces away from the camera
        right = -right
    centre = (front + rear) / 2 + right * TRACK / 2
    return centre, heading, right


# --- Car sprite -----------------------------------------------------------------
def build_car_sprite(cutout: Image.Image) -> tuple[int, int, int, int]:
    # Bounding box in photo units, measured on the full-resolution alpha.
    full = np.asarray(cutout.convert("RGBA"))[..., 3] > 8
    ys, xs = np.nonzero(full)
    k = cutout.width / FRAME
    x0 = max(0, math.floor(xs.min() / k) - SPRITE_PAD)
    y0 = max(0, math.floor(ys.min() / k) - SPRITE_PAD)
    x1 = min(FRAME, math.ceil((xs.max() + 1) / k) + SPRITE_PAD)
    y1 = min(FRAME, math.ceil((ys.max() + 1) / k) + SPRITE_PAD)

    # Resample with premultiplied alpha so edges do not pick up dark fringes.
    src = np.asarray(cutout.convert("RGBA")).astype(np.float64) / 255
    crop = src[round(y0 * k):round(y1 * k), round(x0 * k):round(x1 * k)]
    size = ((x1 - x0) * SPRITE_SCALE, (y1 - y0) * SPRITE_SCALE)
    alpha = crop[..., 3]
    channels = [crop[..., c] * alpha for c in range(3)] + [alpha]
    resized = [np.asarray(Image.fromarray(ch.astype(np.float32), "F").resize(size, Image.LANCZOS))
               for ch in channels]
    a = np.clip(resized[3], 0, 1)
    rgb = np.stack([np.where(a > 1e-4, resized[c] / np.maximum(a, 1e-4), 0) for c in range(3)], -1)
    rgb_img = Image.fromarray((np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
    rgb_img = rgb_img.filter(ImageFilter.UnsharpMask(radius=1.4, percent=45, threshold=2))
    sprite = rgb_img.convert("RGBA")
    sprite.putalpha(Image.fromarray((a * 255 + 0.5).astype(np.uint8), "L"))
    sprite.save(OUT_IMG / "car-blue.webp", "WEBP", quality=92, method=6, alpha_quality=100)
    return x0, y0, x1 - x0, y1 - y0


# --- Studio plate (backdrop with the car and its reflection removed) -------------
def harmonic_fill(img: np.ndarray, hole: np.ndarray, region: np.ndarray) -> np.ndarray:
    """Fill `hole` pixels inside `region` with the smooth (harmonic) interpolation of
    the surrounding known pixels of the same region. Region borders are treated as
    free (Neumann) edges, so the floor never bleeds into the wall and vice versa."""
    target = hole & region
    idx = -np.ones(hole.shape, dtype=np.int64)
    ys, xs = np.nonzero(target)
    idx[ys, xs] = np.arange(len(ys))
    n = len(ys)
    rows, cols, vals = [], [], []
    rhs = np.zeros((n, 3))
    diag = np.zeros(n)
    h, w = hole.shape
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        ny, nx = ys + dy, xs + dx
        inside = (ny >= 0) & (ny < h) & (nx >= 0) & (nx < w)
        ny_c, nx_c = np.clip(ny, 0, h - 1), np.clip(nx, 0, w - 1)
        same = inside & region[ny_c, nx_c]
        diag += same
        unknown = same & (idx[ny_c, nx_c] >= 0)
        known = same & ~unknown
        rows.append(np.nonzero(unknown)[0])
        cols.append(idx[ny_c, nx_c][unknown])
        vals.append(-np.ones(unknown.sum()))
        rhs[known] += img[ny_c[known], nx_c[known]]
    rows.append(np.arange(n))
    cols.append(np.arange(n))
    vals.append(diag)
    lap = csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(n, n))
    out = img.copy()
    # Initial guess: normalised-convolution estimate (speeds up convergence).
    known_mask = (~hole & region).astype(np.float64)
    wsum = ndimage.gaussian_filter(known_mask, 40) + 1e-9
    for c in range(3):
        guess = ndimage.gaussian_filter(img[..., c] * known_mask, 40) / wsum
        sol, _ = cg(lap, rhs[:, c], x0=guess[ys, xs], rtol=1e-7, maxiter=6000)
        out[ys, xs, c] = sol
    return out


def smooth_in_region(img: np.ndarray, region: np.ndarray, sigma: float) -> np.ndarray:
    m = region.astype(np.float64)
    wsum = ndimage.gaussian_filter(m, sigma) + 1e-9
    out = img.copy()
    for c in range(3):
        out[..., c] = np.where(region, ndimage.gaussian_filter(img[..., c] * m, sigma) / wsum, img[..., c])
    return out


def smoothstep(x: np.ndarray, a: float, b: float) -> np.ndarray:
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def build_plate(photo: Image.Image, cutout: Image.Image) -> None:
    img = np.asarray(photo.convert("RGB").resize((FRAME, FRAME), Image.LANCZOS)).astype(np.float64)
    alpha = np.asarray(cutout.convert("RGBA").resize((FRAME, FRAME), Image.LANCZOS))[..., 3] / 255
    car = alpha > 0.03

    # The floor reflection mirrors the car about its tyre-contact line.
    slope = (CONTACT_REAR[1] - CONTACT_FRONT[1]) / (CONTACT_REAR[0] - CONTACT_FRONT[0])
    ys, xs = np.nonzero(car)
    mirrored = np.round(2 * (CONTACT_FRONT[1] + slope * (xs - CONTACT_FRONT[0])) - ys).astype(int)
    keep = (mirrored >= 0) & (mirrored < FRAME)
    reflection = np.zeros_like(car)
    reflection[mirrored[keep], xs[keep]] = True
    reflection = ndimage.binary_closing(reflection, iterations=3)
    hole = ndimage.binary_dilation(car, iterations=10) | ndimage.binary_dilation(reflection, iterations=24)

    v_idx, u_idx = np.mgrid[0:FRAME, 0:FRAME]
    wall, floor = v_idx < FLOOR_V, v_idx >= FLOOR_V
    # Contact shadows and reflections spread wider than the silhouette: rebuild the
    # whole floor strip under the car from the clean floor on either side of it.
    hole |= floor & (u_idx >= 60) & (u_idx <= 730)
    plate = harmonic_fill(img, hole, wall)
    plate = harmonic_fill(plate, hole, floor)
    # The backdrop carries no detail, only light: smooth each region (keeping the
    # floor/wall junction sharp) so fills blend seamlessly and JPEG noise does not
    # show when the plate is scaled up; then soften the junction a hair, as in the photo.
    plate = smooth_in_region(plate, wall, 16)
    plate = smooth_in_region(plate, floor, 12)
    plate = ndimage.gaussian_filter(plate, sigma=(0.7, 0.7, 0))

    # Extend to the canvas and fade into the page background.
    x0, y0, x1, y1 = CANVAS
    pad = ((-y0, y1 - FRAME), (-x0, x1 - FRAME), (0, 0))
    ext = np.pad(plate, pad, mode="edge")
    v, u = np.mgrid[y0:y1, x0:x1].astype(np.float64)
    fade = (smoothstep(u, x0, 40) * smoothstep(v, y0, 60)
            * smoothstep(-u, -x1, -800) * smoothstep(-v, -y1, -700))
    out = BG + (ext - BG) * fade[..., None]
    out += np.random.default_rng(7).uniform(-0.5, 0.5, out.shape)  # dither against banding
    Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8), "RGB").save(
        OUT_IMG / "studio-plate.webp", "WEBP", quality=90, method=6)


# --- Bay markings -----------------------------------------------------------------
# Paint lit by the studio lights from the right, as in the reference photo.
STUDIO_PAINT = """
      <stop offset="0" stop-color="#C6D6EA" stop-opacity="0"/>
      <stop offset="0.3" stop-color="#CFDDEE" stop-opacity="0.42"/>
      <stop offset="0.72" stop-color="#EAF2FA" stop-opacity="0.88"/>
      <stop offset="0.86" stop-color="#EEF4FA" stop-opacity="0.8"/>
      <stop offset="1" stop-color="#EEF4FA" stop-opacity="0"/>"""


def build_markings(cam: Camera, paint: str = STUDIO_PAINT) -> None:
    """Parking-bay lines; `paint` holds the <stop>s of the left-to-right paint gradient."""
    centre, heading, right = car_pose(cam)
    rear_axle = centre - heading * WHEELBASE / 2
    back = rear_axle - heading * (REAR_OVERHANG + BACK_GAP)

    def quad(p0: np.ndarray, along: np.ndarray, across: np.ndarray, length: float, width: float) -> str:
        pts = [p0, p0 + along * length, p0 + along * length + across * width, p0 + across * width]
        return " ".join(f"{u:.1f},{v:.1f}" for u, v in (cam.project(p) for p in pts))

    polys = []
    for k in range(-2, 4):  # side lines of the car's bay (k = 0, 1) and its neighbours
        offset = (k - 0.5) * BAY_W
        polys.append(quad(back + right * (offset - LINE_W / 2), heading, right, BAY_L, LINE_W))
    polys.append(quad(back + right * (-2.5 * BAY_W) - heading * LINE_W, right, heading, 6 * BAY_W, LINE_W))

    x0, y0, x1, y1 = CANVAS
    shapes = "\n    ".join(f'<polygon points="{p}"/>' for p in polys)
    # The pavement runs to the horizon, so the lines are only clipped there; their far
    # ends fade with distance (the depth mask).
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {y0} {x1 - x0} {y1 - y0}" preserveAspectRatio="none">
  <!-- Generated by scripts/hero/build_hero_assets.py. Units: pixels of the reference photo. -->
  <defs>
    <clipPath id="floor"><rect x="{x0}" y="{HORIZON_V + 1}" width="{x1 - x0}" height="{y1 - HORIZON_V - 1}"/></clipPath>
    <linearGradient id="paint" gradientUnits="userSpaceOnUse" x1="-220" y1="0" x2="1000" y2="0">{paint}
    </linearGradient>
    <linearGradient id="depth" gradientUnits="userSpaceOnUse" x1="0" y1="400" x2="0" y2="{y1 - 120}">
      <stop offset="0" stop-color="#fff" stop-opacity="0.3"/>
      <stop offset="0.2" stop-color="#fff" stop-opacity="0.85"/>
      <stop offset="0.38" stop-color="#fff"/>
      <stop offset="0.82" stop-color="#fff"/>
      <stop offset="1" stop-color="#fff" stop-opacity="0"/>
    </linearGradient>
    <mask id="fade" maskUnits="userSpaceOnUse" x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}">
      <rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="url(#depth)"/>
    </mask>
  </defs>
  <g clip-path="url(#floor)" mask="url(#fade)" fill="url(#paint)">
    {shapes}
  </g>
</svg>
"""
    (OUT_IMG / "bay-markings.svg").write_text(svg)


# --- Geometry module for the animation --------------------------------------------
def write_geometry(cam: Camera, sprite: tuple[int, int, int, int]) -> None:
    centre, heading, _ = car_pose(cam)
    anchor = cam.project(centre)
    x, y, w, h = sprite
    OUT_JS.write_text(f"""// Generated by scripts/hero/build_hero_assets.py. Do not edit by hand.
// Units: pixels of the 736 x 736 reference photo ("photo units"); ground is metres.

export const FRAME = {FRAME};

/** Pinhole camera fitted to the reference photo. */
export const CAMERA = Object.freeze({{
  focal: {cam.f:.3f},
  pitch: {cam.pitch:.6f},
  height: {cam.height:.4f},
  principal: Object.freeze([{PRINCIPAL[0]:.1f}, {PRINCIPAL[1]:.1f}]),
}});

/** The parked car: ground position, heading (front direction) and sprite box. */
export const CAR = Object.freeze({{
  centre: Object.freeze([{centre[0]:.4f}, {centre[1]:.4f}]),
  heading: Object.freeze([{heading[0]:.5f}, {heading[1]:.5f}]),
  anchor: Object.freeze([{anchor[0]:.2f}, {anchor[1]:.2f}]),
  sprite: Object.freeze({{ x: {x}, y: {y}, width: {w}, height: {h} }}),
}});

/** Extent of the studio plate and bay markings, in photo units. */
export const CANVAS = Object.freeze({{ x: {CANVAS[0]}, y: {CANVAS[1]}, width: {CANVAS[2] - CANVAS[0]}, height: {CANVAS[3] - CANVAS[1]} }});
""")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("photo", type=Path, help="reference car photo (CAR BACKGROUND.jpg)")
    parser.add_argument("cutout", type=Path, help="full-frame PNG from cutout_car.swift")
    args = parser.parse_args()

    photo, cutout = Image.open(args.photo), Image.open(args.cutout)
    if photo.size != cutout.size or photo.width != photo.height:
        raise SystemExit("photo and cut-out must be the same square size")
    OUT_IMG.mkdir(parents=True, exist_ok=True)
    cam = Camera()
    sprite = build_car_sprite(cutout)
    build_plate(photo, cutout)
    build_markings(cam)
    write_geometry(cam, sprite)
    print(f"camera f={cam.f:.1f} pitch={math.degrees(cam.pitch):.2f} deg height={cam.height:.2f} m")
    print(f"sprite box (photo units) x={sprite[0]} y={sprite[1]} w={sprite[2]} h={sprite[3]}")
    for name in ("car-blue.webp", "studio-plate.webp", "bay-markings.svg"):
        print(f"  {name}: {(OUT_IMG / name).stat().st_size / 1024:.1f} KB")


if __name__ == "__main__":
    main()
