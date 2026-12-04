# Changelog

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
