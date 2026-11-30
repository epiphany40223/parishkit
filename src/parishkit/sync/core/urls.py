"""Routes for the Sync core pages."""

from django.urls import path

from . import views

app_name = "sync"

urlpatterns = [
    path("health", views.health, name="health"),
    path("sign-in/", views.sign_in, name="sign-in"),
    path("", views.placeholder("dashboard", "Dashboard"), name="dashboard"),
    *(
        path(f"{name}/", views.placeholder(name, title), name=name)
        for name, title in views.PAGES
        if name != "dashboard"
    ),
]
