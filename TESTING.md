# NexGuard — Implementation & Testing

## Run on Windows

1. Extract the full repository into a new folder. Install Python 3.11 (64-bit) if necessary.
2. Double-click `start_demo.bat` for the browser demo. The first launch installs the lightweight dependencies and creates the local accounts. For the separate Python YOLO camera process, use `start.bat` instead.
3. Open `http://localhost:8888` in Chrome or Edge. Do not open the raw `dashboard/dist/index.html` file. Use the first-run credentials printed in your own terminal; never share the admin password publicly.
4. Sign in as `admin` to configure the zone if necessary; leave external phone alerts disabled. Then sign in as `officer1` for review. The demo uses an empty synthetic access log. No real university authorization or camera system is connected.

## One-command automated test

From the repository root in a terminal with the virtual environment activated:

```bash
python -m pytest tests -q
```

A targeted deterministic unit-test example:

```bash
python -m pytest tests/test_decisions.py::test_typical_after_hours_no_auth_escalates -v
```

The decision-engine function receives a person-entry event, the restricted zone rules and the synthetic authorization records and returns the expected recommendation. The complete test suite also tests camera tracking, input handling, authentication, role permissions, encrypted storage and the officer decision workflow. These are automated unit and integration tests, not a claim of real-world camera accuracy.

The labelled recommendation evaluation is separate:

```bash
python scripts/evaluate_agent.py
```

To run the browser logic tests, install a supported Node.js version (Node 22 LTS recommended; see the installed Vite version), then:

```bash
cd dashboard
npm ci
npm test
npm run build
```

GitHub Actions is configured to run the backend suite, evaluation and frontend checks on push and pull request. Check the Actions tab for the actual result.

## Manual acceptance test and recorded demo (3–5 minutes)

Use only consenting teammates. Do not record real security footage, real account passwords or third-party notifications. Film a teammate starting outside the zone and entering it; use the browser camera or a consented video file. For a predictable after-hours demonstration, configure a short permitted window that excludes the current test time. The default zone covers the right half of the camera frame, but adjust it to your setup if necessary. Let the person stay fully visible for several seconds. The model may report Request Confirmation if visibility/confidence is insufficient; show that outcome honestly rather than forcing an escalation.

| Time | Show on screen | Explain |
|---|---|---|
| 0:00–0:25 | NexGuard sign-in and dashboard | Campus security problem and restricted-area scope. |
| 0:25–0:55 | Admin settings, zone and permitted hours | Define the boundary and synthetic access context. Leave work time and external notifications off. |
| 0:55–1:45 | Live Detection, Use my camera / Analyse a video | Walk from outside into the zone; show detected person and wait for the actual event. |
| 1:45–2:20 | Events to Review, Review Event | Open the generated event. Explain the recommendation, timestamp, confidence and evidence. |
| 2:20–2:55 | Accept or Choose a different response | Explain human approval; if escalating, confirm explicitly. If overriding, enter a reason. |
| 2:55–3:20 | Decision History | Verify the recorded response and reviewer (if Request Confirmation is selected, resolve the held event first). |
| 3:20–3:50 | Terminal | Run `python -m pytest tests -q` and show the actual result. Explain that unit tests cover deterministic logic. |
| 3:50–4:05 | Closing | The implementation uses AI person detection plus a rule-based recommendation, with human oversight. |

Record the app, not just the Figma prototype. In the Canvas submission, include the actual public or course-accessible recording link or attach the MP4, together with the Figma and GitHub links. If you use a hosted app instead, supply a test officer account privately to the instructor, not a public administrator credential.

## Limits

The access-control integration is simulated. The camera detector's accuracy and latency must be evaluated independently in the target environment. The built-in server is a local demonstration, not a hardened production deployment. The example crossing-label CSV requires a user-supplied consented clip; identifiable street footage is not distributed with this repository.
