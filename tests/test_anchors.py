"""Tests for ingestion/anchors.py: anchor schema validation and page helpers."""

import unittest

from ingestion import anchors


def _anchor(**overrides):
    """A valid anchor, with any fields overridden for the test."""
    base = {
        "anchor_id": "a1",
        "doc_id": "wis-190e-body",
        "page": 3,
        "source_kind": "native",
        "rotation": 0,
        "cropbox": None,
        "bbox": [10.0, 20.0, 100.0, 40.0],
        "text": "Torque 30 Nm",
        "text_sha256": anchors.compute_text_sha256("Torque 30 Nm"),
    }
    base.update(overrides)
    return base


class TestValidateAnchor(unittest.TestCase):
    def test_valid_anchor_passes(self):
        anchors.validate_anchor(_anchor())
        anchors.validate_anchor(_anchor(source_kind="ocr", rotation=90, cropbox=[0, 0, 595, 842]))

    def test_missing_and_unknown_fields(self):
        with self.assertRaises(ValueError):
            anchors.validate_anchor({k: v for k, v in _anchor().items() if k != "page"})
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(bogus=1))

    def test_empty_id_and_doc_id_rejected(self):
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(anchor_id=""))
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(doc_id=""))

    def test_bad_page_rejected(self):
        for bad in (0, -1, 1.5, True, "3"):
            with self.assertRaises(ValueError):
                anchors.validate_anchor(_anchor(page=bad))

    def test_float_page_with_integer_value_accepted(self):
        anchors.validate_anchor(_anchor(page=3.0))  # JSON round-trips may give floats

    def test_bad_source_kind_rejected(self):
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(source_kind="scan"))

    def test_bad_rotation_rejected(self):
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(rotation=45))

    def test_bad_bbox_rejected(self):
        for bad in ([0, 0, 0, 10], [0, 0, -1, 10], [0, 0, 10], "0,0,10,10", [0, 0, 10, True]):
            with self.assertRaises(ValueError):
                anchors.validate_anchor(_anchor(bbox=bad))

    def test_bad_cropbox_rejected(self):
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(cropbox=[0, 0, 10]))

    def test_text_sha256_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            anchors.validate_anchor(_anchor(text_sha256="deadbeef"))

    def test_compute_text_sha256_is_stable(self):
        self.assertEqual(anchors.compute_text_sha256("abc"), anchors.compute_text_sha256("abc"))
        self.assertNotEqual(anchors.compute_text_sha256("abc"), anchors.compute_text_sha256("abd"))
        self.assertEqual(len(anchors.compute_text_sha256("")), 64)


class TestUprightBbox(unittest.TestCase):
    # Raw page 400x600 pt, box in the top-left corner.
    W, H = 400.0, 600.0
    BOX = [10.0, 20.0, 100.0, 40.0]

    def test_rotation_0_is_identity(self):
        self.assertEqual(anchors.upright_bbox(self.BOX, 0, self.W, self.H), self.BOX)

    def test_rotation_90_swaps_and_flips(self):
        # Clockwise 90: raw top-left corner lands at the upright top-right.
        self.assertEqual(anchors.upright_bbox(self.BOX, 90, self.W, self.H), [560.0, 10.0, 580.0, 100.0])

    def test_rotation_180_reflects_both_axes(self):
        self.assertEqual(anchors.upright_bbox(self.BOX, 180, self.W, self.H), [300.0, 560.0, 390.0, 580.0])

    def test_rotation_270_swaps_and_flips(self):
        # Clockwise 270: raw top-left corner lands at the upright bottom-left.
        self.assertEqual(anchors.upright_bbox(self.BOX, 270, self.W, self.H), [20.0, 300.0, 40.0, 390.0])

    def test_90_then_270_round_trips(self):
        once = anchors.upright_bbox(self.BOX, 90, self.W, self.H)
        # Upright page after a 90 rotation is H wide and W tall.
        twice = anchors.upright_bbox(once, 270, self.H, self.W)
        self.assertEqual(twice, self.BOX)

    def test_90_and_270_agree_on_extent(self):
        # Both swaps must produce the same box extents, mirrored across
        # the upright page. A transposed extractor would show up here.
        r90 = anchors.upright_bbox(self.BOX, 90, self.W, self.H)
        r270 = anchors.upright_bbox(self.BOX, 270, self.W, self.H)
        self.assertEqual(r90[2] - r90[0], r270[2] - r270[0])  # width preserved
        self.assertEqual(r90[3] - r90[1], r270[3] - r270[1])  # height preserved

    def test_result_stays_inside_upright_page(self):
        for rot in (0, 90, 180, 270):
            box = anchors.upright_bbox(self.BOX, rot, self.W, self.H)
            width, height = (self.W, self.H) if rot in (0, 180) else (self.H, self.W)
            self.assertGreaterEqual(box[0], 0)
            self.assertGreaterEqual(box[1], 0)
            self.assertLessEqual(box[2], width)
            self.assertLessEqual(box[3], height)

    def test_bad_arguments(self):
        for rot in (45, "90"):
            with self.assertRaises(ValueError):
                anchors.upright_bbox(self.BOX, rot, self.W, self.H)
        for dims in ((0, self.H), (self.W, -1), (True, self.H)):
            with self.assertRaises(ValueError):
                anchors.upright_bbox(self.BOX, 90, *dims)
        with self.assertRaises(ValueError):
            anchors.upright_bbox([0, 0, 0, 10], 90, self.W, self.H)


class TestPageHelpers(unittest.TestCase):
    def test_group_by_page(self):
        grouped = anchors.group_by_page([_anchor(page=p) for p in (3, 1, 3, 2)])
        self.assertEqual(list(grouped), [1, 2, 3])
        self.assertEqual(len(grouped[3]), 2)

    def test_slice_pages_inclusive(self):
        found = anchors.slice_pages([_anchor(page=p) for p in (1, 2, 3, 4, 5)], 2, 4)
        self.assertEqual([a["page"] for a in found], [2, 3, 4])

    def test_slice_pages_keeps_input_order_within_page(self):
        found = anchors.slice_pages([_anchor(page=1, anchor_id=x) for x in "cba"], 1, 1)
        self.assertEqual([a["anchor_id"] for a in found], list("cba"))

    def test_slice_pages_validates_range(self):
        with self.assertRaises(ValueError):
            anchors.slice_pages([], 0, 5)
        with self.assertRaises(ValueError):
            anchors.slice_pages([], 5, 4)

    def test_slice_pages_empty_result(self):
        self.assertEqual(anchors.slice_pages([_anchor(page=9)], 1, 2), [])


if __name__ == "__main__":
    unittest.main()