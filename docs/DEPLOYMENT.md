# Deployment

## Local

```bash
cp .env.example .env
uv sync --locked
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

If you use another port, set `APP_PORT` and `APP_ORIGIN` as well. Requests for unknown addresses are refused.

Always run one worker. A second process with the same data directory stops with an error.

## Docker

```bash
cp .env.example .env
docker compose up --build -d
docker compose logs -f app
```

The container runs as an unprivileged user and applies migrations when it starts. Data is kept in the
`openrag-data` volume. The port is bound to `127.0.0.1`, so other machines cannot connect.

Compose ignores `DATA_DIR`, `DATABASE_URL`, `CHROMA_PERSIST_DIR` and `PGVECTOR_URL` from `.env`, because
those are paths and addresses outside the container. Use the `DOCKER_` variables below.

### PostgreSQL with Docker Compose

Add this to `.env`. Use a password without characters that have a meaning in URLs:

```dotenv
POSTGRES_PASSWORD=...
DOCKER_EXTRAS=--extra postgres
DOCKER_DATABASE_URL=postgresql+psycopg://openrag:PASSWORD@postgres:5432/openrag
DOCKER_PGVECTOR_URL=postgresql+psycopg://openrag:PASSWORD@postgres:5432/openrag
VECTOR_STORE=pgvector
```

```bash
docker compose --profile pgvector up --build -d
```

You can use PostgreSQL for only one of the two: leave out `DOCKER_DATABASE_URL` to keep SQLite, or leave out
the last two lines to keep Chroma. Existing SQLite data is not transferred.

## Behind HTTPS

```dotenv
APP_ENV=production
APP_ORIGIN=https://rag.example.com
SESSION_COOKIE_SECURE=true
SECRET_KEY=...
SETUP_TOKEN=...
```

Generate both secrets separately:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

In production the application refuses to start if one of these is missing or weak. `SETUP_TOKEN` is needed
until the owner account exists; you can remove it afterwards.

nginx:

```nginx
server {
    listen 443 ssl;
    server_name rag.example.com;
    # ssl_certificate ...; ssl_certificate_key ...;

    client_max_body_size 21m;            # slightly more than MAX_UPLOAD_MB

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;             # deliver answers as they are written
        proxy_read_timeout 120s;         # a ping is sent every 10 seconds
    }
}
```

Uvicorn trusts forwarded addresses from `127.0.0.1` only. If the proxy connects from elsewhere, which
includes a proxy on the host in front of the container, set `FORWARDED_ALLOW_IPS` to its address. Without it
the login limit treats all visitors as one.

## Backup and restore

The database, uploads and vectors belong together, so stop the application first.

```bash
# Local
tar czf openrag-backup.tar.gz data .env

# Docker
docker compose stop app
docker compose run --rm --no-deps -T --entrypoint tar app czf - -C /data . > openrag-backup.tar.gz
docker compose start app
```

The archive contains your documents and secrets; store it accordingly.

To restore, unpack it into an empty data directory or volume:

```bash
docker compose run --rm --no-deps -T --entrypoint tar app xzf - -C /data < openrag-backup.tar.gz
```

With PostgreSQL, also use `pg_dump`. If only the vectors are lost, **Settings > Vector index > Rebuild index** recreates them.

## Updates

1. Make a backup.
2. Get the new version.
3. Run `uv sync --locked` and `uv run alembic upgrade head`, or `docker compose up --build -d`.

The application does not start with an outdated database schema and never migrates it silently.

## Permissions

The user running the application must own `DATA_DIR`. It is set to mode 700, and uploads to 600. For a
bind-mounted directory instead of the named volume, run `chown 10001 <directory>` first.

## Checking with a real key

The automated tests do not contact Google. After setting the key:

- [ ] **Settings > Google Gemini > Test connection** reports success
- [ ] All files in `examples/` become **Ready**
- [ ] "When must equipment be returned?" is answered with 14 days and cites page 2 of the PDF
- [ ] "What is the capital of Australia?" is politely refused, without using general knowledge
- [ ] **Stop** during an answer keeps the text written so far
- [ ] After a restart, documents and conversations are still there

## Logs

The application writes to `DATA_DIR/logs/openrag.log` (by default `data/logs/openrag.log`) and to the
terminal. Four files of up to 2 MB are kept. The log contains item IDs, progress, error codes and the Gemini
quota that was reached, but no document text, questions or keys.

```bash
tail -f data/logs/openrag.log
docker compose exec app tail -f /data/logs/openrag.log
```

## Troubleshooting

| Message | Solution |
|---|---|
| "Unknown host" | `APP_ORIGIN` must match the address in the browser, including the port |
| "Request from another origin was rejected" | The same; `https://` and `http://` also count as different |
| "The page has expired" | Reload. If it keeps happening over plain HTTP, `SESSION_COOKIE_SECURE` must be `false` |
| "The database schema is at revision …" | Run `uv run alembic upgrade head` |
| "Another DocCite Studio process is using …" | Stop the other process and use one worker |
| "Gemini rejected the credentials" | Save a valid key in Settings, or check `GOOGLE_API_KEY` |
| "Gemini rate limit or quota reached" | The log names the limit. Indexing already waits for per-minute limits, so retry the item a few minutes later |
| "The daily Gemini quota is used up" | It resets at midnight Pacific time. Larger chunks need fewer embeddings; billing raises the limit. [AI Studio](https://aistudio.google.com/rate-limit) shows your limits |
| "Gemini is temporarily unavailable" | The fault is on Google's side, often high demand for one model. Try again, or choose another chat model under **Settings > Answers** |
| Answers appear all at once | Turn off response buffering in the proxy |
| Locked out | There is no recovery. With access to the server, stop the application, back up, and run `DELETE FROM session; DELETE FROM owner;` in the database. Whoever visits next can create the account (with `SETUP_TOKEN` in production); documents are kept |
