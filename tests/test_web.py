"""Interface web et API, en mode local, sur le lot de démonstration."""

from __future__ import annotations

import io
import re

import pytest
from starlette.testclient import TestClient

from companix.web import app as webapp
from companix.web.app import create_app
from conftest import TODAY, use_fake


@pytest.fixture
def site(config, fake):
    """Application complète branchée sur le faux modèle ; la file est vidée à la main (`drain`)."""
    guard = create_app(use_fake(config, fake), start_worker=False)
    guard.core.pipeline.clock = lambda: TODAY
    with TestClient(
        guard, base_url=f"http://127.0.0.1:{config.server.port}", follow_redirects=False
    ) as client:
        client.core = guard.core
        yield client


def upload(client, path, name="lot.pdf"):
    with path.open("rb") as fh:
        return client.post("/lots", files={"fichier": (name, fh, "application/pdf")})


@pytest.fixture
def loaded(site, demo_pdf):
    response = upload(site, demo_pdf)
    assert response.status_code == 303 and response.headers["location"] == "/lots/1?msg=lot_recu"
    site.core.db.run("UPDATE batches SET received_at = ? WHERE id = 1", (f"{TODAY.isoformat()}T08:00:00Z",))
    site.core.pipeline.drain()
    return site


def test_empty_dashboard_invites_to_drop_a_batch(site):
    page = site.get("/")
    assert page.status_code == 200
    assert "Aucun courrier en attente" in page.text and "Déposer un lot" in page.text
    assert site.get("/lots").status_code == 200 and "Aucun lot" in site.get("/lots").text
    assert "Aucun courrier ne correspond" in site.get("/courriers").text


def test_upload_shows_progress_then_results(site, demo_pdf):
    assert upload(site, demo_pdf).status_code == 303
    waiting = site.get("/lots/1")
    assert "Traitement en cours" in waiting.text and 'data-poll="/api/v1/lots/1"' in waiting.text
    assert site.get("/api/v1/lots/1").json()["statut"] == "en_file"
    site.core.pipeline.drain()
    data = site.get("/api/v1/lots/1").json()
    assert data["statut"] == "pret" and data["pages_lues"] == 9 and data["analyses_en_attente"] == 0
    assert [c["pages"] for c in data["courriers"]] == [[0, 1], [2], [3], [4, 5, 6], [7]]
    done = site.get("/lots/1")
    assert "Découpage" in done.text and done.text.count('name="coupe"') == 7
    assert done.text.count("checked") == 4  # quatre coups de ciseaux pour cinq courriers


def test_same_file_again_leads_to_the_existing_batch(loaded, demo_pdf):
    again = upload(loaded, demo_pdf, "autre-nom.pdf")
    assert again.headers["location"] == "/lots/1?msg=lot_existant"
    assert "déjà été déposé" in loaded.get(again.headers["location"]).text


def test_rejected_uploads_explain_why(site, demo_pdf):
    not_pdf = site.post("/lots", files={"fichier": ("notes.pdf", io.BytesIO(b"bonjour"), "application/pdf")})
    assert not_pdf.status_code == 400 and "n&#39;est pas un PDF" in not_pdf.text
    assert site.post("/lots", data={"autre": "champ"}).status_code == 400
    site.core.config.server.max_upload_mb = 0
    too_big = upload(site, demo_pdf)
    assert too_big.status_code == 413 and "trop volumineux" in too_big.text
    assert site.core.db.scalar("SELECT COUNT(*) FROM batches") == 0
    assert list(site.core.config.tmp_dir.iterdir()) == []  # aucun fichier temporaire oublié


def test_dashboard_orders_by_urgency_and_shows_amounts(loaded):
    page = loaded.get("/").text
    assert "5 courriers, dont 3 urgents" in page
    senders = re.findall(r'class="entry-sender">([^<]+)<', page)
    assert set(senders[:3]) == {
        "Télécom Exemple SA",
        "Administration fiscale cantonale (exemple)",
        "Caisse de compensation Exemple",
    }
    assert "CHF 1&#39;949.75" in page and "CHF 89.90" in page
    assert "Paiement le 11.12.2026" in page and "hier" in page  # le rappel, échu la veille de la date simulée
    assert "Réclamation" in page and "30.12.2026" in page


def test_letter_page_shows_summary_payment_slip_and_deadlines(loaded):
    page = loaded.get("/courriers/1").text
    assert "Fiduciaire Lémanique Exemple SA" in page and "Section paiement" in page
    assert "CH44 3199 9123 0008 8901 2" in page and 'data-copy="CH4431999123000889012"' in page
    assert "21 00000 00003 13947 14300 09017" in page
    assert "Lu dans le code QR, contrôles réussis" in page
    assert "à payer le 01.01.2027" in page and "Reçu le 12.12.2026" in page
    assert page.count("/image") >= 4  # deux pages, image et lien
    tax = loaded.get("/courriers/2").text
    assert "Fiscalité" in tax and "Impôt sur le bénéfice et le capital" in tax
    assert "Lu par le modèle dans le texte, sans code QR" in tax
    assert "Courrier d&#39;une autorité" in tax


def test_page_images_and_pdf_downloads(loaded):
    image = loaded.get("/pages/1/image")
    assert (
        image.status_code == 200
        and image.headers["content-type"] == "image/jpeg"
        and image.content[:2] == b"\xff\xd8"
    )
    assert image.headers["cache-control"] == "no-store"
    thumb = loaded.get("/pages/1/image?t=1")
    assert 0 < len(thumb.content) < len(image.content)
    pdf = loaded.get("/courriers/1/pdf")
    assert pdf.content[:5] == b"%PDF-"
    assert (
        pdf.headers["content-disposition"]
        == 'attachment; filename="2026-12-02_fiduciaire-lemanique-exemple-sa_facture.pdf"'
    )
    original = loaded.get("/lots/1/original")
    assert original.content[:5] == b"%PDF-" and "lot.pdf" in original.headers["content-disposition"]
    assert (
        loaded.get("/pages/999/image").status_code == 404
        and loaded.get("/courriers/999/pdf").status_code == 404
    )


def test_marking_paid_and_done_closes_deadlines(loaded):
    db = loaded.core.db
    paid = loaded.post("/courriers/1/statut", data={"paye": "1", "note": "E-banking du 12.12"})
    assert paid.headers["location"] == "/courriers/1?msg=enregistre"
    row = db.one("SELECT * FROM letters WHERE id = 1")
    assert (row["paid"], row["note"], row["status"]) == (1, "E-banking du 12.12", "nouveau")
    assert db.one("SELECT status FROM deadlines WHERE letter_id = 1")["status"] == "fait"
    assert "payé" in loaded.get("/courriers/1").text

    loaded.post("/courriers/2/statut", data={"statut": "traite"})
    assert db.scalar("SELECT COUNT(*) FROM deadlines WHERE letter_id = 2 AND status = 'ouvert'") == 0
    assert "4 courriers" in loaded.get("/").text
    assert db.one("SELECT actor, action FROM audit ORDER BY id DESC")["action"] == "courrier_modifie"

    loaded.post(
        "/courriers/2/statut", data={"statut": "inconnu", "paye": "7"}
    )  # valeurs hors liste : ignorées
    assert db.one("SELECT status, paid FROM letters WHERE id = 2")["status"] == "traite"


def test_redirect_target_cannot_leave_the_site(loaded):
    response = loaded.post("/courriers/1/statut", data={"paye": "1", "retour": "https://attaquant.example/"})
    assert response.headers["location"] == "/courriers/1?msg=enregistre"
    response = loaded.post("/courriers/1/statut", data={"paye": "1", "retour": "//attaquant.example/"})
    assert response.headers["location"] == "/courriers/1?msg=enregistre"


def test_deadline_can_be_closed_and_reopened(loaded):
    db = loaded.core.db
    deadline = db.one("SELECT id FROM deadlines WHERE letter_id = 4")
    loaded.post(f"/echeances/{deadline['id']}/statut", data={"statut": "fait"})
    assert db.one("SELECT status FROM deadlines WHERE id = ?", (deadline["id"],))["status"] == "fait"
    assert "Rouvrir" in loaded.get("/courriers/4").text
    loaded.post(f"/echeances/{deadline['id']}/statut", data={"statut": "ouvert"})
    assert db.one("SELECT status FROM deadlines WHERE id = ?", (deadline["id"],))["status"] == "ouvert"
    assert loaded.post("/echeances/999/statut", data={"statut": "fait"}).status_code == 404


def test_boundaries_can_be_corrected_from_the_batch_page(loaded):
    response = loaded.post(
        "/lots/1/decoupage", data={"coupe": ["2", "4", "7"]}
    )  # fusionne les pages 3 et 4 du lot
    assert response.headers["location"] == "/lots/1?msg=decoupage_valide"
    data = loaded.get("/api/v1/lots/1").json()
    assert [c["pages"] for c in data["courriers"]] == [[0, 1], [2, 3], [4, 5, 6], [7]]
    assert data["decoupage_valide"] and data["analyses_en_attente"] == 1
    assert "Analyse en cours : 1 courrier" in loaded.get("/lots/1").text
    loaded.core.pipeline.drain()
    assert loaded.get("/api/v1/lots/1").json()["analyses_en_attente"] == 0
    assert "Découpage validé le" in loaded.get("/lots/1").text


def test_search_and_filters(loaded):
    hits = loaded.get("/courriers", params={"q": "Kündigung"}).text
    assert "Versicherung Beispiel AG" in hits and "Télécom" not in hits
    assert "Aucun courrier ne contient" in loaded.get("/courriers", params={"q": "introuvable"}).text
    fiscal = loaded.get("/courriers", params={"statut": "tous", "type": "fiscal"}).text
    assert "1 courrier." in fiscal and "Administration fiscale" in fiscal
    loaded.post("/courriers/5/statut", data={"statut": "archive"})
    assert "Caisse de compensation" in loaded.get("/courriers", params={"statut": "archive"}).text
    assert "Caisse de compensation" not in loaded.get("/courriers").text  # par défaut : à traiter


def test_calendar_export(loaded):
    response = loaded.get("/echeances.ics")
    assert response.headers["content-type"].startswith("text/calendar")
    body = response.text
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n")
    assert body.count("BEGIN:VEVENT") == 6
    assert "DTSTART;VALUE=DATE:20270101" in body and "DTEND;VALUE=DATE:20270102" in body
    assert all(len(line.encode("utf-8")) <= 75 for line in body.split("\r\n"))
    assert "SUMMARY:Paiement : Fiduciaire Lémanique Exemple SA" in body.replace("\r\n ", "")


def test_api_lists_and_details(loaded):
    state = loaded.get("/api/v1/etat").json()
    assert state["ollama"]["reachable"] and state["counts"] == {"lots": 1, "courriers": 5, "a_traiter": 5}
    assert loaded.get("/api/v1/lots").json()[0]["fichier"] == "lot.pdf"
    letters = loaded.get("/api/v1/courriers").json()
    assert len(letters) == 5
    detail = loaded.get("/api/v1/courriers/1").json()
    assert detail["montant"] == 1949.75 and detail["qr"]["iban"] == "CH4431999123000889012"
    assert (
        detail["echeances"][0]["date"] == "2027-01-01" and detail["analyse"]["numero_facture"] == "2026-1042"
    )
    missing = loaded.get("/api/v1/courriers/999")
    assert missing.status_code == 404 and missing.json() == {"erreur": "Courrier introuvable."}


def test_api_upload_of_a_raw_pdf_body(site, demo_pdf):
    response = site.post(
        "/api/v1/lots?nom=lot-decembre.pdf",
        content=demo_pdf.read_bytes(),
        headers={"content-type": "application/pdf"},
    )
    assert response.status_code == 201 and response.json() == {"id": 1, "cree": True}
    assert site.core.db.one("SELECT filename, uploaded_by FROM batches")["filename"] == "lot-decembre.pdf"
    again = site.post(
        "/api/v1/lots", content=demo_pdf.read_bytes(), headers={"content-type": "application/pdf"}
    )
    assert again.status_code == 200 and again.json() == {"id": 1, "cree": False}
    bad = site.post("/api/v1/lots", content=b"pas un pdf", headers={"content-type": "application/pdf"})
    assert bad.status_code == 400 and "PDF" in bad.json()["erreur"]


def test_reanalysis_and_reprocessing_buttons(loaded, fake):
    before = len(fake.calls("Tu es l'assistant administratif"))
    assert loaded.post("/courriers/1/analyser").headers["location"] == "/courriers/1?msg=analyse_relancee"
    assert "en cours de rédaction" in loaded.get("/courriers/1").text
    loaded.core.pipeline.drain()
    assert len(fake.calls("Tu es l'assistant administratif")) == before + 1
    assert loaded.post("/lots/1/retraiter").headers["location"] == "/lots/1?msg=retraitement"
    assert loaded.post("/lots/1/retraiter").status_code == 409  # déjà en file
    loaded.core.pipeline.drain()
    assert loaded.get("/api/v1/lots/1").json()["statut"] == "pret"


def test_delete_needs_an_explicit_confirmation(loaded):
    page = loaded.get("/lots/1/supprimer").text
    assert "Cette suppression est définitive" in page and "5 courriers" in page
    assert loaded.post("/lots/1/supprimer", data={}).headers["location"] == "/lots/1/supprimer"
    assert loaded.core.db.scalar("SELECT COUNT(*) FROM batches") == 1
    assert (
        loaded.post("/lots/1/supprimer", data={"confirmer": "oui"}).headers["location"]
        == "/lots?msg=lot_supprime"
    )
    assert loaded.core.db.scalar("SELECT COUNT(*) FROM letters") == 0
    assert loaded.get("/lots/1").status_code == 404


def test_status_page_and_error_pages(loaded):
    page = loaded.get("/etat").text
    assert "qwen3.5:9b" in page and "Atelier Démo SA" in page and "Lot reçu" in page
    missing = loaded.get("/courriers/999")
    assert missing.status_code == 404 and "Page introuvable" in missing.text
    assert loaded.get("/n-existe-pas").status_code == 404


def test_output_is_escaped(loaded):
    loaded.core.db.run(
        "UPDATE letters SET sender = ?, subject = ? WHERE id = 1",
        ("<script>alert(1)</script>", '"><img src=x>'),
    )
    for url in ("/", "/courriers/1", "/lots/1", "/courriers?statut=tous"):
        text = loaded.get(url).text
        assert "<script>alert(1)</script>" not in text and "<img src=x>" not in text
    assert "&lt;script&gt;" in loaded.get("/courriers/1").text


def test_static_files_are_cacheable_but_private(site):
    css = site.get("/static/app.css")
    assert css.status_code == 200 and css.headers["cache-control"] == "private, max-age=86400"
    assert "no inline" not in css.text and site.get("/static/app.js").status_code == 200


def test_templates_contain_no_inline_script_or_style():
    """La politique CSP interdit tout script ou style en ligne : les gabarits n'en contiennent pas."""
    for template in (webapp.HERE / "templates").glob("*.html"):
        source = template.read_text(encoding="utf-8")
        assert " style=" not in source and "<style" not in source, template.name
        assert not re.search(r"<script(?![^>]*\bsrc=)", source), template.name
        assert not re.search(r"\son[a-z]+=", source), template.name


def test_formatting_helpers():
    assert (
        webapp.date_fr("2026-12-02") == "02.12.2026"
        and webapp.date_fr(None) == ""
        and webapp.date_fr("n/a") == ""
        and webapp.date_fr("2026-12-12T08:00:00Z") == "12.12.2026"  # horodatage de la base : jour local
        and webapp.date_fr("2026-13-45T99:00:00Z") == ""
    )
    assert webapp.relative_days("2026-12-12", TODAY) == "aujourd'hui"
    assert webapp.relative_days("2026-12-13", TODAY) == "demain"
    assert webapp.relative_days("2026-12-22", TODAY) == "dans 10 jours"
    assert webapp.relative_days("2026-12-09", TODAY) == "en retard de 3 jours"
    assert webapp.due_class("2026-12-09", TODAY) == "late" and webapp.due_class("2026-12-20", TODAY) == "soon"
    assert webapp.due_class("2027-02-01", TODAY) == ""
    assert webapp.slug("Fiduciaire Lémanique Exemple SA") == "fiduciaire-lemanique-exemple-sa"
    assert webapp.percent(0.876) == "88 %"
