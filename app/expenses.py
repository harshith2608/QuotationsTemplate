"""Expenses: the money a business spends on a quotation's job (material, labour, transport…), next to the money it
receives (Payments). Admins only: staff and customers never see them.

On the quotation page: received, spent and in hand (received − spent), what was spent by type, and the actual profit so
far (the price before GST − spent; the estimated profit stays in its own card). Admin → Reports adds what was spent by
month and by financial year.

The table arrives with a database update (migrations/versions/c5f9d3b7e1a2_expenses.py): until it has run, ready() is
False and nothing shows. Amounts and who was paid are encrypted, so totals are added up in Python.
"""
from datetime import date, datetime, timedelta

from flask import g, has_app_context

from . import db

CATEGORIES = ('Material', 'Labour', 'Transport', 'Site expenses', 'Other')
MODES = ('Cash', 'UPI', 'Bank transfer', 'Cheque', 'Card')
PAID_TO_MAX = 120
NOTE_MAX = 200

_ready_forever = {}


def ready():
    """False until the database update that adds the expenses table has run (checked once per request)."""
    from . import tenancy
    schema = tenancy.current_schema()
    if _ready_forever.get(schema):
        return True
    if has_app_context() and '_expenses_ready' in g:
        return g._expenses_ready
    from sqlalchemy import inspect
    try:
        found = inspect(db.session.connection()).has_table('expenses', schema=schema)
    except Exception:
        found = False
    if found:
        _ready_forever[schema] = True
    if has_app_context():
        g._expenses_ready = found
    return found


def today_ist():
    return (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()


def for_project(project_id):
    """The quotation's expenses, newest first."""
    from .models import Expense
    if not ready():
        return []
    return (Expense.query.filter_by(project_id=project_id)
            .order_by(Expense.spent_on.desc(), Expense.id.desc()).all())


def parse(form):
    """The Add expense form → (fields, error)."""
    try:
        amount = round(float(str(form.get('amount') or '').replace(',', '')), 2)
    except ValueError:
        amount = 0
    if amount <= 0:
        return None, 'Please enter the amount spent.'
    try:
        spent_on = date.fromisoformat(form.get('spent_on') or '') if form.get('spent_on') else today_ist()
    except ValueError:
        return None, 'Please enter a valid date.'
    if spent_on > today_ist() + timedelta(days=1):
        return None, 'The date can\'t be in the future.'
    category = form.get('category') or CATEGORIES[0]
    if category not in CATEGORIES:
        category = 'Other'
    mode = form.get('mode') or None
    if mode not in MODES:
        mode = None
    paid_to = ' '.join(str(form.get('paid_to') or '').split())[:PAID_TO_MAX] or None
    note = ' '.join(str(form.get('note') or '').split())[:NOTE_MAX] or None
    return {'amount': amount, 'spent_on': spent_on, 'category': category, 'mode': mode, 'paid_to': paid_to,
            'note': note}, None


def summary(expenses, received, selling=None):
    """{'spent', 'in_hand', 'by_category': [(name, amount)], 'profit', 'margin'} for the quotation page.
    selling: the price before GST (billing.revenue_before_gst), for the actual profit so far."""
    spent = round(sum(e.amount for e in expenses), 2)
    by = {}
    for e in expenses:
        by[e.category] = by.get(e.category, 0) + e.amount
    order = {c: n for n, c in enumerate(CATEGORIES)}
    by_category = sorted(((c, round(v, 2)) for c, v in by.items()), key=lambda cv: order.get(cv[0], 99))
    profit = round(selling - spent, 2) if selling is not None else None
    return {'spent': spent, 'in_hand': round(received - spent, 2), 'by_category': by_category, 'profit': profit,
            'margin': round(profit / selling * 100, 1) if profit is not None and selling else None,
            'count': len(expenses)}


def delete_for(project_id):
    """Before a quotation is deleted."""
    from .models import Expense
    if ready():
        Expense.query.filter_by(project_id=project_id).delete()
