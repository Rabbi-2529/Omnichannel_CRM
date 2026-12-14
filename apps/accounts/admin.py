from django.contrib import admin

from .models import Invitation, LoginLog, User


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ("email", "full_name", "level", "company", "role", "status", "is_owner", "last_login")
    list_filter = ("level", "status", "is_owner")
    search_fields = ("email", "full_name", "mobile", "company__name")
    readonly_fields = ("public_id", "password", "last_login", "date_joined", "updated_at", "session_version")
    exclude = ("groups", "user_permissions")


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    list_display = ("user", "expires_at", "accepted_at", "invited_by")
    readonly_fields = ("token_hash",)


@admin.register(LoginLog)
class LoginLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "email", "event", "reason", "ip_address")
    list_filter = ("event",)
    search_fields = ("email", "ip_address")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
