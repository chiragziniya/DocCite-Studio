# Architecture

DocCite Studio is a modular monolith: one Python process serves pages, the JSON API and background
indexing.

## Modules

| Module | Responsibility |
|---|---|
| `app/main.py` | Application factory, error handling, startup and shutdown |
| `app/logs.py` | Log file and terminal output |
| `app/config.py` | Validated settings from the environment |
| `app/security.py` | Hashing, tokens, rate limit, HTTP middleware |
| `app/dependencies.py` | Authentication, CSRF and database session per request |
| `app/api/` | HTTP: validation, authorization, response shapes |
| `app/services/` | Workflows and transactions |
| `app/services/container.py` | Creates and connects all long-lived objects |
| `app/services/branding.py` | Display name and logo shown in the interface |
| `app/rag/` | Extraction, chunking, embeddings, retrieval, prompting, generation |
| `app/rag/vectorstores/` | One adapter per vector database behind a shared protocol |

Dependencies point one way: `api` → `services` → `rag` → `models`. The exception is
`app/rag/ingestion.py` and `generation.py`, which use the small settings and conversation services to
read preferences and save results.

## Data model

```mermaid
erDiagram
    OWNER ||--o{ SESSION : has
    KNOWLEDGE_ITEM ||--o{ INDEX_REVISION : "built as"
    INDEX_REVISION ||--o{ CHUNK : contains
    CONVERSATION ||--o{ MESSAGE : contains
    MESSAGE ||--o{ MESSAGE_SOURCE : quotes
    OWNER {
        int id "always 1"
    }
    KNOWLEDGE_ITEM {
        string id
        string status
        string active_revision_id
    }
    INDEX_REVISION {
        string id
        string index_identity
        string status
    }
    CHUNK {
        string id "derived from revision and ordinal"
        string locator
        text text
    }
    MESSAGE_SOURCE {
        int label
        text excerpt "snapshot"
    }
```

`APP_PREFERENCE` holds one row with settings changed in the browser, including an encrypted Gemini API key when the owner saves one in Settings, the optional product name and logo, and an optional replacement answer prompt.

- **The relational database is the authority.** Vector stores hold derived copies. A search result
  counts only if the database confirms that its chunk belongs to an active revision.
- **`active_revision_id` is not a foreign key.** It would form a cycle with `index_revision`, which
  SQLite cannot add to an existing table. Only `app/rag/ingestion.py` writes it.
- **Quotes are copied into the conversation.** Old answers stay understandable after a document changes.
  Deleting a document therefore does not delete excerpts in past chats; deleting the chat does.

## Indexing

```mermaid
sequenceDiagram
    participant R as Request
    participant D as Database
    participant I as Indexing thread
    participant V as Vector store
    R->>D: Save source, status pending
    R->>I: Queue item
    I->>D: status processing
    I->>I: Extract and split
    I->>D: Save revision (building) and chunks
    loop Batches of 50
        I->>V: Embed and upsert
    end
    I->>D: In one transaction: activate new revision, retire old one
    I->>V: Delete vectors of the old revision
```

## Decisions

**FastAPI, Jinja and HTMX.** The interface is mostly forms and lists. Server-rendered pages need no
client-side state and keep authorization in one place. HTMX refreshes lists and status. The chat needs a
POST request with a streamed response, which HTMX does not cover, so it uses about 250 lines of plain
JavaScript.

**SQLite and embedded Chroma.** Both live in the data directory, so a backup is a copy of one folder.
SQLite runs in WAL mode with a busy timeout because requests and the indexing thread write concurrently.

**One process, one indexing thread.** Embedded Chroma, the job queue and the login limit assume a single
process. A lock on `DATA_DIR/.lock` enforces it: a second worker stops with an explanation instead of
corrupting data. Running every vector write on one thread also removes races between indexing,
reindexing and deletion without any locking.

**Durable state, simple queue.** The queue is in memory, but item status is in the database. At startup
waiting work is queued again. Work cut off by a crash is marked as failed so that it can be retried.

**Embedding cache in the database, not Redis.** Finished embeddings have to survive a restart, and there is
one process and one user. The application database does this without another service to run, secure and
back up.

**Sessions in the database.** Unlike signed cookies, they can be revoked: on logout, on expiry, and
everywhere else after a password change.

**Synchronous database code.** Endpoints run in FastAPI's thread pool. Only chat streaming is
asynchronous, and it moves database and vector work to threads. No database session is open while the
application waits for Gemini.

**Chunk settings do not block chat; the embedding model does.** Vectors from different models cannot be
compared, so chat pauses until the index is rebuilt. Chunks of a different size remain searchable, so the
settings page only points them out.
