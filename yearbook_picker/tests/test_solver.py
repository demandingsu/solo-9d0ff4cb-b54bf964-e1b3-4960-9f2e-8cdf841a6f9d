"""Unit tests for the exact-cover solver and rectangle rules."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.imaging import generate_sample, sample_spec  # noqa: E402
from app.solver import (annotate, evaluate_crop, solve, summarize,  # noqa: E402
                        valid_rect)
from app.storage import Store  # noqa: E402


def face(fid, name, x, y, w=10, h=10):
    return {"id": fid, "name": name, "x": x, "y": y, "w": w, "h": h}


def crop(cid, x, y, w, h):
    return {"id": cid, "x": x, "y": y, "w": w, "h": h}


class GeometryTests(unittest.TestCase):
    def test_valid_rect_bounds(self):
        self.assertTrue(valid_rect({"x": 0, "y": 0, "w": 10, "h": 10}, 10, 10))
        self.assertFalse(valid_rect({"x": 1, "y": 0, "w": 10, "h": 10}, 10, 10))
        self.assertFalse(valid_rect({"x": 0, "y": 0, "w": 0, "h": 10}, 10, 10))
        self.assertFalse(valid_rect({"x": 0, "y": 0, "w": -1, "h": 10}, 10, 10))
        self.assertFalse(valid_rect({"x": "a", "y": 0, "w": 1, "h": 1}, 10, 10))


class CropEvaluationTests(unittest.TestCase):
    def test_full_containment_ok(self):
        faces = [face("f1", "A", 5, 5)]
        ev = evaluate_crop(crop("c1", 0, 0, 30, 30), faces, 100, 100)
        self.assertEqual(ev["status"], "ok")
        self.assertEqual(ev["names"], ["A"])

    def test_truncated_face_is_rejected(self):
        faces = [face("f1", "A", 5, 5, 10, 10)]
        # crop overlaps the face but does not contain it entirely
        ev = evaluate_crop(crop("c1", 0, 0, 10, 10), faces, 100, 100)
        self.assertEqual(ev["status"], "invalid")
        self.assertIn("截断人脸", ev["reason"])

    def test_non_intersecting_face_ignored(self):
        faces = [face("f1", "A", 5, 5), face("f2", "B", 80, 80)]
        ev = evaluate_crop(crop("c1", 0, 0, 20, 20), faces, 100, 100)
        self.assertEqual(ev["status"], "ok")
        self.assertEqual(ev["names"], ["A"])

    def test_empty_crop_invalid(self):
        ev = evaluate_crop(crop("c1", 40, 40, 5, 5), [face("f1", "A", 5, 5)], 100, 100)
        self.assertEqual(ev["status"], "invalid")
        self.assertIn("没有任何完整人脸", ev["reason"])

    def test_out_of_bounds_crop_invalid(self):
        ev = evaluate_crop(crop("c1", 90, 90, 20, 20), [face("f1", "A", 92, 92)], 100, 100)
        self.assertEqual(ev["status"], "invalid")


class SolverTests(unittest.TestCase):
    def _state(self):
        return {"roster": ["A", "B", "C"], "images": [
            {"id": "i1", "filename": "i1.png", "width": 100, "height": 100,
             "faces": [face("f1", "A", 5, 5), face("f2", "B", 30, 5)],
             "crops": [crop("c1", 0, 0, 20, 20), crop("c2", 0, 0, 50, 20)]},
            {"id": "i2", "filename": "i2.png", "width": 100, "height": 100,
             "faces": [face("f3", "C", 5, 5)],
             "crops": [crop("c3", 0, 0, 20, 20), crop("c4", 0, 0, 8, 8)]},
        ]}

    def test_solver_picks_one_crop_per_image_and_covers_all(self):
        state = self._state()
        result = solve(annotate(state))
        self.assertTrue(result["solvable"])
        # c2 covers A+B on i1, c3 covers C on i2; c1 alone cannot cover B
        sol = result["solutions"][0]
        ids = {(e["image_id"], e["crop_id"]) for e in sol}
        self.assertEqual(ids, {("i1", "c2"), ("i2", "c3")})
        covered = sorted(n for e in sol for n in e["names"])
        self.assertEqual(covered, ["A", "B", "C"])

    def test_truncating_crop_is_excluded(self):
        state = self._state()
        # c4 (8x8) truncates C's 10x10 face on i2 -> only c3 remains viable
        annotate(state)
        i2 = state["images"][1]
        self.assertEqual(i2["crops"][0]["status"], "ok")
        self.assertEqual(i2["crops"][1]["status"], "invalid")

    def test_unsolvable_when_name_uncoverable(self):
        state = self._state()
        state["roster"].append("Z")
        result = solve(annotate(state))
        self.assertFalse(result["solvable"])
        self.assertIn("Z", result["diagnosis"])

    def test_image_one_crop_constraint_creates_conflict(self):
        # Both A and B only appear on the same image, but no single crop
        # contains both -> impossible even though each name is coverable.
        state = {"roster": ["A", "B"], "images": [{
            "id": "i1", "filename": "i.png", "width": 100, "height": 100,
            "faces": [face("f1", "A", 5, 5), face("f2", "B", 60, 5)],
            "crops": [crop("c1", 0, 0, 20, 20), crop("c2", 55, 0, 20, 20)],
        }]}
        result = solve(annotate(state))
        self.assertFalse(result["solvable"])
        self.assertIn("每图至多一框", result["diagnosis"])

    def test_extra_non_roster_face_is_allowed(self):
        state = {"roster": ["A"], "images": [{
            "id": "i1", "filename": "i.png", "width": 100, "height": 100,
            "faces": [face("f1", "A", 5, 5), face("f2", "X", 30, 5)],
            "crops": [crop("c1", 0, 0, 50, 20)],
        }]}
        result = summarize(state)
        self.assertTrue(result["solvable"])
        self.assertEqual(state["images"][0]["crops"][0]["extra_names"], ["X"])

    def test_duplicate_name_in_one_crop_rejected(self):
        state = {"roster": ["A"], "images": [{
            "id": "i1", "filename": "i.png", "width": 100, "height": 100,
            "faces": [face("f1", "A", 5, 5), face("f2", "A", 30, 5)],
            "crops": [crop("c1", 0, 0, 50, 20)],
        }]}
        summarize(state)
        self.assertEqual(state["images"][0]["crops"][0]["status"], "invalid")

    def test_empty_roster_reports_reason(self):
        result = solve({"roster": [], "images": []})
        self.assertFalse(result["solvable"])
        self.assertIn("名单为空", result["diagnosis"])

    def test_multiple_solutions_enumerated(self):
        # A appears alone in two images -> two solutions for roster [A]
        state = {"roster": ["A"], "images": [
            {"id": "i1", "filename": "a.png", "width": 100, "height": 100,
             "faces": [face("f1", "A", 5, 5)], "crops": [crop("c1", 0, 0, 20, 20)]},
            {"id": "i2", "filename": "b.png", "width": 100, "height": 100,
             "faces": [face("f2", "A", 5, 5)], "crops": [crop("c2", 0, 0, 20, 20)]},
        ]}
        result = solve(annotate(state))
        self.assertTrue(result["solvable"])
        self.assertEqual(len(result["solutions"]), 2)

    def test_solution_limit_truncation_flag(self):
        # 5 images, each carrying an independent A-crop.  Exact cover of [A]
        # picks exactly one of them -> 5 solutions; cap enumeration at 3.
        images = []
        for i in range(5):
            images.append({
                "id": f"i{i}", "filename": f"{i}.png", "width": 100, "height": 100,
                "faces": [face(f"f{i}", "A", 5, 5)],
                "crops": [crop(f"c{i}", 0, 0, 20, 20)],
            })
        state = {"roster": ["A"], "images": images}
        result = solve(annotate(state), limit=3)
        self.assertTrue(result["solvable"])
        self.assertEqual(len(result["solutions"]), 3)
        self.assertTrue(result["truncated"])
        # without the cap, all five are returned
        full = solve(annotate(state))
        self.assertEqual(len(full["solutions"]), 5)
        self.assertFalse(full["truncated"])


class SampleTests(unittest.TestCase):
    def test_synthetic_sample_is_solvable_and_matches_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            state = generate_sample(store)
            result = summarize(state)
            self.assertTrue(result["solvable"], result["diagnosis"])
            # every roster member covered exactly once in every solution
            for sol in result["solutions"]:
                names = sorted(n for e in sol for n in e["names"])
                self.assertEqual(names, sorted(state["roster"]))
                images_used = [e["image_id"] for e in sol]
                self.assertEqual(len(images_used), len(set(images_used)))
            # the spec deliberately includes truncating crops -> rejected
            invalid = [c for im in state["images"] for c in im["crops"]
                       if c["status"] == "invalid"]
            self.assertTrue(invalid)
            # sample photo files really exist on disk as PNGs
            for im in state["images"]:
                self.assertTrue(store.image_path(im["id"]).exists())

    def test_sample_spec_dimensions(self):
        spec = sample_spec()
        self.assertEqual(len(spec["photos"]), 3)
        self.assertLessEqual(len(spec["photos"]), 12)
        for photo in spec["photos"]:
            self.assertLessEqual(len(photo["crops"]), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
