from __future__ import annotations

from companix import segmentation as seg
from companix.models import CartePage, PageFeatures
from companix.segmentation import NEW, SAME, Vote


def first_page(**extra) -> PageFeatures:
    base = dict(
        chars=800, words_main=120, date_line=True, salutation=True, subject_line=True, recipient_block=True
    )
    return PageFeatures(**{**base, **extra})


def next_page(**extra) -> PageFeatures:
    return PageFeatures(**{**dict(chars=800, words_main=120, recipient_block=False), **extra})


def spans(result) -> list[list[int]]:
    return [letter.pages for letter in result.letters]


def test_two_single_page_letters():
    result = seg.segment([(0, first_page()), (1, first_page())])
    assert spans(result) == [[0], [1]]
    assert result.letters[0].review == "auto" and result.transitions[0].confidence > 0.7


def test_continuation_page_stays_attached():
    result = seg.segment([(0, first_page()), (1, next_page()), (2, first_page())])
    assert spans(result) == [[0, 1], [2]]


def test_consecutive_page_numbers_are_decisive():
    pages = [
        (0, first_page(marker_n=1, marker_total=3)),
        (1, first_page(marker_n=2, marker_total=3)),  # ressemble à une première page, mais numérotée 2/3
        (2, next_page(marker_n=3, marker_total=3)),
        (3, first_page(marker_n=1, marker_total=1)),
    ]
    result = seg.segment(pages)
    assert spans(result) == [[0, 1, 2], [3]]
    assert result.transitions[0].confidence == 1.0
    assert any(v.veto for v in result.transitions[0].votes)


def test_payment_slip_page_joins_its_invoice_and_ends_it():
    pages = [
        (0, first_page(marker_n=1, marker_total=2)),
        (
            1,
            PageFeatures(
                chars=300, qr_bill=True, qr_only=True, qr_creditor="Fiduciaire SA", payment_keywords=True
            ),
        ),
        (2, first_page()),
    ]
    result = seg.segment(pages)
    assert spans(result) == [[0, 1], [2]]
    assert any(v.strategy == "apres_bulletin" for v in result.transitions[1].votes)


def test_invoice_with_slip_on_the_same_page_is_not_glued_to_the_previous_letter():
    pages = [(0, first_page()), (1, first_page(qr_bill=True, qr_only=False, payment_keywords=True))]
    assert spans(seg.segment(pages)) == [[0], [1]]


def test_blank_pages_are_discarded_and_do_not_break_a_letter():
    pages = [
        (0, first_page(marker_n=1, marker_total=2)),
        (1, PageFeatures(blank=True)),
        (2, next_page(marker_n=2, marker_total=2)),
        (3, PageFeatures(blank=True)),
    ]
    result = seg.segment(pages)
    assert spans(result) == [[0, 2]]
    assert result.discarded == [1, 3]


def test_separator_sheet_forces_a_new_letter():
    pages = [(0, next_page()), (1, PageFeatures(separator=True, chars=20)), (2, next_page())]
    result = seg.segment(pages)
    assert spans(result) == [[0], [2]]
    assert result.discarded == [1]
    assert result.transitions[0].confidence == 1.0


def test_envelope_opens_a_letter_and_keeps_the_next_page():
    envelope = PageFeatures(chars=40, card=CartePage(type_page="enveloppe"))
    pages = [(0, first_page()), (1, envelope), (2, first_page())]
    assert spans(seg.segment(pages)) == [[0], [1, 2]]


def test_vision_card_and_sender_change_help_when_text_is_missing():
    def scanned(start: bool, sender: str) -> PageFeatures:
        return PageFeatures(
            chars=0, card=CartePage(type_page="lettre", debut_courrier=start, expediteur=sender)
        )

    pages = [(0, scanned(True, "Alpha SA")), (1, scanned(False, "Alpha SA")), (2, scanned(True, "Beta AG"))]
    result = seg.segment(pages)
    assert spans(result) == [[0, 1], [2]]


def test_no_evidence_means_low_confidence_and_review():
    result = seg.segment([(0, PageFeatures()), (1, PageFeatures())])
    assert spans(result) == [[0, 1]]  # dans le doute, on ne coupe pas
    assert result.transitions[0].score == 0.5 and result.transitions[0].confidence == 0.0
    assert result.letters[0].review == "a_verifier"


def test_weak_evidence_is_flagged_for_review():
    result = seg.segment([(0, first_page()), (1, PageFeatures(chars=300, date_line=True))])
    assert result.transitions[0].confidence < 0.7
    assert "a_verifier" in {letter.review for letter in result.letters}


def test_arbiter_is_called_only_when_rules_are_not_confident():
    calls = []

    def arbiter(prev_idx, idx):
        calls.append((prev_idx, idx))
        return Vote("arbitre_modele", NEW, 0.54, "autre expéditeur")

    ambiguous = PageFeatures(chars=300, date_line=True, closing=False)
    result = seg.segment([(0, PageFeatures(chars=300)), (1, ambiguous), (2, first_page())], arbiter=arbiter)
    assert calls == [(0, 1)]  # la transition 1 → 2 est nette : pas d'appel au modèle
    first = result.transitions[0]
    assert first.source == "modele" and first.boundary and first.confidence >= 0.7
    assert spans(result) == [[0], [1], [2]]
    assert result.letters[0].review == "auto"


def test_arbiter_disagreeing_with_the_rules_leaves_the_letter_flagged():
    def arbiter(prev_idx, idx):
        return Vote("arbitre_modele", SAME, 0.54, "même dossier")

    result = seg.segment(
        [(0, PageFeatures(chars=300)), (1, PageFeatures(chars=300, date_line=True))], arbiter=arbiter
    )
    assert spans(result) == [[0, 1]]
    assert result.letters[0].review == "a_verifier"


def test_arbiter_never_overrides_a_veto():
    def arbiter(prev_idx, idx):
        raise AssertionError("le modèle ne doit pas être consulté")

    pages = [(0, first_page(marker_n=1, marker_total=2)), (1, next_page(marker_n=2, marker_total=2))]
    assert spans(seg.segment(pages, arbiter=arbiter)) == [[0, 1]]


def test_conflicting_vetoes_ask_for_a_human():
    score, confidence = seg.resolve([Vote("a", NEW, 1, "", veto=True), Vote("b", SAME, 1, "", veto=True)])
    assert (score, confidence) == (0.5, 0.0)


def test_letter_confidence_is_its_weakest_transition():
    transitions = [
        seg.Transition(idx=1, prev_idx=0, score=0.1, confidence=0.8, boundary=False),
        seg.Transition(idx=2, prev_idx=1, score=0.4, confidence=0.2, boundary=False),
        seg.Transition(idx=3, prev_idx=2, score=0.95, confidence=0.9, boundary=True),
    ]
    letters = seg.build_letters([0, 1, 2, 3], transitions, 0.7)
    assert [(letter.pages, letter.confidence, letter.review) for letter in letters] == [
        ([0, 1, 2], 0.2, "a_verifier"),
        ([3], 0.9, "auto"),
    ]


def test_spans_from_boundaries_and_scoring():
    assert seg.spans_from_boundaries([0, 1, 3, 4], {3}) == [[0, 1], [3, 4]]
    assert seg.spans_from_boundaries([], set()) == []
    metrics = seg.score_against([[0, 1], [2], [3, 4]], [[0, 1], [2, 3, 4]])
    assert metrics["letters_exact"] == 1 and metrics["letter_accuracy"] == 1 / 3
    assert metrics["boundary_precision"] == 1.0 and metrics["boundary_recall"] == 0.5


def test_empty_batch():
    result = seg.segment([])
    assert result.letters == [] and result.transitions == []
