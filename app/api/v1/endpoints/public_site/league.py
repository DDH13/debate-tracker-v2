from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.models.membership import YEAR_MAX, YEAR_MIN
from app.services import league as league_service

router = APIRouter(tags=["public"])


@router.get("/league", response_model=league_service.League)
def get_public_league(
    session: SessionDep,
    season: int | None = Query(default=None, ge=YEAR_MIN, le=YEAR_MAX),
) -> league_service.League:
    """The DC Schools League table for a season (defaults to the latest): each school's best
    knockout finish per league tournament, its share of hosting points, and adjustments."""
    return league_service.league(session, season)
