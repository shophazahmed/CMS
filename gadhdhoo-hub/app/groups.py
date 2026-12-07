"""Committees and wings, their meetings (agenda, attendance, minutes) and action items.

The owner and coordinator see every committee; a lead sees only the committees they run (Users page).
"""
from datetime import date, datetime

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import audit
from .auth import can_manage, lead_committees, manage_required, may_see_committee, staff_required
from .db import get_db, now_iso
from .normalize import clean_text
from .people import label, pick_person, picker_options

bp = Blueprint("groups", __name__)

KINDS = {"committee": "Committee", "wing": "Wing", "group": "Working group"}
ACTION_STATUS = {"open": "Open", "done": "Done", "dropped": "Dropped"}
DEFAULT_COMMITTEES = (("Dhaairaa committee", "committee"), ("Women's Wing", "wing"), ("Youth Wing", "wing"),
                      ("Malé-area group", "group"))


def seed(conn):
    """A new hub starts with the dhaairaa committee, the two wings and the Malé-area group."""
    if conn.execute("SELECT 1 FROM committees LIMIT 1").fetchone():
        return
    for name, kind in DEFAULT_COMMITTEES:
        conn.execute("INSERT INTO committees (name, kind, created_at) VALUES (?, ?, ?)", (name, kind, now_iso()))
    conn.commit()


def visible_committees(active_only=True):
    db = get_db()
    cond = " WHERE active = 1" if active_only else " WHERE 1"
    rows = db.execute(f"SELECT * FROM committees{cond} ORDER BY kind, name COLLATE NOCASE").fetchall()
    if can_manage():
        return rows
    mine = lead_committees()
    return [r for r in rows if r["id"] in mine]


def _committee(cid):
    c = get_db().execute("SELECT * FROM committees WHERE id = ?", (cid,)).fetchone()
    if c is None:
        abort(404)
    if not may_see_committee(cid):
        abort(403)
    return c


def _scope_sql(col):
    """SQL limiting rows to the committees this account may see."""
    if can_manage():
        return "1", []
    mine = sorted(lead_committees())
    if not mine:
        return "0", []
    return f"{col} IN ({','.join('?' * len(mine))})", mine


def _local_today():
    return date.today().isoformat()


def _back(default):
    target = request.form.get("back", "")
    return redirect(target if target.startswith("/") and not target.startswith("//") else default)


# --- committees ----------------------------------------------------------------------------------

@bp.route("/committees", methods=["GET", "POST"])
@staff_required
def committees():
    db = get_db()
    if request.method == "POST":
        if not can_manage():
            abort(403)
        name = clean_text(request.form.get("name"))[:100]
        kind = request.form.get("kind") if request.form.get("kind") in KINDS else "committee"
        if not name:
            flash("Give the committee a name.", "error")
        else:
            cur = db.execute("INSERT INTO committees (name, kind, about, created_at) VALUES (?, ?, ?, ?)",
                             (name, kind, clean_text(request.form.get("about"))[:500], now_iso()))
            audit.log("committee_create", target=name, commit=False)
            db.commit()
            return redirect(url_for("groups.committee", cid=cur.lastrowid))
    today = _local_today()
    rows = []
    for c in visible_committees(active_only=not request.args.get("all")):
        rows.append({"c": c,
                     "members": db.execute("SELECT COUNT(*) FROM committee_members WHERE committee_id = ?", (c["id"],)).fetchone()[0],
                     "last": db.execute("SELECT MAX(at) FROM meetings WHERE committee_id = ? AND at <= ?",
                                        (c["id"], today + "T23:59")).fetchone()[0],
                     "next": db.execute("SELECT MIN(at) FROM meetings WHERE committee_id = ? AND at > ?",
                                        (c["id"], today)).fetchone()[0],
                     "open": db.execute("SELECT COUNT(*) FROM actions WHERE committee_id = ? AND status = 'open'",
                                        (c["id"],)).fetchone()[0],
                     "late": db.execute("SELECT COUNT(*) FROM actions WHERE committee_id = ? AND status = 'open' AND due < ?",
                                        (c["id"], today)).fetchone()[0]})
    return render_template("groups/committees.html", rows=rows, kinds=KINDS)


@bp.route("/committees/<int:cid>")
@staff_required
def committee(cid):
    c = _committee(cid)
    db = get_db()
    members = db.execute("SELECT p.id, p.name, p.house, p.phone, cm.role, m.status FROM committee_members cm"
                         " JOIN people p ON p.id = cm.person_id LEFT JOIN members m ON m.person_id = p.id"
                         " WHERE cm.committee_id = ? ORDER BY cm.role != 'chair', cm.role != 'secretary', p.name", (cid,)).fetchall()
    meetings = db.execute("SELECT m.*, (SELECT COUNT(*) FROM attendance a WHERE a.meeting_id = m.id) AS came FROM meetings m"
                          " WHERE committee_id = ? ORDER BY at DESC LIMIT 30", (cid,)).fetchall()
    actions = db.execute("SELECT a.*, p.name AS owner FROM actions a LEFT JOIN people p ON p.id = a.owner_id"
                         " WHERE a.committee_id = ? AND a.status = 'open' ORDER BY a.due IS NULL, a.due", (cid,)).fetchall()
    return render_template("groups/committee.html", c=c, members=members, meetings=meetings, actions=actions,
                           kinds=KINDS, people=picker_options(), label=label, today=_local_today())


@bp.post("/committees/<int:cid>/edit")
@manage_required
def committee_edit(cid):
    _committee(cid)
    name = clean_text(request.form.get("name"))[:100]
    if name:
        get_db().execute("UPDATE committees SET name = ?, kind = ?, about = ?, active = ? WHERE id = ?",
                         (name, request.form.get("kind") if request.form.get("kind") in KINDS else "committee",
                          clean_text(request.form.get("about"))[:500], 1 if request.form.get("active") else 0, cid))
        audit.log("committee_update", target=str(cid))
        flash("Saved.", "success")
    return redirect(url_for("groups.committee", cid=cid))


@bp.post("/committees/<int:cid>/members")
@staff_required
def committee_members(cid):
    _committee(cid)
    db = get_db()
    if request.form.get("remove", "").isdigit():
        db.execute("DELETE FROM committee_members WHERE committee_id = ? AND person_id = ?", (cid, int(request.form["remove"])))
        audit.log("committee_member_remove", target=f"{cid}:{request.form['remove']}", commit=False)
        db.commit()
        return redirect(url_for("groups.committee", cid=cid))
    pid = pick_person(request.form.get("person"))
    if pid is None:
        flash("Pick someone from the list (start typing their name).", "error")
        return redirect(url_for("groups.committee", cid=cid))
    role = clean_text(request.form.get("role"))[:40].lower() or "member"
    db.execute("INSERT INTO committee_members (committee_id, person_id, role) VALUES (?, ?, ?)"
               " ON CONFLICT(committee_id, person_id) DO UPDATE SET role = excluded.role", (cid, pid, role))
    audit.log("committee_member_add", target=f"{cid}:{pid}", commit=False)
    db.commit()
    return redirect(url_for("groups.committee", cid=cid))


# --- meetings -----------------------------------------------------------------------------------

def _meeting(mid):
    m = get_db().execute("SELECT * FROM meetings WHERE id = ?", (mid,)).fetchone()
    if m is None:
        abort(404)
    if m["committee_id"] is None:
        if not can_manage():
            abort(403)
    elif not may_see_committee(m["committee_id"]):
        abort(403)
    return m


def _when(form):
    d, t = form.get("date", ""), form.get("time", "") or "00:00"
    try:
        return datetime.fromisoformat(f"{d}T{t}").strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        return None


@bp.route("/meetings")
@staff_required
def meetings():
    where, params = _scope_sql("m.committee_id")
    today = _local_today()
    rows = get_db().execute(f"SELECT m.*, c.name AS committee, (SELECT COUNT(*) FROM attendance a WHERE a.meeting_id = m.id)"
                            f" AS came FROM meetings m LEFT JOIN committees c ON c.id = m.committee_id WHERE {where}"
                            " ORDER BY m.at DESC LIMIT 200", params).fetchall()
    upcoming = [r for r in rows if r["at"][:10] >= today][::-1]
    past = [r for r in rows if r["at"][:10] < today]
    return render_template("groups/meetings.html", upcoming=upcoming, past=past, committees=visible_committees())


@bp.post("/meetings/new")
@staff_required
def meeting_new():
    cid = request.form.get("committee_id", type=int)
    if cid:
        _committee(cid)
    elif not can_manage():
        abort(403)
    at = _when(request.form)
    title = clean_text(request.form.get("title"))[:150]
    if not at or not title:
        flash("Give the meeting a title, a date and a time.", "error")
        return _back(url_for("groups.meetings"))
    db = get_db()
    cur = db.execute("INSERT INTO meetings (committee_id, title, at, place, agenda, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (cid, title, at, clean_text(request.form.get("place"))[:150], request.form.get("agenda", "")[:5000],
                      g.user["id"], now_iso()))
    audit.log("meeting_create", target=str(cur.lastrowid), commit=False)
    db.commit()
    return redirect(url_for("groups.meeting", mid=cur.lastrowid))


@bp.route("/meetings/<int:mid>", methods=["GET", "POST"])
@staff_required
def meeting(mid):
    m = _meeting(mid)
    db = get_db()
    if request.method == "POST":
        at = _when(request.form) or m["at"]
        db.execute("UPDATE meetings SET title = ?, at = ?, place = ?, agenda = ?, minutes = ? WHERE id = ?",
                   (clean_text(request.form.get("title"))[:150] or m["title"], at, clean_text(request.form.get("place"))[:150],
                    request.form.get("agenda", "")[:5000], request.form.get("minutes", "")[:20000], mid))
        came = {int(x) for x in request.form.getlist("came") if x.isdigit()}
        guest = pick_person(request.form.get("guest")) if request.form.get("guest") else None
        if guest:
            came.add(guest)
        db.execute("DELETE FROM attendance WHERE meeting_id = ?", (mid,))
        db.executemany("INSERT INTO attendance (meeting_id, person_id) VALUES (?, ?)", [(mid, p) for p in came])
        audit.log("meeting_update", target=str(mid), detail=f"{len(came)} attended", commit=False)
        db.commit()
        flash("Meeting saved.", "success")
        return redirect(url_for("groups.meeting", mid=mid))
    roster = db.execute("SELECT p.id, p.name, p.house FROM committee_members cm JOIN people p ON p.id = cm.person_id"
                        " WHERE cm.committee_id = ? ORDER BY p.name", (m["committee_id"],)).fetchall() if m["committee_id"] else []
    came = {r[0] for r in db.execute("SELECT person_id FROM attendance WHERE meeting_id = ?", (mid,))}
    guests = db.execute("SELECT p.id, p.name, p.house FROM attendance a JOIN people p ON p.id = a.person_id WHERE a.meeting_id = ?"
                        " AND p.id NOT IN (SELECT person_id FROM committee_members WHERE committee_id IS ?)",
                        (mid, m["committee_id"])).fetchall()
    actions = db.execute("SELECT a.*, p.name AS owner FROM actions a LEFT JOIN people p ON p.id = a.owner_id WHERE meeting_id = ?"
                         " ORDER BY a.id", (mid,)).fetchall()
    committee = db.execute("SELECT * FROM committees WHERE id = ?", (m["committee_id"],)).fetchone() if m["committee_id"] else None
    return render_template("groups/meeting.html", m=m, committee=committee, roster=roster, came=came, guests=guests,
                           actions=actions, people=picker_options(), label=label, status=ACTION_STATUS)


# --- actions ------------------------------------------------------------------------------------

@bp.post("/actions/new")
@staff_required
def action_new():
    f = request.form
    title = clean_text(f.get("title"))[:200]
    cid = f.get("committee_id", type=int)
    mid = f.get("meeting_id", type=int)
    iid = f.get("issue_id", type=int)
    if mid:
        cid = _meeting(mid)["committee_id"] or cid
    if cid:
        _committee(cid)
    elif not can_manage():
        abort(403)
    if not title:
        flash("Write what has to be done.", "error")
        return _back(url_for("groups.actions"))
    owner = pick_person(f.get("owner")) if f.get("owner") else None
    due = f.get("due") or None
    if due:
        try:
            due = date.fromisoformat(due).isoformat()
        except ValueError:
            due = None
    db = get_db()
    db.execute("INSERT INTO actions (title, owner_id, due, committee_id, meeting_id, issue_id, created_by, created_at)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (title, owner, due, cid, mid, iid, g.user["id"], now_iso()))
    audit.log("action_create", target=title[:60], commit=False)
    db.commit()
    flash("Action added.", "success")
    return _back(url_for("groups.actions"))


@bp.post("/actions/<int:aid>")
@staff_required
def action_set(aid):
    db = get_db()
    a = db.execute("SELECT * FROM actions WHERE id = ?", (aid,)).fetchone()
    if a is None:
        abort(404)
    if a["committee_id"] is None and not can_manage():
        abort(403)
    if a["committee_id"] is not None and not may_see_committee(a["committee_id"]):
        abort(403)
    st = request.form.get("status")
    if st not in ACTION_STATUS:
        abort(400)
    db.execute("UPDATE actions SET status = ?, done_at = ? WHERE id = ?", (st, now_iso() if st != "open" else None, aid))
    audit.log("action_status", target=str(aid), detail=st, commit=False)
    db.commit()
    return _back(url_for("groups.actions"))


@bp.route("/actions")
@staff_required
def actions():
    where, params = _scope_sql("a.committee_id")
    show = request.args.get("show", "open")
    today = _local_today()
    cond = {"open": "a.status = 'open'", "late": "a.status = 'open' AND a.due < ?", "done": "a.status != 'open'"}.get(show, "1")
    if show == "late":
        params = params + [today]
    rows = get_db().execute(f"SELECT a.*, p.name AS owner, c.name AS committee, i.title AS issue FROM actions a"
                            " LEFT JOIN people p ON p.id = a.owner_id LEFT JOIN committees c ON c.id = a.committee_id"
                            f" LEFT JOIN issues i ON i.id = a.issue_id WHERE {where} AND {cond}"
                            " ORDER BY a.status != 'open', a.due IS NULL, a.due, a.id DESC LIMIT 300", params).fetchall()
    return render_template("groups/actions.html", rows=rows, show=show, today=today, status=ACTION_STATUS,
                           committees=visible_committees(), people=picker_options(), label=label)
