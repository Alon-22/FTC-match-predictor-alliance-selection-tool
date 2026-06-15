"""Thin wrapper around the FTC Events API (https://ftc-api.firstinspires.org/v2.0)."""

import requests
import streamlit as st

BASE_URL = "https://ftc-api.firstinspires.org/v2.0"


def _get(season, path, username, api_key, params=None):
    url = f"{BASE_URL}/{season}/{path}"
    resp = requests.get(url, auth=(username, api_key), params=params, timeout=20)
    resp.raise_for_status()
    return resp.json()


@st.cache_data(ttl=3600, show_spinner=False)
def get_event_info(season, event_code, username, api_key):
    data = _get(season, "events", username, api_key, {"eventCode": event_code})
    events = data.get("events", [])
    return events[0] if events else None


@st.cache_data(ttl=600, show_spinner=False)
def get_schedule(season, event_code, username, api_key, tournament_level="qual"):
    data = _get(
        season,
        f"schedule/{event_code}",
        username,
        api_key,
        {"tournamentLevel": tournament_level},
    )
    return data.get("schedule", [])


@st.cache_data(ttl=600, show_spinner=False)
def get_matches(season, event_code, username, api_key, tournament_level="qual"):
    data = _get(
        season,
        f"matches/{event_code}",
        username,
        api_key,
        {"tournamentLevel": tournament_level},
    )
    return data.get("matches", [])


@st.cache_data(ttl=600, show_spinner=False)
def get_scores(season, event_code, username, api_key, tournament_level="qual"):
    try:
        data = _get(season, f"scores/{event_code}/{tournament_level}", username, api_key)
    except requests.HTTPError:
        return []
    return data.get("matchScores", data.get("MatchScores", []))


@st.cache_data(ttl=3600, show_spinner=False)
def get_rankings(season, event_code, username, api_key):
    data = _get(season, f"rankings/{event_code}", username, api_key)
    return data.get("rankings", [])


@st.cache_data(ttl=3600, show_spinner=False)
def get_teams(season, event_code, username, api_key):
    data = _get(season, "teams", username, api_key, {"eventCode": event_code})
    return data.get("teams", [])


def _alliances_from_teams(team_list):
    red_teams, blue_teams = [], []
    for t in team_list or []:
        station = (t.get("station") or "").lower()
        if t.get("surrogate"):
            continue
        if station.startswith("red"):
            red_teams.append(t.get("teamNumber"))
        elif station.startswith("blue"):
            blue_teams.append(t.get("teamNumber"))
    return red_teams, blue_teams


def get_event_matches(season, event_code, username, api_key, tournament_level="qual"):
    """Return a normalized list of matches: alliances, scores, played flag, and score breakdowns.

    Uses the schedule endpoint as the source of truth for team assignments (covers
    unplayed matches too), and overlays scores from the matches/scores endpoints
    for matches that have been played.
    """
    schedule = get_schedule(season, event_code, username, api_key, tournament_level)
    matches = get_matches(season, event_code, username, api_key, tournament_level)
    scores = get_scores(season, event_code, username, api_key, tournament_level)

    matches_by_number = {m.get("matchNumber"): m for m in matches}
    scores_by_match = {s.get("matchNumber"): s for s in scores}

    result = []
    for sched in schedule:
        match_number = sched.get("matchNumber")
        red_teams, blue_teams = _alliances_from_teams(sched.get("teams"))

        m = matches_by_number.get(match_number, {})
        if m.get("teams"):
            r, b = _alliances_from_teams(m.get("teams"))
            red_teams, blue_teams = r or red_teams, b or blue_teams

        red_score = m.get("scoreRedFinal")
        blue_score = m.get("scoreBlueFinal")
        played = red_score is not None and red_score >= 0 and blue_score is not None and blue_score >= 0

        score_detail = scores_by_match.get(match_number, {})
        alliance_details = {}
        for a in score_detail.get("alliances", []):
            alliance_details[(a.get("alliance") or "").lower()] = a

        result.append(
            {
                "matchId": f"{tournament_level}-{match_number}",
                "matchNumber": match_number,
                "tournamentLevel": tournament_level,
                "red": red_teams,
                "blue": blue_teams,
                "redScore": red_score,
                "blueScore": blue_score,
                "played": played,
                "redDetail": alliance_details.get("red", {}),
                "blueDetail": alliance_details.get("blue", {}),
                "startTime": sched.get("startTime") or m.get("actualStartTime"),
                "description": sched.get("description") or m.get("description"),
            }
        )
    return result
