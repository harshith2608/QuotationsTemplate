"""AI calls (app/ai_calls.py): off until switched on, one call per request, in our hours, tried again when unanswered; the
agent is given our free times and only a free one is booked; the result goes on the request once; a report without our
signature does nothing. Sarvam is never called."""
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
                  CONSOLE_TOTP_SECRET=TOTP, CRON_SECRET='cron-test', CONSOLE_URL='https://ops.quote-room.test', LEADS_DATABASE_URL=f'sqlite:///{leads_db}', LEADS_DATA_ENCRYPTION_KEY=LEADS_KEY,
                  DATA_ENCRYPTION_KEY=Fernet.generate_key().decode())
for k in ['TENANT_MODE', 'DEMO_MODE', 'MARKETING_SITE', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'SARVAM_API_KEY', 'SIGNUP_URL']: os.environ.pop(k, None)

from app import create_app, db, crypto, ai_calls, callbook, console_team, followups, notify, signup
from app.console import totp_code
from app.models import AppSetting, Lead

le = create_engine(f'sqlite:///{leads_db}')
Lead.__table__.create(le, checkfirst=True); AppSetting.__table__.create(le, checkfirst=True)
N = 16
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(name=f'Person{i} Rao', phone=f'9198000000{i:02d}', business_type='interiors',
                 company_name=f'Firm{i}', call_time='Tue 5 Jan, evening' if i == 1 else None) for i in range(1, N + 1)])

sent, asked, fail = [], [], []
notify.send = lambda title, lines=(), **k: sent.append((title, [l for l in lines if l], k)) or True
def sarvam(path, payload, timeout=15):
    asked.append((path, payload))
    if fail:
        raise ai_calls.CallError(fail[0])
    return {'attempt_id': f'at-{len(asked)}'}
ai_calls._sarvam = sarvam

app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c, anon = app.test_client(), app.test_client()
c.post('/login', data={'password': 'console-pass-123', 'code': totp_code(TOTP, int(time.time() // 30))})
flat = lambda r: re.sub(r'\s+', ' ', r.text)
start = lambda i: anon.post('/ai-calls/start', data={'t': signup.make_token(i)})
def row(i):
    with app.app_context():
        return ai_calls.by_lead([i])[i]
def copy():
    with le.connect() as conn:
        return conn.execute(text("SELECT value FROM app_settings WHERE key = 'ai_calls'")).scalar()
def note(i):
    with app.app_context():
        return (console_team.followups([i]).get(i) or [None])[0]
def booked():
    with app.app_context():
        return followups.appointments(days=9)
def sql(q, **k):
    with app.app_context(), db.engine.begin() as conn:
        return conn.execute(text(q), k)
tick = lambda h='Bearer cron-test': anon.get('/ai-calls/tick', headers={'Authorization': h})
IDS = {'org': 'org-1', 'workspace': 'ws-1', 'agent': 'QuoteRoom-abc', 'version': '3', 'connection': 'Vobiz-1', 'number': '080 4000 0000'}
def settings(**k):
    return c.post('/ai-calls/settings', data=k, follow_redirects=True)

# Off, and what's missing
page = c.get('/ai-calls')
ok('page: off, says what to add', page.status_code == 200 and 'SARVAM_API_KEY (in Vercel)' in page.text and 'Agent ID' in page.text and 'You call new requests yourself' in page.text)
ok("can't switch on before it's set up", 'Still to add before switching it on' in flat(settings(on='1')))
ok('off: a request is not called; the timer does nothing', start(1).json == {'ok': False} and not asked and tick().json == {'ok': True})
os.environ['SARVAM_API_KEY'] = 'k3y-secret'
page = settings(**IDS).text
ok('the IDs are kept, the number tidied', 'value="QuoteRoom-abc"' in page and 'value="+918040000000"' in page and 'Still to add' not in page)
ok('set up but not on: still not called', start(1).json == {'ok': False} and not asked)
ok('the owner only', anon.get('/ai-calls').status_code == 302 and 'console.ai_calls_page' in console_team.OWNER_ONLY and 'console.ai_calls_action' in console_team.OWNER_ONLY)

# Hours
cfg = ai_calls.clean({'on': '1', 'from': '10', 'to': '20'})
at = lambda d, h, m=0: datetime(2026, 12, d, h, m) - ai_calls.IST
ok('hours: in them now; night: next morning; early: that morning', ai_calls.call_at(cfg, at(23, 10)) == at(23, 10) and ai_calls.call_at(cfg, at(23, 19, 59)) == at(23, 19, 59)
   and ai_calls.call_at(cfg, at(23, 20)) == at(24, 10) and ai_calls.call_at(cfg, at(23, 7)) == at(23, 10))
ok('hours never outside 9 to 9', ai_calls.clean({'from': '5', 'to': '23'})['from'] == 9 and ai_calls.clean({'from': '5', 'to': '23'})['to'] == 21
   and ai_calls.clean({'from': '15', 'to': '12'})['from'] == 10)
real_call_at, ai_calls.call_at = ai_calls.call_at, lambda cfg, when=None: when or datetime.utcnow()   # (whatever the time these checks run at)

settings(on='1', **{'from': '10'}, to='20', limit='25')
with app.app_context():
    ok('switched on, the IDs kept, and copied to the website', ai_calls.settings()['on'] and ai_calls.settings()['agent'] == 'QuoteRoom-abc' and copy() == '1')

# Free times, in words
slots = [('Tue', [(f'2027-01-05T{h:02d}:00', '') for h in (10, 11, 12, 16, 17, 18, 19)]), ('Wed', [('2027-01-06T11:30', '')])]
ok('free times: the part of the day they chose, then the rest', ai_calls.free_times(slots, 'Tue 5 Jan, evening') ==
   'Tuesday 5 January at 4 in the afternoon, 5 in the evening, 6 in the evening or 7 in the evening; Wednesday 6 January at 11:30 in the morning')
ok('free times: their day first; a few of each day', ai_calls.free_times(slots, 'Wed 6 Jan, morning').startswith('Wednesday') and
   ai_calls.free_times(slots, None) == 'Tuesday 5 January at 10 in the morning, 12 noon, 5 in the evening or 7 in the evening; Wednesday 6 January at 11:30 in the morning')
ok('no free times: it says our team will confirm', 'our team will confirm' in ai_calls.free_times([], None))

# The call
r = start(1)
path, body = asked[-1]
ok('called: address, agent, version, numbers', r.json == {'ok': True} and path == '/orgs/org-1/workspaces/ws-1/outbounds' and body['user_config'] == {'user_phone_number': '+919800000001'}
   and body['app_config']['app_id'] == 'QuoteRoom-abc' and body['app_config']['app_version'] == 3
   and body['app_config']['connection_config'] == {'connection_id': 'Vobiz-1', 'agent_phone_number': '+918040000000'})
told = body['app_config']['agent_variables']
doc = open(os.path.join(os.path.dirname(ai_calls.__file__), '..', 'docs', 'ai_calls_agent.txt')).read()
ok('told who they are, today and our free times', told['first_name'] == 'Person1' and told['company'] == 'Firm1' and told['preferred_time'] == 'Tue 5 Jan, evening'
   and re.fullmatch(r'\w+day \d+ \w+ \d{4}', told['today']) and ' at ' in told['free_times'] and re.search(r'start at \d+ rupees', told['price_line']))
ok("exactly the agent's variables, in and out", set(told) == set(ai_calls.INPUTS) == set(re.findall(r'{{(\w+)}}', doc)) and all(f'  {k}   (type' in doc for k in ai_calls.OUTPUTS)
   and set(ai_calls.ANSWERS) | {'unclear', 'voicemail'} == set(re.search(r'Values: (.+)', doc).group(1).split(', ')))
ok('where to report, with our signature and no personal details', body['webhook_config']['url'] == 'https://ops.quote-room.test/ai-calls/report'
   and not re.search('Person|Firm|98000', str(body['webhook_config'])) and 'k3y' not in str(body))
ok('once per request', start(1).json == {'ok': False} and len(asked) == 1)
ok('a wrong token does nothing', anon.post('/ai-calls/start', data={'t': '1.99999999999.abc'}).status_code == 404 and len(asked) == 1)
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(id=99, name='Person1 again', phone='919800000001', business_type='interiors')])
ok('the same number again in a week: not called', start(99).json == {'ok': False} and len(asked) == 1)
ok('on the page', 'Calling now' in c.get('/ai-calls').text)

# After the call
def over(k, status='connected', outcome=None, spoke=True, **said):
    """Sarvam's report on the k-th call asked for."""
    d = {'attempt_id': f'at-{k}', 'status': status, 'duration': 95.4 if status == 'connected' else None, 'webhook_config': asked[k - 1][1]['webhook_config'],
         'failure_reason': said.pop('why', None), 'final_agent_variables': None, 'interaction_transcript': None}
    if status == 'connected':
        d['final_agent_variables'] = dict(asked[k - 1][1]['app_config']['agent_variables'], outcome=outcome or 'unclear', notes='Wants to see kitchens.',
                                          makes_quotes_in='Excel', call_back_time='', **said)
        d['interaction_transcript'] = [{'role': 'agent', 'en_text': 'Hello'}] + ([{'role': 'user', 'en_text': 'Yes'}] if spoke else [])
    return anon.post('/ai-calls/report', json=d)
result = lambda *a, **k: over(*a, **k).json['result']
with app.app_context():
    free = ai_calls._flat(callbook.slots())
a, b = free[2], free[6]
stamp = lambda t: t.strftime('%Y-%m-%d %H:%M')
forged = {'status': 'connected', 'webhook_config': {'metadata': dict(asked[0][1]['webhook_config']['metadata'], sign='0' * 64)}, 'final_agent_variables': {'outcome': 'demo_booked', 'demo_time': stamp(a)}}
ok('a report without our signature: nothing', all(anon.post('/ai-calls/report', json=d).status_code == 404 for d in (forged, {}, [1], {'webhook_config': None}, {'webhook_config': {'metadata': {'call': 'x:1'}}}))
   and anon.post('/ai-calls/report', data='junk').status_code == 404 and not booked())
app.config['WTF_CSRF_ENABLED'] = True
r = settings(on='0')
with app.app_context():
    ok("the website and Sarvam need no form token; the owner's forms do", start(1).json == {'ok': False} and anon.post('/ai-calls/report', json={}).status_code == 404
       and ai_calls.settings()['on'])
app.config['WTF_CSRF_ENABLED'] = False
n = len(sent)
ok('result: demo, booked at that time', result(1, outcome='demo_booked', demo_time=stamp(a)) == 'demo' and [(x['slug'], x['at']) for x in booked()] == [('lead:1', a - ai_calls.IST)])
ok('the same report twice: noted once', result(1, outcome='demo_booked', demo_time=stamp(a)) == 'noted already' and len(sent) == n + 1 and len(booked()) == 1)
x = note(1)
ok('on the request: status, next day, what was said', x['status'] == 'demo_booked' and x['next_on'] == a.date() and 'Wants to see kitchens.' in x['note'] and 'Quotes now with: Excel' in x['note'] and x['by_user'] == 'AI call')
with app.app_context():
    ok('…in one note, its time first', len(console_team.followups([1])[1]) == 1 and x['note'].startswith(followups.when_text(a - ai_calls.IST) + '. Wants to see') and 'emo booked' not in x['note'])
ok('Telegram and Sales calls say so', 'demo booked: Firm1' in sent[-1][0] and 'Firm1' in c.get('/calls').text)
keep_at = a - ai_calls.IST
far = datetime.utcnow() + timedelta(days=4)
sql('UPDATE public.console_appointments SET at = :a', a=far)
page, says = c.get('/calls').text, followups.when_text(far)
ok('a demo days ahead: at the top of Sales calls, on their card, and on Today under Coming up', page.index('id="schedule"') < page.index('id="new-requests"')
   and 'Firm1' in page[page.index('id="schedule"'):page.index('id="new-requests"')] and f'📅 {says}' in c.get('/requests?view=all').text
   and all(w in c.get('/today').text for w in ('Coming up', f'📅 {says}')))
sql('UPDATE public.console_appointments SET at = :a', a=datetime.utcnow() - timedelta(hours=3))
ok('…a missed one says so', '📅 missed: ' in c.get('/requests?view=all').text and 'Coming up' not in c.get('/today').text)
sql('UPDATE public.console_appointments SET at = :a', a=keep_at)
def call(i):
    start(i)
    return len(asked)
ok('a time that has gone: not booked, ours to fix', result(call(2), outcome='demo_booked', demo_time=stamp(a)) == 'interested' and len(booked()) == 1
   and 'that time is not free' in ' '.join(sent[-1][1]) and note(2)['status'] == 'contacted')
ok('a time we never had, or none: not booked', result(call(3), outcome='demo_booked', demo_time='2020-01-01 10:00') == 'interested' and result(call(4), outcome='demo_booked', demo_time='tomorrow') == 'interested' and len(booked()) == 1)

got = [result(call(i), outcome=o) for i, o in enumerate(['not_interested', 'wrong_number', 'call_later', 'do_not_call', 'wants_person', 'unclear'], 5)]
ok('each answer', got == ['not_interested', 'wrong_number', 'callback', 'stop', 'person', 'talked'])
ok('not interested and do not call are closed; the rest stay with us', [note(i)['status'] for i in range(5, 11)] == ['not_interested', 'contacted', 'contacted', 'not_interested', 'contacted', 'contacted'])

# No answer: two more tries
later = lambda: sql("UPDATE public.ai_calls SET due_at = due_at - interval '10 hours' WHERE status = 'waiting'")
k = call(11)
ok('no answer: waits for a second try', result(k, 'no_answer') == 'no answer, trying again' and timedelta(minutes=28) < row(11)['due_at'] - datetime.utcnow() < timedelta(minutes=31) and note(11) is None)
ok('…on the page; not before its time', 'No answer yet, trying again' in c.get('/ai-calls').text and tick().json['done'] == {} and len(asked) == k)
ok('the timer needs its secret', tick('Bearer no').status_code == 404 and anon.get('/ai-calls/tick').status_code == 404)
later()
ok('its time comes: called again', tick().json['done'] == {'called': 1} and len(asked) == k + 1 and tick().json['done'] == {} and len(asked) == k + 1)
ok("the first try's report again changes nothing", result(k, 'no_answer') == 'noted already')
ok('picked up but said nothing counts as no answer', result(k + 1, spoke=False) == 'no answer, trying again' and row(11)['due_at'] - datetime.utcnow() > timedelta(minutes=118))
later(); tick()
ok('…the third time it is ours to call', result(k + 2, 'busy') == 'no_answer' and 'Tried 3 times' in ' '.join(sent[-1][1]) and note(11)['status'] == 'no_answer')
later(); tick()
ok('…and no fourth', len(asked) == k + 2)

# At night, and several at once
ai_calls.call_at = lambda cfg, when=None: (when or datetime.utcnow()) + timedelta(hours=9)
n = len(asked)
r = start(12)
ok('at night: accepted, goes out in the morning', r.json == {'ok': True} and len(asked) == n and row(12)['status'] == 'waiting' and tick().json['done'] == {} and 'Goes out about' in c.get('/ai-calls').text)
c.post('/requests/12/follow-up', data={'status': 'demo_done', 'note': 'Spoke myself'})
ok('we note it ourselves first: not called', row(12)['outcome'] == 'cancelled')
start(13); start(14)
ai_calls.call_at = lambda cfg, when=None: when or datetime.utcnow()
later()
ok('one line: one goes out', tick().json['done'] == {'called': 1} and len(asked) == n + 1 and tick().json['done'] == {})
c.post('/requests/13/follow-up', data={'status': 'wants_plan', 'note': 'Mine'})
ok("the next goes out when that one's over; our own status is kept", result(n + 1, outcome='not_interested') == 'not_interested' and len(asked) == n + 2 and note(13)['status'] == 'wants_plan')
sql("UPDATE public.ai_calls SET due_at = due_at - interval '2 hours' WHERE status = 'calling'")
ok('Sarvam never says how it went: told, ours to call', tick().json['done'] == {'lost': 1} and row(14)['outcome'] == 'failed' and "couldn't call Firm14" in sent[-1][0] and note(14) is None)

# Sarvam says no
fail.append('Sarvam said: no such number'); start(15); fail.clear()
ok("couldn't start: told, stays New", row(15)['outcome'] == 'failed' and "couldn't call Firm15" in sent[-1][0] and note(15) is None)
ok("couldn't get through: told why, stays New", result(call(16), 'failed', why='NDNC') == 'failed' and 'NDNC' in ' '.join(sent[-1][1]) and note(16) is None)

# The trial run ends; switched off by hand; a test call
with app.app_context():
    used = ai_calls.used()
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(id=i, name=f'New{i}', phone=f'9198111111{i}', business_type='interiors') for i in (20, 21, 22)])
settings(on='1', limit=str(used + 1))
k = call(20)
with app.app_context():
    ok('trial run over: switched off here and on the website', not ai_calls.settings()['on'] and copy() == '0' and 'trial run finished' in sent[-1][0])
ok('…no new ones', start(21).json == {'ok': False})
result(k, 'no_answer'); later()
ok('…but its second tries still go out', tick().json['done'] == {'called': 1})
ok('switching on again asks for a higher number', 'higher number' in settings(on='1', limit=str(used + 1)).text)
settings(on='1', limit='50')
result(len(asked), 'no_answer')
ok('switched off by hand: waiting calls are cancelled, and it says so', '1 waiting call cancelled' in flat(settings(on='0')) and row(20)['outcome'] == 'cancelled')
c.post('/ai-calls/test', data={'phone': '98000 00077', 'name': 'Owner'})
ok('test call, with AI calls off', asked[-1][1]['user_config']['user_phone_number'] == '+919800000077')
ok('…books nothing, and is reported', result(len(asked), outcome='demo_booked', demo_time=stamp(b)) == 'demo' and len(booked()) == 1 and 'Test call' in sent[-1][0] and 'not in the Schedule' in ' '.join(sent[-1][1]))
page = c.get('/ai-calls').text
ok('page: the numbers and names to keep, never the key', 'talked' in page and 'free_times' in page and 'k3y' not in page and copy() == '0')
with app.app_context(), db.engine.connect() as conn:
    ok('no phone number is kept with the calls', '98000000' not in str(conn.execute(text('SELECT * FROM public.ai_calls')).all()))

# Our own button: one request, with the switch off
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(id=i, name=f'Hand{i}', phone=f'9197777777{i}', business_type='interiors', company_name=f'HandFirm{i}') for i in range(30, 37)])
def press(i, nxt='/calls'):
    return c.post(f'/requests/{i}/ai-call', data={'next': nxt}, follow_redirects=True)
with app.app_context():
    used_before = ai_calls.used()
n = len(asked)
c.post('/requests/30/follow-up', data={'status': 'contacted', 'note': 'Spoke last week'})
page = flat(press(30))
ok('button: calls them now, switch off', len(asked) == n + 1 and asked[-1][1]['user_config'] == {'user_phone_number': '+919777777730'} and 'The AI is calling HandFirm30 now' in page)
ok('…pressed twice: one call', 'already calling them' in flat(press(30)) and len(asked) == n + 1)
ok('…the button is on Sales calls, Requests and Today', all('/requests/31/ai-call' in c.get(p).text for p in ('/calls', '/requests?view=all', '/today')) and 'AI is calling now' in c.get('/requests?view=all').text)
ok('…its result counts over our older notes', result(n + 1, outcome='not_interested') == 'not_interested' and note(30)['status'] == 'not_interested')
ok("…not when they're not interested", "under Not interested" in flat(press(30)) and len(asked) == n + 1)
press(31); ok('…a voicemail counts as no answer: tried again', result(n + 2, outcome='voicemail') == 'no answer, trying again' and row(31)['status'] == 'waiting'); later(); tick()
ok('…no answer: tried again, though the switch is off', len(asked) == n + 3 and result(n + 3, outcome='call_later') == 'callback')
ok('…can be called again later, from the start', 'is calling HandFirm31' in flat(press(31)) and len(asked) == n + 4 and row(31)['tries'] == 1 and row(31)['outcome'] is None)
ok('…an old report on the earlier call changes nothing', result(n + 3, outcome='do_not_call') == 'noted already' and row(31)['status'] == 'calling')
ok('…and that books too', result(n + 4, outcome='demo_booked', demo_time=stamp(b)) == 'demo' and note(31)['status'] == 'demo_booked' and 'already have a demo' in flat(press(31)))
heard = lambda o, *words: ai_calls._voicemail({'final_agent_variables': {'outcome': o}, 'interaction_transcript': [{'role': 'agent', 'en_text': 'Leave a message?'}] + [{'role': 'user', 'en_text': w} for w in words]})
ok('…a recording is known by its words too, when nothing was settled', heard('unclear', 'The person you are calling is not available.') and heard('', 'Please leave a message after the tone')
   and heard('call_later', 'The number you have dialed is busy. Please call later.') and heard('unclear', 'Your call has been forwarded to voicemail'))
ok('…a person never is', not heard('unclear', 'Hello?', 'Who is this?') and not heard('call_later', 'I am busy, call me later') and not heard('demo_booked', 'Leave a message on WhatsApp')
   and not heard('unclear', 'Hello', 'Yes', 'I use Excel', 'You can leave a message on WhatsApp') and not heard('unclear'))
press(32); result(len(asked), outcome='do_not_call'); sql("DELETE FROM public.lead_followups WHERE lead_id = 32")
ok("…never after \"don't call me\"", 'asked us not to call' in flat(press(32)) and '/requests/32/ai-call' not in c.get('/requests?view=all').text)
n, told_ = len(asked), len(sent); fail.append('Sarvam said: no balance'); page = flat(press(33)); fail.clear()
ok('…Sarvam says no: shown on the page, no Telegram, can be pressed again', 'Not called: Sarvam said: no balance' in page and len(sent) == told_ and 'is calling HandFirm33' in flat(press(33)))
ai_calls.call_at = lambda cfg, when=None: (when or datetime.utcnow()) + timedelta(hours=9)
n = len(asked); page = flat(press(34))
ok('…at night: waits for the morning, and says when', 'The AI will call HandFirm34: ' in page and len(asked) == n and row(34)['status'] == 'waiting' and 'AI call goes out ' in page)
ai_calls.call_at = lambda cfg, when=None: when or datetime.utcnow()
c.post('/requests/34/follow-up', data={'status': 'contacted'})
ok('…noting it ourselves stops it', row(34)['outcome'] == 'cancelled')
sql("UPDATE public.ai_calls SET status = 'done', outcome = 'failed' WHERE status <> 'done'")
n = len(asked); press(35); page = flat(press(36))
ok('…two pressed: one at a time, the second when the first ends', len(asked) == n + 1 and 'will call HandFirm36: when the one before ends' in page and row(36)['status'] == 'waiting')
tick()
ok('…the timer waits for it too', len(asked) == n + 1)
result(n + 1, 'no_answer')
ok('…the first ends (no answer): the second goes out', len(asked) == n + 2 and row(36)['status'] == 'calling' and row(35)['status'] == 'waiting')
result(n + 2, outcome='call_later'); n = len(asked)
with app.app_context():
    ok("…these don't use up the trial run", ai_calls.used() == used_before)
ok('…an unknown request, or another site to go back to', c.post('/requests/9999/ai-call').status_code == 404 and c.post('/requests/33/ai-call', data={'next': '//evil.example'}).headers['Location'].startswith('/requests'))
n = len(asked)
ok('…the owner only', anon.post('/requests/35/ai-call').status_code == 302 and 'console.ai_call_lead' in console_team.OWNER_ONLY and len(asked) == n)
key_ = os.environ.pop('SARVAM_API_KEY')
ok('…no button until calling is set up', '/ai-call"' not in c.get('/requests?view=all').text + c.get('/calls').text + c.get('/today').text and 'Still to add' in flat(press(35)))
os.environ['SARVAM_API_KEY'] = key_

# Reminders on Telegram before each booked demo or call
sql("UPDATE public.console_appointments SET status = 'done'")
from app import console
rem = lambda h='Bearer cron-test': anon.get('/reminders/tick', headers={'Authorization': h})
now = datetime.utcnow().replace(second=5, microsecond=0)
def booking(slug, minutes, mode='video', link=None):
    return sql("INSERT INTO public.console_appointments (slug, at, mode, link, note) VALUES (:s, :a, :m, :l, 'Kitchen') RETURNING id",
               s=slug, a=now + timedelta(minutes=minutes), m=mode, l=link).scalar()
def run(at=now):
    n = len(sent)
    with app.test_request_context():
        console.send_call_reminders(at)
    return sent[n:]
d1, d2 = booking('lead:35', 50), booking('some-trial', 200, 'call')
ok('reminder: not 50 minutes before, as the next run still gives 30', run() == [])
got = run(now + timedelta(minutes=15))
ok('…35 minutes before: who, when, number, and to send the link', len(got) == 1 and got[0][0] == '⏰ In 35 minutes: HandFirm35' and got[0][2]['phone'] == '919777777735'
   and followups.when_text(now + timedelta(minutes=50)) in got[0][1][0] and 'Send them the video call link.' in got[0][1] and 'Kitchen' in got[0][1])
ok('…once', run(now + timedelta(minutes=30)) == [])
sql('UPDATE public.console_appointments SET at = :a WHERE id = :i', a=now + timedelta(minutes=90), i=d1)
ok('…moved: again for the new time', run(now + timedelta(minutes=30)) == [] and len(run(now + timedelta(minutes=50))) == 1)
ok('…a trial whose details can\'t be read is still reminded of', [x[0] for x in run(now + timedelta(minutes=160))] == ['⏰ In 40 minutes: some-trial'])
starts = [now.replace(hour=h, minute=0, second=0) + timedelta(minutes=q) for h in (3, 9, 14) for q in (0, 15, 30, 45)]
ticks = [now.replace(hour=h, minute=m, second=s) for h in range(1, 17) for m in (10, 25, 40, 55) for s in (1, 58)]
def first(at):
    return next((at - t).total_seconds() / 60 for t in ticks if t < at < t + timedelta(minutes=45))
ok('…always 30 to 45 minutes before, at the times the timer runs', all(30 <= first(x) <= 45 for x in starts))
d3 = booking('lead:36', 40, link='https://meet.google.com/abc'); booking('lead:36', 35); sql("UPDATE public.console_appointments SET status = 'cancelled' WHERE at = :a", a=now + timedelta(minutes=35))
real_send, notify.send = notify.send, lambda *a, **k: False
run(); notify.send = real_send
got = run()
ok('…Telegram down: tried again the next time; a cancelled one never', len(got) == 1 and 'https://meet.google.com/abc' in got[0][1] and 'Send them the video call link.' not in got[0][1])
booking('lead:33', 20)
ok('…the timer: its secret, and nothing without Telegram', rem('Bearer no').status_code == 404 and rem().json == {'ok': True, 'sent': 0})
os.environ.update(TELEGRAM_BOT_TOKEN='t', TELEGRAM_CHAT_ID='1')
ok('…with it, a late booking too', rem().json == {'ok': True, 'sent': 1} and 'HandFirm33' in sent[-1][0] and 'a Telegram reminder comes' in flat(c.get('/calls')))
for k in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'):
    os.environ.pop(k)

# A demo we agree ourselves: day and time on the request's card
sql("UPDATE public.console_appointments SET status = 'done'")
with crypto.using_key(LEADS_KEY), le.begin() as conn:
    conn.execute(Lead.__table__.insert(), [dict(id=i, name=f'Own{i}', phone=f'9196666666{i}', business_type='interiors', company_name=f'OwnFirm{i}') for i in (40, 41)])
def save_(i, **k):
    return c.post(f'/requests/{i}/follow-up', data=dict({'status': 'demo_booked', 'next': '/calls'}, **k), follow_redirects=True).text
t1 = (datetime.utcnow() + ai_calls.IST + timedelta(days=2)).replace(hour=15, minute=0, second=0, microsecond=0)
t2 = t1 + timedelta(hours=2)
on = lambda t: {'demo_on': t.strftime('%Y-%m-%d'), 'demo_time': t.strftime('%H:%M'), 'mode': 'video', 'link': ''}
ok('Demo booked needs its day and time; nothing is saved without', 'Choose the day and time' in save_(40, demo_on='', demo_time='') and 'Choose the day and time' in save_(40, demo_on='2027-01-01', demo_time='')
   and 'still to come' in save_(40, demo_on='2020-01-01', demo_time='10:00') and note(40) is None and not booked())
page = save_(40, note='Wants kitchens', **on(t1))
ok('…with it: on the Schedule, and the note starts with it', 'on the Schedule' in page and [(x['slug'], x['at'], x['mode']) for x in booked()] == [('lead:40', t1 - ai_calls.IST, 'video')]
   and note(40)['note'] == followups.when_text(t1 - ai_calls.IST) + '. Wants kitchens' and note(40)['next_on'] == t1.date())
card = c.get('/requests?view=all').text
ok('…the card has it filled in, and no AI call button', f'value="{t1:%Y-%m-%d}"' in card and 'value="15:00"' in card and '/requests/40/ai-call' not in card and '/requests/41/ai-call' in card)
n = len(asked)
ok('…nor can the AI call them', 'already have a demo booked' in flat(press(40)) and len(asked) == n)
save_(40, **dict(on(t1), link='meet.google.com/xyz'))
ok('…the link added later: the same demo', [(x['at'], x['link']) for x in booked()] == [(t1 - ai_calls.IST, 'https://meet.google.com/xyz')])
save_(40, **on(t2))
ok('…another time: moved, not a second one', [x['at'] for x in booked()] == [t2 - ai_calls.IST])
got = run(t2 - ai_calls.IST - timedelta(minutes=35))
ok('…and its reminder comes', len(got) == 1 and 'OwnFirm40' in got[0][0])
save_(40, status='demo_done', note='Liked it')
ok('Demo done: off the Schedule', not booked() and note(40)['status'] == 'demo_done')
save_(41, **on(t1)); save_(41, status='not_interested')
ok('not interested: its demo is cancelled, so no reminder', not booked() and run(t1 - ai_calls.IST - timedelta(minutes=35)) == [])
save_(40, **on(t1)); was = len(booked()); c.post('/leads/40/dismiss')
ok('…Remove cancels it too', was == 1 and not booked())
c.post('/leads/40/restore')
c.post('/requests/40/follow-up', data={'status': 'demo_booked', 'next_on': '2030-01-01', 'note': 'Only a date'})
ok('noted as booked with a date only (as before): no AI call button until then', '/requests/40/ai-call' not in c.get('/requests?view=all').text)

# The QA copy: these two get past the QA key (each has its own signature); everything else still asks for it
os.environ.update(QA_MODE='1', QA_ACCESS_KEY='qa-test-key-123')
q = create_app('development').test_client()
r1, r2 = q.post('/ai-calls/start', data={'t': 'junk'}), q.post('/ai-calls/report', json=forged)
ok('QA: the website and Sarvam get in without the QA key, but not without a signature', r1.status_code == r2.status_code == 404
   and 'QA key' not in r1.text + r2.text)
ok('QA: a signed one works', q.post('/ai-calls/report', json={'status': 'busy', 'webhook_config': asked[0][1]['webhook_config']}).json == {'ok': True, 'result': 'noted already'})
ok('QA: the page itself, and the timer, still ask for the key', q.get('/ai-calls').status_code == q.get('/ai-calls/tick').status_code == q.get('/ai-calls/report').status_code == 401)
for k in ('QA_MODE', 'QA_ACCESS_KEY'):
    os.environ.pop(k)
