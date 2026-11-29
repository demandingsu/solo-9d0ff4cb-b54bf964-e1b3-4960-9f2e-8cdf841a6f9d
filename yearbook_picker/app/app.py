"""Flask application: roster / photo / box editing, solving and downloads."""
from __future__ import annotations

import io

from flask import (Flask, abort, jsonify, render_template, request, send_file,
                   url_for)
from PIL import Image

from . import imaging
from .solver import MAX_CROPS_PER_IMAGE, MAX_IMAGES, summarize, valid_rect
from .storage import Store

# Bump when the derivative encoding changes so stale caches are not served.
DERIVED_CACHE_VERSION = 1
# Bounded on-disk cache: every click in the local view creates one PNG.
MAX_DERIVED_CACHE = 256


def create_app(store: Store | None = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB request cap
    store = store or Store()

    class ApiError(Exception):
        def __init__(self, message: str, status: int = 400):
            super().__init__(message)
            self.status = status

    @app.errorhandler(ApiError)
    def _api_error(err: ApiError):
        return jsonify({"error": str(err)}), err.status

    # ------------------------------------------------------------------ #
    # helpers
    # ------------------------------------------------------------------ #
    def _view() -> tuple[dict, str, dict]:
        state = store.load_state()
        token = store.calc_token(state)
        result = summarize(state)
        return state, token, result

    def _json_state(message: str = ""):
        state, token, result = _view()
        payload = {"state": state, "token": token, "solver": result}
        if message:
            payload["message"] = message
        return jsonify(payload)

    def _require_token(req) -> None:
        token = req.headers.get("X-State-Token") or (req.get_json(silent=True) or {}).get("token")
        _, current, _ = _view()
        if not token or token != current:
            raise ApiError("状态已过期：素材、框或名单已被修改，请刷新后重试。", 409)

    def _rect_payload(data: dict, image: dict) -> dict:
        rect = {k: data.get(k) for k in ("x", "y", "w", "h")}
        try:
            rect = {k: int(v) for k, v in rect.items()}
        except (TypeError, ValueError):
            raise ApiError("坐标必须是整数（原图像素）")
        if not valid_rect(rect, image["width"], image["height"]):
            raise ApiError("矩形越界或面积为 0，请按原图像素重新填写")
        return rect

    # ------------------------------------------------------------------ #
    # pages
    # ------------------------------------------------------------------ #
    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/state")
    def get_state():
        return _json_state()

    # ------------------------------------------------------------------ #
    # roster
    # ------------------------------------------------------------------ #
    @app.post("/api/roster")
    def set_roster():
        _require_token(request)
        data = request.get_json(force=True)
        names = data.get("roster")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ApiError("roster 必须是字符串数组")
        with store.lock:
            state = store.load_state()
            # trim, drop empties, keep first occurrence of each name
            seen: set[str] = set()
            cleaned: list[str] = []
            for raw in names:
                name = raw.strip()
                if name and name not in seen:
                    seen.add(name)
                    cleaned.append(name)
            state["roster"] = cleaned
            store.save_state(state)
        return _json_state("名单已保存")

    # ------------------------------------------------------------------ #
    # images
    # ------------------------------------------------------------------ #
    @app.post("/api/images")
    def upload_image():
        _require_token(request)
        upload = request.files.get("image")
        if upload is None or not upload.filename:
            raise ApiError("缺少图片文件")
        if not upload.filename.lower().endswith(".png"):
            raise ApiError("仅支持 PNG 文件")
        with store.lock:
            state = store.load_state()
            if len(state["images"]) >= MAX_IMAGES:
                raise ApiError(f"最多上传 {MAX_IMAGES} 张照片")
            if any(im["filename"] == upload.filename for im in state["images"]):
                raise ApiError("同名文件已存在")
            blob = upload.read()
            try:
                with Image.open(io.BytesIO(blob)) as im:
                    if im.format != "PNG":
                        raise ApiError("文件不是有效的 PNG 图片")
                    width, height = im.size
            except (OSError, ValueError) as exc:
                raise ApiError(f"无法解析 PNG：{exc}")
            image_id = store.new_id("img")
            store.image_path(image_id).write_bytes(blob)
            state["images"].append({
                "id": image_id, "filename": upload.filename,
                "width": width, "height": height,
                "faces": [], "crops": [],
            })
            store.save_state(state)
        return _json_state("照片已上传")

    @app.delete("/api/images/<image_id>")
    def delete_image(image_id: str):
        _require_token(request)
        with store.lock:
            state = store.load_state()
            image = store.find_image(state, image_id)
            if image is None:
                raise ApiError("图片不存在", 404)
            state["images"] = [im for im in state["images"] if im["id"] != image_id]
            path = store.image_path(image_id)
            if path.exists():
                path.unlink()
            store.purge_derived(image_id)
            store.save_state(state)
        return _json_state("照片已删除")

    # ------------------------------------------------------------------ #
    # faces
    # ------------------------------------------------------------------ #
    @app.post("/api/images/<image_id>/faces")
    def add_face(image_id: str):
        _require_token(request)
        data = request.get_json(force=True)
        name = str(data.get("name", "")).strip()
        if not name:
            raise ApiError("姓名不能为空")
        with store.lock:
            state = store.load_state()
            image = store.find_image(state, image_id)
            if image is None:
                raise ApiError("图片不存在", 404)
            rect = _rect_payload(data, image)
            image["faces"].append({"id": store.new_id("face"), "name": name, **rect})
            store.save_state(state)
        return _json_state("人脸框已添加")

    @app.put("/api/faces/<face_id>")
    def update_face(face_id: str):
        _require_token(request)
        data = request.get_json(force=True)
        with store.lock:
            state = store.load_state()
            found = None
            for image in state["images"]:
                found = next((f for f in image["faces"] if f["id"] == face_id), None)
                if found:
                    target_image = image
                    break
            if found is None:
                raise ApiError("人脸框不存在", 404)
            if "name" in data:
                name = str(data["name"]).strip()
                if not name:
                    raise ApiError("姓名不能为空")
                found["name"] = name
            rect = _rect_payload(data, target_image)
            found.update(rect)
            store.save_state(state)
        return _json_state("人脸框已更新")

    @app.delete("/api/faces/<face_id>")
    def delete_face(face_id: str):
        _require_token(request)
        with store.lock:
            state = store.load_state()
            for image in state["images"]:
                before = len(image["faces"])
                image["faces"] = [f for f in image["faces"] if f["id"] != face_id]
                if len(image["faces"]) != before:
                    break
            else:
                raise ApiError("人脸框不存在", 404)
            store.save_state(state)
        return _json_state("人脸框已删除")

    # ------------------------------------------------------------------ #
    # crops
    # ------------------------------------------------------------------ #
    @app.post("/api/images/<image_id>/crops")
    def add_crop(image_id: str):
        _require_token(request)
        data = request.get_json(force=True)
        with store.lock:
            state = store.load_state()
            image = store.find_image(state, image_id)
            if image is None:
                raise ApiError("图片不存在", 404)
            if len(image["crops"]) >= MAX_CROPS_PER_IMAGE:
                raise ApiError(f"每张原图最多 {MAX_CROPS_PER_IMAGE} 个候选裁切框")
            rect = _rect_payload(data, image)
            image["crops"].append({"id": store.new_id("crop"), **rect})
            store.save_state(state)
        return _json_state("候选裁切框已添加")

    @app.put("/api/crops/<crop_id>")
    def update_crop(crop_id: str):
        _require_token(request)
        data = request.get_json(force=True)
        with store.lock:
            state = store.load_state()
            found = None
            for image in state["images"]:
                found = next((c for c in image["crops"] if c["id"] == crop_id), None)
                if found:
                    target_image = image
                    break
            if found is None:
                raise ApiError("裁切框不存在", 404)
            rect = _rect_payload(data, target_image)
            found.update(rect)
            store.save_state(state)
        return _json_state("预览已刷新")

    @app.delete("/api/crops/<crop_id>")
    def delete_crop(crop_id: str):
        _require_token(request)
        with store.lock:
            state = store.load_state()
            for image in state["images"]:
                before = len(image["crops"])
                image["crops"] = [c for c in image["crops"] if c["id"] != crop_id]
                if len(image["crops"]) != before:
                    break
            else:
                raise ApiError("裁切框不存在", 404)
            store.save_state(state)
        return _json_state("裁切框已删除")

    # ------------------------------------------------------------------ #
    # sample / reset
    # ------------------------------------------------------------------ #
    @app.post("/api/sample")
    def load_sample():
        _require_token(request)
        with store.lock:
            state = imaging.generate_sample(store)
            store.save_state(state)
        return _json_state("已载入合成样例")

    @app.post("/api/reset")
    def reset_all():
        _require_token(request)
        with store.lock:
            for image in store.load_state().get("images", []):
                path = store.image_path(image["id"])
                if path.exists():
                    path.unlink()
                store.purge_derived(image["id"])
            store.save_state({"roster": [], "images": []})
        return _json_state("已清空全部素材")

    # ------------------------------------------------------------------ #
    # preview / download (token-gated: stale tokens are rejected)
    # ------------------------------------------------------------------ #
    def _resolve_token(token: str) -> tuple[dict, str]:
        state = store.load_state()
        current = store.calc_token(state)
        if token != current:
            abort(410, description="该链接已失效：名单、素材或框有改动，请用当前页面重新预览/下载。")
        return state, current

    @app.get("/api/raw/<image_id>")
    def raw_image(image_id):
        state = store.load_state()
        image = store.find_image(state, image_id)
        if image is None:
            abort(404)
        path = store.image_path(image_id)
        if not path.exists():
            abort(404)
        return send_file(path, mimetype="image/png")

    # ------------------------------------------------------------------ #
    # derived images for annotation (never the original)
    # ------------------------------------------------------------------ #
    def _derived_spec(image: dict, kind: str, query) -> tuple[dict, tuple[int, int], str]:
        """Resolve a derivative request to (region, output size, cache key).

        ``thumb`` is the whole image scaled to fit 1024 px per axis.
        ``local`` is a 1:1 original-pixel window centred on ``cx``/``cy``
        (query params), clipped to the image and capped at 1024 px per axis.
        Unknown views are rejected instead of cropping arbitrary regions.
        """
        width, height = int(image["width"]), int(image["height"])
        if kind == "thumb":
            region = {"x": 0, "y": 0, "w": width, "h": height}
            out_size = imaging.fit_derived_size(width, height)
            key = f"thumb_{out_size[0]}x{out_size[1]}"
            return region, out_size, key
        if kind == "local":
            try:
                cx = int(query.get("cx"))
                cy = int(query.get("cy"))
            except (TypeError, ValueError):
                raise ApiError("局部视图需要整数 cx、cy（原图像素）")
            size = query.get("size", imaging.LOCAL_VIEW_SIZE)
            try:
                size = int(size)
            except (TypeError, ValueError):
                raise ApiError("size 必须是整数")
            region = imaging.local_region(width, height, cx, cy, size)
            key = f"local_{region['x']}_{region['y']}_{region['w']}x{region['h']}"
            return region, (region["w"], region["h"]), key
        raise ApiError("未知的派生图类型", 404)

    def _derived_payload(image: dict, region: dict, out_size: tuple[int, int],
                         key: str) -> dict:
        prefix = f"/api/derived/{image['id']}"
        return {
            "image_id": image["id"],
            "source": {"w": int(image["width"]), "h": int(image["height"])},
            "region": region,
            "size": {"w": out_size[0], "h": out_size[1]},
            "url": f"{prefix}/{key}.png",
        }

    def _trim_derived_cache() -> None:
        """Drop the oldest derivative PNGs once the bounded cache overflows."""
        paths = list(store.derived_dir.glob("*.png"))
        if len(paths) <= MAX_DERIVED_CACHE:
            return
        paths.sort(key=lambda p: p.stat().st_mtime)
        for path in paths[: len(paths) - MAX_DERIVED_CACHE]:
            try:
                path.unlink()
            except OSError:
                pass

    @app.get("/api/images/<image_id>/thumb.json")
    def thumb_meta(image_id: str):
        state = store.load_state()
        image = store.find_image(state, image_id)
        if image is None:
            raise ApiError("图片不存在", 404)
        region, out_size, key = _derived_spec(image, "thumb", request.args)
        return jsonify(_derived_payload(image, region, out_size, key))

    @app.get("/api/images/<image_id>/local.json")
    def local_meta(image_id: str):
        state = store.load_state()
        image = store.find_image(state, image_id)
        if image is None:
            raise ApiError("图片不存在", 404)
        region, out_size, key = _derived_spec(image, "local", request.args)
        payload = _derived_payload(image, region, out_size, key)
        payload["request"] = {"cx": request.args.get("cx"),
                              "cy": request.args.get("cy")}
        return jsonify(payload)

    @app.get("/api/derived/<image_id>/<path:key>.png")
    def derived_png(image_id: str, key: str):
        with store.lock:
            state = store.load_state()
            image = store.find_image(state, image_id)
            if image is None:
                abort(404)
            source = store.image_path(image_id)
            if not source.exists():
                abort(404)
            # Recompute the geometry from the key so a crafted key can never
            # ask for a region outside the image or a size above 1024.
            fingerprint = store.source_fingerprint(image_id)
            if key.startswith("thumb_"):
                region, out_size, canonical = _derived_spec(image, "thumb", {})
            elif key.startswith("local_"):
                try:
                    _, x, y, wh = key.split("_", 3)
                    w, h = (int(v) for v in wh.split("x"))
                except ValueError:
                    abort(404)
                region = {"x": int(x), "y": int(y), "w": w, "h": h}
                # Only the canonical window for its own centre is served, so a
                # crafted key cannot request an arbitrary sub-region.
                if not valid_rect(region, image["width"], image["height"]) \
                        or w > imaging.DERIVED_MAX_DIM \
                        or h > imaging.DERIVED_MAX_DIM \
                        or imaging.local_region(image["width"], image["height"],
                                                int(x) + w // 2,
                                                int(y) + h // 2) != region:
                    abort(404)
                out_size = (w, h)
                canonical = key
            else:
                abort(404)
            if key != canonical:
                abort(404)
            cache_key = f"{canonical}_{fingerprint}_v{DERIVED_CACHE_VERSION}"
            cache_path = store.derived_path(image_id, cache_key)
            if not cache_path.exists():
                try:
                    png = imaging.render_derived_png(source, region, out_size)
                except ValueError:
                    abort(400)
                tmp = cache_path.with_suffix(".png.tmp")
                tmp.write_bytes(png)
                tmp.replace(cache_path)
                _trim_derived_cache()
            response = send_file(cache_path, mimetype="image/png")
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            response.headers["ETag"] = f'"{cache_key}"'
            return response

    @app.get("/api/preview/<token>/<image_id>/<crop_id>")
    def preview_crop(token, image_id, crop_id):
        state, _ = _resolve_token(token)
        image = store.find_image(state, image_id)
        if image is None:
            abort(404)
        crop = next((c for c in image["crops"] if c["id"] == crop_id), None)
        if crop is None:
            abort(404)
        try:
            png = imaging.render_crop_png(store.image_path(image_id), crop)
        except ValueError:
            abort(400)
        return send_file(io.BytesIO(png), mimetype="image/png")

    @app.get("/api/download/<token>")
    def download_zip(token):
        state, current = _resolve_token(token)
        result = summarize(state)
        if not result["solutions"]:
            abort(409, description="当前状态无解，无法下载。")
        zip_path = store.zip_path(current)
        if not zip_path.exists():
            imaging.build_solution_zip(store, state, result["solutions"][0], current)
        return send_file(zip_path, mimetype="application/zip",
                         as_attachment=True, download_name=f"yearbook_{current[:12]}.zip")

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    return app


def main() -> None:  # pragma: no cover
    create_app().run(host="0.0.0.0", port=8000, debug=False)


if __name__ == "__main__":  # pragma: no cover
    main()
