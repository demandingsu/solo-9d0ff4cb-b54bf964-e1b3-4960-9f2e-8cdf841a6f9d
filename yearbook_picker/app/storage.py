"""Persistence layer: JSON state, image files, download invalidation.

On-disk layout (``DATA_DIR`` defaults to ``./instance``)::

    state.json
    uploads/<image_id>.png
    downloads/<token>.zip        # stale zips are removed on every mutation
    derived/<image_id>_<key>.png # cached browser derivatives (thumbnail/local)

Only derived images (at most 1024 px per axis) are ever sent to the browser
for annotation; crop previews and ZIPs are still cut from the originals.

The *download token* is the SHA-256 of the canonical JSON of the whole
state.  Any change to the roster, an image, a face box or a crop box changes
the token, so previously issued preview / download URLs stop working.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import uuid
from pathlib import Path

TRANSIENT_CROP_KEYS = {"status", "reason", "extra_names"}
TRANSIENT_FACE_KEYS = {"valid"}


def default_data_dir() -> Path:
    return Path(os.environ.get("YEARBOOK_DATA_DIR", Path(__file__).resolve().parent.parent / "instance"))


class Store:
    """File-backed store with a process-wide re-entrant write lock."""

    def __init__(self, data_dir: str | os.PathLike | None = None):
        self.data_dir = Path(data_dir) if data_dir else default_data_dir()
        self.uploads_dir = self.data_dir / "uploads"
        self.downloads_dir = self.data_dir / "downloads"
        self.derived_dir = self.data_dir / "derived"
        self.state_path = self.data_dir / "state.json"
        self.lock = threading.RLock()
        self._fingerprints: dict[str, tuple[int, int, str]] = {}
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.derived_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    # state
    # ------------------------------------------------------------------ #
    @staticmethod
    def clean_state(state: dict) -> dict:
        """Strip annotation keys so only user-authored data is persisted."""
        state = copy.deepcopy(state)
        for image in state.get("images", []):
            for face in image.get("faces", []):
                for key in TRANSIENT_FACE_KEYS:
                    face.pop(key, None)
            for crop in image.get("crops", []):
                for key in TRANSIENT_CROP_KEYS:
                    crop.pop(key, None)
        return state

    def load_state(self) -> dict:
        if not self.state_path.exists():
            return {"roster": [], "images": []}
        with self.state_path.open("r", encoding="utf-8") as fh:
            state = json.load(fh)
        state.setdefault("roster", [])
        state.setdefault("images", [])
        return self.clean_state(state)

    def save_state(self, state: dict) -> str:
        """Persist the state, invalidate old downloads, return new token."""
        with self.lock:
            state = self.clean_state(state)
            tmp = self.state_path.with_suffix(".json.tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.state_path)
            self.invalidate_downloads()
            return self.calc_token(state)

    @staticmethod
    def calc_token(state: dict) -> str:
        canonical = json.dumps(Store.clean_state(state),
                               ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ #
    # downloads
    # ------------------------------------------------------------------ #
    def invalidate_downloads(self) -> None:
        """Remove every previously generated zip (old downloads die on change)."""
        for path in self.downloads_dir.glob("*.zip"):
            try:
                path.unlink()
            except OSError:
                pass

    def zip_path(self, token: str) -> Path:
        return self.downloads_dir / f"{token}.zip"

    # ------------------------------------------------------------------ #
    # helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def new_id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:12]}"

    def image_path(self, image_id: str) -> Path:
        # ids are generated locally; keep the lookup confined to uploads_dir
        safe = Path(image_id).name
        return self.uploads_dir / f"{safe}.png"

    def find_image(self, state: dict, image_id: str) -> dict | None:
        return next((im for im in state.get("images", []) if im["id"] == image_id), None)

    # ------------------------------------------------------------------ #
    # derived annotation images
    # ------------------------------------------------------------------ #
    def derived_path(self, image_id: str, key: str) -> Path:
        """Cache path for a browser derivative (thumbnail or local window)."""
        safe_id = Path(image_id).name
        safe_key = "".join(ch for ch in str(key) if ch.isalnum() or ch in "_-")
        return self.derived_dir / f"{safe_id}_{safe_key}.png"

    def source_fingerprint(self, image_id: str) -> str:
        """Content hash of the original, so re-uploaded ids never reuse caches.

        Memoised on (mtime_ns, size); originals are immutable for the life of
        an image id, so re-reading a multi-MB PNG on every window request
        would be wasted work.
        """
        path = self.image_path(image_id)
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._fingerprints.get(image_id)
        if cached and cached[:2] == stamp:
            return cached[2]
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        value = digest.hexdigest()[:16]
        self._fingerprints[image_id] = (stamp[0], stamp[1], value)
        return value

    def purge_derived(self, image_id: str) -> None:
        safe_id = Path(image_id).name
        self._fingerprints.pop(image_id, None)
        for path in self.derived_dir.glob(f"{safe_id}_*.png"):
            try:
                path.unlink()
            except OSError:
                pass
