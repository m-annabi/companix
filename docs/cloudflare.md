# Accès distant par Cloudflare

companix n'écoute que sur `127.0.0.1`. Pour y accéder hors du PC, deux montages passent par le même
tunnel Cloudflare, sans ouvrir de port sur la box ni sur le pare-feu :

| | Adresse publique derrière Access | Nom privé (réseau privé Cloudflare) |
|---|---|---|
| Adresse | `https://courrier.exemple.ch` | `http://companix.internal:8791` |
| Nom de domaine | Il en faut un, géré par Cloudflare | Aucun |
| Sur l'appareil | Rien : un navigateur suffit | L'application Cloudflare One, connectée à votre organisation |
| Visible sur Internet | Le nom existe ; sans connexion, on n'obtient que la page d'Access | Rien |
| Mode de companix | `cloudflare` | `prive` |
| Marche à suivre | Étapes 1 à 4 ci-dessous | [Variante sans nom de domaine](#variante-sans-nom-de-domaine--le-nom-privé) |

Dans le premier montage, un tunnel Cloudflare publie un nom d'hôte, Cloudflare Access exige une
connexion avant de laisser passer quoi que ce soit, et companix vérifie lui-même le jeton d'accès de
chaque requête.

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

## Variante sans nom de domaine : le nom privé

Le tunnel peut aussi router un nom qui n'existe pas sur Internet. Seuls les appareils inscrits dans
votre organisation Cloudflare One, application connectée, peuvent le résoudre et le joindre.

```
appareil + Cloudflare One ──> Cloudflare (inscription, application Access) ──tunnel──> cloudflared (PC) ──> 127.0.0.1:8791
```

Dans le tableau de bord Cloudflare (menus relevés le 13 décembre 2026) :

1. **Qui peut inscrire un appareil.** *Zero Trust > Team & Resources > Devices > Management >
   Device enrollment permissions > Manage* : une règle *Allow* dont l'*Include* est *Emails* avec
   votre adresse. Sans règle, personne ne peut s'inscrire.
2. **Ce qui passe par Cloudflare.** *Devices > Device profiles > Default* :
   - *Edit profile settings > Split tunnel mode* : **Include IPs and domains**, avec la plage
     affichée dans *Device profiles > Initial resolved IP* (par défaut `172.64.128.0/20`) et
     `2606:4700:0cf1:4000::/64`. Le reste du trafic de l'appareil ne passe pas par Cloudflare.
   - *Local domain fallback* : retirer `internal`, sinon l'appareil cherche le nom sur son réseau local.
3. **Proxy.** *Zero Trust > Traffic controls > Traffic settings* : « Allow Secure Web Gateway to proxy
   traffic » activé, avec TCP et UDP.
4. **Route.** *Networking > Tunnels >* votre tunnel *> Routes > Add route > Private hostname* :
   `companix.internal`. Il faut `cloudflared` 2025.7.0 ou plus récent.
5. **Application Access.** *Zero Trust > Access controls > Applications > Create new application >
   Self-hosted and private > Add private hostname* : `companix.internal`, port `8791`, avec la règle
   de l'étape 1.

Sur le PC, dans le dossier du projet :

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\hosts.ps1      # droits d'administrateur demandés
.\.venv\Scripts\python.exe -m companix cloudflare prive
powershell -ExecutionPolicy Bypass -File .\scripts\restart.ps1
.\.venv\Scripts\python.exe -m companix cloudflare verifier
```

`hosts.ps1` ajoute `127.0.0.1 companix.internal` au fichier hosts de Windows : c'est le PC qui résout
le nom à l'arrivée du tunnel, et il doit se désigner lui-même. Un autre nom se passe aux deux
commandes (`-Nom`, `--hote`) et se déclare de la même façon aux étapes 2, 4 et 5.

Sur chaque appareil : installer l'application Cloudflare One dans sa dernière version, se connecter à
l'organisation (nom d'équipe : *Zero Trust > Settings > Team domain*) avec l'adresse de l'étape 1,
activer la connexion, puis ouvrir <http://companix.internal:8791/>.

Ce que protège chaque couche dans ce montage :

| Couche | Rôle |
|---|---|
| Inscription des appareils | Seule votre adresse peut rattacher un appareil à l'organisation |
| Application Access privée | Seule votre identité peut joindre `companix.internal:8791` |
| Écoute sur `127.0.0.1` et liste des noms acceptés | companix ne répond qu'à `127.0.0.1` et à son nom privé |
| Refus du réseau public | Une requête marquée par le réseau public de Cloudflare reçoit 403 : une route publique ajoutée par erreur n'ouvre rien |

Dans ce montage, companix ne reçoit pas de jeton à vérifier : le trafic privé lui arrive tel quel.
Qui peut entrer se décide donc entièrement dans votre compte Cloudflare, aux étapes 1 et 5.

## Ce que voit Cloudflare

Cloudflare termine la connexion HTTPS, ou relaie le trafic du nom privé : dans les deux montages, les
pages et les images de courrier que vous consultez à distance traversent son réseau en clair le temps
du relais. C'est le prix de ce montage, à mettre en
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
| Nom privé introuvable sur l'appareil | Application Cloudflare One déconnectée, `internal` encore dans *Local domain fallback*, ou plage absente de *Split tunnels* | Reprendre l'étape 2 de la variante |
| Nom privé : connexion refusée ou sans réponse | Le PC ne résout pas le nom vers lui-même, ou companix est arrêté | `companix cloudflare verifier`, `hosts.ps1`, `restart.ps1` |
| Nom privé : « Hôte non reconnu. » (421) | companix n'est pas en mode `prive`, ou `private_host` diffère du nom routé | `companix cloudflare prive --hote …` puis `restart.ps1` |
