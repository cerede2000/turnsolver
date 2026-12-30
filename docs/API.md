# turnsolver — Contrat d'API

Service unifié de contournement de protections web : **compatible FlareSolverr** sur `/v1`
(pour Prowlarr/Jackett/*arr) **+ des addons** (`dlprotect`, `loadix`, `turnstile`).

- Toutes les requêtes/réponses sont en **JSON** (`Content-Type: application/json`).
- **Aucune authentification** : n'exposez l'API que sur un réseau de confiance (un
  avertissement est journalisé si l'écoute dépasse `127.0.0.1`).
- Base URL par défaut : `http://<hôte>:8191` (dans l'image Docker : `0.0.0.0:8191`).
- Le navigateur n'est lancé **que si nécessaire** : un *fast-path* HTTP (curl_cffi) tente
  d'abord la requête ; en cas de challenge, on bascule sur un navigateur réel (nodriver).

> **Déploiement** : l'image tourne en navigateur **non-headless sous Xvfb** (Cloudflare
> Turnstile refuse un navigateur headless). Lancez-la avec `--shm-size=512m` minimum
> (`1g` pour `MAX_BROWSERS=3`). Voir la section *Déploiement*.

---

## Noyau

### `POST /v1` — compatible FlareSolverr

Corps de requête (`cmd` est obligatoire) :

| Champ | Type | Déf. | Description |
|---|---|---|---|
| `cmd` | string | — | `request.get`, `request.post`, `sessions.create`, `sessions.list`, `sessions.destroy` |
| `url` | string | — | Obligatoire pour `request.*`. **http/https uniquement.** |
| `session` | string | — | Id de session (navigateur persistant) à réutiliser |
| `session_ttl_minutes` | int | `30` | Durée de vie d'une session créée à la volée |
| `maxTimeout` | int (ms) | `60000` | Plafond de résolution. Borné à `[1000, TURNSOLVER_MAX_TIMEOUT_MS]` (180000 par défaut) |
| `cookies` | array | — | Cookies à injecter (`[{"name","value","domain",...}]`) |
| `proxy` | object | — | `{"url":"http://[user:pass@]hôte:port"}` |
| `postData` | string | — | Corps pour `request.post` (obligatoire). Interdit en `request.get`. |
| `returnOnlyCookies` | bool | `false` | Ne renvoyer que les cookies (allège la réponse) |

Réponse :

```json
{
  "status": "ok",
  "message": "Challenge solved!",
  "solution": {
    "url": "https://exemple/",
    "status": 200,
    "headers": {},
    "response": "<html>…</html>",
    "cookies": [{"name":"cf_clearance","value":"…","domain":"…"}],
    "userAgent": "Mozilla/5.0 …"
  },
  "startTimestamp": 1700000000000,
  "endTimestamp": 1700000000500,
  "version": "0.1.2"
}
```

- `message` = `"Challenge not detected!"` (résolu par le fast-path, sans navigateur) ou
  `"Challenge solved!"` (passé par le navigateur).
- **Codes HTTP** (convention FlareSolverr) : **`200`** si `status:"ok"`, **`500`** si
  `status:"error"` (ses clients attendent ce 500). Le détail est dans `message`.
- Les valeurs soumises ne sont **jamais** renvoyées dans les messages d'erreur.

Commandes de session (`solution` absent ; champs `session`/`sessions` renseignés) :
- `sessions.create` → `{"status":"ok","message":"Session created successfully.","session":"<uuid>"}`
- `sessions.list` → `{"status":"ok","sessions":["<uuid>", …]}`
- `sessions.destroy` (nécessite `session`) → `{"status":"ok","message":"The session has been removed."}`

Exemples :

```bash
# GET simple (fast-path si pas de challenge)
curl -s -X POST http://HOTE:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd":"request.get","url":"https://exemple.com"}'
```

```bash
# POST
curl -s -X POST http://HOTE:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd":"request.post","url":"https://exemple.com/login","postData":"user=x&pass=y"}'
```

```bash
# Session persistante
curl -s -X POST http://HOTE:8191/v1 -H 'Content-Type: application/json' -d '{"cmd":"sessions.create"}'
curl -s -X POST http://HOTE:8191/v1 -H 'Content-Type: application/json' \
  -d '{"cmd":"request.get","url":"https://exemple.com","session":"<uuid>"}'
curl -s -X POST http://HOTE:8191/v1 -H 'Content-Type: application/json' -d '{"cmd":"sessions.destroy","session":"<uuid>"}'
```

### `GET /health`
`{"status":"ok","version":"0.1.2","addons":["turnstile","dlprotect","loadix"]}`

### `GET /metrics`
Format Prometheus : `turnsolver_requests` (counter, labels `cmd`/`status`/`path`),
`turnsolver_request_duration_seconds` (histogram), `turnsolver_browsers_in_use` (gauge).

---

## Addon `dlprotect`

### `POST /resolve`
Suit un lien **dl-protect** dans un navigateur et renvoie la destination finale.

| Champ | Type | Déf. | Description |
|---|---|---|---|
| `url` | string | — | Lien `dl-protect.*` (http/https) |
| `disable_cache` | bool | `false` | Ignorer le cache local pour cet appel |

Réponse (toujours **HTTP 200**, même en échec — lire le champ `error`) :

```json
{"resolved_url": "https://trbt.cc/xxxx.html", "cached": false}
```
```json
{"resolved_url": "<url d'entrée>", "cached": false, "error": "timeout waiting for #subButton to be enabled"}
```

- Succès : `resolved_url` = destination réelle (hors `dl-protect`), `error` absent.
- Échec : `resolved_url` = l'URL d'entrée **et** un champ `error`.

```bash
curl -s -X POST http://HOTE:8191/resolve -H 'Content-Type: application/json' \
  -d '{"url":"https://dl-protect.link/XXXX?fn=...&rl=a2"}'
```

---

## Addon `loadix`

> **Les identifiants sont fournis par l'APPELANT dans le corps de la requête**, utilisés le
> temps de l'appel, **jamais stockés ni lus dans l'environnement**.

### `GET /loadix/status`
`{"credentials":"per-request","methods":["bip39","email"],"site_url":"https://loadix.cc","api_url":"https://api.loadix.cc"}`

### `POST /loadix/login`
Fait le login complet (résout le Turnstile, signe le défi, renvoie la session).

| Champ | Type | Description |
|---|---|---|
| `mnemonic` | string | Phrase bip39 (méthode `bip39`) |
| `email` + `password` | string | Méthode `email` |
| `username` | string | Optionnel (compte bip39 multi-usernames) |
| `site_url`, `api_url`, `site_key` | string | Optionnels. `site_url`/`api_url` : **http/https uniquement** |

Donner **soit** `mnemonic`, **soit** `email`+`password`.

Succès : `{"accessToken":"…","refreshCookie":"…","method":"bip39","user":{"id":…,"username":…}}`

Erreur : `{"error":"…","code":"…"}` avec :
- `400 invalid_request` — JSON mal formé ou URL non http/https (les identifiants ne sont **jamais** réémis).
- `400 no_credentials` — ni `mnemonic`, ni `email`+`password`.
- `502 <code>` — refus de l'API Loadix (mauvais identifiants, défi invalide…) ou `browser_error`/`turnstile_timeout` (échec de résolution du Turnstile).

```bash
curl -s -X POST http://HOTE:8191/loadix/login -H 'Content-Type: application/json' \
  --data @- <<'JSON'
{"mnemonic":"mot1 mot2 … mot12"}
JSON
```

### `POST /loadix/turnstile`
Renvoie **uniquement un token Turnstile** pour loadix (sans identifiant) — l'appelant fait
ensuite le login lui-même s'il le souhaite.

| Champ | Type | Description |
|---|---|---|
| `action` | string | Optionnel (action Turnstile) |
| `site_url`, `site_key` | string | Optionnels |

Succès : `{"token":"0.…"}` — Erreur : `{"error":"…","code":"…"}`.

---

## Addon `turnstile`
Pas de route HTTP : c'est le **solveur** (détection visuelle + clic) utilisé en interne par
`dlprotect` et `loadix`, et par le fast-path/navigateur du `/v1` quand un Turnstile apparaît.

---

## Codes d'erreur (synthèse)

| Endpoint | Transport | Forme d'erreur |
|---|---|---|
| `/v1` | **HTTP 500** | `{"status":"error","message":"Error: …"}` |
| `/resolve` | HTTP 200 | `{"resolved_url":"<entrée>","error":"…"}` |
| `/loadix/*` | HTTP 400/502 | `{"error":"…","code":"…"}` |

---

## Configuration (variables d'environnement `TURNSOLVER_*`)

| Variable | Déf. (code) | Déf. (image Docker) | Rôle |
|---|---|---|---|
| `TURNSOLVER_HOST` | `127.0.0.1` | `0.0.0.0` | Interface d'écoute |
| `TURNSOLVER_PORT` | `8191` | `8191` | Port |
| `TURNSOLVER_LOG_LEVEL` | `INFO` | | Niveau de log (JSON) |
| `TURNSOLVER_ADDONS_ENABLED` | `*` | | `*`, liste `turnstile,dlprotect` ou JSON |
| `TURNSOLVER_MAX_BROWSERS` | `2` | | Navigateurs simultanés (débit ↔ RAM) |
| `TURNSOLVER_SESSION_TTL_MINUTES` | `30` | | TTL d'une session par défaut |
| `TURNSOLVER_MAX_TIMEOUT_MS` | `180000` | | Plafond de `maxTimeout` |
| `TURNSOLVER_HEADLESS` | `true` | **`false`** | Headless (l'image force `false` sous Xvfb) |
| `TURNSOLVER_NO_SANDBOX` | `false` | **`true`** | `--no-sandbox` (conteneur) |
| `TURNSOLVER_PROXY_URL` | — | | Proxy par défaut (`http://[user:pass@]hôte:port`) |
| `TURNSOLVER_BROWSER_BIN` | — | `/usr/bin/chromium` | Binaire du navigateur |

---

## Déploiement

```bash
docker run -d --name turnsolver -p 8191:8191 --shm-size=512m \
  --restart unless-stopped ghcr.io/cerede2000/turnsolver:0.1.2
```

- **`--shm-size`** est requis (Chromium non-headless) : `512m`, ou `1g` avec `MAX_BROWSERS=3`.
- Plus de parallélisme : `-e TURNSOLVER_MAX_BROWSERS=3 --shm-size=1g` (coûte de la RAM/CPU).
- Multi-session : N requêtes simultanées se partagent `MAX_BROWSERS` navigateurs ; au-delà,
  elles patientent. Le temps global ≈ celui du lot le plus lent, pas la somme.
- Compat *arr : pointer l'URL FlareSolverr sur `http://<hôte>:8191/v1`.
