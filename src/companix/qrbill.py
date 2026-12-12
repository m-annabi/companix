"""QR-facture suisse : lecture du contenu du code (Swiss Payments Code) et contrôles.

Tout est déterministe : aucun modèle n'intervient ici. Le contenu décodé du QR fait foi pour le
montant, l'IBAN et la référence ; l'analyse par le modèle de langue est recoupée contre lui.

Références : « Swiss Implementation Guidelines QR-bill » (SIX), structure SPC version 02xx, et
syntaxe Swico S1 pour les informations de facturation.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field

_MOD10_TABLE = (0, 9, 4, 6, 8, 2, 7, 1, 3, 5)


class Party(BaseModel):
    address_type: str = ""
    name: str = ""
    line1: str = ""  # rue (S) ou première ligne d'adresse (K)
    line2: str = ""  # numéro (S) ou seconde ligne d'adresse (K)
    postal_code: str = ""
    town: str = ""
    country: str = ""

    @property
    def is_empty(self) -> bool:
        return not (self.name or self.line1 or self.town)

    def display_lines(self) -> list[str]:
        lines = [self.name]
        if self.address_type == "K":
            lines += [self.line1, self.line2]
        else:
            lines.append(" ".join(x for x in (self.line1, self.line2) if x))
            lines.append(" ".join(x for x in (self.postal_code, self.town) if x))
        return [x for x in lines if x]


class SwicoInfo(BaseModel):
    """Informations de facturation structurées (syntaxe Swico S1)."""

    invoice_number: str = ""
    invoice_date: str | None = None  # AAAA-MM-JJ
    customer_reference: str = ""
    vat_uid: str = ""  # CHE-123.456.789
    vat_date: str = ""
    vat_details: str = ""
    conditions: list[tuple[float, int]] = Field(default_factory=list)  # (escompte %, jours)
    due_date: str | None = None  # date de facture + délai net


class QrBill(BaseModel):
    iban: str = ""
    creditor: Party = Field(default_factory=Party)
    amount: str | None = None  # « 1949.75 », None si le montant est laissé ouvert
    currency: str = ""
    debtor: Party = Field(default_factory=Party)
    reference_type: str = ""  # QRR | SCOR | NON
    reference: str = ""
    message: str = ""
    billing_info: str = ""
    alt_procedures: list[str] = Field(default_factory=list)
    swico: SwicoInfo | None = None
    is_qr_iban: bool = False
    errors: list[str] = Field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def amount_value(self) -> float | None:
        return float(self.amount) if self.amount is not None else None

    @property
    def iban_formatted(self) -> str:
        return format_iban(self.iban)

    @property
    def reference_formatted(self) -> str:
        return format_reference(self.reference_type, self.reference)

    @property
    def due_date(self) -> str | None:
        return self.swico.due_date if self.swico else None


# ------------------------------------------------------------------------------------------------
# Contrôles
# ------------------------------------------------------------------------------------------------


def _alnum_to_digits(text: str) -> str:
    out = []
    for ch in text:
        if ch.isdigit():
            out.append(ch)
        elif "A" <= ch <= "Z":
            out.append(str(ord(ch) - 55))
        else:
            raise ValueError(ch)
    return "".join(out)


def iban_is_valid(iban: str) -> bool:
    """Contrôle ISO 13616 (modulo 97) ; la QR-facture n'admet que des IBAN CH ou LI de 21 caractères."""
    iban = re.sub(r"\s+", "", iban).upper()
    if not re.fullmatch(r"(CH|LI)\d{2}[0-9A-Z]{17}", iban):
        return False
    try:
        return int(_alnum_to_digits(iban[4:] + iban[:4])) % 97 == 1
    except ValueError:
        return False


def is_qr_iban(iban: str) -> bool:
    """Un QR-IBAN porte un identifiant d'établissement (IID) entre 30000 et 31999."""
    iban = re.sub(r"\s+", "", iban).upper()
    return len(iban) == 21 and iban[4:9].isdigit() and 30000 <= int(iban[4:9]) <= 31999


def mod10_recursive(digits: str) -> int:
    """Chiffre de contrôle modulo 10 récursif (références QR et anciens BVR)."""
    carry = 0
    for ch in digits:
        carry = _MOD10_TABLE[(carry + int(ch)) % 10]
    return (10 - carry) % 10


def qr_reference_is_valid(reference: str) -> bool:
    ref = re.sub(r"\s+", "", reference)
    if not re.fullmatch(r"\d{27}", ref):
        return False
    return mod10_recursive(ref[:26]) == int(ref[26])


def creditor_reference_is_valid(reference: str) -> bool:
    """Référence de créancier ISO 11649 (« RF » + 2 chiffres de contrôle + 1 à 21 caractères)."""
    ref = re.sub(r"\s+", "", reference).upper()
    if not re.fullmatch(r"RF\d{2}[0-9A-Z]{1,21}", ref):
        return False
    try:
        return int(_alnum_to_digits(ref[4:] + ref[:4])) % 97 == 1
    except ValueError:
        return False


def format_iban(iban: str) -> str:
    iban = re.sub(r"\s+", "", iban).upper()
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


def format_reference(reference_type: str, reference: str) -> str:
    ref = re.sub(r"\s+", "", reference)
    if reference_type == "QRR" and len(ref) == 27:
        return ref[:2] + " " + " ".join(ref[i : i + 5] for i in range(2, 27, 5))
    if reference_type == "SCOR":
        return " ".join(ref[i : i + 4] for i in range(0, len(ref), 4))
    return ref


# ------------------------------------------------------------------------------------------------
# Swico S1
# ------------------------------------------------------------------------------------------------


def _split_swico(text: str) -> list[str]:
    """Découpe sur « / » en respectant les échappements « \\/ » et « \\\\ »."""
    parts: list[str] = []
    current: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] in "/\\":
            current.append(text[i + 1])
            i += 2
            continue
        if ch == "/":
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


def _yymmdd(value: str) -> date | None:
    if not re.fullmatch(r"\d{6}", value):
        return None
    try:
        return date(2000 + int(value[:2]), int(value[2:4]), int(value[4:6]))
    except ValueError:
        return None


def parse_swico(billing_info: str) -> SwicoInfo | None:
    if not billing_info.startswith("//S1/"):
        return None
    tokens = _split_swico(billing_info[5:])
    tags: dict[str, str] = {}
    for i in range(0, len(tokens) - 1, 2):
        tags[tokens[i].strip()] = tokens[i + 1]
    info = SwicoInfo(
        invoice_number=tags.get("10", ""),
        customer_reference=tags.get("20", ""),
        vat_date=tags.get("31", ""),
        vat_details=tags.get("32", ""),
    )
    invoice_date = _yymmdd(tags.get("11", ""))
    if invoice_date:
        info.invoice_date = invoice_date.isoformat()
    uid = re.sub(r"\D", "", tags.get("30", ""))
    if len(uid) == 9:
        info.vat_uid = f"CHE-{uid[:3]}.{uid[3:6]}.{uid[6:]}"
    for item in tags.get("40", "").split(";"):
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*:\s*(\d+)\s*", item)
        if m:
            info.conditions.append((float(m.group(1)), int(m.group(2))))
    net_days = [days for discount, days in info.conditions if discount == 0]
    if invoice_date and net_days:
        info.due_date = (invoice_date + timedelta(days=max(net_days))).isoformat()
    return info


# ------------------------------------------------------------------------------------------------
# Lecture du contenu SPC
# ------------------------------------------------------------------------------------------------


def looks_like_qr_bill(payload: str) -> bool:
    return payload.lstrip("﻿").startswith("SPC")


def _party(lines: list[str]) -> Party:
    return Party(
        address_type=lines[0],
        name=lines[1],
        line1=lines[2],
        line2=lines[3],
        postal_code=lines[4],
        town=lines[5],
        country=lines[6],
    )


def parse_qr_bill(payload: str) -> QrBill | None:
    """Lit un contenu SPC. Rend None si ce n'est pas une QR-facture ; sinon un QrBill dont
    `errors` liste les contrôles échoués (un QR abîmé reste utile s'il est signalé)."""
    if not looks_like_qr_bill(payload):
        return None
    lines = [ln.strip() for ln in re.split(r"\r\n|\r|\n", payload.lstrip("﻿"))]
    errors: list[str] = []
    if len(lines) < 31:
        errors.append(f"structure incomplète ({len(lines)} lignes sur 31 au moins)")
        lines += [""] * (31 - len(lines))

    if not re.fullmatch(r"02\d\d", lines[1]):
        errors.append(f"version non prise en charge : {lines[1]!r}")
    if lines[2] != "1":
        errors.append(f"codage inattendu : {lines[2]!r}")

    bill = QrBill(
        iban=re.sub(r"\s+", "", lines[3]).upper(),
        creditor=_party(lines[4:11]),
        currency=lines[19].upper(),
        debtor=_party(lines[20:27]),
        reference_type=lines[27].upper(),
        reference=re.sub(r"\s+", "", lines[28]).upper(),
        message=lines[29],
        billing_info=lines[31] if len(lines) > 31 else "",
        alt_procedures=[ln for ln in lines[32:34] if ln],
    )
    bill.is_qr_iban = is_qr_iban(bill.iban)

    if not iban_is_valid(bill.iban):
        errors.append("IBAN invalide (clé de contrôle)")
    if not bill.creditor.name:
        errors.append("créancier manquant")

    amount_text = lines[18]
    if amount_text:
        try:
            amount = Decimal(amount_text)
            if not (Decimal("0") <= amount <= Decimal("999999999.99")) or amount.as_tuple().exponent < -2:
                raise InvalidOperation
            bill.amount = f"{amount:.2f}"
        except (InvalidOperation, ValueError, TypeError):
            errors.append(f"montant illisible : {amount_text!r}")
    if bill.currency not in ("CHF", "EUR"):
        errors.append(f"monnaie inattendue : {bill.currency!r}")

    if bill.reference_type == "QRR":
        if not qr_reference_is_valid(bill.reference):
            errors.append("référence QR invalide (chiffre de contrôle)")
        if not bill.is_qr_iban:
            errors.append("référence QR sans QR-IBAN")
    elif bill.reference_type == "SCOR":
        if not creditor_reference_is_valid(bill.reference):
            errors.append("référence de créancier invalide (ISO 11649)")
        if bill.is_qr_iban:
            errors.append("référence de créancier avec un QR-IBAN")
    elif bill.reference_type == "NON":
        if bill.reference:
            errors.append("référence présente alors que le type est NON")
        if bill.is_qr_iban:
            errors.append("QR-IBAN sans référence QR")
    else:
        errors.append(f"type de référence inconnu : {bill.reference_type!r}")

    if lines[30] != "EPD":
        errors.append("marqueur de fin (EPD) absent")

    bill.swico = parse_swico(bill.billing_info)
    bill.errors = errors
    return bill
