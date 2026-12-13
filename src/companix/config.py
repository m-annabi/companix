"""Configuration : un fichier `config.toml` dans le dossier de données, surchargé par l'environnement.

Le dossier de données (`COMPANIX_HOME`, par défaut `~/companix-data`) contient tout ce qui est
confidentiel : originaux, courriers découpés, base SQLite, journaux. Rien de tout cela ne vit dans
le dépôt Git.
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PORT = 8791
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
AUTH_MODES = ("local", "prive", "cloudflare")
HOSTNAME = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
OCR_ENGINES = ("auto", "vlm", "tesseract", "none")


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    auth_mode: str = "local"
    private_host: str = ""
    public_host: str = ""
    cf_team_domain: str = ""
    cf_aud: str = ""
    allowed_emails: list[str] = field(default_factory=list)
    allowed_service_tokens: list[str] = field(default_factory=list)
    max_upload_mb: int = 100
    max_pages: int = 400


@dataclass
class OllamaConfig:
    enabled: bool = True
    url: str = "http://127.0.0.1:11434"
    model: str = "qwen3.5:9b"
    num_ctx: int = 16384
    think: bool = False
    timeout_s: int = 300
    seed: int = 42


@dataclass
class OcrConfig:
    engine: str = "auto"
    languages: str = "fra+deu+ita+eng"
    tesseract_cmd: str = ""


@dataclass
class RecipientConfig:
    names: list[str] = field(default_factory=list)
    address_lines: list[str] = field(default_factory=list)


@dataclass
class SegmentationConfig:
    auto_threshold: float = 0.7
    review_threshold: float = 0.4
    separator_patterns: list[str] = field(default_factory=list)
    use_llm_arbiter: bool = True


@dataclass
class RenderingConfig:
    analysis_dpi: int = 200
    view_dpi: int = 150


@dataclass
class Config:
    home: Path
    server: ServerConfig = field(default_factory=ServerConfig)
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    recipient: RecipientConfig = field(default_factory=RecipientConfig)
    segmentation: SegmentationConfig = field(default_factory=SegmentationConfig)
    rendering: RenderingConfig = field(default_factory=RenderingConfig)

    # --- emplacements -----------------------------------------------------------------------
    @property
    def config_path(self) -> Path:
        return self.home / "config.toml"

    @property
    def db_path(self) -> Path:
        return self.home / "companix.db"

    @property
    def originals_dir(self) -> Path:
        return self.home / "originals"

    @property
    def derived_dir(self) -> Path:
        return self.home / "derived"

    @property
    def golden_dir(self) -> Path:
        return self.home / "golden"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def tmp_dir(self) -> Path:
        return self.home / "tmp"

    def ensure_dirs(self) -> None:
        for d in (
            self.home,
            self.originals_dir,
            self.derived_dir,
            self.golden_dir,
            self.logs_dir,
            self.tmp_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    # --- contrôles --------------------------------------------------------------------------
    def problems(self) -> list[str]:
        """Erreurs de configuration qui empêchent de démarrer le serveur en sécurité."""
        out: list[str] = []
        s = self.server
        if s.host not in LOOPBACK_HOSTS:
            out.append(
                f"server.host = {s.host!r} : le serveur n'écoute que sur la machine locale (127.0.0.1). "
                "L'accès distant passe par le tunnel Cloudflare, jamais par un port ouvert."
            )
        if s.auth_mode not in AUTH_MODES:
            out.append(f"server.auth_mode = {s.auth_mode!r} : valeurs possibles {AUTH_MODES}.")
        if s.auth_mode == "prive":
            if not s.private_host:
                out.append(
                    "server.private_host manquant (nom privé routé par le tunnel, ex. companix.internal)."
                )
            elif not HOSTNAME.match(s.private_host):
                out.append(
                    f"server.private_host = {s.private_host!r} : un nom d'hôte seul est attendu, "
                    "sans port ni chemin (ex. companix.internal)."
                )
        if s.auth_mode == "cloudflare":
            if not s.cf_team_domain:
                out.append("server.cf_team_domain manquant (ex. monequipe.cloudflareaccess.com).")
            if not s.cf_aud:
                out.append("server.cf_aud manquant (Application Audience (AUD) Tag de l'application Access).")
            if not s.public_host:
                out.append("server.public_host manquant (nom public servi par le tunnel).")
            if not s.allowed_emails and not s.allowed_service_tokens:
                out.append(
                    "server.allowed_emails vide : indiquer au moins une adresse autorisée "
                    "(ou un jeton de service dans allowed_service_tokens)."
                )
        if self.ocr.engine not in OCR_ENGINES:
            out.append(f"ocr.engine = {self.ocr.engine!r} : valeurs possibles {OCR_ENGINES}.")
        if not (0.0 <= self.segmentation.review_threshold <= self.segmentation.auto_threshold <= 1.0):
            out.append("segmentation : il faut 0 <= review_threshold <= auto_threshold <= 1.")
        for pat in self.segmentation.separator_patterns:
            try:
                re.compile(pat)
            except re.error as exc:
                out.append(f"segmentation.separator_patterns : expression invalide {pat!r} ({exc}).")
        return out

    @property
    def cf_issuer(self) -> str:
        return f"https://{self.server.cf_team_domain}"

    @property
    def cf_certs_url(self) -> str:
        return f"{self.cf_issuer}/cdn-cgi/access/certs"


# ------------------------------------------------------------------------------------------------
# Chargement
# ------------------------------------------------------------------------------------------------


def default_home() -> Path:
    env = os.environ.get("COMPANIX_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / "companix-data"


def normalize_team_domain(value: str) -> str:
    """Accepte « monequipe », « monequipe.cloudflareaccess.com » ou l'URL complète."""
    v = value.strip().lower()
    v = re.sub(r"^https?://", "", v).strip("/")
    if v and "." not in v:
        v = f"{v}.cloudflareaccess.com"
    return v


def normalize_host(value: str) -> str:
    v = value.strip().lower()
    v = re.sub(r"^https?://", "", v)
    return v.split("/")[0]


def _split_list(value: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,;\s]+", value) if x.strip()]


def _apply_section(obj: Any, data: dict[str, Any], section: str) -> None:
    known = {f for f in obj.__dataclass_fields__}  # type: ignore[attr-defined]
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"config.toml : clé inconnue [{section}] {key}")
        current = getattr(obj, key)
        if isinstance(current, bool):
            if not isinstance(value, bool):
                raise ValueError(f"config.toml : [{section}] {key} doit valoir true ou false")
        elif isinstance(current, int):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"config.toml : [{section}] {key} doit être un entier")
        elif isinstance(current, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"config.toml : [{section}] {key} doit être un nombre")
            value = float(value)
        elif isinstance(current, list):
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                raise ValueError(f"config.toml : [{section}] {key} doit être une liste de textes")
        elif isinstance(current, str):
            if not isinstance(value, str):
                raise ValueError(f"config.toml : [{section}] {key} doit être un texte")
        setattr(obj, key, value)


def load_config(home: Path | str | None = None, env: dict[str, str] | None = None) -> Config:
    env = dict(os.environ if env is None else env)
    home_path = Path(home).expanduser() if home else default_home()
    if not home and env.get("COMPANIX_HOME"):
        home_path = Path(env["COMPANIX_HOME"]).expanduser()
    cfg = Config(home=home_path)

    if cfg.config_path.is_file():
        with cfg.config_path.open("rb") as fh:
            data = tomllib.load(fh)
        sections = {
            "server": cfg.server,
            "ollama": cfg.ollama,
            "ocr": cfg.ocr,
            "recipient": cfg.recipient,
            "segmentation": cfg.segmentation,
            "rendering": cfg.rendering,
        }
        for name, content in data.items():
            if name not in sections or not isinstance(content, dict):
                raise ValueError(f"config.toml : section inconnue [{name}]")
            _apply_section(sections[name], content, name)

    # Surcharges par l'environnement (pratique pour les essais et l'intégration continue).
    s = cfg.server
    if env.get("COMPANIX_PORT"):
        s.port = int(env["COMPANIX_PORT"])
    if env.get("COMPANIX_AUTH_MODE"):
        s.auth_mode = env["COMPANIX_AUTH_MODE"].strip().lower()
    if env.get("COMPANIX_PRIVATE_HOST"):
        s.private_host = env["COMPANIX_PRIVATE_HOST"]
    if env.get("COMPANIX_PUBLIC_HOST"):
        s.public_host = env["COMPANIX_PUBLIC_HOST"]
    if env.get("COMPANIX_CF_TEAM_DOMAIN"):
        s.cf_team_domain = env["COMPANIX_CF_TEAM_DOMAIN"]
    if env.get("COMPANIX_CF_AUD"):
        s.cf_aud = env["COMPANIX_CF_AUD"].strip()
    if env.get("COMPANIX_ALLOWED_EMAILS"):
        s.allowed_emails = _split_list(env["COMPANIX_ALLOWED_EMAILS"])
    if env.get("COMPANIX_OLLAMA_URL"):
        cfg.ollama.url = env["COMPANIX_OLLAMA_URL"].rstrip("/")
    if env.get("COMPANIX_OLLAMA_MODEL"):
        cfg.ollama.model = env["COMPANIX_OLLAMA_MODEL"]
    if env.get("COMPANIX_OLLAMA_ENABLED"):
        cfg.ollama.enabled = env["COMPANIX_OLLAMA_ENABLED"].strip().lower() in ("1", "true", "oui", "yes")
    if env.get("COMPANIX_OCR_ENGINE"):
        cfg.ocr.engine = env["COMPANIX_OCR_ENGINE"].strip().lower()

    s.cf_team_domain = normalize_team_domain(s.cf_team_domain)
    s.private_host = normalize_host(s.private_host)
    s.public_host = normalize_host(s.public_host)
    s.allowed_emails = [e.strip().lower() for e in s.allowed_emails if e.strip()]
    cfg.ollama.url = cfg.ollama.url.rstrip("/")
    return cfg


# ------------------------------------------------------------------------------------------------
# Écriture
# ------------------------------------------------------------------------------------------------

CONFIG_TEMPLATE = """\
# Configuration de companix. Ce fichier reste sur la machine : il n'est jamais versionné.
# Après modification, redémarrer le service (`companix serve`).

[server]
# Le serveur n'écoute que sur la machine locale ; l'accès distant passe par le tunnel Cloudflare.
host = "127.0.0.1"
port = {port}
# "local"      : usage sur le PC seulement (http://127.0.0.1:{port}), refuse tout ce qui vient du tunnel.
# "prive"      : en plus, accès par le réseau privé Cloudflare sous le nom private_host, depuis les
#                appareils inscrits (application Cloudflare One). Aucune adresse publique.
# "cloudflare" : adresse publique ; chaque requête doit porter un jeton Cloudflare Access valide.
# Les deux accès distants sont décrits dans docs/cloudflare.md.
auth_mode = "local"
private_host = ""             # mode "prive" : ex. "companix.internal"
public_host = ""              # mode "cloudflare" : ex. "courrier.exemple.ch"
cf_team_domain = ""           # ex. "monequipe.cloudflareaccess.com"
cf_aud = ""                   # Application Audience (AUD) Tag de l'application Access
allowed_emails = {emails}     # adresses autorisées à se connecter
allowed_service_tokens = []   # Client ID de jetons de service Access (accès machine, facultatif)
max_upload_mb = 100           # 100 Mo = plafond d'envoi de l'offre gratuite de Cloudflare
max_pages = 400

[ollama]
enabled = true
url = "http://127.0.0.1:11434"
model = "qwen3.5:9b"
# Même valeur que les autres services qui partagent ce modèle : un contexte différent force
# Ollama à recharger le modèle à chaque alternance.
num_ctx = 16384
think = false
timeout_s = 300
seed = 42

[ocr]
# auto      : couche texte du PDF si elle existe, sinon transcription par le modèle de vision,
#             sinon Tesseract s'il est installé.
# vlm       : toujours le modèle de vision pour les pages sans couche texte.
# tesseract : toujours Tesseract pour les pages sans couche texte.
# none      : aucune lecture de texte (QR-factures et pages blanches seulement).
engine = "auto"
languages = "fra+deu+ita+eng"
tesseract_cmd = ""            # chemin de tesseract.exe s'il n'est pas dans le PATH

[recipient]
# Raison sociale et adresse telles qu'elles figurent sur les courriers reçus : leur présence en
# haut d'une page est le signal le plus fort d'un début de courrier.
names = {names}
address_lines = []

[segmentation]
auto_threshold = 0.7          # confiance à partir de laquelle un courrier n'est pas signalé
review_threshold = 0.4        # en dessous : courrier « à vérifier »
separator_patterns = []       # expressions régulières d'une feuille séparatrice, s'il y en a une
use_llm_arbiter = true        # le modèle tranche les transitions ambiguës

[rendering]
analysis_dpi = 200            # rendu pour le décodage des QR et l'OCR
view_dpi = 150                # images affichées dans l'interface et envoyées au modèle de vision
"""


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(f"valeur TOML non prise en charge : {value!r}")


def write_default_config(
    home: Path,
    *,
    emails: list[str] | None = None,
    recipient_names: list[str] | None = None,
    port: int = DEFAULT_PORT,
    overwrite: bool = False,
) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.toml"
    if path.exists() and not overwrite:
        return path
    text = CONFIG_TEMPLATE.format(
        port=port,
        emails=toml_value([e.strip().lower() for e in (emails or []) if e.strip()]),
        names=toml_value([n.strip() for n in (recipient_names or []) if n.strip()]),
    )
    path.write_text(text, encoding="utf-8")
    return path


def update_config_file(path: Path, section: str, values: dict[str, Any]) -> None:
    """Remplace (ou ajoute) des clés dans une section de `config.toml` en gardant les commentaires."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    header = f"[{section}]"
    start = next((i for i, line in enumerate(lines) if line.strip() == header), None)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(header)
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    for key, value in values.items():
        rendered = f"{key} = {toml_value(value)}"
        pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
        idx = next((i for i in range(start + 1, end) if pattern.match(lines[i])), None)
        if idx is not None:
            lines[idx] = rendered
        else:
            insert_at = end
            while insert_at > start + 1 and not lines[insert_at - 1].strip():
                insert_at -= 1
            lines.insert(insert_at, rendered)
            end += 1
    text = "\n".join(lines) + "\n"
    tomllib.loads(text)  # garde-fou : ne jamais écrire un fichier illisible
    path.write_text(text, encoding="utf-8")
