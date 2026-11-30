"""Results data: relaxed score sheets, the winner rule, the attention flags and the editor."""

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import DebaterProfile
from tests.helpers import _build_debate_scaffold, _full_score_sheet, assert_constant_queries, build_tournament

ADMIN = "/api/v1/admin"
API = "/api/v1"


def _row(debater: dict, side: str, position: int, score: float = 75.0) -> dict:
    return {"debater_id": debater["id"], "side": side, "position": position, "final_score": score}


def _ballot(client: TestClient, debate_id: int, judge_id: int, winner: str, scores=None):
    return client.post(
        f"{API}/debates/{debate_id}/ballots",
        json={"judge_id": judge_id, "winner": winner, "scores": scores},
    )


def test_partial_and_iron_sheets_are_accepted(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    debate_id = s["debate"]["id"]
    p, o = s["prop_debaters"], s["opp_debaters"]
    partial = [_row(p[0], "prop", 1), _row(o[0], "opp", 1)]
    assert _ballot(client, debate_id, s["judges"][0]["id"], "prop", partial).status_code == 201
    # Iron speech: one debater in positions 1 and 3, no reply.
    iron = [
        _row(p[0], "prop", 1), _row(p[1], "prop", 2), _row(p[0], "prop", 3),
        _row(o[0], "opp", 1), _row(o[1], "opp", 2), _row(o[2], "opp", 3),
    ]
    resp = _ballot(client, debate_id, s["judges"][1]["id"], "opp", iron)
    assert resp.status_code == 201, resp.text
    assert len(resp.json()["scores"]) == 6
    empty = _ballot(client, debate_id, s["judges"][2]["id"], "opp", [])
    assert empty.status_code == 201


def test_duplicate_position_and_off_team_debater_are_422(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    debate_id = s["debate"]["id"]
    p, o = s["prop_debaters"], s["opp_debaters"]
    dup = [_row(p[0], "prop", 1), _row(p[1], "prop", 1)]
    resp = _ballot(client, debate_id, s["judges"][0]["id"], "prop", dup)
    assert resp.status_code == 422
    assert "Duplicate" in resp.json()["detail"]
    off = [_row(o[0], "prop", 1)]
    resp = _ballot(client, debate_id, s["judges"][0]["id"], "prop", off)
    assert resp.status_code == 422
    assert "not a member" in resp.json()["detail"]
    # Nothing was left behind by the failed attempts.
    assert client.get(f"{API}/debates/{debate_id}/ballots").json() == []


def test_upsert_creates_then_replaces_a_ballot(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    debate_id, judge_id = s["debate"]["id"], s["judges"][0]["id"]
    p, o = s["prop_debaters"], s["opp_debaters"]
    url = f"{ADMIN}/debates/{debate_id}/ballots/{judge_id}"
    first = client.put(url, json={"winner": "prop", "scores": [_row(p[0], "prop", 1)]})
    assert first.status_code == 200, first.text
    sheet = first.json()
    assert sheet["winner"] == "prop"
    assert len(sheet["ballots"]) == 1 and len(sheet["ballots"][0]["scores"]) == 1
    ballot_id = sheet["ballots"][0]["id"]

    second = client.put(
        url, json={"winner": "opp", "scores": _full_score_sheet(p, o)}
    ).json()
    assert second["winner"] == "opp"
    assert len(second["ballots"]) == 1 and second["ballots"][0]["id"] == ballot_id
    assert len(second["ballots"][0]["scores"]) == 8
    assert {t["id"] for t in (second["prop"], second["opp"])} == {
        s["prop_team"]["id"], s["opp_team"]["id"]
    }
    assert len(second["prop"]["members"]) == 3
    assert [x["judge_id"] for x in second["panel"]] == [j["id"] for j in s["judges"]]

    # A judge off the panel is a 422, and a bad sheet leaves the stored one alone.
    outsider = client.post(f"{API}/judges", json={"full_name": "Outsider"}).json()
    assert client.put(
        f"{ADMIN}/debates/{debate_id}/ballots/{outsider['id']}", json={"winner": "prop"}
    ).status_code == 422
    bad = client.put(url, json={"winner": "prop", "scores": [_row(o[0], "prop", 1)]})
    assert bad.status_code == 422
    kept = client.get(f"{ADMIN}/debates/{debate_id}/sheet").json()
    assert len(kept["ballots"][0]["scores"]) == 8


def test_winner_clears_on_tie_and_after_deleting_last_ballot(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    debate_id = s["debate"]["id"]
    j = s["judges"]
    ids = [_ballot(client, debate_id, j[i]["id"], w).json()["id"] for i, w in enumerate(["prop", "prop"])]
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "prop"
    third = _ballot(client, debate_id, j[2]["id"], "opp").json()["id"]
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "prop"
    client.patch(f"{API}/ballots/{ids[0]}", json={"winner": "opp"})
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "opp"
    client.delete(f"{API}/ballots/{ids[0]}")
    client.patch(f"{API}/ballots/{ids[1]}", json={"discarded": True})
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "opp"  # third alone
    client.delete(f"{API}/ballots/{third}")
    client.delete(f"{API}/ballots/{ids[1]}")
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] is None


def test_tie_clears_winner(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    debate_id = s["debate"]["id"]
    a = _ballot(client, debate_id, s["judges"][0]["id"], "prop").json()
    _ballot(client, debate_id, s["judges"][1]["id"], "prop")
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "prop"
    client.patch(f"{API}/ballots/{a['id']}", json={"winner": "opp"})
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] is None


def test_chair_breaks_a_split_tie(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    tid, debate_id = s["tournament"]["id"], s["debate"]["id"]
    chair = client.post(f"{API}/judges", json={"full_name": "Chair"}).json()
    added = client.post(f"{API}/debates/{debate_id}/judges", json={"judge_id": chair["id"], "is_chair": True})
    assert added.status_code == 201
    _ballot(client, debate_id, s["judges"][0]["id"], "prop")
    chair_ballot = _ballot(client, debate_id, chair["id"], "opp").json()
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "opp"
    flags = _flags_by_debate(client, tid)[debate_id]
    assert "split_tie" not in flags and "no_winner" not in flags
    # A discarded chair ballot doesn't count: the panellist's is then the majority.
    client.patch(f"{API}/ballots/{chair_ballot['id']}", json={"discarded": True})
    assert client.get(f"{API}/debates/{debate_id}").json()["winner"] == "prop"


def test_manual_winner_only_without_counted_ballots(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    debate_id = s["debate"]["id"]
    assert client.patch(f"{API}/debates/{debate_id}", json={"winner": "opp"}).status_code == 200
    ballot = _ballot(client, debate_id, s["judges"][0]["id"], "prop").json()
    blocked = client.patch(f"{API}/debates/{debate_id}", json={"winner": "opp"})
    assert blocked.status_code == 409
    assert "follows the ballots" in blocked.json()["detail"]
    # A discarded ballot doesn't count, so the hand-set winner is allowed again.
    client.patch(f"{API}/ballots/{ballot['id']}", json={"discarded": True})
    assert client.patch(f"{API}/debates/{debate_id}", json={"winner": "opp"}).status_code == 200
    # Room edits never trip the rule.
    client.patch(f"{API}/ballots/{ballot['id']}", json={"discarded": False})
    assert client.patch(f"{API}/debates/{debate_id}", json={"room": "R1"}).status_code == 200


def _flags_by_debate(client: TestClient, tournament_id: int) -> dict[int, list[str]]:
    data = client.get(f"{ADMIN}/tournaments/{tournament_id}/debates").json()
    return {d["id"]: d["flags"] for r in data["rounds"] for d in r["debates"]}


def test_overview_flags_and_attention(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    tid, debate_id = s["tournament"]["id"], s["debate"]["id"]
    j = s["judges"]
    p, o = s["prop_debaters"], s["opp_debaters"]
    flags = _flags_by_debate(client, tid)[debate_id]
    assert set(flags) == {"no_winner", "no_ballots"}

    _ballot(client, debate_id, j[0]["id"], "prop", [_row(p[0], "prop", 1)])
    assert set(_flags_by_debate(client, tid)[debate_id]) == {"scores_missing"}
    _ballot(client, debate_id, j[1]["id"], "opp", _full_score_sheet(p, o))
    assert set(_flags_by_debate(client, tid)[debate_id]) == {"no_winner", "split_tie", "scores_missing"}
    client.put(
        f"{ADMIN}/debates/{debate_id}/ballots/{j[0]['id']}",
        json={"winner": "prop", "scores": _full_score_sheet(p, o)},
    )
    client.put(
        f"{ADMIN}/debates/{debate_id}/ballots/{j[1]['id']}",
        json={"winner": "prop", "scores": _full_score_sheet(p, o)},
    )
    assert _flags_by_debate(client, tid)[debate_id] == []

    # The home list reads the stored data: flagged until fixed, gone once fixed.
    other = client.post(f"{API}/tournaments", json={"name": "Empty", "slug": "empty"}).json()
    rnd = client.post(f"{API}/tournaments/{other['id']}/rounds", json={"seq": 1}).json()
    ta = client.post(f"{API}/tournaments/{other['id']}/teams", json={"name": "A"}).json()
    tb = client.post(f"{API}/tournaments/{other['id']}/teams", json={"name": "B"}).json()
    client.post(f"{API}/rounds/{rnd['id']}/debates", json={"prop_team_id": ta["id"], "opp_team_id": tb["id"]})
    rows = client.get(f"{ADMIN}/results/attention").json()
    assert [r["tournament"]["id"] for r in rows] == [other["id"]]
    assert rows[0]["flagged"] == 1 and rows[0]["counts"]["no_panel"] == 1
    assert rows[0]["counts"]["no_winner"] == 1

    overview = client.get(f"{ADMIN}/tournaments/{tid}/debates").json()
    assert overview["flagged"] == 0 and overview["debates"] == 1
    assert overview["rounds"][0]["debates"][0]["panel_size"] == 3


def test_scoreless_elim_ballots_are_not_flagged(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    tid, debate_id = s["tournament"]["id"], s["debate"]["id"]
    resp = client.patch(f"{API}/rounds/{s['round']['id']}", json={"isElimination": True})
    assert resp.status_code == 200, resp.text
    for judge in s["judges"]:
        assert _ballot(client, debate_id, judge["id"], "prop").status_code == 201
    assert _flags_by_debate(client, tid)[debate_id] == []
    assert client.get(f"{ADMIN}/results/attention").json() == []
    # A partial sheet in an elim isn't flagged either.
    p = s["prop_debaters"]
    client.put(
        f"{ADMIN}/debates/{debate_id}/ballots/{s['judges'][0]['id']}",
        json={"winner": "prop", "scores": [_row(p[0], "prop", 1)]},
    )
    assert _flags_by_debate(client, tid)[debate_id] == []


def test_forfeit_ballots_are_not_flagged_for_scores(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    tid, debate_id = s["tournament"]["id"], s["debate"]["id"]
    resp = client.put(
        f"{ADMIN}/debates/{debate_id}/ballots/{s['judges'][0]['id']}",
        json={"winner": "opp", "forfeit": True, "scores": []},
    )
    assert resp.status_code == 200, resp.text
    assert _flags_by_debate(client, tid)[debate_id] == []
    assert client.get(f"{ADMIN}/results/attention").json() == []
    # The same empty sheet without the forfeit mark is still missing scores.
    client.put(
        f"{ADMIN}/debates/{debate_id}/ballots/{s['judges'][0]['id']}",
        json={"winner": "opp", "forfeit": False, "scores": []},
    )
    assert _flags_by_debate(client, tid)[debate_id] == ["scores_missing"]


def test_overview_and_attention_query_counts_are_constant(client: TestClient, session: Session) -> None:
    assert_constant_queries(client, session, lambda d: f"{ADMIN}/tournaments/{d['tournament']['id']}/debates", tag="-ov")
    assert_constant_queries(client, session, lambda d: f"{ADMIN}/results/attention", tag="-at")


def test_sheet_query_count_is_constant(client: TestClient, session: Session) -> None:
    assert_constant_queries(
        client,
        session,
        lambda d: f"{ADMIN}/debates/{d['prelim_rounds'][0]['debates'][0]['debate']['id']}/sheet",
        tag="-sh",
    )


def test_delete_info_counts_and_profile_cleanup(client: TestClient, session: Session) -> None:
    built = build_tournament(client, teams=4, prelim_rounds=2, elim_rounds=0, slug="gone-cup")
    tid = built["tournament"]["id"]
    info = client.get(f"{ADMIN}/tournaments/{tid}/delete-info").json()
    assert info == {"teams": 4, "rounds": 2, "debates": 4, "ballots": 12, "speaker_scores": 96}
    assert client.get(f"{ADMIN}/tournaments/999999/delete-info").status_code == 404

    debater_id = built["teams"][0]["debaters"][0]["id"]
    session.add(DebaterProfile(debater_id=debater_id))
    session.commit()
    assert client.delete(f"{API}/tournaments/{tid}").status_code == 204
    session.expire_all()
    assert session.exec(select(DebaterProfile).where(DebaterProfile.debater_id == debater_id)).first() is None
    assert client.get(f"{ADMIN}/tournaments/{tid}/delete-info").status_code == 404


def test_admin_judge_list_searches_by_name(client: TestClient) -> None:
    for name in ("Amara Perera", "Kamal Silva"):
        client.post(f"{API}/judges", json={"full_name": name})
    hits = client.get(f"{ADMIN}/judges", params={"q": "amara"}).json()
    assert [j["full_name"] for j in hits] == ["Amara Perera"]
    assert len(client.get(f"{ADMIN}/judges", params={"q": "  "}).json()) == 2


def test_tournament_teams_list_members_with_constant_queries(client: TestClient, session: Session) -> None:
    built = build_tournament(client, teams=4, prelim_rounds=2, elim_rounds=0, slug="teams-cup")
    rows = client.get(f"{ADMIN}/tournaments/{built['tournament']['id']}/teams").json()
    assert len(rows) == 4
    assert all(len(r["members"]) == 3 and r["debates"] == 2 for r in rows)
    assert client.get(f"{ADMIN}/tournaments/999999/teams").status_code == 404
    assert_constant_queries(
        client, session, lambda d: f"{ADMIN}/tournaments/{d['tournament']['id']}/teams", tag="-tm"
    )


def test_delete_team_in_a_debate_is_409(client: TestClient) -> None:
    s = _build_debate_scaffold(client)
    team_id = s["prop_team"]["id"]
    blocked = client.delete(f"{API}/teams/{team_id}")
    assert blocked.status_code == 409
    assert "delete those first" in blocked.json()["detail"]
    client.delete(f"{API}/debates/{s['debate']['id']}")
    assert client.delete(f"{API}/teams/{team_id}").status_code == 204
