"""Décodage des codes QR d'une page.

Deux décodeurs, du plus robuste au plus disponible : zxing-cpp s'il est installé, puis les deux
détecteurs d'OpenCV. Un code QR suisse est dense (jusqu'à 117 modules de côté sur 46 mm) : on
essaie plusieurs résolutions et, en cas d'échec, la zone basse de la page où se trouve la section
paiement.
"""

from __future__ import annotations

from collections.abc import Callable

import cv2
import numpy as np

from companix.imaging import binarize, upscale

try:  # décodeur facultatif (pip install zxing-cpp)
    import zxingcpp  # type: ignore[import-not-found]
except Exception:  # noqa: BLE001 - absent ou incompatible : OpenCV prend le relais
    zxingcpp = None


def available_decoders() -> list[str]:
    names = ["opencv"]
    if zxingcpp is not None:
        names.insert(0, "zxing-cpp")
    return names


def _decode_zxing(gray: np.ndarray) -> list[str]:
    if zxingcpp is None:
        return []
    try:
        results = zxingcpp.read_barcodes(gray)
    except Exception:  # noqa: BLE001 - un décodeur facultatif ne doit jamais arrêter le pipeline
        return []
    out = []
    for result in results:
        text = getattr(result, "text", "") or ""
        if text and "qr" in str(getattr(result, "format", "qr")).lower():
            out.append(text)
    return out


def _decode_opencv(gray: np.ndarray) -> tuple[list[str], bool]:
    payloads: list[str] = []
    detected = False
    for factory in (cv2.QRCodeDetectorAruco, cv2.QRCodeDetector):
        try:
            ok, texts, points, _ = factory().detectAndDecodeMulti(gray)
        except cv2.error:
            continue
        detected = detected or bool(ok) or (points is not None and len(points) > 0)
        payloads.extend(t for t in (texts or ()) if t)
    return payloads, detected


def decode_image(gray: np.ndarray) -> tuple[list[str], bool]:
    """Contenus des QR lisibles sur l'image, et si un QR a été repéré sans être forcément lu."""
    payloads = _decode_zxing(gray)
    more, detected = _decode_opencv(gray)
    seen: dict[str, None] = {}
    for p in payloads + more:
        seen.setdefault(p)
    return list(seen), detected or bool(seen)


def scan_page(render: Callable[[int], np.ndarray], *, dpi: int = 200, hint: bool = False) -> list[str]:
    """Cherche les QR d'une page. `render(dpi)` rend la page en niveaux de gris ; `hint` signale
    que le texte de la page évoque une section paiement (on insiste alors davantage)."""
    found: dict[str, None] = {}

    def attempt(image: np.ndarray) -> bool:
        payloads, detected = decode_image(image)
        for p in payloads:
            found.setdefault(p)
        return detected

    base = render(dpi)
    suspect = attempt(base)
    if found:
        return list(found)

    high = render(300) if dpi < 300 else base
    if high is not base:
        suspect = attempt(high) or suspect
        if found:
            return list(found)

    if suspect or hint:
        height = high.shape[0]
        lower = high[int(height * 0.5) :, :]  # la section paiement occupe les 105 mm du bas d'un A4
        for variant in (lower, binarize(lower), upscale(lower, 1.5), binarize(high)):
            attempt(variant)
            if found:
                break
    return list(found)
