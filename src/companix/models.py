"""Modèles de données échangés entre les étages du pipeline et avec le modèle de langue.

Les modèles destinés au modèle de langue ont des champs en français : leur schéma JSON est passé
tel quel à Ollama (`format`), qui contraint la réponse à le respecter.
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, Field

# ------------------------------------------------------------------------------------------------
# Page
# ------------------------------------------------------------------------------------------------

TypePage = Literal[
    "lettre",
    "facture",
    "bulletin_versement",
    "annexe",
    "formulaire",
    "enveloppe",
    "publicite",
    "vierge",
    "autre",
]


class CartePage(BaseModel):
    """Ce que le modèle de vision dit d'une page scannée (indices pour le découpage)."""

    type_page: TypePage = "autre"
    debut_courrier: bool = False
    expediteur: str = ""
    bloc_adresse_destinataire: bool = False
    numero_page: int | None = None
    total_pages: int | None = None


class PageFeatures(BaseModel):
    """Caractéristiques d'une page, calculées une fois et réutilisées par toutes les stratégies."""

    blank: bool = False
    ink_ratio: float = 0.0
    chars: int = 0
    words_main: int = 0  # mots hors section paiement
    qr_bill: bool = False
    qr_only: bool = False
    qr_creditor: str = ""
    marker_n: int | None = None
    marker_total: int | None = None
    continuation: bool = False
    salutation: bool = False
    closing: bool = False
    date_line: bool = False
    subject_line: bool = False
    doc_heading: bool = False
    payment_keywords: bool = False
    recipient_block: bool | None = None  # None : indéterminable (pas de texte ou destinataire non configuré)
    separator: bool = False
    card: CartePage | None = None

    @property
    def sender(self) -> str:
        if self.card and self.card.expediteur.strip():
            return self.card.expediteur.strip()
        return self.qr_creditor.strip()

    @property
    def first_page_signals(self) -> int:
        return sum((self.date_line, self.subject_line, self.salutation, self.doc_heading))


# ------------------------------------------------------------------------------------------------
# Courrier
# ------------------------------------------------------------------------------------------------

TypeDocument = Literal[
    "facture",
    "rappel",
    "poursuite",
    "fiscal",
    "assurance_sociale",
    "assurance",
    "banque",
    "contrat",
    "juridique",
    "administratif",
    "salaire",
    "publicite",
    "autre",
]

TYPE_DOCUMENT_LABELS: dict[str, str] = {
    "facture": "Facture",
    "rappel": "Rappel",
    "poursuite": "Poursuite",
    "fiscal": "Fiscalité",
    "assurance_sociale": "Assurances sociales",
    "assurance": "Assurance",
    "banque": "Banque",
    "contrat": "Contrat",
    "juridique": "Juridique",
    "administratif": "Administratif",
    "salaire": "Salaires",
    "publicite": "Publicité",
    "autre": "Autre",
}

TypeDelai = Literal["paiement", "opposition", "reclamation", "recours", "reponse", "resiliation", "autre"]

TYPE_DELAI_LABELS: dict[str, str] = {
    "paiement": "Paiement",
    "opposition": "Opposition",
    "reclamation": "Réclamation",
    "recours": "Recours",
    "reponse": "Réponse",
    "resiliation": "Résiliation",
    "autre": "Délai",
}


class Delai(BaseModel):
    type: TypeDelai = "autre"
    date: str | None = Field(default=None, description="Date limite au format AAAA-MM-JJ si elle est écrite")
    jours: int | None = Field(default=None, description="Nombre de jours si le délai est exprimé en jours")
    description: str = ""
    extrait: str = Field(default="", description="Citation courte du courrier qui justifie ce délai")


class Action(BaseModel):
    description: str = ""
    date_limite: str | None = None


class Fiscalite(BaseModel):
    concerne_fiscalite: bool = False
    impot: str = Field(default="", description="TVA, impôt sur le bénéfice, impôt à la source, AVS…")
    periode: str = ""
    autorite: str = ""
    remarque: str = ""


class AnalyseCourrier(BaseModel):
    """Réponse attendue du modèle de langue pour un courrier."""

    type_document: TypeDocument = "autre"
    expediteur: str = ""
    destinataire: str = ""
    date_document: str | None = Field(default=None, description="AAAA-MM-JJ")
    objet: str = ""
    resume: str = ""
    points_cles: list[str] = Field(default_factory=list)
    montant_a_payer: float | None = None
    devise: str | None = None
    echeance_paiement: str | None = Field(default=None, description="AAAA-MM-JJ")
    iban: str | None = None
    reference_paiement: str | None = None
    numero_facture: str | None = None
    fiscalite: Fiscalite = Field(default_factory=Fiscalite)
    delais: list[Delai] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    urgence: Literal["haute", "normale", "basse"] = "normale"
    langue: Literal["fr", "de", "it", "en", "autre"] = "fr"


class ArbitrageDecoupage(BaseModel):
    """Réponse du modèle quand deux pages consécutives ne se départagent pas par les règles."""

    nouveau_courrier: bool = False
    confiance: float = 0.5
    raison: str = ""


# ------------------------------------------------------------------------------------------------
# Schémas JSON pour Ollama
# ------------------------------------------------------------------------------------------------


def inline_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Schéma JSON sans `$ref` ni `$defs` : le convertisseur schéma → grammaire d'Ollama est plus
    fiable sur un schéma à plat. Tous les champs deviennent obligatoires pour que le modèle
    remplisse chaque rubrique (quitte à répondre null ou vide)."""
    schema = copy.deepcopy(model.model_json_schema())
    defs = schema.pop("$defs", {})

    def walk(node: Any, is_property_map: bool = False) -> Any:
        if isinstance(node, dict):
            if is_property_map:
                return {name: walk(sub) for name, sub in node.items()}
            if "$ref" in node:
                name = node["$ref"].split("/")[-1]
                merged = {**copy.deepcopy(defs[name]), **{k: v for k, v in node.items() if k != "$ref"}}
                return walk(merged)
            out = {
                k: walk(v, is_property_map=(k == "properties"))
                for k, v in node.items()
                if k not in ("title", "default", "minimum", "maximum")
            }
            if out.get("type") == "object" and "properties" in out:
                out["required"] = list(out["properties"].keys())
            return out
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)
