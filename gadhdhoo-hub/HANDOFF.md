# Gadhdhoo Hub: hand-over

The MDP Gadhdhoo dhaairaa's members portal. It replaces the election portal (`voter-portal/` in
shophazahmed/CMS) now that the election is over. The design guide (Claude Docs):
https://claude.ai/artifact/Q3q2pbBio14mTLFWqzLCUh

## Where it stands

Started inside shophazahmed/CMS at `gadhdhoo-hub/`. Move it to the root of its own repo
(`shophazahmed/gadhdhoo-hub`) and keep building there.

Done (untested; no tests yet):
- `app/__init__.py`: app factory (env `HUB_SECRET_KEY`, `HUB_DATA_DIR`, `HUB_DEV`, `HUB_ADMIN_PASSWORD`), CSP
  headers, `local` and `when` filters, the `create-owner` CLI. It seeds the default committees (`groups.seed`).
- `app/db.py`: the full schema: users, user_committees, audit_log, settings, people, members, committees,
  committee_members, meetings, attendance, actions, issues, issue_log, events, event_people.
- `app/auth.py`: argon2 sign-in with lockout, CSRF, and the roles owner / coordinator / lead / viewer.
  - Helpers: `can_manage`, `is_staff`, `lead_committees`, `may_see_committee`, `may_see_phone`.
  - `viewer_guard`: a viewer sees the dashboard and the monthly report only.
- `app/people.py`: the people directory and the members pipeline (prospect, form started, submitted on
  eFaas, confirmed, left), with wings, volunteer, skills and consent, plus an Excel export.
  - Pickers use `pick_person("Name · House #id")` with `picker_options()`.
  - Templates are in `templates/people/`.
- `app/groups.py`: committees and wings, meetings (agenda, attendance, minutes) and action items.
  **Its templates are not written yet** (`templates/groups/committees.html`, `committee.html`,
  `meetings.html`, `meeting.html`, `actions.html`).
- `templates/base.html`: sidebar and tab bar, linking every planned endpoint. `static/style.css` is copied
  from the voter portal; `static/hub.css` holds the MDP yellow theme and the hub-only classes (`.st-*`
  status chips, `.pipe`, `.hub-row`, `.hub-grid`, `.hub-list`, `.att`).

## To build

1. The groups templates, using a shared `<datalist>` people picker (values `Name · House #id`).
2. `app/issues.py`: community issues.
   - Categories: health, transport/harbour, utilities, housing, cost of living, council services, other.
   - Statuses: logged, checked, passed (to MP / council / party / other), answered, closed. Each change goes
     into `issue_log`.
   - One photo per issue: re-encode it with Pillow to strip EXIF, store it under `UPLOADS_DIR`, and serve it
     only to signed-in staff.
   - The reporter can be kept private. Issues can be linked to action items. Excel export for the owner.
3. `app/events.py`: rallies, workshops, national events, on the island or in the Malé area, each with a
   target. Sign-ups through the picker, with ride needed and attended.
4. `app/reports.py`:
   - `dashboard`: totals only for a viewer; the counts plus overdue items for the others.
   - `digest`: the weekly text, copied with a `data-copy` button and pasted into Viber or WhatsApp.
   - `monthly`, plus `monthly_pdf` through PyMuPDF Story, as in the voter portal's `app/postreport.py`.
5. `app/admin.py` (owner only):
   - Users: create, role, which committees a lead runs, reset password, deactivate.
   - Activity log.
   - Import data: upload the JSON hand-over file from the voter portal, upsert people by `national_id`,
     and set `area` from the box (Malé / Hulhumalé / Vilimalé boxes become `male`).
   - Options: mark voter-list party MDP as confirmed members (note "from the voter list"); mark campaign
     supporters as prospects.
6. In the voter portal (CMS repo): an owner-only `/admin/hub-export` that downloads that JSON.
   - Include: national_id, name, name_dv, sex, age, house, house_dv, phone, party, box and a `supporter`
     flag.
   - Leave out: pledges, photos, call, transport and agent data.
7. Tests (pytest, made-up data only), a Dockerfile, and `deploy/hostinger-compose.yml`.
   - Copy the voter portal's compose: the container pulls this repo's branch tarball on restart, with
     Traefik labels for `hub.seenu.online` and a `hub-data` volume.
   - The domain needs a DNS A record pointing at the VPS (VPS 1943461).

## Rules carried over

- No inline scripts or styles (CSP); JavaScript goes in `static/app.js`.
- Never commit real voter data, databases, uploads or exports. Tests and screenshots use made-up people only.
- Phones are visible to the owner and coordinator, and to a lead only for their own committees' people.
- Keep no ID card copies, fingerprints, pledges or eFaas data. Record consent for every member.
