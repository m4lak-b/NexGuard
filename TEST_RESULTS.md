# Implementation & Testing — verification record

**Date:** 4 December 2026. **Scope:** this release, tested in the local analysis environment.

| Check | Observed result |
|---|---|
| `python -m pytest tests -q` | 140 passed (17.11 s), 0 failed |
| `python scripts/evaluate_agent.py` | 20/20 labelled recommendations; 6/6 uncertain cases handled with Request Confirmation |
| Local API smoke check | Health 200; dashboard HTML 200; bundled YOLO ONNX model 200 (10,674,157 bytes); unauthenticated events 401; officer login 200 |
| Synthetic after-hours person observation | API created event, recommended Escalate (201); officer confirmed (200); saved event resolved with final decision Escalate |

The recommendation evaluation uses the supplied labelled cases with fixed fixture rules; it is not an independent real-world detection accuracy measurement. The synthetic API smoke check exercises the real backend decision and storage paths, not webcam inference. No browser UI or webcam run was verified here because local browser navigation was blocked by the environment. The frontend automated test command and CI configuration are provided, but frontend checks were not executed here. Public deployment and a recorded demo must be verified by the team before submission.
