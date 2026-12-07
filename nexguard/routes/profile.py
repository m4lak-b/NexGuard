"""My profile: each staff member's photo, full name, staff ID, badge number, job title, phone and
e-mail. Stored encrypted in data/profiles/ (file names don't show who); the photo is cropped,
resized and saved again, which removes its hidden details (location, phone model…)."""
from __future__ import annotations

from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException, Request, Response

from ..accounts import load_users
from ..api_models import ProfileIn

FIELDS = {"full_name": "full name", "staff_id": "staff ID", "badge_number": "badge number",
          "job_title": "job title", "phone": "phone", "email": "e-mail"}
MAX_PHOTO_BYTES = 8_000_000
PHOTO_SIZE = 400


def clean_photo(data: bytes) -> bytes:
    """A square JPEG of the middle of the picture, PHOTO_SIZE pixels, without any metadata."""
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None or min(img.shape[:2]) < 32:
        raise HTTPException(422, "This file is not a picture NexGuard can read (use a JPEG or PNG photo).")
    h, w = img.shape[:2]
    side = min(h, w)
    y, x = (h - side) // 3, (w - side) // 2              # a little higher than the middle: faces
    square = cv2.resize(img[y:y + side, x:x + side], (PHOTO_SIZE, PHOTO_SIZE), interpolation=cv2.INTER_AREA)
    ok, jpeg = cv2.imencode(".jpg", square, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return jpeg.tobytes()


def register(app: FastAPI, ctx) -> None:
    """Adds these routes to the app. `ctx` holds what the parts of the server share (see server.create_app)."""
    store, current_user, high_rank = ctx.store, ctx.current_user, ctx.high_rank

    def log(user: dict, kind: str, **extra):
        store.append("accounts.log", {"type": kind, "username": user["username"],
                                      "changed_at": datetime.now().isoformat(timespec="seconds"), **extra})

    def profile_of(username: str, role: str) -> dict:
        p = store.load_profile(username)
        return {"username": username, "role": role, **{k: p.get(k, "") for k in FIELDS},
                "has_photo": store.load_profile_photo(username) is not None, "updated_at": p.get("updated_at")}

    @app.get("/api/me/profile")
    def my_profile(user: dict = Depends(current_user)):
        return profile_of(user["username"], user["role"])

    @app.put("/api/me/profile")
    def save_my_profile(body: ProfileIn, user: dict = Depends(current_user)):
        old = store.load_profile(user["username"])
        new = body.model_dump()
        changed = [FIELDS[k] for k in FIELDS if old.get(k, "") != new[k]]
        if changed:
            store.save_profile(user["username"], {**new, "updated_at": datetime.now().isoformat(timespec="seconds")})
            log(user, "profile_changed", fields=changed)            # which fields, never their values
        return profile_of(user["username"], user["role"])

    @app.put("/api/me/photo")
    async def save_my_photo(request: Request, user: dict = Depends(current_user)):
        data = await request.body()
        if not data:
            raise HTTPException(422, "No picture was sent.")
        if len(data) > MAX_PHOTO_BYTES:
            raise HTTPException(413, "The picture is too large (8 MB at most).")
        store.save_profile_photo(user["username"], clean_photo(data))
        log(user, "profile_photo_changed")
        return profile_of(user["username"], user["role"])

    @app.delete("/api/me/photo")
    def delete_my_photo(user: dict = Depends(current_user)):
        if store.delete_profile_photo(user["username"]):
            log(user, "profile_photo_removed")
        return profile_of(user["username"], user["role"])

    @app.get("/api/profiles/{username}/photo")
    def photo(username: str, user: dict = Depends(current_user)):
        """Staff photos, for logged-in staff only (shown next to names)."""
        jpeg = store.load_profile_photo(username) if username in load_users() else None
        if jpeg is None:
            raise HTTPException(404, "No photo")
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    @app.get("/api/team")
    def team(user: dict = Depends(high_rank)):
        """Every account with its profile (admin and chief of security): who is who."""
        return [profile_of(name, u["role"]) for name, u in sorted(load_users().items())]
