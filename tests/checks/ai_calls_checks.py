"""AI calls (app/ai_calls.py): off until switched on, one call per request, in our hours; the AI offers and books only
free times; the result goes on the request once; nobody without the secret can book or report. Bolna is never called."""
import json, os, re, tempfile, time
from datetime import datetime, timedelta
from sqlalchemy import create_engine, text
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
TOTP = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
LEADS_KEY = Fernet.generate_key().decode()
leads_db = os.path.join(tempfile.mkdtemp(), 'leads.db')
os.environ.update(CONSOLE_MODE='1', TENANT_BASE_DOMAIN='quote-room.test', SIGNUP_SECRET='signup-test',
                  CONSOLE_PASSWORD_HASH=generate_password_hash('console-pass-123', method='pbkdf2:sha256'),
                  CONSOLE_TOTP_SECRET=TOTP, LEADS_DATABASE_URL=f'sqlite:///{leads_db}', LEADS_DATA_ENCRYPTION_KEY=LEADS_KEY,
                  DATA_ENCRYPTION_KEY=Fernet.generate_key().decode())
for k in ['TENANT_MODE', 'DEMO_MODE', 'MARKETING_SITE', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'BOLNA_API_KEY',
          'BOLNA_AGENT_ID', 'BOLNA_FROM_NUMBER', 'AI_CALLS_SECRET', 'SIGNUP_URL']: os.environ.pop(k, None)

from app import create_app, db, crypto, ai_calls, callbook, console_team, followups, notify, signup
from app.console import totp_code
from app.models import AppSetting, Lead

le = create_engine(f'sqlite:///{leads_db}')
Lead.__table__.create(le, checkfirst=True); AppSetting.__table__.create(le, checkfirst=True)
N = 14
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(name=f'Person{i} Rao', phone=f'9198000000{i:02d}', business_type='interiors',
                 company_name=f'Firm{i}', call_time='Tue 5 Jan, evening' if i == 1 else None) for i in range(1, N + 1)])

sent, asked, fail = [], [], []
notify.send = lambda title, lines=(), **k: sent.append((title, [l for l in lines if l], k)) or True
def bolna(path, payload=None, timeout=12):
    asked.append((path, payload))
    if fail:
        raise ai_calls.CallError(fail[0])
    return {'message': 'done', 'status': 'queued', 'execution_id': f'ex-{len(asked)}'}
ai_calls._bolna = bolna

app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c, anon = app.test_client(), app.test_client()
c.post('/login', data={'password': 'console-pass-123', 'code': totp_code(TOTP, int(time.time() // 30))})
flat = lambda r: re.sub(r'\s+', ' ', r.text)
start = lambda i: anon.post('/ai-calls/start', data={'t': signup.make_token(i)})
row = lambda i: ai_calls.by_lead([i])[i]
def copy():
    with le.connect() as conn:
        return conn.execute(text("SELECT value FROM app_settings WHERE key = 'ai_calls'")).scalar()
def note(i):
    return (console_team.followups([i]).get(i) or [None])[0]

# Off, and what's missing
page = c.get('/ai-calls')
ok('page: off, says what to add', page.status_code == 200 and 'BOLNA_API_KEY' in page.text and 'You call new requests yourself' in page.text)
ok("can't switch on before it's set up", 'Add BOLNA_API_KEY' in flat(c.post('/ai-calls/settings', data={'on': '1'}, follow_redirects=True)))
ok('off: a request is not called', start(1).json == {'ok': False} and not asked)
os.environ.update(BOLNA_API_KEY='k', BOLNA_AGENT_ID='agent-1', AI_CALLS_SECRET='s3cret', BOLNA_FROM_NUMBER='+918000000000')
ok('set up but not on: still not called', start(1).json == {'ok': False} and not asked)
ok('the owner only', anon.get('/ai-calls').status_code == 302 and 'console.ai_calls_page' in console_team.OWNER_ONLY and 'console.ai_calls_action' in console_team.OWNER_ONLY)

# Hours
cfg = ai_calls.clean({'on': '1', 'from': '10', 'to': '20'})
utc = lambda h, m=0: datetime(2026, 12, 23, h, m) - ai_calls.IST
ok('hours: in them now; night → next morning; early → that morning', ai_calls.call_at(cfg, utc(10)) is None and ai_calls.call_at(cfg, utc(19, 59)) is None
   and ai_calls.call_at(cfg, utc(20)) == datetime(2026, 12, 24, 10) and ai_calls.call_at(cfg, utc(7)) == datetime(2026, 12, 23, 10))
ok('hours never outside 9 to 9', ai_calls.clean({'from': '5', 'to': '23'})['from'] == 9 and ai_calls.clean({'from': '5', 'to': '23'})['to'] == 21
   and ai_calls.clean({'from': '15', 'to': '12'})['from'] == 10)
ai_calls.call_at = lambda cfg, now=None: None          # (whatever the time these checks run at)

c.post('/ai-calls/settings', data={'on': '1', 'from': '10', 'to': '20', 'limit': '25'})
with app.app_context():
    ok('switched on, and copied to the website', ai_calls.settings()['on'] and copy() == '1')

# The call
r = start(1)
path, body = asked[-1]
ok('called: number, agent, retries', r.json == {'ok': True} and path == '/call' and body['recipient_phone_number'] == '+919800000001'
   and body['agent_id'] == 'agent-1' and body['from_phone_number'] == '+918000000000' and body['retry_config']['max_retries'] == 2 and 'scheduled_at' not in body)
told = body['user_data']
ok('told who they are', told['first_name'] == 'Person1' and told['company'] == 'Firm1' and told['preferred_time'] == 'Tue 5 Jan, evening' and re.search(r'start at \d+ rupees', told['price_line']))
scripts = {k: ai_calls.script(k) for k in ai_calls.LANGUAGES}
ok('every {{word}} is filled in, in every language', all(set(re.findall(r'{{(\w+)}}', t + ai_calls.WELCOME)) == set(told) and not re.search(r'<\w+>', t) for t in scripts.values()))
ok('it asks for the language; each script speaks its own', all(l['name'] in ai_calls.WELCOME for l in ai_calls.LANGUAGES.values())
   and all(set(l) == set(ai_calls.LANGUAGES['en']) for l in ai_calls.LANGUAGES.values())
   and all(re.search('[\u0900-\u097f]', ai_calls.LANGUAGES['hi'][k]) and re.search('[\u0c00-\u0c7f]', ai_calls.LANGUAGES['te'][k]) for k in ai_calls.SPOKEN)
   and [m for m in re.findall(r'^<(\w+)>$', ai_calls.SCRIPT, re.M)] == ai_calls.SPOKEN and ai_calls.SCRIPT.count('<') == len(ai_calls.SPOKEN)
   and set(ai_calls.tools('https://x')[0]['pre_call_message']) == set(ai_calls.LANGUAGES))
ok('once per request', start(1).json == {'ok': False} and len(asked) == 1)
ok('a wrong token does nothing', anon.post('/ai-calls/start', data={'t': '1.99999999999.abc'}).status_code == 404 and len(asked) == 1)
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(id=99, name='Person1 again', phone='919800000001', business_type='interiors')])
ok('the same number again in a week: not called', start(99).json == {'ok': False} and len(asked) == 1)

# During the call
H = {'Authorization': 'Bearer s3cret'}
post = lambda p, d, h=H: anon.post('/ai-calls/' + p, json=d, headers=h)
ref = told['call_ref']
ok('no secret, wrong secret: nothing', all(anon.post(f'/ai-calls/{p}', json={'call_ref': ref, 'id': 'ex-1', 'status': 'completed'}, headers=h).status_code == 404
   for p in ('free-times', 'book', 'report') for h in ({}, {'Authorization': 'Bearer nope'}, {'Authorization': 'Bearer é'.encode('utf-8').decode('latin-1')})))
t = post('free-times', {'call_ref': ref}).json
with app.app_context():
    free = ai_calls._flat(callbook.slots())
ok('free times: the same as our calendar', sum(len(d['times']) for d in t['free']) == len(free) > 5 and len(t['offer_first']) == 3)
ok('an unknown reference gets none', 'error' in post('free-times', {'call_ref': 'zzz'}).json)
slots = [('Tue', [(f'2027-01-05T{h:02d}:00', '') for h in (10, 11, 16, 17, 18, 19)])]
ok('offers the part of the day they chose', [x.hour for x in ai_calls.suggestions(slots, 'Tue 5 Jan, evening')] == [16, 17, 18]
   and [x.hour for x in ai_calls.suggestions(slots, 'Tue 5 Jan, afternoon')][0] == 10 and [x.hour for x in ai_calls.suggestions(slots, None)] == [10, 11, 16])
a, b = free[2], free[6]
r = post('book', {'call_ref': ref, 'date': '2020-01-01', 'time': '10:00'}).json
ok("a time that isn't free: not booked, others offered", r['booked'] is False and len(r['free_instead']) == 3)
ok('nonsense: not booked', post('book', {'call_ref': ref, 'date': 'tomorrow', 'time': 'five'}).json['booked'] is False and post('book', {}).json['booked'] is False)
r = post('book', {'call_ref': ref, 'date': a.strftime('%Y-%m-%d'), 'time': a.strftime('%-I:%M %p')}).json
with app.app_context():
    apps = followups.appointments(days=9)
ok('booked: on the Schedule at that time', r['booked'] and len(apps) == 1 and apps[0]['slug'] == 'lead:1' and apps[0]['at'] == a - ai_calls.IST)
ok('Telegram says so at once', 'Demo booked by the AI: Firm1' in sent[-1][0])
post('book', {'call_ref': ref, 'date': a.strftime('%Y-%m-%d'), 'time': a.strftime('%H:%M')})
r = post('book', {'call_ref': ref, 'date': b.strftime('%Y-%m-%d'), 'time': b.strftime('%H:%M')}).json
with app.app_context():
    apps = followups.appointments(days=9)
ok('changed their mind: moved, not a second one', r['booked'] and len(apps) == 1 and apps[0]['at'] == b - ai_calls.IST)
ok('it shows on Sales calls', 'Firm1' in c.get('/calls').text)

# After the call
def over(execution, status='completed', outcome=None, sure=0.95, spoke=True, **k):
    d = {'id': execution, 'status': status, 'conversation_duration': 95 if spoke else 0, 'extracted_data': {}, 'summary': 'They use Excel.',
         'transcript': 'assistant: Hello\nuser: Yes tell me\n' if spoke else 'assistant: Hello\n'}
    if outcome:
        d['extracted_data'] = {'QuoteRoom': {'Outcome': {'objective': outcome, 'subjective': None, 'confidence': sure},
                                             'Quotes now with': {'subjective': 'Excel', 'objective': None, 'confidence': .9},
                                             'Language': {'subjective': 'Telugu', 'objective': None, 'confidence': .9}}}
    return post('report', dict(d, **k)).json['result']
ok('in-between news changes nothing', over('ex-1', 'in-progress') == 'waiting' and over('ex-1', 'call-disconnected') == 'waiting')
n = len(sent)
ok('result: demo', over('ex-1', outcome='interested') == 'demo' and over('ex-1', outcome='interested') == 'noted already' and len(sent) == n + 1)
with app.app_context():
    x = note(1)
    ok('on the request: status, next call, what was said', x['status'] == 'demo_booked' and x['next_on'] == b.date() and 'They use Excel.' in x['note'] and 'Quotes now with: Excel' in x['note'] and 'Speaks: Telugu' in x['note'] and x['by_user'] == 'AI call')
ok('a finished call can book nothing more', post('book', {'call_ref': ref, 'date': a.strftime('%Y-%m-%d'), 'time': a.strftime('%H:%M')}).json['booked'] is False)

def call(i):
    start(i)
    return f'ex-{len(asked)}'
e = call(2)
ok('no answer: waits for the second and third try', over(e, 'no-answer', spoke=False) == 'waiting' and over(e, 'scheduled', retry_count=1) == 'waiting' and over(e, 'busy', spoke=False, retry_count=1) == 'waiting')
ok('…on the page', 'No answer yet, trying again' in c.get('/ai-calls').text)
ok('…then it is ours to call', over(e, 'no-answer', spoke=False, retry_count=2) == 'no_answer' and 'Tried 3 times' in ' '.join(sent[-1][1]))
got = {}
for i, (answer, sure) in enumerate([('not_interested', .95), ('not_interested', .5), ('wrong_number', .9), ('call_later', .9), ('do_not_call', .9), ('demo_booked', .9), ('wants_person', .9)], 3):
    got[i] = over(call(i), outcome=answer, sure=sure)
ok('each answer', list(got.values()) == ['not_interested', 'talked', 'wrong_number', 'callback', 'stop', 'talked', 'person'])
with app.app_context():
    ok('not interested is closed, unsure ones stay with us', [note(i)['status'] for i in range(3, 10)] == ['not_interested', 'contacted', 'contacted', 'contacted', 'not_interested', 'contacted', 'contacted'])
ok('picked up but said nothing = no answer', over(call(10), spoke=False) == 'no_answer')
e = call(11)
ok('no balance: told, and it stays New for us to call', over(e, 'balance-low', spoke=False) == 'failed' and 'no balance' in ' '.join(sent[-1][1]))
with app.app_context():
    ok('…', note(11) is None)
ok('an odd report breaks nothing', over('ex-unknown') == 'not ours' and post('report', {}).json['result'] == 'nothing' and post('report', [1]).json['result'] == 'nothing')

# We got there first
e = call(12)
c.post('/requests/12/follow-up', data={'status': 'demo_done', 'note': 'Spoke myself'})
ok('we note it ourselves: the waiting call is stopped', asked[-1][0] == f'/call/{e}/stop')
with app.app_context():
    ok('…', row(12)['outcome'] == 'cancelled')
e = call(13)
over(e, 'in-progress'); k = len(asked)
c.post('/requests/13/follow-up', data={'status': 'wants_plan', 'note': 'Mine'})
ok('a call in progress is left alone', len(asked) == k)
over(e, outcome='not_interested')
with app.app_context():
    ok('our own status is kept', note(13)['status'] == 'wants_plan')

# Bolna says no; the trial run ends; a test call
fail.append('Bolna said: no such number'); start(14); fail.clear()
with app.app_context():
    ok("couldn't start: told, stays New", row(14)['outcome'] == 'failed' and "couldn't call Firm14" in sent[-1][0] and note(14) is None)
    used = ai_calls.used()
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(id=i, name=f'New{i}', phone=f'9198111111{i}', business_type='interiors') for i in (20, 21)])
c.post('/ai-calls/settings', data={'on': '1', 'from': '10', 'to': '20', 'limit': str(used + 1)})
start(20)
with app.app_context():
    ok('trial run over: switched off here and on the website', not ai_calls.settings()['on'] and copy() == '0' and 'trial run finished' in sent[-1][0])
ok('…and no more calls', start(21).json == {'ok': False})
ok('switching on again asks for a higher number', 'higher number' in c.post('/ai-calls/settings', data={'on': '1', 'limit': str(used + 1)}, follow_redirects=True).text)
c.post('/ai-calls/test', data={'phone': '98000 00077', 'name': 'Owner'})
body = asked[-1][1]
ok('test call, with AI calls off', body['recipient_phone_number'] == '+919800000077' and body['bypass_call_guardrails'] and 'retry_config' not in body)
r = post('book', {'call_ref': body['user_data']['call_ref'], 'date': a.strftime('%Y-%m-%d'), 'time': a.strftime('%H:%M')}).json
with app.app_context():
    ok('…books nothing', r['booked'] and len(followups.appointments(days=9)) == 1)
ok('…and is reported', over(f'ex-{len(asked)}', outcome='demo_booked') == 'demo' and 'Test call' in sent[-1][0])
page = c.get('/ai-calls').text
ok('page: numbers, tools and address to paste, never the secret', 'talked' in page and 'get_free_times' in page and '/ai-calls/report' in page and 's3cret' not in page)
with app.app_context(), db.engine.connect() as conn:
    ok('no phone number is kept with the calls', '98000000' not in str(conn.execute(text('SELECT * FROM public.ai_calls')).all()))
