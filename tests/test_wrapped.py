from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.config import settings
from tests.helpers import assert_constant_queries, build_tournament

API = "/api/v1"


def _set_email(client: TestClient, kind: str, person_id: int, email: str) -> None:
    resp = client.patch(f"{API}/{kind}/{person_id}", json={"email": email})
    assert resp.status_code == 200, resp.text


def _built(client: TestClient, slug: str = "wrap-cup") -> dict:
    return build_tournament(client, teams=4, prelim_rounds=3, elim_rounds=2, slug=slug, categories=True)


def test_debater_wrapped_by_email(client: TestClient, anon_client: TestClient) -> None:
    data = _built(client)
    star = data["teams"][0]["debaters"][0]
    _set_email(client, "debaters", star["id"], "Star@Example.com")
    client.post(f"{API}/stats/refresh")

    resp = anon_client.get(f"{API}/wrapped/debater", params={"email": "  star@example.COM "})
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["role"] == "debater"
    assert body["first_name"] == "Team"
    assert body["page"]["debater"]["id"] == star["id"]
    assert body["page"]["categories"]["averages"]["content"]["value"] is not None
    stats = body["stats"]
    assert stats["prelims_debated"] == 3 and stats["elims_debated"] == 2
    assert stats["total_rounds"] == 5 and stats["tournaments_debated"] == 1
    assert stats["ranked_speakers"] >= 1 and stats["debaters_total"] == 12
    assert body["eligibility"] == {"rounds": 5, "threshold": 10, "eligible": False}
    assert "example.com" not in resp.text.lower()


def test_debater_wrapped_before_refresh_falls_back_to_page(client: TestClient) -> None:
    data = _built(client)
    star = data["teams"][0]["debaters"][0]
    _set_email(client, "debaters", star["id"], "star@example.com")
    body = client.get(f"{API}/wrapped/debater", params={"email": "star@example.com"}).json()
    assert body["stats"]["total_rounds"] == 5
    assert body["stats"]["activity_percentile"] is None


def test_unknown_email_and_wrong_role_are_404(client: TestClient) -> None:
    data = _built(client)
    star = data["teams"][0]["debaters"][0]
    _set_email(client, "debaters", star["id"], "star@example.com")
    assert client.get(f"{API}/wrapped/debater", params={"email": "nobody@example.com"}).status_code == 404
    # A debater's email says nothing on the judge route.
    resp = client.get(f"{API}/wrapped/judge", params={"email": "star@example.com"})
    assert resp.status_code == 404
    assert resp.headers["cache-control"] == "no-store"
    assert client.get(f"{API}/wrapped/debater").status_code == 422


def test_duplicate_email_picks_the_busier_record(client: TestClient) -> None:
    data = _built(client)
    star = data["teams"][0]["debaters"][0]
    ghost = client.post(f"{API}/debaters", json={"full_name": "Star Duplicate"}).json()
    _set_email(client, "debaters", ghost["id"], "star@example.com")
    _set_email(client, "debaters", star["id"], "star@example.com")
    client.post(f"{API}/stats/refresh")
    body = client.get(f"{API}/wrapped/debater", params={"email": "star@example.com"}).json()
    assert body["page"]["debater"]["id"] == star["id"]


def test_judge_wrapped_by_email(client: TestClient) -> None:
    data = _built(client)
    judge = data["judges"][0]
    _set_email(client, "judges", judge["id"], "judge@example.com")
    client.post(f"{API}/stats/refresh")
    resp = client.get(f"{API}/wrapped/judge", params={"email": "JUDGE@example.com"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["role"] == "judge"
    assert body["page"]["judge"]["id"] == judge["id"]
    stats = body["stats"]
    assert stats["total_judged"] == 3 * 2 + 2 + 1
    assert stats["activity_rank"] == 1 and stats["judges_total"] == 3
    assert stats["prelims_judged"] + stats["elims_judged"] == stats["total_judged"]
    assert body["page"]["categories"] is not None  # every judge has well over 5 ballots
    assert "example.com" not in resp.text.lower()


def test_wrapped_lookups_are_rate_limited(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(settings, "wrapped_max_lookups", 3)
    for _ in range(3):
        assert client.get(f"{API}/wrapped/debater", params={"email": "x@example.com"}).status_code == 404
    resp = client.get(f"{API}/wrapped/judge", params={"email": "x@example.com"})
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) >= 1


def test_wrapped_debater_query_count_is_constant(client: TestClient, session: Session) -> None:
    def url(data: dict) -> str:
        star = data["teams"][0]["debaters"][0]
        _set_email(client, "debaters", star["id"], f"star-{star['id']}@example.com")
        return f"{API}/wrapped/debater?email=star-{star['id']}@example.com"

    assert_constant_queries(client, session, url, tag="-wrap-d", categories=True)


def test_wrapped_judge_query_count_is_constant(client: TestClient, session: Session) -> None:
    def url(data: dict) -> str:
        judge = data["judges"][0]
        _set_email(client, "judges", judge["id"], f"judge-{judge['id']}@example.com")
        return f"{API}/wrapped/judge?email=judge-{judge['id']}@example.com"

    assert_constant_queries(client, session, url, tag="-wrap-j", categories=True)
