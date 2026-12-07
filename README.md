# 🛡️ NexGuard

**AI security for restricted areas.** NexGuard watches security cameras, recognises **people who
enter a restricted zone or go through a door**, and tells security officers at once, with pictures
and a short video. The AI only **recommends** a response; an officer always makes the final
decision, and every decision is recorded.

No face recognition: NexGuard only knows that *a person* is there, never *who*.

---

## What it does

| | |
|---|---|
| 🎥 **Several cameras at once** | Network security cameras (RTSP / HTTP), USB cameras, an iPhone (Continuity Camera) or the browser's own camera. Live Detection shows every camera on a video wall. |
| 🗺️ **Restricted zones** | Draw areas on the camera picture, each with its own allowed hours and badge rule. |
| 🚪 **Doors, found automatically** | The AI finds the doors in each picture by itself and reports people **going in** or **coming out**, not people walking past. It also sees when a door is **open**, and learns doorways from people's movements. |
| ⏱️ **Smart rules** | Allowed hours, badge swipes (catches tailgating), 👷 work time with *Staff allowed / Badge needed / Watched* per zone, escalation when someone stays too long. |
| 🎞️ **Evidence** | Two pictures and a video clip (5 s before to 10 s after the entry) for every event, encrypted. |
| 🔔 **Alerts** | Dashboard, desktop notifications and **WhatsApp** messages, with reminders while an event waits. |
| 👮 **Human review** | Events to Review → Review Event → decision (accept, override with a reason, escalate with a second guard). |
| 📊 **Reports** | Decision History with search and filters, statistics, a daily report (print / PDF / WhatsApp), a floor plan that lights up where something happens. |
| 🪪 **Staff profiles** | Each person's photo, name, staff ID, badge number and contact, encrypted; a team list for the chief of security. |
| 🔒 **Secure by design** | Roles (officer, chief of security, admin), encrypted data, audit log, a 📜 change log of every set-up change (admin and chief only), automatic deletion after 30 days, HTTPS for other devices. |

---

## Quick start

**You need:** Python 3.9 or newer ([python.org](https://www.python.org/downloads/)), and an internet
connection the first time (to install the libraries and download the AI models).

| Mac / Linux | Windows |
|---|---|
| `./start.sh` | double-click **`start.bat`** |

The first start installs everything (a few minutes), then opens **http://localhost:8888**.

**Demo accounts** (change their passwords before real use: account menu → *Change password*):

| Role | Username | Password | Can |
|---|---|---|---|
| Security officer | `officer1` | `officer123` | review events and decide |
| Chief of security | `chief1` | `chief123` | + work time, cameras, statistics, reports, change log |
| Admin | `admin` | `admin123` | + zones, alerts, timings, audit log |

Add real accounts with `python -m nexguard.server --add-user NAME --role officer|chief|admin`.

### Phones and other computers

```bash
./start.sh --network        # Windows: start.bat --network
```

This computer keeps http://localhost:8888; phones and other computers on the same Wi-Fi open the
**https://** address printed at start-up. The first time, accept the certificate warning
(NexGuard makes its own certificate for this computer).

---

## Using NexGuard

1. **Settings → Restricted zones** (admin): take a picture with the camera, draw the zones (or add
   doors, or let **🔍 Find doors** do it), set each zone's hours and badge rule, **💾 Save changes**.
2. **Cameras** (admin / chief): **＋ Add camera** (network address, or a camera of this computer such
   as an iPhone), choose its zones, **▶ Start watching**. Cameras keep working when the browser is
   closed and start again after a restart.
3. **Live Detection**: every camera on the video wall; a screen turns red when someone enters.
   **Use my camera** also runs detection in the browser.
4. **Events to Review**: open an event, watch the clip, accept the AI's recommendation or choose
   another response.
5. **Settings → Alerts**: desktop notifications (per browser) and WhatsApp (Meta's WhatsApp Cloud
   API: paste the Phone number ID and access token, add the officers' phone numbers).
6. **Change log** (admin / chief, in the sidebar): who changed what and when, with search and filters.
7. **My profile** (everyone: account menu at the bottom left): photo, full name, staff ID, badge
   number, job title, phone and e-mail. The admin and the chief see everyone in **Settings → Team**.

The dashboard has a dark look and a light look: account menu → *Light look* / *Dark look*.

### What gets reported

| Situation | Recommendation |
|---|---|
| Outside the zone's allowed hours | 🚨 **Escalate** |
| A badge was refused just before | 🚨 **Escalate** |
| Allowed hours, but no badge swipe for this person (no badge, tailgating) | 🔔 **Notify** |
| Work time, zone set to *Badge needed*, no valid swipe | 🚨 **Escalate** (possible intruder) |
| Unclear picture (half hidden, low confidence) | ❓ **Request Confirmation** |
| Valid badge, or work time in a zone where staff are allowed | ✅ not reported |
| Still in the zone after 60 s | raised to 🚨 **Escalate** |

Badge swipes come from your access-control system as a JSON file (`data/settings/access_records.json`,
format in `config/access_records.example.json`). Without it, NexGuard asks an officer to confirm.

---

## Running the camera AI from a terminal

The dashboard starts and stops cameras for you. To analyse a recorded video or test a camera by hand:

```bash
source .venv/bin/activate                     # Windows: .venv\Scripts\activate
python -m nexguard.detector --source 0 --show                                   # this computer's camera
python -m nexguard.detector --source rtsp://user:password@192.168.1.20/stream   # a network camera
python -m nexguard.detector --source video.mp4 --start-time 2026-11-25T22:30:00 --show
```

---

## Project structure

```
nexguard/               Python
  server.py             starts the web server: login, roles, HTTPS, and the parts below
  routes/               the API, one file per area: events, admin, cameras, reports, alerts, profile
  accounts.py           users, passwords, demo accounts, login limiter
  api_models.py         the shape of every request the dashboard sends
  tls.py                HTTPS certificate and where the server listens
  detector.py           a camera's main loop (also runs from the terminal)
  pipeline.py           people → zone entries and door passages → recommendation → event
  tracking.py           YOLO11 tracking of people
  geometry.py           zones, doors and boxes in the picture
  doors.py              automatic doors (YOLOE), learned doorways, open / closed
  decision_engine.py    the rules that recommend a response
  detector_control.py   the cameras watched by the server
  secure_store.py       encrypted, append-only storage
  changelog.py          the change log in plain words, from the append-only logs
  notify.py · report.py · clips.py · sources.py   WhatsApp, daily report, video clips, video sources
dashboard/              the web dashboard (React + TypeScript); dashboard/dist is the built version
config/                 the shipped example settings (copied to data/settings on first start)
docs/                   changelog, security guide, third-party licences
tests/                  Python tests · dashboard/tests: dashboard tests
scripts/                evaluation of the rules and of detection accuracy
data/                   made on first start, private, never published: settings, accounts, cameras,
                        events, pictures, clips, staff profiles, encryption key
models/                 AI models, downloaded on first start, not published
```

**Everything private to an installation is in `data/`**, which is never published (`.gitignore`):
the settings, accounts, cameras and WhatsApp details in `data/settings/`, and the events, pictures,
clips, the encryption key `data/secret.key` and the HTTPS key.

---

## Development

```bash
python -m pytest tests                 # Python tests
python scripts/evaluate_agent.py       # decision rules on labelled cases
python scripts/collect_pictures.py --label door   # take test pictures with a camera (then --label nodoor)
python scripts/evaluate_doors.py test_pictures/   # door finding on your own pictures (door_*.jpg / nodoor_*.jpg)
cd dashboard && npm ci && npm test     # dashboard tests
npm run dev                            # dashboard at http://localhost:5173 (uses the server on 8888)
npm run build                          # updates dashboard/dist, which the server serves
```

GitHub Actions runs the tests on every push (`.github/workflows/tests.yml`).

---

## Security and privacy

- Every page and API call needs a login; passwords are hashed (PBKDF2); repeated wrong passwords
  lock the account for a few minutes.
- Events, decisions, pictures and clips are **encrypted at rest** (Fernet, key in `data/secret.key`:
  keep it private and back it up). Data older than 30 days is deleted automatically.
- Officers' decisions and every settings change go to an append-only **audit log**.
- **HTTPS** whenever other devices can reach the dashboard.
- No face recognition; people can be blurred in pictures (`--blur-people`).

See **[docs/SECURITY.md](docs/SECURITY.md)** before using NexGuard for real, and to report a vulnerability.

---

## Known limitations

- Detection needs a reasonably clear view: very dark scenes, crowds and people far away are harder.
- Automatic doors find most doors, not all; missed doors can be drawn by hand or are learned after
  people have used them a few times.
- WhatsApp only reaches phones that wrote to the business number in the last 24 hours, unless an
  approved message template is set (Settings → Alerts → Advanced).
- The HTTPS certificate is self-signed; use one from your organisation for a real deployment.

---

## License

NexGuard is free software under the **[GNU Affero General Public License v3.0](LICENSE)** (AGPL-3.0),
like the Ultralytics YOLO models it uses: you may use, study, change and share it; if you offer it to
others, including as a network service, you must share its source code under the same licence.
Credits and the licences of the libraries and AI models: **[docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md)** · history: **[docs/CHANGELOG.md](docs/CHANGELOG.md)**.
