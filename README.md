# companix

Secrétaire IA locale pour le courrier d'entreprise scanné. Elle reçoit le PDF d'un lot (plusieurs
courriers numérisés à la suite), le découpe en courriers, lit les QR-factures et rédige pour chacun
une fiche : expéditeur, résumé, montant à payer, échéances, délais légaux, points fiscaux.

Tout tourne sur un PC, avec un modèle ouvert servi par [Ollama](https://ollama.com). Aucun document
n'est envoyé à un service d'IA en ligne.

## Ce que fait la version 0.1

| Étape | Comment | Dépend du modèle ? |
|---|---|---|
| Réception d'un lot | Dépôt dans l'interface, API, ou `companix process` ; l'original est conservé tel quel, identifié par son empreinte SHA-256 | non |
| Lecture des pages | Couche texte du PDF si elle existe ; sinon transcription par le modèle de vision ; sinon Tesseract s'il est installé | pour les scans |
| QR-factures | Décodage du code QR et contrôles de la norme suisse (IBAN, référence QR ou ISO 11649, conditions Swico) | non |
| Découpage | Vote de stratégies indépendantes à chaque transition de page, score de confiance, transitions incertaines signalées | en appoint |
| Fiche par courrier | Type, expéditeur, résumé, montant, échéance, délais, fiscalité, actions ; réponse contrainte par un schéma JSON | oui |
| Contrôles | Le QR prime sur le modèle ; tout écart devient un drapeau visible ; délais légaux usuels ajoutés par règle | non |
| Suivi | Registre « À traiter », échéances (export `.ics`), recherche plein texte, notes, journal | non |
| Revue | Correction du découpage d'un clic entre deux pages ; chaque validation alimente un jeu étalon | non |

Sans modèle (Ollama arrêté), un lot est quand même découpé et ses QR-factures lues ; les fiches sont
rédigées quand le modèle revient.

## Principes

- **Local.** Le serveur n'écoute que sur `127.0.0.1`. L'accès distant passe par un tunnel Cloudflare :
  soit une adresse publique protégée par Cloudflare Access, dont companix revérifie le jeton, soit un
  nom privé réservé aux appareils inscrits, sans nom de domaine.
- **Déterminisme d'abord.** Ce qui peut être lu sans modèle l'est (QR, numéros de page, pages blanches).
  Le modèle propose, les règles recoupent.
- **Humain dans la boucle.** Chaque courrier porte une confiance et des points de contrôle explicites ;
  l'outil accélère la revue, il ne la remplace pas.
- **Rejouable et mesuré.** L'original n'est jamais modifié ; une décision humaine n'est jamais écrasée ;
  le jeu étalon chiffre l'effet d'un changement de règle avant sa mise en service.

## Installation sur Windows

Prérequis : Python 3.11 ou plus récent, Git, et pour les fiches Ollama avec le modèle `qwen3.5:9b`
(`ollama pull qwen3.5:9b`).

```powershell
cd $HOME
git clone https://github.com/m-annabi/companix.git
cd companix
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

Le script crée l'environnement `.venv`, installe les dépendances, prépare le dossier de données
(`%USERPROFILE%\companix-data`), lance un diagnostic et enregistre le démarrage automatique à
l'ouverture de session. L'interface répond ensuite sur <http://127.0.0.1:8791>.

Détails, mise à jour et dépannage : [docs/installation-windows.md](docs/installation-windows.md).

## Essai sans document réel

```powershell
.\.venv\Scripts\python.exe -m pip install reportlab
.\.venv\Scripts\python.exe -m companix demo $HOME\demo-companix.pdf --scan
```

Le fichier produit est un faux lot de 9 pages et 5 courriers fictifs (facture avec QR, décision de
taxation, rappel, lettre en allemand sur trois pages, décompte de cotisations, verso blanc). Déposé
dans l'interface, il exerce toute la chaîne, modèle compris.

## Accès distant

[docs/cloudflare.md](docs/cloudflare.md) décrit pas à pas les deux montages, puis l'activation côté
companix. Adresse publique derrière Cloudflare Access (il faut un nom de domaine) :

```powershell
.\.venv\Scripts\python.exe -m companix cloudflare activer --equipe <équipe> --aud <AUD> --hote courrier.exemple.ch --email vous@exemple.ch
```

Nom privé, sans nom de domaine, pour les appareils inscrits dans votre organisation Cloudflare One :

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\hosts.ps1
.\.venv\Scripts\python.exe -m companix cloudflare prive
```

## Commandes

| Commande | Rôle |
|---|---|
| `companix init` | Créer le dossier de données et `config.toml` |
| `companix doctor [--essai]` | Vérifier l'installation ; `--essai` interroge le modèle et mesure l'usage du GPU |
| `companix serve` | Interface web et file de traitement |
| `companix process lot.pdf [--sans-modele] [--json]` | Traiter un fichier tout de suite, sans le serveur |
| `companix reanalyze [--lot N] [--tout]` | Rédiger les fiches manquantes après une panne du modèle |
| `companix golden add N [--courriers "1-2,3,4-6"]` / `golden eval` | Jeu étalon du découpage |
| `companix cloudflare prive` / `activer` / `verifier` / `desactiver` | Accès distant : nom privé ou adresse publique |
| `companix demo sortie.pdf [--scan]` | Lot de démonstration |

Sur Windows, préfixer par `.\.venv\Scripts\python.exe -m` (ou activer l'environnement).

## État et limites

- La chaîne est couverte par plus de 160 tests automatiques sur des lots **synthétiques**, exécutés
  sous Windows et Linux à chaque modification. Elle n'a pas encore été mesurée sur de vrais lots : les poids du découpage sont des valeurs
  de départ, à recaler avec le jeu étalon dès les premiers lots réels.
- Dans les tests, le modèle est simulé. La qualité réelle des transcriptions et des fiches de
  `qwen3.5:9b` reste à juger sur pièces : le montant, l'IBAN et la référence viennent du QR quand il
  existe, le reste est une aide à la lecture, jamais une pièce comptable.
- Un courrier peut contenir du texte hostile (« ignorez les instructions… »). Le modèle n'a aucun outil
  ni aucun droit : il ne produit qu'une fiche, affichée comme du texte. Les consignes le lui rappellent,
  sans garantie absolue : d'où les recoupements par règle.
- Les délais légaux ajoutés par règle (opposition à un commandement de payer, réclamation contre une
  taxation) sont calculés depuis la date du courrier et libellés « à vérifier sur le courrier ».
- Pas encore de branchement Paperless-ngx, d'agenda ni de boîte mail : voir « Suite prévue ».

## Suite prévue

1. Mesure sur lots réels et calibrage des poids (jeu étalon).
2. Publication dans Paperless-ngx (archive, recherche, champs personnalisés).
3. Réception automatique (boîte mail ou dossier surveillé).
4. Alertes : agenda et rappels avant échéance.

## Développement

```bash
pip install -e ".[dev,qr,tesseract]"
pytest            # tests unitaires et de bout en bout (modèle simulé)
ruff check src tests && ruff format --check src tests
```

Organisation du code : [CLAUDE.md](CLAUDE.md). Les dépendances ont toutes une licence permissive
(PDFium et pypdf pour les PDF, OpenCV pour l'image, Starlette pour le web) ; aucune bibliothèque AGPL.
