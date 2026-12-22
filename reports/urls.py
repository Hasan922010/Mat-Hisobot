from django.urls import path
from . import api_views, team_views, views

app_name = "reports"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("preview-file/", views.preview_file, name="preview_file"),
    path("check-compatibility/", views.check_compatibility, name="check_compatibility"),
    path("batches/<int:pk>/", views.batch_detail, name="batch_detail"),
    path("batches/<int:pk>/progress/", views.batch_progress, name="batch_progress"),
    path("batches/<int:pk>/export/", views.export_excel, name="export_excel"),
    path("batches/<int:pk>/delete/", views.delete_batch, name="delete_batch"),
    path("batches/<int:pk>/reprocess/", team_views.reprocess_batch, name="reprocess_batch"),
    path("batches/<int:pk>/print/", team_views.print_summary, name="print_summary"),
    path("batches/<int:pk>/ledger/<str:sku>/", team_views.batch_ledger_drilldown, name="ledger_drilldown"),
    path("batches/<int:pk>/items/<int:item_id>/confirm-review/", team_views.confirm_item_review, name="confirm_item_review"),
    path("batches/<int:pk>/items/merge-sku/", team_views.merge_item_sku, name="merge_item_sku"),
    path("companies/<int:company_id>/team/", team_views.manage_team, name="manage_team"),
    path("settings/api-keys/", team_views.manage_api_keys, name="manage_api_keys"),
    # REST API v1
    path("api/v1/batches/", api_views.api_batches, name="api_batches"),
    path("api/v1/batches/<int:pk>/", api_views.api_batch_detail, name="api_batch_detail"),
    path("api/v1/batches/<int:pk>/export/", api_views.api_batch_export, name="api_batch_export"),
]
