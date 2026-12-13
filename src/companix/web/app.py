"""Application web : registre du courrier, revue du découpage, fiches, API JSON."""

from __future__ import annotations

import contextlib
import logging
import re
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from companix import __version__, analysis, qr
from companix.config import Config
from companix.db import Database, loads, local_date
from companix.models import TYPE_DELAI_LABELS, TYPE_DOCUMENT_LABELS
from companix.pdfio import PdfError
from companix.pipeline import Pipeline
from companix.qrbill import QrBill
from companix.textfeat import normalize
from companix.web.auth import AccessVerifier, Guard, Identity
from companix.worker import Worker

log = logging.getLogger("companix.web")

HERE = Path(__file__).parent

MESSAGES = {
    "lot_recu": "Lot reçu. Le traitement a commencé.",
    "lot_existant": "Ce fichier a déjà été déposé : voici le lot correspondant.",
    "decoupage_valide": "Découpage validé.",
    "analyse_relancee": "Analyse relancée.",
    "retraitement": "Retraitement du lot lancé.",
    "enregistre": "Enregistré.",
    "lot_supprime": "Lot supprimé.",
}

STATUS_LABELS = {"nouveau": "À traiter", "traite": "Traité", "archive": "Archivé"}
BATCH_STATUS_LABELS = {"en_file": "En attente", "en_cours": "En cours", "pret": "Prêt", "erreur": "Erreur"}
STAGE_LABELS = {"pages": "lecture des pages", "decoupage": "découpage", "": ""}
ANALYSIS_LABELS = {
    "en_attente": "Analyse en attente",
    "ok": "",
    "indisponible": "Analyse indisponible",
    "erreur": "Analyse en erreur",
}
SOURCE_LABELS = {"qr": "QR-facture", "modele": "modèle", "regle": "règle"}
AUDIT_LABELS = {
    "lot_recu": "Lot reçu",
    "lot_retraite": "Lot retraité",
    "lot_supprime": "Lot supprimé",
    "decoupage_valide": "Découpage validé",
    "courrier_modifie": "Courrier modifié",
    "echeance_modifiee": "Échéance modifiée",
}
TEXT_SOURCE_LABELS = {
    "couche_texte": "couche texte du PDF",
    "vlm": "modèle de vision",
    "tesseract": "Tesseract",
    "": "aucune",
}


# ------------------------------------------------------------------------------------------------
# Mise en forme
# ------------------------------------------------------------------------------------------------


def date_fr(value: str | None) -> str:
    """Date (AAAA-MM-JJ) ou horodatage UTC de la base, rendu en jour local JJ.MM.AAAA."""
    if not value:
        return ""
    if "T" in value:
        try:
            return local_date(value).strftime("%d.%m.%Y")
        except ValueError:
            return ""
    d = analysis.parse_date(value[:10])
    return d.strftime("%d.%m.%Y") if d else ""


def datetime_fr(value: str | None) -> str:
    if not value:
        return ""
    try:
        moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).astimezone()
    except ValueError:
        return value
    return moment.strftime("%d.%m.%Y à %H:%M")


def relative_days(value: str | None, today: date | None = None) -> str:
    d = analysis.parse_date(value[:10]) if value else None
    if d is None:
        return ""
    delta = (d - (today or date.today())).days
    if delta == 0:
        return "aujourd'hui"
    if delta == 1:
        return "demain"
    if delta == -1:
        return "hier"
    if delta > 1:
        return f"dans {delta} jours"
    return f"en retard de {-delta} jours"


def due_class(value: str | None, today: date | None = None) -> str:
    d = analysis.parse_date(value[:10]) if value else None
    if d is None:
        return ""
    delta = (d - (today or date.today())).days
    return "late" if delta < 0 else "soon" if delta <= 10 else ""


def percent(value: float | None) -> str:
    return f"{round((value or 0) * 100)} %"


def slug(text: str, limit: int = 40) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", normalize(text)).strip("-")
    return text[:limit].strip("-")


# ------------------------------------------------------------------------------------------------
# Application
# ------------------------------------------------------------------------------------------------


class App:
    def __init__(self, config: Config, db: Database, pipeline: Pipeline, worker: Worker | None):
        self.config = config
        self.db = db
        self.pipeline = pipeline
        self.worker = worker
        self.templates = Jinja2Templates(directory=str(HERE / "templates"))
        env = self.templates.env
        env.filters.update(
            date_fr=date_fr,
            datetime_fr=datetime_fr,
            relative_days=lambda value: relative_days(value, self.today()),
            due_class=lambda value: due_class(value, self.today()),
            amount=analysis.format_amount,
            percent=percent,
        )
        env.globals.update(
            version=__version__,
            type_labels=TYPE_DOCUMENT_LABELS,
            delai_labels=TYPE_DELAI_LABELS,
            flag_labels=analysis.FLAG_LABELS,
            status_labels=STATUS_LABELS,
            batch_status_labels=BATCH_STATUS_LABELS,
            stage_labels=STAGE_LABELS,
            analysis_labels=ANALYSIS_LABELS,
            source_labels=SOURCE_LABELS,
            text_source_labels=TEXT_SOURCE_LABELS,
            audit_labels=AUDIT_LABELS,
        )

    # --- outils ---------------------------------------------------------------------------------
    def today(self) -> date:
        return self.pipeline.clock()

    def identity(self, request: Request) -> Identity:
        return getattr(request.state, "identity", Identity("local", "local"))

    def render(self, request: Request, template: str, status_code: int = 200, **context: Any) -> Response:
        context.setdefault("message", MESSAGES.get(request.query_params.get("msg", ""), ""))
        context.setdefault("error", "")
        context["identity"] = self.identity(request)
        context["auth_mode"] = self.config.server.auth_mode
        context["todo_count"] = self.db.scalar("SELECT COUNT(*) FROM letters WHERE status = 'nouveau'") or 0
        return self.templates.TemplateResponse(request, template, context, status_code=status_code)

    def redirect(self, url: str, msg: str = "") -> RedirectResponse:
        if msg:
            url += ("&" if "?" in url else "?") + f"msg={msg}"
        return RedirectResponse(url, status_code=303)

    def notify_worker(self) -> None:
        if self.worker is not None:
            self.worker.notify()

    def batch_or_404(self, batch_id: int):
        row = self.db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
        if row is None:
            raise HTTPException(404, "Lot introuvable.")
        return row

    def letter_or_404(self, letter_id: int):
        row = self.db.one("SELECT * FROM letters WHERE id = ?", (letter_id,))
        if row is None:
            raise HTTPException(404, "Courrier introuvable.")
        return row

    def letter_view(self, row) -> dict[str, Any]:
        """Un courrier prêt à afficher : colonnes + JSON décodé."""
        view = dict(row)
        view["pages"] = loads(row["page_indexes"], [])
        view["flags"] = loads(row["flags"], [])
        view["analysis"] = loads(row["analysis"], {}) or {}
        qr_data = loads(row["qr"], None)
        view["qr"] = QrBill.model_validate(qr_data) if qr_data else None
        view["title"] = row["sender"] or f"Courrier {row['ordinal']}"
        return view

    def letter_views(self, rows) -> list[dict[str, Any]]:
        views = [self.letter_view(r) for r in rows]
        if not views:
            return views
        ids = [v["id"] for v in views]
        marks = ",".join("?" for _ in ids)
        next_due: dict[int, str] = {}
        for d in self.db.all(
            f"SELECT letter_id, MIN(due_date) AS due FROM deadlines WHERE status = 'ouvert' AND letter_id IN ({marks})"  # noqa: S608
            " GROUP BY letter_id",
            tuple(ids),
        ):
            next_due[int(d["letter_id"])] = d["due"]
        first_deadline = {}
        for d in self.db.all(
            f"SELECT * FROM deadlines WHERE status = 'ouvert' AND letter_id IN ({marks}) ORDER BY due_date",  # noqa: S608
            tuple(ids),
        ):
            first_deadline.setdefault(int(d["letter_id"]), d)
        for v in views:
            v["next_due"] = next_due.get(v["id"])
            v["next_deadline"] = first_deadline.get(v["id"])
        return views

    # --- tableau de bord ------------------------------------------------------------------------
    def dashboard(self, request: Request, error: str = "", status_code: int = 200) -> Response:
        todo = self.db.all(
            "SELECT l.*, (SELECT MIN(due_date) FROM deadlines d WHERE d.letter_id = l.id AND d.status = 'ouvert') AS nd"
            " FROM letters l WHERE l.status = 'nouveau'"
            " ORDER BY (l.urgency = 'haute') DESC, (nd IS NULL), nd, l.id DESC LIMIT 200"
        )
        deadlines = self.db.all(
            "SELECT d.*, l.sender, l.subject, l.ordinal FROM deadlines d JOIN letters l ON l.id = d.letter_id"
            " WHERE d.status = 'ouvert' AND l.status != 'archive' ORDER BY d.due_date LIMIT 12"
        )
        batches = self.db.all("SELECT * FROM batches ORDER BY id DESC LIMIT 5")
        active = [b for b in batches if b["status"] in ("en_file", "en_cours")]
        return self.render(
            request,
            "dashboard.html",
            status_code=status_code,
            error=error,
            nav="todo",
            letters=self.letter_views(todo),
            urgent_count=sum(1 for r in todo if r["urgency"] == "haute"),
            deadlines=deadlines,
            batches=batches,
            active_batches=active,
            max_upload_mb=self.config.server.max_upload_mb,
        )

    # --- lots -----------------------------------------------------------------------------------
    async def _receive_upload(self, request: Request) -> tuple[Path, str]:
        """Enregistre le fichier envoyé dans le dossier temporaire ; rend (chemin, nom d'origine)."""
        limit = self.config.server.max_upload_mb * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared is None or not declared.isdigit():
            raise HTTPException(411, "Taille du fichier non annoncée.")
        if int(declared) > limit + (1 << 20):
            raise HTTPException(
                413, f"Fichier trop volumineux (maximum {self.config.server.max_upload_mb} Mo)."
            )
        self.config.tmp_dir.mkdir(parents=True, exist_ok=True)
        target = self.config.tmp_dir / f"depot-{uuid.uuid4().hex}.pdf"
        content_type = request.headers.get("content-type", "")
        written = 0
        try:
            if content_type.startswith("multipart/form-data"):
                form = await request.form(max_files=1, max_fields=10)
                upload = form.get("fichier")
                if not isinstance(upload, UploadFile):
                    raise HTTPException(400, "Aucun fichier reçu.")
                name = upload.filename or "lot.pdf"
                with target.open("wb") as fh:
                    while chunk := await upload.read(1 << 20):
                        written += len(chunk)
                        if written > limit:
                            raise HTTPException(
                                413,
                                f"Fichier trop volumineux (maximum {self.config.server.max_upload_mb} Mo).",
                            )
                        fh.write(chunk)
                await upload.close()
            else:
                name = request.query_params.get("nom", "lot.pdf")
                with target.open("wb") as fh:
                    async for chunk in request.stream():
                        written += len(chunk)
                        if written > limit:
                            raise HTTPException(
                                413,
                                f"Fichier trop volumineux (maximum {self.config.server.max_upload_mb} Mo).",
                            )
                        fh.write(chunk)
            if written == 0:
                raise HTTPException(400, "Fichier vide.")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target, name

    async def _submit(self, request: Request) -> tuple[int, bool]:
        path, name = await self._receive_upload(request)
        try:
            batch_id, created = await run_in_threadpool(
                self.pipeline.submit, path, name, self.identity(request).name
            )
        except PdfError as exc:
            raise HTTPException(400, f"Fichier refusé : {exc}.") from exc
        finally:
            path.unlink(missing_ok=True)
        self.notify_worker()
        return batch_id, created

    async def upload(self, request: Request) -> Response:
        try:
            batch_id, created = await self._submit(request)
        except HTTPException as exc:
            return await run_in_threadpool(self.dashboard, request, str(exc.detail), exc.status_code)
        return self.redirect(f"/lots/{batch_id}", "lot_recu" if created else "lot_existant")

    def batches(self, request: Request) -> Response:
        rows = self.db.all(
            "SELECT b.*, (SELECT COUNT(*) FROM letters l WHERE l.batch_id = b.id) AS letter_count,"
            " (SELECT COUNT(*) FROM letters l WHERE l.batch_id = b.id AND l.review = 'a_verifier') AS review_count"
            " FROM batches b ORDER BY b.id DESC LIMIT 200"
        )
        return self.render(
            request, "batches.html", nav="lots", batches=rows, max_upload_mb=self.config.server.max_upload_mb
        )

    def batch(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        batch_id = int(batch["id"])
        pages = self.db.all("SELECT * FROM pages WHERE batch_id = ? ORDER BY idx", (batch_id,))
        transitions = {
            int(t["idx"]): {**dict(t), "votes": loads(t["votes"], [])}
            for t in self.db.all("SELECT * FROM transitions WHERE batch_id = ?", (batch_id,))
        }
        letters = self.letter_views(
            self.db.all("SELECT * FROM letters WHERE batch_id = ? ORDER BY ordinal", (batch_id,))
        )
        by_id = {v["id"]: v for v in letters}
        tiles = []
        for p in pages:
            tiles.append(
                {
                    "id": p["id"],
                    "idx": int(p["idx"]),
                    "number": int(p["idx"]) + 1,
                    "blank": bool(p["blank"]),
                    "discarded": bool(p["discarded"]),
                    "ready": p["status"] == "ok",
                    "letter": by_id.get(p["letter_id"]),
                    "transition": transitions.get(int(p["idx"])),
                    "has_qr": bool(loads(p["qr_payloads"], [])),
                    "no_text": p["status"] == "ok" and not p["blank"] and not p["text"].strip(),
                }
            )
        uncertain = [
            t for t in transitions.values() if t["confidence"] < self.config.segmentation.auto_threshold
        ]
        return self.render(
            request,
            "batch.html",
            nav="lots",
            batch=batch,
            tiles=tiles,
            letters=letters,
            uncertain_count=len(uncertain),
            no_text_count=sum(1 for t in tiles if t["no_text"]),
            pending_analysis=sum(1 for v in letters if v["analysis_status"] == "en_attente"),
            failed_analysis=sum(1 for v in letters if v["analysis_status"] in ("indisponible", "erreur")),
            auto_threshold=self.config.segmentation.auto_threshold,
            processing=batch["status"] in ("en_file", "en_cours"),
        )

    async def set_boundaries(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        if batch["status"] != "pret":
            raise HTTPException(409, "Le lot est encore en cours de traitement.")
        form = await request.form()
        boundaries = {int(v) for v in form.getlist("coupe") if str(v).isdigit()}
        await run_in_threadpool(
            self.pipeline.set_boundaries, int(batch["id"]), boundaries, self.identity(request).name
        )
        self.notify_worker()
        return self.redirect(f"/lots/{batch['id']}", "decoupage_valide")

    def reprocess(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        if batch["status"] in ("en_file", "en_cours"):
            raise HTTPException(409, "Le lot est déjà en cours de traitement.")
        self.pipeline.reprocess_batch(int(batch["id"]), self.identity(request).name)
        self.notify_worker()
        return self.redirect(f"/lots/{batch['id']}", "retraitement")

    def analyze_batch(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        self.pipeline.queue_analysis(batch_id=int(batch["id"]), only_missing=True)
        self.notify_worker()
        return self.redirect(f"/lots/{batch['id']}", "analyse_relancee")

    def delete_confirm(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        count = self.db.scalar("SELECT COUNT(*) FROM letters WHERE batch_id = ?", (batch["id"],))
        return self.render(request, "delete.html", nav="lots", batch=batch, letter_count=count)

    async def delete(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        form = await request.form()
        if form.get("confirmer") != "oui":
            return self.redirect(f"/lots/{batch['id']}/supprimer")
        if batch["status"] == "en_cours":
            raise HTTPException(409, "Le lot est en cours de traitement : réessayer dans un instant.")
        await run_in_threadpool(self.pipeline.delete_batch, int(batch["id"]), self.identity(request).name)
        return self.redirect("/lots", "lot_supprime")

    def original(self, request: Request) -> Response:
        batch = self.batch_or_404(request.path_params["batch_id"])
        path = self.pipeline.original_path(batch["sha256"])
        if not path.exists():
            raise HTTPException(404, "Original introuvable.")
        return FileResponse(path, media_type="application/pdf", filename=batch["filename"])

    def page_image(self, request: Request) -> Response:
        page = self.db.one("SELECT * FROM pages WHERE id = ?", (request.path_params["page_id"],))
        if page is None:
            raise HTTPException(404, "Page introuvable.")
        thumb = request.query_params.get("t") == "1"
        path = self.pipeline.page_image_path(int(page["batch_id"]), int(page["idx"]), thumb=thumb)
        if not path.exists():
            raise HTTPException(404, "Image pas encore disponible.")
        return FileResponse(path, media_type="image/jpeg")

    # --- courriers ------------------------------------------------------------------------------
    def letters(self, request: Request) -> Response:
        params = request.query_params
        status = params.get("statut", "nouveau")
        doc_type = params.get("type", "")
        query = params.get("q", "").strip()
        review = params.get("verifier") == "1"
        if query:
            rows = self.db.search_letters(query)
        else:
            sql, args = "SELECT * FROM letters WHERE 1 = 1", []
            if status in STATUS_LABELS:
                sql += " AND status = ?"
                args.append(status)
            if doc_type in TYPE_DOCUMENT_LABELS:
                sql += " AND doc_type = ?"
                args.append(doc_type)
            if review:
                sql += " AND review = 'a_verifier'"
            sql += " ORDER BY id DESC LIMIT 300"
            rows = self.db.all(sql, tuple(args))
        return self.render(
            request,
            "letters.html",
            nav="courriers",
            letters=self.letter_views(rows),
            status=status,
            doc_type=doc_type,
            query=query,
            review=review,
        )

    def letter(self, request: Request) -> Response:
        row = self.letter_or_404(request.path_params["letter_id"])
        view = self.letter_view(row)
        batch = self.batch_or_404(int(row["batch_id"]))
        pages = [
            self.db.one("SELECT * FROM pages WHERE batch_id = ? AND idx = ?", (row["batch_id"], idx))
            for idx in view["pages"]
        ]
        deadlines = self.db.all("SELECT * FROM deadlines WHERE letter_id = ? ORDER BY due_date", (row["id"],))
        siblings = self.db.all(
            "SELECT id, ordinal FROM letters WHERE batch_id = ? ORDER BY ordinal", (row["batch_id"],)
        )
        position = next((i for i, s in enumerate(siblings) if s["id"] == row["id"]), 0)
        return self.render(
            request,
            "letter.html",
            nav="courriers",
            letter=view,
            batch=batch,
            pages=[p for p in pages if p is not None],
            deadlines=deadlines,
            previous=siblings[position - 1] if position > 0 else None,
            following=siblings[position + 1] if position + 1 < len(siblings) else None,
            sibling_count=len(siblings),
        )

    def letter_pdf(self, request: Request) -> Response:
        row = self.letter_or_404(request.path_params["letter_id"])
        path = self.pipeline.letter_pdf_path(row["pdf_path"])
        if not path.exists():
            raise HTTPException(404, "PDF introuvable.")
        parts = [
            row["doc_date"] or "",
            slug(row["sender"]) or f"courrier-{row['ordinal']}",
            row["doc_type"] or "",
        ]
        name = "_".join(p for p in parts if p) + ".pdf"
        return FileResponse(path, media_type="application/pdf", filename=name)

    async def letter_status(self, request: Request) -> Response:
        row = self.letter_or_404(request.path_params["letter_id"])
        form = await request.form()
        fields: dict[str, Any] = {}
        if form.get("statut") in STATUS_LABELS:
            fields["status"] = form.get("statut")
        if form.get("paye") in ("0", "1"):
            fields["paid"] = int(str(form.get("paye")))
        if "note" in form:
            fields["note"] = str(form.get("note"))[:4000]
        if fields:
            actor = self.identity(request).name

            def apply() -> None:
                with self.db.tx():
                    self.db.update("letters", int(row["id"]), **fields)
                    if fields.get("paid") == 1:
                        self.db.run(
                            "UPDATE deadlines SET status = 'fait' WHERE letter_id = ? AND kind = 'paiement' AND status = 'ouvert'",
                            (row["id"],),
                        )
                    if fields.get("status") in ("traite", "archive"):
                        self.db.run(
                            "UPDATE deadlines SET status = 'fait' WHERE letter_id = ? AND status = 'ouvert'",
                            (row["id"],),
                        )
                    self.db.audit(
                        actor,
                        "courrier_modifie",
                        f"courrier:{row['id']}",
                        {k: v for k, v in fields.items() if k != "note"},
                    )

            await run_in_threadpool(apply)
        target = str(form.get("retour") or f"/courriers/{row['id']}")
        if not target.startswith("/") or target.startswith("//"):
            target = f"/courriers/{row['id']}"
        return self.redirect(target, "enregistre")

    def letter_analyze(self, request: Request) -> Response:
        row = self.letter_or_404(request.path_params["letter_id"])
        self.pipeline.queue_analysis(letter_id=int(row["id"]), only_missing=False)
        self.notify_worker()
        return self.redirect(f"/courriers/{row['id']}", "analyse_relancee")

    async def deadline_status(self, request: Request) -> Response:
        deadline = self.db.one("SELECT * FROM deadlines WHERE id = ?", (request.path_params["deadline_id"],))
        if deadline is None:
            raise HTTPException(404, "Échéance introuvable.")
        form = await request.form()
        if form.get("statut") in ("ouvert", "fait", "ignore"):
            self.db.run("UPDATE deadlines SET status = ? WHERE id = ?", (form.get("statut"), deadline["id"]))
            self.db.audit(
                self.identity(request).name,
                "echeance_modifiee",
                f"echeance:{deadline['id']}",
                {"statut": form.get("statut")},
            )
        target = str(form.get("retour") or f"/courriers/{deadline['letter_id']}")
        if not target.startswith("/") or target.startswith("//"):
            target = f"/courriers/{deadline['letter_id']}"
        return self.redirect(target, "enregistre")

    def calendar(self, request: Request) -> Response:
        rows = self.db.all(
            "SELECT d.*, l.sender, l.subject FROM deadlines d JOIN letters l ON l.id = d.letter_id"
            " WHERE d.status = 'ouvert' AND l.status != 'archive' ORDER BY d.due_date"
        )
        return Response(
            build_ics(rows),
            media_type="text/calendar; charset=utf-8",
            headers={"content-disposition": 'attachment; filename="echeances-companix.ics"'},
        )

    # --- état -----------------------------------------------------------------------------------
    def state(self) -> dict[str, Any]:
        reader = self.pipeline.reader
        tess_ok, tess_detail = reader.tesseract_status()
        return {
            "version": __version__,
            "auth_mode": self.config.server.auth_mode,
            "public_host": self.config.server.public_host,
            "private_host": self.config.server.private_host,
            "ollama": self.pipeline.llm.status(),
            "ocr_engine": self.config.ocr.engine,
            "tesseract": {"available": tess_ok, "detail": tess_detail},
            "qr_decoders": qr.available_decoders(),
            "worker": {
                "alive": bool(self.worker and self.worker.alive),
                "current": self.worker.current if self.worker else "",
            },
            "jobs_pending": self.db.pending_jobs(),
            "jobs_failed": self.db.scalar("SELECT COUNT(*) FROM jobs WHERE status = 'erreur'") or 0,
            "counts": {
                "lots": self.db.scalar("SELECT COUNT(*) FROM batches") or 0,
                "courriers": self.db.scalar("SELECT COUNT(*) FROM letters") or 0,
                "a_traiter": self.db.scalar("SELECT COUNT(*) FROM letters WHERE status = 'nouveau'") or 0,
            },
            "search": "fts5" if self.db.has_fts else "like",
            "recipient_configured": bool(self.config.recipient.names),
        }

    def status_page(self, request: Request) -> Response:
        failed = self.db.all("SELECT * FROM jobs WHERE status = 'erreur' ORDER BY id DESC LIMIT 10")
        audit = self.db.all("SELECT * FROM audit ORDER BY id DESC LIMIT 25")
        return self.render(
            request,
            "status.html",
            nav="etat",
            state=self.state(),
            failed_jobs=failed,
            audit=audit,
            config=self.config,
        )

    # --- API JSON -------------------------------------------------------------------------------
    def api_state(self, request: Request) -> Response:
        return JSONResponse(self.state())

    def batch_json(self, batch) -> dict[str, Any]:
        batch_id = int(batch["id"])
        letters = self.db.all("SELECT * FROM letters WHERE batch_id = ? ORDER BY ordinal", (batch_id,))
        return {
            "id": batch_id,
            "fichier": batch["filename"],
            "pages": batch["page_count"],
            "statut": batch["status"],
            "etape": batch["stage"],
            "pages_lues": batch["progress_done"],
            "erreur": batch["error"],
            "recu_le": batch["received_at"],
            "decoupage_valide": bool(batch["reviewed_at"]),
            "analyses_en_attente": sum(1 for r in letters if r["analysis_status"] == "en_attente"),
            "courriers": [letter_json(r) for r in letters],
        }

    def api_batches(self, request: Request) -> Response:
        rows = self.db.all("SELECT * FROM batches ORDER BY id DESC LIMIT 100")
        return JSONResponse(
            [
                {
                    "id": r["id"],
                    "fichier": r["filename"],
                    "pages": r["page_count"],
                    "statut": r["status"],
                    "recu_le": r["received_at"],
                }
                for r in rows
            ]
        )

    async def api_upload(self, request: Request) -> Response:
        try:
            batch_id, created = await self._submit(request)
        except HTTPException as exc:
            return JSONResponse({"erreur": exc.detail}, status_code=exc.status_code)
        return JSONResponse({"id": batch_id, "cree": created}, status_code=201 if created else 200)

    def api_batch(self, request: Request) -> Response:
        return JSONResponse(self.batch_json(self.batch_or_404(request.path_params["batch_id"])))

    def api_letters(self, request: Request) -> Response:
        status = request.query_params.get("statut", "nouveau")
        sql, args = "SELECT * FROM letters", ()
        if status in STATUS_LABELS:
            sql, args = sql + " WHERE status = ?", (status,)
        rows = self.db.all(sql + " ORDER BY id DESC LIMIT 300", args)
        return JSONResponse([letter_json(r) for r in rows])

    def api_letter(self, request: Request) -> Response:
        row = self.letter_or_404(request.path_params["letter_id"])
        data = letter_json(row)
        data["analyse"] = loads(row["analysis"], {})
        data["qr"] = loads(row["qr"], None)
        data["echeances"] = [
            {
                "id": d["id"],
                "type": d["kind"],
                "date": d["due_date"],
                "description": d["description"],
                "source": d["source"],
                "statut": d["status"],
            }
            for d in self.db.all(
                "SELECT * FROM deadlines WHERE letter_id = ? ORDER BY due_date", (row["id"],)
            )
        ]
        return JSONResponse(data)

    # --- erreurs --------------------------------------------------------------------------------
    async def http_error(self, request: Request, exc: Exception) -> Response:
        status = getattr(exc, "status_code", 500)
        detail = getattr(exc, "detail", "Erreur interne.")
        if request.url.path.startswith("/api/"):
            return JSONResponse({"erreur": detail}, status_code=status)
        return await run_in_threadpool(
            self.render, request, "error.html", status, nav="", status=status, detail=detail
        )

    async def server_error(self, request: Request, exc: Exception) -> Response:
        log.exception("erreur interne sur %s", request.url.path)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"erreur": "Erreur interne."}, status_code=500)
        return await run_in_threadpool(
            self.render,
            request,
            "error.html",
            500,
            nav="",
            status=500,
            detail="Erreur interne. Le détail est dans le journal du serveur.",
        )

    def routes(self) -> list[Route | Mount]:
        return [
            Route("/", self.dashboard),
            Route("/lots", self.batches),
            Route("/lots", self.upload, methods=["POST"]),
            Route("/lots/{batch_id:int}", self.batch),
            Route("/lots/{batch_id:int}/decoupage", self.set_boundaries, methods=["POST"]),
            Route("/lots/{batch_id:int}/retraiter", self.reprocess, methods=["POST"]),
            Route("/lots/{batch_id:int}/analyser", self.analyze_batch, methods=["POST"]),
            Route("/lots/{batch_id:int}/supprimer", self.delete_confirm),
            Route("/lots/{batch_id:int}/supprimer", self.delete, methods=["POST"]),
            Route("/lots/{batch_id:int}/original", self.original),
            Route("/pages/{page_id:int}/image", self.page_image),
            Route("/courriers", self.letters),
            Route("/courriers/{letter_id:int}", self.letter),
            Route("/courriers/{letter_id:int}/pdf", self.letter_pdf),
            Route("/courriers/{letter_id:int}/statut", self.letter_status, methods=["POST"]),
            Route("/courriers/{letter_id:int}/analyser", self.letter_analyze, methods=["POST"]),
            Route("/echeances/{deadline_id:int}/statut", self.deadline_status, methods=["POST"]),
            Route("/echeances.ics", self.calendar),
            Route("/etat", self.status_page),
            Route("/api/v1/etat", self.api_state),
            Route("/api/v1/lots", self.api_batches),
            Route("/api/v1/lots", self.api_upload, methods=["POST"]),
            Route("/api/v1/lots/{batch_id:int}", self.api_batch),
            Route("/api/v1/courriers", self.api_letters),
            Route("/api/v1/courriers/{letter_id:int}", self.api_letter),
            Mount("/static", StaticFiles(directory=str(HERE / "static")), name="static"),
        ]


def letter_json(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "lot": row["batch_id"],
        "numero": row["ordinal"],
        "pages": loads(row["page_indexes"], []),
        "confiance_decoupage": row["confidence"],
        "revue": row["review"],
        "statut": row["status"],
        "paye": bool(row["paid"]),
        "analyse_statut": row["analysis_status"],
        "type": row["doc_type"],
        "expediteur": row["sender"],
        "objet": row["subject"],
        "resume": row["summary"],
        "date": row["doc_date"],
        "montant": row["amount"],
        "devise": row["currency"],
        "echeance": row["due_date"],
        "urgence": row["urgency"],
        "drapeaux": loads(row["flags"], []),
    }


def _ics_escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def _ics_fold(line: str) -> str:
    """Les lignes iCalendar ne dépassent pas 75 octets : la suite commence par une espace."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    out, current = [], ""
    for ch in line:
        if len((current + ch).encode("utf-8")) > (75 if not out else 74):
            out.append(current)
            current = ch
        else:
            current += ch
    out.append(current)
    return "\r\n ".join(out)


def build_ics(rows) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//companix//courrier//FR", "CALSCALE:GREGORIAN"]
    for row in rows:
        due = analysis.parse_date(row["due_date"])
        if due is None:
            continue
        end = date.fromordinal(due.toordinal() + 1)
        label = TYPE_DELAI_LABELS.get(row["kind"], "Délai")
        summary = f"{label} : {row['sender'] or 'courrier'}"
        lines += [
            "BEGIN:VEVENT",
            f"UID:echeance-{row['id']}@companix",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{due.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{end.strftime('%Y%m%d')}",
            _ics_fold("SUMMARY:" + _ics_escape(summary)),
            _ics_fold("DESCRIPTION:" + _ics_escape(row["description"] or row["subject"] or "")),
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def create_app(
    config: Config,
    *,
    db: Database | None = None,
    pipeline: Pipeline | None = None,
    verifier: AccessVerifier | None = None,
    start_worker: bool = True,
    extra_hosts: tuple[str, ...] = (),
) -> Guard:
    problems = config.problems()
    if problems:
        raise ValueError("Configuration invalide :\n- " + "\n- ".join(problems))
    config.ensure_dirs()
    db = db or Database(config.db_path)
    pipeline = pipeline or Pipeline(config, db)
    worker = Worker(pipeline) if start_worker else None
    core = App(config, db, pipeline, worker)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        if worker is not None:
            worker.start()
        try:
            yield
        finally:
            if worker is not None:
                await run_in_threadpool(worker.stop)

    app = Starlette(
        routes=core.routes(),
        lifespan=lifespan,
        exception_handlers={HTTPException: core.http_error, Exception: core.server_error},
    )
    guard = Guard(app, config, verifier, extra_hosts)
    guard.core = core  # type: ignore[attr-defined] - accès pour les tests et la ligne de commande
    return guard
