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

Run the complete stack in about 2 minutes. You do not need to clone the
repository.

**Prerequisites:**
 - [Docker](https://docs.docker.com/get-docker/)
 - An OpenAI-compatible API key.

**1. Set environment variables**

Set the only required variable in your shell or environment:

| Variable | Required | Description |
|---|---|---|
| `OPENAI_API_KEY` | Yes | API key used for inference. |

All other variables are optional. Docker Compose supplies local defaults for
login (`admin` / `password`), the database, ports, and the demo catalog. To
change the model, login, ports, or database, see
[Optional configuration](#optional-configuration).

**2. Start LakeGen**

```bash
curl -fsSL https://raw.githubusercontent.com/LimitlessAgents/lakegen/main/docker-compose.yml \
  | docker compose -f - -p lakegen up -d
```

Compose reads the file from the pipe. It writes no compose file to disk.
Docker starts PostgreSQL, the API, and the web app. Once the services are
healthy, access LakeGen at **[http://localhost:8000](http://localhost:8000)**
and sign in with `admin` / `password`.

Check the health endpoint:

```bash
curl http://localhost:8000/health
```

To stop LakeGen, run the same command with `down` in place of `up -d`. Your
data stays in the `lakegen_pg_data` Docker volume. To see logs, run the same
command with `logs -f` in place of `up -d`.

<details>
<summary><strong>Something not working?</strong></summary>

<br />

| Problem | Fix |
|---|---|
| Page won't load | Wait for healthy services. Run the start command with `ps` in place of `up -d`. |
| Errors or empty answers | Run the start command with `logs -f` in place of `up -d`. |
| Model errors | Confirm `OPENAI_API_KEY`, `OPENAI_MODEL`, and `OPENAI_BASE_URL` in your environment, then start LakeGen again. |
| Login fails | Confirm `LAKEGEN_AUTH_USERNAME` and `LAKEGEN_AUTH_PASSWORD` in your environment, then start LakeGen again. If you changed the login values, sign in with the new values. |

Still stuck? [Open an issue](https://github.com/LimitlessAgents/lakegen/issues/new).

</details>

## Optional configuration

<details>
<summary><strong>Show optional environment variables</strong></summary>

<br />

Set these variables the same way as `OPENAI_API_KEY`, before you run the start
command. You can also put them in a `.env` file in the folder where you run the
command. Docker Compose reads that file to fill the values. Docker Compose uses
its own defaults when a variable is empty.

**Inference**

| Variable | Default | Description |
|---|---|---|
| `OPENAI_MODEL` | `gpt-4o-mini` | Default model. |
| `OPENAI_BASE_URL` | — | Custom OpenAI-compatible endpoint, such as OpenRouter, a proxy, or a self-hosted model server. |
| `COMPRESSION_MODEL` | Session model | Model used for context compression. |

**Persistence**

| Variable | Default | Description |
|---|---|---|
| `POSTGRES_USER` | `lakegen` | PostgreSQL user name. |
| `POSTGRES_PASSWORD` | `lakegen` | PostgreSQL password. Special characters are supported. |
| `POSTGRES_DB` | `lakegen` | PostgreSQL database name. |
| `LAKEGEN_DATABASE_POOL_MIN_SIZE` | `1` | Minimum number of PostgreSQL connections per API worker. |
| `LAKEGEN_DATABASE_POOL_MAX_SIZE` | `10` | Maximum number of PostgreSQL connections per API worker. |
| `LAKEGEN_DATABASE_POOL_TIMEOUT` | `30` | Seconds to wait for a free database connection. |

Docker Compose fills the PostgreSQL connection fields for the API. Set these
only when the API runs outside Docker Compose, such as local development:
`LAKEGEN_DATABASE_HOST`, `LAKEGEN_DATABASE_PORT`, `LAKEGEN_DATABASE_NAME`,
`LAKEGEN_DATABASE_USER`, and `LAKEGEN_DATABASE_PASSWORD`. The API fails at
startup if one of these fields is missing.

**Catalog credentials**

| Variable | Default | Description |
|---|---|---|
| `AWS_ACCESS_KEY_ID` | — | AWS access key ID read by the AWS SDK for Glue and S3 catalogs. |
| `AWS_SECRET_ACCESS_KEY` | — | AWS secret access key read by the AWS SDK. |
| `AWS_SESSION_TOKEN` | — | AWS session token for temporary credentials. |
| `AWS_DEFAULT_REGION` | — | Default AWS region read by the AWS SDK. |
| `AWS_REGION` | — | AWS region read by the AWS SDK. |
| `AWS_ENDPOINT_URL` | — | Custom AWS endpoint URL, such as a local S3 or Glue service. |

**Auth and HTTP**

| Variable | Default | Description |
|---|---|---|
| `LAKEGEN_AUTH_USERNAME` | `admin` | Sign-in username. |
| `LAKEGEN_AUTH_PASSWORD` | `password` | Sign-in password. |
| `LAKEGEN_AUTH_SECRET` | `dev-insecure-secret-change-me` | Random secret that signs the session cookie. Change it before you expose LakeGen to others. |
| `LAKEGEN_AUTH_COOKIE_SECURE` | `false` | Set `true` when the site is served over HTTPS. |
| `LAKEGEN_TRUSTED_PROXIES` | `LAKEGEN_DOCKER_SUBNET` | Comma-separated IPs or CIDR ranges of reverse proxies that may send client address headers. Empty means trust no proxy. When you set both variables, include the nginx address in `LAKEGEN_TRUSTED_PROXIES`. |
| `LAKEGEN_CORS_ORIGINS` | `http://localhost:3000,http://localhost:5173` | Comma-separated browser origins allowed to call the API directly. |
| `LAKEGEN_MAX_IN_FLIGHT_TURNS` | `8` | Maximum number of agent turns that run at the same time. |

**Session and context**

| Variable | Default | Description |
|---|---|---|
| `LAKEGEN_SESSION_CACHE_SIZE` | `32` | Number of sessions kept in memory per API worker. |
| `LAKEGEN_CONTEXT_WINDOW` | `128000` | Model context window, in tokens. |
| `LAKEGEN_CONTEXT_RESERVE_RATIO` | `0.10` | Part of the context window kept free for the reply. |

**Logging**

| Variable | Default | Description |
|---|---|---|
| `LAKEGEN_LOG_LEVEL` | `INFO` | API log level: `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |

**Demo catalog**

| Variable | Default | Description |
|---|---|---|
| `LAKEGEN_SEED_DEMO` | `true` | Seed a demo catalog with sample tables. |
| `LAKEGEN_DEMO_DATA_DIR` | `/data/lakegen` | Demo data folder inside the API container. |

**Docker and Compose**

| Variable | Default | Description |
|---|---|---|
| `LAKEGEN_DOCKER_SUBNET` | `172.28.0.0/16` | Subnet for the Docker network. |
| `LAKEGEN_WEB_PORT` | `8000` | Host port for the web app. |
| `LAKEGEN_WEB_BIND` | `127.0.0.1` | Host address for the web app. Set `0.0.0.0` to accept connections from other machines. |
| `LAKEGEN_API_IMAGE` | `limitlessagents/lakegen-api:latest` | API image. |
| `LAKEGEN_WEB_IMAGE` | `limitlessagents/lakegen-web:latest` | Web image. |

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

Run LakeGen locally with hot reload: see [DEVELOPMENT.md](DEVELOPMENT.md).

