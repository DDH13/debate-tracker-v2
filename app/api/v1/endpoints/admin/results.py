from fastapi import APIRouter
from sqlmodel import SQLModel

from app.api.deps import SessionDep, get_or_404, results_errors
from app.models import Debate, Side, SpeakerScoreCreate, Tournament
from app.services import results

router = APIRouter(tags=["admin: results"])


class BallotUpsert(SQLModel):
    winner: Side
    discarded: bool = False
    forfeit: bool = False
    scores: list[SpeakerScoreCreate] = []


@router.get("/results/attention", response_model=list[results.AttentionRow])
def results_attention(session: SessionDep) -> list[results.AttentionRow]:
    """Every tournament with at least one debate that needs fixing, newest first. Computed
    from the stored data, so a debate stays listed until its data is fixed."""
    return results.attention(session)


@router.get("/tournaments/{tournament_id}/debates", response_model=results.TournamentDebatesOverview)
def tournament_debates(tournament_id: int, session: SessionDep) -> results.TournamentDebatesOverview:
    return results.tournament_debates(session, get_or_404(session, Tournament, tournament_id))


@router.get("/tournaments/{tournament_id}/teams", response_model=list[results.TeamRow])
def tournament_teams(tournament_id: int, session: SessionDep) -> list[results.TeamRow]:
    """Teams with school, members and debate count, for the data section's Teams tab."""
    return results.tournament_teams(session, get_or_404(session, Tournament, tournament_id))


@router.get("/tournaments/{tournament_id}/delete-info", response_model=results.DeleteInfo)
def tournament_delete_info(tournament_id: int, session: SessionDep) -> results.DeleteInfo:
    return results.delete_info(session, get_or_404(session, Tournament, tournament_id))


@router.get("/debates/{debate_id}/sheet", response_model=results.DebateSheet)
def debate_sheet(debate_id: int, session: SessionDep) -> results.DebateSheet:
    return results.debate_sheet(session, get_or_404(session, Debate, debate_id))


@router.put("/debates/{debate_id}/ballots/{judge_id}", response_model=results.DebateSheet)
def put_ballot(
    debate_id: int, judge_id: int, body: BallotUpsert, session: SessionDep
) -> results.DebateSheet:
    """Create or replace one judge's ballot atomically, then recompute the winner."""
    debate = get_or_404(session, Debate, debate_id)
    with results_errors():
        results.upsert_ballot(
            session,
            debate,
            judge_id,
            winner=body.winner,
            discarded=body.discarded,
            forfeit=body.forfeit,
            scores=body.scores,
        )
    session.commit()
    session.refresh(debate)
    return results.debate_sheet(session, debate)
