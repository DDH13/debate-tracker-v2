from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import BoardUserDep, SessionDep, merge_errors
from app.models import DebaterAdmin, InstitutionPublic, JudgeAdmin
from app.services import merge, merge_candidates as candidates

router = APIRouter(prefix="/merge", tags=["admin: merge"])


class MergeManyRequest(BaseModel):
    """Merge every `source_ids` record into `target_id` (all or nothing)."""

    target_id: int
    source_ids: list[int] = Field(min_length=1)


class DismissRequest(BaseModel):
    """Mark every pair among `ids` as "not the same"."""

    ids: list[int] = Field(min_length=2)


class DismissResult(BaseModel):
    dismissed: int


# Likely duplicates with the figures needed to judge them, then the merge and the "not the same"
# mark. Static paths only (no `/{id}`), so nothing here can claim another route.


@router.get("/schools", response_model=list[candidates.SchoolGroup])
def school_groups(session: SessionDep) -> list[candidates.SchoolGroup]:
    return candidates.school_candidates(session)


@router.post("/schools", response_model=InstitutionPublic)
def merge_schools(body: MergeManyRequest, session: SessionDep):
    with merge_errors():
        return merge.merge_institutions(session, body.target_id, body.source_ids)


@router.post("/schools/dismiss", response_model=DismissResult)
def dismiss_schools(body: DismissRequest, session: SessionDep, user: BoardUserDep) -> DismissResult:
    with merge_errors():
        return DismissResult(dismissed=candidates.dismiss(session, "institution", body.ids, user.id))


@router.get("/debaters", response_model=list[candidates.DebaterGroup])
def debater_groups(session: SessionDep) -> list[candidates.DebaterGroup]:
    return candidates.debater_candidates(session)


@router.post("/debaters", response_model=DebaterAdmin)
def merge_debaters(body: MergeManyRequest, session: SessionDep):
    with merge_errors():
        return merge.merge_debaters_many(session, body.target_id, body.source_ids)


@router.post("/debaters/dismiss", response_model=DismissResult)
def dismiss_debaters(body: DismissRequest, session: SessionDep, user: BoardUserDep) -> DismissResult:
    with merge_errors():
        return DismissResult(dismissed=candidates.dismiss(session, "debater", body.ids, user.id))


@router.get("/judges", response_model=list[candidates.JudgeGroup])
def judge_groups(session: SessionDep) -> list[candidates.JudgeGroup]:
    return candidates.judge_candidates(session)


@router.post("/judges", response_model=JudgeAdmin)
def merge_judges(body: MergeManyRequest, session: SessionDep):
    with merge_errors():
        return merge.merge_judges_many(session, body.target_id, body.source_ids)


@router.post("/judges/dismiss", response_model=DismissResult)
def dismiss_judges(body: DismissRequest, session: SessionDep, user: BoardUserDep) -> DismissResult:
    with merge_errors():
        return DismissResult(dismissed=candidates.dismiss(session, "judge", body.ids, user.id))
