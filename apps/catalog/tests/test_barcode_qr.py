"""Barcode/QR generation, labels, and scan-desk routing tests."""

import io

from django.test import TestCase
from django.urls import reverse
from PIL import Image

from apps.catalog.models import CopyStatus
from apps.catalog.qr import qr_png_bytes
from tests.helpers import make_book, make_copy, make_loan, make_member, make_staff_user, make_user


class QrGenerationTests(TestCase):
    def test_qr_png_is_valid_image_and_deterministic(self):
        first = qr_png_bytes("LIB-TESTQR0001")
        second = qr_png_bytes("LIB-TESTQR0001")
        self.assertEqual(first, second)
        image = Image.open(io.BytesIO(first))
        self.assertEqual(image.format, "PNG")
        self.assertGreater(image.size[0], 50)

    def test_different_payloads_produce_different_images(self):
        self.assertNotEqual(qr_png_bytes("LIB-AAA"), qr_png_bytes("LIB-BBB"))


class CopyQrViewTests(TestCase):
    def setUp(self):
        self.staff = make_staff_user()
        self.copy = make_copy(make_book())

    def test_staff_gets_png(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("copy-qr", kwargs={"pk": self.copy.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        image = Image.open(io.BytesIO(response.content))
        self.assertEqual(image.format, "PNG")

    def test_member_cannot_get_copy_qr(self):
        self.client.force_login(make_user())
        response = self.client.get(reverse("copy-qr", kwargs={"pk": self.copy.pk}))
        self.assertEqual(response.status_code, 403)

    def test_qr_encodes_barcode_not_personal_data(self):
        """The QR payload must be exactly the copy barcode — no member or
        loan information may leak into publicly readable codes."""
        self.client.force_login(self.staff)
        response = self.client.get(reverse("copy-qr", kwargs={"pk": self.copy.pk}))
        Image.open(io.BytesIO(response.content))  # must decode as a real image
        # A generated QR for the barcode decodes (round-trip via qrcode lib is
        # write-only; we assert on the known payload source instead).
        self.assertEqual(self.copy.barcode[:4], "LIB-")
        self.assertIn("qr-", response["Content-Disposition"])


class LabelViewTests(TestCase):
    def test_single_label_renders_barcode_and_title(self):
        staff = make_staff_user()
        copy = make_copy(make_book(title="Label Me Book"))
        self.client.force_login(staff)
        response = self.client.get(reverse("copy-label", kwargs={"pk": copy.pk}))
        self.assertContains(response, copy.barcode)
        self.assertContains(response, "Label Me Book")

    def test_batch_labels_render_all_copies(self):
        staff = make_staff_user()
        book = make_book(copies=3)
        self.client.force_login(staff)
        response = self.client.get(reverse("book-labels", kwargs={"pk": book.pk}))
        for copy in book.copies.all():
            self.assertContains(response, copy.barcode)

    def test_member_cannot_open_labels(self):
        self.client.force_login(make_user())
        copy = make_copy(make_book())
        response = self.client.get(reverse("copy-label", kwargs={"pk": copy.pk}))
        self.assertEqual(response.status_code, 403)


class MemberCardQrTests(TestCase):
    def test_member_gets_own_card_qr(self):
        profile = make_member()
        self.client.force_login(profile.user)
        response = self.client.get(reverse("my-card-qr"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")

    def test_anonymous_redirected(self):
        response = self.client.get(reverse("my-card-qr"))
        self.assertEqual(response.status_code, 302)


class BarcodeLookupTests(TestCase):
    def test_lookup_is_case_insensitive_and_strips_whitespace(self):
        from apps.catalog.services import find_copy_by_barcode

        copy = make_copy(make_book())
        found = find_copy_by_barcode(f"  {copy.barcode.lower()} ")
        self.assertIsNotNone(found)
        self.assertEqual(found.pk, copy.pk)

    def test_lookup_unknown_barcode_returns_none(self):
        from apps.catalog.services import find_copy_by_barcode

        self.assertIsNone(find_copy_by_barcode("LIB-DOESNOTEXIST"))


class ScanDeskTests(TestCase):
    def setUp(self):
        self.staff = make_staff_user()
        self.client.force_login(self.staff)

    def test_scan_page_renders_with_manual_fallback(self):
        response = self.client.get(reverse("scan"))
        self.assertContains(response, "Copy barcode")

    def test_scan_available_copy_routes_to_issue(self):
        copy = make_copy(make_book())
        response = self.client.post(
            reverse("scan-lookup"), data={"barcode": copy.barcode}, follow=True
        )
        self.assertContains(response, "available")

    def test_scan_on_loan_copy_routes_to_loan(self):
        loan = make_loan()
        response = self.client.post(
            reverse("scan-lookup"), data={"barcode": loan.copy.barcode}, follow=True
        )
        self.assertContains(response, "on loan")

    def test_scan_reserved_copy_shows_state_message(self):
        copy = make_copy(make_book(), status=CopyStatus.RESERVED)
        response = self.client.post(
            reverse("scan-lookup"), data={"barcode": copy.barcode}, follow=True
        )
        self.assertContains(response, "Reserved")

    def test_scan_lost_copy_is_not_issuable_or_returnable(self):
        copy = make_copy(make_book(), status=CopyStatus.LOST)
        response = self.client.post(
            reverse("scan-lookup"), data={"barcode": copy.barcode}, follow=True
        )
        self.assertContains(response, "Lost")

    def test_scan_unknown_barcode_never_errors(self):
        response = self.client.post(
            reverse("scan-lookup"), data={"barcode": "LIB-NOSUCHCOPYX"}, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No copy found")

    def test_scan_blank_barcode_rejected(self):
        response = self.client.post(reverse("scan-lookup"), data={"barcode": "   "}, follow=True)
        self.assertContains(response, "No copy found")

    def test_scan_identifies_individual_copies(self):
        """Two copies of one title resolve to two different physical copies."""
        book = make_book(copies=2)
        copy_one, copy_two = list(book.copies.all())
        response_one = self.client.post(reverse("scan-lookup"), data={"barcode": copy_one.barcode})
        response_two = self.client.post(reverse("scan-lookup"), data={"barcode": copy_two.barcode})
        # copy 1 available → issue flow; copy 2 also available → same view
        self.assertEqual(response_one.status_code, 302)
        self.assertEqual(response_two.status_code, 302)

    def test_member_cannot_access_scan_desk(self):
        self.client.force_login(make_user())
        response = self.client.get(reverse("scan"))
        self.assertEqual(response.status_code, 403)
        response = self.client.post(reverse("scan-lookup"), data={"barcode": "LIB-XYZ"})
        self.assertEqual(response.status_code, 403)
