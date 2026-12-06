import pytest
from fastapi.testclient import TestClient

from app.services.public_site import overview

from tests.helpers import build_tournament

API = "/api/v1/public"


def _setup(client: TestClient):
    first = build_tournament(client, teams=4, prelim_rounds=5, elim_rounds=2, slug="spring-cup")
    client.patch(f"/api/v1/tournaments/{first['tournament']['id']}", json={"date": "2025-04-01"})
    # Undated, but the year is in the name.
    second = build_tournament(client, teams=4, prelim_rounds=5, elim_rounds=1, slug="autumn-open-2026")
    school = client.post("/api/v1/institutions", json={"name": "Alpha College", "code": "AC"}).json()
    for data in (first, second):
        client.patch(f"/api/v1/teams/{data['teams'][0]['team']['id']}", json={"institution_id": school["id"]})
    return first, second, school


def test_overview_defaults_to_latest_season(anon_client: TestClient, client: TestClient) -> None:
    _setup(client)
    response = anon_client.get(f"{API}/overview")
    assert response.status_code == 200
    body = response.json()
    assert body["season"] == "2026"
    assert [s["season"] for s in body["seasons"]] == ["2026", "2025", "all"]
    assert [t["tournament"]["slug"] for t in body["tournaments"]] == ["autumn-open-2026"]
    assert body["tournaments"][0]["label"]


def test_overview_all_seasons_totals_and_break(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "MIN_SCHOOL_DEBATES", 10)
    first, _, school = _setup(client)
    body = client.get(f"{API}/overview", params={"season": "all"}).json()
    totals = body["totals"]
    assert totals["tournaments"] == 2
    # (5 prelims x 2 + 3 elim) + (5 prelims x 2 + 2 in a 4-team elim round)
    assert totals["debates"] == 25
    assert totals["debaters"] == 24
    assert totals["schools"] == 1
    assert totals["judges"] > 0
    assert 0 < totals["prop_wins"] + totals["opp_wins"] <= totals["debates"]
    assert totals["mean_speaker_score"] is not None and totals["mean_team_score"] is not None

    dated, undated = body["tournaments"]
    assert dated["tournament"]["slug"] == "spring-cup"  # dated first
    assert dated["breaking_teams"] == 4 and dated["break_wins"] == 0
    assert dated["champion"]["name"] == "Team 0"
    assert dated["breaking_team_score"] is not None

    assert 0 < len(body["top_speakers"]) <= 5
    averages = [s["average"] for s in body["top_speakers"]]
    assert averages == sorted(averages, reverse=True)
    assert body["top_schools"][0]["institution"]["id"] == school["id"]
    assert body["top_schools"][0]["titles"] == 1  # the second cup stops at semis


def test_overview_season_filter_and_validation(client: TestClient) -> None:
    _setup(client)
    body = client.get(f"{API}/overview", params={"season": "2025"}).json()
    assert [t["tournament"]["slug"] for t in body["tournaments"]] == ["spring-cup"]
    empty = client.get(f"{API}/overview", params={"season": "1999"}).json()
    assert empty["totals"]["tournaments"] == 0 and empty["tournaments"] == []
    assert client.get(f"{API}/overview", params={"season": "drop table"}).status_code == 422


def test_overview_with_no_tournaments(anon_client: TestClient) -> None:
    body = anon_client.get(f"{API}/overview").json()
    assert body["season"] == "all" and body["tournaments"] == [] and body["top_speakers"] == []
