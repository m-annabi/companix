from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from companix.config import Config, load_config
from companix.db import Database
from companix.demo import RECIPIENT_NAME, build_demo_batch
from companix.pdfio import PdfSource
from companix.pipeline import Pipeline
from fake_ollama import FakeOllama, demo_cards

TODAY = date(2026, 12, 12)


@pytest.fixture(scope="session")
def demo_pdf(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("demo") / "lot.pdf"
    build_demo_batch(path)
    return path


@pytest.fixture(scope="session")
def demo_scan_pdf(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("demo") / "lot_scan.pdf"
    build_demo_batch(path, scan=True)
    return path


@pytest.fixture(scope="session")
def demo_texts(demo_pdf) -> list[str]:
    with PdfSource(demo_pdf) as pdf:
        return [pdf.text(i) for i in range(pdf.page_count)]


@pytest.fixture
def config(tmp_path) -> Config:
    cfg = load_config(tmp_path / "home", env={})
    cfg.recipient.names = [RECIPIENT_NAME]
    cfg.ollama.enabled = False
    cfg.ocr.engine = "none"
    return cfg


@pytest.fixture
def db(config) -> Database:
    config.ensure_dirs()
    database = Database(config.db_path)
    yield database
    database.close()


@pytest.fixture
def fake(demo_texts):
    """Faux Ollama qui connaît le lot de démonstration (transcriptions et cartes de ses 8 pages)."""
    with FakeOllama(transcriptions=demo_texts[:8], cards=demo_cards()) as server:
        yield server


def use_fake(config: Config, fake: FakeOllama) -> Config:
    config.ollama.enabled = True
    config.ollama.url = fake.url
    config.ollama.timeout_s = 10
    config.ocr.engine = "vlm"
    return config


def make_pipeline(config: Config, db: Database) -> Pipeline:
    pipeline = Pipeline(config, db)
    pipeline.clock = lambda: TODAY
    return pipeline


def run_batch(pipeline: Pipeline, path: Path) -> int:
    """Réception + traitement complet, avec une date de réception fixe."""
    batch_id, _ = pipeline.submit(path, path.name, "test")
    pipeline.db.run(
        "UPDATE batches SET received_at = ? WHERE id = ?", (f"{TODAY.isoformat()}T08:00:00Z", batch_id)
    )
    pipeline.drain()
    return batch_id


def letters_of(db: Database, batch_id: int) -> list:
    return db.all("SELECT * FROM letters WHERE batch_id = ? ORDER BY ordinal", (batch_id,))
