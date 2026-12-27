"""Tests for ingestion/compare.py: the OCR vs native cross-reading gate."""

import unittest

from ingestion import anchors, compare

PAGE_HEIGHT = 600.0
BAND = PAGE_HEIGHT * compare.BAND_FRACTION  # 60 points per band

BODY_Y0, BODY_Y1 = 200.0, 220.0
HEADER_Y0, HEADER_Y1 = 10.0, 30.0
FOOTER_Y0, FOOTER_Y1 = 560.0, 580.0


def _anchor(text, *, kind="ocr", y0=BODY_Y0, y1=BODY_Y1, x0=50.0, x1=300.0, index=0):
    """A valid anchor, with the text and vertical band chosen by the test."""
    return anchors.build_anchor(
        anchor_id=f"a{index}",
        doc_id="wis-190e-body",
        page=1,
        source_kind=kind,
        rotation=0,
        cropbox=None,
        bbox=[x0, y0, x1, y1],
        text=text,
    )


class ComparePageTests(unittest.TestCase):
    def test_ocr_is_the_main_text(self):
        result = compare.compare_page(
            1,
            native_anchors=[_anchor("native line", kind="native")],
            ocr_anchors=[_anchor("ocr line", kind="ocr")],
            page_height=PAGE_HEIGHT,
        )
        self.assertEqual(result["text_source"], "ocr")
        self.assertEqual(result["text"], "ocr line")
        self.assertIsNone(result["native_text"])
        self.assertIsNone(result["flag_reason"])
        self.assertEqual(result["page_number"], 1)

    def test_native_used_when_ocr_is_empty(self):
        result = compare.compare_page(
            1,
            native_anchors=[_anchor("native line", kind="native")],
            ocr_anchors=[],
            page_height=PAGE_HEIGHT,
        )
        self.assertEqual(result["text_source"], "native")
        self.assertEqual(result["text"], "native line")
        self.assertIsNone(result["native_text"])
        self.assertIsNone(result["flag_reason"])

    def test_native_used_when_ocr_text_is_empty(self):
        result = compare.compare_page(
            1,
            native_anchors=[_anchor("native line", kind="native")],
            ocr_anchors=[_anchor("", kind="ocr")],
            page_height=PAGE_HEIGHT,
        )
        self.assertEqual(result["text_source"], "native")
        self.assertEqual(result["text"], "native line")

    def test_text_is_joined_in_extractor_order(self):
        # compare keeps the order each extractor returns and never re-sorts
        # by bbox: on a page with rotated content the mapped-back boxes no
        # longer sort into reading order, so the extractor's order wins.
        ocr = [
            _anchor("second line", kind="ocr", y0=300.0, y1=320.0, index=1),
            _anchor("first line", kind="ocr", y0=200.0, y1=220.0, index=2),
            _anchor("left line", kind="ocr", y0=200.0, y1=220.0, x0=400.0, x1=500.0, index=3),
        ]
        result = compare.compare_page(1, native_anchors=[], ocr_anchors=ocr, page_height=PAGE_HEIGHT)
        self.assertEqual(result["text"], "second line\nfirst line\nleft line")

    def test_agreeing_readings_are_not_flagged(self):
        native = [_anchor("Torque 12 Nm, P/N ABC-1234", kind="native")]
        ocr = [_anchor("Torque 12 Nm, P/N ABC-1234", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])
        self.assertIsNone(result["native_text"])

    def test_torque_mismatch_is_flagged(self):
        native = [_anchor("Torque 12 Nm", kind="native")]
        ocr = [_anchor("Torque 15 Nm", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("torque values disagree", result["flag_reason"])
        self.assertIn("12", result["flag_reason"])
        self.assertEqual(result["native_text"], "Torque 12 Nm")
        # The displayed text still comes from OCR.
        self.assertEqual(result["text_source"], "ocr")
        self.assertEqual(result["text"], "Torque 15 Nm")

    def test_torque_mismatch_ignores_case_and_spacing(self):
        native = [_anchor("Torque 12 Nm", kind="native")]
        ocr = [_anchor("Torque 12 nm", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_part_number_mismatch_is_flagged(self):
        native = [_anchor("Use seal ABC-1234", kind="native")]
        ocr = [_anchor("Use seal ABC-1235", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("part numbers disagree", result["flag_reason"])
        self.assertIn("ABC-1234", result["flag_reason"])
        self.assertEqual(result["native_text"], "Use seal ABC-1234")

    def test_ocr_only_values_are_ignored(self):
        native = [_anchor("Torque 12 Nm", kind="native")]
        ocr = [_anchor("Torque 12 Nm", kind="ocr"), _anchor("Torque 99 Nm", kind="ocr", index=1)]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])
        self.assertIsNone(result["native_text"])

    def test_plain_words_are_not_part_numbers(self):
        native = [_anchor("Torque and bolt notes", kind="native")]
        ocr = [_anchor("Torque and bolt notes", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_header_disagreement_is_ignored(self):
        native = [_anchor("Torque 12 Nm", kind="native", y0=HEADER_Y0, y1=HEADER_Y1)]
        ocr = [_anchor("Torque 15 Nm", kind="ocr", y0=HEADER_Y0, y1=HEADER_Y1)]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_footer_disagreement_is_ignored(self):
        native = [_anchor("Torque 12 Nm", kind="native", y0=FOOTER_Y0, y1=FOOTER_Y1)]
        ocr = [_anchor("Torque 15 Nm", kind="ocr", y0=FOOTER_Y0, y1=FOOTER_Y1)]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_no_flags_without_an_ocr_reading(self):
        native = [_anchor("Torque 12 Nm, P/N ABC-1234", kind="native")]
        result = compare.compare_page(1, native, [], PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_empty_page(self):
        result = compare.compare_page(1, native_anchors=[], ocr_anchors=[], page_height=PAGE_HEIGHT)
        self.assertEqual(result, {
            "page_number": 1,
            "text": "",
            "text_source": "native",
            "native_text": None,
            "flag_reason": None,
        })

    def test_invalid_page_number_raises(self):
        with self.assertRaises(ValueError):
            compare.compare_page(0, [], [], PAGE_HEIGHT)

    def test_invalid_page_height_raises(self):
        with self.assertRaises(ValueError):
            compare.compare_page(1, [], [], 0)

    def test_pure_and_deterministic(self):
        native = [_anchor("Torque 12 Nm, P/N ABC-1234", kind="native")]
        ocr = [_anchor("Torque 15 Nm, P/N ABC-9999", kind="ocr")]
        native_copy = [dict(a) for a in native]
        ocr_copy = [dict(a) for a in ocr]
        first = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        second = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertEqual(first, second)
        # Inputs were not mutated.
        self.assertEqual(native, native_copy)
        self.assertEqual(ocr, ocr_copy)

    def test_no_em_dashes_anywhere_in_the_result(self):
        native = [_anchor("Torque 12 Nm, P/N ABC-1234", kind="native")]
        ocr = [_anchor("Torque 15 Nm, P/N ABC-9999", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        for value in result.values():
            if isinstance(value, str):
                self.assertNotIn("\u2014", value)


class TorqueNormalisationTests(unittest.TestCase):
    def test_torque_spelling_variants_are_one_value(self):
        # "12 Nm", "12Nm", "12 N.m" and "12 N m" must all compare equal.
        native = [_anchor("Torque 12 Nm", kind="native")]
        for variant in ("12Nm", "12 N.m", "12 N m", "12 nm", "12  Nm", "12 N\u00b7m"):
            with self.subTest(variant=variant):
                ocr = [_anchor(f"Torque {variant}", kind="ocr")]
                result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
                self.assertIsNone(result["flag_reason"])

    def test_decimal_comma_torque(self):
        # A decimal comma is a decimal point, so "12,5" equals "12.5"
        # but differs from "12,8".
        native = [_anchor("Torque 12,5 Nm", kind="native")]
        ocr_dot = [_anchor("Torque 12.5 Nm", kind="ocr")]
        result = compare.compare_page(1, native, ocr_dot, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

        ocr_comma = [_anchor("Torque 12,8 Nm", kind="ocr")]
        result = compare.compare_page(1, native, ocr_comma, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("torque values disagree", result["flag_reason"])
        self.assertIn("12.5", result["flag_reason"])

    def test_torque_range_compares_both_ends(self):
        # "20-25 Nm" differs from "28-25 Nm": the first end matters.
        native = [_anchor("Torque 20-25 Nm", kind="native")]
        ocr_same = [_anchor("Torque 20-25 Nm", kind="ocr")]
        self.assertIsNone(compare.compare_page(1, native, ocr_same, PAGE_HEIGHT)["flag_reason"])

        ocr_diff = [_anchor("Torque 28-25 Nm", kind="ocr")]
        result = compare.compare_page(1, native, ocr_diff, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("torque values disagree", result["flag_reason"])
        self.assertIn("20-25", result["flag_reason"])

    def test_tightening_angle_mismatch_is_flagged(self):
        native = [_anchor("Tighten to 90\u00b0", kind="native")]
        ocr = [_anchor("Tighten to 60\u00b0", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("tightening angles disagree", result["flag_reason"])
        self.assertIn("90\u00b0", result["flag_reason"])
        self.assertEqual(result["native_text"], "Tighten to 90\u00b0")

    def test_tightening_angle_spelling_variants_are_one_value(self):
        native = [_anchor("Tighten to 90\u00b0", kind="native")]
        for variant in ("90 \u00b0", "90deg", "90 deg", "90 degrees"):
            with self.subTest(variant=variant):
                ocr = [_anchor(f"Tighten to {variant}", kind="ocr")]
                result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
                self.assertIsNone(result["flag_reason"])

    def test_angle_range_compares_both_ends(self):
        # "60-80\u00b0" differs from "50-80\u00b0": the first end matters.
        native = [_anchor("Tighten 60-80\u00b0", kind="native")]
        ocr_same = [_anchor("Tighten 60-80\u00b0", kind="ocr")]
        self.assertIsNone(compare.compare_page(1, native, ocr_same, PAGE_HEIGHT)["flag_reason"])

        ocr_diff = [_anchor("Tighten 50-80\u00b0", kind="ocr")]
        result = compare.compare_page(1, native, ocr_diff, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("tightening angles disagree", result["flag_reason"])
        self.assertIn("60-80\u00b0", result["flag_reason"])

    def test_angle_range_spacing_does_not_matter(self):
        # "60 - 80\u00b0" and "60-80\u00b0" are one value.
        native = [_anchor("Tighten 60-80\u00b0", kind="native")]
        for variant in ("60 - 80\u00b0", "60-80 \u00b0", "60\u201380\u00b0"):
            with self.subTest(variant=variant):
                ocr = [_anchor(f"Tighten {variant}", kind="ocr")]
                result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
                self.assertIsNone(result["flag_reason"])


class MercedesNumberTests(unittest.TestCase):
    def test_digit_group_part_number_matches_ungrouped(self):
        # "201 589 00 21 00" and "201589002100" are one number.
        native = [_anchor("Part 201 589 00 21 00", kind="native")]
        for variant in ("201589002100", "201 589 00 21 00", "201\u00a0589\u00a000\u00a021\u00a000"):
            with self.subTest(variant=variant):
                ocr = [_anchor(f"Part {variant}", kind="ocr")]
                result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
                self.assertIsNone(result["flag_reason"])

    def test_digit_group_part_number_mismatch_is_flagged(self):
        native = [_anchor("Part 201 589 00 21 00", kind="native")]
        ocr = [_anchor("Part 202 589 00 21 00", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("part numbers disagree", result["flag_reason"])
        self.assertIn("201589002100", result["flag_reason"])

    def test_letter_prefixed_digit_group(self):
        # "A 201 540 12 45" matches the same number without spaces.
        native = [_anchor("P/N A 201 540 12 45", kind="native")]
        for variant in ("A2015401245", "A 201 540 12 45", "A 201540 12 45"):
            with self.subTest(variant=variant):
                ocr = [_anchor(f"P/N {variant}", kind="ocr")]
                result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
                self.assertIsNone(result["flag_reason"])

    def test_letter_prefixed_digit_group_mismatch_is_flagged(self):
        native = [_anchor("P/N A 201 540 12 45", kind="native")]
        ocr = [_anchor("P/N A 201 540 12 46", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNotNone(result["flag_reason"])
        self.assertIn("part numbers disagree", result["flag_reason"])
        self.assertIn("A2015401245", result["flag_reason"])

    def test_short_digit_groups_are_not_part_numbers(self):
        # Prose with ordinary short numbers must not gain a new category.
        native = [_anchor("Step 1 of 3, see pages 4 to 6", kind="native")]
        ocr = [_anchor("Step 1 of 4, see pages 4 to 6", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_mercedes_shape_required_for_spaced_groups(self):
        # Only the 3, 3, 2, 2 (plus an optional final 2) shape counts,
        # so "10 20 30 40" must not be a part number.
        native = [_anchor("Settings 10 20 30 40", kind="native")]
        ocr = [_anchor("Settings 10 20 30 41", kind="ocr")]
        result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
        self.assertIsNone(result["flag_reason"])

    def test_leading_digit_grouped_number_still_matches(self):
        # "1 201 589 00 07" holds the Mercedes shape once the stray
        # leading "1" is set aside, so it matches "201 589 00 07".
        native = [_anchor("Part 1 201 589 00 07", kind="native")]
        for variant in ("201 589 00 07", "2015890007", "201\u00a0589\u00a000\u00a007"):
            with self.subTest(variant=variant):
                ocr = [_anchor(f"Part {variant}", kind="ocr")]
                result = compare.compare_page(1, native, ocr, PAGE_HEIGHT)
                self.assertIsNone(result["flag_reason"])


if __name__ == "__main__":
    unittest.main()