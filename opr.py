"""OPR (Offensive Power Rating) computation via least-squares.

OPR is computed on each alliance's non-penalty score: the points an alliance
earned for its own scoring, with any points awarded to it because the
opponent committed fouls subtracted back out. This matches FTCScout's OPR
methodology and avoids inflating a team's rating just because its opponents
foul a lot.
"""

import numpy as np

# Candidate field names (in an alliance's score detail) for penalty points
# that alliance *committed*, i.e. points handed to the opponent. Summed over
# whichever of these are present.
FOUL_POINTS_FIELDS = [
    "foulPointsCommitted",
    "majorPenalties",
    "minorPenalties",
    "foulCount",
    "penaltyPointsCommitted",
]


def _foul_points_committed(alliance_detail):
    if not alliance_detail:
        return 0.0
    for field in FOUL_POINTS_FIELDS:
        value = alliance_detail.get(field)
        if isinstance(value, (int, float)):
            return float(value)
    return 0.0


def _non_penalty_score(score, opponent_detail):
    return score - _foul_points_committed(opponent_detail)


def compute_event_opr(matches, excluded_match_ids=None):
    """Compute non-penalty OPR for every team that appears in `matches`.

    matches: list of dicts as returned by ftc_api.get_event_matches (must have
        'matchId', 'red', 'blue', 'redScore', 'blueScore', 'redDetail',
        'blueDetail', 'played').
    excluded_match_ids: optional set of matchId strings to drop before solving.

    Returns: dict mapping teamNumber -> opr (float).
    """
    excluded_match_ids = excluded_match_ids or set()

    played = [
        m
        for m in matches
        if m["played"] and m["matchId"] not in excluded_match_ids and m["red"] and m["blue"]
    ]
    if not played:
        return {}

    teams = sorted({t for m in played for t in m["red"] + m["blue"]})
    team_index = {t: i for i, t in enumerate(teams)}

    rows = []
    scores = []
    for m in played:
        red_row = np.zeros(len(teams))
        for t in m["red"]:
            red_row[team_index[t]] = 1
        rows.append(red_row)
        scores.append(_non_penalty_score(m["redScore"], m.get("blueDetail")))

        blue_row = np.zeros(len(teams))
        for t in m["blue"]:
            blue_row[team_index[t]] = 1
        rows.append(blue_row)
        scores.append(_non_penalty_score(m["blueScore"], m.get("redDetail")))

    A = np.array(rows)
    b = np.array(scores, dtype=float)
    opr, *_ = np.linalg.lstsq(A, b, rcond=None)

    return {team: float(opr[i]) for team, i in team_index.items()}
