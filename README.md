<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="apps/web/public/images/brand/lakegen-mark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="apps/web/public/images/brand/lakegen-mark-light.svg">
    <img src="apps/web/public/images/brand/lakegen-mark-light.svg" alt="LakeGen logo" width="140" />
  </picture>
</p>

<h1 align="center">LakeGen</h1>

<h3 align="center">Ask. Understand. Operate.</h3>

<p align="center">
  The AI agent for your Apache Iceberg™ lakehouse.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.13+" />
  <img src="https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-2F855A?style=flat-square" alt="MIT License" /></a>
</p>

<p align="center">
  <a href="#-quick-start"><strong>Quick Start</strong></a> ·
  <a href="#-contributing">Contributing</a>
</p>

<p align="center">
  <video
    src="assets/videos/lakegen-demo.mp4"
    width="820"
    controls
    autoplay
    loop
    muted
    playsinline
  >
    <a href="assets/videos/lakegen-demo.mp4">Watch the LakeGen demo</a>
  </video>
</p>

Debugging an Iceberg table usually means six tabs of metadata queries.
LakeGen replaces that with one conversation: it investigates, explains what
it found, and suggests what to do next.

<p align="center">
  <strong>AWS Glue</strong> &nbsp;·&nbsp;
  <strong>Apache Iceberg™ REST</strong> &nbsp;·&nbsp;
  <strong>SQL-backed catalogs</strong>
</p>

> ⭐ If LakeGen saves you time, a star helps other data engineers find it.

---

## The problem

Your lakehouse knows exactly why it's slow. It just can't tell you.

Iceberg tables get slow. Costs creep up. Nobody knows why. The evidence is
all there, buried in snapshots, manifests, and partition stats. Finding it
takes a dozen metadata queries and a lot of guessing, and the one person who
knows how is always busy.

LakeGen turns that investigation into a conversation. 👇

## ⚡ Quick Start

Run the complete stack in about 2 minutes.

**Prerequisites:**
 - [Docker](https://docs.docker.com/get-docker/) 
 - OpenAI-compatible API key.

**1. Clone the repository**
```md
git clone https://github.com/LimitlessAgents/lakegen.git
```

**2. Configure inference**

```bash
cp .env.example .env
```

Set the following values in .env

```dotenv
OPENAI_API_KEY=your-api-key
OPENAI_MODEL=gpt-4o-mini
OPENAI_BASE_URL=https://your-openai-compatible-endpoint/v1
```

| Variable | Required | Description |
|---|---|---|
| `OPENAI_API_KEY` | Yes | API key used for inference. |
| `OPENAI_BASE_URL` | No | Custom OpenAI-compatible endpoint (OpenRouter, a proxy, or a self-hosted model server). |
| `OPENAI_MODEL` | No | Default model. Defaults to `gpt-4o-mini`. |

Login uses one shared account. Docker Compose supplies local defaults
(`admin` / `password`). Change these before you expose LakeGen to others.

| Variable | Required | Description |
|---|---|---|
| `LAKEGEN_AUTH_USERNAME` | Yes | Sign-in username. |
| `LAKEGEN_AUTH_PASSWORD` | Yes | Sign-in password. |
| `LAKEGEN_AUTH_SECRET` | Yes | Random secret that signs the session cookie. |
| `LAKEGEN_AUTH_COOKIE_SECURE` | No | Set `true` when the site is served over HTTPS. Defaults to `false`. |
| `LAKEGEN_TRUSTED_PROXIES` | No | Comma-separated IPs or CIDR ranges of reverse proxies whose `X-Real-IP` / `X-Forwarded-For` headers are trusted for login throttling. Empty means trust no proxy. Docker Compose defaults to `LAKEGEN_DOCKER_SUBNET` (default `172.28.0.0/16`) for its nginx container. If you set `LAKEGEN_DOCKER_SUBNET` and also set `LAKEGEN_TRUSTED_PROXIES`, include the nginx address in `LAKEGEN_TRUSTED_PROXIES`. |

The API also requires these PostgreSQL connection fields. It fails at startup
if a field is missing or the database cannot be reached. Docker Compose sets
them for the `api` service from the `POSTGRES_*` values.

| Variable | Required | Description |
|---|---|---|
| `LAKEGEN_DATABASE_HOST` | Yes | PostgreSQL host. Docker Compose uses `postgres`. |
| `LAKEGEN_DATABASE_PORT` | Yes | PostgreSQL port. |
| `LAKEGEN_DATABASE_NAME` | Yes | PostgreSQL database name. |
| `LAKEGEN_DATABASE_USER` | Yes | PostgreSQL user name. |
| `LAKEGEN_DATABASE_PASSWORD` | Yes | PostgreSQL password. Special characters are supported. |

**3. Start LakeGen**

```bash
docker compose up -d
```

Docker starts PostgreSQL, the API, and the web app. Once the services are
healthy, access LakeGen at **[http://localhost:8000](http://localhost:8000)**
and sign in with your username and password.

Stop it with `docker compose down`. Your data stays in the
`lakegen_pg_data` Docker volume.

<details>
<summary><strong>Something not working?</strong></summary>

<br />

| Problem | Fix |
|---|---|
| Page won't load | Wait for healthy services: `docker compose ps` |
| Errors or empty answers | Check logs: `docker compose logs -f` |
| Model errors | Confirm `OPENAI_API_KEY`, `OPENAI_MODEL`, and `OPENAI_BASE_URL` in `.env`, then `docker compose up -d` again |
| Login fails | Confirm `LAKEGEN_AUTH_USERNAME`, `LAKEGEN_AUTH_PASSWORD`, and `LAKEGEN_AUTH_SECRET` in `.env`, then `docker compose up -d` again |

Still stuck? [Open an issue](https://github.com/LimitlessAgents/lakegen/issues/new).

</details>

##  Why not just use…?

| | **LakeGen** | Generic "chat with your data" | Catalog / dashboard UIs | DIY scripts & notebooks |
|---|---|---|---|---|
| Understands Iceberg internals (snapshots, manifests) | ✅ | ❌ SQL only | ⚠️ Partial | ✅ If you write it |
| Explains *why*, not just *what* | ✅ | ⚠️ | ❌ | ⚠️ Manual |
| Keeps context across a conversation | ✅ | ⚠️ | ❌ | ❌ |
| Streams its investigation live | ✅ | ⚠️ | ❌ | ❌ |
| Takes actions with approval | 🚧 Planned | ❌ | ⚠️ Limited | ✅ If you write it |
| Open source and self-hosted | ✅ | Varies | Varies | ✅ |

**Pick something else if** you only need dashboards on query metrics, or you
want a fully managed service with SLAs. LakeGen is for teams who run Iceberg
themselves and want answers without the archaeology.

##  Safe by design

LakeGen is built so you can point it at a real lakehouse without worrying.

-  **Read-only today:** the current release investigates and explains. It does not change your tables.
-  **Self-hosted:** runs in your environment, and conversations are stored in your own PostgreSQL.
- **You choose the model:** prompts and tool results go only to the endpoint you configure. Point it at a self-hosted OpenAI-compatible server to keep everything inside your network.

## 🤝 Contributing

LakeGen is built in the open, and contributions, bug reports, and design
proposals are welcome. To keep work coordinated, **every change starts with a
GitHub issue and maintainer approval** before implementation.

**Easy ways to start**
- Pick a [good first issue](https://github.com/LimitlessAgents/lakegen/issues?q=is%3Aissue+state%3Aopen+label%3A%22good+first+issue%22)
- Report a bug, even a small one
- Try it on your own lakehouse and tell us what broke
- Improve a doc or example

Read [CONTRIBUTING.md](https://github.com/LimitlessAgents/lakegen/blob/main/CONTRIBUTING.md) for the full workflow.

<details>
<summary><strong>Run LakeGen locally with hot reload</strong></summary>

<br />

**Requirements:** Python 3.13+, [uv](https://docs.astral.sh/uv/), Node.js, npm,
PostgreSQL, and an inference API key.

1. Copy `.env.example` to `.env` and set `OPENAI_API_KEY`. The copied file
   includes local login and database values (`admin` / `password`, and
   `LAKEGEN_DATABASE_*` for a local PostgreSQL instance).
2. Apply migrations and start the API from the repository root:

   ```bash
   uv sync
   uv run python -m lakegen.migrate
   uv run uvicorn lakegen.api.app:app --port 7310 --reload
   ```

3. Start the web app in a second terminal:

   ```bash
   cd apps/web
   npm install
   npm run dev
   ```

Open [http://localhost:5173](http://localhost:5173). The API runs at
[http://localhost:7310](http://localhost:7310), with health status at
[`/health`](http://localhost:7310/health). Vite proxies `/v1` and `/health`
to the API during development.

</details>

## 📄 License

LakeGen is available under the [MIT License](LICENSE).

---
