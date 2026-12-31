# turnsolver

Service compatible avec l'API FlareSolverr (`POST /v1`), extensible par addons.
Il tente d'abord un chemin rapide sans navigateur (`curl_cffi`, empreinte TLS de Chrome)
et ne lance Chromium (piloté par `nodriver`) que si la réponse est une page de challenge,
ou si la requête le demande (`forceBrowser`).

L'API n'a **aucune authentification** : ne l'exposez pas hors d'un réseau de confiance.

## Architecture

```
  Prowlarr / Jackett / *arr / curl
                |
                v
  +------------------- cœur ----------------------+
  | API (/v1, /health, /metrics)  registre addons |
  | sessions                      hooks           |
  | moteur : curl_cffi --challenge--> nodriver    |
  |                        (pool borné Chromium)  |
  |          forceBrowser : nodriver d'emblée     |
  +-----------------------+-----------------------+
                          |
       +------------------+------------------+
       v                  v                  v
   turnstile          dlprotect            loadix
   solveur visuel     POST /resolve        /loadix/*
   Cloudflare         liens dl-protect     login loadix.cc
                      (utilise turnstile)  (requiert turnstile)
```

## Démarrage rapide

Développement (avec [uv](https://docs.astral.sh/uv/), Python 3.12, Chrome ou Chromium installé) :

```sh
uv sync --extra browser --extra vision --extra loadix
uv run python -m turnsolver          # http://127.0.0.1:8191
uv run pytest -q
```

Production (Docker, Chromium inclus) :

```sh
docker compose up -d --build
curl http://127.0.0.1:8191/health
```

L'image intègre son `HEALTHCHECK` : inutile de définir un bloc `healthcheck` dans Compose.
`/health` renvoie aussi `max_browsers`, que les clients peuvent lire pour fixer leur concurrence.

## Documentation

[docs/USAGE.md](docs/USAGE.md) : API, endpoints des addons, variables d'environnement,
métriques, écriture d'un addon, performances et limites connues.

Aucune garantie de contournement d'une protection anti-bot.
