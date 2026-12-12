"""Lecture, rendu et découpage de PDF.

Rendu et couche texte : PDFium (pypdfium2). Découpage : pypdf, qui recopie les pages de l'original
sans les ré-encoder (la qualité du scan et une éventuelle couche texte sont conservées).
Les deux bibliothèques ont des licences permissives.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

# PDFium n'est pas prévu pour des appels concurrents : tout passe sous ce verrou.
_PDFIUM_LOCK = threading.RLock()

# Plafond de taille d'un rendu : protège la mémoire contre un plan A0 glissé dans un lot.
MAX_RENDER_SIDE_PX = 5000


class PdfError(Exception):
    """Fichier illisible, protégé par mot de passe ou qui n'est pas un PDF."""


class PdfSource:
    """Un PDF ouvert pour le rendu des pages et la lecture de la couche texte."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        with _PDFIUM_LOCK:
            try:
                self._doc = pdfium.PdfDocument(str(self.path))
                self.page_count = len(self._doc)
            except pdfium.PdfiumError as exc:
                raise PdfError(_explain(str(exc))) from exc
        if self.page_count == 0:
            self.close()
            raise PdfError("le PDF ne contient aucune page")

    def __enter__(self) -> PdfSource:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        with _PDFIUM_LOCK:
            doc = getattr(self, "_doc", None)
            if doc is not None:
                doc.close()
                self._doc = None

    def _scale(self, page: pdfium.PdfPage, dpi: int) -> float:
        width, height = page.get_size()
        longest = max(width, height, 1.0)
        return min(dpi / 72.0, MAX_RENDER_SIDE_PX / longest)

    def text(self, index: int) -> str:
        """Couche texte de la page (chaîne vide pour un scan sans OCR)."""
        with _PDFIUM_LOCK:
            page = self._doc[index]
            try:
                textpage = page.get_textpage()
                try:
                    return textpage.get_text_bounded().replace("\r\n", "\n").replace("\r", "\n")
                finally:
                    textpage.close()
            finally:
                page.close()

    def render_gray(self, index: int, dpi: int) -> np.ndarray:
        """Page en niveaux de gris, tableau (hauteur, largeur) d'octets."""
        with _PDFIUM_LOCK:
            page = self._doc[index]
            try:
                bitmap = page.render(scale=self._scale(page, dpi), grayscale=True)
                try:
                    array = bitmap.to_numpy()
                    if array.ndim == 3:
                        array = array[:, :, 0]
                    return np.ascontiguousarray(array).copy()
                finally:
                    bitmap.close()
            finally:
                page.close()

    def render_image(self, index: int, dpi: int) -> Image.Image:
        """Page en couleurs (RVB), pour l'affichage et le modèle de vision."""
        with _PDFIUM_LOCK:
            page = self._doc[index]
            try:
                bitmap = page.render(scale=self._scale(page, dpi))
                try:
                    return bitmap.to_pil().convert("RGB").copy()
                finally:
                    bitmap.close()
            finally:
                page.close()


def _explain(message: str) -> str:
    lowered = message.lower()
    if "password" in lowered:
        return "le PDF est protégé par un mot de passe"
    if "format" in lowered or "data" in lowered:
        return "le fichier n'est pas un PDF lisible"
    return f"PDF illisible ({message})"


def looks_like_pdf(path: Path) -> bool:
    """Contrôle de l'en-tête : « %PDF- » dans les premiers octets (certains scanners ajoutent un préambule)."""
    try:
        with path.open("rb") as fh:
            return b"%PDF-" in fh.read(1024)
    except OSError:
        return False


def inspect_pdf(path: Path, *, max_pages: int | None = None) -> int:
    """Vérifie que le fichier est un PDF exploitable et rend son nombre de pages."""
    if not looks_like_pdf(path):
        raise PdfError("le fichier n'est pas un PDF")
    with PdfSource(path) as pdf:
        count = pdf.page_count
    if max_pages is not None and count > max_pages:
        raise PdfError(f"le PDF compte {count} pages (maximum accepté : {max_pages})")
    return count


def split_pdf(source: Path, groups: list[tuple[Path, list[int]]]) -> None:
    """Écrit un PDF par groupe de pages (index à partir de 0), à partir de l'original."""
    try:
        reader = PdfReader(str(source), strict=False)
        for target, indexes in groups:
            writer = PdfWriter()
            for index in indexes:
                writer.add_page(reader.pages[index])
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            with tmp.open("wb") as fh:
                writer.write(fh)
            writer.close()
            os.replace(tmp, target)
    except PyPdfError as exc:
        raise PdfError(f"découpage impossible ({exc})") from exc
