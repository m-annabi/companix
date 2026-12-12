"""Découpage d'un lot en courriers.

Entre deux pages consécutives, des stratégies indépendantes votent « nouveau courrier » ou « même
courrier ». Un résolveur en tire un score, une décision et une confiance ; un courrier dont une
transition est incertaine est signalé « à vérifier ». Chaque vote garde sa raison : on peut toujours
expliquer pourquoi une page a été rattachée à un courrier.

Ajouter un indice = ajouter une stratégie à `STRATEGIES`, sans toucher aux autres.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher

from companix.models import PageFeatures
from companix.textfeat import normalize

SEG_VERSION = "seg-1.0"

NEW = "nouveau"
SAME = "suite"

# Poids d'un « avis neutre » ajouté à chaque transition : avec peu d'indices, le score reste près
# de 0,5 et la confiance basse.
PRIOR_WEIGHT = 0.2
# Poids maximal de l'avis du modèle, consulté seulement quand les règles ne suffisent pas
# (confiance sous le seuil automatique) ; il est multiplié par la confiance que le modèle déclare.
ARBITER_WEIGHT = 0.6


@dataclass
class Vote:
    strategy: str
    vote: str
    weight: float
    reason: str
    veto: bool = False


@dataclass
class Transition:
    idx: int  # page qui suit la transition
    prev_idx: int
    votes: list[Vote] = field(default_factory=list)
    score: float = 0.5
    confidence: float = 0.0
    boundary: bool = False
    source: str = "regles"

    def votes_as_dicts(self) -> list[dict]:
        return [asdict(v) for v in self.votes]


@dataclass
class LetterSpan:
    pages: list[int]
    confidence: float = 1.0
    review: str = "auto"  # auto | a_verifier


@dataclass
class SegmentationResult:
    letters: list[LetterSpan]
    transitions: list[Transition]
    discarded: list[int]
    version: str = SEG_VERSION


Strategy = Callable[[PageFeatures, PageFeatures], list[Vote]]
Arbiter = Callable[[int, int], "Vote | None"]


# ------------------------------------------------------------------------------------------------
# Stratégies
# ------------------------------------------------------------------------------------------------


def qr_attachment(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if curr.qr_only:
        return [
            Vote(
                "bulletin_seul",
                SAME,
                1.0,
                "page réduite à un bulletin de versement : rattachée à la page précédente",
                veto=True,
            )
        ]
    if curr.card and curr.card.type_page == "bulletin_versement" and not curr.qr_bill:
        return [Vote("bulletin_seul", SAME, 0.8, "le modèle voit un bulletin de versement seul")]
    return []


def envelope(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if curr.card and curr.card.type_page == "enveloppe":
        return [Vote("enveloppe", NEW, 1.0, "enveloppe : début d'un pli", veto=True)]
    if prev.card and prev.card.type_page == "enveloppe":
        return [Vote("enveloppe", SAME, 1.0, "la page suit son enveloppe", veto=True)]
    return []


def recipient_block(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if curr.recipient_block is True:
        return [Vote("bloc_adresse", NEW, 0.6, "adresse du destinataire en haut de la page")]
    if curr.recipient_block is False and curr.chars >= 200:
        return [Vote("bloc_adresse", SAME, 0.2, "pas d'adresse du destinataire en haut de la page")]
    return []


def _marker(feats: PageFeatures) -> tuple[int | None, int | None]:
    if feats.marker_n is not None:
        return feats.marker_n, feats.marker_total
    if feats.card and feats.card.numero_page:
        return feats.card.numero_page, feats.card.total_pages
    return None, None


def page_marker(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    votes: list[Vote] = []
    n, total = _marker(curr)
    pn, ptotal = _marker(prev)
    if (
        n is not None
        and pn is not None
        and n == pn + 1
        and (total is None or ptotal is None or total == ptotal)
    ):
        label = f"{pn}/{ptotal} → {n}/{total}" if total and ptotal else f"{pn} → {n}"
        return [Vote("numero_page", SAME, 1.0, f"numérotation qui se suit ({label})", veto=True)]
    if n == 1:
        votes.append(Vote("numero_page", NEW, 0.5, "page numérotée 1"))
    elif n is not None and n > 1:
        label = f"{n}/{total}" if total else str(n)
        votes.append(Vote("numero_page", SAME, 0.9, f"page numérotée {label}"))
    if pn is not None and ptotal is not None:
        if pn >= ptotal:
            votes.append(Vote("numero_page", NEW, 0.5, f"la page précédente est la dernière ({pn}/{ptotal})"))
        else:
            votes.append(
                Vote("numero_page", SAME, 0.7, f"la page précédente annonce une suite ({pn}/{ptotal})")
            )
    return votes


def continuation(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if prev.continuation:
        return [Vote("marque_de_suite", SAME, 0.5, "la page précédente porte une marque de suite")]
    return []


def first_page_signals(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if curr.chars < 60:
        return []
    names = [
        label
        for flag, label in (
            (curr.date_line, "date"),
            (curr.subject_line, "objet"),
            (curr.salutation, "formule d'appel"),
            (curr.doc_heading, "titre de document"),
        )
        if flag
    ]
    if len(names) >= 2:
        return [Vote("debut_de_lettre", NEW, 0.4, "début de lettre : " + ", ".join(names))]
    if len(names) == 1:
        return [Vote("debut_de_lettre", NEW, 0.15, "un indice de début de lettre : " + names[0])]
    if curr.chars >= 200:
        return [Vote("debut_de_lettre", SAME, 0.3, "aucun indice de début de lettre")]
    return []


def closing(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if prev.closing:
        return [
            Vote("formule_de_fin", NEW, 0.2, "la page précédente se termine par une formule de politesse")
        ]
    return []


def after_qr_bill(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if prev.qr_bill and not curr.qr_only:
        return [
            Vote(
                "apres_bulletin",
                NEW,
                0.4,
                "la page précédente porte un bulletin de versement (fin de facture)",
            )
        ]
    return []


def same_sender(a: str, b: str) -> bool:
    na, nb = normalize(a).strip(), normalize(b).strip()
    if not na or not nb:
        return False
    return na in nb or nb in na or SequenceMatcher(None, na, nb).ratio() >= 0.7


def sender_change(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    a, b = prev.sender, curr.sender
    if not a or not b:
        return []
    if same_sender(a, b):
        return [Vote("expediteur", SAME, 0.2, f"même expéditeur ({b})")]
    return [Vote("expediteur", NEW, 0.3, f"expéditeur différent ({a} → {b})")]


def vision_card(prev: PageFeatures, curr: PageFeatures) -> list[Vote]:
    if curr.card is None or curr.card.type_page in ("enveloppe", "vierge"):
        return []
    if curr.card.debut_courrier:
        return [Vote("modele_vision", NEW, 0.5, "le modèle voit une première page de courrier")]
    return [Vote("modele_vision", SAME, 0.4, "le modèle voit une page de suite")]


STRATEGIES: list[Strategy] = [
    qr_attachment,
    envelope,
    recipient_block,
    page_marker,
    continuation,
    first_page_signals,
    closing,
    after_qr_bill,
    sender_change,
    vision_card,
]


# ------------------------------------------------------------------------------------------------
# Résolveur
# ------------------------------------------------------------------------------------------------


def resolve(votes: list[Vote]) -> tuple[float, float]:
    """Score (0 = même courrier, 1 = nouveau courrier) et confiance (0 à 1) d'une transition."""
    vetoes = {v.vote for v in votes if v.veto}
    if len(vetoes) == 1:
        return (1.0 if NEW in vetoes else 0.0), 1.0
    if len(vetoes) > 1:
        return 0.5, 0.0  # deux certitudes contraires : à un humain de trancher
    total = PRIOR_WEIGHT + sum(v.weight for v in votes)
    score = (0.5 * PRIOR_WEIGHT + sum(v.weight for v in votes if v.vote == NEW)) / total
    return score, abs(score - 0.5) * 2


def segment(
    pages: list[tuple[int, PageFeatures]],
    *,
    auto_threshold: float = 0.7,
    arbiter: Arbiter | None = None,
) -> SegmentationResult:
    """Découpe une suite de pages (index, caractéristiques) en courriers."""
    discarded = [idx for idx, f in pages if f.blank or f.separator]
    kept = [(idx, f) for idx, f in pages if not (f.blank or f.separator)]
    separator_before = set()
    seen_separator = False
    for idx, f in pages:
        if f.separator:
            seen_separator = True
        elif not f.blank and seen_separator:
            separator_before.add(idx)
            seen_separator = False

    transitions: list[Transition] = []
    for (prev_idx, prev), (idx, curr) in zip(kept, kept[1:], strict=False):
        tr = Transition(idx=idx, prev_idx=prev_idx)
        if idx in separator_before:
            tr.votes.append(
                Vote("feuille_separatrice", NEW, 1.0, "feuille séparatrice avant cette page", veto=True)
            )
        for strategy in STRATEGIES:
            tr.votes.extend(strategy(prev, curr))
        tr.score, tr.confidence = resolve(tr.votes)
        has_veto = any(v.veto for v in tr.votes)
        if arbiter is not None and not has_veto and tr.confidence < auto_threshold:
            vote = arbiter(prev_idx, idx)
            if vote is not None:
                tr.votes.append(vote)
                tr.score, tr.confidence = resolve(tr.votes)
                tr.source = "modele"
        tr.boundary = tr.score > 0.5
        transitions.append(tr)

    letters = build_letters([idx for idx, _ in kept], transitions, auto_threshold)
    return SegmentationResult(letters=letters, transitions=transitions, discarded=discarded)


def build_letters(kept: list[int], transitions: list[Transition], auto_threshold: float) -> list[LetterSpan]:
    """Regroupe les pages gardées en courriers. La confiance d'un courrier est celle de sa
    transition la plus incertaine : borne de début, borne de fin, et pages jugées « suite »."""
    letters: list[LetterSpan] = []
    if not kept:
        return letters
    by_idx = {t.idx: t for t in transitions}
    current = LetterSpan(pages=[kept[0]])
    for idx in kept[1:]:
        tr = by_idx[idx]
        current.confidence = min(current.confidence, tr.confidence)
        if tr.boundary:
            letters.append(current)
            current = LetterSpan(pages=[idx], confidence=tr.confidence)
        else:
            current.pages.append(idx)
    letters.append(current)
    for letter in letters:
        letter.review = "auto" if letter.confidence >= auto_threshold else "a_verifier"
    return letters


def spans_from_boundaries(kept: list[int], boundaries: set[int]) -> list[list[int]]:
    """Groupes de pages à partir de la liste des pages gardées et des pages qui ouvrent un courrier."""
    groups: list[list[int]] = []
    for position, idx in enumerate(kept):
        if position == 0 or idx in boundaries:
            groups.append([idx])
        else:
            groups[-1].append(idx)
    return groups


# ------------------------------------------------------------------------------------------------
# Mesure contre une vérité terrain
# ------------------------------------------------------------------------------------------------


def score_against(expected: list[list[int]], actual: list[list[int]]) -> dict[str, float]:
    """Exactitude par courrier, précision et rappel des bornes."""
    exp = {tuple(pages) for pages in expected}
    act = {tuple(pages) for pages in actual}
    exp_bounds = {pages[0] for pages in expected[1:]}
    act_bounds = {pages[0] for pages in actual[1:]}
    hit = len(exp_bounds & act_bounds)
    return {
        "letters_expected": float(len(expected)),
        "letters_found": float(len(actual)),
        "letters_exact": float(len(exp & act)),
        "letter_accuracy": len(exp & act) / len(exp) if exp else 1.0,
        "boundary_precision": hit / len(act_bounds) if act_bounds else 1.0,
        "boundary_recall": hit / len(exp_bounds) if exp_bounds else 1.0,
    }
