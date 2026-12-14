from django.urls import path

from . import views as v

urlpatterns = [
    path("test-connection/", v.TestConnection.as_view()),
    path("register/status/", v.RegistrationStatus.as_view()),
    path("register/",v.Register.as_view()),
    path("login/", v.Login.as_view()),
    path("password/change/", v.ChangePassword.as_view()),
    path("license/validate/", v.ValidateLicense.as_view()),
    path("activate/request/", v.ActivationRequest.as_view()),
    path("activate/verify/", v.ActivationVerify.as_view()),
    path("device/transfer/", v.DeviceTransfer.as_view()),
    path("session/introspect/", v.Introspect.as_view()),
    path("device/authorize/", v.DeviceAuthorize.as_view()),
    path("session/guard/", v.SessionGuard.as_view()),
    path("logout/", v.Logout.as_view()),
    path("usage/", v.Usage.as_view()),
    path("credentials/sync/", v.CredentialSync.as_view()),
    path("credentials/status/", v.CredentialStatus.as_view()),
]
