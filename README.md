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
| `config/` | `config.json` (zones, hours, thresholds, retention), `access_records.json` (badge swipes) |
| `tests/` | Python tests + labelled evaluation data |
| `scripts/` | `evaluate_agent.py` (NFR1, NFR3, NFR4) and `evaluate_crossings.py` (NFR2) |
| `.github/workflows/` | Runs every test automatically on GitHub |
| `docs/` | PRD, SRD and Usability Study Report (**version 2**, originals in `docs/original/`), `CHANGES_v2.md`, requirements traceability and screenshots |

---

## 2. Quick start

**Needs:** Python 3.10 or newer. Node.js is only needed if you change the dashboard.

### Windows
Double-click **`start.bat`**. It installs everything on first run and opens the dashboard.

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

**Demo accounts** (created on first run, change them before real use):

| User | Password | Role |
|---|---|---|
| `officer1` | `officer123` | officer: review events, make decisions |
| `admin` | `admin123` | admin: everything + full audit log + retention |

```bash
python -m nexguard.server --add-user sara --role officer    # add or change a user (asks for a password)
```

While an account still uses its demo password, the server prints a warning at start-up and the
dashboard shows a banner. Any user can change their own password with **Change password** in the
dashboard header. This logs out their other sessions.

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

Start the dashboard first with `./start.sh` (or `start.bat` on Windows). In a second terminal,
run `./detect.sh --source 0 --show` (or `detect.bat --source 0 --show`). The OpenCV window is the
live webcam reference for your presentation; the dashboard receives the resulting alerts live.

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

### Testing with this computer's camera (no Python detector)

On the dashboard's **Live Detection** page, press **📷 Use my camera** and allow the camera. The AI
(COCO-SSD) runs in the browser: blue boxes follow people live, and a person in the selected zone
creates an event in **Events to Review**, with a snapshot. **🎞 Test with a video file** does the same
with a recorded clip. It works in Safari, Chrome, Edge and Firefox. Things to know:

- Open the dashboard as **http://localhost:8888** on the same computer. Browsers only allow the camera
  on `localhost` or `https://` pages, so `http://192.168.x.x:8888` from another computer will not work
  (start the server with `--https` for that).
- On a Mac, the built-in FaceTime camera is chosen even when an iPhone is nearby (Continuity Camera).
  When there are several cameras, a list appears next to the buttons.
- The AI recognises people and non-human things: animals (orange boxes), vehicles (purple) and other
  objects such as a chair or a phone (grey; "Show other objects" turns them off). Only people create
  events, as in the Python detector. The counters under the video show each kind.
- **AI: Accurate** (default) analyses up to ~35 pictures a second on an M1 Pro; **AI: Fast** up to
  ~60 but finds about 1 person in 8 fewer. The AI can't analyse more pictures than the camera sends:
  most laptop cameras send 30 a second (the status line shows "camera … fps"), and Accurate already
  keeps up with that. Boxes are redrawn at 60 fps in both cases.
- Admins can empty the review queue with **🗑 Clear events to review** (on Events to Review), e.g. after
  testing. It deletes events without a final decision and their snapshots; decided events stay in
  Decision History, and the audit log records who cleared how many.
- The browser only reports what the camera saw. The **server** decides the response (Escalate, Notify,
  …) with the same rules and access records as the Python detector, so the two never disagree.
- The first start downloads the AI model (about 10 s). Without graphics acceleration the AI is slower
  (about one picture a second), and boxes are then held longer between analyses.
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
| Animal or vehicle enters | No event |

Explanations only use supplied facts (zone, time, confidence, records). The system never
identifies a person. A matching access record is only used as an employee/authorization proxy;
the camera does not determine a person's job or identity.

---

## 5. Officer workflow (dashboard)

1. **Events to Review**: queue sorted by severity, coloured badges, a large **Review Event** button.
2. **Review Event**: snapshot, zone, timestamp, access rule, authorization info, AI recommendation and reason.
3. **Accept recommendation** or **Choose a different response** (only responses that differ from the AI's are offered, and a reason is required).
4. *Request Confirmation*: a message explains the event **stays on hold** in the queue until a human confirms a final response.
5. *Escalate*: a confirmation step, with an optional second authorized guard.
6. **Decision recorded**, then **Recently Resolved – Latest 5** and the full **Decision History** (export to CSV/JSON; admins also get the full audit log).
7. **Settings** (admins only, FR1): draw each restricted zone on a camera image and set its opening hours, whether a badge is required, the response for animals, and how long data is kept. Every change is validated and logged with who made it and when.

---

## 6. Security and privacy

| Requirement | How |
|---|---|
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

---

## 7. Tests and evaluation

```bash
python -m pytest tests -v                 # rules, detector pipeline, live streams, login, lockout,
                                          #   encryption, storage, audit, settings and retention
cd dashboard && npm test                  # browser detection: tracking, zone rules, camera pacing
python scripts/evaluate_agent.py          # NFR1 / NFR3 / NFR4 on 20 labelled cases
python scripts/evaluate_crossings.py tests/fixtures/crossing_labels_example.csv   # NFR2 on labelled clips
```

On GitHub, `.github/workflows/tests.yml` runs all of this automatically on every push.

**Be careful with the evaluation numbers.** The 20 labelled cases were written together with
the rules, so 100% is expected. For your report, have teammates write **independent** cases in
the same CSV format (`tests/fixtures/labelled_cases.csv`). For **NFR2**, record campus clips,
count the crossings by hand, list them like `tests/fixtures/crossing_labels_example.csv`, and run
`evaluate_crossings.py`. The included demo clip (3 people entering the zone, counted by eye) scores
3/3. Vehicles no longer create events, so the bus in the clip is not counted. One clip is not
enough evidence for NFR2.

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
- On a laptop without a graphics card, YOLO analyses a few to ~20 frames per second depending on
  the model and `--imgsz`. Live mode skips stale frames, so it stays real-time but may miss very
  fast movements. Below about 3 analysed frames per second, a person who is inside a narrow zone
  for less than half a second can be seen inside only once, and one frame is never an entry.
