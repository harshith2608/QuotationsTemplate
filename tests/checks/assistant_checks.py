"""The assistant (app/assistant.py): a chat on every page for paying customers, off unless switched on. It only looks
things up, and only what the person asking may see; the monthly messages, then bought AI uses. The AI is faked here, so
no request leaves the machine."""
import json
import os
from datetime import date, timedelta
from types import SimpleNamespace as NS

import anthropic
import httpx2

from app import ai_tools, assistant as A, create_app, db, plan as P
from app.models import AppSetting, Project, ProjectAccess, User

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
for k in ('ASSISTANT', 'ASSISTANT_MONTH', 'ASSISTANT_MONTH_AI', 'ANTHROPIC_API_KEY', 'DEMO_MODE'):
    os.environ.pop(k, None)

calls, answers = [], []
usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=9000, cache_creation_input_tokens=0)
say = lambda text, stop='end_turn': NS(stop_reason=stop, usage=usage, content=[NS(type='thinking', thinking='', signature='s'), NS(type='text', text=text)])
use = lambda name, **args: NS(stop_reason='tool_use', usage=usage, content=[NS(type='thinking', thinking='', signature='s'),
                                                                          NS(type='tool_use', id=f't{len(calls)}', name=name, input=args)])


class Fake:
    def __init__(self, **kw): self.messages = self
    def with_options(self, **kw): return self
    def create(self, **kw):
        calls.append({**kw, 'messages': list(kw['messages'])})
        a = answers.pop(0)
        if a == 'fail':
            raise anthropic.APIConnectionError(request=httpx2.Request('POST', 'https://api.anthropic.com'))
        return a


anthropic.Anthropic = Fake
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
admin, staff = app.test_client(), app.test_client()
admin.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})
staff.post('/login', data={'username': 'demo-staff', 'password': 'demo1234'})
ask = lambda c, q, *replies, **more: (calls.clear(), answers.clear(), answers.extend(replies), c.post('/assistant/ask', json={'q': q, **more}))[-1]
button = lambda c=admin: 'id="askOpen"' in c.get('/projects').text


def setting(key, value):
    with app.app_context():
        AppSetting.set(key, value); db.session.commit()


ok('off by default: no button, and asking is refused', not button() and ask(admin, 'hello there').status_code == 404)
os.environ['ASSISTANT'] = '1'
ok('…still off without the AI key', not button())
os.environ['ANTHROPIC_API_KEY'] = 'test'
ok('switched on: the button on every page, for employees too, and in Help', button() and button(staff) and 'Ask the assistant' in admin.get('/help').text)
ok('signed out: nothing', app.test_client().post('/assistant/ask', json={'q': 'hello'}).status_code in (302, 401))
ends = lambda days: (date.today() + timedelta(days=days)).isoformat()
setting(P.PLAN_KEY, 'trial'); setting(P.ENDS_KEY, ends(5))
trial = (button(), ask(admin, 'hello there').status_code)
setting(P.PLAN_KEY, '1m'); setting(P.ENDS_KEY, ends(20))
paid = button()
setting(P.ENDS_KEY, ends(-60))
ended = (button(), ask(admin, 'hello there').status_code)
setting(P.ENDS_KEY, ends(20))
ok('never on a trial, nor once a plan has ended; on a paid plan it is', trial == (False, 404) and paid and not ended[0] and ended[1] in (403, 404))
os.environ['DEMO_MODE'] = '1'; demo = button(); os.environ.pop('DEMO_MODE')
ok('never in the public demo', not demo)

with app.app_context():
    p = Project.query.filter_by(status='complete').order_by(Project.id).first()
    pid, name, mobile, total = p.id, p.customer_name, p.mobile, ai_tools._money(p.total_payable)
    p.email, p.address = 'secret@example.com', 'Secret Street 5'
    su = User.query.filter_by(username='demo-staff').first(); sid = su.id
    ProjectAccess.query.filter_by(user_id=sid).delete()
    Project.query.filter_by(created_by=sid).update({'created_by': User.query.filter_by(username='demo-admin').first().id})
    db.session.commit()

r = ask(admin, 'What is the total?', use('find_quotations', text=name[:5]), use('read_quotation', id=pid), say(f'It is {total}.'),
        path=f'/projects/{pid}?x=1', title='A quotation', history=[{'role': 'assistant', 'text': 'lost'}, {'role': 'user', 'text': 'hi'}, {'role': 'assistant', 'text': 'Hello'}, {'role': 'user', 'text': 'unanswered'}, 'junk'])
d = r.get_json()
first, last = calls[0]['messages'], calls[-1]['messages']
found, read = last[-3]['content'][0]['content'], last[-1]['content'][0]['content']
ok('it looks things up and answers', d['answer'] == f'It is {total}.' and len(calls) == 3 and d['left'] == A.LIMITS['standard'] - 1)
ok('…the search and the quotation have its total and link', total in found and f'/projects/{pid}' in found and total in read and 'Room: ' in read)
ok('…rates and line amounts for an admin', ' at ₹' in read and ' = ₹' in read)
ok('…never the customer\'s phone, email or address', all(x not in json.dumps([found, read, first], default=str) for x in (mobile, 'secret@example.com', 'Secret Street')))
ok('…it knows the quotation on the screen', f'quotation id {pid}' in first[-1]['content'] and first[-1]['content'].endswith('What is the total?'))
ok('…earlier messages go along, alternating, from the person\'s first', [m['role'] for m in first] == ['user', 'assistant', 'user'] and first[0]['content'] == 'hi')
ok('…the manual is cached; its own turns go back unchanged', calls[0]['system'][0]['cache_control'] and 'Give a discount' in calls[0]['system'][0]['text']
   and last[-2]['content'][0].type == 'thinking')
ok('…only looking up is possible', {t['name'] for t in A.TOOLS} == {'find_quotations', 'read_quotation', 'find_rates'} == set(A.RUN))

r = ask(admin, 'rates?', use('find_rates'), say('Here.'))
ok('its rates, for an admin', '₹' in calls[-1]['messages'][-1]['content'][0]['content'])

# An employee: only their quotations, and no rates unless allowed
ask(staff, 'all', use('find_quotations'), use('read_quotation', id=pid), use('find_rates'), say('No.'), path=f'/projects/{pid}')
m = calls[-1]['messages']; got = [x['content'][0]['content'] for x in m if isinstance(x['content'], list) and isinstance(x['content'][0], dict)]
ok('an employee without access gets nothing of it', got[0].startswith('No quotations match') and 'access' in got[1] and name not in json.dumps(got) and 'quotation id' not in m[0]['content'])
ok('…and no rates', '₹' not in got[2] and 'hidden' in got[2])
with app.app_context():
    db.session.add(ProjectAccess(project_id=pid, user_id=sid, granted_by=sid)); db.session.commit()
ask(staff, 'this one', use('read_quotation', id=pid), say('Ok.'), path=f'/projects/{pid}')
txt = calls[-1]['messages'][-1]['content'][0]['content']
ok('given access: the total, but not rates or line amounts', total in txt and ' at ₹' not in txt and ' = ₹' not in txt and 'hidden' in txt and 'Payments' not in txt)

# One customer's own switch
def own(on, everyone=(False, '')):
    with app.app_context():
        A.set_customer(on, everyone); db.session.commit()
        return A.customer_status(everyone)
os.environ['ASSISTANT'] = '0'
none, one = button(), own(True)
ok('off for everyone, on for this customer: they have it', not none and one['on'] and one['paying'] and button())
ok('…turned off again', not own(False)['on'] and not button())
os.environ['ASSISTANT'] = '1'
ok('on for everyone, off for this customer: they don\'t', not own(False, (True, '2020-01-01'))['on'] and not button())
ok('…turned on again: as everyone', own(True, (True, '2020-01-01'))['on'] and button())
ok('turned on for everyone later: on for one turned off before; off for one turned off after', A._decide(True, '2026-12-26', 'off 2026-12-25')
   and not A._decide(True, '2026-12-25', 'off 2026-12-26') and not A._decide(False, '2026-12-26', 'off 2026-12-25') and A._decide(False, '', '1'))

# What goes wrong
def left():
    with app.test_request_context():
        return A.pool()['left']
before = left()
bad = [ask(admin, 'hello there', 'fail'), ask(admin, 'hello there', say('', 'refusal')), ask(admin, 'hello there', say('cut', 'max_tokens')),
       ask(admin, 'hello there', *[use('find_rates') for _ in range(A.ROUNDS)])]
ok('no answer: said so, and not counted', all(b.status_code == 502 and b.get_json()['error'] for b in bad) and left() == before and len(calls) == A.ROUNDS
   and calls[-1]['tool_choice'] == {'type': 'none'})
ask(admin, 'hello there', use('read_quotation', id='x'), use('nothing'), say('Fine.'))
back = [x['content'][0] for x in calls[-1]['messages'] if isinstance(x['content'], list) and isinstance(x['content'][0], dict)]
ok('a wrong look-up is told to the AI, not a crash', 'No such quotation' in back[0]['content'] and back[1]['is_error'])
ok('an empty question is refused', ask(admin, ' ').status_code == 400 and admin.post('/assistant/ask', data='x').status_code == 400)

# Limits, then bought AI uses
os.environ['ASSISTANT_MONTH'] = '2'
setting(A.USAGE_KEY, '{}')
two = [ask(admin, 'hello there', say('Hi')).get_json()['left'] for _ in range(2)]
out = ask(admin, 'hello there', say('Hi'))
ok('the month\'s messages run out: refused before the AI is asked', two == [1, 0] and out.status_code == 429 and not calls and 'this month' in out.get_json()['error'])
ok('…an employee is told to ask their admin', 'Ask your admin' in ask(staff, 'hello there').get_json()['error'])
with app.app_context():
    ai_tools.add_credits(2)
more = [ask(admin, 'hello there', say('Hi')).get_json().get('left') for _ in range(6)]
ok('two bought AI uses: 3 messages each', more == [5, 4, 3, 2, 1, 0] and ask(admin, 'hello there', say('Hi')).status_code == 429)
setting(A.USAGE_KEY, json.dumps({'2020-01': 99, 'extra': 1}))
ok('a new month starts again, and what was left of a bought one is kept', left() == 3)
ok('drafts and checks keep their own monthly uses', app.test_request_context().__enter__() and ai_tools.pool()['used'] == 0)
ok('the console\'s limits: wrong numbers get the usual', A.clean_limits({'standard': '-4', 'ai': 'many'}) == {'standard': 0, 'ai': 150} and A.clean_limits(None) == A.LIMITS)
