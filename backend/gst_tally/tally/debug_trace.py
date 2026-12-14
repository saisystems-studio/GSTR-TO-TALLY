"""Developer console traces for the Tally pipeline.

Enabled under DEBUG (override with settings.TALLY_DEBUG_TRACE). The desktop
build and the test runner run with DEBUG off, so they skip building and
writing large diagnostic dumps that nobody reads. Guard call sites whose
arguments are expensive to build with ``if trace_enabled():``.
"""
from django.conf import settings


def trace_enabled():
    flag = getattr(settings, "TALLY_DEBUG_TRACE", None)
    return bool(settings.DEBUG if flag is None else flag)


def trace(*args, **kwargs):
    if not trace_enabled():
        return
    try:
        print(*args, **kwargs)
    except (UnicodeEncodeError, OSError, ValueError):
        # Diagnostics must never break an import: a cp1252 log file or a
        # closed stdout is not a reason to fail a Tally write.
        pass
