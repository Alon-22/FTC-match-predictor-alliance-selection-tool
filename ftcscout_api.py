"""Client for the FTCScout GraphQL API (https://api.ftcscout.org/graphql).

Used to pull precomputed per-event OPR and bonus ranking-point rates for a
team, instead of recomputing them ourselves from raw match data.
"""

import requests
import streamlit as st

URL = "https://api.ftcscout.org/graphql"

TEAM_EVENTS_QUERY = """
query($number: Int!, $season: Int!) {
  teamByNumber(number: $number) {
    events(season: $season) {
      eventCode
      event { start end name }
      stats {
        __typename
        ... on TeamEventStats2025 {
          rp
          wins
          losses
          ties
          qualMatchesPlayed
          opr { totalPoints }
          avg { movementRp goalRp patternRp }
        }
        ... on TeamEventStats2024 {
          rp
          wins
          losses
          ties
          qualMatchesPlayed
          opr { totalPoints }
        }
      }
    }
  }
}
"""


@st.cache_data(ttl=3600, show_spinner=False)
def get_team_events(season, team_number):
    """Return a list of this team's events in `season` with FTCScout stats.

    Each entry: {eventCode, start, end, name, opr, matchesPlayed, rpRates}
    where rpRates maps the three bonus-RP labels (see rankings.RP_LABELS) to
    a rate (0-1) or None if unavailable, and opr/matchesPlayed are None if
    the event hasn't been scored yet.
    """
    try:
        resp = requests.post(
            URL,
            json={"query": TEAM_EVENTS_QUERY, "variables": {"number": team_number, "season": season}},
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError):
        return []

    team = (data.get("data") or {}).get("teamByNumber")
    if not team:
        return []

    out = []
    for ev in team.get("events", []):
        stats = ev.get("stats") or {}
        opr_obj = stats.get("opr")
        avg = stats.get("avg") or {}
        out.append(
            {
                "eventCode": ev["eventCode"],
                "start": ev["event"]["start"],
                "end": ev["event"]["end"],
                "name": ev["event"]["name"],
                "opr": opr_obj["totalPoints"] if opr_obj else None,
                "matchesPlayed": stats.get("qualMatchesPlayed"),
                "rpRates": {
                    "Movement RP (Leave+Base)": avg.get("movementRp"),
                    "Goal RP (Artifacts)": avg.get("goalRp"),
                    "Pattern RP": avg.get("patternRp"),
                },
            }
        )
    return out
