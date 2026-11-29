from django.views.generic import RedirectView
from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path, re_path
from django.views.static import serve

from polls import views as poll_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", poll_views.login_view, name="login"),
    path("accounts/login/", RedirectView.as_view(pattern_name="home", query_string=True)),  # old bookmarks
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),  # POST only (Django 5)
    path("robots.txt", poll_views.robots_txt, name="robots_txt"),
    # Uploaded slide images. Fine for a small deployment; use object storage (S3) at scale.
    re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
    path("", include("polls.urls")),
]

handler404 = "polls.views.error_404"
handler500 = "polls.views.error_500"
