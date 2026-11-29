from django.urls import re_path

from . import consumers

websocket_urlpatterns = [
    re_path(r"^ws/p/(?P<code>\d{8})/$", consumers.PollConsumer.as_asgi()),
]
