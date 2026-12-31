# Utilisation de turnsolver

Les exemples supposent le service sur `http://127.0.0.1:8191`.
L'API n'a **aucune authentification** : réservez-la à un réseau de confiance.

- [API `/v1`](#api-v1)
- [Endpoints des addons](#endpoints-des-addons)
- [Configuration](#configuration)
- [Santé et métriques](#santé-et-métriques)
- [Écrire un addon](#écrire-un-addon)
- [Légèreté et performances](#légèreté-et-performances)
- [Limites et points à valider sur cible réelle](#limites-et-points-à-valider-sur-cible-réelle)

## API `/v1`

Contrat compatible FlareSolverr : `POST /v1` avec un corps JSON.

| Champ | Type | Rôle |
|---|---|---|
| `cmd` | texte | `request.get`, `request.post`, `sessions.create`, `sessions.list`, `sessions.destroy` |
| `url` | texte | Obligatoire pour `request.*`, en `http` ou `https` uniquement |
| `postData` | texte | `application/x-www-form-urlencoded`, obligatoire pour `request.post`, interdit pour `request.get` |
| `session` | texte | Identifiant de session |
| `session_ttl_minutes` | entier | Durée de vie de la session |
| `maxTimeout` | entier (ms) | 60000 par défaut (et si `<= 0`), ramené entre 1000 et `TURNSOLVER_MAX_TIMEOUT_MS` |
| `cookies` | liste d'objets | Cookies à envoyer ; `name` obligatoire, `value`, `domain`, `path` facultatifs |
| `proxy` | objet | `{"url": "...", "username": "...", "password": "..."}` ; schémas `http`, `https`, `socks4`, `socks5` |
| `returnOnlyCookies` | booléen | Vide `headers` et `response` dans la solution |
| `forceBrowser` | booléen | Va directement au navigateur, sans le chemin rapide |
| `waitInSeconds` | nombre (s) | Attente du navigateur avant de lire la page, de 0 à 10 |

### request.get

```sh
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "request.get", "url": "https://example.com/", "maxTimeout": 60000}'
```

### forceBrowser et waitInSeconds

Sans écran anti-robot, le chemin rapide répond et le JavaScript de la page n'est jamais
exécuté. `forceBrowser` impose le navigateur, challenge ou non ; `waitInSeconds` laisse
ensuite aux scripts le temps de compléter la page.

```sh
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "request.get", "url": "https://example.com/", "forceBrowser": true, "waitInSeconds": 2}'
```

- L'attente suit le chargement et la résolution d'un éventuel challenge ; l'URL, le contenu
  et les cookies sont lus après elle.
- Elle est ramenée entre 0 et 10 s et comprise dans `maxTimeout` : si le délai expire
  pendant l'attente, la réponse est l'erreur `Timeout after ...` habituelle.
- Seule, elle ne force pas le navigateur : elle est sans effet quand le chemin rapide répond.
- Les deux champs valent aussi pour `request.post` et les sessions.
- Ils ne provoquent jamais d'erreur : `null` ou une valeur inexploitable vaut absent.

### request.post

```sh
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "request.post", "url": "https://example.com/search", "postData": "q=test&page=1"}'
```

### Sessions

Une session conserve cookies, user-agent, proxy et, dès qu'un challenge ou `forceBrowser`
l'impose, son propre navigateur.

```sh
# créer (session et session_ttl_minutes sont facultatifs)
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "sessions.create", "session": "ma-session", "session_ttl_minutes": 15}'

# utiliser
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "request.get", "url": "https://example.com/", "session": "ma-session"}'

# lister
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "sessions.list"}'

# détruire
curl -s http://127.0.0.1:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd": "sessions.destroy", "session": "ma-session"}'
```

- Une requête avec une session inconnue la crée.
- Sans `session_ttl_minutes`, la durée de vie est `TURNSOLVER_SESSION_TTL_MINUTES`.
- Une session plus ancienne que le `session_ttl_minutes` d'une requête est recréée.
- Le proxy d'une session est celui fourni à sa création.

### Réponses

```json
{
  "status": "ok",
  "message": "Challenge not detected!",
  "solution": {
    "url": "https://example.com/",
    "status": 200,
    "headers": {"content-type": "text/html"},
    "response": "<!doctype html>...",
    "cookies": [{"name": "a", "value": "b", "domain": "example.com", "path": "/"}],
    "userAgent": "Mozilla/5.0 ..."
  },
  "startTimestamp": 1700000000000,
  "endTimestamp": 1700000000450,
  "version": "0.2.0"
}
```

| Champ | Présence |
|---|---|
| `status` | `ok` ou `error` |
| `message` | Toujours (vide pour `sessions.list`) |
| `solution` | `request.*` réussi : `url`, `status`, `headers`, `response`, `cookies`, `userAgent` |
| `session` | `sessions.create` |
| `sessions` | `sessions.list` (liste d'identifiants) |
| `startTimestamp`, `endTimestamp` | Toujours, en millisecondes |
| `version` | Toujours |

`message` vaut `Challenge not detected!` quand le chemin rapide a suffi, et
`Challenge solved!` dès que le navigateur a été utilisé, avec ou sans challenge
(`forceBrowser`). Les erreurs répondent en HTTP
**500** (comme FlareSolverr), avec `status: "error"` et un `message` commençant par `Error:`.
`solution.status` est le code HTTP du site visé, indépendant de celui du service.

### Prowlarr, Jackett, *arr

Le contrat est celui de FlareSolverr : indiquez l'adresse de turnsolver là où l'application
attend FlareSolverr (URL du proxy FlareSolverr dans Prowlarr ou Jackett,
`FLARESOLVERR_URL` pour les outils configurés par variable d'environnement), par exemple
`http://turnsolver:8191` sur le même réseau Docker.

## Endpoints des addons

Disponibles quand l'addon correspondant est activé (tous par défaut).

### dlprotect : POST /resolve

Suit un lien `dl-protect.<tld>` (avec ou sans `www.`) dans un navigateur du pool.

```sh
curl -s http://127.0.0.1:8191/resolve -H 'Content-Type: application/json' \
  -d '{"url": "https://dl-protect.link/abc123", "disable_cache": false, "disable_remote_cache": false}'
```

```json
{"resolved_url": "https://hebergeur.example/fichier", "cached": false}
```

Depuis un cache : `{"resolved_url": "...", "cached": true, "cache_source": "local"}`
(ou `"remote"`).

En cas d'échec, la réponse reste en HTTP 200 : **testez la présence de `error`**.
`resolved_url` reprend alors le lien d'origine.

```json
{"resolved_url": "https://dl-protect.link/abc123", "cached": false, "error": "timeout"}
```

La résolution est bornée à 150 s. `disable_cache` évite la lecture et l'écriture de tous les
caches, `disable_remote_cache` celles du seul cache externe. La clé de cache retient le paramètre
`rl` de l'URL et ignore le reste de la chaîne de requête.

### dlprotect : GET /resolve/cache/stats

```sh
curl -s http://127.0.0.1:8191/resolve/cache/stats
```

```json
{"enabled": true, "entries": 0, "remote_enabled": false}
```

Le cache local est actif par défaut, sauf si son dossier n'est pas inscriptible (hors image
Docker, définissez `TURNSOLVER_DLPROTECT_CACHE_DIR`). Ses entrées expirent après 24 h et sont
purgées toutes les 30 s. Le cache externe est désactivé par défaut : il transmet les liens
résolus à un tiers (détails dans [API.md](API.md)).

### loadix : identifiants

turnsolver ne détient **aucun identifiant Loadix** : l'appelant les fournit dans le corps de
chaque requête de connexion. Ils servent le temps de l'appel, ne sont ni stockés ni
journalisés, et aucune variable d'environnement n'est lue pour eux.

L'API du service est en HTTP et sans authentification : les identifiants y circulent en
clair. Gardez-la en local ou derrière un proxy TLS.

### loadix : GET /loadix/status

```sh
curl -s http://127.0.0.1:8191/loadix/status
```

```json
{"credentials": "per-request", "methods": ["bip39", "email"], "site_url": "https://loadix.cc", "api_url": "https://api.loadix.cc"}
```

Aucun appel à Loadix n'est fait.

### loadix : POST /loadix/login

| Champ | Rôle |
|---|---|
| `mnemonic` | Phrase BIP39 (méthode `bip39`, prioritaire) |
| `email`, `password` | Méthode `email` |
| `username` | `bip39` seulement : utilisé au second essai si l'API répond `username_required` |
| `site_url` | Site Loadix (`https://loadix.cc` par défaut) |
| `api_url` | API Loadix (`https://api.loadix.cc` par défaut), qui reçoit les identifiants |
| `site_key` | Clé Turnstile de repli si elle n'est pas lue dans le code du site |

Il faut `mnemonic`, ou `email` et `password`.

```sh
# phrase BIP39
curl -s http://127.0.0.1:8191/loadix/login -H 'Content-Type: application/json' \
  -d '{"mnemonic": "mot1 mot2 ... mot12"}'

# adresse et mot de passe
curl -s http://127.0.0.1:8191/loadix/login -H 'Content-Type: application/json' \
  -d '{"email": "vous@example.com", "password": "votre-mot-de-passe"}'
```

Pour éviter de laisser le secret dans l'historique du shell, lisez le corps depuis un
fichier protégé : `-d @identifiants.json`.

```json
{
  "accessToken": "...",
  "refreshCookie": "nom=valeur",
  "method": "bip39",
  "user": {"id": "...", "username": "..."}
}
```

`user` n'est présent que si l'API le renvoie. La réponse contient des jetons de connexion :
protégez l'accès au service.

### loadix : POST /loadix/turnstile

Renvoie un jeton Turnstile pour le site Loadix. Les identifiants ne sont pas nécessaires.
Le corps est facultatif : `action`, `site_url`, `site_key` (clé de repli).

```sh
curl -s -X POST http://127.0.0.1:8191/loadix/turnstile
curl -s -X POST http://127.0.0.1:8191/loadix/turnstile \
  -H 'Content-Type: application/json' -d '{"action": "login"}'
```

```json
{"token": "0.xxxxx"}
```

### Erreurs loadix

```json
{"error": "send a mnemonic, or an email and a password, in the request body", "code": "no_credentials"}
```

HTTP 400 pour `no_credentials` et `invalid_request` (corps illisible, ou `site_url` /
`api_url` qui n'est pas une URL `http` ou `https` ; les valeurs reçues ne sont pas renvoyées),
502 sinon. Autres codes produits par le service :
`turnstile_timeout`, `invalid_challenge`, `browser_error`, `missing_dependency`,
`internal_error`, `http_<code>` ; les autres sont ceux renvoyés par l'API Loadix.

## Configuration

Tout se règle par variables d'environnement (aucun fichier `.env` n'est lu par le service).

| Variable | Défaut | Rôle |
|---|---|---|
| `TURNSOLVER_HOST` | `127.0.0.1` | Adresse d'écoute (`0.0.0.0` dans l'image Docker) |
| `TURNSOLVER_PORT` | `8191` | Port d'écoute |
| `TURNSOLVER_LOG_LEVEL` | `INFO` | Niveau des journaux (JSON, une ligne par événement) |
| `TURNSOLVER_ADDONS_ENABLED` | `*` | `*` (addons intégrés), liste `turnstile,loadix` ou liste JSON ; vide : aucun |
| `TURNSOLVER_MAX_BROWSERS` | `2` | Navigateurs simultanés au maximum (au moins 1) |
| `TURNSOLVER_HEADLESS` | `true` | Navigateur sans affichage (`false` dans l'image Docker, sous Xvfb) |
| `TURNSOLVER_PROXY_URL` | vide | Proxy par défaut, identifiants possibles (`http://user:pass@hote:port`) |
| `TURNSOLVER_BROWSER_BIN` | vide (détection par nodriver) | Chemin de Chrome/Chromium (`/usr/bin/chromium` dans l'image) |
| `TURNSOLVER_BROWSER_ARGS` | vide | Flags Chromium supplémentaires, séparés par des espaces ; avancé ; ex. `--single-process` réduit d'environ 2x le nombre de process et la RAM mais EXPÉRIMENTAL : valider la résolution Turnstile avant de l'activer en production |
| `TURNSOLVER_TURNSTILE_DOM_CLICK` | `false` | Localisation de la case Turnstile : `false` = détection visuelle OpenCV (robuste, validée live dl-protect/loadix) ; `true` = clic par coordonnées DOM avec repli vision — opt-in EXPÉRIMENTAL, à valider avant mise en production |
| `TURNSOLVER_SESSION_TTL_MINUTES` | `30` | Durée de vie d'une session sans TTL explicite |
| `TURNSOLVER_MAX_TIMEOUT_MS` | `180000` | Plafond du `maxTimeout` d'une requête |
| `TURNSOLVER_NO_SANDBOX` | `false` | Lance le navigateur avec `--no-sandbox` (automatique en root ; `true` dans l'image) |
| `TURNSOLVER_WARM_BROWSERS` | `1` | Navigateurs préchauffés, au plus `MAX_BROWSERS - 1` (`0` : préchauffage désactivé) |
| `TURNSOLVER_WARM_IDLE_SECONDS` | `300` | Fermeture des navigateurs préchauffés après ce délai sans activité (`0` : jamais) |
| `TURNSOLVER_DLPROTECT_CACHE_ENABLED` | `true` | Cache local dl-protect |
| `TURNSOLVER_DLPROTECT_CACHE_DIR` | `/data/dlprotect-cache` | Dossier du cache, un fichier JSON par lien (vide : désactivé) |
| `TURNSOLVER_DLPROTECT_CACHE_TTL_HOURS` | `24` | Durée de vie d'une entrée (`0` : illimitée) |
| `TURNSOLVER_DLPROTECT_CACHE_MAX_ENTRIES` | `0` | Nombre maximal d'entrées (`0` : illimité) |
| `TURNSOLVER_DLPROTECT_REMOTE_CACHE_ENABLED` | `false` | Cache externe (opt-in) |
| `TURNSOLVER_DLPROTECT_REMOTE_CACHE_URL` | vide | URL du serveur externe (préférer `https`) |
| `TURNSOLVER_DLPROTECT_REMOTE_CACHE_TIMEOUT_S` | `5` | Délai d'un appel au serveur externe |

Les extras Python conditionnent les fonctions : `browser` (nodriver), `vision` (OpenCV,
solveur Turnstile), `loadix` (signature BIP39). L'image Docker les installe tous.

### Image Docker

L'image lance Chromium **non-headless sous Xvfb** (écran virtuel) : Cloudflare Turnstile
refuse ses jetons à un navigateur headless. Prévoyez assez de mémoire partagée :

```sh
docker build -t turnsolver .
docker run --rm -p 127.0.0.1:8191:8191 --shm-size=512m turnsolver
```

Avec Compose, réglez `shm_size` (voir `docker-compose.yml`).

## Santé et métriques

`GET /health` :

```json
{"status": "ok", "version": "0.3.1", "addons": ["dlprotect", "turnstile", "loadix"], "max_browsers": 2}
```

`addons` liste ceux réellement chargés (un addon dont l'enregistrement échoue est désactivé
et journalisé).

`max_browsers` est la valeur configurée de `TURNSOLVER_MAX_BROWSERS`. Un client peut le lire
pour fixer sa concurrence, au lieu de la définir de son côté.

L'image Docker intègre un `HEALTHCHECK` sur `/health` : un fichier Compose n'a pas besoin d'un
bloc `healthcheck`.

`GET /metrics` (format Prometheus) :

| Métrique | Type | Labels |
|---|---|---|
| `turnsolver_requests_total` | compteur | `cmd`, `status` (`ok`/`error`), `path` (`fast`/`browser`/`none`) |
| `turnsolver_request_duration_seconds` | histogramme | `cmd` |
| `turnsolver_browsers_in_use` | jauge | aucun |
| `turnsolver_browsers_ready` | jauge | aucun |

Les compteurs et durées couvrent les commandes `/v1` seulement, pas les routes des addons.
`path` vaut `none` pour les commandes de session et les requêtes en échec. `in_use` compte les
navigateurs en service ou épinglés à une session, addons compris ; `ready` les navigateurs
préchauffés en attente.

## Écrire un addon

Un addon est un module Python exposant :

- `MANIFEST` : `AddonManifest(name, requires=[...], description="")` ;
- `register(ctx)` : appelé au démarrage avec un `AddonContext`.

`ctx` fournit `app`, `settings`, `logger` et :

| Méthode | Usage |
|---|---|
| `register_solver(solver)` | `ChallengeSolver` : attributs `name`, `priority` ; `matches(page, resp_status) -> bool` ; `async solve(page, ctx)` |
| `register_resolver(name, resolver)` | `Resolver` : `name` ; `async resolve(params, ctx) -> dict` |
| `add_route(path, endpoint, methods=[...])` | Ajoute une route HTTP (`GET` par défaut) |
| `on(event, handler, priority=0)` | S'abonne à un hook |

**Solveurs.** Ils ne sont sollicités que sur le chemin navigateur, quand une page de
challenge est détectée, par `priority` croissante (`turnstile` : 100 ; attente passive
intégrée : 1000), en boucle jusqu'à disparition du challenge ou expiration de
`maxTimeout`. L'exception d'un solveur est journalisée sans bloquer les autres.

**Résolveurs.** Le cœur n'expose pas de route générique : ajoutez la vôtre avec `add_route`.
Ils sont accessibles dans `app.state.resolvers`.

**Hooks.** Les gestionnaires sont asynchrones et reçoivent des arguments nommés ; une
exception fait échouer la requête. `ctx` y désigne le `SolveContext`.

| Événement | Arguments | Chemin |
|---|---|---|
| `pre_navigate` | `ctx, request, browser` | navigateur |
| `post_navigate` | `ctx, request, page, status` | navigateur |
| `on_challenge` | `ctx, page, status` | navigateur |
| `on_response` | `ctx, request, solution` | rapide et navigateur |

`page` offre `url`, `user_agent`, `content()`, `screenshot()`, `eval_js(script)`,
`click(x, y)`, `wait(secondes)` et `cookies()`. Une route obtient un navigateur avec
`async with ctx.app.state.pool.acquire() as browser` puis `await browser.goto(url)`.

### Exemple d'addon tiers

`mon_addon/__init__.py` :

```python
from turnsolver.core.registry import AddonContext, AddonManifest

MANIFEST = AddonManifest(name="monaddon", requires=["turnstile"], description="Exemple")


class ConsentSolver:
    name = "consent"
    priority = 50

    def matches(self, page, resp_status):
        return resp_status == 403

    async def solve(self, page, ctx):
        await page.eval_js("document.querySelector('#accept')?.click()")
        await page.wait(1.0)


def register(ctx: AddonContext) -> None:
    ctx.register_solver(ConsentSolver())

    async def log_response(*, ctx, request, solution):
        ctx.logger.info("réponse", extra={"http_status": solution.status})

    async def ping() -> dict:
        return {"pong": True}

    ctx.on("on_response", log_response)
    ctx.add_route("/monaddon/ping", ping)
```

Distribution : déclarez un point d'entrée du groupe `turnsolver.addons` dans le
`pyproject.toml` du paquet, puis installez-le dans le même environnement.

```toml
[project.entry-points."turnsolver.addons"]
monaddon = "mon_addon"
```

Le nom du point d'entrée doit être égal à `MANIFEST.name`. Un addon tiers n'est **pas**
inclus dans `*` : nommez tous ceux voulus, dépendances comprises, par exemple
`TURNSOLVER_ADDONS_ENABLED=turnstile,dlprotect,monaddon`. Une dépendance non activée ou
circulaire empêche le démarrage.

## Légèreté et performances

- **Chemin rapide** : une requête `/v1` passe d'abord par `curl_cffi`, sans navigateur,
  sauf avec `forceBrowser`.
- **Pool borné** : `TURNSOLVER_MAX_BROWSERS` limite les processus Chromium ; les requêtes
  en trop attendent un créneau, dans la limite de leur délai.
- **Navigateur jetable** : hors session, chaque usage reçoit un navigateur neuf, détruit
  ensuite.
- **Préchauffage** : `TURNSOLVER_WARM_BROWSERS` navigateurs (1 par défaut) sont lancés
  d'avance et remplacés dès qu'ils sont pris, sans jamais dépasser `MAX_BROWSERS` ni faire
  attendre une requête. Ils sont fermés après `TURNSOLVER_WARM_IDLE_SECONDS` (300 par défaut)
  sans activité navigateur, et la requête suivante attend alors un lancement. `WARM_BROWSERS=0`
  désactive le préchauffage ; `WARM_IDLE_SECONDS=0` le garde en permanence.
- **Headless** par défaut en exécution native ; l'image Docker tourne non-headless sous Xvfb.
- **Nettoyage** : toutes les 30 s, les sessions expirées sont purgées et les processus
  navigateur orphelins de turnsolver sont tués.
- **Créneau réservé** : les navigateurs épinglés aux sessions sont limités à
  `MAX_BROWSERS - 1`, pour laisser passer le trafic sans session. Au-delà :
  `too many active sessions`. Avec `MAX_BROWSERS=1`, l'unique créneau est partagé.
- **TTL** : aucune session ne vit indéfiniment. Détruisez celles devenues inutiles.

## Limites et points à valider sur cible réelle

Les tests automatisés ne prouvent pas le comportement face aux sites réels. **Aucune
garantie de contournement : le service augmente les chances, sans plus.**

- **Solveur Turnstile visuel** : les seuils OpenCV et le décalage de la case à cocher sont
  calibrés pour les widgets dl-protect et Loadix (boîte claire sur fond sombre) ; à
  confirmer sur des captures réelles.
- **Interstitiel Cloudflare** : l'iframe placée dans un shadow DOM fermé peut échapper à la
  sonde DOM ; il ne reste alors que l'attente passive.
- **dl-protect** : la résolution dépend des sélecteurs `.cf-turnstile`, `#subButton` et
  `main.content-centered div.dest-box a.dest-url`, qui peuvent changer.
- **Loadix** : le contrat de l'API (chemins, champs, codes d'erreur) est à vérifier contre
  le service réel.
- **Détection des challenges** : les marqueurs Cloudflare évoluent ; un challenge non
  reconnu serait renvoyé tel quel par le chemin rapide.
- **Certificats** : `curl_cffi` a besoin d'un bundle d'autorités de certification ; l'image
  Docker fournit `ca-certificates`.
