# Code walkthrough

This follows the code in the order it runs. Open the files alongside.

## Startup

`create_app()` in `app/main.py` registers middleware, error handlers and routers. It makes no network
calls. The lifespan function then creates `Services` (`app/services/container.py`), which:

1. locks the data directory, so that a second process cannot use it;
2. loads or creates the secret key;
3. checks that migrations are current, and stops with the command to run if they are not;
4. determines the index target from the configuration;
5. prepares the indexer and the chat service. The vector store is opened on first use, so a wrong
   pgvector URL does not prevent the application from starting.

The displayed name and logo come from `app/services/branding.py`. Settings > Branding can change both.
A missing custom name falls back to DocCite Studio.

`Indexer.recover()` then resumes work that was waiting when the process stopped.

Tests call `create_app()` with a fake embedding model and a fake chat model. Everything else is the real
code.

## A request

`SecurityMiddleware` (`app/security.py`) runs first. It checks the host and origin, limits the body size
while the body arrives, and adds security headers. It is plain ASGI because Starlette's
`BaseHTTPMiddleware` is a poor fit for streaming responses.

`require_owner()` (`app/dependencies.py`) looks up the session cookie and, for anything but reads,
compares the `X-CSRF-Token` header. Every API router except setup and login depends on it, and a test
walks through all routes to prove that none is open by accident.

Expected problems are raised as `AppError` with a status, a stable code and a message. The handlers in
`app/main.py` turn it into JSON for the API or an HTML page for the browser.

## Setup and login

`create_owner()` (`app/services/auth.py`) inserts a row with the primary key 1. If two requests race, the
database rejects the second one; the check before it only provides a faster answer.

`start_session()` generates a random token for the cookie and stores only its HMAC. `authenticate()`
verifies a dummy hash when the username is unknown, so the response time does not reveal which part was
wrong.

## Upload

`upload()` (`app/api/knowledge.py`) reads the form itself instead of declaring a parameter:

```python
async with request.form(max_files=1, max_fields=5) as form:
```

FastAPI parses declared bodies before it runs dependencies, so a stranger could otherwise make the server
write large temporary files before being refused.

`add_upload()` (`app/services/knowledge.py`) copies the file under a random name while hashing and
measuring it, checks its content, looks for a duplicate, saves the item as `pending` and queues it.

## Indexing

`Indexer._index()` (`app/rag/ingestion.py`) does the work on the background thread:

1. It claims the item with `UPDATE ... WHERE status = 'pending'`. If nothing was updated, the item was
   deleted or already handled.
2. `_extract()` runs the loader (`app/rag/loaders.py`) and the splitter (`app/rag/chunking.py`).
3. `_create_revision()` saves the chunks. Their IDs come from `chunk_id(revision_id, ordinal)`, so
   repeating a write replaces vectors instead of adding more.
4. Batches go to `VectorStore.upsert()`. Before each one, `_check_still_wanted()` looks for a delete
   request or a shutdown.
5. `_activate()` switches to the new revision in one transaction.
6. `_clean_retired()` deletes old vectors. A retired revision stays in the database until that has
   succeeded, so a failed cleanup is repeated later.

On an error the new revision is retired, the item is marked `failed` with a readable message, and the
previous revision keeps working.

## Embeddings

`create_gemini_embeddings()` (`app/rag/embeddings.py`) subclasses LangChain's Gemini class for two reasons
explained there: the current embedding model does not accept `task_type`, and requests need a timeout.
`EmbeddingService` wraps it with retries and checks the number, size and values of the vectors. The API
key comes from `GeminiCredentials` (`app/services/credentials.py`): a key saved in Settings, otherwise
`GOOGLE_API_KEY`. Saving a key takes effect without a restart.

## A question

1. `stream_chat()` (`app/api/chat.py`) calls `ChatService.begin()` (`app/rag/generation.py`). Problems
   that are known before anything is sent, such as a missing key, become normal HTTP errors.
2. `start_turn()` (`app/services/conversations.py`) saves the question and an empty answer with status
   `partial`. If the process crashes now, history already tells the truth.
3. A greeting such as "hi" is answered without searching. Otherwise `_retrieve()` searches the vector
   store. A complete question is searched on its own; a short follow-up such as "And for contractors?"
   also uses the previous question. `relevant_hits()` drops passages that are too far from the
   question, and `select_sources()` (`app/rag/retrieval.py`) keeps the hits that belong to active
   revisions and fit the context limit. If nothing relevant remains, the assistant declines without
   calling the chat model.
4. `build_messages()` (`app/rag/prompts.py`) numbers the passages and quotes them. The system prompt
   comes from Settings when the owner has saved one, otherwise from `DEFAULT_SYSTEM_PROMPT`. Text that
   looks like the quotation markup is defused, so a passage cannot end its own quotation.
5. `_with_pings()` forwards the model's output and produces a ping while waiting.
6. `check_citations()` records which passages were used, then `plain_answer()` removes citation labels from the chat reply.
7. `finish_turn()` saves the answer and its passages, and only then is `done` sent.

## Stopping

The Stop button aborts the browser's request. Starlette cancels the response, and
`EventStreamResponse.__call__()` closes the generator immediately. Its `finally` block closes the request
to Gemini and saves what was written so far as `partial`. A cancellation shield protects that last write
from the cancellation that caused it.

## In the browser

`app/static/js/app.js` handles forms with `data-api` attributes, confirmed actions, uploads, and selecting
several library items. `theme.js` applies the saved mode and accent colour before the page is drawn, which is
why it is the only script loaded without `defer`. A custom accent is stored as a hex colour and applied as
CSS variables on `<html>`. The colours are variables at the top of `frontend/src/app.css`;
`frontend/vendor.mjs` copies the font and collects the icons in `app/static/vendor/icons.svg`. To use another
icon, add its name there and run the frontend build.
`app/static/js/chat.js` reads the event stream. `readEvents()` decodes incrementally, so a character or an
event split between two network packets is put back together. Model output is only ever inserted as text.
The chat page shows the reply only; extracted document text stays on the knowledge preview.
