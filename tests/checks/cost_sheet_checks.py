"""Your cost from materials (app/cost_sheet.py): off until switched on per business; Admin → Cost materials (admins);
a quotation's Your cost page (every item, plus the whole quotation); costs from quantity, length × width or length,
with wastage; the profit uses them per item and adds the whole-quotation ones; items renamed away leave their lines
uncounted; staff never see it."""
import json
from app import create_app, db, billing, cost_sheet
from app.models import AppSetting, Project, User

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})

ROOMS = [{'name': 'Bedroom', 'items': [
    {'name': 'Wardrobe', 'type': 'fixed', 'quantity': 1, 'unit_price': 60000},
    {'name': 'Wardrobe', 'type': 'fixed', 'quantity': 1, 'unit_price': 40000},
    {'name': 'Study Table', 'type': 'fixed', 'quantity': 1, 'unit_price': 15000}]}]
c.post('/projects/new', data={'customer_name': 'Cost Sheet', 'mobile': '9000000911', 'discount_type': 'none',
                              'discount_value': '0', 'rooms_data': json.dumps(ROOMS)})
with app.app_context():
    pid = Project.query.order_by(Project.id.desc()).first().id

ok('off by default: no page, no button', c.get('/admin/cost-materials').status_code == 404
   and c.get(f'/projects/{pid}/your-cost').status_code == 404 and 'Your cost</a>' not in c.get(f'/projects/{pid}').text.replace('\n', ''))
with app.app_context():
    cost_sheet.set_enabled(True); db.session.commit()
ok('on: Admin → Cost materials in the menu', 'Cost materials' in c.get('/admin/costs').text)

mats = [{'name': '18mm BWP ply', 'group': 'Board', 'unit': 'sheet', 'rate': 2800, 'wastage': 10},
        {'name': 'Laminate 1mm', 'group': 'Laminate', 'unit': 'sqft', 'rate': 40},
        {'name': 'Edge band', 'unit': 'rft', 'rate': 5},
        {'name': 'Carpenter', 'group': 'Labour', 'unit': 'day', 'rate': 1200},
        {'name': '', 'unit': 'nos', 'rate': 5}, {'name': 'Bad unit', 'unit': 'parsec', 'rate': 1},
        {'name': '18MM BWP PLY', 'unit': 'sheet', 'rate': 1}]
c.post('/admin/cost-materials', data={'materials': json.dumps(mats)})
with app.app_context():
    m = cost_sheet.materials()
    ok('materials saved: named, a cost, a known unit (else nos), no duplicates', [x['name'] for x in m]
       == ['18mm BWP ply', 'Laminate 1mm', 'Edge band', 'Carpenter', 'Bad unit'] and m[4]['unit'] == 'nos'
       and m[0]['wastage'] == 10)
    ply = m[0]['id']

page = c.get(f'/projects/{pid}/your-cost').text
ok('Your cost lists every item (both wardrobes) and the whole quotation',
   page.count('<strong>Wardrobe</strong>') == 2 and 'Study Table' in page and 'Whole quotation' in page
   and 'bedroom|wardrobe|2' in page)
lines = [
    {'target': 'bedroom|wardrobe|1', 'mid': ply, 'name': '18mm BWP ply', 'unit': 'sheet', 'rate': 2800, 'wastage': 10, 'qty': 5},
    {'target': 'bedroom|wardrobe|1', 'name': 'Laminate 1mm', 'unit': 'sqft', 'rate': 40, 'l': 8, 'w': 7, 'qty': 2},
    {'target': 'bedroom|wardrobe|2', 'name': 'Edge band', 'unit': 'rft', 'rate': 5, 'l': 100},
    {'target': 'whole', 'name': 'Carpenter', 'unit': 'day', 'rate': 1200, 'qty': 10},
    {'target': 'whole', 'name': 'Nothing', 'unit': 'nos', 'rate': 5, 'qty': 0},
]
r = c.post(f'/projects/{pid}/your-cost', data={'lines': json.dumps(lines)})
with app.app_context():
    saved = cost_sheet.lines(pid)
    ok('saved (a line with nothing to count dropped), encrypted', r.status_code == 302 and len(saved) == 4
       and 'Carpenter' not in db.session.get(AppSetting, f'quote_cost_{pid}').value)
    ok('cost = quantity × cost + wastage; L × W × No\'s; length', [cost_sheet.line_cost(l) for l in saved]
       == [15400.0, 4480.0, 500.0, 12000.0])
    p = db.session.get(Project, pid)
    rooms = p.rooms_with_items()
    pr = billing.profit(p, rooms)
    # wardrobe 1: 19,880; wardrobe 2: 500; whole: 12,000; the study table has no cost anywhere (missing)
    ok('profit: items with materials cost those, the whole quotation added, the rest as before',
       pr and pr['cost'] == 32380.0 and pr['sheet_items'] == 2 and pr['sheet_whole'] == 12000
       and any('Study Table' in x for x in pr['missing']) and not any('Wardrobe' in x for x in pr['missing']))
v = c.get(f'/projects/{pid}').text
ok('the quotation page: Your cost button and the profit note', 'your-cost' in v and 'use the materials in Your cost' in v)

# Renaming an item on edit: its lines are no longer counted, and shown apart
ROOMS[0]['items'][1]['name'] = 'Loft'
c.post(f'/projects/{pid}/edit', data={'customer_name': 'Cost Sheet', 'mobile': '9000000911', 'discount_type': 'none',
                                      'discount_value': '0', 'rooms_data': json.dumps(ROOMS)})
with app.app_context():
    p = db.session.get(Project, pid)
    pr = billing.profit(p, p.rooms_with_items())
    ok('an item renamed away: its materials no longer counted', pr['cost'] == 31880.0)
ok('…and shown under No longer on the quotation', 'No longer on the quotation' in c.get(f'/projects/{pid}/your-cost').text)

# Staff never see it
with app.app_context():
    emp = User.query.filter_by(role='employee').first()
    name = emp.username
s = app.test_client(); s.post('/login', data={'username': name, 'password': 'demo1234'})
ok('staff: no Cost materials, no Your cost', s.get('/admin/cost-materials').status_code == 403
   and s.get(f'/projects/{pid}/your-cost').status_code == 403)

with app.app_context():
    cost_sheet.set_enabled(False); db.session.commit()
    p = db.session.get(Project, pid)
    pr = billing.profit(p, p.rooms_with_items())
ok('switched off: hidden, and the profit back to Costs & profit', c.get(f'/projects/{pid}/your-cost').status_code == 404
   and (pr is None or pr['sheet_items'] == 0))
