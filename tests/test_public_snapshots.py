"""The persisted layer of the public cache (`public_snapshot` rows): a page served from a row
matches a fresh build, rows are rebuilt when stale or unreadable, and invalidation empties them."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select, update

from app.core.config import settings
from app.models import PublicSnapshot, Side
from app.services.public_site import cache, field
from app.services.public_site.schemas import TournamentRef
from tests.helpers import build_tournament

PUBLIC = "/api/v1/public"


@pytest.fixture(name="built")
def built_fixture(client: TestClient) -> dict:
    # Built before persistence is switched on: the middleware's invalidation would otherwise
    # write through the app's own engine rather than the test one.
    return build_tournament(client, teams=4, prelim_rounds=2, elim_rounds=1, slug="snap-cup")


@pytest.fixture(name="persisting")
def persisting_fixture(monkeypatch: pytest.MonkeyPatch, built: dict):
    monkeypatch.setattr(settings, "public_cache_ttl_seconds", 600)
    monkeypatch.setattr(settings, "public_snapshot_ttl_seconds", 3600)
    cache.clear()
    yield
    cache.clear()


def _pages(built: dict) -> list[str]:
    school_less = built["judges"][0]["id"]
    return [
        f"{PUBLIC}/tournaments/{built['tournament']['id']}",
        f"{PUBLIC}/judges/{school_less}",
        f"{PUBLIC}/debaters/{built['teams'][0]['debaters'][0]['id']}",
        f"{PUBLIC}/overview",
        f"{PUBLIC}/search?q=team",
        f"{PUBLIC}/tournaments",
    ]


def test_pages_served_from_rows_match_a_fresh_build(
    anon_client: TestClient, session: Session, built: dict, persisting
) -> None:
    fresh = {url: anon_client.get(url).json() for url in _pages(built)}
    keys = set(session.exec(select(PublicSnapshot.key)).all())
    assert {'"field_means"', '"categories"', f'["tournament",{built["tournament"]["id"]}]'} <= keys

    cache.clear()  # a new instance: only the rows are left
    for url, body in fresh.items():
        assert anon_client.get(url).json() == body, url


def test_a_row_is_used_instead_of_rebuilding(
    anon_client: TestClient, session: Session, built: dict, persisting, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{PUBLIC}/judges/{built['judges'][0]['id']}"
    first = anon_client.get(url).json()
    cache.clear()

    def boom(_session):
        raise AssertionError("rebuilt despite a stored row")

    monkeypatch.setattr(field, "_build_field_means", boom)
    assert anon_client.get(url).json() == first


def test_stale_and_unreadable_rows_are_rebuilt(
    anon_client: TestClient, session: Session, built: dict, persisting
) -> None:
    url = f"{PUBLIC}/tournaments/{built['tournament']['id']}"
    body = anon_client.get(url).json()
    key = f'["tournament",{built["tournament"]["id"]}]'

    old = datetime.now(timezone.utc) - timedelta(hours=2)
    session.exec(update(PublicSnapshot).where(PublicSnapshot.key == key).values(computed_at=old))
    session.exec(update(PublicSnapshot).where(PublicSnapshot.key == '"field_means"').values(data='{"__dc":"os:path"}'))
    session.commit()
    cache.clear()

    assert anon_client.get(url).json() == body
    row = session.exec(select(PublicSnapshot).where(PublicSnapshot.key == key)).one()
    session.refresh(row)
    computed_at = row.computed_at.replace(tzinfo=row.computed_at.tzinfo or timezone.utc)
    assert computed_at > old + timedelta(hours=1)


def test_invalidate_empties_both_layers(anon_client: TestClient, session: Session, built: dict, persisting) -> None:
    anon_client.get(f"{PUBLIC}/overview")
    assert session.exec(select(PublicSnapshot)).first() is not None
    cache.invalidate(session.get_bind())
    session.expire_all()
    assert session.exec(select(PublicSnapshot)).first() is None


def test_codec_round_trips_the_shapes_the_cache_holds() -> None:
    value = field.FieldMeans(
        profile_computed_at=datetime(2026, 12, 6, 10, 30, tzinfo=timezone.utc),
        debater_average=float("nan"),
        position_means={("prop", 1): 70.5, ("opp", 4): 35.25},
        position_category_means={(1, "content"): 28.0},
        debater_category_values={"content": [1.0, 2.0]},
        debater_category_curves={"content": field.Curve(debaters=20, x=[0.0, 1.0], density=[0.1, 0.2]), "style": None},
    )
    back = cache.decode(cache.encode(value))
    assert isinstance(back, field.FieldMeans) and isinstance(back.debater_category_curves["content"], field.Curve)
    assert back.position_means == value.position_means
    assert back.position_category_means == value.position_category_means
    assert back.profile_computed_at == value.profile_computed_at
    assert back.debater_category_curves == value.debater_category_curves
    assert back.debater_average != back.debater_average  # NaN survives

    ref = TournamentRef(id=4, name="Cup", slug="cup")
    pair = cache.decode(cache.encode((ref, Side.OPP)))
    assert pair[0].model_dump() == ref.model_dump() and pair[1] is Side.OPP
    # A plain dict whose keys look like tags is stored as pairs, not mistaken for one.
    assert cache.decode(cache.encode({"__dc": 1})) == {"__dc": 1}


def test_codec_refuses_classes_outside_the_app() -> None:
    with pytest.raises(ValueError):
        cache.decode('{"__dc":"os:path","f":{}}')
    with pytest.raises(ValueError):
        cache.decode('{"__m":"app.core.config:settings","f":{}}')
