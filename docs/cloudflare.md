# Accès distant par Cloudflare Tunnel et Cloudflare Access

companix n'écoute que sur `127.0.0.1`. Pour y accéder hors du PC, un tunnel Cloudflare publie un nom
d'hôte, Cloudflare Access exige une connexion avant de laisser passer quoi que ce soit, et companix
vérifie lui-même le jeton d'accès de chaque requête. Aucun port n'est ouvert sur la box ou le pare-feu.

```
navigateur ──https──> Cloudflare (Access : connexion) ──tunnel──> cloudflared (PC) ──> 127.0.0.1:8791
                                                                                     companix revérifie le jeton
```

## Ce que protège chaque couche

| Couche | Rôle | Si elle manque |
|---|---|---|
| Écoute sur `127.0.0.1` | Personne sur le réseau local n'atteint le service | companix refuse de démarrer sur une autre adresse |
| Cloudflare Access | Connexion obligatoire, limitée à vos adresses e-mail | L'étape 1 ci-dessous n'a pas été faite : voir la ligne suivante |
| Vérification du jeton par companix | Signature, application (AUD), équipe, expiration, adresse e-mail | Sans jeton valide, companix répond 403, même si Access était retiré par erreur |
| Mode `local` | Tant que l'accès distant n'est pas activé, toute requête venue du tunnel est refusée | Impossible de publier l'interface sans authentification par mégarde |

## Avant de commencer

- Un domaine dont la zone DNS est gérée par Cloudflare.
- `cloudflared` installé sur le PC, avec un tunnel. Un tunnel existant convient : il peut porter
  plusieurs noms d'hôte.
- companix installé et joignable en local (<http://127.0.0.1:8791>).

Dans la suite, `courrier.exemple.ch` est le nom d'hôte choisi.

## 1. Créer l'application Access (avant le tunnel)

Cloudflare recommande cet ordre : une route de tunnel sans application Access est ouverte à tout
Internet.

1. Tableau de bord Cloudflare : **Zero Trust > Access controls > Applications**.
2. **Create new application**, type **Self-hosted and private**.
3. **Add public hostname** : sous-domaine `courrier`, domaine `exemple.ch`.
4. Sous **Access policies**, créer une règle : action **Allow**, inclusion **Emails** = votre adresse.
   Une application Access refuse tout par défaut ; seule cette adresse passera.
5. Fournisseur d'identité : le code à usage unique envoyé par e-mail (**One-time PIN**) suffit pour
   une seule personne.
6. **Session Duration** : 24 heures est un bon compromis.
7. **Create**.

Relever ensuite deux valeurs :

- l'**Application Audience (AUD) Tag** : *Zero Trust > Access controls > Applications*, **Configure**
  sur l'application ; il figure dans l'onglet *Basic information* ou *Additional settings* selon la
  version du tableau de bord ;
- le **domaine d'équipe** (`<équipe>.cloudflareaccess.com`) : *Zero Trust > Settings*.

## 2. Ajouter la route du tunnel

Tunnel géré dans le tableau de bord :

1. **Networking > Tunnels**, choisir le tunnel du PC.
2. Sous **Routes**, **Add route**, puis **Published application**.
3. **Hostname** : sous-domaine `courrier`, domaine `exemple.ch`.
4. **Service URL** : `http://localhost:8791`.
5. **Add route**. Cloudflare crée l'enregistrement DNS correspondant.

Tunnel géré par un fichier `config.yml` sur le PC : ajouter la règle avant la règle finale, créer
l'enregistrement DNS, puis redémarrer le service `cloudflared`.

```yaml
ingress:
  - hostname: courrier.exemple.ch
    service: http://localhost:8791
  # … règles existantes …
  - service: http_status:404
```

```powershell
# PowerShell en tant qu'administrateur
cloudflared tunnel route dns <nom-du-tunnel> courrier.exemple.ch
Restart-Service cloudflared
```

Ne pas réécrire l'en-tête Host (`httpHostHeader`) : companix compare l'hôte reçu au nom public.

À ce stade, l'adresse publique demande une connexion, puis affiche « Accès refusé : ce serveur est en
mode local ». C'est le comportement voulu : companix n'accepte encore rien qui vienne du tunnel.

## 3. Activer la vérification côté companix

```powershell
cd $HOME\companix
.\.venv\Scripts\python.exe -m companix cloudflare activer `
    --equipe <équipe> --aud <AUD> --hote courrier.exemple.ch --email vous@exemple.ch
powershell -ExecutionPolicy Bypass -File .\scripts\restart.ps1
.\.venv\Scripts\python.exe -m companix cloudflare verifier
```

`activer` écrit quatre valeurs dans `config.toml` (`auth_mode = "cloudflare"`, domaine d'équipe, AUD,
nom public) et refuse d'écrire une configuration incomplète. `verifier` lit les clés publiques de
l'équipe pour confirmer que le PC peut contrôler les jetons.

À partir de là, **toute** requête doit porter un jeton valide, y compris depuis le PC : l'adresse
`http://127.0.0.1:8791` répond 403. Sur le PC aussi, utiliser l'adresse publique. Pour revenir au
mode local : `companix cloudflare desactiver`, puis `restart.ps1`.

## 4. Contrôler

| Essai | Résultat attendu |
|---|---|
| Ouvrir `https://courrier.exemple.ch` en navigation privée, depuis un téléphone en 4G | Page de connexion Cloudflare, code reçu par e-mail, puis le registre du courrier ; pied de page « Connecté : vous@exemple.ch » |
| Se connecter avec une autre adresse e-mail | Cloudflare n'envoie aucun code à une adresse non autorisée |
| `curl.exe -I https://courrier.exemple.ch` | Redirection (302) vers `<équipe>.cloudflareaccess.com` |
| `curl.exe -I http://127.0.0.1:8791` sur le PC | `403` |
| Page **État** de companix | « Cloudflare Access », votre nom d'hôte et vos adresses |

## Ce que voit Cloudflare

Cloudflare termine la connexion HTTPS : les pages et les images de courrier que vous consultez à
distance traversent son réseau en clair le temps du relais. C'est le prix de ce montage, à mettre en
regard de sa simplicité. Ce qui ne change pas : le traitement par le modèle reste sur le PC, et rien
n'est conservé dans un cache (pages, images et PDF portent `Cache-Control: no-store`).

Si ce relais est exclu pour certains documents, deux options : ne consulter ces lots que sur le PC, ou
remplacer Cloudflare par un réseau privé chiffré de bout en bout (Tailscale, WireGuard), auquel cas
companix reste en mode `local` derrière ce réseau.

## Réglages complémentaires

- **Deuxième contrôle par cloudflared** : dans les réglages de la route (*Additional application
  settings*), l'option « Protect with Access » fait aussi valider le jeton par `cloudflared`.
- **Accès par un programme** : créer un jeton de service Access, ajouter une règle *Service Auth* à
  l'application, et inscrire son Client ID dans `allowed_service_tokens`. Le programme envoie les
  en-têtes `CF-Access-Client-Id` et `CF-Access-Client-Secret`.
- **Envoi de fichiers** : l'offre gratuite de Cloudflare plafonne un envoi à 100 Mo ; companix applique
  la même limite (`max_upload_mb`). Un lot plus lourd se dépose depuis le PC avec `companix process`.

## Dépannage

| Symptôme | Cause | Correction |
|---|---|---|
| « Accès refusé : ce serveur est en mode local » | Étape 3 non faite | `companix cloudflare activer …` puis `restart.ps1` |
| « Accès refusé : jeton Cloudflare Access absent » | La requête n'est pas passée par Access (application absente pour ce nom d'hôte, ou accès direct au port) | Vérifier l'application Access de l'étape 1 |
| « Accès refusé. » après une connexion réussie | AUD ou domaine d'équipe erronés, ou adresse hors de `allowed_emails` ; le motif exact est dans `logs\companix.log` | Corriger `config.toml`, puis `restart.ps1` |
| « Hôte non reconnu. » (421) | `public_host` différent du nom publié, ou en-tête Host réécrit par le tunnel | Aligner `public_host` ; retirer `httpHostHeader` |
| Erreur 502 ou 530 de Cloudflare | companix ou `cloudflared` arrêté, PC éteint ou en veille | `restart.ps1` ; vérifier le service `cloudflared` |
| Erreur 413 au dépôt | Fichier de plus de 100 Mo | `companix process` sur le PC |
| `verifier` : « clés publiques injoignables » | Domaine d'équipe mal saisi, ou PC sans accès à Internet | Vérifier `cf_team_domain` |
