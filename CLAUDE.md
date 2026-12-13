# CLAUDE.md — companix

Secrétaire IA locale : reçoit un PDF de lot (plusieurs courriers scannés à la suite), le découpe,
lit les QR-factures suisses et rédige une fiche par courrier avec un modèle local (Ollama). Interface
web sur `127.0.0.1`, accès distant par Cloudflare Tunnel + Access. Python 3.11+, Windows d'abord.

## Règles du projet

- **Le dépôt est public, les courriers sont confidentiels.** Ne jamais y mettre un courrier réel, un
  extrait, un nom de correspondant, une configuration ou une base. `.gitignore` refuse `*.pdf`,
  `config.toml` et `*.db` : ne pas contourner. Les tests n'utilisent que le lot fictif de `demo.py`.
- **Déterminisme d'abord.** Montant, IBAN, référence et échéance viennent du QR quand il existe ; le
  modèle est recoupé, jamais cru sur parole. Un écart devient un drapeau (`analysis.FLAG_LABELS`),
  pas une correction silencieuse.
- **Humain dans la boucle.** Toute décision automatique porte une confiance et une raison. Une borne
  posée par un humain (`transitions.source = 'humain'`) n'est jamais écrasée.
- **L'original n'est jamais modifié** ; tout le dérivé se régénère.
- **Sécurité à l'origine.** Le serveur n'écoute que sur une adresse locale ; en mode `cloudflare`
  chaque requête doit porter un jeton Access valide ; en mode `prive` (nom privé, réseau privé
  Cloudflare, sans jeton) il ne répond que sous ce nom et refuse tout ce que marque le réseau public
  (`web/auth.py`). Pas de script ni de style en ligne dans les gabarits (CSP stricte, testée).
- Interface, messages et documentation en français ; identifiants de code en anglais ; champs
  échangés avec le modèle en français (`models.py`).
- Pas de dépendance AGPL (donc pas PyMuPDF).

## Commandes

```bash
pip install -e ".[dev,qr,tesseract]"
pytest                                   # tout, modèle simulé (tests/fake_ollama.py)
pytest tests/test_pipeline.py -k scan    # un sous-ensemble
ruff check src tests && ruff format src tests
companix demo /tmp/lot.pdf --scan && companix process /tmp/lot.pdf --sans-modele
```

Les scripts PowerShell (`scripts/*.ps1`) sont en UTF-8 avec BOM (Windows PowerShell 5.1) ; ils sont
exécutés par l'intégration continue sous Windows.

## Organisation

| Module | Rôle |
|---|---|
| `config.py` | `config.toml` + variables `COMPANIX_*` ; contrôles qui bloquent un démarrage dangereux |
| `pdfio.py`, `imaging.py` | Rendu (PDFium), couche texte, découpage (pypdf), page blanche |
| `qr.py`, `qrbill.py` | Décodage des QR (zxing-cpp puis OpenCV) ; norme QR-facture et Swico |
| `textfeat.py` | Indices textuels FR/DE/IT/EN (numéro de page, formule d'appel, bloc adresse…) |
| `ocr.py`, `llm.py`, `prompts.py` | Chaîne de lecture du texte, client Ollama, consignes versionnées |
| `segmentation.py` | Stratégies votantes, résolveur, confiance ; `score_against` pour le jeu étalon |
| `analysis.py` | Appel au modèle, recoupement QR, délais légaux, urgence, drapeaux |
| `pipeline.py`, `worker.py`, `db.py` | Étages rejouables, file de travaux en base, SQLite (WAL, FTS5) |
| `golden.py` | Jeu étalon du découpage |
| `web/` | Starlette : `auth.py` (garde), `app.py` (pages, API), gabarits Jinja, CSS et JS sans dépendance |
| `cli.py` | `init`, `doctor`, `serve`, `process`, `reanalyze`, `golden`, `cloudflare`, `demo` |

Parcours d'un lot : `ingest` → travail `traiter_lot` (`analyze_pages` → `segment_batch` →
`_write_letters`) → un travail `analyser_courrier` par courrier (`analyze_letter`).

## Points d'attention

- Ajouter un indice de découpage = une fonction dans `segmentation.STRATEGIES` + un test ; mesurer
  avec `companix golden eval` avant et après.
- Changer une consigne = incrémenter `prompts.PROMPT_VERSION`.
- Les dates « aujourd'hui » passent par `Pipeline.clock` (remplacé dans les tests).
- PDFium n'est pas réentrant : tout rendu passe par `pdfio.PdfSource` (verrou global) ; seul le fil
  de travail rend des pages, les requêtes web ne servent que des fichiers déjà produits.
- Schéma de base : `db.SCHEMA` (version 1). Une évolution demande une migration explicite.
