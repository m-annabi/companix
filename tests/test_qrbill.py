"""QR-facture : contrôles vérifiés sur les exemples publics de la norme (SIX)."""

from __future__ import annotations

import pytest

from companix import qrbill
from companix.demo import QR_INVOICE, QR_REMINDER


def test_official_examples_pass_the_checks():
    assert qrbill.iban_is_valid("CH44 3199 9123 0008 8901 2")
    assert qrbill.is_qr_iban("CH4431999123000889012")
    assert qrbill.iban_is_valid("CH58 0079 1123 0008 8901 2")
    assert not qrbill.is_qr_iban("CH5800791123000889012")
    assert qrbill.qr_reference_is_valid("21 00000 00003 13947 14300 09017")
    assert qrbill.creditor_reference_is_valid("RF18 5390 0754 7034")
    assert qrbill.mod10_recursive("21000000000313947143000901") == 7


@pytest.mark.parametrize(
    "iban",
    [
        "CH4431999123000889013",
        "DE89370400440532013000",
        "CH44319991230008890",
        "",
        "CH44 3199 9123 0008 89X1 2!",
    ],
)
def test_invalid_ibans(iban):
    assert not qrbill.iban_is_valid(iban)


def test_invalid_references():
    assert not qrbill.qr_reference_is_valid("210000000003139471430009018")
    assert not qrbill.qr_reference_is_valid("12345")
    assert not qrbill.creditor_reference_is_valid("RF18 5390 0754 7035")
    assert not qrbill.creditor_reference_is_valid("XX18539007547034")


def test_parse_invoice_with_swico():
    bill = qrbill.parse_qr_bill(QR_INVOICE)
    assert bill is not None and bill.valid, bill.errors
    assert bill.amount == "1949.75" and bill.amount_value == 1949.75
    assert bill.currency == "CHF"
    assert bill.is_qr_iban and bill.reference_type == "QRR"
    assert bill.creditor.name == "Fiduciaire Lémanique Exemple SA"
    assert bill.creditor.display_lines() == [
        "Fiduciaire Lémanique Exemple SA",
        "Quai des Exemples 8",
        "1201 Genève",
    ]
    assert bill.iban_formatted == "CH44 3199 9123 0008 8901 2"
    assert bill.reference_formatted == "21 00000 00003 13947 14300 09017"
    assert bill.swico is not None
    assert bill.swico.invoice_number == "2026-1042"
    assert bill.swico.invoice_date == "2026-12-02"
    assert bill.swico.vat_uid == "CHE-106.017.086"
    assert bill.due_date == "2027-01-01"  # 2 décembre + 30 jours


def test_parse_reminder_with_creditor_reference_and_no_billing_info():
    bill = qrbill.parse_qr_bill(QR_REMINDER)
    assert bill is not None and bill.valid, bill.errors
    assert bill.reference_type == "SCOR" and not bill.is_qr_iban
    assert bill.amount == "89.90"
    assert bill.swico is None and bill.due_date is None


def test_windows_line_endings_and_bom():
    bill = qrbill.parse_qr_bill("﻿" + QR_INVOICE.replace("\n", "\r\n"))
    assert bill is not None and bill.valid, bill.errors


def test_not_a_qr_bill():
    assert qrbill.parse_qr_bill("https://example.com/publicite") is None
    assert qrbill.parse_qr_bill("") is None


def test_damaged_payload_is_kept_but_flagged():
    lines = QR_INVOICE.split("\n")
    lines[3] = "CH4431999123000889013"  # IBAN faux
    lines[18] = "19x9.75"  # montant illisible
    bill = qrbill.parse_qr_bill("\n".join(lines))
    assert bill is not None and not bill.valid
    assert any("IBAN" in e for e in bill.errors)
    assert any("montant" in e for e in bill.errors)
    assert bill.amount is None


def test_truncated_payload():
    bill = qrbill.parse_qr_bill("\n".join(QR_INVOICE.split("\n")[:12]))
    assert bill is not None and not bill.valid
    assert any("incomplète" in e for e in bill.errors)


def test_reference_must_match_iban_kind():
    lines = QR_INVOICE.split("\n")
    lines[3] = "CH5800791123000889012"  # IBAN ordinaire avec une référence QR
    bill = qrbill.parse_qr_bill("\n".join(lines))
    assert bill is not None and "référence QR sans QR-IBAN" in bill.errors


def test_open_amount_and_combined_address():
    lines = QR_REMINDER.split("\n")
    lines[18] = ""  # montant laissé ouvert
    lines[4:11] = ["K", "Télécom Exemple SA", "Avenue du Réseau 45", "1003 Lausanne", "", "", "CH"]
    bill = qrbill.parse_qr_bill("\n".join(lines))
    assert bill is not None and bill.valid, bill.errors
    assert bill.amount is None and bill.amount_value is None
    assert bill.creditor.display_lines() == ["Télécom Exemple SA", "Avenue du Réseau 45", "1003 Lausanne"]


def test_swico_escapes_and_discount_terms():
    info = qrbill.parse_swico(r"//S1/10/A\/B-1\\2/11/260115/40/2:10;0:60")
    assert info is not None
    assert info.invoice_number == "A/B-1\\2"
    assert info.conditions == [(2.0, 10), (0.0, 60)]
    assert info.due_date == "2026-03-16"
    assert qrbill.parse_swico("Texte libre") is None
