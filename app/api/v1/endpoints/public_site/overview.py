from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.services.public_site import overview as overview_service

router = APIRouter(tags=["public"])


@router.get("/overview", response_model=overview_service.PublicOverview)
def get_public_overview(
    session: SessionDep,
    season: str | None = Query(default=None, pattern=r"^(all|\d{4})$"),
) -> overview_service.PublicOverview:
    """The circuit at a glance for one season (a year), or `all`. Defaults to the latest season."""
    return overview_service.overview(session, season)
