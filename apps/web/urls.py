from django.urls import path

from . import api, live, views

urlpatterns = [
    path("", views.home, name="home"),
    path("deleted", views.recently_deleted, name="deleted"),
    path("lists/new", views.create_list, name="create-list"),
    path("folders/new", views.create_folder, name="create-folder"),
    path("l/<uuid:file_id>/", views.list_detail, name="list"),
    path("l/<uuid:file_id>/op", views.list_op, name="list-op"),
    path("l/<uuid:file_id>/delete", views.delete_list, name="delete-list"),
    path("l/<uuid:file_id>/restore", views.restore_list, name="restore-list"),
    path("l/<uuid:file_id>/items", views.list_items, name="list-items"),
    path("l/<uuid:file_id>/events", live.list_events, name="list-events"),
    path("share/<str:kind>/<uuid:target_id>/", views.share_page, name="share"),
    path("notes/", views.notes_home, name="notes"),
    path("n/<uuid:file_id>/", views.note_detail, name="note"),
    path("a/<uuid:file_id>", views.attachment, name="attachment"),
    path("api/vault/plan", api.plan, name="vault-plan"),
    path("api/vault/push", api.push, name="vault-push"),
]
