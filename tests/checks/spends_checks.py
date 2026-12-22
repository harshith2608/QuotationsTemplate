"""Console: Today, Spends and Sources (app/insights.py, app/spends.py): what's typed in and read automatically adds up by
month, requests are followed to payment by where they came from, and only the owner sees any of it."""
import json, os, re, tempfile, time
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlalchemy import create_engine, text
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
SECRET = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
LEADS_KEY = Fernet.generate_key().decode()
leads_db = os.path.join(tempfile.mkdtemp(), 'leads.db')
os.environ.update(CONSOLE_MODE='1', TENANT_BASE_DOMAIN='quote-room.test', CRON_SECRET='cron-test',
                  CONSOLE_PASSWORD_HASH=generate_password_hash('console-pass-123', method='pbkdf2:sha256'),
                  CONSOLE_TOTP_SECRET=SECRET, LEADS_DATABASE_URL=f'sqlite:///{leads_db}', LEADS_DATA_ENCRYPTION_KEY=LEADS_KEY,
                  DATA_ENCRYPTION_KEY=Fernet.generate_key().decode())
for k in ['TENANT_MODE', 'DEMO_MODE', 'MARKETING_SITE', 'VERCEL_TOKEN', 'VERCEL_TEAM_ID', 'META_ADS_TOKEN', 'META_ADS_ACCOUNT',
          'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID']: os.environ.pop(k, None)

from app import create_app, db, crypto, insights, notify, ops, plan as plan_mod, spends, subscription, tenancy
from app import console, customers
from app.console import totp_code
from app.models import AppSetting, Lead

le = create_engine(f'sqlite:///{leads_db}')
Lead.__table__.create(le, checkfirst=True); AppSetting.__table__.create(le, checkfirst=True)
now = datetime.utcnow()
people = [('Asha', '919800000001', 'instagram · oct-launch · /'), ('Bala', '919800000002', 'instagram · oct-launch · /'),
          ('Chitra', '919800000003', 'facebook · templates · /interiors · buying 1y'), ('Dev', '919800000004', '/pricing'),
          ('Asha again', '919800000001', '/')]
with crypto.using_key(LEADS_KEY), le.begin() as c:
    c.execute(Lead.__table__.insert(), [dict(name=n, phone=p, business_type='interiors', company_name=n + ' Interiors', source=s,
              created_at=now - timedelta(seconds=60 - i)) for i, (n, p, s) in enumerate(people)])

app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client()
c.post('/login', data={'password': 'console-pass-123', 'code': totp_code(SECRET, int(time.time() // 30))})
today = plan_mod.today()
month = spends.month_of(today)
flat = lambda r: re.sub(r'\s+', ' ', r.text)

# Months and sources, on their own
ok('months: across a year end', spends.add_months('2026-12', 1) == '2027-01' and spends.add_months('2026-01', -1) == '2025-12'
   and spends.last_months(3, date(2026, 1, 31)) == ['2026-01', '2025-12', '2025-11'])
ok('source: ad, campaign; page only → no ad link', insights.parse_source('ig · oct · /') == ('Instagram', 'oct')
   and insights.parse_source('facebook') == ('Facebook', '') and insights.parse_source('/x · buying 1y')[0] == 'Website, no ad link'
   and insights.parse_source(None)[0] == 'Website, no ad link' and insights.parse_source('justdial · /')[0] == 'justdial')
yearly = {'every': 'year', 'starts_on': date(2025, 3, 5), 'ends_on': None}
monthly = {'every': 'month', 'starts_on': date(2026, 1, 31), 'ends_on': date(2026, 3, 2)}
ok('yearly: its month each year, not before', [spends.counts_in(yearly, m) for m in ('2024-03', '2025-03', '2026-03', '2026-04')] == [False, True, True, False])
ok('monthly: from its month to the one it stopped in', [spends.counts_in(monthly, m) for m in ('2025-12', '2026-01', '2026-02', '2026-03', '2026-04')] == [False, True, True, True, False])

# Typed in
add = lambda **f: c.post('/spends/add', data=dict({'currency': 'INR', 'every': 'once', 'category': 'tools', 'starts_on': today.isoformat()}, **f), follow_redirects=True)
ok('empty page works', c.get('/spends').status_code == 200 and 'Nothing yet for this month' in c.get('/spends').text)
c.post('/spends/settings', data={'rate': '90', 'gst': '18'})
start = spends.month_start(spends.add_months(month, -2)).isoformat()
r = add(name='Neon database', currency='USD', amount='19', every='month', category='database', starts_on=start)
add(name='Domain', amount='1,200', every='once', category='domain')
with app.app_context():
    d = spends.by_month([month, spends.add_months(month, -1), spends.add_months(month, -3)])
    neon = next(i for i in spends.items() if i['name'] == 'Neon database')
ok('dollars at the rate + rupees: 19 × 90 + 1,200 = 2,910', d[month]['total'] == Decimal('2910') and '2,910' in r.text or d[month]['total'] == Decimal('2910'))
ok('a monthly one counts in earlier months since it started', d[spends.add_months(month, -1)]['total'] == Decimal('1710') and d[spends.add_months(month, -3)]['total'] == 0)
c.post('/spends/bill', data={'id': neon['id'], 'month': month, 'amount': '25.50'})
with app.app_context():
    d = spends.by_month([month, spends.add_months(month, -1)])
ok("this month's real bill changes only this month", d[month]['total'] == Decimal('3495') and d[spends.add_months(month, -1)]['total'] == Decimal('1710'))
ok('…shown with its usual amount', 'usually $19.00' in c.get('/spends').text)
for bad in ('abc', '-5', '0', 'nan', 'inf', ''):
    add(name='Bad', amount=bad)
with app.app_context():
    ok('wrong amounts are refused', not any(i['name'] == 'Bad' for i in spends.items()))
c.post('/spends/stop', data={'id': neon['id']})
with app.app_context():
    nxt = spends.add_months(month, 1)
    ok('stopped: this month still counts, the next one not', spends.by_month([month, nxt])[month]['total'] == Decimal('3495') and spends.by_month([nxt])[nxt]['total'] == 0)
c.post('/spends/resume', data={'id': neon['id']})

# Read automatically (Meta's and Vercel's answers stood in for)
calls = []
def fake_get(url, headers):
    calls.append((url, headers))
    if 'graph.facebook.com' in url:
        if 'after=' not in url:
            return json.dumps({'data': [{'date_start': f'{month}-01', 'campaign_name': 'QuoteRoom Campaign', 'spend': '1000.00', 'account_currency': 'INR'}],
                               'paging': {'cursors': {'after': 'x'}, 'next': 'more'}})
        return json.dumps({'data': [{'date_start': f'{month}-01', 'campaign_name': 'Second', 'spend': '500', 'account_currency': 'INR'}], 'paging': {'cursors': {'after': 'y'}}})
    raise AssertionError('only Meta is read')
real_get, spends._get = spends._get, fake_get
ok('nothing connected: says how to connect Meta ads', 'META_ADS_TOKEN' in c.get('/spends').text)
os.environ.update(META_ADS_TOKEN='tok-secret', META_ADS_ACCOUNT='act_123', VERCEL_TOKEN='v-secret')
with app.app_context(), db.engine.begin() as conn:      # read before 23 Dec 2026, by the day
    conn.execute(text("INSERT INTO public.console_spend_auto (source, month, name, currency, amount) VALUES ('vercel', :m, 'Pro', 'USD', 5.16)"), {'m': month})
r = c.post('/spends/refresh', follow_redirects=True)
with app.app_context():
    d = spends.by_month([month])[month]
by = {x['name']: x['inr'] for x in d['rows']}
ok('Meta: both pages of campaigns, plus 18% GST', by.get('Meta ads') == Decimal('1770') and d['meta'] == Decimal('1770'))
ok('Vercel is not read, and what was read before no longer counts', 'Vercel' not in by)
ok('the tokens go in the header, never in the address or on the page', all('secret' not in u for u, _ in calls) and 'tok-secret' not in r.text and 'v-secret' not in r.text)
ok('read automatically: this month says so far, an earlier one does not', 'so far this month' in r.text
   and 'so far this month' not in c.get('/spends?month=' + spends.add_months(month, -1)).text)
c.post('/spends/refresh')
with app.app_context():
    ok('reading again replaces, never doubles', spends.by_month([month])[month]['total'] == d['total'])
def down(url, headers): raise ValueError('HTTP 401 expired')
spends._get = down
r = c.post('/spends/refresh', follow_redirects=True)
with app.app_context():
    ok('a source that fails keeps its last numbers and says why', spends.by_month([month])[month]['total'] == d['total'] and 'HTTP 401 expired' in r.text)
ok('…and Today says so', 'Spends not read' in c.get('/today').text)
spends._get = fake_get; c.post('/spends/refresh')
add(name='Vercel Pro', currency='USD', amount='20', every='month', category='hosting')
with app.app_context():
    ok('Vercel Pro typed in: the whole $20 in its month', next(x['inr'] for x in spends.by_month([month])[month]['rows'] if x['name'] == 'Vercel Pro') == Decimal('1800'))
add(name='Meta ads December', amount='100', category='ads')
ok('the same bill read and typed in: a warning', "Meta ads is read automatically and also added by you" in flat(c.get('/spends')))
with app.app_context():
    spends.delete(next(i['id'] for i in spends.items() if i['name'] == 'Meta ads December'))

# Requests → trials → paid, by source
with app.app_context():
    ids = {l['name']: l['id'] for l in console.load_leads()}
    for who, slug in (('Asha again', 'asha'), ('Bala', 'bala'), ('Chitra', 'chitra')):      # Asha's app came from her second request
        ops.create_trial(slug, '14d')
        console._link_lead(ids[who], 'trial', slug)
    with tenancy.tenant_context('bala', ops.schema_of('bala')):
        AppSetting.set('last_login_at', now.isoformat()); db.session.commit()
    p = subscription.record_manual('asha', '1y', 5000, 'UPI', add_plan=False)
    q = subscription.record_manual('chitra', '1y', 4000, 'UPI', add_plan=False)
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.platform_payments SET refunded_paise = 400000 WHERE id = :i'), {'i': q['id']})
    s = insights.sources(month)
rows = dict(s['rows'])
ok('one person asking twice counts once, under the first request (instagram)', s['total']['requests'] == 4 and rows['Instagram']['requests'] == 2)
ok('instagram: 2 requests, 2 trials, 2 signed in, 1 paid, ₹5,000', [rows['Instagram'][k] for k in insights.STEPS] == [2, 2, 2, 1, 1] and rows['Instagram']['money'] == 5000)
ok('refunded in full: not a paying customer', rows['Facebook']['trials'] == 1 and rows['Facebook']['paid'] == 0 and rows['Facebook']['money'] == 0)
ok('no ad link: its own row', rows['Website, no ad link']['requests'] == 1 and rows['Website, no ad link']['trials'] == 0)
ok('Meta total for cost per request: instagram + facebook', s['meta']['requests'] == 3 and s['meta']['paid'] == 1)
t = flat(c.get('/sources'))
ok('Sources page: 1,770 ÷ 3 requests = 590, ÷ 1 customer = 1,770', '₹590' in t and t.count('₹1,770') == 2 and 'oct-launch' in t)
ok('all time and an odd month work', c.get('/sources?month=all').status_code == 200 and c.get('/sources?month=zzz').status_code == 200
   and c.get('/spends?month=2020-02').status_code == 200)
with app.app_context():
    ops.delete_trial('bala')
    ok('a deleted trial: still known to have signed in', dict(insights.sources(month)['rows'])['Instagram']['signed_in'] == 2)

# Payments: this month less refunds (it wasn't)
ok('Payments: this month is less refunds, like the total', flat(c.get('/payments')).count('₹5,000</div>') == 2)

# Today
with app.app_context(), db.engine.begin() as conn:
    customers.ensure_registry()
    for slug, name, d_ in (('soon', 'Soon Interiors', 5), ('later', 'Later Interiors', 90), ('auto', 'Auto Interiors', 4)):
        conn.execute(text("INSERT INTO public.customers (slug, name, status, plan, ends_on) VALUES (:s, :n, 'active', '1y', :e)"),
                     {'s': slug, 'n': name, 'e': today + timedelta(days=d_)})
    conn.execute(text("INSERT INTO public.platform_subscriptions (slug, plan, sub_id, status, business_name) VALUES "
                      "('auto', '1m', 'sub_1', 'active', 'Auto Interiors'), ('stopped', '1m', 'sub_2', 'halted', 'Stopped Interiors')"))
    conn.execute(text("INSERT INTO public.platform_payments (slug, plan, amount_paise, order_id, business_name, kind, link_url) VALUES "
                      "('chitra', '1y', 469900, 'plink_1', 'Chitra Interiors', 'link', 'https://rzp.io/x')"))
v_ = c.get('/today'); t = flat(v_)
ok('Today opens with nothing unread', v_.status_code == 200 and 'Could not read' not in t)
ok('requests to call: only the one without a trial', 'Dev Interiors' in t and 'Bala Interiors' not in t.split('Trials ending')[0].split('Requests to call')[1])
ok('renewals: the one ending soon; not a far one, nor one that renews by autopay', 'Soon Interiors' in t and 'Ends in 5 days'.lower() in t.lower() and 'Later Interiors' not in t and 'Auto Interiors' not in t)
ok('autopay that failed, and a link not paid', 'Stopped Interiors' in t and '₹4,699, link made today' in t)
ok('this month: received less refunds; the deleted trial still counts as started', '₹5,000' in t and 'Trials started</div><div class="n">3</div>' in t)
with app.app_context():
    subscription.record_manual('chitra', '1y', 4699, 'UPI', add_plan=False)
ok('…paid since: the link is gone from Today', 'Payment links not paid' not in c.get('/today').text)

# The morning message
sent = []
insights_send, notify.send = notify.send, lambda title, lines=(), **k: sent.append((title, list(lines))) or True
with app.app_context():
    ok('off until switched on', insights.send_morning() is None and not sent)
c.post('/today/telegram', data={'action': 'on'})
r = c.get('/cron/tick', headers={'Authorization': 'Bearer cron-test'})
ok('daily job: sends it and reads the spends', r.status_code == 200 and len(sent) == 1 and sent[0][0].startswith('Good morning')
   and any('Renewals due: 1 (Soon Interiors)' in l for l in sent[0][1]) and r.get_json()['moved'].get('spends') == {'meta': 'ok'})
c.post('/today/telegram', data={'action': 'off'})
with app.app_context():
    ok('switched off again', insights.send_morning() is None)
    with db.engine.connect() as conn:
        n = conn.execute(text('SELECT count(*), count(DISTINCT slug) FROM public.console_usage_days')).first()
ok('usage kept by day: one row per firm, even when read twice', n[0] >= 2 and n[0] == n[1] and c.post('/usage/refresh').status_code == 302)
with app.app_context(), db.engine.connect() as conn:
    ok('…still one row each', conn.execute(text('SELECT count(*) FROM public.console_usage_days')).scalar() == n[0])

# Only the owner
with app.app_context():
    from app import console_team
    _, pw = console_team.add('helper', 'Helper', perms=console_team.PERM_KEYS)
m = app.test_client(); m.post('/login', data={'username': 'helper', 'password': pw})
ok('a team member with every permission: none of the three, nor in the menu', all(m.get(p).status_code == 302 for p in ('/today', '/spends', '/sources'))
   and m.post('/spends/add', data={'name': 'X', 'amount': '1'}).status_code == 302 and 'href="/spends"' not in m.get('/').text and 'href="/spends"' in c.get('/').text and m.get('/').status_code == 200)
ok('signed out: the sign-in page', app.test_client().get('/spends').headers['Location'].endswith('/login'))
