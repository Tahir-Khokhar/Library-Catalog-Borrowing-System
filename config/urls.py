"""URL configuration for the Library Catalog & Borrowing System."""

from django.contrib import admin
from django.urls import include, path

from members import views as members_views

admin.site.site_header = "Library Administration"
admin.site.site_title = "Library staff portal"
admin.site.index_title = "Catalog, members and circulation"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("accounts/signup/", members_views.signup, name="signup"),
    path("accounts/profile/", members_views.profile, name="profile"),
    path("library/", include("circulation.urls")),
    path("", include("catalog.urls")),
]
