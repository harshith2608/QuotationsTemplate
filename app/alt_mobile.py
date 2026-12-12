"""An alternate mobile number on a quotation (optional): typed on the form under Mobile, shown on the quotation page
and its PDFs beside the mobile number.

Per quotation, one app_settings row: quote_altmobile_<project>, encrypted like the customer's other details
(app/crypto.py). Kept in revision snapshots (billing.quotation_snapshot, only when set). Lists don't need it.
"""
import re

MAX_LEN = 20


def _key(project_id):
    return f'quote_altmobile_{int(project_id)}'


def clean(v):
    """The number as typed (digits, spaces, + and -), at most MAX_LEN, or ''."""
    s = ' '.join(str(v or '').split())[:MAX_LEN]
    return s if re.search(r'\d', s) and re.fullmatch(r'[\d +\-()]+', s) else ''


def get(project_id):
    from . import crypto
    from .models import AppSetting
    if not project_id:
        return ''
    AppSetting.prefetch([_key(project_id), f'quote_charges_{int(project_id)}'])   # with its extra charges: one query
    raw = AppSetting.get(_key(project_id), '') or ''
    if not raw:
        return ''
    try:
        return clean(crypto.decrypt(raw))
    except Exception:
        return ''


def save(project_id, number):
    from . import crypto
    from .models import AppSetting
    number = clean(number)
    AppSetting.set(_key(project_id), crypto.encrypt(number) if number else '')


def forget(project_id):
    from .models import AppSetting, db
    row = db.session.get(AppSetting, _key(project_id))
    if row:
        db.session.delete(row)
