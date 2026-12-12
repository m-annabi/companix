"""Client du serveur de modèles local (Ollama).

Tous les appels restent sur la machine (http://127.0.0.1:11434 par défaut). Les réponses
structurées sont contraintes par un schéma JSON (paramètre `format` d'Ollama) puis validées par
pydantic : une réponse hors schéma est rejetée, jamais « réparée » à la main.
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from companix.config import OllamaConfig
from companix.models import inline_schema

log = logging.getLogger("companix.llm")

T = TypeVar("T", bound=BaseModel)


class LlmError(Exception):
    """Le modèle a répondu, mais la réponse est inexploitable."""


class LlmUnavailable(LlmError):
    """Ollama est arrêté, injoignable, ou le modèle n'est pas installé."""


class OllamaClient:
    def __init__(self, config: OllamaConfig):
        self.config = config

    # --- transport ------------------------------------------------------------------------------
    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float | None = None
    ) -> Any:
        url = f"{self.config.url}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        # Jamais de proxy pour un service local : un HTTPS_PROXY d'entreprise ne doit pas voir passer le courrier.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout or self.config.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            try:
                detail = json.loads(detail).get("error", detail)
            except (json.JSONDecodeError, AttributeError):
                pass
            if exc.code == 404:
                raise LlmUnavailable(f"modèle « {self.config.model} » absent d'Ollama ({detail})") from exc
            raise LlmError(f"Ollama a répondu {exc.code} : {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise LlmUnavailable(f"Ollama injoignable sur {self.config.url} ({reason})") from exc
        except json.JSONDecodeError as exc:
            raise LlmError("réponse d'Ollama illisible") from exc

    # --- état -----------------------------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """État du serveur de modèles, pour le diagnostic et la page « État »."""
        out: dict[str, Any] = {
            "enabled": self.config.enabled,
            "url": self.config.url,
            "model": self.config.model,
            "reachable": False,
            "model_present": False,
            "version": "",
            "error": "",
        }
        if not self.config.enabled:
            out["error"] = "désactivé dans la configuration"
            return out
        try:
            out["version"] = str(self._request("GET", "/api/version", timeout=5).get("version", ""))
            out["reachable"] = True
            names = [
                m.get("name", "") for m in self._request("GET", "/api/tags", timeout=10).get("models", [])
            ]
            wanted = self.config.model
            out["model_present"] = any(
                n == wanted or n == f"{wanted}:latest" or n.split(":")[0] == wanted for n in names
            )
            if not out["model_present"]:
                out["error"] = f"modèle « {wanted} » non installé (ollama pull {wanted})"
        except LlmError as exc:
            out["error"] = str(exc)
        return out

    def available(self) -> bool:
        status = self.status()
        return bool(status["reachable"] and status["model_present"])

    # --- génération -----------------------------------------------------------------------------
    def _chat(
        self,
        system: str,
        user: str,
        *,
        images: list[bytes] | None = None,
        schema: dict[str, Any] | None = None,
        num_predict: int = 2048,
    ) -> dict[str, Any]:
        if not self.config.enabled:
            raise LlmUnavailable("modèle désactivé dans la configuration")
        message: dict[str, Any] = {"role": "user", "content": user}
        if images:
            message["images"] = [base64.b64encode(img).decode("ascii") for img in images]
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": [{"role": "system", "content": system}, message],
            "stream": False,
            "think": self.config.think,
            "options": {
                "temperature": 0,
                "seed": self.config.seed,
                "num_ctx": self.config.num_ctx,
                "num_predict": num_predict,
            },
        }
        if schema is not None:
            body["format"] = schema
        try:
            return self._request("POST", "/api/chat", body)
        except LlmUnavailable:
            raise
        except LlmError as exc:
            # Anciens serveurs ou modèles sans mode « réflexion » : on réessaie sans le paramètre.
            if "think" in str(exc).lower():
                body.pop("think", None)
                return self._request("POST", "/api/chat", body)
            raise

    def chat_text(
        self, system: str, user: str, *, images: list[bytes] | None = None, num_predict: int = 3072
    ) -> str:
        resp = self._chat(system, user, images=images, num_predict=num_predict)
        return str(resp.get("message", {}).get("content", "")).strip()

    def chat_json(
        self,
        system: str,
        user: str,
        model: type[T],
        *,
        images: list[bytes] | None = None,
        num_predict: int = 2048,
    ) -> T:
        """Réponse validée contre le modèle pydantic ; un second essai si la première est hors schéma."""
        schema = inline_schema(model)
        last_error = ""
        for attempt in (1, 2):
            resp = self._chat(system, user, images=images, schema=schema, num_predict=num_predict)
            content = str(resp.get("message", {}).get("content", "")).strip()
            if resp.get("done_reason") == "length":
                last_error = "réponse tronquée (limite de longueur atteinte)"
                num_predict = int(num_predict * 1.5)
                continue
            try:
                return model.model_validate_json(content)
            except ValidationError as exc:
                last_error = f"réponse hors schéma ({exc.error_count()} erreur(s))"
                # Jamais le contenu de la réponse dans le journal : seulement où et quoi.
                where = [
                    ".".join(str(part) for part in err["loc"]) + ":" + err["type"] for err in exc.errors()[:5]
                ]
                log.warning("réponse hors schéma (essai %s) : %s", attempt, ", ".join(where))
        raise LlmError(last_error or "réponse inexploitable")
