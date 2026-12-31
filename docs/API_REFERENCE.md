# API reference

All endpoints are used by the interface and may change between versions. The signed-in owner can download
the OpenAPI schema from `/api/openapi.json`. Swagger UI is disabled because it loads scripts from a CDN.

## Authentication

Sign-in sets an `HttpOnly` cookie. Every request except `GET` also needs a CSRF token, which each page
provides in `<meta name="csrf-token">`:

```http
X-CSRF-Token: <token>
```

`/setup` and `/login` provide a token for use before sign-in. It only works together with the cookie set by
the same page.

```bash
B=http://localhost:8000; J=cookies.txt
token() { curl -s -b $J -c $J "$B$1" | grep -o 'csrf-token" content="[^"]*' | cut -d'"' -f3; }

curl -b $J -c $J -H "X-CSRF-Token: $(token /login)" -H 'Content-Type: application/json' \
     -d '{"username":"owner","password":"..."}' $B/api/auth/login
curl -b $J -H "X-CSRF-Token: $(token /)" -F file=@examples/handbook.md $B/api/knowledge/upload
curl -N -b $J -H "X-CSRF-Token: $(token /)" -H 'Content-Type: application/json' \
     -d '{"question":"How high is the meal allowance?"}' $B/api/chat/stream
```

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Process is running; no sign-in |
| POST | `/api/auth/setup` | Create the owner: `username`, `password`, `password_confirm`, optional `setup_token`. 201 |
| POST | `/api/auth/login` | `username`, `password` |
| POST | `/api/auth/logout` | End this session |
| POST | `/api/auth/password` | `current_password`, `new_password`, `new_password_confirm` |
| GET | `/api/dashboard` | Counts and readiness |
| GET | `/api/knowledge` | List; `q`, `status`, `limit` (20, at most 100), `offset` |
| POST | `/api/knowledge/upload` | Multipart `file`, optional `title`. 202 |
| POST | `/api/knowledge/context` | `title`, `text`. 202 |
| POST | `/api/knowledge/reindex-all` | Queue every idle item. 202 |
| GET | `/api/knowledge/{id}` | Details, preview and, for notes, the text |
| PATCH | `/api/knowledge/{id}` | `title`; for notes also `text`, which reindexes |
| POST | `/api/knowledge/{id}/reindex` | 202, or 409 `busy` |
| DELETE | `/api/knowledge/{id}` | 200 deleted, 202 waiting for other work, 502 incomplete |
| GET | `/api/knowledge/{id}/download` | Original file |
| GET | `/api/conversations` | List; `limit` (50, at most 100), `offset` |
| POST | `/api/conversations` | Optional `title`. 201 |
| GET | `/api/conversations/{id}` | Latest messages with sources; `limit` (100, at most 200), `before` |
| PATCH | `/api/conversations/{id}` | `title` |
| DELETE | `/api/conversations/{id}` | 204 |
| POST | `/api/chat/stream` | `question` (1 to 8,000 characters), optional `conversation_id` |
| GET | `/api/settings` | Current settings; never secrets. Includes `gemini_configured` and `gemini_key_source` (`settings`, `environment` or `none`) |
| PATCH | `/api/settings` | `chat_model`, `chunk_size`, `chunk_overlap`, `retrieval_top_k` |
| PATCH | `/api/settings/prompt` | `system_prompt` |
| DELETE | `/api/settings/prompt` | Restore the default answer prompt |
| PATCH | `/api/settings/branding` | `app_name` |
| POST | `/api/settings/logo` | Multipart `file`: PNG, JPEG or WebP, at most 512 KB |
| DELETE | `/api/settings/logo` | Restore the default logo |
| GET | `/branding/logo` | Current logo; no sign-in, so the login page can show it |
| PUT | `/api/settings/gemini-key` | `api_key`. Stored encrypted; the response never includes the key |
| DELETE | `/api/settings/gemini-key` | Remove the key saved in Settings |
| POST | `/api/settings/test` | `target`: `gemini` or `vector_store` |

Lists return `items`, `total`, `limit` and `offset`. For older messages, pass the smallest `position` you
have as `before` while `has_more` is true.

Item status is `pending`, `processing`, `ready`, `failed` or `deleting`. `searchable` can be true for a
failed item: its previous version still answers questions.

## Errors

```json
{"error": {"code": "busy", "message": "This item is already being processed. Wait for it to finish."}}
```

`message` can be shown to people; `code` is stable. Validation errors add `fields`, and `duplicate` adds
`existing_id`.

| Status | Codes, for example |
|---|---|
| 400 | `wrong_password`, `invalid_host` |
| 401 | `not_authenticated`, `invalid_credentials` |
| 403 | `invalid_csrf`, `invalid_origin`, `invalid_setup_token` |
| 404 | `not_found` |
| 409 | `already_set_up`, `duplicate`, `busy`, `not_editable`, `gemini_not_configured`, `reindex_required`, `generation_in_progress` |
| 413 | `too_large` |
| 422 | `validation_error`, `unsupported_type`, `content_mismatch`, `invalid_encoding` |
| 429 | `too_many_attempts` |
| 502 | `provider_auth`, `provider_rate_limited`, `provider_timeout`, `provider_unavailable` |

## Chat events

The response is `text/event-stream`. `EventSource` only supports `GET`, so read it with `fetch`.

```text
event: meta
data: {"conversation_id": "…", "message_id": "…", "title": "When must equipment be returned?"}

event: delta
data: {"text": "Equipment must be returned within 14 days "}

event: delta
data: {"text": "[1]."}

event: sources
data: {"sources": [{"label": 1, "knowledge_id": "…", "chunk_id": "…", "title": "equipment-policy", "locator": "Page 2", "excerpt": "…", "cited": true}]}

event: done
data: {"message_id": "…", "status": "complete", "content": "Equipment must be returned within 14 days [1]."}
```

- `done` comes last, after everything has been saved. Replace the streamed text with `content`, from which
  invalid citation numbers have been removed.
- `error` (`code`, `message`, `status`) replaces `sources` and `done` if generation fails. `status` is
  `partial` if text was already sent and `failed` otherwise.
- Lines that start with `:` keep the connection open and can be ignored.
- To stop, close the connection. The text so far is saved as `partial`.
