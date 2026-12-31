# Vector databases

`VECTOR_STORE` selects the provider. It is independent of `DATABASE_URL`, which holds the application's own
data: you can combine PostgreSQL with Chroma, or SQLite with pgvector.

| | Chroma | pgvector |
|---|---|---|
| Runs | Inside the application | Your PostgreSQL server |
| Extra packages | None | `uv sync --extra postgres` |
| Chunk text leaves your machine | No | Only if the server is remote |
| Score | Cosine distance, lower is closer | Cosine distance, lower is closer |

Scores are compared with `RETRIEVAL_MAX_DISTANCE`. They are not a confidence value, so the interface does
not show them.

## Chroma

```dotenv
VECTOR_STORE=chroma
CHROMA_PERSIST_DIR=./data/chroma
CHROMA_COLLECTION=openrag
```

## pgvector

```dotenv
VECTOR_STORE=pgvector
PGVECTOR_URL=postgresql+psycopg://user:password@localhost:5432/openrag
PGVECTOR_COLLECTION=openrag
```

A superuser has to enable the extension once per database:

```sql
CREATE EXTENSION vector;
```

The application creates its table. The user therefore needs permission to create tables in the `public`
schema. [DEPLOYMENT.md](DEPLOYMENT.md#postgresql-with-docker-compose) describes a ready-made container.

Searches compare the question with every vector, which is exact and fast enough for tens of thousands of
chunks. For larger collections, add an approximate index. It supports up to 2,000 dimensions; the table name
is shown under **Settings > Vector index**:

```sql
CREATE INDEX ON "openrag_<installation>_<fingerprint>" USING hnsw (embedding vector_cosine_ops);
```

## Isolation

Collections and tables are named after the configured prefix, a random ID of this installation and the
embedding fingerprint:

```text
openrag-3f9c1b7a2d4e-8c0d5e6f7a1b
```

Several installations can share one PostgreSQL server, and different embedding models never mix. The
application only deletes individual vectors by ID, never a collection.

## Switching provider, model or dimensions

1. Back up your data ([DEPLOYMENT.md](DEPLOYMENT.md#backup-and-restore)).
2. Change `.env` and restart. Chat is paused, and the overview says that a rebuild is needed.
3. Use **Settings > Vector index > Rebuild index**. After a change of model or dimension every document is embedded again, which uses Gemini quota; after
   a change of provider only, the saved embeddings are used.
4. Chat resumes when all documents have been converted. If one fails, retry or delete it.

The rebuild uses the stored files, so nothing has to be uploaded again. It can also run while the server is
stopped:

```bash
uv run python -m app.cli status
uv run python -m app.cli rebuild
```

Changing the chunk size also takes effect through a rebuild, but does not pause chat.

## Removing old vectors

After a switch, the vectors in the previous index remain there, so you can switch back. If you do, rebuild
again; vectors that were replaced in the meantime are then removed automatically.

To delete them for good, find the exact name:

```bash
uv run python -m app.cli status
# Leftover vectors:   chroma:openrag-3f9c1b7a2d4e-8c0d5e6f7a1b (12 revisions, 480 vectors)
```

Compare it carefully with `Current index`, then remove **only that name** with the server stopped:

- **pgvector:** `DROP TABLE "<name>";`
- **Chroma:**

  ```bash
  uv run python -c "import chromadb; chromadb.PersistentClient('data/chroma').delete_collection('<name>')"
  ```

The status command keeps listing these revisions, because the application cannot see what you removed
elsewhere. An item's entries disappear when the item is deleted.

## Adding a provider

Implement the `VectorStore` protocol in `app/rag/vectorstores/base.py`, add a branch to `factory.py`, and
run `check_contract()` from `tests/integration/test_vectorstores.py` against it.
