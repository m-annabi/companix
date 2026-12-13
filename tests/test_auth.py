"""Contrôle d'accès : jetons Cloudflare Access, mode local, hôte, origine, en-têtes."""

from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from companix.web.app import create_app
from companix.web.auth import AccessDenied, AccessVerifier

TEAM = "equipe-test.cloudflareaccess.com"
AUD = "a" * 64
HOST = "courrier.exemple.ch"
EMAIL = "moi@example.ch"


class KeyRing:
    """Une « équipe Cloudflare » de test : des clés RSA et le JWKS correspondant."""

    def __init__(self):
        self.keys: dict[str, rsa.RSAPrivateKey] = {}
        self.fetches = 0
        self.add("cle-1")

    def add(self, kid: str) -> None:
        self.keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def jwks(self, url: str) -> dict:
        assert url == f"https://{TEAM}/cdn-cgi/access/certs"
        self.fetches += 1
        out = []
        for kid, key in self.keys.items():
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
            out.append({**jwk, "kid": kid, "alg": "RS256", "use": "sig"})
        return {"keys": out}

    def token(self, kid: str = "cle-1", **claims) -> str:
        now = int(time.time())
        payload = {
            "aud": [AUD],
            "iss": f"https://{TEAM}",
            "iat": now,
            "nbf": now,
            "exp": now + 600,
            "email": EMAIL,
            "type": "app",
        }
        payload.update(claims)
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, self.keys[kid], algorithm="RS256", headers={"kid": kid})


@pytest.fixture(scope="module")
def ring() -> KeyRing:
    return KeyRing()


@pytest.fixture
def cf_config(config):
    config.server.auth_mode = "cloudflare"
    config.server.cf_team_domain = TEAM
    config.server.cf_aud = AUD
    config.server.public_host = HOST
    config.server.allowed_emails = [EMAIL]
    config.server.allowed_service_tokens = ["robot.access"]
    assert config.problems() == []
    return config


@pytest.fixture
def verifier(cf_config, ring) -> AccessVerifier:
    return AccessVerifier(cf_config, ring.jwks)


# --- jeton ------------------------------------------------------------------------------------------


def test_valid_user_token(verifier, ring):
    identity = verifier.verify(ring.token())
    assert (identity.name, identity.kind) == (EMAIL, "utilisateur")


def test_email_is_compared_without_case(verifier, ring):
    assert verifier.verify(ring.token(email="Moi@Example.CH")).name == EMAIL


def test_service_token(verifier, ring):
    identity = verifier.verify(ring.token(email=None, common_name="robot.access"))
    assert (identity.name, identity.kind) == ("robot.access", "service")
    with pytest.raises(AccessDenied):
        verifier.verify(ring.token(email=None, common_name="inconnu.access"))


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": ["b" * 64]},  # jeton d'une autre application Access
        {"iss": "https://autre-equipe.cloudflareaccess.com"},
        {"exp": int(time.time()) - 3600},
        {"nbf": int(time.time()) + 3600},
        {"email": "intrus@example.com"},
        {"email": None},
        {"aud": None},
    ],
)
def test_rejected_claims(verifier, ring, claims):
    with pytest.raises(AccessDenied):
        verifier.verify(ring.token(**claims))


def test_token_signed_by_someone_else(verifier, ring):
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    forged = jwt.encode(
        {"aud": [AUD], "iss": f"https://{TEAM}", "iat": now, "exp": now + 600, "email": EMAIL},
        stranger,
        algorithm="RS256",
        headers={"kid": "cle-1"},
    )
    with pytest.raises(AccessDenied):
        verifier.verify(forged)


def test_symmetric_and_unsigned_tokens_are_refused(verifier):
    now = int(time.time())
    payload = {"aud": [AUD], "iss": f"https://{TEAM}", "iat": now, "exp": now + 600, "email": EMAIL}
    with pytest.raises(AccessDenied):
        verifier.verify(
            jwt.encode(
                payload,
                "secret-partage-de-plus-de-32-octets-de-long",
                algorithm="HS256",
                headers={"kid": "cle-1"},
            )
        )
    with pytest.raises(AccessDenied):
        verifier.verify(jwt.encode(payload, None, algorithm="none", headers={"kid": "cle-1"}))
    with pytest.raises(AccessDenied):
        verifier.verify("pas-un-jeton")


def test_key_rotation_and_refetch_limit(cf_config):
    ring = KeyRing()
    verifier = AccessVerifier(cf_config, ring.jwks)
    verifier.verify(ring.token())
    assert ring.fetches == 1
    verifier.verify(ring.token())
    assert ring.fetches == 1  # clés gardées en mémoire

    ring.add("cle-2")
    with pytest.raises(
        AccessDenied
    ):  # clé inconnue, mais on vient de lire les clés : pas de nouvelle lecture
        verifier.verify(ring.token("cle-2"))
    assert ring.fetches == 1
    verifier._fetched_at -= 60  # une minute plus tard
    assert verifier.verify(ring.token("cle-2")).name == EMAIL
    assert ring.fetches == 2


def test_unreachable_keys_fail_closed(cf_config, ring):
    def down(url):
        raise OSError("réseau coupé")

    with pytest.raises(AccessDenied, match="injoignables"):
        AccessVerifier(cf_config, down).verify(ring.token())


# --- middleware -------------------------------------------------------------------------------------


@pytest.fixture
def cf_client(cf_config, verifier):
    app = create_app(cf_config, verifier=verifier, start_worker=False)
    with TestClient(app, base_url=f"https://{HOST}") as client:
        yield client


def test_cloudflare_mode_requires_a_valid_token(cf_client, ring):
    assert cf_client.get("/").status_code == 403
    assert cf_client.get("/api/v1/etat").status_code == 403
    assert cf_client.get("/static/app.css").status_code == 403  # rien n'est servi sans jeton
    assert cf_client.get("/", headers={"cf-access-jwt-assertion": "faux"}).status_code == 403
    assert (
        cf_client.get(
            "/", headers={"cf-access-jwt-assertion": ring.token(email="intrus@example.com")}
        ).status_code
        == 403
    )

    ok = cf_client.get("/", headers={"cf-access-jwt-assertion": ring.token()})
    assert ok.status_code == 200 and f"Connecté : {EMAIL}" in ok.text


def test_cookie_alone_is_not_enough(cf_client, ring):
    cf_client.cookies.set("CF_Authorization", ring.token())
    assert cf_client.get("/").status_code == 403


def test_unknown_host_is_refused(cf_config, verifier, ring):
    app = create_app(cf_config, verifier=verifier, start_worker=False)
    with TestClient(app, base_url="https://attaquant.example") as client:
        assert client.get("/", headers={"cf-access-jwt-assertion": ring.token()}).status_code == 421


def test_security_headers(cf_client, ring):
    response = cf_client.get("/", headers={"cf-access-jwt-assertion": ring.token()})
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    denied = cf_client.get("/")
    assert denied.headers["cache-control"] == "no-store" and "content-security-policy" in denied.headers


def test_cross_site_posts_are_refused(cf_client, ring):
    headers = {"cf-access-jwt-assertion": ring.token()}
    cross = cf_client.post("/lots/1/retraiter", headers={**headers, "origin": "https://attaquant.example"})
    assert cross.status_code == 403 and "origine" in cross.text
    fetch_cross = cf_client.post(
        "/lots/1/retraiter", headers={**headers, "sec-fetch-site": "cross-site", "origin": f"https://{HOST}"}
    )
    assert fetch_cross.status_code == 403
    same = cf_client.post(
        "/lots/1/retraiter", headers={**headers, "origin": f"https://{HOST}", "sec-fetch-site": "same-origin"}
    )
    assert same.status_code == 404  # passé le contrôle d'origine : le lot 1 n'existe pas
    assert cf_client.post("/lots/1/retraiter", headers=headers).status_code == 404  # client non navigateur


def test_local_mode_refuses_anything_coming_through_a_tunnel(config):
    app = create_app(config, start_worker=False)
    port = config.server.port
    with TestClient(app, base_url=f"http://127.0.0.1:{port}") as client:
        assert client.get("/").status_code == 200
        for header in (
            "cf-ray",
            "cf-connecting-ip",
            "cdn-loop",
            "x-forwarded-for",
            "cf-access-jwt-assertion",
        ):
            response = client.get("/", headers={header: "x"})
            assert response.status_code == 403, header
            assert "mode local" in response.text
    # Cas réel : la route du tunnel existe déjà, companix n'est pas encore passé en mode cloudflare.
    with TestClient(app, base_url="https://courrier.exemple.ch") as client:
        through_tunnel = client.get(
            "/", headers={"cf-ray": "8f1c2d3e4f5a6b7c-ZRH", "cf-connecting-ip": "203.0.113.7"}
        )
        assert through_tunnel.status_code == 403 and "companix cloudflare activer" in through_tunnel.text
    with TestClient(app, base_url=f"http://127.0.0.1:{port + 1}") as client:
        assert (
            client.get("/").status_code == 421
        )  # mauvais port : autre service, ou attaque par résolution DNS
    with TestClient(app, base_url="http://rebinding.example") as client:
        assert client.get("/").status_code == 421


def test_server_refuses_to_start_with_an_unsafe_configuration(config):
    config.server.auth_mode = "cloudflare"
    with pytest.raises(ValueError, match="cf_team_domain"):
        create_app(config, start_worker=False)
    config.server.auth_mode = "local"
    config.server.host = "0.0.0.0"
    with pytest.raises(ValueError, match="127.0.0.1"):
        create_app(config, start_worker=False)


# --- mode privé -------------------------------------------------------------------------------------

PRIVATE = "companix.internal"


@pytest.fixture
def private_app(config):
    config.server.auth_mode = "prive"
    config.server.private_host = PRIVATE
    assert config.problems() == []
    return create_app(config, start_worker=False)


def test_private_mode_answers_under_the_private_name_and_locally(private_app, config):
    port = config.server.port
    with TestClient(private_app, base_url=f"http://{PRIVATE}:{port}") as client:
        page = client.get("/")
        assert page.status_code == 200 and "Connecté : réseau privé" in page.text
        assert client.get("/api/v1/etat").json()["private_host"] == PRIVATE
        assert "réseau privé Cloudflare" in client.get("/etat").text
    with TestClient(private_app, base_url=f"http://127.0.0.1:{port}") as client:
        page = client.get("/")  # le PC lui-même garde son accès direct
        assert page.status_code == 200 and "Accès local, sans connexion" in page.text


def test_private_mode_refuses_other_names_ports_and_origins(private_app, config):
    port = config.server.port
    for other in (f"http://{PRIVATE}", f"http://{PRIVATE}:{port + 1}", f"http://autre.internal:{port}"):
        with TestClient(private_app, base_url=other) as client:
            assert client.get("/").status_code == 421, other
    with TestClient(private_app, base_url=f"http://{PRIVATE}:{port}") as client:
        cross = client.post("/lots/1/retraiter", headers={"origin": "https://attaquant.example"})
        assert cross.status_code == 403
        same = client.post("/lots/1/retraiter", headers={"origin": f"http://{PRIVATE}:{port}"})
        assert same.status_code == 404  # passé le contrôle d'origine : le lot 1 n'existe pas


def test_private_mode_still_refuses_the_public_network(private_app, config):
    """Une route publique ajoutée par erreur au tunnel n'ouvre rien : ses requêtes sont marquées."""
    with TestClient(private_app, base_url=f"http://{PRIVATE}:{config.server.port}") as client:
        for header in (
            "cf-ray",
            "cf-connecting-ip",
            "cdn-loop",
            "x-forwarded-for",
            "cf-access-jwt-assertion",
        ):
            response = client.get("/", headers={header: "x"})
            assert response.status_code == 403 and "mode privé" in response.text, header


def test_private_name_is_not_accepted_in_the_other_modes(config):
    config.server.private_host = PRIVATE  # renseigné, mais le mode reste « local »
    app = create_app(config, start_worker=False)
    with TestClient(app, base_url=f"http://{PRIVATE}:{config.server.port}") as client:
        assert client.get("/").status_code == 421
