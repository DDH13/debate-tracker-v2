"""Import the tournaments in tournaments.csv straight into a deployed database.

Same CSV and importer as import-script.py, but calls the importer directly instead of
POSTing to /api/v1/tournaments/import: a hosted serverless function times out long before
a full ballot import finishes, and the endpoint needs a signed-in board session.

DATABASE_URL must be set in the environment (it overrides .env) so this can't fall back to
the local database:

    DATABASE_URL='postgresql://...' PYTHONPATH=. .venv/bin/python scripts/import_deployed.py [--dry-run]

Run it from the repo root so .env's TABBYCAT_CACHE_DIR still applies: cached Tabbycat
responses are replayed instead of re-hitting the upstream instances.
"""

import argparse
import csv
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

CSV_FILE = Path(__file__).with_name("tournaments.csv")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="Run each import, then roll it back.")
    parser.add_argument("--no-refresh", action="store_true", help="Skip the stats refresh at the end.")
    args = parser.parse_args()

    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL is not set in the environment; refusing to guess a target.")

    # Imported after the check so settings.database_url comes from the environment.
    from sqlmodel import Session

    from app.core.config import settings
    from app.db.session import engine, init_db
    from app.services import stats
    from app.services.finance import ensure_default_categories
    from app.services.tabbycat import TabbycatImportError, TournamentAlreadyExists, import_tournament

    host = urlsplit(settings.database_url).hostname
    print(f"Target database host: {host}{' (dry run)' if args.dry_run else ''}")
    if settings.database_url.startswith("sqlite") or host in (None, "localhost", "127.0.0.1"):
        sys.exit("That is not a deployed database; refusing.")

    init_db()
    with Session(engine) as session:
        ensure_default_categories(session)

    imported = 0
    with open(CSV_FILE, encoding="utf-8") as file:
        for row in csv.DictReader(file):
            base_url, slug = row["base_url"].strip(), row["slug"].strip()
            print(f"Importing tournament: {slug} ({base_url})...")
            try:
                report = import_tournament(base_url, slug, include_ballots=True, dry_run=args.dry_run)
            except TournamentAlreadyExists:
                print("-> SKIPPED: already imported.\n")
                continue
            except TabbycatImportError as e:
                sys.exit(f"-> ERROR: upstream failure for {slug}: {e}")
            imported += 1
            counts = report.model_dump(exclude={"tournament_id", "skipped", "resolutions"})
            print(f"-> OK: {', '.join(f'{k}={v}' for k, v in counts.items())}, skipped={len(report.skipped)}\n")

    if imported and not args.dry_run and not args.no_refresh:
        with Session(engine) as session:
            print(f"Refreshing stats: {stats.refresh_profiles(session)}")
    print(f"Done: {imported} tournament(s) {'previewed' if args.dry_run else 'imported'}.")


if __name__ == "__main__":
    main()
