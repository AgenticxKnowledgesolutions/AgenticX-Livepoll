from django.views.generic import RedirectView
from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path, re_path

from polls import views as poll_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", poll_views.login_view, name="login"),
    path("accounts/login/", RedirectView.as_view(pattern_name="home", query_string=True)),  # old bookmarks
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),  # POST only (Django 5)
    path("robots.txt", poll_views.robots_txt, name="robots_txt"),
    path("sw.js", poll_views.sw_js, name="sw_js"),
    path("favicon.ico", poll_views.favicon_ico, name="favicon_ico"),
    # Uploaded slide images. Exports, imports and respondent uploads are blocked here (see media_serve).
    re_path(r"^media/(?P<path>.*)$", poll_views.media_serve),
    path("", include("polls.urls")),
]

handler404 = "polls.views.error_404"
handler500 = "polls.views.error_500"
