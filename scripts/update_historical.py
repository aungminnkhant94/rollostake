#!/usr/bin/env python3
"""Refresh historical results from football-data.co.uk."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import load_settings
from scrapers.football_data import FootballDataLoader, current_season_code


FEEDER_DIVISIONS = {
    "EPL": "Championship",
    "L1": "Ligue2",
    "Bundesliga": "Bundesliga2",
    "SerieA": "SerieB",
    "LaLiga": "LaLiga2",
}


def resolve_scope(settings, seasons=None, leagues=None, reference_date=None):
    """Return an explicit history scope with current and promoted-team evidence."""
    if seasons is None:
        resolved_seasons = list(settings.get("historical_seasons") or [])
        current = current_season_code(reference_date)
        if current not in resolved_seasons:
            resolved_seasons.append(current)
    else:
        resolved_seasons = list(seasons)

    if leagues is None:
        core_leagues = list(settings.get("leagues") or [])
        resolved_leagues = list(core_leagues)
        for league in core_leagues:
            feeder = FEEDER_DIVISIONS.get(league)
            if feeder and feeder not in resolved_leagues:
                resolved_leagues.append(feeder)
    else:
        resolved_leagues = list(leagues)

    return resolved_seasons, resolved_leagues


def main():
    settings = load_settings()

    parser = argparse.ArgumentParser(description="Update historical match results")
    parser.add_argument("--season", action="append", help="Season code, e.g. 2526. Can be repeated.")
    parser.add_argument("--league", action="append", help="League code, e.g. EPL. Can be repeated.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and validate without writing the database.")
    args = parser.parse_args()

    seasons, leagues = resolve_scope(settings, args.season, args.league)

    loader = FootballDataLoader()
    all_matches = []
    failures = []

    for season in seasons:
        for league in leagues:
            matches = loader.fetch_season(league, season)
            if not matches:
                failures.append(f"{league} {season}")
            all_matches.extend(matches)

    if failures:
        print("Historical refresh blocked; empty source scope: " + ", ".join(failures))
        return 1

    with_shots = sum(
        1 for m in all_matches
        if (m.get("stats") or {}).get("home_sot") is not None and (m.get("stats") or {}).get("away_sot") is not None
    )
    with_sharp = sum(
        1 for m in all_matches
        if (m.get("stats") or {}).get("pinnacle_close_home") is not None
        or (m.get("stats") or {}).get("pinnacle_close_over25") is not None
    )

    if args.dry_run:
        print(
            f"\n[DRY RUN] Validated {len(all_matches)} completed matches "
            f"({with_shots} with shot stats, {with_sharp} with Pinnacle closing odds); database unchanged"
        )
        return 0

    loader.save_to_db(all_matches)

    print(
        f"\nHistorical update complete: {len(all_matches)} completed matches processed "
        f"({with_shots} with shot stats, {with_sharp} with Pinnacle closing odds)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
