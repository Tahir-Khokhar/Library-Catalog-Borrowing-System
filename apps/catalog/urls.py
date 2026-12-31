from django.urls import path

from apps.catalog import views

urlpatterns = [
    path("", views.BookListView.as_view(), name="home"),
    # Both names point at the add-with-lookup workflow page.
    path("books/add/", views.BookLookupView.as_view(), name="book-add"),
    path("books/lookup/", views.BookLookupView.as_view(), name="book-lookup"),
    path("books/<int:pk>/", views.BookDetailView.as_view(), name="book-detail"),
    path("books/<int:pk>/edit/", views.BookUpdateView.as_view(), name="book-edit"),
    path("books/<int:pk>/archive/", views.BookArchiveView.as_view(), name="book-archive"),
    path("books/<int:pk>/copies/", views.BookCopyCreateView.as_view(), name="book-copies-add"),
    path("copies/<int:pk>/status/", views.CopyStatusUpdateView.as_view(), name="copy-status"),
]
