"""Lecture du texte d'une page : couche texte du PDF, sinon modèle de vision, sinon Tesseract.

Aucune de ces étapes n'est obligatoire : sans texte, le lot est quand même découpé avec les indices
qui restent (QR-factures, pages blanches) et signalé pour vérification.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

import numpy as np
from PIL import Image

from companix import prompts
from companix.config import OcrConfig
from companix.llm import LlmError, LlmUnavailable, OllamaClient
from companix.models import CartePage

log = logging.getLogger("companix.ocr")

_WINDOWS_TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")

# Après une panne du serveur de modèles, on n'insiste pas à chaque page.
_RETRY_AFTER_S = 60.0


def usable_text_layer(text: str) -> bool:
    """Une couche texte exploitable : assez de caractères, et pas une bouillie de symboles."""
    stripped = text.strip()
    if len(stripped) < 30:
        return False
    readable = sum(1 for ch in stripped if ch.isalnum() or ch.isspace())
    return readable / len(stripped) >= 0.6


class TextReader:
    def __init__(self, config: OcrConfig, llm: OllamaClient | None):
        self.config = config
        self.llm = llm
        self._vlm_down_until = 0.0
        self._tesseract: tuple[bool, str] | None = None

    # --- modèle de vision -----------------------------------------------------------------------
    @property
    def vlm_wanted(self) -> bool:
        return self.config.engine in ("auto", "vlm") and self.llm is not None and self.llm.config.enabled

    def _vlm_ready(self) -> bool:
        return self.vlm_wanted and time.monotonic() >= self._vlm_down_until

    def _vlm_failed(self, exc: Exception) -> None:
        log.warning("modèle de vision indisponible : %s", exc)
        self._vlm_down_until = time.monotonic() + _RETRY_AFTER_S

    def transcribe(self, jpeg: bytes) -> str | None:
        """Transcription de la page par le modèle de vision ; None s'il est indisponible."""
        if not self._vlm_ready():
            return None
        assert self.llm is not None
        try:
            return self.llm.chat_text(prompts.TRANSCRIPTION_SYSTEM, prompts.TRANSCRIPTION_USER, images=[jpeg])
        except LlmUnavailable as exc:
            self._vlm_failed(exc)
        except LlmError as exc:
            log.warning("transcription refusée : %s", exc)
        return None

    def page_card(self, jpeg: bytes) -> CartePage | None:
        """Indices visuels de découpage donnés par le modèle de vision ; None s'il est indisponible."""
        if not self._vlm_ready():
            return None
        assert self.llm is not None
        try:
            return self.llm.chat_json(
                prompts.PAGE_CARD_SYSTEM, prompts.PAGE_CARD_USER, CartePage, images=[jpeg], num_predict=300
            )
        except LlmUnavailable as exc:
            self._vlm_failed(exc)
        except LlmError as exc:
            log.warning("carte de page refusée : %s", exc)
        return None

    # --- Tesseract ------------------------------------------------------------------------------
    def tesseract_status(self) -> tuple[bool, str]:
        """(disponible, détail). Le résultat est mémorisé."""
        if self._tesseract is not None:
            return self._tesseract
        try:
            import pytesseract
        except ImportError:
            self._tesseract = (False, "module pytesseract absent (pip install pytesseract)")
            return self._tesseract
        cmd = self.config.tesseract_cmd or shutil.which("tesseract") or ""
        if not cmd and _WINDOWS_TESSERACT.exists():
            cmd = str(_WINDOWS_TESSERACT)
        if not cmd:
            self._tesseract = (False, "programme tesseract introuvable")
            return self._tesseract
        pytesseract.pytesseract.tesseract_cmd = cmd
        try:
            installed = set(pytesseract.get_languages(config=""))
        except Exception as exc:  # noqa: BLE001 - binaire absent ou cassé
            self._tesseract = (False, f"tesseract inutilisable ({exc})")
            return self._tesseract
        wanted = [lang for lang in self.config.languages.split("+") if lang in installed]
        if not wanted:
            self._tesseract = (False, f"aucune langue demandée n'est installée ({self.config.languages})")
            return self._tesseract
        self._tesseract = (True, "+".join(wanted))
        return self._tesseract

    def _tesseract_read(self, gray: np.ndarray) -> str | None:
        ok, langs = self.tesseract_status()
        if not ok:
            return None
        import pytesseract

        try:
            return pytesseract.image_to_string(Image.fromarray(gray), lang=langs, config="--psm 3")
        except Exception as exc:  # noqa: BLE001 - l'OCR de secours ne doit jamais arrêter le lot
            log.warning("tesseract a échoué : %s", exc)
            return None

    # --- chaîne complète ------------------------------------------------------------------------
    def read(self, text_layer: str, jpeg: bytes, gray: np.ndarray) -> tuple[str, str]:
        """Texte de la page et sa provenance (« couche_texte », « vlm », « tesseract » ou « »)."""
        if usable_text_layer(text_layer):
            return text_layer.strip(), "couche_texte"
        engine = self.config.engine
        if engine == "none":
            return "", ""
        if engine in ("auto", "vlm"):
            text = self.transcribe(jpeg)
            if text is not None:
                return text.strip(), "vlm"
        if engine in ("auto", "tesseract"):
            text = self._tesseract_read(gray)
            if text is not None:
                return text.strip(), "tesseract"
        return "", ""
