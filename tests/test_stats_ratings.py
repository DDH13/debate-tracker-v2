"""Elo-style ratings: `app/services/stats/ratings.py`."""

from datetime import date

import pytest

from app.services.stats import ratings
from app.services.stats.ratings import RatedBallot, RatedDebate, build_ratings


def debate(i: int, prop: int, opp: int, winner: str, *, tournament: int = 1, when: date | None = None,
           seq: int | None = None) -> RatedDebate:
    return RatedDebate(
        debate_id=i, tournament_id=tournament, date=when, round_seq=seq if seq is not None else i,
        prop_team_id=prop, opp_team_id=opp, winner=winner,
    )


def test_each_member_moves_seventeen_point_four_for_beating_a_thirty_point_favourite() -> None:
    assert ratings.expected(1500, 1530) == pytest.approx(0.457, abs=0.001)
    members = {1: [1, 2], 2: [3, 4]}
    out = build_ratings([debate(1, 1, 2, "prop")], members, initial={3: 1520, 4: 1540})  # team 2 at 1530
    for debater in (1, 2):
        assert out.debaters[debater].current == pytest.approx(1517.4, abs=0.05)
    assert out.debaters[3].current == pytest.approx(1520 - 17.4, abs=0.05)
    assert out.debaters[4].current == pytest.approx(1540 - 17.4, abs=0.05)
    assert out.debaters[1].upset_wins == 0  # 30 points is not an upset
    assert out.debaters[1].best_win.rating == 1530


def test_peak_best_win_upsets_and_opponents() -> None:
    members = {1: [1], 2: [2], 3: [3]}
    games = [
        debate(1, 1, 2, "prop"),  # 1 (1500) beats 2 (1600): an upset
        debate(2, 1, 3, "opp"),  # 1 then loses to 3 (1500)
    ]
    out = build_ratings(games, members, initial={2: 1600})
    one = out.debaters[1]
    assert one.debates == 2
    assert one.upset_wins == 1
    assert one.best_win is not None
    assert (one.best_win.team_id, one.best_win.debate_id, one.best_win.rating) == (2, 1, 1600)
    assert one.peak == pytest.approx(1500 + 32 * (1 - ratings.expected(1500, 1600)))
    assert one.peak > one.current
    assert one.peak_tournament_id == 1
    assert one.opponents == {1: 1550} and one.opponents_mean == 1550
    assert one.after == {1: one.current}
    assert out.debaters[3].best_win.team_id == 1
    assert out.debaters[3].upset_wins == 0  # 1 was only ~20 above
    # Both debates had a favourite (2, then 1), and both favourites lost.
    assert (out.favourite_debates, out.favourite_wins) == (2, 0)


def test_order_is_by_date_with_undated_tournaments_last() -> None:
    members = {1: [1], 2: [2]}
    # Tournament 5 is undated, tournament 7 dated: 7 is played first despite the higher id.
    out = build_ratings(
        [
            debate(1, 1, 2, "prop", tournament=5, when=None, seq=1),
            debate(2, 2, 1, "prop", tournament=7, when=date(2026, 3, 1), seq=1),
        ],
        members,
    )
    # Team 2 won first (even, +16), then lost as the favourite: its peak was in tournament 7.
    assert out.debaters[2].peak_tournament_id == 7
    assert out.debaters[2].peak == pytest.approx(1516)
    assert out.debaters[1].after[7] == pytest.approx(1484)
    assert out.debaters[1].after[5] > 1500


def test_provisional_percentile_and_judge_upsets() -> None:
    members = {1: [1], 2: [2]}
    games = [debate(i, 1, 2, "prop") for i in range(1, 16)]  # team 1 wins 15 straight
    ballots = [RatedBallot(judge_id=9, debate_id=i, winner="opp" if i % 3 == 0 else "prop") for i in range(1, 16)]
    out = build_ratings(games, members, ballots)
    assert out.rated == 2
    assert out.debaters[1].percentile == 75 and out.debaters[2].percentile == 25
    lopsided = out.judges[9]
    # Debates 1-2 start within 50 points; from debate 3 team 1 is the clear favourite.
    assert lopsided.ballots == 13
    assert lopsided.upsets == sum(1 for i in range(3, 16) if i % 3 == 0)
    assert out.upset_field == pytest.approx(lopsided.upsets / lopsided.ballots * 100)
    assert ratings.MIN_UPSET_BALLOTS == 15


def test_teams_without_members_and_undecided_debates_are_skipped() -> None:
    out = build_ratings([debate(1, 1, 2, "prop"), debate(2, 1, 3, "")], {1: [1], 3: [3]})
    assert out.debaters == {}
