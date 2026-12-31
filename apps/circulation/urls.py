from django.urls import path

from apps.circulation import views

urlpatterns = [
    # Staff: issue & return
    path("issue/", views.IssueSearchView.as_view(), name="issue-search"),
    path("issue/book/<int:book_pk>/", views.IssueFormView.as_view(), name="issue-form"),
    path("returns/", views.ReturnsQueueView.as_view(), name="returns-queue"),
    path("loans/<int:pk>/", views.LoanDetailView.as_view(), name="loan-detail"),
    path("loans/<int:pk>/return/", views.LoanReturnView.as_view(), name="loan-return"),
    # Reservations
    path("reservations/", views.StaffReservationsView.as_view(), name="reservations-staff"),
    path("reservations/expire/", views.ReservationsExpireView.as_view(), name="reservations-expire"),
    path("books/<int:book_pk>/reserve/", views.ReservationCreateView.as_view(), name="reservation-create"),
    path("reservations/<int:pk>/cancel/", views.ReservationCancelView.as_view(), name="reservation-cancel"),
]
