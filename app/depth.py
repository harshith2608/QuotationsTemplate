"""Depth on a quotation line: shown on the quotation (form, page, PDFs, customer's link), never in the area.

A measured line's size is Height × Width (× No's) = its area; the depth (e.g. a wardrobe's 2 ft) is only printed
beside it. Kept in items.depth (feet, like the other sizes); BOQ lines and fittings can have one too.

The Depth box on the form is per business, switched on from the console (customer / trial → Features → Depth on
lines), off by default. A depth already typed keeps printing if it is switched off later (it's part of what was
quoted). Until the database update that adds items.depth has run, nothing reads or writes the column.
"""
from flask import g, has_app_context

from .models import db

KEY = 'feature_depth'
MAX_FT = 999

_ready_forever = {}


def item_columns():
    """The items table's column names in this business's schema (read once per request, shared with
    workshop.ready)."""
    from . import tenancy
    schema = tenancy.current_schema()
    cached = g.get('_item_cols') if has_app_context() else None
    if cached and cached[0] == schema:
        return cached[1]
    from sqlalchemy import inspect
    try:
        cols = {c['name'] for c in inspect(db.session.connection()).get_columns('items', schema=schema)}
    except Exception:
        cols = set()
    if has_app_context():
        g._item_cols = (schema, cols)
    return cols


def ready():
    """False until the database update that adds items.depth has run (checked once per request)."""
    from . import tenancy
    schema = tenancy.current_schema()
    if _ready_forever.get(schema):
        return True
    found = 'depth' in item_columns()
    if found:
        _ready_forever[schema] = True
    return found


def enabled():
    """The Depth box shows on the form (and the database has the column)."""
    from .models import AppSetting
    return AppSetting.get(KEY, '') == '1' and ready()


def console_status():
    from .models import AppSetting
    return {'ready': ready(), 'on': AppSetting.get(KEY, '') == '1'}


def set_enabled(on):
    from .models import AppSetting
    AppSetting.set(KEY, '1' if on else '')


def clean(v):
    """A depth in feet from the form, or None (empty, not a number, 0 or too big)."""
    try:
        x = round(float(str(v).replace(',', '').strip()), 4)
    except (TypeError, ValueError):
        return None
    return x if 0 < x <= MAX_FT else None


def of(item):
    """The line's depth in feet, or None (never reads the column before the update)."""
    return (getattr(item, 'depth', None) or None) if ready() else None


def text(ft):
    """'Depth: 2\\' 0"' (in the business's size unit), or '' when there is none."""
    if not ft:
        return ''
    from . import units
    return f'Depth: {units.length(ft)}'
