"""DC Wrapped: one response per person, looked up by the email they registered with.

The Wrapped site asks for an email, not an id, so this is the one open read that takes a
personal field as input. It never returns one: the payload is the public page plus a few
profile figures the public page doesn't carry (`tests/test_privacy.py` checks the schema).

Season: the builders are all-time. The database holds the 2026 season only, so all-time is
the 2026 Wrapped. TODO: filter by season once more than one season is loaded.
"""

import threading
import time
from collections import deque
from typing import Literal

from sqlalchemy import func, nulls_last
from sqlmodel import Session, SQLModel, select

from app.core.config import settings
from app.models import Debater, Judge
from app.models.debater_profile import DebaterProfile
from app.models.judge_profile import JudgeProfile
from app.models.user import normalize_email
from app.services.public_site import debater as debater_page
from app.services.public_site import judge as judge_page
from app.services.text import split_name

MIN_ROUNDS = 10  # rounds (prelims + elims) a debater needs for a Wrapped


class WrappedEligibility(SQLModel):
    rounds: int
    threshold: int
    eligible: bool


class WrappedDebaterStats(SQLModel):
    """Profile figures the public debater page doesn't carry."""

    prelims_debated: int
    elims_debated: int
    total_rounds: int
    tournaments_debated: int
    activity_percentile: float | None
    ranked_speakers: int  # debaters with a speaker rank: the "of N" in "12th of N"
    debaters_total: int  # debaters with a profile: the field behind activity_percentile


class WrappedDebater(SQLModel):
    role: Literal["debater"] = "debater"
    first_name: str | None
    page: debater_page.PublicDebater
    stats: WrappedDebaterStats
    eligibility: WrappedEligibility


class WrappedJudgeStats(SQLModel):
    """Profile figures the public judge page doesn't carry."""

    prelims_judged: int
    elims_judged: int
    total_judged: int
    tournaments_judged: int
    activity_percentile: float | None
    activity_rank: int | None  # 1 = judged the most rounds
    judges_total: int
    average_first: float | None
    average_second: float | None
    average_third: float | None
    average_substantive: float | None
    harshness_count: int
    leniency_count: int
    neutral_count: int
    speeches_considered: int
    round_preferences: dict[str, int]


class WrappedJudge(SQLModel):
    role: Literal["judge"] = "judge"
    first_name: str | None
    page: judge_page.PublicJudge
    stats: WrappedJudgeStats


def _first_name(person: Debater | Judge) -> str | None:
    if person.first_name:
        return person.first_name
    return split_name(person.full_name)[0]


def _email_key(email: str) -> str:
    return normalize_email(email)


def find_debater(session: Session, email: str) -> Debater | None:
    """The debater registered under `email` (case and surrounding spaces ignored). When an
    unmerged duplicate shares it, the record that debated the most rounds wins."""
    key = _email_key(email)
    if not key:
        return None
    return session.exec(
        select(Debater)
        .outerjoin(DebaterProfile, DebaterProfile.debater_id == Debater.id)
        .where(func.lower(func.trim(Debater.email)) == key)
        .order_by(nulls_last(DebaterProfile.total_rounds.desc()), Debater.id)
    ).first()


def find_judge(session: Session, email: str) -> Judge | None:
    key = _email_key(email)
    if not key:
        return None
    return session.exec(
        select(Judge)
        .outerjoin(JudgeProfile, JudgeProfile.judge_id == Judge.id)
        .where(func.lower(func.trim(Judge.email)) == key)
        .order_by(nulls_last(JudgeProfile.total_judged.desc()), Judge.id)
    ).first()


def build_wrapped_debater(session: Session, debater: Debater) -> WrappedDebater:
    page = debater_page.build_public_debater(session, debater)
    profile = session.exec(select(DebaterProfile).where(DebaterProfile.debater_id == debater.id)).first()
    ranked, total = session.exec(
        select(func.count(DebaterProfile.speaker_rank), func.count(DebaterProfile.id))
    ).one()
    summary = page.summary
    prelims = summary.prelim.wins + summary.prelim.losses
    elims = summary.elim.wins + summary.elim.losses
    stats = WrappedDebaterStats(
        prelims_debated=profile.prelims_debated if profile else prelims,
        elims_debated=profile.elims_debated if profile else elims,
        total_rounds=profile.total_rounds if profile else prelims + elims,
        tournaments_debated=profile.tournaments_debated if profile else summary.tournaments,
        activity_percentile=profile.activity_percentile if profile else None,
        ranked_speakers=ranked,
        debaters_total=total,
    )
    return WrappedDebater(
        first_name=_first_name(debater),
        page=page,
        stats=stats,
        eligibility=WrappedEligibility(
            rounds=stats.total_rounds, threshold=MIN_ROUNDS, eligible=stats.total_rounds >= MIN_ROUNDS
        ),
    )


def build_wrapped_judge(session: Session, judge: Judge) -> WrappedJudge:
    page = judge_page.build_public_judge(session, judge)
    profile = session.exec(select(JudgeProfile).where(JudgeProfile.judge_id == judge.id)).first()
    total = session.exec(select(func.count(JudgeProfile.id))).one()
    rank = None
    if profile and profile.total_judged:
        rank = 1 + session.exec(
            select(func.count(JudgeProfile.id)).where(JudgeProfile.total_judged > profile.total_judged)
        ).one()
    stats = WrappedJudgeStats(
        prelims_judged=profile.prelims_judged if profile else 0,
        elims_judged=profile.elims_judged if profile else 0,
        total_judged=profile.total_judged if profile else page.summary.debates,
        tournaments_judged=profile.tournaments_judged if profile else page.summary.tournaments,
        activity_percentile=profile.activity_percentile if profile else None,
        activity_rank=rank,
        judges_total=total,
        average_first=profile.average_first if profile else None,
        average_second=profile.average_second if profile else None,
        average_third=profile.average_third if profile else None,
        average_substantive=profile.average_substantive if profile else None,
        harshness_count=profile.harshness_count if profile else 0,
        leniency_count=profile.leniency_count if profile else 0,
        neutral_count=profile.neutral_count if profile else 0,
        speeches_considered=profile.speeches_considered if profile else 0,
        round_preferences=dict(profile.round_preferences or {}) if profile else {},
    )
    return WrappedJudge(first_name=_first_name(judge), page=page, stats=stats)


# Lookup brake: an email is an input here, so cap how fast one client can try them.
# In-process and per worker, like app/services/login_throttle.py.
_lock = threading.Lock()
_lookups: dict[str, deque[float]] = {}


def retry_after(ip: str | None) -> int | None:
    """Records a lookup from `ip`; returns seconds to wait if it is over the budget."""
    if settings.wrapped_max_lookups <= 0 or not ip:
        return None
    now = time.monotonic()
    cutoff = now - settings.wrapped_window_seconds
    with _lock:
        entries = _lookups.setdefault(ip, deque())
        while entries and entries[0] <= cutoff:
            entries.popleft()
        if len(entries) >= settings.wrapped_max_lookups:
            return max(1, int(entries[0] + settings.wrapped_window_seconds - now) + 1)
        entries.append(now)
    return None


def reset() -> None:
    with _lock:
        _lookups.clear()
