"""Workshop (app/workshop.py, app/cutlist.py): the cabinet designer and cut list, a third plan level.
Off until switched on (WORKSHOP=1 for an app of its own); full on a Workshop plan or an app with no plan end date;
a trial or another plan sees the designs and drawings, with the parts, sheets, cutting file and order locked."""
import json, os
from datetime import timedelta
from app import create_app, db, billing, cutlist, workshop
from app import plan as P
from app.models import Item, Project, Room

os.environ.pop('WORKSHOP', None)
os.environ.pop('MATERIAL_LIST', None)
ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})
staff = app.test_client(); staff.post('/login', data={'username': 'demo-staff', 'password': 'demo1234'})

# ── The engine: the One Furniture method ──
S = cutlist.merge({})
d = cutlist.clean_design({'type': 'Wardrobe', 'depth': 600, 'layout': {'sections': [
    {'doors': 2, 'shelves': 4, 'drawers': 2, 'drawer_heights': '200, auto', 'rod': True}]}})
row = cutlist.cabinet_parts(cutlist.Cabinet('Wardrobe', 'Master', 1200, 2100, d, 1), S)
parts = {p['part']: p for p in row['parts']}
ok('sides full height × depth, 2 per cabinet', (parts['Side']['length'], parts['Side']['width'], parts['Side']['qty']) == (2100, 600, 2))
ok('top and bottom between the sides (1200 − 2 × 18)', parts['Top']['length'] == 1164 and parts['Bottom']['length'] == 1164)
ok('shelves set back 20 mm, 4 of them', (parts['Shelf']['length'], parts['Shelf']['width'], parts['Shelf']['qty']) == (1164, 580, 4))
ok('overlay shutters: height − 3 gap, half the width − 3 gap', (parts['Shutter']['length'], parts['Shutter']['width'], parts['Shutter']['qty']) == (2097, 597, 2))
ok('drawers behind doors: one typed 200, one at the usual 160', {p['length'] for n, p in parts.items() if 'front' in n.lower() and 'drawer' in n.lower() and '/' not in n} == {200, 160})
ok('hardware: 2 doors of 2097 mm → 4 hinges each; handles, channels, rod',
   (row['hinges'], row['handles'], row['channels'], row['rods']) == (8, 4, 2, 1))
ok('each part says how it was sized', all(p['how'] for p in row['parts']))
base = cutlist.cabinet_parts(cutlist.Cabinet('Base', 'Kitchen', 900, 850, cutlist.clean_design(
    {'type': 'Kitchen Base', 'depth': 560, 'layout': {'sections': [{'doors': 2, 'drawers': 1}]}}), 2), S)
bp = {p['part']: p for p in base['parts']}
ok('kitchen base: 2 top rails, drawer front on the face, legs; No\'s doubles the parts',
   'Top rail' in bp and 'Top' not in bp and bp['Drawer front']['length'] == 147 and base['legs'] == 8 and bp['Side']['qty'] == 4)
two = cutlist.cabinet_parts(cutlist.Cabinet('TV', 'Living', 1800, 600, cutlist.clean_design(
    {'type': 'TV / Open Unit', 'depth': 400, 'layout': {'sections': [{'doors': 1, 'shelves': 1}, {'shelves': 2, 'w': 1000}]}}), 1), S)
tp = {p['part']: p for p in two['parts']}
ok('sections: a divider, typed width kept, shelves named by section when sizes differ',
   tp['Divider']['qty'] == 1 and any(n.startswith('Shelf – section') for n in tp))
ok('a bad design is dropped; numbers are capped', cutlist.clean_design('nonsense') is None
   and cutlist.clean_design({'layout': {'sections': [{'doors': 99, 'shelves': 999}]}})['layout']['sections'][0] == {
       'w': None, 'doors': 4, 'shelves': 20, 'drawers': 0, 'rod': False, 'drawer_heights': ''})
bd = cutlist.breakdown([cutlist.Cabinet('Wardrobe', 'Master', 1200, 2100, d, 1)], S)
ok('what to buy: sheets per board, laminate, edge band, hardware with a cost',
   bd['sheet_count'] > 0 and bd['laminate'] and bd['hardware'][0]['name'].startswith('Edge band') and bd['material'] > 0)
csv = cutlist.optimizer_csv(bd['parts'])
ok('file for cutting software', csv.startswith('Length,Width,Qty,Material,Grain,Edge,Label') and 'Master – Wardrobe – Side' in csv)
ok('supplier order has no prices', 'sheet' in cutlist.order_text('X', bd) and '₹' not in cutlist.order_text('X', bd))

# ── Off: nothing shows ──
with app.app_context():
    ok('database ready (items.design)', workshop.ready())
    ok('off by default', not workshop.available())
ok('off: no Cut list page, no settings', c.get('/projects/1/cut-list').status_code == 404 and c.get('/admin/workshop').status_code == 404)
ok('off: the form has no designer', 'workshop:    null' in c.get('/projects/new?blank=1').text)

# ── On (an app of its own, no plan end date: full) ──
os.environ['WORKSHOP'] = '1'
f = c.get('/projects/new?blank=1').text
ok('on: the form has the designer (kinds, depths, rules) and its script', '"Wardrobe"' in f and 'js/cabdesign.js' in f
   and 'id="designModal"' in f)
ok('on: Admin → Workshop in the menu', '/admin/workshop' in c.get('/projects').text)
with app.app_context():
    combo = __import__('app.materials', fromlist=['combos']).combos()[0]
design = {'type': 'Wardrobe', 'depth': 600, 'layout': {'finish': 'Walnut', 'sections': [
    {'doors': 2, 'shelves': 4, 'rod': True}, {'doors': 1, 'shelves': 5}]}}
c.post('/projects/new', data={'customer_name': 'Workshop Home', 'mobile': '9000000901', 'discount_type': 'none',
                              'discount_value': '0', 'rooms_data': json.dumps([{'name': 'Master Bedroom', 'items': [
    {'name': 'Wardrobe', 'length': 7, 'width': 8, 'count': 2, 'wood_type': combo[0], 'work_type': combo[1], 'design': design},
    {'name': 'Sofa Wall', 'length': 10, 'width': 8, 'wood_type': combo[0], 'work_type': combo[1],
     'design': {'layout': {'sections': []}}}]}])})
with app.app_context():
    p = Project.query.order_by(Project.id.desc()).first()
    pid = p.id
    its = {i.name: i for i in Item.query.join(Item.room).filter(Room.project_id == pid).all()}
    saved = cutlist.design_of(its['Wardrobe'])
    ok('saved: the design on its line; an empty one is not kept', saved and saved['layout']['finish'] == 'Walnut'
       and len(saved['layout']['sections']) == 2 and its['Sofa Wall'].design is None)
    snap = billing.quotation_snapshot(p)
    ok('…kept in the revision', any(i.get('design') for r in snap['rooms'] for i in r['items']))
    cab = cutlist.Cabinet.from_item(its['Wardrobe'], 'Master Bedroom')
    ok('the cabinet is Length × Width (7 × 8 ft in mm), No\'s = 2', (round(cab.width, 1), round(cab.height, 1), cab.qty) == (2133.6, 2438.4, 2))
e = c.get(f'/projects/{pid}/edit').text
ok('edit: the design comes back to the form', '"design": {' in e and 'Walnut' in e)
v = c.get(f'/projects/{pid}').text
ok('the quotation page has a Cut list button', f'/projects/{pid}/cut-list' in v)
t = c.get(f'/projects/{pid}/cut-list').text
ok('cut list (full): parts with sizes, what to buy with cost, file and order', 'Side' in t and '2438.4 × 600' in t
   and 'Cost with labour' in t and f'/projects/{pid}/cut-list.csv' in t and 'Send order' in t and 'On the Workshop plan.' not in t)
r = c.get(f'/projects/{pid}/cut-list.csv')
ok('cutting file downloads', r.status_code == 200 and r.mimetype == 'text/csv' and b'Wardrobe' in r.data)
ok('order opens WhatsApp', c.get(f'/projects/{pid}/cut-list/order').headers.get('Location', '').startswith('https://wa.me/?text='))
# ── The material list and profit use the cut list ──
os.environ['MATERIAL_LIST'] = '1'
from app import material_list as ML
with app.app_context():
    ML.seed()
    p = db.session.get(Project, pid)
    lines = ML.build(p, p.rooms_with_items())
    bd = cutlist.project_breakdown(p)
    by = {l['name']: l for l in lines}
    cut = [l for l in lines if l['source'].startswith('Cut list:')]
    board = bd['boards'][0]
    ok('material list: the designed wardrobe brings its cut list (sheets per board, hinges in Hardware)',
       by.get(board['name'], {}).get('quantity') == board['sheets'] and by.get('Hinges (soft-close)', {}).get('category') == 'Hardware'
       and by['Hinges (soft-close)']['quantity'] == next(h['qty'] for h in bd['hardware'] if h['name'].startswith('Hinge')))
    ok('…and the per-sqft rules skip it (they still cover the other lines)',
       all('Wardrobe' not in l['source'] for l in lines if l not in cut) and any('Sofa Wall' in l['source'] for l in lines))
    sig_before = ML.signature(p)
    pr = billing.profit(p)
    total = sum(c['cost']['total'] for c in bd['cabinets'])
    ok('profit: the designed line costs its cut list (material + other costs + labour)', pr and pr['cut_list'] == 1
       and pr['cost'] >= round(total, 2) - 1 and 'Wardrobe' not in ' '.join(pr['missing']))
    ok('…per unit shares add up to the job', abs(total - bd['full_cost']) < 1 and bd['labour'] > 0)
    its['Wardrobe'] = Item.query.join(Item.room).filter(Room.project_id == pid, Item.name == 'Wardrobe').first()
    its['Wardrobe'].cost_price = 900.0; db.session.commit()
    pr2 = billing.profit(db.session.get(Project, pid))
    ok('a cost typed on the line wins over the cut list', pr2['cut_list'] == 0 and pr2['own'] == 1)
    its['Wardrobe'].cost_price = None; db.session.commit()
ok('the material list page says designed items come from their cut list', 'exact sheets and hardware' in c.get(f'/projects/{pid}/materials').text)
v2 = c.get(f'/projects/{pid}').text
ok('the quotation\'s profit says the designed item uses its cut list', 'use its cut list' in v2 or 'uses its cut list' in v2)
st = staff.get(f'/projects/{pid}/cut-list')
ok('staff: no costs on the cut list (or no access to the quotation)', st.status_code == 403 or 'Material cost' not in st.text)
chk = c.post('/workshop/check', json={'width': 900, 'height': 600, 'design': {'type': 'Kitchen Base', 'depth': 560,
             'layout': {'sections': [{'doors': 2, 'drawers': 2, 'drawer_heights': '400, 400'}]}}}).get_json()
ok('designer check: counts and a note when drawers don\'t fit', 'parts to cut' in chk['summary'] and chk['notes'])

# ── Workshop settings ──
s = c.get('/admin/workshop').text
ok('settings page: boards, kinds, rules', '18mm Carcass Ply' in s and 'Kitchen Base' in s and 'Shutter gap' in s)
ok('staff can\'t open settings', staff.get('/admin/workshop').status_code in (302, 403))
form = {'b_name': ['18mm BWP', ''], 'b_thk': ['18', ''], 'b_len': ['2440', '2440'], 'b_wid': ['1220', '1220'],
        'b_price': ['3100', ''], 'role_carcass': '18mm BWP', 'role_shutter': '18mm BWP', 'role_drawer_box': '18mm BWP',
        'role_back': '18mm BWP', 't_name': ['Wardrobe'], 't_top': ['Full'], 't_drawers': ['Internal'], 't_legs': ['0'],
        't_brackets': ['0'], 't_depth': ['580'], 'c_shutter_gap': '2', 'h_upto': ['1000', ''], 'h_n': ['2', '']}
c.post('/admin/workshop', data=form)
with app.app_context():
    s2 = cutlist.load_settings()
    ok('settings saved: boards, roles, depth, rules', [b['name'] for b in s2['boards']] == ['18mm BWP']
       and s2['roles']['back'] == '18mm BWP' and s2['depths'] == {'Wardrobe': 580} and s2['rules']['shutter_gap'] == 2
       and s2['rules']['hinge_rules'] == [[1000.0, 2]])
    bd2 = cutlist.project_breakdown(db.session.get(Project, pid))
    ok('…and the cut list uses them', [b['name'] for b in bd2['boards']] == ['18mm BWP'] and bd2['boards'][0]['price'] == 3100)
ok('settings: no boards → refused', 'Add at least one board' in c.post('/admin/workshop', data=dict(form, b_name=['', ''])).text)

# ── Preview: a trial, or a plan that isn't Workshop ──
with app.app_context():
    P.save_plan('trial', P.today() - timedelta(days=1), P.today() + timedelta(days=6)); db.session.commit()
t = c.get(f'/projects/{pid}/cut-list').text
ok('trial: drawings shown, parts and buying list locked (no real sizes in the page)', 'On the Workshop plan.' in t and 'Workshop plan' in t
   and 'Full height' not in t and 'Material cost' not in t and 'cut-list.csv' not in t and '18mm BWP' not in t)
ok('trial: designing still works (the form has the designer)', 'id="designModal"' in c.get(f'/projects/{pid}/edit').text)
ok('trial: no cutting file, no order', c.get(f'/projects/{pid}/cut-list.csv').status_code == 403
   and c.get(f'/projects/{pid}/cut-list/order').status_code == 403)
with app.app_context():
    p = db.session.get(Project, pid)
    ok('trial: the material list uses the rules, profit doesn\'t use the cut list',
       not any(l['source'].startswith('Cut list:') for l in ML.build(p, p.rooms_with_items()))
       and not (billing.profit(p) or {}).get('cut_list'))
with app.app_context():
    P.save_plan('1y_ai', P.today() - timedelta(days=1), P.today() + timedelta(days=300)); db.session.commit()
ok('AI plan: locked too', 'On the Workshop plan.' in c.get(f'/projects/{pid}/cut-list').text)
with app.app_context():
    P.save_plan('1y_ws', P.today() - timedelta(days=1), P.today() + timedelta(days=300)); db.session.commit()
ok('Workshop plan: everything', 'On the Workshop plan.' not in c.get(f'/projects/{pid}/cut-list').text
   and c.get(f'/projects/{pid}/cut-list.csv').status_code == 200)
with app.app_context():
    P.save_plan(None, None, None); db.session.commit()
os.environ.pop('WORKSHOP', None)
os.environ.pop('MATERIAL_LIST', None)
js = open(os.path.join(os.path.dirname(__file__), '..', '..', 'static', 'js', 'project_form.js')).read()
ok('designer opened again starts on a fresh element (the last one\'s listeners would redraw its old state)',
   'old.replaceWith(root)' in js and 'cloneNode(false)' in js)
