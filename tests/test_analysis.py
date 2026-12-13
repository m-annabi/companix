from __future__ import annotations

from datetime import date

import pytest

from companix import analysis
from companix.analysis import consolidate, format_amount, parse_date, stated_amount_due
from companix.demo import QR_INVOICE, QR_REMINDER
from companix.models import AnalyseCourrier, Delai
from companix.qrbill import parse_qr_bill

RECEIVED = date(2026, 12, 12)
TODAY = date(2026, 12, 12)


def invoice_analysis(**extra) -> AnalyseCourrier:
    base = dict(
        type_document="facture",
        expediteur="Fiduciaire Lémanique Exemple SA",
        objet="Facture 2026-1042",
        resume="Honoraires du trimestre.",
        date_document="2026-12-02",
        montant_a_payer=1949.75,
        devise="CHF",
        echeance_paiement="2027-01-01",
    )
    return AnalyseCourrier(**{**base, **extra})


def test_dates_and_amounts():
    assert parse_date("2026-12-31") == date(2026, 12, 31)
    assert parse_date("31.12.2026") == date(2026, 12, 31)
    assert parse_date("2026-02-30") is None and parse_date("bientôt") is None and parse_date(None) is None
    assert format_amount(1949.75) == "CHF 1'949.75"
    assert format_amount(1234567.5, "EUR") == "EUR 1'234'567.50"
    assert format_amount(None) == ""


def test_qr_agrees_with_the_model():
    facts = consolidate(
        invoice_analysis(), parse_qr_bill(QR_INVOICE), "Facture", received=RECEIVED, today=TODAY
    )
    assert facts.amount == 1949.75 and facts.currency == "CHF" and facts.due_date == "2027-01-01"
    assert facts.flags == []
    assert [(d.kind, d.due_date, d.source) for d in facts.deadlines] == [("paiement", "2027-01-01", "qr")]
    assert facts.urgency == "normale"


def test_qr_wins_over_the_model_and_the_gap_is_flagged():
    wrong = invoice_analysis(montant_a_payer=1949.15, echeance_paiement="2026-12-20")
    facts = consolidate(wrong, parse_qr_bill(QR_INVOICE), "Facture", received=RECEIVED, today=TODAY)
    assert facts.amount == 1949.75 and facts.due_date == "2027-01-01"
    assert "montant_different_du_qr" in facts.flags and "echeance_differente_du_qr" in facts.flags


def test_without_model_the_qr_alone_gives_a_usable_record():
    facts = consolidate(None, parse_qr_bill(QR_INVOICE), "", received=RECEIVED, today=TODAY)
    assert facts.doc_type == "facture" and facts.sender == "Fiduciaire Lémanique Exemple SA"
    assert facts.amount == 1949.75 and facts.due_date == "2027-01-01"
    assert "texte_illisible" in facts.flags


def test_amount_without_due_date_is_flagged():
    facts = consolidate(None, parse_qr_bill(QR_REMINDER), "1er rappel", received=RECEIVED, today=TODAY)
    assert facts.amount == 89.90 and facts.due_date is None
    assert "echeance_manquante" in facts.flags and facts.deadlines == []


def test_invalid_qr_is_flagged():
    lines = QR_INVOICE.split("\n")
    lines[3] = "CH4431999123000889013"
    facts = consolidate(None, parse_qr_bill("\n".join(lines)), "Facture", received=RECEIVED, today=TODAY)
    assert "qr_invalide" in facts.flags


def test_deadline_in_days_is_counted_from_the_letter_date():
    result = AnalyseCourrier(
        type_document="fiscal",
        expediteur="Administration fiscale cantonale",
        date_document="2026-11-30",
        montant_a_payer=4280.0,
        delais=[
            Delai(type="paiement", jours=30, description="Solde d'impôt"),
            Delai(type="reclamation", jours=30, description="Réclamation", extrait="dans les 30 jours"),
        ],
    )
    facts = consolidate(
        result, None, "Décision de taxation ... réclamation dans les 30 jours", received=RECEIVED, today=TODAY
    )
    kinds = {d.kind: d for d in facts.deadlines}
    assert (
        kinds["reclamation"].due_date == "2026-12-30"
        and "30 jours comptés depuis le 30.11.2026" in kinds["reclamation"].description
    )
    assert kinds["paiement"].due_date == "2026-12-30" and facts.due_date == "2026-12-30"
    assert "delai_legal" not in facts.flags  # le modèle a vu le délai : la règle n'ajoute rien
    assert "autorite" in facts.flags and facts.urgency == "haute"


def test_legal_deadline_is_added_when_the_model_missed_it():
    text = "Office des poursuites\nCommandement de payer n° 26 000 000\nPoursuite ordinaire"
    facts = consolidate(
        AnalyseCourrier(type_document="poursuite", date_document="2026-12-07"),
        None,
        text,
        received=RECEIVED,
        today=TODAY,
    )
    (deadline,) = facts.deadlines
    assert (deadline.kind, deadline.due_date, deadline.source) == ("opposition", "2026-12-17", "regle")
    assert "art. 74 LP" in deadline.description
    assert "delai_legal" in facts.flags and facts.urgency == "haute"


def test_legal_deadline_without_model_counts_from_reception():
    facts = consolidate(
        None, None, "Steuerverwaltung\nVeranlagungsverfügung 2025", received=RECEIVED, today=TODAY
    )
    assert [(d.kind, d.due_date) for d in facts.deadlines] == [("reclamation", "2027-01-11")]


def test_past_due_and_reminder_are_urgent():
    late = invoice_analysis(type_document="rappel", echeance_paiement="2026-12-01")
    facts = consolidate(late, None, "Rappel", received=RECEIVED, today=TODAY)
    assert "echeance_depassee" in facts.flags and facts.urgency == "haute"


def test_unreadable_model_date_is_flagged_not_guessed():
    facts = consolidate(
        invoice_analysis(echeance_paiement="fin du mois"), None, "Facture", received=RECEIVED, today=TODAY
    )
    assert "date_illisible" in facts.flags and "echeance_manquante" in facts.flags and facts.due_date is None


def test_advertising_stays_quiet():
    promo = AnalyseCourrier(type_document="publicite", expediteur="Meubles Exemple", urgence="basse")
    facts = consolidate(promo, None, "Offre spéciale de fin d'année", received=RECEIVED, today=TODAY)
    assert facts.urgency == "basse" and facts.deadlines == [] and facts.flags == []


def test_long_text_is_clipped_for_the_model():
    clipped = analysis.clip_text("a" * 50000)
    assert len(clipped) < 24000 and "passage omis" in clipped


def test_qr_summary_for_the_prompt():
    summary = analysis.qr_summary(parse_qr_bill(QR_INVOICE))
    assert "CH44 3199 9123 0008 8901 2" in summary and "1949.75 CHF" in summary and "2027-01-01" in summary
    assert analysis.qr_summary(None) == ""


# --- montant annoncé comme dû par le texte ------------------------------------------------------

TAX_TEXT = """Administration fiscale cantonale (exemple)
Genève, le 30 novembre 2026
Décision de taxation
Bénéfice imposable                                   CHF   86'400.00
Impôt cantonal et communal dû                        CHF   12'960.00
Acomptes déjà versés                                 CHF    8'680.00
Solde en notre faveur                                CHF    4'280.00

Le solde de CHF 4'280.00 est exigible dans les 30 jours ; le bordereau suit par pli séparé.
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (TAX_TEXT, (4280.0, "CHF")),
        ("Le solde de CHF 4'280.00 est exigible dans les 30 jours.", (4280.0, "CHF")),
        ("Solde en notre faveur        CHF 1 250.50", (1250.5, "CHF")),
        ("Montant à payer : 1'949.75 CHF", (1949.75, "CHF")),
        ("Der Betrag von EUR 1.234,50 ist zahlbar bis 31.12.2026", (1234.5, "EUR")),
        ("Importo dovuto: CHF 89.90", (89.9, "CHF")),
        ("Solde dû : Fr. 500.-", (500.0, "CHF")),
        # un remboursement n'est pas un montant dû
        ("Solde en votre faveur CHF 500.00, remboursé sous 30 jours", None),
        ("Rückerstattung zu Ihren Gunsten: CHF 120.00, zahlbar auf Ihr Konto", None),
        # un montant sans tournure, une tournure sans montant
        ("Die neue Jahresprämie beträgt CHF 2'340.00 (bisher CHF 2'180.00).", None),
        ("Montant payable à 30 jours net, au moyen du bulletin de versement joint.", None),
        ("Solde du compte au 30.11.2026 : CHF 12'000.00", None),  # « du » sans accent : pas « dû »
        ("Total à payer CHF 0.00", None),
    ],
)
def test_amount_the_letter_states_as_due(text, expected):
    assert stated_amount_due(text) == expected


def test_amount_stated_as_due_but_missing_from_the_record_is_flagged_not_corrected():
    """Cas relevé avec le modèle réel : « Solde en notre faveur » compris comme un remboursement."""
    misread = AnalyseCourrier(
        type_document="fiscal",
        expediteur="Administration fiscale cantonale",
        date_document="2026-11-30",
        resume="Un solde créditeur de CHF 4'280.00 est dû à l'entreprise.",
        delais=[Delai(type="paiement", jours=30, description="Versement du solde créditeur")],
    )
    facts = consolidate(misread, None, TAX_TEXT, received=RECEIVED, today=TODAY)
    assert facts.amount is None  # la règle signale, elle ne corrige pas
    assert "montant_exigible_non_repris" in facts.flags and facts.urgency == "haute"
    payment = next(d for d in facts.deadlines if d.kind == "paiement")
    assert (payment.due_date, payment.source) == ("2026-12-30", "regle")
    assert "CHF 4'280.00" in payment.description and "À vérifier" in payment.description


def test_amount_stated_as_due_is_left_alone_when_the_record_has_one():
    seen = AnalyseCourrier(
        type_document="fiscal",
        date_document="2026-11-30",
        montant_a_payer=4280.0,
        delais=[Delai(type="paiement", jours=30, description="Solde d'impôt")],
    )
    facts = consolidate(seen, None, TAX_TEXT, received=RECEIVED, today=TODAY)
    assert facts.amount == 4280.0 and "montant_exigible_non_repris" not in facts.flags
    payment = next(d for d in facts.deadlines if d.kind == "paiement")
    assert payment.source == "modele" and "Payer CHF 4'280.00" in payment.description
