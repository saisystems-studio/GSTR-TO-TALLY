"""Application-layer AES-256-GCM encryption of browser <-> API payloads (on top of HTTPS, never instead of it).

Keys: each page makes an ephemeral ECDH P-256 exchange with ``/api/secure/handshake/``; both sides derive a 256-bit key with
HKDF-SHA256, so no key is ever shipped in the frontend or sent over the wire. The server keeps no session state: the key comes
back to it inside a ticket that only the server can open (Fernet, derived from SECRET_KEY), so any worker can serve any request.

Opt-in per request (``X-Enc-Ticket``). The Windows Connector and other non-browser clients send no such header and are served
exactly as before. Authentication and permissions are unchanged and run on the decrypted request.
"""
import base64
import hashlib
import json
import os
from io import BytesIO

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.http import HttpResponse, JsonResponse

HANDSHAKE_PATH = "/api/secure/handshake/"
INFO = b"gstr2tally-api-v1"
SESSION_SECONDS = 3600
MAX_ENCRYPTED_BYTES = 25 * 1024 * 1024
OCTETS = "application/octet-stream"


def _ticket_box():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("api-payload:" + settings.SECRET_KEY).encode()).digest()))


def _error(kind, detail, status=400):
    response = JsonResponse({"detail": detail, "code": f"ENCRYPTION_{kind.upper()}"}, status=status)
    response["X-Enc-Error"] = kind
    response["Cache-Control"] = "no-store"
    return response


def handshake(request):
    if request.method != "POST":
        return _error("payload", "Use POST.", 405)
    try:
        raw = request.read(1024)
        client_bytes = base64.b64decode(json.loads(raw)["publicKey"], validate=True)
        client_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), client_bytes)
    except (ValueError, KeyError, TypeError):
        return _error("payload", "Invalid public key.")
    private = ec.generate_private_key(ec.SECP256R1())
    server_bytes = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=client_bytes + server_bytes, info=INFO).derive(private.exchange(ec.ECDH(), client_key))
    response = JsonResponse({"publicKey": base64.b64encode(server_bytes).decode(),
                             "ticket": _ticket_box().encrypt(key).decode(), "expiresIn": SESSION_SECONDS})
    response["Cache-Control"] = "no-store"
    return response


def _aad(*parts):
    return "|".join(str(part) for part in parts).encode()


class PayloadEncryptionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info == HANDSHAKE_PATH:
            return handshake(request)
        ticket = request.META.get("HTTP_X_ENC_TICKET")
        if not ticket or not request.path_info.startswith("/api/"):
            return self.get_response(request)
        try:
            key = _ticket_box().decrypt(ticket.encode(), ttl=SESSION_SECONDS)
        except (InvalidToken, ValueError):
            return _error("session", "The secure session expired. Retry.")
        cipher = AESGCM(key)
        iv_text = request.META.get("HTTP_X_ENC_IV", "")
        try:
            iv = base64.b64decode(iv_text, validate=True)
            if len(iv) != 12:
                raise ValueError
            if request.META.get("HTTP_X_ENC_BODY") == "1":
                sealed = request.read(MAX_ENCRYPTED_BYTES + 1)
                if len(sealed) > MAX_ENCRYPTED_BYTES:
                    return _error("payload", "Request too large.", 413)
                content_type = request.META.get("HTTP_X_ENC_CONTENT_TYPE", "")
                plain = cipher.decrypt(iv, sealed, _aad("req", request.method, request.path_info, content_type))
                self._replace_body(request, plain, content_type)
        except (ValueError, InvalidTag):
            return _error("payload", "The encrypted request could not be verified.")
        return self._seal(request, self.get_response(request), cipher, iv_text)

    @staticmethod
    def _replace_body(request, plain, content_type):
        """Hands the decrypted bytes to Django/DRF as if they had arrived that way (JSON and multipart uploads alike)."""
        request.META["CONTENT_TYPE"] = content_type
        request.META["CONTENT_LENGTH"] = str(len(plain))
        media, _, rest = content_type.partition(";")
        request.content_type = media.strip().lower()
        request.content_params = dict(
            (name.strip().lower(), value.strip().strip('"')) for name, _, value in (p.partition("=") for p in rest.split(";")) if value)
        request._stream = BytesIO(plain)
        request._read_started = False

    @staticmethod
    def _seal(request, response, cipher, request_iv):
        plain = b"".join(response.streaming_content) if response.streaming else response.content
        if not plain or request.method == "HEAD":
            return response
        content_type = response.get("Content-Type", OCTETS)
        iv = os.urandom(12)   # fresh for every message; bound to this request through its IV
        sealed = cipher.encrypt(iv, plain, _aad("res", request.method, request.path_info, response.status_code, content_type, request_iv))
        if response.streaming:
            replacement = HttpResponse(status=response.status_code)
            for name, value in response.items():
                replacement[name] = value
            replacement.cookies = response.cookies
            response.close()
            response = replacement
        response.content = sealed
        response["Content-Type"] = OCTETS
        response["Content-Length"] = str(len(sealed))
        response["X-Enc-IV"] = base64.b64encode(iv).decode()
        response["X-Enc-Content-Type"] = content_type
        response["Cache-Control"] = "no-store"
        return response
