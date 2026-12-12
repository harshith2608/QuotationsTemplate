"""Workshop cut list: a carpentry line's design → every part to cut, and a quotation's parts → what to buy.

Ported from the One Furniture app (its Breakdown Calculator method). A line's design (Item.design, JSON, sizes in mm):
    {"type": "Wardrobe", "depth": 600, "back": true, "exposed": 0, "swap": false,
     "layout": {"finish": "Light oak", "sections": [{"w": null, "doors": 2, "shelves": 4, "drawers": 2, "rod": false,
                "drawer_heights": "250, auto", "shelf_at": […], "drawer_at": …, "rod_at": …, "face_at": "bottom"}]}}
The cabinet's width × height are the line's Width × Height (swap, "Height is the width": the other way round); No's is
the number of cabinets. Designs saved before the first size was called Height have no 'hw': their swap meant the
opposite (first size = width), and they are read that way (clean_design turns them into the new form).

Cabinet method (the business's rules, Workshop settings → How parts are worked out):
  * sides full height; top and bottom fit between the sides (or the other way round)
  * cabinet types with Top = "Rails" get 2 top rails instead of a full top
  * shelves are set back from the front; the back panel is fixed on the back, in a groove or inside
  * overlay (or inset) shutters and drawer fronts, less the shutter gap
  * drawers "Front": drawer fronts on the face (kitchen base); "Internal": behind the shutters (wardrobes)
  * drawer box: sides + front/back in the drawer-box board, bottom in the back board, slide clearance
  * a cabinet split into sections has a divider between each; each section has its own doors, shelves, drawers, rod
Every part carries `how`: the rule and the numbers that gave its size.

Settings (AppSetting SETTINGS_KEY, JSON; DEFAULTS until saved): boards (name, thickness, sheet size, price per sheet)
and which board is used for carcass / shutters / drawer boxes / backs, laminate, edge band and wastage, hardware
prices, cabinet types and the construction rules.
"""
import csv
import io
import json
import math
import re

SQFT_MM2 = 92903.04
MM_PER_FT = 304.8
SETTINGS_KEY = 'workshop_settings'

# ── Settings ─────────────────────────────────────────────────────────────────

# Defaults: the construction rules of the One Furniture method, and sample prices to change.
CUT_DEFAULTS = {
    # carcass
    'carcass_thk': 18, 'joint': 'between', 'rail_width': 100,
    'shelf_setback': 20, 'shelf_less_w': 0,
    # back panel
    'back_fit': 'on', 'back_thk': 6, 'back_in_depth': 'N', 'groove_depth': 8, 'back_inset': 0,
    # shutters
    'shutter_fit': 'overlay', 'shutter_gap': 3, 'shutter_gap_w': 3,
    'hinge_rules': [[900, 2], [1500, 3], [2100, 4]], 'hinge_tall': 5,
    # drawers
    'top_drawer_h': 150, 'drawer_clearance': 26, 'drawer_box_thk': 12, 'min_box_h': 80,
    'front_box_less_h': 60, 'front_box_less_d': 50,
    'inner_front_h': 160, 'inner_box_h': 120, 'inner_box_less_h': 40, 'inner_box_less_d': 70, 'inner_front_less_w': 4,
    # edge band and grain
    'edge_carcass': 'L1', 'edge_shelf': 'L1', 'edge_front': 'L1L2W1W2', 'edge_drawer': 'L1', 'keep_grain': 'N',
}
EDGE_CHOICES = [('', 'None'), ('L1', 'One long edge (front)'), ('L1L2', 'Both long edges'),
                ('L1W1W2', 'Long edge + both short'), ('L1L2W1W2', 'All four edges')]
CUT_CHOICES = {
    'joint': [('between', 'Top & bottom fit between the sides'), ('over', 'Sides fit between top & bottom')],
    'back_fit': [('on', 'Fixed on the back, full size'), ('groove', 'Set in a groove'),
                 ('inside', 'Fitted inside, between sides, top & bottom')],
    'back_in_depth': [('N', 'No: depth is the box, the back adds to it'), ('Y', 'Yes: the back is part of the depth')],
    'shutter_fit': [('overlay', 'Overlay: covers the box front'), ('inset', 'Inset: fits inside the box opening')],
    'keep_grain': [('N', 'No'), ('Y', 'Yes')],
    'edge_carcass': EDGE_CHOICES, 'edge_shelf': EDGE_CHOICES, 'edge_front': EDGE_CHOICES, 'edge_drawer': EDGE_CHOICES,
}
# The number rules, in the order the settings page shows them: (key, label, group)
CUT_FIELDS = [
    ('carcass_thk', 'Carcass board thickness', 'Carcass'), ('rail_width', 'Top rail width (Rails cabinets)', 'Carcass'),
    ('shelf_setback', 'Shelves set back from the front', 'Carcass'), ('shelf_less_w', 'Shelves narrower than the inside by', 'Carcass'),
    ('back_thk', 'Back panel thickness', 'Back panel'), ('groove_depth', 'Groove depth (back in a groove)', 'Back panel'),
    ('back_inset', 'Back set in from the rear (groove / inside)', 'Back panel'),
    ('shutter_gap', 'Shutter gap, height', 'Shutters'), ('shutter_gap_w', 'Shutter gap, width', 'Shutters'),
    ('hinge_tall', 'Hinges on a shutter taller than the last rule', 'Shutters'),
    ('top_drawer_h', 'Drawer front height (drawer over doors)', 'Drawers on the face'),
    ('front_box_less_h', 'Box height = slot −', 'Drawers on the face'), ('front_box_less_d', 'Box depth = depth −', 'Drawers on the face'),
    ('inner_front_h', 'Inner drawer front height', 'Drawers behind doors'), ('inner_box_h', 'Inner drawer box height', 'Drawers behind doors'),
    ('inner_box_less_h', 'Box height = front − (typed heights)', 'Drawers behind doors'),
    ('inner_box_less_d', 'Box depth = depth −', 'Drawers behind doors'), ('inner_front_less_w', 'Front narrower than the section by', 'Drawers behind doors'),
    ('drawer_clearance', 'Slide clearance (both sides together)', 'Drawer boxes'), ('drawer_box_thk', 'Drawer box board thickness', 'Drawer boxes'),
    ('min_box_h', 'Smallest box height', 'Drawer boxes'),
]
CUT_CHOICE_FIELDS = [
    ('joint', 'Carcass joint'), ('back_fit', 'Back panel'), ('back_in_depth', 'Depth includes the back'),
    ('shutter_fit', 'Shutters'), ('edge_carcass', 'Edge band: sides, top, bottom'), ('edge_shelf', 'Edge band: shelves'),
    ('edge_front', 'Edge band: shutters & drawer fronts'), ('edge_drawer', 'Edge band: drawer boxes'),
    ('keep_grain', 'Keep the grain on fronts (no turning in the cutting file)'),
]
ROLES = [('carcass', 'Carcass (sides, top, bottom, shelves, dividers)'), ('shutter', 'Shutters & drawer fronts'),
         ('drawer_box', 'Drawer boxes'), ('back', 'Backs & drawer bottoms')]
TOPS = ('Full', 'Rails')
DRAWER_STYLES = ('Internal', 'Front')

DEFAULTS = {
    'boards': [
        {'name': '18mm Carcass Ply', 'thickness': 18, 'length': 2440, 'width': 1220, 'price': 2400},
        {'name': '18mm Shutter Ply', 'thickness': 18, 'length': 2440, 'width': 1220, 'price': 3040},
        {'name': '12mm Ply', 'thickness': 12, 'length': 2440, 'width': 1220, 'price': 2304},
        {'name': '6mm Ply', 'thickness': 6, 'length': 2440, 'width': 1220, 'price': 1920},
    ],
    'roles': {'carcass': '18mm Carcass Ply', 'shutter': '18mm Shutter Ply', 'drawer_box': '12mm Ply', 'back': '6mm Ply'},
    'laminate': {'outer_price': 1600, 'inner_price': 700, 'sheet_length': 2440, 'sheet_width': 1220,
                 'edge_band_per_m': 12, 'wastage_board': 12, 'wastage_laminate': 10, 'wastage_edge': 10},
    'hardware': {'hinge': 120, 'handle': 150, 'channel_pair': 450, 'leg': 40, 'bracket': 60, 'rod': 350},
    # a designed line's cost (profit): material from the cut list + other costs (glue, screws…) + labour
    'costing': {'labour_per_sqft': 280, 'misc_pct': 6},
    'types': [
        {'name': 'Wardrobe', 'top': 'Full', 'drawers': 'Internal', 'legs': 0, 'brackets': 0},
        {'name': 'Kitchen Base', 'top': 'Rails', 'drawers': 'Front', 'legs': 4, 'brackets': 0},
        {'name': 'Kitchen Wall', 'top': 'Full', 'drawers': 'Internal', 'legs': 0, 'brackets': 2},
        {'name': 'Kitchen Tall', 'top': 'Full', 'drawers': 'Internal', 'legs': 4, 'brackets': 0},
        {'name': 'Loft', 'top': 'Full', 'drawers': 'Internal', 'legs': 0, 'brackets': 2},
        {'name': 'TV / Open Unit', 'top': 'Full', 'drawers': 'Internal', 'legs': 0, 'brackets': 2},
        {'name': 'Vanity', 'top': 'Rails', 'drawers': 'Front', 'legs': 0, 'brackets': 2},
    ],
    'depths': {'Wardrobe': 600, 'Kitchen Base': 560, 'Kitchen Wall': 330, 'Kitchen Tall': 560, 'Loft': 600,
               'TV / Open Unit': 400, 'Vanity': 450},
    'construction': {},
}
HARDWARE = [('hinge', 'Hinge (soft-close)', 'nos'), ('handle', 'Handle', 'nos'), ('channel_pair', 'Drawer channels', 'pairs'),
            ('leg', 'Cabinet leg', 'nos'), ('bracket', 'Wall hanging bracket', 'nos'), ('rod', 'Hanging rod with brackets', 'nos')]
PLURAL = {'hinge': 'Hinges (soft-close)', 'handle': 'Handles', 'channel_pair': 'Drawer channels', 'leg': 'Cabinet legs',
          'bracket': 'Wall hanging brackets', 'rod': 'Hanging rods with brackets'}
MAX_BOARDS, MAX_TYPES = 20, 30


def _num(v):
    try:
        return float(str(v).replace(',', '').replace('₹', '').strip())
    except (TypeError, ValueError):
        return None


def _i(v):
    try:
        return max(0, int(float(v or 0)))
    except (TypeError, ValueError):
        return 0


def _g(v):
    return f'{round(v, 1):g}'


def load_settings():
    """The business's Workshop settings, with defaults filled in (read once per request)."""
    from flask import g, has_app_context
    if has_app_context() and '_ws_settings' in g:
        return g._ws_settings
    from .models import AppSetting
    try:
        saved = json.loads(AppSetting.get(SETTINGS_KEY, '') or '{}')
    except (TypeError, ValueError):
        saved = {}
    out = merge(saved if isinstance(saved, dict) else {})
    if has_app_context():
        g._ws_settings = out
    return out


def merge(saved):
    s = json.loads(json.dumps(DEFAULTS))
    for k in ('boards', 'types'):
        if isinstance(saved.get(k), list) and saved[k]:
            s[k] = saved[k]
    for k in ('roles', 'laminate', 'hardware', 'costing', 'construction'):
        if isinstance(saved.get(k), dict):
            s[k].update(saved[k])
    if isinstance(saved.get('depths'), dict):
        s['depths'] = saved['depths']           # (with its own kinds of cabinet)
    s['rules'] = cut_rules(s['construction'])
    return s


def save_settings(data):
    from flask import g, has_app_context
    from .models import AppSetting
    if has_app_context():
        g.pop('_ws_settings', None)
    data = {k: v for k, v in data.items() if k != 'rules'}
    AppSetting.set(SETTINGS_KEY, json.dumps(data))


def cut_rules(saved):
    """The construction rules with defaults filled in."""
    saved = saved or {}
    r = {}
    for k, d in CUT_DEFAULTS.items():
        v = saved.get(k)
        if k == 'hinge_rules':
            ok = isinstance(v, list) and v and all(isinstance(x, (list, tuple)) and len(x) == 2 for x in v)
            r[k] = sorted(([float(a), int(b)] for a, b in v), key=lambda x: x[0]) if ok else [list(x) for x in d]
        elif k in CUT_CHOICES:
            r[k] = v if v in {c for c, _ in CUT_CHOICES[k]} else d
        else:
            n = _num(v)
            r[k] = d if n is None or n < 0 or (k == 'carcass_thk' and n == 0) else n
    r['hinge_tall'] = int(r['hinge_tall'] or 0)
    return r


def settings_from_form(form):
    """(settings, errors) from the Workshop settings page."""
    errors = []
    boards = []
    for name, thk, ln, wd, price in zip(form.getlist('b_name'), form.getlist('b_thk'), form.getlist('b_len'),
                                        form.getlist('b_wid'), form.getlist('b_price')):
        name = ' '.join((name or '').split())[:60]
        if not name:
            continue
        if any(b['name'].lower() == name.lower() for b in boards):
            errors.append(f'Two boards are called {name}: give each its own name.')
            continue
        boards.append({'name': name, 'thickness': _num(thk) or 0, 'length': _num(ln) or 2440, 'width': _num(wd) or 1220,
                       'price': max(0, _num(price) or 0)})
    boards = boards[:MAX_BOARDS]
    if not boards:
        errors.append('Add at least one board.')
    names = {b['name'] for b in boards}
    roles = {}
    for key, _ in ROLES:
        v = form.get(f'role_{key}') or ''
        roles[key] = v if v in names else (boards[0]['name'] if boards else '')
    lam = {k: max(0, _num(form.get(f'lam_{k}')) or 0) for k in DEFAULTS['laminate']}
    for k in ('sheet_length', 'sheet_width'):
        lam[k] = lam[k] or DEFAULTS['laminate'][k]
    hw = {k: max(0, _num(form.get(f'hw_{k}')) or 0) for k, _, _ in HARDWARE}
    costing = {k: max(0, _num(form.get(f'k_{k}')) or 0) for k in DEFAULTS['costing']}
    types, depths = [], {}
    for name, top, dr, legs, br, depth in zip(form.getlist('t_name'), form.getlist('t_top'), form.getlist('t_drawers'),
                                              form.getlist('t_legs'), form.getlist('t_brackets'), form.getlist('t_depth')):
        name = ' '.join((name or '').split())[:40]
        if not name or any(t['name'].lower() == name.lower() for t in types):
            continue
        types.append({'name': name, 'top': top if top in TOPS else 'Full',
                      'drawers': dr if dr in DRAWER_STYLES else 'Internal', 'legs': _i(legs), 'brackets': _i(br)})
        d = _num(depth)
        if d and d > 0:
            depths[name] = d
    types = types[:MAX_TYPES]
    if not types:
        errors.append('Add at least one kind of cabinet.')
    con = {}
    for k, _, _ in CUT_FIELDS:
        n = _num(form.get(f'c_{k}'))
        con[k] = n if n is not None and n >= 0 else CUT_DEFAULTS[k]
    for k, _ in CUT_CHOICE_FIELDS:
        v = form.get(f'c_{k}')
        con[k] = v if v in {c for c, _ in CUT_CHOICES[k]} else CUT_DEFAULTS[k]
    pairs = [(_num(a), _num(b)) for a, b in zip(form.getlist('h_upto'), form.getlist('h_n'))]
    rules = sorted([[a, int(b)] for a, b in pairs if a and b and a > 0 and b > 0], key=lambda x: x[0])
    con['hinge_rules'] = rules or [list(x) for x in CUT_DEFAULTS['hinge_rules']]
    if not con['carcass_thk']:
        con['carcass_thk'] = CUT_DEFAULTS['carcass_thk']
    return {'boards': boards, 'roles': roles, 'laminate': lam, 'hardware': hw, 'costing': costing, 'types': types,
            'depths': depths, 'construction': con}, errors


def type_of(settings, name):
    for t in settings['types']:
        if t['name'] == name:
            return t
    return {'name': name or '', 'top': 'Full', 'drawers': 'Internal', 'legs': 0, 'brackets': 0}


def designer_config(settings):
    """What the designer on the quotation form needs: the kinds of cabinet, their style and usual depth, the rules."""
    return {'types': [t['name'] for t in settings['types']],
            'styles': {t['name']: {'top': t['top'], 'drawers': t['drawers'], 'legs': t['legs']} for t in settings['types']},
            'depths': settings['depths'], 'cut': settings['rules']}


# ── A line's design ──────────────────────────────────────────────────────────

FINISHES = ('Frosty white', 'Light oak', 'Walnut', 'Sage', 'Lavender', 'Graphite')


def parse_heights(text):
    """'250, 150, auto' → [250.0, 150.0, None] (mm); [] when none is typed."""
    out = []
    for bit in re.split(r'[,;/+]+|\s+', str(text or '').strip()):
        bit = bit.strip()
        if not bit:
            continue
        if bit.lower() in ('auto', 'a', '-', '–', 'x'):
            out.append(None)
            continue
        v = _num(bit)
        if v is not None:
            out.append(v if v > 0 else None)
    return out if any(h is not None for h in out) else []


def clean_design(raw):
    """Tidy a design sent by the form (sizes in mm). None when there is none."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    lay = raw.get('layout') if isinstance(raw.get('layout'), dict) else {}
    secs = []
    for x in (lay.get('sections') or [])[:8]:
        if not isinstance(x, dict):
            continue
        w = _num(x.get('w'))
        sec = {'w': round(w, 1) if w and w > 0 else None, 'doors': min(_i(x.get('doors')), 4),
               'shelves': min(_i(x.get('shelves')), 20), 'drawers': min(_i(x.get('drawers')), 10),
               'rod': bool(x.get('rod'))}
        hs = parse_heights(x.get('drawer_heights'))
        sec['drawer_heights'] = ', '.join('auto' if h is None else _g(h) for h in hs)
        at = [_num(v) for v in (x.get('shelf_at') or [])] if isinstance(x.get('shelf_at'), list) else []
        if at and len(at) == sec['shelves'] and all(v is not None and v > 0 for v in at):
            sec['shelf_at'] = [round(v, 1) for v in at]
        for k in ('drawer_at', 'rod_at'):
            v = _num(x.get(k))
            if v is not None and v >= 0 and (k == 'drawer_at' and sec['drawers'] or k == 'rod_at' and sec['rod']):
                sec[k] = round(v, 1)
        if x.get('face_at') == 'bottom' and sec['drawers']:
            sec['face_at'] = 'bottom'
        secs.append(sec)
    if not secs:
        return None
    depth = _num(raw.get('depth'))
    out = {'type': ' '.join(str(raw.get('type') or '').split())[:40],
           'depth': round(depth, 1) if depth and 0 < depth < 10000 else None,
           'back': raw.get('back') is not False, 'exposed': min(_i(raw.get('exposed')), 2),
           # older designs (no hw): swap meant "the first size is the height"; the same cabinet in the new form
           'swap': bool(raw.get('swap')) if raw.get('hw') else not raw.get('swap'), 'hw': True,
           'layout': {'sections': secs}}
    if lay.get('finish') in FINISHES:
        out['layout']['finish'] = lay['finish']
    return out


def design_of(item):
    """The line's design (a dict), or None."""
    raw = getattr(item, 'design', None)
    if not raw:
        return None
    try:
        d = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    return d if isinstance(d, dict) and (d.get('layout') or {}).get('sections') else None


def summary(design):
    """'2 sections · 3 doors · 2 drawers · 4 shelves · 1 hanging rod'."""
    secs = ((design or {}).get('layout') or {}).get('sections') or []
    bits = [f'{len(secs)} sections'] if len(secs) > 1 else []
    for key, one, many in (('doors', 'door', 'doors'), ('drawers', 'drawer', 'drawers'), ('shelves', 'shelf', 'shelves')):
        n = sum(s.get(key, 0) for s in secs)
        if n:
            bits.append(f'{n} {one if n == 1 else many}')
    rods = sum(1 for s in secs if s.get('rod'))
    if rods:
        bits.append(f'{rods} hanging rod{"s" if rods > 1 else ""}')
    return ' · '.join(bits)


class Cabinet:
    """A cabinet to work out: from a quotation line and its design (sizes in mm)."""
    def __init__(self, name, room, width_mm, height_mm, design, qty=1):
        self.name, self.room = name or '', room or ''
        self.width, self.height = width_mm or 0, height_mm or 0
        self.depth = (design or {}).get('depth') or 0
        self.cab_type = (design or {}).get('type') or ''
        self.qty = max(1, _i(qty))
        self.back_panel = (design or {}).get('back') is not False
        self.exposed_sides = _i((design or {}).get('exposed'))
        self.layout = (design or {}).get('layout') or {}

    @classmethod
    def from_item(cls, item, room_name=''):
        d = design_of(item)
        a, b = (item.length or 0) * MM_PER_FT, (item.width or 0) * MM_PER_FT     # the first size (Height), Width
        first_is_width = bool(d.get('hw')) == bool(d.get('swap')) if d else False   # older designs: no hw
        if not first_is_width:
            a, b = b, a                    # the cabinet: width = the line's Width, height = its Height
        if item.is_boq:                # a BOQ line measured by size: its No's (also when No's is on the rate)
            n = item.boq_count if item.boq_count != 1 else max(1, round(item.rate_factor))
        else:
            n = item.count
        return cls(item.name, room_name, a, b, d, n or 1)


# ── Working out the parts ────────────────────────────────────────────────────

def edge_m(code, length, width, qty):
    code = (code or '').upper()
    n_len = ('L1' in code) + ('L2' in code)
    n_wid = ('W1' in code) + ('W2' in code)
    return qty * (n_len * length + n_wid * width) / 1000


def hinges_for(height, r):
    for upto, n in r['hinge_rules']:
        if height <= upto:
            return int(n)
    return int(r['hinge_tall'])


def drawer_slots(H, drawers, shutters, dstyle, heights, DFH, inner_default=160):
    """Height of each drawer's slot (face drawers) or front (drawers behind shutters), top to bottom, + notes.
    heights: typed heights in mm (None = default). One number alone = all drawers."""
    notes = []
    if not drawers:
        if heights:
            notes.append('Drawer heights are typed but there are no drawers.')
        return [], notes
    if len(heights) == 1:
        heights = heights * drawers
    if len(heights) > drawers:
        notes.append(f'{len(heights)} heights for {drawers} drawers: only the first {drawers} are used.')
        heights = heights[:drawers]
    heights = heights + [None] * (drawers - len(heights))
    given = [h for h in heights if h is not None]
    k = drawers - len(given)
    if dstyle == 'Front':
        default = DFH if shutters else ((H - sum(given)) / k if k else 0)
    else:
        default = inner_default
    slots = [(h, True) if h is not None else (default, False) for h in heights]
    if given and k:
        notes.append(f'{k} drawer{"s" if k > 1 else ""} without a height use {default:g} mm.')
    if any(h <= 0 for h, _ in slots):
        notes.append('Some drawers have no height left: check the drawer heights.')
    total = sum(h for h, _ in slots)
    if total > H + 0.5:
        notes.append(f'Drawer heights add up to {total:g} mm, more than the cabinet height {H:g} mm.')
    if dstyle == 'Front' and shutters and total >= H:
        notes.append('No height is left for the shutters below the drawers.')
    return slots, notes


def section_widths(secs, inner_w, T):
    """Inside width of each section in mm: typed widths kept, the rest share what is left after the dividers."""
    room = inner_w - (len(secs) - 1) * T
    fixed = [(x.get('w') or 0) for x in secs]
    free = [i for i, x in enumerate(secs) if not x.get('w')]
    rest = (room - sum(fixed)) / len(free) if free else 0
    widths = [rest if i in free else fixed[i] for i in range(len(secs))]
    notes = []
    if not free and abs(sum(fixed) - room) > 1:
        notes.append(f'Section widths add up to {_g(sum(fixed))} mm but the inside has {_g(room)} mm '
                     f'after the dividers: the last section was made to fit.')
        widths[-1] += room - sum(fixed)
    if any(w <= 0 for w in widths):
        notes.append('A section has no width left: check the section widths.')
    return widths, notes


def cabinet_parts(cab, settings):
    """Everything about one cabinet: front area, hardware and its parts (each with `how` it was sized)."""
    r = settings['rules']
    roles = settings['roles']
    T = r['carcass_thk']
    RAIL = r['rail_width']
    grain_fronts = r['keep_grain']
    t = type_of(settings, cab.cab_type)
    W, H, D = cab.width, cab.height, cab.depth
    valid = W > 0 and H > 0 and D > 0
    n = cab.qty if valid else 0
    top = t.get('top') or 'Full'
    dstyle = t.get('drawers') or 'Internal'
    back = bool(cab.back_panel)
    BK = r['back_thk'] if back else 0
    Dc = D - BK if (back and r['back_fit'] == 'on' and r['back_in_depth'] == 'Y') else D
    inner_w, inner_h = W - 2 * T, H - 2 * T
    behind = (r['back_inset'] + BK) if back and r['back_fit'] != 'on' else 0
    inset = r['shutter_fit'] == 'inset'
    open_h = inner_h if inset else H
    out = dict(name=cab.name, room=cab.room, type=t['name'] or cab.cab_type, W=W, H=H, D=D, n=n, top=top, dstyle=dstyle,
               front_sqft=0, hinges=0, handles=0, channels=0, legs=0, brackets=0, rods=0, parts=[], notes=[])
    if not valid:
        out['notes'].append('Width, height and depth are all needed.')
        return out
    small = [k for k, v in (('width', W), ('height', H), ('depth', D)) if 0 < v < 100]
    if small:
        out['notes'].append(f'{", ".join(small).capitalize()} under 100 mm: check the sizes.')
    out['front_sqft'] = round(W * H / SQFT_MM2 * n, 2)
    out['legs'] = int(t.get('legs') or 0) * n
    out['brackets'] = int(t.get('brackets') or 0) * n
    carcass = roles.get('carcass', '')
    parts = []

    def add(part, length, width, qty, material, edge, kind, grain='N', how='', sec=None, drw=None):
        length, width = round(length, 1), round(width, 1)
        if qty > 0 and length > 0 and width > 0:
            parts.append(dict(room=cab.room, cabinet=cab.name, part=part, length=length, width=width, qty=qty,
                              material=material, edge=edge, grain=grain, kind=kind,
                              edge_m=edge_m(edge, length, width, qty), area=length * width * qty / 1e6, how=how,
                              **({'_sec': sec} if sec is not None else {}), **({'_drw': drw} if drw else {})))

    EC = r['edge_carcass']
    dtxt = f'depth {_g(D)} − back {_g(BK)} = {_g(Dc)}' if Dc != D else f'depth {_g(D)}'
    iw_txt = f'width {_g(W)} − 2 × {_g(T)} board = {_g(inner_w)}'
    if r['joint'] == 'between':
        add('Side', H, Dc, 2 * n, carcass, EC, 'Carcass', how=f'Full height {_g(H)} × {dtxt}')
        tb_w, tb_how = inner_w, f'Between the sides: {iw_txt}'
    else:
        add('Side', inner_h, Dc, 2 * n, carcass, EC, 'Carcass',
            how=f'Between top & bottom: height {_g(H)} − 2 × {_g(T)} board = {_g(inner_h)}')
        tb_w, tb_how = W, f'Full width {_g(W)}'
    add('Bottom', tb_w, Dc, n, carcass, EC, 'Carcass', how=f'{tb_how} × {dtxt}')
    if top == 'Rails':
        add('Top rail', tb_w, RAIL, 2 * n, carcass, EC, 'Carcass', how=f'{tb_how} × rail width {_g(RAIL)}')
    else:
        add('Top', tb_w, Dc, n, carcass, EC, 'Carcass', how=f'{tb_how} × {dtxt}')
    if back:
        if r['back_fit'] == 'on':
            add('Back', H, W, n, roles.get('back', ''), '', 'Back', how=f'Full size {_g(H)} × {_g(W)}')
        elif r['back_fit'] == 'groove':
            g = r['groove_depth']
            add('Back', inner_h + 2 * g, inner_w + 2 * g, n, roles.get('back', ''), '', 'Back',
                how=f'Inside {_g(inner_h)} × {_g(inner_w)} + 2 × {_g(g)} groove')
        else:
            add('Back', inner_h, inner_w, n, roles.get('back', ''), '', 'Back',
                how=f'Inside size {_g(inner_h)} × {_g(inner_w)}')
    secs = (cab.layout or {}).get('sections') or [{'w': None, 'doors': 0, 'shelves': 0, 'drawers': 0, 'rod': False}]
    _sections(secs, add, out, r, roles, dict(T=T, n=n, Dc=Dc, behind=behind, inner_w=inner_w, inner_h=inner_h,
                                             open_h=open_h, inset=inset, dstyle=dstyle, dtxt=dtxt, carcass=carcass,
                                             grain=grain_fronts))
    out['parts'] = _merge_sections(parts, n, single=len(secs) == 1)
    return out


def _sections(secs, add, out, r, roles, k):
    """The parts that depend on the sections: dividers, shelves, shutters, drawers; and the hardware."""
    T, n, Dc, behind = k['T'], k['n'], k['Dc'], k['behind']
    GAP_H, GAP_W, SLIDE, BT = r['shutter_gap'], r['shutter_gap_w'], r['drawer_clearance'], r['drawer_box_thk']
    EC, ES, EF, ED = r['edge_carcass'], r['edge_shelf'], r['edge_front'], r['edge_drawer']
    widths, notes = section_widths(secs, k['inner_w'], T)
    out['notes'] += notes
    ns = len(secs)
    if ns > 1:
        add('Divider', k['inner_h'], Dc - behind, (ns - 1) * n, k['carcass'], EC, 'Carcass',
            how=f"Between top & bottom: height {_g(k['inner_h'])} × {k['dtxt']}" + (f' − back {_g(behind)}' if behind else ''))
    hinges = handles = channels = rods = 0
    for i, (x, sw) in enumerate(zip(secs, widths)):
        tag = f'Section {i + 1}: ' if ns > 1 else ''
        front = sw if k['inset'] else sw + (T if i == 0 else T / 2) + (T if i == ns - 1 else T / 2)
        fw_txt = f'opening {_g(sw)}' if k['inset'] else f'section front {_g(front)}'
        sd = Dc - r['shelf_setback'] - behind
        shw = sw - r['shelf_less_w']
        add('Shelf', shw, sd, x.get('shelves', 0) * n, k['carcass'], ES, 'Carcass', sec=i,
            how=f'Width: section {_g(sw)}' + (f" − {_g(r['shelf_less_w'])}" if r['shelf_less_w'] else '') +
                f" × depth {_g(Dc)} − set back {_g(r['shelf_setback'])}" + (f' − back {_g(behind)}' if behind else '') +
                f' = {_g(sd)}')
        doors, drawers = x.get('doors', 0), x.get('drawers', 0)
        slots, dn = drawer_slots(k['open_h'], drawers, doors, k['dstyle'], parse_heights(x.get('drawer_heights')),
                                 r['top_drawer_h'], r['inner_front_h'])
        out['notes'] += [tag + t for t in dn]
        door_h = (k['open_h'] - sum(h for h, _ in slots) if k['dstyle'] == 'Front' else k['open_h']) - GAP_H
        if doors and door_h > 0:
            add('Shutter', door_h, front / doors - GAP_W, doors * n, roles.get('shutter', ''), EF, 'Front', k['grain'],
                sec=i, how=f'Height: {_g(door_h + GAP_H)} − {_g(GAP_H)} gap = {_g(door_h)}; width: {fw_txt} ÷ {doors}'
                           f' − {_g(GAP_W)} gap = {_g(front / doors - GAP_W)}')
            hinges += doors * hinges_for(door_h, r) * n
        handles += (doors + drawers) * n
        channels += drawers * n
        if x.get('rod'):
            rods += n
        for j, (slot, custom) in enumerate(slots, 1):
            if k['dstyle'] == 'Front':
                fh, fw = slot - GAP_H, front - GAP_W
                bh, bd = max(r['min_box_h'], slot - r['front_box_less_h']), Dc - behind - r['front_box_less_d']
                fhow = f'Slot {_g(slot)} − {_g(GAP_H)} gap; {fw_txt} − {_g(GAP_W)} gap'
                word = 'Drawer front'
            else:
                fh, fw = slot, sw - r['inner_front_less_w']
                bh = max(r['min_box_h'], slot - r['inner_box_less_h']) if custom else r['inner_box_h']
                bd = Dc - behind - r['inner_box_less_d']
                fhow = f"Section {_g(sw)} − {_g(r['inner_front_less_w'])}"
                word = 'Inner drawer front'
            add(word, fh, fw, n, roles.get('shutter', ''), EF, 'Front', k['grain'], sec=i, drw=j, how=fhow)
            add('Drawer side', bd, bh, 2 * n, roles.get('drawer_box', ''), ED, 'Drawer', sec=i, drw=j,
                how=f'Box depth {_g(bd)} × box height {_g(bh)}')
            add('Drawer front/back', sw - SLIDE - 2 * BT, bh, 2 * n, roles.get('drawer_box', ''), ED, 'Drawer', sec=i, drw=j,
                how=f'Section {_g(sw)} − {_g(SLIDE)} slides − 2 × {_g(BT)} box board')
            add('Drawer bottom', bd, sw - SLIDE, n, roles.get('back', ''), '', 'Drawer', sec=i, drw=j,
                how=f'Box depth × section {_g(sw)} − {_g(SLIDE)} slides')
    out['hinges'], out['handles'], out['channels'], out['rods'] = hinges, handles, channels, rods


def _merge_sections(parts, n, single=False):
    """Same part, same size → one line. Same part in different sizes → named by the sections it is in (one section:
    by its drawers, top to bottom)."""
    sizes = {}
    for p in parts:
        sizes.setdefault(p['part'], set()).add((p['length'], p['width'], p['material'], p['edge'], p['grain']))
    merged = {}
    for p in parts:
        key = (p['part'], p['length'], p['width'], p['material'], p['edge'], p['grain'])
        m = merged.get(key)
        if m is None:
            merged[key] = m = dict(p, qty=0, _secs=[], _drws=[])
        m['qty'] += p['qty']
        if p.get('_sec') is not None and p['_sec'] not in m['_secs']:
            m['_secs'].append(p['_sec'])
        if p.get('_drw') and p['_drw'] not in m['_drws']:
            m['_drws'].append(p['_drw'])
    out = []
    for m in merged.values():
        secs, drws = m.pop('_secs'), m.pop('_drws')
        m.pop('_sec', None)
        m.pop('_drw', None)
        if len(sizes[m['part']]) > 1 and single and drws:
            nums = [str(x) for x in drws]
            m['part'] = f"{m['part']} – drawer{'s' if len(nums) > 1 else ''} {', '.join(nums)}"
        elif len(sizes[m['part']]) > 1 and secs:
            nums = [str(x + 1) for x in secs]
            m['part'] = f"{m['part']} – section{'s' if len(nums) > 1 else ''} {', '.join(nums)}"
        m['each'] = f"{m['qty'] // n if n else m['qty']} per cabinet"
        m['edge_m'] = edge_m(m['edge'], m['length'], m['width'], m['qty'])
        m['area'] = m['length'] * m['width'] * m['qty'] / 1e6
        out.append(m)
    return out


def designed_items(project):
    """[(room name, item)] of the quotation's lines that have a design, in order."""
    out = []
    for room in project.rooms_with_items():
        for item in room.item_list:
            if not item.is_fitting and design_of(item):
                out.append((room.name, item))
    return out


def breakdown(cabinets, settings):
    """A list of Cabinet → each cabinet's parts, and what to buy for all of them with the cost."""
    cabs = [cabinet_parts(c, settings) for c in cabinets]
    parts = [p for c in cabs for p in c['parts']]
    lam, hw = settings['laminate'], settings['hardware']
    waste_ply = (lam.get('wastage_board') or 0) / 100
    eb_extra = (lam.get('wastage_edge') or 0) / 100
    boards = []
    for b in settings['boards']:
        bp = [p for p in parts if p['material'] == b['name']]
        if not bp:
            continue
        area = sum(p['area'] for p in bp)
        sheet_m2 = (b.get('length') or 2440) * (b.get('width') or 1220) / 1e6
        sheets = math.ceil(round(area * (1 + waste_ply) / sheet_m2, 6)) if area else 0
        boards.append(dict(name=b['name'], thickness=b.get('thickness'), parts=sum(p['qty'] for p in bp), area=area,
                           size=f"{_g(b.get('length') or 0)} × {_g(b.get('width') or 0)} mm", sheets=sheets,
                           price=b.get('price') or 0, cost=sheets * (b.get('price') or 0),
                           edge_m=sum(p['edge_m'] for p in bp) * (1 + eb_extra)))
    known = {b['name'] for b in settings['boards']}
    unknown = sorted({p['material'] or '(no board)' for p in parts if p['material'] not in known})
    lam_m2 = (lam.get('sheet_length') or 2440) * (lam.get('sheet_width') or 1220) / 1e6
    waste_lam = (lam.get('wastage_laminate') or 0) / 100
    front_area = sum(p['area'] for p in parts if p['kind'] == 'Front')
    exposed = sum(c['H'] * c['D'] * c['n'] * min(2, _i(getattr(cb, 'exposed_sides', 0)))
                  for c, cb in zip(cabs, cabinets)) / 1e6
    carcass_area = sum(p['area'] for p in parts if p['kind'] == 'Carcass')
    outer_area, inner_area = front_area + exposed, front_area + 2 * carcass_area
    sheets = lambda a: math.ceil(round(a * (1 + waste_lam) / lam_m2, 6)) if a else 0
    laminate = [dict(name='Outer laminate (fronts + visible sides)', area=outer_area, sheets=sheets(outer_area),
                     price=lam.get('outer_price') or 0),
                dict(name='Inner liner (carcass both faces + back of fronts)', area=inner_area,
                     sheets=sheets(inner_area), price=lam.get('inner_price') or 0)]
    laminate = [x for x in laminate if x['sheets']]
    for x in laminate:
        x['cost'] = x['sheets'] * x['price']
    tot = lambda k: sum(c[k] for c in cabs)
    edge_total = math.ceil(round(sum(b['edge_m'] for b in boards), 6))
    hardware = [dict(name='Edge band (with extra)', qty=edge_total, unit='m', rate=lam.get('edge_band_per_m') or 0)]
    counts = {'hinge': tot('hinges'), 'handle': tot('handles'), 'channel_pair': tot('channels'), 'leg': tot('legs'),
              'bracket': tot('brackets'), 'rod': tot('rods')}
    for key, label, unit in HARDWARE:
        if counts[key]:
            hardware.append(dict(name=PLURAL[key] if counts[key] > 1 else label, qty=counts[key],
                                 unit=unit, rate=hw.get(key) or 0))
    hardware = [h for h in hardware if h['qty']]
    for h in hardware:
        h['cost'] = h['qty'] * h['rate']
    boards_cost = sum(b['cost'] for b in boards)
    lam_cost = sum(x['cost'] for x in laminate)
    hw_cost = sum(h['cost'] for h in hardware)
    material = boards_cost + lam_cost + hw_cost
    front_sqft = round(tot('front_sqft'), 2)
    co = settings.get('costing') or {}
    misc = material * (co.get('misc_pct') or 0) / 100
    labour = front_sqft * (co.get('labour_per_sqft') or 0)
    out = dict(cabinets=cabs, parts=parts, boards=boards, laminate=laminate, hardware=hardware,
               unknown_materials=unknown, boards_cost=boards_cost, lam_cost=lam_cost, hw_cost=hw_cost,
               material=material, misc=misc, labour=labour, full_cost=material + misc + labour,
               front_sqft=front_sqft, per_sqft=material / front_sqft if front_sqft else 0,
               part_count=sum(p['qty'] for p in parts), sheet_count=sum(b['sheets'] for b in boards))
    _share_costs(out, cabinets, settings)
    return out


def _share_costs(bd, cabinets, settings):
    """Each cabinet's share of the cost (cab['cost']: material, misc, labour, total): boards, laminate and edge band
    by its parts' area and edge length (sheets are bought for the whole job), hardware by its own counts."""
    lam, hw, co = settings['laminate'], settings['hardware'], settings.get('costing') or {}
    per_m2 = {b['name']: b['cost'] / b['area'] for b in bd['boards'] if b['area']}
    lam_rate = {x['name'][:5]: x['cost'] / x['area'] for x in bd['laminate'] if x['area']}   # 'Outer' / 'Inner'
    edge = next((h for h in bd['hardware'] if h['name'].startswith('Edge band')), None)
    edge_total = sum(p['edge_m'] for p in bd['parts'])
    edge_rate = edge['cost'] / edge_total if edge and edge_total else 0
    for c, cb in zip(bd['cabinets'], cabinets):
        ps = c['parts']
        boards = sum(p['area'] * per_m2.get(p['material'], 0) for p in ps)
        front = sum(p['area'] for p in ps if p['kind'] == 'Front')
        carcass = sum(p['area'] for p in ps if p['kind'] == 'Carcass')
        exposed = c['H'] * c['D'] * c['n'] * min(2, _i(getattr(cb, 'exposed_sides', 0))) / 1e6
        laminate = (front + exposed) * lam_rate.get('Outer', 0) + (front + 2 * carcass) * lam_rate.get('Inner', 0)
        hardware = (c['hinges'] * (hw.get('hinge') or 0) + c['handles'] * (hw.get('handle') or 0)
                    + c['channels'] * (hw.get('channel_pair') or 0) + c['legs'] * (hw.get('leg') or 0)
                    + c['brackets'] * (hw.get('bracket') or 0) + c['rods'] * (hw.get('rod') or 0))
        material = boards + laminate + hardware + sum(p['edge_m'] for p in ps) * edge_rate
        misc = material * (co.get('misc_pct') or 0) / 100
        labour = c['front_sqft'] * (co.get('labour_per_sqft') or 0)
        c['cost'] = {'material': round(material, 2), 'misc': round(misc, 2), 'labour': round(labour, 2),
                     'total': round(material + misc + labour, 2)}


def line_costs(rooms, settings=None):
    """{item id: its cost from the cut list (material + other costs + labour, ₹)} for the designed lines of a
    quotation that have no cost typed on them. Only on the Workshop plan (workshop.full())."""
    from . import workshop
    if not (workshop.ready() and workshop.full()):
        return {}
    pairs = [(r.name, i) for r in rooms for i in r.item_list
             if not i.is_fitting and i.own_cost is None and design_of(i)]
    if not pairs:
        return {}
    settings = settings or load_settings()
    bd = breakdown([Cabinet.from_item(i, room) for room, i in pairs], settings)
    return {i.id: c['cost']['total'] for (_, i), c in zip(pairs, bd['cabinets'])}


def project_breakdown(project, settings=None):
    settings = settings or load_settings()
    return breakdown([Cabinet.from_item(i, room) for room, i in designed_items(project)], settings)


def optimizer_csv(parts):
    """Cut list for cutting software (Length, Width, Qty, Material, Grain, Edge, Label), mm."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['Length', 'Width', 'Qty', 'Material', 'Grain', 'Edge', 'Label'])
    for p in parts:
        label = ' – '.join(x for x in (p['room'], p['cabinet'], p['part']) if x)
        w.writerow([f"{p['length']:g}", f"{p['width']:g}", p['qty'], p['material'], p['grain'], p['edge'], label])
    return buf.getvalue()


def order_text(title, bd):
    """The supplier order (no prices), to copy or send on WhatsApp."""
    lines = [f'Material order: {title}', '']
    if bd['boards']:
        lines.append('Boards')
        lines += [f"• {b['name']}: {b['sheets']} sheet{'s' if b['sheets'] != 1 else ''} ({b['size']})" for b in bd['boards']]
    if bd['laminate']:
        lines += ['', 'Laminate']
        lines += [f"• {x['name']}: {x['sheets']} sheet{'s' if x['sheets'] != 1 else ''}" for x in bd['laminate']]
    if bd['hardware']:
        lines += ['', 'Hardware']
        lines += [f"• {h['name']}: {h['qty']:g} {h['unit']}" for h in bd['hardware']]
    return '\n'.join(lines)
