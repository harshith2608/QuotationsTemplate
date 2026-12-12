"""Extra charges (app/extra_charges.py): Delivery charges… for the whole quotation, in no room, added after the
discount (never discounted); on the quotation page, PDFs, customer's link, WhatsApp, revisions, invoices, Duplicate and
templates."""
import io, json, re
from datetime import date
from pypdf import PdfReader
from app import create_app, db, billing, extra_charges
from app.models import AppSetting, Project

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})


def pdf_text(url):
    r = c.get(url)
    return re.sub(r'\s+', ' ', ' '.join(p.extract_text() for p in PdfReader(io.BytesIO(r.data)).pages))


ROOMS = json.dumps([{'name': 'Living', 'items': [
    {'name': 'TV Unit', 'type': 'fixed', 'quantity': 1, 'unit_price': 10000}]}])
CHARGES = json.dumps([{'name': 'Delivery charges', 'amount': 2000}, {'name': 'Miscellaneous', 'amount': '500'},
                      {'name': '', 'amount': 99}, {'name': 'Nothing', 'amount': 0}])

form = c.get('/projects/new?blank=1').text
ok('the form has Extra charges with suggestions', 'id="extra-charges"' in form and 'Delivery charges' in form
   and 'name="extra_charges"' in form)
c.post('/projects/new', data={'customer_name': 'Charges Test', 'mobile': '9000000901', 'discount_type': 'percentage',
                              'discount_value': '10', 'rooms_data': ROOMS, 'extra_charges': CHARGES})
with app.app_context():
    p = Project.query.order_by(Project.id.desc()).first()
    pid = p.id
    ok('saved: named charges with an amount only', p.extra_charges == [{'name': 'Delivery charges', 'amount': 2000.0},
                                                                         {'name': 'Miscellaneous', 'amount': 500.0}])
    ok('the discount is on the rooms only (10% of 10,000), the charges added after it',
       p.discount_amount == 1000 and p.final_total == 11500)
    raw = db.session.get(AppSetting, f'quote_charges_{pid}').value
    ok('stored encrypted', 'Delivery' not in raw)

v = c.get(f'/projects/{pid}').text
ok('quotation page: each charge and the total', 'Delivery charges' in v and 'Miscellaneous' in v and '11,500' in v)
for url in (f'/projects/{pid}/pdf', f'/projects/{pid}/pdf/customer'):
    t = pdf_text(url)
    ok(f'{url}: the charges and the total', 'Delivery charges' in t and '2,000' in t and '11,500' in t)
from urllib.parse import unquote
wa = c.get(f'/projects/{pid}/whatsapp')
ok('WhatsApp text lists the charges', 'Delivery charges' in unquote(wa.headers.get('Location', '') + wa.get_data(as_text=True)))

c.post(f'/projects/{pid}/share')
with app.app_context():
    from app import share
    tok = share._active_share(db.session.get(Project, pid)).token
q = app.test_client().get(f'/q/{tok}').text
ok("customer's link: the charges and the total", 'Delivery charges' in q and '11,500' in q)

with app.app_context():
    p = db.session.get(Project, pid)
    snap = billing.quotation_snapshot(p)
    ok('the revision keeps them', snap.get('charges_total') == 2500 and snap['total'] == 11500)
    inv = billing.build_invoice(p, date.today(), 0, billing.PRICES_EXCLUSIVE, with_gst=False)
    ok('invoice: a line each, the discount on the rooms only', [l['description'] for l in inv['lines']][-2:]
       == ['Delivery charges', 'Miscellaneous'] and inv['discount'] == 1000 and inv['total'] == 11500)

# Duplicate and templates keep them
dup = c.get(f'/projects/new?from={pid}').text
ok('Duplicate starts with the charges', 'Delivery charges' in dup.split('id="extra_charges_field"')[1][:400])
c.post(f'/projects/{pid}/template', data={'name': 'Charges set'})
with app.app_context():
    from app import quote_templates as QT
    tpl = QT.get(next(t['id'] for t in QT.all_templates() if t['name'] == 'Charges set'))
    ok('Save as template keeps them', len(tpl.get('extra_charges') or []) == 2)

# Editing: change and remove
c.post(f'/projects/{pid}/edit', data={'customer_name': 'Charges Test', 'mobile': '9000000901', 'discount_type': 'percentage',
                                      'discount_value': '10', 'rooms_data': ROOMS,
                                      'extra_charges': json.dumps([{'name': 'Delivery charges', 'amount': 3000}])})
with app.app_context():
    p = db.session.get(Project, pid)
    ok('edited: the new charge and total', p.charges_total == 3000 and p.final_total == 12000)
    hist = billing.revision_history(p)
    ok('the revision notes the change', any('Extra charges' in ch for _, _, chs in hist for ch in chs))
c.post(f'/projects/{pid}/edit', data={'customer_name': 'Charges Test', 'mobile': '9000000901', 'discount_type': 'none',
                                      'discount_value': '0', 'rooms_data': ROOMS, 'extra_charges': '[]'})
with app.app_context():
    p = db.session.get(Project, pid)
    ok('all removed: the rooms alone', p.extra_charges == [] and p.final_total == 10000)
    ok('junk in the field is ignored', extra_charges.clean('not json') == [] and extra_charges.clean([1, None]) == [])
