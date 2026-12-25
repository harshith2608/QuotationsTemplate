"""What the assistant prepares for the person to confirm (app/assistant.py): changes to a saved quotation, to rates and
to a few settings. Nothing here is saved by the AI:

  * a quotation: a button opens its edit form with the changes in it (assistant_bp.edit); it's saved like any edit.
  * the form open on their screen: filled in there directly (change_form), as if typed; they save it.
    Saving it: a button in the chat that presses the form's own Save (save_form).
  * rates and settings: a card shows each old → new value with an Apply button (assistant_bp.apply), admins only.
  * a payment received: the same kind of card, with the balance before and after. Admins only, like Record Payment.

What a button does is signed here when it's shown (sign / opened): only that, only for that person, for a day. If the
quotation, rate or setting has changed since, it isn't applied. Settings: only the ones in SETTINGS. Never the company
name, GSTIN or logo (they lock), bank and payment details, email passwords, users, or who may see rates.
"""
import copy
import hashlib
import json
import re

from . import ai_tools, db

MAX_AGE = 24 * 3600
RATES_MAX = 100                          # rates changed at once
TEXT_MAX = 6000                          # a terms text


class Problem(ValueError):
    """Told to the AI (while preparing) or to the person (when applying)."""


def _signer():
    from flask import current_app
    from itsdangerous import URLSafeTimedSerializer
    from . import tenancy
    return URLSafeTimedSerializer(current_app.secret_key,
                                  salt=f'assistant|{tenancy.current_slug() or ""}|{tenancy.current_schema() or ""}')


def sign(user, kind, data):
    return _signer().dumps({'u': user.id, 'k': kind, 'd': data})


def opened(user, kind, token):
    """What the button was signed for. Raises Problem."""
    from itsdangerous import BadData
    try:
        found = _signer().loads(token or '', max_age=MAX_AGE)
    except BadData:
        raise Problem('That button is too old. Ask the assistant again.')
    if found.get('u') != user.id or found.get('k') != kind:
        raise Problem('That button was made for someone else. Ask the assistant again.')
    return found['d']


def _num(value, low=0.0, high=1e9):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= high else None


def _text(value, limit=100):
    return ' '.join(str(value or '').split())[:limit]


# ── A saved quotation ────────────────────────────────────────────────────────

LINE_FIELDS = {
    'kind': {'type': 'string', 'enum': ['measured', 'fitting', 'line'], 'description': 'For add. measured: priced by '
             'material and size, so all furniture and carpentry (wardrobe, loft, base cabinet, TV unit), also with no '
             'size yet. fitting: from their fittings. line: one of their own items, or a lump sum (civil work)'},
    'name': {'type': 'string'}, 'length_ft': {'type': 'number', 'description': 'The FIRST size, in feet (1 ft = 304.8 mm). On a measured item '
                                           'the form calls it Height. Leave out a size that stays the same'},
    'width_ft': {'type': 'number', 'description': 'The SECOND size, in feet: Width'}, 'count': {'type': 'integer', 'description': 'No\'s'},
    'quantity': {'type': 'number'}, 'unit': {'type': 'string'}, 'material': {'type': 'string'},
    'work_type': {'type': 'string'},
    'rate': {'type': 'number', 'description': 'Only for a fitting or line, only if they gave one'}}
QUOTATION_TOOL = {
    'name': 'change_quotation',
    'description': 'Prepare changes to a saved quotation: shows a button that opens its edit form with the changes in '
                   'it. Nothing is saved until they save it. Read the quotation first, and put every change in one call.',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': ['id'], 'properties': {
        'id': {'type': 'integer', 'description': 'The quotation\'s id'},
        'changes': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False, 'required': ['do'],
                    'properties': {
                        'do': {'type': 'string', 'enum': ['add', 'change', 'remove', 'rename_room', 'remove_room']},
                        'room': {'type': 'integer', 'description': 'The room\'s number in read_quotation'},
                        'line': {'type': 'integer', 'description': 'For change and remove: the line\'s number in that room'},
                        'room_name': {'type': 'string', 'description': 'For add: a new room to make (instead of room). '
                                      'For rename_room: the new name'}, **LINE_FIELDS}}},
        'discount_percent': {'type': 'number', 'description': '0 removes the discount'},
        'discount_amount': {'type': 'number', 'description': 'In rupees'},
        'customer_name': {'type': 'string'}, 'customer_mobile': {'type': 'string'},
        'customer_email': {'type': 'string'}, 'customer_address': {'type': 'string'}}}}


def _saved_rooms(project):
    from . import item_costs
    from .projects import _build_rooms_json
    return json.loads(_build_rooms_json(project, costs=item_costs.can_edit()))


def _state(project, rooms):
    """Changes when the saved quotation does."""
    return hashlib.sha256(json.dumps([rooms, project.discount_type, project.discount_value, project.customer_name],
                                     sort_keys=True, default=str).encode()).hexdigest()[:16]


def _describe(item):
    from . import boq, units
    if item['type'] == 'measured':
        size = f'{units.length(item["length"])} × {units.length(item["width"])}' if item.get('length') else 'size to fill in'
        text = f'{size}, {item["wood_type"]}{" " + item["work_type"] if item.get("work_type") else ""}'
    else:
        text = boq.size_text(item) if item['type'] == 'boq' else ''
        qty = item.get('quantity')
        text = text or (f'{qty:g} {item.get("unit") or "nos"}' if qty not in (None, '') else 'quantity to fill in')
        text += ', price to fill in' if item.get('check') == 'price' else ''
    count = item.get('count') or 1
    return f'{item["name"]} ({text}{f", {count} nos" if item["type"] == "measured" and count > 1 else ""})'


def _new_line(change, cat, rates_ok):
    """A line at the business's own rates, as Draft from a message makes them (ai_tools.to_form)."""
    if not _text(change.get('name')):
        raise Problem('A line to add needs a name.')
    fields = {k: change[k] for k in ('name', 'length_ft', 'width_ft', 'quantity') if change.get(k) is not None}
    fields.update(kind=change.get('kind') or ('line' if cat['by_item'] else 'measured'), count=change.get('count') or 1,
                  **{k: str(change.get(k) or '') for k in ('material', 'work_type', 'unit')})
    name = _text(change['name']).lower()
    if fields['kind'] == 'line' and not cat['by_item'] and change.get('rate') is None and name not in cat['lines']:
        from .models import MasterItem                     # furniture called a line: it would lose its size and price
        if (change.get('length_ft') and change.get('width_ft')) or any(i.name.lower() == name for i in MasterItem.query):
            fields['kind'] = 'measured'
    try:
        draft = ai_tools.Draft(job_title='', questions=[], rooms=[{'name': 'x', 'items': [fields]}])
    except ValueError:
        raise Problem(f'Those details for "{_text(change.get("name"))}" don\'t work.')
    rooms, _, unclear = ai_tools.to_form(draft, cat)
    row = rooms[0]['items'][0]
    if unclear and str(change.get('material') or '').strip():
        raise Problem(f'No material called "{change["material"]}". Theirs: ' + ', '.join(dict.fromkeys(w for w, _, _ in cat['combos'])))
    rate = _num(change.get('rate'))
    if rate is not None and row['type'] != 'measured' and rates_ok:
        row['unit_price'] = rate
        row.pop('tbc', None)
        row.pop('check', None)
    return row


def _change_line(item, change, cat, rates_ok):
    from . import boq, finishes, materials
    if _text(change.get('name')):
        item['name'] = _text(change['name'])
    for key in ('length_ft', 'width_ft'):
        if change.get(key) is not None and not ai_tools._size(_num(change[key])):
            raise Problem('Sizes are in feet, more than 0 and up to 100.')
    length, width = change.get('length_ft'), change.get('width_ft')
    count = change.get('count')
    if count is not None and _num(count, 1, 999) is None:
        raise Problem('No\'s must be from 1 to 999.')
    qty = change.get('quantity')
    if qty is not None and not _num(qty, 0.001):
        raise Problem('The quantity must be more than 0.')
    material = str(change.get('material') or '').strip()
    rate = change.get('rate')
    if rate is not None:
        if item['type'] == 'measured':
            raise Problem('A measured item\'s rate comes from its material: change the material\'s rate instead '
                          '(change_rates), or its material here.')
        if not rates_ok:
            raise Problem('This person isn\'t allowed to see or change rates.')
        if _num(rate) is None:
            raise Problem('The rate must be a number.')
        item['unit_price'] = float(rate)
        item.pop('tbc', None)
    if item['type'] == 'measured':
        if qty is not None:
            raise Problem('A measured item has a size and No\'s, not a quantity.')
        if material or change.get('work_type'):
            found = ai_tools._match_material(material or item['wood_type'], change.get('work_type') or item['work_type'], cat['combos'])
            if not found:
                raise Problem(f'No material called "{material}". Theirs: ' + ', '.join(dict.fromkeys(w for w, _, _ in cat['combos'])))
            descs = materials.descriptions()
            if (item.get('description') or '') == descs.get(item['wood_type'], ''):      # (the old material's own words)
                item['description'] = descs.get(found[0], '')
            item['wood_type'], item['work_type'] = found
        if length is not None or width is not None:
            item['length'], item['width'] = length or item.get('length') or 0, width or item.get('width') or 0
            if not (item['length'] and item['width']):
                raise Problem(f'"{item["name"]}" has no size yet: both sizes are needed.')
        if count is not None:
            item['count'] = int(count)
        if item.get('length'):
            item['area'] = round(item['length'] * item['width'] * (item.get('count') or 1), 4)
        return
    if material:
        fin = ai_tools._finish(material, cat) if item['type'] == 'boq' else None
        if not fin:
            raise Problem(f'"{item["name"]}" can\'t be given the finish "{material}".' + (
                ' Theirs: ' + ', '.join(o['name'] for o in cat['finishes'].values()) if cat['finishes'] else ''))
        new = fin['name'] if fin['extra'] or fin['amount'] else ''
        if rate is None and item.get('unit_price') is not None:
            item['unit_price'] = finishes.rate_for(finishes.base_rate(item['unit_price'], item.get('finish') or ''), new)
        item['finish'] = new
    if item['type'] == 'boq' and boq.size_mode(item.get('unit')) and (length or width or (count is not None and item.get('length'))):
        mode = boq.size_mode(item['unit'])
        item['length'], item['width'] = length or item.get('length') or 0, (width or item.get('width') or 0) if mode == 'area' else 0
        if not item['length'] or (mode == 'area' and not item['width']):
            raise Problem(f'"{item["name"]}" has no size yet: both sizes are needed.')
        item['count'] = int(count) if count is not None else item.get('count') or 1
        item['quantity'] = boq.quantity_from_size(item['unit'], item['length'], item['width'], item['count'])
    elif length or width:
        raise Problem(f'"{item["name"]}" is priced by {item.get("unit") or "piece"}: it has a quantity, not a size.')
    elif qty is None and count is not None:
        qty = count
    if qty is not None:
        item['quantity'] = float(qty)
        if item['type'] == 'boq':
            item.update(length=0, width=0, count=1)


def change_rooms(rooms, changes, rates_ok):
    """(the rooms with the changes in them, what changed in words). Rooms and lines are numbered as saved, whatever is
    added or removed. Raises Problem."""
    cat = ai_tools._catalog()
    rooms, said = copy.deepcopy(rooms), []
    saved, removed, added = [list(r['items']) for r in rooms], set(), {}
    gone = set()

    def room_of(change):
        n = change.get('room')
        if not isinstance(n, int) or not 1 <= n <= len(saved) or n - 1 in gone:
            raise Problem(f'There is no room number {n}: read the quotation for its numbers.')
        return n - 1

    for change in changes:
        if not isinstance(change, dict):
            raise Problem('Each change must say what to do.')
        do = change.get('do')
        if do == 'add':
            name = _text(change.get('room_name'))
            if name and change.get('room') is None:
                r = next((i for i, x in enumerate(rooms) if x['name'].lower() == name.lower() and i not in gone), None)
                if r is None:
                    rooms.append({'name': name, 'items': [], 'description': ''})
                    r = len(rooms) - 1
            else:
                r = room_of(change)
            row = _new_line(change, cat, rates_ok)
            added.setdefault(r, []).append(row)
            said.append(f'{rooms[r]["name"]}: added {_describe(row)}')
            continue
        r = room_of(change)
        if do == 'rename_room':
            name = _text(change.get('room_name'))
            if not name:
                raise Problem('The room\'s new name is missing.')
            said.append(f'{rooms[r]["name"]} renamed {name}')
            rooms[r]['name'] = name
        elif do == 'remove_room':
            gone.add(r)
            said.append(f'Removed the room {rooms[r]["name"]} ({len(saved[r])} line{"" if len(saved[r]) == 1 else "s"})')
        elif do in ('change', 'remove'):
            n = change.get('line')
            if not isinstance(n, int) or not 1 <= n <= len(saved[r]) or (r, n - 1) in removed:
                raise Problem(f'{rooms[r]["name"]} has no line number {n}: read the quotation for its numbers.')
            item = saved[r][n - 1]
            before = _describe(item)
            if do == 'remove':
                removed.add((r, n - 1))
                said.append(f'{rooms[r]["name"]}: removed {before}')
            else:
                old = copy.deepcopy(item)
                _change_line(item, change, cat, rates_ok)
                if item == old:
                    raise Problem(f'Nothing to change in {before}.')
                if item.get('pending') and any(change.get(f) is not None for f in ('length_ft', 'width_ft', 'quantity', 'count')) \
                        and (item.get('length') or item['type'] != 'measured'):
                    for f in ('pending', 'half'):              # (a line on an open form that waited for its size)
                        item.pop(f, None)
                after = _describe(item)
                price = (f', now {ai_tools._money(item["unit_price"])} each' if item['type'] != 'measured' and rates_ok
                         and item.get('unit_price') != old.get('unit_price') else '')
                finish = f', {item["finish"]}' if item.get('finish') and item.get('finish') != old.get('finish') else ''
                said.append(f'{rooms[r]["name"]}: {before} → {after}{finish}{price}' if after != before else
                            f'{rooms[r]["name"]}: {before}{finish}{price}')
        else:
            raise Problem('Each change must be add, change, remove, rename_room or remove_room.')
    out = []
    for r, room in enumerate(rooms):
        if r in gone:
            continue
        kept = [i for n, i in enumerate(saved[r]) if (r, n) not in removed] if r < len(saved) else []
        room['items'] = kept + added.get(r, [])
        if room['items']:
            out.append(room)
    if not out:
        raise Problem('That would leave the quotation empty. To delete it, they use Delete on the quotation.')
    return out, said


def _details(wanted):
    """(discount or None, customer's fields, both in words) asked for."""
    from .marketing import normalise_phone
    said = []
    discount = None
    pct, amount = wanted.get('discount_percent'), wanted.get('discount_amount')
    if pct is not None:
        if _num(pct, 0, 100) is None:
            raise Problem('The discount must be from 0 to 100%.')
        discount = ('percentage', float(pct)) if float(pct) else ('none', 0)
        said.append(f'Discount: {float(pct):g}%' if float(pct) else 'Discount removed')
    elif amount is not None:
        if _num(amount) is None:
            raise Problem('The discount must be an amount.')
        discount = ('fixed', float(amount)) if float(amount) else ('none', 0)
        said.append(f'Discount: {ai_tools._money(float(amount))}' if float(amount) else 'Discount removed')
    customer = {}
    if _text(wanted.get('customer_name')):
        customer['customer_name'] = _text(wanted['customer_name'], 80)
    if _text(wanted.get('customer_mobile')):
        phone = normalise_phone(str(wanted['customer_mobile'])) or ''
        if not phone:
            raise Problem('That mobile number doesn\'t look right.')
        customer['mobile'] = phone[2:]
    if _text(wanted.get('customer_email')):
        if '@' not in wanted['customer_email']:
            raise Problem('That email doesn\'t look right.')
        customer['email'] = _text(wanted['customer_email'], 120)
    if _text(wanted.get('customer_address')):
        customer['address'] = _text(wanted['customer_address'], 300)
    labels = {'customer_name': 'name', 'mobile': 'mobile', 'email': 'email', 'address': 'address'}
    said += [f'Customer\'s {labels[k]}: {v}' for k, v in customer.items()]
    return discount, customer, said


def _changed(project, wanted, user):
    """{'rooms', 'said', 'discount', 'customer'} for a quotation as saved now."""
    from . import rate_access
    rooms, said = _saved_rooms(project), []
    changes = wanted.get('changes') if isinstance(wanted.get('changes'), list) else []
    if changes:
        rooms, said = change_rooms(rooms, changes, rate_access.can_see(user, project.id))
    discount, customer, more = _details(wanted)
    said += more
    if not said:
        raise Problem('Say at least one change.')
    return {'rooms': rooms, 'said': said, 'discount': discount, 'customer': customer}


# ── The quotation form open on their screen (not saved yet) ──────────────────

FORM_TOOL = {
    'name': 'change_open_form',
    'description': 'Fill in or change the quotation form open on their screen, straight away: the customer\'s details, '
                   'rooms, lines, discount. Its rooms and lines are numbered in on_screen. Nothing is saved: they save '
                   'the form. Only when on_screen says a form is open. Put every change in one call.',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': [], 'properties': {
        k: v for k, v in QUOTATION_TOOL['input_schema']['properties'].items() if k != 'id'}}}
FORM_LINES = 500


def open_form(user, data):
    """The form as the page sent it with the question, cleaned: {'rooms', 'customer', 'discount', 'rates_ok'}, or None.
    It only ever goes back to that same page."""
    from . import rate_access
    if not isinstance(data, dict) or not isinstance(data.get('rooms'), list) or not isinstance(data.get('customer'), dict):
        return None
    rooms, lines = [], 0
    for r in data['rooms'][:100]:
        if not isinstance(r, dict) or not isinstance(r.get('items'), list):
            return None
        items = []
        for i in r['items']:
            if not isinstance(i, dict) or i.get('type') not in ('measured', 'fixed', 'boq') or not str(i.get('name') or '').strip():
                return None
            i = dict(i, name=str(i['name'])[:300], k=str(i.get('k') or '')[:40])
            for f in ('length', 'width', 'area', 'quantity', 'unit_price', 'count'):
                if f in i:
                    i[f] = _num(i[f]) or 0
            for f in ('wood_type', 'work_type', 'unit', 'finish', 'plywood', 'description'):
                if f in i or (i['type'] == 'measured' and f in ('wood_type', 'work_type')):
                    i[f] = str(i.get(f) or '')[:3000]
            i['count'] = int(i.get('count') or 1)
            if i['type'] != 'boq' and i['type'] != 'measured':
                i.pop('count')
            items.append(i)
        lines += len(items)
        rooms.append({'k': str(r.get('k') or '')[:40], 'name': str(r.get('name') or '')[:200], 'items': items})
    if lines > FORM_LINES:
        return None
    pid = re.search(r'/projects/(\d+)/edit$', str(data.get('action') or ''))
    d = data.get('discount') if isinstance(data.get('discount'), dict) else {}
    return {'rooms': rooms, 'discount': (str(d.get('type') or 'none'), _num(d.get('value')) or 0),
            'customer': {k: str(data['customer'][k] or '')[:300] for k in ('customer_name', 'mobile', 'email', 'address')
                         if k in data['customer']},
            'rates_ok': rate_access.can_see(user, int(pid.group(1)) if pid else None)}


def form_text(form):
    """The open form in words, for the AI."""
    c = form['customer']
    out = ['A quotation form is open on their screen, not saved yet ("this", "here" and changes mean this form):',
           'Customer: ' + ('; '.join(f'{k.replace("customer_", "")}: {v or "empty"}' for k, v in c.items()) or
                           'none, it is a template')]
    for n, room in enumerate(form['rooms'], 1):
        out.append(f'Room {n}: {room["name"] or "(no name yet)"}' + ('' if room['items'] else ' (no lines)'))
        for k, i in enumerate(room['items'], 1):
            price = (f' at {ai_tools._money(i["unit_price"])}' if form['rates_ok'] and i.get('unit_price') and i['type'] != 'measured' else '')
            out.append(f'  {k}. {_describe({**i, "quantity": None} if i.get("pending") else i)}{price}')
    kind, value = form['discount']
    out.append('Discount: ' + ('none' if kind == 'none' or not value else f'{value:g}%' if kind == 'percentage' else ai_tools._money(value)))
    return '\n'.join(out)[:12000]


def change_form(user, args, made):
    """The changes for the page to put in the open form (static/js/project_form.js quoteForm.apply)."""
    form = made.form
    if form is None:
        raise Problem('No quotation form is open on their screen. For a saved quotation use change_quotation; for a new '
                      'one, prepare_quotation or offer_templates.')
    changes = args.get('changes') if isinstance(args.get('changes'), list) else []
    rooms, said = change_rooms(form['rooms'], changes, form['rates_ok']) if changes else (None, [])
    discount, customer, more = _details(args)
    if any(k not in form['customer'] for k in customer):
        raise Problem('This form is a template: it has no customer.')
    said += more
    if not said:
        raise Problem('Say at least one change.')
    if 'form' in made:
        raise Problem('The form was already changed in this answer: tell them to ask for the rest next.')
    made['form'] = {'rooms': rooms, 'discount': discount, 'customer': customer, 'said': said}
    return 'Filled in on their form now, not saved yet: they check it and save. The changes are listed below your answer.'


SAVE_TOOL = {
    'name': 'save_form',
    'description': 'Show a button that saves the quotation form open on their screen. Only when on_screen says a form is '
                   'open and they ask to save it. With changes in the same message, call change_open_form too.',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': [], 'properties': {}}}


def save_form(user, args, made):
    if made.form is None:
        raise Problem('No quotation form is open on their screen, so there is nothing to save.')
    made['save'] = True
    return ('A Save button is now below your answer. Not saved until they tap it. If the form still misses something it '
            'needs (the customer\'s name, a size), the form shows them what.')


def _editable(user, pid):
    from . import access
    from .models import Project
    try:
        project = db.session.get(Project, int(pid))
    except (TypeError, ValueError):
        project = None
    if project is None or not access.can_view(project, user):
        raise Problem('No such quotation, or this person doesn\'t have access to it.')
    if not access.can_edit(project, user):
        raise Problem('This person can see this quotation but not edit it: their admin can allow it.')
    return project


def prepare_quotation_change(user, args, made):
    project = _editable(user, args.get('id'))
    found = _changed(project, args, user)
    wanted = {k: v for k, v in args.items() if k != 'id'}
    made['edit'] = {'customer': project.customer_name, 'said': found['said'],
                    'token': sign(user, 'edit', {'id': project.id, 'wanted': wanted, 'state': _state(project, _saved_rooms(project))})}
    return ('The button "Open with these changes" is now below your answer, with this list above it:\n- '
            + '\n- '.join(found['said']) + '\nNothing is saved until they save the form.')


def open_quotation_change(user, token):
    """(project, what _changed gives) for the edit form. Raises Problem."""
    data = opened(user, 'edit', token)
    project = _editable(user, data['id'])
    if _state(project, _saved_rooms(project)) != data['state']:
        raise Problem('This quotation has changed since you asked, so nothing was filled in. Ask the assistant again.')
    return project, _changed(project, data['wanted'], user)


# ── Rates ────────────────────────────────────────────────────────────────────

RATES_TOOL = {
    'name': 'change_rates',
    'description': 'Prepare changes to the business\'s own rates (admins only): shows a card with each old and new rate '
                   'and an Apply button. Nothing changes until they tap it. Look the rates up first (find_rates) and use '
                   'the exact names. Put every change in one call.',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': ['changes'], 'properties': {
        'changes': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False, 'required': ['do', 'kind'],
                    'properties': {
                        'do': {'type': 'string', 'enum': ['set', 'percent', 'add'], 'description': 'set: a new rate for '
                               'one name. percent: raise (or lower, with -) every rate whose name has these words. add: '
                               'a new name with its rate'},
                        'kind': {'type': 'string', 'enum': ['material', 'item', 'fitting']},
                        'name': {'type': 'string', 'description': 'set: the exact name from find_rates, or just the material for all its work types. percent: words in '
                                 'the names, empty for all of that kind. add: the new name'},
                        'rate': {'type': 'number', 'description': 'For set and add, in the unit find_rates shows'},
                        'percent': {'type': 'number'},
                        'unit': {'type': 'string', 'description': 'For adding an item or fitting: sqft, rft, nos…'}}}}}}}


def rate_rows():
    """{(kind, key): {'label', 'rate' (as shown), 'unit'}}: key 'Material|Work' or the row's id."""
    from . import boq, materials, units
    from .models import BoqItem, ItemRate, PriceListItem
    out = {}
    if not boq.enabled():
        saved = {(r.wood_type, r.work_type): r.rate_per_sqft for r in ItemRate.query.all()}
        for wood, work, label in materials.combos():
            out[('material', f'{wood}|{work}')] = {'label': label, 'rate': round(units.rate_value(saved.get((wood, work), 0)), 2),
                                                   'unit': units.rate_label().lstrip('/')}
    if boq.ready():
        q = BoqItem.query if boq.enabled() else BoqItem.query.filter(BoqItem.unit == boq.LUMP_SUM)
        for b in q.order_by(BoqItem.id):
            out[('item', str(b.id))] = {'label': b.name, 'rate': round(b.rate or 0, 2), 'unit': b.unit or 'nos'}
    for p in PriceListItem.query.order_by(PriceListItem.name):
        out[('fitting', str(p.id))] = {'label': p.name, 'rate': round(p.price or 0, 2), 'unit': p.unit or 'nos'}
    return out


def _piece(unit):
    unit = _text(unit, 30)
    return 'piece' if unit.lower() in ('', 'each', 'pc', 'pcs', 'pieces') else unit


def _shown(rate, unit):
    return f'{ai_tools._money(round(rate, 2))} per {unit}'


def prepare_rates(user, args, made):
    from . import boq, materials
    if not user.is_admin:
        raise Problem('Only an admin can change rates.')
    now, rows, new_names = rate_rows(), {}, set()
    for c in args.get('changes') if isinstance(args.get('changes'), list) else []:
        if not isinstance(c, dict):
            raise Problem('Each change must say what to do.')
        kind, name = c.get('kind'), _text(c.get('name'))
        mine = {k: v for k, v in now.items() if k[0] == kind}
        if c.get('do') == 'percent':
            pct = _num(c.get('percent'), -90, 500)
            if not pct:
                raise Problem('The percentage must be between -90 and 500, and not 0.')
            words = name.lower().split()
            found = [k for k, v in mine.items() if v['rate'] and all(w in v['label'].lower() for w in words)]
            if not found:
                raise Problem(f'No {kind} rates with "{name}".')
            for k in found:
                new = mine[k]['rate'] * (1 + pct / 100)
                rows[k] = [*k, mine[k]['label'], mine[k]['rate'], float(int(new + 0.5)) if new >= 20 else round(new, 2), mine[k]['unit']]
            continue
        rate = _num(c.get('rate'), 0, 1e8)
        if rate is None:
            raise Problem(f'The rate for "{name}" is missing or not a number.')
        same = [k for k, v in mine.items() if v['label'].lower() == name.lower()]
        if c.get('do') == 'set':
            if not same and kind == 'material':        # the material itself: Box Work and Frame Work alike
                same = [k for k in mine if k[1].split('|')[0].lower() == name.lower()]
            if not same:
                near = [v['label'] for v in mine.values() if any(w in v['label'].lower() for w in name.lower().split())][:10]
                raise Problem(f'No {kind} called exactly "{name}".' + (f' Near it: {"; ".join(near)}' if near else ''))
            for k in same:
                rows[k] = [*k, mine[k]['label'], mine[k]['rate'], round(rate, 2), mine[k]['unit']]
        elif c.get('do') == 'add':
            if len(name) < 2:
                raise Problem('What\'s added needs a name.')
            if kind == 'material':
                if boq.enabled():
                    raise Problem('This business prices by item: add an item, not a material.')
                if not materials.table_ready():
                    raise Problem('Materials can\'t be added just now.')
                try:
                    name = materials.clean_name(name)
                except ValueError as exc:
                    raise Problem(str(exc))
                from .models import Material
                taken = Material.query.filter(db.func.lower(Material.name) == name.lower()).first()
                unit = __import__('app.units', fromlist=['rate_label']).rate_label().lstrip('/')
            else:
                if kind == 'item' and not boq.ready():
                    raise Problem('Items can\'t be added here.')
                taken = same
                unit = (_piece(c.get('unit')) if kind == 'fitting' else
                        boq.clean_unit(c.get('unit')) if boq.enabled() else boq.LUMP_SUM)
            if taken or (kind, name.lower()) in new_names:
                raise Problem(f'"{name}" is already there: use set.')
            new_names.add((kind, name.lower()))
            rows[(kind, f'+{name}')] = [kind, '+', name, None, round(rate, 2), unit]
        else:
            raise Problem('Each change must be set, percent or add.')
    rows = [r for r in rows.values() if r[3] != r[4]]
    if not rows:
        raise Problem('Those are already the rates.')
    if len(rows) > RATES_MAX:
        raise Problem(f'That changes {len(rows)} rates; up to {RATES_MAX} at a time. Do it in parts.')
    made['apply'] = {'title': f'{len(rows)} rate{"" if len(rows) == 1 else "s"} to change', 'token': sign(user, 'rates', rows),
                     'rows': [{'label': r[2], 'old': 'new' if r[3] is None else _shown(r[3], r[5]), 'new': _shown(r[4], r[5])} for r in rows],
                     'note': 'New quotations use these. Saved quotations keep their prices until they\'re edited.'}
    return ('A card with an Apply button is now below your answer. Not changed until they tap it:\n'
            + '\n'.join(f'- {r["label"]}: {r["old"]} → {r["new"]}' for r in made['apply']['rows'][:30]))


def _apply_rates(rows):
    from . import boq, materials, plywood, units
    from .catalog import WORK_TYPES
    from .models import BoqItem, ItemRate, Material, PriceListItem
    now = rate_rows()
    for kind, key, label, old, new, unit in rows:
        if key == '+':
            clash = (Material.query.filter(db.func.lower(Material.name) == label.lower()).first() if kind == 'material'
                     else any(k[0] == kind and v['label'].lower() == label.lower() for k, v in now.items()))
            if clash:
                raise Problem(f'"{label}" is already there, so nothing was changed.')
        elif (kind, key) not in now or now[(kind, key)]['rate'] != old:
            raise Problem(f'The rate of "{label}" has changed since you asked, so nothing was changed. Ask the assistant again.')
    for kind, key, label, old, new, unit in rows:
        if kind == 'material':
            if key == '+':
                # like most of their materials: with Box Work / Frame Work or not, on plywood or not
                others = Material.query.filter_by(active=True).all()
                mostly = lambda flags: bool(flags) and sum(map(bool, flags)) * 2 > len(flags)
                works = mostly([m.uses_work_types for m in others])
                mat = Material(name=label, uses_work_types=works, active=True,
                               sort_order=max([m.sort_order or 0 for m in others] or [0]) + 1)
                if plywood.table_ready():
                    mat.uses_plywood = mostly([m.uses_plywood for m in others])
                db.session.add(mat)
                pairs = [(label, w) for w in (WORK_TYPES if works else [''])]
            else:
                pairs = [tuple(key.split('|', 1))]
            for wood, work in pairs:
                row = ItemRate.query.filter_by(wood_type=wood, work_type=work).first()
                if row is None:
                    row = ItemRate(wood_type=wood, work_type=work)
                    db.session.add(row)
                row.rate_per_sqft = units.rate_to_sqft(new)
        elif kind == 'item':
            if key == '+':
                db.session.add(BoqItem(name=label, unit=unit, rate=new))
            else:
                db.session.get(BoqItem, int(key)).rate = new
        elif key == '+':
            db.session.add(PriceListItem(name=label, unit=unit, price=new))
        else:
            db.session.get(PriceListItem, int(key)).price = new


# ── Settings ─────────────────────────────────────────────────────────────────

def _plain(raw):
    """A terms text as plain lines (from the rich text editor's HTML too)."""
    from html import unescape
    from . import richtext
    raw = raw or ''
    if richtext.is_html(raw):
        raw = unescape(re.sub(r'<[^>]+>', '', re.sub(r'(?i)<br\s*/?>|</(p|li|div|h\d|tr)>', '\n', raw)))
    return '\n'.join(' '.join(l.split()) for l in raw.replace('\xa0', ' ').splitlines() if l.strip())


def _get(key):
    from . import branding, layout, quote_numbers, units
    from .models import AppSetting
    from .pdf_utils import terms_text
    if key == 'terms_conditions':
        return _plain(terms_text())
    if key in ('material_specs', 'payment_terms', 'delivery_terms', 'important_notes'):
        return _plain(AppSetting.get(key, ''))
    if key == 'quote_valid_days':
        return str(layout.valid_days() or '')
    if key == 'quote_number_format':
        return quote_numbers.fmt()
    if key in ('size_unit', 'area_unit'):
        return getattr(units, key)()
    field = {'company_phone': 'phone', 'company_email': 'email', 'company_address': 'address', 'company_tagline': 'tagline'}[key]
    return (AppSetting.get(branding.FIELDS[field][0], '') or '').strip()


def _clean_setting(key, value):
    """The value as it will be saved. Raises Problem."""
    from . import layout, quote_numbers, units
    from .marketing import normalise_phone
    value = str(value if value is not None else '').strip()
    if key in TEXTS:
        return _plain(value.lstrip('<'))[:TEXT_MAX]
    if key == 'quote_valid_days':
        if value and not (value.isdigit() and 0 < int(value) <= layout.VALID_MAX):
            raise Problem(f'Days a quotation is valid: 1 to {layout.VALID_MAX}, or empty.')
        return value and str(int(value))
    if key == 'quote_number_format':
        error = quote_numbers.check(value)
        if error or not value:
            raise Problem(error or 'The format is missing.')
        return value
    if key in ('size_unit', 'area_unit'):
        allowed = units.SIZE_UNITS if key == 'size_unit' else units.AREA_UNITS
        if value not in allowed:
            raise Problem(f'{SETTINGS[key]}: one of ' + ', '.join(f'{k} ({v})' for k, v in allowed.items()))
        return value
    if key == 'company_phone' and not normalise_phone(value):
        raise Problem('That phone number doesn\'t look right.')
    if key == 'company_email' and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', value):
        raise Problem('That email doesn\'t look right.')
    if key == 'company_address' and not value:
        raise Problem('The address can\'t be empty.')
    return value[:500]


TEXTS = ('payment_terms', 'delivery_terms', 'important_notes', 'terms_conditions', 'material_specs')
SETTINGS = {
    'payment_terms': 'Payment Terms', 'delivery_terms': 'Delivery Terms', 'important_notes': 'Important Notes',
    'terms_conditions': 'Terms & Conditions', 'material_specs': 'Material Specifications',
    'quote_valid_days': 'Days a quotation is valid', 'quote_number_format': 'Quotation number format',
    'size_unit': 'Unit for sizes', 'area_unit': 'Unit for areas and rates', 'company_phone': 'Company phone',
    'company_email': 'Company email', 'company_address': 'Company address', 'company_tagline': 'Company tagline'}
READ_SETTINGS_TOOL = {
    'name': 'read_settings',
    'description': 'The settings you can prepare a change to, as they are now (admins only).',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': [], 'properties': {}}}
SETTINGS_TOOL = {
    'name': 'change_settings',
    'description': 'Prepare changes to settings (admins only): shows a card with the old and new value and an Apply '
                   'button. Nothing changes until they tap it. Use read_settings first. For terms and notes give the '
                   'WHOLE new text, one point per line without numbers, keeping every point they didn\'t ask to change.',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': ['changes'], 'properties': {
        'changes': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                    'required': ['setting', 'value'], 'properties': {
                        'setting': {'type': 'string', 'enum': list(SETTINGS)}, 'value': {'type': 'string'}}}}}}}


def read_settings(user, args):
    from . import quote_numbers
    if not user.is_admin:
        return 'Only an admin can see or change settings.'
    out = [f'{key} ({label}): {_get(key) or "(empty)"}' for key, label in SETTINGS.items()]
    out.append(f'(The quotation number format has the count once, {{N}} to {{NNNN}}, and may have {{YYYY}} {{YY}} {{MM}} '
               f'{{DD}} {{FY}} {{FY2}}; its count starts from {quote_numbers.start()}.)')
    return '\n'.join(out)[:14000]


def _said(key, value):
    from . import units
    names = {'size_unit': units.SIZE_UNITS, 'area_unit': units.AREA_UNITS}.get(key, {})
    return names.get(value, value) or '(empty)'


def prepare_settings(user, args, made):
    from . import richtext
    from .models import AppSetting
    if not user.is_admin:
        raise Problem('Only an admin can change settings.')
    rows = {}
    for c in args.get('changes') if isinstance(args.get('changes'), list) else []:
        key = c.get('setting') if isinstance(c, dict) else None
        if key not in SETTINGS:
            raise Problem('That setting can\'t be changed here. Say where it is instead.')
        rows[key] = [key, _get(key), _clean_setting(key, c.get('value'))]
    rows = [r for r in rows.values() if r[1] != r[2]]
    if not rows:
        raise Problem('That\'s already how it is set.')
    styled = any(r[0] in TEXTS and richtext.is_html(AppSetting.get(r[0], '') or '') for r in rows)
    made['apply'] = {'title': 'Settings to change', 'token': sign(user, 'settings', rows),
                     'rows': [{'label': SETTINGS[r[0]], 'old': _said(*r[:2]), 'new': _said(r[0], r[2])} for r in rows],
                     'note': 'Used on every quotation from now.' + (' Its bold and other formatting becomes a plain '
                                                                   'numbered list.' if styled else '')}
    said = 'A card with the old and new values and an Apply button is now below your answer. Not changed until they tap it.'
    if any(r[0] in ('size_unit', 'area_unit') for r in rows):
        said += (' Everything is then shown in the new unit, saved quotations and rates too, converted: the real sizes and '
                 'amounts stay the same.')
    return said


def _apply_settings(rows):
    from . import branding, layout, quote_numbers, units
    from .models import AppSetting
    for key, old, new in rows:
        if key not in SETTINGS or _get(key) != old:
            raise Problem(f'{SETTINGS.get(key, "That setting")} has changed since you asked, so nothing was changed. Ask the assistant again.')
    for key, old, new in rows:
        if key == 'quote_valid_days':
            layout.set_valid_days(new)
        elif key == 'quote_number_format':
            quote_numbers.set_format(new, str(quote_numbers.start()))
        elif key.startswith('company_'):
            AppSetting.set(branding.FIELDS[key.split('_', 1)[1]][0], new)
        else:
            AppSetting.set(key, new)
    units.clear_cache()


# ── A payment received ───────────────────────────────────────────────────────

PAYMENT_TOOL = {
    'name': 'record_payment',
    'description': 'Prepare recording a payment the customer has made on a saved quotation: shows a card with the amount '
                   'and the balance before and after, and a Record payment button. Admins only.',
    'input_schema': {'type': 'object', 'additionalProperties': False, 'required': ['id', 'amount'], 'properties': {
        'id': {'type': 'integer', 'description': 'The quotation: from find_quotations, or the one on their screen'},
        'amount': {'type': 'number', 'description': 'Rupees received, as they said it (50k is 50000, 1.5 lakh is 150000)'},
        'note': {'type': 'string', 'description': 'What they said about it, short: "Advance payment", "UPI", a date other '
                                                  'than today. Empty if nothing.'}}}}


def _payable(pid, lock=False):
    from .models import Project
    try:
        project = db.session.get(Project, int(pid), with_for_update=lock or None)
    except (TypeError, ValueError):
        project = None
    if project is None:
        raise Problem('No such quotation.')
    if project.status == 'draft':
        raise Problem('That quotation is a draft: it has to be finished and saved first.')
    return project


def prepare_payment(user, args, made):
    from . import billing
    if not user.is_admin:
        raise Problem('Only an admin can record payments.')
    if 'apply' in made:
        raise Problem('There is already a card in this answer: tell them to ask for this one next.')
    project, amount = _payable(args.get('id')), _num(args.get('amount'), 0.01)
    if amount is None or round(amount, 2) <= 0:
        raise Problem('Ask how much was received.')
    amount, note = round(amount, 2), _text(args.get('note'), 200)
    money, had = ai_tools._money, project.payments.all()
    paid = round(sum(p.amount or 0 for p in had), 2)
    due = billing.amount_due_total(project)
    before, after = round(max(due - paid, 0), 2), round(due - paid - amount, 2)
    rows = [{'label': 'Paid so far', 'old': money(paid), 'new': money(round(paid + amount, 2))},
            {'label': 'Balance', 'old': money(before), 'new': money(max(after, 0))}]
    if note:
        rows.append({'label': 'Note', 'old': '', 'new': note})
    over = f'This is {money(-after)} more than the balance: check the amount. ' if after < 0 else ''
    made['apply'] = {'title': f'{money(amount)} received from {project.customer_name}', 'button': 'Record payment', 'rows': rows,
                     'note': over + 'Recorded with today\'s date.',
                     'token': sign(user, 'payment', {'id': project.id, 'amount': amount, 'note': note,
                                                     'had': sorted(p.id for p in had)})}
    return (f'A card with a Record payment button is now below your answer: {money(amount)} from {project.customer_name}, '
            f'balance {money(before)} → {money(max(after, 0))}. {over}Not recorded until they tap it. It gets today\'s date.')


def _apply_payment(user, data):
    """Refused if any payment was added or removed since the card was shown, so a card can't be recorded twice."""
    from .models import Payment
    project = _payable(data['id'], lock=True)                                 # (locked: two taps at once can't both pass)
    if sorted(p.id for p in project.payments) != data['had']:
        raise Problem('The payments on this quotation have changed since you asked, so this wasn\'t recorded. Check the '
                      'quotation, then ask the assistant again if it\'s missing.')
    db.session.add(Payment(project_id=project.id, amount=data['amount'], note=data['note'] or None, recorded_by=user.id))
    return f'Done: {ai_tools._money(data["amount"])} recorded for {project.customer_name}.'


def _kind(token):
    """What a card's token was signed for; opened() then checks it is this person's."""
    from itsdangerous import BadData
    try:
        return _signer().loads(token or '', max_age=MAX_AGE).get('k')
    except BadData:
        return None


def apply(user, token):
    """Apply a card (admins). Returns what to say. Raises Problem, with nothing changed."""
    if not user.is_admin:
        raise Problem('Only an admin can change this.')
    kind = _kind(token)
    kind = kind if kind in ('rates', 'settings', 'payment') else 'rates'
    data = opened(user, kind, token)
    try:
        if kind == 'payment':
            said = _apply_payment(user, data)
        elif kind == 'rates':
            _apply_rates(data)
            said = f'Done: {len(data)} rate{"" if len(data) == 1 else "s"} changed.'
        else:
            _apply_settings(data)
            said = 'Done: settings saved.'
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return said
