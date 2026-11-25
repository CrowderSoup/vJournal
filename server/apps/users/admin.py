from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import ApiToken, User


@admin.register(User)
class VJournalUserAdmin(UserAdmin):
    list_display = ["username", "email", "first_name", "kind", "parent", "is_active"]
    list_filter = ["kind", *UserAdmin.list_filter]
    fieldsets = [*UserAdmin.fieldsets, ("Agent", {"fields": ["kind", "parent"]})]


@admin.register(ApiToken)
class ApiTokenAdmin(admin.ModelAdmin):
    list_display = ["user", "name", "created_at", "last_used_at"]
    readonly_fields = ["token_hash", "created_at", "last_used_at"]
