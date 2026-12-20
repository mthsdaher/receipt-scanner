"""Image preprocessing for thermal-receipt photos (Pillow + numpy only).

Steps: EXIF orientation, grayscale, contrast stretch (CLAHE-like via
histogram equalization on tiles is overkill; global percentile stretch +
unsharp mask works well on thermal paper), adaptive binarization
(mean threshold over local windows), upscale small images to a target
width, and deskew by projection-profile search over small angles.
Returns the enhanced grayscale image; the caller keeps the original.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageOps, ImageFilter

TARGET_WIDTH = 1600
MAX_WIDTH = 2400


def _contrast_stretch(gray: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(gray, [2, 98])
    if hi - lo < 10:
        return gray
    return np.clip((gray.astype(np.float32) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)


def adaptive_binarize(gray: np.ndarray, window: int = 31, offset: int = 12) -> np.ndarray:
    """Local-mean threshold via integral image; text black on white."""
    img = gray.astype(np.float64)
    pad = window // 2
    padded = np.pad(img, pad, mode="edge")
    integral = padded.cumsum(0).cumsum(1)
    integral = np.pad(integral, ((1, 0), (1, 0)), mode="constant")
    h, w = gray.shape
    y0, x0 = np.arange(h), np.arange(w)
    y1, x1 = y0 + window, x0 + window
    sums = (integral[np.ix_(y1, x1)] - integral[np.ix_(y0, x1)]
            - integral[np.ix_(y1, x0)] + integral[np.ix_(y0, x0)])
    means = sums / (window * window)
    return np.where(img < means - offset, 0, 255).astype(np.uint8)


def estimate_skew(gray: np.ndarray, max_angle: float = 8.0) -> float:
    """Projection-profile deskew: angle maximizing row-sum variance of ink."""
    ink = (gray < 160).astype(np.float32)
    if ink.sum() < 200:
        return 0.0
    # Downsample for speed.
    step = max(1, gray.shape[0] // 600)
    ink = ink[::step, ::step]
    best_angle, best_score = 0.0, -1.0
    img = Image.fromarray((255 - ink * 255).astype(np.uint8))
    for angle in np.arange(-max_angle, max_angle + 0.01, 1.0):
        rotated = np.asarray(img.rotate(angle, resample=Image.BILINEAR, fillcolor=255))
        rows = (rotated < 160).sum(axis=1).astype(np.float64)
        score = float(np.var(rows))
        if score > best_score:
            best_angle, best_score = float(angle), score
    return best_angle


def preprocess(image: Image.Image, binarize: bool = False) -> Image.Image:
    img = ImageOps.exif_transpose(image).convert("L")
    if img.width < TARGET_WIDTH:
        scale = TARGET_WIDTH / img.width
        img = img.resize((TARGET_WIDTH, int(img.height * scale)), Image.LANCZOS)
    elif img.width > MAX_WIDTH:
        scale = MAX_WIDTH / img.width
        img = img.resize((MAX_WIDTH, int(img.height * scale)), Image.LANCZOS)
    arr = _contrast_stretch(np.asarray(img))
    img = Image.fromarray(arr).filter(ImageFilter.UnsharpMask(radius=2, percent=120, threshold=2))
    angle = estimate_skew(np.asarray(img))
    if abs(angle) >= 1.0:
        img = img.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255)
    if binarize:
        img = Image.fromarray(adaptive_binarize(np.asarray(img)))
    return img
