from fastapi.testclient import TestClient
from sqlmodel import Session

from tests.helpers import assert_constant_queries, build_tournament

API = "/api/v1"


def _built(client: TestClient):
    return build_tournament(client, teams=4, prelim_rounds=3, elim_rounds=2, slug="deb-cup")


def test_debater_page_own_history_and_summary(client: TestClient) -> None:
    data = _built(client)
    star = data["teams"][0]["debaters"][0]
    page = client.get(f"{API}/public/debaters/{star['id']}").json()

    assert page["debater"] == {"id": star["id"], "name": "Team 0 Speaker 0"}
    assert page["institution"] is None
    assert page["profile_computed_at"] is None  # /stats/refresh never ran: not a 404

    summary = page["summary"]
    assert summary["tournaments"] == 1
    assert summary["debates"] == 3 + 2
    assert summary["prelim"] == {"wins": 3, "losses": 0, "rate": 100.0}
    assert summary["elim"] == {"wins": 2, "losses": 0, "rate": 100.0}
    # Debater 0 speaks first (76.0 on every ballot): the tab score is that, prelims only.
    assert summary["average"]["value"] == 76.0
    assert summary["average"]["field_mean"] is None  # no materialized profiles yet
    assert summary["speeches"] == 3
    assert summary["speaker_rank"] is None
    assert summary["sides"]["prop"]["wins"] + summary["sides"]["opp"]["wins"] == 5

    (row,) = page["tournaments"]
    assert row["team"]["name"] == "Team 0"
    assert [p["name"] for p in row["partners"]] == ["Team 0 Speaker 1", "Team 0 Speaker 2"]
    assert row["finish"] == "champion"
    assert row["rank"] == 1 and row["team_rank"] == 1
    assert row["teams"] == 4

    speeches = page["speeches"]
    assert len(speeches) == 2 * (3 + 2)  # first speaker and reply in each of five debates
    assert speeches[0]["round"]["seq"] == 5  # newest first
    assert all(s["won"] is True for s in speeches)
    assert all(s["margin"] is not None and s["opponent"]["name"] for s in speeches)
    assert speeches[-1]["motion"] == "Motion 1"

    cells = {(c["side"], c["position"]): c for c in page["positions"]}
    assert len(cells) == 8
    assert cells[("prop", 1)]["count"] + cells[("opp", 1)]["count"] == 3  # prelims only
    assert [p["debater"]["name"] for p in page["partners"]] == ["Team 0 Speaker 1", "Team 0 Speaker 2"]


def test_debater_page_uses_profile_after_refresh(client: TestClient) -> None:
    data = _built(client)
    star = data["teams"][0]["debaters"][0]
    client.post(f"{API}/stats/refresh")
    page = client.get(f"{API}/public/debaters/{star['id']}").json()
    assert page["profile_computed_at"] is not None
    avg = page["summary"]["average"]
    assert avg["field_mean"] is not None and avg["delta"] is not None
    assert avg["percentile"] is not None
    assert page["summary"]["speaker_rank"] == 1


def test_debater_page_without_history_and_404(client: TestClient) -> None:
    debater = client.post(f"{API}/debaters", json={"full_name": "Nobody"}).json()
    page = client.get(f"{API}/public/debaters/{debater['id']}").json()
    assert page["tournaments"] == [] and page["speeches"] == []
    assert page["summary"]["average"]["value"] is None
    assert client.get(f"{API}/public/debaters/99999").status_code == 404


def test_debater_page_has_no_personal_fields(client: TestClient) -> None:
    debater = client.post(
        f"{API}/debaters", json={"full_name": "Private", "email": "p@secret.example", "phone": "0771112222"}
    ).json()
    text = client.get(f"{API}/public/debaters/{debater['id']}").text
    assert "secret.example" not in text and "0771112222" not in text


def test_debater_page_query_count_is_constant(client: TestClient, session: Session) -> None:
    assert_constant_queries(
        client, session, lambda d: f"{API}/public/debaters/{d['teams'][0]['debaters'][0]['id']}"
    )


def test_category_curve_and_percentile_helpers() -> None:
    from app.services.public_site import field

    assert field.category_curve([28.0] * 5, 40) is None  # too few debaters for a shape
    values = [24 + (i % 13) * 0.5 for i in range(200)]
    curve = field.category_curve(values, 40)
    assert curve is not None and curve.debaters == 200
    assert len(curve.x) == len(curve.density) == field.CURVE_POINTS
    assert 0 <= curve.x[0] < min(values) and max(values) < curve.x[-1] <= 40
    # A density: integrates to about one over the axis.
    step = curve.x[1] - curve.x[0]
    assert abs(sum(curve.density) * step - 1) < 0.05

    ordered = [1.0, 2.0, 2.0, 3.0]
    assert field.percentile_in(ordered, 0.5) == 0
    assert field.percentile_in(ordered, 2.0) == 50  # one below, two ties counted half
    assert field.percentile_in(ordered, 9.0) == 100


def test_debater_categories_carry_curves_after_refresh(client: TestClient) -> None:
    data = build_tournament(client, teams=4, prelim_rounds=3, elim_rounds=2, slug="curve-cup", categories=True)
    star = data["teams"][0]["debaters"][0]
    client.post(f"{API}/stats/refresh")
    after = client.get(f"{API}/public/debaters/{star['id']}").json()["categories"]
    # Twelve debaters is below the curve minimum, but the percentile is still placed.
    assert after["curves"] == {"content": None, "style": None, "strategy": None}
    assert after["averages"]["content"]["percentile"] is not None


def test_debater_page_adjusted_average_rating_and_speaker_type(client: TestClient) -> None:
    few = build_tournament(client, teams=4, prelim_rounds=3, elim_rounds=1, slug="few-cup")
    debater = few["teams"][0]["debaters"][0]
    page = client.get(f"{API}/public/debaters/{debater['id']}").json()
    summary = page["summary"]
    # Three prelim speeches: below the adjusted average's minimum of six.
    assert summary["adjusted_average"]["value"] is None and summary["judge_luck"] is None
    rating = summary["rating"]
    assert rating["debates"] == 4 and rating["provisional"] is True
    assert rating["current"] > 1500  # team 0 wins every debate
    assert rating["peak"] == rating["current"] and rating["peak_tournament"]["id"] == few["tournament"]["id"]
    assert rating["best_win"]["team"]["name"].startswith("Team ")
    assert rating["opponents"]["value"] is not None
    assert page["tournaments"][0]["rating_after"] == rating["current"]
    assert page["tournaments"][0]["opponents_rating"] is not None
    assert page["categories"]["speaker_type"] is None

    many = build_tournament(client, teams=4, prelim_rounds=6, elim_rounds=1, slug="many-cup")
    debater = many["teams"][3]["debaters"][1]
    summary = client.get(f"{API}/public/debaters/{debater['id']}").json()["summary"]
    assert summary["adjusted_average"]["value"] is not None
    assert summary["adjusted_average"]["field_mean"] is not None
    assert summary["judge_luck"] is not None
    assert summary["adjusted_rank"] is not None and summary["adjusted_ranked"] >= 12


def test_debater_without_debates_has_no_rating(client: TestClient) -> None:
    debater = client.post(f"{API}/debaters", json={"full_name": "Unrated"}).json()
    page = client.get(f"{API}/public/debaters/{debater['id']}").json()
    assert page["summary"]["rating"] is None
    assert page["summary"]["adjusted_average"]["value"] is None
