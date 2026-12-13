from __future__ import annotations

import tomllib

import pytest

from companix.config import (
    load_config,
    normalize_host,
    normalize_team_domain,
    toml_value,
    update_config_file,
    write_default_config,
)


def test_defaults_are_local_and_closed(tmp_path):
    cfg = load_config(tmp_path, env={})
    assert cfg.server.host == "127.0.0.1" and cfg.server.auth_mode == "local"
    assert cfg.ollama.url == "http://127.0.0.1:11434" and cfg.ollama.model == "qwen3.5:9b"
    assert cfg.problems() == []
    assert cfg.db_path == tmp_path / "companix.db"


def test_default_file_is_valid_and_round_trips(tmp_path):
    path = write_default_config(tmp_path, emails=[" Moi@Example.ch "], recipient_names=['Société "Démo" SA'])
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["server"]["allowed_emails"] == ["moi@example.ch"]
    assert data["recipient"]["names"] == ['Société "Démo" SA']
    cfg = load_config(tmp_path, env={})
    assert cfg.recipient.names == ['Société "Démo" SA'] and cfg.problems() == []
    assert write_default_config(tmp_path, emails=["autre@example.ch"]) == path  # jamais écrasé sans --force
    assert load_config(tmp_path, env={}).server.allowed_emails == ["moi@example.ch"]


def test_update_keeps_comments_and_other_sections(tmp_path):
    path = write_default_config(tmp_path, emails=["moi@example.ch"])
    update_config_file(path, "server", {"auth_mode": "cloudflare", "cf_aud": "abc", "nouvelle_cle": 3})
    update_config_file(path, "inconnue", {"x": True})
    text = path.read_text(encoding="utf-8")
    assert "# Configuration de companix" in text and 'model = "qwen3.5:9b"' in text
    data = tomllib.loads(text)
    assert data["server"]["auth_mode"] == "cloudflare" and data["server"]["cf_aud"] == "abc"
    assert data["server"]["nouvelle_cle"] == 3 and data["inconnue"] == {"x": True}
    assert data["server"]["port"] == 8791 and data["ollama"]["num_ctx"] == 16384


def test_cloudflare_mode_requires_everything(tmp_path):
    cfg = load_config(tmp_path, env={"COMPANIX_AUTH_MODE": "cloudflare"})
    problems = " ".join(cfg.problems())
    for needle in ("cf_team_domain", "cf_aud", "public_host", "allowed_emails"):
        assert needle in problems
    env = {
        "COMPANIX_AUTH_MODE": "cloudflare",
        "COMPANIX_CF_TEAM_DOMAIN": "https://MonEquipe.cloudflareaccess.com/",
        "COMPANIX_CF_AUD": "abc",
        "COMPANIX_PUBLIC_HOST": "https://Courrier.Exemple.ch/",
        "COMPANIX_ALLOWED_EMAILS": "Moi@Example.ch, second@example.ch",
    }
    cfg = load_config(tmp_path, env=env)
    assert cfg.problems() == []
    assert cfg.server.cf_team_domain == "monequipe.cloudflareaccess.com"
    assert cfg.cf_certs_url == "https://monequipe.cloudflareaccess.com/cdn-cgi/access/certs"
    assert cfg.server.public_host == "courrier.exemple.ch"
    assert cfg.server.allowed_emails == ["moi@example.ch", "second@example.ch"]


def test_server_never_listens_beyond_the_machine(tmp_path):
    path = write_default_config(tmp_path)
    update_config_file(path, "server", {"host": "0.0.0.0"})
    assert any("127.0.0.1" in p for p in load_config(tmp_path, env={}).problems())


def test_bad_values_are_reported(tmp_path):
    path = write_default_config(tmp_path)
    update_config_file(path, "server", {"port": "huit mille"})
    with pytest.raises(ValueError, match="port"):
        load_config(tmp_path, env={})
    update_config_file(path, "server", {"port": 8791})
    update_config_file(path, "ocr", {"engine": "magique"})
    update_config_file(path, "segmentation", {"separator_patterns": ["(non fermée"]})
    problems = " ".join(load_config(tmp_path, env={}).problems())
    assert "ocr.engine" in problems and "separator_patterns" in problems


def test_unknown_key_is_refused(tmp_path):
    (tmp_path / "config.toml").write_text("[server]\nprot = 8000\n", encoding="utf-8")
    with pytest.raises(ValueError, match="clé inconnue"):
        load_config(tmp_path, env={})


def test_normalizers_and_toml_values():
    assert normalize_team_domain("monequipe") == "monequipe.cloudflareaccess.com"
    assert normalize_team_domain(" https://x.cloudflareaccess.com/ ") == "x.cloudflareaccess.com"
    assert normalize_team_domain("") == ""
    assert normalize_host("https://Courrier.Exemple.ch/chemin") == "courrier.exemple.ch"
    assert toml_value(["a", 'b"c']) == '["a", "b\\"c"]'
    assert toml_value(True) == "true" and toml_value(0.7) == "0.7"


def test_private_mode_requires_a_plain_private_host(tmp_path):
    cfg = load_config(tmp_path, env={"COMPANIX_AUTH_MODE": "prive"})
    assert any("private_host manquant" in p for p in cfg.problems())
    env = {"COMPANIX_AUTH_MODE": "prive", "COMPANIX_PRIVATE_HOST": "http://Companix.Internal/"}
    cfg = load_config(tmp_path, env=env)
    assert cfg.problems() == [] and cfg.server.private_host == "companix.internal"
    for bad in ("companix.internal:8791", "companix", "nom avec espace.internal"):
        cfg = load_config(tmp_path, env={"COMPANIX_AUTH_MODE": "prive", "COMPANIX_PRIVATE_HOST": bad})
        assert any("private_host" in p for p in cfg.problems()), bad


def test_configuration_template_documents_the_three_modes(tmp_path):
    text = write_default_config(tmp_path).read_text(encoding="utf-8")
    for needle in ('"local"', '"prive"', '"cloudflare"', 'private_host = ""'):
        assert needle in text
    assert load_config(tmp_path, env={}).server.private_host == ""
