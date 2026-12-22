from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic.base import RedirectView

from reports.api_views import health_check
from reports.team_views import register_view

urlpatterns = [
    path("favicon.ico", RedirectView.as_view(url="/static/reports/img/favicon.ico", permanent=True)),
    path("health/", health_check, name="health_check"),
    path("admin/", admin.site.urls),
    path("accounts/register/", register_view, name="register"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", include("reports.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
