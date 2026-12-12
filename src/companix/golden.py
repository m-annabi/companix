"""Jeu étalon : des lots dont le découpage a été validé par un humain.

Chaque validation dans l'interface (ou `companix golden add`) enregistre les caractéristiques des
pages et le découpage juste. `companix golden eval` rejoue alors le découpage sans GPU et chiffre
l'effet d'un changement de règle ou de poids avant de le mettre en service.

Les fichiers ne contiennent ni le texte ni l'image des courriers, seulement des indices par page
(dont le nom de l'expéditeur) : ils restent dans le dossier de données, hors du dépôt Git.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from companix import segmentation
from companix.config import Config
from companix.db import Database, loads, now_iso
from companix.models import PageFeatures


@dataclass
class CaseResult:
    name: str
    metrics: dict[str, float]
    expected: list[list[int]]
    actual: list[list[int]]


def case_path(config: Config, sha256: str) -> Path:
    return config.golden_dir / f"{sha256[:16]}.json"


def save_case(config: Config, db: Database, batch_id: int, expected: list[list[int]] | None = None) -> Path:
    """Enregistre le lot comme cas étalon ; `expected` vaut le découpage courant par défaut."""
    batch = db.one("SELECT * FROM batches WHERE id = ?", (batch_id,))
    if batch is None:
        raise ValueError(f"lot {batch_id} introuvable")
    pages = db.all("SELECT idx, features FROM pages WHERE batch_id = ? ORDER BY idx", (batch_id,))
    if expected is None:
        letters = db.all("SELECT page_indexes FROM letters WHERE batch_id = ? ORDER BY ordinal", (batch_id,))
        expected = [loads(row["page_indexes"], []) for row in letters]
    data = {
        "sha256": batch["sha256"],
        "page_count": batch["page_count"],
        "saved_at": now_iso(),
        "expected": expected,
        "features": {str(p["idx"]): loads(p["features"], {}) for p in pages},
    }
    config.golden_dir.mkdir(parents=True, exist_ok=True)
    path = case_path(config, batch["sha256"])
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def parse_letters_spec(spec: str) -> list[list[int]]:
    """« 1-2,3,4-6 » (pages numérotées à partir de 1) → [[0, 1], [2], [3, 4, 5]]."""
    groups: list[list[int]] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            first, last = (int(x) for x in part.split("-", 1))
        else:
            first = last = int(part)
        if first < 1 or last < first:
            raise ValueError(f"plage de pages invalide : {part!r}")
        groups.append(list(range(first - 1, last)))
    if not groups:
        raise ValueError("aucune plage de pages")
    return groups


def evaluate(config: Config) -> list[CaseResult]:
    """Rejoue le découpage (règles seules, sans modèle) sur chaque cas étalon."""
    results: list[CaseResult] = []
    for path in sorted(config.golden_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        pages = [
            (int(idx), PageFeatures.model_validate(feats))
            for idx, feats in sorted(data["features"].items(), key=lambda kv: int(kv[0]))
        ]
        outcome = segmentation.segment(pages, auto_threshold=config.segmentation.auto_threshold)
        actual = [letter.pages for letter in outcome.letters]
        results.append(
            CaseResult(
                path.stem, segmentation.score_against(data["expected"], actual), data["expected"], actual
            )
        )
    return results


def summarize(results: list[CaseResult]) -> dict[str, float]:
    if not results:
        return {}
    expected = sum(r.metrics["letters_expected"] for r in results)
    exact = sum(r.metrics["letters_exact"] for r in results)
    return {
        "cases": float(len(results)),
        "letters": expected,
        "letter_accuracy": exact / expected if expected else 1.0,
        "boundary_precision": sum(r.metrics["boundary_precision"] for r in results) / len(results),
        "boundary_recall": sum(r.metrics["boundary_recall"] for r in results) / len(results),
    }
