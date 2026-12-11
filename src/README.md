# ToneAtlas: source code

ToneAtlas is a web app to find songs (data from **MusicBrainz**) and save the **guitar tone** of each one: a chain of pedals plus an amp, with the position of every knob (0-10). It includes a **local AI assistant** (Ollama) that suggests the settings, and **JWT login** so every user manages their own presets.

## Architecture

```
Browser (JavaScript SPA)
        │  http://localhost:8080
        ▼
┌──────────────────────────┐
│ gateway  (Node.js)       │  serves the web app, /docs (OpenAPI), JWT and /api/* routing
└──┬────────────┬──────────┴───────────┐
   ▼            ▼                      ▼
catalog       presets               assistant
(Python,      (Node.js,             (Python, FastAPI)
 FastAPI)      Express)              │        │
   │   │         │                   ▼        ▼
   │   ▼         ▼                 Ollama   presets (examples)
   │ MusicBrainz MongoDB           (local LLM)
   ▼
PostgreSQL
```

| Service | Language | What it does | Database | Port |
|---|---|---|---|---|
| `gateway` | Node.js + Express | Serves the web app, issues and checks JWTs, routes `/api/*` and publishes the `/docs` documentation | — | **8080** |
| `catalog-service` | Python + FastAPI | Songs: search, import from MusicBrainz and delete | PostgreSQL | 8000 |
| `presets-service` | Node.js + Express | Users (bcrypt passwords), gear (amps and pedals) and presets | MongoDB | 3000 |
| `assistant-service` | Python + FastAPI | Suggests settings with a local LLM and RAG (tone notes + saved presets) | — | 8001 |
| `postgres`, `mongo`, `ollama` | — | Databases and AI model server | — | internal |

---

## 1. Required software

- **Docker Desktop** (includes Docker Compose v2). This is the only requirement.
- Internet connection the first time (images, AI model download and MusicBrainz searches).
- About **6 GB of free disk** and **8 GB of RAM** recommended (the `qwen2.5:3b` model takes about 2 GB).
- Optional, only to run without Docker (section 8): Python 3.12+, Node.js 20+, MongoDB and Ollama.

## 2. Services that are started

`docker compose` starts **8 containers**: `postgres`, `mongo`, `ollama`, `ollama-pull` (downloads the model the first time and exits), `catalog`, `presets`, `assistant` and `gateway`. Data is stored in volumes (`postgres-data`, `mongo-data`, `ollama-data`), so it is kept when the containers stop.

## 3. Dependencies

With Docker **nothing has to be installed by hand**: every `Dockerfile` installs its own dependencies when the image is built.

- Python services: `pip install -r requirements.txt` (FastAPI, Uvicorn, SQLAlchemy, psycopg2, httpx, Pydantic).
- Node.js services: `npm ci` from `package.json` and `package-lock.json` (Express, MongoDB driver, bcryptjs, jsonwebtoken, http-proxy-middleware, swagger-ui-express).

## 4. Starting the backend services

From this folder (`src`):

```bash
docker compose up --build -d
```

- The first run takes a few minutes: it builds the images and downloads the AI model. You can follow the download with `docker compose logs -f ollama-pull`.
- Check the status: `docker compose ps`
- Stop: `docker compose down`
- Stop and **delete all data**: `docker compose down -v`

After that, `docker compose up -d` is enough (add `--build` if the code changed).

## 5. Accessing the web client

Open **http://localhost:8080**.

1. Click **Log in** → **No account? Sign up** and create a user (username of at least 3 characters, password of at least 6).
2. Click **Load sample data** to load sample songs and the gear (4 amps and 8 pedals).
3. Search for a song, or import a new one from MusicBrainz (first search, then choose which results to import).
4. In a song: choose an amp and pedals, turn the knobs and save the preset. **✨ Suggest settings** asks the AI assistant for the values (the first request can take a while as the model loads).

Without logging in you can search songs and see presets. Saving, editing, deleting, importing and using the AI require a session, and each user can only edit or delete their own presets.

## 6. Accessing and testing the APIs

| URL | What it is |
|---|---|
| **http://localhost:8080/docs** | Swagger UI for **the whole public API** (`/api/*`). Running `POST /auth/login` or `/auth/register` authorizes the page automatically with the JWT, so protected routes (padlock) can be tested too. |
| http://localhost:8080/openapi.json | OpenAPI 3 specification of the public API |
| http://localhost:8000/docs | Swagger UI of the catalog service (FastAPI) |
| http://localhost:8001/docs | Swagger UI of the assistant service (FastAPI) |
| http://localhost:8080/api/health | Status of every service |

Examples with `curl` (on Windows use Git Bash, or `curl.exe` in PowerShell):

```bash
# Create a user and get a token
curl -X POST http://localhost:8080/api/auth/register -H "Content-Type: application/json" -d '{"username":"demo","password":"demo123"}'

# Public routes
curl "http://localhost:8080/api/songs?q=floyd"
curl "http://localhost:8080/api/amps?type=pedal"
curl "http://localhost:8080/api/songs/musicbrainz?title=Comfortably%20Numb&artist=Pink%20Floyd&limit=5"

# Protected routes: add the token
TOKEN=paste_the_token_here
curl -X POST http://localhost:8080/api/seed -H "Authorization: Bearer $TOKEN"
curl "http://localhost:8080/api/presets?mine=true" -H "Authorization: Bearer $TOKEN"
```

Without a token, protected routes return `401`; trying to edit another user's preset returns `403`.

## 7. Environment variables and external services

Everything works **with no configuration**: if there is no `.env` file, development defaults are used. To change them, copy `.env.example` to `.env` in this folder.

| Variable | Default | Purpose |
|---|---|---|
| `LLM_MODEL` | `qwen2.5:3b` | Ollama model used by the assistant. `qwen2.5:7b` gives better answers but needs more RAM and about 4.7 GB. |
| `JWT_SECRET` | `dev-jwt-secret-change-me` | Key the gateway uses to sign JWTs (valid for 8 hours) |
| `INTERNAL_TOKEN` | `dev-internal-token` | Shared secret between gateway and presets: the service only trusts the user identity if the request comes from the gateway |

The URLs between services (`DATABASE_URL`, `MONGO_URL`, `CATALOG_URL`, `PRESETS_URL`, `ASSISTANT_URL`, `OLLAMA_URL`) are already set in `docker-compose.yml`.

External services:
- **MusicBrainz** (https://musicbrainz.org/ws/2): free public API, no key needed. Its limit of 1 request per second is respected.
- **Ollama**: runs locally inside Docker. Free, no key or account needed.

## 8. (Optional) Running without Docker

With MongoDB listening on `localhost:27017` and Ollama installed (`ollama pull qwen2.5:3b`), in four terminals:

```bash
# catalog (without DATABASE_URL it uses a local SQLite file)
cd catalog-service && python -m venv .venv && .venv/Scripts/activate && pip install -r requirements.txt && uvicorn app.main:app --port 8000
# presets
cd presets-service && npm install && npm start
# assistant
cd assistant-service && python -m venv .venv && .venv/Scripts/activate && pip install -r requirements.txt && uvicorn app.main:app --port 8001
# gateway
cd gateway && npm install && npm start
```

(On Linux or macOS, activate the environment with `source .venv/bin/activate`.) The defaults already point to `localhost` on these ports.

## 9. Cloud deployment strategy

The project runs locally with Docker Compose. It is not deployed to the cloud, but it is ready for it because every service is a container configured through environment variables:

1. **Images**: build them in CI (GitHub Actions) and push them to a registry (GitHub Container Registry or Docker Hub).
2. **Managed databases**: PostgreSQL as a managed service (AWS RDS, Azure Database, Supabase) and MongoDB Atlas, with backups and high availability. Only `DATABASE_URL` and `MONGO_URL` change.
3. **Services**: run the containers on a container platform (Google Cloud Run, AWS ECS/Fargate, Azure Container Apps, Railway or Kubernetes). **Only the gateway is public**, behind HTTPS; catalog, presets and assistant stay on a private network.
4. **Secrets**: `JWT_SECRET` and `INTERNAL_TOKEN` come from the platform's secret manager, never from the repository.
5. **AI**: Ollama on an instance with a GPU, or a managed LLM API. Only `ask_model` in the assistant would change.
6. **Scaling**: the gateway and the services are stateless (JWT), so several replicas can run behind a load balancer. The `/health` endpoints work as liveness and readiness probes.

## Structure

```
src/
├── docker-compose.yml
├── .env.example
├── gateway/            Node.js: server.js, openapi.json, public/ (index.html, app.js, style.css)
├── catalog-service/    Python: app/main.py, requirements.txt
├── presets-service/    Node.js: src/index.js
└── assistant-service/  Python: app/main.py, app/knowledge.json
```

## Troubleshooting

- **"docker is not recognized"**: Docker Desktop is not installed or not running.
- **The assistant answers 503**: the model is still downloading (`docker compose logs -f ollama-pull`).
- **The web app does not change after updating the code**: run `docker compose up --build -d` and reload with `Ctrl + F5`.
- **A port is already in use** (8080, 8000, 8001 or 3000): close the program using it or change the left-hand port in `docker-compose.yml`.
