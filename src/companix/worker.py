"""File de traitement : un seul fil exécute les travaux, l'un après l'autre.

Un seul GPU, un seul modèle chargé : traiter en série évite toute contention et garde les autres
services qui partagent Ollama réactifs entre deux appels. Les travaux vivent en base : après un
redémarrage, ceux qui étaient en cours repartent.
"""

from __future__ import annotations

import logging
import threading

from companix.pipeline import Pipeline

log = logging.getLogger("companix.worker")


class Worker:
    def __init__(self, pipeline: Pipeline, *, poll_seconds: float = 2.0):
        self.pipeline = pipeline
        self.poll_seconds = poll_seconds
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.current: str = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        resumed = self.pipeline.db.requeue_interrupted_jobs()
        if resumed:
            log.info("%s travail(aux) interrompu(s) remis en file", resumed)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="companix-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def notify(self) -> None:
        """Réveille le fil tout de suite (un travail vient d'être mis en file)."""
        self._wake.set()

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        db = self.pipeline.db
        while not self._stop.is_set():
            try:
                job = db.claim_job()
            except Exception:  # noqa: BLE001 - base momentanément verrouillée : on réessaie
                log.exception("lecture de la file impossible")
                job = None
            if job is None:
                self._wake.wait(self.poll_seconds)
                self._wake.clear()
                continue
            self.current = f"{job['kind']} {job['target_id']}"
            try:
                self.pipeline.run_job(job["kind"], int(job["target_id"]))
                db.finish_job(int(job["id"]))
            except Exception as exc:  # noqa: BLE001 - un travail en échec n'arrête pas la file
                log.exception("travail %s en échec", self.current)
                db.finish_job(int(job["id"]), str(exc) or exc.__class__.__name__)
            finally:
                self.current = ""
        db.close()
