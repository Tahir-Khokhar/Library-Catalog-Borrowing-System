"""Analytics service, dashboard, and export tests."""

from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.analytics.charts import svg_bar_chart
from apps.analytics.services import build_report, parse_range
from apps.circulation.models import Loan
from tests.helpers import (
    backdate_loan,
    make_book,
    make_loan,
    make_member,
    make_staff_user,
    make_user,
)


class ParseRangeTests(TestCase):
    def test_default_trailing_range(self):
        start, end, error = parse_range(None, None)
        self.assertIsNone(error)
        self.assertEqual((end - start).days, 90)
        self.assertEqual(end, timezone.localdate())

    def test_valid_explicit_range(self):
        start, end, error = parse_range("2026-01-01", "2026-03-31")
        self.assertIsNone(error)
        self.assertEqual(start, date(2026, 1, 1))
        self.assertEqual(end, date(2026, 3, 31))

    def test_invalid_dates_fall_back_with_error(self):
        start, end, error = parse_range("not-a-date", "also-bad")
        self.assertIsNotNone(error)
        self.assertEqual((end - start).days, 90)

    def test_swapped_dates_are_swapped_back(self):
        start, end, error = parse_range("2026-03-01", "2026-01-01")
        self.assertIn("swapped", error)
        self.assertLess(start, end)

    def test_overlong_range_capped(self):
        end = date(2026, 12, 31)
        start, end_out, error = parse_range("2020-01-01", end.isoformat())
        self.assertIn("capped", error)
        self.assertEqual((end_out - start).days, 366 * 2)


class BuildReportTests(TestCase):
    def test_totals_are_accurate(self):
        make_book(copies=2)
        make_book(copies=1, title="Second Book")
        make_member()
        make_member()
        report = build_report(date.today() - timedelta(days=1), date.today())
        self.assertEqual(report["totals"]["books"], 2)
        self.assertEqual(report["totals"]["copies"], 3)
        self.assertEqual(report["totals"]["members"], 2)

    def test_active_and_overdue_counts(self):
        make_loan()  # active, on time
        overdue = make_loan()
        backdate_loan(overdue, issued_days_ago=30, due_days_ago=2)
        report = build_report(date.today() - timedelta(days=60), date.today())
        self.assertEqual(report["totals"]["active_loans"], 2)
        self.assertEqual(report["overdue_loans"], 1)

    def test_most_borrowed_ranks_by_loan_count(self):
        popular = make_book(title="Popular Book", copies=3)
        for copy in popular.copies.all():
            make_loan(copy=copy)
        make_book(title="Lonely Book", copies=1)
        report = build_report(date.today() - timedelta(days=30), date.today())
        top = report["most_borrowed"][0]
        self.assertEqual(top["title"], "Popular Book")
        self.assertEqual(top["loans"], 3)
        lonely = [row for row in report["least_borrowed"] if row["title"] == "Lonely Book"]
        self.assertEqual(lonely[0]["loans"], 0)
        popular_in_least = [
            row for row in report["least_borrowed"] if row["title"] == "Popular Book"
        ]
        self.assertEqual(popular_in_least[0]["loans"], 3)

    def test_monthly_borrowing_groups_by_month(self):
        loan = make_loan()
        Loan.objects.filter(pk=loan.pk).update(issued_at=timezone.now() - timedelta(days=40))
        make_loan()
        report = build_report(date.today() - timedelta(days=90), date.today())
        self.assertEqual(sum(row["count"] for row in report["monthly_borrowing"]), 2)
        self.assertGreaterEqual(len(report["monthly_borrowing"]), 2)

    def test_fine_aggregates(self):
        from decimal import Decimal

        from apps.finance.models import Fine

        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        services = __import__("apps.circulation.services", fromlist=["return_book_copy"])
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        fine = Fine.objects.get(loan=loan)
        from apps.finance import services as finance_services

        finance_services.record_fine_payment(
            fine=fine, amount=Decimal("1.00"), method="cash", staff_user=staff
        )
        today = timezone.localdate()
        report = build_report(today - timedelta(days=5), today)
        self.assertEqual(report["fines_issued"]["count"], 1)
        self.assertEqual(report["fines_collected"]["count"], 1)
        self.assertGreater(report["fines_outstanding"], 0)


class SvgChartTests(TestCase):
    def test_chart_renders_bars_for_data(self):
        svg = svg_bar_chart(["a", "b"], [3, 5], title="Test")
        self.assertIn("<svg", svg)
        self.assertIn("Test", svg)
        self.assertEqual(svg.count("<rect"), 2)

    def test_empty_dataset_renders_empty_state(self):
        svg = svg_bar_chart([], [], title="Empty")
        self.assertIn("No data", svg)
        self.assertNotIn("<rect", svg)

    def test_labels_are_escaped(self):
        svg = svg_bar_chart(["<script>x</script>"], [1], title="T & T")
        self.assertNotIn("<script>", svg)
        self.assertIn("&amp;", svg)


class AnalyticsViewTests(TestCase):
    def setUp(self):
        self.staff = make_staff_user()
        make_loan()

    def test_staff_sees_dashboard_with_real_numbers(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("analytics-dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Active loans")

    def test_date_filter_round_trip(self):
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("analytics-dashboard"),
            data={"start": "2026-01-01", "end": "2026-12-31"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="2026-01-01"')

    def test_invalid_dates_show_warning_not_500(self):
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("analytics-dashboard"), data={"start": "bogus", "end": "bogus"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "not a valid ISO date")

    def test_member_cannot_see_analytics(self):
        self.client.force_login(make_user())
        for name in ("analytics-dashboard", "analytics-export-csv", "analytics-export-pdf"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 403, name)

    def test_anonymous_redirected(self):
        self.assertEqual(self.client.get(reverse("analytics-dashboard")).status_code, 302)

    def test_csv_export_content(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("analytics-export-csv"))
        self.assertEqual(response["Content-Type"], "text/csv")
        body = response.content.decode()
        self.assertIn("Metric,Value", body)
        self.assertIn("Active loans", body)
        self.assertIn("Month,Borrowings", body)

    def test_pdf_export_is_valid_pdf(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("analytics-export-pdf"))
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        # ReportLab writes the EOF marker at the end of every document.
        self.assertIn(b"%%EOF", response.content[-64:])
