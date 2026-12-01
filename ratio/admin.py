"""Admin CLI: python -m ratio.admin <command>.

Commands:
    create-user <email>        create a login (prompts for password)
    migrate                    apply pending migrations
"""

import getpass
import sys

from argon2 import PasswordHasher

from ratio.db import apply_migrations, connect


def create_user(email: str) -> int:
    email = email.strip().lower()
    if not email or "@" not in email:
        print("Please provide a valid email address.")
        return 2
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
        if not args:
            print("Usage: python -m ratio.admin create-user <email>")
            return 2
        return create_user(args[0])
    if command == "migrate":
        return migrate()
    print(f"Unknown command: {command}")
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
