from fastapi import APIRouter, HTTPException, Query, Request, Response, status

from app.api.deps import SessionDep
from app.services import wrapped

router = APIRouter(prefix="/wrapped", tags=["wrapped"])

NOT_FOUND = "No Wrapped for that email"


def _brake(request: Request, response: Response) -> None:
    # The response is personal to whoever typed the email: never cache it anywhere.
    response.headers["Cache-Control"] = "no-store"
    ip = request.client.host if request.client else None
    if (wait := wrapped.retry_after(ip)) is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many lookups. Try again later.",
            headers={"Retry-After": str(wait), "Cache-Control": "no-store"},
        )


@router.get("/debater", response_model=wrapped.WrappedDebater)
def get_wrapped_debater(
    request: Request, response: Response, session: SessionDep, email: str = Query(min_length=3, max_length=320)
) -> wrapped.WrappedDebater:
    _brake(request, response)
    debater = wrapped.find_debater(session, email)
    if debater is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND, headers={"Cache-Control": "no-store"})
    return wrapped.build_wrapped_debater(session, debater)


@router.get("/judge", response_model=wrapped.WrappedJudge)
def get_wrapped_judge(
    request: Request, response: Response, session: SessionDep, email: str = Query(min_length=3, max_length=320)
) -> wrapped.WrappedJudge:
    _brake(request, response)
    judge = wrapped.find_judge(session, email)
    if judge is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND, headers={"Cache-Control": "no-store"})
    return wrapped.build_wrapped_judge(session, judge)
