"""Bout en bout sur le lot de démonstration : PDF natif, puis « scan » lu par un faux modèle de vision."""

from __future__ import annotations

import json
import shutil

import pytest

from companix import golden
from companix.demo import DemoTruth
from companix.pdfio import PdfError, PdfSource
from conftest import letters_of, make_pipeline, run_batch, use_fake

TRUTH = DemoTruth()


def spans(db, batch_id) -> list[list[int]]:
    return [json.loads(row["page_indexes"]) for row in letters_of(db, batch_id)]


def test_native_pdf_without_any_model(config, db, demo_pdf):
    """Couche texte + règles + QR : le découpage est juste et les montants sortent sans GPU."""
    pipeline = make_pipeline(config, db)
    batch_id = run_batch(pipeline, demo_pdf)
    batch = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    assert batch["status"] == "pret" and batch["progress_done"] == 9
    assert spans(db, batch_id) == TRUTH.letters

    pages = db.all("SELECT * FROM pages WHERE batch_id = ? ORDER BY idx", (batch_id,))
    assert [p["text_source"] for p in pages[:8]] == ["couche_texte"] * 8
    assert [bool(p["discarded"]) for p in pages] == [False] * 8 + [True]

    letters = letters_of(db, batch_id)
    assert all(row["analysis_status"] == "indisponible" for row in letters)
    assert all(row["review"] == "auto" for row in letters)
    invoice, tax, reminder = letters[0], letters[1], letters[2]
    assert (invoice["doc_type"], invoice["amount"], invoice["due_date"]) == ("facture", 1949.75, "2027-01-01")
    assert invoice["sender"] == "Fiduciaire Lémanique Exemple SA"
    assert reminder["amount"] == 89.90 and "echeance_manquante" in json.loads(reminder["flags"])
    assert "autorite" in json.loads(tax["flags"]) and tax["urgency"] == "haute"
    deadline = db.one("SELECT * FROM deadlines WHERE letter_id = ?", (tax["id"],))
    assert (deadline["kind"], deadline["due_date"], deadline["source"]) == (
        "reclamation",
        "2027-01-11",
        "regle",
    )

    for row in letters:  # un PDF par courrier, avec le bon nombre de pages
        with PdfSource(pipeline.letter_pdf_path(row["pdf_path"])) as pdf:
            assert pdf.page_count == len(json.loads(row["page_indexes"]))
    for index in range(9):
        assert pipeline.page_image_path(batch_id, index).stat().st_size > 1000
        assert pipeline.page_image_path(batch_id, index, thumb=True).exists()


def test_scan_read_by_the_vision_model(config, db, demo_scan_pdf, fake):
    """Pages sans couche texte : transcription, carte de page et fiche viennent du modèle (simulé)."""
    pipeline = make_pipeline(use_fake(config, fake), db)
    batch_id = run_batch(pipeline, demo_scan_pdf)
    assert spans(db, batch_id) == TRUTH.letters

    pages = db.all("SELECT * FROM pages WHERE batch_id = ? ORDER BY idx", (batch_id,))
    assert [p["text_source"] for p in pages] == ["vlm"] * 8 + [""]
    assert len(fake.calls("Tu es un moteur de transcription")) == 8  # jamais d'appel pour la page blanche
    assert len(fake.calls("Tu examines une page scannée")) == 8
    assert len(fake.calls("Tu es l'assistant administratif")) == 5
    assert fake.calls("On te montre deux pages") == []  # aucune transition ambiguë

    by_ordinal = {row["ordinal"]: row for row in letters_of(db, batch_id)}
    assert all(row["analysis_status"] == "ok" and row["model"] == "qwen3.5:9b" for row in by_ordinal.values())

    invoice = by_ordinal[1]
    assert (invoice["doc_type"], invoice["amount"], invoice["due_date"], invoice["urgency"]) == (
        "facture",
        1949.75,
        "2027-01-01",
        "normale",
    )
    assert json.loads(invoice["flags"]) == []
    assert (
        "Données du QR-facture" in fake.calls("Tu es l'assistant administratif")[0]["messages"][1]["content"]
    )

    tax = by_ordinal[2]
    assert (tax["doc_type"], tax["amount"], tax["due_date"], tax["urgency"]) == (
        "fiscal",
        4280.0,
        "2026-12-30",
        "haute",
    )
    kinds = {
        d["kind"]: d["due_date"] for d in db.all("SELECT * FROM deadlines WHERE letter_id = ?", (tax["id"],))
    }
    assert kinds == {"paiement": "2026-12-30", "reclamation": "2026-12-30"}

    reminder = by_ordinal[3]
    assert (reminder["doc_type"], reminder["amount"], reminder["due_date"], reminder["urgency"]) == (
        "rappel",
        89.90,
        "2026-12-11",
        "haute",
    )
    assert "echeance_depassee" in json.loads(reminder["flags"])  # échue la veille de la date simulée

    insurance = by_ordinal[4]
    assert insurance["amount"] is None and json.loads(insurance["analysis"])["langue"] == "de"
    cancel = db.one("SELECT * FROM deadlines WHERE letter_id = ?", (insurance["id"],))
    assert (cancel["kind"], cancel["due_date"]) == ("resiliation", "2026-12-31")
    assert "Kündigung" in cancel["evidence"]

    social = by_ordinal[5]
    assert (social["amount"], social["due_date"]) == (3126.40, "2027-01-10")

    hits = db.search_letters("cotisations")
    assert [h["id"] for h in hits] == [social["id"]]
    assert [h["id"] for h in db.search_letters("fiduciaire lemanique")] == [invoice["id"]]


def test_scan_read_by_tesseract(config, db, demo_scan_pdf):
    """OCR de secours réel, quand Tesseract est installé sur la machine de test."""
    if not shutil.which("tesseract"):
        pytest.skip("tesseract non installé")
    pytest.importorskip("pytesseract")
    config.ocr.engine = "tesseract"
    pipeline = make_pipeline(config, db)
    if not pipeline.reader.tesseract_status()[0]:
        pytest.skip(pipeline.reader.tesseract_status()[1])
    batch_id = run_batch(pipeline, demo_scan_pdf)
    assert spans(db, batch_id) == TRUTH.letters
    pages = db.all("SELECT * FROM pages WHERE batch_id = ? ORDER BY idx", (batch_id,))
    assert [p["text_source"] for p in pages] == ["tesseract"] * 8 + [""]


def test_scan_without_any_text_still_finds_qr_bills_and_is_flagged(config, db, demo_scan_pdf):
    """Ni modèle ni OCR : les QR sont lus, le lot est découpé au mieux et signalé."""
    pipeline = make_pipeline(config, db)
    batch_id = run_batch(pipeline, demo_scan_pdf)
    letters = letters_of(db, batch_id)
    assert db.one("SELECT status FROM batches WHERE id = ?", (batch_id,))["status"] == "pret"
    amounts = sorted(row["amount"] for row in letters if row["amount"])
    assert amounts == [89.90, 1949.75]
    assert any(row["review"] == "a_verifier" for row in letters)
    assert sorted(i for row in letters for i in json.loads(row["page_indexes"])) == list(
        range(8)
    )  # aucune page perdue
    assert [0, 1] in spans(db, batch_id)  # le bulletin seul reste attaché à sa facture


def test_same_file_is_not_ingested_twice(config, db, demo_pdf, tmp_path):
    pipeline = make_pipeline(config, db)
    first, created = pipeline.submit(demo_pdf, "lot.pdf", "test")
    copy = tmp_path / "copie.pdf"
    shutil.copyfile(demo_pdf, copy)
    second, created_again = pipeline.submit(copy, "copie.pdf", "test")
    assert created and not created_again and first == second
    assert db.scalar("SELECT COUNT(*) FROM batches") == 1
    assert db.scalar("SELECT COUNT(*) FROM jobs") == 1


def test_rejected_files(config, db, tmp_path):
    pipeline = make_pipeline(config, db)
    text = tmp_path / "note.pdf"
    text.write_text("ceci n'est pas un PDF", encoding="utf-8")
    with pytest.raises(PdfError, match="n'est pas un PDF"):
        pipeline.submit(text, "note.pdf")
    broken = tmp_path / "casse.pdf"
    broken.write_bytes(b"%PDF-1.7\n" + b"\x00" * 200)
    with pytest.raises(PdfError):
        pipeline.submit(broken, "casse.pdf")
    assert db.scalar("SELECT COUNT(*) FROM batches") == 0


def test_page_limit(config, db, demo_pdf):
    config.server.max_pages = 5
    with pytest.raises(PdfError, match="9 pages"):
        make_pipeline(config, db).submit(demo_pdf, "lot.pdf")


def test_model_outage_then_recovery(config, db, demo_pdf, fake):
    """Ollama arrêté : le lot est découpé quand même ; les fiches arrivent quand il revient."""
    pipeline = make_pipeline(use_fake(config, fake), db)
    fake.fail_status = 503
    batch_id = run_batch(pipeline, demo_pdf)
    letters = letters_of(db, batch_id)
    assert spans(db, batch_id) == TRUTH.letters
    assert {row["analysis_status"] for row in letters} == {"erreur"}
    assert letters[0]["amount"] == 1949.75  # le QR ne dépend pas du modèle

    fake.fail_status = None
    assert pipeline.queue_analysis(batch_id=batch_id) == 5
    pipeline.drain()
    assert {row["analysis_status"] for row in letters_of(db, batch_id)} == {"ok"}


def test_pages_read_after_an_outage_get_a_new_record(config, db, demo_scan_pdf, fake):
    """Scan déposé pendant une panne du modèle : rien n'est lu. « Relire les pages » une fois le modèle
    revenu relit, redécoupe et refait les fiches, y compris celles des courriers dont les pages n'ont pas bougé."""
    pipeline = make_pipeline(use_fake(config, fake), db)
    fake.fail_status = 503
    batch_id = run_batch(pipeline, demo_scan_pdf)
    assert db.scalar("SELECT COUNT(*) FROM pages WHERE batch_id = ? AND text != ''", (batch_id,)) == 0
    stuck = {tuple(json.loads(r["page_indexes"])): r["id"] for r in letters_of(db, batch_id)}
    assert (0, 1) in stuck  # la facture et son bulletin tiennent déjà ensemble grâce au QR

    fake.fail_status = None
    pipeline.reprocess_batch(batch_id)
    pipeline.drain()
    assert spans(db, batch_id) == TRUTH.letters
    invoice = letters_of(db, batch_id)[0]
    assert invoice["id"] == stuck[(0, 1)]  # même courrier, mêmes pages…
    assert (
        invoice["analysis_status"] == "ok" and "2026-1042" in invoice["text"]
    )  # …mais une fiche fondée sur le texte lu
    assert {row["analysis_status"] for row in letters_of(db, batch_id)} == {"ok"}


def test_human_boundaries_are_kept_and_unchanged_letters_keep_their_record(config, db, demo_pdf, fake):
    pipeline = make_pipeline(use_fake(config, fake), db)
    batch_id = run_batch(pipeline, demo_pdf)
    before = {tuple(json.loads(r["page_indexes"])): r for r in letters_of(db, batch_id)}
    db.update("letters", before[(0, 1)]["id"], status="traite", note="payé le 12.12")

    # L'humain fusionne les courriers 2 et 3 (pages 2 et 3) et coupe la lettre allemande après sa page 1.
    new_ids = pipeline.set_boundaries(batch_id, {2, 4, 5, 7}, "moi@example.ch")
    assert spans(db, batch_id) == [[0, 1], [2, 3], [4], [5, 6], [7]]
    assert len(new_ids) == 3
    after = {tuple(json.loads(r["page_indexes"])): r for r in letters_of(db, batch_id)}
    assert after[(0, 1)]["id"] == before[(0, 1)]["id"]
    assert (after[(0, 1)]["status"], after[(0, 1)]["note"]) == ("traite", "payé le 12.12")
    assert after[(7,)]["id"] == before[(7,)]["id"]
    assert all(r["review"] == "valide" and r["confidence"] == 1.0 for r in after.values())
    assert not pipeline.letter_pdf_path(
        before[(2,)]["pdf_path"]
    ).exists()  # l'ancien PDF du courrier fusionné a disparu
    with PdfSource(pipeline.letter_pdf_path(after[(2, 3)]["pdf_path"])) as pdf:
        assert pdf.page_count == 2
    pipeline.drain()
    assert after[(2, 3)]["analysis_status"] == "en_attente"
    assert (
        db.one("SELECT analysis_status FROM letters WHERE id = ?", (after[(2, 3)]["id"],))["analysis_status"]
        == "ok"
    )

    batch = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    assert batch["reviewed_by"] == "moi@example.ch" and batch["reviewed_at"]
    assert (
        db.scalar("SELECT COUNT(*) FROM transitions WHERE batch_id = ? AND source = 'humain'", (batch_id,))
        == 7
    )

    # Le cas étalon est enregistré avec la vérité humaine.
    (case,) = list(config.golden_dir.glob("*.json"))
    assert json.loads(case.read_text(encoding="utf-8"))["expected"] == [[0, 1], [2, 3], [4], [5, 6], [7]]

    # Un retraitement automatique ne revient pas sur la décision humaine.
    pipeline.reprocess_batch(batch_id)
    pipeline.drain()
    assert spans(db, batch_id) == [[0, 1], [2, 3], [4], [5, 6], [7]]
    assert (
        db.one("SELECT status, note FROM letters WHERE id = ?", (before[(0, 1)]["id"],))["note"]
        == "payé le 12.12"
    )


def test_deadline_status_survives_a_new_analysis(config, db, demo_pdf, fake):
    pipeline = make_pipeline(use_fake(config, fake), db)
    batch_id = run_batch(pipeline, demo_pdf)
    invoice = letters_of(db, batch_id)[0]
    db.run("UPDATE deadlines SET status = 'fait' WHERE letter_id = ?", (invoice["id"],))
    pipeline.queue_analysis(letter_id=invoice["id"], only_missing=False)
    pipeline.drain()
    assert db.one("SELECT status FROM deadlines WHERE letter_id = ?", (invoice["id"],))["status"] == "fait"


def test_interrupted_batch_resumes_where_it_stopped(config, db, demo_pdf):
    pipeline = make_pipeline(config, db)
    batch_id, _ = pipeline.submit(demo_pdf, "lot.pdf")
    pipeline.analyze_pages(batch_id)
    db.run("UPDATE pages SET status = 'a_faire', text = '' WHERE batch_id = ? AND idx >= 6", (batch_id,))
    db.run("UPDATE pages SET text = 'déjà lu' WHERE batch_id = ? AND idx = 0", (batch_id,))
    db.run("UPDATE jobs SET status = 'en_cours'")  # comme après une coupure de courant
    assert db.requeue_interrupted_jobs() == 1
    pipeline.drain()
    assert (
        db.one("SELECT text FROM pages WHERE batch_id = ? AND idx = 0", (batch_id,))["text"] == "déjà lu"
    )  # pas relue
    assert db.one("SELECT status, text FROM pages WHERE batch_id = ? AND idx = 7", (batch_id,))[
        "text"
    ].startswith("Caisse")
    assert db.one("SELECT status FROM batches WHERE id = ?", (batch_id,))["status"] == "pret"


def test_one_unreadable_page_does_not_lose_the_batch(config, db, demo_pdf, monkeypatch):
    pipeline = make_pipeline(config, db)
    original = pipeline._read_page

    def flaky(pdf, batch_id, idx):
        if idx == 5:
            raise RuntimeError("page corrompue")
        return original(pdf, batch_id, idx)

    monkeypatch.setattr(pipeline, "_read_page", flaky)
    batch_id = run_batch(pipeline, demo_pdf)
    assert db.one("SELECT status FROM batches WHERE id = ?", (batch_id,))["status"] == "pret"
    pages = sorted(i for row in letters_of(db, batch_id) for i in json.loads(row["page_indexes"]))
    assert pages == list(range(8))  # la page illisible reste dans un courrier, rien n'est perdu
    assert db.one("SELECT text FROM pages WHERE batch_id = ? AND idx = 5", (batch_id,))["text"] == ""


def test_small_payment_slip_page_counts_as_slip_only(config, db):
    """Un bulletin détaché (page plus petite qu'un A5) est rattaché d'office à la page précédente."""
    import numpy as np

    from companix.demo import QR_INVOICE
    from companix.models import PageFeatures

    pipeline = make_pipeline(config, db)
    small, full = np.full((800, 1654), 255, np.uint8), np.full((2339, 1654), 255, np.uint8)
    full[:1200] = 0  # page A4 dont le haut est couvert de texte
    for gray, dpi, expected in (
        (small, 200, True),
        (full, 200, False),
        (np.full((1200, 2480), 255, np.uint8), 300, True),
    ):
        feats = PageFeatures(chars=900, words_main=150)
        pipeline._apply_qr(feats, [QR_INVOICE], gray, dpi)
        assert feats.qr_bill and feats.qr_only is expected and feats.qr_creditor.startswith("Fiduciaire")
    untouched = PageFeatures()
    pipeline._apply_qr(untouched, ["https://example.com"], full, 200)
    assert not untouched.qr_bill


def test_delete_batch_removes_everything(config, db, demo_pdf):
    pipeline = make_pipeline(config, db)
    batch_id = run_batch(pipeline, demo_pdf)
    sha = db.one("SELECT sha256 FROM batches WHERE id = ?", (batch_id,))["sha256"]
    assert pipeline.original_path(sha).exists()
    pipeline.delete_batch(batch_id, "test")
    assert not pipeline.original_path(sha).exists() and not pipeline.batch_dir(batch_id).exists()
    for table in ("batches", "pages", "letters", "deadlines", "transitions"):
        assert db.scalar(f"SELECT COUNT(*) FROM {table}") == 0
    assert db.search_letters("fiduciaire") == []
    assert db.one("SELECT action FROM audit ORDER BY id DESC")["action"] == "lot_supprime"


def test_golden_set_replays_without_model(config, db, demo_pdf):
    pipeline = make_pipeline(config, db)
    batch_id = run_batch(pipeline, demo_pdf)
    golden.save_case(config, db, batch_id)
    (result,) = golden.evaluate(config)
    assert result.metrics["letter_accuracy"] == 1.0
    golden.save_case(config, db, batch_id, golden.parse_letters_spec("1-2,3-4,5-7,8"))
    (result,) = golden.evaluate(config)
    assert result.metrics["letters_exact"] == 3 and result.metrics["boundary_precision"] == 0.75
    summary = golden.summarize([result])
    assert summary["cases"] == 1 and summary["letter_accuracy"] == 0.75
    with pytest.raises(ValueError):
        golden.parse_letters_spec("3-1")
