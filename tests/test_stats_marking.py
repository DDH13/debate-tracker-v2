"""Judge-adjusted scores: the model in `app/services/stats/marking.py`."""

import pytest

from app.services.stats import marking
from app.services.stats.marking import Speech, fit_marking

# The explainer's toy grid: four speakers, three judges, no judge saw everyone.
TOY = {
    1: {1: 70, 2: 72},
    2: {1: 67, 3: 71},
    3: {2: 68, 3: 70},
    4: {1: 66, 2: 68},
}


def toy_speeches() -> list[Speech]:
    speeches = []
    ballot = 0
    for debater, marks in TOY.items():
        for judge, score in marks.items():
            ballot += 1
            speeches.append(
                Speech(debater_id=debater, judge_id=judge, ballot_id=ballot, debate_id=ballot, position=1, score=score)
            )
    return speeches


def test_toy_grid_without_shrinkage_recovers_offsets_and_adjusted_averages() -> None:
    model = fit_marking(toy_speeches(), judge_prior=0, speaker_prior=0)
    offsets = {j: round(m.offset, 2) for j, m in model.judges.items()}
    assert offsets == {1: -2.0, 2: 0.0, 3: 2.0}
    adjusted = {d: round(m.adjusted, 2) for d, m in model.debaters.items()}
    assert adjusted == {1: 72.0, 2: 69.0, 3: 68.0, 4: 68.0}
    # Luck is raw minus adjusted: speaker 4 drew the strict judge 1, speaker 3 the generous judge 3.
    assert model.debaters[4].luck == pytest.approx(-1.0, abs=0.01)
    assert model.debaters[3].luck == pytest.approx(1.0, abs=0.01)
    assert model.debaters[1].raw == 71.0


def test_shrinkage_pulls_a_one_ballot_judge_towards_zero() -> None:
    speeches = []
    ballot = 0
    for debater in range(1, 7):
        for judge in (1, 2):
            for _ in range(5):
                ballot += 1
                speeches.append(Speech(debater, judge, ballot, ballot, 1, 70.0 + debater * 0.1))
    ballot += 1
    speeches.append(Speech(1, 9, ballot, ballot, 1, 75.1))  # one ballot, five marks above
    free = fit_marking(speeches, judge_prior=0, speaker_prior=0)
    shrunk = fit_marking(speeches)
    # Five marks above, re-centred over the three judges: 5 - 5 / 3.
    assert free.judges[9].offset == pytest.approx(10 / 3, abs=0.01)
    assert 0 < shrunk.judges[9].offset < 1
    assert shrunk.judges[9].ballots == 1
    # Offsets are centred on the average judge.
    assert sum(j.offset for j in shrunk.judges.values()) == pytest.approx(0, abs=1e-9)


def test_panel_marks_average_into_one_speech() -> None:
    speeches = [Speech(1, 1, 1, 10, 1, 70.0), Speech(1, 2, 2, 10, 1, 72.0), Speech(1, 1, 3, 11, 1, 71.0)]
    model = fit_marking(speeches)
    assert model.debaters[1].speeches == 2
    assert model.debaters[1].raw == pytest.approx((71 + 71) / 2)


def test_an_iron_speakers_two_positions_count_as_one_round() -> None:
    speeches = [Speech(1, 1, 1, 10, 2, 70.0), Speech(1, 1, 1, 10, 3, 72.0)]
    model = fit_marking(speeches)
    assert model.debaters[1].speeches == 1
    assert model.debaters[1].raw == pytest.approx(71.0)


def test_adjusted_rank_needs_six_speeches() -> None:
    model = fit_marking(toy_speeches())
    assert all(d.rank is None and d.percentile is None for d in model.debaters.values())
    assert model.adjusted_field is None and model.ranked == 0


def _stretch_grid(factor: float) -> list[Speech]:
    """Twelve speakers of different levels, each marked at their level by six steady judges,
    and seven times by judge 99, who marks 70 + factor x (level - 70)."""
    speeches = []
    ballot = 0
    for debater in range(1, 13):
        level = 66 + debater * 0.7
        for judge in range(1, 7):
            ballot += 1
            speeches.append(Speech(debater, judge, ballot, ballot, 1, level))
        for _ in range(7):
            ballot += 1
            speeches.append(Speech(debater, 99, ballot, ballot, 1, 70 + factor * (level - 70)))
    return speeches


def test_stretch_is_the_slope_on_the_other_judges_baseline() -> None:
    model = fit_marking(_stretch_grid(2.0))
    assert model.judges[99].stretch_speeches == 84
    assert model.judges[99].stretch == pytest.approx(2.0)
    assert model.judges[1].stretch is None  # 12 speeches: below the minimum
    assert model.stretch_field == pytest.approx(2.0)


def test_stretch_needs_sixty_speeches() -> None:
    speeches = [s for s in _stretch_grid(2.0) if not (s.judge_id == 99 and s.debater_id > 8)]
    model = fit_marking(speeches)
    assert model.judges[99].stretch_speeches == 56
    assert model.judges[99].stretch is None
    assert model.stretch_field is None
    assert marking.MIN_STRETCH_SPEECHES == 60
