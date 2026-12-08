"""Check a RolloStake coding diff for operational artifacts."""

import argparse
import subprocess
import sys

OPERATIONAL_FILES = frozenset({
    ".harness/events.jsonl",
    ".harness/handoff.md",
    ".harness/state.json",
    "dashboard/index.html",
    "data/external_card_profile.json",
    "data/rollo_stake.db",
    "data/rollo_stake.db-journal",
    "data/rollo_stake.db-shm",
    "data/rollo_stake.db-wal",
    "data/team_context.json",
    "data/team_news_weekly.json",
    "data/uefa_context_weekly.json",
    "match_results.csv",
})
GENERATED_PREFIXES = ("data/paper_comparison/", "output/")


def git(*args: str) -> str:
    result = subprocess.run(
        ("git", *args), capture_output=True, check=True,
    )
    return result.stdout.decode("utf-8", errors="surrogateescape")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Recorded task base commit")
    args = parser.parse_args()

    try:
        base = git("rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}").strip()
        history = git(
            "log", "--format=", "--name-only", "--no-renames",
            "--full-history", "--diff-merges=separate", "-z", f"{base}..HEAD", "--",
        )
        staged = git("diff", "--cached", "--name-only", "--no-renames", "-z", base, "--")
        working = git("diff", "--name-only", "--no-renames", "-z", base, "--")
        untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", errors="replace").strip()
        print(detail or "Git could not inspect the coding diff.", file=sys.stderr)
        return 2
    except FileNotFoundError:
        print("Git is required to inspect the coding diff.", file=sys.stderr)
        return 2

    paths = {path for names in (history, staged, working, untracked) for path in names.split("\0")}
    blocked = sorted(
        path for path in paths
        if path.casefold() in OPERATIONAL_FILES
        or path.casefold().startswith(GENERATED_PREFIXES)
    )
    if blocked:
        print("Operational artifacts in the coding changes:", file=sys.stderr)
        for path in blocked:
            print(f"  {path}", file=sys.stderr)
        return 1

    print(f"No listed operational artifacts in the coding changes against {base[:12]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
