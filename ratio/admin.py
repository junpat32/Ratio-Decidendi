"""Admin CLI: python -m ratio.admin <command>.

Commands:
    create-user <email> [--password-env VAR]
        create a login. Prompts for the password by default; with
        --password-env, reads it from that environment variable
        (non-interactive, for scripting against production databases).
    migrate    apply pending migrations
"""

import getpass
import os
import sys

from argon2 import PasswordHasher

from ratio.db import apply_migrations, connect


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
    print(f"Unknown command: {command}")
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
