"""Postgres access: connection, migrations, and small query helpers.

Plain SQL files in migrations/ applied in filename order; applied
migrations are recorded in the schema_migrations table.
"""

import os
from pathlib import Path
from urllib.parse import urlparse, urlunparse, parse_qs, urlencode

import psycopg
from dotenv import load_dotenv

load_dotenv()

MIGRATIONS_DIR = Path(__file__).parent.parent / "migrations"


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and set it."
        )
    return url


def connect():
    url = database_url()
    # Managed providers (Neon, Supabase, Render) require TLS. If the URL has
    # no explicit sslmode, default to require for non-local hosts.
    parsed = urlparse(url)
    local_hosts = ("localhost", "127.0.0.1", "::1", "host.docker.internal")
    if parsed.hostname and parsed.hostname not in local_hosts:
        query = parse_qs(parsed.query)
        if not any(k.startswith("sslmode") for k in query):
            query["sslmode"] = ["require"]
            url = urlunparse(parsed._replace(query=urlencode(query, doseq=True)))
    return psycopg.connect(url, autocommit=False)


def apply_migrations() -> list[str]:
    """Apply pending migrations in filename order; return names applied."""
    applied: list[str] = []
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    name TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute("SELECT name FROM schema_migrations")
            done = {row[0] for row in cur.fetchall()}
            for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
                if path.name in done:
                    continue
                cur.execute(path.read_text(encoding="utf-8"))
                cur.execute(
                    "INSERT INTO schema_migrations (name) VALUES (%s)",
                    (path.name,),
                )
                applied.append(path.name)
        conn.commit()
    return applied


def log_event(conn_or_cur, user_id: int | None, type_: str, payload: dict) -> None:
    """Append a usage event. Accepts a connection or an open cursor."""
    import json

    def _exec(cur):
        cur.execute(
            "INSERT INTO events (user_id, type, payload) VALUES (%s, %s, %s::jsonb)",
            (user_id, type_, json.dumps(payload)),
        )

    if hasattr(conn_or_cur, "cursor"):
        with conn_or_cur.cursor() as cur:
            _exec(cur)
    else:
        _exec(conn_or_cur)


def log_llm_call(
    conn,
    document_id: int | None,
    tokens_in: int | None,
    tokens_out: int | None,
    reasoning_tokens: int | None,
    latency_ms: int | None,
    ok: bool,
    cached: bool,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO llm_calls
                (document_id, tokens_in, tokens_out, reasoning_tokens, latency_ms, ok, cached)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (document_id, tokens_in, tokens_out, reasoning_tokens, latency_ms, ok, cached),
        )
