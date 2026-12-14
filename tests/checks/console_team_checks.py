"""Console team (app/console_team.py): the owner adds a member with their own sign-in details; the member signs in with
username and password (no code) and sees only Requests (follow-ups, set up a trial up to 14 days); the owner
switches them off or gives new details, which signs them out. Activity shows who did what."""
import os, re, tempfile, time
from datetime import datetime, timedelta
from html import unescape
from sqlalchemy import create_engine, text
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
SECRET = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
LEADS_KEY = Fernet.generate_key().decode()
leads_db = os.path.join(os.environ.get('TEST_OUTPUT_DIR') or tempfile.mkdtemp(), 'team_leads.db')
os.environ.update(CONSOLE_MODE='1', TENANT_BASE_DOMAIN='quote-room.test',
                  CONSOLE_PASSWORD_HASH=generate_password_hash('console-pass-123', method='pbkdf2:sha256'),
                  CONSOLE_TOTP_SECRET=SECRET, LEADS_DATABASE_URL=f'sqlite:///{leads_db}', LEADS_DATA_ENCRYPTION_KEY=LEADS_KEY,
                  DATA_ENCRYPTION_KEY=Fernet.generate_key().decode())       # the console has the trials key
for k in ['TENANT_MODE', 'DEMO_MODE', 'MARKETING_SITE']: os.environ.pop(k, None)

from app import create_app, db, crypto
from app.console import totp_code
from app.models import Lead

le = create_engine(f'sqlite:///{leads_db}')
Lead.__table__.create(le, checkfirst=True)
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(name='Ravi Kumar', phone='919876543210', business_type='interiors',
                 company_name='Kumar Woodcraft', city='Vijayawada', email='ravi@kumarwood.example', source='facebook',
                 created_at=datetime.utcnow())])
with le.connect() as conn:
    lead_id = conn.execute(text('SELECT id FROM leads')).scalar()

app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
owner = app.test_client()
r = owner.post('/login', data={'password': 'console-pass-123', 'code': totp_code(SECRET, int(time.time() // 30))})
ok('owner signs in as before (no username)', r.status_code == 302 and r.headers['Location'].endswith('/'))
ok('owner: Requests and Team in the menu', '/requests' in owner.get('/').text and '/team' in owner.get('/').text)
sc = owner.get('/calls').text
ok('Sales calls: a new request (no trial yet) at the top, above the trials, with the quick answers open',
   'New trial requests' in sc and 'Kumar Woodcraft' in sc and sc.index('Kumar Woodcraft') < sc.index('<h2 id="trials"')
   and '<details class="card call-answers" open' in sc and 'tel:+919876543210' in sc)
r = owner.post(f'/requests/{lead_id}/follow-up', data={'status': 'no_answer', 'note': 'rang twice',
                                                         'next_on': (datetime.utcnow() + timedelta(hours=5, minutes=30)).date().isoformat(),
                                                         'next': f'/calls#lead-{lead_id}'})
ok('…saving how the call went there comes back to Sales calls', r.status_code == 302 and r.headers['Location'].endswith(f'/calls#lead-{lead_id}'))
ok('…an outside address is never followed', owner.post(f'/requests/{lead_id}/follow-up', data={'status': 'no_answer', 'next': '//evil.example',
   'next_on': (datetime.utcnow() + timedelta(hours=5, minutes=30)).date().isoformat()})
   .headers['Location'].split('#')[0].endswith('/requests?view=due'))
r = owner.post(f'/leads/{lead_id}/dismiss', data={'next': '/calls'})
sc = owner.get('/calls').text
ok('Remove: off Sales calls (back there), under Not interested, Interested again brings it back',
   r.headers['Location'].endswith('/calls') and 'Kumar Woodcraft' not in sc.split('<h2 id="trials"')[0]
   and 'Kumar Woodcraft' in owner.get('/requests?view=closed').text)
owner.post(f'/leads/{lead_id}/restore', data={'next': '/requests'})
ok('…restored: due again', 'Kumar Woodcraft' in owner.get('/calls').text and '>Remove</button>' in owner.get('/calls').text)
sc = owner.get('/calls').text
ok('Sales calls: the quick answers first, then the new requests', sc.index('call-answers') < sc.index('id="new-requests"'))
with crypto.using_key(LEADS_KEY), le.begin() as conn:       # 12 newer requests: the newest first, 10 a page
    conn.execute(Lead.__table__.insert(), [dict(name=f'Newer {i}', phone=f'9198765000{i:02d}', business_type='interiors',
                 company_name=f'Newer Firm {i:02d}', created_at=datetime.utcnow() + timedelta(minutes=i)) for i in range(12)])
sc = owner.get('/calls').text.split('<h2 id="trials"')[0]
ok('…the newest request first, 10 a page', sc.index('Newer Firm 11') < sc.index('Newer Firm 10')
   and 'Kumar Woodcraft' not in sc and 'Page 1 of 2' in sc and 'rp=2' in sc)
sc2 = owner.get('/calls?rp=2').text.split('<h2 id="trials"')[0]
ok('…older ones on the next page', 'Kumar Woodcraft' in sc2 and 'Newer Firm 11' not in sc2)
from app import console as _console
with app.test_request_context('/calls'):
    due, _ = _console._due_requests([{'phone': '919876543210', 'contact': {'email': 'NEWER@x.example'}}])
    ok('a request from someone who already has a trial (same phone) is left out',
       all(l['company_name'] != 'Kumar Woodcraft' for l in due) and len(due) == 12)
with le.begin() as conn:
    conn.execute(text("DELETE FROM leads WHERE name LIKE 'Newer %'"))

from app import console_team
with app.app_context():
    known = {r.endpoint for r in app.url_map.iter_rules()}
ok('every permission names real console pages', all(e in known for p in console_team.PERMS for e in p[4])
   and console_team.OWNER_ONLY <= known)
r = owner.post('/team', data={'name': 'Ravi Partner', 'username': 'ravi',
                              'perm': ['requests', 'requests_trial', 'customers_see'], 'max_trial_days': '14'})
page = unescape(r.text)
pw = re.search(r'Password: <span class="secret">([^<]+)</span>', page)
ok('owner adds a member: a password shown once', r.status_code == 200 and pw and 'Authenticator' not in page)
ok('…the list shows them; the details aren\'t shown again', 'ravi' in owner.get('/team').text
   and pw.group(1) not in owner.get('/team').text)
ok('…a bad or taken username refused', 'taken' in unescape(owner.post('/team', data={'name': 'X', 'username': 'ravi', 'perm': 'requests'}, follow_redirects=True).text)
   and 'Username:' in unescape(owner.post('/team', data={'name': 'X', 'username': 'A b', 'perm': 'requests'}, follow_redirects=True).text)
   and 'Tick at least one' in unescape(owner.post('/team', data={'name': 'X', 'username': 'xyz'}, follow_redirects=True).text))
with app.app_context():
    stored = db.session.execute(text("SELECT password_hash FROM public.console_members WHERE username = 'ravi'")).scalar()
ok('…password stored hashed', pw.group(1) not in stored and stored.startswith(('pbkdf2', 'scrypt')))

mem = app.test_client()
r = mem.post('/login', data={'username': 'ravi', 'password': 'wrong'})
ok('member: wrong password refused', 'Wrong username or password' in r.text)
ok('…an unknown username refused', 'Wrong username or password' in app.test_client().post('/login', data={'username': 'nobody', 'password': pw.group(1)}).text)
r = mem.post('/login', data={'username': 'ravi', 'password': pw.group(1)})
ok('member: username + password (no code) → Requests', r.status_code == 302 and r.headers['Location'].endswith('/requests'))
ok('…the owner still needs the code', 'Wrong password or code' in app.test_client().post('/login', data={'password': 'console-pass-123'}).text)

t = mem.get('/requests').text
ok('member sees the requests: name, phone, Call and WhatsApp, set up a trial', 'Kumar Woodcraft' in t and 'tel:+919876543210' in t
   and 'wa.me/919876543210' in t and 'Set up their trial' in t)
ok('…and only what was ticked in the menu (Requests, Customers; no Trials, Payments)', '>Payments<' not in t
   and '>Customers<' in t and '>Trials<' not in t and 'facebook' not in t)
ok('…sees the paying customers', mem.get('/customers').status_code == 200)
blocked = ['/', '/payments', '/team', '/pricing', '/activity', '/features', '/partners', '/follow-ups',
           '/usage', '/messages', '/calls']
ok('…every other page sends them back to Requests', all(mem.get(u).status_code == 302
   and mem.get(u).headers['Location'].endswith('/requests') for u in blocked))
ok('…the page hides what they can\'t open', '"^/payments$"' in t and 'replaceWith' in t)
ok('…and can\'t post to owner actions', mem.post('/team', data={'name': 'Y', 'username': 'yyy'}).headers['Location'].endswith('/requests')
   and mem.post('/features/self-serve', data={'on': '1'}).headers['Location'].endswith('/requests'))

tomorrow = (datetime.utcnow() + timedelta(days=1, hours=6)).date().isoformat()
r = mem.post(f'/requests/{lead_id}/follow-up', data={'status': 'demo_booked', 'next_on': tomorrow, 'note': 'Demo Saturday 11 am'})
t = mem.get('/requests?view=open').text
ok('member notes a follow-up: status, note, next call; it moves to In progress', r.status_code == 302
   and 'Demo booked' in t and 'Demo Saturday 11 am' in t and 'ravi' in t)
ok('…not due today, so not under Follow up today', 'Kumar Woodcraft' not in mem.get('/requests?view=due').text)
ok('…a made-up status refused', 'Not saved' in unescape(mem.post(f'/requests/{lead_id}/follow-up', data={'status': 'x'},
                                                             follow_redirects=True).text))

r = mem.post('/trials', data={'lead_id': lead_id, 'name': 'Ravi Kumar', 'phone': '919876543210', 'company': 'Kumar Woodcraft',
                              'slug': 'kumar-wood', 'days': '60', 'business_type': 'interiors'})
ok('member sets up the trial after the demo (capped at 14 days)', r.status_code == 200 and 'kumar-wood' in r.text)
with app.app_context():
    a = db.session.execute(text("SELECT actor, detail FROM public.console_audit WHERE action = 'trial_create' ORDER BY id DESC")).first()
ok('…Activity: done by ravi, 14 days', a and a[0] == 'ravi' and a[1].startswith('14 days'))
ok('…the request shows Trial set up', 'Trial set up' in mem.get('/requests?view=trial').text)
ok('owner: Activity shows who', '>ravi<' in owner.get('/activity').text and '>owner<' in owner.get('/activity').text)

with app.app_context():
    mid = db.session.execute(text("SELECT id FROM public.console_members WHERE username = 'ravi'")).scalar()

# The owner changes what they can see and do: applies at once
owner.post(f'/team/{mid}/perms', data={'perm': ['trials_see', 'payments_see', 'requests_trial', 'customers_see'],
                                       'max_trial_days': '30'})
r = mem.get('/')
ok('owner ticks Trials and Payments: the member opens them now (no new sign-in)', r.status_code == 200
   and mem.get('/payments').status_code == 200 and '>Trials<' in r.text and '>Payments<' in r.text)
ok('…unticked Requests: closed to them now', mem.get('/requests').status_code == 302)
ok('…Team, database link and updates stay the owner\'s', mem.get('/team').status_code == 302
   and mem.get('/updates').status_code == 302 and mem.post('/customers/x/reveal').status_code == 302)
r = mem.post('/trials', data={'name': 'Asha', 'phone': '919800000001', 'company': 'Asha Interiors',
                              'slug': 'asha-int', 'days': '60', 'business_type': 'interiors'})
with app.app_context():
    a = db.session.execute(text("SELECT detail FROM public.console_audit WHERE action = 'trial_create' ORDER BY id DESC")).scalar()
ok('…trials up to the days the owner chose (30)', a.startswith('30 days'))
ok('…Activity notes the change', 'team perms' in owner.get('/activity').text and 'Set up trials, See trials, See customers, See payments; trials up to 30 days' in unescape(owner.get('/activity').text))
owner.post(f'/team/{mid}/perms', data={'max_trial_days': '14'})
r = mem.get('/requests', follow_redirects=True)
ok('nothing ticked: a "nothing to show yet" page, no menu', 'Nothing to show yet' in r.text and '>Requests<' not in r.text)
owner.post(f'/team/{mid}/perms', data={'perm': ['requests', 'requests_trial'], 'max_trial_days': '14'})
owner.post(f'/team/{mid}/off')
ok('owner switches them off: signed out at once, can\'t sign in', mem.get('/requests').headers['Location'].endswith('/login')
   and 'Wrong username' in app.test_client().post('/login', data={'username': 'ravi', 'password': pw.group(1)}).text)
owner.post(f'/team/{mid}/on')
r = owner.post(f'/team/{mid}/new')
pw2 = re.search(r'Password: <span class="secret">([^<]+)</span>', unescape(r.text))
ok('new password: the old one stops working', pw2 and pw2.group(1) != pw.group(1)
   and 'Wrong username' in app.test_client().post('/login', data={'username': 'ravi', 'password': pw.group(1)}).text)
owner.post(f'/team/{mid}/remove')
ok('owner removes them; their notes stay', 'ravi' not in owner.get('/team').text.split('<h2>Add someone</h2>')[0].split('<h2>Members</h2>')[1]
   and 'Demo Saturday 11 am' in owner.get('/requests?view=all').text)

# Delete ended trials (console → Features): free trials 30 days after they end, only when switched on, never one that paid
from datetime import date as _date
from app import ops, plan as plan_mod, tenancy
from app.console import delete_ended_trials, trials_to_delete
with app.app_context():
    for slug in ('kumar-wood', 'asha-int'):                  # both ended 40 days ago
        with tenancy.tenant_context(slug, ops.schema_of(slug)):
            plan_mod.save_plan('trial', _date.today() - timedelta(days=50), _date.today() - timedelta(days=40))
            db.session.commit()
    from app import subscription
    with db.engine.begin() as conn:
        conn.execute(text(subscription.DDL))
        conn.execute(text("INSERT INTO public.platform_payments (slug, plan, amount_paise, order_id, status) "
                          "VALUES ('asha-int', '1m', 49900, 'order_test_1', 'paid')"))
    due = [t['slug'] for t in trials_to_delete()]
ok('past their date: the free trial, not the one that paid', due == ['kumar-wood'])
f = owner.get('/features').text
ok('Features: "Delete ended trials" off, lists who is past their date', 'id="auto-delete"' in f and 'kumar-wood' in f
   and 'Switch on: delete them automatically' in f)
with app.app_context():
    ok('switched off: the daily job deletes nothing', delete_ended_trials() == {} and ops.schema_of('kumar-wood'))
ok('Features: "Email to new requests" with the default words', 'id="request-email"' in f
   and 'Thank you for your interest in QuoteRoom' in f and '{name}' in f)
owner.post('/features/request-email', data={'on': '1', 'subject': 'Hi {name}, thanks from QuoteRoom', 'heading': 'Welcome',
                                            'body': 'Dear {name} of {company}, reply with a time for a demo.'})
pv = owner.get('/features/request-email/preview').text
ok('…saved, and the preview shows it designed (sample name and company)', 'Dear Meera of Shah Interiors' in pv
   and '#1f4d3f' in pv and 'Welcome' in pv and 'Hi Meera, thanks from QuoteRoom' in pv
   and 'Hi {name}, thanks from QuoteRoom' in owner.get('/features').text)
ok('…a team member can\'t change it', mem.post('/features/request-email', data={'on': '0'}).status_code == 302
   and 'Hi {name}, thanks from QuoteRoom' in owner.get('/features').text)
ok('a team member can\'t switch it on', mem.post('/features/auto-delete', data={'on': '1'}).status_code == 302
   and 'Switch on: delete them automatically' in owner.get('/features').text)
owner.post('/features/auto-delete', data={'on': '1'})
with app.test_request_context('/cron/tick'):
    done = delete_ended_trials()
    left = {r['slug'] for r in tenancy.registry_rows()}
ok('switched on: the daily job deletes the ended free trial, keeps the paid one', done == {'deleted': ['kumar-wood']}
   and 'kumar-wood' not in left and 'asha-int' in left)
ok('…and notes it in Activity', 'trial auto delete' in owner.get('/activity').text)
