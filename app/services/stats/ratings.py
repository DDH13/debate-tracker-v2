"""Elo-style debater ratings from who beat whom, and each judge's upset rate.

Every debater starts at `START`. A team's rating is the mean of its members' ratings, so
ratings carry across tournaments when teams re-form. Decided debates are walked in order:
tournament date (undated last), tournament id, round `seq`, debate id; elimination rounds count
like any other. Debates with a forfeit ballot are skipped, since a walkover says nothing about
strength. For each debate

    expected(prop) = 1 / (1 + 10 ** ((opp - prop) / 400))

and every member of each team moves by `K * (result - expected)` (1 for a win, 0 for a loss),
the other team's members by the opposite amount.

From the walk:
- per debater: current and peak rating, rating after each tournament, mean pre-debate rating of
  the teams they faced (per tournament and overall), best win (the highest-rated team beaten)
  and upset wins (beating a team `UPSET_GAP`+ points higher);
- per judge: ballots in rooms whose teams were `UPSET_GAP`+ apart before the debate, and how
  many of those went to the lower-rated team. Unlike dissent this works in single-judge rooms.

Pure (`build_ratings`) plus one loader (`ratings`), cached like the category figures.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from sqlmodel import Session, select

from app.models import Ballot, Debate, Round, TeamMember, Tournament
from app.services.public_site import cache

START = 1500.0
K = 32.0
UPSET_GAP = 50.0  # rating points between the teams for a favourite / an upset
PROVISIONAL_DEBATES = 15  # a rating is provisional below this many rated debates
MIN_UPSET_BALLOTS = 15  # judge's ballots in lopsided rooms before an upset rate is shown


@dataclass(frozen=True)
class RatedDebate:
    debate_id: int
    tournament_id: int
    date: date | None
    round_seq: int
    prop_team_id: int
    opp_team_id: int
    winner: str  # "prop" / "opp"


@dataclass(frozen=True)
class RatedBallot:
    judge_id: int
    debate_id: int
    winner: str


@dataclass
class BestWin:
    debate_id: int
    team_id: int  # the team beaten
    tournament_id: int
    rating: float  # its rating going into the debate


@dataclass
class DebaterRatings:
    current: float = START
    peak: float = START
    peak_tournament_id: int | None = None
    debates: int = 0
    upset_wins: int = 0
    best_win: BestWin | None = None
    after: dict[int, float] = field(default_factory=dict)  # tournament id -> rating after it
    opponents: dict[int, float] = field(default_factory=dict)  # tournament id -> mean opponent rating
    opponents_mean: float | None = None
    percentile: float | None = None  # of current rating, among non-provisional debaters


@dataclass
class JudgeUpsetCounts:
    ballots: int = 0  # ballots in rooms UPSET_GAP+ apart
    upsets: int = 0  # of those, votes for the lower-rated team


@dataclass
class Ratings:
    debaters: dict[int, DebaterRatings] = field(default_factory=dict)
    judges: dict[int, JudgeUpsetCounts] = field(default_factory=dict)
    opponents_field: float | None = None  # mean opponents' rating, non-provisional debaters
    upset_field: float | None = None  # % of all lopsided-room ballots that went to the underdog
    rated: int = 0  # non-provisional debaters
    favourite_debates: int = 0  # rated debates with a higher-rated team
    favourite_wins: int = 0  # of those, won by the higher-rated team


def expected(rating: float, other: float) -> float:
    return 1 / (1 + 10 ** ((other - rating) / 400))


def _percentile_in(ordered: list[float], value: float) -> float:
    below = bisect_left(ordered, value)
    return (below + (bisect_right(ordered, value) - below) / 2) / len(ordered) * 100


def build_ratings(
    debates: Iterable[RatedDebate],
    members: dict[int, list[int]],
    ballots: Iterable[RatedBallot] = (),
    *,
    k: float = K,
    initial: dict[int, float] | None = None,  # starting ratings other than START (tests)
) -> Ratings:
    ordered = sorted(
        debates,
        key=lambda d: (d.date is None, d.date or date.min, d.tournament_id, d.round_seq, d.debate_id),
    )
    out = Ratings()
    rating: dict[int, float] = defaultdict(lambda: START, initial or {})
    opp_sums: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0])
    pre: dict[int, tuple[float, float]] = {}  # debate id -> (prop, opp) rating going in

    for d in ordered:
        prop, opp = members.get(d.prop_team_id, []), members.get(d.opp_team_id, [])
        if not prop or not opp or d.winner not in ("prop", "opp"):
            continue
        r_prop = sum(rating[m] for m in prop) / len(prop)
        r_opp = sum(rating[m] for m in opp) / len(opp)
        pre[d.debate_id] = (r_prop, r_opp)
        if r_prop != r_opp:
            out.favourite_debates += 1
            if (r_prop > r_opp) == (d.winner == "prop"):
                out.favourite_wins += 1
        change = k * ((1.0 if d.winner == "prop" else 0.0) - expected(r_prop, r_opp))
        for team, own, other, sign, won, other_team in (
            (prop, r_prop, r_opp, 1, d.winner == "prop", d.opp_team_id),
            (opp, r_opp, r_prop, -1, d.winner == "opp", d.prop_team_id),
        ):
            for m in team:
                rating[m] += sign * change
                stats = out.debaters.setdefault(m, DebaterRatings())
                stats.debates += 1
                stats.current = rating[m]
                stats.after[d.tournament_id] = rating[m]
                if stats.debates == 1 or rating[m] > stats.peak:
                    stats.peak, stats.peak_tournament_id = rating[m], d.tournament_id
                acc = opp_sums[(m, d.tournament_id)]
                acc[0] += other
                acc[1] += 1
                if won:
                    if other - own >= UPSET_GAP:
                        stats.upset_wins += 1
                    if stats.best_win is None or other > stats.best_win.rating:
                        stats.best_win = BestWin(
                            debate_id=d.debate_id, team_id=other_team, tournament_id=d.tournament_id, rating=other
                        )

    totals: dict[int, list[float]] = defaultdict(lambda: [0.0, 0])
    for (m, tid), (s, n) in opp_sums.items():
        out.debaters[m].opponents[tid] = s / n
        totals[m][0] += s
        totals[m][1] += n
    for m, (s, n) in totals.items():
        out.debaters[m].opponents_mean = s / n

    settled = [d for d in out.debaters.values() if d.debates >= PROVISIONAL_DEBATES]
    out.rated = len(settled)
    if settled:
        currents = sorted(d.current for d in settled)
        for d in settled:
            d.percentile = _percentile_in(currents, d.current)
        out.opponents_field = sum(d.opponents_mean for d in settled if d.opponents_mean is not None) / len(settled)

    lopsided = upsets = 0
    for b in ballots:
        ratings_in = pre.get(b.debate_id)
        if ratings_in is None or abs(ratings_in[0] - ratings_in[1]) < UPSET_GAP:
            continue
        underdog = "prop" if ratings_in[0] < ratings_in[1] else "opp"
        counts = out.judges.setdefault(b.judge_id, JudgeUpsetCounts())
        counts.ballots += 1
        lopsided += 1
        if b.winner == underdog:
            counts.upsets += 1
            upsets += 1
    out.upset_field = upsets / lopsided * 100 if lopsided else None
    return out


def _load(session: Session) -> Ratings:
    forfeited = select(Ballot.debate_id).where(Ballot.forfeit == True)  # noqa: E712
    debates = session.exec(
        select(
            Debate.id, Round.tournament_id, Tournament.date, Round.seq, Debate.prop_team_id,
            Debate.opp_team_id, Debate.winner,
        )
        .join(Round, Debate.round_id == Round.id)
        .join(Tournament, Round.tournament_id == Tournament.id)
        .where(Debate.winner.is_not(None), Debate.id.not_in(forfeited))
    ).all()
    members: dict[int, list[int]] = defaultdict(list)
    for team_id, debater_id in session.exec(
        select(TeamMember.team_id, TeamMember.debater_id).order_by(TeamMember.id)
    ).all():
        members[team_id].append(debater_id)
    ballots = session.exec(
        select(Ballot.judge_id, Ballot.debate_id, Ballot.winner).where(
            Ballot.discarded == False, Ballot.forfeit == False  # noqa: E712
        )
    ).all()
    return build_ratings(
        (
            RatedDebate(
                debate_id=i, tournament_id=t, date=d, round_seq=seq, prop_team_id=p, opp_team_id=o,
                winner=w.value,
            )
            for i, t, d, seq, p, o, w in debates
        ),
        dict(members),
        (RatedBallot(judge_id=j, debate_id=d, winner=w.value) for j, d, w in ballots),
    )


def ratings(session: Session) -> Ratings:
    return cache.persisted(session, "ratings", lambda: _load(session))
