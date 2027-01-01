"""Reservation queue: FIFO ordering, allocation, expiry, cancellation."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.catalog.models import CopyStatus
from apps.circulation import services
from apps.circulation.models import Reservation, ReservationStatus
from core.exceptions import ServiceError
from tests.helpers import get_policy, make_book, make_loan, make_member, make_staff_user


class CreateReservationTests(TestCase):
    def test_reserve_when_no_copy_available(self):
        member = make_member()
        book = make_book(copies=1)
        make_loan(copy=book.copies.first(), member=member)  # sole copy now on loan
        reservation = services.create_reservation(book_id=book.pk, member=member)
        self.assertEqual(reservation.status, ReservationStatus.WAITING)

    def test_reserve_rejected_when_copy_available(self):
        member = make_member()
        book = make_book(copies=1)  # copy available
        with self.assertRaises(ServiceError):
            services.create_reservation(book_id=book.pk, member=member)

    def test_duplicate_active_reservation_rejected(self):
        member = make_member()
        other = make_member()
        book = make_book(copies=2)
        make_loan(copy=book.copies.first(), member=member)
        make_loan(copy=book.copies.last(), member=other)
        services.create_reservation(book_id=book.pk, member=member)
        with self.assertRaises(ServiceError):
            services.create_reservation(book_id=book.pk, member=member)

    def test_archived_book_cannot_be_reserved(self):
        from apps.catalog import services as catalog_services

        member = make_member()
        book = make_book(copies=0)
        catalog_services.archive_book(book)
        with self.assertRaises(ServiceError):
            services.create_reservation(book_id=book.pk, member=member)

    def test_suspended_member_cannot_reserve(self):
        member = make_member(status="suspended")
        book = make_book(copies=0)
        with self.assertRaises(ServiceError):
            services.create_reservation(book_id=book.pk, member=member)


class FifoOrderingTests(TestCase):
    def test_queue_position_respects_creation_order(self):
        book = make_book(copies=0)
        m1, m2, m3 = make_member(), make_member(), make_member()
        r1 = services.create_reservation(book_id=book.pk, member=m1)
        r2 = services.create_reservation(book_id=book.pk, member=m2)
        r3 = services.create_reservation(book_id=book.pk, member=m3)
        self.assertEqual((r1.queue_position, r2.queue_position, r3.queue_position), (1, 2, 3))

    def test_same_timestamp_resolves_by_id_tiebreaker(self):
        book = make_book(copies=0)
        m1, m2 = make_member(), make_member()
        r1 = services.create_reservation(book_id=book.pk, member=m1)
        r2 = services.create_reservation(book_id=book.pk, member=m2)
        # Force identical creation timestamps to exercise the id tie-breaker.
        Reservation.objects.filter(pk=r2.pk).update(created_at=r1.created_at)
        r1.refresh_from_db()
        r2.refresh_from_db()
        self.assertEqual(r1.queue_position, 1)
        self.assertEqual(r2.queue_position, 2)

    def test_queue_position_none_when_not_waiting(self):
        book = make_book(copies=0)
        member = make_member()
        reservation = services.create_reservation(book_id=book.pk, member=member)
        reservation.status = ReservationStatus.CANCELLED
        reservation.save()
        self.assertIsNone(reservation.queue_position)


class AllocationOnReturnTests(TestCase):
    def test_return_allocates_copy_to_first_waiting_reservation(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        holder = make_member()
        loan = make_loan(copy=book.copies.first(), member=holder)
        r_first = services.create_reservation(book_id=book.pk, member=make_member())
        r_second = services.create_reservation(book_id=book.pk, member=make_member())

        services.return_book_copy(loan_id=loan.pk, staff_user=staff)

        r_first.refresh_from_db()
        r_second.refresh_from_db()
        copy = book.copies.first()
        copy.refresh_from_db()
        policy = get_policy()
        self.assertEqual(r_first.status, ReservationStatus.READY)
        self.assertEqual(
            r_first.pickup_deadline, r_first.ready_at + timedelta(days=policy.reservation_hold_days)
        )
        self.assertEqual(r_second.status, ReservationStatus.WAITING)
        self.assertEqual(copy.status, CopyStatus.RESERVED)
        self.assertEqual(r_first.fulfilled_copy, copy)

    def test_return_without_waiting_reservations_frees_copy(self):
        staff = make_staff_user()
        loan = make_loan()
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        loan.copy.refresh_from_db()
        self.assertEqual(loan.copy.status, CopyStatus.AVAILABLE)

    def test_issue_to_reservation_holder_fulfils(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        holder = make_member()
        loan = make_loan(copy=book.copies.first(), member=holder)
        reservation = services.create_reservation(book_id=book.pk, member=make_member())
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)

        reservation.refresh_from_db()
        copy = reservation.fulfilled_copy
        new_loan = services.issue_book_copy(
            copy_id=copy.pk, member_id=reservation.member_id, staff_user=staff
        )
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.FULFILLED)
        self.assertEqual(reservation.fulfilled_loan, new_loan)
        copy.refresh_from_db()
        self.assertEqual(copy.status, CopyStatus.ON_LOAN)


class ExpiryTests(TestCase):
    def test_ready_reservation_expires_and_copy_released(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        loan = make_loan(copy=book.copies.first(), member=make_member())
        reservation = services.create_reservation(book_id=book.pk, member=make_member())
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.READY)

        expired = services.expire_ready_reservations(now=timezone.now() + timedelta(days=8))
        reservation.refresh_from_db()
        book.copies.first().refresh_from_db()
        self.assertEqual(len(expired), 1)
        self.assertEqual(reservation.status, ReservationStatus.EXPIRED)
        self.assertEqual(book.copies.first().status, CopyStatus.AVAILABLE)

    def test_expired_hold_reallocates_to_next_waiting(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        loan = make_loan(copy=book.copies.first(), member=make_member())
        r_first = services.create_reservation(book_id=book.pk, member=make_member())
        r_second = services.create_reservation(book_id=book.pk, member=make_member())
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        r_first.refresh_from_db()

        services.expire_ready_reservations(now=timezone.now() + timedelta(days=8))

        r_first.refresh_from_db()
        r_second.refresh_from_db()
        copy = book.copies.first()
        copy.refresh_from_db()
        self.assertEqual(r_first.status, ReservationStatus.EXPIRED)
        self.assertEqual(r_second.status, ReservationStatus.READY)
        self.assertEqual(copy.status, CopyStatus.RESERVED)
        self.assertEqual(r_second.fulfilled_copy, copy)

    def test_not_yet_due_reservations_untouched(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        loan = make_loan(copy=book.copies.first(), member=make_member())
        reservation = services.create_reservation(book_id=book.pk, member=make_member())
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)

        expired = services.expire_ready_reservations(now=timezone.now())
        self.assertEqual(expired, [])
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.READY)


class CancelTests(TestCase):
    def test_member_cancels_own_waiting_reservation(self):
        book = make_book(copies=0)
        member = make_member()
        reservation = services.create_reservation(book_id=book.pk, member=member)
        services.cancel_reservation(reservation_id=reservation.pk, actor_member=member)
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.CANCELLED)
        self.assertIsNotNone(reservation.cancelled_at)

    def test_member_cannot_cancel_foreign_reservation(self):
        book = make_book(copies=0)
        owner = make_member()
        stranger = make_member()
        reservation = services.create_reservation(book_id=book.pk, member=owner)
        from core.exceptions import NotFoundError

        with self.assertRaises(NotFoundError):
            services.cancel_reservation(reservation_id=reservation.pk, actor_member=stranger)
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.WAITING)

    def test_staff_can_cancel_any(self):
        book = make_book(copies=0)
        reservation = services.create_reservation(book_id=book.pk, member=make_member())
        staff = make_staff_user()
        services.cancel_reservation(reservation_id=reservation.pk, staff_user=staff)
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.CANCELLED)

    def test_cancel_ready_reservation_releases_copy(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        loan = make_loan(copy=book.copies.first(), member=make_member())
        reservation = services.create_reservation(book_id=book.pk, member=make_member())
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        reservation.refresh_from_db()

        services.cancel_reservation(reservation_id=reservation.pk, actor_member=reservation.member)
        reservation.refresh_from_db()
        copy = book.copies.first()
        copy.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.CANCELLED)
        self.assertIsNone(reservation.fulfilled_copy)
        self.assertEqual(copy.status, CopyStatus.AVAILABLE)

    def test_cannot_cancel_finished_reservation(self):
        book = make_book(copies=0)
        member = make_member()
        reservation = services.create_reservation(book_id=book.pk, member=member)
        services.cancel_reservation(reservation_id=reservation.pk, actor_member=member)
        with self.assertRaises(ServiceError):
            services.cancel_reservation(reservation_id=reservation.pk, actor_member=member)
