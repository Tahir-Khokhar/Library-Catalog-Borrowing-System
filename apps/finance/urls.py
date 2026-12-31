from django.urls import path

from apps.finance import views

urlpatterns = [
    path("fines/", views.FineListView.as_view(), name="fines"),
    path("fines/assess/", views.FinesAssessView.as_view(), name="fines-assess"),
    path("fines/<int:pk>/", views.FineDetailView.as_view(), name="fine-detail"),
    path("fines/<int:pk>/pay/", views.FinePayView.as_view(), name="fine-pay"),
    path("fines/<int:pk>/void/", views.FineVoidView.as_view(), name="fine-void"),
    path("payments/<int:pk>/receipt/", views.PaymentReceiptView.as_view(), name="payment-receipt"),
    path("payments/<int:pk>/reverse/", views.PaymentReverseView.as_view(), name="payment-reverse"),
]
