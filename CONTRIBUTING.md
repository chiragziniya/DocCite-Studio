# Contributing

Bug reports, documentation fixes and focused features are welcome. For anything larger, please open
an issue first so we can agree on the approach.

## Setup

```bash
uv sync --locked --all-extras
cp .env.example .env
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

`--all-extras` installs the PostgreSQL packages, which the live pgvector tests need. Styles, icons, the font and HTMX are
built files that are committed, so Node is only needed when you change templates, JavaScript or CSS:

```bash
cd frontend
npm ci
npm run watch      # while working
npm run build      # before committing
```

## Checks

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest -n auto
```

The tests replace Gemini with the doubles in `tests/fakes.py`, and use a real temporary SQLite database
and Chroma index. To include the pgvector tests, point them at an **empty, disposable** database:

```bash
docker run -d --rm --name pgtest -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 pgvector/pgvector:pg18
docker exec pgtest psql -U postgres -c 'CREATE EXTENSION vector'
TEST_PGVECTOR_URL=postgresql+psycopg://postgres:test@127.0.0.1:55432/postgres uv run pytest -m live
```

## Conventions

- Routers validate and authorize, services own transactions, `app/rag` knows about AI. Nothing in
  `app/rag` imports from `app/api`.
- Raise `AppError` for expected failures. Its message is shown to the owner, so it must be useful and
  must not contain secrets, document text or raw provider messages.
- Never hold a database session open during a call to Gemini or a vector store.
- Import optional SDKs inside the adapter that needs them.
- Comments explain why, not what.
- After changing `app/models.py`, run `uv run alembic revision --autogenerate -m "..."` and read the
  result. A test fails if models and migrations differ.
- After changing dependencies, commit `uv.lock`.

## Pull requests

Keep them small, describe how you tested them, and add a test that fails without your change. Use only
invented data in tests and examples.

## Ideas

- Optional OCR for scanned PDFs, with explicit consent and page references
- Hybrid search that combines keywords and vectors
- A small evaluation set for retrieval quality
- An export of conversations as Markdown
