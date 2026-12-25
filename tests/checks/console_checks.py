import os, re, tempfile, time
from datetime import datetime
from urllib.parse import unquote
from sqlalchemy import create_engine, text
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash, check_password_hash

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
SECRET = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
LEADS_KEY = Fernet.generate_key().decode()
leads_db = os.path.join(os.environ.get('TEST_OUTPUT_DIR') or tempfile.mkdtemp(), 'leads.db')
os.environ.update(CONSOLE_MODE='1', TENANT_BASE_DOMAIN='quote-room.test',
                  CONSOLE_PASSWORD_HASH=generate_password_hash('console-pass-123', method='pbkdf2:sha256'),
                  CONSOLE_TOTP_SECRET=SECRET, LEADS_DATABASE_URL=f'sqlite:///{leads_db}', LEADS_DATA_ENCRYPTION_KEY=LEADS_KEY)
for k in ['TENANT_MODE', 'DEMO_MODE', 'MARKETING_SITE']: os.environ.pop(k, None)

from app import create_app, db, crypto, tenancy
from app.console import totp_code, totp_match
from app.models import Lead, User

# A trial request in the (separate) marketing database, encrypted with ITS key
le = create_engine(f'sqlite:///{leads_db}')
Lead.__table__.create(le, checkfirst=True)
from app.models import AppSetting as _ASw
_ASw.__table__.create(le, checkfirst=True)   # (the website's settings: plans, prices… copied from the console)
with crypto.using_key(LEADS_KEY), le.begin() as c:
    c.execute(Lead.__table__.insert(), [dict(name='Ravi Kumar', phone='919876543210', business_type='other',
              business_other='Ravi Modular Kitchens', company_name='Kumar Woodcraft', city='Vijayawada',
              email='ravi@kumarwood.example', source='facebook', created_at=datetime.utcnow())])

app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client()
now_code = lambda offset=0: totp_code(SECRET, int(time.time() // 30) + offset)

# TOTP itself: RFC 6238 test vector (SHA-1, T=59 → 94287082 → last 6 digits)
import base64
rfc_secret = base64.b32encode(b'12345678901234567890').decode()
ok('TOTP matches the RFC 6238 test vector', totp_code(rfc_secret, 59 // 30) == '287082')
ok('TOTP accepts ±30 s, rejects older codes', totp_match(SECRET, now_code(-1)) is not None and totp_match(SECRET, now_code(-3)) is None)

ok('console serves its icon files', c.get('/static/brand/quoteroom-icon.svg').status_code == 200
   and 'quoteroom-icon.svg' in c.get('/login').text)
ok('console serves nothing else (app pages 404)', c.get('/projects').status_code == 404 and c.get('/admin/dashboard').status_code == 404
   and c.get('/free-trial').status_code == 404)
ok('signed out → dashboard redirects to sign-in', c.get('/').headers.get('Location', '').endswith('/login'))
r = c.post('/login', data={'password': 'console-pass-123', 'code': '000000'})
ok('right password + wrong code refused', 'Wrong password or code' in r.text)
r = c.post('/login', data={'password': 'wrong', 'code': now_code()})
ok('wrong password + right code refused', 'Wrong password or code' in r.text)
code = now_code()
r = c.post('/login', data={'password': 'console-pass-123', 'code': code})
ok('password + code → signed in, on Today', r.status_code == 302 and r.headers['Location'].endswith('/today'))
ok('responses are no-store / noindex / no framing', c.get('/').headers.get('Cache-Control') == 'no-store'
   and c.get('/').headers.get('X-Frame-Options') == 'DENY')
c2 = app.test_client()
r = c2.post('/login', data={'password': 'console-pass-123', 'code': code})
ok('the same code can\'t be used twice', 'already used' in r.text)

# Dashboard shows the request; create a trial from it
t = c.get('/').text
ok('live demo card says counting starts after the update (no demo_stats table yet)', 'Counting starts after the database update' in t)
from datetime import date, timedelta as _td
from app.models import DemoStat
DemoStat.__table__.create(le, checkfirst=True)
with le.begin() as conn:
    conn.execute(DemoStat.__table__.insert(), [dict(day=datetime.utcnow().date(), starts=4, quotations=2, pdfs=3, site_visitors=40, sample_pdfs=3, tried=2),
                                               dict(day=datetime.utcnow().date() - _td(days=3), starts=6, quotations=1, pdfs=0, site_visitors=60, sample_pdfs=0, tried=0),
                                               dict(day=datetime.utcnow().date() - _td(days=20), starts=10, quotations=0, pdfs=1, site_visitors=100, sample_pdfs=0, tried=0)])
t = c.get('/').text
flat = re.sub(r'\s+', ' ', t)
row = lambda label, *cells: f'<td>{label}</td> ' + ' '.join(cells) + '</tr>'
ok('funnel: site visitors → demo → sample PDF → own started → quotations → PDFs, and trial requests, with % (today, 7 and 30 days)',
   '<h2 id="website">Website &amp; live demo</h2>' in t
   and row('Today', '<td><strong>40</strong></td>', '<td><strong>4</strong><span class="muted small"> · 10%</span></td>',
           '<td>3<span class="muted small"> · 75%</span></td>', '<td>2<span class="muted small"> · 50%</span></td>',
           '<td>2<span class="muted small"> · 50%</span></td>', '<td>3<span class="muted small"> · 75%</span></td>',
           '<td><strong>1</strong><span class="muted small"> · 2%</span></td>') in flat
   and row('Last 30 days', '<td><strong>200</strong></td>', '<td><strong>20</strong><span class="muted small"> · 10%</span></td>',
           '<td>3<span class="muted small"> · 15%</span></td>', '<td>2<span class="muted small"> · 10%</span></td>',
           '<td>3<span class="muted small"> · 15%</span></td>', '<td>4<span class="muted small"> · 20%</span></td>',
           '<td><strong>1</strong><span class="muted small"> · 0%</span></td>') in flat)
with le.begin() as conn:
    conn.execute(text('alter table demo_stats drop column tried'))
    conn.execute(text('alter table demo_stats drop column sample_pdfs'))
flat = re.sub(r'\s+', ' ', c.get('/').text)
ok('before the update that adds the guide\'s steps: they show —, the rest still counts', '<td><strong>4</strong><span class="muted small"> · 10%</span></td> <td>—</td> <td>—</td> <td>2' in flat
   and 'The sample PDF and Started their own are counted after the next database update' in flat)
with le.begin() as conn:
    conn.execute(text('alter table demo_stats drop column site_visitors'))
flat = re.sub(r'\s+', ' ', c.get('/').text)
ok('before the update that adds site visitors: the card still shows the demo numbers', '<td><strong>—</strong></td> <td><strong>4</strong>' in flat
   and 'Site visitors are counted after the next database update' in flat)
with le.begin() as conn:
    conn.execute(text('alter table demo_stats add column site_visitors integer not null default 0'))
    conn.execute(text('alter table demo_stats add column sample_pdfs integer not null default 0'))
    conn.execute(text('alter table demo_stats add column tried integer not null default 0'))
# The switches have their own page (Features), not the Trials page; the header keeps 5 pages and a More menu
ft = c.get('/features').text
ok('Features page: every switch there, none on Trials; the header has a More menu with Features in it',
   'id="ai-import"' in ft and 'id="ai-helpers"' in ft and 'id="material-list"' in ft and 'id="ai-import"' not in t
   and 'id="material-list"' not in t and 'class="more"' in t and 'href="/features"' in t
   and '>Sign out</button>' in t and 'class="on">Trials</a>' in t and 'class="on">More</summary>' in ft)
# Bring your old quotation: one switch for every trial and customer (app/ai_import.py)
from app import ai_import as _ai
ok('AI import: off at first, with a Turn on button', 'Bring your old quotation (AI)' in ft and '>Turn on</button>' in ft)
r = c.post('/features/ai-import', data={'on': '1'}, follow_redirects=True)
with app.app_context():
    on_console = _ai.console_switch()
    os.environ['TENANT_MODE'] = '1'
    _ai._switch.clear()
    on_apps = _ai.switched_on()
    os.environ.pop('TENANT_MODE')
ok('…Turn on: on for the shared app (read from the trials database), audited', on_console and on_apps
   and '>Turn off</button>' in r.text and 'ai import' in c.get('/activity').text)
c.post('/features/ai-import', data={'on': '0'})
with app.app_context():
    os.environ['TENANT_MODE'] = '1'
    _ai._switch.clear()
    off_apps = not _ai.switched_on() and not _ai.console_switch()
    os.environ.pop('TENANT_MODE')
ok('…Turn off: off again everywhere', off_apps)
# Material list: one switch for every trial and customer (app/material_list.py, app/platform_switch.py)
from app import material_list as _ml, platform_switch as _ps
ok('Material list: off at first, with a Turn on button', 'id="material-list"' in ft
   and 'action="/features/material-list"' in ft)
r = c.post('/features/material-list', data={'on': '1'}, follow_redirects=True)
with app.app_context():
    os.environ['TENANT_MODE'] = '1'
    _ps.forget(_ml.SWITCH_KEY)
    ml_on = _ml.switched_on() and _ps.console_value(_ml.SWITCH_KEY)
    c.post('/features/material-list', data={'on': '0'})
    _ps.forget(_ml.SWITCH_KEY)
    ml_off = not _ml.switched_on() and not _ps.console_value(_ml.SWITCH_KEY)
    os.environ.pop('TENANT_MODE')
ok('…Turn on: on for the shared app, audited; Turn off: off again', ml_on and ml_off
   and 'Material list is on for every trial' in r.text and 'material list' in c.get('/activity').text)
# AI helpers on quotations: a switch each (app/ai_tools.py)
from app import ai_tools as _at
ok('AI helpers: both off at first', 'id="ai-helpers"' in ft and 'action="/features/ai-draft"' in ft
   and 'action="/features/ai-check"' in ft)
r = c.post('/features/ai-check', data={'on': '1'}, follow_redirects=True)
with app.app_context():
    os.environ['TENANT_MODE'] = '1'
    for k in _at.FEATURES:
        _ps.forget(_at.FEATURES[k]['switch'])
    one_on = _at.switched_on('check') and not _at.switched_on('draft')
    c.post('/features/ai-check', data={'on': '0'})
    _ps.forget(_at.FEATURES['check']['switch'])
    one_off = not _at.switched_on('check')
    os.environ.pop('TENANT_MODE')
ok('…each turns on and off on its own, audited', one_on and one_off and 'Check before sending is on' in r.text
   and c.post('/features/ai-nothing', data={'on': '1'}).status_code == 404)

# The assistant: its switch and its messages a month (app/assistant.py)
from app import assistant as _as
def _asv():
    with app.app_context():
        _ps.forget(_as.SWITCH_KEY)
        return _ps.console_value(_as.SWITCH_KEY), _as.limits(_ps.console_value(_as.LIMITS_KEY, raw=True) or '{}')
ok('assistant: off at first, 30 and 150 messages a month', 'id="assistant"' in ft and _asv() == (False, {'standard': 30, 'ai': 150}))
c.post('/features/assistant', data={'on': '1'}); c.post('/features/assistant', data={'standard': '50', 'ai': 'x'})
ok('…turned on, and its limits changed (a wrong one: the usual)', _asv() == (True, {'standard': 50, 'ai': 150})
   and 'value="50"' in c.get('/features').text)
c.post('/features/assistant', data={'on': '0'})
ok('…and off', _asv()[0] is False)
ok('dashboard shows new trial request with company and an address suggested from it', 'Ravi Kumar' in t
   and 'Kumar Woodcraft' in t and 'Ravi Modular Kitchens' in t and 'value="kumar-woodcraft"' in t
   and 'name="company" value="Kumar Woodcraft" maxlength="80"' in t)
with crypto.using_key(LEADS_KEY), le.connect() as conn:
    lead_id = conn.execute(Lead.__table__.select()).first().id
ok('request shows city and email, both editable before Create', 'Vijayawada' in t and 'ravi@kumarwood.example' in t
   and 'name="city" value="Vijayawada"' in t and 'name="email" value="ravi@kumarwood.example"' in t)
r = c.post('/trials', data={'slug': 'ravi-modular', 'days': '7', 'lead_id': lead_id, 'name': 'Ravi Kumar', 'company': 'Kumar Woodcraft',
                            'phone': '919876543210', 'city': 'Vijayawada', 'email': 'ravi@kumarwood.example'})
m = re.search(r'Password:</strong> <span class="secret">([^<]+)</span>', r.text)
password = m.group(1) if m else ''
wa = re.search(r'href="(https://wa\.me/919876543210\?text=[^"]+)"', r.text)
ok('create trial → credentials shown once + WhatsApp message to the lead', r.status_code == 200 and password
   and wa and 'https://ravi-modular.quote-room.test' in unquote(wa.group(1)) and password in unquote(wa.group(1))
   and 'free trial for Kumar Woodcraft is ready' in unquote(wa.group(1))
   and "I've already put in Kumar Woodcraft and your contact details" in unquote(wa.group(1)))
ok('no tutorials on the site yet → welcome message has no tutorials link', '/tutorials' not in unquote(wa.group(1)))
with app.app_context():
    from app import ops
    trial = [x for x in ops.list_trials() if x['slug'] == 'ravi-modular']
    ok('trial exists and is active with a 7-day plan', trial and trial[0]['status'] == 'active'
       and trial[0]['status_obj'].days_left == 7)
    with tenancy.tenant_context('ravi-modular'):
        u = User.query.filter_by(username='admin').first()
        ok('generated password works for the trial admin', u and check_password_hash(u.password_hash, password))
        from app import branding as _br
        from app.models import AppSetting as _AS
        ok('trial starts with the company name and phone from the request (name open for one correction)',
           _AS.get('company_name') == 'Kumar Woodcraft' and _AS.get('company_mobile') == '+91 98765 43210'
           and _AS.get('company_address') == 'Vijayawada' and _AS.get('company_email') == 'ravi@kumarwood.example'
           and 'name' not in _br.locked_fields())
t = c.get('/').text
ok('request no longer "new"; shown as handled → trial', 'Not interested' not in t and 'trial <a href="/trials/ravi-modular">' in t)
ok('running trial shows "running"', '>running<' in t)
ok('a fresh trial shows "Not used yet"', 'Not used yet' in t)

# The customer signs in to their trial and makes a quotation → the console shows it was used
os.environ['TENANT_MODE'] = '1'; os.environ.pop('CONSOLE_MODE')
trial_app = create_app('development'); trial_app.config['WTF_CSRF_ENABLED'] = False
tc_ = trial_app.test_client(); TB = 'http://ravi-modular.quote-room.test'
tc_.post('/login', base_url=TB, data={'username': 'admin', 'password': password})
import json as _json
tc_.post('/projects/new', base_url=TB, data={'customer_name': 'First Client', 'mobile': '9000000001', 'discount_type': 'none',
         'discount_value': '0', 'rooms_data': _json.dumps([{'name': 'Hall', 'items': [
             {'name': 'TV Unit', 'length': 8, 'width': 6, 'wood_type': 'Laminates', 'work_type': 'Box Work'}]}])})
os.environ['CONSOLE_MODE'] = '1'; os.environ.pop('TENANT_MODE')
t = c.get('/').text
ok('dashboard shows usage after sign-in + a quotation', 'Not used yet' not in t and '1 quotation</strong>' in t
   and 'last used today' in t and 'name from their request, not confirmed yet' in t)   # (the company name came with the request)
t = c.get('/trials/ravi-modular').text
ok('trial page shows usage details (sign-in time, quotations)', '<h2>Usage</h2>' in t and 'none recorded' not in t
   and '<strong>1</strong>' in t and '(today)' in t)

ok('trial page: WhatsApp card with the request\'s name and number, suggested draft for a trial in use',
   'id="whatsapp"' in t and 'id="waName" type="text" value="Ravi"' in t and 'value="919876543210"' in t
   and 'value="quote" data-body=' in t and 'selected>Going well: make a real quotation (suggested)' in t
   and 'trial ends on' in t and '₹5,999' in t and 'class="btn btn-wa"' in t)   # (the default 12-month price)
ok('trial page: Features card, a new trial priced by item', 'id="features"' in t and 'by item (BOQ lines)</span>' in t
   and 'Switch to pricing by material' in t)
import html as _html0
r = c.post('/trials/ravi-modular/boq', data={'on': '1'}, follow_redirects=True)
with app.app_context():
    from app.models import AppSetting as _AS2
    with tenancy.tenant_context('ravi-modular'):
        _boq_on = _AS2.get('feature_boq') == '1'
    from app.models import BoqItem as _BQ
    with tenancy.tenant_context('ravi-modular'):
        _starter = _BQ.query.count()
        _layout = _AS2.get('initial_layout')
ok('console switches one trial to pricing by item: BOQ lines, the starter lines and the BOQ layout',
   'now prices by item' in _html0.unescape(r.text) and 'Switch to pricing by material' in r.text and _boq_on and _starter >= 25 and _layout == 'boq')
r = c.post('/trials/ravi-modular/boq', data={'on': '0'}, follow_redirects=True)
with app.app_context():
    with tenancy.tenant_context('ravi-modular'):
        _boq_on = _AS2.get('feature_boq') == '1'
ok('…and back to by material (audited)', 'now prices by material' in _html0.unescape(r.text) and not _boq_on and '<td>boq</td>' in r.text)
import io as _io, json as _json
_pl = {'lines': [{'name': 'Wardrobe', 'unit': 'Sq.ft', 'rate': 1950, 'group': 'Bedroom', 'description': 'BWR ply, laminate'},
                 {'name': 'Site Cleaning', 'unit': 'LS', 'rate': 9000, 'group': 'Services'},
                 {'name': 'Fan Fitting', 'unit': 'nos', 'rate': 450, 'group': 'Lights'}],
       'templates': [{'name': '2 BHK firm', 'rooms': [{'name': 'Bedroom', 'items': ['Wardrobe', 'Site Cleaning', 'Nope']},
                                                      {'name': 'Rates', 'items': [{'name': 'Fan Fitting', 'rate_only': True}]}]}],
       'settings': {'payment_terms': 'Half before work starts.'}}
r = c.post('/trials/ravi-modular/price-list', data={'remove_starter': '1', 'file': (_io.BytesIO(_json.dumps(_pl).encode()), 'firm.json')},
           content_type='multipart/form-data', follow_redirects=True)
with app.app_context():
    with tenancy.tenant_context('ravi-modular'):
        _lines = {b.name: (b.unit, b.rate, b.category) for b in _BQ.query.all()}
        _tpl = _json.loads(_AS2.get('quote_templates') or '[]')
        _pay, _on = _AS2.get('payment_terms'), _AS2.get('feature_boq') == '1'
ok('console loads a firm\'s own price list into that trial: its lines (units cleaned), BOQ lines back on, untouched '
   'starter lines removed', 'Price list loaded' in r.text and _on
   and _lines.get('Wardrobe') == ('sqft', 1950, 'Bedroom') and _lines.get('Site Cleaning') == ('lump sum', 9000, 'Services')
   and _lines.get('Fan Fitting') == ('nos', 450, 'Lights') and len(_lines) == 3)
_items = {i['name']: i for room in (_tpl[0]['rooms'] if _tpl else []) for i in room['items']}
ok('…its starting quotation: lines filled from the list, sizes still to type (lump sum: 1, rate card: rate only)',
   len(_tpl) == 1 and _tpl[0]['name'] == '2 BHK firm' and _items['Wardrobe'].get('pending') and _items['Wardrobe']['quantity'] == 0
   and _items['Wardrobe']['unit_price'] == 1950 and _items['Site Cleaning']['quantity'] == 1 and not _items['Site Cleaning'].get('pending')
   and _items['Fan Fitting']['quantity'] == 0 and not _items['Fan Fitting'].get('pending')
   and 'Nope' not in _items and 'left out of the starting quotation: Nope' in r.text)
ok('…and settings never saved are filled in (audited)', _pay == 'Half before work starts.' and '<td>price list</td>' in r.text)
r = c.post('/trials/ravi-modular/price-list', data={'file': (_io.BytesIO(b'{"lines": [{"name": "X", "rate": "abc"}]}'), 'bad.json')},
           content_type='multipart/form-data', follow_redirects=True)
import html as _html
ok('a bad price list file is refused with the reason', '"X": the rate should be a number' in _html.unescape(r.text))
ok('dashboard: WhatsApp button per running trial', 'href="/trials/ravi-modular#whatsapp">WhatsApp</a>' in c.get('/').text)
with app.app_context():
    from types import SimpleNamespace as _NS
    from datetime import date as _date
    from app import console as _con
    _t = lambda days, **u: {'url': 'https://x.test', 'usage': u, 'status_obj': _NS(
        has_limit=True, days_left=days, ends_on=_date(2026, 10, 27), delete_on=_date(2026, 11, 26))}
    ok('suggested draft follows the trial: not signed in / no quotation / ending / ended',
       _con.follow_ups(_t(6))[1] == 'signin' and _con.follow_ups(_t(5, last_login_at=1, used=True))[1] == 'details'
       and _con.follow_ups(_t(5, last_login_at=1, used=True, company_set=True))[1] == 'firstquote'
       and _con.follow_ups(_t(2, quotations=3))[1] == 'ending' and _con.follow_ups(_t(-1))[1] == 'ended')
    _d = dict((k, b) for k, _, b in _con.follow_ups(_t(-1))[0])
    ok('drafts keep {name} for the page, fill in dates and prices', _d['ended'].startswith('Hi {name},')
       and '27 Oct' in _d['ended'] and '26 Nov' in _d['ended'] and '₹5,999' in _d['ended'])

r = c.post('/trials', data={'slug': 'ravi-modular', 'days': '7'}, follow_redirects=True)
ok('duplicate address refused with a message', 'is already a trial' in r.text)
r = c.post('/trials', data={'slug': 'www', 'days': '7'}, follow_redirects=True)
ok('reserved address refused', 'reserved' in r.text)
r = c.post('/trials', data={'slug': 'ops', 'days': '7'}, follow_redirects=True)
ok('"ops" (the console address) is reserved', 'reserved' in r.text)

# Extend, reset password, unlock, delete
r = c.post('/trials/ravi-modular/extend', data={'length': '7d'}, follow_redirects=True)
ok('extend +7 days', '14 days left' in r.text)
ok('extend only allows the offered lengths', c.post('/trials/ravi-modular/extend', data={'length': '999d'}).status_code == 400)
r = c.post('/trials/ravi-modular/reset-password', data={})
m = re.search(r'Password:</strong> <span class="secret">([^<]+)</span>', r.text)
with app.app_context(), tenancy.tenant_context('ravi-modular'):
    u = User.query.filter_by(username='admin').first()
    ok('reset password → new one works, old one doesn\'t', m and check_password_hash(u.password_hash, m.group(1))
       and not check_password_hash(u.password_hash, password))
with app.app_context(), tenancy.tenant_context('ravi-modular'):
    from app.models import AppSetting
    from app import branding
    AppSetting.set('company_name', 'Ravi Kitchens'); branding.relock('name'); db.session.commit()   # as Settings → Company does
    ok('company name locked after the customer corrects the pre-filled one', 'name' in branding.locked_fields())
c.post('/trials/ravi-modular/unlock', data={'fields': ['name']})
with app.app_context(), tenancy.tenant_context('ravi-modular'):
    ok('unlock button unlocks it for one change', 'name' not in branding.locked_fields())
t = c.get('/trials/ravi-modular').text
ok('trial page shows history of console actions', 'extend' in t and 'reset password' in t and 'unlock' in t)

r = c.post('/trials/ravi-modular/delete', data={'confirm': 'wrong'}, follow_redirects=True)
with app.app_context():
    ok('delete needs the name typed exactly', 'exactly to confirm the deletion' in r.text
       and any(x['slug'] == 'ravi-modular' for x in ops.list_trials()))
r = c.post('/trials/ravi-modular/delete', data={'confirm': 'ravi-modular'}, follow_redirects=True)
with app.app_context(), db.engine.connect() as conn:
    gone = conn.execute(text("select count(*) from information_schema.schemata where schema_name='t_ravi_modular'")).scalar() == 0
ok('delete drops the trial and its data', 'Deleted trial' in r.text and gone)

# Leads: dismiss and undo
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(name='Spam Person', phone='919000000001', business_type='interiors',
                                                created_at=datetime.utcnow())])
    spam_id = conn.execute(text("select max(id) from leads")).scalar()
c.post(f'/leads/{spam_id}/dismiss')
t = c.get('/').text
ok('"Not interested" moves a request to handled, with Undo', 'not interested' in t and f'/leads/{spam_id}/restore' in t)
c.post(f'/leads/{spam_id}/restore')
t = c.get('/').text
ok('Undo brings it back', 'Spam Person' in t.split('<h2 id="handled">')[0].split('id="newRequests"')[1])
ok('dashboard: long lists page (requests, trials, handled, by day) and a jump bar to each section',
   all(f'data-pager="{n}"' in t for n in (10, 15)) and t.count('data-row') >= 3 and 'href="#handled"' in t and 'href="#website"' in t)

# Tutorials for the marketing site (in the demo database)
t = c.get('/tutorials').text
ok('tutorials page asks for the database update before the table exists', 'Run the database update first' in t
   and 'href="/tutorials" class="on">Tutorials</a>' in t)
from app.models import Tutorial
Tutorial.__table__.create(le, checkfirst=True)
ok('empty list offers the first six', 'Add the first six tutorials' in c.get('/tutorials').text)
r = c.post('/tutorials/starters', follow_redirects=True)
ok('one button adds the six starter videos, none on the site yet', r.text.count('needs a YouTube link') == 6
   and '0 on the site' in r.text and '1 · Your company details' in r.text)
c.post('/tutorials/starters')
with le.begin() as conn:
    ok('starters only fill an empty list', conn.execute(text('select count(*) from tutorials')).scalar() == 6)
    conn.execute(text('delete from tutorials'))
r = c.post('/tutorials/add', data={'title': 'Full walkthrough', 'about': 'Everything.', 'length': '4 min', 'youtube': 'https://youtu.be/AAAAAAAAAAA', 'shown': 'on'}, follow_redirects=True)
ok('add a tutorial with a YouTube link → on the site', 'Added &#34;Full walkthrough&#34;' in r.text and '1 on the site' in r.text
   and 'i.ytimg.com/vi/AAAAAAAAAAA/' in r.text)
r = c.post('/tutorials/add', data={'title': '6 · Your team', 'youtube': '', 'shown': 'on'}, follow_redirects=True)
ok('add without a link → listed, flagged as needing one, not on the site', 'needs a YouTube link' in r.text and '1 on the site' in r.text)
r = c.post('/tutorials/add', data={'title': 'Bad', 'youtube': 'https://example.com/x'}, follow_redirects=True)
ok('a link that isn\'t YouTube is refused', 'look like a YouTube link' in r.text and r.text.count('class="item" id="t') == 2)
r = c.post('/tutorials/add', data={'title': 'x'}, follow_redirects=True)
ok('a title is required', 'Give the video a title' in r.text)
with le.connect() as conn:
    ids = [x.id for x in conn.execute(text('select id from tutorials order by position, id'))]
r = c.post(f'/tutorials/{ids[1]}', data={'title': '6 · Your team & logins', 'length': '1 min',
           'youtube': 'https://www.youtube.com/watch?v=BBBBBBBBBBB&t=2', 'shown': 'on'}, follow_redirects=True)
with le.connect() as conn:
    row = conn.execute(text('select title, youtube_id, hidden from tutorials where id = :i'), {'i': ids[1]}).first()
ok('edit saves title and the ID from a watch link', row.title == '6 · Your team & logins' and row.youtube_id == 'BBBBBBBBBBB'
   and not row.hidden and '2 on the site' in r.text)
r = c.post(f'/tutorials/{ids[1]}', data={'title': '6 · Your team & logins', 'length': '1 min', 'wide': 'on',
           'youtube': 'https://youtu.be/BBBBBBBBBBB', 'shown': 'on'}, follow_redirects=True)
with le.connect() as conn:
    wide = conn.execute(text('select wide from tutorials where id = :i'), {'i': ids[1]}).scalar()
ok('Landscape video tick box saves (shown wide on the site)', bool(wide) and 'name="wide" checked' in r.text)
with le.begin() as conn:
    conn.execute(text('alter table tutorials drop column wide'))
r = c.post('/tutorials/add', data={'title': 'Before the update', 'youtube': 'https://youtu.be/DDDDDDDDDDD', 'wide': 'on', 'shown': 'on'},
           follow_redirects=True)
ok('before the database update that adds Landscape: list, add and edit still work, no tick box',
   r.status_code == 200 and 'Added &#34;Before the update&#34;' in r.text and 'name="wide"' not in r.text
   and c.post(f'/tutorials/{ids[1]}', data={'title': '6 · Your team & logins', 'youtube': 'https://youtu.be/BBBBBBBBBBB',
                                            'shown': 'on'}).status_code == 302)
with le.begin() as conn:
    conn.execute(text("delete from tutorials where title = 'Before the update'"))
    conn.execute(text('alter table tutorials add column wide boolean not null default 0'))
from app.console import _tutorials_line, _welcome_message
from datetime import date as _date
msg = _welcome_message('Ravi', 'https://x.quote-room.test', 'admin', 'pw', _date(2026, 10, 23))
ok('with videos on the site, the welcome message links the Tutorials page', 'New here? Short setup videos' in msg
   and 'https://www.quote-room.co.in/tutorials' in msg and msg.index('Password: pw') < msg.index('/tutorials') < msg.index('trial runs until'))
c.post(f'/tutorials/{ids[1]}/move', data={'dir': 'up'})
with le.connect() as conn:
    order = [x.id for x in conn.execute(text('select id from tutorials order by position, id'))]
ok('↑ Up moves a video earlier', order == [ids[1], ids[0]])
r = c.post(f'/tutorials/{ids[0]}', data={'title': 'Full walkthrough', 'youtube': 'https://youtu.be/AAAAAAAAAAA'}, follow_redirects=True)
ok('unticking Show hides it from the site', 'hidden</span>' in r.text and '1 on the site' in r.text)
r = c.post(f'/tutorials/{ids[0]}/delete', follow_redirects=True)
with le.connect() as conn:
    left = conn.execute(text('select count(*) from tutorials')).scalar()
with le.begin() as conn:
    conn.execute(text('update tutorials set hidden = :h'), {'h': True})
ok('all videos hidden → no tutorials line', _tutorials_line() == '')
with le.begin() as conn:
    conn.execute(text('update tutorials set hidden = :h'), {'h': False})
ok('remove deletes it from the list', 'Removed &#34;Full walkthrough&#34;' in r.text and left == 1)

t = c.get('/activity').text
ok('activity log lists sign-ins and actions', all(w in t for w in ['login failed', 'trial create', 'trial delete', 'lead dismiss', 'tutorial add', 'tutorial delete']))

# Changing the password signs every session out
os.environ['CONSOLE_PASSWORD_HASH'] = generate_password_hash('a-new-console-pass', method='pbkdf2:sha256')
ok('changing the password signs out existing sessions', c.get('/').headers.get('Location', '').endswith('/login'))
# (sign back in with the new password, before the lockout check below, for the rest of the checks)
r = c.post('/login', data={'password': 'a-new-console-pass', 'code': now_code(1)})
ok('…and the new password signs in', r.status_code == 302 and c.get('/').status_code == 200)

# Lockout after repeated failures
lock = app.test_client()
for _ in range(6):
    r = lock.post('/login', data={'password': 'nope', 'code': '123456'})
ok('sign-in locks after 5 failures in 15 minutes', 'Sign-in is locked' in r.text)

# CSRF is enforced on the real config
app_csrf = create_app('development'); cc = app_csrf.test_client()
# (a refused form goes back with "the page was out of date", not a bare error page; JSON callers get a 400)
_r = cc.post('/login', data={'password': 'x', 'code': '1'})
ok('forms need a CSRF token', _r.status_code == 302 and cc.get('/').headers.get('Location', '').endswith('/login')
   and cc.post('/login', json={'password': 'x'}).status_code == 400)
# Over HTTPS Flask-WTF also checks the Referer, so the console must not suppress it on its own pages
hs = app_csrf.test_client()
r = hs.get('/login', base_url='https://ops.quote-room.test')
ok('Referrer-Policy keeps same-origin referrers (needed for HTTPS form posts)', r.headers.get('Referrer-Policy') == 'same-origin')
tok = re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)
r = hs.post('/login', base_url='https://ops.quote-room.test', data={'csrf_token': tok, 'password': 'x', 'code': '123456'},
            headers={'Referer': 'https://ops.quote-room.test/login'})
ok('HTTPS sign-in form post passes CSRF (with same-origin Referer)', r.status_code == 200 and ('Wrong password or code' in r.text or 'Sign-in is locked' in r.text))

# Console needs its secrets in production
import subprocess, sys
code_ = ("import os; os.environ.update(FLASK_ENV='production', SECRET_KEY='x', CONSOLE_MODE='1', "
         "DATA_ENCRYPTION_KEY='" + Fernet.generate_key().decode() + "'); os.environ.pop('CONSOLE_TOTP_SECRET', None); "
         "from app import create_app; create_app('production')")
r = subprocess.run([sys.executable, '-c', code_], capture_output=True, text=True, env=dict(os.environ))
ok('production console refuses to start without its 2FA secret', r.returncode != 0 and 'CONSOLE_TOTP_SECRET' in r.stderr)

# ── "Book a call with us" from the website: the public /call page, a trial request and the Schedule ──
from app import callbook as _cb
anon_call = app.test_client()
page = anon_call.get('/call')
with app.app_context():
    free = _cb.slots()
ok('/call without signing in: our free times by day, name, WhatsApp, business', page.status_code == 200
   and 'Book a call with us' in page.text and 'name="slot"' in page.text and 'Your WhatsApp number' in page.text)
slot = free[0][1][0][0]
r = anon_call.post('/call', data={'slot': slot, 'name': 'Asha Rao', 'phone': '98111 00099', 'company': 'Rao Windows',
                                  'business': 'upvc', 'note': 'we make sliding windows'})
ok('booked: "Your call is booked", with when and their number', 'Your call is booked' in r.text
   and '+91 98111 00099' in r.text)
with crypto.using_key(LEADS_KEY), le.connect() as conn:
    lead = conn.execute(Lead.__table__.select().order_by(Lead.__table__.c.id.desc())).mappings().first()
ok('…saved as a trial request, marked as a booked call', lead['phone'] == '919811100099'
   and lead['business_type'] == 'upvc' and (lead['source'] or '').startswith('Booked a call'))
with app.app_context():
    taken = [v for _, f in _cb.slots() for v, _ in f]
ok('…that time is no longer free', slot not in taken)
c.get('/calls')
sched = c.get('/calls').text
ok('…on the Schedule with the name, company and number', 'Rao Windows' in sched and 'Asha Rao' in sched
   and '98111 00099' in sched)
r = anon_call.post('/call', data={'slot': slot, 'name': 'Someone Else', 'phone': '9811100098', 'business': 'tiles'})
ok('…the same time can\'t be booked twice', 'just taken' in r.text)
r = anon_call.post('/call', data={'slot': taken[0], 'name': 'Bot', 'phone': '9811100097', 'business': 'tiles',
                                  'website': 'http://spam.example'})
ok('…a bot (the hidden field filled) books nothing', 'Your call is booked' not in r.text)

# ── Self-serve trials: the website's link → the public /start page → a ready-made trial, renamed ──
import html as _h
os.environ['SIGNUP_SECRET'] = 'signup-secret-for-tests'
from app import ops as _ops, signup as _su, plan as _pl
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    self_id = conn.execute(Lead.__table__.insert().values(name='Meera Shah', phone='919811100022', business_type='interiors',
                           company_name='Shah Design Studio', city='Pune', email='meera@shahstudio.example',
                           created_at=datetime.utcnow())).inserted_primary_key[0]
    other_id = conn.execute(Lead.__table__.insert().values(name='Not Eligible', phone='919811100023', business_type='other',
                            business_other='Tiles shop', company_name='Tiles', city='Pune',
                            created_at=datetime.utcnow())).inserted_primary_key[0]
with app.app_context():
    _ops.create_trial('taken-one', 'admin', 'taken-pass-123', 7)
    made = _ops.top_up_spares(2)
    spares_before = _ops.spare_count()
    listed = [t['slug'] for t in _ops.list_trials()]
ok('ready-made trials are made and kept out of the trials list', made == 2 and spares_before == 2
   and not any(s.startswith('spare-') for s in listed))
tok = _su.make_token(self_id)
ok('the link carries only a signed id: no name, phone or email', 'Meera' not in tok and '9811100022' not in tok
   and _su.read_token(tok) == self_id and _su.read_token(tok[:-1] + ('0' if tok[-1] != '0' else '1')) is None
   and _su.read_token(_su.make_token(self_id, now=time.time() - 4 * 86400)) is None)
anon = app.test_client()
r = anon.get('/start?t=' + tok)
ok('/start without signing in: the setup form; the web address comes from the firm name (no address box)', r.status_code == 200
   and 'Hi Meera Shah' in r.text and 'shah-studio.quote-room.test' in r.text and 'Shah Design Studio' in r.text
   and 'name="slug"' not in r.text)
ok('a bad link is refused; "Other" businesses set up their own app too', anon.get('/start?t=1.2.3').status_code == 404
   and anon.get('/start?t=' + _su.make_token(other_id)).status_code == 200)
ok('the address follows the firm name as they type; a taken one gets a number', anon.get(
       f'/start/check?t={tok}&company=Taken One Interiors').get_json()['address'] == 'taken-one-2.quote-room.test'
   and anon.get(f'/start/check?t={tok}&company=Shah Design Studio').get_json()['slug'] == 'shah-studio'
   and anon.get('/start/check?t=bad&company=x').status_code == 404)
base = dict(t=tok, company='Shah Design Studio', username='meera', password='meera-pass-123')
r = anon.post('/start', data=dict(base, password2='different-pass'))
ok('mistakes are shown on the form (passwords differ, terms not ticked)', "passwords don't match" in _h.unescape(r.text)
   and 'accept the terms' in r.text)
r = anon.post('/start', data=dict(base, password2='meera-pass-123', terms='1'))
with app.app_context():
    spares_after = _ops.spare_count()
    with tenancy.tenant_context('shah-studio'):
        admin = User.query.filter_by(role='admin').first()
        from app.models import AppSetting as _AS
        got = _AS.get_many(['company_name', 'company_mobile', 'company_address', 'company_email'])
        st = _pl.load_status(on=_pl.today())
    with db.engine.connect() as conn:
        tstatus = conn.execute(text("select status from public.tenants where slug='shah-studio'")).scalar()
        linked = conn.execute(text('select status, slug from public.console_lead_links where lead_id = :i'), {'i': self_id}).first()
ok('"Create my app": a ready-made trial becomes theirs at once (their login, company, city, email; 7-day trial)',
   'Your app is ready' in r.text   # (Open my app: through the website's /ready, then their sign-in page)
   and 'to=' + __import__('urllib.parse').parse.quote('https://shah-studio.quote-room.test/login?u=meera', safe='') in r.text
   and spares_after == spares_before - 1 and tstatus == 'active' and admin.username == 'meera'
   and check_password_hash(admin.password_hash, 'meera-pass-123') and got['company_name'] == 'Shah Design Studio'
   and got['company_address'] == 'Pune' and got['company_email'] == 'meera@shahstudio.example'
   and st.plan == 'trial' and st.days_left == 7)
from app.console import _session_tag
signed = app.test_client()                                # (the client above was signed out by the password change)
with app.test_request_context():
    tag = _session_tag()
with signed.session_transaction() as sess:
    sess['console_at'], sess['console_tag'] = time.time(), tag
ok('…linked to the request in the console (audited), and the link only works once', tuple(linked) == ('trial', 'shah-studio')
   and 'already set up' in anon.get('/start?t=' + tok).text and 'trial self start' in signed.get('/activity').text)
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    manual_id = conn.execute(Lead.__table__.insert().values(name='Ravi Rao', phone='919811100024', business_type='interiors',
                             company_name='Rao Interiors', city='Pune', email='ravi@rao.example',
                             created_at=datetime.utcnow())).inserted_primary_key[0]
with app.app_context():
    _ops.create_trial('rao-made', 'admin', 'rao-pass-1234', 7)
    from app.console import _link_lead
    _link_lead(manual_id, 'trial', 'rao-made')            # what Create trial on the request does
    spares_mid = _ops.spare_count()
r = anon.get('/start?t=' + _su.make_token(manual_id))
with app.app_context():
    spares_mid2 = _ops.spare_count()
ok('a request you already made a trial for by hand: the emailed link opens that app (no second app)',
   'already set up' in r.text and 'rao-made.quote-room.test' in r.text and 'name="password"' not in r.text
   and spares_mid2 == spares_mid)

# ── Buying on the website: /start?plan=1y → the app is made → Razorpay Checkout on the page (their name, WhatsApp
# number and email filled in) → /start/checkout-paid → plan added ──
import hmac as _hm, hashlib as _hs, json as _js
os.environ.update(PLATFORM_RAZORPAY_KEY_ID='rzp_test_key', PLATFORM_RAZORPAY_KEY_SECRET='rzp-test-secret')
from app import subscription as _sub
_calls = []
def _fake_rzp(method, path, payload=None):
    _calls.append(dict(payload or {}, _path=path))
    return {'id': f'order_B{len(_calls)}', 'amount': (payload or {}).get('amount')}
_real_api, _sub._api = _sub._api, _fake_rzp
def _checkout(html):
    """The pay_checkout object the page hands to Razorpay."""
    return _js.loads(html.split('const c = ', 1)[1].split(';\n', 1)[0]) if 'const c = ' in html else {}
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    buy_id = conn.execute(Lead.__table__.insert().values(name='Kiran Buyer', phone='919811100031', business_type='other',
                          business_other='Modular kitchens', company_name='Buyer Kitchens', city='Pune',
                          email='kiran@buyer.example', created_at=datetime.utcnow())).inserted_primary_key[0]
with app.app_context():
    _ops.top_up_spares(1)
btok = _su.make_token(buy_id)
r = anon.get(f'/start?t={btok}&plan=1y')
ok('buying: any business can set up and pay (the plan and price shown, "Create my app and pay")', r.status_code == 200
   and '12-month plan' in r.text and 'Create my app and pay ₹5,999' in r.text and 'name="plan" value="1y"' in r.text
   and 'Create my app and pay' not in anon.get(f'/start?t={btok}&plan=99y').text)
r = anon.post('/start', data=dict(t=btok, plan='1y', company='Buyer Kitchens', username='kiran', password='kiran-pass-123',
                                  password2='kiran-pass-123', terms='1'))
co = _checkout(r.text)
ok('…"Create my app and pay": the app is made, then Razorpay Checkout for ₹5,999 on the page',
   r.status_code == 200 and 'checkout.razorpay.com' in r.text and _calls[0]['_path'] == '/orders'
   and _calls[0]['amount'] == 599900 and _calls[0]['notes']['slug'] == 'buyer-kitchens' and co.get('order_id') == 'order_B1')
ok('…with their name, WhatsApp number and email filled in (not asked again)',
   co.get('prefill') == {'name': 'Kiran Buyer', 'email': 'kiran@buyer.example', 'contact': '+919811100031'})
r = anon.get(f'/start?t={btok}&plan=1y')
r2 = anon.post('/start/pay', data={'t': btok, 'plan': '1y'})
ok('back without paying: "Pay ₹5,999" opens the checkout again (filled in), or use the trial first',
   'Pay ₹5,999 securely' in r.text and 'buyer-kitchens.quote-room.test' in r.text
   and _checkout(r2.text).get('prefill', {}).get('contact') == '+919811100031')
pay = dict(t=btok, razorpay_order_id='order_B1', razorpay_payment_id='pay_B1')
r = anon.post('/start/checkout-paid', data=dict(pay, razorpay_signature='forged'))
with app.app_context():
    brow = _sub.get_by_order('order_B1')
ok('a forged payment is not counted', r.status_code == 404 and 'Payment received' not in r.text and brow['status'] == 'created')
sig = _hm.new(b'rzp-test-secret', b'order_B1|pay_B1', _hs.sha256).hexdigest()
r = anon.post('/start/checkout-paid', data=dict(pay, razorpay_signature=sig))
with app.app_context():
    brow = _sub.get_by_order('order_B1')
    with tenancy.tenant_context('buyer-kitchens'):
        bst = _pl.load_status(on=_pl.today())
ok('paid: "Payment received", the 12-month plan is on their app at once (trial days kept), recorded once',
   'Payment received' in r.text and 'https%3A%2F%2Fbuyer-kitchens.quote-room.test%2Flogin' in r.text and brow['status'] == 'paid'
   and brow['source'] == 'website' and bst.plan == '1y' and bst.ends_on == _pl.add_length(_pl.today() + _td(days=7), '1y'))
r = anon.post('/start/checkout-paid', data=dict(pay, razorpay_signature=sig))
with app.app_context():
    with tenancy.tenant_context('buyer-kitchens'):
        bst2 = _pl.load_status(on=_pl.today())
ok('…sending it again doesn\'t add the plan twice', 'Payment received' in r.text and bst2.ends_on == bst.ends_on)
# One free trial per business: a new request with the same phone or email (another firm name) gets no second app
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    again_id = conn.execute(Lead.__table__.insert().values(name='Meera S', phone='+91 98111 00022', business_type='interiors',
                            company_name='Meera Homes', city='Pune', created_at=datetime.utcnow())).inserted_primary_key[0]
    mail_id = conn.execute(Lead.__table__.insert().values(name='M Shah', phone='919811100099', business_type='interiors',
                           company_name='MS Interiors', email='Meera@ShahStudio.example',
                           created_at=datetime.utcnow())).inserted_primary_key[0]
with app.app_context():
    _ops.top_up_spares(1)
    spares_again = _ops.spare_count()
r = anon.get('/start?t=' + _su.make_token(again_id))
r2 = anon.post('/start', data=dict(t=_su.make_token(again_id), company='Meera Homes', username='meera2',
                                   password='meera-pass-123', password2='meera-pass-123', terms='1'))
r3 = anon.get('/start?t=' + _su.make_token(mail_id))
with app.app_context():
    spares_again2 = _ops.spare_count()
ok('a second request with the same number (or email): "already had a free trial", their old app, no new one',
   "already had a free trial" in _h.unescape(r.text) and 'https://shah-studio.quote-room.test/login' in r.text
   and 'name="password"' not in r.text and "already had a free trial" in _h.unescape(r2.text)
   and 'shah-studio.quote-room.test' in r3.text and spares_again2 == spares_again)
# A link left behind (a deleted trial, or an older row with this request's number) never opens someone else's app
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    fresh_id = conn.execute(Lead.__table__.insert().values(name='Fresh Firm', phone='919811100077', business_type='interiors',
                            company_name='Fresh Interiors', created_at=datetime.utcnow())).inserted_primary_key[0]
    fresh2_id = conn.execute(Lead.__table__.insert().values(name='Fresh Two', phone='919811100078', business_type='interiors',
                             company_name='Fresh Two', created_at=datetime.utcnow())).inserted_primary_key[0]
with app.app_context(), db.engine.begin() as conn:
    conn.execute(text("INSERT INTO public.signups (lead_id, slug) VALUES (:i, 'gone-app')"), {'i': fresh_id})
    conn.execute(text("INSERT INTO public.signups (lead_id, slug, created_at) VALUES (:i, 'taken-one', :at)"),
                 {'i': fresh2_id, 'at': datetime.utcnow() - _td(days=40)})
r = anon.get('/start?t=' + _su.make_token(fresh_id))
r2 = anon.get('/start?t=' + _su.make_token(fresh2_id))
ok('a deleted app, or one made before this request, isn\'t "already set up": they get the set-up form',
   'already set up' not in r.text and 'name="password"' in r.text and 'gone-app' not in r.text
   and 'already set up' not in r2.text and 'name="password"' in r2.text and 'taken-one' not in r2.text)
with app.app_context():
    _ops.top_up_spares(1)
_r3 = anon.post('/start', data=dict(t=_su.make_token(fresh_id), company='Fresh Interiors', username='fresh',
                                    password='fresh-pass-123', password2='fresh-pass-123', terms='1'))
with app.app_context(), db.engine.connect() as conn:
    _fresh_slug = conn.execute(text('SELECT slug FROM public.signups WHERE lead_id = :i'), {'i': fresh_id}).scalar()
ok('…and creating it replaces the old link (no error)', _r3.status_code == 200 and 'Your app is ready' in _r3.text
   and _fresh_slug and _fresh_slug != 'gone-app')
_n = len(_calls)
r = anon.get(f'/start?t={_su.make_token(again_id)}&plan=1y')
ok('…buying a plan from the website with it: first asked which app (named, and why: the same number), nothing charged yet',
   'already has a QuoteRoom app' in _h.unescape(r.text) and 'shah-studio' in r.text and 'existing=1' in r.text
   and 'Use a different number' in r.text and len(_calls) == _n)
r = anon.get(f'/start?t={_su.make_token(again_id)}&plan=1y&existing=1')
ok('…"Yes, pay for that app": they pay for the app they already have (not a new trial)',
   r.status_code == 200 and _calls[-1]['notes']['slug'] == 'shah-studio' and _checkout(r.text).get('order_id'))
_sub._api = _real_api
for k in ('PLATFORM_RAZORPAY_KEY_ID', 'PLATFORM_RAZORPAY_KEY_SECRET'):
    os.environ.pop(k, None)
with app.app_context():
    _ops.delete_trial('rao-made')
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    rao_again = conn.execute(Lead.__table__.insert().values(name='Ravi Rao', phone='919811100024', business_type='interiors',
                             company_name='Rao Studio', email='ravi@rao.example',
                             created_at=datetime.utcnow())).inserted_primary_key[0]
r = anon.get('/start?t=' + _su.make_token(rao_again))
ok('a trial deleted before deletions were recorded frees the number: the set-up form with the new details',
   'already had a free trial' not in _h.unescape(r.text) and 'name="password"' in r.text and 'Rao Studio' in r.text)
_r = signed.post('/trials', data={'slug': 'meera-again', 'lead_id': str(self_id), 'name': 'Meera Shah', 'days': '7'})
ok('Create trial on a request they already set up themselves: no error, it opens their trial',
   _r.status_code == 302 and _r.headers['Location'].endswith('/trials/shah-studio'))
_r = signed.post('/trials', data={'slug': 'taken-one', 'days': '7'})
ok('…an address that is already a trial: it opens that trial and says so', _r.status_code == 302
   and _r.headers['Location'].endswith('/trials/taken-one'))
_tp = signed.get('/trials/shah-studio').text.split('id="contact"')
_tp = _tp[1].split('</table>')[0] if len(_tp) > 1 else ''
ok('a trial page shows everything known: name, WhatsApp, email, company, city, business, admin login',
   'Meera Shah' in _tp and 'wa.me/919811100022' in _tp and 'meera@shahstudio.example' in _tp and 'Shah Design Studio' in _tp
   and 'Pune' in _tp and 'Admin logins' in _tp and 'trial request' in _tp and 'their app' in _tp)
_dsh = signed.get('/').text
_srch = re.findall(r'data-kind="trial"\s+data-search="([^"]*)"', _dsh)
ok('Trials page: a search box; each trial searchable by address, company, name and phone; newest first',
   'id="tsQ"' in _dsh and any('shah-studio' in x and 'meera shah' in x and '919811100022' in x for x in _srch)
   and _dsh.index('shah-studio') < _dsh.index('taken-one'))
_dash = signed.get('/').text
ok('the dashboard shows self-serve and the ready-made trials', 'Self-serve trials' in _dash and 'shah-studio' in _dash
   and 'ready-made trial' in _dash)
with app.app_context():
    _ops.delete_trial('shah-studio')
    while _ops.spare_count():                              # with none ready, a new one is made on the spot
        with db.engine.connect() as conn:
            sp = conn.execute(text("select slug from public.tenants where status='spare' limit 1")).scalar()
        _ops.delete_trial(sp)
    t2 = _ops.claim_trial('fresh-made', 'boss', 'boss-pass-123', 7, company='Fresh')
ok('with no ready-made trial, one is made on the spot', t2['slug'] == 'fresh-made' and t2['username'] == 'boss')

# ── Follow-ups: each trial's stage, who's due today, the queue, the log, snooze / not interested, stage emails ──
from datetime import timedelta as _td
from app import followups as _fu, plan as _plm
from app.models import AppSetting as _AS2
with app.app_context():
    for sl in ('fu-new', 'fu-set', 'fu-end'):
        _ops.create_trial(sl, 'admin', 'fu-pass-1234', 7, company=sl.upper(), phone='919800000' + str(len(sl)), email=f'{sl}@x.example')
    with tenancy.tenant_context('fu-set'):
        _AS2.set('company_name', 'Set Interiors'); _AS2.set('last_login_at', datetime.utcnow().isoformat()); db.session.commit()
    with tenancy.tenant_context('fu-end'):
        _plm.save_plan('trial', _plm.today() - _td(days=6), _plm.today() + _td(days=1)); db.session.commit()
    with db.engine.begin() as conn:                        # started two days ago (for the stage emails)
        conn.execute(text("UPDATE public.tenants SET created_at = (now() AT TIME ZONE 'utc') - interval '2 days' "
                          "WHERE slug IN ('fu-new', 'fu-set', 'fu-end')"))
    from app.console import _followup_trials
    with app.test_request_context():
        _tr, _ct = _followup_trials()
    b = _fu.board(_tr, _ct)
    stages = {r['slug']: r['stage'] for r in b['rows']}
ok('each trial gets its stage: never signed in / set up, no quotation / ending soon',
   stages.get('fu-new') == 'signin' and stages.get('fu-set') == 'firstquote' and stages.get('fu-end') == 'ending'
   and b['counts']['signin'] >= 1)
ok('…all three due today, the one ending soon first', [r['slug'] for r in b['due']][:1] == ['fu-end']
   and {'fu-new', 'fu-set', 'fu-end'} <= {r['slug'] for r in b['due']})
page = signed.get('/follow-ups').text
ok('Follow-ups page: counts by stage and the due list', 'Not signed in' in page and 'Ending soon' in page
   and 'Start: one after another' in page and 'Follow-ups' in signed.get('/').text)
q = signed.get('/follow-ups/queue').text
ok('the queue shows the most urgent one with its message', 'fu-end' in q and 'trial ends on' in q and 'Open in WhatsApp' in q)
r = signed.post('/follow-ups/fu-end/whatsapp', data={'phone': '919800000006', 'message': 'Hi there', 'stage': 'ending'})
ok('Open in WhatsApp: logged, then WhatsApp opens with the message', r.status_code == 302
   and r.headers['Location'].startswith('https://wa.me/919800000006?text=Hi'))
ok('…and the next one comes up (it isn\'t due again today)', 'fu-end' not in signed.get('/follow-ups/queue').text.split('<h1>')[1][:80])
signed.post('/follow-ups/fu-new/mark', data={'snooze': '3'})
signed.post('/follow-ups/fu-set/mark', data={'mark': 'lost'})
signed.post('/follow-ups/fu-set/mark', data={'note': 'wants a call Monday'})
with app.app_context(), app.test_request_context():
    _tr, _ct = _followup_trials()
    b = _fu.board(_tr, _ct)
    due = {r['slug'] for r in b['due']}
    mk = _fu.marks()
ok('snoozed and not-interested trials drop off the list (with the note kept)', not ({'fu-new', 'fu-set', 'fu-end'} & due)
   and mk['fu-set']['mark'] == 'lost' and mk['fu-set']['note'] == 'wants a call Monday')
signed.post('/follow-ups/fu-new/mark', data={'note': 'Call him on 30 October', 'stage': 'signin'})
signed.post('/follow-ups/fu-new/mark', data={'note': 'Called: wants a demo on Monday', 'stage': 'signin'})
signed.post('/follow-ups/fu-new/mark', data={'note': '   '})
with app.app_context():
    _hist = _fu.history('fu-new')
    _notes = [h['note'] for h in _hist if h['channel'] == 'note']
    _lc = _fu.last_contacts()
    _latest = _fu.marks()['fu-new']['note']
ok('Save note: every note kept in the history, newest first (an empty one ignored); the latest one on the lists',
   _notes == ['Called: wants a demo on Monday', 'Call him on 30 October']
   and _latest == 'Called: wants a demo on Monday')
ok('…a note is not a message: it doesn\'t count as being in touch', 'fu-new' not in _lc)
tn = signed.get('/trials/fu-new').text
ok('the trial page lists the notes with their dates', '📝 Note' in tn and 'Call him on 30 October' in tn
   and 'wants a demo on Monday' in tn)
tp = signed.get('/trials/fu-end').text
ok('the trial page shows its stage and what was sent', 'Follow-up' in tp and 'Ending soon' in tp and 'Hi there' in tp)
# Sales calls: every running trial on one page, to phone them; a call logged with how it went
sc = signed.get('/calls?show=all').text
ok('Sales calls: every running trial with its email, how far it got, a talking point, history and a QR code to call',
   'Sales calls' in sc and 'id="t-fu-end"' in sc and 'id="t-fu-new"' in sc and 'fu-end@x.example' in sc
   and 'Trial ends tomorrow' in sc and 'Never signed in' in sc and '<svg' in sc and 'Scan to call' in sc
   and 'Call him on 30 October' in sc and 'How did the call go?' in sc and 'href="tel:+' in sc)
tc = signed.get('/calls').text
ok('…"To call": not the one marked not interested, nor the snoozed one; the one ending soon is',
   'id="t-fu-end"' in tc and 'id="t-fu-set"' not in tc and 'id="t-fu-new"' not in tc)
ok('…search finds a trial by its email', 'id="t-fu-end"' in signed.get('/calls?show=all&q=fu-end@x').text
   and 'id="t-fu-new"' not in signed.get('/calls?show=all&q=fu-end@x').text)
_cm = signed.get('/calls/next').text
ok('call mode: one trial at a time, with "how did it go" open and Save and next', _cm.count('class="card stack call-card"') == 1
   and 'Save and next' in _cm and 'to go' in _cm)
ok('quick answers for objections on Sales calls (price, monthly, Excel, set-up time…), open while requests are waiting',
   'Quick answers' in sc and '₹5,999' in sc and '₹599 a month' in sc and 'No lifetime plan' in sc
   and 'Send me one of your old quotations' in sc and '<details class="card call-answers" open>' in sc)
ok('…including what QuoteRoom is and how it helps, right after the opening',
   sc.index('Opening the call') < sc.index('What is QuoteRoom?') < sc.index('It&#39;s too expensive')
   and 'How it helps' in sc)
ok('…open beside the trial in call mode, with their name and yours in the opening line', 'Quick answers' in _cm
   and 'call-answers" open' in _cm and 'this is Harshith from QuoteRoom' in _cm)
ok('…and editable in Messages, like every other text', 'Sales calls: quick answers' in signed.get('/messages').text)
signed.post('/messages/call_price', data={'body': 'Our own answer on price.'})
ok('…an edited answer is what Sales calls shows', 'Our own answer on price.' in signed.get('/calls?show=all').text)
signed.post('/messages/call_price/reset')
# Booking a demo from a call: on the schedule, with a Google Calendar link and a WhatsApp confirmation; done / move / cancel
_demos = lambda: [a for a in _fu.appointments(days=7) if a['slug'] == 'fu-new']   # (the website's booked call is there too)
_tm = _plm.today() + _td(days=1)
r = signed.post('/calls/fu-new/log', data={'outcome': 'demo', 'demo_on': _tm.isoformat(), 'demo_time': '17:00',
                                           'mode': 'video', 'link': 'meet.google.com/abc-defg-hij',
                                           'note': 'Show by-item pricing, partner joins', 'stage': 'signin'})
sch = signed.get('/calls').text
with app.app_context():
    _a = _demos()
    _c = [h for h in _fu.history('fu-new') if h['channel'] == 'call']
ok('demo booked → on the schedule tomorrow at 5:00 PM (India time; kept in UTC), hot, logged with the call',
   r.status_code == 302 and r.headers['Location'].endswith('/calls#schedule') and len(_a) == 1
   and _a[0]['at'] == datetime.combine(_tm, datetime.min.time()) + _td(hours=17) - _td(hours=5, minutes=30)
   and _a[0]['link'] == 'https://meet.google.com/abc-defg-hij' and 'Tomorrow' in sch and '5:00 PM' in sch
   and _c[0]['note'].startswith('Demo booked for ') and '5:00 PM (video call): Show by-item pricing' in _c[0]['note'])
ok('…with Add to Google Calendar (the time in UTC) and Confirm on WhatsApp (the message, their number)',
   'calendar.google.com/calendar/render?action=TEMPLATE' in sch and f"{_tm:%Y%m%d}T113000Z" in sch
   and 'https://wa.me/' in sch and 'Confirming+our+demo' in sch.replace('%20', '+') and 'meet.google.com' in sch)
ok('…the trial shows its demo, and it\'s not on "To call" until then', '📅 demo' in signed.get('/calls?show=all').text
   and 'id="t-fu-new"' not in signed.get('/calls').text)
r = signed.post('/calls/fu-new/log', data={'outcome': 'demo', 'demo_on': _plm.today().isoformat(), 'demo_time': '00:00'})
with app.app_context():
    _n = len(_demos())
ok('a time already gone: not booked', _n == 1)
_aid = _a[0]['id']
signed.post(f'/calls/demo/{_aid}', data={'action': 'move', 'demo_on': (_tm + _td(days=1)).isoformat(), 'demo_time': '18:30'})
sch = signed.get('/calls').text
with app.app_context():
    _a = _demos()
ok('moved: the new time on the schedule (6:30 PM India time, 13:00 UTC)', '6:30 PM' in sch
   and _a[0]['at'].strftime('%H:%M') == '13:00')
signed.post(f'/calls/demo/{_aid}', data={'action': 'done', 'note': 'Liked it, will pay on Friday'})
with app.app_context():
    _a = _demos()
    _c = [h for h in _fu.history('fu-new') if h['channel'] == 'call']
ok('done: off the schedule, logged with how it went', not _a and _c[0]['note'] == 'Demo done: Liked it, will pay on Friday'
   and any((h['note'] or '').startswith('Demo moved from') for h in _c))
signed.post('/calls/fu-new/log', data={'outcome': 'demo', 'demo_on': _tm.isoformat(), 'demo_time': '11:15', 'mode': 'call'})
with app.app_context():
    _aid = _demos()[0]['id']
signed.post(f'/calls/demo/{_aid}', data={'action': 'cancel'})
with app.app_context():
    _a = _demos()
    _c = [h for h in _fu.history('fu-new') if h['channel'] == 'call']
ok('cancelled: off the schedule, logged', not _a and 'cancelled' in _c[0]['note'])
ok('the WhatsApp confirmation is editable in Messages', 'Demo booked: confirm on WhatsApp' in signed.get('/messages').text)
r = signed.post('/calls/fu-end/log', data={'outcome': 'interested', 'note': 'Liked it, wants the 12-month plan',
                                           'stage': 'ending', 'next': '/calls?show=hot'})
with app.app_context():
    _c = [h for h in _fu.history('fu-end') if h['channel'] == 'call']
    _m = _fu.marks()['fu-end']
ok('a call: interested → logged with the note, marked hot, the note is its latest', r.status_code == 302
   and r.headers['Location'].endswith('/calls?show=hot') and _c and _c[0]['note'] == 'Interested: Liked it, wants the 12-month plan'
   and _m['mark'] == 'hot' and _m['note'] == 'Liked it, wants the 12-month plan')
ok('…then it\'s off "To call" (just called) and on "Hot"', 'id="t-fu-end"' not in signed.get('/calls').text
   and 'id="t-fu-end"' in signed.get('/calls?show=hot').text)
_cb = _plm.today() + _td(days=3)
signed.post('/calls/fu-end/log', data={'outcome': 'callback', 'callback_on': _cb.isoformat(), 'note': 'In a meeting'})
with app.app_context():
    _c = [h for h in _fu.history('fu-end') if h['channel'] == 'call']
    _m = _fu.marks()['fu-end']
ok('call back on a date → logged with the date, waiting until then', _c[0]['note'] == f"Call back on {_cb.strftime('%d %b')}: In a meeting"
   and _m['snooze_until'] == _cb and f"call back {_cb.strftime('%d %b')}" in signed.get('/calls?show=all').text)
with app.app_context():
    _fu.set_mark('fu-end', snooze_until=_plm.today())          # the day comes
cbd = signed.get('/calls?show=callbacks').text
ok('…on the day: a call-back due, at the top of "To call"', 'id="t-fu-end"' in cbd and 'call back today' in cbd
   and signed.get('/calls').text.index('id="t-') == signed.get('/calls').text.index('id="t-fu-end"'))
n_before = len(_c)
signed.post('/calls/fu-end/log', data={'outcome': 'maybe'})
signed.post('/calls/fu-end/log', data={'outcome': 'callback', 'callback_on': _plm.today().isoformat()})
with app.app_context():
    _c = [h for h in _fu.history('fu-end') if h['channel'] == 'call']
ok('no outcome, or a call-back date that isn\'t after today: nothing logged', len(_c) == n_before)
signed.post('/calls/fu-end/log', data={'outcome': 'not_interested', 'note': 'Went with another app'})
with app.app_context():
    _m = _fu.marks()['fu-end']
ok('not interested → marked lost, off every list but All', _m['mark'] == 'lost' and 'id="t-fu-end"' not in signed.get('/calls').text
   and 'Not interested: Went with another app' in signed.get('/calls?show=all').text)
# Stage emails (daily task), once each
import glob as _glob, email as _em
_box = tempfile.mkdtemp(); os.environ['MAIL_OUTBOX_DIR'] = _box
with app.app_context(), app.test_request_context():
    _tr, _ = _followup_trials()
    sent1 = _fu.send_stage_emails(_tr)
    sent2 = _fu.send_stage_emails(_tr)
mails = [_em.message_from_bytes(open(f, 'rb').read()) for f in sorted(_glob.glob(_box + '/*.eml'))]
ok('stage emails: "not signed in" and "no quotation" once each (not to a trial ending soon), not twice',
   sent1.get('fu-new') == 'signin' and sent1.get('fu-set') == 'firstquote' and 'fu-end' not in sent1 and not sent2
   and {m['To'] for m in mails} == {'fu-new@x.example', 'fu-set@x.example'})

# ── Emails: opened / clicked, writing from the console, the website's set-up email ──
from app import emails as _ems
def _html(m):
    part = m.get_body(preferencelist=('html',)) if hasattr(m, 'get_body') else None
    for p_ in m.walk():
        if p_.get_content_type() == 'text/html':
            return p_.get_payload(decode=True).decode()
    return ''
_new = next(m for m in mails if m['To'] == 'fu-new@x.example')
_h1 = _html(_new)
_tokm = re.search(r'/e/o/([A-Za-z0-9_-]+)\.gif', _h1)
_lnk = re.search(r'href="[^"]*/e/c/([A-Za-z0-9_-]+)/(\d+)"', _h1)
ok('a stage email has an HTML copy with the open image and its link through the console', bool(_tokm and _lnk)
   and _new.get_content_type() == 'multipart/alternative')
g = anon.get(f'/e/o/{_tokm.group(1)}.gif')
ok('the open image: a tiny GIF, public, never cached', g.status_code == 200 and g.mimetype == 'image/gif'
   and 'no-store' in g.headers['Cache-Control'])
cl = anon.get(f'/e/c/{_lnk.group(1)}/{_lnk.group(2)}')
ok('a link: noted, then on to where it pointed (their app)', cl.status_code == 302 and 'fu-new.quote-room.test' in cl.headers['Location'])
ok('an unknown link goes to the website, never elsewhere', 'quote-room.co.in' in anon.get('/e/c/unknowntoken123/0').headers['Location'])
with app.app_context():
    _row = [e for e in _ems.for_trial('fu-new') if e['kind'] == 'stage'][0]
ok('…and the trial shows it opened and clicked', _row['opened_at'] and _row['clicked_at'] and _row['opens'] == 1)
ok('Email needs the console sign-in', anon.get('/email?slug=fu-new').status_code == 302)
ep = signed.get('/email?slug=fu-new').text
ok('Email a trial: their address filled in, the follow-up drafts as emails, what was sent before', 'value="fu-new@x.example"' in ep
   and 'Your QuoteRoom app is ready' in ep and 'automatic' in ep and 'opened' in ep)
r = signed.post('/email?slug=fu-new', data={'to': 'fu-new@x.example', 'subject': 'Quick question',
                                            'body': 'Hi,\n\nOpen your app: https://fu-new.quote-room.test\n\nHarshith'})
mails2 = [_em.message_from_bytes(open(f, 'rb').read()) for f in sorted(_glob.glob(_box + '/*.eml'))]
mine = [m for m in mails2 if m['Subject'] == 'Quick question']
ok('…sent from hello@ with a copy there, logged as a follow-up', r.status_code == 302 and len(mine) == 1
   and mine[0]['Bcc'] and 'Quick question' in signed.get('/trials/fu-new').text)
ok('…a bad address is refused', 'valid email' in signed.post('/email?slug=fu-new', data={'to': 'nope', 'subject': 'x', 'body': 'y'},
                                                           follow_redirects=True).text)

# The page after Create trial: their login by email, at a click
from app import mailer as _ml
_real_send, _mails = _ml.send, []
_ml.send = lambda to, subject, text_, **kw: (_mails.append((to, subject, text_, kw)), True)[1]
try:
    _r = signed.post('/trials', data={'slug': 'mail-login', 'days': '7', 'name': 'Rijal Shah', 'company': 'Creative & Co',
                                      'phone': '919800000077', 'email': 'rijal@creative.example'})
    _pw = _h.unescape(re.search(r'name="password" value="([^"]+)"', _r.text).group(1))
    _d = {'to': 'rijal@creative.example', 'username': 'admin', 'password': _pw, 'name': 'Rijal Shah', 'company': 'Creative & Co', 'phone': '919800000077'}
    ok('after Create trial: a button to email their login, to the address on the form; nothing sent by itself', 'Email their login' in _r.text
       and 'name="to" value="rijal@creative.example"' in _r.text and not _mails)
    _r2 = signed.post('/trials/mail-login/email-login', data=_d)
    _to, _sub, _txt, _kw = _mails[-1]
    ok('…the email has their app, username, password and trial end, and no copy is kept in hello@', _to == 'rijal@creative.example'
       and _pw in _txt and 'https://mail-login.quote-room.test/login?u=admin' in _txt and 'Hello Rijal' in _txt
       and 'for Creative & Co' in _txt and '{' not in _sub + _txt and _kw.get('bcc') is None and 'Open your app' in _kw['html'])
    ok('…the page comes back with the login and WhatsApp still there', 'Emailed to rijal@creative.example' in _r2.text
       and _pw in _h.unescape(_r2.text) and '919800000077' in _r2.text and 'Send again' in _r2.text)
    with app.app_context():
        _row = db.session.execute(text("SELECT * FROM public.console_emails WHERE slug = 'mail-login'")).mappings().all()
        _aud = db.session.execute(text("SELECT detail FROM public.console_audit WHERE action = 'trial_login_email'")).scalar()
    ok('…kept on the trial to see if it is opened; the password is in neither that nor Activity', len(_row) == 1
       and _pw not in str(_row) and _pw not in _aud and 'rijal@' not in _aud)
    _r3 = signed.post('/trials/mail-login/email-login', data=dict(_d, to='nope'))
    ok('…a bad address: nothing sent, the login is still on the page', len(_mails) == 1 and 'valid email' in _r3.text and _pw in _h.unescape(_r3.text))
    _r4 = signed.post('/trials/mail-login/reset-password', data={})
    ok('New password for a trial: WhatsApp and Email this message, to the address in its Settings', 'Email this message' in _r4.text
       and 'value="rijal@creative.example"' in _r4.text and '/trials/mail-login/email-message' in _r4.text and '919800000077' in _r4.text)
    _r5 = signed.post('/trials/mail-login/email-message', data={'to': 'rijal@creative.example', 'kind': 'password', 'body': 'Hi! Password: abc-123'})
    ok('…sent with no copy to hello@', _r5.get_json()['ok'] and len(_mails) == 2 and _mails[1][3].get('bcc') is None and 'abc-123' in _mails[1][2])
    _mails.pop()
    ok('…only signed in', anon.post('/trials/mail-login/email-login', data=_d).status_code == 302 and len(_mails) == 1)
finally:
    _ml.send = _real_send
    with app.app_context():
        _ops.delete_trial('mail-login')
lp = signed.get(f'/email?lead={self_id}').text
ok('Email a trial request: the set-up link again (a fresh one), to the address they gave', 'Set-up link again' in lp
   and '/start?t=' in lp and 'meera@shahstudio.example' in lp)
ok('Email anyone: a blank email', signed.get('/email').status_code == 200 and 'Email' in signed.get('/').text)
# The website's set-up email: the open image is signed; the console adds the row on the first open, /start is the click
os.environ['SIGNUP_URL'] = 'https://ops.quote-room.test'
with app.app_context():
    sent_ok = _su.email_setup_link('meera@shahstudio.example', 'Meera Shah', 'Shah Design Studio',
                                   _su.setup_url(self_id), lead_id=self_id)
setup_mail = [_em.message_from_bytes(open(f, 'rb').read()) for f in sorted(_glob.glob(_box + '/*.eml'))][-1]
_sh = _html(setup_mail)
_st = re.search(r'https://ops\.quote-room\.test/e/o/(L\d+\.[0-9a-f]+)\.gif', _sh)
ok("the website's set-up email carries a signed open image (no name or email in it)", sent_ok and bool(_st)
   and 'Meera' not in _st.group(1) and '/start?t=' in _sh)
_opens = lambda: sum(e['opens'] for e in _ems.for_lead(self_id))
with app.app_context():
    before = _opens()
anon.get(f'/e/o/L{self_id}.{"0" * 32}.gif')
with app.app_context():
    forged = _opens() - before
anon.get(f'/e/o/{_st.group(1)}.gif')
with app.app_context():
    real = _opens() - before - forged
    seen = _ems.by_lead().get(self_id, {})
ok('…a forged one is ignored; the real one shows the set-up email opened', forged == 0 and real == 1 and seen.get('opened_at'))
anon.get('/start?t=' + _su.make_token(self_id))
with app.app_context():
    seen = _ems.by_lead().get(self_id, {})
ok('…and opening the set-up link counts as the click', bool(seen.get('clicked_at')))
fp = signed.get('/follow-ups').text
ok('Follow-ups shows how many set-up emails are opened, and the emails sent from here', 'Set-up link email' in fp
   and 'Sent from here' in fp)
# ── Messages: every draft and email text, editable ──
mp = signed.get('/messages').text
ok('Messages: every draft and email listed by group, with its placeholders', 'Follow-ups' in mp and 'Automatic emails' in mp
   and 'Payment received (with the receipt)' in mp and 'Trial is ready (login)' in mp and '{receipt_no}' in mp)
r = signed.post('/messages/fu_signin', data={'subject': 'Your {product} login', 'body': 'Hey {name}, here is {url} again.'},
                follow_redirects=True)
ep2 = signed.get('/email?slug=fu-new').text
ok('an edited follow-up is used: the WhatsApp draft and the email (with its subject)', 'Saved' in r.text
   and 'Hey {name}, here is https://fu-new.quote-room.test again.' in _h.unescape(ep2) and 'Your QuoteRoom login' in _h.unescape(ep2)
   and 'Hey {name}, here is https://fu-new.quote-room.test again.' in _h.unescape(signed.get('/trials/fu-new').text))
r = signed.post('/messages/fu_signin', data={'subject': 'x', 'body': 'Hi {nmae}'}, follow_redirects=True)
ok('a misspelt placeholder isn\'t saved', 'isn' in r.text and '{nmae}' in _h.unescape(r.text)
   and 'Hey {name}' in _h.unescape(signed.get('/messages').text))
signed.post('/messages/stage_signin', data={'subject': 'Welcome aboard', 'body': '{hello}, open {url} today.'})
with app.app_context(), db.engine.begin() as conn:
    conn.execute(text("DELETE FROM public.plan_reminders WHERE slug = 'fu-new'"))
with app.app_context(), app.test_request_context():
    _tr, _ = _followup_trials()
    _fu.send_stage_emails([t for t in _tr if t['slug'] == 'fu-new'])
_last = [_em.message_from_bytes(open(f, 'rb').read()) for f in sorted(_glob.glob(_box + '/*.eml'))][-1]
ok('an edited automatic email is what goes out', _last['Subject'] == 'Welcome aboard'
   and 'open https://fu-new.quote-room.test today.' in next(p_ for p_ in _last.walk() if p_.get_content_type() == 'text/plain')
       .get_payload(decode=True).decode())
signed.post('/messages/fu_signin/reset'); signed.post('/messages/stage_signin/reset')
ok('Reset: back to the original wording', 'just checking you got the login' in _h.unescape(signed.get('/email?slug=fu-new').text).lower())
os.environ.pop('SIGNUP_URL', None)
os.environ.pop('MAIL_OUTBOX_DIR', None)
with app.app_context():
    for sl in ('fu-new', 'fu-set', 'fu-end'):
        _ops.delete_trial(sl)

# ── 30 days after a trial ended (its deletion date), or once deleted, they can start a new one ──
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    old_id = conn.execute(Lead.__table__.insert().values(name='Old Firm', phone='919811100091', business_type='interiors',
                          company_name='Old Firm', created_at=datetime.utcnow() - _td(days=45))).inserted_primary_key[0]
with app.app_context():
    _ops.create_trial('old-firm', 'admin', 'old-pass-1234', 7)
    _link_lead(old_id, 'trial', 'old-firm')
    with tenancy.tenant_context('old-firm'):
        _pl.save_plan('trial', _pl.today() - _td(days=38), _pl.today() - _td(days=31))
        db.session.commit()
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    back_id = conn.execute(Lead.__table__.insert().values(name='Old Firm Again', phone='919811100091', business_type='interiors',
                           company_name='Old Firm Again', created_at=datetime.utcnow())).inserted_primary_key[0]
r = anon.get('/start?t=' + _su.make_token(back_id))
ok('a trial that ended over 30 days ago (past its deletion date) no longer counts: they can start a new one',
   'name="password"' in r.text and 'Old Firm Again' in r.text and 'already had a free trial' not in _h.unescape(r.text))
with app.app_context():
    with tenancy.tenant_context('old-firm'):
        _pl.save_plan('trial', _pl.today() - _td(days=20), _pl.today() - _td(days=13))
        db.session.commit()
r = anon.get('/start?t=' + _su.make_token(back_id))
ok('…but one that ended 13 days ago still does', 'already had a free trial' in _h.unescape(r.text)
   and 'old-firm.quote-room.test' in r.text)
with app.app_context():
    _ops.delete_trial('old-firm')

# ── Pricing: plans and prices from the console (no code change), copied to the website ──
_pp = signed.get('/pricing').text
ok('Pricing page: every plan with its switch and price (monthly ₹599 and 12 months ₹5,999 on at first)',
   'name="price_1m" value="599"' in _pp and 'name="price_1y" value="5999"' in _pp and 'name="on_3m"' in _pp
   and re.search(r'name="on_1y" value="1"\s+checked', _pp) and 'href="/pricing"' in signed.get('/').text)
_form = {f'price_{k}': str(v) for k, v in (('1m', 649), ('3m', 1799), ('6m', 3499), ('1y', 6499), ('1m_ai', 799),
                                           ('3m_ai', 2199), ('6m_ai', 4299), ('1y_ai', 7999))}
_form.update(on_1m='1', on_6m='1', on_1y='1', on_1m_ai='1', on_1y_ai='1', addon='129')
signed.post('/pricing', data=_form)
with app.app_context():
    from app import pricing as _pr, platform_switch as _ps, subscription as _sb
    _ps.forget(_pr.KEY)
    with tenancy.tenant_context('shah-studio'):
        _live = (_pr.prices(), _pr.offered(), _sb.prices()['1y'])
with le.connect() as conn:
    _web = conn.execute(text("SELECT value FROM app_settings WHERE key = 'pricing'")).scalar()
ok('saved: the apps get the new prices and plans (6 months on, 3 months off), the website its copy, audited',
   _live[0]['1y'] == 6499 and _live[0]['ai40'] == 129 and _live[1] == ['1m', '6m', '1y', '1m_ai', '1y_ai']
   and _live[2] == 6499 and _web and '"6m": {"price": 3499, "on": true}' in _web
   and 'pricing' in signed.get('/activity').text)
_bad = signed.post('/pricing', data=dict(_form, price_1y=''), follow_redirects=True).text
ok('…a plan switched on with no price is refused, nothing changed', 'Type a price for 12 months' in _bad
   and 'name="price_1y" value=""' not in _bad)
with app.app_context(), db.engine.begin() as conn:
    conn.execute(text("DELETE FROM public.console_state WHERE key = 'pricing'"))

# Clean up the public console tables so other suites start from a clean trials database
with app.app_context(), db.engine.begin() as conn:
    for tname in ('console_audit', 'console_state', 'console_lead_links', 'signups', 'console_followups',
                  'console_trial_marks', 'plan_reminders', 'platform_payments', 'console_emails', 'console_emails_since',
                  'console_texts', 'console_appointments'):
        conn.execute(text(f'DROP TABLE IF EXISTS public.{tname}'))
    conn.execute(text('DELETE FROM public.tenants'))
