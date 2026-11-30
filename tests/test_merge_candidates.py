"""The merge screen's candidate groups (`/admin/merge`), multi-merge and "not the same" marks."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.models import (
    Debater,
    DebateJudge,
    Institution,
    Judge,
    Membership,
    MergeDismissal,
    Team,
    TeamMember,
    Tournament,
)
from tests.helpers import count_queries

API = "/api/v1/admin/merge"


def _school(session: Session, name: str) -> Institution:
    school = Institution(name=name)
    session.add(school)
    session.flush()
    return school


def _debater(session: Session, name: str, school: Institution | None = None, **fields) -> Debater:
    debater = Debater(full_name=name, institution_id=school.id if school else None, **fields)
    session.add(debater)
    session.flush()
    return debater


def _tournament(session: Session, name: str, when: date | None = None) -> Tournament:
    tournament = Tournament(name=name, slug=name.lower().replace(" ", "-"), date=when)
    session.add(tournament)
    session.flush()
    return tournament


def _play(session: Session, debater: Debater, tournament: Tournament, school: Institution | None = None) -> Team:
    team = Team(tournament_id=tournament.id, name=f"T{debater.id}", institution_id=school.id if school else None)
    session.add(team)
    session.flush()
    session.add(TeamMember(team_id=team.id, debater_id=debater.id))
    session.flush()
    return team


def _ids(group: dict) -> set[int]:
    return {m["id"] for m in group["members"]}


# --- grouping ------------------------------------------------------------------------------------


def test_debater_groups_and_reasons(client: TestClient, session: Session) -> None:
    school, other = _school(session, "Royal College Colombo"), _school(session, "Visakha Vidyalaya")
    punct = [_debater(session, "S.M.Yuthmi Vinethya", school), _debater(session, "S. M. Yuthmi Vinethya", school)]
    spelling = [_debater(session, "Rachel Schokman", school), _debater(session, "Rachel Shockman")]
    middle = [_debater(session, "Vihanga Lokuliyana", school), _debater(session, "Vihanga Senith Lokuliyana", school)]
    reordered = [_debater(session, "Jathuran Selvendra", school), _debater(session, "Selvendra Jathuran", school)]
    initials = [_debater(session, "B.S.Jayawardhana", school), _debater(session, "Binadee S. Jayawardhana", school)]
    unrelated = [_debater(session, "Sethula Senhas", school), _debater(session, "Sethuja Sehas", school)]
    elsewhere = [_debater(session, "Gavin Senaratne", school), _debater(session, "Gavin Senarathne", other)]
    emoji = [_debater(session, "Vidath Marasinghe", school), _debater(session, "Vidath Marasinghe 🥈", school)]
    session.commit()

    groups = client.get(f"{API}/debaters").json()
    by_ids = {frozenset(_ids(g)): g["reasons"] for g in groups}
    assert by_ids[frozenset(d.id for d in punct)] == ["same name"]
    assert by_ids[frozenset(d.id for d in spelling)] == ["spelling"]
    assert by_ids[frozenset(d.id for d in middle)] == ["middle name"]
    assert by_ids[frozenset(d.id for d in reordered)] == ["reordered"]
    assert by_ids[frozenset(d.id for d in initials)] == ["initials"]
    assert frozenset(d.id for d in unrelated) not in by_ids
    assert frozenset(d.id for d in elsewhere) not in by_ids  # two unrelated schools
    assert by_ids[frozenset(d.id for d in emoji)] == ["same name"]  # tab decorations ignored


def test_debater_school_follows_the_latest_team(client: TestClient, session: Session) -> None:
    school, other = _school(session, "Royal College Colombo"), _school(session, "Visakha Vidyalaya")
    cup = _tournament(session, "Cup", date(2025, 1, 1))
    a, b = _debater(session, "Gavin Senaratne"), _debater(session, "Gavin Senarathne")
    _play(session, a, cup, school)
    _play(session, b, cup, other)
    session.commit()
    assert client.get(f"{API}/debaters").json() == []  # derived schools differ and are unrelated
    _play(session, b, _tournament(session, "Later", date(2026, 1, 1)), school)
    session.commit()
    [group] = client.get(f"{API}/debaters").json()
    assert _ids(group) == {a.id, b.id}


def test_member_stats_and_same_tournament_marker(client: TestClient, session: Session) -> None:
    school = _school(session, "Royal College Colombo")
    first, second = _tournament(session, "First Cup", date(2024, 3, 1)), _tournament(session, "Second Cup", date(2025, 3, 1))
    a = _debater(session, "Rachel Schokman", school, email="a@x.org", gender="female")
    b = _debater(session, "Rachel Shockman", school)
    _play(session, a, first, school)
    _play(session, b, second, school)
    session.commit()
    [group] = client.get(f"{API}/debaters").json()
    assert group["same_tournament"] == []
    member = next(m for m in group["members"] if m["id"] == a.id)
    assert member["email"] == "a@x.org" and member["institution_name"] == "Royal College Colombo"
    assert [t["tournament"]["name"] for t in member["teams"]] == ["First Cup"]

    _play(session, b, first, school)
    session.commit()
    [group] = client.get(f"{API}/debaters").json()
    assert [t["name"] for t in group["same_tournament"]] == ["First Cup"]


def test_judge_groups_ignore_school(client: TestClient, session: Session) -> None:
    a, b = _school(session, "Royal College Colombo"), _school(session, "Visakha Vidyalaya")
    one = Judge(full_name="Thithira Jayakody", institution_id=a.id)
    two = Judge(full_name="Thithira Jayakodi", institution_id=b.id)
    session.add_all([one, two])
    session.commit()
    [group] = client.get(f"{API}/judges").json()
    assert _ids(group) == {one.id, two.id} and group["reasons"] == ["spelling"]
    assert sorted(m["institution_name"] for m in group["members"]) == [a.name, b.name]


def test_school_groups_and_reasons(client: TestClient, session: Session) -> None:
    holy = [_school(session, "Holy Family Convent"), _school(session, "Holy family convent")]
    ds = [_school(session, "D.S. Senanayake College"), _school(session, "DS Senanayake College")]
    spelt = [_school(session, "Visakha Vidyalaya"), _school(session, "Vishaka Vidyalaya")]
    hill = [_school(session, "Hillwood College"), _school(session, "Hillwood College Kandy")]
    for name in ("Nalanda College", "Ananda College", "Gateway College Negombo", "Gateway College Dehiwala"):
        _school(session, name)
    session.commit()
    groups = client.get(f"{API}/schools").json()
    by_ids = {frozenset(_ids(g)): g["reasons"] for g in groups}
    assert by_ids[frozenset(s.id for s in holy)] == ["same name"]
    assert by_ids[frozenset(s.id for s in ds)] == ["same name"]  # equal institution_key
    assert by_ids[frozenset(s.id for s in spelt)] == ["spelling"]
    assert by_ids[frozenset(s.id for s in hill)] == ["extra words"]
    assert len(groups) == 4
    assert groups[-1]["reasons"] == ["extra words"]  # extra-words groups come last


def test_school_members_list_teams_debaters_and_judges(client: TestClient, session: Session) -> None:
    school, twin = _school(session, "Ecole Internationale"), _school(session, "Ecole Internationale Kandy")
    cup = _tournament(session, "First Cup", date(2026, 7, 3))
    _play(session, _debater(session, "Nimali Perera", school), cup, school)
    _play(session, _debater(session, "Amal Silva", school), cup, school)
    session.add(Judge(full_name="Kasun Fernando", institution_id=twin.id))
    session.commit()
    (group,) = client.get(f"{API}/schools").json()
    by_id = {m["id"]: m for m in group["members"]}
    assert by_id[school.id]["debater_names"] == ["Amal Silva", "Nimali Perera"]
    assert by_id[school.id]["judge_names"] == []
    assert [(t["name"], t["tournament"]["name"]) for t in by_id[school.id]["team_list"]] == [
        (n, "First Cup") for n in sorted(t["name"] for t in by_id[school.id]["team_list"])
    ]
    assert by_id[school.id]["teams"] == 2 and by_id[school.id]["debaters"] == 2
    assert by_id[twin.id]["judge_names"] == ["Kasun Fernando"] and by_id[twin.id]["judges"] == 1


# --- dismiss -------------------------------------------------------------------------------------


def test_dismissed_pairs_are_hidden_and_cleaned_up_by_a_merge(client: TestClient, session: Session) -> None:
    school = _school(session, "Royal College Colombo")
    a, b, c = (_debater(session, n, school) for n in ("Rachel Schokman", "Rachel Shockman", "Rachel Shokman"))
    session.commit()
    [group] = client.get(f"{API}/debaters").json()
    assert _ids(group) == {a.id, b.id, c.id}

    resp = client.post(f"{API}/debaters/dismiss", json={"ids": [a.id, b.id]})
    assert resp.status_code == 200 and resp.json() == {"dismissed": 1}
    assert client.post(f"{API}/debaters/dismiss", json={"ids": [a.id, b.id]}).json() == {"dismissed": 0}
    # a-c and b-c are still pairs, so the group stays whole
    [group] = client.get(f"{API}/debaters").json()
    assert _ids(group) == {a.id, b.id, c.id}
    assert client.post(f"{API}/debaters/dismiss", json={"ids": [a.id, c.id, b.id]}).status_code == 200
    assert client.get(f"{API}/debaters").json() == []
    assert len(session.exec(select(MergeDismissal)).all()) == 3

    merged = client.post(f"{API}/debaters", json={"target_id": a.id, "source_ids": [b.id]})
    assert merged.status_code == 200, merged.text
    session.expire_all()
    left = session.exec(select(MergeDismissal)).all()
    assert [(d.low_id, d.high_id) for d in left] == [(a.id, c.id)]

    assert client.delete(f"/api/v1/debaters/{c.id}").status_code == 204
    session.expire_all()
    assert session.exec(select(MergeDismissal)).all() == []


def test_dismiss_validation(client: TestClient, session: Session) -> None:
    a = _debater(session, "Rachel Schokman")
    session.commit()
    assert client.post(f"{API}/debaters/dismiss", json={"ids": [a.id]}).status_code == 422
    assert client.post(f"{API}/debaters/dismiss", json={"ids": [a.id, a.id]}).status_code == 422
    assert client.post(f"{API}/debaters/dismiss", json={"ids": [a.id, 9999]}).status_code == 404


# --- multi-merge ---------------------------------------------------------------------------------


def test_merge_many_debaters_moves_every_source_in_one_commit(client: TestClient, session: Session) -> None:
    school = _school(session, "Royal College Colombo")
    a, b, c = (_debater(session, n, school) for n in ("Rachel Schokman", "Rachel Shockman", "Rachel Shokman"))
    for n, debater in enumerate((a, b, c)):
        _play(session, debater, _tournament(session, f"Cup {n}", date(2025, 1, n + 1)), school)
    session.commit()
    resp = client.post(f"{API}/debaters", json={"target_id": a.id, "source_ids": [b.id, c.id]})
    assert resp.status_code == 200, resp.text
    session.expire_all()
    assert [d.id for d in session.exec(select(Debater)).all()] == [a.id]
    assert len(session.exec(select(TeamMember).where(TeamMember.debater_id == a.id)).all()) == 3


def test_merge_many_rolls_back_when_one_source_fails(client: TestClient, session: Session) -> None:
    school = _school(session, "Royal College Colombo")
    a, b, c = (Judge(full_name=n, institution_id=school.id) for n in ("Thithira Jayakody", "Thithira Jayakodi", "Thithira Jayakodey"))
    session.add_all([a, b, c])
    session.flush()
    cup = _tournament(session, "Cup")
    from app.models import Debate, Round

    round_ = Round(tournament_id=cup.id, seq=1, name="R1")
    t1, t2 = Team(tournament_id=cup.id, name="P"), Team(tournament_id=cup.id, name="O")
    session.add_all([round_, t1, t2])
    session.flush()
    debate = Debate(round_id=round_.id, prop_team_id=t1.id, opp_team_id=t2.id)
    session.add(debate)
    session.flush()
    other = Debate(round_id=round_.id, prop_team_id=t1.id, opp_team_id=t2.id)
    session.add(other)
    session.flush()
    session.add_all(
        [
            DebateJudge(debate_id=other.id, judge_id=b.id),
            DebateJudge(debate_id=debate.id, judge_id=a.id),
            DebateJudge(debate_id=debate.id, judge_id=c.id),  # c and a on one panel: not one person
        ]
    )
    session.commit()
    resp = client.post(f"{API}/judges", json={"target_id": a.id, "source_ids": [b.id, c.id]})
    assert resp.status_code == 409
    session.expire_all()
    assert {j.id for j in session.exec(select(Judge)).all()} == {a.id, b.id, c.id}
    assert session.exec(select(DebateJudge).where(DebateJudge.judge_id == b.id)).first() is not None


def test_merge_many_schools_conflict_merges_nothing(client: TestClient, session: Session) -> None:
    a, b, c = (_school(session, n) for n in ("Hillwood College", "Hillwood Colege", "Hilwood College"))
    session.add_all([Membership(institution_id=a.id, year=2025), Membership(institution_id=c.id, year=2025)])
    session.commit()
    resp = client.post(f"{API}/schools", json={"target_id": a.id, "source_ids": [b.id, c.id]})
    assert resp.status_code == 409
    session.expire_all()
    assert len(session.exec(select(Institution)).all()) == 3

    ok = client.post(f"{API}/schools", json={"target_id": a.id, "source_ids": [b.id]})
    assert ok.status_code == 200 and ok.json()["id"] == a.id


def test_merge_many_validation(client: TestClient, session: Session) -> None:
    a = _debater(session, "Rachel Schokman")
    session.commit()
    assert client.post(f"{API}/debaters", json={"target_id": a.id, "source_ids": []}).status_code == 422
    assert client.post(f"{API}/debaters", json={"target_id": a.id, "source_ids": [a.id]}).status_code == 422
    assert client.post(f"{API}/debaters", json={"target_id": a.id, "source_ids": [9999]}).status_code == 404


# --- query counts --------------------------------------------------------------------------------


def _count(client: TestClient, session: Session, path: str) -> int:
    session.expire_all()
    with count_queries(session) as statements:
        assert client.get(path).status_code == 200
    return len(statements)


@pytest.mark.parametrize("kind", ["debaters", "judges", "schools"])
def test_candidate_query_count_is_constant(client: TestClient, session: Session, kind: str) -> None:
    def add(n: int) -> None:
        word = ("Gamma", "Zeta", "Omega", "Sigma", "Lambda")[n]
        school = _school(session, f"{word} Vidyalaya")
        twin = _school(session, f"{word} Vidyalaya Kandy")
        cup = _tournament(session, f"Cup {kind} {n}", date(2025, 1, 1 + n))
        first = ("Kasun", "Nimali", "Tharindu", "Piyumi", "Ravindu")[n]
        for suffix in ("Senaratne", "Senarathne"):
            debater = _debater(session, f"{first} {suffix}", school)
            _play(session, debater, cup, school)
            judge = Judge(full_name=f"{first} {suffix}", institution_id=school.id)
            session.add(judge)
        session.commit()
        assert twin.id

    add(0)
    small = _count(client, session, f"{API}/{kind}")
    for n in range(1, 5):
        add(n)
    assert len(client.get(f"{API}/{kind}").json()) >= 5
    assert _count(client, session, f"{API}/{kind}") == small
