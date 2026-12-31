"""Factory helpers shared across the test suite (no fixtures, no magic)."""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.catalog.isbn import _isbn13_check_digit
from apps.catalog.models import CopyCondition, CopyStatus
from apps.catalog.services import create_book
from apps.circulation import services as circulation
from apps.circulation.models import Loan
from apps.finance.models import LibraryPolicy
from apps.members.models import MemberProfile
from apps.members.services import register_member

User = get_user_model()

_counter = {"n": 0}


def unique_suffix() -> str:
    _counter["n"] += 1
    return f"{_counter['n']:04d}"


def valid_isbn13() -> str:
    """Deterministic-ish unique valid ISBN-13 for test data."""
    _counter["n"] += 1
    body = "978" + f"{_counter['n']:09d}"
    return body + _isbn13_check_digit(body)


def make_user(username: str | None = None, *, is_staff=False, is_superuser=False, email=""):
    username = username or f"user-{unique_suffix()}"
    if is_superuser:
        return User.objects.create_superuser(username, email or f"{username}@example.org", "super-secure-pass-123")
    return User.objects.create_user(
        username, email or f"{username}@example.org", "regular-secure-pass-123", is_staff=is_staff
    )


def make_staff_user(**kwargs):
    """Staff user assigned to the Librarians group (the real permission path)."""
    from django.contrib.auth.models import Group

    user = make_user(**kwargs, is_staff=True)
    group, _ = Group.objects.get_or_create(name="Librarians")
    user.groups.add(group)
    return user


def make_member(*, status="active", expires_on=None, user=None):
    """Member profile with an active membership one year out by default."""
    if user is None:
        user = make_user()
    profile = MemberProfile(
        user=user,
        status=status,
        membership_expires_on=expires_on or (timezone.localdate() + timedelta(days=365)),
    )
    profile.save()
    return profile


def make_book(*, title=None, isbn_13=None, copies=1, **kwargs):
    return create_book(
        title=title or f"Test Book {unique_suffix()}",
        authors=kwargs.pop("authors", ["Test Author"]),
        isbn_13=isbn_13 or valid_isbn13(),
        copies=copies,
        **kwargs,
    )


def make_copy(book, *, status: str = CopyStatus.AVAILABLE):
    from apps.catalog.services import create_copy

    copy = create_copy(book, condition=CopyCondition.GOOD)
    if status != CopyStatus.AVAILABLE:
        copy.status = status
        copy.save(update_fields=["status", "updated_at"])
    return copy


def make_loan(*, copy=None, member=None, staff=None, due_on=None, issued_at=None):
    staff = staff or make_staff_user()
    copy = copy or make_copy(make_book())
    member = member or make_member()
    loan = circulation.issue_book_copy(
        copy_id=copy.pk, member_id=member.pk, staff_user=staff, due_on=due_on
    )
    if issued_at is not None:
        Loan.objects.filter(pk=loan.pk).update(issued_at=issued_at)
        loan.refresh_from_db()
    return loan


def backdate_loan(loan: Loan, *, issued_days_ago: int, due_days_ago: int = 0):
    """Backdate a loan so it is overdue by a controlled amount."""
    now = timezone.now()
    Loan.objects.filter(pk=loan.pk).update(
        issued_at=now - timedelta(days=issued_days_ago),
        due_on=timezone.localdate() - timedelta(days=due_days_ago),
    )
    loan.refresh_from_db()
    return loan


def get_policy() -> LibraryPolicy:
    from apps.finance.services import get_active_policy

    return get_active_policy()


def csv_bytes(*rows: str) -> bytes:
    header = "title,isbn,author,publisher,category,publication_year,copies"
    return ("\n".join([header, *rows]) + "\n").encode("utf-8")


class FakeUpload:
    """Minimal stand-in for an UploadedFile in import service tests."""

    def __init__(self, name: str, data: bytes):
        self.name = name
        self._data = data

    def read(self, size=-1):
        return self._data if size == -1 else self._data[:size]

    @property
    def size(self):
        return len(self._data)
