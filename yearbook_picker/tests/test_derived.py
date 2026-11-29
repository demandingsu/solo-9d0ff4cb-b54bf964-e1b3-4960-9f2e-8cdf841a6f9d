"""Derived-image geometry and HTTP behaviour for the annotation views.

Only the annotation canvas may consume derivatives; crops and ZIPs must keep
being cut from the original at original-pixel size.
"""
import io
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image, ImageDraw  # noqa: E402

from app.app import create_app  # noqa: E402
from app.imaging import (DERIVED_MAX_DIM, fit_derived_size,  # noqa: E402
                         local_region)
from app.storage import Store  # noqa: E402


def big_png(size=(3000, 2000)):
    """Large PNG with a distinctive grid so crops can be identified."""
    buf = io.BytesIO()
    image = Image.new("RGB", size, (240, 240, 240))
    draw = ImageDraw.Draw(image)
    for x in range(0, size[0], 100):
        draw.line((x, 0, x, size[1]), fill=(200, 200, 200))
    image.save(buf, format="PNG")
    buf.seek(0)
    return buf


class DerivedGeometryTests(unittest.TestCase):
    def test_thumbnail_caps_each_axis_at_1024(self):
        self.assertEqual(fit_derived_size(3000, 2000), (1024, 683))
        self.assertEqual(fit_derived_size(2000, 3000), (683, 1024))
        self.assertEqual(fit_derived_size(1024, 800), (1024, 800))
        self.assertEqual(fit_derived_size(800, 600), (800, 600))  # no upscale
        self.assertEqual(fit_derived_size(5000, 30), (1024, 6))
        for w, h in [(3000, 2000), (9999, 1), (1, 9999)]:
            out = fit_derived_size(w, h)
            self.assertLessEqual(out[0], DERIVED_MAX_DIM)
            self.assertLessEqual(out[1], DERIVED_MAX_DIM)
            self.assertGreaterEqual(min(out), 1)

    def test_local_window_is_1024_and_clipped(self):
        # centred in a large image
        self.assertEqual(local_region(3000, 2000, 1500, 1000),
                         {"x": 988, "y": 488, "w": 1024, "h": 1024})
        # near the top-left border -> window slides, never leaves the image
        self.assertEqual(local_region(3000, 2000, 10, 10),
                         {"x": 0, "y": 0, "w": 1024, "h": 1024})
        # near the bottom-right border
        self.assertEqual(local_region(3000, 2000, 2999, 1999),
                         {"x": 1976, "y": 976, "w": 1024, "h": 1024})
        # smaller sources are shown 1:1, not upscaled
        self.assertEqual(local_region(600, 400, 300, 200),
                         {"x": 0, "y": 0, "w": 600, "h": 400})
        # explicit size is clamped to the 1024 cap
        region = local_region(3000, 2000, 1500, 1000, 4096)
        self.assertEqual((region["w"], region["h"]), (1024, 1024))


class DerivedHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.app = create_app(self.store)
        self.client = self.app.test_client()
        self.token = self.client.get("/api/state").get_json()["token"]

    def tearDown(self):
        self.tmp.cleanup()

    def _upload(self, name="big.png", size=(3000, 2000)):
        with big_png(size) as buf:
            res = self.client.post(
                "/api/images", headers={"X-State-Token": self.token},
                data={"image": (buf, name)}, content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        data = res.get_json()
        self.token = data["token"]
        return next(im for im in data["state"]["images"] if im["filename"] == name)

    def _png(self, url):
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        with Image.open(io.BytesIO(res.data)) as im:
            return im.size, res

    # ------------------------------------------------------------------ #
    def test_thumbnail_and_local_are_capped(self):
        image = self._upload()
        meta = self.client.get(f"/api/images/{image['id']}/thumb.json").get_json()
        self.assertEqual(meta["region"], {"x": 0, "y": 0, "w": 3000, "h": 2000})
        self.assertEqual(meta["size"], {"w": 1024, "h": 683})
        size, res = self._png(meta["url"])
        self.assertEqual(size, (1024, 683))
        self.assertEqual(res.mimetype, "image/png")
        self.assertIn("immutable", res.headers.get("Cache-Control", ""))

        meta = self.client.get(
            f"/api/images/{image['id']}/local.json?cx=1500&cy=1000").get_json()
        self.assertEqual(meta["region"], {"x": 988, "y": 488, "w": 1024, "h": 1024})
        self.assertEqual(meta["size"], {"w": 1024, "h": 1024})
        size, _ = self._png(meta["url"])
        self.assertEqual(size, (1024, 1024))

        # the derived bytes are cached on disk and served from cache next time
        cached = [p for p in self.store.derived_dir.glob("*.png")]
        self.assertEqual(len(cached), 2)
        self._png(meta["url"])
        self.assertEqual(len(list(self.store.derived_dir.glob("*.png"))), 2)

    def test_local_window_clip_and_validation(self):
        image = self._upload(size=(700, 500))
        meta = self.client.get(
            f"/api/images/{image['id']}/local.json?cx=0&cy=0").get_json()
        self.assertEqual(meta["region"], {"x": 0, "y": 0, "w": 700, "h": 500})
        self.assertEqual(self._png(meta["url"])[0], (700, 500))

        # source smaller than the 1024 window, still never upscaled
        self.assertLessEqual(meta["size"]["w"], 1024)

        # on a source larger than the window, only the canonical window for
        # its own centre is served; a 300x300 key (centre would shift) is 404
        big = self._upload(name="big2.png", size=(2000, 1600))
        self.assertEqual(
            self.client.get(
                f"/api/derived/{big['id']}/local_100_100_300x300.png").status_code, 404)
        self.assertEqual(
            self.client.get(
                f"/api/derived/{big['id']}/local_488_288_1024x1024.png").status_code, 200)

        # missing / malformed centre -> 400 instead of an arbitrary crop
        self.assertEqual(
            self.client.get(f"/api/images/{image['id']}/local.json").status_code, 400)
        self.assertEqual(
            self.client.get(
                f"/api/images/{image['id']}/local.json?cx=a&cy=1").status_code, 400)

        # a hand-crafted key outside the image is rejected
        self.assertEqual(
            self.client.get(
                f"/api/derived/{image['id']}/local_0_0_2000x2000.png").status_code, 404)
        self.assertEqual(
            self.client.get(
                f"/api/derived/{image['id']}/thumb_1x1.png").status_code, 404)
        self.assertEqual(
            self.client.get(f"/api/derived/{image['id']}/nope.png").status_code, 404)
        self.assertEqual(
            self.client.get(
                f"/api/derived/{image['id']}/local_0_0_4096x1024.png").status_code, 404)


    def test_missing_image_is_404(self):
        self.assertEqual(self.client.get("/api/images/nope/thumb.json").status_code, 404)
        self.assertEqual(
            self.client.get("/api/images/nope/local.json?cx=1&cy=1").status_code, 404)
        self.assertEqual(self.client.get("/api/derived/nope/thumb_10x10.png").status_code, 404)

    def test_crop_preview_and_zip_still_come_from_original(self):
        image = self._upload()
        headers = {"X-State-Token": self.token, "Content-Type": "application/json"}
        # face + a crop larger than 1024 in both axes
        res = self.client.post(f"/api/images/{image['id']}/faces", headers=headers,
                               json={"name": "Alice", "x": 1100, "y": 700,
                                     "w": 200, "h": 300})
        self.assertEqual(res.status_code, 200)
        self.token = res.get_json()["token"]
        headers = {"X-State-Token": self.token, "Content-Type": "application/json"}
        res = self.client.post(f"/api/images/{image['id']}/crops", headers=headers,
                               json={"x": 1000, "y": 600, "w": 1500, "h": 1200})
        self.assertEqual(res.status_code, 200)
        self.token = res.get_json()["token"]
        crop = res.get_json()["state"]["images"][0]["crops"][0]
        self.assertEqual(crop["status"], "ok")

        # preview is 1500x1200: original pixels, above the 1024 derived cap
        size, _ = self._png(
            f"/api/preview/{self.token}/{image['id']}/{crop['id']}")
        self.assertEqual(size, (1500, 1200))

        self.client.post("/api/roster", headers={"X-State-Token": self.token,
                                                 "Content-Type": "application/json"},
                         json={"roster": ["Alice"]})
        self.token = self.client.get("/api/state").get_json()["token"]
        res = self.client.get(f"/api/download/{self.token}")
        self.assertEqual(res.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(res.data)) as zf:
            png_name = next(n for n in zf.namelist() if n.endswith(".png"))
            with Image.open(io.BytesIO(zf.read(png_name))) as im:
                self.assertEqual(im.size, (1500, 1200))

    def test_deleting_image_purges_derived_cache(self):
        image = self._upload()
        self.client.get(f"/api/images/{image['id']}/thumb.json")
        self._png(f"/api/derived/{image['id']}/thumb_1024x683.png")
        self.assertTrue(list(self.store.derived_dir.glob("*.png")))
        res = self.client.delete(f"/api/images/{image['id']}",
                                 headers={"X-State-Token": self.token})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(list(self.store.derived_dir.glob("*.png")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
