"""Same paths and bodies as nexus_auth.urls. Tally detection is local; account operations go to the hosted backend."""
from django.urls import path

from nexus_auth import views as shared

from . import views as v

urlpatterns = [
    path("config/", v.ConfigView.as_view()),
    path("tally/detect/", shared.DetectSerialView.as_view()),
    path("connector/pair/", shared.ConnectorPairView.as_view()),
    path("connector/presence/", shared.ConnectorPresenceView.as_view()),
    path("connector/discovery/", shared.ConnectorDiscoveryView.as_view()),
    path("register/", v.RegisterView.as_view()),
    path("login/", v.LoginView.as_view()),
    path("logout/", v.NexusLogoutView.as_view()),
    path("password/change/", v.passthrough("password/change/")),
    path("password/forgot/", v.passthrough("password/forgot/")),
    path("password/reset/", v.passthrough("password/reset/")),
    path("password/verify-otp/", v.passthrough("password/verify-otp/")),
    path("credentials/resend/", v.ResendCredentialsView.as_view()),
    path("activate/request-code/", v.passthrough("activate/request-code/")),
    path("activate/verify/", v.passthrough("activate/verify/")),
    path("activate/confirm/", v.ActivateConfirmView.as_view()),
    path("session/", v.SessionView.as_view()),
    path("token/refresh/", v.RefreshNexusTokenView.as_view()),
    path("license/", v.LicenseView.as_view()),
    path("tally-info/sync/", v.TallyInfoSyncView.as_view()),
    path("usage/open/", v.UsageOpenView.as_view()),
]
