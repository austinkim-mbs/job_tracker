from django.urls import path

from . import views

app_name = "tracker"

urlpatterns = [
    path("", views.swe_dashboard, name="swe_dashboard"),
    path("api/seen/", views.swe_seen, name="swe_seen"),
]
