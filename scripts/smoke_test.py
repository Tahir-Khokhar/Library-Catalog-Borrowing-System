"""Manual smoke test of the service layer (developer tool, not a unit test).

Run: python manage.py shell < scripts/smoke_test.py
Verifies: registration → book/copies → issue → limit → overdue return + fine
→ payment → reservation FIFO → expiry. Prints PASS/FAIL per step and exits
non-zero on failure. Cleans up nothing (run on a disposable database).
"""

import os
import sys
import uuid
from datetime import timedelta
from decimal import Decimal

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.catalog import services as catalog
from apps.catalog.isbn import _isbn13_check_digit
from apps.catalog.models import Book, BookCopy, CopyStatus
from apps.circulation import services as circulation
from apps.circulation.models import Loan, ReservationStatus
from apps.finance import services as finance
from apps.finance.models import Fine, FineStatus
from apps.members import services as members

User = get_user_model()

failures = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def expect_service_error(name, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except Exception as exc:
        from core.exceptions import ServiceError

        check(name, isinstance(exc, ServiceError), f"got {type(exc).__name__}: {exc}")
        return exc
    check(name, False, "no error raised")
    return None


staff = User.objects.filter(username="smoke-staff").first() or User.objects.create_superuser(
    "smoke-staff", "staff@example.org", "smoke-staff-password-123"
)
suffix = uuid.uuid4().hex[:8]


def random_isbn13() -> str:
    """Random valid 978-prefixed ISBN-13 so repeated smoke runs never collide."""
    import random

    body = "978" + "".join(random.choice("0123456789") for _ in range(9))
    return body + _isbn13_check_digit(body)


member = members.register_member(
    username=f"smoke-{suffix}",
    email=f"smoke-{suffix}@example.org",
    password="smoke-password-123",
    first_name="Smoke",
    last_name="Tester",
)
check("member registered with card", member.card_number.startswith("LIB-"))
check("membership active", member.effective_status == "active")

smoke_isbn = random_isbn13()
book = catalog.create_book(
    title=f"Smoke Test Book {suffix}",
    authors=["A. Author"],
    publisher="Smoke Press",
    categories=["Testing"],
    publication_year=2020,
    isbn_13=smoke_isbn,
    copies=2,
)
check("book created with 2 copies", book.copies.count() == 2)
check("isbn13 accepted", book.isbn_13 == smoke_isbn)

copy1, copy2 = list(book.copies.all())
loan1 = circulation.issue_book_copy(copy_id=copy1.pk, member_id=member.pk, staff_user=staff)
check("loan created", loan1.due_on == timezone.localdate() + timedelta(days=21))
check("copy now on loan", BookCopy.objects.get(pk=copy1.pk).status == CopyStatus.ON_LOAN)
check("borrow_count incremented", Book.objects.get(pk=book.pk).borrow_count == 1)

# Duplicate issue of same copy rejected
expect_service_error(
    "duplicate issue rejected",
    circulation.issue_book_copy,
    copy_id=copy1.pk,
    member_id=member.pk,
    staff_user=staff,
)

# Loan limit: policy default 5, one already active
for _ in range(4):
    extra_book = catalog.create_book(title=f"Filler {uuid.uuid4().hex[:6]}", copies=1)
    circulation.issue_book_copy(
        copy_id=extra_book.copies.first().pk, member_id=member.pk, staff_user=staff
    )
expect_service_error(
    "loan limit enforced",
    circulation.issue_book_copy,
    copy_id=copy2.pk,
    member_id=member.pk,
    staff_user=staff,
)

# Overdue return: backdate loan1 to 30 days ago, due 10 days ago
Loan.objects.filter(pk=loan1.pk).update(
    issued_at=timezone.now() - timedelta(days=30),
    due_on=timezone.localdate() - timedelta(days=10),
)
loan1 = Loan.objects.get(pk=loan1.pk)
returned = circulation.return_book_copy(loan_id=loan1.pk, staff_user=staff)
days_overdue = (timezone.localdate() - timezone.localdate() - timedelta(days=10)).days
check("loan returned", returned.returned_at is not None)
check(
    "copy back to available (no reservations)",
    BookCopy.objects.get(pk=copy1.pk).status == CopyStatus.AVAILABLE,
)
fine = Fine.objects.filter(loan=loan1).first()
expected_amount = Decimal(f"{max(0, 10 - 3) * 0.50:.2f}")
check(
    "fine assessed = 7 days * 0.50",
    fine is not None and fine.amount == expected_amount,
    f"got {fine.amount if fine else None}",
)

# Payment: partial then full, with duplicate-token protection
payment, created = finance.record_fine_payment(
    fine=fine,
    amount=1.00,
    method="cash",
    staff_user=staff,
    submission_token=uuid.uuid4(),
)
fine.refresh_from_db()
check("partial payment recorded", created and fine.status == FineStatus.PARTIALLY_PAID)
payment2, created2 = finance.record_fine_payment(
    fine=fine,
    amount=fine.outstanding_amount(),
    method="card",
    staff_user=staff,
)
fine.refresh_from_db()
check("full payment recorded", created2 and fine.status == FineStatus.PAID)
replay, created3 = finance.record_fine_payment(
    fine=fine,
    amount=0.01,
    method="cash",
    staff_user=staff,
    submission_token=payment.submission_token,
)
check("duplicate token ignored", not created3 and replay.pk == payment.pk)
expect_service_error(
    "overpayment rejected",
    finance.record_fine_payment,
    fine=fine,
    amount=5,
    method="cash",
    staff_user=staff,
)
expect_service_error(
    "negative payment rejected",
    finance.record_fine_payment,
    fine=fine,
    amount=-1,
    method="cash",
    staff_user=staff,
)

# Reservation FIFO on copy2's book? copy2 belongs to `book` which now has no
# available copies (copy1 returned is available again). Use filler books instead:
fifo_book = catalog.create_book(title=f"FIFO {suffix}", copies=1)
fifo_copy = fifo_book.copies.first()
borrower = members.register_member(
    username=f"fifo-{suffix}",
    email=f"fifo-{suffix}@example.org",
    password="fifo-password-123",
)
second = members.register_member(
    username=f"fifo2-{suffix}",
    email=f"fifo2-{suffix}@example.org",
    password="fifo2-password-123",
)
circulation.issue_book_copy(copy_id=fifo_copy.pk, member_id=member.pk, staff_user=staff)
res1 = circulation.create_reservation(book_id=fifo_book.pk, member=member)
res2 = circulation.create_reservation(book_id=fifo_book.pk, member=borrower)
check("queue positions FIFO", res1.queue_position == 1 and res2.queue_position == 2)
expect_service_error(
    "duplicate active reservation rejected",
    circulation.create_reservation,
    book_id=fifo_book.pk,
    member=member,
)

# Reserve only when nothing available: return the copy -> res1 becomes READY, copy RESERVED
loan_fifo = Loan.objects.filter(copy=fifo_copy, returned_at__isnull=True).first()
circulation.return_book_copy(loan_id=loan_fifo.pk, staff_user=staff)
res1.refresh_from_db()
fifo_copy.refresh_from_db()
check("returned copy allocated to first reservation", res1.status == ReservationStatus.READY)
check("copy held reserved", fifo_copy.status == CopyStatus.RESERVED)
check("second reservation still waiting", res2.status == ReservationStatus.WAITING)

# Issue to the reservation holder fulfils it
loan_ready = circulation.issue_book_copy(
    copy_id=fifo_copy.pk, member_id=member.pk, staff_user=staff
)
res1.refresh_from_db()
check("ready reservation fulfilled on issue", res1.status == ReservationStatus.FULFILLED)

# Expiry: second reservation? still waiting (no free copy). Test expiry path:
circulation.return_book_copy(loan_id=loan_ready.pk, staff_user=staff)
res2.refresh_from_db()
check("res2 became ready", res2.status == ReservationStatus.READY)
circulation.expire_ready_reservations(now=timezone.now() + timedelta(days=30))
res2.refresh_from_db()
fifo_copy.refresh_from_db()
check("expired after deadline", res2.status == ReservationStatus.EXPIRED)
check("copy released to available", fifo_copy.status == CopyStatus.AVAILABLE)

# Suspended member cannot borrow
members.suspend_member(second)
expect_service_error(
    "suspended member blocked",
    circulation.issue_book_copy,
    copy_id=fifo_copy.pk,
    member_id=second.pk,
    staff_user=staff,
)

# Double return rejected
done_loan = Loan.objects.filter(copy=copy1, returned_at__isnull=False).first()
expect_service_error(
    "double return rejected", circulation.return_book_copy, loan_id=done_loan.pk, staff_user=staff
)

# Reversal: ledger stays intact
fine_paid = Fine.objects.filter(loan=loan1).first()
paid_entry = fine_paid.payments.filter(is_reversal=False).first()
reversal = finance.reverse_payment(
    payment=paid_entry, reason="Smoke test correction", staff_user=staff
)
fine_paid.refresh_from_db()
check("reversal reopens fine", fine_paid.status == FineStatus.PARTIALLY_PAID)
check("ledger preserved (3 entries)", fine_paid.payments.count() == 3)
expect_service_error(
    "cannot reverse twice",
    finance.reverse_payment,
    payment=paid_entry,
    reason="again",
    staff_user=staff,
)

# CSV import: valid + invalid rows, preview then commit
import apps.imports.services as import_services
from apps.imports.models import ImportBatch

csv_isbn = random_isbn13()
csv_text = (
    "title,isbn,author,publisher,category,publication_year,copies\n"
    f"Imported Book A {suffix},{csv_isbn},Imp Author,Imp Press,Fiction,2019,2\n"
    f"Imported Book B {suffix},,Imp Author2,Imp Press,Nonfiction,2021,\n"
    "Bad Book,123,Bad Author,Press,,2050,1\n"
    f"Imported Book A {suffix},{csv_isbn},Dup Author,Imp Press,Fiction,2019,1\n"
)
report = import_services.parse_and_validate(csv_text)
check("csv validation: 2 valid rows", len(report["rows"]) == 2, str(report))
check("csv validation: 2 error rows", len(report["row_errors"]) == 2)
check(
    "csv duplicate-in-file detected",
    any("duplicate" in e["errors"][0] for e in report["row_errors"]),
)

from types import SimpleNamespace

upload = SimpleNamespace(name="books.csv", read=lambda size=-1: csv_text.encode("utf-8"))
batch = import_services.run_preview(uploaded_file=upload, staff_user=staff)
check("preview creates batch", batch.status == ImportBatch.Status.PREVIEWED)
before_books = Book.objects.count()
batch = import_services.run_commit(batch_id=batch.pk, staff_user=staff)
check("commit created 2 books", Book.objects.count() == before_books + 2)
imported = Book.objects.filter(title=f"Imported Book A {suffix}").first()
check("imported copies created", imported and imported.copies.count() == 2)
expect_service_error(
    "double commit rejected", import_services.run_commit, batch_id=batch.pk, staff_user=staff
)

# Notification idempotency: on_commit hook
from django.db import transaction

from apps.notifications.services import has_due_notice_been_sent, send_due_date_notice

new_member = members.register_member(
    username=f"notif-{suffix}",
    email=f"notif-{suffix}@example.org",
    password="notif-password-123",
)
notif_book = catalog.create_book(title=f"Notify {suffix}", copies=1)
with transaction.atomic():
    loan = circulation.issue_book_copy(
        copy_id=notif_book.copies.first().pk, member_id=new_member.pk, staff_user=staff
    )
    check("no email log before commit", not has_due_notice_been_sent(loan.pk))
check("email log exists after commit", has_due_notice_been_sent(loan.pk))
check("send twice is no-op", send_due_date_notice(loan.pk) is False)

print()
if failures:
    print(f"SMOKE RESULT: {len(failures)} FAILED -> {failures}")
    sys.exit(1)
print("SMOKE RESULT: ALL CHECKS PASSED")
