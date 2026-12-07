"""People (the island's directory) and members (party membership as the dhaairaa tracks it).

People come from the election portal's voter list (Import data) or are added by hand. A person becomes a
member record when someone starts recruiting them; the status follows the Elections Commission's eFaas
process: prospect -> form started -> submitted on eFaas -> confirmed member (or left). The hub never holds
ID card copies or eFaas data.
"""
import io
import re

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from . import audit
from .auth import can_manage, is_owner, may_see_phone, owner_required, staff_required
from .db import get_db, now_iso
from .normalize import clean_text, normalize_age, normalize_phone

bp = Blueprint("people", __name__)

STATUS = {"prospect": "Prospect", "started": "Form started", "submitted": "Submitted on eFaas",
          "confirmed": "Confirmed member", "left": "Left"}
AREAS = {"island": "On Gadhdhoo", "male": "Malé area", "other": "Elsewhere"}
CONSENT = {"": "Not yet", "form": "Signed form", "message": "By message", "person": "In person", "call": "By phone"}
PAGE = 50


def label(p):
    """'Name · House' for lists and pickers."""
    return f"{p['name']} · {p['house']}" if p["house"] else p["name"]


def pick_person(text):
    """A person id from a picker value: '… #12', a bare id, or an ID card number."""
    text = (text or "").strip()
    m = re.search(r"#(\d+)\s*$", text) or re.fullmatch(r"(\d+)", text)
    db = get_db()
    if m:
        row = db.execute("SELECT id FROM people WHERE id = ?", (int(m.group(1)),)).fetchone()
        return row[0] if row else None
    row = db.execute("SELECT id FROM people WHERE national_id = ? COLLATE NOCASE", (text,)).fetchone()
    return row[0] if row else None


def picker_options(limit=3000):
    """People offered in pickers: members first (not left), then everyone else, by name."""
    return get_db().execute(
        "SELECT p.id, p.name, p.house FROM people p LEFT JOIN members m ON m.person_id = p.id"
        " ORDER BY (m.status IS NULL OR m.status = 'left'), p.name COLLATE NOCASE LIMIT ?", (limit,)).fetchall()


def get_person(pid):
    row = get_db().execute("SELECT * FROM people WHERE id = ?", (pid,)).fetchone()
    if row is None:
        abort(404)
    return row


def _filters(args):
    where, params = ["1"], []
    q = args.get("q", "").strip()
    if q:
        like = f"%{q}%"
        cols = "p.name LIKE ? OR p.name_dv LIKE ? OR p.house LIKE ? OR p.house_dv LIKE ? OR p.national_id LIKE ?"
        params += [like] * 5
        if can_manage():
            cols += " OR p.phone LIKE ?"
            params.append(like)
        where.append(f"({cols})")
    if args.get("area") in AREAS:
        where.append("p.area = ?")
        params.append(args["area"])
    st = args.get("st", "")
    if st in STATUS:
        where.append("m.status = ?")
        params.append(st)
    elif st == "none":
        where.append("m.person_id IS NULL")
    elif st == "active":
        where.append("m.status IS NOT NULL AND m.status != 'left'")
    if args.get("wing") == "women":
        where.append("m.women_wing = 1")
    elif args.get("wing") == "youth":
        where.append("m.youth_wing = 1")
    elif args.get("wing") == "volunteer":
        where.append("m.volunteer = 1")
    if args.get("cm", "").isdigit():
        where.append("p.id IN (SELECT person_id FROM committee_members WHERE committee_id = ?)")
        params.append(int(args["cm"]))
    return " AND ".join(where), params


def _query(args, limit=None, offset=0):
    where, params = _filters(args)
    sql = (f"SELECT p.*, m.status, m.women_wing, m.youth_wing, m.volunteer, m.consent_at FROM people p"
           f" LEFT JOIN members m ON m.person_id = p.id WHERE {where} ORDER BY p.name COLLATE NOCASE")
    total = get_db().execute(f"SELECT COUNT(*) FROM people p LEFT JOIN members m ON m.person_id = p.id WHERE {where}",
                             params).fetchone()[0]
    if limit:
        sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
    return get_db().execute(sql, params).fetchall(), total


def _args():
    return {k: v for k, v in request.args.items() if k in ("q", "area", "st", "wing", "cm") and v}


@bp.route("/people")
@staff_required
def index():
    page = max(1, request.args.get("page", 1, type=int))
    rows, total = _query(request.args, PAGE, (page - 1) * PAGE)
    committees = get_db().execute("SELECT id, name FROM committees WHERE active = 1 ORDER BY name").fetchall()
    return render_template("people/index.html", rows=rows, total=total, page=page, pages=max(1, -(-total // PAGE)),
                           args=_args(), status=STATUS, areas=AREAS, committees=committees,
                           show_phone=can_manage())


def _person_form(form):
    return {"name": clean_text(form.get("name"))[:120], "name_dv": clean_text(form.get("name_dv"))[:120],
            "sex": form.get("sex") if form.get("sex") in ("M", "F") else "",
            "age": normalize_age(form.get("age"))[0], "house": clean_text(form.get("house"))[:120],
            "house_dv": clean_text(form.get("house_dv"))[:120], "phone": normalize_phone(form.get("phone"))[0],
            "area": form.get("area") if form.get("area") in AREAS else "island",
            "notes": clean_text(form.get("notes"))[:1000]}


@bp.route("/people/new", methods=["GET", "POST"])
@staff_required
def create():
    if request.method == "POST":
        data = _person_form(request.form)
        if not data["name"]:
            flash("Give the person's name.", "error")
            return render_template("people/form.html", p=data, areas=AREAS, new=True), 400
        nid = clean_text(request.form.get("national_id")).upper()[:20] or None
        db = get_db()
        if nid and db.execute("SELECT 1 FROM people WHERE national_id = ?", (nid,)).fetchone():
            flash("Someone with that ID card number is already in the hub. Search for them instead.", "error")
            return render_template("people/form.html", p=data, areas=AREAS, new=True), 400
        stamp = now_iso()
        cur = db.execute("INSERT INTO people (national_id, name, name_dv, sex, age, house, house_dv, phone, area, notes,"
                         " source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, ?)",
                         (nid, data["name"], data["name_dv"], data["sex"], data["age"], data["house"], data["house_dv"],
                          data["phone"], data["area"], data["notes"], stamp, stamp))
        if request.form.get("prospect"):
            db.execute("INSERT INTO members (person_id, status, recruiter_id, status_at, updated_by) VALUES (?, 'prospect', ?, ?, ?)",
                       (cur.lastrowid, g.user["id"], stamp, g.user["id"]))
        audit.log("person_create", target=str(cur.lastrowid), commit=False)
        db.commit()
        flash("Added.", "success")
        return redirect(url_for("people.detail", pid=cur.lastrowid))
    return render_template("people/form.html", p={"area": "island"}, areas=AREAS, new=True)


@bp.route("/people/<int:pid>")
@staff_required
def detail(pid):
    p = get_person(pid)
    db = get_db()
    m = db.execute("SELECT m.*, u.username AS recruiter FROM members m LEFT JOIN users u ON u.id = m.recruiter_id"
                   " WHERE m.person_id = ?", (pid,)).fetchone()
    comms = db.execute("SELECT c.id, c.name, cm.role FROM committee_members cm JOIN committees c ON c.id = cm.committee_id"
                       " WHERE cm.person_id = ? ORDER BY c.name", (pid,)).fetchall()
    events = db.execute("SELECT e.id, e.title, e.at, ep.attended FROM event_people ep JOIN events e ON e.id = ep.event_id"
                        " WHERE ep.person_id = ? ORDER BY e.at DESC LIMIT 20", (pid,)).fetchall()
    actions = db.execute("SELECT id, title, due, status FROM actions WHERE owner_id = ? ORDER BY status, due", (pid,)).fetchall()
    issues = db.execute("SELECT id, title, status FROM issues WHERE reporter_id = ? ORDER BY id DESC", (pid,)).fetchall() \
        if can_manage() else []
    return render_template("people/detail.html", p=p, m=m, comms=comms, events=events, actions=actions, issues=issues,
                           status=STATUS, areas=AREAS, consent=CONSENT, show_phone=may_see_phone(pid))


@bp.route("/people/<int:pid>/edit", methods=["GET", "POST"])
@staff_required
def edit(pid):
    if not can_manage():
        abort(403)
    p = get_person(pid)
    if request.method == "POST":
        data = _person_form(request.form)
        if not data["name"]:
            flash("Give the person's name.", "error")
            return render_template("people/form.html", p=dict(p) | data, areas=AREAS, new=False), 400
        get_db().execute("UPDATE people SET name = ?, name_dv = ?, sex = ?, age = ?, house = ?, house_dv = ?, phone = ?,"
                         " area = ?, notes = ?, updated_at = ? WHERE id = ?",
                         (data["name"], data["name_dv"], data["sex"], data["age"], data["house"], data["house_dv"],
                          data["phone"], data["area"], data["notes"], now_iso(), pid))
        audit.log("person_update", target=str(pid))
        flash("Saved.", "success")
        return redirect(url_for("people.detail", pid=pid))
    return render_template("people/form.html", p=p, areas=AREAS, new=False)


@bp.post("/people/<int:pid>/member")
@staff_required
def member(pid):
    get_person(pid)
    db = get_db()
    f = request.form
    st = f.get("status", "")
    old = db.execute("SELECT * FROM members WHERE person_id = ?", (pid,)).fetchone()
    stamp = now_iso()
    if st == "":
        if old and not can_manage():
            abort(403)
        db.execute("DELETE FROM members WHERE person_id = ?", (pid,))
        audit.log("member_remove", target=str(pid), commit=False)
        db.commit()
        flash("Membership record removed.", "success")
        return redirect(url_for("people.detail", pid=pid))
    if st not in STATUS:
        abort(400)
    consent_how = f.get("consent_how", "") if f.get("consent_how", "") in CONSENT else ""
    consent_at = (old["consent_at"] if old and old["consent_at"] else stamp) if consent_how else None
    values = {"status": st, "women_wing": int(bool(f.get("women_wing"))), "youth_wing": int(bool(f.get("youth_wing"))),
              "volunteer": int(bool(f.get("volunteer"))), "skills": clean_text(f.get("skills"))[:300],
              "availability": clean_text(f.get("availability"))[:200], "consent_how": consent_how,
              "consent_at": consent_at, "note": clean_text(f.get("note"))[:500]}
    status_at = stamp if not old or old["status"] != st else old["status_at"]
    joined = (old["joined_at"] if old else None) or (stamp if st == "confirmed" else None)
    if old:
        db.execute("UPDATE members SET status = ?, women_wing = ?, youth_wing = ?, volunteer = ?, skills = ?, availability = ?,"
                   " consent_how = ?, consent_at = ?, note = ?, status_at = ?, joined_at = ?, updated_by = ? WHERE person_id = ?",
                   (*values.values(), status_at, joined, g.user["id"], pid))
    else:
        db.execute("INSERT INTO members (status, women_wing, youth_wing, volunteer, skills, availability, consent_how, consent_at,"
                   " note, status_at, joined_at, updated_by, recruiter_id, person_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (*values.values(), status_at, joined, g.user["id"], g.user["id"], pid))
    audit.log("member_status", target=str(pid), detail=st, commit=False)
    db.commit()
    flash("Membership saved.", "success")
    return redirect(url_for("people.detail", pid=pid))


@bp.route("/members")
@staff_required
def members():
    db = get_db()
    counts = dict(db.execute("SELECT status, COUNT(*) FROM members GROUP BY status").fetchall())
    args = dict(request.args)
    args.setdefault("st", "active")
    page = max(1, request.args.get("page", 1, type=int))
    rows, total = _query(args, PAGE, (page - 1) * PAGE)
    wings = db.execute("SELECT SUM(women_wing), SUM(youth_wing), SUM(volunteer), SUM(consent_at IS NULL)"
                       " FROM members WHERE status != 'left'").fetchone()
    month = db.execute("SELECT COUNT(*) FROM members WHERE status = 'confirmed' AND joined_at >= date('now', '-30 days')").fetchone()[0]
    return render_template("people/members.html", rows=rows, total=total, counts=counts, status=STATUS, args=args,
                           page=page, pages=max(1, -(-total // PAGE)), wings=wings, month=month, areas=AREAS,
                           show_phone=can_manage())


@bp.route("/members/export.xlsx")
@owner_required
def members_export():
    from openpyxl import Workbook

    args = dict(request.args)
    args.setdefault("st", "active")
    rows, _ = _query(args)
    wb = Workbook()
    ws = wb.active
    ws.title = "Members"
    ws.append(["Name", "Name (Dhivehi)", "House", "Area", "Phone", "Status", "Women's Wing", "Youth Wing", "Volunteer",
               "Consent"])
    for r in rows:
        ws.append([r["name"], r["name_dv"], r["house"], AREAS.get(r["area"], ""), r["phone"],
                   STATUS.get(r["status"], "Not a member"), "Yes" if r["women_wing"] else "", "Yes" if r["youth_wing"] else "",
                   "Yes" if r["volunteer"] else "", "Yes" if r["consent_at"] else "No"])
    buf = io.BytesIO()
    wb.save(buf)
    audit.log("members_export", detail=f"{len(rows)} rows")
    return Response(buf.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=gadhdhoo-members.xlsx"})


