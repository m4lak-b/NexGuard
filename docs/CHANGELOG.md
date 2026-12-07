# Changelog

## 1.5.0: cameras, doors, evidence and reports

- **My profile** (account menu, bottom left): photo, full name, staff ID, badge number, job title,
  phone and e-mail, shown as a staff card. Stored encrypted in `data/profiles/` (file names don't show
  who); the photo is cropped to a square and saved again, which removes its hidden details (location,
  phone model). Photos are shown to signed-in staff only. The change log records which fields
  changed, never their values. **Team** list in Settings for the admin and the chief of security.
- **New design, an operations console**: navigation in a sidebar (Watch · Respond · Manage), a status
  bar with the clock, work time and desktop alerts, a two-column sign-in page. Warm graphite (dark) or
  paper (light), hairline rules, square corners, IBM Plex type with a typewriter face for times and
  IDs. Buttons are drawn in ink; colour only where it means something (red escalate, amber work time
  and notify, green all right, blue to confirm). No emoji in the interface. The NexGuard shield logo
  stays (also as the browser tab icon), and question boxes have readable buttons in both looks.

- **📜 Change log page** (admin and chief of security only; officers get "not allowed"): opened
  with the *Change log* button in Settings. Every change in plain words (zones added, renamed,
  hours, badge rule, door direction; automatic doors; timings; data kept; work time; cameras with
  what changed; WhatsApp; daily report; floor plan; cleanups; passwords), who made it and when,
  grouped by day, with search, area and person filters, a date range and CSV export.
- **New look**: a dark "control room" theme (glass panels, cyan accents, glowing shield, camera
  corners on the video wall). The light look is one click away (account menu → *Light look*) and is
  remembered per browser. Chart colours were checked for colour-blind readers in both looks.
- **Maintenance**: every server test starts from fresh settings (they pass in any order; one test
  was only passing because of what an earlier test had left). Shared buttons, fields and the
  "choose one" switch live in `ui.tsx` instead of copies in each file. The body-shape AI loads only
  the TensorFlow.js parts it uses (825 kB instead of 1,081 kB, downloaded only when switched on).
- **`scripts/collect_pictures.py`**: takes test pictures with a camera for `evaluate_doors.py`.

- **Doors, not windows**: the door finder now weighs everything the AI sees: a door answer on the same
  spot as a surer window, blind, curtain or screen answer is rejected; a door must be seen in two
  views or once with good confidence; "elevator door" (often a whiteboard or blinds) counts for half.
  On 10 test pictures: doors found in 5/5, wrong doors in 0/5 pictures without doors (before: 4/5,
  among them a classroom window with curtains). Doors are looked for again every minute.
  `scripts/evaluate_doors.py` measures it on your own pictures.
- **A door opens only with someone at it**: a curtain moving or the light changing no longer shows
  "OPEN"; someone coming through from the other side still counts (within 3 s).

- **Licence**: AGPL-3.0 (`LICENSE`), as required by the Ultralytics YOLO models; credits in
  `docs/THIRD_PARTY_NOTICES.md`.
- **Code organisation**: `server.py` (1,426 lines) split into `accounts.py`, `api_models.py`,
  `tls.py` and `routes/` (events, admin, cameras, reports, alerts); `detector.py` (1,053 lines) split
  into `tracking.py`, `geometry.py` and `pipeline.py`; the dashboard's main file split into focused
  files. No change in behaviour; the old imports from `nexguard.server` and `nexguard.detector` keep working.
- **Ready to publish**: everything private to an installation is in `data/` (settings and secrets in
  `data/settings/`, moved there automatically from `config/`), `config/` only holds the examples, AI
  models in `models/`, documents in `docs/`, security guide, stricter `.gitignore`.

- **Cameras page**: add, edit and remove cameras (network, USB, iPhone via Continuity Camera);
  several are watched at the same time by the server, also when no browser is open.
- **Video wall** in Live Detection: one live screen per camera, red when someone enters.
- **Doors**: drawn doors or doors **found automatically** by the AI (YOLOE), learned from people's
  movements; passages reported as *going in* / *coming out*, not people walking past; open / closed
  door detection; works when the feet are out of the picture.
- **Rules**: per-zone allowed hours and badge rule; 👷 work time with *Staff allowed / Badge needed /
  Watched*; escalation after a long stay; tailgating detection.
- **Evidence**: two pictures and a video clip (5 s before to 10 s after) per event, MP4 download.
- **Alerts**: WhatsApp (Meta Cloud API) and desktop notifications, reminders.
- **Reports**: Decision History search and filters, Statistics page, daily report (print / PDF /
  WhatsApp, automatic), floor plan with live markers.
- **Security**: chief-of-security role, HTTPS automatically for other devices (`--network`), secure
  cookies and HSTS, camera passwords never shown, settings and secrets kept out of git.

## 1.4.0: live detection in the browser

- Camera test in the browser with YOLO11n (WebGPU, or the processor), detection that keeps up with
  live video, zone editor on the camera picture.

## Earlier versions

- Officer workflow (review, override with a reason, escalation with a second guard), encrypted
  storage, audit log, roles and login protection, retention, and the evaluation scripts.
