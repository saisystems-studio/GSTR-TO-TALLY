"""GSTIN details through the hosted backend, which holds the Sandbox account. Nothing is answered locally or invented."""
from gst_tally.services.gst_lookup.base import (GSTLookupAuthenticationError, GSTLookupNotFoundError, GSTLookupProviderError,
                                                GSTLookupRateLimitError, GSTLookupResult, GSTLookupTimeoutError)
from gst_tally.services.gst_lookup.providers.sandbox import SandboxAuthenticationFailure, SandboxGSTProvider, SandboxNetworkError

from . import gateway

OFFLINE_TEXT = "Internet connection required for GSTIN verification."
ONLINE_ONLY = "GST taxpayer sign-in (OTP) is available in the web application."


class HostedSandboxProvider(SandboxGSTProvider):
    @staticmethod
    def config_for_credentials(configured=None):
        return {"environment": "production", "base_url": "hosted", "api_key": "", "api_secret": "", "api_version": "", "credential_revision": ""}

    @classmethod
    def settings_config(cls):
        return cls.config_for_credentials()

    @classmethod
    def configuration_issues(cls):
        return []

    def _reload_configuration(self):
        pass

    def safe_status(self, company_gstin=""):
        online = gateway.STATE["online"] is not False
        return {"provider": "sandbox", "configured": True, "provider_configured": True, "environment": "production", "base_url": "hosted",
                "credential_type": "PRODUCTION", "configuration_code": "", "base_url_configured": True, "api_key_configured": True,
                "api_secret_configured": True, "missing": [], "authenticated": online, "taxpayer_session_active": False, "session_active": False,
                "session_required": False, "session_expired": False, "otp_required": False, "lookup_ready": online, "lookup_failed": not online,
                "requires_username": False, "company_gstin": str(company_gstin or "").strip().upper(), "gst_details_endpoint_configured": True,
                "party_lookup_available": online, "party_lookup_requires_taxpayer_session": False}

    def authenticate(self, *args, **kwargs):
        try:
            gateway.request("GET", "nexus/config/", timeout=8)
        except gateway.Offline:
            raise SandboxAuthenticationFailure("SANDBOX_OFFLINE", OFFLINE_TEXT) from None
        return ""

    def request_otp(self, *args, **kwargs):
        raise SandboxAuthenticationFailure("SANDBOX_HOSTED_ONLY", ONLINE_ONLY)

    verify_otp = request_otp

    def lookup(self, gstin, company_gstin="", force=False):
        gstin = str(gstin or "").strip().upper()
        self.last_lookup_attempted, self.lookup_request_count, self.last_http_status, self.last_response_body = True, 1, None, ""
        self.last_request_metadata = {"endpoint": "gst/lookup", "method": "GET", "auth_token_attached": True}
        try:
            reply = gateway.authed(gateway.active_link(), "GET", f"gst/lookup/{gstin}/" + ("?force_refresh=1" if force else ""), timeout=30)
        except gateway.SessionEnded:
            raise GSTLookupAuthenticationError("Sign in again to verify GSTINs.") from None
        except gateway.Offline:
            self.last_lookup_attempted, self.lookup_request_count = False, 0
            raise SandboxNetworkError(OFFLINE_TEXT) from None
        self.last_http_status = reply.status
        self.last_provider_message = str(reply.data.get("message") or reply.data.get("detail") or "")
        self.last_provider_code = reply.code
        data = reply.data.get("data") or {}
        if reply.ok and reply.data.get("success") and str(data.get("gstin") or gstin).upper() == gstin:
            def text(key):
                return data.get(key) or None
            if not (text("legal_name") or text("trade_name")):
                raise GSTLookupProviderError(reply.data.get("warning") or "Sandbox taxpayer details are unavailable.")
            return GSTLookupResult(
                gstin=gstin, legal_name=text("legal_name"), trade_name=text("trade_name"), status=text("gst_status"),
                principal_address=text("principal_address"), state=text("state"), state_code=text("state_code") or gstin[:2],
                registration_date=text("registration_date"), taxpayer_type=text("taxpayer_type"), pincode=text("pincode"),
                cancellation_date=text("cancellation_date"), constitution_of_business=text("constitution_of_business"),
                state_jurisdiction=text("state_jurisdiction"), centre_jurisdiction=text("central_jurisdiction"))
        if reply.status == 404:
            raise GSTLookupNotFoundError(gstin)
        if reply.status == 429:
            raise GSTLookupRateLimitError("sandbox", reply.headers.get("Retry-After"))
        if reply.status == 504:
            raise GSTLookupTimeoutError("Sandbox request timed out")
        if reply.status in (401, 402, 403) or reply.code == "SANDBOX_AUTH_FAILED":
            raise GSTLookupAuthenticationError(self.last_provider_message or "GST lookup was refused.")
        raise GSTLookupProviderError(self.last_provider_message or f"GST lookup failed (HTTP {reply.status}).")
