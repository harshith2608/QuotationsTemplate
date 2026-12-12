"""Height × Width on lines, Depth (app/depth.py, shown only, never in the area; per business from the console) and the
alternate mobile number (app/alt_mobile.py)."""
import io, json, re
from pypdf import PdfReader
from app import create_app, db, billing, depth, layout, cutlist
from app.models import AppSetting, Item, Project, Room

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})


def pdf_text(url):
    r = c.get(url)
    return re.sub(r'\s+', ' ', ' '.join(p.extract_text() for p in PdfReader(io.BytesIO(r.data)).pages))


with app.app_context():
    combo = __import__('app.materials', fromlist=['combos']).combos()[0]
    ok('Depth is off by default (the database has the column)', depth.ready() and not depth.enabled())

form = c.get('/projects/new?blank=1').text
ok('the form: Height (not Length), the alternate mobile box, no Depth box while off',
   'class="h-c1">Height' in c.get('/static/js/project_form.js').text and 'name="alt_mobile"' in form
   and 'depthOn:     false' in form)
with app.app_context():
    depth.set_enabled(True); db.session.commit()
form = c.get('/projects/new?blank=1').text
ok('switched on: the form gets the Depth box', 'depthOn:     true' in form)

ROOMS = [{'name': 'Bedroom', 'items': [
    {'name': 'Wardrobe', 'length': 7, 'width': 6, 'count': 1, 'depth': 2, 'wood_type': combo[0], 'work_type': combo[1]},
    {'name': 'Loft', 'length': 2, 'width': 6, 'depth': 'abc', 'wood_type': combo[0], 'work_type': combo[1]}]}]
c.post('/projects/new', data={'customer_name': 'Depth Home', 'mobile': '9000000911', 'alt_mobile': '90000 00912',
                              'discount_type': 'none', 'discount_value': '0', 'rooms_data': json.dumps(ROOMS)})
with app.app_context():
    p = Project.query.order_by(Project.id.desc()).first()
    pid = p.id
    its = {i.name: i for i in Item.query.join(Item.room).filter(Room.project_id == pid).all()}
    ok('saved: the depth on its line; a wrong one is not kept', its['Wardrobe'].depth == 2 and its['Loft'].depth is None)
    ok('the area is Height × Width only (7 × 6 = 42)', round(its['Wardrobe'].area, 2) == 42)
    raw = db.session.get(AppSetting, f'quote_altmobile_{pid}').value
    ok('alternate mobile stored encrypted', raw and '00912' not in raw)
    snap = billing.quotation_snapshot(p)
    w = next(i for r in snap['rooms'] for i in r['items'] if i['name'] == 'Wardrobe')
    l = next(i for r in snap['rooms'] for i in r['items'] if i['name'] == 'Loft')
    ok('the revision keeps the depth (only when set) and the alternate mobile', w.get('depth') == 2 and 'depth' not in l
       and snap['customer'].get('alt_mobile') == '90000 00912')
    rows = layout.room_rows(snap)
    ok('room layout: "Depth" under the item', any('Depth' in (it.get('description') or '') for r in rows for it in r['items']))
    secs = layout.boq_rows(snap)
    ok('BOQ layout: depth beside the size', any('Depth' in ln['description'] for s in secs for ln in s['lines']))

e = c.get(f'/projects/{pid}/edit').text
ok('edit: the depth and the alternate mobile come back', '"depth": 2' in e and 'value="90000 00912"' in e)
v = c.get(f'/projects/{pid}').text
ok('quotation page: Height, Depth and the alternate mobile', '>Height<' in v and 'Depth: ' in v and '90000 00912' in v
   and '>Length<' not in v)
for url in (f'/projects/{pid}/pdf', f'/projects/{pid}/pdf/customer'):
    t = pdf_text(url)
    ok(f'{url}: the alternate mobile; Depth printed', '90000 00912' in t and 'Depth' in t)

# switched off: the box goes, the depth already typed stays and prints
with app.app_context():
    depth.set_enabled(False); db.session.commit()
ok('off: no Depth box on new quotations', 'depthOn:     false' in c.get('/projects/new?blank=1').text)
ok('off: a depth already typed still prints and comes back on edit', 'Depth: ' in c.get(f'/projects/{pid}').text
   and '"depth": 2' in c.get(f'/projects/{pid}/edit').text)

# clearing the alternate mobile removes it
c.post(f'/projects/{pid}/edit', data={'customer_name': 'Depth Home', 'mobile': '9000000911', 'alt_mobile': '',
                                      'discount_type': 'none', 'discount_value': '0', 'rooms_data': json.dumps(ROOMS)})
with app.app_context():
    from app import alt_mobile
    ok('cleared: no alternate mobile', alt_mobile.get(pid) == '')
    revs = billing.revisions(db.session.get(Project, pid))
    snaps = sorted(((r.number, json.loads(r.snapshot)) for r in revs), key=lambda x: x[0])
    ok('the change shows in the revision notes', len(snaps) >= 2
       and 'Alternate mobile changed' in billing.diff_snapshots(snaps[-2][1], snaps[-1][1]))

# Workshop: the cabinet is the line's Width × Height; older designs (no hw) keep their meaning
with app.app_context():
    d_new = cutlist.clean_design({'type': 'Wardrobe', 'hw': True, 'layout': {'sections': [{'doors': 2}]}})
    d_old = cutlist.clean_design({'type': 'Wardrobe', 'layout': {'sections': [{'doors': 2}]}})
    ok('older designs are turned into the new form (swap flipped, hw set)', d_new['swap'] is False and d_new['hw']
       and d_old['swap'] is True and d_old['hw'])
    it = Item(name='Wardrobe', length=7, width=6, area=42, wood_type='', work_type='')
    it.design = json.dumps(d_new)
    cab = cutlist.Cabinet.from_item(it)
    ok('new design: width = Width (6 ft), height = Height (7 ft)', (round(cab.width, 1), round(cab.height, 1)) == (1828.8, 2133.6))
    it.design = json.dumps({'type': 'Wardrobe', 'layout': {'sections': [{'doors': 2}]}})
    cab = cutlist.Cabinet.from_item(it)
    ok('older design as stored (no hw): first size is the width, as before', (round(cab.width, 1), round(cab.height, 1)) == (2133.6, 1828.8))
