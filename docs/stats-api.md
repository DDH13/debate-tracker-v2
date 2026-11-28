# Score and history queries

All grouped per tournament (id, name, abbreviation, date). "Counted" means from a
non-discarded, non-forfeit ballot.

| Endpoint | Returns |
|----------|---------|
| `GET /debaters/{id}/scores?include_replies=false&normalized=false` | Every counted score per round (judge, side, position, score). `normalized=true` returns the tab's round scores instead (panel mean, replies dropped, iron max) with an `is_iron` flag. |
| `GET /stats/debater-scores?normalized=` | The same for every debater. |
| `GET /debaters/{id}/debates?stage=prelim\|elim` | Debates with side, opponent team and result. |
| `GET /debaters/{id}/teams` | Teams joined with their tournament. |
| `GET /judges/{id}/scores?include_replies=false` | Scores the judge gave, per round. |
| `GET /judges/{id}/debates?stage=` | Panel memberships (chair/trainee, whether a ballot was submitted). |
| `GET /stats/tournament-averages` | Mean and count of counted substantive prelim scores per tournament. |
