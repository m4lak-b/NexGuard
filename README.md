# NexGuard – AI Restricted-Area Security Agent

NexGuard watches security-camera footage for **people entering restricted zones**. It reports
people with no matching valid access record and people entering **outside permitted hours**.
Authorized people entering during permitted hours, animals, and vehicles do not create review
events. It uses badge swipes rather than facial recognition to check access.

| Response | Meaning |
|---|---|
| **Ignore** | Authorized entry, no action needed |
| **Notify** | A person needs review (e.g. no matching badge or an after-hours entry with a valid badge) |
| **Request Confirmation** | Evidence is unclear or missing, so a human must check |
| **Escalate** | Unauthorized entry, so the security team should respond |

**Implementation & Testing milestone — 4 December 2026.** This repository contains the working FastAPI server, the React application, the browser YOLO model, automated tests and a sample demo configuration.

The AI **only recommends**. A logged-in security officer reviews every event and makes the
final decision. Every decision is stored in an encrypted audit log.

---

## 1. How the system fits together

```
 ┌──────────────────┐   encrypted events    ┌──────────────────┐   HTTPS + login   ┌────────────────────┐
 │  Camera detector │ ───────────────────▶ │  NexGuard server  │ ◀───────────────▶ │  Officer dashboard │
 │  (Python + YOLO) │   data/events.log     │  (FastAPI)        │    JSON API        │  (React, browser)  │
 │                  │   data/snapshots/     │  login · audit    │                    │  review · decide   │
 │  video / webcam  │                       │  retention · TLS  │                    │  history · alerts  │
 │  / IP camera     │                       └──────────────────┘                    └────────────────────┘
 └──────────────────┘                               ▲
          │ uses                                    │ uses
          ▼                                         │
 ┌──────────────────────────────────────────────────┴─┐
 │ decision_engine.py: the 8 rules → 1 recommendation │
 └────────────────────────────────────────────────────┘
```

| Folder | What's inside |
|---|---|
| `nexguard/decision_engine.py` | The rules that turn an entry into one recommendation (pure Python, fully tested) |
| `nexguard/detector.py` | Camera pipeline: YOLO detection → tracking → zone crossing → recommendation → encrypted storage |
| `nexguard/sources.py` | Video sources: files, webcams, IP cameras, public live webcams (auto-reconnect, newest-frame reading) |
| `nexguard/server.py` | API + login/roles + audit log + retention + HTTPS; serves the dashboard |
| `nexguard/secure_store.py` | Encrypted storage of events, decisions and snapshots |
| `dashboard/` | React dashboard (prebuilt in `dashboard/dist`, so Node.js isn't needed to run it) |
| `config/` | `config.json` (synthetic demo zone and settings), `access_records.json` (empty synthetic badge log; no real access records) |
| `tests/` | Python tests + labelled evaluation data |
| `scripts/` | `evaluate_agent.py` (NFR1, NFR3, NFR4) and `evaluate_crossings.py` (NFR2) |
| `.github/workflows/` | Runs every test automatically on GitHub |

---

## 2. Quick start

**Needs:** Python 3.10 or newer (Python 3.11 recommended). Node.js is only needed if you change the dashboard. The compiled dashboard and browser model are included. The Python detector downloads its YOLO weights on first use if they are absent.

### Windows
For the browser-camera demo, double-click **`start_demo.bat`** (installs the smaller server/test dependency set, not PyTorch). Open http://localhost:8888 when the server is ready.

For the full Python camera detector, double-click **`start.bat`**. It installs everything on first run and opens the dashboard. Both use the same local configuration and accounts. Stop one server before starting the other.

### Mac / Linux
```bash
./start.sh
```

### Manually
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m nexguard.server                 # → http://localhost:8888
```

**Initial accounts:** `officer1` (officer), `chief1` (chief of security), and `admin` (admin). On a clean first run, NexGuard generates a unique password for each account and displays it once in the terminal. Save them privately. For a controlled demo, you can instead set `NEXGUARD_OFFICER1_PASSWORD`, `NEXGUARD_CHIEF1_PASSWORD`, and `NEXGUARD_ADMIN_PASSWORD` in your shell before first launch (see `.env.example`; it is a template, not automatically loaded). No live account file or encryption key is included in this repository. The existing local account file takes precedence on later launches.

```bash
python -m nexguard.server --add-user sara --role officer
```

This prompts for a password. A signed-in user can change their own password in the dashboard. Use distinct passwords, do not publish administrator credentials, and do not use real surveillance data in a public demo.

---

## 3. Running the camera detector

Open a **second terminal** (with the same virtual environment active):

```bash
# a recorded video (give the real time of its first frame)
python -m nexguard.detector --source campus_clip.mp4 --start-time 2026-11-25T22:30:00 --show

# webcam / IP camera
python -m nexguard.detector --source 0 --show
python -m nexguard.detector --source rtsp://user:pass@192.168.1.20/stream

# define the restricted zone: click its corners on the first frame, then paste into config/config.json
python -m nexguard.detector --source campus_clip.mp4 --draw-zone
```

### Webcam demo

**From the dashboard** (admins and the chief of security): open the **Cameras** page (or **📹 Cameras**
next to "Use my camera") → **＋ Add camera** → give it a name (e.g. *Server room door*) and a location,
choose *Network security camera* (paste its address, e.g. `rtsp://user:password@192.168.1.20:554/stream`)
or *Camera of this computer* (built-in or USB), pick the zones it watches (or all) → **Add camera** →
**▶ Start watching**. Add as many cameras as needed: **several are watched at the same time**, each by
its own detector run by the server, and they keep running when the browser is closed (and start again
after a server restart). Each camera card shows whether it is watching, since when, by whom, its number
of events and any problem in plain words; **✎ Edit** changes it (a watching camera restarts with its
new settings), **⏹ Stop** and **🗑** remove it. Events show the camera's name in Events to Review,
Review Event, Decision History and the CSV export. Officers see the cameras but cannot change them.
**Live Detection shows every watched camera at the same time** (video wall): one screen per camera
with its people boxes and zones, laid out for the number of cameras (one fills the width, two sit
side by side, four make a 2×2 grid, up to 4 columns). Click a screen to enlarge it; a screen turns
red when someone enters a zone. Pictures are only made while someone is looking, kept encrypted, and
only the latest one per camera.
The list is kept in `config/cameras.json` (not in git: addresses may contain passwords, which the
dashboard never shows).

**From a terminal:**

Start the dashboard first with `./start.sh` (or `start.bat` on Windows). In a second terminal,
run `./detect.sh --source 0 --show` (or `detect.bat --source 0 --show`). The OpenCV window is the
live webcam reference for your presentation; the dashboard receives the resulting alerts live.
This computer's camera (`--source 0`) is mirrored as in the browser (your right hand on the right);
security cameras (RTSP/HTTP) and video files are not. `--mirror on|off` overrides it, also for
`--draw-zone`.

The YOLO model (`yolo11n.pt`, ~5 MB) downloads automatically the first time.
Zone changes made in the dashboard's **Settings** page reach the running detector within 2 seconds,
at any frame rate. No restart is needed. If `config.json` or the access-records file is edited by hand
and contains a mistake, the detector prints a warning and keeps using the previous settings.

### Public live webcams

To test on real outdoor scenes, point the detector at a camera its owner **publishes for public
viewing**. Examples are city-square, street and traffic webcams on YouTube or on webcam sites.
Paste the page link:

```bash
python -m nexguard.detector --source "https://www.youtube.com/watch?v=VIDEO_ID" --show --blur-people --imgsz 960
python -m nexguard.detector --source "https://example.org/live/stream.m3u8" --show      # direct HLS link
```

What the detector does for live sources:
- **Always analyses the newest frame**, so it never falls behind real time (NFR1).
- **Reconnects automatically** when the stream drops, and fetches a fresh link because stream links expire.
- **People already in the zone** when monitoring starts are reported too, marked "first seen
  already inside the zone" (**Request Confirmation**). To ignore them on an unattended camera, set
  `warmup_seconds` in `config/config.json` (for example 5) or pass `--warmup 5`.
- Only **people** are evaluated for review events. A person without a matching valid badge is
  reported; any person entering outside configured hours is also reported, even with a valid badge.
  Animals, vehicles, and authorized in-hours entries are ignored.
- **No double counting:** if the tracker briefly loses an object and gives it a new ID, the same
  entry isn't reported twice. People walking in together are always counted separately, so tailgating is still caught.
- **One alert per person:** after an alert, the same tracked person in the same zone is suppressed
  for 5 minutes (`alert_cooldown_seconds`). If the tracker changes an ID, a nearby, similarly sized
  person is treated as the same person only when the earlier track is no longer visible.
- **No missed entries when the ID changes:** if the tracker gives a person a new ID while they cross
  the zone edge, the new ID continues that person's history (a person lost nearby in the last 1.5 s).
  Before, the new ID looked "already inside" and the entry was never reported.
- **Runs for days:** people who left the view more than 60 s ago are forgotten, so memory use stays flat.
- Uses the **real clock**, so permitted hours apply as they would on campus.

Tips: draw a zone that matches something real in the view (a doorway, a crossing) with
`--draw-zone` or in **Settings**. Use `--imgsz 960` or `1280` for small, distant people, and
`--model yolo11s.pt` for better accuracy on a fast computer.
When the detector returns nearly identical, similarly confident `person` and `cell phone`
boxes, it treats that as a phone false positive; a phone-sized box inside a larger person box
does not suppress the person.

**Rules:** only use cameras published on purpose by their owners, and check the site's terms of
use. Never use sites that list hacked or unsecured private cameras. Use `--blur-people`, and
don't share footage of identifiable people.
New events appear in the dashboard as soon as the server sees them (normally under 1 second),
including detections from the separate Python camera process. **Notify**, **Request Confirmation**,
and **Escalate** events pop up as alerts while they remain unresolved.

Useful options: `--blur-people` (privacy blur in snapshots), `--save-video out.mp4` (annotated video,
**not** encrypted; H.264 `.mp4` or VP8 `.webm`),
`--access-records other.json` (a missing file means the access system is unavailable).

### Live camera in the browser

On the dashboard's **Live Detection** page, press **📷 Use my camera** and allow the camera. The AI
(YOLO11n, the same as the security-camera detector) runs in the browser: blue outlines follow people
live, and a person in a restricted zone creates an event in **Events to Review**, with snapshots.
**🎞 Analyse a video** does the same with a recorded clip. It works in Safari, Chrome, Edge and Firefox. Things to know:

- Open the dashboard as **http://localhost:8888** on the same computer. Browsers only allow the camera
  on `localhost` or `https://` pages, so `http://192.168.x.x:8888` from another computer will not work
  (start the server with `--https` for that).
- On a Mac, the built-in FaceTime camera is chosen even when an iPhone is nearby (Continuity Camera).
  When there are several cameras, a list appears next to the buttons.
- **🪞 Mirror**: the built-in camera is shown like a mirror, as in FaceTime and Photo Booth: raise
  your right hand and it is on the right of the picture. Security cameras, other cameras and video
  files are shown as filmed. The picture is flipped *before* the AI sees it, so the boxes, the zone,
  the snapshots and the Settings zone editor all show the same picture: a zone stays where you see
  it on screen. Untick or tick **🪞 Mirror** to change it; the choice is remembered for each camera.
- The AI looks for **people only** (browser and Python detector); animals, vehicles and objects are
  ignored. The counter under the video shows the people in view.
- **Zone zoom**: when the restricted zone covers less than 45% of the picture, YOLO also analyses the
  zone enlarged, so small and distant people get more pixels. A person needs a score of 0.25 to be
  followed (Ultralytics' default). This second analysis can improve small-person detection but costs processing time. No AI is 100%: dark scenes, occlusion, and very small people can still be missed. Accuracy on representative, independently labelled videos has not been established for this milestone.
- **Show body shape** (on by default) outlines each person's body instead of only a box, using
  MediaPipe Selfie Segmentation (330 KB, in `dashboard/public/models`, no download). The dashed box is
  still what the zone rule uses. Outlines update periodically and move with the box; turn them off if inference is slow.
- **The AI is YOLO11n**, the security-camera detector's AI, running in the browser on the graphics
  card when WebGPU is supported; it otherwise falls back to CPU. The model (`dashboard/public/models/yolo11n.onnx`) is served by NexGuard. Frame rates depend on hardware and video resolution; no device-independent performance claim is made here.
- Admins can empty the review queue with **🗑 Clear events to review** (on Events to Review), e.g. after
  testing. It deletes events without a final decision and their snapshots; decided events stay in
  Decision History, and the audit log records who cleared how many.
- The browser only reports what the camera saw. The **server** decides the response (Escalate, Notify,
  …) with the same rules and access records as the Python detector, so the two never disagree.
- The first start prepares the AI (a few seconds). Without graphics acceleration it is slower, and
  boxes are then held longer between analyses.
- Use the Python detector for cameras that run unattended: its YOLO model is stronger, and it keeps
  working without a browser tab.
---

## 4. What NexGuard reports

A person is **in the zone** when their feet (the bottom-centre of their box) are inside it, or when
at least 20% of their box is (`zone_overlap`; 0 = feet only). The second rule covers people close to
a webcam, whose feet are out of the picture, and people whose body covers part of the zone; someone
walking in front of a thin doorway floor strip covers less than that and doesn't count.
An entry counts when the person is in the zone for **3 analysed frames** in a row (`confirm_frames`),
in the Python detector and in the browser. `confirm_seconds` (0 = off, the default) can add a
shortcut for slow computers and live streams, where few frames are analysed per second: 2 frames at
least that many seconds apart then also count, because someone walking through a doorway zone may be
inside for only 2 of them. After an entry, the
same person is reported again only after staying outside the zone for 2 s (`reentry_seconds`), so
feet jumping across the zone edge (for example when cut off by the image border) count as one entry.
After a reported entry, the same tracked person in the same zone has a 5-minute alert cooldown
(`alert_cooldown_seconds`, default 300), so returning repeatedly does not create duplicate alerts.
Every person in the zone is reported once, also someone first seen already inside it (they were there
when monitoring started, or the model only noticed them there). Their event says "first seen already
inside the zone" and asks an officer to confirm. Someone who comes into view at the image edge counts
as walking in, not as first seen inside. A person the model loses for a moment and finds again at the
same spot keeps their ID, so they aren't reported twice.
Only these cases create review events:

| Situation | Recommendation |
|---|---|
| Human enters during permitted hours with no matching valid badge | **Notify**, or **Request Confirmation** if authorization is unavailable or unclear |
| Human enters after permitted hours without a matching valid badge | **Escalate**, or **Request Confirmation** if records are unavailable or contradictory |
| Human enters after permitted hours with a valid badge | **Notify** |
| Human enters during permitted hours with a valid badge | No event |
| Human enters during permitted hours while **👷 Work time** is active (switched on, inside work hours) | No event |
| A reported person **stays in the zone** longer than `stay_escalate_seconds` (60 s) | The event becomes **Escalate** |
| Animal or vehicle enters | No event |

**👷 Work time** has **work hours** (start, end and days, set in Settings; an end before the start is
a night shift) and an **ON/OFF switch** (the button at the top, or in Settings). It is active when it
is switched on **and** the live clock is inside the work hours; it can be switched off at any moment,
also during work hours. Admins and the chief of security change it; officers see its state. While it
is active:
staff are working in the zones, so people seen in a zone are not reported, with or without a badge,
also outside the zone's own permitted hours (work time 08:00–23:00 and a zone open 08:00–18:00: no
alert at 19:00). After work hours each zone's hours and badge rule apply again. A zone can be set to
**stay watched during work time** (Settings → Restricted zones → 👷 During work time), e.g. a door no
one may go through: it alerts as usual.
It applies at once to the browser camera and the Python detector (`work_time_mode` in `config.json`),
a banner reminds everyone that it is on, and each switch is recorded in the audit log.

**Time in zone and two snapshots**: after an entry is reported, the browser camera and the Python
detector keep following that person. The event shows how long they stayed ("42 s (still inside)",
"1 min 05 s", or "at least 12 s (camera stopped)"), and a second snapshot is taken
`second_snapshot_seconds` (2 s) after the entry, or as the person leaves if they leave sooner. Someone
still inside after `stay_escalate_seconds` (60 s; 0 = off) makes the event **Escalate**: walking
through by mistake and staying in a restricted area are different situations. The reason says how
long they stayed and what was recommended at first.

Explanations only use supplied facts (zone, time, confidence, records). The system never
identifies a person. A matching access record is only used as an employee/authorization proxy;
the camera does not determine a person's job or identity.

---

## 5. Officer workflow (dashboard)

1. **Events to Review**: queue sorted by severity, coloured badges, a large **Review Event** button.
2. **Review Event**: two snapshots (① entering, ② 2 s later or leaving), zone, timestamp, time in zone, access rule, authorization info, AI recommendation and reason.
3. **Accept recommendation** or **Choose a different response** (only responses that differ from the AI's are offered, and a reason is required).
4. *Request Confirmation*: a message explains the event **stays on hold** in the queue until a human confirms a final response.
5. *Escalate*: a confirmation step, with an optional second authorized guard.
6. **Reminder**: an event still *pending* (nobody has decided or put it on hold) 5 minutes after it
   arrived brings up a ⏰ reminder card with a short chime, and the browser tab shows "(⏰ n)". It
   comes back every 5 minutes until the event is treated (`reminder_minutes` in `config.json`).
7. **Alerts when nobody is looking at the dashboard**:
   - **🖥 Desktop alerts** (button at the top; each officer turns it on in their own browser): a
     system notification for every new event, escalation and reminder while NexGuard is in another
     tab or app. Clicking it opens the event.
   - **💬 WhatsApp alerts (optional)**, through Meta's official WhatsApp Cloud API: on
     developers.facebook.com create an app, add WhatsApp, and on its *API Setup* page copy the
     **Phone number ID** and an **access token** (a permanent "system user" token for real use; the
     temporary one lasts 24 h). In **Settings → Alerts** (admins) paste both, add the officers' phone
     numbers with their country code, and press **Connect**: NexGuard checks them, saves
     `config/whatsapp.json` (not committed to git) and sends each phone a test message, showing per
     phone whether it was sent. The server then sends a WhatsApp message with the entry snapshot and
     the camera's name for every new event, when an event is escalated, and reminders. Phones can be
     added or removed later without the token; **Send a test message** and **Turn off** are there too.
     WhatsApp delivers such messages only to phones that wrote to the business number in the last
     24 hours (send it "hi"); with Meta's test number, each phone must also be on its allowed list.
     To reach phones at any time, create an approved message template with one `{{1}}` variable and
     enter its name under *Advanced*. `.venv/bin/python -m nexguard.notify --test` sends a test
     message from a terminal.
8. **Restricted zones** (Settings, admins) are of two kinds, used together: an **▱ Area** on the
   floor (someone walking into it is reported) or a **🚪 Door** (someone going *through* it is
   reported, not someone walking past in front of it). For a door, put its two top corners on the top
   of the door frame and its two bottom corners on the floor at the threshold (drawn as a thick line):
   NexGuard checks that the person's feet are on the threshold or beyond it, between the posts, and
   that the person has the size of someone standing in the doorway. Every zone is shown on one camera picture, each in its
   own colour (the same colours as the live view). Press **📷 Take a picture with the camera** (or
   upload one; it is only shown while you edit and is never saved), click a zone to select it, drag its corners, drag inside it to move it, click a
   side's ＋ to add a corner, double-click a corner to remove it, or **✏️ Draw a new shape**. The
   list beside it sets each zone's name, allowed hours (or open all day) and whether a badge is
   required. **Any number of zones are watched at the same time**, by the browser camera ("Zones: all
   at once", or one chosen zone) and by the cameras on the Cameras page (all zones, or the ones
   chosen for each camera); a person in two zones creates an event for each.
9. **🎞 Video clip of every event**: about **5 s before and 10 s after the entry**, recorded by the
   browser camera and by every camera on the Cameras page (about 8 pictures per second, 640 px wide,
   with the zones and people boxes). Review Event plays it above the two pictures: play / pause, a
   timeline with the moment of the entry marked in red, slow motion (¼×, ½×), and **⬇ Video** to
   download it as an MP4. Clips are encrypted like the pictures and deleted with their event; the
   clip appears about 10 s after the entry.
10. **Decision recorded**, then **Recently Resolved – Latest 5** and the full **Decision History**:
   search (event, zone, camera, officer, reason), dates from / to, zone, camera, AI recommendation,
   final decision, officer, "overridden only" and "with video". The filters stay while you open an
   event (click a row) and come back. Exports (CSV/JSON) contain the decisions shown. Admins also get
   the full audit log.
11. **📊 Statistics** (chief of security and admins), for today, 7, 30 or 90 days: entries, escalations,
   events waiting, median response time (event → decision), how often officers agreed with the AI;
   entries per day by AI recommendation (hover for details, or "Show as table"), by zone, by camera,
   by hour of the day, and each officer's decisions, response time and overrides.
12. **📄 Daily report** (on the Statistics page): a one-page summary of a day for shift handover
   (entries, decisions, escalations with who decided, zones, cameras, camera problems, work-time
   switches). **Open · print / PDF** shows it as a printable page (the browser's "Save as PDF");
   **Send on WhatsApp** sends it to the WhatsApp phones; it can be sent automatically every day at a
   set time (the previous day's report, once). Camera problems (a camera that stops, or stops
   answering) are recorded for the report as they happen.
13. **🗺 Floor plan** (Cameras page → Floor plan): upload a plan of the building (PNG/JPEG) and drag
   the cameras and zones onto it (admins and chief). A place pulses **red** for 2 minutes after
   someone enters it and shows how many of its events are waiting; click it to see its last event,
   **Review latest →**, or the camera's live view. The plan picture is stored encrypted.
14. **Settings** (admins only, FR1): draw each restricted zone on a camera image and set its opening hours, whether a badge is required, the response for animals, and how long data is kept. Every change is validated and logged with who made it and when.

---

## 6. Security and privacy

| Requirement | How |
|---|---|
| Roles | **Security officer** reviews events; **chief of security** also switches work time and adds, changes, starts and stops cameras; **admin** also edits zones, timings, phone alerts and sees the audit log. `python -m nexguard.server --add-user NAME --role officer|chief|admin`; initial accounts officer1, chief1, admin (passwords generated or supplied through environment variables) |
| Login & permissions (NFR5) | Every API call and image needs a session; passwords hashed with PBKDF2 (200 000 rounds); HttpOnly SameSite cookies; audit log and retention are admin-only |
| Password guessing (NFR5) | After 5 wrong passwords for one account (or 20 from one computer) in 5 minutes, logins are refused for 5 minutes (HTTP 429). Unknown usernames take as long to reject as wrong passwords, so they cannot be discovered by timing |
| Account changes (NFR5) | Every request re-checks the account: removing a user, changing their role or changing their password takes effect immediately, not when the session expires. `config/users.json` is written atomically and readable only by its owner |
| Browser hardening | Responses carry `X-Content-Type-Options`, `X-Frame-Options: DENY` / `frame-ancestors 'none'` (no clickjacking), `Referrer-Policy: no-referrer`; API responses are never cached |
| Input validation | Events submitted to the API are checked: safe id (it becomes a file name), ISO time, confidence 0–1, text lengths, and the snapshot must be a real JPEG of at most 2 MB |
| Encryption at rest (NFR6) | Events, decisions and snapshots are encrypted with Fernet (AES + HMAC). The key is `data/secret.key`, so keep it private and back it up |
| Encryption in transit (NFR6) | `python -m nexguard.server --https` → https://localhost:8443 with a self-signed certificate (use a real certificate in production) |
| Audit trail (NFR8) | `data/decisions.log` is append-only and records reviewer, role, time, AI recommendation, final decision, override reason and second guard. A resolved event cannot be changed, even when two officers decide at the same moment (the second gets "already resolved by …"). A record that cannot be decrypted (wrong key, damaged or tampered) is reported as a warning instead of being skipped silently. Password changes are logged in `data/accounts.log` and shown in the admin audit log |
| Retention (NFR9) | `retention_days` in `config/config.json` (default 30). Older events, decisions and snapshots are deleted every hour |
| No face recognition (FR4) | Only object categories are used. Optional `--blur-people` |
| Phone alerts | Off until set up. When on, event snapshots go to Meta's WhatsApp servers; switch off "Include the entry picture" in Settings → Alerts to send text only. Officers' phone numbers and the token are shown to admins only; `config/whatsapp.json` is readable only by its owner |
| Camera addresses | `config/cameras.json` is not in git and readable only by its owner; the dashboard shows addresses with the password replaced by ••• and keeps the saved password when a camera is edited |

---

## 7. Tests and evaluation

```bash
python -m pytest tests -v                 # rules, detector pipeline, live streams, login, lockout,
                                          #   encryption, storage, audit, settings and retention
(cd dashboard && npm ci && npm test)      # browser detection: tracking, zone rules, camera pacing
python scripts/evaluate_agent.py          # NFR1 / NFR3 / NFR4 on 20 labelled cases
python scripts/evaluate_crossings.py my_labels.csv  # NFR2: supply your own labelled, consented videos
```

On GitHub, `.github/workflows/tests.yml` runs the Python suite, the agent evaluation, and dashboard checks on push or pull request. The labelled video evaluation is run separately.

**Be careful with the evaluation numbers.** The 20 labelled cases were written together with the rules, and evaluate the recommendation function under fixed fixture rules, not the full detector. They are regression checks rather than independent evidence of real-world accuracy. For your report, have teammates write **independent** cases in
the same CSV format (`tests/fixtures/labelled_cases.csv`). For **NFR2**, record campus clips,
count the crossings by hand, list them like `tests/fixtures/crossing_labels_example.csv`, and run
`evaluate_crossings.py`. The example CSV is a template: supply your own consented clip, match the zone in `config/config.json`, and enter your actual manual count. The original street clip is intentionally excluded from the public submission. A single clip is not enough evidence for NFR2.

---

## 8. Changing the dashboard

```bash
cd dashboard
npm install
npm run dev        # http://localhost:5173 (forwards /api to the server on port 8888)
npm run build      # updates dashboard/dist, which the server serves
```


---

## 9. Known limitations

- Camera models can still mistake a phone for a person when they do not produce a separate
  `cell phone` detection; validating with representative camera footage is recommended.
- Access records are a JSON file that simulates the university's access-control system.
- The usability study used participants related to the target group, not campus security
  officers, so NFR7 is not yet validated (see the Usability Study Report).
- Sessions and failed-login counters are kept in memory: restarting the server logs everyone out
  and resets lockouts.
- A lockout also blocks the real user of that account for 5 minutes (someone guessing can lock it).
  This is the usual trade-off; an admin can't unlock it early except by restarting the server.
- The built-in HTTPS uses a self-signed `localhost` certificate, so it doesn't send HSTS (that would
  affect every other site on `localhost`). In production, put NexGuard behind a reverse proxy with a
  real certificate and enable HSTS there.
- On a laptop without a graphics card, YOLO may analyse fewer frames per second, depending on hardware, model and `--imgsz`. Live mode skips stale frames, so it stays real-time but may miss very
  fast movements. Below about 3 analysed frames per second, a person who is inside a narrow zone
  for less than half a second can be seen inside only once, and one frame is never an entry.


## 10. Milestone testing notes

- On Windows, start `start_demo.bat` for the browser demo (or `start.bat` for the full Python detector), visit http://localhost:8888 and sign in. On first launch, privately save the generated passwords printed in the terminal.
- The default demo configuration uses the right half of the camera frame as a restricted zone, permitted hours 08:00–18:00 and an empty synthetic access log. Work time is disabled. Adjust the zone to the room before recording. An uncertain observation may legitimately produce Request Confirmation rather than Escalate.
- For the live test, use Chrome or Edge on localhost. In Settings (admin), configure the restricted zone using a camera picture and turn off Work time if it would suppress alerts. Use only consenting participants and synthetic authorization records.
- In Live Detection, select **Use my camera** (or **Analyse a video**). Begin outside the marked zone, then cross into it and remain visible for several seconds.
- Open **Events to Review**, inspect evidence and the recommendation, then accept or override it. If escalation is selected, confirm it explicitly. Use in-app notifications only unless a consented test recipient has been configured.
- Open **Decision History** and verify the final decision. For an override, enter a reason.
- Tests: `python -m pytest tests -q` from the repository root. The test credentials in the automated test code are synthetic, isolated fixtures, not deployed accounts.
- The AI model detects people; recommendation logic is deterministic and uses simulated badge records, not the live university access system.
- External alerts are disabled by default; keep them disabled for the course demonstration. Do not use production camera URLs or genuine access records.
- See `TESTING.md` for test commands and a step-by-step recorded-demo plan.

## 11. Team

**SE Wizards — Software Engineering & Agile, Al Akhawayn University**

- Abdelali Abalil
- Abderrahman Aitali
- Malak Baddi
- Mohamed Taha Mediouni
- Younes Bih

Instructor: Dr. Hoda Khalafalla

High-fidelity prototype: https://jade-print-96604041.figma.site

Repository: https://github.com/m4lak-b/NexGuard
