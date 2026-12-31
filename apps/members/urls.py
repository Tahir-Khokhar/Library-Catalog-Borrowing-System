from django.urls import path

from apps.circulation.views import MyReservationsView
from apps.members import views

urlpatterns = [
    # Public
    path("accounts/register/", views.MemberRegisterView.as_view(), name="member-register"),
    # Self-service (ownership derived from request.user)
    path("my/profile/", views.MyProfileView.as_view(), name="my-profile"),
    path("my/card/", views.MyCardView.as_view(), name="my-card"),
    path("my/loans/", views.MyLoansView.as_view(), name="my-loans"),
    path("my/reservations/", MyReservationsView.as_view(), name="my-reservations"),
    path("my/fines/", views.MyFinesView.as_view(), name="my-fines"),
    # Staff management (specific routes must precede the generic <action> route)
    path("members/", views.MemberListView.as_view(), name="member-list"),
    path("members/add/", views.MemberCreateView.as_view(), name="member-add"),
    path("members/<int:pk>/", views.MemberDetailView.as_view(), name="member-detail"),
    path("members/<int:pk>/edit/", views.MemberEditView.as_view(), name="member-edit"),
    path("members/<int:pk>/extend/", views.MemberExtendView.as_view(), name="member-extend"),
    path("members/<int:pk>/<str:action>/", views.MemberStatusActionView.as_view(), name="member-action"),
]
