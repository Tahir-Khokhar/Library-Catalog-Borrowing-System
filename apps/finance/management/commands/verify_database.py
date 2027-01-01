"""Verify a SQLite database file (backup or restored copy) without touching it.

Opens the file directly (independent of the configured Django database) and
checks integrity plus the presence of the critical application tables and
their relationships. Used by the documented restore procedure and by
``backup_database``.
"""

import sqlite3
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

EXPECTED_TABLES = {
    "catalog_book": "books",
    "catalog_bookcopy": "copies",
    "members_memberprofile": "members",
    "circulation_loan": "loans",
    "circulation_reservation": "reservations",
    "finance_fine": "fines",
    "finance_payment": "payments",
    "finance_librarypolicy": "policies",
}


class Command(BaseCommand):
    help = (
        "Run an integrity check and record-count summary against a SQLite "
        "database file (e.g. a backup or a restored copy under verification)."
    )

    def add_arguments(self, parser):
        parser.add_argument("path", help="Path to the SQLite file to verify (opened read-only).")

    def handle(self, *args, **options):
        path = Path(options["path"])
        if not path.exists():
            raise CommandError(f"File does not exist: {path}")

        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            conn.execute("SELECT 1").fetchone()
        except sqlite3.DatabaseError as exc:
            conn.close()
            raise CommandError(f"Not a valid SQLite database ({path}): {exc}") from exc
        try:
            problems = [
                row[0]
                for row in conn.execute("PRAGMA integrity_check").fetchall()
                if row[0] != "ok"
            ]
            if problems:
                raise CommandError(f"Integrity check FAILED: {problems}")

            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing = sorted(set(EXPECTED_TABLES) - tables)
            if missing:
                raise CommandError(f"Missing critical table(s): {', '.join(missing)}")

            self.stdout.write(self.style.SUCCESS(f"Integrity OK: {path}"))
            for table, label in EXPECTED_TABLES.items():
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                self.stdout.write(f"  {label:<14} {count}")
            orphan_payments = conn.execute(
                "SELECT COUNT(*) FROM finance_payment p LEFT JOIN finance_fine f "
                "ON p.fine_id = f.id WHERE f.id IS NULL"
            ).fetchone()[0]
            if orphan_payments:
                raise CommandError(f"Ledger inconsistency: {orphan_payments} orphaned payment(s)")
            self.stdout.write(self.style.SUCCESS("Ledger consistency OK (payments ↔ fines)"))
        finally:
            conn.close()
