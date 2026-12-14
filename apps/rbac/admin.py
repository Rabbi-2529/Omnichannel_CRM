from django.contrib import admin

from .models import Permission, Role, Team


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ("code", "label", "group", "level")
    list_filter = ("level", "group")
    search_fields = ("code", "label")


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ("name", "key", "company", "is_system")
    list_filter = ("is_system",)
    search_fields = ("name", "company__name")
    filter_horizontal = ("permissions",)


@admin.register(Team)
class TeamAdmin(admin.ModelAdmin):
    list_display = ("name", "company", "auto_assign")
    search_fields = ("name", "company__name")
    filter_horizontal = ("members",)
