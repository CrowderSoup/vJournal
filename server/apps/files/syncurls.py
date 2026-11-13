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
    path("api/devices", syncapi.devices),
    path("api/pins", syncapi.pin_list),
    path("api/devices/<uuid:device_id>", syncapi.device),
]
