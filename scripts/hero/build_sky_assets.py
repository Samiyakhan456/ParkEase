#!/usr/bin/env python3
"""Build the hero's daytime scenery: cloud bands cut from the owner's sky photos
(ParkEase/sky/*.jpg), light-concrete detail, film grain, and the parking-bay lines.
Only the camera fitted in build_hero_assets.py is reused, so the concrete and the
lines stay in the car photo's perspective.

The sky and ground *colours* are CSS gradients anchored to the horizon (see
css/pages/landing.css); these images add detail on top of them:

  frontend/assets/img/hero/sky-clouds-horizon.webp  cumulus banks standing on the horizon (tiles in x)
  frontend/assets/img/hero/sky-clouds-high.webp     a few loose clouds higher up (tiles in x)
  frontend/assets/img/hero/concrete.webp            concrete mottling, canvas-sized, alpha
  frontend/assets/img/hero/grain.webp               128 px dither tile against gradient banding
  frontend/assets/img/hero/bay-markings.svg         white parking-bay lines, clipped at the horizon

How the clouds are cut out: in each photo the clear sky is fitted with a smooth
colour field; a pixel's cloud coverage is how far its blueness falls short of that
sky, and the cloud colour is un-mixed from the sky behind it. The photos' frame
edges cut most clouds, so each cloud gets a soft, billowy mask on its cut sides,
and the banks are arranged so their remaining cut edges sit behind another cloud
or below the horizon. Two birds in "-5.jpg" are painted out.

Usage (from the repository root):
  python3 scripts/hero/build_sky_assets.py

Requires numpy, scipy, OpenCV (cv2) and Pillow (with WebP support). Output is deterministic.
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_hero_assets import CANVAS, HORIZON_V, OUT_IMG, PRINCIPAL, ROOT, Camera, build_markings, smoothstep  # noqa: E402

PHOTOS = ROOT / "sky"


def periodic_noise(h: int, w: int, beta: float, stretch: float, seed: int, lowcut: float = 0) -> np.ndarray:
    """Fractal noise that tiles seamlessly (built in the frequency domain), with a
    1/k^beta power spectrum. stretch > 1 makes features wider than they are tall;
    lowcut (cycles per tile width) removes the largest scales. Returned with zero
    mean and unit deviation."""
    rng = np.random.default_rng(seed)
    ky = np.fft.fftfreq(h)[:, None]
    kx = np.fft.rfftfreq(w)[None, :] * stretch
    k = np.hypot(kx, ky)
    k[0, 0] = 1.0
    amp = k ** (-beta / 2)
    if lowcut:
        amp *= 1 - np.exp(-((k * w / lowcut) ** 2))
    amp[0, 0] = 0.0
    spectrum = amp * np.exp(1j * rng.uniform(0, 2 * np.pi, amp.shape))
    n = np.fft.irfft2(spectrum, s=(h, w))
    return (n - n.mean()) / n.std()


def save_rgba(rgb: np.ndarray, alpha: np.ndarray, name: str, **webp) -> None:
    rgb8 = np.clip(rgb + 0.5, 0, 255).astype(np.uint8)
    a8 = np.clip(alpha * 255 + 0.5, 0, 255).astype(np.uint8)
    img = Image.fromarray(np.dstack([rgb8, a8]), "RGBA")
    img.save(OUT_IMG / name, "WEBP", method=6, **webp)


# --- Clouds from the photos ----------------------------------------------------------
Matte = tuple[np.ndarray, np.ndarray]  # (cloud colour, 0..255 float RGB; coverage, 0..1)
_mattes: dict[str, Matte] = {}


def cloud_matte(name: str) -> Matte:
    """Separate the clouds of one photo from its sky."""
    if name in _mattes:
        return _mattes[name]
    c = np.asarray(Image.open(PHOTOS / name).convert("RGB")).astype(np.float64)
    h, w, _ = c.shape
    mx, mn = c.max(-1), c.min(-1)
    sat = (mx - mn) / np.maximum(mx, 1)

    # Birds and other dark specks: paint them out from their surroundings.
    dark = ((mx < 90) & (c[..., 2] - c[..., 0] < 60)).astype(np.uint8)
    if dark.any():
        dark = cv2.dilate(dark, np.ones((7, 7), np.uint8))
        c = cv2.inpaint(c.astype(np.uint8), dark, 6, cv2.INPAINT_TELEA).astype(np.float64)

    # The clear sky, as a smooth colour field fitted to clearly blue pixels.
    blue = c[..., 2] - c[..., 0]
    sky = (sat > 0.5) & (blue > 0.75 * np.percentile(blue, 90))
    sky = cv2.erode(sky.astype(np.uint8), np.ones((9, 9), np.uint8)).astype(bool)
    yy, xx = np.mgrid[0:h, 0:w] / np.array([h, w])[:, None, None]
    basis = np.stack([np.ones_like(xx), xx, yy, xx * xx, yy * yy, xx * yy, yy ** 3, xx ** 3], -1)
    S = np.empty_like(c)
    for k in range(3):
        coef, *_ = np.linalg.lstsq(basis[sky], c[..., k][sky], rcond=None)
        S[..., k] = basis @ coef

    # Coverage: how far the pixel's blueness falls from the sky's towards white cloud.
    white = (sat < 0.1) & (mx > 215)
    ref = float(np.median(blue[white])) if white.any() else 8.0
    bS = S[..., 2] - S[..., 0]
    a = np.clip((bS - blue) / np.maximum(bS - ref, 1), 0, 1)
    a = smoothstep(cv2.GaussianBlur(a, (0, 0), 0.9), 0.05, 0.85)  # also hides JPEG blocks

    # Cloud colour un-mixed from the sky; thin edges borrow it from the solid cloud nearby.
    F = (c - (1 - a[..., None]) * S) / np.maximum(a, 1e-3)[..., None]
    wgt = a ** 2
    Fs = cv2.GaussianBlur(F * wgt[..., None], (0, 0), 6) / np.maximum(cv2.GaussianBlur(wgt, (0, 0), 6), 1e-4)[..., None]
    t = smoothstep(a, 0.2, 0.65)[..., None]
    F = np.clip(Fs * (1 - t) + F * t, 0, 255)

    # One neutral white balance for all photos: their brightest cloud becomes soft white.
    lum = F.mean(-1)
    solid = a > 0.97
    sel = solid & (lum > np.percentile(lum[solid], 80))
    F = np.clip(F * (np.array([243.0, 246.0, 250.0]) / np.median(F[sel], 0)), 96, 255)
    _mattes[name] = (F, a)
    return F, a


def _blur_noise(h: int, w: int, seed: int, sigma: float) -> np.ndarray:
    n = cv2.GaussianBlur(np.random.default_rng(seed).standard_normal((h, w)), (0, 0), sigma)
    return n / n.std()


def cloud(name: str, box: tuple[int, int, int, int], keep: list[tuple[int, int]] | None = None, *,
          flip: bool = False, feather: float = 12, wobble: float = 20, seed: int = 1) -> Matte:
    """Crop one cloud. `keep` (photo pixels) outlines the part to keep; its edge is
    pushed in and out by smooth noise so a cut through a cloud reads as a billowy
    cloud edge, then softened."""
    F, a = cloud_matte(name)
    x0, y0, x1, y1 = box
    F, a = F[y0:y1, x0:x1].copy(), a[y0:y1, x0:x1].copy()
    if keep is not None:
        h, w = a.shape
        m = np.zeros((h, w), np.uint8)
        cv2.fillPoly(m, [np.array([(x - x0, y - y0) for x, y in keep], np.int32)], 1)
        sd = cv2.distanceTransform(m, cv2.DIST_L2, 5) - cv2.distanceTransform(1 - m, cv2.DIST_L2, 5)
        sd += wobble * (0.6 * _blur_noise(h, w, seed, 14) + 0.4 * _blur_noise(h, w, seed + 1, 5))
        a *= smoothstep(sd, -feather, feather)
    if flip:
        F, a = F[:, ::-1], a[:, ::-1]
    return F, a


def cloud_band(name: str, w: int, h: int, placements: list[tuple[Matte, int, int, float]]) -> None:
    """Composite clouds, back to front, into a w x h strip that tiles in x. Each
    placement is (cloud, left x, height of its base above the strip's bottom, scale)."""
    premult = np.zeros((h, w, 3))
    cover = np.zeros((h, w))
    for (F, a), left, base, scale in placements:
        ch, cw = a.shape
        nh, nw = round(ch * scale), round(cw * scale)
        F = cv2.resize(F, (nw, nh), interpolation=cv2.INTER_AREA)
        a = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_AREA)
        top = h - base - nh
        r0, r1 = max(0, top), min(h, top + nh)
        F, a = F[r0 - top:r1 - top], a[r0 - top:r1 - top]
        cols = (np.arange(nw) + left) % w
        cover[r0:r1, cols] = a + cover[r0:r1, cols] * (1 - a)
        premult[r0:r1, cols] = F * a[..., None] + premult[r0:r1, cols] * (1 - a[..., None])
    rgb = premult / np.maximum(cover, 1e-4)[..., None]
    save_rgba(rgb, cover, name, quality=80, alpha_quality=100)


def build_clouds() -> None:
    # Cumulus banks; their bases are cut by the photo frame and will sit below the horizon.
    bank_bs = cloud("Blue Sky.jpg", (0, 690, 736, 1308),
                    [(-60, 1308), (-60, 1150), (60, 1060), (200, 860), (380, 690), (520, 690),
                     (620, 780), (690, 960), (720, 1308)], seed=3, wobble=22)
    bank_5 = cloud(" -5.jpg", (80, 790, 736, 1351),
                   [(60, 1351), (60, 780), (500, 780), (640, 860), (760, 900), (760, 1351)], seed=5, wobble=22)
    # The tall tower in "-6.jpg" is cut on its right; mirrored, it stands behind the
    # "-5" bank with its natural edge facing out.
    tower_6 = cloud(" -6.jpg", (150, 320, 736, 1308), flip=True)
    field_4 = cloud(" -4.jpg", (0, 1040, 736, 1308),
                    [(30, 1308), (30, 1060), (700, 1060), (700, 1308)], feather=14, seed=13)
    # Loose clouds for the higher layer.
    puff_a = cloud(" -4.jpg", (90, 700, 700, 1060),
                   [(95, 900), (110, 815), (260, 800), (380, 760), (540, 712), (610, 760), (690, 900),
                    (690, 1000), (600, 1048), (300, 1048), (200, 960), (95, 930)], feather=10, wobble=14, seed=9)
    puff_b = cloud(" -4.jpg", (100, 10, 370, 305),
                   [(150, 10), (368, 10), (368, 300), (170, 300), (130, 200), (120, 100)],
                   feather=10, wobble=14, seed=11)
    wisp_a = cloud(" -5.jpg", (330, 790, 500, 875), [(335, 800), (495, 800), (495, 870), (335, 870)],
                   feather=8, wobble=6, seed=15)
    wisp_b = cloud(" -5.jpg", (0, 820, 160, 900), [(2, 825), (155, 825), (155, 895), (2, 895)],
                   feather=8, wobble=6, seed=17)

    # 3200 x 640; the bottom ~70 px end up below the horizon (see the CSS).
    cloud_band("sky-clouds-horizon.webp", 3200, 640, [
        (field_4, 2350, 0, 1.0),
        (field_4, 640, 0, 0.9),
        (bank_bs, 900, 0, 0.78),
        (tower_6, 2470, 0, 0.45),
        (bank_5, 2050, 0, 0.82),
    ])
    cloud_band("sky-clouds-high.webp", 3600, 520, [
        (puff_a, 300, 120, 0.85),
        (wisp_a, 1150, 330, 1.0),
        (puff_b, 1700, 220, 0.9),
        ((puff_a[0][:, ::-1], puff_a[1][:, ::-1]), 2750, 30, 0.62),
        (wisp_b, 3300, 300, 0.9),
    ])


# --- Concrete ----------------------------------------------------------------------
def build_concrete(cam: Camera) -> None:
    """Soft light and dark mottling of a concrete deck, projected onto the ground
    plane and fading with distance. Transparent above the horizon and towards the
    canvas edges, so it blends into the CSS ground gradient underneath. Only soft
    detail, so it is rendered at half a pixel per photo unit."""
    x0, y0, x1, y1 = CANVAS
    v, u = np.mgrid[y0:y1:2, x0:x1:2].astype(np.float64) + 1.0
    below = v > HORIZON_V + 0.5

    # Ground coordinates (metres) of every pixel below the horizon (Camera.to_ground, vectorised).
    c, s = np.cos(cam.pitch), np.sin(cam.pitch)
    xn = (u - PRINCIPAL[0]) / cam.f
    yn = (v - PRINCIPAL[1]) / cam.f
    down = np.where(below, yn * c + s, 1.0)
    t = cam.height / down
    gx, gz = xn * t, (-yn * s + c) * t

    def sample(tex: np.ndarray, metres: float) -> np.ndarray:
        size = tex.shape[0]
        return ndimage.map_coordinates(tex, [gz / metres * size, gx / metres * size], order=1, mode="grid-wrap")

    big = periodic_noise(256, 256, 2.6, 1.0, 41)
    fine = periodic_noise(256, 256, 2.0, 1.0, 42)
    near = np.exp(-gz / 18)
    mid = np.exp(-gz / 45)
    n = sample(big, 14) * mid + 0.5 * sample(fine, 3) * near

    darker = smoothstep(-n, 0.15, 1.6)
    lighter = smoothstep(n, 0.25, 1.8)
    alpha = 0.13 * darker + 0.16 * lighter
    rgb = np.where((darker > lighter)[..., None], np.array([70.0, 78, 88]), np.array([255.0, 255, 255]))

    fade = (smoothstep(u, x0, x0 + 260) * smoothstep(-u, -x1, -(x1 - 300))
            * smoothstep(v, HORIZON_V + 6, HORIZON_V + 60) * smoothstep(-v, -y1, -(y1 - 160)))  # clear of the horizon haze
    alpha = np.where(below, alpha * fade, 0)
    alpha = ndimage.gaussian_filter(alpha, sigma=(0.6, 0.3))  # no aliasing where the ground compresses
    save_rgba(rgb, alpha, "concrete.webp", quality=80, alpha_quality=70)


# --- Grain -------------------------------------------------------------------------
def build_grain() -> None:
    """Tiny black/white speckle at very low alpha: dithers the sky and ground
    gradients so they do not band on 8-bit screens."""
    n = np.random.default_rng(5).normal(0, 1, (128, 128))
    rgb = np.where(n[..., None] > 0, 255.0, 0.0) * np.ones(3)
    save_rgba(rgb, np.clip(np.abs(n) / 3, 0, 1) * 0.03, "grain.webp", lossless=True)


# Bright white road paint in daylight, evenly lit across the deck.
DAYLIGHT_PAINT = """
      <stop offset="0" stop-color="#FFFFFF" stop-opacity="0"/>
      <stop offset="0.12" stop-color="#FFFFFF" stop-opacity="0.9"/>
      <stop offset="0.9" stop-color="#FFFFFF" stop-opacity="0.9"/>
      <stop offset="1" stop-color="#FFFFFF" stop-opacity="0"/>"""


def main() -> None:
    OUT_IMG.mkdir(parents=True, exist_ok=True)
    cam = Camera()
    build_clouds()
    build_concrete(cam)
    build_grain()
    build_markings(cam, paint=DAYLIGHT_PAINT)
    for name in ("sky-clouds-horizon.webp", "sky-clouds-high.webp", "concrete.webp", "grain.webp", "bay-markings.svg"):
        print(f"  {name}: {(OUT_IMG / name).stat().st_size / 1024:.1f} KB")


if __name__ == "__main__":
    main()
