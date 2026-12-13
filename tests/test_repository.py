"""Garde-fous sur le dépôt lui-même."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import companix

ROOT = Path(__file__).resolve().parent.parent


def test_powershell_scripts_are_utf8_with_bom_and_plain_quotes():
    """Windows PowerShell 5.1 lit un script sans BOM en ANSI : les accents casseraient les messages,
    et un guillemet typographique y vaut un guillemet droit."""
    scripts = sorted((ROOT / "scripts").glob("*.ps1"))
    assert [s.name for s in scripts] == ["hosts.ps1", "install.ps1", "restart.ps1", "update.ps1"]
    for script in scripts:
        data = script.read_bytes()
        assert data.startswith(b"\xef\xbb\xbf"), f"{script.name} : BOM UTF-8 manquant"
        text = data.decode("utf-8-sig")
        assert not re.search("[‘’“”–—]", text), f"{script.name} : guillemet ou tiret typographique"


def test_version_is_the_same_everywhere():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == companix.__version__


def test_gitignore_keeps_mail_and_local_configuration_out():
    rules = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for rule in ("*.pdf", "config.toml", "*.db", ".env"):
        assert rule in rules


def test_documentation_points_to_existing_files():
    for doc in ("README.md", "docs/installation-windows.md", "docs/cloudflare.md", "docs/exploitation.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        for target in re.findall(r"\]\((?!https?://)([^)#]+)\)", text):
            assert (ROOT / doc).parent.joinpath(target).exists(), f"{doc} : lien cassé vers {target}"
        for script in re.findall(r"scripts[\\/](\w+\.ps1)", text):
            assert (ROOT / "scripts" / script).exists(), f"{doc} : script inconnu {script}"
