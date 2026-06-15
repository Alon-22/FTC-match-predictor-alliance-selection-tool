import copy

import streamlit as st
import pandas as pd
from datetime import datetime, timezone

import alliance
import config
import ftc_api
import ftcscout_api
import opr as opr_mod
import persistence
import rankings

st.set_page_config(page_title="FTC Match Predictor", layout="wide")
st.title("FTC Match Predictor")

API_KEY_URL = "https://ftc-events.firstinspires.org/services/API"


def _tab_guide_markdown():
    """The 'what each tab does' reference, shown on the welcome page and in the
    sidebar Help expander."""
    return f"""
Once an event is loaded you get these tabs:

- **Schedule** — every qualification match with teams, scores, and a team highlighter.
- **Predictions** — predicted winner, score, and confidence for each match (based on OPR), plus per-alliance bonus-RP predictions.
- **Predicted Rankings** — the simulated final standings: real results so far, with the remaining matches projected.
- **RP Frequency** — how often each team earns each bonus ranking point.
- **What-If Rankings** — enter hypothetical scores for unplayed matches and watch the standings change.
- **Alliance Selection** — plan the serpentine alliance draft on top of the predicted rankings. Captains can poach lower captains (with promotion), teams can decline, and you can save multiple "what-if" pick scenarios side by side as a flowchart.
- **Picklist** — build an ordered scouting pick list (with tiers/notes) that can drive the Alliance Selection auto-fill.
- **Team Detail** — per-team OPR/RP breakdown, and toggles to exclude specific matches from the math.
"""


def _setup_steps_markdown():
    return f"""
### Getting started

1. **Get a free FTC Events API key.** Register at [ftc-events.firstinspires.org/services/API]({API_KEY_URL}). FIRST emails you a username and an API key (it's free; anyone can request one).
2. **Enter your credentials** in the sidebar (Username + API Key), then click **Save credentials**. *On a shared/hosted copy of this app, just enter them each visit rather than saving.*
3. **Add a tournament** and type a **season** (the year the season started, e.g. `2025` for 2025–26) and an **event code** (e.g. `USTXMOREL` — find codes on the FTC events page or via the API event list), then click **Load event**.
4. Explore the tabs below. 👇
"""


def default_season():
    """FTC seasons are named for the year they start (e.g. the 2025-26 season
    is '2025') and run roughly September-April. Before September, the most
    recently started season is last year's."""
    now = datetime.now()
    return now.year if now.month >= 9 else now.year - 1


# ---------------------------------------------------------------- credentials
saved_user, saved_key = config.get_credentials()
with st.sidebar:
    st.header("FTC Events API credentials")
    username = st.text_input("Username", value=saved_user)
    api_key = st.text_input("API Key", value=saved_key, type="password")
    if st.button("Save credentials"):
        config.save_credentials(username, api_key)
        st.success("Saved to .env")

    st.divider()
    st.header("Settings")
    max_prev_events = st.slider("Previous events to check per team", 1, 5, 3)
    opr_scale = st.slider("Prediction sensitivity (OPR scale)", 10, 80, 30)
    artifact_threshold = st.radio(
        "Artifact bonus RP threshold",
        rankings.ARTIFACT_RP_THRESHOLDS,
        horizontal=True,
    )

    st.divider()
    with st.expander("❔ Help & getting started"):
        st.markdown(_setup_steps_markdown())
        st.markdown(_tab_guide_markdown())

if not username or not api_key:
    st.header("👋 Welcome to the FTC Match Predictor")
    st.markdown(
        "This tool pulls live data from the FTC Events API and FTCScout to "
        "predict match outcomes, project event rankings, and help you plan "
        "alliance selection. To use it you'll need a free FTC Events API key — "
        "follow the steps below to get going."
    )
    st.markdown(_setup_steps_markdown())
    st.info(
        f"Enter your FTC Events API username and key in the sidebar to begin. "
        f"Don't have a key yet? Request one (free) at {API_KEY_URL}."
    )
    with st.expander("What can I do once it's loaded?", expanded=True):
        st.markdown(_tab_guide_markdown())
    st.stop()


# ---------------------------------------------------------------- session init
if "tournaments" not in st.session_state:
    st.session_state.tournaments = persistence.load_tournaments(default_season())
if "next_id" not in st.session_state:
    st.session_state.next_id = max((t["id"] for t in st.session_state.tournaments), default=0) + 1


def excluded_key(team, event_code, match_id):
    return f"excl::{team}::{event_code}::{match_id}"


def is_excluded(team, event_code, match_id):
    return st.session_state.get(excluded_key(team, event_code, match_id), False)


def excluded_set_for_team(team, matches):
    return {m["matchId"] for m in matches if is_excluded(team, m["eventCode"], m["matchId"])}


def elims_key(event_code):
    return f"incl_elims::{event_code}"


def include_elims(event_code):
    return st.session_state.get(elims_key(event_code), False)


def team_excluded_events(team):
    """Find any previous-event exclusion flags a user has set for this team
    (via the Team Detail tab). Returns {eventCode: set(matchId)}."""
    prefix = f"excl::{team}::"
    result = {}
    for key, value in st.session_state.items():
        if not value or not key.startswith(prefix):
            continue
        parts = key.split("::")
        if len(parts) != 4:
            continue
        _, _, event_code, match_id = parts
        result.setdefault(event_code, set()).add(match_id)
    return result


def team_matches(matches, team, event_code):
    out = []
    for m in matches:
        if team in m["red"] or team in m["blue"]:
            tagged = dict(m)
            tagged["eventCode"] = event_code
            out.append(tagged)
    return out


# ---------------------------------------------------------------- helpers
def _parse_date(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:10])
    except ValueError:
        return None


def gather_team_data(season, event_code, event_info, current_matches, teams, max_prev, artifact_threshold):
    """For each team at the event, pull OPR + RP-rate stats for their previous
    events this season from FTCScout. Returns:
        team_events: {team: [event dicts]}  (previous events only, FTCScout stats,
            possibly recomputed locally if the user excluded matches)
        team_current_matches: {team: matches list at this event}
    """
    team_numbers = [t["teamNumber"] for t in teams]
    today = datetime.now()
    event_start = _parse_date(event_info.get("dateStart")) if event_info else None

    team_events = {}
    team_current_matches = {}
    for team in team_numbers:
        team_current_matches[team] = team_matches(current_matches, team, event_code)

        fts_events = ftcscout_api.get_team_events(season, team)

        prev = []
        for ev in fts_events:
            if ev["eventCode"] == event_code or ev["opr"] is None:
                continue
            ended = _parse_date(ev["end"]) or _parse_date(ev["start"])
            if ended is None or ended >= today:
                continue
            if event_start and ended > event_start:
                continue
            prev.append(ev)

        prev.sort(key=lambda ev: ev["end"] or ev["start"], reverse=True)
        prev = prev[:max_prev]

        excluded_by_event = team_excluded_events(team)
        final_events = []
        for ev in prev:
            code = ev["eventCode"]
            excluded = excluded_by_event.get(code, set())
            elims_on = include_elims(code)
            if excluded or elims_on:
                try:
                    matches = ftc_api.get_event_matches(season, code, username, api_key, "qual")
                    if elims_on:
                        matches = matches + ftc_api.get_event_matches(season, code, username, api_key, "playoff")
                except Exception:
                    matches = []
                team_ms = team_matches(matches, team, code)
                qual_ms = [m for m in team_ms if m["tournamentLevel"] == "qual"]
                ex_set = {m["matchId"] for m in team_ms if m["matchId"] in excluded}
                opr_local = opr_mod.compute_event_opr(matches, excluded_match_ids=ex_set)
                rp_local = rankings.rp_frequency(
                    team, [m for m in qual_ms if m["matchId"] not in ex_set], artifact_threshold
                )
                played = [m for m in qual_ms if m["played"] and m["matchId"] not in ex_set]
                ev = dict(ev)
                ev["opr"] = opr_local.get(team)
                ev["rpRates"] = {label: rp_local[label]["rate"] for label in rankings.RP_LABELS}
                ev["matchesPlayed"] = len(played)
            final_events.append(ev)

        team_events[team] = final_events

    return team_events, team_current_matches


def predicted_winner(red_total, blue_total, scale):
    diff = red_total - blue_total
    prob_red = 1 / (1 + 10 ** (-diff / scale))
    if red_total >= blue_total:
        return "Red", prob_red
    return "Blue", 1 - prob_red


# ---------------------------------------------------------------- tournament tab
def render_tournament(tinfo):
    tid = tinfo["id"]

    c1, c2, c3 = st.columns([1, 2, 1])
    with c1:
        tinfo["season"] = st.number_input("Season", value=tinfo["season"], step=1, key=f"season_{tid}")
    with c2:
        tinfo["event_code"] = st.text_input("Event code", value=tinfo["event_code"], key=f"code_{tid}")
    with c3:
        st.write("")
        st.write("")
        load = st.button("Load event", key=f"load_{tid}")

    if load:
        if not tinfo["event_code"]:
            st.warning("Enter an event code.")
            return
        tinfo["loaded"] = True

    if not tinfo["loaded"] or not tinfo["event_code"]:
        st.caption(
            "Enter a season and event code (e.g. USTXMOREL) and click Load event. "
            "You can find event codes on the FTC events page or via the FTC Events API event list."
        )
        return

    season = tinfo["season"]
    event_code = tinfo["event_code"]

    try:
        event_info = ftc_api.get_event_info(season, event_code, username, api_key)
        current_matches = ftc_api.get_event_matches(season, event_code, username, api_key, "qual")
        teams = ftc_api.get_teams(season, event_code, username, api_key)
    except Exception as e:
        st.error(f"Failed to load event data: {e}")
        return

    try:
        official_rankings = ftc_api.get_rankings(season, event_code, username, api_key)
    except Exception:
        official_rankings = []

    if event_info:
        st.subheader(event_info.get("name", event_code))
    if not teams:
        st.warning("No teams found for this event code/season.")
        return

    with st.spinner("Pulling previous-event OPR and RP stats from FTCScout..."):
        team_events, team_current_matches = gather_team_data(
            season, event_code, event_info, current_matches, teams, max_prev_events, artifact_threshold
        )

    # --- per-team OPR (best previous event + current event) ---
    current_event_excluded = set()
    for team in team_events:
        current_event_excluded |= excluded_set_for_team(team, team_current_matches[team])

    current_event_matches_for_opr = current_matches
    if include_elims(event_code):
        try:
            current_event_matches_for_opr = current_matches + ftc_api.get_event_matches(
                season, event_code, username, api_key, "playoff"
            )
        except Exception:
            pass
    current_event_opr = opr_mod.compute_event_opr(current_event_matches_for_opr, excluded_match_ids=current_event_excluded)

    best_opr = {}
    opr_breakdown = {}
    for team, events in team_events.items():
        breakdown = {ev["eventCode"]: ev["opr"] for ev in events if ev["opr"] is not None}
        opr_breakdown[team] = breakdown
        best_opr[team] = max(breakdown.values()) if breakdown else None

    # --- RP frequency per team (FTCScout previous events + current event) ---
    rp_freq = {}
    for team in team_events:
        current_played = [
            m for m in team_current_matches[team]
            if m["played"] and not is_excluded(team, m["eventCode"], m["matchId"])
        ]
        current_rp = rankings.rp_frequency(team, current_played, artifact_threshold)

        pairs_by_label = {label: [] for label in rankings.RP_LABELS}
        for ev in team_events[team]:
            for label in rankings.RP_LABELS:
                pairs_by_label[label].append((ev["rpRates"].get(label), ev["matchesPlayed"]))
        for label in rankings.RP_LABELS:
            pairs_by_label[label].append((current_rp[label]["rate"], current_rp[label]["n"]))

        rp_freq[team] = {label: rankings.merge_rates(pairs) for label, pairs in pairs_by_label.items()}

    predicted_table = compute_predicted_standings(
        current_matches, best_opr, current_event_opr, rp_freq, artifact_threshold, official_rankings
    )

    (tab_sched, tab_predict, tab_rankings, tab_rp, tab_whatif,
     tab_alliance, tab_picklist, tab_team) = st.tabs(
        ["Schedule", "Predictions", "Predicted Rankings", "RP Frequency",
         "What-If Rankings", "Alliance Selection", "Picklist", "Team Detail"]
    )

    with tab_sched:
        render_schedule(tid, current_matches)

    with tab_predict:
        render_predictions(tid, current_matches, best_opr, current_event_opr, rp_freq, opr_scale)

    with tab_rankings:
        render_predicted_rankings(tid, predicted_table)

    with tab_alliance:
        render_alliance_selection(tid, predicted_table)

    with tab_picklist:
        render_picklist(tid, predicted_table, best_opr, current_event_opr)

    with tab_rp:
        render_rp_frequency(rp_freq)

    with tab_whatif:
        render_whatif(tid, current_matches, rp_freq, artifact_threshold)

    with tab_team:
        render_team_detail(tid, season, teams, event_code, team_current_matches, team_events, best_opr, opr_breakdown, current_event_opr, rp_freq)


def _teams_in_matches(matches):
    teams = set()
    for m in matches:
        teams.update(m["red"])
        teams.update(m["blue"])
    return sorted(teams)


def _highlight_selectbox(tid, matches, key_suffix):
    """A 'click a team to highlight all its matches' control. Returns the
    selected team number, or None."""
    options = [None] + _teams_in_matches(matches)
    return st.selectbox(
        "Highlight a team (shows every match they appear in)",
        options,
        format_func=lambda t: "— none —" if t is None else str(t),
        key=f"highlight_{key_suffix}_{tid}",
    )


HIGHLIGHT_CSS = "background-color: rgba(255, 213, 79, 0.55); font-weight: 700;"


def _team_highlight_styles(df, highlight_team, alliance_cols=("Red", "Blue")):
    """Return a same-shaped DataFrame of CSS, highlighting any alliance cell
    that contains `highlight_team`."""
    styles = pd.DataFrame("", index=df.index, columns=df.columns)
    if highlight_team is None:
        return styles
    target = str(highlight_team)
    for col in alliance_cols:
        if col not in df.columns:
            continue
        for i in df.index:
            cell_teams = [t.strip() for t in str(df.loc[i, col]).split(",")]
            if target in cell_teams:
                styles.loc[i, col] = HIGHLIGHT_CSS
    return styles


def _winner_color(prob):
    """Gradient for the predicted-winner cell: yellow when the call is close
    (prob ~0.5) → green when it's lopsided (prob ~1.0)."""
    t = max(0.0, min(1.0, (prob - 0.5) / 0.5))
    r = int(round(255 + (76 - 255) * t))
    g = int(round(214 + (175 - 214) * t))
    b = int(round(79 + (80 - 79) * t))
    return f"rgb({r}, {g}, {b})"


def render_schedule(tid, matches):
    highlight = _highlight_selectbox(tid, matches, "sched")
    rows = []
    for m in matches:
        rows.append(
            {
                "Match": m["matchNumber"],
                "Red": ", ".join(str(t) for t in m["red"]),
                "Blue": ", ".join(str(t) for t in m["blue"]),
                "Red Score": m["redScore"] if m["played"] else "-",
                "Blue Score": m["blueScore"] if m["played"] else "-",
                "Played": "Yes" if m["played"] else "No",
            }
        )
    df = pd.DataFrame(rows)
    styler = df.style.apply(lambda d: _team_highlight_styles(d, highlight), axis=None)
    st.dataframe(styler, use_container_width=True, hide_index=True)


def _team_rating(team, best_opr, current_event_opr):
    """Best-known OPR for a team: the higher of their best previous-event OPR
    (from FTCScout) and their OPR so far at the current, possibly in-progress,
    event. This way predictions update as an in-progress event's qual matches
    are played, instead of only ever looking at past events.
    """
    candidates = []
    prev = best_opr.get(team)
    if prev is not None:
        candidates.append(prev)
    current = current_event_opr.get(team)
    if current is not None:
        candidates.append(current)
    return max(candidates) if candidates else 0


def _rp_prediction_cell(team_numbers, rp_freq, label):
    rate = rankings.alliance_rp_rate(team_numbers, rp_freq, label)
    if rate is None:
        return "n/a"
    return f"{'Yes' if rate >= 0.5 else 'No'} ({rate * 100:.0f}%)"


def render_predictions(tid, matches, best_opr, current_event_opr, rp_freq, scale):
    highlight = _highlight_selectbox(tid, matches, "predict")
    rows = []
    probs = []
    for m in matches:
        red_total = sum(_team_rating(t, best_opr, current_event_opr) for t in m["red"])
        blue_total = sum(_team_rating(t, best_opr, current_event_opr) for t in m["blue"])
        winner, prob = predicted_winner(red_total, blue_total, scale)
        probs.append(prob)
        row = {
            "Match": m["matchNumber"],
            "Red": ", ".join(str(t) for t in m["red"]),
            "Blue": ", ".join(str(t) for t in m["blue"]),
            "Red OPR sum": round(red_total, 1),
            "Blue OPR sum": round(blue_total, 1),
            "Predicted Score": f"{round(red_total)} - {round(blue_total)}",
            "Predicted Winner": winner,
            "Confidence": f"{prob * 100:.0f}%",
            "Actual Result": (
                "Red" if m["played"] and m["redScore"] > m["blueScore"]
                else "Blue" if m["played"] and m["blueScore"] > m["redScore"]
                else "Tie" if m["played"]
                else "-"
            ),
        }
        for label in rankings.RP_LABELS:
            row[f"Red {label}"] = _rp_prediction_cell(m["red"], rp_freq, label)
            row[f"Blue {label}"] = _rp_prediction_cell(m["blue"], rp_freq, label)
        rows.append(row)

    df = pd.DataFrame(rows)

    def _style(d):
        styles = _team_highlight_styles(d, highlight)
        for pos, idx in enumerate(d.index):
            styles.loc[idx, "Predicted Winner"] = (
                f"background-color: {_winner_color(probs[pos])}; color: #111;"
            )
        return styles

    styler = df.style.apply(_style, axis=None)
    st.dataframe(styler, use_container_width=True, hide_index=True)
    st.caption(
        "OPR sum uses each team's highest OPR from a previous event this season "
        "(falling back to their OPR at this event if no previous data is available). "
        "Confidence is a rough logistic estimate based on the OPR difference — the "
        "Predicted Winner cell is greener when the OPR gap is large and more yellow "
        "when the match is close. Each bonus RP column shows whether that alliance "
        "is predicted to earn it (>=50% historical rate, using the max rate among "
        "alliance partners) along with the estimated rate."
    )


SORT_OPTIONS = {
    "Predicted rank": [("rank", True)],
    "Avg RP": [("avgRP", False), ("avgPoints", False)],
    "Avg points": [("avgPoints", False), ("avgRP", False)],
    "Team number": [("team", True)],
    "Wins": [("wins", False)],
}


def _sorted_table(table, sort_by):
    keys = SORT_OPTIONS[sort_by]

    def sort_key(row):
        return tuple(row[k] if asc else -row[k] for k, asc in keys)

    return sorted(table, key=sort_key)


def compute_predicted_standings(matches, best_opr, current_event_opr, rp_freq, artifact_threshold, official_rankings):
    """Build the simulated standings table (one row per team, with a predicted
    `rank`), starting from official results so far and projecting the remaining
    unplayed matches. Shared by the Predicted Rankings and Alliance Selection
    tabs so both use the same predicted order."""
    standings = rankings.Standings()
    seeded = rankings.seed_standings_from_rankings(standings, official_rankings)

    # Fall back to a local recomputation for any team not covered by the
    # official rankings (e.g. rankings not published yet for this event).
    local = rankings.build_standings_from_played(matches, artifact_threshold)
    for team, totals in local.teams.items():
        if team not in seeded:
            standings.teams[team] = totals

    for m in matches:
        if m["played"]:
            continue
        red_score = sum(_team_rating(t, best_opr, current_event_opr) for t in m["red"])
        blue_score = sum(_team_rating(t, best_opr, current_event_opr) for t in m["blue"])
        red_bonus = rankings.estimated_bonus_rp(m["red"], rp_freq, artifact_threshold)
        blue_bonus = rankings.estimated_bonus_rp(m["blue"], rp_freq, artifact_threshold)
        standings.add_projected_match(m["red"], m["blue"], red_score, blue_score, red_bonus, blue_bonus)

    return standings.table()


def render_predicted_rankings(tid, predicted_table):
    table = predicted_table
    sort_by = st.selectbox("Sort by", list(SORT_OPTIONS.keys()), key=f"predrank_sort_{tid}")
    table = _sorted_table(table, sort_by)

    st.dataframe(table, use_container_width=True, hide_index=True)
    st.caption(
        "Starts from each team's actual current RP/record from this event's "
        "official rankings (real results so far, including bonus RPs as "
        "scored), then projects the remaining unplayed matches: each alliance "
        "scores the sum of its teams' OPR, and whichever alliance has the "
        "higher predicted score gets the full 3 win RP (the other gets 0). On "
        "top of that, each alliance gets its expected bonus RP (0-3) based on "
        "each team's historical rate of earning each bonus RP — so a match can "
        "be worth up to 6 RP. This is separate from the What-If tab, which lets "
        "you enter your own hypothetical results."
    )


def render_rp_frequency(rp_freq):
    rows = []
    for team, freqs in sorted(rp_freq.items()):
        row = {"Team": team}
        for label, info in freqs.items():
            if info["rate"] is None:
                row[label] = "n/a"
            else:
                row[label] = f"{info['rate'] * 100:.0f}% ({info['n']} matches)"
        rows.append(row)
    st.dataframe(rows, use_container_width=True, hide_index=True)
    st.caption(
        "Shows how often each team has earned each bonus ranking point across "
        "their played matches (this event + previous events, via FTCScout, minus "
        "any excluded matches). If a column shows 'n/a', no data was available "
        "for that team/RP."
    )


def render_whatif(tid, matches, rp_freq, artifact_threshold):
    st.caption(
        "Played matches are included automatically. For unplayed matches, enter "
        "hypothetical scores to include them in the simulated standings. Toggle "
        "'Override estimated RP' to manually set the bonus RP for that match "
        "instead of using each team's historical rate."
    )

    standings = rankings.build_standings_from_played(matches, artifact_threshold)

    unplayed = [m for m in matches if not m["played"]]
    for m in unplayed:
        st.markdown(f"**Match {m['matchNumber']}** — Red: {m['red']}  vs  Blue: {m['blue']}")
        c1, c2, c3, c4, c5 = st.columns([1, 1, 1, 1, 2])
        with c1:
            include = st.checkbox("Simulate", key=f"whatif_inc_{tid}_{m['matchId']}")
        with c2:
            red_score = st.number_input("Red score", min_value=0, value=0, key=f"whatif_red_{tid}_{m['matchId']}")
        with c3:
            blue_score = st.number_input("Blue score", min_value=0, value=0, key=f"whatif_blue_{tid}_{m['matchId']}")
        with c4:
            override = st.checkbox("Override estimated RP", key=f"whatif_override_{tid}_{m['matchId']}")
        with c5:
            if override:
                rc1, rc2 = st.columns(2)
                with rc1:
                    red_rp = st.number_input("Red bonus RP", min_value=0, max_value=3, value=0, key=f"whatif_redrp_{tid}_{m['matchId']}")
                with rc2:
                    blue_rp = st.number_input("Blue bonus RP", min_value=0, max_value=3, value=0, key=f"whatif_bluerp_{tid}_{m['matchId']}")
                st.markdown(":orange[**Manual RP override active**]")
            else:
                red_rp = rankings.estimated_bonus_rp(m["red"], rp_freq, artifact_threshold)
                blue_rp = rankings.estimated_bonus_rp(m["blue"], rp_freq, artifact_threshold)
                st.caption(f"Estimated bonus RP — Red: {red_rp:.2f}, Blue: {blue_rp:.2f} (from historical rates)")

        if include:
            standings.add_match(m["red"], m["blue"], red_score, blue_score, red_rp, blue_rp)

    st.divider()
    st.subheader("Simulated standings")
    table = standings.table()
    st.dataframe(table, use_container_width=True, hide_index=True)


# ---------------------------------------------------------------- picklist tab
PICKLIST_TIERS = ["A — top pick", "B — solid", "C — backup", "Avoid"]


def get_picklist_order(tid):
    """The user's picklist as an ordered list of team numbers (most wanted
    first). Drives the 'My picklist' auto-fill in the Alliance Selection tab.
    Returns [] if no picklist has been built."""
    records = st.session_state.get(f"picklist_data_{tid}", [])
    order = []
    for rec in records:
        if (rec.get("Tier") or "") == "Avoid":
            continue
        try:
            team = int(rec.get("Team"))
        except (TypeError, ValueError):
            continue
        if team not in order:
            order.append(team)
    return order


def render_picklist(tid, predicted_table, best_opr, current_event_opr):
    st.caption(
        "Build an ordered scouting pick list. Row order is your pick preference "
        "(top = most wanted). The Alliance Selection tab can auto-fill picks in "
        "this order via its 'My picklist' source. Teams marked 'Avoid' are "
        "skipped by that auto-fill."
    )
    data_key = f"picklist_data_{tid}"

    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button("Seed from predicted rankings", key=f"pick_seed_rank_{tid}"):
            st.session_state[data_key] = [
                {"Team": r["team"], "Tier": PICKLIST_TIERS[1], "Notes": ""}
                for r in _sorted_table(list(predicted_table), "Predicted rank")
            ]
    with c2:
        if st.button("Seed from OPR", key=f"pick_seed_opr_{tid}"):
            ranked = sorted(
                {r["team"] for r in predicted_table},
                key=lambda t: -_team_rating(t, best_opr, current_event_opr),
            )
            st.session_state[data_key] = [
                {"Team": t, "Tier": PICKLIST_TIERS[1], "Notes": ""} for t in ranked
            ]
    with c3:
        if st.button("Clear picklist", key=f"pick_clear_{tid}"):
            st.session_state[data_key] = []

    records = st.session_state.get(data_key, [])
    df = pd.DataFrame(records, columns=["Team", "Tier", "Notes"])

    edited = st.data_editor(
        df,
        key=f"pick_editor_{tid}",
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        column_config={
            "Team": st.column_config.NumberColumn("Team", step=1, format="%d"),
            "Tier": st.column_config.SelectboxColumn("Tier", options=PICKLIST_TIERS),
            "Notes": st.column_config.TextColumn("Notes", width="large"),
        },
    )
    st.session_state[data_key] = edited.to_dict("records")

    order = get_picklist_order(tid)
    if order:
        st.success("Pick order: " + " → ".join(str(t) for t in order))
    st.caption(
        "Add rows with the + at the bottom. To reorder, edit the Team values "
        "(row order = pick order). Seed buttons overwrite the current list."
    )


# ---------------------------------------------------------------- alliance selection tab
def render_alliance_selection(tid, predicted_table):
    ranked = _sorted_table(list(predicted_table), "Predicted rank")
    ranked_teams = [r["team"] for r in ranked]
    captain_ranks = {r["team"]: r["rank"] for r in ranked}

    if len(ranked_teams) < 4:
        st.info("Not enough teams/standings data yet to plan alliance selection.")
        return

    c1, c2, c3 = st.columns(3)
    with c1:
        max_alliances = max(2, min(8, len(ranked_teams) // 2))
        num_alliances = st.number_input(
            "Number of alliances", 2, max_alliances, min(4, max_alliances),
            key=f"alli_n_{tid}",
        )
    with c2:
        num_rounds = st.number_input("Picks per alliance", 1, 3, 1, key=f"alli_rounds_{tid}")
    with c3:
        pick_source = st.selectbox(
            "Auto-fill picks from", ["Predicted rank", "My picklist"], key=f"alli_src_{tid}"
        )
    pref_order = get_picklist_order(tid) if pick_source == "My picklist" else None
    if pick_source == "My picklist" and not pref_order:
        st.warning("No picklist built yet — falling back to predicted rank. Build one in the Picklist tab.")

    # --- scenarios: separate draft branches based on different picks ---
    scen_key = f"alli_scenarios_{tid}"
    if scen_key not in st.session_state:
        st.session_state[scen_key] = {"Scenario 1": {}}
    scenarios = st.session_state[scen_key]

    sc1, sc2, sc3, sc4 = st.columns([3, 1, 1, 1])
    with sc1:
        active = st.selectbox("Scenario", list(scenarios.keys()), key=f"alli_active_{tid}")
    with sc2:
        if st.button("New", key=f"alli_new_{tid}", use_container_width=True):
            scenarios[f"Scenario {len(scenarios) + 1}"] = {}
            st.rerun()
    with sc3:
        if st.button("Duplicate", key=f"alli_dup_{tid}", use_container_width=True):
            scenarios[f"{active} copy"] = copy.deepcopy(scenarios.get(active, {}))
            st.rerun()
    with sc4:
        if st.button("Delete", key=f"alli_del_{tid}", disabled=len(scenarios) <= 1, use_container_width=True):
            scenarios.pop(active, None)
            st.rerun()

    decisions = scenarios.setdefault(active, {})
    slots = alliance.serpentine_slots(num_alliances, num_rounds)

    # Step through the draft in order, rendering a control per pick. Each slot
    # records who declined (locked out everywhere, but still captain-eligible)
    # and who was finally selected. Captains are recomputed every step from the
    # remaining teams, so picking a lower captain promotes the next team up.
    members = set()
    committed = set()
    declined = set()
    member_lists = [[] for _ in range(num_alliances)]

    st.markdown("**Draft order** — change a pick, or mark teams that declined, to branch this scenario:")
    for seq, (rnd, ai) in enumerate(slots, start=1):
        caps = alliance.current_captains(ranked_teams, num_alliances, members)
        if ai >= len(caps):
            continue
        captain = caps[ai]
        skey = alliance.slot_key(rnd, ai)
        decision = decisions.setdefault(skey, {})

        base = alliance.pickable_pool(ranked_teams, members, declined, committed, captain)

        dec_key = f"alli_decl_{tid}_{active}_{skey}"
        valid_declined = [t for t in decision.get("declined", []) if t in base]
        if st.session_state.get(dec_key) is None:
            st.session_state[dec_key] = valid_declined
        else:
            st.session_state[dec_key] = [t for t in st.session_state[dec_key] if t in base]

        cap_rank = captain_ranks.get(captain)
        cap_label = f"Alliance {ai + 1} captain {captain}" + (f" (#{cap_rank} seed)" if cap_rank else "")

        if not base:
            st.caption(f"#{seq} · {cap_label}: no teams left to pick.")
            decision["declined"] = []
            committed.add(captain)
            continue

        declined_here = st.multiselect(
            f"#{seq} · {cap_label} — teams that declined (locked out, stay captain-eligible)",
            base,
            key=dec_key,
        )
        decision["declined"] = declined_here
        declined.update(declined_here)

        pool = [t for t in base if t not in declined_here]
        committed.add(captain)
        if not pool:
            st.caption(f"   ↳ everyone available declined — Alliance {ai + 1} gets no Pick {rnd + 1}.")
            continue

        auto = alliance.auto_pick(pool, caps, pref_order)
        wkey = f"alli_pick_{tid}_{active}_{skey}"
        if st.session_state.get(wkey) not in pool:
            desired = decision.get("pick")
            st.session_state[wkey] = desired if desired in pool else auto

        chosen = st.selectbox(
            f"   ↳ Pick {rnd + 1}  (auto-pick: {auto})",
            pool,
            key=wkey,
            format_func=lambda t: f"{t} (captain of A{caps.index(t) + 1})" if t in caps else str(t),
        )
        decision["pick"] = None if chosen == auto else chosen
        members.add(chosen)
        member_lists[ai].append(chosen)

    final_caps = alliance.current_captains(ranked_teams, num_alliances, members)
    alliances_list = []
    for ai in range(num_alliances):
        cap = final_caps[ai] if ai < len(final_caps) else None
        roster = ([cap] if cap is not None else []) + member_lists[ai]
        alliances_list.append(roster)

    st.divider()
    dot = alliance.build_dot(alliances_list, captain_ranks, num_rounds)
    st.graphviz_chart(dot, use_container_width=True)

    roster_rows = []
    for i, roster in enumerate(alliances_list):
        row = {"Alliance": i + 1, "Captain": roster[0] if roster else "—"}
        for p in range(num_rounds):
            row[f"Pick {p + 1}"] = roster[p + 1] if p + 1 < len(roster) else "—"
        roster_rows.append(row)
    st.dataframe(roster_rows, use_container_width=True, hide_index=True)

    selected = set(members) | {r[0] for r in alliances_list if r}
    unpicked = [t for t in ranked_teams if t not in selected]
    if declined:
        st.caption("Declined (not pickable): " + ", ".join(str(t) for t in sorted(declined)))
    if unpicked:
        st.caption("Not selected: " + ", ".join(str(t) for t in unpicked))

    with st.expander("Compare all scenarios"):
        for name, dec in scenarios.items():
            al2, _ = alliance.run_draft(ranked_teams, num_alliances, slots, dec, pref_order)
            summary = "   ".join(
                f"**A{i + 1}:** " + " + ".join(str(t) for t in roster)
                for i, roster in enumerate(al2)
            )
            st.markdown(f"- {name} — {summary}")

    st.caption(
        "Captains are the top available teams in the predicted ranking, picking "
        "in serpentine order (1→N, then N→1, ...). The auto-pick is the best "
        "available team by your chosen source. Captains can invite lower "
        "captains who haven't picked yet — if you select one, they're promoted "
        "out of their slot and the next team moves up. Mark a team in the "
        "'declined' box to lock it out of being picked anywhere (it can still be "
        "a captain). Use New/Duplicate to keep separate pick lists side by side "
        "in 'Compare all scenarios'."
    )


def render_team_detail(tid, season, teams, event_code, team_current_matches, team_events, best_opr, opr_breakdown, current_event_opr, rp_freq):
    team_numbers = sorted(t["teamNumber"] for t in teams)
    selected = st.selectbox("Select a team", team_numbers, key=f"team_select_{tid}")

    st.markdown(f"### Team {selected}")
    c1, c2 = st.columns(2)
    with c1:
        st.metric("Best previous-event OPR", f"{best_opr.get(selected):.1f}" if best_opr.get(selected) is not None else "n/a")
    with c2:
        st.metric("Current event OPR", f"{current_event_opr.get(selected, 0):.1f}")

    if opr_breakdown.get(selected):
        st.write("OPR by previous event (from FTCScout):")
        st.dataframe(
            [{"Event": code, "OPR": round(v, 1)} for code, v in opr_breakdown[selected].items()],
            use_container_width=True,
            hide_index=True,
        )

    st.write("Bonus RP frequency (from FTCScout + this event):")
    freq_rows = []
    for label, info in rp_freq.get(selected, {}).items():
        freq_rows.append(
            {
                "RP": label,
                "Rate": f"{info['rate'] * 100:.0f}%" if info["rate"] is not None else "n/a",
                "Matches with data": info["n"],
            }
        )
    st.dataframe(freq_rows, use_container_width=True, hide_index=True)

    st.divider()
    st.write(
        "Toggle matches off to exclude them from this team's OPR and RP frequency "
        "calculations. For previous events, this overrides FTCScout's numbers with "
        "a local recomputation excluding the selected matches."
    )
    st.caption(
        "'Include elimination matches in OPR' adds that event's playoff matches "
        "into the OPR regression for everyone (OPR is alliance-wide, so this "
        "isn't per-team) — it recomputes that event's OPR from quals + playoffs "
        "combined. Bonus-RP rates and match-played counts still come from quals "
        "only, since RP rules apply to qualification matches."
    )

    st.markdown(f"**This event ({event_code})**")
    st.checkbox(
        "Include elimination matches in OPR for this event",
        key=elims_key(event_code),
    )
    for m in team_current_matches.get(selected, []):
        if not m["played"]:
            continue
        label = f"Match {m['matchNumber']}: Red {m['red']} ({m['redScore']}) vs Blue {m['blue']} ({m['blueScore']})"
        st.checkbox(f"Exclude — {label}", key=excluded_key(selected, event_code, m["matchId"]))

    prev_event_matches = {}
    for ev in team_events.get(selected, []):
        code = ev["eventCode"]
        st.markdown(f"**Previous event: {code}** ({ev.get('name', '')})")
        st.checkbox(
            f"Include elimination matches in OPR for {code}",
            key=elims_key(code),
        )
        try:
            matches = ftc_api.get_event_matches(season, code, username, api_key, "qual")
        except Exception:
            matches = []
        team_ms = team_matches(matches, selected, code)
        prev_event_matches[code] = team_ms
        for m in team_ms:
            if not m["played"]:
                continue
            label = f"Match {m['matchNumber']}: Red {m['red']} ({m['redScore']}) vs Blue {m['blue']} ({m['blueScore']})"
            st.checkbox(f"Exclude — {label}", key=excluded_key(selected, code, m["matchId"]))

    with st.expander("Raw score details (for adjusting RP field names)"):
        all_matches = team_current_matches.get(selected, []) + [m for ms in prev_event_matches.values() for m in ms]
        for m in all_matches:
            if m["played"]:
                st.write(f"Match {m['matchNumber']} ({m['tournamentLevel']}, {m['eventCode']}): redDetail={m['redDetail']} blueDetail={m['blueDetail']}")


# ---------------------------------------------------------------- main
header_col, add_col = st.columns([6, 1])
with add_col:
    if st.button("+ Add tournament tab"):
        tid = st.session_state.next_id
        st.session_state.tournaments.append(
            {"id": tid, "label": f"Tournament {tid}", "season": default_season(), "event_code": "", "loaded": False}
        )
        st.session_state.next_id += 1

tab_objs = st.tabs([t["label"] for t in st.session_state.tournaments])
for tab, tinfo in zip(tab_objs, st.session_state.tournaments):
    with tab:
        render_tournament(tinfo)

persistence.save_tournaments(st.session_state.tournaments)
