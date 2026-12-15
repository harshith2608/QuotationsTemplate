import base64, os
from sqlalchemy import text
from app import create_app, db
from app.models import Lead
ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
for k in ['DEMO_MODE', 'LEADS_PASSWORD', 'META_PIXEL_ID']: os.environ.pop(k, None)

os.environ['MARKETING_SITE'] = ''
app = create_app('development'); c = app.test_client()
ok('off on client deployments: form, page and leads all 404',
   c.get('/free-trial').status_code == 404 and c.post('/trial-request').status_code == 404 and c.get('/leads').status_code == 404)

os.environ.update(MARKETING_SITE='1', MARKETING_WHATSAPP='919876543210', META_PIXEL_ID='1234567890')
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = True   # the form must work with CSRF on
c = app.test_client()
J = {'Accept': 'application/json'}
good = {'name': '  Ravi   Kumar ', 'company_name': ' Sharma  Interiors ', 'city': ' Hyderabad ', 'email': 'ravi@sharma.example',
        'phone': '+91 98765-43210', 'business_type': 'interiors', 'utm_source': 'facebook',
        'utm_campaign': 'oct-launch', 'page': '/'}
from datetime import datetime as _dtc, timedelta as _tdc
_call_d = (_dtc.utcnow() + _tdc(hours=5, minutes=30) + _tdc(days=1)).date()
good.update(call_day=_call_d.isoformat(), call_part='evening')

t = c.get('/free-trial?utm_source=fb').text
ok('/free-trial page renders the form (no-JS / ad link)', 'data-trial-form' in t and 'value="fb"' in t and 'id="trialDialog"' not in t)

_f = c.get('/free-trial').text
ok('"Connect with us" (self-serve off) asks when to call: a day and morning / afternoon / evening',
   'When can we call you?' in _f and 'name="call_day" type="date"' in _f and _f.count('name="call_part"') == 3)
_no = c.post('/trial-request', data={k: v for k, v in good.items() if k != 'call_part'}, headers=J).get_json()
_old = c.post('/trial-request', data=dict(good, call_day='2020-01-01'), headers=J).get_json()
ok('…both needed, and a day from today on', not _no['ok'] and 'morning, afternoon or evening' in _no['errors']['call_day']
   and not _old['ok'] and 'call_day' in _old['errors'])
r = c.post('/trial-request', data=good, headers=J); d = r.get_json()
ok('valid request → ok, no WhatsApp follow-up link', r.status_code == 200 and d['ok'] and d['name'] == 'Ravi Kumar'
   and 'whatsapp_url' not in d)
ok('self-serve off (default): no "set up now" link', d.get('setup_url') is None)
with app.app_context():
    l = Lead.query.one()
    from sqlalchemy.orm import undefer as _und
    ok('stored: when to call them ("Tue 16 Dec, evening")', Lead.query.options(_und(Lead.call_time)).one().call_time
       == f"{_call_d:%a} {_call_d.day} {_call_d:%b}, evening")
    ok('stored: name tidied, phone normalised, source kept', l.name == 'Ravi Kumar' and l.phone == '919876543210'
       and l.company_name == 'Sharma Interiors' and l.city == 'Hyderabad' and l.email == 'ravi@sharma.example'
       and l.business_type == 'interiors' and l.source == 'facebook · oct-launch · /')
    raw = db.session.execute(text('select name, phone, company_name, city, email from leads')).first()
    ok('name, phone, company, city and email encrypted in the database', all(str(v).startswith('enc1:') for v in raw))

bad = c.post('/trial-request', data={'name': 'R', 'phone': '12345', 'business_type': 'other'}, headers=J)
e = bad.get_json()['errors']
ok('validation errors per field (WhatsApp number and email are required)', bad.status_code == 400
   and set(e) == {'name', 'company_name', 'city', 'phone', 'email', 'business_other', 'call_day'}
   and e['email'] == 'Please enter your email address.' and 'WhatsApp' in e['phone'])
e = c.post('/trial-request', data={'name': 'Ab', 'company_name': 'Ab Co', 'city': 'Pune', 'phone': '9876543211', 'email': 'ab@abco.example',
                                   'business_type': 'carpenter', 'call_day': good['call_day'], 'call_part': 'morning'}, headers=J).get_json()['errors']
ok('unknown business type rejected', set(e) == {'business_type'})
e = c.post('/trial-request', data=dict(good, phone='9876543212', email='not-an-email'), headers=J).get_json()['errors']
ok('a mistyped email is caught', set(e) == {'email'})
r = c.post('/trial-request', data={'name': 'Meena', 'company_name': 'Meena Kitchens', 'city': 'Chennai', 'phone': '09123456789', 'business_type': 'other',
                                   'business_other': 'Modular kitchens', 'email': 'meena@kitchens.example',
                                   'call_day': good['call_day'], 'call_part': 'afternoon'}, headers=J)
ok('"Others" with text accepted (0-prefixed number ok)', r.get_json()['ok'])
e = c.post('/trial-request', data=dict(good, phone='9876543213', email=''), headers=J).get_json()['errors']
ok('no email → asked for it', set(e) == {'email'})
for num, valid in [('98765 43210', True), ('919876543210', True), ('5876543210', False), ('98765432', False), ('+1 415 555 0100', False)]:
    from app.marketing import normalise_phone
    ok(f'phone {num!r} → {"valid" if valid else "invalid"}', bool(normalise_phone(num)) == valid)

c.post('/trial-request', data=dict(good, name='Second Try', company_name='New Name Interiors', city='Mysuru',
                                   email='second@newname.example'), headers=J)
with app.app_context():
    _same = [l for l in Lead.query.all() if l.phone == normalise_phone(good['phone'])]
    ok('same number within a day not stored twice, but the new details replace the old (the set-up page greets them)',
       Lead.query.count() == 2 and len(_same) == 1 and _same[0].name == 'Second Try'
       and _same[0].company_name == 'New Name Interiors' and _same[0].city == 'Mysuru'
       and _same[0].email == 'second@newname.example')
r = c.post('/trial-request', data=dict(good, phone='9000000001', website='http://spam'), headers=J)
with app.app_context():
    ok('honeypot: bot gets "ok" but nothing is stored', r.get_json()['ok'] and Lead.query.count() == 2)
for i in range(5):
    r = c.post('/trial-request', data=dict(good, phone=f'90000000{10+i}'), headers=J)
ok('rate limit: max 5 per visitor per hour', r.status_code == 429 and 'try again later' in r.get_json()['errors']['form'])

# No-JS form post → thank-you page with the WhatsApp button
app2 = create_app('development'); c2 = app2.test_client()
t = c2.post('/trial-request', data=dict(good, phone='9811111111'), environ_base={'REMOTE_ADDR': '10.9.9.9'}).text
ok('no-JS post → thank-you page with the live demo button, no WhatsApp button', 'Thanks, Ravi Kumar!' in t
   and 'Skip the wait' not in t and 'data-trial-wa' not in t and 'Try it now' in t and 'data-demo' in t)
t = c2.get('/').text
ok('pop-up form asks for the company name, city and email, no WhatsApp follow-up', 'name="company_name"' in t
   and 'name="city"' in t and 'name="email"' in t and 'Skip the wait' not in t)
ok('every trade it\'s for counts as a Lead; Others → LeadOther', "if (btype && btype !== 'other') track('Lead'" in t and "track('LeadOther')" in t)
ok('Lead event sends a value and INR currency (Meta asks for both)', 'leadValue: 1000.0' in t
   and "track('Lead', true, { value: T.leadValue, currency: 'INR', content_category: btype })" in t)
t = c2.post('/trial-request', data={'name': '', 'phone': ''}, environ_base={'REMOTE_ADDR': '10.9.9.8'}).text
ok('no-JS post with errors → form again with messages', 'Please enter your name.' in t and 'data-trial-form' in t)

# Leads page
ok('/leads is 404 until LEADS_PASSWORD is set', c.get('/leads').status_code == 404)
os.environ['LEADS_PASSWORD'] = 'leads-pass-123'
auth = lambda pw: {'Authorization': 'Basic ' + base64.b64encode(f'me:{pw}'.encode()).decode()}
r = c.get('/leads')
ok('/leads asks for a password', r.status_code == 401 and 'Basic' in r.headers.get('WWW-Authenticate', ''))
ok('wrong password refused', c.get('/leads', headers=auth('nope')).status_code == 401)
r = c.get('/leads', headers=auth('leads-pass-123'))
ok('right password → list with decrypted details + WhatsApp links', r.status_code == 200 and 'Ravi Kumar' in r.text
   and '+91 98765 43210' in r.text and 'Modular kitchens' in r.text and 'Sharma Interiors' in r.text and 'wa.me/919876543210' in r.text
   and r.headers.get('Cache-Control') == 'no-store' and 'fbevents' not in r.text and 'adNote' not in r.text)
ok('…with when to call them', ', evening</td>' in r.text)
r = c.get('/leads.csv', headers=auth('leads-pass-123'))
ok('CSV download', r.status_code == 200 and r.mimetype == 'text/csv' and 'Ravi Kumar' in r.text and '+919876543210' in r.text
   and 'Sharma Interiors' in r.text)
ok('CSV needs the password too', c.get('/leads.csv').status_code == 401)

# Leads survive the nightly demo reset; old leads expire
from app.seed import seed_demo
from datetime import datetime, timedelta
with app.app_context():
    n = Lead.query.count()
    seed_demo(reset=True)
    ok('nightly demo reset keeps leads', Lead.query.count() == n and n > 0)
    old = Lead.query.first(); old.created_at = datetime.utcnow() - timedelta(days=400); db.session.commit()
c3 = app.test_client()
c3.post('/trial-request', data=dict(good, phone='9822222222'), headers=J, environ_base={'REMOTE_ADDR': '10.1.1.1'})
with app.app_context():
    ok('leads older than 12 months deleted automatically', Lead.query.count() == n)

# Privacy page and cookie notice
t = c.get('/privacy').text
ok('privacy page explains the Meta Pixel, on by default and how to turn it off', 'id="cookies"' in t and 'Meta Pixel' in t and 'on by default' in t and 'Turn them off' in t
   and '_fbp' in t and 'trial form' in t and '12 months' in t)
t = c.get('/').text
ok('the footer note links to the cookies section', 'href="/privacy#cookies"' in t)
ok('the home page offers custom websites and apps, with a WhatsApp link',
   'custom websites and apps' in t and 'wa.me/919876543210?text=Hi%21%20I%27d%20like%20to%20talk%20about%20a%20custom' in t)


# Right after a deploy, before the database update adds leads.company_name: the form still works
import app.marketing as _mk
with app.app_context():
    for col in ('company_name', 'city', 'email'):
        db.session.execute(text(f'ALTER TABLE leads DROP COLUMN {col}'))
    db.session.commit()
_mk._lead_columns.clear()
c4 = app.test_client()
r = c4.post('/trial-request', data=dict(good, phone='9833333333'), headers=J, environ_base={'REMOTE_ADDR': '10.2.2.2'})
with app.app_context():
    stored = any(l.phone == '919833333333' for l in Lead.query.all())
ok('before the update: request accepted and stored (without the company, city and email)', r.status_code == 200 and r.get_json()['ok'] and stored)
r = c4.get('/leads', headers=auth('leads-pass-123'))
ok('before the update: /leads and CSV still work', r.status_code == 200 and 'Ravi Kumar' in r.text
   and c4.get('/leads.csv', headers=auth('leads-pass-123')).status_code == 200)


# Self-serve trials on: interior designers and furniture works get a signed "set up my app now" link (no personal data)
os.environ.update(AUTO_TRIALS='1', SIGNUP_URL='https://ops.quote-room.test', SIGNUP_SECRET='signup-secret')
from app import signup as _su
c5 = create_app('development').test_client()
# The console's Website sign-ups switch off (the default): no set-up link, just "we'll reach out in a few hours"
r = c5.post('/trial-request', data=dict(good, phone='9811100040', company_name='Call Me Interiors'), headers=J,
            environ_base={'REMOTE_ADDR': '10.9.0.9'}); d = r.get_json()
ft = c5.get('/free-trial').text
ok('self-serve switched off in the console: the request is taken, no set-up link, "we\'ll reach out in a few hours"',
   d['ok'] and not d.get('setup_url') and not d.get('pay_url') and "reach out to you in a few hours" in ft
   and 'Send my details' in ft and 'name="buy_mode"' not in ft)
with app.app_context():
    from app.models import AppSetting as _AS
    _AS.set(_su.SELF_SERVE_KEY, '1'); db.session.commit()
ok('self-serve on: the form doesn\'t ask when to call (they set up their app themselves)',
   'When can we call you?' not in c5.get('/free-trial').text)
r = c5.post('/trial-request', data=dict(good, phone='9811100044', company_name='Kiran Interiors'), headers=J,
            environ_base={'REMOTE_ADDR': '10.9.0.1'}); d = r.get_json()
ok('self-serve on: an interior designer gets "set up my app now" (a signed link with only the request id)',
   d['ok'] and d['setup_url'] and d['setup_url'].startswith('https://ops.quote-room.test/start?t=')
   and '9811100044' not in d['setup_url'] and 'Kiran' not in d['setup_url']
   and _su.read_token(d['setup_url'].split('t=', 1)[1].replace('%2E', '.')) is not None)
r = c5.post('/trial-request', data=dict(good, phone='9811100045', business_type='other', business_other='Tiles'), headers=J,
            environ_base={'REMOTE_ADDR': '10.9.0.2'})
ok('…"Others" set up their own app too (no waiting for us)', r.get_json()['ok'] and r.get_json()['setup_url'])
r = c5.post('/trial-request', data=dict(good, phone='9811100051', business_type='upvc'), headers=J,
            environ_base={'REMOTE_ADDR': '10.9.0.8'})
ok('…uPVC, glass and kitchen firms set up their own app too', r.get_json()['ok'] and r.get_json()['setup_url']
   and all(f'value="{v}"' in c5.get('/free-trial').text for v in ('kitchens', 'upvc', 'glass'))
   and 'uPVC windows &amp; doors' in c5.get('/free-trial').text)
r = c5.post('/trial-request', data=dict(good, phone='9811100046'), environ_base={'REMOTE_ADDR': '10.9.0.3'})
ok('…and without JavaScript: straight on to the set-up page (no "request received" stop)',
   r.status_code == 302 and '/start?t=' in r.headers['Location'])

# With email set up, the link goes to their email instead (proves the address is theirs)
import glob, tempfile, email as _email
box = tempfile.mkdtemp()
os.environ['MAIL_OUTBOX_DIR'] = box
r = c5.post('/trial-request', data=dict(good, phone='9811100047', email='kiran@kiraninteriors.example'), headers=J,
            environ_base={'REMOTE_ADDR': '10.9.0.4'}); d = r.get_json()
from email import policy as _policy
mails = [_email.message_from_bytes(open(f, 'rb').read(), policy=_policy.default) for f in sorted(glob.glob(box + '/*.eml'))]
ok('email set up: the set-up link is shown straight away, and a copy emailed (the page says where)', d['ok']
   and d['setup_url'] and d['setup_url'].startswith('https://ops.quote-room.test/start?t=')
   and d['emailed_to'] == 'ki***@kiraninteriors.example' and len(mails) == 1
   and mails[0]['To'] == 'kiran@kiraninteriors.example' and mails[0]['Subject'] == 'Set up your QuoteRoom app'
   and 'https://ops.quote-room.test/start?t=' in mails[0].get_body(('plain',)).get_content()
   and '/e/o/L' in mails[0].get_body(('html',)).get_content())        # the open image (app/emails.py)
ok('…with a hidden copy to hello@ (app emails don\'t show in the mailbox\'s Sent folder)',
   mails[0]['Bcc'] == 'hello@quote-room.co.in')
r = c5.post('/trial-request', data=dict(good, phone='9811100048', email='x@kiraninteriors.example'),
            environ_base={'REMOTE_ADDR': '10.9.0.5'})
ok('…and without JavaScript: straight on to set up, the email copy sent too', r.status_code == 302
   and '/start?t=' in r.headers['Location'] and len(glob.glob(box + '/*.eml')) == 2)
# Self-serve off (we call them): a thank-you email asking for a time for a demo (app/request_email.py), sent by the
# page's follow-up call so the form isn't kept waiting; words from the console (the website's copy)
from app import request_email as _rm
import json as _json
with app.app_context():
    _AS.set(_su.SELF_SERVE_KEY, '0'); db.session.commit()
before = len(glob.glob(box + '/*.eml'))
r = c5.post('/trial-request', data=dict(good, name='Meera Shah', phone='9811100070', company_name='Shah Studio',
                                        email='meera@shahstudio.example'), headers=J, environ_base={'REMOTE_ADDR': '10.9.1.1'})
d = r.get_json()
ok('self-serve off: no set-up link; the email goes with the page\'s follow-up call (or with the request)', d['ok']
   and not d.get('setup_url') and (bool(d.get('after')) == (len(glob.glob(box + '/*.eml')) == before)))
if d.get('after'):
    c5.post('/trial-request/after', data={'t': d['after']})
    c5.post('/trial-request/after', data={'t': d['after']})      # twice: sent once
new = sorted(glob.glob(box + '/*.eml'))[before:]
m = _email.message_from_bytes(open(new[-1], 'rb').read(), policy=_policy.default) if new else None
body = m.get_body(('plain',)).get_content() if m else ''
page = m.get_body(('html',)).get_content() if m else ''
ok('…the thank-you email: to them, once, their first name and company, asking for a time for a Google Meet', len(new) == 1
   and m['To'] == 'meera@shahstudio.example' and m['Subject'] == 'Thank you for your interest in QuoteRoom'
   and 'Hi Meera,' in body and 'Shah Studio' in body and 'Google Meet' in body and m['Bcc'] == 'hello@quote-room.co.in')
ok('…designed: the website\'s pine header, the yellow line, a "Reply with a time" button that opens a reply',
   '#1f4d3f' in page and '#f2b705' in page and 'Reply with a time' in page and 'mailto:hello@quote-room.co.in' in page
   and 'Hi Meera,' in page)
with app.app_context():
    _AS.set(_rm.KEY, _json.dumps({'on': True, 'subject': 'Hello {name} from QuoteRoom', 'heading': '',
                                  'body': 'Dear {name}, thanks for {company}. Reply with a time.'})); db.session.commit()
r = c5.post('/trial-request', data=dict(good, name='Arjun Rao', phone='9811100071', company_name='Rao Homes',
                                        email='arjun@raohomes.example'), environ_base={'REMOTE_ADDR': '10.9.1.2'})
new = sorted(glob.glob(box + '/*.eml'))[before + 1:]
m = _email.message_from_bytes(open(new[-1], 'rb').read(), policy=_policy.default) if new else None
ok('the console\'s own words (and without JavaScript, sent with the request)', r.status_code == 200 and len(new) == 1
   and m['Subject'] == 'Hello Arjun from QuoteRoom' and 'Dear Arjun, thanks for Rao Homes.' in m.get_body(('plain',)).get_content())
with app.app_context():
    _AS.set(_rm.KEY, _json.dumps({'on': False})); db.session.commit()
n0 = len(glob.glob(box + '/*.eml'))
c5.post('/trial-request', data=dict(good, phone='9811100072', email='off@off.example'), environ_base={'REMOTE_ADDR': '10.9.1.3'})
ok('switched off in the console: no email', len(glob.glob(box + '/*.eml')) == n0)
with app.app_context():
    _AS.set(_rm.KEY, ''); _AS.set(_su.SELF_SERVE_KEY, '1'); db.session.commit()
ok('the form\'s fields: cleaned, empty ones back to the defaults', _rm.clean({'subject': '  ', 'body': '', 'on': '1'})
   == dict(_rm.DEFAULTS, heading=''))
# Buying a plan on the website: the plan buttons open the same form, then straight on to set up and pay (any business,
# and the link is shown, not emailed: Razorpay checks the payer)
lp = c5.get('/').text
ok('plan buttons: the same form for that plan (no WhatsApp)', 'data-plan="1m"' in lp and 'data-plan="1y"' in lp
   and '/free-trial?plan=1y' in lp and 'interested%20in%20the' not in lp and 'Continue to payment' in lp)
t = c5.get('/free-trial?plan=1y').text
ok('/free-trial?plan=1y (no JavaScript): the 12-month plan and "Continue to payment"', '12-month plan · ₹5,999' in t
   and 'name="plan" value="1y"' in t and 'Continue to payment' in t)
r = c5.post('/trial-request', data=dict(good, phone='9811100049', business_type='other', business_other='Kitchens', plan='1y'),
            headers=J, environ_base={'REMOTE_ADDR': '10.9.0.6'}); d = r.get_json()
ok('…submitted: on to /start for that plan (even "Others"; shown, not emailed)', d['ok'] and d['pay_url']
   and d['pay_url'].startswith('https://ops.quote-room.test/start?t=') and d['pay_url'].endswith('&plan=1y'))
r = c5.post('/trial-request', data=dict(good, phone='9811100050', plan='1m'), environ_base={'REMOTE_ADDR': '10.9.0.7'})
ok('…without JavaScript: redirected there (the monthly plan too)', r.status_code == 302
   and r.headers['Location'].endswith('&plan=1m'))
with app.app_context():
    ok('…the request notes the plan they\'re buying', any('buying 1m' in (l.source or '') for l in Lead.query.all()))
ok('pricing: monthly ₹599 (a month at a time, or autopay), 12 months ₹5,999 with 2 months free; no 6-month plan',
   '₹599' in lp and '₹5,999' in lp and '2 months free' in lp and 'one month' in lp and 'autopay' in lp.lower()
   and '₹4,999' not in lp)
# Prices from the console's Pricing (a copy in the website's own database): no code change
import json as _json
from app.models import AppSetting as _AS
from app import pricing as _pr
with app.app_context():
    _AS.set(_pr.KEY, _json.dumps({'plans': {'1m': {'price': 699, 'on': False}, '6m': {'price': 2999, 'on': True},
                                            '1y': {'price': 4999, 'on': True}}, 'addon': 149}))
    db.session.commit()
lp2 = c5.get('/').text
t2 = c5.get('/free-trial?plan=1m').text
r = c5.post('/trial-request', data=dict(good, phone='9811100060', plan='1m'), headers=J, environ_base={'REMOTE_ADDR': '10.9.0.9'})
ok('the console\'s prices: 6 months ₹2,999 and 12 months ₹4,999 shown, monthly switched off (not shown, not buyable)',
   '₹2,999' in lp2 and '₹4,999' in lp2 and 'data-plan="6m"' in lp2 and 'data-plan="1m"' not in lp2
   and '₹5,999' not in lp2 and 'Monthly plan · ' not in t2 and not (r.get_json() or {}).get('pay_url'))
with app.app_context():
    ok('…and what they work out to (without a monthly plan, no "Save" or "months free")',
       _pr.per_month('6m') == 500 and _pr.prices()['ai40'] == 149 and 'Save ₹' not in lp2 and 'months free' not in lp2)
    _AS.set(_pr.KEY, ''); db.session.commit()
ok('…and back to the defaults when nothing is saved', '₹5,999' in c5.get('/').text)
data, errs = _pr.validate({'price_1m': '599', 'on_1m': '1', 'price_1y': '5,999', 'on_1y': '1', 'addon': '99'})
ok('Pricing form: "5,999" is read as 5999; 12 months is 2 months free against ₹599', not errs and data['plans']['1y']['price'] == 5999
   and _pr.badge('1y', data) == '2 months free' and _pr.saving('1y', data) == 1189)
_, errs = _pr.validate({'price_1y': '', 'on_1y': '1', 'addon': '99'})
_, errs2 = _pr.validate({'price_1m_ai': '749', 'on_1m_ai': '1', 'addon': '99'})
ok('…a plan switched on needs a price, and one plan without AI must stay on', any('12 months' in e for e in errs)
   and any('at least one plan without AI' in e for e in errs2))
os.environ.pop('MAIL_OUTBOX_DIR', None)
lp = c5.get('/').text
ok('"Book a call with us": a band before the pricing and a line under it, to the console\'s booking page',
   lp.count('href="https://ops.quote-room.test/call"') >= 2 and 'Rather see it with someone?' in lp
   and lp.index('Rather see it with someone?') < lp.index('id="pricing"') and 'Not sure which plan?' in lp)
for k in ('AUTO_TRIALS', 'SIGNUP_URL', 'SIGNUP_SECRET'):
    os.environ.pop(k, None)
lp = create_app('development').test_client().get('/').text
ok('self-serve off: the plan buttons still open WhatsApp', 'interested%20in%20the' in lp and 'data-plan=' not in lp)

ok('…and none without the console link (SIGNUP_URL)', 'Rather see it with someone?' not in create_app('development').test_client().get('/').text)

# ── Telegram: a "📝 Trial request" alert for each new request (a repeat from the same number: none) ──
from app import notify as _nt
_tg = []
_nt.send = lambda title, lines=(), phone='', console_path='', chat_id=None: _tg.append((title, list(lines), phone, console_path)) or True
_ct = create_app('development').test_client()
_ct.post('/trial-request', data=dict(good, phone='9811100088', company_name='Alert Studio'), headers=J,
         environ_base={'REMOTE_ADDR': '10.9.1.1'})
_ct.post('/trial-request', data=dict(good, phone='9811100088', company_name='Alert Studio'), headers=J,
         environ_base={'REMOTE_ADDR': '10.9.1.2'})
ok('a new trial request alerts you on Telegram (app not set up yet, phone, console link); a repeat doesn\'t',
   len(_tg) == 1 and _tg[0][0] == '📝 Trial request: Alert Studio' and 'App not set up yet' in _tg[0][1][0]
   and _tg[0][2] == '919811100088' and _tg[0][3] == '/#newRequests')

# Where the ad ran: Instagram's own browser says so (Meta's ad link says "facebook" for both)
from app.marketing import _ad_source
with app.test_request_context(headers={'User-Agent': 'Mozilla/5.0 (iPhone) Instagram 312.0.0'}):
    ig = _ad_source('facebook')
with app.test_request_context(headers={'User-Agent': 'Mozilla/5.0 (Linux; Android) [FBAN/EMA;FBAV/400.0]'}):
    fb = _ad_source('')
with app.test_request_context(headers={'User-Agent': 'Mozilla/5.0 (Windows) Chrome/130'}):
    other = _ad_source('google')
ok('lead source: Instagram app → instagram, Facebook app → facebook, others as the link says',
   ig == 'instagram' and fb == 'facebook' and other == 'google')

# /ready: on the way from the set-up page to the new app (the pixel's CompleteRegistration), only to an app's sign-in
rc = app.test_client()
ready_ok = rc.get('/ready?to=' + 'https%3A%2F%2Fnest-grain.quote-room.co.in%2Flogin%3Fu%3Dadmin&k=trial',
              headers={'Host': 'www.quote-room.co.in'})
ok('/ready: an app\'s sign-in page → the hand-off page (CompleteRegistration in the page script)',
   ready_ok.status_code == 200 and 'data-ready-to="https://nest-grain.quote-room.co.in/login?u=admin"' in ready_ok.text
   and 'CompleteRegistration' in ready_ok.text)
qa = rc.get('/ready?to=' + 'https%3A%2F%2Fnest-grain.qa.quote-room.co.in%2Flogin', headers={'Host': 'www.quote-room.co.in'})
ok('/ready: a QA app is allowed too', qa.status_code == 200)
bad = ['https://evil.com/login', 'http://nest-grain.quote-room.co.in/login', 'https://nest-grain.quote-room.co.in/admin',
       'https://a.b.quote-room.co.in/login', 'https://x@evil.com/login', 'https://quote-room.co.in.evil.com/login', '']
from urllib.parse import quote as _q
ok('/ready: anything else goes to the home page, never elsewhere',
   all(rc.get('/ready?to=' + _q(u, safe=''), headers={'Host': 'www.quote-room.co.in'}).status_code == 302 for u in bad))

# Self-serve on: the alert and set-up email aren't waited for; the page's script asks for them (once only)
os.environ.update(SIGNUP_SECRET='test-signup-secret', SIGNUP_URL='https://ops.example', AUTO_TRIALS='1')
with app.app_context():                       # (the columns an earlier check dropped: the database as it is now)
    have = {c['name'] for c in __import__('sqlalchemy').inspect(db.session.connection()).get_columns('leads')}
    for col in ('company_name', 'city', 'email'):
        if col not in have:
            db.session.execute(text(f'ALTER TABLE leads ADD COLUMN {col} TEXT'))
    db.session.commit()
_mk._lead_columns.clear()
from app import notify as _notify, marketing as _mk
sent = []
_real_send = _notify.send
_notify.send = lambda title, lines=(), **k: sent.append(title) or True
try:
    r = c.post('/trial-request', data=dict(good, phone='9876543299', email='fast@example.com', company_name='Fast Co'),
               headers=J, environ_base={'REMOTE_ADDR': '10.77.0.1'}).get_json()
    ok('self-serve: the reply comes before the alert (a link to send it after), with the set-up link',
       r['ok'] and (r.get('setup_url') or '').startswith('https://ops.example/start?t=') and r.get('after') and not sent)
    a1 = c.post('/trial-request/after', data={'t': r['after']})
    a2 = c.post('/trial-request/after', data={'t': r['after']})
    a3 = c.post('/trial-request/after', data={'t': 'forged.123.abc'})
    ok('/trial-request/after: sends the alert once, never twice, nothing for a bad link',
       a1.status_code == 204 and a2.status_code == 204 and a3.status_code == 204
       and sent == ['📝 Trial request: Fast Co'])
    nojs = c.post('/trial-request', data=dict(good, phone='9876543298', email='slow@example.com', company_name='Slow Co'),
                  environ_base={'REMOTE_ADDR': '10.77.0.2'})
    ok('without the script: still sent on the spot, then on to set-up', nojs.status_code == 302
       and 'Slow Co' in ' '.join(sent))
finally:
    _notify.send = _real_send
    for k in ('SIGNUP_SECRET', 'SIGNUP_URL', 'AUTO_TRIALS'):
        os.environ.pop(k, None)
