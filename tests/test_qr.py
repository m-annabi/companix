from __future__ import annotations

import types

import cv2
import numpy as np
import pytest

from companix import qr
from companix.demo import DemoTruth
from companix.pdfio import PdfSource
from companix.qrbill import parse_qr_bill


@pytest.mark.parametrize("fixture", ["demo_pdf", "demo_scan_pdf"])
def test_qr_bills_of_the_demo_batch_are_decoded(fixture, request):
    """Les deux QR du lot sont lus et valides, sur le PDF natif comme sur le « scan »."""
    truth = DemoTruth()
    with PdfSource(request.getfixturevalue(fixture)) as pdf:
        for index in range(pdf.page_count):
            payloads = qr.scan_page(lambda dpi, i=index: pdf.render_gray(i, dpi))
            bills = [b for b in (parse_qr_bill(p) for p in payloads) if b]
            if index in truth.qr_pages:
                assert [b.valid for b in bills] == [True], f"page {index}"
                assert payloads[0] == truth.qr_pages[index]
            else:
                assert bills == [], f"page {index}"


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_qr_survives_tilt_noise_and_blur(demo_pdf, seed):
    """Dégradations plus fortes que celles du lot de démonstration."""
    rng = np.random.default_rng(seed)
    angle = float(rng.uniform(-2.0, 2.0))
    with PdfSource(demo_pdf) as pdf:

        def render(dpi: int) -> np.ndarray:
            gray = pdf.render_gray(1, dpi)
            h, w = gray.shape
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
            gray = cv2.warpAffine(gray, matrix, (w, h), borderValue=255)
            noisy = gray.astype(np.float32) + np.random.default_rng(seed).normal(0, 10, gray.shape)
            return cv2.GaussianBlur(np.clip(noisy, 0, 255).astype(np.uint8), (3, 3), 0)

        payloads = qr.scan_page(render, hint=True)
    assert payloads and parse_qr_bill(payloads[0]).valid


def test_page_without_qr():
    blank = np.full((2339, 1654), 255, np.uint8)
    assert qr.scan_page(lambda dpi: blank) == []


def test_zxing_is_tried_first_and_failures_fall_back_to_opencv(monkeypatch, demo_pdf):
    calls = []

    def read_barcodes(image):
        calls.append(image.shape)
        return [
            types.SimpleNamespace(text="SPC\n0200\n1", format="BarcodeFormat.QRCode"),
            types.SimpleNamespace(text="4006381333931", format="EAN13"),
        ]

    monkeypatch.setattr(qr, "zxingcpp", types.SimpleNamespace(read_barcodes=read_barcodes))
    assert qr.available_decoders() == ["zxing-cpp", "opencv"]
    image = np.full((400, 400), 255, np.uint8)
    payloads, detected = qr.decode_image(image)
    assert payloads == ["SPC\n0200\n1"] and detected and calls  # le code-barres EAN est ignoré

    def broken(image):
        raise RuntimeError("panne du décodeur")

    monkeypatch.setattr(qr, "zxingcpp", types.SimpleNamespace(read_barcodes=broken))
    with PdfSource(demo_pdf) as pdf:
        payloads = qr.scan_page(lambda dpi: pdf.render_gray(1, dpi))
    assert len(payloads) == 1  # OpenCV a pris le relais


def test_real_zxing_reads_the_demo_qr(demo_scan_pdf):
    """Exécuté seulement si zxing-cpp est installé (c'est le cas en intégration continue)."""
    pytest.importorskip("zxingcpp")
    with PdfSource(demo_scan_pdf) as pdf:
        payloads = qr._decode_zxing(pdf.render_gray(1, 200))
    assert payloads and parse_qr_bill(payloads[0]).valid
