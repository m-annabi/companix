"""Lot de démonstration : un faux lot de courrier scanné, 9 pages et 5 courriers fictifs.

Sert aux tests automatiques et à un premier essai sur le PC, sans aucun document réel. Toutes les
sociétés sont inventées ; les IBAN et références sont les exemples publics de la norme QR-facture.
Demande reportlab (`pip install -e ".[dev]"`).
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

RECIPIENT_NAME = "Atelier Démo SA"
RECIPIENT_LINES = ["Rue de l'Exemple 12", "1204 Genève"]

QR_INVOICE = "\n".join(
    [
        "SPC", "0200", "1", "CH4431999123000889012",
        "S", "Fiduciaire Lémanique Exemple SA", "Quai des Exemples", "8", "1201", "Genève", "CH",
        "", "", "", "", "", "", "",
        "1949.75", "CHF",
        "S", RECIPIENT_NAME, "Rue de l'Exemple", "12", "1204", "Genève", "CH",
        "QRR", "210000000003139471430009017", "Facture 2026-1042", "EPD",
        "//S1/10/2026-1042/11/261202/30/106017086/40/0:30",
    ]
)  # fmt: skip

QR_REMINDER = "\n".join(
    [
        "SPC", "0200", "1", "CH5800791123000889012",
        "S", "Télécom Exemple SA", "Avenue du Réseau", "45", "1003", "Lausanne", "CH",
        "", "", "", "", "", "", "",
        "89.90", "CHF",
        "S", RECIPIENT_NAME, "Rue de l'Exemple", "12", "1204", "Genève", "CH",
        "SCOR", "RF18539007547034", "Rappel facture 88-2231", "EPD",
    ]
)  # fmt: skip


@dataclass
class DemoTruth:
    """Vérité terrain du lot de démonstration (index de page à partir de 0)."""

    letters: list[list[int]] = field(default_factory=lambda: [[0, 1], [2], [3], [4, 5, 6], [7]])
    blank_pages: list[int] = field(default_factory=lambda: [8])
    qr_pages: dict[int, str] = field(default_factory=lambda: {1: QR_INVOICE, 3: QR_REMINDER})
    page_count: int = 9


def _require_reportlab():
    try:
        from reportlab.graphics import renderPDF
        from reportlab.graphics.barcode.qr import QrCodeWidget
        from reportlab.graphics.shapes import Drawing
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas
    except ImportError as exc:  # pragma: no cover - dépend de l'installation
        raise RuntimeError(
            'Le lot de démonstration demande reportlab : pip install -e ".[dev]" (ou pip install reportlab).'
        ) from exc
    return renderPDF, QrCodeWidget, Drawing, A4, mm, canvas


def _vector_pdf() -> bytes:
    renderPDF, QrCodeWidget, Drawing, A4, mm, canvas = _require_reportlab()
    width, height = A4
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Lot de démonstration companix")

    def text(
        x_mm: float,
        y_mm: float,
        lines: list[str],
        *,
        size: float = 10.5,
        bold: bool = False,
        leading: float = 5.0,
    ):
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        y = y_mm
        for line in lines:
            c.drawString(x_mm * mm, y * mm, line)
            y -= leading
        return y

    def letterhead(name: str, lines: list[str]):
        text(20, 280, [name], size=14, bold=True)
        text(20, 274, lines, size=8.5, leading=3.8)
        c.setLineWidth(0.4)
        c.line(20 * mm, 262 * mm, 190 * mm, 262 * mm)

    def recipient():
        text(118, 245, [RECIPIENT_NAME, *RECIPIENT_LINES], size=10.5)

    def footer(marker: str):
        c.setFont("Helvetica", 8.5)
        c.drawCentredString(width / 2, 12 * mm, marker)

    def qr_code(payload: str, x_mm: float, y_mm: float):
        widget = QrCodeWidget(payload, barLevel="M")
        x0, y0, x1, y1 = widget.getBounds()
        size = 46 * mm
        drawing = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
        drawing.add(widget)
        renderPDF.draw(drawing, c, x_mm * mm, y_mm * mm)
        cx, cy = x_mm * mm + size / 2, y_mm * mm + size / 2
        c.setFillColorRGB(1, 1, 1)
        c.rect(cx - 4 * mm, cy - 4 * mm, 8 * mm, 8 * mm, stroke=0, fill=1)
        c.setFillColorRGB(0, 0, 0)
        c.rect(cx - 3.5 * mm, cy - 3.5 * mm, 7 * mm, 7 * mm, stroke=0, fill=1)
        c.setFillColorRGB(1, 1, 1)
        c.rect(cx - 0.58 * mm, cy - 1.95 * mm, 1.17 * mm, 3.9 * mm, stroke=0, fill=1)
        c.rect(cx - 1.95 * mm, cy - 0.58 * mm, 3.9 * mm, 1.17 * mm, stroke=0, fill=1)
        c.setFillColorRGB(0, 0, 0)

    def payment_part(payload: str, *, iban: str, creditor: list[str], reference: str, amount: str, info: str):
        """Section paiement en bas de page (105 mm), mise en page simplifiée."""
        c.setDash(2, 2)
        c.line(0, 105 * mm, width, 105 * mm)
        c.line(62 * mm, 0, 62 * mm, 105 * mm)
        c.setDash()
        text(5, 97, ["Récépissé"], size=11, bold=True)
        y = text(5, 90, ["Compte / Payable à"], size=6, bold=True, leading=3)
        y = text(5, y, [iban, *creditor], size=8, leading=3.3)
        y = text(5, y - 2, ["Référence"], size=6, bold=True, leading=3)
        y = text(5, y, [reference], size=8, leading=3.3)
        y = text(5, y - 2, ["Payable par"], size=6, bold=True, leading=3)
        text(5, y, [RECIPIENT_NAME, *RECIPIENT_LINES], size=8, leading=3.3)
        text(5, 30, ["Monnaie      Montant"], size=6, bold=True)
        text(5, 26, [f"CHF            {amount}"], size=8)
        text(67, 97, ["Section paiement"], size=11, bold=True)
        qr_code(payload, 67, 42)
        text(67, 30, ["Monnaie      Montant"], size=8, bold=True)
        text(67, 25, [f"CHF            {amount}"], size=10)
        y = text(118, 97, ["Compte / Payable à"], size=8, bold=True, leading=4)
        y = text(118, y, [iban, *creditor], size=10, leading=4.2)
        y = text(118, y - 2, ["Référence"], size=8, bold=True, leading=4)
        y = text(118, y, [reference], size=10, leading=4.2)
        y = text(118, y - 2, ["Informations supplémentaires"], size=8, bold=True, leading=4)
        y = text(118, y, [info], size=10, leading=4.2)
        y = text(118, y - 2, ["Payable par"], size=8, bold=True, leading=4)
        text(118, y, [RECIPIENT_NAME, *RECIPIENT_LINES], size=10, leading=4.2)

    # --- Courrier 1, page 1 : facture ---------------------------------------------------------
    letterhead("Fiduciaire Lémanique Exemple SA", ["Quai des Exemples 8, 1201 Genève", "TVA CHE-106.017.086"])
    recipient()
    text(118, 222, ["Genève, le 2 décembre 2026"])
    text(20, 208, ["Facture n° 2026-1042"], size=13, bold=True)
    text(20, 200, ["Concerne : tenue de la comptabilité, 3e trimestre 2026"], bold=True)
    y = text(
        20,
        188,
        ["Madame, Monsieur,", "", "Nous vous prions de trouver ci-dessous le détail de nos prestations :"],
    )
    y = text(
        20,
        y - 4,
        [
            "Tenue de la comptabilité, juillet à septembre 2026          12.50 h      CHF  1'500.00",
            "Décompte TVA du 3e trimestre 2026                             2.00 h      CHF    300.00",
            "Frais de port et débours                                                    CHF      3.60",
            "TVA 8,1 %                                                                   CHF    146.15",
        ],
        size=9.5,
    )
    text(
        20,
        y - 4,
        ["Total à payer                                                       CHF  1'949.75"],
        bold=True,
    )
    text(
        20,
        y - 20,
        [
            "Montant payable à 30 jours net, au moyen du bulletin de versement joint.",
            "",
            "Nous vous remercions de votre confiance et vous adressons nos salutations distinguées.",
            "",
            "Fiduciaire Lémanique Exemple SA",
        ],
    )
    footer("Page 1/2")
    c.showPage()

    # --- Courrier 1, page 2 : bulletin de versement seul ---------------------------------------
    payment_part(
        QR_INVOICE,
        iban="CH44 3199 9123 0008 8901 2",
        creditor=["Fiduciaire Lémanique Exemple SA", "Quai des Exemples 8", "1201 Genève"],
        reference="21 00000 00003 13947 14300 09017",
        amount="1 949.75",
        info="Facture 2026-1042",
    )
    c.showPage()

    # --- Courrier 2 : décision de taxation -----------------------------------------------------
    letterhead(
        "Administration fiscale cantonale (exemple)",
        ["Service de taxation des personnes morales", "Case postale 0000, 1211 Genève 3"],
    )
    recipient()
    text(118, 222, ["Genève, le 30 novembre 2026"])
    text(20, 208, ["Décision de taxation"], size=13, bold=True)
    text(20, 200, ["Concerne : impôt sur le bénéfice et le capital, période fiscale 2025"], bold=True)
    text(20, 192, ["N° de contribuable : 000.000.000"], size=9.5)
    text(
        20,
        180,
        [
            "Madame, Monsieur,",
            "",
            "Sur la base de la déclaration déposée, nous avons arrêté votre taxation pour la période",
            "fiscale 2025 comme suit :",
            "",
            "Bénéfice imposable                                   CHF   86'400.00",
            "Impôt cantonal et communal dû                        CHF   12'960.00",
            "Acomptes déjà versés                                 CHF    8'680.00",
            "Solde en notre faveur                                CHF    4'280.00",
            "",
            "Le solde de CHF 4'280.00 est exigible dans les 30 jours ; le bordereau suit par pli séparé.",
            "",
            "Voies de droit : la présente décision peut faire l'objet d'une réclamation écrite et",
            "motivée dans les 30 jours dès sa notification, auprès de l'administration fiscale.",
            "",
            "Veuillez agréer, Madame, Monsieur, nos salutations distinguées.",
        ],
    )
    c.showPage()

    # --- Courrier 3 : rappel avec section paiement sur la même page ------------------------------
    letterhead("Télécom Exemple SA", ["Avenue du Réseau 45, 1003 Lausanne"])
    recipient()
    text(118, 222, ["Lausanne, le 1er décembre 2026"])
    text(20, 208, ["1er rappel"], size=13, bold=True)
    text(20, 200, ["Concerne : facture n° 88-2231 du 15.10.2026, restée impayée"], bold=True)
    text(
        20,
        188,
        [
            "Madame, Monsieur,",
            "",
            "Sauf erreur de notre part, le montant de CHF 89.90 de la facture citée en marge ne nous",
            "est pas parvenu. Nous vous prions de le régler dans les 10 jours. Passé ce délai, des",
            "frais de rappel de CHF 20.00 seront facturés.",
            "",
            "Meilleures salutations",
            "Télécom Exemple SA, service clients",
        ],
    )
    payment_part(
        QR_REMINDER,
        iban="CH58 0079 1123 0008 8901 2",
        creditor=["Télécom Exemple SA", "Avenue du Réseau 45", "1003 Lausanne"],
        reference="RF18 5390 0754 7034",
        amount="89.90",
        info="Rappel facture 88-2231",
    )
    c.showPage()

    # --- Courrier 4 : lettre de trois pages en allemand -----------------------------------------
    body_de = [
        [
            "Sehr geehrte Damen und Herren",
            "",
            "Wir informieren Sie über die Anpassung Ihrer Betriebshaftpflichtversicherung per",
            "1. Januar 2027. Aufgrund der Schadenentwicklung der letzten Jahre passen wir die",
            "Prämie und einzelne Bedingungen an.",
            "",
            "Die neue Jahresprämie beträgt CHF 2'340.00 (bisher CHF 2'180.00). Die Prämienrechnung",
            "erhalten Sie separat im Dezember 2026.",
            "",
            "Die wichtigsten Änderungen finden Sie auf den folgenden Seiten.",
        ],
        [
            "Übersicht der Änderungen",
            "",
            "1. Versicherungssumme: unverändert CHF 5'000'000 pro Ereignis.",
            "2. Selbstbehalt: neu CHF 1'000 pro Schadenfall (bisher CHF 500).",
            "3. Deckungserweiterung: Cyber-Grunddeckung bis CHF 50'000 ist neu eingeschlossen.",
            "4. Vertragsdauer: Verlängerung um ein Jahr bis 31. Dezember 2027.",
            "",
            "Die allgemeinen Versicherungsbedingungen (AVB), Ausgabe 2027, ersetzen die Ausgabe 2023.",
        ],
        [
            "Ihr Kündigungsrecht",
            "",
            "Sind Sie mit der Anpassung nicht einverstanden, können Sie den Vertrag auf den Zeitpunkt",
            "der Änderung kündigen. Die Kündigung muss bis spätestens 31. Dezember 2026 schriftlich",
            "bei uns eintreffen. Ohne Ihren Gegenbericht gilt die Anpassung als genehmigt.",
            "",
            "Für Fragen stehen wir Ihnen gerne zur Verfügung.",
            "",
            "Freundliche Grüsse",
            "Versicherung Beispiel AG",
        ],
    ]
    for n, body in enumerate(body_de, start=1):
        letterhead("Versicherung Beispiel AG", ["Musterstrasse 1, 8001 Zürich"])
        if n == 1:
            recipient()
            text(118, 222, ["Zürich, 28. November 2026"])
            text(20, 208, ["Betreff: Police Nr. 12.345.678, Vertragsanpassung per 01.01.2027"], bold=True)
            text(20, 196, body)
        else:
            text(20, 250, body)
        footer(f"Seite {n}/3")
        c.showPage()

    # --- Courrier 5 : décompte de cotisations, verso blanc ---------------------------------------
    letterhead("Caisse de compensation Exemple", ["Rue des Cotisations 3, 1211 Genève 11"])
    recipient()
    text(118, 222, ["Genève, le 27 novembre 2026"])
    text(20, 208, ["Décompte de cotisations AVS/AI/APG"], size=13, bold=True)
    text(20, 200, ["Concerne : 4e trimestre 2026, n° d'affilié 000.0000"], bold=True)
    text(
        20,
        188,
        [
            "Madame, Monsieur,",
            "",
            "Vous trouverez ci-dessous le décompte de vos cotisations pour le 4e trimestre 2026.",
            "",
            "Masse salariale déclarée                              CHF   29'500.00",
            "Cotisations AVS/AI/APG et AC (employeur et salariés)  CHF    3'126.40",
            "",
            "Le montant de CHF 3'126.40 est payable jusqu'au 10.01.2027 sur le compte",
            "CH93 0076 2011 6238 5295 7, avec la mention de votre numéro d'affilié.",
            "Passé ce délai, des intérêts moratoires de 5 % sont dus.",
            "",
            "Avec nos salutations les meilleures",
            "Caisse de compensation Exemple",
        ],
    )
    c.showPage()

    # --- Verso blanc ----------------------------------------------------------------------------
    c.showPage()
    c.save()
    return buf.getvalue()


def _scan_like(pdf_bytes: bytes, seed: int = 0) -> bytes:
    """Transforme le PDF vectoriel en « scan » : pages en image, légèrement penchées et bruitées,
    sans couche texte."""
    import cv2
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image

    _, _, _, A4, _, canvas = _require_reportlab()
    from reportlab.lib.utils import ImageReader

    rng = np.random.default_rng(seed)
    doc = pdfium.PdfDocument(pdf_bytes)
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4)
    try:
        for index in range(len(doc)):
            page = doc[index]
            gray = page.render(scale=200 / 72, grayscale=True).to_numpy()
            if gray.ndim == 3:
                gray = gray[:, :, 0]
            gray = np.ascontiguousarray(gray)
            angle = float(rng.uniform(-0.6, 0.6))
            h, w = gray.shape
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
            gray = cv2.warpAffine(gray, matrix, (w, h), borderValue=255)
            gray = cv2.GaussianBlur(gray, (3, 3), 0)
            noise = rng.normal(0, 6, gray.shape)
            gray = np.clip(gray.astype(np.float32) * 0.97 + noise, 0, 255).astype(np.uint8)
            jpeg = io.BytesIO()
            Image.fromarray(gray).save(jpeg, format="JPEG", quality=80)
            jpeg.seek(0)
            c.drawImage(ImageReader(jpeg), 0, 0, width=A4[0], height=A4[1])
            c.showPage()
            page.close()
    finally:
        doc.close()
    c.save()
    return out.getvalue()


def build_demo_batch(path: Path | str, *, scan: bool = False, seed: int = 0) -> DemoTruth:
    """Écrit le lot de démonstration. `scan=True` produit des pages en image (sans couche texte)."""
    data = _vector_pdf()
    if scan:
        data = _scan_like(data, seed)
    Path(path).write_bytes(data)
    return DemoTruth()
