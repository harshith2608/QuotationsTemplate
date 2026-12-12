"""Extra charges on a quotation: amounts for the whole quotation, in no room (Delivery charges, Transportation,
Miscellaneous…). The discount is on the rooms only: the charges are added after it (Subtotal − Discount + charges =
Total), and GST, when shown on quotations, is on that total.

Per quotation, one app_settings row: quote_charges_<project> = [{'name', 'amount'}], encrypted like the quotation's
own amounts (app/crypto.py). Kept in its revisions' snapshots (billing.snapshot) and its invoice lines. Copied by
Duplicate and templates. Lists that total many quotations prefetch them (prefetch) in one query.
"""
import json

MAX_CHARGES = 10
NAME_MAX = 60
SUGGESTIONS = ('Delivery charges', 'Transportation', 'Installation charges', 'Loading & unloading',
               'Miscellaneous charges', 'Site cleaning')


def _key(project_id):
    return f'quote_charges_{int(project_id)}'


def clean(raw):
    """[{'name', 'amount'}] from the form's JSON (or a list): named, a positive amount, at most MAX_CHARGES."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or '[]')
        except ValueError:
            return []
    out = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict):
            continue
        name = ' '.join(str(c.get('name') or '').split())[:NAME_MAX]
        try:
            amount = round(float(c.get('amount') or 0), 2)
        except (TypeError, ValueError):
            continue
        if name and amount > 0:
            out.append({'name': name, 'amount': amount})
    return out[:MAX_CHARGES]


def get(project_id):
    from . import crypto
    from .models import AppSetting
    if not project_id:
        return []
    AppSetting.prefetch([_key(project_id), f'quote_altmobile_{int(project_id)}'])   # its alternate mobile too: one query
    raw = AppSetting.get(_key(project_id), '') or ''
    if not raw:
        return []
    try:
        return clean(crypto.decrypt(raw))
    except Exception:
        return []


def save(project_id, charges):
    from . import crypto
    from .models import AppSetting
    charges = clean(charges)
    AppSetting.set(_key(project_id), crypto.encrypt(json.dumps(charges)) if charges else '')


def total(project_id):
    return round(sum(c['amount'] for c in get(project_id)), 2)


def prefetch(project_ids):
    from .models import AppSetting
    ids = [i for i in project_ids if i]
    if ids:                        # (with their alternate mobiles: the same query, so a later get needs none)
        AppSetting.prefetch([k for i in ids for k in (_key(i), f'quote_altmobile_{int(i)}')])


def forget(project_id):
    from .models import AppSetting, db
    row = db.session.get(AppSetting, _key(project_id))
    if row:
        db.session.delete(row)
