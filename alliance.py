"""Alliance selection planner.

Models an FTC-style serpentine alliance draft on top of a predicted ranking
order, so you can explore "what happens if alliance N picks team X" before
selection actually happens at an event.

Modeled rules:
  * Captains are the top `num_alliances` teams that are still available (not
    already picked onto another alliance). This is dynamic: if a captain
    accepts an invitation from a higher alliance, they leave their slot and the
    next-best available team is promoted into it.
  * Captains can pick other (lower) captains — any available team can be
    invited, including a team currently captaining a lower alliance, as long as
    that captain hasn't already made a pick of their own (once a captain has
    selected, they're committed and can no longer be poached).
  * A team that declines an invitation can never be picked again, but it stays
    eligible to be a captain (so a captain who declines simply keeps its slot).
  * Picks proceed in serpentine order: round 1 runs alliance 1..N, round 2 runs
    N..1, and so on. With 1 pick round you get 2-team alliances; with 2 you get
    3-team alliances (captain + 2 picks).

These are planning helpers only — they don't enforce every edge case of the
official selection rules.
"""


def current_captains(ranked_teams, num_alliances, members):
    """The current alliance captains: the top `num_alliances` teams that have
    not been picked onto an alliance as a member. `members` is the set of teams
    already selected (captains are never in it). Recomputing this as members
    grows is what produces captain promotion when a captain gets picked.
    """
    caps = []
    for t in ranked_teams:
        if t in members:
            continue
        caps.append(t)
        if len(caps) == num_alliances:
            break
    return caps


def pickable_pool(ranked_teams, members, declined, committed, acting_captain):
    """Teams the `acting_captain` may invite, in predicted-rank order: anyone
    not already a member, not locked out by declining, not a captain who has
    already committed by making their own pick, and not the captain themselves.
    Lower captains who haven't picked yet remain pickable.
    """
    return [
        t for t in ranked_teams
        if t not in members
        and t not in declined
        and t not in committed
        and t != acting_captain
    ]


def serpentine_slots(num_alliances, num_pick_rounds):
    """Return the draft order as a list of (round_index, alliance_index) tuples.

    Round 0 runs alliances forward (0..N-1), round 1 runs them in reverse, etc.
    The order of this list is the order picks are actually made.
    """
    slots = []
    for r in range(num_pick_rounds):
        order = range(num_alliances)
        if r % 2 == 1:
            order = reversed(range(num_alliances))
        for a in order:
            slots.append((r, a))
    return slots


def best_available(available_ranked, pref_order):
    """Pick the most-preferred team from `available_ranked`.

    `available_ranked` is the list of still-available teams in predicted-rank
    order (best first). `pref_order` is an optional picklist (list of team
    numbers, most-wanted first): teams on it are preferred in picklist order,
    and any team not on it falls back to predicted rank. Returns None if no
    teams are available.
    """
    if not available_ranked:
        return None
    if not pref_order:
        return available_ranked[0]
    pref_index = {t: i for i, t in enumerate(pref_order)}
    rank_index = {t: i for i, t in enumerate(available_ranked)}
    return min(
        available_ranked,
        key=lambda t: (pref_index.get(t, len(pref_order)), rank_index[t]),
    )


def auto_pick(pool, caps, pref_order=None):
    """The default selection for a slot: the best available team that is *not*
    currently a captain — captains are presumed to decline and stay captains
    unless the user explicitly poaches one. Falls back to the best captain only
    if every remaining team is a captain.
    """
    non_captains = [t for t in pool if t not in caps]
    return best_available(non_captains or pool, pref_order)


def slot_key(round_index, alliance_index):
    """Stable identifier for a pick slot, used for widget keys / overrides."""
    return f"r{round_index}a{alliance_index}"


def run_draft(ranked_teams, num_alliances, slots, decisions, pref_order=None):
    """Run the full serpentine draft non-interactively and return
    (alliances, declined).

    `decisions` maps a slot_key to {"declined": [teams], "pick": team_or_None}.
    Declined teams are locked out of being picked anywhere (but stay
    captain-eligible); a None pick means "use the best available team". This is
    the same stepping the interactive UI performs, used here for the
    scenario-comparison view. `alliances[i]` is [captain, pick1, ...].
    """
    members = set()
    committed = set()
    declined = set()
    member_lists = [[] for _ in range(num_alliances)]

    for rnd, ai in slots:
        caps = current_captains(ranked_teams, num_alliances, members)
        if ai >= len(caps):
            continue
        captain = caps[ai]
        decision = decisions.get(slot_key(rnd, ai), {})

        base = pickable_pool(ranked_teams, members, declined, committed, captain)
        declined_here = [t for t in decision.get("declined", []) if t in base]
        declined.update(declined_here)

        pool = [t for t in base if t not in declined_here]
        committed.add(captain)
        if not pool:
            continue
        auto = auto_pick(pool, caps, pref_order)
        pick = decision.get("pick")
        if pick not in pool:
            pick = auto
        members.add(pick)
        member_lists[ai].append(pick)

    final_caps = current_captains(ranked_teams, num_alliances, members)
    alliances = []
    for ai in range(num_alliances):
        captain = final_caps[ai] if ai < len(final_caps) else None
        roster = ([captain] if captain is not None else []) + member_lists[ai]
        alliances.append(roster)
    return alliances, declined


def _escape(label):
    return str(label).replace('"', '\\"')


def build_dot(alliances, captain_ranks, num_pick_rounds):
    """Build a Graphviz DOT flowchart of the formed alliances.

    `alliances` is a list (one per alliance) of team lists, each starting with
    the captain: [captain, pick1, pick2, ...]. `captain_ranks` maps a team
    number to its predicted rank (1-based) for labelling. Empty pick slots are
    shown as a dashed "(open)" node so the flowchart always reflects the full
    draft shape.
    """
    lines = [
        "digraph alliances {",
        "  rankdir=TB;",
        "  bgcolor=transparent;",
        '  node [fontname="Helvetica", style=filled, fontsize=11];',
        '  edge [fontname="Helvetica", fontsize=9, color="#888888"];',
    ]
    for ai, roster in enumerate(alliances):
        cap = roster[0] if roster else None
        lines.append(f"  subgraph cluster_{ai} {{")
        title = f"Alliance {ai + 1}"
        lines.append(f'    label="{title}"; color="#bbbbbb"; fontsize=12; fontname="Helvetica-Bold";')
        prev_node = None
        # Always render num_pick_rounds + 1 rows (captain + each pick round).
        for slot in range(num_pick_rounds + 1):
            node = f"n{ai}_{slot}"
            team = roster[slot] if slot < len(roster) else None
            if slot == 0:
                rank = captain_ranks.get(team)
                rlabel = f"  (#{rank} seed)" if rank else ""
                lines.append(
                    f'    {node} [label="Captain\\n{_escape(team)}{rlabel}", '
                    f'shape=box, fillcolor="#ffe082"];'
                )
            elif team is not None:
                rank = captain_ranks.get(team)
                rlabel = f"\\n(#{rank} seed)" if rank else ""
                lines.append(
                    f'    {node} [label="Pick {slot}\\n{_escape(team)}{rlabel}", '
                    f'shape=box, fillcolor="#b3e5fc"];'
                )
            else:
                lines.append(
                    f'    {node} [label="Pick {slot}\\n(open)", shape=box, '
                    f'style="filled,dashed", fillcolor="#f5f5f5", fontcolor="#999999"];'
                )
            if prev_node is not None:
                lines.append(f"    {prev_node} -> {node};")
            prev_node = node
        lines.append("  }")
    lines.append("}")
    return "\n".join(lines)
