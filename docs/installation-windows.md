# Installation sur Windows

companix s'installe en une commande dans le dossier du projet. Il lui faut Python ; Ollama est
nécessaire pour les fiches et la lecture des scans, pas pour le découpage ni les QR-factures.

## Prérequis

| Élément | Vérification | Installation |
|---|---|---|
| Python 3.11 ou plus récent | `py -3 --version` | `winget install Python.Python.3.13` |
| Git | `git --version` | `winget install Git.Git` |
| Ollama et le modèle | `ollama list` doit montrer `qwen3.5:9b` | <https://ollama.com/download>, puis `ollama pull qwen3.5:9b` (6,6 Go) |

## Installer

Dans PowerShell :

```powershell
cd $HOME
git clone https://github.com/m-annabi/companix.git
cd companix
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

Le script pose deux questions (raison sociale figurant sur vos courriers, adresse e-mail pour l'accès
distant), puis :

1. crée l'environnement Python `.venv` dans le dossier du projet et y installe les dépendances ;
2. crée le dossier de données `%USERPROFILE%\companix-data` et son `config.toml` ;
3. lance `companix doctor` ;
4. enregistre la tâche planifiée « companix » (démarrage à l'ouverture de session) et lance le service.

Options : `-Societe "Ma Société SA"`, `-Email moi@exemple.ch`, `-DataDir D:\companix-data` (un volume
chiffré par BitLocker est préférable), `-NoTask` (pas de démarrage automatique), `-NoStart` (démarrage
automatique enregistré, service non lancé), `-Yes` (aucune question).

L'interface répond ensuite sur <http://127.0.0.1:8791>.

## Vérifier le modèle

```powershell
.\.venv\Scripts\python.exe -m companix doctor --essai
```

`--essai` fait travailler le vrai modèle une dizaine de secondes et affiche quatre lignes :

- une réponse à une question simple, avec le temps de réponse ;
- la lecture d'une image générée sur place (« FACTURE 4821 ») : elle confirme que le modèle voit ;
- une réponse structurée (JSON contraint par un schéma), comme celles qu'utilise le découpage ;
- la part du modèle chargée en mémoire GPU. Sous 100 %, une partie tourne sur le processeur : fermer
  les applications qui occupent la mémoire vidéo, ou choisir une variante plus compacte du modèle.

## Premier essai

```powershell
.\.venv\Scripts\python.exe -m pip install reportlab
.\.venv\Scripts\python.exe -m companix demo $HOME\demo-companix.pdf --scan
```

Déposer `demo-companix.pdf` dans l'interface. Attendu : 5 courriers, deux « sections paiement » lues
dans les QR (CHF 1'949.75 et CHF 89.90), une réclamation fiscale à 30 jours, une lettre en allemand
résumée en français. Le lot se supprime ensuite depuis sa page (« Supprimer ce lot »).

## Régler

Le fichier `%USERPROFILE%\companix-data\config.toml` est commenté. Les réglages utiles au départ :

- `[recipient] names` : la raison sociale telle qu'elle est imprimée sur vos courriers. Sa présence
  en haut d'une page est le meilleur indice d'un début de courrier.
- `[ollama] num_ctx` : si un autre service utilise le même modèle sur ce PC, donner ici la même taille
  de contexte que lui. Avec deux tailles différentes, Ollama recharge le modèle à chaque alternance.
- `[ocr] engine` : `auto` par défaut. `tesseract` force l'OCR classique
  (`winget install UB-Mannheim.TesseractOCR`, avec les langues français, allemand, italien).
- `[segmentation] separator_patterns` : si votre prestataire insère une feuille séparatrice entre les
  plis, une expression régulière qui la reconnaît rend le découpage certain.

Après une modification :

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\restart.ps1
```

## Mettre à jour

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\update.ps1
```

Récupère le code (`git pull`), réinstalle les dépendances et relance le service. Les données et la
configuration ne sont pas touchées.

## Arrêter, désinstaller

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\restart.ps1 -StopOnly
Unregister-ScheduledTask -TaskName companix -Confirm:$false
```

Supprimer ensuite le dossier du projet. Le dossier de données contient vos courriers : le sauvegarder
ou le supprimer en connaissance de cause.

## Dépannage

| Symptôme | Cause probable | Correction |
|---|---|---|
| « l'exécution de scripts est désactivée » | Stratégie d'exécution de PowerShell | Lancer avec `powershell -ExecutionPolicy Bypass -File …` |
| `doctor` : « Ollama injoignable » | Ollama n'est pas lancé | Ouvrir Ollama ; il démarre avec la session |
| `doctor` : « modèle non installé » | Modèle absent | `ollama pull qwen3.5:9b` |
| Fiches « analyse indisponible » | Ollama arrêté pendant le traitement | Bouton « Relancer l'analyse » du lot, ou `companix reanalyze` |
| Pages « sans texte lu » | Ni couche texte, ni modèle, ni Tesseract | Relancer Ollama puis « Relire les pages » |
| Le service ne répond pas | Arrêt ou erreur au démarrage | `%USERPROFILE%\companix-data\logs\companix.log`, puis `restart.ps1` |
| Port 8791 occupé | Autre programme | Changer `[server] port` dans `config.toml` (et l'URL du tunnel) |
