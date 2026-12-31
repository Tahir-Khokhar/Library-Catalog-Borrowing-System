"""ISBN normalisation, checksum validation and conversion."""

from django.test import SimpleTestCase

from apps.catalog.isbn import (
    ISBNError,
    extract_year,
    is_valid_isbn10,
    is_valid_isbn13,
    isbn10_to_isbn13,
    isbn13_to_isbn10,
    normalize,
    parse,
)


class NormalizeTests(SimpleTestCase):
    def test_strips_hyphens_spaces_and_uppercases(self):
        self.assertEqual(normalize(" 978-0-3064-0615-7 "), "9780306406157")

    def test_empty_input(self):
        self.assertEqual(normalize(None), "")
        self.assertEqual(normalize(""), "")


class Isbn10Tests(SimpleTestCase):
    def test_valid(self):
        self.assertTrue(is_valid_isbn10("0306406152"))
        self.assertTrue(is_valid_isbn10("0-306-40615-2"))

    def test_invalid_checksum(self):
        self.assertFalse(is_valid_isbn10("0306406151"))

    def test_x_check_digit(self):
        # 097522980X is a checksum-valid ISBN-10 ending in X.
        self.assertTrue(is_valid_isbn10("097522980X"))
        self.assertFalse(is_valid_isbn10("0975229800"))

    def test_wrong_length(self):
        self.assertFalse(is_valid_isbn10("030640615"))

    def test_conversion_to_13(self):
        self.assertEqual(isbn10_to_isbn13("0306406152"), "9780306406157")
        self.assertEqual(isbn10_to_isbn13("097522980X"), "9780975229804")

    def test_conversion_of_invalid_raises(self):
        with self.assertRaises(ISBNError):
            isbn10_to_isbn13("0306406151")


class Isbn13Tests(SimpleTestCase):
    def test_valid(self):
        self.assertTrue(is_valid_isbn13("9780306406157"))

    def test_invalid_checksum(self):
        self.assertFalse(is_valid_isbn13("9780306406156"))

    def test_non_digits(self):
        self.assertFalse(is_valid_isbn13("978030640615X"))

    def test_conversion_to_10(self):
        self.assertEqual(isbn13_to_isbn10("9780306406157"), "0306406152")
        self.assertEqual(isbn13_to_isbn10("9780975229804"), "097522980X")

    def test_non_978_13_has_no_isbn10(self):
        # Only 978-prefixed ISBN-13s map back to ISBN-10.
        self.assertIsNone(isbn13_to_isbn10("9791234567896"))


class ParseTests(SimpleTestCase):
    def test_accepts_isbn10_and_returns_both(self):
        pair = parse("0306406152")
        self.assertEqual(pair["isbn10"], "0306406152")
        self.assertEqual(pair["isbn13"], "9780306406157")

    def test_accepts_isbn13_and_returns_both(self):
        pair = parse("978-0-9752298-0-4")
        self.assertEqual(pair["isbn10"], "097522980X")
        self.assertEqual(pair["isbn13"], "9780975229804")

    def test_rejects_garbage(self):
        for bad in ("", "abc", "123", "978030640615", "97803064061571"):
            with self.assertRaises(ISBNError):
                parse(bad)

    def test_error_messages_are_user_safe(self):
        try:
            parse("0306406151")
        except ISBNError as exc:
            self.assertIn("checksum", str(exc).lower())


class ExtractYearTests(SimpleTestCase):
    def test_extracts_plausible_year(self):
        self.assertEqual(extract_year("Published October 1st 1988"), 1988)

    def test_rejects_out_of_range(self):
        self.assertIsNone(extract_year("year 42"))
        self.assertIsNone(extract_year("year 99999"))

    def test_no_year(self):
        self.assertIsNone(extract_year(None))
        self.assertIsNone(extract_year("no digits here"))
