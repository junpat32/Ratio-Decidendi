"""Admin CLI: python -m ratio.admin <command>.

Commands:
    create-user <email> [--password-env VAR]
        create a login. Prompts for the password by default; with
        --password-env, reads it from that environment variable
        (non-interactive, for scripting against production databases).
    migrate
        apply pending migrations
    seed-demo --from <email> --doc <document_id> [--doc <document_id> ...]
        copy documents (public only), paragraphs, confirmed briefs, fields
        and cards into the shared demo account, creating it if needed.
    feedback
        list feedback, newest first
    backfill-topic-cards
        create facts_to_topic cards for all confirmed briefs (FEATURE_MIXED)
    backfill-case-links
        scan confirmed briefs for case link suggestions (FEATURE_CASE_MAP)
"""

import getpass
import os
import secrets
import sys

from argon2 import PasswordHasher

from ratio.db import apply_migrations, connect

DEMO_EMAIL = "demo@ratio.app"


def create_user(email: str, password_env: str | None = None) -> int:
    email = email.strip().lower()
    if not email or "@" not in email:
        print("Please provide a valid email address.")
        return 2
    if password_env:
        password = os.environ.get(password_env)
        if not password:
            print(f"Environment variable {password_env} is not set.")
            return 2
    else:
        password = getpass.getpass(f"Password for {email}: ")
    if len(password) < 8:
        print("Password must be at least 8 characters.")
        return 2
    ph = PasswordHasher()
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE email = %s", (email,))
            if cur.fetchone():
                print(f"User {email} already exists.")
                return 1
            cur.execute(
                "INSERT INTO users (email, password_hash) VALUES (%s, %s)",
                (email, ph.hash(password)),
            )
        conn.commit()
    print(f"Created user {email}")
    return 0


def migrate() -> int:
    applied = apply_migrations()
    if applied:
        print("Applied:", ", ".join(applied))
    else:
        print("No pending migrations.")
    return 0


def seed_demo(from_email: str, doc_ids: list[int]) -> int:
    """Copy the given documents into the shared demo account.

    Refuses any document whose source_type is not 'public'. The demo
    user is created if missing (random password; nobody logs in with it —
    the login page's demo button uses the account directly).
    """
    from_email = from_email.strip().lower()
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE email = %s", (from_email,))
            owner = cur.fetchone()
            if owner is None:
                print(f"User {from_email} not found.")
                return 1
            owner_id = owner[0]

            # verify every document: owner + public source
            docs = []
            for doc_id in doc_ids:
                cur.execute(
                    "SELECT id, source_type, kind FROM documents WHERE id = %s AND user_id = %s",
                    (doc_id, owner_id),
                )
                row = cur.fetchone()
                if row is None:
                    print(f"Document {doc_id}: not found for {from_email}.")
                    return 1
                if row[2] == "slides":
                    print(
                        f"Document {doc_id} is a lecture deck. Slide decks are "
                        "private to their owner and are never seeded into demo."
                    )
                    return 1
                if row[1] != "public":
                    print(
                        f"Document {doc_id}: source_type is '{row[1]}', not 'public'. "
                        "Only public judgments may be seeded into the demo account."
                    )
                    return 1
                docs.append(doc_id)

            # demo account
            ph = PasswordHasher()
            cur.execute("SELECT id FROM users WHERE email = %s", (DEMO_EMAIL,))
            demo = cur.fetchone()
            if demo is None:
                cur.execute(
                    "INSERT INTO users (email, password_hash, role) VALUES (%s, %s, 'demo') RETURNING id",
                    (DEMO_EMAIL, ph.hash(secrets.token_urlsafe(24))),
                )
                demo_id = cur.fetchone()[0]
                print(f"Created demo account {DEMO_EMAIL}.")
            else:
                demo_id = demo[0]
                cur.execute("UPDATE users SET role = 'demo' WHERE id = %s", (demo_id,))

            copied = 0
            for doc_id in docs:
                # skip if already seeded (same document copied before)
                cur.execute("SELECT file_sha256 FROM documents WHERE id = %s", (doc_id,))
                sha = cur.fetchone()[0]
                cur.execute(
                    "SELECT id FROM documents WHERE user_id = %s AND file_sha256 = %s",
                    (demo_id, sha),
                )
                if cur.fetchone():
                    print(f"Document {doc_id}: already in the demo account, skipped.")
                    continue

                cur.execute(
                    """
                    INSERT INTO documents (user_id, title, court, citation, decided_on,
                                           language, source_type, file_sha256, numbering,
                                           short_name, subject, topic)
                    SELECT %s, title, court, citation, decided_on, language, 'public',
                           file_sha256, numbering, short_name, subject, topic
                    FROM documents WHERE id = %s
                    RETURNING id
                    """,
                    (demo_id, doc_id),
                )
                new_doc_id = cur.fetchone()[0]

                cur.execute(
                    """
                    INSERT INTO paragraphs (document_id, para_no, label, text, numbering, kind)
                    SELECT %s, para_no, label, text, numbering, kind
                    FROM paragraphs WHERE document_id = %s
                    """,
                    (new_doc_id, doc_id),
                )

                # copy the confirmed brief + fields
                cur.execute(
                    "SELECT id FROM briefs WHERE document_id = %s AND status = 'confirmed' "
                    "ORDER BY id DESC LIMIT 1",
                    (doc_id,),
                )
                brief_row = cur.fetchone()
                if brief_row is None:
                    print(f"Document {doc_id}: no confirmed brief, skipped fields.")
                else:
                    brief_id = brief_row[0]
                    cur.execute(
                        """
                        INSERT INTO briefs (document_id, status, decision_type, dissent_present,
                                            model, prompt_version, finished_at)
                        SELECT %s, 'confirmed', decision_type, dissent_present, model,
                               prompt_version, finished_at
                        FROM briefs WHERE id = %s
                        RETURNING id
                        """,
                        (new_doc_id, brief_id),
                    )
                    new_brief_id = cur.fetchone()[0]
                    cur.execute(
                        """
                        INSERT INTO brief_fields (brief_id, name, value, para_no, para_label,
                                                  quote, verify_status, edited_by_user,
                                                  original_value, position)
                        SELECT %s, name, value, para_no, para_label, quote, verify_status,
                               edited_by_user, original_value, position
                        FROM brief_fields WHERE brief_id = %s
                        """,
                        (new_brief_id, brief_id),
                    )
                    # cards: point at the copied fields
                    cur.execute(
                        """
                        INSERT INTO cards (document_id, type, cue_field_id, active)
                        SELECT %s, c.type, nf.id, c.active
                        FROM cards c
                        JOIN brief_fields of ON of.id = c.cue_field_id
                        JOIN brief_fields nf ON nf.brief_id = %s
                             AND nf.name = of.name AND nf.position = of.position
                        WHERE c.document_id = %s
                        """,
                        (new_doc_id, new_brief_id, doc_id),
                    )
                    # key elements for AI grading
                    cur.execute(
                        """
                        INSERT INTO ratio_elements (document_id, label, quote, verified)
                        SELECT %s, label, quote, verified
                        FROM ratio_elements WHERE document_id = %s
                        """,
                        (new_doc_id, doc_id),
                    )
                copied += 1
                print(f"Document {doc_id} -> demo document {new_doc_id}.")
        conn.commit()
    print(f"Seeded {copied} document(s) into {DEMO_EMAIL}.")
    return 0


def backfill_topic_cards_command() -> int:
    """Create facts_to_topic cards for every confirmed brief with a topic
    (upsert; requires FEATURE_MIXED logic but safe to run anytime)."""
    from ratio.features import mixed_enabled
    from ratio.web_mixed import backfill_topic_cards

    if not mixed_enabled():
        print("FEATURE_MIXED is off — no topic cards created.")
        return 0
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM users")
            users = [r[0] for r in cur.fetchall()]
            total = 0
            for user_id in users:
                total += backfill_topic_cards(cur, user_id)
        conn.commit()
    print(f"Backfilled {total} facts_to_topic card(s).")
    return 0


def backfill_case_links() -> int:
    """Scan every confirmed brief for link suggestions (upsert; her
    confirmed/rejected links are never touched)."""
    from ratio.features import case_map_enabled
    from ratio.web_case_map import scan_document_links

    if not case_map_enabled():
        print("FEATURE_CASE_MAP is off — no link suggestions created.")
        return 0
    stored = 0
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT b.document_id, d.user_id
                FROM briefs b JOIN documents d ON d.id = b.document_id
                WHERE b.status = 'confirmed' AND d.kind = 'judgment'
                """
            )
            docs = cur.fetchall()
        for document_id, user_id in docs:
            with conn.cursor() as cur:
                stored += scan_document_links(conn, document_id, user_id)
            conn.commit()
    print(f"Stored {stored} suggestion(s).")
    return 0


def list_feedback() -> int:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.created_at, COALESCE(u.email, '(deleted user)'), f.text,
                       f.page_url, f.document_id
                FROM feedback f LEFT JOIN users u ON u.id = f.user_id
                ORDER BY f.created_at DESC
                """
            )
            rows = cur.fetchall()
    if not rows:
        print("No feedback yet.")
        return 0
    for created, email, text, page_url, doc_id in rows:
        print(f"[{created:%Y-%m-%d %H:%M}] {email} | {page_url}"
              + (f" | doc {doc_id}" if doc_id else ""))
        print(f"  {text}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    command, args = argv[0], argv[1:]
    if command == "create-user":
        email = None
        password_env = None
        rest = list(args)
        while rest:
            arg = rest.pop(0)
            if arg == "--password-env":
                if not rest:
                    print("--password-env needs a variable name.")
                    return 2
                password_env = rest.pop(0)
            elif email is None:
                email = arg
            else:
                print(f"Unexpected argument: {arg}")
                return 2
        if not email:
            print("Usage: python -m ratio.admin create-user <email> [--password-env VAR]")
            return 2
        return create_user(email, password_env=password_env)
    if command == "migrate":
        return migrate()
    if command == "seed-demo":
        from_email = None
        docs: list[int] = []
        rest = list(args)
        while rest:
            arg = rest.pop(0)
            if arg == "--from":
                if not rest:
                    print("--from needs an email address.")
                    return 2
                from_email = rest.pop(0)
            elif arg == "--doc":
                if not rest:
                    print("--doc needs a document id.")
                    return 2
                try:
                    docs.append(int(rest.pop(0)))
                except ValueError:
                    print("--doc needs a numeric document id.")
                    return 2
            else:
                print(f"Unexpected argument: {arg}")
                return 2
        if not from_email or not docs:
            print("Usage: python -m ratio.admin seed-demo --from <email> --doc <id> [--doc <id> ...]")
            return 2
        return seed_demo(from_email, docs)
    if command == "feedback":
        return list_feedback()
    if command == "backfill-topic-cards":
        return backfill_topic_cards_command()
    if command == "backfill-case-links":
        return backfill_case_links()
    print(f"Unknown command: {command}")
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
