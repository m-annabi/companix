"""Faux serveur Ollama pour les tests : même API HTTP, réponses écrites à l'avance.

Il ne « lit » pas les images : les transcriptions et les cartes de page sont rendues dans l'ordre
des appels, ce qui suffit puisque le pipeline traite les pages une à une, dans l'ordre.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL = "qwen3.5:9b"

ANALYSES: list[tuple[str, dict[str, Any]]] = [
    (
        "2026-1042",
        {
            "type_document": "facture",
            "expediteur": "Fiduciaire Lémanique Exemple SA",
            "destinataire": "Atelier Démo SA",
            "date_document": "2026-12-02",
            "objet": "Facture n° 2026-1042, comptabilité du 3e trimestre 2026",
            "resume": "La fiduciaire facture la tenue de la comptabilité et le décompte TVA du 3e trimestre 2026. "
            "Le total de CHF 1'949.75 est payable à 30 jours au moyen du bulletin joint.",
            "points_cles": [
                "12,5 h de comptabilité et 2 h de décompte TVA",
                "Total TTC : CHF 1'949.75",
                "Paiement à 30 jours net",
            ],
            "montant_a_payer": 1949.75,
            "devise": "CHF",
            "echeance_paiement": "2027-01-01",
            "iban": "CH4431999123000889012",
            "reference_paiement": "210000000003139471430009017",
            "numero_facture": "2026-1042",
            "fiscalite": {
                "concerne_fiscalite": False,
                "impot": "",
                "periode": "",
                "autorite": "",
                "remarque": "",
            },
            "delais": [
                {
                    "type": "paiement",
                    "date": "2027-01-01",
                    "jours": 30,
                    "description": "Paiement de la facture",
                    "extrait": "Montant payable à 30 jours net",
                }
            ],
            "actions": [{"description": "Payer la facture par e-banking", "date_limite": "2027-01-01"}],
            "urgence": "normale",
            "langue": "fr",
        },
    ),
    (
        "taxation",
        {
            "type_document": "fiscal",
            "expediteur": "Administration fiscale cantonale (exemple)",
            "destinataire": "Atelier Démo SA",
            "date_document": "2026-11-30",
            "objet": "Décision de taxation, impôt sur le bénéfice et le capital 2025",
            "resume": "L'administration fiscale arrête la taxation 2025 : bénéfice imposable de CHF 86'400 et impôt de "
            "CHF 12'960. Après les acomptes, un solde de CHF 4'280 reste dû sous 30 jours. Une réclamation est "
            "possible dans les 30 jours.",
            "points_cles": [
                "Bénéfice imposable : CHF 86'400.00",
                "Solde dû : CHF 4'280.00",
                "Réclamation possible sous 30 jours",
            ],
            "montant_a_payer": 4280.0,
            "devise": "CHF",
            "echeance_paiement": None,
            "iban": None,
            "reference_paiement": None,
            "numero_facture": None,
            "fiscalite": {
                "concerne_fiscalite": True,
                "impot": "Impôt sur le bénéfice et le capital",
                "periode": "2025",
                "autorite": "Administration fiscale cantonale",
                "remarque": "Le bordereau de paiement suit par pli séparé.",
            },
            "delais": [
                {
                    "type": "paiement",
                    "date": None,
                    "jours": 30,
                    "description": "Paiement du solde d'impôt",
                    "extrait": "est exigible dans les 30 jours",
                },
                {
                    "type": "reclamation",
                    "date": None,
                    "jours": 30,
                    "description": "Réclamation écrite et motivée",
                    "extrait": "réclamation écrite et motivée dans les 30 jours dès sa notification",
                },
            ],
            "actions": [{"description": "Vérifier la taxation avec la fiduciaire", "date_limite": None}],
            "urgence": "haute",
            "langue": "fr",
        },
    ),
    (
        "88-2231",
        {
            "type_document": "rappel",
            "expediteur": "Télécom Exemple SA",
            "destinataire": "Atelier Démo SA",
            "date_document": "2026-12-01",
            "objet": "1er rappel, facture n° 88-2231 du 15.10.2026",
            "resume": "Télécom Exemple réclame CHF 89.90 pour la facture 88-2231 restée impayée. Sans paiement sous "
            "10 jours, CHF 20 de frais de rappel s'ajoutent.",
            "points_cles": ["Montant dû : CHF 89.90", "Frais de rappel de CHF 20.00 après le délai"],
            "montant_a_payer": 89.9,
            "devise": "CHF",
            "echeance_paiement": "2026-12-11",
            "iban": "CH5800791123000889012",
            "reference_paiement": "RF18539007547034",
            "numero_facture": "88-2231",
            "fiscalite": {
                "concerne_fiscalite": False,
                "impot": "",
                "periode": "",
                "autorite": "",
                "remarque": "",
            },
            "delais": [
                {
                    "type": "paiement",
                    "date": "2026-12-11",
                    "jours": 10,
                    "description": "Règlement du rappel",
                    "extrait": "Nous vous prions de le régler dans les 10 jours",
                }
            ],
            "actions": [
                {"description": "Régler le montant ou contester la facture", "date_limite": "2026-12-11"}
            ],
            "urgence": "haute",
            "langue": "fr",
        },
    ),
    (
        "Versicherung",
        {
            "type_document": "assurance",
            "expediteur": "Versicherung Beispiel AG",
            "destinataire": "Atelier Démo SA",
            "date_document": "2026-11-28",
            "objet": "Police 12.345.678, adaptation du contrat au 01.01.2027",
            "resume": "L'assureur adapte la RC d'entreprise au 1er janvier 2027 : prime annuelle de CHF 2'340 (au lieu de "
            "CHF 2'180) et franchise portée à CHF 1'000. Le contrat peut être résilié par écrit jusqu'au 31 décembre 2026.",
            "points_cles": [
                "Nouvelle prime : CHF 2'340.00 par an",
                "Franchise : CHF 1'000 par sinistre",
                "Résiliation possible jusqu'au 31.12.2026",
            ],
            "montant_a_payer": None,
            "devise": None,
            "echeance_paiement": None,
            "iban": None,
            "reference_paiement": None,
            "numero_facture": None,
            "fiscalite": {
                "concerne_fiscalite": False,
                "impot": "",
                "periode": "",
                "autorite": "",
                "remarque": "",
            },
            "delais": [
                {
                    "type": "resiliation",
                    "date": "2026-12-31",
                    "jours": None,
                    "description": "Résiliation écrite en cas de désaccord",
                    "extrait": "Die Kündigung muss bis spätestens 31. Dezember 2026 schriftlich bei uns eintreffen",
                }
            ],
            "actions": [
                {"description": "Décider d'accepter l'adaptation ou de résilier", "date_limite": "2026-12-31"}
            ],
            "urgence": "normale",
            "langue": "de",
        },
    ),
    (
        "cotisations",
        {
            "type_document": "assurance_sociale",
            "expediteur": "Caisse de compensation Exemple",
            "destinataire": "Atelier Démo SA",
            "date_document": "2026-11-27",
            "objet": "Décompte de cotisations AVS/AI/APG, 4e trimestre 2026",
            "resume": "La caisse de compensation réclame CHF 3'126.40 de cotisations pour le 4e trimestre 2026, payables "
            "jusqu'au 10 janvier 2027. Des intérêts moratoires de 5 % courent ensuite.",
            "points_cles": [
                "Masse salariale déclarée : CHF 29'500.00",
                "Cotisations : CHF 3'126.40",
                "Intérêts moratoires de 5 % après l'échéance",
            ],
            "montant_a_payer": 3126.4,
            "devise": "CHF",
            "echeance_paiement": "2027-01-10",
            "iban": "CH9300762011623852957",
            "reference_paiement": None,
            "numero_facture": None,
            "fiscalite": {
                "concerne_fiscalite": True,
                "impot": "Cotisations AVS/AI/APG et AC",
                "periode": "4e trimestre 2026",
                "autorite": "Caisse de compensation",
                "remarque": "",
            },
            "delais": [
                {
                    "type": "paiement",
                    "date": "2027-01-10",
                    "jours": None,
                    "description": "Paiement des cotisations",
                    "extrait": "payable jusqu'au 10.01.2027",
                }
            ],
            "actions": [
                {"description": "Payer les cotisations avec le numéro d'affilié", "date_limite": "2027-01-10"}
            ],
            "urgence": "normale",
            "langue": "fr",
        },
    ),
]

FALLBACK_ANALYSIS: dict[str, Any] = {
    "type_document": "autre",
    "expediteur": "",
    "destinataire": "",
    "date_document": None,
    "objet": "Courrier",
    "resume": "Courrier sans contenu reconnu par le faux modèle.",
    "points_cles": [],
    "montant_a_payer": None,
    "devise": None,
    "echeance_paiement": None,
    "iban": None,
    "reference_paiement": None,
    "numero_facture": None,
    "fiscalite": {"concerne_fiscalite": False, "impot": "", "periode": "", "autorite": "", "remarque": ""},
    "delais": [],
    "actions": [],
    "urgence": "normale",
    "langue": "fr",
}


class FakeOllama:
    """Serveur HTTP local. `transcriptions` et `cards` sont consommées dans l'ordre des appels."""

    def __init__(self, *, transcriptions: list[str] | None = None, cards: list[dict[str, Any]] | None = None):
        self.transcriptions = list(transcriptions or [])
        self.cards = list(cards or [])
        self.requests: list[dict[str, Any]] = []
        self.fail_status: int | None = None  # force une erreur HTTP sur /api/chat
        self.invalid_json_once = False  # première réponse structurée hors schéma
        self.truncate = False  # réponses coupées (done_reason = length)
        self.reject_think = False  # simule un serveur qui ne connaît pas « think »
        self.arbiter_answer = {"nouveau_courrier": False, "confiance": 0.9, "raison": "même dossier"}
        self.models = [MODEL]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:  # silence
                pass

            def _send(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/api/version":
                    self._send(200, {"version": "0.0-test"})
                elif self.path == "/api/tags":
                    self._send(200, {"models": [{"name": name} for name in outer.models]})
                elif self.path == "/api/ps":
                    self._send(200, {"models": [{"name": MODEL, "size": 100, "size_vram": 100}]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(request)
                if self.path != "/api/chat":
                    self._send(404, {"error": "not found"})
                    return
                if request.get("model") not in outer.models:
                    self._send(404, {"error": f"model '{request.get('model')}' not found"})
                    return
                if outer.fail_status:
                    self._send(outer.fail_status, {"error": "panne simulée"})
                    return
                if outer.reject_think and "think" in request:
                    self._send(400, {"error": "invalid option: think"})
                    return
                content = outer.answer(request)
                self._send(
                    200,
                    {
                        "model": request.get("model"),
                        "message": {"role": "assistant", "content": content},
                        "done": True,
                        "done_reason": "length" if outer.truncate else "stop",
                    },
                )

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    # --- réponses -------------------------------------------------------------------------------
    def answer(self, request: dict[str, Any]) -> str:
        system = request["messages"][0]["content"]
        user = request["messages"][1]["content"]
        structured = "format" in request
        if structured and self.invalid_json_once:
            self.invalid_json_once = False
            return '{"inattendu": true'
        if system.startswith("Tu es un moteur de transcription"):
            return self.transcriptions.pop(0) if self.transcriptions else ""
        if system.startswith("Tu examines une page scannée"):
            card = self.cards.pop(0) if self.cards else {
                "type_page": "autre", "debut_courrier": False, "expediteur": "", "bloc_adresse_destinataire": False,
                "numero_page": None, "total_pages": None,
            }  # fmt: skip
            return json.dumps(card, ensure_ascii=False)
        if system.startswith("On te montre deux pages"):
            return json.dumps(self.arbiter_answer, ensure_ascii=False)
        if system.startswith("Tu es l'assistant administratif"):
            for needle, analysis in ANALYSES:
                if needle in user:
                    return json.dumps(analysis, ensure_ascii=False)
            return json.dumps(FALLBACK_ANALYSIS, ensure_ascii=False)
        return "Berne"

    def calls(self, prefix: str) -> list[dict[str, Any]]:
        return [
            r for r in self.requests if r.get("messages") and r["messages"][0]["content"].startswith(prefix)
        ]

    # --- cycle de vie ---------------------------------------------------------------------------
    def start(self) -> FakeOllama:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> FakeOllama:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


def demo_cards() -> list[dict[str, Any]]:
    """Cartes de page qu'un bon modèle de vision rendrait pour le lot de démonstration (8 pages non blanches)."""

    def card(
        kind: str, start: bool, sender: str, block: bool, n: int | None = None, total: int | None = None
    ) -> dict[str, Any]:
        return {
            "type_page": kind, "debut_courrier": start, "expediteur": sender, "bloc_adresse_destinataire": block,
            "numero_page": n, "total_pages": total,
        }  # fmt: skip

    return [
        card("facture", True, "Fiduciaire Lémanique Exemple SA", True, 1, 2),
        card("bulletin_versement", False, "Fiduciaire Lémanique Exemple SA", False),
        card("lettre", True, "Administration fiscale cantonale (exemple)", True),
        card("lettre", True, "Télécom Exemple SA", True),
        card("lettre", True, "Versicherung Beispiel AG", True, 1, 3),
        card("lettre", False, "Versicherung Beispiel AG", False, 2, 3),
        card("lettre", False, "Versicherung Beispiel AG", False, 3, 3),
        card("lettre", True, "Caisse de compensation Exemple", True),
    ]
