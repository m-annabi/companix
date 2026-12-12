from __future__ import annotations

import pytest

from companix import textfeat
from companix.textfeat import content_lines, page_marker, text_features


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bla\nPage 2 sur 3", (2, 3)),
        ("Seite 1 von 4\nText", (1, 4)),
        ("Pagina 3 di 3", (3, 3)),
        ("Page 2 of 2", (2, 2)),
        ("Seite 2/3", (2, 3)),
        ("Texte\n2/3", (2, 3)),
        ("Texte\n- 2 -", (2, None)),
        ("Page 4\nTexte", (4, None)),
        ("Livraison le 12/10 au plus tard\nTexte courant sans numéro", (None, None)),
        ("Page 5 sur 3", (None, None)),  # incohérent : ignoré
        ("", (None, None)),
    ],
)
def test_page_marker(text, expected):
    assert page_marker(content_lines(text)) == expected


def test_bare_marker_only_counts_at_page_edges():
    middle = "\n".join(["ligne"] * 10 + ["1/2"] + ["ligne"] * 10)
    assert page_marker(content_lines(middle)) == (None, None)


def test_letter_opening_signals_in_three_languages():
    fr = text_features(
        "Genève, le 2 décembre 2026\nConcerne : votre dossier\nMadame, Monsieur,\nTexte.\nMeilleures salutations"
    )
    assert fr.date_line and fr.subject_line and fr.salutation and fr.closing
    de = text_features(
        "Zürich, 28. November 2026\nBetreff: Police\nSehr geehrte Damen und Herren\nText.\nFreundliche Grüsse"
    )
    assert de.date_line and de.subject_line and de.salutation and de.closing
    it = text_features("Lugano, 3 dicembre 2026\nOggetto: fattura\nGentile cliente\nTesto.\nCordiali saluti")
    assert it.date_line and it.subject_line and it.salutation and it.closing
    assert fr.first_page_signals == 3  # date, objet, formule d'appel ; pas de titre de document


def test_plain_continuation_page_has_no_opening_signal():
    feats = text_features(
        "suite du tableau des prestations\nposition 12 heures de travail\ntotal intermédiaire reporté\n" * 5
    )
    assert feats.first_page_signals == 0
    assert not feats.closing


def test_continuation_marks():
    assert text_features("Texte de la page\n./.").continuation
    assert text_features("Texte\nSuite au verso").continuation
    assert text_features("Text\nBitte wenden").continuation
    assert not text_features("Texte sans marque\nFin").continuation


def test_recipient_block_tolerates_ocr_errors():
    names = ["Atelier Démo SA"]
    assert (
        text_features(
            "Expéditeur SA\nAtelier Demo SA\nRue de l'Exemple 12", recipient_names=names
        ).recipient_block
        is True
    )
    assert (
        text_features("Expéditeur SA\nAtelier Dérno SA\n1204 Genève", recipient_names=names).recipient_block
        is True
    )
    assert (
        text_features("Expéditeur SA\nAutre Société SA\n1204 Genève", recipient_names=names).recipient_block
        is False
    )
    assert text_features("Expéditeur SA\nAtelier Démo SA", recipient_names=[]).recipient_block is None


def test_recipient_block_by_address_when_name_is_unreadable():
    feats = text_features(
        "Expéditeur SA\n#####\nRue de l'Exemple 12\n1204 Genève",
        recipient_names=["Atelier Démo SA"],
        recipient_address=["Rue de l'Exemple 12", "1204 Genève"],
    )
    assert feats.recipient_block is True


def test_recipient_name_below_the_top_of_the_page_does_not_count():
    body = "\n".join(f"ligne de texte numéro {i}" for i in range(60))
    feats = text_features(body + "\nPayable par\nAtelier Démo SA", recipient_names=["Atelier Démo SA"])
    assert feats.recipient_block is False


def test_payment_part_is_separated_from_the_body():
    slip_only = text_features(
        "Récépissé\nCompte / Payable à\nCH44 3199 9123 0008 8901 2\nFiduciaire\nSection paiement\nMontant 1 949.75"
    )
    assert slip_only.payment_keywords and slip_only.words_main == 0
    mixed = text_features(
        "Madame, Monsieur,\nVoici notre rappel pour la facture.\nEmpfangsschein\nKonto / Zahlbar an"
    )
    assert mixed.payment_keywords and mixed.words_main == 8


def test_separator_patterns():
    feats = text_features(
        "FEUILLE DE SEPARATION\nScan 0042", separator_patterns=[r"feuille de s[ée]paration"]
    )
    assert feats.separator
    assert not text_features("Courrier ordinaire", separator_patterns=[r"feuille de s[ée]paration"]).separator


def test_normalize_strips_accents_and_case():
    assert textfeat.normalize("Grüezi, Élève  Straße") == "gruezi, eleve strasse"
