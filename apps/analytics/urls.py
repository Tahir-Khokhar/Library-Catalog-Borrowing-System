from django.urls import path

from apps.analytics import views

urlpatterns = [
    path("", views.AnalyticsDashboardView.as_view(), name="analytics-dashboard"),
    path("export/csv/", views.AnalyticsCsvExportView.as_view(), name="analytics-export-csv"),
    path("export/pdf/", views.AnalyticsPdfExportView.as_view(), name="analytics-export-pdf"),
]
