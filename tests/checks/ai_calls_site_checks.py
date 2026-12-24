"""AI calls on the website: off, nothing changes; on, the form and the privacy policy say an AI assistant may call, and a
new request (not a repeat, not someone buying) is passed to the console without any personal details."""
import os, re
from datetime import datetime, timedelta
ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
os.environ.update(MARKETING_SITE='1', MARKETING_WHATSAPP='919876543210', SIGNUP_URL='https://ops.quote-room.test', SIGNUP_SECRET='x')
for k in ('AUTO_TRIALS', 'CONSOLE_MODE', 'TENANT_MODE', 'PLATFORM_SMTP_HOST'): os.environ.pop(k, None)
from app import create_app, db, ai_calls, notify, signup
from app.models import AppSetting

calls, alerts = [], []
class Reply:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return b'{"ok": true}'
ai_calls.urllib.request.urlopen = lambda url, data=None, timeout=0: calls.append((url, data.decode())) or Reply()
notify.send = lambda *a, **k: alerts.append(a) or True
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client()
flat = lambda r: re.sub(r'\s+', ' ', r.text)
day = (datetime.utcnow() + timedelta(days=2)).strftime('%Y-%m-%d')
def ask(phone, js=False, **more):
    return c.post('/trial-request', data=dict({'name': 'Meera Shah', 'company_name': 'Shah Interiors', 'city': 'Pune', 'phone': phone, 'email': 'meera@shah.example',
                  'business_type': 'interiors', 'call_day': day, 'call_part': 'evening'}, **more),
                  headers={'Accept': 'application/json'} if js else {})
def switch(on):
    with app.app_context():
        AppSetting.set('ai_calls', '1' if on else '0'); db.session.commit()

r = ask('9811111111')
ok(f'off: the request comes in, nobody is asked to call ({r.status_code})', r.status_code == 200 and alerts and not calls)
ok('off: the form and policy are as before', 'AI assistant' not in flat(c.get('/privacy')) and 'AI assistant may call' not in flat(c.get('/free-trial'))
   and 'call you within a few hours' in flat(c.get('/free-trial')))
switch(True)
r = ask('9822222222')
ok('on: the console is asked, with a signed token only', len(calls) == 1 and calls[0][0] == 'https://ops.quote-room.test/ai-calls/start'
   and signup.read_token(calls[0][1].split('=')[1]) and not re.search('Meera|Shah|98222', calls[0][1]))
ok('on: thanks says to expect it', 'AI assistant may call you' in flat(r))
ok('the form and the policy say so; it asks when they want the demo', 'When would you like to see a demo?' in flat(c.get('/free-trial')) and 'When can we call you?' not in flat(c.get('/free-trial')) and 'Our AI assistant may call you' in flat(c.get('/free-trial')) and 'Sarvam AI' in flat(c.get('/privacy')) and 'automated voice' in flat(c.get('/privacy')))
ask('9822222222')
ok('a repeat within a day: not asked again', len(calls) == 1)
j = ask('9833333333', js=True).json
ok("with the page's script: asked once, after the page has moved on", j['ok'] and j['after'] and len(calls) == 1
   and c.post('/trial-request/after', data={'t': j['after']}).status_code == 204 and c.post('/trial-request/after', data={'t': j['after']}).status_code == 204 and len(calls) == 2)
def down(*a, **k): raise OSError('down')
ai_calls.urllib.request.urlopen = down
ok("the console can't be reached: the request still comes in", ask('9844444444').status_code == 200 and len(alerts) == 4)
ok("the console's timer is answered here without a database", c.get('/ai-calls/tick').status_code == 404)
