"""Likely duplicates for the merge screen (`/admin/merge`): groups of schools, debaters or judges
that look like one record, each member with the figures a human needs to decide.

Nothing here merges or guesses: a group is a lead. People are related by `person_key` equality
or `name_relation` (debaters only at a related school; judges represent different schools at
different tournaments, so anywhere); schools by `institution_key` equality or `school_relation`
(`same` = spelling, `subset` = extra words at the end, listed last). Pairs the board dismissed
(`MergeDismissal`) are left out. A group whose members share a tournament is kept but marked
(`same_tournament`): two records in one tournament are usually two people.

Every figure comes from grouped queries over the members of the groups, so the query count
doesn't grow with the number of groups."""

from collections import defaultdict
from datetime import date

from sqlmodel import Session, SQLModel, func, select

from app.models import (
    Ballot,
    Debater,
    Institution,
    Judge,
    JudgeAffiliation,
    MergeDismissal,
    Membership,
    SpeakerScore,
    Team,
    TeamMember,
    Tournament,
    TournamentRegistration,
)
from app.models.enums import SpeakerPosition
from app.services.institutions import school_relation
from app.services.merge import MergeInvalid, MergeNotFound
from app.services.public_site.schools import latest_team_school, school_id
from app.services.stats import core
from app.services.stats import judge as judge_stats
from app.services.text import institution_key, name_relation, person_key

REASON_LABELS = {
    "same": "same name",
    "spelling": "spelling",
    "middle": "middle name",
    "reordered": "reordered",
    "initials": "initials",
    "extra": "extra words",
}


class MergeTournament(SQLModel):
    id: int
    name: str
    date: date | None


class TeamAppearance(SQLModel):
    team_id: int
    team_name: str
    institution_id: int | None
    institution_name: str | None
    tournament: MergeTournament


class DebaterCandidate(SQLModel):
    id: int
    name: str
    institution_id: int | None
    institution_name: str | None
    email: str | None
    gender: str | None
    birthdate: date | None
    speeches: int
    debates: int
    teams: list[TeamAppearance]


class JudgeCandidate(SQLModel):
    id: int
    name: str
    institution_id: int | None
    institution_name: str | None
    email: str | None
    gender: str | None
    prelims_judged: int
    elims_judged: int
    tournaments: list[MergeTournament]
    schools: list[str]


class SchoolTeam(SQLModel):
    id: int
    name: str
    tournament: MergeTournament


class SchoolCandidate(SQLModel):
    id: int
    name: str
    code: str | None
    kind: str | None
    district: str | None
    teams: int
    tournaments: list[MergeTournament]
    debaters: int
    judges: int
    # The names behind the counts, so a human can tell whether two records are one school.
    team_list: list[SchoolTeam]
    debater_names: list[str]
    judge_names: list[str]
    membership_years: list[int]
    registrations: int


class DebaterGroup(SQLModel):
    reasons: list[str]
    same_tournament: list[MergeTournament]
    members: list[DebaterCandidate]


class JudgeGroup(SQLModel):
    reasons: list[str]
    same_tournament: list[MergeTournament]
    members: list[JudgeCandidate]


class SchoolGroup(SQLModel):
    reasons: list[str]
    same_tournament: list[MergeTournament]
    members: list[SchoolCandidate]


# --- pairing ------------------------------------------------------------------------------------


def _dismissed(session: Session, kind: str) -> set[tuple[int, int]]:
    return set(
        session.exec(select(MergeDismissal.low_id, MergeDismissal.high_id).where(MergeDismissal.kind == kind)).all()
    )


def _components(pairs: dict[tuple[int, int], str]) -> list[tuple[list[int], list[str]]]:
    """Union-find over the pairs: member ids (sorted) and the distinct reasons of each group."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[find(a)] = find(b)
    members: dict[int, set[int]] = defaultdict(set)
    reasons: dict[int, set[str]] = defaultdict(set)
    for (a, b), reason in pairs.items():
        root = find(a)
        members[root] |= {a, b}
        reasons[root].add(reason)
    return [(sorted(members[r]), sorted(reasons[r], key=list(REASON_LABELS).index)) for r in members]


def _related_school(a: int | None, b: int | None, names: dict[int, str]) -> bool:
    if a is None or b is None or a == b:
        return True
    return school_relation(names[a], names[b]) in ("same", "subset")


def _person_pairs(session: Session, model: type[Debater] | type[Judge], kind: str) -> dict[tuple[int, int], str]:
    rows = session.exec(select(model).order_by(model.id)).all()
    names = {i.id: i.name for i in session.exec(select(Institution)).all()}
    if model is Debater:
        latest = latest_team_school()
        school = dict(
            session.exec(select(Debater.id, school_id(latest)).outerjoin(latest, latest.c.debater_id == Debater.id)).all()
        )
    else:
        school = {}
    dismissed = _dismissed(session, kind)

    tokens: dict[int, list[str]] = {}
    buckets: dict[tuple, list[int]] = defaultdict(list)
    for row in rows:
        words = person_key(core.display_name(row.full_name, row.first_name, row.last_name)).split()
        if not words:
            continue
        tokens[row.id] = words
        # Spelling variants, middle names and initials keep the first letters; a reordered name
        # has the same words, so it shares the sorted tuple.
        buckets[("letters", words[0][0], words[-1][0])].append(row.id)
        buckets[("words", tuple(sorted(words)))].append(row.id)

    display = {
        r.id: core.display_name(r.full_name, r.first_name, r.last_name) for r in rows if r.id in tokens
    }
    pairs: dict[tuple[int, int], str] = {}
    for ids in buckets.values():
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                low, high = (a, b) if a < b else (b, a)
                if (low, high) in pairs or (low, high) in dismissed:
                    continue
                if model is Debater and not _related_school(school.get(low), school.get(high), names):
                    continue
                if tokens[low] == tokens[high]:
                    pairs[(low, high)] = "same"
                    continue
                relation = name_relation(display[low], display[high])
                if relation is not None:
                    pairs[(low, high)] = relation
    return pairs


def _school_pairs(session: Session) -> dict[tuple[int, int], str]:
    schools = session.exec(select(Institution).order_by(Institution.id)).all()
    dismissed = _dismissed(session, "institution")
    pairs: dict[tuple[int, int], str] = {}
    for i, a in enumerate(schools):
        for b in schools[i + 1 :]:
            if (a.id, b.id) in dismissed:
                continue
            if institution_key(a.name) == institution_key(b.name):
                pairs[(a.id, b.id)] = "same"
                continue
            relation = school_relation(a.name, b.name)
            if relation == "same":
                pairs[(a.id, b.id)] = "spelling"
            elif relation == "subset":
                pairs[(a.id, b.id)] = "extra"
    return pairs


def _shared_tournaments(
    groups: list[list[int]], tournaments_by_member: dict[int, dict[int, MergeTournament]]
) -> list[list[MergeTournament]]:
    shared = []
    for members in groups:
        seen: dict[int, int] = defaultdict(int)
        for member in members:
            for tournament_id in tournaments_by_member.get(member, {}):
                seen[tournament_id] += 1
        refs = {}
        for member in members:
            refs.update(tournaments_by_member.get(member, {}))
        shared.append(sorted((refs[t] for t, n in seen.items() if n > 1), key=lambda r: (r.date or date.min, r.id)))
    return shared


def _order(groups: list[tuple[list[int], list[str]]], name_of: dict[int, str]) -> list[tuple[list[int], list[str]]]:
    """Groups with a "same name" / spelling reason first; extra-words-only groups last."""
    return sorted(
        groups,
        key=lambda g: (g[1] == ["extra"], name_of.get(g[0][0], "").casefold(), g[0][0]),
    )


def _tournament_refs(session: Session, ids: set[int]) -> dict[int, MergeTournament]:
    if not ids:
        return {}
    return {
        t.id: MergeTournament(id=t.id, name=t.name, date=t.date)
        for t in session.exec(select(Tournament).where(Tournament.id.in_(ids))).all()
    }


def _dated(refs: list[MergeTournament]) -> list[MergeTournament]:
    return sorted(refs, key=lambda r: (r.date or date.min, r.id))


# --- debaters -----------------------------------------------------------------------------------


def debater_candidates(session: Session) -> list[DebaterGroup]:
    groups = _components(_person_pairs(session, Debater, "debater"))
    ids = sorted({m for members, _ in groups for m in members})
    if not ids:
        return []
    debaters = {d.id: d for d in session.exec(select(Debater).where(Debater.id.in_(ids))).all()}
    institutions = {i.id: i.name for i in session.exec(select(Institution)).all()}
    latest = latest_team_school()
    school = dict(
        session.exec(
            select(Debater.id, school_id(latest))
            .outerjoin(latest, latest.c.debater_id == Debater.id)
            .where(Debater.id.in_(ids))
        ).all()
    )
    counted = (Ballot.discarded == False, Ballot.forfeit == False)  # noqa: E712
    speeches = dict(
        session.exec(
            select(SpeakerScore.debater_id, func.count())
            .join(Ballot, SpeakerScore.ballot_id == Ballot.id)
            .where(SpeakerScore.debater_id.in_(ids), SpeakerScore.position != SpeakerPosition.REPLY, *counted)
            .group_by(SpeakerScore.debater_id)
        ).all()
    )
    debates = dict(
        session.exec(
            select(SpeakerScore.debater_id, func.count(func.distinct(Ballot.debate_id)))
            .join(Ballot, SpeakerScore.ballot_id == Ballot.id)
            .where(SpeakerScore.debater_id.in_(ids), *counted)
            .group_by(SpeakerScore.debater_id)
        ).all()
    )
    teams: dict[int, list[TeamAppearance]] = defaultdict(list)
    for debater_id, team, tournament in session.exec(
        select(TeamMember.debater_id, Team, Tournament)
        .join(Team, TeamMember.team_id == Team.id)
        .join(Tournament, Team.tournament_id == Tournament.id)
        .where(TeamMember.debater_id.in_(ids))
        .order_by(Tournament.date.nulls_last(), Tournament.id, Team.id)
    ).all():
        teams[debater_id].append(
            TeamAppearance(
                team_id=team.id,
                team_name=team.name,
                institution_id=team.institution_id,
                institution_name=institutions.get(team.institution_id),
                tournament=MergeTournament(id=tournament.id, name=tournament.name, date=tournament.date),
            )
        )

    name_of = {i: core.display_name(d.full_name, d.first_name, d.last_name) for i, d in debaters.items()}
    ordered = _order(groups, name_of)
    shared = _shared_tournaments(
        [m for m, _ in ordered], {i: {a.tournament.id: a.tournament for a in teams.get(i, [])} for i in ids}
    )
    return [
        DebaterGroup(
            reasons=[REASON_LABELS[r] for r in reasons],
            same_tournament=shared[n],
            members=[
                DebaterCandidate(
                    id=i,
                    name=name_of[i],
                    institution_id=school.get(i),
                    institution_name=institutions.get(school.get(i)),
                    email=debaters[i].email,
                    gender=debaters[i].gender,
                    birthdate=debaters[i].birthdate,
                    speeches=speeches.get(i, 0),
                    debates=debates.get(i, 0),
                    teams=teams.get(i, []),
                )
                for i in members
            ],
        )
        for n, (members, reasons) in enumerate(ordered)
    ]


# --- judges -------------------------------------------------------------------------------------


def judge_candidates(session: Session) -> list[JudgeGroup]:
    groups = _components(_person_pairs(session, Judge, "judge"))
    ids = sorted({m for members, _ in groups for m in members})
    if not ids:
        return []
    judges = {j.id: j for j in session.exec(select(Judge).where(Judge.id.in_(ids))).all()}
    institutions = {i.id: i.name for i in session.exec(select(Institution)).all()}
    aggregates = judge_stats.compute_judge_aggregates(session)
    refs = _tournament_refs(session, {t for i in ids if i in aggregates for t in aggregates[i].tournament_ids})
    listed: dict[int, set[str]] = defaultdict(set)
    for judge_id, institution_id in session.exec(
        select(JudgeAffiliation.judge_id, JudgeAffiliation.institution_id).where(JudgeAffiliation.judge_id.in_(ids))
    ).all():
        listed[judge_id].add(institutions.get(institution_id, ""))
    tournaments = {
        i: {t: refs[t] for t in (aggregates[i].tournament_ids if i in aggregates else ()) if t in refs} for i in ids
    }
    name_of = {i: core.display_name(j.full_name, j.first_name, j.last_name) for i, j in judges.items()}
    ordered = _order(groups, name_of)
    shared = _shared_tournaments([m for m, _ in ordered], tournaments)
    results = []
    for n, (members, reasons) in enumerate(ordered):
        cards = []
        for i in members:
            agg = aggregates.get(i)
            judge = judges[i]
            schools = set(listed.get(i, set()))
            if judge.institution_id is not None:
                schools.add(institutions.get(judge.institution_id, ""))
            cards.append(
                JudgeCandidate(
                    id=i,
                    name=name_of[i],
                    institution_id=judge.institution_id,
                    institution_name=institutions.get(judge.institution_id),
                    email=judge.email,
                    gender=judge.gender,
                    prelims_judged=agg.prelims_judged if agg else 0,
                    elims_judged=agg.elims_judged if agg else 0,
                    tournaments=_dated(list(tournaments[i].values())),
                    schools=sorted(s for s in schools if s),
                )
            )
        results.append(
            JudgeGroup(reasons=[REASON_LABELS[r] for r in reasons], same_tournament=shared[n], members=cards)
        )
    return results


# --- schools ------------------------------------------------------------------------------------


def school_candidates(session: Session) -> list[SchoolGroup]:
    groups = _components(_school_pairs(session))
    ids = sorted({m for members, _ in groups for m in members})
    if not ids:
        return []
    schools = {i.id: i for i in session.exec(select(Institution).where(Institution.id.in_(ids))).all()}
    teams: dict[int, list[SchoolTeam]] = defaultdict(list)
    tournaments: dict[int, dict[int, MergeTournament]] = defaultdict(dict)
    for team, tournament in session.exec(
        select(Team, Tournament).join(Tournament, Team.tournament_id == Tournament.id).where(Team.institution_id.in_(ids))
    ).all():
        ref = MergeTournament(id=tournament.id, name=tournament.name, date=tournament.date)
        tournaments[team.institution_id][tournament.id] = ref
        teams[team.institution_id].append(SchoolTeam(id=team.id, name=team.name, tournament=ref))
    debaters: dict[int, list[str]] = defaultdict(list)
    for d in session.exec(select(Debater).where(Debater.institution_id.in_(ids))).all():
        debaters[d.institution_id].append(core.display_name(d.full_name, d.first_name, d.last_name))
    judges: dict[int, list[str]] = defaultdict(list)
    for j in session.exec(select(Judge).where(Judge.institution_id.in_(ids))).all():
        judges[j.institution_id].append(core.display_name(j.full_name, j.first_name, j.last_name))
    years: dict[int, list[int]] = defaultdict(list)
    for institution_id, year in session.exec(
        select(Membership.institution_id, Membership.year).where(Membership.institution_id.in_(ids)).order_by(Membership.year)
    ).all():
        years[institution_id].append(year)
    registrations = dict(
        session.exec(
            select(TournamentRegistration.institution_id, func.count())
            .where(TournamentRegistration.institution_id.in_(ids))
            .group_by(TournamentRegistration.institution_id)
        ).all()
    )
    name_of = {i: s.name for i, s in schools.items()}
    ordered = _order(groups, name_of)
    shared = _shared_tournaments([m for m, _ in ordered], tournaments)
    return [
        SchoolGroup(
            reasons=[REASON_LABELS[r] for r in reasons],
            same_tournament=shared[n],
            members=[
                SchoolCandidate(
                    id=i,
                    name=schools[i].name,
                    code=schools[i].code,
                    kind=getattr(schools[i].kind, "value", schools[i].kind),
                    district=schools[i].district,
                    teams=len(teams[i]),
                    tournaments=_dated(list(tournaments[i].values())),
                    debaters=len(debaters[i]),
                    judges=len(judges[i]),
                    team_list=sorted(
                        teams[i], key=lambda t: (t.tournament.date or date.min, t.tournament.id, t.name.casefold())
                    ),
                    debater_names=sorted(debaters[i], key=str.casefold),
                    judge_names=sorted(judges[i], key=str.casefold),
                    membership_years=years.get(i, []),
                    registrations=registrations.get(i, 0),
                )
                for i in members
            ],
        )
        for n, (members, reasons) in enumerate(ordered)
    ]


# --- dismissal ----------------------------------------------------------------------------------


def dismiss(session: Session, kind: str, ids: list[int], user_id: int | None) -> int:
    """Mark every pair among `ids` "not the same". Returns the pairs newly recorded."""
    unique = sorted(set(ids))
    if len(unique) < 2:
        raise MergeInvalid("Give at least two ids to dismiss")
    model = {"debater": Debater, "judge": Judge, "institution": Institution}[kind]
    found = set(session.exec(select(model.id).where(model.id.in_(unique))).all())
    if missing := [i for i in unique if i not in found]:
        raise MergeNotFound(f"{model.__name__} {missing[0]} not found")
    existing = _dismissed(session, kind)
    added = 0
    for n, low in enumerate(unique):
        for high in unique[n + 1 :]:
            if (low, high) not in existing:
                session.add(MergeDismissal(kind=kind, low_id=low, high_id=high, dismissed_by=user_id))
                added += 1
    session.commit()
    return added
