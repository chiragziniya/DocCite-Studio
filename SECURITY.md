# Security

## Supported versions

Only the latest release receives fixes.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's **Report a vulnerability** button on the Security tab
of the repository. Describe the impact and the steps to reproduce, without real documents or keys.

> For the repository owner: enable private vulnerability reporting before publishing.

## Threat model

The application protects one owner's documents and API quota from people on the network and from
other websites open in the owner's browser.

| Threat | Measure |
|---|---|
| Someone else claims a new installation | Database constraint allows one owner; production requires `SETUP_TOKEN` |
| Password guessing | Argon2id, 12-character minimum, 10 failures per 5 minutes and address, one generic error |
| Stolen database | Session tokens are stored as keyed hashes, passwords as Argon2id hashes, and a Gemini key saved in Settings is encrypted with `SECRET_KEY` |
| Cross-site requests | `SameSite=Lax`, CSRF token on every change, `Origin` and `Sec-Fetch-Site` checks |
| DNS rebinding | Requests for unknown hosts are refused |
| Script injection | Escaped templates, text-only rendering of model output, CSP without inline scripts |
| Malicious uploads | Size limit while streaming, type and content checks, archive limits, generated names, download only as attachment |
| Leaks through errors or logs | Provider messages are replaced; document text and prompts are not logged |

## What it does not protect against

- **Anyone with access to the server.** Documents, chunks and conversations are not encrypted at rest.
  Use disk encryption and restrict access to `DATA_DIR`.
- **External services.** Google receives document text and questions. If pgvector runs on a remote
  server, that server also stores chunk text. Deleting an item here does not remove it from their logs
  or backups.
- **Prompt injection.** A document can still influence an answer. The model has no tools, so the damage
  is limited to a misleading answer. Check the passages.
- **Expensive documents.** Parsers run in the server process. Size, page and text limits reduce the
  risk that a crafted file blocks indexing, but there is no sandbox.
- **Several users.** There are no roles. Do not share the account.

The login limit counts by client address. Behind a proxy, configure forwarded addresses as described in
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md); otherwise all visitors share one counter.
