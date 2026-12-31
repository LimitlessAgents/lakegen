# Contributing to LakeGen

Thanks for wanting to help. This is the process we use so work stays coordinated and nothing gets built in isolation.

## 1. Start with an issue

If there is no issue for the work you want to do, [open one](https://github.com/LimitlessAgents/lakegen/issues/new) first. Do not open a pull request until an issue exists and maintainers have assigned it to you.

If an issue already exists, comment there instead of filing a duplicate.

## 2. Discuss the approach

This is not a test. We talk first so you don't spend time building something we'll have to turn down later.

Share whatever you have in mind — even a rough sketch is great. If the approach has holes, that's fine; that's what the thread is for. We'll figure it out together until we're confident it's the right thing to build.

## 3. Wait for assignment

Once maintainers approve the solution, they will assign the issue to you. That assignment is the green light to start coding.

Unassigned issues are still being decided. Please do not send a PR for them.

## 4. Open a pull request

After the issue is assigned, implement the agreed solution and open a PR.

Every PR description must end with a closing keyword so GitHub links and closes the issue on merge. For example:

```
Closes #100
```

Use the issue number you were assigned. One issue per PR unless maintainers say otherwise.

## Setting Up Development Environment

Follow these steps in order to run LakeGen on your machine with hot reload.

### Step 1: Prerequisites

- Python 3.13+
- [uv](https://docs.astral.sh/uv/)
- Node.js and npm
- PostgreSQL. The Python driver needs the PostgreSQL client library (`libpq`), which a normal PostgreSQL install includes.
- An OpenAI or OpenAI-compatible API key

### Step 2: Clone the repository

```bash
git clone https://github.com/LimitlessAgents/lakegen.git
cd lakegen
```

To send changes, fork the repository first and clone your fork instead.

### Step 3: Install Python dependencies

```bash
uv sync
```

### Step 4: Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and set `OPENAI_API_KEY`. The database fields match Step 5:

```dotenv
OPENAI_API_KEY=your-api-key
LAKEGEN_DATABASE_HOST=localhost
LAKEGEN_DATABASE_PORT=5432
LAKEGEN_DATABASE_NAME=lakegen
LAKEGEN_DATABASE_USER=lakegen
LAKEGEN_DATABASE_PASSWORD=lakegen
```

| Variable | Required | Description |
|---|---|---|
| `OPENAI_API_KEY` | Yes | API key used for inference. |
| `LAKEGEN_DATABASE_HOST` | Yes | PostgreSQL host. |
| `LAKEGEN_DATABASE_PORT` | Yes | PostgreSQL port. |
| `LAKEGEN_DATABASE_NAME` | Yes | PostgreSQL database name. |
| `LAKEGEN_DATABASE_USER` | Yes | PostgreSQL user name. |
| `LAKEGEN_DATABASE_PASSWORD` | Yes | PostgreSQL password. |
| `OPENAI_BASE_URL` | No | Custom OpenAI-compatible endpoint, such as OpenRouter or a proxy. |
| `OPENAI_MODEL` | No | Model to use. Defaults to `gpt-4o-mini`. |

`.env` is ignored by git, so your key is never committed.

### Step 5: Start PostgreSQL

With Docker, this creates the user and database from Step 4:

```bash
docker run --name lakegen-postgres -d -p 5432:5432 -e POSTGRES_USER=lakegen -e POSTGRES_PASSWORD=lakegen -e POSTGRES_DB=lakegen postgres:16-alpine
```

Next time, start it again with `docker start lakegen-postgres`.

If you already run PostgreSQL yourself, create the same user and database instead (or change the `LAKEGEN_DATABASE_*` fields to match yours):

```bash
psql -U postgres -c "CREATE USER lakegen WITH PASSWORD 'lakegen'"
psql -U postgres -c "CREATE DATABASE lakegen OWNER lakegen"
```

The database can be empty. Run `uv run python -m lakegen.migrate` to create the tables before the API starts.

### Step 6: Run the API locally

From the repository root:

```bash
uv run uvicorn lakegen.api.app:app --port 7310 --reload
```

The API runs at [http://localhost:7310](http://localhost:7310).

### Step 7: Run the web application locally

In a second terminal:

```bash
cd apps/web
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173). It forwards `/v1` and `/health` to the API.

### Step 8: Verify the health endpoint

The health endpoint is [http://localhost:7310/health](http://localhost:7310/health):

```bash
curl http://localhost:7310/health
```

You should see `{"status":"ok"}`.

### Step 9: Run the test suite

From the repository root:

```bash
uv run pytest
```

The tests need neither PostgreSQL nor an API key.

## Questions

If you are unsure whether something needs an issue, open one anyway. We would rather talk it through than have you spend time on work we cannot take.

