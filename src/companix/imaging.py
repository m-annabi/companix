"""Traitements d'image : page blanche, vignettes, image envoyée au modèle de vision."""

from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image

# Sous ce taux d'encre, la page est vide. Le seuil est volontairement bas : une ligne de texte
# isolée (carte de compliments, note manuscrite) pèse déjà 0,15 à 0,3 % et ne doit jamais être écartée.
BLANK_INK_RATIO = 0.0008


def ink_ratio(gray: np.ndarray) -> float:
    """Part des pixels nettement plus sombres que le papier, marges exclues."""
    h, w = gray.shape[:2]
    my, mx = int(h * 0.04), int(w * 0.04)
    core = gray[my : h - my, mx : w - mx]
    if core.size == 0:
        return 0.0
    core = cv2.medianBlur(core, 3)  # retire le grain isolé du scanner
    paper = float(np.median(core))
    threshold = max(40.0, paper - 70.0)
    return float(np.count_nonzero(core < threshold)) / core.size


def is_blank(gray: np.ndarray) -> tuple[bool, float]:
    ratio = ink_ratio(gray)
    return ratio < BLANK_INK_RATIO, ratio


def to_jpeg(image: Image.Image, *, max_side: int | None = None, quality: int = 85) -> bytes:
    img = image
    if max_side and max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def binarize(gray: np.ndarray) -> np.ndarray:
    _, out = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return out


def upscale(gray: np.ndarray, factor: float) -> np.ndarray:
    return cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
