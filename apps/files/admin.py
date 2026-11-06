from django.contrib import admin

from .models import File, Folder, Revision


@admin.register(Folder)
class FolderAdmin(admin.ModelAdmin):
    list_display = ("path", "owner", "created_at")
    list_select_related = ("owner", "parent")


@admin.register(File)
class FileAdmin(admin.ModelAdmin):
    list_display = ("path", "kind", "owner", "revision", "deleted_at", "updated_at")
    list_filter = ("kind",)
    list_select_related = ("owner", "folder")
    readonly_fields = ("revision",)


@admin.register(Revision)
class RevisionAdmin(admin.ModelAdmin):
    list_display = ("file", "number", "author", "created_at", "size")
    list_select_related = ("file", "author")
