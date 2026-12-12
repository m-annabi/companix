"""Orchestration : réception d'un lot, analyse des pages, découpage, assemblage, analyse des courriers.

Chaque étape est rejouable : une page déjà analysée n'est pas refaite après une interruption, un
courrier dont les pages n'ont pas changé garde sa fiche, et une borne posée par un humain n'est
jamais écrasée par un retraitement automatique. L'original n'est jamais modifié.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
from datetime import date
from pathlib import Path

from companix import analysis as analysis_mod
from companix import golden, imaging, prompts, qr, segmentation, textfeat
from companix.config import Config
from companix.db import Database, dumps, loads, local_date, now_iso
from companix.llm import LlmError, LlmUnavailable, OllamaClient
from companix.models import ArbitrageDecoupage, PageFeatures
from companix.ocr import TextReader, usable_text_layer
from companix.pdfio import PdfSource, inspect_pdf, split_pdf
from companix.qrbill import QrBill, parse_qr_bill

log = logging.getLogger("companix.pipeline")

JOB_BATCH = "traiter_lot"
JOB_LETTER = "analyser_courrier"

PAGE_SEPARATOR = "\n-----\n"
# Au-dessus de la section paiement, une page qui ne porte presque rien est un bulletin seul.
QR_ONLY_UPPER_INK = 0.004
SMALL_PAGE_HEIGHT_MM = 160  # A5 couché, A6, bulletin détaché


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def clean_filename(name: str) -> str:
    name = re.sub(r"[\x00-\x1f]", "", name.replace("\\", "/").split("/")[-1]).strip()
    return name[:200] or "lot.pdf"


class Pipeline:
    def __init__(self, config: Config, db: Database, llm: OllamaClient | None = None):
        self.config = config
        self.db = db
        self.llm = llm if llm is not None else OllamaClient(config.ollama)
        self.reader = TextReader(config.ocr, self.llm)
        self.clock = date.today  # remplaçable dans les tests
        config.ensure_dirs()

    # ------------------------------------------------------------------------------------------
    # Emplacements
    # ------------------------------------------------------------------------------------------
    def original_path(self, sha256: str) -> Path:
        return self.config.originals_dir / f"{sha256}.pdf"

    def batch_dir(self, batch_id: int) -> Path:
        return self.config.derived_dir / f"{batch_id:06d}"

    def page_image_path(self, batch_id: int, idx: int, *, thumb: bool = False) -> Path:
        suffix = "_t" if thumb else ""
        return self.batch_dir(batch_id) / "pages" / f"p{idx + 1:04d}{suffix}.jpg"

    def letter_pdf_path(self, pdf_path: str) -> Path:
        return self.config.derived_dir / pdf_path

    # ------------------------------------------------------------------------------------------
    # Réception
    # ------------------------------------------------------------------------------------------
    def ingest(self, source: Path, filename: str, actor: str = "") -> tuple[int, bool]:
        """Enregistre un lot. Rend (identifiant, créé) ; un fichier déjà reçu n'est pas dupliqué."""
        sha = sha256_of(source)
        existing = self.db.one("SELECT id FROM batches WHERE sha256 = ?", (sha,))
        if existing:
            return int(existing["id"]), False
        page_count = inspect_pdf(source, max_pages=self.config.server.max_pages)
        target = self.original_path(sha)
        if not target.exists():
            tmp = target.with_suffix(".part")
            shutil.copyfile(source, tmp)
            os.replace(tmp, target)
            try:
                os.chmod(target, stat.S_IREAD | stat.S_IRGRP)  # l'original devient en lecture seule
            except OSError:
                pass
        now = now_iso()
        with self.db.tx() as conn:
            cur = conn.execute(
                "INSERT INTO batches(sha256, filename, size_bytes, page_count, progress_total, uploaded_by,"
                " received_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    sha,
                    clean_filename(filename),
                    target.stat().st_size,
                    page_count,
                    page_count,
                    actor,
                    now,
                    now,
                    now,
                ),
            )
            batch_id = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO pages(batch_id, idx) VALUES (?, ?)", [(batch_id, i) for i in range(page_count)]
            )
            self.db.audit(
                actor,
                "lot_recu",
                f"lot:{batch_id}",
                {"fichier": clean_filename(filename), "pages": page_count},
            )
        return batch_id, True

    def submit(self, source: Path, filename: str, actor: str = "") -> tuple[int, bool]:
        """Réception + mise en file du traitement."""
        batch_id, created = self.ingest(source, filename, actor)
        if created:
            self.db.enqueue(JOB_BATCH, batch_id)
        return batch_id, created

    # ------------------------------------------------------------------------------------------
    # Étage 1 : pages
    # ------------------------------------------------------------------------------------------
    def analyze_pages(self, batch_id: int) -> None:
        batch = self._batch(batch_id)
        todo = self.db.all(
            "SELECT * FROM pages WHERE batch_id = ? AND status = 'a_faire' ORDER BY idx", (batch_id,)
        )
        done = batch["page_count"] - len(todo)
        self.db.update("batches", batch_id, progress_done=done, progress_total=batch["page_count"])
        if not todo:
            return
        pages_dir = self.batch_dir(batch_id) / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)
        with PdfSource(self.original_path(batch["sha256"])) as pdf:
            for row in todo:
                idx = int(row["idx"])
                try:
                    feats, text, source, payloads = self._read_page(pdf, batch_id, idx)
                except Exception:  # noqa: BLE001 - une page illisible ne doit pas faire perdre le lot
                    log.exception("lot %s, page %s : lecture impossible", batch_id, idx + 1)
                    feats, text, source, payloads = PageFeatures(), "", "", []
                self.db.run(
                    "UPDATE pages SET status = 'ok', blank = ?, text = ?, text_source = ?, features = ?,"
                    " qr_payloads = ? WHERE id = ?",
                    (int(feats.blank), text, source, feats.model_dump_json(), dumps(payloads), row["id"]),
                )
                done += 1
                self.db.update("batches", batch_id, progress_done=done)

    def _read_page(self, pdf: PdfSource, batch_id: int, idx: int) -> tuple[PageFeatures, str, str, list[str]]:
        """Images, texte, QR et indices d'une page."""
        cfg = self.config
        dpi = cfg.rendering.analysis_dpi
        gray = pdf.render_gray(idx, dpi)
        view = pdf.render_image(idx, cfg.rendering.view_dpi)
        jpeg = imaging.to_jpeg(view, max_side=1800)
        self.page_image_path(batch_id, idx).write_bytes(jpeg)
        self.page_image_path(batch_id, idx, thumb=True).write_bytes(
            imaging.to_jpeg(view, max_side=420, quality=78)
        )

        text_layer = pdf.text(idx)
        blank, ratio = imaging.is_blank(gray)
        if blank and not usable_text_layer(text_layer):
            return PageFeatures(blank=True, ink_ratio=ratio), "", "", []

        text, source = self.reader.read(text_layer, jpeg, gray)
        feats = textfeat.text_features(
            text,
            recipient_names=cfg.recipient.names,
            recipient_address=cfg.recipient.address_lines,
            separator_patterns=cfg.segmentation.separator_patterns,
        )
        feats.ink_ratio = ratio
        payloads = qr.scan_page(lambda d, i=idx: pdf.render_gray(i, d), dpi=dpi, hint=feats.payment_keywords)
        self._apply_qr(feats, payloads, gray, dpi)
        feats.card = self.reader.page_card(jpeg)
        return feats, text, source, payloads

    @staticmethod
    def _apply_qr(feats: PageFeatures, payloads: list[str], gray, dpi: int) -> None:
        bills = [b for b in (parse_qr_bill(p) for p in payloads) if b is not None]
        if not bills:
            return
        feats.qr_bill = True
        feats.qr_creditor = bills[0].creditor.name
        height = gray.shape[0]
        small_page = height / dpi * 25.4 < SMALL_PAGE_HEIGHT_MM
        upper_ink = imaging.ink_ratio(gray[: int(height * 0.6)])
        few_words = feats.chars > 0 and feats.payment_keywords and feats.words_main < 25
        feats.qr_only = small_page or upper_ink < QR_ONLY_UPPER_INK or few_words

    # ------------------------------------------------------------------------------------------
    # Étage 2 : découpage
    # ------------------------------------------------------------------------------------------
    def segment_batch(self, batch_id: int) -> list[int]:
        rows = self.db.all("SELECT * FROM pages WHERE batch_id = ? ORDER BY idx", (batch_id,))
        pages = [(int(r["idx"]), PageFeatures.model_validate_json(r["features"])) for r in rows]
        human = {
            int(r["idx"]): bool(r["boundary"])
            for r in self.db.all(
                "SELECT idx, boundary FROM transitions WHERE batch_id = ? AND source = 'humain'", (batch_id,)
            )
        }
        arbiter = self._make_arbiter(batch_id, {int(r["idx"]): r for r in rows})
        result = segmentation.segment(
            pages, auto_threshold=self.config.segmentation.auto_threshold, arbiter=arbiter
        )

        # Une borne posée par un humain reste acquise.
        if human:
            for tr in result.transitions:
                if tr.idx in human:
                    tr.boundary, tr.confidence, tr.source = human[tr.idx], 1.0, "humain"
            kept = [idx for idx, f in pages if not (f.blank or f.separator)]
            result.letters = segmentation.build_letters(
                kept, result.transitions, self.config.segmentation.auto_threshold
            )

        with self.db.tx() as conn:
            conn.execute("DELETE FROM transitions WHERE batch_id = ?", (batch_id,))
            conn.executemany(
                "INSERT INTO transitions(batch_id, idx, prev_idx, score, confidence, boundary, source, votes)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        batch_id,
                        t.idx,
                        t.prev_idx,
                        t.score,
                        t.confidence,
                        int(t.boundary),
                        t.source,
                        dumps(t.votes_as_dicts()),
                    )
                    for t in result.transitions
                ],
            )
            conn.execute("UPDATE pages SET discarded = 0 WHERE batch_id = ?", (batch_id,))
            conn.executemany(
                "UPDATE pages SET discarded = 1 WHERE batch_id = ? AND idx = ?",
                [(batch_id, i) for i in result.discarded],
            )
            conn.execute(
                "UPDATE batches SET seg_version = ?, updated_at = ? WHERE id = ?",
                (result.version, now_iso(), batch_id),
            )
        return self._write_letters(batch_id, result.letters)

    def _make_arbiter(self, batch_id: int, rows: dict[int, object]) -> segmentation.Arbiter | None:
        if not (self.config.segmentation.use_llm_arbiter and self.config.ollama.enabled):
            return None
        state = {"down": False}

        def arbiter(prev_idx: int, idx: int) -> segmentation.Vote | None:
            if state["down"]:
                return None
            text_a, text_b = rows[prev_idx]["text"], rows[idx]["text"]  # type: ignore[index]
            images = None
            if not (text_a.strip() and text_b.strip()):
                paths = [self.page_image_path(batch_id, prev_idx), self.page_image_path(batch_id, idx)]
                if not all(p.exists() for p in paths):
                    return None
                images, text_a, text_b = [p.read_bytes() for p in paths], "", ""
            try:
                answer = self.llm.chat_json(
                    prompts.ARBITER_SYSTEM,
                    prompts.arbiter_user(text_a, text_b),
                    ArbitrageDecoupage,
                    images=images,
                    num_predict=300,
                )
            except LlmUnavailable:
                state["down"] = True
                return None
            except LlmError as exc:
                log.warning("arbitrage refusé : %s", exc)
                return None
            weight = segmentation.ARBITER_WEIGHT * min(1.0, max(0.0, answer.confiance))
            vote = segmentation.NEW if answer.nouveau_courrier else segmentation.SAME
            return segmentation.Vote(
                "arbitre_modele", vote, round(weight, 3), answer.raison.strip()[:200] or "avis du modèle"
            )

        return arbiter

    # ------------------------------------------------------------------------------------------
    # Étage 3 : assemblage des courriers
    # ------------------------------------------------------------------------------------------
    def _write_letters(self, batch_id: int, spans: list[segmentation.LetterSpan]) -> list[int]:
        """Met la table des courriers en accord avec le découpage. Un courrier dont les pages n'ont
        pas changé garde sa fiche, son statut et ses notes. Rend les identifiants des nouveaux."""
        batch = self._batch(batch_id)
        existing = {
            tuple(loads(r["page_indexes"], [])): r
            for r in self.db.all("SELECT * FROM letters WHERE batch_id = ?", (batch_id,))
        }
        wanted = {tuple(span.pages) for span in spans}
        to_write: list[tuple[Path, list[int]]] = []
        to_remove: list[Path] = []
        new_ids: list[int] = []
        now = now_iso()
        with self.db.tx() as conn:
            for key, row in existing.items():
                if key not in wanted:
                    to_remove.append(self.letter_pdf_path(row["pdf_path"]))
                    self.db.unindex_letter(int(row["id"]))
                    conn.execute("DELETE FROM letters WHERE id = ?", (row["id"],))
            conn.execute("UPDATE pages SET letter_id = NULL WHERE batch_id = ?", (batch_id,))
            for ordinal, span in enumerate(spans, start=1):
                key = tuple(span.pages)
                if key in existing:
                    letter_id = int(existing[key]["id"])
                    conn.execute(
                        "UPDATE letters SET ordinal = ?, confidence = ?, review = ?, updated_at = ? WHERE id = ?",
                        (ordinal, span.confidence, span.review, now, letter_id),
                    )
                else:
                    rel = f"{batch_id:06d}/letters/courrier_p{span.pages[0] + 1:04d}-{span.pages[-1] + 1:04d}.pdf"
                    cur = conn.execute(
                        "INSERT INTO letters(batch_id, ordinal, page_indexes, page_first, page_last, pdf_path,"
                        " confidence, review, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            batch_id,
                            ordinal,
                            dumps(span.pages),
                            span.pages[0],
                            span.pages[-1],
                            rel,
                            span.confidence,
                            span.review,
                            now,
                            now,
                        ),
                    )
                    letter_id = int(cur.lastrowid)
                    new_ids.append(letter_id)
                    to_write.append((self.letter_pdf_path(rel), list(span.pages)))
                conn.executemany(
                    "UPDATE pages SET letter_id = ? WHERE batch_id = ? AND idx = ?",
                    [(letter_id, batch_id, idx) for idx in span.pages],
                )
        keep = {path for path, _ in to_write}
        for path in to_remove:
            if path not in keep:
                path.unlink(missing_ok=True)
        if to_write:
            split_pdf(self.original_path(batch["sha256"]), to_write)
        for letter_id in new_ids:
            self.db.enqueue(JOB_LETTER, letter_id)
        return new_ids

    def set_boundaries(self, batch_id: int, boundaries: set[int], actor: str = "") -> list[int]:
        """Découpage décidé par un humain : `boundaries` = pages qui ouvrent un courrier."""
        kept = [
            int(r["idx"])
            for r in self.db.all(
                "SELECT idx FROM pages WHERE batch_id = ? AND discarded = 0 ORDER BY idx", (batch_id,)
            )
        ]
        if not kept:
            return []
        valid = set(kept[1:])
        boundaries = {b for b in boundaries if b in valid}
        now = now_iso()
        with self.db.tx() as conn:
            # Valider un lot confirme toutes ses transitions, pas seulement celles qui changent.
            for prev_idx, idx in zip(kept, kept[1:], strict=False):
                wanted = int(idx in boundaries)
                cur = conn.execute(
                    "UPDATE transitions SET boundary = ?, confidence = 1.0, source = 'humain' WHERE batch_id = ? AND idx = ?",
                    (wanted, batch_id, idx),
                )
                if cur.rowcount == 0:
                    conn.execute(
                        "INSERT INTO transitions(batch_id, idx, prev_idx, score, confidence, boundary, source, votes)"
                        " VALUES (?, ?, ?, ?, 1.0, ?, 'humain', '[]')",
                        (batch_id, idx, prev_idx, float(wanted), wanted),
                    )
            conn.execute(
                "UPDATE batches SET reviewed_at = ?, reviewed_by = ?, updated_at = ? WHERE id = ?",
                (now, actor or "local", now, batch_id),
            )
        spans = [
            segmentation.LetterSpan(group, 1.0, "valide")
            for group in segmentation.spans_from_boundaries(kept, boundaries)
        ]
        new_ids = self._write_letters(batch_id, spans)
        self.db.audit(
            actor, "decoupage_valide", f"lot:{batch_id}", {"courriers": len(spans), "nouveaux": len(new_ids)}
        )
        try:
            golden.save_case(self.config, self.db, batch_id)
        except OSError as exc:  # le jeu étalon est un bonus, jamais un blocage
            log.warning("cas étalon non enregistré : %s", exc)
        return new_ids

    # ------------------------------------------------------------------------------------------
    # Étage 4 : analyse d'un courrier
    # ------------------------------------------------------------------------------------------
    def letter_qr(self, pages: list) -> QrBill | None:
        bills: list[QrBill] = []
        for page in pages:
            for payload in loads(page["qr_payloads"], []):
                bill = parse_qr_bill(payload)
                if bill is not None:
                    bills.append(bill)
        valid = [b for b in bills if b.valid]
        return (valid or bills or [None])[0]

    def analyze_letter(self, letter_id: int) -> str:
        """Analyse un courrier et enregistre sa fiche. Rend l'état de l'analyse."""
        letter = self.db.one("SELECT * FROM letters WHERE id = ?", (letter_id,))
        if letter is None:
            return "absent"  # courrier supprimé entre-temps par une correction du découpage
        batch = self._batch(int(letter["batch_id"]))
        indexes = loads(letter["page_indexes"], [])
        pages = [
            self.db.one("SELECT * FROM pages WHERE batch_id = ? AND idx = ?", (batch["id"], idx))
            for idx in indexes
        ]
        pages = [p for p in pages if p is not None]
        text = self.letter_text(int(batch["id"]), indexes)
        bill = self.letter_qr(pages)
        received = local_date(batch["received_at"])

        result, status, error = None, "ok", ""
        if not self.config.ollama.enabled:
            status, error = "indisponible", "modèle désactivé dans la configuration"
        else:
            images = None
            if len(text.strip()) < 40:
                paths = [self.page_image_path(int(batch["id"]), idx) for idx in indexes[:3]]
                images = [p.read_bytes() for p in paths if p.exists()] or None
            if len(text.strip()) < 40 and not images and bill is None:
                status, error = "indisponible", "ni texte ni image exploitable"
            else:
                try:
                    result = analysis_mod.ask_model(
                        self.llm, text=text, qr=bill, received=received, images=images
                    )
                except LlmUnavailable as exc:
                    status, error = "indisponible", str(exc)
                except LlmError as exc:
                    status, error = "erreur", str(exc)

        facts = analysis_mod.consolidate(result, bill, text, received=received, today=self.clock())
        if status == "indisponible":
            facts.flags.insert(0, "analyse_indisponible")
        elif status == "erreur":
            facts.flags.insert(0, "analyse_erreur")

        with self.db.tx() as conn:
            previous = {
                (r["kind"], r["due_date"]): r["status"]
                for r in conn.execute(
                    "SELECT kind, due_date, status FROM deadlines WHERE letter_id = ?", (letter_id,)
                )
            }
            conn.execute("DELETE FROM deadlines WHERE letter_id = ?", (letter_id,))
            now = now_iso()
            for item in facts.deadlines:
                conn.execute(
                    "INSERT INTO deadlines(letter_id, kind, due_date, description, source, evidence, status, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        letter_id,
                        item.kind,
                        item.due_date,
                        item.description,
                        item.source,
                        item.evidence,
                        previous.get((item.kind, item.due_date), "ouvert"),
                        now,
                    ),
                )
            self.db.update(
                "letters",
                letter_id,
                analysis_status=status,
                analysis_error=error[:500],
                analysis=result.model_dump_json() if result is not None else "{}",
                qr=bill.model_dump_json() if bill is not None else "null",
                flags=dumps(facts.flags),
                doc_type=facts.doc_type,
                sender=facts.sender,
                subject=facts.subject,
                summary=facts.summary,
                doc_date=facts.doc_date,
                amount=facts.amount,
                currency=facts.currency,
                due_date=facts.due_date,
                urgency=facts.urgency,
                text=text,
                model=self.config.ollama.model if result is not None else "",
                prompt_version=prompts.PROMPT_VERSION if result is not None else "",
            )
            self.db.index_letter(letter_id)
        return status

    # ------------------------------------------------------------------------------------------
    # Orchestration
    # ------------------------------------------------------------------------------------------
    def _batch(self, batch_id: int):
        row = self.db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
        if row is None:
            raise ValueError(f"lot {batch_id} introuvable")
        return row

    def process_batch(self, batch_id: int) -> list[int]:
        """Pages → découpage → courriers. Les analyses de courriers sont mises en file."""
        self.db.update("batches", batch_id, status="en_cours", stage="pages", error="")
        try:
            self.analyze_pages(batch_id)
            self.db.update("batches", batch_id, stage="decoupage")
            new_ids = self.segment_batch(batch_id)
            self._requeue_letters_with_new_text(batch_id, skip=set(new_ids))
            self.db.update("batches", batch_id, status="pret", stage="")
            return new_ids
        except Exception as exc:
            log.exception("lot %s : traitement interrompu", batch_id)
            self.db.update("batches", batch_id, status="erreur", error=str(exc)[:500])
            raise

    def letter_text(self, batch_id: int, indexes: list[int]) -> str:
        pages = [
            self.db.one("SELECT text FROM pages WHERE batch_id = ? AND idx = ?", (batch_id, idx))
            for idx in indexes
        ]
        return PAGE_SEPARATOR.join(p["text"].strip() for p in pages if p is not None and p["text"].strip())

    def _requeue_letters_with_new_text(self, batch_id: int, skip: set[int]) -> int:
        """Après une relecture des pages, un courrier gardé tel quel mais dont le texte a changé
        (pages enfin lues, par exemple) reçoit une nouvelle fiche."""
        count = 0
        for row in self.db.all("SELECT id, page_indexes, text FROM letters WHERE batch_id = ?", (batch_id,)):
            if int(row["id"]) in skip:
                continue
            if self.letter_text(batch_id, loads(row["page_indexes"], [])) != row["text"]:
                self.db.update("letters", int(row["id"]), analysis_status="en_attente", analysis_error="")
                self.db.enqueue(JOB_LETTER, int(row["id"]))
                count += 1
        return count

    def run_job(self, kind: str, target_id: int) -> None:
        if kind == JOB_BATCH:
            self.process_batch(target_id)
        elif kind == JOB_LETTER:
            self.analyze_letter(target_id)
        else:
            raise ValueError(f"travail inconnu : {kind}")

    def drain(self) -> int:
        """Exécute les travaux en attente jusqu'à épuisement (ligne de commande et tests)."""
        count = 0
        while (job := self.db.claim_job()) is not None:
            try:
                self.run_job(job["kind"], int(job["target_id"]))
                self.db.finish_job(int(job["id"]))
            except Exception as exc:  # noqa: BLE001 - un travail en échec n'arrête pas la file
                self.db.finish_job(int(job["id"]), str(exc) or exc.__class__.__name__)
            count += 1
        return count

    def queue_analysis(
        self, *, batch_id: int | None = None, letter_id: int | None = None, only_missing: bool = True
    ) -> int:
        """Remet en file l'analyse de courriers (après une panne du modèle, par exemple)."""
        sql = "SELECT id FROM letters WHERE 1 = 1"
        params: list[object] = []
        if batch_id is not None:
            sql += " AND batch_id = ?"
            params.append(batch_id)
        if letter_id is not None:
            sql += " AND id = ?"
            params.append(letter_id)
        if only_missing:
            sql += " AND analysis_status != 'ok'"
        ids = [int(r["id"]) for r in self.db.all(sql, tuple(params))]
        for lid in ids:
            self.db.update("letters", lid, analysis_status="en_attente", analysis_error="")
            self.db.enqueue(JOB_LETTER, lid)
        return len(ids)

    def reprocess_batch(self, batch_id: int, actor: str = "") -> None:
        """Refait l'analyse des pages et le découpage ; les bornes posées à la main sont conservées."""
        self._batch(batch_id)
        self.db.run("UPDATE pages SET status = 'a_faire' WHERE batch_id = ?", (batch_id,))
        self.db.update("batches", batch_id, status="en_file", stage="", error="", progress_done=0)
        self.db.enqueue(JOB_BATCH, batch_id)
        self.db.audit(actor, "lot_retraite", f"lot:{batch_id}")

    def delete_batch(self, batch_id: int, actor: str = "") -> None:
        """Supprime un lot : original, dérivés et fiches. Irréversible."""
        batch = self._batch(batch_id)
        with self.db.tx() as conn:
            for row in conn.execute("SELECT id FROM letters WHERE batch_id = ?", (batch_id,)).fetchall():
                self.db.unindex_letter(int(row["id"]))
            conn.execute(
                "DELETE FROM jobs WHERE status = 'en_file' AND kind = ? AND target_id = ?",
                (JOB_BATCH, batch_id),
            )
            conn.execute("DELETE FROM batches WHERE id = ?", (batch_id,))
            self.db.audit(
                actor,
                "lot_supprime",
                f"lot:{batch_id}",
                {"fichier": batch["filename"], "sha256": batch["sha256"]},
            )
        shutil.rmtree(self.batch_dir(batch_id), ignore_errors=True)
        original = self.original_path(batch["sha256"])
        if original.exists():
            try:
                os.chmod(original, stat.S_IWRITE | stat.S_IREAD)
                original.unlink()
            except OSError as exc:
                log.warning("original non supprimé (%s) : %s", original, exc)

    def process_file(self, source: Path, *, actor: str = "cli") -> int:
        """Traitement complet et synchrone d'un fichier (ligne de commande)."""
        batch_id, _ = self.submit(source, source.name, actor)
        self.drain()
        return batch_id
