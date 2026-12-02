"""Posting dates. A voucher is always posted on its own invoice date; nothing is carried into another period."""


def posting_date_for(invoice_date, original_period, posting_period):
    """Return (voucher_date, is_carry_forward): always the invoice date itself."""
    return invoice_date, False
