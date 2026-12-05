"""Workshop: the cabinet designer and cut list (ported from the One Furniture app).

A carpentry line (a wardrobe, a kitchen unit…) gets a depth and a design: sections, doors, shelves, drawers and a
hanging rod, drawn to scale. From the designs, the quotation's cut list: every part to cut with its size, board and
edge band, sheets per board, laminate, edge band, hardware, the cost, a file for cutting software and the supplier
order (app/cutlist.py, the business's Workshop settings).

Sold as its own plan level (plan.WORKSHOP_PLANS: AI + this). Who gets what (access()):
  * 'full'    : a Workshop plan, or an app with no plan end date (a business on its own app, the demo)
  * 'preview' : a trial, or another paid plan: they design items and see the drawing; the cut list, the cutting file
                and the supplier order stay locked, with a Choose a plan link
  * None      : switched off (the console's Features → Workshop for the shared app, WORKSHOP=1 for its own app)
"""
from flask import g, has_app_context

from . import db, platform_switch

SWITCH_KEY = 'workshop'
SWITCH_ENV = 'WORKSHOP'
_ready_forever = {}


def switched_on():
    return platform_switch.is_on(SWITCH_KEY, SWITCH_ENV)


def available():
    """Shown in this app (for every business, full or as a preview): switched on and the database updated."""
    return switched_on() and ready()


def ready():
    """False until the database update that adds items.design has run (checked once per request)."""
    from . import tenancy
    schema = tenancy.current_schema()
    if _ready_forever.get(schema):
        return True
    if has_app_context() and '_ws_ready' in g:
        return g._ws_ready
    from sqlalchemy import inspect
    try:
        found = 'design' in {c['name'] for c in inspect(db.session.connection()).get_columns('items', schema=schema)}
    except Exception:
        found = False
    if found:
        _ready_forever[schema] = True
    if has_app_context():
        g._ws_ready = found
    return found


def access():
    """'full', 'preview' or None (see the module notes)."""
    if not available():
        return None
    from .plan import WORKSHOP_PLANS, load_status
    status = load_status()
    if not status.has_limit or status.plan in WORKSHOP_PLANS:
        return 'full'
    return 'preview'


def full():
    return access() == 'full'
