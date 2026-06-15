"""Ranking point analysis and a what-if standings simulator.

Bonus ranking points (per DECODE-season rules as described):
  1. Movement RP: alliance's combined Leave + Base points >= 21
  2. Goal RP: alliance's combined classified + overflowed artifacts
     >= a threshold (42 or 67 — configurable, since the exact cutoff may
     depend on event/season variant)
  3. Pattern RP: alliance scored >= 22 pattern points

Rates for these are normally pulled from FTCScout (see ftcscout_api.py),
which already computes them correctly per event. The field-name-based
detection below is only used as a local fallback when the user excludes
specific matches from a team's stats (FTCScout can't account for that, so
we recompute from raw FTC Events API match data instead). Those raw
`scoreDetails` field names aren't confirmed offline, so each criterion sums
over a list of candidate field names and falls back to "unknown" (None) if
none are present. If detection isn't working, open the "raw score details"
expander in the app's Team Detail tab to find the real field names and add
them to the *_FIELDS lists below.
"""

RP_LABELS = ["Movement RP (Leave+Base)", "Goal RP (Artifacts)", "Pattern RP"]

AUTO_RP_THRESHOLD = 21
ARTIFACT_RP_THRESHOLDS = (42, 67)
PATTERN_RP_THRESHOLD = 22

AUTO_RP_FIELDS = [
    "autoLeavePoints",
    "autoBasePoints",
    "leaveAutoPoints",
    "baseAutoPoints",
    "leavePoints",
    "basePoints",
    "dcBasePoints",
]

ARTIFACT_RP_FIELDS = [
    "artifactsClassified",
    "artifactsOverflowed",
    "classifiedArtifacts",
    "overflowArtifacts",
    "artifactsClassifiedCount",
    "artifactsOverflowedCount",
    "autoArtifactClassifiedPoints",
    "autoArtifactOverflowPoints",
    "dcArtifactClassifiedPoints",
    "dcArtifactOverflowPoints",
]

PATTERN_RP_FIELDS = [
    "patternPoints",
    "autoPatternPoints",
    "teleopPatternPoints",
    "dcPatternPoints",
]


def _sum_fields(alliance_detail, fields):
    """Sum any of `fields` present in alliance_detail. Returns (total, found)."""
    total = 0
    found = False
    for f in fields:
        if f in alliance_detail:
            found = True
            value = alliance_detail[f]
            if isinstance(value, (int, float)):
                total += value
    return total, found


def bonus_rp_criteria(artifact_threshold=42):
    """Return the list of (label, fields, threshold) for the three bonus RPs."""
    return [
        (RP_LABELS[0], AUTO_RP_FIELDS, AUTO_RP_THRESHOLD),
        (RP_LABELS[1], ARTIFACT_RP_FIELDS, artifact_threshold),
        (RP_LABELS[2], PATTERN_RP_FIELDS, PATTERN_RP_THRESHOLD),
    ]


def _detect_bonus_rp(alliance_detail, fields, threshold):
    """Return True/False if any candidate field is present, else None (unknown)."""
    total, found = _sum_fields(alliance_detail, fields)
    if not found:
        return None
    return total >= threshold


def match_result(red_score, blue_score):
    """Return (red_rp, blue_rp) for the win/loss/tie portion (3/0 or 1/1)."""
    if red_score > blue_score:
        return 3, 0
    if blue_score > red_score:
        return 0, 3
    return 1, 1


def rp_frequency(team_number, matches, artifact_threshold=42):
    """For a team, compute the fraction of played matches earning each bonus RP.

    matches: list of normalized match dicts (ftc_api.get_event_matches format),
        already filtered to ones this team played in.

    Returns dict: {label: {"rate": float or None, "n": int known, "total": int played}}
    """
    out = {}
    for label, fields, threshold in bonus_rp_criteria(artifact_threshold):
        known = 0
        earned = 0
        total = 0
        for m in matches:
            if not m["played"]:
                continue
            total += 1
            detail = m["redDetail"] if team_number in m["red"] else m["blueDetail"]
            result = _detect_bonus_rp(detail, fields, threshold)
            if result is not None:
                known += 1
                if result:
                    earned += 1
        out[label] = {
            "rate": (earned / known) if known else None,
            "n": known,
            "total": total,
        }
    return out


class Standings:
    """Tracks per-team totals for the what-if simulator."""

    def __init__(self):
        self.teams = {}

    def _team(self, team_number):
        return self.teams.setdefault(
            team_number,
            {"matchesPlayed": 0, "totalRP": 0.0, "totalPoints": 0.0, "wins": 0, "losses": 0, "ties": 0},
        )

    def seed(self, team_number, matches_played, total_rp, total_points=0.0, wins=0, losses=0, ties=0):
        """Initialize a team's totals from an external source (e.g. the FTC
        Events API's official rankings), so projections build on top of what
        has actually happened rather than a local recomputation.
        """
        self.teams[team_number] = {
            "matchesPlayed": matches_played,
            "totalRP": total_rp,
            "totalPoints": total_points,
            "wins": wins,
            "losses": losses,
            "ties": ties,
        }

    def _apply_alliance(self, team_list, score, wl_rp, bonus_rp):
        for team in team_list:
            t = self._team(team)
            t["matchesPlayed"] += 1
            t["totalRP"] += wl_rp + bonus_rp
            t["totalPoints"] += score
            if wl_rp == 3:
                t["wins"] += 1
            elif wl_rp == 0:
                t["losses"] += 1
            else:
                t["ties"] += 1

    def add_match(self, red_teams, blue_teams, red_score, blue_score, red_bonus_rp=0, blue_bonus_rp=0):
        red_wl_rp, blue_wl_rp = match_result(red_score, blue_score)
        self._apply_alliance(red_teams, red_score, red_wl_rp, red_bonus_rp)
        self._apply_alliance(blue_teams, blue_score, blue_wl_rp, blue_bonus_rp)

    def add_projected_match(self, red_teams, blue_teams, red_score, blue_score, red_bonus_rp=0, blue_bonus_rp=0):
        """For an unplayed (projected) match: there's no tie outcome — whichever
        alliance has the higher (or equal) predicted score is the predicted
        winner and gets the full 3 win RP, matching the tie-break used by
        predicted_winner(). This avoids a 1/1 RP "tie" split for matches that
        are actually predicted as a win for one side.
        """
        if red_score >= blue_score:
            red_wl_rp, blue_wl_rp = 3, 0
        else:
            red_wl_rp, blue_wl_rp = 0, 3
        self._apply_alliance(red_teams, red_score, red_wl_rp, red_bonus_rp)
        self._apply_alliance(blue_teams, blue_score, blue_wl_rp, blue_bonus_rp)

    def table(self):
        """Return a sorted list of standings rows (rank, team, avgRP, avgPoints, ...)."""
        rows = []
        for team, t in self.teams.items():
            mp = t["matchesPlayed"] or 1
            rows.append(
                {
                    "team": team,
                    "matchesPlayed": t["matchesPlayed"],
                    "avgRP": t["totalRP"] / mp,
                    "avgPoints": t["totalPoints"] / mp,
                    "wins": t["wins"],
                    "losses": t["losses"],
                    "ties": t["ties"],
                }
            )
        rows.sort(key=lambda r: (-r["avgRP"], -r["avgPoints"]))
        for i, r in enumerate(rows, start=1):
            r["rank"] = i
        return rows


# Candidate field names in the FTC Events API's rankings response for each
# value we need. Different season exports have used slightly different names,
# so try each in order. Note: sortOrder1/sortOrder2 are *per-match averages*
# (e.g. "4.4" RP/match), matching what's shown on the official rankings page —
# not totals — so they're multiplied by matchesPlayed below.
RANK_RP_FIELDS = ["sortOrder1", "rp", "rankingPoints", "totalRankingPoints"]
RANK_MATCHES_FIELDS = ["matchesPlayed", "matchesCounted", "qualMatchesPlayed"]
RANK_AVG_POINTS_FIELDS = ["sortOrder2", "qualAverage", "avgPoints", "averagePoints"]


def _first_present(d, fields):
    for f in fields:
        value = d.get(f)
        if isinstance(value, (int, float)):
            return value
    return None


def seed_standings_from_rankings(standings, official_rankings):
    """Seed `standings` with each team's actual current totals from the FTC
    Events API rankings endpoint (real RP earned so far, including bonus RPs,
    as officially scored). Returns the set of team numbers that were seeded;
    any team not in this set has no official ranking data yet and should fall
    back to a local computation.
    """
    seeded = set()
    for r in official_rankings:
        team = r.get("teamNumber")
        matches_played = _first_present(r, RANK_MATCHES_FIELDS)
        avg_rp = _first_present(r, RANK_RP_FIELDS)
        if team is None or matches_played is None or avg_rp is None:
            continue
        avg_points = _first_present(r, RANK_AVG_POINTS_FIELDS) or 0
        standings.seed(
            team,
            matches_played,
            avg_rp * matches_played,
            avg_points * matches_played,
            r.get("wins", 0),
            r.get("losses", 0),
            r.get("ties", 0),
        )
        seeded.add(team)
    return seeded


def build_standings_from_played(matches, artifact_threshold=42):
    """Build a Standings object from the event's already-played matches."""
    standings = Standings()
    for m in matches:
        if not m["played"]:
            continue
        red_bonus = _sum_bonus(m["redDetail"], artifact_threshold)
        blue_bonus = _sum_bonus(m["blueDetail"], artifact_threshold)
        standings.add_match(m["red"], m["blue"], m["redScore"], m["blueScore"], red_bonus, blue_bonus)
    return standings


def _sum_bonus(alliance_detail, artifact_threshold=42):
    total = 0
    for _, fields, threshold in bonus_rp_criteria(artifact_threshold):
        result = _detect_bonus_rp(alliance_detail, fields, threshold)
        if result:
            total += 1
    return total


def merge_rates(rate_weight_pairs):
    """Combine (rate, weight) pairs into a single weighted-average rate.

    Entries with rate=None or weight in (None, 0) are skipped. Returns
    {"rate": float or None, "n": total weight used}.
    """
    total_weight = 0
    total = 0.0
    for rate, weight in rate_weight_pairs:
        if rate is None or not weight:
            continue
        total += rate * weight
        total_weight += weight
    return {"rate": (total / total_weight) if total_weight else None, "n": total_weight}


def alliance_rp_rate(team_numbers, rp_freq_by_team, label):
    """Return the alliance's estimated rate (0-1) of earning the given bonus RP,
    or None if no team on the alliance has data for it.

    Uses the max rate among alliance partners, same logic as estimated_bonus_rp
    but for a single RP label.
    """
    rates = [
        rp_freq_by_team.get(team, {}).get(label, {}).get("rate")
        for team in team_numbers
    ]
    rates = [r for r in rates if r is not None]
    return max(rates) if rates else None


def estimated_bonus_rp(team_numbers, rp_freq_by_team, artifact_threshold=42):
    """Estimate expected bonus RP (0-3) for an alliance based on each team's
    historical rate of earning each bonus RP.

    Uses the max rate among alliance partners for each bonus RP type (a bonus is
    typically alliance-wide, so if either partner often achieves it, assume the
    alliance is likely to as well). Returned as a continuous expected value
    (e.g. 1.8), not rounded, since this feeds into an average-RP projection.
    """
    total = 0.0
    for label, _, _ in bonus_rp_criteria(artifact_threshold):
        rates = []
        for team in team_numbers:
            freq = rp_freq_by_team.get(team, {}).get(label, {})
            if freq.get("rate") is not None:
                rates.append(freq["rate"])
        if rates:
            total += max(rates)
    return total
