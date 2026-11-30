"""Post-election report: an audit of the campaign and polling day, computed from what the portal holds.

Four sections: executive summary and key metrics (each flagged Verified, Unverified / lagged or Missing),
what was done (pre-election, polling day, Tier 1-3), what is still to do (closeout checklist with live
status) and a risk register with the warning-sign metric measured where the portal can.

Only totals and per-box / per-agent counts: never voter names, ID numbers, phones or pledges of a person.
The owner can share a frozen copy by a temporary link (it expires; it can be stopped) and download a PDF.
Agent usernames are replaced by "Agent 1, 2..." on a shared link unless the owner ticks "Show agent names".
"""
import hmac
import html
import io
import json
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from . import audit, campaign, pledges
from .auth import admin_required, is_owner
from .db import get_db, now_iso

bp = Blueprint("postreport", __name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS report_links (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    token      TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    created_by INTEGER,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    names      INTEGER NOT NULL DEFAULT 0,
    snapshot   TEXT NOT NULL,
    opens      INTEGER NOT NULL DEFAULT 0
);
"""
LINK_DAYS = (1, 3, 7)
LOCAL = timedelta(hours=5)  # Maldives time
STATUS = {"verified": "Verified", "lagged": "Unverified / lagged", "missing": "Missing", "derived": "Derived"}


def init_schema(conn):
    conn.executescript(SCHEMA)


def _pct(n, of, digits=1):
    return round(100 * n / of, digits) if of else None


def _fmt_pct(v):
    return "—" if v is None else f"{v}%"


def _local(stamp):
    try:
        return datetime.fromisoformat(stamp) + LOCAL
    except (TypeError, ValueError):
        return None


def _q(sql, params=()):
    return get_db().execute(sql, params).fetchone()[0]


# --- the analysis ---------------------------------------------------------------------------------

def build():
    """Everything the report shows, as plain data (JSON-safe), so a shared copy can be frozen."""
    from . import racecount, votecount, warroom
    from .voters import STATUSES

    db = get_db()
    s = warroom.stats()
    e = warroom.election(s)
    r = votecount.results()
    ours = pledges.our_candidate()
    seats = r["seats"]
    close = campaign.get_setting("war_close") or "16:00"
    names = {}  # user id -> username, for the agent tables
    for u in db.execute("SELECT id, username FROM users"):
        names[u[0]] = u[1]

    # ---- 1. key metrics -----------------------------------------------------------------------
    official_boxes = {b for (b,) in db.execute("SELECT DISTINCT box FROM war_list WHERE box != ''")}
    box_names = [b["box"] for b in e["boxes"]]
    all_official = bool(box_names) and all(b in official_boxes for b in box_names)
    counted_final = r["final_boxes"] == r["boxes"] and r["boxes"] > 0
    mine = next((p for p in r["places"] if p["c"]["id"] == ours), None)
    ours_name = mine["c"]["name"] if mine else None
    ours_votes = mine["votes"] if mine else None
    expected_ours = r["expected"].get(ours, 0) if ours else 0
    valid = r["ballots"] - r["invalid"] if r["ballots"] else 0
    after_close = 0
    for (at,) in db.execute("SELECT at FROM war_voted"):
        t = _local(at)
        if t and t.strftime("%H:%M") > close:
            after_close += 1
    metrics = [
        {"m": "Registered voters on the box lists", "v": e["total"],
         "st": "verified" if all_official else "lagged",
         "note": "every box has its official list loaded" if all_official else
         "some boxes use the portal's own box field, not an official list"},
        {"m": "Voters left off every official list", "v": e["off_list"] + e["no_box"], "st": "derived",
         "note": "on the portal but not on any loaded official list, or with no box"},
        {"m": "Voters marked voted by agents", "v": f"{e['voted']} ({_fmt_pct(e['pct'])})", "st": "lagged",
         "note": "box agents' marks; not the Elections Commission's turnout"},
        {"m": "Ballots counted (island race)", "v": r["ballots"],
         "st": "verified" if counted_final else "lagged",
         "note": f"{r['final_boxes']} of {r['boxes']} boxes final with the official sheet"},
        {"m": "Marking coverage (marks ÷ ballots)", "v": _fmt_pct(_pct(e["voted"], r["ballots"])), "st": "derived",
         "note": "below 100% means voters cast ballots the agents never marked"},
        {"m": "Invalid / blank ballots", "v": f"{r['invalid']} ({_fmt_pct(_pct(r['invalid'], r['ballots']))})",
         "st": "verified" if counted_final else "lagged", "note": ""},
    ]
    if mine:
        win = r["verdict"]
        metrics += [
            {"m": f"Our votes ({ours_name})", "v": f"{ours_votes} · place {mine['place']} of {len(r['places'])}",
             "st": "verified" if counted_final else "lagged",
             "note": f"{seats} seats; " + (("won, " if win["wins"] else "lost, ") +
                                          f"{win['margin']} {'ahead of' if win['wins'] else 'short of'} {win['vs']}"
                                          if win else "")},
            {"m": "Vote share of valid ballots", "v": _fmt_pct(_pct(ours_votes, valid)), "st": "derived",
             "note": "a ballot can carry up to two votes"},
            {"m": "Yes pledges for us (no-shows out)", "v": expected_ours, "st": "lagged",
             "note": "what canvassers recorded; not verified at the door"},
            {"m": "Pledge conversion (our votes ÷ Yes pledges)", "v": _fmt_pct(_pct(ours_votes, expected_ours)),
             "st": "derived", "note": "over 100% means support we never recorded; well under means pledge inflation"},
        ]
    metrics += [
        {"m": "Our supporters identified", "v": s["sup_total"], "st": "lagged",
         "note": "super voters, solid base, shared and leaning"},
        {"m": "Our supporters marked voted", "v": f"{s['sup_voted']} ({_fmt_pct(s['sup_pct'] if s['sup_total'] else None)})",
         "st": "lagged", "note": f"all voters {e['pct']}%"},
        {"m": "Marks after polls closed (" + close + ")", "v": after_close, "st": "derived",
         "note": "catch-up entries after close: timing data for these is not reliable"},
        {"m": "Turnout target", "v": "—", "st": "missing", "note": "never entered in the portal"},
        {"m": "Budget and spend", "v": "—", "st": "missing", "note": "the portal holds no financial records"},
        {"m": "Official turnout (Elections Commission)", "v": "—", "st": "missing",
         "note": "enter it here to verify the agents' marks"},
    ]

    # ---- races (atoll count) ------------------------------------------------------------------
    races = []
    for race in db.execute("SELECT id, name FROM races WHERE active = 1 ORDER BY id"):
        rr = racecount.results(race["id"])
        races.append({"name": race["name"], "ballots": rr["ballots"], "invalid": rr["invalid"],
                      "final": rr["final_boxes"], "boxes": len(rr["rows"]),
                      "places": [{"name": racecount.label(p["c"]), "votes": p["votes"], "wins": p["wins"]}
                                 for p in rr["places"]]})

    # ---- voting patterns (from the counters' taps) --------------------------------------------
    def pattern_block(name, rows, tallied, ballots, partners=None):
        out = [{"label": text, "n": n, "pct": _pct(n, tallied)} for _, text, _, n in rows if n]
        out.sort(key=lambda x: -x["n"])
        return {"name": name, "tallied": tallied, "ballots": ballots, "rows": out, "partners": partners or [],
                "st": "verified" if tallied and tallied == ballots else "lagged"}

    patterns = []
    vc = votecount.combos(r["cands"])
    partners = []
    if mine:
        label_of = {c["id"]: pledges.label(c) for c in r["cands"]}
        alone = r["pattern"].get(f"s:{ours}", 0)
        with_total = sum(r["with_ours"].values()) + alone
        for cid, n in sorted(r["with_ours"].items(), key=lambda x: -x[1]):
            partners.append({"label": f"{pledges.label(mine['c'])} + {label_of.get(cid, '?')}", "n": n,
                             "pct": _pct(n, with_total)})
        partners.append({"label": f"{pledges.label(mine['c'])} only", "n": alone, "pct": _pct(alone, with_total)})
    patterns.append(pattern_block("Island race", [(k, t, ids, r["pattern"].get(k, 0)) for k, t, ids in vc],
                                  r["tallied"], r["ballots"], partners))
    for race in db.execute("SELECT id, name FROM races WHERE active = 1 ORDER BY id"):
        pt = racecount.patterns(race["id"])
        rr = next((x for x in races if x["name"] == race["name"]), {"ballots": 0})
        patterns.append(pattern_block(race["name"], pt["rows"], pt["tallied"], rr["ballots"]))

    # ---- per box ------------------------------------------------------------------------------
    count_rows = {x["box"]: x for x in r["rows"]}
    counters = {}
    for box, n, voided in db.execute("SELECT box, COUNT(DISTINCT by_user), SUM(voided_at IS NOT NULL) FROM count_tally"
                                     " GROUP BY box"):
        counters[box] = (n, voided or 0)
    boxes = []
    for b in e["boxes"]:
        c = count_rows.get(b["box"])
        sup = next((x for x in s["boxes"] if x["box"] == b["box"]), {"sup": 0, "sup_voted": 0})
        boxes.append({"box": b["box"], "registered": b["total"], "marked": b["voted"], "pct": b["pct"],
                      "ballots": c["ballots"] if c else None, "status": c["status"] if c else "no count",
                      "ours": c["votes"].get(ours) if c and ours else None,
                      "yes": c["expected"].get(ours, 0) if c and ours else None,
                      "coverage": _pct(b["voted"], c["ballots"]) if c and c["ballots"] else None,
                      "sup": sup["sup"], "sup_voted": sup["sup_voted"],
                      "counters": counters.get(b["box"], (0, 0))[0], "voided": counters.get(b["box"], (0, 0))[1],
                      "diffs": len(c["diffs"]) if c else 0, "official": b["box"] in official_boxes})

    # ---- 2. what we did: pre-election ---------------------------------------------------------
    voters_n = _q("SELECT COUNT(*) FROM voters WHERE deceased = 0")
    status_counts = dict(db.execute("SELECT status, COUNT(*) FROM voters WHERE deceased = 0 GROUP BY status").fetchall())
    contacted = voters_n - status_counts.get("new", 0)
    with_agent = _q(f"SELECT COUNT(*) FROM voters v WHERE v.deceased = 0 AND {warroom.AGENT_OF} IS NOT NULL")
    houses = _q("SELECT COUNT(DISTINCT house_name) FROM voters WHERE deceased = 0 AND house_name != ''")
    visited = _q("SELECT COUNT(DISTINCT house_name) FROM house_visits")
    visit_out = dict(db.execute("SELECT outcome, COUNT(*) FROM house_visits GROUP BY outcome").fetchall())
    pledged_any = _q("SELECT COUNT(DISTINCT national_id) FROM pledges")
    super_n = _q("SELECT COUNT(*) FROM super_votes WHERE candidate_id = ?", (ours,)) if ours else 0
    phone_n = _q("SELECT COUNT(*) FROM voters WHERE deceased = 0 AND phone != ''")
    photo_n = _q("SELECT COUNT(*) FROM voters WHERE deceased = 0 AND photo_path IS NOT NULL")
    pre = {
        "voters": voters_n,
        "rows": [
            ("Voters on the portal", voters_n, ""),
            ("With a phone number", f"{phone_n} ({_fmt_pct(_pct(phone_n, voters_n))})", ""),
            ("With a photo", f"{photo_n} ({_fmt_pct(_pct(photo_n, voters_n))})", ""),
            ("With an agent allocated", f"{with_agent} ({_fmt_pct(_pct(with_agent, voters_n))})", ""),
            ("Canvass status moved past 'not contacted'", f"{contacted} ({_fmt_pct(_pct(contacted, voters_n))})", ""),
            ("Houses visited (of houses on the list)", f"{visited} of {houses} ({_fmt_pct(_pct(visited, houses))})",
             ", ".join(f"{k} {v}" for k, v in sorted(visit_out.items()))),
            ("Voters with any pledge recorded", f"{pledged_any} ({_fmt_pct(_pct(pledged_any, voters_n))})", ""),
            ("Super voters for us", super_n, ""),
        ],
        "status": [(STATUSES.get(k, k), n) for k, n in sorted(status_counts.items(), key=lambda x: -x[1])],
    }

    # ---- polling day ---------------------------------------------------------------------------
    hourly = s["hourly"]
    peak = max(hourly, key=lambda h: h[1]) if hourly else None
    before_noon = sum(n for h, n in hourly if h < "12:00")
    undos = _q("SELECT COUNT(*) FROM war_log WHERE action = 'undo'")
    by_tier = dict(db.execute("SELECT tier, COUNT(*) FROM war_voted GROUP BY tier").fetchall())
    tr = dict(db.execute("SELECT status, COUNT(*) FROM war_transport GROUP BY status").fetchall())
    waits = []
    for a, b in db.execute("SELECT requested_at, updated_at FROM war_transport WHERE status = 'done'"):
        ta, tb = _local(a), _local(b)
        if ta and tb:
            waits.append((tb - ta).total_seconds() / 60)
    contact = dict(db.execute("SELECT status, COUNT(*) FROM war_contact GROUP BY status").fetchall())
    day = {
        "hourly": hourly, "hour_max": max([n for _, n in hourly] or [0]),
        "rows": [
            ("Peak hour", f"{peak[0]} ({peak[1]} marks)" if peak else "—"),
            ("Marked before 12:00", f"{before_noon} ({_fmt_pct(_pct(before_noon, e['voted']))})"),
            ("Marks undone", f"{undos} ({_fmt_pct(_pct(undos, e['voted'] + undos))} of all marks)"),
            ("Marks by box agents (tier 1)", by_tier.get("t1", 0)),
            ("Marks by others (War Room, runners, admins)", e["voted"] - by_tier.get("t1", 0)),
            ("Transport requests", sum(tr.values())),
            ("Rides completed", f"{tr.get('done', 0)}" + (f" · average {round(sum(waits) / len(waits))} min from request"
                                                          if waits else "")),
            ("Rides never completed (waiting / on the way / cancelled)",
             f"{tr.get('waiting', 0)} / {tr.get('onway', 0)} / {tr.get('cancelled', 0)}"),
            ("Voters reached on the day (contact status set)", sum(contact.values())),
        ],
    }

    # ---- agents by tier -------------------------------------------------------------------------
    def agent_name(uid):
        return names.get(uid, "Unknown")

    t1 = []
    for a in s["agents"]:
        if "t1" in a["tiers"]:
            box = a["box"] or ""
            c = count_rows.get(box)
            t1.append({"agent": a["username"], "box": box or "—", "marks": a["marks"],
                       "ballots": c["ballots"] if c else None,
                       "coverage": _pct(a["marks"], c["ballots"]) if c and c["ballots"] else None})
    t2 = [{"agent": x["name"], "sup": x["sup"], "voted": x["voted"], "pct": _pct(x["voted"], x["sup"]),
           "reached": x["sup"] - x["none"] - x["voted"] if x["sup"] else 0, "none": x["none"]}
          for x in warroom.runner_table()]
    t3 = []
    for uid, n, done, coming, coming_voted, attempts in db.execute(
            "SELECT user_id, COUNT(*), SUM(outcome != ''), SUM(outcome = 'coming'),"
            " SUM(outcome = 'coming' AND national_id IN (SELECT national_id FROM war_voted)), SUM(attempts)"
            " FROM war_calls GROUP BY user_id ORDER BY COUNT(*) DESC"):
        t3.append({"agent": agent_name(uid), "list": n, "called": done or 0, "pct": _pct(done or 0, n),
                   "coming": coming or 0, "coming_voted": coming_voted or 0,
                   "kept": _pct(coming_voted or 0, coming or 0), "attempts": attempts or 0})
    idle = [a["username"] for a in s["agents"] if not a["marks"] and not a["calls"]]

    # ---- count integrity ------------------------------------------------------------------------
    replaced = _q("SELECT COUNT(*) FROM audit_log WHERE action = 'count_replace'")
    removed = _q("SELECT COUNT(*) FROM audit_log WHERE action IN ('count_remove_counter', 'race_remove_counter')")
    cleared = _q("SELECT COUNT(*) FROM audit_log WHERE action = 'war_clear_votes'")
    reopened = _q("SELECT COUNT(*) FROM audit_log WHERE action IN ('count_reopen', 'race_reopen')")
    multi = [b["box"] for b in boxes if b["counters"] > 1]
    integrity = [
        ("Boxes final with the official sheet", f"{r['final_boxes']} of {r['boxes']}"),
        ("Final boxes where the agents' tally differed from the sheet", sum(1 for b in boxes if b["diffs"])),
        ("Boxes counted by more than one account", f"{len(multi)}" + (f" ({', '.join(multi)})" if multi else "")),
        ("Taps undone during the count", sum(b["voided"] for b in boxes)),
        ("Box counts replaced from Excel", replaced),
        ("Times a counter's ballots were deleted", removed),
        ("Times counts were reopened after final", reopened),
        ("Times test votes were cleared from the live system", cleared),
    ]

    # ---- 3. closeout checklist (live status) ----------------------------------------------------
    now = now_iso()
    live_links = _q("SELECT COUNT(*) FROM war_links WHERE revoked_at IS NULL AND expires_at > ?", (now,))
    on = "deleted_at IS NULL AND is_active = 1"
    accounts = _q(f"SELECT COUNT(*) FROM users WHERE {on}")
    field_accounts = _q(f"SELECT COUNT(*) FROM users WHERE {on} AND {warroom.FIELD_ANY}")
    race_accounts = _q(f"SELECT COUNT(*) FROM users WHERE {on} AND COALESCE(race_role, '') != ''")
    public_on = bool(campaign.get_setting("public_board_token"))
    open_rides = tr.get("waiting", 0) + tr.get("onway", 0)
    race_open = sum(x["boxes"] - x["final"] for x in races)

    def st(done):
        return "Done" if done else "Open"

    checklist = [
        ("Reconciliation", "Enter the Elections Commission's official turnout and results per box; compare with the portal",
         "Data lead", "High", "Open"),
        ("Reconciliation", "Finalise every island box with its official sheet", "Count coordinator", "High",
         st(counted_final)),
        ("Reconciliation", "Finalise every atoll-race box", "Atoll administrator", "High", st(races and not race_open)),
        ("Reconciliation", "Review boxes whose tally differed from the sheet; keep the sheet photos", "Data lead", "Medium",
         st(not any(b["diffs"] for b in boxes))),
        ("Operations", "Close the War Room", "Campaign manager", "High", st(not warroom.is_open())),
        ("Operations", "Stop the public results link once results are official", "Campaign manager", "Medium",
         st(not public_on)),
        ("Operations", "Stop every private agent link", "Campaign manager", "High", st(live_links == 0)),
        ("Operations", "Close open transport requests", "Transport lead", "Low", st(open_rides == 0)),
        ("Financial", "Settle transport, food, phone credit and agent allowances; collect receipts", "Finance", "High",
         "Open"),
        ("Financial", "Return borrowed phones, vehicles and equipment", "Logistics", "Medium", "Open"),
        ("Stakeholders", "Thank agents, runners, callers and volunteers (by group)", "Campaign manager", "Medium", "Open"),
        ("Stakeholders", "Debrief with Tier 1-3 leads while memories are fresh", "Campaign manager", "High", "Open"),
        ("Stakeholders", "Hand the constituency to the elected member's office (contacts, issues raised)", "Candidate",
         "Medium", "Open"),
        ("Data governance", "Download the final exports and an encrypted database backup; keep offline", "Data lead",
         "High", "Open"),
        ("Data governance", "Deactivate field and atoll-count accounts", "Administrator", "High",
         st(field_accounts == 0 and race_accounts == 0)),
        ("Data governance", "Set and apply a retention date for voter data, photos and uploaded sheets", "Candidate",
         "High", "Open"),
    ]
    live = {"accounts": accounts, "field_accounts": field_accounts, "race_accounts": race_accounts,
            "live_links": live_links, "public_on": public_on, "war_open": warroom.is_open(), "open_rides": open_rides}

    # ---- 4. risk register -----------------------------------------------------------------------
    sup_unreached = s["contact"].get("", 0)
    avg_wait = round(sum(waits) / len(waits)) if waits else None
    risks = [
        ("Agents' marks fell short of ballots cast",
         "Turnout, 'still to vote' lists and every chase decision depend on marks being complete",
         f"Marking coverage {_fmt_pct(_pct(e['voted'], r['ballots']))}; {after_close} marks after close",
         "Two people per box (marker + backup); War Room checks coverage hourly against the box's queue count; "
         "practise offline marking before the day"),
        ("Box lists did not match the official lists at first",
         "Wrong lists make agents mark the wrong people and hide voters from runners",
         f"{e['off_list'] + e['no_box']} voters off every official list; "
         f"{len([b for b in boxes if not b['official']])} boxes without an official list",
         "Import the Elections Commission lists as soon as they are published; freeze boxes a week out"),
        ("Count entry errors by agents",
         "A wrong tally misleads the War Room on the night and needed manual correction",
         f"{sum(1 for b in boxes if b['diffs'])} final boxes differed from the sheet; {len(multi)} boxes with 2+ counters;"
         f" {replaced} replaced from Excel",
         "One counter per box, a second person reads back every 25 ballots; enter the official sheet before leaving"),
        ("Test data in the live system",
         "Test marks and taps had to be cleared on the day; any left over corrupt turnout",
         f"{cleared} clear-outs recorded",
         "Keep a separate training copy with made-up voters; lock the live copy's War Room until opening"),
        ("Pledges overstated support",
         "Resources go to safe voters while real swing voters are missed",
         f"Conversion {_fmt_pct(_pct(ours_votes or 0, expected_ours))} (our votes ÷ Yes pledges)" if mine else "No candidate set",
         "Score pledges by how they were taken (door, phone, hearsay); re-confirm Yes voters in the last week"),
        ("Supporters never reached on the day",
         "Unreached supporters are the cheapest votes left on the table",
         f"{sup_unreached} supporters still to vote were never reached when the War Room closed",
         "Give every supporter a runner or caller; call lists start at 10:00, not after lunch"),
        ("Transport too slow or untracked",
         "A ride that comes late is a lost vote, mostly the old and the sick",
         f"Average {avg_wait} min request-to-drop; {open_rides} rides left open" if avg_wait is not None
         else f"No completed rides recorded; {open_rides} left open",
         "Book rides the day before; a dispatcher owns the queue; alert at 20 min"),
        ("Idle or missing agents", "Gaps leave boxes and supporter groups unwatched",
         f"{len(idle)} field accounts made no mark and no call",
         "Confirm every agent the night before; standby agents per box; replace after 30 min quiet"),
        ("Access left open after the election",
         "Voter data stays reachable by people who no longer need it",
         f"{field_accounts} field accounts, {race_accounts} atoll-count accounts, {live_links} live private links",
         "Deactivate within 48 hours of the result; review the access log"),
        ("No retention policy for voter data", "Holding personal data longer than needed is a legal and trust risk",
         "Missing: no retention date set", "Set a deletion date; delete photos and uploaded sheets first"),
    ]

    return {
        "made": (datetime.now(timezone.utc) + LOCAL).strftime("%-d %b %Y, %H:%M"),
        "title": f"Post-election report · {ours_name or 'campaign'}",
        "metrics": metrics, "races": races, "patterns": patterns, "boxes": boxes, "pre": pre, "day": day,
        "t1": t1, "t2": t2, "t3": t3, "idle": idle, "integrity": integrity,
        "checklist": checklist, "live": live, "risks": risks,
        "result": {"places": [{"name": p["c"]["name"], "votes": p["votes"], "wins": p["wins"],
                               "ours": p["c"]["id"] == ours} for p in r["places"]],
                   "seats": seats, "ballots": r["ballots"]},
    }


def anonymise(rep):
    """A copy with agent usernames replaced by 'Agent 1, 2...' (same person, same number)."""
    rep = json.loads(json.dumps(rep))
    seen = {}

    def alias(name):
        if name in ("No agent", "Unknown", "—"):
            return name
        if name not in seen:
            seen[name] = f"Agent {len(seen) + 1}"
        return seen[name]

    for key in ("t1", "t2", "t3"):
        for row in rep[key]:
            row["agent"] = alias(row["agent"])
    rep["idle"] = [alias(n) for n in rep["idle"]]
    rep["anonymised"] = True
    return rep


# --- PDF --------------------------------------------------------------------------------------------

PDF_CSS = ("* {font-family: sans-serif;} h1 {font-size: 16px; margin: 0 0 2px 0;} h2 {font-size: 12.5px; margin: 12px 0 4px 0;"
           " color: #0f5f59;} h3 {font-size: 10px; margin: 8px 0 3px 0;} p {font-size: 8.5px; margin: 0 0 4px 0;}"
           " p.sub {color: #555;} table {border-collapse: collapse; width: 100%; margin-bottom: 6px;}"
           " th {font-size: 7.5px; text-align: left; background-color: #e9eef0; border: 0.5px solid #999; padding: 2.5px;}"
           " td {font-size: 7.5px; border: 0.5px solid #bbb; padding: 2px 3px;}")


def _table(headers, rows):
    esc = lambda v: html.escape("" if v is None else str(v))
    head = "<tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) + "</tr>"
    body = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table>{head}{body or '<tr><td>None recorded.</td></tr>'}</table>"


def pdf(rep):
    from .pdfexport import _mupdf

    esc = html.escape
    p = []
    p.append(f"<h1>{esc(rep['title'])}</h1><p class='sub'>Made {esc(rep['made'])} (Maldives time) from the voter portal."
             " Verified = official sheet or official list; Unverified / lagged = agents' entries; Missing = not held"
             " in the portal.</p>")
    p.append("<h2>1. Executive summary and key metrics</h2>")
    p.append(_table(["Metric", "Value", "Status", "Note"],
                    [(m["m"], m["v"], STATUS[m["st"]], m["note"]) for m in rep["metrics"]]))
    p.append("<h3>Island race result</h3>")
    p.append(_table(["Candidate", "Votes", "Seat"], [(x["name"] + (" (ours)" if x["ours"] else ""), x["votes"],
                                                      "Won" if x["wins"] else "") for x in rep["result"]["places"]]))
    for race in rep["races"]:
        p.append(f"<h3>{esc(race['name'])} · {race['ballots']} ballots, {race['final']} of {race['boxes']} boxes final</h3>")
        p.append(_table(["Candidate", "Votes", "Seat"], [(x["name"], x["votes"], "Won" if x["wins"] else "")
                                                         for x in race["places"]]))
    for pt in rep.get("patterns", []):
        p.append(f"<h3>Voting patterns · {esc(pt['name'])} · {pt['tallied']} ballots tapped of {pt['ballots']} counted"
                 f" ({STATUS[pt['st']]})</h3>")
        p.append(_table(["How the ballot was filled in", "Ballots", "% of tapped"],
                        [(x["label"], x["n"], _fmt_pct(x["pct"])) for x in pt["rows"]]))
        if pt["partners"]:
            p.append(_table(["Our voters' ballots", "Ballots", "% of our ballots"],
                            [(x["label"], x["n"], _fmt_pct(x["pct"])) for x in pt["partners"]]))
    p.append("<h3>Box by box</h3>")
    p.append(_table(["Box", "On list", "Marked", "Ballots", "Coverage", "Our votes", "Our Yes", "Supporters voted",
                     "Count", "Counters"],
                    [(b["box"], b["registered"], b["marked"], b["ballots"] if b["ballots"] is not None else "—",
                      _fmt_pct(b["coverage"]), b["ours"] if b["ours"] is not None else "—",
                      b["yes"] if b["yes"] is not None else "—", f"{b['sup_voted']} of {b['sup']}", b["status"],
                      b["counters"]) for b in rep["boxes"]]))
    p.append("<h2>2. What we have done</h2><h3>Before the election</h3>")
    p.append(_table(["Measure", "Value", "Detail"], rep["pre"]["rows"]))
    p.append("<h3>Polling day</h3>")
    p.append(_table(["Measure", "Value"], rep["day"]["rows"]))
    p.append(_table(["Hour", "Marks"], rep["day"]["hourly"]))
    p.append("<h3>Tier 1 · box agents</h3>")
    p.append(_table(["Agent", "Box", "Marks", "Ballots", "Coverage"],
                    [(a["agent"], a["box"], a["marks"], a["ballots"] if a["ballots"] is not None else "—",
                      _fmt_pct(a["coverage"])) for a in rep["t1"]]))
    p.append("<h3>Tier 2 · field runners</h3>")
    p.append(_table(["Runner", "Supporters", "Voted", "Voted %", "Reached, not voted", "Never reached"],
                    [(a["agent"], a["sup"], a["voted"], _fmt_pct(a["pct"]), a["reached"], a["none"]) for a in rep["t2"]]))
    p.append("<h3>Tier 3 · call centre</h3>")
    p.append(_table(["Caller", "On list", "Called", "Called %", "Said coming", "Of those, voted", "Kept %", "Attempts"],
                    [(a["agent"], a["list"], a["called"], _fmt_pct(a["pct"]), a["coming"], a["coming_voted"],
                      _fmt_pct(a["kept"]), a["attempts"]) for a in rep["t3"]]))
    p.append("<h3>Count integrity</h3>")
    p.append(_table(["Check", "Value"], rep["integrity"]))
    p.append("<h2>3. What still needs to be done</h2>")
    p.append(_table(["Area", "Task", "Owner", "Priority", "Status"], rep["checklist"]))
    p.append("<h2>4. Risk register</h2>")
    p.append(_table(["Issue observed", "Why it matters", "Warning sign / metric", "Concrete fix"], rep["risks"]))

    mu = _mupdf()
    story = mu.Story(html="".join(p), user_css=PDF_CSS)
    page = mu.paper_rect("a4")
    where = page + (30, 30, -30, -36)
    buf = io.BytesIO()
    writer = mu.DocumentWriter(buf)
    more = True
    while more:
        dev = writer.begin_page(page)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()
    doc = mu.open("pdf", buf.getvalue())
    for i, pg in enumerate(doc, 1):
        pg.insert_text((page.width - 90, page.height - 16), f"Page {i} of {len(doc)}", fontsize=7.5, color=(0.4, 0.4, 0.4))
    return doc.tobytes(deflate=True, garbage=3)


def _pdf_response(rep):
    return Response(pdf(rep), mimetype="application/pdf",
                    headers={"Content-Disposition": "attachment; filename=post-election-report.pdf",
                             "Cache-Control": "no-store"})


# --- temporary links --------------------------------------------------------------------------------

def links():
    return get_db().execute("SELECT * FROM report_links WHERE revoked_at IS NULL AND expires_at > ? ORDER BY id DESC",
                            (now_iso(),)).fetchall()


def _link(token):
    if not token:
        return None
    for row in get_db().execute("SELECT * FROM report_links WHERE revoked_at IS NULL AND expires_at > ?", (now_iso(),)):
        if hmac.compare_digest(row["token"].encode(), token.encode()):
            return row
    return None


# --- pages ------------------------------------------------------------------------------------------

@bp.route("/reports/post-election")
@admin_required
def page():
    return render_template("reports/post.html", rep=build(), status=STATUS, owner=is_owner(), links=links(),
                           days=LINK_DAYS, shared=False)


@bp.route("/reports/post-election.pdf")
@admin_required
def page_pdf():
    audit.log("report_export", target="post-election.pdf")
    return _pdf_response(build())


@bp.route("/reports/post-election/link", methods=["POST"])
@admin_required
def make_link():
    if not is_owner():
        abort(403)
    db = get_db()
    if request.form.get("stop"):
        db.execute("UPDATE report_links SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                   (now_iso(), request.form.get("stop", type=int)))
        audit.log("report_link_stop", commit=False)
        db.commit()
        flash("Link stopped.", "success")
        return redirect(url_for("postreport.page"))
    days = request.form.get("days", type=int)
    if days not in LINK_DAYS:
        days = LINK_DAYS[0]
    names_ = request.form.get("names") == "1"
    rep = build()
    if not names_:
        rep = anonymise(rep)
    token = secrets.token_urlsafe(18)
    expires = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
    db.execute("INSERT INTO report_links (token, created_at, created_by, expires_at, names, snapshot)"
               " VALUES (?, ?, ?, ?, ?, ?)", (token, now_iso(), g.user["id"], expires, int(names_), json.dumps(rep)))
    audit.log("report_link_make", detail=f"{days} days", commit=False)
    db.commit()
    flash(f"Temporary link made. It shows this report as it is now and stops working in {days} day"
          f"{'s' if days != 1 else ''}.", "success")
    return redirect(url_for("postreport.page"))


def _shared(token):
    row = _link(token)
    if row is None:
        return None
    get_db().execute("UPDATE report_links SET opens = opens + 1 WHERE id = ?", (row["id"],))
    get_db().commit()
    return json.loads(row["snapshot"]), row


@bp.route("/r/<token>")
def shared(token):
    got = _shared(token)
    if got is None:
        return render_template("public/closed.html"), 404
    rep, row = got
    resp = Response(render_template("reports/post.html", rep=rep, status=STATUS, owner=False, links=[], days=LINK_DAYS,
                                    shared=True, token=token,
                                    expires=(_local(row["expires_at"]) or datetime.now()).strftime("%-d %b %Y, %H:%M")))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@bp.route("/r/<token>.pdf")
def shared_pdf(token):
    got = _shared(token)
    if got is None:
        abort(404)
    return _pdf_response(got[0])
