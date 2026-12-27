"""Cross-reading comparison for one page: OCR against the native text layer.

compare_page() is the review gate between the two extractors that feed
the WIS+ viewer. OCR is the main text: it is what the reader sees, and
the native text layer is only substituted when OCR produced nothing for
the page. A page is flagged for human review only when the two readings
disagree about facts that matter in a service manual: torque values,
tightening angles and part or tool numbers. Prose wording differences
between OCR and the text layer are expected noise and never flag.

What is compared, and what is ignored:

    * Only the body band of the page is compared. An anchor counts as
      header or footer when its bbox ends in the top or bottom
      BAND_FRACTION slice of the page height; running headers, page
      numbers and copyright lines are excluded from comparison.
    * A value only OCR found is ignored: OCR frequently picks up
      stamps, marginalia and text-layer ghosts that native extraction
      does not see, and that absence is not a disagreement. A value
      only native found IS flagged, because the text layer is the
      authoritative source and OCR losing a spec is worth a look.
    * Torque values are compared on magnitude and unit, normalised so
      that spelling does not matter: "12 Nm", "12Nm", "12 N.m" and
      "12 N m" are one value, and a decimal comma is a decimal point
      ("12,5 Nm" equals "12.5 Nm"). A range compares both ends:
      "20-25 Nm" and "20-25 Nm" agree, "28-25 Nm" does not.
    * Tightening angles ("90 deg", "90°") are compared the same way,
      ranges included: "60-80°" and "60 - 80°" are one value and both
      ends take part in the comparison.
    * Part numbers are matched as tokens: an uppercase alphanumeric
      token, hyphenated or not, that contains at least one letter and
      one digit. A spaced digit-group sequence only counts when it is
      written in the Mercedes shape: an optional letter prefix, then
      digit groups of 3, 3, 2 and 2 digits, plus an optional final
      group of 2 ("201 589 00 21 00", "A 201 540 12 45"), with each
      space optional; such a number is matched on its digits, so the
      spaced and run-together spellings of one number agree. A run of
      eight or more bare digits also counts, so a grouped number still
      matches its unspaced spelling.

Pure function: no files, no PDFs, no database. The caller supplies the
page height in PDF points; anchors are assumed to satisfy the contract
enforced by anchors.validate_anchor().
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Mapping, Optional, Sequence

# Header and footer bands, each as a fraction of the page height,
# measured from the top and bottom edges of the upright page.
BAND_FRACTION = 0.10

# A number is digits with an optional fractional part. Both separators
# are accepted and normalised to "." before comparing, so a decimal
# comma in one reading matches a decimal point in the other.
_NUM = r"\d+(?:[.,]\d+)?"

# A torque value is a number, optionally a range ("20-25 Nm"), followed
# by a torque unit. Unit separators (space, middot, period, hyphen) are
# optional and case does not matter, so "12 Nm", "12Nm", "12 N.m" and
# "12 N m" are one value. A hyphen or en dash between two numbers is a
# range; both ends take part in the comparison.
_TORQUE_RE = re.compile(
    rf"\b({_NUM})(?:\s*[-\u2013]\s*({_NUM}))?\s*"
    r"(N[\u00b7.\-\s]?m|lb[\u00b7.\-\s]?ft|in[\u00b7.\-\s]?lb|ft[\u00b7.\-\s]?lb|kgf[\u00b7.\-\s]?m)\b",
    re.IGNORECASE,
)

# A tightening angle: a number, optionally a range ("60-80°"), followed
# by a degree sign or the word "deg"/"degrees". Compared on magnitude;
# the unit is normalised to the degree sign and a range keeps both ends.
_ANGLE_RE = re.compile(
    rf"\b({_NUM})(?:\s*[-\u2013]\s*({_NUM}))?[ \u00a0]*(?:\u00b0|deg(?:rees)?)(?![A-Za-z])",
    re.IGNORECASE,
)

# A part number candidate is a token of uppercase alphanumerics,
# optionally split by hyphens ("ABC-1234", "AB12"). A token only
# qualifies as a part number when it holds at least one letter and
# one digit, and a hyphen-free token must be at least 4 characters
# long so ordinary words and page numbers do not qualify.
_PART_TOKEN_RE = re.compile(r"\b[A-Z0-9]+(?:-[A-Z0-9]+)*\b")

# A Mercedes-style number written in digit groups, e.g. "201 589 00 21
# 00" or "A 201 540 12 45". Only the printed Mercedes shape counts: an
# optional single letter prefix, then digit groups of 3, 3, 2 and 2
# digits, plus an optional final group of 2, with each space optional.
# Other spaced digit sequences ("10 20 30 40") are prose, not numbers.
# Compared on their digits, so grouping and spacing never create a
# difference.
_GROUP_RE = re.compile(
    r"\b[A-Z]?[ \u00a0]?"
    r"\d{3}[ \u00a0]?\d{3}[ \u00a0]?\d{2}[ \u00a0]?\d{2}(?:[ \u00a0]?\d{2})?\b"
)

# A run of this many or more bare digits also counts as a part number,
# so "201589002100" still matches "201 589 00 21 00".
_MIN_BARE_DIGITS = 8


def _validate_page(page_number: Any, page_height: Any) -> None:
    if not isinstance(page_number, int) or isinstance(page_number, bool) or page_number < 1:
        raise ValueError(f"page_number must be an integer >= 1, got {page_number!r}")
    if not isinstance(page_height, (int, float)) or isinstance(page_height, bool) or page_height <= 0:
        raise ValueError(f"page_height must be a positive number, got {page_height!r}")


def _join_texts(anchors: Sequence[Mapping[str, Any]]) -> str:
    """Join non-empty anchor texts in the order the extractor returned.

    Each extractor returns reading order of the upright page, and that
    order is kept as-is: boxes are never re-sorted here, because on a
    page whose content is rotated inside the PDF the mapped-back boxes
    no longer sort into reading order, and the extractor's order wins.
    """
    return "\n".join(a["text"] for a in anchors if a["text"])


def _in_body_band(anchor: Mapping[str, Any], page_height: float) -> bool:
    """True unless the anchor sits in the top or bottom header/footer band."""
    y0, y1 = anchor["bbox"][1], anchor["bbox"][3]
    band = page_height * BAND_FRACTION
    return y1 > band and y0 < page_height - band


def _body(anchors: Sequence[Mapping[str, Any]], page_height: float) -> list[Mapping[str, Any]]:
    return [a for a in anchors if _in_body_band(a, page_height)]


def _normalise_number(num: str) -> str:
    """Decimal comma becomes decimal point; digits otherwise unchanged."""
    return num.replace(",", ".")


def _torque_values(text: str) -> list[str]:
    """Canonical torque strings: "12NM", ranges as "20-25NM".

    Spelling never affects the value: unit separators and case are
    dropped, a decimal comma becomes a decimal point, and a range keeps
    both ends so each end takes part in the comparison.
    """
    values = []
    for m in _TORQUE_RE.finditer(text):
        low = _normalise_number(m.group(1))
        unit = re.sub(r"[^A-Za-z]", "", m.group(3)).upper()
        if m.group(2) is not None:
            values.append(f"{low}-{_normalise_number(m.group(2))} {unit}")
        else:
            values.append(f"{low} {unit}")
    return values


def _angle_values(text: str) -> list[str]:
    """Canonical angle strings: "90°", ranges as "60-80°".

    A range keeps both ends, so each end takes part in the comparison
    exactly as it does for torque ranges.
    """
    values = []
    for m in _ANGLE_RE.finditer(text):
        low = _normalise_number(m.group(1))
        if m.group(2) is not None:
            values.append(f"{low}-{_normalise_number(m.group(2))}\u00b0")
        else:
            values.append(f"{low}\u00b0")
    return values


def _is_part_number(token: str) -> bool:
    has_letter = any(c.isalpha() for c in token)
    has_digit = any(c.isdigit() for c in token)
    if has_letter and has_digit:
        return "-" in token or len(token) >= 4
    # A bare run of digits only qualifies when it is long enough to be a
    # part or tool number, so page numbers and short counts do not.
    if has_digit and not has_letter:
        return len(token) >= _MIN_BARE_DIGITS
    return False


def _part_numbers(text: str) -> list[str]:
    """Part and tool number tokens, normalised so grouping never matters.

    A hyphenated or mixed token is compared as written. A spaced digit
    sequence only counts when it is written in the Mercedes shape (an
    optional letter prefix, then digit groups of 3, 3, 2, 2 plus an
    optional final 2, each space optional) and is then compared on its
    digits alone, so the spaced and unspaced spellings of one number
    are the same value.
    """
    found = []
    for m in _PART_TOKEN_RE.finditer(text):
        token = m.group(0)
        if _is_part_number(token):
            found.append(token)
    for m in _GROUP_RE.finditer(text):
        digits = re.sub(r"[^0-9]", "", m.group(0))
        if len(digits) >= _MIN_BARE_DIGITS:
            prefix = ""
            for c in m.group(0):
                if c.isalpha():
                    prefix = c.upper()
                    break
            found.append(prefix + digits)
    return found


def _shortfalls(native: Counter, ocr: Counter) -> list[str]:
    """Values native reports more often than OCR does, sorted."""
    return sorted(value for value, count in native.items() if count > ocr.get(value, 0))


def compare_page(
    page_number: int,
    native_anchors: Sequence[Mapping[str, Any]],
    ocr_anchors: Sequence[Mapping[str, Any]],
    page_height: float,
) -> dict[str, Any]:
    """Compare one page's native and OCR readings and decide what the reader sees.

    Returns a dict with:
        page_number  the page the result is about, echoed back
        text         the page text for display: the OCR reading, or the
                     native reading when OCR produced nothing
        text_source  "ocr" or "native", naming what text came from
        native_text  the full native reading, joined for review;
                     None unless the page is flagged
        flag_reason  why the page was flagged; None unless flagged

    A page is flagged when a torque value, a tightening angle or a part
    or tool number appears in the native body band more often than in
    the OCR body band. Header and footer bands are excluded, and values
    only OCR found are ignored. Anchors are read in reading order (top
    to bottom, then left to right); empty anchor texts are dropped when
    joining.
    """
    _validate_page(page_number, page_height)

    native_anchors = list(native_anchors)
    ocr_anchors = list(ocr_anchors)

    ocr_text = _join_texts(ocr_anchors)
    native_text_full = _join_texts(native_anchors)
    text_source = "ocr" if ocr_text else "native"

    # Compare only when both readings exist; with no OCR anchors there
    # is no second reading to disagree with.
    flag_reason: Optional[str] = None
    if ocr_anchors:
        native_body = _body(native_anchors, page_height)
        ocr_body = _body(ocr_anchors, page_height)
        native_torque = Counter(t for a in native_body for t in _torque_values(a["text"]))
        ocr_torque = Counter(t for a in ocr_body for t in _torque_values(a["text"]))
        native_angles = Counter(t for a in native_body for t in _angle_values(a["text"]))
        ocr_angles = Counter(t for a in ocr_body for t in _angle_values(a["text"]))
        native_parts = Counter(p for a in native_body for p in _part_numbers(a["text"]))
        ocr_parts = Counter(p for a in ocr_body for p in _part_numbers(a["text"]))

        reasons = []
        missing_torque = _shortfalls(native_torque, ocr_torque)
        if missing_torque:
            reasons.append(
                "torque values disagree: native reports "
                + ", ".join(missing_torque)
                + ", OCR does not"
            )
        missing_angles = _shortfalls(native_angles, ocr_angles)
        if missing_angles:
            reasons.append(
                "tightening angles disagree: native reports "
                + ", ".join(missing_angles)
                + ", OCR does not"
            )
        missing_parts = _shortfalls(native_parts, ocr_parts)
        if missing_parts:
            reasons.append(
                "part numbers disagree: native reports "
                + ", ".join(missing_parts)
                + ", OCR does not"
            )
        if reasons:
            flag_reason = "; ".join(reasons)

    return {
        "page_number": page_number,
        "text": ocr_text if text_source == "ocr" else native_text_full,
        "text_source": text_source,
        "native_text": native_text_full if flag_reason is not None else None,
        "flag_reason": flag_reason,
    }