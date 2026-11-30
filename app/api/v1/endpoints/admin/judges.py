from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import Session, col, func, or_, select

from app.api.crud import ListParams, add_crud_routes
from app.api.deps import SessionDep, get_or_404, merge_errors
from app.models import (
    Institution,
    Judge,
    JudgeAdmin,
    JudgeAffiliation,
    JudgeAffiliationCreate,
    JudgeAffiliationPublic,
    JudgeAffiliationUpdate,
    JudgeLevel,
    JudgeRecordPublic,
    JudgeRecordUpdate,
    User,
)
from app.services import judges as judge_service
from app.services import merge, split

router = APIRouter()

views = APIRouter(prefix="/judges", tags=["admin: judges"])


# Static paths before `/{judge_id}...`. These moved here from the public /judges router:
# they carry personal fields or are merge tooling.
@views.get("/duplicates", response_model=list[merge.DuplicateGroup])
def find_duplicate_judges(session: SessionDep) -> list[merge.DuplicateGroup]:
    return merge.find_duplicates(session, Judge)


@views.get("/merge-info", response_model=list[merge.JudgeMergeInfo])
def judge_merge_info(session: SessionDep) -> list[merge.JudgeMergeInfo]:
    return merge.judge_merge_info(session)


# Static before the `/{judge_id}/...` routes.
@views.get("/registry", response_model=list[judge_service.JudgeRegistryRow])
def registry(
    session: SessionDep,
    q: str | None = None,
    level: JudgeLevel | None = None,
    institution_id: int | None = None,
) -> list[judge_service.JudgeRegistryRow]:
    """Every judge with their level, affiliations and involvement (from the imported
    panels), most recently active first. Unpaginated."""
    return judge_service.judge_registry(session, q, level, institution_id)


@views.get("", response_model=list[JudgeAdmin])
def list_judge_records(
    session: SessionDep,
    institution_id: int | None = None,
    q: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
) -> list[Judge]:
    """Full judge records, personal fields included. `q` is a case-insensitive name search."""
    query = select(Judge).order_by(col(Judge.id))
    if institution_id is not None:
        query = query.where(Judge.institution_id == institution_id)
    if q and q.strip():
        first_last = func.trim(
            func.coalesce(Judge.first_name, "") + " " + func.coalesce(Judge.last_name, "")
        )
        query = query.where(
            or_(
                col(Judge.full_name).icontains(q.strip(), autoescape=True),
                first_last.icontains(q.strip(), autoescape=True),
            )
        )
    return list(session.exec(query.offset(offset).limit(limit)).all())


@views.get("/{judge_id}", response_model=JudgeAdmin)
def get_judge_record(judge_id: int, session: SessionDep) -> Judge:
    """The full judge record, personal fields included."""
    return get_or_404(session, Judge, judge_id)


@views.get("/{judge_id}/split-info", response_model=list[split.SplitTournament])
def judge_split_info(judge_id: int, session: SessionDep) -> list[split.SplitTournament]:
    """The judge's tournaments with their panels and ballots, most recent first."""
    with merge_errors():
        return split.split_info_judge(session, judge_id)


@views.post("/{judge_id}/split", response_model=split.SplitResult)
def split_judge(judge_id: int, body: split.JudgeSplitRequest, session: SessionDep) -> split.SplitResult:
    """Move the panels, ballots and feedback of the chosen tournaments to a new judge (or
    `target_id`). `dry_run` previews without saving."""
    with merge_errors():
        return split.split_judge(session, judge_id, body)


@views.get("/{judge_id}/detail", response_model=judge_service.JudgeDetail)
def detail(judge_id: int, session: SessionDep) -> judge_service.JudgeDetail:
    return judge_service.judge_detail(session, get_or_404(session, Judge, judge_id))


@views.put("/{judge_id}/record", response_model=JudgeRecordPublic)
def update_record(judge_id: int, body: JudgeRecordUpdate, session: SessionDep):
    """Sets the board's level and notes for a judge (created on first save)."""
    return judge_service.upsert_record(session, get_or_404(session, Judge, judge_id), body)


router.include_router(views)


class AffiliationFilters(ListParams):
    judge_id: int | None = None
    institution_id: int | None = None


def _check_years(_session: Session, affiliation: JudgeAffiliation, _user: User) -> None:
    if affiliation.from_year and affiliation.to_year and affiliation.to_year < affiliation.from_year:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="to_year must not be before from_year"
        )


affiliations = APIRouter(prefix="/judge-affiliations", tags=["admin: judges"])
add_crud_routes(
    affiliations,
    noun="judge_affiliation",
    model=JudgeAffiliation,
    create_schema=JudgeAffiliationCreate,
    public_schema=JudgeAffiliationPublic,
    update_schema=JudgeAffiliationUpdate,
    filters=AffiliationFilters,
    order_by=(JudgeAffiliation.judge_id,),
    parents={"judge_id": Judge, "institution_id": Institution},
    on_save=_check_years,
)
router.include_router(affiliations)
