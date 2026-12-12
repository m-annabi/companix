"""Analyse d'un courrier : appel au modèle, recoupement avec le QR-facture, délais, urgence.

Le modèle propose ; les règles ci-dessous tranchent tout ce qui peut l'être sans lui :
- le montant, l'IBAN et l'échéance lus dans le QR-facture priment sur ce que dit le modèle ;
- un courrier d'autorité, un rappel ou une poursuite est toujours urgent ;
- les délais légaux usuels sont ajoutés même si le modèle les a manqués.
Chaque écart devient un drapeau visible dans l'interface, jamais une correction silencieuse.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from companix import prompts
from companix.llm import OllamaClient
from companix.models import TYPE_DELAI_LABELS, AnalyseCourrier
from companix.qrbill import QrBill
from companix.textfeat import normalize

MAX_TEXT_CHARS = 24000

FLAG_LABELS: dict[str, str] = {
    "analyse_indisponible": "Analyse par le modèle indisponible",
    "analyse_erreur": "Analyse par le modèle en erreur",
    "texte_illisible": "Texte non extrait",
    "qr_invalide": "QR-facture : contrôle échoué",
    "montant_different_du_qr": "Montant du texte différent de celui du QR",
    "echeance_differente_du_qr": "Échéance du texte différente de celle du QR",
    "echeance_manquante": "Montant à payer sans échéance",
    "echeance_depassee": "Échéance dépassée",
    "autorite": "Courrier d'une autorité",
    "delai_legal": "Délai légal ajouté par règle",
    "date_illisible": "Date rendue par le modèle illisible",
}

_AUTHORITY = re.compile(
    r"administration fiscale|administration cantonale des impots|service des contributions|"
    r"administration federale des contributions|\bafc\b|\bestv\b|steuerverwaltung|steueramt|"
    r"amministrazione (?:delle )?contribuzioni|office des poursuites|office des faillites|"
    r"betreibungsamt|konkursamt|ufficio (?:di )?esecuzione|tribunal|gericht\b|ministere public|"
    r"staatsanwaltschaft|caisse (?:cantonale )?de compensation|ausgleichskasse|cassa di compensazione|"
    r"registre du commerce|handelsregister|registro di commercio|office cantonal|office federal|"
    r"bundesamt|inspection du travail|arbeitsinspektorat|\bsuva\b|prefecture"
)


@dataclass
class LegalRule:
    pattern: re.Pattern[str]
    kind: str
    days: int
    label: str


LEGAL_RULES = [
    LegalRule(
        re.compile(r"commandement de payer|zahlungsbefehl|precetto esecutivo"),
        "opposition",
        10,
        "Opposition au commandement de payer : 10 jours dès la notification (art. 74 LP)",
    ),
    LegalRule(
        re.compile(
            r"decision de taxation|avis de taxation|veranlagungsverfugung|veranlagungsverfuegung|decisione di tassazione"
        ),
        "reclamation",
        30,
        "Réclamation contre la taxation : 30 jours dès la notification (art. 132 LIFD)",
    ),
    LegalRule(
        re.compile(r"decision sur reclamation|einspracheentscheid|decisione su reclamo"),
        "recours",
        30,
        "Recours contre la décision sur réclamation : 30 jours dès la notification (art. 140 LIFD)",
    ),
]


@dataclass
class DeadlineItem:
    kind: str
    due_date: str
    description: str
    source: str  # qr | modele | regle
    evidence: str = ""


@dataclass
class LetterFacts:
    """Ce qui est enregistré pour un courrier, une fois le modèle et les règles passés."""

    doc_type: str = "autre"
    sender: str = ""
    subject: str = ""
    summary: str = ""
    doc_date: str | None = None
    amount: float | None = None
    currency: str | None = None
    due_date: str | None = None
    urgency: str = "normale"
    flags: list[str] = field(default_factory=list)
    deadlines: list[DeadlineItem] = field(default_factory=list)


# ------------------------------------------------------------------------------------------------
# Outils
# ------------------------------------------------------------------------------------------------


def parse_date(value: str | None) -> date | None:
    """Date ISO (AAAA-MM-JJ) ; tolère JJ.MM.AAAA si le modèle s'écarte de la consigne."""
    if not value:
        return None
    value = value.strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", value)
    if m:
        year, month, day = m.groups()
    else:
        m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", value)
        if not m:
            return None
        day, month, year = m.groups()
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def format_amount(amount: float | None, currency: str | None = "CHF") -> str:
    """Écriture suisse : CHF 1'949.75."""
    if amount is None:
        return ""
    whole, cents = f"{abs(amount):.2f}".split(".")
    groups = []
    while len(whole) > 3:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    groups.insert(0, whole)
    sign = "-" if amount < 0 else ""
    return f"{currency or 'CHF'} {sign}{chr(39).join(groups)}.{cents}"


def clip_text(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head, tail = int(limit * 0.7), int(limit * 0.25)
    return text[:head] + "\n[… passage omis …]\n" + text[-tail:]


def qr_summary(qr: QrBill | None) -> str:
    if qr is None:
        return ""
    lines = [
        f"Créancier : {', '.join(qr.creditor.display_lines())}",
        f"IBAN : {qr.iban_formatted}",
        f"Montant : {qr.amount if qr.amount is not None else 'non indiqué'} {qr.currency}",
        f"Référence ({qr.reference_type}) : {qr.reference_formatted or 'aucune'}",
    ]
    if qr.message:
        lines.append(f"Communication : {qr.message}")
    if qr.swico:
        if qr.swico.invoice_number:
            lines.append(f"N° de facture : {qr.swico.invoice_number}")
        if qr.swico.invoice_date:
            lines.append(f"Date de facture : {qr.swico.invoice_date}")
        if qr.swico.due_date:
            lines.append(f"Échéance (conditions de paiement) : {qr.swico.due_date}")
    return "\n".join(lines)


def is_authority(sender: str, text: str) -> bool:
    head = normalize(text)[:800]
    return bool(_AUTHORITY.search(normalize(sender)) or _AUTHORITY.search(head))


# ------------------------------------------------------------------------------------------------
# Appel au modèle
# ------------------------------------------------------------------------------------------------


def ask_model(
    llm: OllamaClient,
    *,
    text: str,
    qr: QrBill | None,
    received: date,
    images: list[bytes] | None = None,
) -> AnalyseCourrier:
    user = prompts.analysis_user(
        received=received.isoformat(), qr_summary=qr_summary(qr), text=clip_text(text)
    )
    return llm.chat_json(
        prompts.ANALYSIS_SYSTEM, user, AnalyseCourrier, images=images or None, num_predict=2048
    )


# ------------------------------------------------------------------------------------------------
# Consolidation
# ------------------------------------------------------------------------------------------------


def consolidate(
    analysis: AnalyseCourrier | None,
    qr: QrBill | None,
    text: str,
    *,
    received: date,
    today: date | None = None,
) -> LetterFacts:
    today = today or date.today()
    facts = LetterFacts()
    flags: list[str] = []

    def flag(code: str) -> None:
        if code not in flags:
            flags.append(code)

    if not text.strip():
        flag("texte_illisible")

    llm_due: date | None = None
    if analysis is not None:
        facts.doc_type = analysis.type_document
        facts.sender = analysis.expediteur.strip()
        facts.subject = analysis.objet.strip()
        facts.summary = analysis.resume.strip()
        facts.urgency = analysis.urgence
        doc_date = parse_date(analysis.date_document)
        if analysis.date_document and doc_date is None:
            flag("date_illisible")
        facts.doc_date = doc_date.isoformat() if doc_date else None
        facts.amount = analysis.montant_a_payer
        facts.currency = (analysis.devise or "").upper() or None
        llm_due = parse_date(analysis.echeance_paiement)
        if analysis.echeance_paiement and llm_due is None:
            flag("date_illisible")

    # --- le QR-facture prime ----------------------------------------------------------------------
    qr_due: date | None = None
    if qr is not None:
        if not qr.valid:
            flag("qr_invalide")
        if not facts.sender:
            facts.sender = qr.creditor.name
        if analysis is None:
            facts.doc_type = "facture"
            facts.subject = qr.message or (
                f"Facture {qr.swico.invoice_number}" if qr.swico and qr.swico.invoice_number else ""
            )
        if qr.amount_value is not None:
            if facts.amount is not None and abs(facts.amount - qr.amount_value) > 0.005:
                flag("montant_different_du_qr")
            facts.amount = qr.amount_value
            facts.currency = qr.currency or facts.currency
        qr_due = parse_date(qr.due_date)
        if facts.doc_date is None and qr.swico and qr.swico.invoice_date:
            facts.doc_date = qr.swico.invoice_date

    due = qr_due or llm_due
    if qr_due and llm_due and abs((qr_due - llm_due).days) > 3:
        flag("echeance_differente_du_qr")
    if facts.amount is not None and facts.amount > 0 and facts.currency is None:
        facts.currency = "CHF"

    base = parse_date(facts.doc_date) or received
    deadlines: list[DeadlineItem] = []

    def add(item: DeadlineItem) -> None:
        if not any(d.kind == item.kind and d.due_date == item.due_date for d in deadlines):
            deadlines.append(item)

    # --- délais annoncés par le courrier --------------------------------------------------------
    if analysis is not None:
        for delai in analysis.delais:
            when = parse_date(delai.date)
            computed = False
            if when is None and delai.jours and 0 < delai.jours <= 400:
                when = base + timedelta(days=delai.jours)
                computed = True
            if when is None:
                continue
            if delai.type == "paiement" and due is None:
                due = when
            description = delai.description.strip() or TYPE_DELAI_LABELS.get(delai.type, "Délai")
            if computed:
                description += f" ({delai.jours} jours comptés depuis le {base.strftime('%d.%m.%Y')})"
            if delai.type != "paiement":
                add(
                    DeadlineItem(
                        delai.type, when.isoformat(), description, "modele", delai.extrait.strip()[:300]
                    )
                )

    # --- paiement ---------------------------------------------------------------------------------
    if facts.amount is not None and facts.amount > 0:
        if due is not None:
            facts.due_date = due.isoformat()
            who = f" à {facts.sender}" if facts.sender else ""
            add(
                DeadlineItem(
                    "paiement",
                    facts.due_date,
                    f"Payer {format_amount(facts.amount, facts.currency)}{who}",
                    "qr" if qr_due else "modele",
                )
            )
        elif facts.doc_type in ("facture", "rappel", "poursuite") or qr is not None:
            flag("echeance_manquante")
    elif due is not None:
        facts.due_date = due.isoformat()

    # --- délais légaux usuels ---------------------------------------------------------------------
    normalized = normalize(text)
    for rule in LEGAL_RULES:
        if rule.pattern.search(normalized) and not any(d.kind == rule.kind for d in deadlines):
            when = base + timedelta(days=rule.days)
            add(
                DeadlineItem(
                    rule.kind,
                    when.isoformat(),
                    f"{rule.label}. Date calculée depuis le {base.strftime('%d.%m.%Y')}, à vérifier sur le courrier.",
                    "regle",
                )
            )
            flag("delai_legal")

    # --- urgence ----------------------------------------------------------------------------------
    if is_authority(facts.sender, text):
        flag("autorite")
    soon = today + timedelta(days=10)
    open_dates = [parse_date(d.due_date) for d in deadlines]
    if any(d is not None and d < today for d in open_dates):
        flag("echeance_depassee")
    urgent = (
        "autorite" in flags
        or facts.doc_type in ("rappel", "poursuite")
        or any(d.kind in ("opposition", "reclamation", "recours") for d in deadlines)
        or any(d is not None and d <= soon for d in open_dates)
    )
    if urgent:
        facts.urgency = "haute"

    facts.deadlines = sorted(deadlines, key=lambda d: d.due_date)
    facts.flags = flags
    return facts
