"""Indices tirés du texte d'une page (français, allemand, italien, anglais).

Des règles simples et explicables : chacune répond à une question précise (« cette page porte-t-elle
un numéro de page ? ») et alimente une stratégie de découpage. Le texte vient de la couche texte du
PDF ou d'un OCR ; on tolère donc les accents perdus et la casse variable.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from companix.models import PageFeatures

_MONTHS = (
    "janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre|"
    "januar|februar|marz|maerz|april|juni|juli|august|september|oktober|november|dezember|"
    "gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|agosto|settembre|ottobre|novembre|dicembre|"
    "january|february|march|may|june|july|october|december"
)

_RE_MARKER_EXPLICIT = re.compile(
    r"\b(?:page|seite|pagina|blatt|pag\.?)\s*(\d{1,3})\s*(?:/|sur|von|de|di|of)\s*(\d{1,3})\b"
)
_RE_MARKER_BARE = re.compile(r"^\D{0,3}(\d{1,2})\s*/\s*(\d{1,2})\D{0,3}$")
_RE_MARKER_DASH = re.compile(r"^-\s*(\d{1,2})\s*-$")
_RE_MARKER_SINGLE = re.compile(r"^(?:page|seite|pagina|blatt)\s*(\d{1,3})$")

_RE_CONTINUATION = re.compile(
    r"\./\.|\.\.\.\s*/\s*\.\.\.|…\s*/\s*…|suite (?:au verso|page suivante|a la page suivante)|"
    r"voir (?:au )?verso|t\.?\s?s\.?\s?v\.?\s?p|tournez s|fortsetzung|bitte wenden|siehe ruckseite|"
    r"siehe rueckseite|\bsegue\b|vedi retro|please turn over|\bp\.t\.o\b|continued (?:overleaf|on next page)"
)
_RE_SALUTATION = re.compile(
    r"^(?:madame,? monsieur|mesdames,? messieurs|madame\b|monsieur\b|cher\b|chere\b|chers\b|bonjour\b|"
    r"sehr geehrte|guten tag|gruezi|gruessi|liebe[rs]?\b|"
    r"gentile\b|egregio\b|spettabile\b|gentili\b|buongiorno\b|"
    r"dear\b|to whom it may concern)"
)
_RE_CLOSING = re.compile(
    r"salutations (?:distinguees|les meilleures|cordiales)|meilleures salutations|cordiales salutations|"
    r"sinceres salutations|meilleurs messages|bien cordialement|\bcordialement\b|"
    r"freundliche[nr]? gruss|freundliche[nr]? gruess|mit freundlichen|beste gruss|beste gruess|"
    r"cordiali saluti|distinti saluti|"
    r"kind regards|best regards|yours sincerely|yours faithfully"
)
_RE_DATE = re.compile(
    rf"\b\d{{1,2}}(?:er)?\.?\s+(?:{_MONTHS})\s+\d{{4}}\b|\b\d{{1,2}}[./]\d{{1,2}}[./](?:19|20)?\d{{2}}\b|"
    rf"\b(?:{_MONTHS})\s+\d{{1,2}},\s+\d{{4}}\b"
)
_RE_SUBJECT = re.compile(
    r"^(?:concerne|objet|betreff|betrifft|oggetto|subject|v/ref|n/ref|votre reference|notre reference|"
    r"unser zeichen|ihr zeichen|vostro riferimento)\s*[:.\-]|^re\s*:"
)
_RE_HEADING = re.compile(
    r"\b(?:facture|rechnung|fattura|invoice|rappel|mahnung|sollecito|reminder|sommation|"
    r"decompte|abrechnung|conteggio|decision|verfugung|verfuegung|decisione|attestation|bescheinigung|"
    r"certificat|police|contrat|vertrag|contratto|offre|offerte|devis|avis de taxation|bordereau|"
    r"commandement de payer|zahlungsbefehl|precetto esecutivo|releve de compte|kontoauszug|"
    r"extrait de compte|confirmation|bestatigung|bestaetigung|conferma|convocation|einladung|"
    r"note de credit|gutschrift|avis d'echeance|pramienrechnung|praemienrechnung)\b"
)
_RE_PAYMENT_PART = re.compile(
    r"recepisse|section paiement|empfangsschein|zahlteil|ricevuta|sezione pagamento|payment part|"
    r"compte ?/ ?payable a|konto ?/ ?zahlbar an|conto ?/ ?pagabile a|account ?/ ?payable to"
)


def normalize(text: str) -> str:
    """Minuscules, sans accents, espaces réduits : la forme sur laquelle les règles travaillent."""
    text = text.replace("ß", "ss").replace("’", "'")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[ \t ]+", " ", text).lower()


def content_lines(text: str) -> list[str]:
    return [ln.strip() for ln in normalize(text).splitlines() if ln.strip()]


def _head(lines: list[str], share: float, minimum: int) -> list[str]:
    return lines[: max(minimum, int(len(lines) * share + 0.5))]


def _tail(lines: list[str], share: float, minimum: int) -> list[str]:
    n = max(minimum, int(len(lines) * share + 0.5))
    return lines[-n:] if n < len(lines) else lines


def _valid_marker(n: int, total: int | None) -> bool:
    if n < 1 or n > 200:
        return False
    return total is None or (n <= total <= 200)


def page_marker(lines: list[str]) -> tuple[int | None, int | None]:
    """Numéro de page imprimé : (n, total), total valant None s'il n'est pas indiqué."""
    edges = lines[:6] + lines[-6:] if len(lines) > 12 else lines
    for ln in lines:
        m = _RE_MARKER_EXPLICIT.search(ln)
        if m and _valid_marker(int(m.group(1)), int(m.group(2))):
            return int(m.group(1)), int(m.group(2))
    for ln in edges:
        m = _RE_MARKER_BARE.match(ln)
        if m and _valid_marker(int(m.group(1)), int(m.group(2))):
            return int(m.group(1)), int(m.group(2))
    for ln in edges:
        m = _RE_MARKER_DASH.match(ln) or _RE_MARKER_SINGLE.match(ln)
        if m and _valid_marker(int(m.group(1)), None):
            return int(m.group(1)), None
    return None, None


def recipient_block(lines: list[str], names: list[str], address_lines: list[str]) -> bool | None:
    """Le nom (ou l'adresse) du destinataire figure-t-il dans le haut de la page ?"""
    wanted = [normalize(n).strip() for n in names if n.strip()]
    wanted_addr = [normalize(a).strip() for a in address_lines if a.strip()]
    if not wanted or not lines:
        return None
    head = _head(lines, 0.45, 15)
    for target in wanted:
        for ln in head:
            if target in ln:
                return True
            if (
                abs(len(ln) - len(target)) <= 0.4 * len(target)
                and SequenceMatcher(None, target, ln).ratio() >= 0.85
            ):
                return True
    # Le nom peut être illisible (tampon, pli) : deux lignes d'adresse suffisent alors.
    hits = sum(1 for target in wanted_addr if any(target in ln for ln in head))
    return hits >= 2


def split_payment_part(lines: list[str]) -> tuple[list[str], bool]:
    """Sépare le corps de la page de sa section paiement (récépissé + bulletin)."""
    for i, ln in enumerate(lines):
        if _RE_PAYMENT_PART.search(ln):
            return lines[:i], True
    return lines, False


def matches_separator(text: str, patterns: list[str]) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def text_features(
    text: str,
    *,
    recipient_names: list[str] | None = None,
    recipient_address: list[str] | None = None,
    separator_patterns: list[str] | None = None,
) -> PageFeatures:
    """Calcule les indices textuels d'une page ; les indices visuels (QR, page blanche) viennent d'ailleurs."""
    lines = content_lines(text)
    body, has_payment = split_payment_part(lines)
    feats = PageFeatures(chars=len(text.strip()))
    feats.words_main = sum(len(ln.split()) for ln in body)
    feats.payment_keywords = has_payment
    if not lines:
        return feats

    feats.marker_n, feats.marker_total = page_marker(body or lines)
    feats.continuation = any(_RE_CONTINUATION.search(ln) for ln in _tail(body or lines, 0.2, 5))
    feats.salutation = any(_RE_SALUTATION.match(ln) for ln in _head(body, 0.7, 20))
    feats.closing = any(_RE_CLOSING.search(ln) for ln in _tail(body, 0.7, 20))
    top = _head(body, 0.4, 12)
    feats.date_line = any(_RE_DATE.search(ln) for ln in top)
    feats.subject_line = any(_RE_SUBJECT.match(ln) for ln in _head(body, 0.6, 20))
    feats.doc_heading = any(_RE_HEADING.search(ln) for ln in _head(body, 0.3, 12))
    feats.recipient_block = recipient_block(body, recipient_names or [], recipient_address or [])
    feats.separator = bool(separator_patterns) and matches_separator(text, separator_patterns or [])
    return feats
