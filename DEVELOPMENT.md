# Development

This guide explains how to run LakeGen on your machine with hot reload.

For the quickest start without a local checkout, use the
[Quick Start](README.md#-quick-start) in the README.

## 1. Prerequisites

- Python 3.13+
- [uv](https://docs.astral.sh/uv/)
- Node.js and npm
- Make
- PostgreSQL, or Docker. `make dev` starts a PostgreSQL container for you, or
  you can use your own PostgreSQL. The Python driver needs the PostgreSQL
  client library (`libpq`), which a normal PostgreSQL install includes.
- An OpenAI or OpenAI-compatible API key

## 2. Clone the repository

```bash
git clone https://github.com/LimitlessAgents/lakegen.git
cd lakegen
```

To send changes, fork the repository first and clone your fork instead.

## 3. Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and set `OPENAI_API_KEY`. The copied file already has local login
and database values (`admin` / `password`, and `LAKEGEN_DATABASE_*` for a local
PostgreSQL instance). `.env` is ignored by git, so your key is never committed.

## 4. Start LakeGen

From the repository root:

```bash
make dev
```

`make dev` does everything for you:

- Starts a local PostgreSQL container named `lakegen-postgres` (user
  `lakegen`, password `lakegen`, database `lakegen`, port `5432`). On the first
  run it creates the container. On later runs it starts the existing one. It
  does not stop or remove the container when you stop LakeGen.
- Installs Python and web dependencies.
- Applies database migrations.
- Starts the API and the web app with hot reload: API at
  [http://localhost:7310](http://localhost:7310), web app at
  [http://localhost:5173](http://localhost:5173).

Press `Ctrl+C` to stop the API and the web app.

If you already run PostgreSQL yourself, create the same user and database (or
change the `LAKEGEN_DATABASE_*` fields in `.env` to match yours):

```bash
psql -U postgres -c "CREATE USER lakegen WITH PASSWORD 'lakegen'"
psql -U postgres -c "CREATE DATABASE lakegen OWNER lakegen"
```

Then skip the container with:

```bash
make dev ARGS="--no-postgres"
```

## 5. Verify the health endpoint

```bash
curl http://localhost:7310/health
```

You should see `{"status":"ok"}`.

## 6. Run checks and tests

From the repository root:

```bash
make check
```

The tests need neither PostgreSQL nor an API key.

Other useful commands:

```bash
make fix    # Fix lint issues and format the code
make help   # List all commands
```
