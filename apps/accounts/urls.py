from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("login/verify/", views.two_factor_verify, name="two_factor_verify"),
    path("logout/", views.logout_view, name="logout"),
    path("login-as/stop/", views.stop_impersonation, name="stop_impersonation"),
    path("password/change/", views.PasswordChangeView.as_view(), name="password_change"),
    path("password/forgot/", views.PasswordResetView.as_view(), name="password_reset"),
    path("password/forgot/sent/", views.PasswordResetDoneView.as_view(), name="password_reset_done"),
    path(
        "password/reset/<uidb64>/<token>/",
        views.PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path("password/reset/done/", views.PasswordResetCompleteView.as_view(), name="password_reset_complete"),
    path("invite/<str:token>/", views.invite_accept, name="invite_accept"),
    path("account/profile/", views.profile, name="profile"),
    path("account/2fa/setup/", views.two_factor_setup, name="two_factor_setup"),
    path("account/2fa/disable/", views.two_factor_disable, name="two_factor_disable"),
    path("account/sessions/logout-others/", views.logout_other_devices, name="logout_other_devices"),
    path("account/availability/", views.set_availability, name="set_availability"),
    path("account/notifications/", views.notification_prefs, name="notification_prefs"),
    path("account/language/", views.set_language, name="set_language"),
    path("account/appearance/", views.appearance, name="appearance"),
]
