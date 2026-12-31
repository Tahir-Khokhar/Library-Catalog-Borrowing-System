"""Root URL configuration for the Library Catalog & Borrowing System."""

from django.contrib import admin
from django.urls import include, path

from config.views import health_check

urlpatterns = [
    path("admin/", admin.site.urls),
    # Built-in auth: login, logout, password reset/change.
    path("accounts/", include("django.contrib.auth.urls")),
    # Catalog at the site root: "" (home/book list), "books/...", "copies/...".
    path("", include("apps.catalog.urls")),
    # Members app: "accounts/register/", "my/..." self-service, "members/..." staff.
    path("", include("apps.members.urls")),
    path("circulation/", include("apps.circulation.urls")),
    path("finance/", include("apps.finance.urls")),
    path("imports/", include("apps.imports.urls")),
    path("healthz/", health_check, name="health"),
]
