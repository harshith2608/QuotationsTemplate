"""
Quote to cash: quotation revisions, tax invoices, amounts due, payment reminders and profit.

Everything here lives in its own tables (QuoteRevision, Invoice, PaymentReminder, CostRate…), added by
one database update. Until that update has run (right after a deploy), ready() is False and the
features stay hidden, so a deploy never breaks a business that hasn't been updated yet.

Amounts are encrypted in the database, so totals are worked out in Python, never in SQL.
"""
import json
import re
from datetime import date, datetime

from . import db, tenancy
from .numbers import inr

_ready_forever = {}


def ready():
    """True once the 'quote to cash' tables exist in this business's database."""
    schema = tenancy.current_schema() or ''
    if _ready_forever.get(schema):
        return True
    from flask import g, has_app_context
    if has_app_context() and '_billing_ready' in g:
        return g._billing_ready
    from sqlalchemy import inspect
    try:
        # the newest quote-to-cash column: everything before it exists too
        cols = inspect(db.session.connection()).get_columns('quote_shares', schema=tenancy.current_schema())
        found = any(c['name'] == 'detail' for c in cols)
    except Exception:
        found = False
    if found:
        _ready_forever[schema] = True
    if has_app_context():
        g._billing_ready = found
    return found


# ── Quotation snapshot (revisions, invoices, online approval) ───────────────

PRICED = ('fixed', 'boq')       # snapshot item types priced as quantity × unit price (fittings, BOQ lines)

def _item_rates():
    from . import plywood
    return plywood.rate_map()


def _alt_mobile(project):
    """{'alt_mobile': …} when the quotation has one (only then: older snapshots stay comparable)."""
    from . import alt_mobile
    n = alt_mobile.get(project.id) if project.id else ''
    return {'alt_mobile': n} if n else {}


def quotation_snapshot(project, rooms=None):
    """Everything the customer is quoted, as plain data: customer, rooms and items with rates and amounts,
    the material summary and the totals (and GST, when shown on quotations). Uses the current rates."""
    from . import quote_gst as _qg
    from . import materials as M
    from .catalog import BOQ_ITEMS_LABEL, FIXED_ITEMS_LABEL
    from . import plywood
    from . import layout
    from . import boq
    boq_ready = boq.ready()
    from . import item_images
    img_ready = item_images.ready()
    from . import cutlist, workshop
    ws_ready = workshop.ready()
    rates = _item_rates()
    rooms = rooms if rooms is not None else project.rooms_with_items()
    project_ply = plywood.project_plywood(project)
    out_rooms = []
    for room in rooms:
        items = []
        for i in room.item_list:
            if i.is_fixed:
                row = {'name': i.name, 'type': i.item_type, 'quantity': round(i.shown_quantity if i.is_boq else (i.quantity or 0), 4),
                       'unit_price': round(i.shown_rate if i.is_boq else (i.unit_price or 0), 2),
                       'amount': round((i.quantity or 0) * (i.unit_price or 0), 2)}
                if i.is_boq:
                    row['unit'] = (i.unit if boq_ready else '') or 'nos'
                    if i.price_to_follow:
                        row['tbc'] = True
                    if i.finish:
                        row['finish'] = i.finish           # Acrylic…: only when set, older snapshots stay comparable              # "Price to follow": only when set, older snapshots stay comparable
                    if i.length:                        # measured by size: kept so it prints and restores
                        row.update(length=i.length, width=i.width or 0, count=i.boq_count)
                if boq_ready and i.description:
                    row['description'] = i.description     # only when set: older snapshots stay comparable
                if img_ready and i.image_id:
                    row['image_id'] = i.image_id           # a photo on the line: only when set
                if ws_ready and cutlist.design_of(i):
                    row['design'] = cutlist.design_of(i)   # the inside design (Workshop): only when set
                if i.depth_ft:
                    row['depth'] = i.depth_ft              # its depth (shown only): only when set
                items.append(row)
            else:
                key = plywood.item_key(i, project_ply)
                rate = rates.get(key, 0.0)
                row = {'name': i.name, 'type': 'measured', 'length': i.length, 'width': i.width,
                       'area': round(i.area, 4), 'wood_type': i.wood_type, 'work_type': i.work_type,
                       'material': plywood.label(key, project), 'rate': rate,
                       'amount': round(i.area * rate, 2)}
                if i.count > 1:
                    row['count'] = i.count             # only when >1: older snapshots stay comparable
                own = plywood.item_plywood(i)
                if own:
                    row['plywood'] = own               # only when set: older snapshots stay comparable
                if img_ready and i.image_id:
                    row['image_id'] = i.image_id
                if boq_ready and i.description:
                    row['description'] = i.description
                if ws_ready and cutlist.design_of(i):
                    row['design'] = cutlist.design_of(i)
                if i.depth_ft:
                    row['depth'] = i.depth_ft
                items.append(row)
        room_row = {'name': room.name, 'items': items}
        desc = layout.room_description(room)
        if desc:
            room_row['description'] = desc
        out_rooms.append(room_row)
    summary = []
    area_totals = project.get_item_totals(rooms)
    for key in M.ordered_keys(area_totals):
        area = area_totals.get(key, 0.0)
        if area > 0:
            rate = rates.get(key, 0.0)
            summary.append({'key': plywood.display_key(key, project), 'label': plywood.label(key, project), 'area': round(area, 2), 'rate': rate,
                            'amount': round(area * rate, 2)})
    fixed_total = project.fixed_items_total(rooms)
    boq_total = project.boq_items_total(rooms)
    return {
        'customer': {'name': project.customer_name, 'mobile': project.mobile,
                     'email': project.email or '', 'address': project.address or '',
                     **_alt_mobile(project)},
        'rooms': out_rooms,
        'summary': summary,
        'fittings_label': FIXED_ITEMS_LABEL,
        'fittings_total': round(fixed_total, 2),
        **({'boq_label': BOQ_ITEMS_LABEL, 'boq_total': boq_total} if boq_total else {}),
        'subtotal': round(project.grand_total or 0, 2),
        'discount': {'type': project.discount_type or 'none', 'value': project.discount_value or 0,
                     'amount': project.discount_amount},
        **({'charges': project.extra_charges, 'charges_total': project.charges_total} if project.extra_charges else {}),
        'total': project.final_total,
        **({'gst_rate': _qg.rate(), 'gst': project.gst_amount, 'payable': project.total_payable} if _qg.enabled() else {}),
        'plywood': project.plywood_thickness or '',
        **({'plywood_choice': project.plywood} if plywood.context()['ready'] and project.plywood else {}),
    }


# ── Revisions ────────────────────────────────────────────────────────────────

def revisions(project):
    from .models import QuoteRevision
    from sqlalchemy.orm import joinedload
    if not ready():
        return []
    return (QuoteRevision.query.options(joinedload(QuoteRevision.user)).filter_by(project_id=project.id)
            .order_by(QuoteRevision.number.desc()).all())


def shown_rev(number):
    """The revision number people see: the first saved version is Rev 0 (the original), the first change Rev 1…
    (stored numbers start at 1; URLs and records keep them)."""
    return max((number or 1) - 1, 0)


def latest_revision_number(project):
    from .models import QuoteRevision
    if not ready():
        return None
    last = (QuoteRevision.query.filter_by(project_id=project.id)
            .order_by(QuoteRevision.number.desc()).first())
    return last.number if last else None


def _content(snap):
    """A snapshot without its bookkeeping (restored_from), for 'did anything change?' checks."""
    return {k: v for k, v in snap.items() if k != 'restored_from'}


def record_revision(project, user, when=None, restored_from=None):
    """Save the quotation as it is now as the next revision, unless nothing changed since the last one.
    Returns the revision (new or unchanged latest) or None when the feature isn't ready."""
    from .models import QuoteRevision
    if not ready() or project.status == 'draft':
        return None
    snap = quotation_snapshot(project)
    last = (QuoteRevision.query.filter_by(project_id=project.id)
            .order_by(QuoteRevision.number.desc()).first())
    if last and _content(json.loads(last.snapshot)) == _content(json.loads(json.dumps(snap))):
        return last
    if restored_from:
        snap['restored_from'] = restored_from
    rev = QuoteRevision(project_id=project.id, number=(last.number + 1) if last else 1,
                        created_by=user.id if user else None, created_at=when or datetime.utcnow(),
                        total=snap['total'], snapshot=json.dumps(snap))
    db.session.add(rev)
    db.session.flush()
    return rev


def ensure_first_revision(project, user):
    """Before a quotation made before revisions existed is edited, keep how it was as R1."""
    if ready() and project.status != 'draft' and latest_revision_number(project) is None:
        record_revision(project, project.creator or user, when=project.updated_at or project.created_at)


def restore_preview(project, snap):
    """What restoring a revision would give, at today's rates (measured items are always priced at the
    current rates, like the quotation itself): {'rooms', 'subtotal', 'discount', 'total', 'rate_changes', 'missing'}.
    rate_changes: [(material label, rate then, rate now)]; missing: materials that no longer exist."""
    from . import materials as M
    from . import plywood
    rates = _item_rates()
    valid = {f'{w}|{k}' for w, k, _ in M.combos(include_hidden=True)}
    rooms, subtotal, changes, missing = [], 0.0, {}, []
    ply_ctx = plywood.context()
    project_ply = snap.get('plywood_choice') or ply_ctx['default']
    if snap.get('plywood_choice') and not plywood.known(snap['plywood_choice']):
        missing.append(f"{snap['plywood_choice']} (plywood)")
    for room in snap.get('rooms', []):
        items = []
        for it in room['items']:
            if it['type'] in PRICED:
                items.append({'name': it['name'], 'type': it['type'], 'quantity': it['quantity'],
                              'unit_price': it['unit_price'], 'unit': it.get('unit', ''),
                              'description': it.get('description', ''), 'length': it.get('length', 0),
                              'width': it.get('width', 0), 'count': it.get('count', 1),
                              **({'tbc': True} if it.get('tbc') else {}),
                              **({'finish': it['finish']} if it.get('finish') else {}),
                              **({'design': it['design']} if it.get('design') else {}),
                              **({'depth': it['depth']} if it.get('depth') else {}),
                              **({'image_id': it['image_id']} if it.get('image_id') else {})})
                subtotal += it['quantity'] * it['unit_price']
                continue
            if f"{it['wood_type']}|{it['work_type']}" not in valid:
                missing.append(it['material'])
            if it.get('plywood') and not plywood.known(it['plywood']):
                missing.append(f"{it['plywood']} (plywood)")
            key = plywood.key_for(it['wood_type'], it['work_type'], it.get('plywood') or project_ply)
            rate = rates.get(key, 0.0)
            if round(rate, 2) != round(it.get('rate', rate), 2):
                changes[it['material']] = (it['material'], it['rate'], rate)
            typed = not (it['length'] and it['width'])        # its area typed directly, no size
            items.append({'name': it['name'], 'type': 'measured', 'length': it['length'], 'width': it['width'],
                          'wood_type': it['wood_type'], 'work_type': it['work_type'], 'plywood': it.get('plywood'),
                          'count': it.get('count', 1), 'description': it.get('description', ''),
                          **({'area': it['area'], 'size_mode': 'area'} if typed else {}),
                          **({'design': it['design']} if it.get('design') else {}),
                          **({'depth': it['depth']} if it.get('depth') else {}),
                          **({'image_id': it['image_id']} if it.get('image_id') else {})})
            subtotal += (round(it['area'], 4) if typed else round(it['length'] * it['width'] * it.get('count', 1), 4)) * rate
        rooms.append({'name': room['name'], 'items': items, 'description': room.get('description')})
    subtotal = round(subtotal, 2)
    d = snap.get('discount') or {}
    dtype, dval = d.get('type') or 'none', d.get('value') or 0
    discount = (round(subtotal * dval / 100, 2) if dtype == 'percentage' else
                round(min(dval, subtotal), 2) if dtype == 'fixed' else 0.0)
    charges = snap.get('charges') or []                 # extra charges: never discounted
    return {'rooms': rooms, 'subtotal': subtotal, 'discount': discount, 'charges': charges,
            'total': round(max(subtotal - discount, 0) + sum(c['amount'] for c in charges), 2),
            'rate_changes': list(changes.values()), 'missing': sorted(set(missing))}


def restore_blocker(project):
    """Why a revision can't be restored right now, or None."""
    inv = active_invoice(project)
    if inv:
        return (f'Invoice {inv.number} was issued for this quotation. Cancel it first (on the quotation page), '
                'restore, then issue a new invoice.')
    return None


def _fmt_dim(feet):
    """A size in the business's unit (Settings → Units)."""
    from . import units
    return units.length(feet)


def _describe(item):
    if item['type'] == 'boq':
        from . import boq
        size = boq.size_text(item)
        if item.get('tbc'):
            return (f"{size} = " if size else '') + f"{item['quantity']:g} {item.get('unit') or 'nos'}, price to follow"
        return (f"{size} = " if size else '') + f"{item['quantity']:g} {item.get('unit') or 'nos'} × ₹{inr(item['unit_price'], 0)}"
    if item['type'] == 'fixed':
        return f"{item['quantity']:g} × ₹{inr(item['unit_price'], 0)}"
    count = f" × {item['count']}" if item.get('count', 1) > 1 else ''
    if not item.get('length'):                  # its area typed directly
        from . import units
        return f"{units.area(item.get('area') or 0)}, {item['material']}"
    depth = f", depth {_fmt_dim(item['depth'])}" if item.get('depth') else ''
    return f"{_fmt_dim(item['length'])} × {_fmt_dim(item['width'])}{count}{depth}, {item['material']}"


def compare_snapshots(old, new):
    """Two revisions side by side: [{'name', 'status', 'old_total', 'new_total', 'rows': [{'status', 'old', 'new',
    'old_text', 'new_text', 'changed': {field…}}]}] in the newer one's room order (rooms only in the older one last),
    and the totals. status: 'same' / 'changed' / 'added' / 'removed'. Items are matched by name within a room (the 1st
    "Wardrobe" with the 1st, …); a changed one says which parts changed (quantity, rate, amount, size, description…)."""
    def describe(it):
        return _describe(it) if it else ''

    fields = (('quantity', 'qty'), ('unit_price', 'rate'), ('rate', 'rate'), ('tbc', 'rate'), ('amount', 'amount'),
              ('unit', 'unit'), ('description', 'description'), ('length', 'size'), ('width', 'size'),
              ('count', 'size'), ('depth', 'size'), ('material', 'material'), ('finish', 'finish'), ('image_id', 'photo'))

    def changed(a, b):
        """Which parts of an item differ (missing and empty count as the same)."""
        return {field for key, field in fields if (a.get(key) or None) != (b.get(key) or None)}

    old_rooms = {r['name']: r for r in old.get('rooms', [])}
    new_rooms = {r['name']: r for r in new.get('rooms', [])}
    names = [r['name'] for r in new.get('rooms', [])] + [n for n in old_rooms if n not in new_rooms]
    out = []
    for name in names:
        o, n = old_rooms.get(name), new_rooms.get(name)
        before, after = {}, {}
        for it in (o or {}).get('items', []):
            before.setdefault(it['name'], []).append(it)
        rows, seen = [], {}
        for it in (n or {}).get('items', []):
            k = seen.get(it['name'], 0)
            seen[it['name']] = k + 1
            prev = before.get(it['name'], [])
            if k < len(prev):
                diff = changed(prev[k], it)
                rows.append({'status': 'changed' if diff else 'same', 'old': prev[k], 'new': it, 'changed': diff,
                             'old_text': describe(prev[k]), 'new_text': describe(it)})
            else:
                rows.append({'status': 'added', 'old': None, 'new': it, 'changed': set(), 'old_text': '',
                             'new_text': describe(it)})
        for item_name, prev in before.items():                # items there before, not (or fewer) now
            for it in prev[seen.get(item_name, 0):]:
                rows.append({'status': 'removed', 'old': it, 'new': None, 'changed': set(), 'old_text': describe(it),
                             'new_text': ''})
        total = lambda r: round(sum((i.get('amount') or 0) for i in (r or {}).get('items', []) if not i.get('tbc')), 2)
        status = 'added' if o is None else 'removed' if n is None else (
            'changed' if any(r['status'] != 'same' for r in rows)
            or (o.get('description') or '') != (n.get('description') or '') else 'same')
        out.append({'name': name, 'status': status, 'rows': rows, 'old_total': total(o), 'new_total': total(n),
                    'old_description': (o or {}).get('description') or '', 'new_description': (n or {}).get('description') or ''})
    pick = lambda snap, key: (snap.get(key) if key != 'discount' else (snap.get('discount') or {}).get('amount')) or 0
    totals = [(label, pick(old, key), pick(new, key)) for label, key in
              (('Subtotal', 'subtotal'), ('Discount', 'discount'), ('Extra charges', 'charges_total'), ('Total', 'total'), ('GST', 'gst'),
               ('Grand total (incl. GST)', 'payable'))
              if key in ('subtotal', 'total') or pick(old, key) or pick(new, key)]
    return {'rooms': out, 'totals': totals,
            'counts': {s: sum(1 for r in out for row in r['rows'] if row['status'] == s) for s in ('added', 'removed', 'changed')}}


def diff_snapshots(old, new):
    """Readable list of what changed between two snapshots."""
    changes = []
    old_rooms = {r['name']: r for r in old.get('rooms', [])}
    new_rooms = {r['name']: r for r in new.get('rooms', [])}
    for name in new_rooms:
        if name not in old_rooms:
            changes.append(f'Added room {name}')
    for name in old_rooms:
        if name not in new_rooms:
            changes.append(f'Removed room {name}')
    for name, room in new_rooms.items():
        if name not in old_rooms:
            continue
        before = {}
        for it in old_rooms[name]['items']:
            before.setdefault(it['name'], []).append(it)
        after = {}
        for it in room['items']:
            after.setdefault(it['name'], []).append(it)
        for item_name, items in after.items():
            prev = before.get(item_name, [])
            for idx, it in enumerate(items):
                if idx >= len(prev):
                    changes.append(f'{name}: added {item_name} ({_describe(it)})')
                elif _describe(prev[idx]) != _describe(it):
                    changes.append(f'{name}: {item_name} changed from {_describe(prev[idx])} to {_describe(it)}')
            for it in prev[len(items):]:
                changes.append(f'{name}: removed {item_name}')
        for item_name, prev in before.items():            # items gone completely (none left with that name)
            if item_name not in after:
                changes += [f'{name}: removed {item_name}'] * len(prev)
        if (old_rooms[name].get('description') or '') != (room.get('description') or ''):
            changes.append(f'{name}: description changed')
    if (old.get('plywood_choice') or '') != (new.get('plywood_choice') or '') and new.get('plywood_choice'):
        changes.append(f"Plywood {old.get('plywood_choice') or 'default'} → {new['plywood_choice']}")
    od, nd = old.get('discount', {}), new.get('discount', {})
    if round(od.get('amount', 0), 2) != round(nd.get('amount', 0), 2):
        changes.append(f"Discount ₹{inr(od.get('amount', 0), 0)} → ₹{inr(nd.get('amount', 0), 0)}")
    if (old.get('charges') or []) != (new.get('charges') or []):
        changes.append(f"Extra charges ₹{inr(old.get('charges_total', 0), 0)} → ₹{inr(new.get('charges_total', 0), 0)}")
    oc, nc = old.get('customer', {}), new.get('customer', {})
    for key, label in (('name', 'Customer name'), ('mobile', 'Mobile'), ('alt_mobile', 'Alternate mobile'), ('email', 'Email'), ('address', 'Address')):
        if (oc.get(key) or '') != (nc.get(key) or ''):
            changes.append(f'{label} changed')
    if not changes and round(old.get('total', 0), 2) != round(new.get('total', 0), 2):
        changes.append('Rates changed')
    if round(old.get('total', 0), 2) != round(new.get('total', 0), 2):
        changes.append(f"Total ₹{inr(old.get('total', 0))} → ₹{inr(new.get('total', 0))}")
    return changes


def revision_history(project):
    """[(revision, snapshot, changes vs previous)] newest first."""
    revs = list(reversed(revisions(project)))
    out, prev = [], None
    for r in revs:
        snap = json.loads(r.snapshot)
        out.append((r, snap, diff_snapshots(prev, snap) if prev is not None else []))
        prev = snap
    return list(reversed(out))


# ── Indian GST helpers ───────────────────────────────────────────────────────

STATES = {
    '01': 'Jammu and Kashmir', '02': 'Himachal Pradesh', '03': 'Punjab', '04': 'Chandigarh', '05': 'Uttarakhand',
    '06': 'Haryana', '07': 'Delhi', '08': 'Rajasthan', '09': 'Uttar Pradesh', '10': 'Bihar', '11': 'Sikkim',
    '12': 'Arunachal Pradesh', '13': 'Nagaland', '14': 'Manipur', '15': 'Mizoram', '16': 'Tripura',
    '17': 'Meghalaya', '18': 'Assam', '19': 'West Bengal', '20': 'Jharkhand', '21': 'Odisha',
    '22': 'Chhattisgarh', '23': 'Madhya Pradesh', '24': 'Gujarat', '26': 'Dadra and Nagar Haveli and Daman and Diu',
    '27': 'Maharashtra', '29': 'Karnataka', '30': 'Goa', '31': 'Lakshadweep', '32': 'Kerala', '33': 'Tamil Nadu',
    '34': 'Puducherry', '35': 'Andaman and Nicobar Islands', '36': 'Telangana', '37': 'Andhra Pradesh',
    '38': 'Ladakh', '97': 'Other Territory',
}
GST_RATES = (0, 5, 12, 18, 28)
GSTIN_RE = re.compile(r'^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$')

# Invoice settings (Admin → Settings → Invoices), stored in app_settings
INVOICE_KEYS = ('invoice_prefix', 'invoice_gst_rate', 'invoice_hsn', 'invoice_prices', 'invoice_notes', 'invoice_with_gst',
                'invoice_layout')
DEFAULT_PREFIX = 'INV'
DEFAULT_GST_RATE = 18
PRICES_EXCLUSIVE = 'exclusive'      # quotation amounts are before GST (GST added on top)
PRICES_INCLUSIVE = 'inclusive'      # quotation amounts already include GST


def invoice_settings(values=None):
    """Invoice settings; `values` = already loaded app_settings (from get_many) to save a query."""
    from .models import AppSetting
    s = {k: (values or {}).get(k, '') for k in INVOICE_KEYS} if values is not None else AppSetting.get_many(list(INVOICE_KEYS))
    try:
        rate = float(s['invoice_gst_rate']) if s['invoice_gst_rate'] != '' else DEFAULT_GST_RATE
    except ValueError:
        rate = DEFAULT_GST_RATE
    return {
        'prefix': clean_prefix(s['invoice_prefix']) or DEFAULT_PREFIX,
        'gst_rate': rate if rate in GST_RATES else DEFAULT_GST_RATE,
        'hsn': (s['invoice_hsn'] or '').strip()[:10],
        'prices': s['invoice_prices'] if s['invoice_prices'] in (PRICES_EXCLUSIVE, PRICES_INCLUSIVE) else PRICES_EXCLUSIVE,
        'notes': (s['invoice_notes'] or '').strip(),
        'with_gst': s['invoice_with_gst'] != 'no',          # the usual choice; each invoice can still pick
        'layout': s['invoice_layout'] if s['invoice_layout'] in ('rooms', 'summary') else 'rooms',
        **_quote_gst_invoice(),
    }


def _quote_gst_invoice():
    """GST shown on quotations: an invoice adds GST on the quoted prices at that rate (never a second time)."""
    from . import quote_gst
    if not quote_gst.enabled():
        return {}
    r = quote_gst.rate()
    return {'prices': PRICES_EXCLUSIVE, 'with_gst': True, **({'gst_rate': r} if r in GST_RATES else {})}


def clean_prefix(raw):
    """Invoice number prefix: up to 4 letters/digits, so numbers stay within GST's 16 characters."""
    return re.sub(r'[^A-Za-z0-9]', '', raw or '').upper()[:4]


def financial_year(day):
    """Indian financial year (April–March), e.g. 15 Oct 2026 → '2026-27'."""
    start = day.year if day.month >= 4 else day.year - 1
    return f'{start}-{(start + 1) % 100:02d}'


def next_invoice_number(day, prefix):
    from sqlalchemy import func, select
    from .models import Invoice
    fy = financial_year(day)
    seq = (db.session.scalar(select(func.max(Invoice.seq)).where(Invoice.fy == fy)) or 0) + 1
    return fy, seq, f'{prefix}/{fy}/{seq:03d}'


def business_state_code():
    from .branding import get_brand
    gstin = (get_brand().get('gstin') or '').strip().upper()
    return gstin[:2] if GSTIN_RE.match(gstin) and gstin[:2] in STATES else ''


_ONES = ['', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten', 'Eleven', 'Twelve',
         'Thirteen', 'Fourteen', 'Fifteen', 'Sixteen', 'Seventeen', 'Eighteen', 'Nineteen']
_TENS = ['', '', 'Twenty', 'Thirty', 'Forty', 'Fifty', 'Sixty', 'Seventy', 'Eighty', 'Ninety']


def _two(n):
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (' ' + _ONES[n % 10] if n % 10 else ''))


def _three(n):
    out = []
    if n >= 100:
        out.append(_ONES[n // 100] + ' Hundred')
        n %= 100
    if n:
        out.append(_two(n))
    return ' '.join(out)


def words_indian(n):
    """Integer → words in the Indian system (lakh, crore): 1234567 → 'Twelve Lakh Thirty Four Thousand…'."""
    n = int(n)
    if n == 0:
        return 'Zero'
    parts = []
    crore, n = divmod(n, 10 ** 7)
    if crore:
        parts.append(words_indian(crore) + ' Crore')
    lakh, n = divmod(n, 10 ** 5)
    if lakh:
        parts.append(_two(lakh) + ' Lakh')
    thousand, n = divmod(n, 1000)
    if thousand:
        parts.append(_two(thousand) + ' Thousand')
    if n:
        parts.append(_three(n))
    return ' '.join(parts)


def rupees_in_words(amount):
    amount = round(float(amount or 0), 2)
    rupees = int(amount)
    paise = int(round((amount - rupees) * 100))
    text = f'Rupees {words_indian(rupees)}'
    if paise:
        text += f' and {words_indian(paise)} Paise'
    return text + ' Only'


# ── Invoices ─────────────────────────────────────────────────────────────────

class InvoiceError(Exception):
    pass


LAYOUT_ROOMS = 'rooms'          # every item, grouped by room (like the full quotation)
LAYOUT_SUMMARY = 'summary'      # one line per material & work, plus fittings


def invoice_lines(snapshot, hsn='', layout=LAYOUT_ROOMS):
    """Invoice lines from a quotation snapshot. Room by room: each item with its size, under its room
    ('room' on the line). Summary: one line per material & work and one per fitting. Sizes, areas and rates are
    written in the business's units at the time of issue (the invoice keeps them)."""
    from . import units
    if layout == LAYOUT_ROOMS:
        lines = []
        for room in snapshot['rooms']:
            for it in room['items']:
                if it['type'] in PRICED and (not it['quantity'] or it.get('tbc')):
                    continue                   # a rate-only or price-to-follow BOQ line isn't billed
                if it['type'] in PRICED:
                    from . import boq as _boq
                    from .finishes import label as _label
                    lines.append({'room': room['name'], 'description': _label(it['name'], it.get('finish')),
                                  'detail': ' · '.join(x for x in (_boq.size_text(it), it.get('description', '')) if x),
                                  'hsn': hsn, 'qty': it['quantity'], 'unit': it.get('unit') or 'nos',
                                  'rate': it['unit_price'], 'amount': it['amount']})
                else:
                    from . import materials as M
                    lines.append({'room': room['name'], 'description': it['name'],
                                  'detail': (f"{_fmt_dim(it['length'])} × {_fmt_dim(it['width'])}"
                                             f"{' × ' + str(it['count']) if it.get('count', 1) > 1 else ''} · "
                                             if it.get('length') else '') + f"{M.customer_label(it['material'])}",
                                  'hsn': hsn, 'qty': round(units.area_value(it['area']), 2), 'unit': units.area_label(),
                                  'rate': round(units.rate_value(it['rate']), 2), 'amount': it['amount']})
        return lines + _charge_lines(snapshot, hsn, room='Extra charges')
    lines = [{'description': s['label'], 'hsn': hsn, 'qty': round(units.area_value(s['area']), 2), 'unit': units.area_label(),
              'rate': round(units.rate_value(s['rate']), 2), 'amount': s['amount']} for s in snapshot['summary']]
    fittings = {}
    for room in snapshot['rooms']:
        for it in room['items']:
            if it['type'] in PRICED and it['quantity'] and not it.get('tbc'):
                from .finishes import label as _label
                key = (_label(it['name'], it.get('finish')), it['unit_price'], it.get('unit') or 'nos')
                fittings[key] = fittings.get(key, 0) + it['quantity']
    for (name, price, unit), qty in fittings.items():
        lines.append({'description': name, 'hsn': hsn, 'qty': round(qty, 4), 'unit': unit, 'rate': price,
                      'amount': round(qty * price, 2)})
    return lines + _charge_lines(snapshot, hsn)


def _charge_lines(snapshot, hsn, room=None):
    """The quotation's extra charges (app/extra_charges.py), each a line of its own after the rooms: the invoice's
    discount (the quotation's amount) stays on the rooms only."""
    return [{**({'room': room} if room else {}), 'description': c['name'], 'hsn': hsn, 'qty': 1, 'unit': 'lump sum',
             'rate': c['amount'], 'amount': c['amount']} for c in snapshot.get('charges') or []]


def build_invoice(project, issued_on, gst_rate, prices, customer_gstin='', place_code='', hsn='', notes='',
                  with_gst=True, layout=LAYOUT_ROOMS):
    """Work out an invoice for the quotation as it is now. Returns the frozen data dict.
    Without GST (chosen, or no GSTIN on the business) the invoice carries no GST details at all."""
    from .branding import get_brand
    brand = get_brand()
    snap = quotation_snapshot(project)
    seller_state = business_state_code()
    gst_registered = bool(seller_state) and with_gst
    if not gst_registered:
        customer_gstin, place_code, hsn = '', '', ''
    customer_gstin = (customer_gstin or '').strip().upper().replace(' ', '')
    if customer_gstin and not GSTIN_RE.match(customer_gstin):
        raise InvoiceError(f'"{customer_gstin}" doesn\'t look like a valid GSTIN (15 characters, e.g. 29ABCDE1234F1Z5).')
    if customer_gstin:
        place_code = customer_gstin[:2]
    place_code = (place_code if place_code in STATES else seller_state) if gst_registered else ''
    rate = float(gst_rate) if gst_registered else 0.0
    if rate not in GST_RATES:
        raise InvoiceError('Choose a GST rate.')

    layout = layout if layout in (LAYOUT_ROOMS, LAYOUT_SUMMARY) else LAYOUT_ROOMS
    lines = invoice_lines(snap, hsn, layout)
    gross = round(sum(l['amount'] for l in lines), 2)
    discount = round(snap['discount']['amount'] or 0, 2)
    after_discount = round(max(gross - discount, 0), 2)
    if rate and prices == PRICES_INCLUSIVE:
        taxable = round(after_discount / (1 + rate / 100), 2)
    else:
        taxable = after_discount
    intra = gst_registered and place_code == seller_state
    if not rate:
        taxes = []
    elif intra:
        half = round(taxable * rate / 200, 2)
        taxes = [{'label': f'CGST @ {rate / 2:g}%', 'amount': half}, {'label': f'SGST @ {rate / 2:g}%', 'amount': half}]
    else:
        taxes = [{'label': f'IGST @ {rate:g}%', 'amount': round(taxable * rate / 100, 2)}]
    before_round = round(taxable + sum(t['amount'] for t in taxes), 2)
    # Rounded to the rupee; with GST-inclusive prices the customer pays exactly the quoted price
    total = float(round(after_discount if rate and prices == PRICES_INCLUSIVE else before_round))
    return {
        'seller': {'name': brand['name'], 'address': brand.get('address') or '', 'phone': brand.get('phone') or '',
                   'email': brand.get('email') or '', 'gstin': (brand.get('gstin') or '') if gst_registered else '',
                   'state_code': seller_state if gst_registered else '',
                   'state': STATES.get(seller_state, '') if gst_registered else ''},
        'buyer': dict(snap['customer'], gstin=customer_gstin),
        'place_of_supply': {'code': place_code, 'state': STATES.get(place_code, '')},
        'title': 'TAX INVOICE' if gst_registered else 'INVOICE',
        'gst': gst_registered,
        'issued_on': issued_on.isoformat(),
        'quotation_id': project.id,
        'revision': latest_revision_number(project),
        'lines': lines,
        'gross': gross,
        'discount': discount,
        'discount_label': (f"Discount ({snap['discount']['value']:g}%)" if snap['discount']['type'] == 'percentage'
                           else 'Discount'),
        'taxable': taxable,
        'gst_rate': rate,
        'prices': prices,
        'layout': layout,
        'taxes': taxes,
        'round_off': round(total - before_round, 2),
        'total': total,
        'total_words': rupees_in_words(total),
        'notes': (notes or '').strip(),
        'signatory': {'name': brand.get('signatory_name') or '', 'title': brand.get('signatory_title') or ''},
    }


def issue_invoice(project, user, **kwargs):
    from .models import Invoice
    if not ready():
        raise InvoiceError('Invoices are available after the next database update.')
    if project.status == 'draft':
        raise InvoiceError('Save the quotation before invoicing it.')
    if active_invoice(project):
        raise InvoiceError('This quotation already has an invoice. Cancel it first to issue a new one.')
    if (project.final_total or 0) <= 0:
        raise InvoiceError('The quotation total is zero.')
    issued_on = kwargs.pop('issued_on', None) or date.today()
    settings = invoice_settings()
    data = build_invoice(project, issued_on, **kwargs)
    fy, seq, number = next_invoice_number(issued_on, settings['prefix'])
    inv = Invoice(project_id=project.id, number=number, fy=fy, seq=seq, issued_on=issued_on,
                  total=data['total'], data=json.dumps(data), created_by=user.id if user else None)
    db.session.add(inv)
    db.session.flush()
    return inv


def invoices(project):
    from .models import Invoice
    if not ready():
        return []
    return Invoice.query.filter_by(project_id=project.id).order_by(Invoice.created_at.desc()).all()


def active_invoice(project):
    from .models import Invoice
    if not ready():
        return None
    return (Invoice.query.filter_by(project_id=project.id, status='issued')
            .order_by(Invoice.created_at.desc()).first())


def invoice_data(invoice):
    data = json.loads(invoice.data)
    data.setdefault('gst', data.get('gst_registered', bool(data.get('taxes'))))   # invoices made before 'gst' existed
    return data


def invoice_message(project, invoice, url):
    """WhatsApp / email text sending the invoice link."""
    from .branding import get_brand
    from .demo import demo_enabled
    brand = get_brand()
    due = balance(project, invoice) if invoice.status == 'issued' else 0
    lines = [f'Hello {project.customer_name},', '',
             f'Here is your invoice {invoice.number} from {brand["name"]} for Rs.{inr(invoice.total)}.']
    if due and due < invoice.total:
        lines.append(f'Amount due: Rs.{inr(due)}')
    lines += ['', 'View and download it here:', url, '', 'Thank you for your business!']
    if demo_enabled():
        lines = ['*DEMO — NOT A REAL INVOICE*', ''] + lines
    return '\n'.join(lines)


def email_ready(values=None):
    """True when Admin → Settings → Email has an SMTP server, username and password."""
    from .models import AppSetting
    keys = ('smtp_host', 'smtp_user', 'smtp_pass')
    vals = values if values is not None else AppSetting.get_many(list(keys))
    return all((vals.get(k) or '').strip() for k in keys)


def quotation_email_text(project, link=''):
    from .branding import get_brand
    brand = get_brand()
    lines = [f'Hello {project.customer_name},', '',
             f'Thank you for considering {brand["name"]}. Please find your quotation attached '
             f'(total Rs.{inr(project.final_total)}).']
    if link:
        lines += ['', 'You can also view it and accept it online:', link]
    lines += ['', 'Please reply to this email if you have any questions.', '', f'Regards,', brand['name']]
    if brand.get('phone'):
        lines.append(brand['phone'])
    return '\n'.join(lines)


# ── Amount due, payments, reminders ──────────────────────────────────────────

def amount_due_total(project, invoice=None):
    """What the customer owes in total: the invoice total once invoiced (it may include GST), else the quotation."""
    inv = invoice if invoice is not None else active_invoice(project)
    return round(inv.total, 2) if inv else project.total_payable


def paid_total(project):
    from .models import Payment
    return round(sum(p.amount for p in Payment.query.filter_by(project_id=project.id)), 2)


def balance(project, invoice=None):
    return round(max(amount_due_total(project, invoice) - paid_total(project), 0), 2)


DUE_STAGES = ('confirmed', 'ongoing', 'completed', 'on_hold')


def balances_due(user):
    """Quotations with money still to collect (confirmed or later, or invoiced), biggest balance first."""
    from .models import Invoice, Payment, PaymentReminder, Project, ProjectAccess
    q = Project.query.filter(Project.status != 'draft')
    if not user.is_admin:
        ids = db.session.query(ProjectAccess.project_id).filter_by(user_id=user.id)
        q = q.filter(Project.id.in_(ids))
    projects = q.all()
    if not projects:
        return []
    ids = [p.id for p in projects]
    paid = {}
    for pay in Payment.query.filter(Payment.project_id.in_(ids)):
        paid[pay.project_id] = paid.get(pay.project_id, 0) + pay.amount
    invoiced, reminded = {}, {}
    if ready():
        for inv in Invoice.query.filter(Invoice.project_id.in_(ids), Invoice.status == 'issued'):
            if inv.project_id not in invoiced or inv.created_at > invoiced[inv.project_id].created_at:
                invoiced[inv.project_id] = inv
        for r in PaymentReminder.query.filter(PaymentReminder.project_id.in_(ids)):
            if r.project_id not in reminded or r.sent_at > reminded[r.project_id]:
                reminded[r.project_id] = r.sent_at
    rows = []
    __import__('app.extra_charges', fromlist=['prefetch']).prefetch([p.id for p in projects])
    for p in projects:
        inv = invoiced.get(p.id)
        if p.stage not in DUE_STAGES and not inv:
            continue
        total = round(inv.total, 2) if inv else p.total_payable
        bal = round(max(total - paid.get(p.id, 0), 0), 2)
        if bal <= 0:
            continue
        rows.append({'project': p, 'invoice': inv, 'total': total, 'paid': round(paid.get(p.id, 0), 2),
                     'balance': bal, 'last_reminder': reminded.get(p.id)})
    rows.sort(key=lambda r: -r['balance'])
    return rows


def last_reminder(project):
    from .models import PaymentReminder
    if not ready():
        return None
    return (PaymentReminder.query.filter_by(project_id=project.id)
            .order_by(PaymentReminder.sent_at.desc()).first())


def whatsapp_number(mobile):
    digits = re.sub(r'\D', '', mobile or '')
    if len(digits) == 10:
        digits = '91' + digits
    return digits


def reminder_message(project, amount, pay_link='', pay_settings=None):
    from .branding import get_brand
    from .demo import demo_enabled
    brand = get_brand()
    inv = active_invoice(project)
    total = amount_due_total(project, inv)
    paid = paid_total(project)
    ref = f'Invoice {inv.number}' if inv else 'your quotation'
    lines = [f'Hello {project.customer_name},', '',
             f'This is a friendly reminder from *{brand["name"]}* about the payment for {ref}.', '',
             f'Total: Rs.{inr(total)}']
    if paid:
        lines.append(f'Received so far: Rs.{inr(paid)}')
    lines.append(f'*Amount due: Rs.{inr(amount)}*')
    if pay_link:
        lines += ['', f'Pay online: {pay_link}']
    ps = pay_settings or {}
    if ps.get('upi_id'):
        lines.append(f'UPI: {ps["upi_id"]}')
    if ps.get('account_number'):
        lines.append(f'Bank: {ps.get("bank_name", "")} | {ps.get("account_name", "")} | '
                     f'A/C: {ps["account_number"]} | IFSC: {ps.get("ifsc_code", "")}')
    lines += ['', 'Please ignore this message if you have already paid. Thank you!']
    if demo_enabled():
        lines = ['*DEMO — NOT A REAL PAYMENT REQUEST*', ''] + lines
    return '\n'.join(lines)


# ── Costs & profit (admins only) ─────────────────────────────────────────────

def cost_rates():
    """{('material', 'Wood|Work'): cost per sqft, ('fitting' | 'line', name lower-case): cost per unit}
    (line: one of your items when priced by item, on its base item options)"""
    from .models import CostRate
    if not ready():
        return {}
    return {(c.kind, c.name if c.kind == 'material' else c.name.lower()): c.cost for c in CostRate.query.all()}


def revenue_before_gst(project, invoice=None, settings=None, gst_registered=None):
    """What the business earns from a quotation, without GST (GST is collected for the government).
    Invoiced: the invoice's taxable value. Not invoiced yet: the quoted total, with GST taken out when
    the business usually quotes GST-inclusive prices and issues GST invoices.
    Returns (amount, gst_included_in_quote)."""
    if invoice is not None:
        data = invoice_data(invoice)
        if data.get('gst') and data.get('gst_rate'):
            return round(data['taxable'], 2), data.get('prices') == PRICES_INCLUSIVE
        return project.final_total, False
    settings = settings or invoice_settings()
    if gst_registered is None:
        gst_registered = bool(business_state_code())
    rate = settings['gst_rate']
    if gst_registered and settings['with_gst'] and settings['prices'] == PRICES_INCLUSIVE and rate:
        return round(project.final_total / (1 + rate / 100), 2), True
    return project.final_total, False


def profit(project, rooms=None, invoice=False, costs=None, settings=None, gst_registered=None):
    """Estimated cost and profit of a quotation, before GST, from Admin → Costs. None when no costs are set.
    invoice: its active invoice if known (None = not invoiced); left as False, it is looked up."""
    costs = costs if costs is not None else cost_rates()
    rooms = rooms if rooms is not None else project.rooms_with_items()
    own = sum(1 for r in rooms for i in r.item_list if i.own_cost is not None)   # costs typed on lines (item_costs)
    from . import cutlist
    try:
        designed = cutlist.line_costs(rooms)          # designed lines (Workshop plan): their cut list's cost
    except Exception:
        designed = {}
    from . import cost_sheet
    try:
        sheet = cost_sheet.costs(project.id, rooms)   # Your cost from materials (per item, whole quotation)
    except Exception:
        sheet = {'items': {}, 'whole': 0.0, 'lines': 0}
    if not costs and not own and not designed and not sheet['lines']:
        return None
    from . import plywood
    project_ply = plywood.project_plywood(project)
    total_cost, missing = 0.0, []
    for room in rooms:
        for i in room.item_list:
            if i.id in sheet['items']:                      # its materials (Your cost from materials) win
                total_cost += sheet['items'][i.id]
            elif i.own_cost is not None:                    # then your cost typed on this line
                total_cost += (i.quantity or 0) * i.own_cost if i.is_fixed else i.area * i.own_cost
            elif i.id in designed:                          # then the cut list: material + other costs + labour
                total_cost += designed[i.id]
            elif i.is_fixed:
                c = costs.get(('line', i.name.lower())) if i.is_boq else None
                if c is not None and i.finish:              # Century Bond, Acrylic…: their extra cost
                    from .finishes import cost_for
                    c = cost_for(c, i.finish)
                if c is None:
                    c = costs.get(('fitting', i.name.lower()))
                if c is None:
                    missing.append(f'{room.name}: {i.name}')
                else:
                    total_cost += (i.quantity or 0) * c
            else:
                c = plywood.cost_for(costs, plywood.item_key(i, project_ply))
                if c is None:
                    missing.append(f'{room.name}: {i.name} ({i.wood_type}{" – " + i.work_type if i.work_type else ""})')
                else:
                    total_cost += i.area * c
    total_cost += sheet['whole']                            # materials for the whole quotation
    if invoice is False:
        invoice = active_invoice(project)
    selling, gst_removed = revenue_before_gst(project, invoice, settings, gst_registered)
    profit_ = round(selling - total_cost, 2)
    return {'selling': selling, 'quoted': project.final_total, 'gst_removed': gst_removed,
            'invoiced': invoice is not None, 'cost': round(total_cost, 2), 'profit': profit_,
            'margin': round(profit_ / selling * 100, 1) if selling else 0.0, 'missing': missing, 'own': own,
            'cut_list': len(designed), 'sheet_items': len(sheet['items']), 'sheet_whole': sheet['whole']}
