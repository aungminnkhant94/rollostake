"""Dated fixture-specific context evidence; checking a schedule is separate."""

from datetime import datetime, timedelta, timezone

from utils.forecast_history import utc_record_time
from utils.match_resolver import parse_kickoff_utc


REVIEW_VALUES = {
    'manager': {'no_signal', 'positive', 'transition'},
    'rotation': {'no_signal', 'medium', 'high'},
    'international': {'clear', 'fatigue', 'uncertain'},
}


def context_review_issue(context, kind, kickoff, as_of=None):
    review = context.get(f'{kind}_review')
    if not isinstance(review, dict) or review.get('status') != 'reviewed':
        return f'{kind} review missing'
    if review.get('value') not in REVIEW_VALUES[kind]:
        return f'{kind} review value invalid'
    if not str(review.get('source') or '').strip() or not str(review.get('notes') or '').strip():
        return f'{kind} source/observations missing'
    target = parse_kickoff_utc(kickoff)
    reviewed_target = parse_kickoff_utc(review.get('fixture_kickoff'))
    observed = utc_record_time(review.get('observed_at'))
    now = as_of or datetime.now(timezone.utc)
    if target is None or reviewed_target != target:
        return f'{kind} review belongs to another fixture'
    if observed is None or not observed <= now < target or observed >= target:
        return f'{kind} review timing invalid'
    if now - observed > timedelta(days=7) or target - observed > timedelta(days=7):
        return f'{kind} review stale'
    if kind == 'international' and review['value'] == 'uncertain':
        return 'international workload unresolved'
    return None
