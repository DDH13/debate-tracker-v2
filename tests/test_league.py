from datetime import date

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import Debate, Debater, Institution, LeagueHost, LeagueResult, Round, Side, Team, TeamMember, Tournament
from app.services.league import hosting_points
from tests.helpers import build_tournament, count_queries

API = "/api/v1"
ADMIN = f"{API}/admin/league"

# A five-round open bracket: a partial double-octo play-in (A-B, C-D), partial octos with
# byes, quarters, semis and the final, then a one-debate novice bracket after the final.
BRACKET = [
    [("A", "B", "A"), ("C", "D", "C")],
    [
        ("A", "E", "A"), ("C", "F", "C"), ("G", "H", "G"), ("I", "J", "I"),
        ("K", "L", "K"), ("M", "N", "M"), ("O", "P", "O"), ("Q", "R", "Q"),
    ],
    [("A", "C", "A"), ("G", "I", "G"), ("K", "M", "K"), ("O", "Q", "O")],
    [("A", "G", "A"), ("K", "O", "K")],
    [("A", "K", "A")],
    [("X", "Y", "X")],  # novice final: not the primary bracket
]
EXPECTED = {
    "A": 8, "K": 6, "G": 4, "O": 4, "C": 2, "I": 2, "M": 2, "Q": 2,
    "E": 1, "F": 1, "H": 1, "J": 1, "L": 1, "N": 1, "P": 1, "R": 1, "B": 0.5, "D": 0.5,
}


def _tab(
    session: Session,
    slug: str,
    schools: dict[str, int | None],
    rounds: list[list[tuple[str, str, str]]] = BRACKET,
    day: date = date(2026, 3, 1),
) -> tuple[Tournament, dict[str, int]]:
    tournament = Tournament(name=slug.title(), slug=slug, abbr=slug.upper(), date=day)
    session.add(tournament)
    session.flush()
    teams: dict[str, int] = {}
    labels = sorted({t for r in rounds for d in r for t in d[:2]})
    for label in labels:
        team = Team(name=f"{slug} {label}", tournament_id=tournament.id, institution_id=schools.get(label))
        session.add(team)
        session.flush()
        teams[label] = team.id
    for seq, debates in enumerate(rounds, start=10):
        round_ = Round(tournament_id=tournament.id, seq=seq, name=f"Elim {seq}", isElimination=True)
        session.add(round_)
        session.flush()
        for prop, opp, winner in debates:
            session.add(
                Debate(
                    round_id=round_.id,
                    prop_team_id=teams[prop],
                    opp_team_id=teams[opp],
                    winner=Side.PROP if winner == prop else Side.OPP,
                )
            )
    session.commit()
    return tournament, teams


def _schools(session: Session, names: list[str]) -> dict[str, int]:
    out = {}
    for name in names:
        inst = Institution(name=f"School {name}")
        session.add(inst)
        session.flush()
        out[name] = inst.id
    session.commit()
    return out


def _add(client: TestClient, **body) -> dict:
    resp = client.post(f"{ADMIN}/tournaments", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _league(client: TestClient, season: int | None = 2026) -> dict:
    resp = client.get(f"{API}/public/league", params={"season": season} if season else {})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _totals(league: dict) -> dict[str, float]:
    return {row["institution"]["name"]: row["total"] for row in league["rows"]}


def test_hosting_points_bands() -> None:
    assert [hosting_points(n) for n in (None, 0, 23, 24, 29, 30, 35, 36, 80)] == [0, 0, 0, 2, 2, 4, 4, 6, 6]


def test_knockout_points_by_depth(client: TestClient, session: Session) -> None:
    labels = list(EXPECTED) + ["X", "Y"]
    schools = _schools(session, labels)
    tournament, _ = _tab(session, "open-cup", {label: schools[label] for label in labels})
    column = _add(client, tournament_id=tournament.id)
    assert column["season"] == 2026 and column["name"] == "Open-Cup" and column["column_label"] == "OPEN-CUP"

    league = _league(client)
    totals = _totals(league)
    assert totals == {f"School {label}": points for label, points in EXPECTED.items()}
    assert "School X" not in totals  # novice bracket
    winner = next(r for r in league["rows"] if r["institution"]["name"] == "School A")
    assert winner["rank"] == 1
    assert winner["cells"] == [
        {
            "column": 0,
            "points": 8,
            "finish": "champion",
            "team_name": "open-cup A",
            "team_id": winner["cells"][0]["team_id"],
            "manual": False,
            "hosting": 0,
            "adjustments": [],
        }
    ]
    assert league["tournaments"][0]["tournament"]["id"] == tournament.id
    assert league["seasons"] == [2026]
    assert [r["points"] for r in league["rules"]["knockout"]] == [8, 6, 4, 2, 1, 0.5]
    # Competition ranking: two semi-finalists share 3rd, the next is 5th.
    ranks = {row["institution"]["name"]: row["rank"] for row in league["rows"]}
    assert ranks["School G"] == ranks["School O"] == 3
    assert ranks["School C"] == 5


def test_best_team_only_and_teams_without_a_school(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2"])
    tournament, teams = _tab(session, "best-cup", {"A": schools["S1"], "B": schools["S1"], "K": schools["S2"]})
    column = _add(client, tournament_id=tournament.id)
    assert _totals(_league(client)) == {"School S1": 8, "School S2": 6}

    issues = client.get(f"{ADMIN}/issues", params={"season": 2026}).json()
    unattributed = [i for i in issues if i["code"] == "unattributed_team"]
    assert {i["team_id"] for i in unattributed} == {
        teams[label] for label in EXPECTED if label not in ("A", "B", "K")
    }
    assert all(i["league_tournament_id"] == column["id"] for i in unattributed)


def test_only_league_tournaments_of_the_season_count(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1"])
    _tab(session, "not-league", {"A": schools["S1"]})
    old, _ = _tab(session, "old-cup", {"A": schools["S1"]}, day=date(2025, 5, 1))
    assert _league(client)["rows"] == []
    _add(client, tournament_id=old.id)
    assert _league(client)["rows"] == []
    assert _totals(_league(client, 2025)) == {"School S1": 8}
    # The default season is the latest with a league tournament.
    assert _league(client, None)["season"] == 2025

    candidates = client.get(f"{ADMIN}/candidates", params={"season": 2026}).json()
    assert [c["slug"] for c in candidates] == ["not-league"]


def test_hosting_split_between_cohosts_and_external_organizers(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["H1", "H2", "H3"])
    _add(client, season=2026, name="Co-hosted Open", team_count=36, host_ids=[schools["H1"], schools["H2"]])
    _add(client, season=2026, name="External Cup", team_count=40, organizer_note="An outside club")
    _add(client, season=2026, name="Small Cup", team_count=23, host_ids=[schools["H3"]])

    league = _league(client)
    assert _totals(league) == {"School H1": 3, "School H2": 3}
    columns = {c["name"]: c for c in league["tournaments"]}
    assert columns["Co-hosted Open"]["hosting_points"] == 6
    assert [h["name"] for h in columns["Co-hosted Open"]["hosts"]] == ["School H1", "School H2"]
    assert columns["External Cup"]["hosts"] == [] and columns["External Cup"]["organizer_note"] == "An outside club"
    assert columns["Small Cup"]["hosting_points"] == 0
    assert all(c["tournament"] is None for c in league["tournaments"])
    h1 = next(r for r in league["rows"] if r["institution"]["name"] == "School H1")
    assert h1["hosting"] == 3 and h1["knockout"] == 0
    assert h1["cells"][0]["hosting"] == 3 and h1["cells"][0]["finish"] is None


def test_hosted_tournament_without_team_count_is_an_issue(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["H1"])
    column = _add(client, season=2026, name="Uncounted", host_ids=[schools["H1"]])
    codes = {i["code"] for i in client.get(f"{ADMIN}/issues", params={"season": 2026}).json()}
    assert codes == {"no_team_count", "no_results"}
    assert column["hosting_points"] == 0


def test_manual_tournament_results(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2", "S3"])
    column = _add(client, season=2026, name="Never Imported", label="NI", host_ids=[schools["S3"]], team_count=30)
    resp = client.put(
        f"{ADMIN}/tournaments/{column['id']}/results",
        json=[
            {"institution_id": schools["S1"], "finish": "champion", "team_name": "S1 A"},
            {"institution_id": schools["S2"], "finish": "double_octo"},
        ],
    )
    assert resp.status_code == 200, resp.text
    assert [r["finish"] for r in resp.json()["rows"]] == ["champion", "double_octo"]
    assert resp.json()["imported"] is False

    league = _league(client)
    assert _totals(league) == {"School S1": 8, "School S3": 4, "School S2": 0.5}
    s1 = league["rows"][0]
    assert s1["cells"][0]["manual"] is True and s1["cells"][0]["team_name"] == "S1 A"
    assert league["tournaments"][0]["label"] == "NI"

    # The PUT replaces the whole list.
    client.put(f"{ADMIN}/tournaments/{column['id']}/results", json=[{"institution_id": schools["S2"], "finish": "semi"}])
    assert _totals(_league(client)) == {"School S2": 4, "School S3": 4}

    dup = client.put(
        f"{ADMIN}/tournaments/{column['id']}/results",
        json=[{"institution_id": schools["S1"], "finish": "semi"}, {"institution_id": schools["S1"], "finish": "octo"}],
    )
    assert dup.status_code == 422
    missing = client.put(f"{ADMIN}/tournaments/{column['id']}/results", json=[{"institution_id": 9999, "finish": "semi"}])
    assert missing.status_code == 404
    assert _totals(_league(client)) == {"School S2": 4, "School S3": 4}


def test_manual_result_overrides_one_school_at_an_imported_tournament(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2"])
    tournament, _ = _tab(session, "fix-cup", {"A": schools["S1"], "K": schools["S2"]})
    column = _add(client, tournament_id=tournament.id)
    client.put(f"{ADMIN}/tournaments/{column['id']}/results", json=[{"institution_id": schools["S2"], "finish": "semi"}])
    assert _totals(_league(client)) == {"School S1": 8, "School S2": 4}

    results = client.get(f"{ADMIN}/tournaments/{column['id']}/results").json()
    assert results["imported"] is True
    s2 = next(r for r in results["rows"] if r["institution"]["id"] == schools["S2"])
    assert s2["computed_finish"] == "finalist" and s2["finish"] == "semi"


def test_adjustments(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2"])
    column = _add(client, season=2026, name="Cup")
    client.put(f"{ADMIN}/tournaments/{column['id']}/results", json=[{"institution_id": schools["S1"], "finish": "quarter"}])
    for body in (
        {"season": 2026, "institution_id": schools["S1"], "league_tournament_id": column["id"], "points": -1, "reason": "Late"},
        {"season": 2026, "institution_id": schools["S2"], "points": 2.5, "reason": "Board decision"},
        {"season": 2025, "institution_id": schools["S2"], "points": 9, "reason": "Other year"},
    ):
        assert client.post(f"{API}/admin/league-adjustments", json=body).status_code == 201

    league = _league(client)
    assert _totals(league) == {"School S2": 2.5, "School S1": 1}
    assert [c["label"] for c in league["tournaments"]] == ["Cup", "Other"]
    s1 = next(r for r in league["rows"] if r["institution"]["name"] == "School S1")
    assert s1["adjustments"] == -1
    assert s1["cells"][0]["adjustments"] == [{"points": -1, "reason": "Late"}]
    s2 = next(r for r in league["rows"] if r["institution"]["name"] == "School S2")
    assert s2["cells"][0]["column"] == 1
    assert sorted(_league(client)["seasons"]) == [2025, 2026]

    # Removing the tournament from the league keeps its adjustments, now under "Other".
    assert client.delete(f"{ADMIN}/tournaments/{column['id']}").status_code == 204
    assert _totals(_league(client)) == {"School S2": 2.5, "School S1": -1}


def test_create_and_update_validation(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2"])
    tournament, _ = _tab(session, "dup-cup", {})
    _add(client, tournament_id=tournament.id)
    assert client.post(f"{ADMIN}/tournaments", json={"tournament_id": tournament.id}).status_code == 409
    assert client.post(f"{ADMIN}/tournaments", json={"season": 2026}).status_code == 422
    assert client.post(f"{ADMIN}/tournaments", json={"name": "No year"}).status_code == 422
    assert client.post(f"{ADMIN}/tournaments", json={"tournament_id": 9999}).status_code == 404
    assert client.post(f"{ADMIN}/tournaments", json={"season": 2026, "name": "X", "host_ids": [9999]}).status_code == 404

    column = _add(client, season=2026, name="Hosted", host_ids=[schools["S1"]])
    resp = client.patch(f"{ADMIN}/tournaments/{column['id']}", json={"host_ids": [schools["S2"]], "team_count": 30})
    assert resp.status_code == 200
    assert [h["id"] for h in resp.json()["hosts"]] == [schools["S2"]]
    assert resp.json()["hosting_points"] == 4
    # Hosts are left alone when not given.
    resp = client.patch(f"{ADMIN}/tournaments/{column['id']}", json={"label": "H"})
    assert [h["id"] for h in resp.json()["hosts"]] == [schools["S2"]]
    assert client.patch(f"{ADMIN}/tournaments/{column['id']}", json={"name": None}).status_code == 422
    assert client.patch(f"{ADMIN}/tournaments/{column['id']}", json={"tournament_id": tournament.id}).status_code == 409

    listed = client.get(f"{ADMIN}/tournaments", params={"season": 2026}).json()
    assert [row["column_label"] for row in listed] == ["DUP-CUP", "H"]


def test_deleting_the_tab_keeps_the_league_entry(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2"])
    tournament, _ = _tab(session, "gone-cup", {"A": schools["S1"]})
    column = _add(client, tournament_id=tournament.id, label="GC")
    client.put(f"{ADMIN}/tournaments/{column['id']}/results", json=[{"institution_id": schools["S2"], "finish": "semi"}])
    assert client.delete(f"{API}/tournaments/{tournament.id}").status_code == 204

    league = _league(client)
    assert _totals(league) == {"School S2": 4}
    assert league["tournaments"][0]["label"] == "GC" and league["tournaments"][0]["tournament"] is None


def test_merge_moves_league_rows(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["T", "S"])
    column = _add(client, season=2026, name="Cup", team_count=24, host_ids=[schools["T"], schools["S"]])
    client.put(
        f"{ADMIN}/tournaments/{column['id']}/results",
        json=[{"institution_id": schools["T"], "finish": "quarter"}, {"institution_id": schools["S"], "finish": "champion"}],
    )
    client.post(f"{API}/admin/league-adjustments", json={"season": 2026, "institution_id": schools["S"], "points": 1, "reason": "x"})

    resp = client.post(f"{API}/institutions/merge", json={"target_id": schools["T"], "source_ids": [schools["S"]]})
    assert resp.status_code == 200, resp.text
    session.expire_all()
    assert [h.institution_id for h in session.exec(select(LeagueHost)).all()] == [schools["T"]]
    results = session.exec(select(LeagueResult)).all()
    assert [(r.institution_id, r.finish.value) for r in results] == [(schools["T"], "champion")]
    # One host now, so it keeps all the hosting points: 8 + 2 + 1.
    assert _totals(_league(client)) == {"School T": 11}


def test_split_moves_league_rows(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S"])
    tournament, _ = _tab(session, "split-cup", {"A": schools["S"]})
    _tab(session, "stay-cup", {"B": schools["S"]})
    column = _add(client, tournament_id=tournament.id, team_count=30, host_ids=[schools["S"]])
    client.post(
        f"{API}/admin/league-adjustments",
        json={"season": 2026, "institution_id": schools["S"], "league_tournament_id": column["id"], "points": 1, "reason": "x"},
    )
    info = client.get(f"{API}/admin/institutions/{schools['S']}/split-info").json()
    assert {row["tournament_id"]: row["counts"]["league records"] for row in info}[tournament.id] == 1

    resp = client.post(
        f"{API}/admin/institutions/{schools['S']}/split",
        json={"tournament_ids": [tournament.id], "new": {"name": "New School"}},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["moved"]["league records"] == 2
    assert _totals(_league(client)) == {"New School": 13}  # 8 + 4 hosting + 1


def test_delete_guard(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S"])
    _add(client, season=2026, name="Cup", host_ids=[schools["S"]])
    resp = client.delete(f"{API}/institutions/{schools['S']}")
    assert resp.status_code == 409
    assert "league hosting" in resp.json()["detail"]


def test_volunteers_and_public_access(anon_client: TestClient, volunteer_client: TestClient) -> None:
    assert anon_client.get(f"{API}/public/league").status_code == 200
    assert anon_client.get(f"{ADMIN}/tournaments", params={"season": 2026}).status_code == 401
    assert volunteer_client.post(f"{ADMIN}/tournaments", json={"season": 2026, "name": "x"}).status_code == 403


def test_empty_league(client: TestClient) -> None:
    league = _league(client, None)
    assert league["rows"] == [] and league["tournaments"] == [] and league["seasons"] == []


def test_constant_queries(client: TestClient, session: Session) -> None:
    counts = []
    for teams, season in ((4, 2001), (8, 2002)):
        data = build_tournament(client, teams=teams, prelim_rounds=2, elim_rounds=teams // 4 + 1, slug=f"q{season}")
        for i, team in enumerate(data["teams"]):
            school = client.post(f"{API}/institutions", json={"name": f"Q {season} {i}"}).json()
            assert client.patch(f"{API}/teams/{team['team']['id']}", json={"institution_id": school["id"]}).status_code == 200
        first_school = client.get(f"{API}/teams/{data['teams'][0]['team']['id']}").json()["institution_id"]
        _add(client, tournament_id=data["tournament"]["id"], season=season, team_count=30, host_ids=[first_school])
        client.post(f"{API}/admin/league-adjustments", json={"season": season, "institution_id": first_school, "points": 1, "reason": "x"})
        session.expire_all()
        with count_queries(session) as statements:
            league = _league(client, season)
        assert len(league["rows"]) == teams  # every team breaks
        counts.append(len(statements))
    assert counts[1] <= counts[0], counts


def _debater(session: Session, name: str, *team_ids: int) -> int:
    debater = Debater(first_name=name, last_name="Speaker")
    session.add(debater)
    session.flush()
    for team_id in team_ids:
        session.add(TeamMember(team_id=team_id, debater_id=debater.id))
    session.commit()
    return debater.id


def _debater_page(client: TestClient, debater_id: int) -> dict:
    resp = client.get(f"{API}/public/debaters/{debater_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_debater_league_points(client: TestClient, session: Session) -> None:
    schools = _schools(session, ["S1", "S2"])
    tournament, teams = _tab(session, "deb-cup", {"A": schools["S1"], "B": schools["S1"], "K": schools["S2"]})
    other, other_teams = _tab(session, "friendly", {"A": schools["S1"]}, day=date(2026, 5, 1))
    column = _add(client, tournament_id=tournament.id, team_count=36, host_ids=[schools["S1"]])
    client.post(
        f"{API}/admin/league-adjustments",
        json={"season": 2026, "institution_id": schools["S2"], "league_tournament_id": column["id"], "points": 3, "reason": "x"},
    )
    captain = _debater(session, "Captain", teams["A"], other_teams["A"])
    partner = _debater(session, "Partner", teams["A"])
    second_team = _debater(session, "Reserve", teams["B"])
    runner_up = _debater(session, "Runner", teams["K"])

    page = _debater_page(client, captain)
    # The champion team's points, not the school's hosting share.
    assert page["league"] == [
        {
            "season": 2026,
            "label": "DEB-CUP",
            "tournament": page["league"][0]["tournament"],
            "institution": {"id": schools["S1"], "name": "School S1", "code": None, "kind": None},
            "team_name": "deb-cup A",
            "finish": "champion",
            "points": 8,
        }
    ]
    assert page["league"][0]["tournament"]["id"] == tournament.id
    # Their 8 of the school's 14: 8 knockout + 6 for hosting a 36-team tournament.
    assert page["league_seasons"] == [
        {
            "season": 2026,
            "institution": page["league"][0]["institution"],
            "points": 8,
            "school_total": 14,
            "school_knockout": 8,
            "school_hosting": 6,
            "school_adjustments": 0,
            "school_rank": 1,
            "schools": 2,
            "playoff_spots": 4,
        }
    ]
    by_tournament = {r["tournament"]["id"]: r["league_points"] for r in page["tournaments"]}
    assert by_tournament == {tournament.id: 8, other.id: None}  # the friendly isn't a league tournament
    assert _debater_page(client, partner)["league"][0]["points"] == 8

    # The school's other team scored nothing for it.
    reserve = _debater_page(client, second_team)
    assert reserve["league"] == [] and reserve["league_seasons"] == []
    assert reserve["tournaments"][0]["league_points"] == 0

    # The adjustment stays with the school.
    assert _debater_page(client, runner_up)["league"][0]["points"] == 6
    # A board correction names no roster: the credit goes.
    client.put(f"{ADMIN}/tournaments/{column['id']}/results", json=[{"institution_id": schools["S2"], "finish": "semi"}])
    corrected = _debater_page(client, runner_up)
    assert corrected["league"] == []
    assert corrected["tournaments"][0]["league_points"] == 0
