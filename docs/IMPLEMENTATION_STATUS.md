# Implementation status

Version 0.1.0, checked on 2026-12-31 on Linux with Python 3.12.13.

## Done

- [x] Foundation: packaging, configuration, migrations, pages, Docker, CI definition
- [x] Owner account, sessions, CSRF, setup, login, logout, password change
- [x] Uploads (PDF, DOCX, Markdown, TXT, CSV) and editable notes
- [x] Gemini embeddings, Chroma, revision-safe indexing, reindexing, deletion, recovery
- [x] Conversations, streamed answers, citations, stopping, failure handling
- [x] Polite refusal when a question is unrelated to the documents, and a short reply to greetings
- [x] pgvector adapter, PostgreSQL as application database, rebuild path
- [x] Interface with dark and light mode, status filters, bulk actions and conversation search
- [x] Documentation, sample documents, source archive
- [x] Gemini API key can be saved in Settings, encrypted, without a restart
- [x] Product name is DocCite Studio; Settings > Branding can change the name and logo
- [x] Settings > Answers shows the default prompt and can save a replacement

## Checked

| Check | Result |
|---|---|
| Ruff lint and format, mypy | Pass |
| Offline tests (`uv run pytest -n auto`) | 176 passed |
| Live tests on a throwaway PostgreSQL 18 container with pgvector 1.0.0 (`pytest -m live`) | 2 passed |
| Migration on SQLite and PostgreSQL matches the models | Pass |
| Frontend rebuild (`npm ci && npm run build`) | Committed CSS and vendored HTMX unchanged |
| `uv build --wheel` | `doccite_studio-0.1.0-py3-none-any.whl` |
| `docker compose up`: start, health, non-root user, localhost bind, restart | Pass. Owner account survived the restart. Host `data/` was not mounted |
| Compose backup command | Archive contained the application database |
| Compose with the `pgvector` profile | Health, connection test, sample PDF indexed, related answer, unrelated refusal, HNSW index, `pg_dump` |
| Live Gemini checklist on a throwaway data directory | Connection test succeeded. All five `examples/` files became Ready. The equipment question cited page 2. An unrelated question and a greeting were declined or answered without searching. Stop kept the partial text. Restart kept 5 documents and the conversations |
| Browser walk-through of overview, library, chat and Settings | Related answer with citations, gentle refusal with no passages, greeting reply, Stop, Gemini connection test |
| Branding on a throwaway instance | Default name DocCite Studio; Settings > Branding renamed it, uploaded a logo, showed both on the sidebar and sign-in page, then removed the logo |
| Answer prompt on a throwaway instance | Settings > Answers showed the default prompt, saved a replacement, then restored the default |
| Real Gemini endpoints with an invalid key | Both report "Gemini rejected the credentials" |

The offline tests use a real SQLite database and Chroma index. Gemini is replaced by the doubles in
`tests/fakes.py`; the embedding request itself is checked by running the real Google SDK against a simulated
HTTP transport.

The first live related question on 2026-12-31 received HTTP 503 from Gemini after a partial sentence. A
retry then answered normally. The daily free-tier limit was not reached.

## Not checked

- **Answer quality beyond the sample questions.** The live checklist covers one related question, one
  unrelated question, a greeting and Stop. Other documents and the daily limit are untested.
- **The CI workflow.** Its commands were run locally, but not on GitHub.
- **A deployment behind HTTPS.** Production settings are tested, the nginx example is not.

## Versions

Exact versions are in `uv.lock` and `frontend/package-lock.json`. The most important ones:

| Package | Version |
|---|---|
| FastAPI / Starlette / Uvicorn | 0.170.6 / 1.11.2 / 0.58.0 |
| SQLAlchemy / Alembic / cryptography | 2.1.10 / 1.20.1 / 51.0.1 |
| langchain-core / langchain-google-genai | 1.9.8 / 4.6.1 |
| langchain-chroma / chromadb | 1.2.0 / 1.5.9 |
| langchain-postgres | 0.0.19 |
| Tailwind CSS / HTMX | 4.3.5 / 2.0.11 |
| Inter (Fontsource) / Lucide | 6.0.1 / 1.97.0 |

## Gemini models

Taken from Google's model, embedding and deprecation pages on 2026-12-30.

- **Chat: `gemini-3.8-flash`.** Stable, with no shutdown date announced. The project brief suggested
  `gemini-2.5-flash`, which was shut down on 2026-12-01.
- **Embeddings: `gemini-embedding-2` with 768 dimensions.** Stable, with no shutdown date announced. The brief
  suggested `gemini-embedding-001`, which still works but is scheduled to end on 2028-05-14. Replacing it
  later would mean rebuilding every index.

## Differences from the brief

- `GEMINI_PDF_EXTRACTION` is left out. Extraction of scanned PDFs was optional, and it could not be tested
  without a key. Scanned files are rejected with an explanation.
- The browser receives the final text again in the `done` event, because invalid citation numbers are removed
  after streaming.
- The Gemini API key may be saved in Settings. It is stored encrypted with `SECRET_KEY` and is never
  returned to the browser. A key saved there overrides `GOOGLE_API_KEY`.
- Unrelated questions are refused from retrieval distance, without calling the chat model. The default
  cut-off is `RETRIEVAL_MAX_DISTANCE=0.35`.
- Pinecone was removed. The vector stores are Chroma by default and pgvector as the optional extra.

## Before publishing

- [x] Enter the copyright holder in `LICENSE`
- [x] Product name is DocCite Studio; the owner can change the name and logo in Settings
- [x] Settings > Answers can change the prompt used for chat
- [ ] Enable private vulnerability reporting on GitHub
- [x] Source is published as a single commit on `main`
