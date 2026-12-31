from django.urls import path

from apps.imports import views

urlpatterns = [
    path("", views.ImportHomeView.as_view(), name="import-home"),
    path("<int:pk>/", views.ImportDetailView.as_view(), name="import-detail"),
    path("<int:pk>/commit/", views.ImportCommitView.as_view(), name="import-commit"),
]
