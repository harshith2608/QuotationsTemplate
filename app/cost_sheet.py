"""Your cost from materials (admins only): what a quotation really costs, from the materials that go into it.

The business keeps its own price list of cost materials (Admin → Cost materials): a name, a group (Board, Laminate,
Hardware, Labour…), a unit and its cost per unit, with an optional wastage %. On a saved quotation, Your cost lists
every item room by room plus "Whole quotation": the admin adds materials to an item (4 sheets of 18mm ply, 12 hinges)
or to the whole quotation (transport, adhesive, carpenter days). A line's cost = its quantity (or its area / length
from the sizes typed) × the cost per unit, plus wastage.

In the profit (billing.profit): an item with materials here costs what they add up to, in place of Costs & profit, a
cost typed on the line or its cut list; the whole-quotation materials are added on top. Items without any keep the
estimate they had.

Lines are kept per quotation (one app_settings row, quote_cost_<project>, encrypted like the quotation's amounts), each
with the material's name, unit and cost when it was added (a later change in the price list doesn't change it until
"Use today's costs"). An item is found by its room, its name and which one of that name it is in the room (item ids
change when the quotation is saved): an item renamed or removed leaves its lines under "No longer on the quotation".

Per business, switched on from the console (customer / trial → Features → Your cost from materials), off by default.
"""
import json
import secrets

KEY = 'feature_cost_sheet'
MATERIALS_KEY = 'cost_materials'
WHOLE = 'whole'
MAX_MATERIALS = 500
MAX_LINES = 1000
UNITS = ['sheet', 'sqft', 'sq m', 'rft', 'rmt', 'nos', 'set', 'pair', 'litre', 'kg', 'bag', 'roll', 'box', 'day',
         'trip', 'lump sum']
AREA_UNITS = {'sqft': 'ft', 'sq m': 'm'}          # sized by length × width (in feet / metres)
LENGTH_UNITS = {'rft': 'ft', 'rmt': 'm'}          # sized by a length


def enabled():
    from .models import AppSetting
    return AppSetting.get(KEY, '') == '1'


def console_status():
    return {'ready': True, 'on': enabled()}


def set_enabled(on):
    from .models import AppSetting
    AppSetting.set(KEY, '1' if on else '')


def can_use():
    """On for this business, and the signed-in user is an admin."""
    from flask import has_request_context
    from flask_login import current_user
    return has_request_context() and enabled() and current_user.is_authenticated and current_user.is_admin


def _num(v, lo=0.0):
    try:
        x = round(float(str(v).replace(',', '').strip()), 4)
    except (TypeError, ValueError):
        return None
    return x if x >= lo else None


def _text(v, n):
    return ' '.join(str(v or '').split())[:n]


# ── The business's cost materials ──

def materials():
    """[{'id', 'name', 'group', 'unit', 'rate', 'wastage'}] in the business's order."""
    from .models import AppSetting
    try:
        rows = json.loads(AppSetting.get(MATERIALS_KEY, '') or '[]')
    except ValueError:
        rows = []
    return clean_materials(rows, keep_ids=True)


def clean_materials(rows, keep_ids=False):
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        name = _text(r.get('name'), 80)
        rate = _num(r.get('rate'))
        if not name or rate is None or name.lower() in seen:
            continue
        seen.add(name.lower())
        mid = str(r.get('id') or '')[:16] if keep_ids or r.get('id') else ''
        out.append({'id': mid or secrets.token_hex(4), 'name': name, 'group': _text(r.get('group'), 40),
                    'unit': r.get('unit') if r.get('unit') in UNITS else 'nos', 'rate': rate,
                    'wastage': min(_num(r.get('wastage')) or 0.0, 100.0)})
    return out[:MAX_MATERIALS]


def save_materials(rows):
    from .models import AppSetting
    rows = clean_materials(rows)
    AppSetting.set(MATERIALS_KEY, json.dumps(rows))
    return rows


# ── A quotation's cost lines ──

def _key(project_id):
    return f'quote_cost_{int(project_id)}'


def item_keys(rooms):
    """[(key, room, item)] for every item of the quotation, in order: key = room|item|n (n: which one of that name
    in rooms of that name, from 1)."""
    seen, out = {}, []
    for room in rooms:
        for it in room.item_list:
            base = f'{room.name.strip().lower()}|{it.name.strip().lower()}'
            seen[base] = seen.get(base, 0) + 1
            out.append((f'{base}|{seen[base]}', room, it))
    return out


def quantity(line):
    """What a line counts in its unit: length × width × No's (area units), length × No's (length units), or the
    quantity."""
    n = line.get('qty') or 0
    if line.get('unit') in AREA_UNITS and (line.get('l') or line.get('w')):
        return (line.get('l') or 0) * (line.get('w') or 0) * (n or 1)
    if line.get('unit') in LENGTH_UNITS and line.get('l'):
        return (line.get('l') or 0) * (n or 1)
    return n


def line_cost(line):
    return round(quantity(line) * (line.get('rate') or 0) * (1 + (line.get('wastage') or 0) / 100), 2)


def clean_lines(rows):
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        name = _text(r.get('name'), 80)
        target = str(r.get('target') or '')[:250]
        rate = _num(r.get('rate'))
        if not name or not target or rate is None:
            continue
        line = {'target': target, 'mid': str(r.get('mid') or '')[:16], 'name': name,
                'unit': r.get('unit') if r.get('unit') in UNITS else 'nos', 'rate': rate,
                'wastage': min(_num(r.get('wastage')) or 0.0, 100.0),
                'qty': _num(r.get('qty')) or 0.0, 'l': _num(r.get('l')) or 0.0, 'w': _num(r.get('w')) or 0.0,
                'note': _text(r.get('note'), 120)}
        if quantity(line) > 0:
            out.append(line)
    return out[:MAX_LINES]


def lines(project_id):
    from . import crypto
    from .models import AppSetting
    raw = AppSetting.get(_key(project_id), '') if project_id else ''
    if not raw:
        return []
    try:
        return clean_lines(json.loads(crypto.decrypt(raw)))
    except Exception:
        return []


def save_lines(project_id, rows):
    from . import crypto
    from .models import AppSetting
    rows = clean_lines(rows)
    AppSetting.set(_key(project_id), crypto.encrypt(json.dumps(rows)) if rows else '')
    return rows


def forget(project_id):
    from .models import AppSetting, db
    row = db.session.get(AppSetting, _key(project_id))
    if row:
        db.session.delete(row)


def costs(project_id, rooms):
    """{'items': {item id: cost}, 'whole': cost, 'orphans': [lines], 'lines': n} for the profit: what the
    materials add up to per item and for the whole quotation. Empty when the feature is off or nothing is entered."""
    out = {'items': {}, 'whole': 0.0, 'orphans': [], 'lines': 0}
    if not enabled():
        return out
    rows = lines(project_id)
    if not rows:
        return out
    by_key = {k: it for k, _, it in item_keys(rooms)}
    for line in rows:
        c = line_cost(line)
        if line['target'] == WHOLE:
            out['whole'] += c
        elif line['target'] in by_key:
            iid = by_key[line['target']].id
            out['items'][iid] = round(out['items'].get(iid, 0.0) + c, 2)
        else:
            out['orphans'].append(line)
            continue
        out['lines'] += 1
    out['whole'] = round(out['whole'], 2)
    return out
