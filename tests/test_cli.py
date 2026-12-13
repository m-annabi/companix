from __future__ import annotations

import json
import tomllib

import pytest

from companix import cli
from companix.config import update_config_file
from fake_ollama import FakeOllama


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "donnees"
    monkeypatch.setenv("COMPANIX_HOME", str(path))
    monkeypatch.setenv("COMPANIX_OLLAMA_ENABLED", "0")
    return path


def run(*args: str) -> int:
    return cli.main(list(args))


def test_init_creates_home_and_config(home, capsys):
    assert run("init", "--yes", "--societe", "Atelier Démo SA", "--email", "moi@example.ch") == 0
    data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert data["recipient"]["names"] == ["Atelier Démo SA"] and data["server"]["allowed_emails"] == [
        "moi@example.ch"
    ]
    assert (home / "originals").is_dir() and (home / "logs").is_dir()
    assert run("init", "--yes", "--societe", "Autre SA") == 0  # ne réécrit pas
    assert "déjà présente" in capsys.readouterr().out
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["recipient"]["names"] == [
        "Atelier Démo SA"
    ]


def test_doctor_reports_without_failing_when_model_is_off(home, capsys):
    run("init", "--yes")
    assert run("doctor") == 0
    out = capsys.readouterr().out
    assert (
        "Dossier de données accessible" in out and "Modèle local désactivé" in out and "Tout est prêt" in out
    )


def test_doctor_with_model_test(home, capsys, monkeypatch):
    run("init", "--yes", "--societe", "Atelier Démo SA")
    with FakeOllama(transcriptions=["FACTURE 4821"]) as fake:
        fake.arbiter_answer = {"nouveau_courrier": True, "confiance": 0.9, "raison": "autre expéditeur"}
        monkeypatch.setenv("COMPANIX_OLLAMA_ENABLED", "1")
        monkeypatch.setenv("COMPANIX_OLLAMA_URL", fake.url)
        assert run("doctor", "--essai") == 0
        vision = fake.calls("Tu es un moteur de transcription")[0]
        assert len(vision["messages"][1]["images"]) == 1  # une vraie image JPEG est envoyée au modèle
    out = capsys.readouterr().out
    assert "modèle qwen3.5:9b installé" in out and "Réponse du modèle" in out
    assert "[ OK ] Lecture d'une image" in out and "[ OK ] Réponse structurée" in out
    assert "100 % en mémoire GPU" in out


def test_doctor_model_test_reports_a_model_that_cannot_read_images(home, capsys, monkeypatch):
    run("init", "--yes")
    with FakeOllama() as fake:  # ce faux modèle ne « voit » rien et ne coupe jamais
        monkeypatch.setenv("COMPANIX_OLLAMA_ENABLED", "1")
        monkeypatch.setenv("COMPANIX_OLLAMA_URL", fake.url)
        assert run("doctor", "--essai") == 0
        fake.fail_status = 500
        assert run("doctor", "--essai") == 1
    out = capsys.readouterr().out
    assert "[ !! ] Lecture d'une image" in out and "[ !! ] Réponse structurée" in out
    assert "Le modèle ne répond pas" in out


def test_doctor_fails_on_broken_configuration(home, capsys):
    run("init", "--yes")
    update_config_file(home / "config.toml", "server", {"auth_mode": "cloudflare"})
    assert run("doctor") == 1
    assert "point(s) bloquant(s)" in capsys.readouterr().out


def test_demo_then_process_then_list(home, tmp_path, capsys):
    run("init", "--yes", "--societe", "Atelier Démo SA")
    pdf = tmp_path / "demo.pdf"
    assert run("demo", str(pdf)) == 0 and pdf.stat().st_size > 10_000
    capsys.readouterr()
    assert run("process", str(pdf), "--sans-modele") == 0
    out = capsys.readouterr().out
    assert "9 pages, état pret" in out and "CHF 1'949.75" in out and "p. 5-7" in out
    assert run("process", str(pdf), "--sans-modele", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["lot"] == 1 and [c["pages"] for c in data["courriers"]] == [[0, 1], [2], [3], [4, 5, 6], [7]]
    assert run("list") == 0
    assert "5 courriers  demo.pdf" in capsys.readouterr().out
    assert run("process", str(tmp_path / "absent.pdf")) == 1


def test_golden_commands(home, tmp_path, capsys):
    run("init", "--yes", "--societe", "Atelier Démo SA")
    pdf = tmp_path / "demo.pdf"
    run("demo", str(pdf))
    run("process", str(pdf), "--sans-modele")
    capsys.readouterr()
    assert run("golden", "eval") == 0 and "Aucun cas étalon" in capsys.readouterr().out
    assert run("golden", "add", "1", "--courriers", "1-2,3,4,5-7,8") == 0
    assert run("golden", "eval") == 0
    assert "5/5 courriers exacts" in capsys.readouterr().out
    assert run("golden", "add", "1", "--courriers", "1-3,4,5-7,8") == 0
    assert run("golden", "eval", "--detail") == 0
    out = capsys.readouterr().out
    assert "3/4 courriers exacts" in out and "attendu" in out
    assert run("golden", "add", "1", "--courriers", "3-1") == 2


def test_reanalyze_after_outage(home, tmp_path, capsys, monkeypatch):
    run("init", "--yes", "--societe", "Atelier Démo SA")
    pdf = tmp_path / "demo.pdf"
    run("demo", str(pdf))
    run("process", str(pdf), "--sans-modele")
    capsys.readouterr()
    with FakeOllama() as fake:
        monkeypatch.setenv("COMPANIX_OLLAMA_ENABLED", "1")
        monkeypatch.setenv("COMPANIX_OLLAMA_URL", fake.url)
        assert run("reanalyze") == 0
    out = capsys.readouterr().out
    assert "5 courrier(s) remis en file" in out and "5 fiche(s) rédigée(s) sur 5" in out


def test_cloudflare_activation_round_trip(home, capsys):
    run("init", "--yes", "--email", "moi@example.ch")
    assert run("cloudflare", "verifier") == 1
    assert (
        run(
            "cloudflare",
            "activer",
            "--equipe",
            "monequipe",
            "--aud",
            "f" * 64,
            "--hote",
            "https://courrier.exemple.ch/",
        )
        == 0
    )
    data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["server"]
    assert data["auth_mode"] == "cloudflare" and data["cf_team_domain"] == "monequipe.cloudflareaccess.com"
    assert data["public_host"] == "courrier.exemple.ch" and data["allowed_emails"] == ["moi@example.ch"]
    assert "https://courrier.exemple.ch" in capsys.readouterr().out
    assert run("cloudflare", "desactiver") == 0
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["server"]["auth_mode"] == "local"


def test_cloudflare_activation_without_any_address_is_refused(home, capsys):
    run("init", "--yes")
    assert (
        run(
            "cloudflare",
            "activer",
            "--equipe",
            "monequipe",
            "--aud",
            "f" * 64,
            "--hote",
            "courrier.exemple.ch",
        )
        == 2
    )
    assert "allowed_emails" in capsys.readouterr().out
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["server"]["auth_mode"] == "local"


def test_serve_refuses_an_unsafe_configuration(home, capsys):
    run("init", "--yes")
    update_config_file(home / "config.toml", "server", {"host": "0.0.0.0"})
    assert run("serve") == 2
    assert "127.0.0.1" in capsys.readouterr().out


def test_private_mode_round_trip(home, capsys, monkeypatch):
    run("init", "--yes")
    assert run("cloudflare", "prive", "--hote", "companix") == 2  # un nom seul, sans domaine
    assert "Rien n'a été modifié" in capsys.readouterr().out
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["server"]["auth_mode"] == "local"

    assert run("cloudflare", "prive") == 0
    data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["server"]
    assert data["auth_mode"] == "prive" and data["private_host"] == "companix.internal"
    assert "http://companix.internal:8791" in capsys.readouterr().out

    monkeypatch.setattr(cli, "_loopback_resolution", lambda host: (False, "nom introuvable sur ce PC"))
    assert run("cloudflare", "verifier") == 1
    assert run("doctor") == 0  # le service reste utilisable sur le PC
    out = capsys.readouterr().out
    assert "[ERREUR] companix.internal ne désigne pas ce PC" in out
    assert "[ !! ] companix.internal ne désigne pas ce PC" in out and "hosts.ps1" in out

    monkeypatch.setattr(cli, "_loopback_resolution", lambda host: (True, "127.0.0.1"))
    assert run("cloudflare", "verifier") == 0
    assert run("doctor") == 0
    out = capsys.readouterr().out
    assert "companix.internal désigne bien ce PC (127.0.0.1)" in out
    assert "ouvrir http://companix.internal:8791/" in out

    assert run("cloudflare", "desactiver") == 0
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["server"]["auth_mode"] == "local"


def test_loopback_resolution_tells_this_machine_from_the_rest():
    assert cli._loopback_resolution("localhost")[0] is True
    points_here, detail = cli._loopback_resolution("nom-qui-n-existe-pas.invalid")
    assert points_here is False and detail
