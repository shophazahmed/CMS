import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import connect  # noqa: E402
from tests.test_app import ADMIN_PW, app, csrf, login  # noqa: E402,F401
from tests.test_votecount import tap  # noqa: E402
from tests.test_warroom import make, setup  # noqa: E402


def _day(app):
    o, token, ids = setup(app)
    o.post("/war/team", data={"csrf_token": token, "action": "open"})
    t1, _ = make(app, o, token, "boxagent", "t1", "Box A")
    tok = csrf(t1, "/war/box")
    t1.post("/war/mark", data={"csrf_token": tok, "national_id": "A200001", "value": "1", "key": "k1"},
            headers={"X-Requested-With": "fetch"})
    tok = csrf(t1, "/count")
    s, r = ids["Sofhaz"], ids["Rayaan"]
    tap(t1, tok, f"p:{r}-{s}", key="a")
    tap(t1, tok, f"s:{s}", key="b")
    tap(t1, tok, "x", key="c")
    return o, token, ids


def test_report_page_pdf_and_temporary_link(app):
    o, token, ids = _day(app)
    page = o.get("/reports").get_data(as_text=True)
    assert "Post-election report" in page and "/reports/post-election" in page
    page = o.get("/reports/post-election").get_data(as_text=True)
    for text in ("1. Executive summary", "2. What we have done", "3. What still needs to be done", "4. Risk register",
                 "Tier 1 · box agents", "Tier 2 · field runners", "Tier 3 · call centre", "Count integrity",
                 "Unverified / lagged", "Missing", "Budget and spend", "Marking coverage", "Box A", "boxagent"):
        assert text in page, text
    assert "Aminath Alpha" not in page and "A200001" not in page          # no voter names or IDs
    for text in ("Voting patterns · Island race", "Invalid / blank", "Our voters' ballots", "Sofhaz only"):
        assert text in page, text
    assert re.search(r"Ballots counted \(island race\)</th><td class=\"num\">3<", page)
    pdf = o.get("/reports/post-election.pdf")
    assert pdf.status_code == 200 and pdf.data[:4] == b"%PDF" and pdf.mimetype == "application/pdf"

    # the owner makes a 1-day link without agent names
    tok = csrf(o, "/reports/post-election")
    o.post("/reports/post-election/link", data={"csrf_token": tok, "days": "1"})
    conn = connect(app.config["DATABASE"])
    link_id, code = conn.execute("SELECT id, token FROM report_links").fetchone()
    anon = app.test_client()
    shared = anon.get(f"/r/{code}")
    text = shared.get_data(as_text=True)
    assert shared.status_code == 200 and "4. Risk register" in text and "Agent 1" in text
    assert "boxagent" not in text and "Aminath Alpha" not in text and "csrf_token" not in text
    assert shared.headers["Cache-Control"] == "no-store"
    assert anon.get(f"/r/{code}.pdf").data[:4] == b"%PDF"
    assert anon.get("/r/wrong-code").status_code == 404
    assert conn.execute("SELECT opens FROM report_links").fetchone()[0] == 2
    # stopped: gone
    o.post("/reports/post-election/link", data={"csrf_token": tok, "stop": str(link_id)})
    assert anon.get(f"/r/{code}").status_code == 404 and anon.get(f"/r/{code}.pdf").status_code == 404
    # expired: gone
    o.post("/reports/post-election/link", data={"csrf_token": tok, "days": "3", "names": "1"})
    code2 = conn.execute("SELECT token FROM report_links WHERE revoked_at IS NULL").fetchone()[0]
    assert "boxagent" in anon.get(f"/r/{code2}").get_data(as_text=True)    # names ticked
    conn.execute("UPDATE report_links SET expires_at = '2000-01-01T00:00:00+00:00'")
    conn.commit()
    assert anon.get(f"/r/{code2}").status_code == 404


def test_only_admins_see_it_and_only_the_owner_shares(app):
    o, token, ids = _day(app)
    o.post("/admin/users", data={"csrf_token": token, "username": "helper", "role": "admin", "password": "helper-pass-123"})
    o.post("/admin/users", data={"csrf_token": token, "username": "canvasser", "role": "user", "password": "canvass-pass-123"})
    conn = connect(app.config["DATABASE"])
    conn.execute("UPDATE users SET must_change_password = 0")
    conn.commit()
    adm, usr, anon = app.test_client(), app.test_client(), app.test_client()
    login(adm, "helper", "helper-pass-123")
    login(usr, "canvasser", "canvass-pass-123")
    page = adm.get("/reports/post-election").get_data(as_text=True)
    assert "4. Risk register" in page and "Make link" not in page
    tok = csrf(adm, "/reports/post-election")
    assert adm.post("/reports/post-election/link", data={"csrf_token": tok, "days": "1"}).status_code == 403
    assert usr.get("/reports/post-election").status_code in (302, 403)
    assert usr.get("/reports/post-election.pdf").status_code in (302, 403)
    assert anon.get("/reports/post-election").status_code == 302


def test_empty_portal_still_renders(app):
    from tests.test_super import owner

    o, token, ids = owner(app)
    assert o.get("/reports/post-election").status_code == 200
    assert o.get("/reports/post-election.pdf").data[:4] == b"%PDF"


def test_hub_handover_export(app):
    import json

    o, token, ids = _day(app)
    r = o.get("/admin/hub-export")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
    assert r.headers["Content-Disposition"].startswith("attachment; filename=gadhdhoo-handover-")
    data = json.loads(r.data)
    assert data["format"] == "gadhdhoo-hub-handover" and data["version"] == 1
    people = {p["national_id"]: p for p in data["people"]}
    assert set(people["A200001"]) == {"national_id", "name", "name_dv", "sex", "age", "house", "house_dv", "phone",
                                      "party", "box", "supporter"}                # nothing else leaves the portal
    assert people["A200001"]["supporter"] and people["A200003"]["supporter"]   # solid base, super voter
    assert people["A200001"]["phone"] == "7771234" and people["A200003"]["box"] == "Box B"
    assert "Users list" in o.get("/admin/users").get_data(as_text=True)
    assert "Hand-over file for the Gadhdhoo Hub" in o.get("/admin/users").get_data(as_text=True)
    # another admin can't
    o.post("/admin/users", data={"csrf_token": token, "username": "helper", "role": "admin", "password": "helper-pass-123"})
    conn = connect(app.config["DATABASE"])
    conn.execute("UPDATE users SET must_change_password = 0")
    conn.commit()
    adm = app.test_client()
    login(adm, "helper", "helper-pass-123")
    assert adm.get("/admin/hub-export").status_code == 403
    assert adm.get("/admin/hub-export.zip").status_code == 403
    assert "Hand-over file" not in adm.get("/admin/users").get_data(as_text=True)


def test_hub_handover_zip_with_photos(app):
    import io
    import json
    import os
    import zipfile

    o, token, ids = _day(app)
    root = app.config["PHOTOS_DIR"]
    os.makedirs(root, exist_ok=True)
    for name, data in (("A200001.jpg", b"\xff\xd8fake-jpeg"), ("A200002.png", b"\x89PNGfake")):
        with open(os.path.join(root, name), "wb") as f:
            f.write(data)
    conn = connect(app.config["DATABASE"])
    conn.execute("UPDATE voters SET photo_path = 'A200001.jpg' WHERE national_id = 'A200001'")
    conn.execute("UPDATE voters SET photo_path = 'A200002.png', deceased = 1 WHERE national_id = 'A200002'")
    conn.execute("UPDATE voters SET photo_path = '../../etc/passwd' WHERE national_id = 'A200003'")
    conn.commit()
    r = o.get("/admin/hub-export.zip")
    assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store" and r.mimetype == "application/zip"
    assert r.headers["Content-Disposition"].startswith("attachment; filename=gadhdhoo-handover-")
    zf = zipfile.ZipFile(io.BytesIO(r.data))
    assert zf.testzip() is None
    assert sorted(zf.namelist()) == ["handover.json", "photos/A200001.jpg"]   # deceased and unsafe paths left out
    assert zf.read("photos/A200001.jpg") == b"\xff\xd8fake-jpeg"
    people = {p["national_id"]: p for p in json.loads(zf.read("handover.json"))["people"]}
    assert "A200002" not in people and "photo_path" not in people["A200001"]
    assert "Hand-over file with photos (.zip)" in o.get("/admin/users").get_data(as_text=True)
    assert "hub_export_photos" in [row[0] for row in connect(app.config["DATABASE"]).execute("SELECT action FROM audit_log")]
