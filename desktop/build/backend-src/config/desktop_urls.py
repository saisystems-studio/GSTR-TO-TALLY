"""Desktop routes. GST import routes are the shared ones; account, licence and Super Admin work belongs to the hosted backend."""
from django.urls import include, path

from desktop_app import views as desktop
from gst_tally.auth_views import LogoutView, MeView, RefreshView
from gst_tally.views import (GSTLookupBulkView, GSTLookupStatusView, GSTLookupView, SandboxAuthenticateView, SandboxRequestOTPView,
                             SandboxStatusView, SandboxVerifyOTPView)

urlpatterns = [
    path("api/auth/refresh/", RefreshView.as_view()),
    path("api/auth/logout/", LogoutView.as_view()),
    path("api/auth/me/", MeView.as_view()),
    path("api/nexus/", include("desktop_app.urls")),
    path("api/desktop/status/", desktop.StatusView.as_view()),
    path("api/desktop/sync/retry/", desktop.SyncRetryView.as_view()),
    path("api/desktop/sync/<int:pk>/discard/", desktop.SyncDiscardView.as_view()),
    path("api/subscriptions/me/", desktop.SubscriptionView.as_view()),
    path("api/gst/lookup/status/", GSTLookupStatusView.as_view()),
    path("api/gst/lookup/bulk/", GSTLookupBulkView.as_view()),
    path("api/gst/lookup/<str:gstin>/", GSTLookupView.as_view()),
    path("api/gst/sandbox/status/", SandboxStatusView.as_view()),
    path("api/gst/sandbox/authenticate/", SandboxAuthenticateView.as_view()),
    path("api/gst/sandbox/request-otp/", SandboxRequestOTPView.as_view()),
    path("api/gst/sandbox/verify-otp/", SandboxVerifyOTPView.as_view()),
    # These belong to the account, which lives on the hosted backend / Nexus.
    path("api/gst-tally/me/profile/", desktop.ProfileView.as_view()),
    path("api/gst-tally/me/change-password/", desktop.ChangePasswordView.as_view()),
    path("api/gst-tally/support-contact/", desktop.SupportContactView.as_view()),
    path("api/gst-tally/", include("gst_tally.urls")),
]
