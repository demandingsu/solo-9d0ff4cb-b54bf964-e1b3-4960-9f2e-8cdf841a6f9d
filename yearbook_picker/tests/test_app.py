"""End-to-end tests through the Flask HTTP layer (in-process test client)."""
import io
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from app.app import create_app  # noqa: E402
from app.storage import Store  # noqa: E402


def png_bytes(color=(120, 160, 220), size=(200, 120)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    buf.seek(0)
    return buf


class AppIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.app = create_app(self.store)
        self.client = self.app.test_client()
        self.token = self.client.get("/api/state").get_json()["token"]
        self.headers = {"X-State-Token": self.token}

    def tearDown(self):
        self.tmp.cleanup()

    def _post_json(self, path, payload):
        return self._follow(self.client.post(
            path, headers={**self.headers, "Content-Type": "application/json"},
            json=payload))

    def _refresh_token(self):
        self.token = self.client.get("/api/state").get_json()["token"]
        self.headers = {"X-State-Token": self.token}

    def _follow(self, res):
        """Adopt the rotated token from a successful mutation response."""
        if res.status_code == 200 and res.get_json().get("token"):
            self.token = res.get_json()["token"]
            self.headers = {"X-State-Token": self.token}
        return res

    # ------------------------------------------------------------------ #
    def test_health_and_index(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("社团年册选片", page.get_data(as_text=True))

    def test_stale_token_is_rejected(self):
        stale_token = self.token
        res = self._post_json("/api/roster", {"roster": ["Alice"]})
        self.assertEqual(res.status_code, 200)
        # old token must now be rejected on mutating endpoints
        stale = self.client.post("/api/roster",
                                 headers={"X-State-Token": stale_token,
                                          "Content-Type": "application/json"},
                                 json={"roster": ["Bob"]})
        self.assertEqual(stale.status_code, 409)

    def test_full_workflow_upload_solve_preview_download(self):
        self._orig_token = self.token
        # roster
        res = self._post_json("/api/roster", {"roster": ["Alice", "Bob", "Carol"]})
        self.assertEqual(res.status_code, 200)
        self._refresh_token()

        # upload a PNG
        with png_bytes() as buf:
            res = self.client.post(
                "/api/images", headers=self.headers,
                data={"image": (buf, "group.png")},
                content_type="multipart/form-data")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        image_id = res.get_json()["state"]["images"][0]["id"]
        self._refresh_token()

        # non-PNG rejected
        res = self.client.post("/api/images", headers=self.headers,
                               data={"image": (io.BytesIO(b"gif89a"), "x.gif")},
                               content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)

        # three faces, fully inside a big crop
        faces = [("Alice", 10, 10), ("Bob", 70, 10), ("Carol", 130, 10)]
        for name, x, y in faces:
            res = self._post_json(f"/api/images/{image_id}/faces",
                                  {"name": name, "x": x, "y": y, "w": 40, "h": 50})
            self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self._refresh_token()

        # a truncating crop must be flagged invalid
        res = self._post_json(f"/api/images/{image_id}/crops",
                              {"x": 0, "y": 0, "w": 30, "h": 30})
        self.assertEqual(res.status_code, 200)
        bad_crop_id = res.get_json()["state"]["images"][0]["crops"][0]["id"]
        self._refresh_token()
        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["solver"]["solvable"], False)
        self.assertEqual(
            state["state"]["images"][0]["crops"][0]["status"], "invalid")

        # add a valid crop containing every face -> solvable
        res = self._post_json(f"/api/images/{image_id}/crops",
                              {"x": 0, "y": 0, "w": 200, "h": 120})
        self.assertEqual(res.status_code, 200)
        good_crop_id = res.get_json()["state"]["images"][0]["crops"][1]["id"]
        self._refresh_token()
        state = self.client.get("/api/state").get_json()
        self.assertTrue(state["solver"]["solvable"])
        self.assertEqual(len(state["solver"]["solutions"][0]), 1)

        # crop cap: at most 3 per image (2 already exist -> one more allowed)
        self.assertEqual(
            self._post_json(f"/api/images/{image_id}/crops",
                            {"x": 0, "y": 0, "w": 50, "h": 60}).status_code, 200)
        res = self._post_json(f"/api/images/{image_id}/crops",
                              {"x": 0, "y": 0, "w": 10, "h": 10})
        self.assertEqual(res.status_code, 400)

        # preview endpoint serves a PNG sized exactly like the good crop
        res = self.client.get(
            f"/api/preview/{self.token}/{image_id}/{good_crop_id}")
        self.assertEqual(res.status_code, 200)
        with Image.open(io.BytesIO(res.data)) as im:
            self.assertEqual(im.size, (200, 120))

        # invalid crop preview still renders (it is a valid rectangle),
        # but it never participates in solutions
        self.assertEqual(
            self.client.get(f"/api/preview/{self.token}/{image_id}/{bad_crop_id}").status_code,
            200)

        # download zip contains one crop per chosen entry + manifest
        res = self.client.get(f"/api/download/{self.token}")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(res.data)) as zf:
            names = zf.namelist()
            self.assertTrue(any(n.endswith(".png") for n in names))
            self.assertIn("manifest.txt", names)
            manifest = zf.read("manifest.txt").decode("utf-8")
            for name in ("Alice", "Bob", "Carol"):
                self.assertIn(name, manifest)

        # zip is cached on disk for the current token
        self.assertTrue(self.store.zip_path(self.token).exists())

    def test_mutation_invalidates_old_downloads_and_urls(self):
        self._post_json("/api/roster", {"roster": ["Alice"]})
        self._refresh_token()
        with png_bytes() as buf:
            res = self.client.post("/api/images", headers=self.headers,
                                   data={"image": (buf, "g.png")},
                                   content_type="multipart/form-data")
        image_id = res.get_json()["state"]["images"][0]["id"]
        self._refresh_token()
        self._post_json(f"/api/images/{image_id}/faces",
                        {"name": "Alice", "x": 10, "y": 10, "w": 30, "h": 40})
        self._refresh_token()
        self._post_json(f"/api/images/{image_id}/crops",
                        {"x": 0, "y": 0, "w": 100, "h": 80})
        self._refresh_token()

        old_token = self.token
        self.assertEqual(self.client.get(f"/api/download/{old_token}").status_code, 200)

        # mutate the roster -> old zip removed and old URLs return 410
        self._post_json("/api/roster", {"roster": ["Alice", "Bob"]})
        self._refresh_token()
        self.assertFalse(self.store.zip_path(old_token).exists())
        self.assertEqual(self.client.get(f"/api/download/{old_token}").status_code, 410)

        image = self.client.get("/api/state").get_json()["state"]["images"][0]
        crop_id = image["crops"][0]["id"]
        self.assertEqual(
            self.client.get(f"/api/preview/{old_token}/{image_id}/{crop_id}").status_code,
            410)

    def test_unsolvable_state_blocks_download(self):
        self._post_json("/api/roster", {"roster": ["Alice"]})
        self._refresh_token()
        res = self.client.get(f"/api/download/{self.token}")
        self.assertEqual(res.status_code, 409)

    def test_sample_endpoint_and_reset(self):
        res = self.client.post("/api/sample", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["solver"]["solvable"])
        self.assertEqual(len(data["state"]["images"]), 3)
        self._refresh_token()

        res = self.client.post("/api/reset", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["state"]["images"], [])
        self.assertEqual(data["state"]["roster"], [])
        self.assertEqual(os.listdir(self.store.uploads_dir), [])

    def test_image_limit_enforced(self):
        # 12 PNGs accepted, the 13th rejected.  Every successful mutation
        # rotates the state token, so refresh it between requests.
        for i in range(12):
            res = self.client.post(
                "/api/images", headers=self.headers,
                data={"image": (png_bytes(), f"g{i}.png")},
                content_type="multipart/form-data")
            self.assertEqual(res.status_code, 200)
            self._refresh_token()
        res = self.client.post(
            "/api/images", headers=self.headers,
            data={"image": (png_bytes(), "g12.png")},
            content_type="multipart/form-data")
        self.assertEqual(res.status_code, 400)
        self.assertIn("12", res.get_json()["error"])

    def test_face_and_crop_crud(self):
        with png_bytes() as buf:
            res = self.client.post("/api/images", headers=self.headers,
                                   data={"image": (buf, "g.png")},
                                   content_type="multipart/form-data")
        image_id = res.get_json()["state"]["images"][0]["id"]
        self._refresh_token()

        res = self._post_json(f"/api/images/{image_id}/faces",
                              {"name": "Alice", "x": 10, "y": 10, "w": 30, "h": 40})
        face_id = res.get_json()["state"]["images"][0]["faces"][0]["id"]
        self._refresh_token()

        # out-of-bounds rectangle rejected
        res = self._post_json(f"/api/images/{image_id}/faces",
                              {"name": "Bob", "x": 190, "y": 10, "w": 30, "h": 40})
        self.assertEqual(res.status_code, 400)

        # update face
        res = self._follow(self.client.put(
            f"/api/faces/{face_id}",
            headers={**self.headers, "Content-Type": "application/json"},
            json={"name": "Alicia", "x": 12, "y": 12, "w": 30, "h": 40}))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.get_json()["state"]["images"][0]["faces"][0]["name"], "Alicia")

        # crop add / update / delete
        res = self._post_json(f"/api/images/{image_id}/crops",
                              {"x": 0, "y": 0, "w": 100, "h": 80})
        crop_id = res.get_json()["state"]["images"][0]["crops"][0]["id"]
        res = self._follow(self.client.put(
            f"/api/crops/{crop_id}",
            headers={**self.headers, "Content-Type": "application/json"},
            json={"x": 0, "y": 0, "w": 120, "h": 90}))
        self.assertEqual(res.status_code, 200)
        res = self._follow(self.client.delete(f"/api/crops/{crop_id}",
                                              headers=self.headers))
        self.assertEqual(res.status_code, 200)
        res = self._follow(self.client.delete(f"/api/faces/{face_id}",
                                              headers=self.headers))
        self.assertEqual(res.status_code, 200)

        # deleting missing resources 404s
        self.assertEqual(self.client.delete("/api/faces/nope",
                                            headers=self.headers).status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
