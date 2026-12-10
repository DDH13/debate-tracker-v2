from fastapi import APIRouter, Depends

from app.api.deps import require_board, require_board_for_writes
from app.api.v1.endpoints import (
    admin,
    auth,
    ballots,
    debaters,
    debates,
    institutions,
    judges,
    me,
    motions,
    public_site,
    rounds,
    stats,
    teams,
    tournaments,
    wrapped,
)

api_router = APIRouter()
api_router.include_router(auth.router)
# Any signed-in console user (volunteers included); read-only.
api_router.include_router(me.router)

# Public reads; every write needs a board user.
for public_router in (
    tournaments.router,
    institutions.router,
    debaters.router,
    judges.router,
    teams.router,
    rounds.router,
    motions.router,
    debates.router,
    ballots.router,
    stats.router,
):
    api_router.include_router(public_router, dependencies=[Depends(require_board_for_writes)])

# Page endpoints for the public site (reads only; writes would need a board user).
api_router.include_router(public_site.router, dependencies=[Depends(require_board_for_writes)])

# DC Wrapped: look-ups by email (GET only; the response carries no personal field).
api_router.include_router(wrapped.router, dependencies=[Depends(require_board_for_writes)])

api_router.include_router(admin.router, dependencies=[Depends(require_board)])
