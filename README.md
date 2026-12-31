# DocCite Studio

A small, self-hosted assistant that answers questions from your own documents. You upload files or
write notes, it indexes them, and Google Gemini answers from that knowledge.

It is built for one person: the first visitor creates the only account, and then registration is
closed. SQLite and an embedded Chroma index are the defaults, so there is nothing else to install.

![A chat answer from the sample documents](docs/images/chat.png)

![The overview with counts, recent conversations and recent knowledge](docs/images/overview.png)

*Screenshots of the running application with the sample documents from `examples/`.*

## Features

- PDF, DOCX, Markdown, TXT and CSV uploads, plus notes you can edit in the browser
- Streaming answers in plain language, based only on the documents you added
- A polite refusal when the question is unrelated to the documents, and instructions to refuse when the passages are not enough
- Reindexing that keeps the previous version searchable until the new one is complete
- A library with search, status filters, and reindexing or deleting several items at once
- Searchable conversation history
- Chroma by default; PostgreSQL/pgvector as an option
- SQLite by default; PostgreSQL as an option
- Dark and light mode with preset accent colours and a custom colour picker
- A product name and logo you can change under Settings → Branding
- An answer prompt you can edit under Settings → Answers
- No CDN, telemetry or external assets at runtime

## Quick start

You need [uv](https://docs.astral.sh/uv/) and a
[Gemini API key](https://aistudio.google.com/apikey). uv installs Python 3.12 if it is missing.

```bash
cp .env.example .env          # optional: set GOOGLE_API_KEY, or add it later in Settings
uv sync --locked
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Or with Docker:

```bash
cp .env.example .env          # optional: set GOOGLE_API_KEY, or add it later in Settings
docker compose up --build
```

Open <http://localhost:8000> and create the owner account. The application also starts without a
key; you can look around, then add the key under **Settings → Google Gemini**. Indexing and chat
need the key.

### Try it

1. Go to **Knowledge** and upload the files in `examples/`. They describe a fictional company.
2. Wait until they are marked **Ready**.
3. Go to **Chat** and ask "When must equipment be returned?"
4. Open a knowledge item if you want to preview the extracted text.

## Where your data goes

| Data | Stored | Sent to |
|---|---|---|
| Uploaded files | `DATA_DIR/uploads` | Nobody; files are never sent whole |
| Extracted text | Application database, vector store | Google, in chunks, to create embeddings |
| Questions | Application database | Google |
| Recent messages and matching passages | Application database | Google, with each question |

Only add documents you are allowed to share with Google, and read their terms: what Google
does with API data depends on your plan.

## How it works

```mermaid
flowchart LR
    B[Browser] --> F[FastAPI]
    F --> DB[(SQLite or PostgreSQL)]
    F --> Q[Indexing thread]
    Q --> X[Extract and split]
    X --> E[Gemini embeddings]
    E --> V[(Chroma or pgvector)]
    F --> R[Retrieve]
    R --> V
    R --> DB
    R --> G[Gemini chat]
    G --> B
```

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Modules, data model and design decisions |
| [Code walkthrough](docs/CODE_WALKTHROUGH.md) | From startup to a streamed answer, function by function |
| [RAG pipeline](docs/RAG_PIPELINE.md) | Extraction, chunking, retrieval, grounding and failure handling |
| [Vector databases](docs/VECTOR_DATABASES.md) | Setup, switching providers, cleaning up |
| [API reference](docs/API_REFERENCE.md) | Endpoints, errors and the event stream |
| [Deployment](docs/DEPLOYMENT.md) | Docker, HTTPS, PostgreSQL, backups, troubleshooting |
| [Implementation status](docs/IMPLEMENTATION_STATUS.md) | What was verified, and what was not |

## Limitations

- Answers can be wrong. The assistant is instructed to use only your documents, but it can still
  misread a passage.
- Scanned PDFs are rejected with an explanation. There is no OCR.
- One process with one worker. This is a personal tool, not a multi-user service.
- Instructions hidden in documents are treated as data as far as prompting allows. That lowers the
  risk of prompt injection but does not remove it. The assistant has no tools it could misuse.
- There is no password recovery.

## Development

```bash
uv sync --locked --all-extras
uv run pytest -n auto         # no credentials or network needed
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and, for vulnerabilities, [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). HTMX, the Lucide icons and the Inter font are included under their own
licences, and the interface design is modelled on the MIT-licensed wacrm project. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
