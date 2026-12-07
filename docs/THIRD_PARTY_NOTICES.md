# Third-party software and AI models

NexGuard is licensed under the **GNU Affero General Public License v3.0** (see [LICENSE](../LICENSE)).
It is built on the following projects, each under its own licence.

## AI models

| Model | Used for | Licence |
|---|---|---|
| **YOLO11n** (Ultralytics), also as `dashboard/public/models/yolo11n.onnx` | finding and tracking people | AGPL-3.0 |
| **YOLOE-11S prompt-free** (Ultralytics), `models/yoloe-11s-seg-pf.pt`, downloaded on first use | finding doors | AGPL-3.0 |
| **MediaPipe Selfie Segmentation** (Google), `dashboard/public/models/selfie-segmentation` | body outlines in the browser | Apache-2.0 |

Ultralytics YOLO models and code are AGPL-3.0: this is why NexGuard is AGPL-3.0 too. Anyone who
offers NexGuard (or a changed version) to others, including over a network, must share its source
code under the same licence. See https://www.ultralytics.com/license.

## Libraries

| Library | Licence |
|---|---|
| Ultralytics (Python) | AGPL-3.0 |
| PyTorch (installed by Ultralytics) | BSD-3-Clause |
| OpenCV | Apache-2.0 |
| NumPy | BSD-3-Clause |
| lap | BSD-2-Clause |
| FastAPI, Pydantic | MIT |
| Uvicorn | BSD-3-Clause |
| cryptography | Apache-2.0 or BSD-3-Clause |
| yt-dlp | Unlicense |
| pytest, HTTPX (tests) | MIT, BSD-3-Clause |
| React, React DOM | MIT |
| ONNX Runtime Web | MIT |
| TensorFlow.js | Apache-2.0 |
| IBM Plex Sans and IBM Plex Mono typefaces (via Fontsource), bundled in `dashboard/dist` | SIL Open Font License 1.1 |
| Vite, esbuild, TypeScript (building the dashboard) | MIT, MIT, Apache-2.0 |

The built dashboard in `dashboard/dist` contains React, ONNX Runtime Web and TensorFlow.js.
