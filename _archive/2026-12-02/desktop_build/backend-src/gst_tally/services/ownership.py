"""User + Tally-company scope of voucher and ledger records: two users of one GSTIN never share or overwrite a record."""
import hashlib
from contextvars import ContextVar

ledger_scope = ContextVar("gst_ledger_scope", default="")


def company_text(name):
    return " ".join(str(name or "").split()).casefold()


def owner_scope(owner_id, company_name):
    """Blank for records without an owner (historical data)."""
    return hashlib.sha256(f"{owner_id}|{company_text(company_name)}".encode()).hexdigest() if owner_id else ""


def owned_key(owner_id, company_name, key):
    return hashlib.sha256(f"{owner_id}|{company_text(company_name)}|{key}".encode()).hexdigest() if owner_id else key
