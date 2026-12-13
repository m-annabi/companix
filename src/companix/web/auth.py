"""Contrôle d'accès.

Trois modes, choisis dans la configuration :

- `local` : usage sur le PC seulement. Le serveur n'écoute que sur 127.0.0.1 et refuse toute
  requête qui porte la trace du réseau public de Cloudflare : on ne peut pas exposer l'interface
  par erreur sans authentification.
- `prive` : comme `local`, et le serveur répond aussi sous un nom privé (`private_host`) que le
  tunnel route depuis le réseau privé Cloudflare, pour les seuls appareils inscrits dans
  l'organisation (application Cloudflare One). Ce trafic arrive tel quel, sans jeton : qui peut
  s'inscrire et qui peut joindre le nom se décide chez Cloudflare (inscription des appareils,
  application Access privée). Une requête marquée par le réseau public reste refusée : une route
  publique ajoutée par erreur n'ouvre rien.
- `cloudflare` : adresse publique. Chaque requête doit porter un jeton Cloudflare Access (en-tête
  `Cf-Access-Jwt-Assertion`) dont la signature, l'audience, l'émetteur et l'adresse e-mail sont
  vérifiés ici, à l'origine. Même si la règle Access était retirée par erreur côté Cloudflare,
  le serveur resterait fermé.

Dans tous les modes : liste blanche de l'en-tête Host (contre le « DNS rebinding »), contrôle de
l'origine des requêtes qui modifient des données (contre le CSRF) et en-têtes de sécurité.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import jwt
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from companix.config import Config

log = logging.getLogger("companix.auth")

# En-têtes ajoutés par Cloudflare à toute requête qui traverse son réseau.
CLOUDFLARE_HEADERS = ("cf-ray", "cf-connecting-ip", "cdn-loop", "cf-access-jwt-assertion", "cf-visitor")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'none'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
    "x-robots-tag": "noindex, nofollow",
}


class AccessDenied(Exception):
    pass


@dataclass(frozen=True)
class Identity:
    name: str  # adresse e-mail, identifiant de jeton de service, « réseau privé » ou « local »
    kind: str  # utilisateur | service | prive | local


JwksFetcher = Callable[[str], dict[str, Any]]


def fetch_jwks(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "companix"})
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - URL https issue de la configuration
        return json.loads(resp.read().decode("utf-8"))


class AccessVerifier:
    """Vérifie les jetons Cloudflare Access contre les clés publiques de l'équipe."""

    REFRESH_SECONDS = 6 * 3600
    MIN_REFETCH_SECONDS = 30

    def __init__(self, config: Config, fetcher: JwksFetcher = fetch_jwks):
        self.config = config
        self._fetcher = fetcher
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._lock = threading.Lock()

    def _load_keys(self) -> None:
        data = self._fetcher(self.config.cf_certs_url)
        keys: dict[str, Any] = {}
        for item in data.get("keys", []):
            try:
                keys[item["kid"]] = jwt.PyJWK(item).key
            except Exception:  # noqa: BLE001 - une clé illisible n'invalide pas les autres
                log.warning("clé Cloudflare Access ignorée (kid=%s)", item.get("kid"))
        if not keys:
            raise AccessDenied("aucune clé publique Cloudflare Access disponible")
        self._keys, self._fetched_at = keys, time.monotonic()

    def _key_for(self, kid: str) -> Any:
        with self._lock:
            age = time.monotonic() - self._fetched_at
            stale = not self._keys or age > self.REFRESH_SECONDS
            unknown = kid not in self._keys and age > self.MIN_REFETCH_SECONDS
            if stale or unknown:
                try:
                    self._load_keys()
                except AccessDenied:
                    raise
                except Exception as exc:  # noqa: BLE001 - réseau, JSON…
                    if not self._keys:
                        raise AccessDenied(f"clés Cloudflare Access injoignables ({exc})") from exc
                    log.warning("rafraîchissement des clés Cloudflare Access impossible : %s", exc)
            key = self._keys.get(kid)
        if key is None:
            raise AccessDenied("jeton signé par une clé inconnue")
        return key

    def verify(self, token: str) -> Identity:
        server = self.config.server
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AccessDenied("jeton illisible") from exc
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise AccessDenied("jeton d'un type inattendu")
        key = self._key_for(str(header["kid"]))
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=server.cf_aud,
                issuer=self.config.cf_issuer,
                leeway=60,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise AccessDenied(f"jeton refusé ({exc.__class__.__name__})") from exc

        email = str(claims.get("email") or "").strip().lower()
        if email:
            if email not in server.allowed_emails:
                raise AccessDenied(f"adresse non autorisée : {email}")
            return Identity(email, "utilisateur")
        client_id = str(claims.get("common_name") or "").strip()
        if client_id and client_id in server.allowed_service_tokens:
            return Identity(client_id, "service")
        raise AccessDenied("identité absente du jeton ou non autorisée")


def allowed_hosts(config: Config, extra: tuple[str, ...] = ()) -> set[str]:
    port = config.server.port
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", *extra}
    if config.server.auth_mode == "cloudflare" and config.server.public_host:
        hosts.add(config.server.public_host)
    if config.server.auth_mode == "prive" and config.server.private_host:
        hosts.add(private_origin(config))
    return {h.lower() for h in hosts}


def private_origin(config: Config) -> str:
    """En-tête Host d'une requête arrivée par le nom privé : le port du service en fait partie."""
    return f"{config.server.private_host}:{config.server.port}".lower()


def same_origin(headers: Headers, host: str) -> bool:
    """Protection CSRF sans jeton, par les en-têtes que les navigateurs posent eux-mêmes."""
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = headers.get("origin")
    if origin is not None:
        return urlsplit(origin).netloc.lower() == host
    return True  # ni l'un ni l'autre : ce n'est pas un navigateur


class Guard:
    """Middleware ASGI : hôte, identité, origine, en-têtes de sécurité."""

    def __init__(
        self,
        app: ASGIApp,
        config: Config,
        verifier: AccessVerifier | None = None,
        extra_hosts: tuple[str, ...] = (),
    ):
        self.app = app
        self.config = config
        self.verifier = verifier or AccessVerifier(config)
        self.hosts = allowed_hosts(config, extra_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        mode = self.config.server.auth_mode
        local = mode in ("local", "prive")
        edge_marks = [name for name in (*CLOUDFLARE_HEADERS, "x-forwarded-for") if name in headers]
        if local and edge_marks:
            log.error(
                "requête venue du réseau public de Cloudflare refusée (%s) : "
                "l'authentification Cloudflare Access n'est pas activée",
                ", ".join(edge_marks),
            )
            await self._deny(
                scope, receive, send, 403,
                f"Accès refusé : ce serveur est en mode {'privé' if mode == 'prive' else 'local'}. "
                "Pour une adresse publique, activer l'authentification Cloudflare Access "
                "(companix cloudflare activer).",
            )  # fmt: skip
            return

        host = headers.get("host", "").lower()
        if host not in self.hosts:
            await self._deny(scope, receive, send, 421, "Hôte non reconnu.")
            return

        if local:
            if mode == "prive" and host == private_origin(self.config):
                identity = Identity("réseau privé", "prive")
            else:
                identity = Identity("local", "local")
        else:
            token = headers.get("cf-access-jwt-assertion")
            if not token:
                await self._deny(scope, receive, send, 403, "Accès refusé : jeton Cloudflare Access absent.")
                return
            try:
                identity = await run_in_threadpool(self.verifier.verify, token)
            except AccessDenied as exc:
                log.warning("accès refusé : %s", exc)
                await self._deny(scope, receive, send, 403, "Accès refusé.")
                return

        if scope["method"] not in SAFE_METHODS and not same_origin(headers, host):
            await self._deny(scope, receive, send, 403, "Requête refusée : origine différente.")
            return

        scope.setdefault("state", {})["identity"] = identity

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    out.setdefault(name, value)
                # Feuille de style et script : cache du navigateur seulement. Tout le reste
                # (pages, images de courrier, PDF) n'est jamais conservé.
                static = scope["path"].startswith("/static/") and message["status"] == 200
                out["cache-control"] = "private, max-age=86400" if static else "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)

    async def _deny(self, scope: Scope, receive: Receive, send: Send, status: int, text: str) -> None:
        response = PlainTextResponse(
            text, status_code=status, headers={**SECURITY_HEADERS, "cache-control": "no-store"}
        )
        await response(scope, receive, send)
