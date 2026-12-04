# Implementation & Testing submission — 2026-12-04

- First-run account passwords are generated or configured via environment variables; test-only credentials remain isolated in fixtures.
- Removed private runtime data, camera/account files, local keys, local virtual environment and the original street footage from the public release.
- Standardized the shipped demo zone and empty synthetic badge records; added a lightweight Windows demo launcher.
- Made the labelled recommendation evaluation independent of edited live zones and added an exit status for failing evaluation targets.
- Added testing notes and course/team documentation. Core detector and officer decision logic remain unchanged.

# Changelog

## 1.5.0 – 30 November 2026: time in zone, two snapshots, several cameras, desktop and WhatsApp alerts

Tests: 139 Python (was 110), 28 dashboard (was 20).

- **🎞 Event video clips**: 5 s before to 10 s after each entry, from the browser camera and from
  the cameras of the Cameras page (≈8 pictures/s, 640 px, with zones and boxes), encrypted and
  deleted with the event. Played in Review Event (timeline with the entry marked, slow motion) and
  downloadable as MP4 (`GET /api/clips/{id}?format=mp4`). New `nexguard/clips.py`; browser clips are
  sent to `POST /api/events/{id}/clip`. The dashboard refreshes when a clip arrives.
- **Decision History search and filters**: text, dates, zone, camera, AI recommendation, final
  decision, officer, overridden only, with video; rows open the event; exports follow the filters.
- **📊 Statistics page** (chief and admins): key figures, entries per day by AI recommendation, by
  zone, camera and hour, officers' decisions and response times; today / 7 / 30 / 90 days.
- **📄 Daily report**: printable page (Save as PDF), sent on WhatsApp by hand or every day at a set
  time (`/api/reports/daily`, `/api/reports/daily/page`, `/api/reports/daily/send`,
  `/api/reports/schedule`). New `nexguard/report.py`. Camera problems are now logged
  (`camera_problem` in the audit log) for the report.
- **🗺 Floor plan** (Cameras page): building plan with draggable camera and zone markers that pulse
  red after an entry and show the events waiting (`/api/floorplan`, picture stored encrypted).

- **Fix: no alerts during work time for staff.** While 👷 work time is active, people in the zones
  are no longer reported when it is outside the zone's own permitted hours (work time 08:00–23:00
  with a zone open 08:00–18:00 alerted at 19:00). After work hours the zone's hours and badge rule
  apply again. New per-zone switch **👷 During work time** (`work_time_allowed`, on by default):
  switched off, the zone stays watched during work time (e.g. a door no one may go through).

- **📺 Video wall in Live Detection**: one screen per camera watched by NexGuard, with its people
  boxes and zones, name, location, LIVE / STARTING / PROBLEM, and its number of events. The grid
  follows the number of cameras (1 → full width, 2 → side by side, 3–4 → 2×2, 5–9 → 3 columns,
  more → 4); click a screen to enlarge it. A screen turns red for 20 s after someone enters a zone,
  and says so when its camera stops answering. Cameras that are off are listed above the wall with
  a ▶ button (admins and chiefs). Each detector writes its latest picture (encrypted, only the
  last one, ≈5 per second, at most 960 px wide) only while someone is looking at it; the dashboard
  fetches it from `GET /api/cameras/{id}/frame`. The picture is deleted when the camera stops. The
  browser's own camera stays below the wall.

- **🚪 Door zones**, next to area zones: a door is drawn as the 4 corners of its frame (the top of
  the door and the threshold on the floor). Someone going through the door (feet on the threshold
  or beyond it, between the posts, at the size of a person at the door) is reported; someone walking
  past in front of it (feet closer to the camera, taller than the door) is not. Areas and doors work
  together on the same picture, in the browser and in the Python detector (same rule), and use the
  same allowed hours, badge rule, time in zone and alerts. Settings: **＋ Add an area** /
  **🚪 Add a door**, and an Area / Door switch for each zone; doors are drawn as a frame with a thick
  threshold line. `"kind": "door"` in `config.json` (zones without it are areas).

- **📹 Cameras page**: admins and the chief of security add, edit and remove cameras (name,
  location, a network security camera address or a camera of this computer, the zones it watches,
  live window on/off) and start or stop each one. **Several cameras are watched at the same time**,
  each by its own `nexguard.detector` process (`--camera-id`, `--camera-name`, `--zones`); cameras
  that were watching start again after a server restart. One camera can't be watched twice. Each
  card shows its state, since when and by whom, its events and problems in plain words. Officers see
  the list. Events carry the camera's name (`camera`), shown in Events to Review, Review Event,
  Decision History, the CSV export and phone alerts; browser events use the browser camera's name.
  API: `GET/POST /api/cameras`, `PUT/DELETE /api/cameras/{id}`, `POST /api/cameras/{id}/start|stop`
  (replaces `/api/detector`). Kept in `config/cameras.json` (not in git); passwords in addresses are
  never shown and are kept when a camera is edited. All changes are in the audit log.

- **Time in zone**: after an entry is reported, the person is followed while they stay. The browser
  camera and the Python detector send the time in zone every 5 s and when the person leaves
  (`POST /api/events/{id}/stay`; the detector writes it directly), so Events to Review and Review
  Event show "42 s (still inside)", "1 min 05 s" or "at least 12 s (camera stopped)". The live view
  shows ⏱ on the person's label.
- **Long stays are escalated**: a person still inside after `stay_escalate_seconds` (60 s, 0 = off)
  makes the event **Escalate**; the reason says how long they stayed and what was recommended at
  first. The server applies it while the event is undecided (a decided event keeps what the officer
  saw), and the decision log records the raised recommendation, so accepting it is not an override.
  Walking through a zone by mistake and staying in it are different situations.
- **Two snapshots per event**: ① when the person enters, ② `second_snapshot_seconds` (2 s) later
  while they are inside, or as they leave if they leave sooner. Both are shown in Events to Review and
  Review Event, encrypted like the first, and deleted with the event.
- **🖥 Desktop alerts** (header button, per browser): a system notification for each new event,
  each escalation and each reminder while NexGuard is in another tab or app. Clicking it opens the
  event.
- **💬 WhatsApp alerts (optional)**, with Meta's WhatsApp Cloud API: the admin pastes the Phone
  number ID and access token and adds the officers' phones in Settings → Alerts; NexGuard checks them
  and sends each phone a test message (result per phone). The server then sends a message with the
  entry snapshot for each new event, a message when an event is escalated, and reminders. Optional
  approved message template for phones that did not write in the last 24 hours. Kept in
  `config/whatsapp.json` (not in git); phone numbers and token details are shown to admins only.
  (Replaces the Telegram alerts of the first 1.5.0 builds.)
- **🪞 Mirror view**: the computer's own camera is shown like a mirror (FaceTime, Photo Booth): your
  right hand is on the right of the picture, not the left. Security cameras, other cameras and video
  files stay as filmed. The picture is flipped before the AI analyses it, so boxes, zone, snapshots
  and the zone editor all match. Browser: chosen automatically from the camera's name, with a
  **🪞 Mirror** switch remembered per camera. Python detector: on for `--source 0`, `--mirror on|off`.
- **Chief of security** rank (`--role chief`; initial account chief1 (password now generated or configured through the environment), added once when no
  chief exists). Admins and chiefs switch **👷 Work time**, from the header or from the new Work time
  card in Settings (with who changed it last); officers can't. Chiefs see Work time and Alerts in
  Settings; zones and timings stay admin-only.
- **No code in the app**: the Python command card, the demo-password banner and every command or
  file name shown to users are gone. Phone alerts are connected in Settings → Alerts, and the time-in-zone and reminder timings are set in Settings.
- **Work hours for 👷 Work time**: start, end and days (night shifts too) in a Work time panel in
  Settings, plus the ON/OFF switch, which works at any moment, also during work hours. Work time is
  active only when switched on and inside its hours (`work_time` in `config.json`; older configs with
  `work_time_mode` keep working). The header shows the live date and time (30/11/2026 15:47) and
  "Work time: ON until 17:00"; the panel says when it is active or when it starts next.
- **Settings**: one **💾 Save changes** bar at the top, which stays visible while scrolling and saves
  the work hours and (admins) zones, timings and cleanup. Dates are shown day/month/year.
- **Several zones at once in the browser camera**: every zone is watched at the same time (before,
  only the zone chosen in the list), each drawn in its own colour with its name; a person in two
  zones creates an event for each, with separate time in zone and cooldown. "Zone: … only" still
  watches one. The Python detector already watched every zone. The zone zoom covers all zones.
- **New zone editor**: all zones on one camera picture (📷 take a picture or upload one), drag
  corners, move a whole zone, ＋ to add a corner, double-click to remove one, or draw a new shape;
  zone list with colours and rules; name, allowed hours (or all day) and a badge switch. A shape whose
  sides would cross goes back, and Save refuses zones without a name or with a broken shape. The zone
  ID and the animal setting are no longer shown (people only). The camera picture is only kept while
  Settings is open (✕ Remove picture to drop it): it is never saved, and the editor no longer shows
  old event pictures; a picture remembered by the earlier version is deleted.
- **No more browser pop-ups**: 👷 Work time switches at once (no question); clearing events, turning
  off phone alerts and signing out (🛡️ NexGuard logo → login screen) ask in NexGuard's own dialog;
  errors appear as messages at the top of the page; deleting a zone in Settings asks nothing (it only
  applies on 💾 Save changes).
- **One AI: YOLO11n.** COCO-SSD is removed (code, model choice and the
  `@tensorflow-models/coco-ssd` package). Browsers without WebGPU run YOLO11n on the processor
  (WebAssembly; ~7 analyses a second on an M1 Pro, same people found) instead of falling back to
  another model. TensorFlow.js stays for body outlines only.
- **Product look**: footer "NexGuard 1.5 · © 2026 NexGuard", tab icon, a one-line header with an account menu (Change password, Log out), a LIVE
  badge instead of frame-rate figures (they show when pointing at it), and product wording ("Live
  camera", "Analyse a video", "Detection ready"); model names are no longer shown.
- **New look**: refreshed design across the app (header gradient, softer cards with borders, rounded
  inputs with a focus ring, buttons with hover and press states, table row highlight, badges with a
  coloured dot, custom drop-downs). The Alerts panel is two cards, Desktop alerts with an on/off
  switch and Phone alerts with numbered set-up steps, a show/hide token field and a picture switch.
  Events to Review shows "Person" and a compact "Review →" button.
- **Instant settings**: the event push (`/api/events/stream`) also tells dashboards when
  `config.json` changes, so turning 👷 Work time on or off shows in every browser at once (it took up
  to 30 s). New events already arrived instantly through this push.

## 1.4.0 – 27 November 2026: test with this computer's camera, in any browser

Tests: 108 Python (was 105), 13 dashboard (the dashboard suite had been removed).

### Browser detection is back, as a camera test
The Live Detection page has a **📷 Use my camera** button again (and **🎞 Test with a video file**),
next to the instructions for the Python detector. The browser runs the AI and draws the boxes; the
**server now decides the response** for browser events with `decision_engine.py` (same rules and
access records as the Python detector). Before, the browser had its own copy of the rules. A browser
event for an authorized entry (valid badge) is answered `{"reported": false}` and not stored.

### "It only detects for a moment, then it disappears"
To skip pictures it had already analysed, the live view compared each picture's timestamp
(`requestVideoFrameCallback` → `mediaTime`). For a webcam, some browsers (Safari in particular) report
the same timestamp every time, or stop reporting pictures. Detection then analysed one picture and
waited forever: the box showed for half a second and never came back. Now:
- new pictures are **counted**, not compared by timestamp;
- when the browser reports no picture for 250 ms, every pass is analysed anyway, so detection
  can't stall (`FrameGate` in `dashboard/src/browserDetection.ts`);
- boxes stay on screen for 3 analysis intervals (at least 0.5 s, at most 3 s) instead of a fixed
  0.5 s after the picture was taken, so they no longer blink on computers where the AI is slow.

Checked in Chrome with a camera clip for 20 s each, with the browser reporting pictures normally,
reporting one picture and then none, reporting timestamp 0, and not reporting at all: boxes on
screen the whole time in every case (2–3 people, AI 15–30 fps), and events saved with snapshots.
Safari itself could not be automated here; please try it there.

### After the first test (same day)
- **"NOT saved, the server could not be reached"**: the server running then had been started before
  this update and rejected the new events as incomplete (HTTP 422). The dashboard now also sends the
  fields older servers need, and shows the server's real answer (not running, logged out, or its
  error message) instead of always "could not be reached".
- **People and non-human things**: all 80 COCO classes are recognised and drawn by kind: person
  (blue), animal (orange), vehicle (purple), other object (grey, can be hidden), with counters for each.
  Only people create events. A phone held up to the camera is now shown as a phone.
- **AI speed**: a choice between Accurate (mobilenet_v2, ~27 ms a picture on an M1 Pro, up to ~35 fps)
  and Fast (lite_mobilenet_v2, ~18 ms, up to ~60 fps, 217 instead of 248 people found over 120 frames
  of the demo clip). The camera is asked for 60 pictures a second; the status line shows the camera's
  real rate. The "AI … fps" figure sometimes showed 0 while the AI was working; fixed.
- **Alerts need 3 frames**: `confirm_seconds` is now 0 in `config.json`, so the 2-frame shortcut is off
  and an entry needs 3 analysed frames in the zone (Python and browser). 0 now means "off".
- **Clear events to review** (admins): deletes undecided events and their snapshots, keeps decided
  ones, and is recorded in the audit log (`POST /api/admin/events/clear-review`).

Tests: 108 Python, 13 dashboard.

### Later the same day
- **Body shapes**: "Show body shape" (on by default) outlines each person's body instead of only a
  box. MediaPipe Selfie Segmentation (256×256, shipped in `dashboard/public/models`) runs on a square
  cut around each person box (up to 6 people, all in one batch), so distant people get the same detail
  as close ones and each person gets their own outline. Outlines are refreshed at most every 60 ms and
  follow the gliding box in between; snapshots include them. The zone rule still uses the box.
  Cost on an M1 Pro with 3 people: at most 23 analyses a second (30 without shapes, 19 when refreshed on
  every analysis).
- Only the "People in view" counter is shown. The clear button explains when the server must be
  restarted (old server: HTTP 404/405).

- **YOLO11n in the browser** (now the default AI): the Python detector's model, exported to ONNX
  (640×384 input) and run with onnxruntime-web on WebGPU. Measured on the 135 pictures of the demo clip
  (full and 2× zoomed), against YOLO11x at 1280 px as the reference (419 people):

  | AI in the browser | People found | Closer people found | Wrong boxes | Time per picture (M1 Pro) |
  |---|---|---|---|---|
  | YOLO11n (WebGPU) | 88.0% | 97.8% | 0.9% | 18 ms |
  | COCO-SSD mobilenet_v2 (before) | 51.2% | 47.3% | 0% | 34 ms |
  | COCO-SSD lite | 50.6% | 46.2% | 0% | 22 ms |

  The reference is also a YOLO model, which favours YOLO11n somewhat; the gap is too large for that to
  explain it. Live, the AI reaches ~60 analyses a second (~40 with body shapes on), against ~30 (~23)
  with COCO-SSD. Without WebGPU the camera falls back to COCO-SSD with a note. The server now sends
  `.wasm` and `.onnx` files with the right types on every system.

- **👷 Work time** button (admins): while on, people in a zone during its permitted hours are not
  reported (employees at work), badge or not; after hours they still are. Stored as `work_time_mode`
  in `config.json`, so the Python detector picks it up without a restart; `PUT /api/admin/work-time`;
  each switch is in the audit log; a banner shows it to every user. A browser event that isn't
  reported now says why (work time, or authorized entry).
- **Reminders**: a pending event untreated after 5 minutes (`reminder_minutes`) shows a ⏰ card with a
  chime and "(⏰ n)" in the tab title, again every 5 minutes until it is decided or put on hold. Events
  now include `recordedAt` (when the server stored them).
- `test_server_decides_browser_event_response` read the zone name from the shipped config instead of
  expecting "Server Room" (the zone had been renamed in Settings).

- **People only, and fewer people missed in the zone**: the browser and the Python detector look
  for people only (the phone class stays to remove phone-shaped false "people"); "Show other
  objects" is gone. YOLO in the browser starts following a person at score 0.25 (was 0.35) and
  analyses the restricted zone a second time, enlarged, when it covers under 45% of the picture.
  Measured on 270 pictures of the demo clip (normal, darkened with noise, people at half size),
  YOLO11x as the reference, people in a test zone:

  | Setting | Normal | Night | Far | "People" in the zone that aren't |
  |---|---|---|---|---|
  | Before (0.35) | 85.4% | 92.0% | 74.3% | 10 |
  | 0.25 + zone zoom | 92.7% | 96.9% | 88.1% | 24 |

  Through the tracker and the 3-frame rule, every person who entered was alerted (12/12; before 11/12,
  the miss being a distant person), and no alert was on something that isn't a person; the extra
  wrong boxes are single pictures that never reach 3. Brightening dark pictures before the AI was
  tried and did not help (YOLO already copes with dark pictures), so it was left out.

Tests: 110 Python, 20 dashboard.

### Other
- On a Mac, the built-in camera is chosen rather than a nearby iPhone (Continuity Camera); a camera
  list appears when there are several. Clear messages for a refused, missing or busy camera, and for
  pages opened over `http://` from another computer.
- The same person in the same zone alerts at most once in `alert_cooldown_seconds` (300 s), as in
  the Python detector.
- The browser code is in three new files instead of the main dashboard file: `browserDetection.ts`
  (tracking, zone rules, pacing), `cocoSsd.ts` (AI model), `CameraMonitor.tsx` (camera panel).

## 1.3.0 – 27 November 2026: every person in the zone is reported; smooth 60 fps live view

Tests: 103 Python (was 100), 56 dashboard (was 50).

### "It is not notified"
In the webcam test of 27 November, a person close to the camera covered part of "New zone 2" and
no event was created. Two rules caused this:
- **Only the feet, or half of the body, counted.** The feet point (bottom-centre of the box) was
  below and to the right of the zone, and about 28% of the box was in it, less than the 50% needed.
  A person is now in the zone when their feet are, or when at least **20%** of their box is
  (`zone_overlap` in `config.json`; 0 = feet only). Someone walking in front of a thin doorway floor
  strip covers less than that (about 16% in the test) and is still not reported.
- **People first seen inside the zone were never reported.** That covers people already there
  when monitoring starts, and people the model only notices once they are inside (common with the
  browser model). They are now reported once, marked "first seen already inside the zone", so the
  response is **Request Confirmation** (rule R1) and an officer checks the snapshot. The live warm-up
  is now 0 s (`warmup_seconds`); set it to e.g. 5 to ignore people present when a camera starts.
- So that a person the browser model loses for a moment isn't reported again when it finds them,
  a new box at the same spot within about 2 s continues the lost person (same ID).

Measured on the demo clip, Server Room zone:

| | Before | After |
|---|---|---|
| Browser, real model in Chrome, normal computer | 2/3 | **3/3** |
| Browser, CPU 10× slower | 2/3 (video slowed to 0.75×) | **3/3** (normal speed) |
| Browser, CPU 20× slower | 2/3 (video slowed to 0.35–0.5×) | 2/3 (normal speed) |
| Browser tracking logic on the browser model's boxes, every frame / every 2nd frame | 2/3, 2/3 | **3/3, 3/3** |
| Python (YOLO), `evaluate_crossings.py` | 3/3 | 3/3, no false alarms |

With both zones of `config.json` active, the Python detector now also reports the 2 people standing
in "New zone 2" (the left strip) at the start of the clip, as Request Confirmation. Before, they were
background.

### Live view: 60 fps, boxes follow people
- **The page froze while the model worked.** COCO-SSD reads its results with `dataSync()`, which
  blocks the page for most of each ~27 ms analysis. In a test with detection running non-stop, the
  page could redraw **0** times a second. The dashboard now runs the same model and reads the results
  without blocking (same detections on all 90 demo frames), and the page redraws at **60 fps** while
  the AI analyses about 35 pictures a second (on this Mac).
- **Boxes jumped from analysis to analysis** and disappeared when the model missed a picture. The
  video overlay is now drawn on every screen refresh; each box glides to where the model last saw
  the person, moved on by their walking speed, and stays for half a second if the model misses them.
- **Uploaded videos were slowed down** on slower computers (shown as "video slowed to 0.5×"). Videos
  now always play at normal speed; the AI analyses as many pictures as it can.
- The status line shows both rates: "display 60 fps · AI 30 fps". The webcam is asked for HD
  (1280×720) at up to 60 fps; most webcams give 30, and every new picture is analysed.

Checked in Chrome with the real model, on the demo clip uploaded as a video and played as a webcam
(Chrome's test camera): display 60 fps, AI 15 fps (every picture of the 15 fps clip), 3 events with
correct snapshots, no errors.

### For the SRD
FR3 speaks of a crossing from outside to inside. The system now also reports people first seen
inside the zone, as "Request Confirmation" (R1 already lists "object first seen already inside the
zone" as insufficient evidence). Consider adding to FR3: "A person first observed inside the zone is
reported once for confirmation."

## 1.2.0 – 26 November 2026: more reliable detection and snapshots

The decision rules and the officer workflow are unchanged. Tests: 100 Python (was 84),
50 dashboard (was 32).

### Why detection "didn't work all the time"
Measured on the demo clip (3 people enter the zone), analysing fewer frames per second as a slower
computer or a live stream does:

| Frames analysed per second | Python detector before → after | Browser tracking logic on the same boxes, before → after |
|---|---|---|
| 15 (every frame) | 3/3 → 3/3 | 3/3 → 3/3 |
| 7.5 | **2/3 → 3/3** | **2/3 → 3/3** |

With the real browser model (COCO-SSD in Chrome; slower computers simulated with Chrome's CPU
throttling; 2 runs each):

| Computer | Before | After |
|---|---|---|
| Fast | 3/3, 3/3 (analysing 32–36 times a second a 15 fps video) | 2/3, 2/3 (each picture once) |
| 10× slower | 2/3, 2/3 | 2/3, 2/3 (video slowed to 0.75–0.85×) |
| 20× slower | 2/3, 1/3 | 2/3, 2/3 (video slowed to 0.35–0.5×) |

The browser model sees the third person's feet cross the zone edge only in the clip's last 2 frames
(0.07 s), less than FR3's 3 frames, so the new version doesn't report them at any speed. The old
version's 3/3 on a fast computer came from analysing each of those 2 pictures 2–3 times, which also
lets a single-frame glitch raise an alarm. Now the result is the same on every computer; before, people
were lost as the computer got slower. The Python detector (YOLO) sees that person inside for 4 frames
and reports all 3.

Causes found and fixed:
- **One person was reported again and again.** In a real webcam test, one passer-by standing still
  produced 6 events (the same track 2 and 4 times). Their feet were cut off by the bottom of the
  image, so the box bottom (used as the feet) jumped across the zone edge, and every jump counted as
  leaving and re-entering. A new entry now needs the person to stay outside for 2 s first
  (`reentry_seconds`); someone who really leaves and comes back is still reported again.
- **People close to a webcam were rarely reported.** Their feet were out of the picture, so the box
  bottom, used as the feet, sat below the zone, and they counted only when it happened to flicker up
  into it. When the feet aren't visible, a person now also counts as inside if at least half of
  their box is in the zone. A person standing in front of a doorway floor zone covers only a small
  part of it, so that doesn't trigger.
- **Walking into the picture where the zone is was never reported.** With a zone drawn up to the
  image edge, someone walking in from that edge was "already inside" when first seen, so ignored.
  Coming into view at the image edge now counts as coming from outside (except in the first second,
  so people already in view when monitoring starts stay background).
- **The crossing evaluation counted every zone in the config.** Adding a second zone changed the
  NFR2 score. The label file now says which zone was counted (`zone` column).
- **Entries were counted in frames, not time.** A person had to be inside for 3 *analysed* frames.
  At a few frames per second, someone walking through a doorway zone is inside for only 2, so the
  entry was never reported. Now 2 frames at least 0.1 s apart also confirm an entry
  (`confirm_seconds` in `config.json`). At full frame rate nothing changes: 2 frames 0.04 s apart
  still need a third, so edge noise doesn't cause alarms.
- **A new track ID at the zone edge hid the entry.** When the tracker lost a person and gave them a
  new ID just as they stepped in, the new ID looked "already inside" and was ignored. The new ID now
  continues the history of a person lost nearby in the last 1.5 s (Python), and the browser tracker
  predicts where each person is heading and matches nearby boxes when boxes stop overlapping.
- **The browser model's scores flicker.** COCO-SSD scored a quarter of the real person detections
  in the demo clip below the 0.35 threshold, so people kept disappearing. Weaker detections (down to
  0.2) now keep a person who is already tracked; a new person still needs 0.35, and weak scores don't
  lower the reported confidence.
- **The same picture was counted more than once.** A fast computer analysed each video frame 2–3
  times, so "3 frames" could be 1 real frame. Unchanged pictures are now skipped (also saves CPU).
- **Uploaded videos played faster than they could be analysed.** On a slow computer the video now
  slows down automatically (shown next to the frame rate) so about 15 frames are analysed per second
  of video, like the Python detector, which analyses every frame of a file.
- **Videos the browser can't play were silently ignored.** The demo clip and every `--save-video`
  file used MPEG-4 Part 2, which no browser plays; Play just stayed grey. The page now explains the
  problem, `--save-video` writes H.264 (`.mp4`) or VP8 (`.webm`), and the demo clip was re-encoded to
  H.264 (detections unchanged: 3/3, same frames).
- **Background tabs.** Browsers stop animation frames in hidden tabs, which stopped detection. It now
  keeps running there (more slowly) and the page warns afterwards that entries may have been missed.

### Snapshots
- **The person was hard to see.** The person's box and the zone were both red, and the label
  disappeared when the box touched the top of the image (it was drawn above, outside the picture).
  People are now in a thick blue box with a label like `#2 person 81%`, drawn inside the box when
  there's no room above. Python snapshots now have the same label and the zone name.
- **The box didn't match the picture.** Detection takes time; the snapshot was taken from the video
  *after* detection finished, so on a slow computer the person had moved or left. The analysed
  frame is now copied first, and the snapshot is made from that same frame.
- **A failing snapshot lost the event.** Any error while making the picture stopped the detection
  loop. Now the event is kept (without a picture) and detection continues.
- **Large videos couldn't be saved.** Full-resolution snapshots from 4K video could exceed the 2 MB
  upload limit. Snapshots are now at most 1280 px wide.
- **Privacy blur (browser) did nothing in some browsers** (canvas blur filters aren't supported
  everywhere). People are now pixelated, which works in every browser.
- **Privacy blur (Python) missed people.** With `--blur-people`, a snapshot could show a person
  who appeared later in the same frame's list unblurred. Everyone is now blurred before any snapshot.
- **One failed thumbnail stayed "unavailable".** Thumbnails now retry twice before giving up.

### Other fixes
- Login lockout no longer stores an entry for every username tried (memory could be filled with
  made-up names); only real failed attempts are kept, and old ones are forgotten.
- `start.sh` / `start.bat` redo an interrupted first install instead of failing on every start;
  `start.bat` now passes options such as `--https` to the server.
- README table "What NexGuard reports" now renders (its separator row had one column too many).
- Unused imports removed (`ruff` reports no problems).

### For the SRD
SRD v2 FR3 defines a confirmed crossing as "ground point inside the zone for 3 frames". The code now
also accepts 2 frames at least 0.1 s apart (see above). Consider updating FR3, for example: "…inside
the zone for 3 consecutive analysed frames, or for at least 0.1 s observed in 2 frames."

## 1.1.0 – 26 November 2026: reliability, security and speed

No change to the decision rules, the four responses or the officer workflow. All earlier tests
still pass. Tests went from 51 to 84 (Python) and from 28 to 32 (dashboard).

### Bugs fixed
- **Detected events could be lost.** The browser numbered events `EVT-<date>-0001`, `-0002`, …
  starting again at 1 after every page reload and in every browser. The server rejects a repeated id
  as a duplicate, and the dashboard ignored the error, so new events silently disappeared. Ids now
  include the time and a random part (`EVT-20261126-221530-a3f9c1`), and any event that fails to
  save is shown in a red warning with a **Retry** button.
- **Two officers could both resolve the same event.** If they clicked at the same moment, both
  decisions were stored. Now the second officer gets "Event already resolved by …".
- **Unsafe event ids.** An id from the browser became a file name without checks, so a crafted
  id such as `../../x` could write a file outside `data/snapshots`. Ids are now validated.
- **Bad snapshot data crashed the request** (HTTP 500). It is now rejected with a clear message.
- **Memory grew forever on live streams.** The detector remembered every person it had ever
  tracked. People who left the view more than 60 s ago are now forgotten.
- **Settings reload was slow or fragile.** Zone changes were checked every 50 frames (up to 10 s
  at a low frame rate), and a mistake in a hand-edited `config.json` stopped the detector. Changes
  now apply within 2 s, and a broken file is reported while the previous settings stay in use.

### Security (NFR5, NFR6, NFR8)
- Account lockout: 5 wrong passwords for one account, or 20 from one computer, within 5 minutes
  → logins refused for 5 minutes, with a clear message in the dashboard.
- An unknown username takes as long to reject as a wrong password, so valid usernames can't be
  discovered by timing.
- Removing a user, changing their role or changing their password takes effect on their very
  next request, instead of when the 8-hour session ends.
- Demo passwords: a warning at server start-up and a banner in the dashboard.
- **Change password** in the dashboard header: checks the current password, requires at least 8
  characters, logs out the user's other sessions, and is recorded in the admin audit log.
- `config/users.json` is written atomically and made readable only by its owner.
- Security headers on every response (no clickjacking, no MIME sniffing, no referrer); API
  responses are never cached by the browser.
- Uploaded events are validated (id, time, confidence, text lengths, snapshot must be a JPEG ≤ 2 MB).
- A record that cannot be decrypted (wrong key, damaged or tampered) is now reported as a
  warning. Before, it was skipped silently.

### Speed
- The dashboard asks for all events every 2 seconds. With 5 000 events and 4 000 decisions, one
  request took **383 ms**; it now takes **42 ms**. The logs are read incrementally (only new lines
  are decrypted), and the event list skips FastAPI's slow generic encoder.
- Zone overlays are drawn with one image copy per frame instead of one per zone.

### Files
- Changed: `nexguard/server.py`, `nexguard/secure_store.py`, `nexguard/detector.py`,
  `dashboard/src/NexGuardDetector.tsx` (and the rebuilt `dashboard/dist`), `README.md`,
  `docs/REQUIREMENTS_TRACEABILITY.md`.
- New tests: `tests/test_secure_store.py`; additions to `tests/test_server.py`,
  `tests/test_detector.py` and `dashboard/tests/logic.test.ts`.
- New data file: `data/accounts.log` (encrypted; password-change records).
