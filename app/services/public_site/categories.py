"""Judge-side content / style / strategy figures: how a judge marks the three categories.

Only substantive speeches (positions 1-3) on counted ballots (not discarded, not forfeit) take
part, since a reply is on a half scale. Everything is derived from one cached query
(`category_data`), as plain dataclasses, and is never materialized: it is current right after
an import (within the cache TTL). The pure `build_category_data` does the work, so the
arithmetic is testable without a database. A debater's own category figures are built in
`debater.py` from the speeches that page already loads.

Two figures read each mark against a baseline, prelims only:
- a judge's **tilt**: per category, the judge's mark minus that speaker's own mean in the
  category from every other judge (`MIN_TILT_BASELINE`+ marks), averaged over the judge's
  speeches, minus the scale's share (40 / 40 / 20 of 100) of the total gap. What is left is what
  the judge rewards beyond marking high or low overall.
- a debater's **speaker type**: per category, their mark minus the circuit's mean for the same
  position, averaged, minus the scale's share of the total. The largest tilt names the type
  if it reaches `TYPE_THRESHOLD`, else "All-rounder". "Speaks like" is the nearest qualifying
  debaters on those tilts (z-scored). Two halves of a debater's speeches agree only weakly
  (r ~0.14 to 0.32), so the profile shows it in Geek mode only, with a high minimum.
"""

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from statistics import pstdev
from typing import Literal

from sqlmodel import Session, SQLModel, select

from app.models import Ballot, Debate, Round, SpeakerPosition, SpeakerScore
from app.services.public_site import cache
from app.services.public_site.field import MIN_JUDGE_BALLOTS
from app.services.public_site.schemas import Metric, PersonRef, metric

MIN_SEPARATION_MARKS = 30
MIN_TILT_BASELINE = 5  # other judges' marks needed for a speaker's baseline
MIN_TILT_SPEECHES = 20  # a judge's speeches with a baseline before a tilt is shown
MIN_TYPE_SPEECHES = 12  # a debater's prelim marks before a speaker type is shown
TYPE_THRESHOLD = 0.3  # marks above the scale's share for a category to name the type
SIMILAR_COUNT = 3

Category = Literal["content", "style", "strategy"]
CATEGORIES: tuple[Category, ...] = ("content", "style", "strategy")
SCALES: dict[Category, int] = {"content": 40, "style": 40, "strategy": 20}
SHARES = tuple(SCALES[c] / sum(SCALES.values()) for c in CATEGORIES)  # 0.4 / 0.4 / 0.2
SpeakerTypeLabel = Literal["Content", "Style", "Strategy", "All-rounder"]
TYPE_LABELS: tuple[SpeakerTypeLabel, ...] = ("Content", "Style", "Strategy")

Edges = tuple[float, float, float]


@dataclass(frozen=True)
class Mark:
    """One speaker's mark on one ballot, with what the judge figures need."""

    debater_id: int
    position: int
    content: float
    style: float
    strategy: float
    ballot_id: int
    judge_id: int
    side: str
    winner: str  # the ballot's winning side
    discarded: bool = False
    forfeit: bool = False
    elimination: bool = False

    @property
    def values(self) -> Edges:
        return (self.content, self.style, self.strategy)


@dataclass
class JudgeFigures:
    ballots: int
    average: Edges
    spread: Edges
    decides: tuple[float | None, float | None, float | None]  # winner minus loser, % of scale
    separation: float | None
    tilt: Edges | None = None  # MIN_TILT_SPEECHES+ speeches with a baseline
    tilt_speeches: int = 0


@dataclass
class SpeakerTypeData:
    speeches: int
    tilt: Edges
    label: SpeakerTypeLabel
    similar: list[int] = field(default_factory=list)  # debater ids, nearest first


@dataclass
class CategoryData:
    judges: dict[int, JudgeFigures] = field(default_factory=dict)
    # Judges with enough ballots: mean of each figure.
    judge_field_average: Edges | None = None
    judge_field_spread: Edges | None = None
    judge_field_decides: tuple[float | None, float | None, float | None] = (None, None, None)
    judge_field_separation: float | None = None
    speaker_types: dict[int, SpeakerTypeData] = field(default_factory=dict)


# --- response models


class JudgeCategory(SQLModel):
    category: Category
    scale: int
    average: Metric
    spread: Metric  # standard deviation of their marks: how much of the scale they use
    decides: Metric  # winner minus loser, % of scale
    tilt: float | None = None  # marks beyond the scale's share of their overall gap


class JudgeCategories(SQLModel):
    ballots: int
    categories: list[JudgeCategory]
    separation: Metric | None = None  # 1 - mean pairwise correlation of the three categories
    tilt_speeches: int = 0  # speeches behind the tilt


class CategoryTilt(SQLModel):
    content: float
    style: float
    strategy: float


class SpeakerType(SQLModel):
    label: SpeakerTypeLabel
    speeches: int
    tilt: CategoryTilt
    similar: list[PersonRef]


# --- arithmetic


def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return sum(values) / len(values) if values else None


def _correlation(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def _counted(marks: Iterable[Mark]) -> list[Mark]:
    return [m for m in marks if m.position != int(SpeakerPosition.REPLY) and not m.discarded and not m.forfeit]


def _judge_figures(marks: list[Mark]) -> dict[int, JudgeFigures]:
    by_judge: dict[int, list[Mark]] = defaultdict(list)
    for m in marks:
        by_judge[m.judge_id].append(m)
    figures: dict[int, JudgeFigures] = {}
    for judge_id, judge_marks in by_judge.items():
        ballots: dict[int, list[Mark]] = defaultdict(list)
        for m in judge_marks:
            ballots[m.ballot_id].append(m)
        columns = [[m.values[i] for m in judge_marks] for i in range(3)]
        gaps: list[list[float]] = [[], [], []]
        for ballot in ballots.values():
            won = [m for m in ballot if m.side == m.winner]
            lost = [m for m in ballot if m.side != m.winner]
            if not won or not lost:
                continue  # a side with no marks: no gap to measure
            for i in range(3):
                gaps[i].append(
                    (sum(m.values[i] for m in won) / len(won) - sum(m.values[i] for m in lost) / len(lost))
                    / SCALES[CATEGORIES[i]]
                    * 100
                )
        separation = None
        if len(judge_marks) >= MIN_SEPARATION_MARKS:
            rs = [
                r
                for a, b in ((0, 1), (0, 2), (1, 2))
                if (r := _correlation(columns[a], columns[b])) is not None
            ]
            separation = 1 - sum(rs) / len(rs) if rs else None
        figures[judge_id] = JudgeFigures(
            ballots=len(ballots),
            average=tuple(sum(c) / len(c) for c in columns),  # type: ignore[arg-type]
            spread=tuple(pstdev(c) for c in columns),  # type: ignore[arg-type]
            decides=tuple(_mean(g) for g in gaps),  # type: ignore[arg-type]
            separation=separation,
        )
    return figures


def _scale_share(gaps: Edges) -> Edges:
    total = sum(gaps)
    return tuple(g - share * total for g, share in zip(gaps, SHARES))  # type: ignore[return-value]


def _judge_tilts(marks: list[Mark]) -> dict[int, tuple[Edges, int]]:
    """Per judge: mean gap to each speaker's other-judge baseline, less the scale's share."""
    total: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    own: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for m in marks:
        for acc in (total[m.debater_id], own[(m.debater_id, m.judge_id)]):
            for i in range(3):
                acc[i] += m.values[i]
            acc[3] += 1
    gaps: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for m in marks:
        t, o = total[m.debater_id], own[(m.debater_id, m.judge_id)]
        n = t[3] - o[3]
        if n < MIN_TILT_BASELINE:
            continue
        acc = gaps[m.judge_id]
        for i in range(3):
            acc[i] += m.values[i] - (t[i] - o[i]) / n
        acc[3] += 1
    return {
        j: (_scale_share(tuple(acc[i] / acc[3] for i in range(3))), int(acc[3]))  # type: ignore[arg-type]
        for j, acc in gaps.items()
    }


def _speaker_types(marks: list[Mark]) -> dict[int, SpeakerTypeData]:
    position_sums: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for m in marks:
        acc = position_sums[m.position]
        for i in range(3):
            acc[i] += m.values[i]
        acc[3] += 1
    position_means = {p: tuple(acc[i] / acc[3] for i in range(3)) for p, acc in position_sums.items()}
    residuals: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0])
    for m in marks:
        acc = residuals[m.debater_id]
        for i in range(3):
            acc[i] += m.values[i] - position_means[m.position][i]
        acc[3] += 1
    types: dict[int, SpeakerTypeData] = {}
    for debater_id, acc in residuals.items():
        n = int(acc[3])
        if n < MIN_TYPE_SPEECHES:
            continue
        tilt = _scale_share(tuple(acc[i] / n for i in range(3)))  # type: ignore[arg-type]
        top = max(range(3), key=lambda i: tilt[i])
        label: SpeakerTypeLabel = TYPE_LABELS[top] if tilt[top] >= TYPE_THRESHOLD else "All-rounder"
        types[debater_id] = SpeakerTypeData(speeches=n, tilt=tilt, label=label)

    # Nearest neighbours on the z-scored tilts.
    if len(types) > 1:
        ids = sorted(types)
        scales = []
        for i in range(3):
            column = [types[d].tilt[i] for d in ids]
            mean = sum(column) / len(column)
            scales.append((mean, pstdev(column) or 1.0))
        z = {d: tuple((types[d].tilt[i] - scales[i][0]) / scales[i][1] for i in range(3)) for d in ids}
        for d in ids:
            others = sorted(
                (sum((z[d][i] - z[o][i]) ** 2 for i in range(3)), o) for o in ids if o != d
            )
            types[d].similar = [o for _dist, o in others[:SIMILAR_COUNT]]
    return types


def build_category_data(marks: Iterable[Mark]) -> CategoryData:
    counted = _counted(marks)
    data = CategoryData(judges=_judge_figures(counted))
    prelim = [m for m in counted if not m.elimination]
    for judge_id, (tilt, n) in _judge_tilts(prelim).items():
        if judge_id in data.judges:
            data.judges[judge_id].tilt_speeches = n
            if n >= MIN_TILT_SPEECHES:
                data.judges[judge_id].tilt = tilt
    data.speaker_types = _speaker_types(prelim)
    qualified = [f for f in data.judges.values() if f.ballots >= MIN_JUDGE_BALLOTS]
    if qualified:
        data.judge_field_average = tuple(_mean(f.average[i] for f in qualified) for i in range(3))  # type: ignore[assignment]
        data.judge_field_spread = tuple(_mean(f.spread[i] for f in qualified) for i in range(3))  # type: ignore[assignment]
        data.judge_field_decides = tuple(  # type: ignore[assignment]
            _mean(f.decides[i] for f in qualified if f.decides[i] is not None) for i in range(3)
        )
        data.judge_field_separation = _mean(f.separation for f in qualified if f.separation is not None)
    return data


def _load(session: Session) -> CategoryData:
    rows = session.exec(
        select(
            SpeakerScore.debater_id,
            SpeakerScore.position,
            SpeakerScore.content,
            SpeakerScore.style,
            SpeakerScore.strategy,
            SpeakerScore.ballot_id,
            SpeakerScore.side,
            Ballot.judge_id,
            Ballot.winner,
            Ballot.discarded,
            Ballot.forfeit,
            Round.isElimination,
        )
        .join(Ballot, SpeakerScore.ballot_id == Ballot.id)
        .join(Debate, Ballot.debate_id == Debate.id)
        .join(Round, Debate.round_id == Round.id)
        .where(
            SpeakerScore.content.is_not(None),
            SpeakerScore.style.is_not(None),
            SpeakerScore.strategy.is_not(None),
        )
    ).all()
    return build_category_data(
        Mark(
            debater_id=debater_id, position=int(position), content=content, style=style, strategy=strategy,
            ballot_id=ballot_id, judge_id=judge_id, side=side.value, winner=winner.value,
            discarded=discarded, forfeit=forfeit, elimination=elimination,
        )
        for (debater_id, position, content, style, strategy, ballot_id, side, judge_id, winner, discarded,
             forfeit, elimination) in rows
    )


def category_data(session: Session) -> CategoryData:
    return cache.persisted(session, "categories", lambda: _load(session))


def judge_categories(data: CategoryData, judge_id: int) -> JudgeCategories | None:
    figures = data.judges.get(judge_id)
    if figures is None or figures.ballots < MIN_JUDGE_BALLOTS:
        return None
    avg_field = data.judge_field_average or (None, None, None)
    spread_field = data.judge_field_spread or (None, None, None)
    categories = [
        JudgeCategory(
            category=name,
            scale=SCALES[name],
            average=metric(figures.average[i], avg_field[i]),
            spread=metric(figures.spread[i], spread_field[i]),
            decides=metric(figures.decides[i], data.judge_field_decides[i], digits=1),
            tilt=None if figures.tilt is None else round(figures.tilt[i], 4),
        )
        for i, name in enumerate(CATEGORIES)
    ]
    separation = (
        None
        if figures.separation is None
        else metric(figures.separation, data.judge_field_separation)
    )
    return JudgeCategories(
        ballots=figures.ballots, categories=categories, separation=separation, tilt_speeches=figures.tilt_speeches
    )


def speaker_type(data: CategoryData, debater_id: int, people: dict[int, PersonRef]) -> SpeakerType | None:
    """`people` must carry the `similar` ids (see `similar_ids`), from one batched lookup."""
    found = data.speaker_types.get(debater_id)
    if found is None:
        return None
    return SpeakerType(
        label=found.label,
        speeches=found.speeches,
        tilt=CategoryTilt(**{name: round(found.tilt[i], 4) for i, name in enumerate(CATEGORIES)}),
        similar=[people[o] for o in found.similar if o in people],
    )


def similar_ids(data: CategoryData, debater_id: int) -> list[int]:
    found = data.speaker_types.get(debater_id)
    return list(found.similar) if found else []
