# Fixture-specific context reviews

Use native Browser or a documented public source to verify the coming teams'
manager, likely rotation and relevant international workload. A schedule check
alone does not review these. Review the current source rather than copying a
previous week's `no_signal`. Missing evidence excludes affected candidates;
do not loosen the gate or manufacture observations to fill the card.

Save a JSON document with this structure, replacing all placeholders with
verified evidence. `source` names the URL or captured evidence file; `notes`
records what was established and any limitation. `observed_at` is the time of
the actual review/evidence, never a timestamp invented to refresh an old note.

```json
{
  "reviews": [
    {
      "team": "<normalized club>",
      "match_id": "<existing domestic fixture id>",
      "manager": {
        "value": "no_signal",
        "source": "<current official coach/club source>",
        "observed_at": "<UTC ISO timestamp>",
        "notes": "<current manager confirmed; change/transition evidence reviewed>"
      },
      "rotation": {
        "value": "no_signal",
        "source": "<current press conference/squad evidence>",
        "observed_at": "<UTC ISO timestamp>",
        "notes": "<likely lineup changes, absences and congestion checked>"
      },
      "international": {
        "value": "uncertain",
        "source": "<national-team minutes/travel and club-return evidence>",
        "observed_at": "<UTC ISO timestamp>",
        "notes": "<remaining unresolved workload, or evidence establishing clear/fatigue>"
      }
    }
  ]
}
```

Allowed values: manager `no_signal`, `positive`, `transition`; rotation
`no_signal`, `medium`, `high`; international `clear`, `fatigue`, `uncertain`.
Coach appointment alone does not demonstrate positive bounce. Preserve
uncertainty rather than assigning a favorable signal. `uncertain` international
workload is stored explicitly and remains a rest-coverage blocker for long
club gaps. Omit an unreviewed section rather than certifying it.

For the exact coming Macau date window, first count/validate without writing:

```powershell
python scripts/import_context_reviews.py output/context-reviews.json --from-date $UpcomingFrom --to-date $UpcomingTo --dry-run
python scripts/import_context_reviews.py output/context-reviews.json --from-date $UpcomingFrom --to-date $UpcomingTo
```

The importer accepts only existing scoped fixtures and their own teams,
rejects duplicate team rows, future/stale/unscoped evidence and explicit
unreviewed input, validates the whole batch, and merges only supplied review
objects into the context file. It preserves other teams/fields and checks for
concurrent edits before file replacement. It writes no DB, predictions or card.
For multiple upcoming fixtures per team, review/import the exact target fixture
before its fit; the current team context stores one review per kind per team.

Fitting saves missing manager/rotation evidence as `MISSING_DATA`; current
settings exclude those candidates. Publication checks the current source
review as well as the saved audit. A seven-day review window is the weekly
planning ceiling, not certification of a final lineup. Before staking, refresh
official lineups, returning-player news and executable quotes; a future weekly
card cannot certify a lineup that has not been announced.
