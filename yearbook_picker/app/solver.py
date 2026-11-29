"""Domain logic: rectangle validation and exact-cover selection.

Terminology
-----------
* face box  -- a labelled rectangle in *original image pixel* coordinates
               (``{"id", "name", "x", "y", "w", "h"}``).
* crop box  -- a candidate crop rectangle in the same coordinates.  A crop is
               kept only when it is inside the image, has positive area and
               does not *truncate* any face: every face box it intersects must
               be contained in full.

The selection problem is an exact cover: every roster name must appear exactly
once among the chosen crops, and every original image may contribute at most
one crop.  A crop may contain faces that are not on the roster (extras are
ignored for coverage); a crop containing the same roster name twice cannot
cover that name uniquely and is rejected.
"""
from __future__ import annotations

from typing import Any

MAX_CROPS_PER_IMAGE = 3
MAX_IMAGES = 12


# --------------------------------------------------------------------------- #
# geometry helpers
# --------------------------------------------------------------------------- #
def valid_rect(rect: dict, img_w: int, img_h: int) -> bool:
    """True if the rect has integer positive size and lies inside the image."""
    try:
        x, y, w, h = (int(rect[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return False
    if w <= 0 or h <= 0:
        return False
    return x >= 0 and y >= 0 and x + w <= img_w and y + h <= img_h


def _rect(r: dict) -> tuple[int, int, int, int]:
    return int(r["x"]), int(r["y"]), int(r["x"]) + int(r["w"]), int(r["y"]) + int(r["h"])


def intersects(a: dict, b: dict) -> bool:
    ax1, ay1, ax2, ay2 = _rect(a)
    bx1, by1, bx2, by2 = _rect(b)
    return ax1 < bx2 and bx1 < ax2 and ay1 < by2 and by1 < ay2


def contains(outer: dict, inner: dict) -> bool:
    ox1, oy1, ox2, oy2 = _rect(outer)
    ix1, iy1, ix2, iy2 = _rect(inner)
    return ox1 <= ix1 and oy1 <= iy1 and ix2 <= ox2 and iy2 <= oy2


# --------------------------------------------------------------------------- #
# crop validation
# --------------------------------------------------------------------------- #
def evaluate_crop(crop: dict, faces: list[dict], img_w: int, img_h: int) -> dict:
    """Return an evaluation record for one candidate crop.

    ``status`` is ``"ok"`` or ``"invalid"``.  Invalid crops carry a
    human-readable reason and are never handed to the solver.
    """
    if not valid_rect(crop, img_w, img_h):
        return {"status": "invalid", "reason": "裁切框越界或面积为 0",
                "names": [], "extra_names": []}

    contained: list[str] = []
    for face in faces:
        if not intersects(crop, face):
            continue
        if not contains(crop, face):
            return {"status": "invalid",
                    "reason": f"截断人脸：{face.get('name', '?')} 的人脸框未被完整包含",
                    "names": [], "extra_names": []}
        contained.append(str(face.get("name", "")).strip())

    if not contained:
        return {"status": "invalid", "reason": "裁切框内没有任何完整人脸",
                "names": [], "extra_names": []}

    return {"status": "ok", "reason": "", "names": contained,
            "extra_names": []}


def annotate(state: dict) -> dict:
    """Return a copy of *state* with evaluation data attached in place.

    Each image gets ``faces`` validated; each crop gets ``status/reason/
    names/extra_names``.  ``extra_names`` lists contained faces whose name is
    not on the roster.  The returned object is JSON serializable.
    """
    roster = [n for n in (state.get("roster") or []) if n]
    roster_set = set(roster)
    images = state.get("images") or []

    for image in images:
        iw, ih = int(image["width"]), int(image["height"])
        kept_faces = []
        for face in image.get("faces", []):
            face = dict(face)
            face["valid"] = valid_rect(face, iw, ih)
            kept_faces.append(face)
        image["faces"] = kept_faces

        for crop in image.get("crops", []):
            ev = evaluate_crop(crop, [f for f in kept_faces if f["valid"]], iw, ih)
            crop.update(ev)
            if ev["status"] == "ok":
                names = ev["names"]
                crop["extra_names"] = [n for n in names if n not in roster_set]
                crop["names"] = names
                # A crop that repeats a roster name cannot cover it uniquely.
                roster_hits = [n for n in names if n in roster_set]
                if len(roster_hits) != len(set(roster_hits)):
                    crop["status"] = "invalid"
                    crop["reason"] = "同一名单成员在框内出现多次，无法唯一覆盖"
    return state


# --------------------------------------------------------------------------- #
# exact-cover solver
# --------------------------------------------------------------------------- #
def _eligible_crops(state: dict) -> list[dict]:
    out = []
    for image in state.get("images") or []:
        for crop in image.get("crops") or []:
            if crop.get("status") != "ok":
                continue
            roster_hits = [n for n in crop["names"] if n in set(state.get("roster") or [])]
            if not roster_hits:
                continue
            out.append({
                "image_id": image["id"],
                "crop_id": crop["id"],
                "names": tuple(sorted(set(roster_hits))),
            })
    return out


def solve(state: dict, limit: int = 1000) -> dict:
    """Find exact covers of the roster.

    Returns ``{"solvable", "solutions", "diagnosis"}``.  Each solution is a
    list of ``{"image_id", "crop_id", "names"}`` entries.  Enumeration stops
    after *limit* solutions; ``truncated`` is set in that case.
    """
    roster = [n for n in (state.get("roster") or []) if n]
    if not roster:
        return {"solvable": False, "solutions": [], "truncated": False,
                "diagnosis": "名单为空：请先录入名单。"}

    candidates = _eligible_crops(state)
    if not candidates:
        return {"solvable": False, "solutions": [], "truncated": False,
                "diagnosis": "没有可用的裁切框：请修改裁切框（避免截断人脸）或补充照片。"}

    roster_set = set(roster)
    # Names that no valid crop can cover -> impossible, with a precise hint.
    coverable: set[str] = set()
    for cand in candidates:
        coverable.update(cand["names"])
    missing = sorted(roster_set - coverable)
    if missing:
        return {
            "solvable": False, "solutions": [], "truncated": False,
            "diagnosis": "以下名单成员没有任何有效裁切框能完整覆盖："
                         + "、".join(missing) + "。请补照片，或修改/新增裁切框。",
        }

    # Index candidates by the roster names they cover.
    by_name: dict[str, list[int]] = {name: [] for name in roster}
    for idx, cand in enumerate(candidates):
        for name in cand["names"]:
            by_name[name].append(idx)

    solutions: list[list[dict]] = []
    chosen: list[int] = []
    used_images: set[str] = set()
    covered: set[str] = set()

    def backtrack() -> None:
        if len(solutions) >= limit:
            return
        if len(covered) == len(roster_set):
            solutions.append([
                {"image_id": candidates[i]["image_id"],
                 "crop_id": candidates[i]["crop_id"],
                 "names": list(candidates[i]["names"])}
                for i in chosen
            ])
            return
        # MRV: extend from the roster name with the fewest still-feasible crops.
        target = min(
            (n for n in roster if n not in covered),
            key=lambda n: sum(
                1 for i in by_name[n]
                if candidates[i]["image_id"] not in used_images
                and not (set(candidates[i]["names"]) & covered)
            ),
        )
        for idx in by_name[target]:
            cand = candidates[idx]
            if cand["image_id"] in used_images:
                continue
            names = set(cand["names"])
            if names & covered:
                continue
            chosen.append(idx)
            used_images.add(cand["image_id"])
            covered.update(names)
            backtrack()
            covered.difference_update(names)
            used_images.discard(cand["image_id"])
            chosen.pop()
            if len(solutions) >= limit:
                return

    backtrack()
    truncated = len(solutions) >= limit
    if solutions:
        return {"solvable": True, "solutions": solutions,
                "truncated": truncated, "diagnosis": ""}
    return {
        "solvable": False, "solutions": [], "truncated": False,
        "diagnosis": "现有有效裁切框无法在「每图至多一框」的约束下恰好覆盖整个名单"
                     "（可能存在互斥：覆盖某人的框与覆盖另一人的框来自同一张图）。"
                     "请调整裁切框或补充照片。",
    }


def summarize(state: dict, solution_limit: int = 1000) -> dict[str, Any]:
    """Annotate *state* and run the solver; returns the full view payload."""
    annotate(state)
    result = solve(state, limit=solution_limit)
    image_count = len(state.get("images") or [])
    crop_count = sum(len(im.get("crops") or []) for im in state.get("images") or [])
    result["counts"] = {"images": image_count,
                        "crops": crop_count,
                        "roster": len([n for n in state.get("roster") or [] if n])}
    return result
