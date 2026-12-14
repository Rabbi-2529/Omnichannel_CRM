from django.contrib import admin

from .models import Company, CompanySettings, Plan, Subscription


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "price_monthly", "max_users", "max_channels", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")


class CompanySettingsInline(admin.StackedInline):
    model = CompanySettings
    can_delete = False


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "status", "plan", "email", "created_at")
    list_filter = ("status", "plan")
    search_fields = ("name", "slug", "email", "phone")
    readonly_fields = ("public_id", "created_at", "updated_at")
    inlines = [CompanySettingsInline]


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("company", "plan", "status", "starts_at", "ends_at")
    list_filter = ("status", "plan")
