"""Masks Nexus client secrets everywhere text can leave the process: log records (installed process-wide from apps.py), API error
messages/bodies and diagnostics. Secrets are matched by their `nxs_` shape and by exact value (env/store secrets are registered here)."""
import logging
import re
import threading

SECRET_RE = re.compile(r"nxs_[A-Za-z0-9_\-]{4,}")
MASK = "nxs_***"
_known = set()
_lock = threading.Lock()


def register(*values):
    """Remember exact secret values so even a secret without the nxs_ prefix is masked."""
    with _lock:
        for v in values:
            if isinstance(v, str) and len(v) >= 8:
                _known.add(v)


def hint(secret):
    """Non-secret identifier of a secret: its last 4 characters, the same hint Nexus shows."""
    return f"…{secret[-4:]}" if secret and len(secret) >= 12 else ("set" if secret else "")


def redact(value):
    if isinstance(value, str):
        out = SECRET_RE.sub(MASK, value)
        for k in tuple(_known):
            if k in out:
                out = out.replace(k, "***")
        return out
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact(v) for v in value)
    return value


def _redact_arg(a):
    if a is None or isinstance(a, (bool, int, float)):
        return a
    if isinstance(a, (str, dict, list, tuple)):
        return redact(a)
    s = str(a)
    r = redact(s)
    return r if r != s else a


def install_log_redaction():
    """Wrap the LogRecord factory once, so every logger and handler (Django, urllib, ours) gets masked messages and tracebacks."""
    old = logging.getLogRecordFactory()
    if getattr(old, "_nexus_redacting", False):
        return

    def factory(*args, **kwargs):
        rec = old(*args, **kwargs)
        try:
            if isinstance(rec.msg, str):
                rec.msg = redact(rec.msg)
            elif rec.msg is not None and not isinstance(rec.msg, (int, float)):
                s = str(rec.msg)
                if redact(s) != s:
                    rec.msg = redact(s)
            if isinstance(rec.args, dict):
                rec.args = {k: _redact_arg(v) for k, v in rec.args.items()}
            elif rec.args:
                rec.args = tuple(_redact_arg(a) for a in rec.args)
            if rec.exc_info and rec.exc_info[0] is not None:
                rec.exc_text = redact(logging.Formatter().formatException(rec.exc_info))
        except Exception:  # never let masking break logging
            pass
        return rec

    factory._nexus_redacting = True
    logging.setLogRecordFactory(factory)
