"""Judge-adjusted scores: one model for how each judge marks and how good each speaker is.

    score = circuit mean + skill(debater) + offset(judge) + effect(position)

fitted by alternating means over every counted prelim substantive speech (replies are on a half
scale; elimination rounds carry no speaker scores). A panel keeps one row per ballot, since each
judge's mark is its own observation of that judge. Small samples are shrunk towards zero: a
judge's offset divides by `ballot rows + JUDGE_PRIOR`, a speaker's skill by `rows + SPEAKER_PRIOR`,
so one odd ballot can't make a judge look extreme. Offsets are re-centred so the average judge
sits at zero.

From the fit:
- a judge's **offset** (marks above or below an average judge for the same speaker), which
  drives "Marking" on the judge page;
- a debater's **judge luck** (mean offset of the judges who marked their speeches) and
  **adjusted average** (their raw average with that luck taken out);
- a judge's **stretch**: the slope of their marks on the speaker's mean from every other judge.
  Above the circuit's median slope they spread strong and weak speakers further apart, below
  it they bunch them. The median sits below 1 because each baseline is itself noisy, so stretch
  is only ever read against it. It is the least reliable figure here (two halves of the ballots
  agree at r ~0.2), hence the high minimum.

Pure (`fit_marking`) plus one query loader (`marking_model`), cached like the category figures:
current right after an import, never materialized.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from statistics import median

from sqlmodel import Session, select

from app.models import Ballot, Debate, Round, SpeakerPosition, SpeakerScore
from app.services.public_site import cache

JUDGE_PRIOR = 10  # pseudo-ballot rows at offset 0 added to every judge
SPEAKER_PRIOR = 3  # pseudo-speeches at skill 0 added to every debater
TOLERANCE = 1e-4  # stop once no estimate moves more than this in a pass
MAX_PASSES = 100

MIN_OFFSET_BALLOTS = 5  # a judge's offset is shown from this many ballots
MIN_ADJUSTED_SPEECHES = 6  # a debater's adjusted average is shown from this many speeches
MIN_STRETCH_BASELINE = 5  # other judges' marks needed for a speaker's baseline
MIN_STRETCH_SPEECHES = 60  # speeches with a baseline before a judge gets a stretch


@dataclass(frozen=True)
class Speech:
    """One judge's mark for one substantive prelim speech."""

    debater_id: int
    judge_id: int
    ballot_id: int
    debate_id: int
    position: int  # 1-3
    score: float


@dataclass
class JudgeMarking:
    offset: float
    ballots: int
    stretch: float | None = None
    stretch_speeches: int = 0


@dataclass
class DebaterMarking:
    speeches: int  # prelim rounds spoken in (an iron speaker's two positions count once), as the page counts them
    raw: float
    adjusted: float
    luck: float  # raw - adjusted: positive when the judges they drew were generous
    rank: int | None = None  # among debaters with MIN_ADJUSTED_SPEECHES+
    percentile: float | None = None


@dataclass
class MarkingModel:
    judges: dict[int, JudgeMarking] = field(default_factory=dict)
    debaters: dict[int, DebaterMarking] = field(default_factory=dict)
    adjusted_field: float | None = None  # mean adjusted average, debaters with 6+ speeches
    stretch_field: float | None = None  # median stretch of judges that have one
    ranked: int = 0  # debaters with an adjusted rank
    passes: int = 0


def _fit(
    rows: list[Speech], judge_prior: float, speaker_prior: float
) -> tuple[float, dict[int, float], dict[int, float], int]:
    """Alternating means. Returns the circuit mean, judge offsets, debater skills and passes."""
    mu = sum(r.score for r in rows) / len(rows)
    skill: dict[int, float] = defaultdict(float)
    offset: dict[int, float] = defaultdict(float)
    effect: dict[int, float] = defaultdict(float)
    passes = 0
    for passes in range(1, MAX_PASSES + 1):
        sums: dict[int, float] = defaultdict(float)
        counts: dict[int, int] = defaultdict(int)
        for r in rows:
            sums[r.debater_id] += r.score - mu - offset[r.judge_id] - effect[r.position]
            counts[r.debater_id] += 1
        new_skill = {d: sums[d] / (counts[d] + speaker_prior) for d in sums}

        sums, counts = defaultdict(float), defaultdict(int)
        for r in rows:
            sums[r.judge_id] += r.score - mu - new_skill[r.debater_id] - effect[r.position]
            counts[r.judge_id] += 1
        new_offset = {j: sums[j] / (counts[j] + judge_prior) for j in sums}
        centre = sum(new_offset.values()) / len(new_offset)
        new_offset = {j: v - centre for j, v in new_offset.items()}

        sums, counts = defaultdict(float), defaultdict(int)
        for r in rows:
            sums[r.position] += r.score - mu - new_skill[r.debater_id] - new_offset[r.judge_id]
            counts[r.position] += 1
        new_effect = {p: sums[p] / counts[p] for p in sums}
        weighted = sum(new_effect[p] * counts[p] for p in new_effect) / len(rows)
        new_effect = {p: v - weighted for p, v in new_effect.items()}

        change = max(
            max(abs(new_skill[d] - skill[d]) for d in new_skill),
            max(abs(new_offset[j] - offset[j]) for j in new_offset),
            max(abs(new_effect[p] - effect[p]) for p in new_effect),
        )
        skill, offset, effect = (
            defaultdict(float, new_skill), defaultdict(float, new_offset), defaultdict(float, new_effect)
        )
        if change < TOLERANCE:
            break
    return mu, dict(offset), dict(skill), passes


def _slope(pairs: list[tuple[float, float]]) -> float | None:
    n = len(pairs)
    mx = sum(x for x, _ in pairs) / n
    my = sum(y for _, y in pairs) / n
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in pairs) / sxx


def _stretch(rows: list[Speech]) -> dict[int, tuple[float | None, int]]:
    """Per judge: slope of their mark on the speaker's mean from other judges, and how many of
    their speeches had such a baseline."""
    total: dict[int, list[float]] = defaultdict(lambda: [0.0, 0])
    own: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0])
    for r in rows:
        total[r.debater_id][0] += r.score
        total[r.debater_id][1] += 1
        own[(r.debater_id, r.judge_id)][0] += r.score
        own[(r.debater_id, r.judge_id)][1] += 1
    pairs: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for r in rows:
        t_sum, t_n = total[r.debater_id]
        o_sum, o_n = own[(r.debater_id, r.judge_id)]
        if t_n - o_n >= MIN_STRETCH_BASELINE:
            pairs[r.judge_id].append(((t_sum - o_sum) / (t_n - o_n), r.score))
    return {
        j: (_slope(p) if len(p) >= MIN_STRETCH_SPEECHES else None, len(p)) for j, p in pairs.items()
    }


def fit_marking(
    speeches: Iterable[Speech], *, judge_prior: float = JUDGE_PRIOR, speaker_prior: float = SPEAKER_PRIOR
) -> MarkingModel:
    rows = list(speeches)
    if not rows:
        return MarkingModel()
    _mu, offsets, _skills, passes = _fit(rows, judge_prior, speaker_prior)

    model = MarkingModel(passes=passes)
    ballots: dict[int, set[int]] = defaultdict(set)
    for r in rows:
        ballots[r.judge_id].add(r.ballot_id)
    stretch = _stretch(rows)
    for judge_id, offset in offsets.items():
        slope, n = stretch.get(judge_id, (None, 0))
        model.judges[judge_id] = JudgeMarking(
            offset=offset, ballots=len(ballots[judge_id]), stretch=slope, stretch_speeches=n
        )
    slopes = [j.stretch for j in model.judges.values() if j.stretch is not None]
    model.stretch_field = median(slopes) if slopes else None

    # Debaters: a panel's marks average into one speech, and its luck into one figure.
    panels: dict[tuple[int, int, int], list[Speech]] = defaultdict(list)
    for r in rows:
        panels[(r.debater_id, r.debate_id, r.position)].append(r)
    per_debater: dict[int, list[tuple[float, float]]] = defaultdict(list)
    rounds: dict[int, set[int]] = defaultdict(set)
    for (debater_id, debate_id, _position), panel in panels.items():
        rounds[debater_id].add(debate_id)
        per_debater[debater_id].append(
            (
                sum(p.score for p in panel) / len(panel),
                sum(offsets[p.judge_id] for p in panel) / len(panel),
            )
        )
    for debater_id, speeches_ in per_debater.items():
        raw = sum(s for s, _ in speeches_) / len(speeches_)
        luck = sum(l for _, l in speeches_) / len(speeches_)
        model.debaters[debater_id] = DebaterMarking(
            speeches=len(rounds[debater_id]), raw=raw, adjusted=raw - luck, luck=luck
        )

    qualified = sorted(
        (d for d in model.debaters.values() if d.speeches >= MIN_ADJUSTED_SPEECHES),
        key=lambda d: -d.adjusted,
    )
    if qualified:
        ordered = sorted(d.adjusted for d in qualified)
        model.adjusted_field = sum(ordered) / len(ordered)
        model.ranked = len(qualified)
        previous: float | None = None
        rank = 0
        for i, d in enumerate(qualified, start=1):
            if previous is None or d.adjusted < previous:
                rank = i
            previous = d.adjusted
            d.rank = rank
            d.percentile = _percentile_in(ordered, d.adjusted)
    return model


def _percentile_in(ordered: list[float], value: float) -> float:
    """Share of `ordered` below `value`, ties counted half (as `field.percentile_in`)."""
    below = bisect_left(ordered, value)
    return (below + (bisect_right(ordered, value) - below) / 2) / len(ordered) * 100


def _load(session: Session) -> MarkingModel:
    rows = session.exec(
        select(
            SpeakerScore.debater_id,
            Ballot.judge_id,
            SpeakerScore.ballot_id,
            Ballot.debate_id,
            SpeakerScore.position,
            SpeakerScore.final_score,
        )
        .join(Ballot, SpeakerScore.ballot_id == Ballot.id)
        .join(Debate, Ballot.debate_id == Debate.id)
        .join(Round, Debate.round_id == Round.id)
        .where(
            Ballot.discarded == False,  # noqa: E712
            Ballot.forfeit == False,  # noqa: E712
            SpeakerScore.position != SpeakerPosition.REPLY,
            Round.isElimination == False,  # noqa: E712
        )
    ).all()
    return fit_marking(
        Speech(
            debater_id=debater_id, judge_id=judge_id, ballot_id=ballot_id, debate_id=debate_id,
            position=int(position), score=score,
        )
        for debater_id, judge_id, ballot_id, debate_id, position, score in rows
    )


def marking_model(session: Session) -> MarkingModel:
    return cache.persisted(session, "marking", lambda: _load(session))
