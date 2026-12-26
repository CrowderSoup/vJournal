from django.urls import path

from . import syncapi

urlpatterns = [
    path("api/devices/<uuid:device_id>/ack", syncapi.acknowledge),
    path("api/sync/changes", syncapi.changes),
    path("api/sync/snapshot", syncapi.snapshot),
    path("api/sync/stream", syncapi.stream),
    path("api/files/<uuid:file_id>", syncapi.file),
    path("api/files/<uuid:file_id>/revisions/<int:number>", syncapi.revision),
    path("api/files/<uuid:file_id>/tags", syncapi.file_tags),
    path("api/files/<uuid:file_id>/related", syncapi.related),
    path("api/files/<uuid:file_id>/shares", syncapi.file_shares),
    path("api/files/<uuid:file_id>/shares/<str:username>", syncapi.file_share_remove),
    path("api/devices", syncapi.devices),
    path("api/pins", syncapi.pin_list),
    path("api/collections", syncapi.collections_list),
    path("api/collections/<uuid:collection_id>", syncapi.collection_detail),
    path("api/collections/<uuid:collection_id>/shares", syncapi.collection_shares),
    path("api/collections/<uuid:collection_id>/shares/<str:username>", syncapi.collection_share_remove),
    path("api/devices/<uuid:device_id>", syncapi.device),
]
