"""Help URLs: the help centre and each topic's page (#2614).

Help is in the menu's foot, in no menu group, so its first segment is its
own (admin-portal spec, "URL scheme"). A topic's address is its file's name
and stays as it is.
"""

from django.urls import path

from ..accounts import help_views

patterns = [
    path("help/", help_views.help_centre, name="help"),
    path("help/<slug:topic>/", help_views.help_topic, name="help_topic"),
]
