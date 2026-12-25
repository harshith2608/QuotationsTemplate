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
ok('…the search and the quotation have its total and link', total in found and f'/projects/{pid}' in found and total in read and 'Room 1: ' in read)
ok('…rates and line amounts for an admin', ' at ₹' in read and ' = ₹' in read)
ok('…never the customer\'s phone, email or address', all(x not in json.dumps([found, read, first], default=str) for x in (mobile, 'secret@example.com', 'Secret Street')))
ok('…it knows the quotation on the screen', f'quotation id {pid}' in first[-1]['content'] and first[-1]['content'].endswith('What is the total?'))
ok('…earlier messages go along, alternating, from the person\'s first', [m['role'] for m in first] == ['user', 'assistant', 'user'] and first[0]['content'] == 'hi')
ok('…the manual is cached; its own turns go back unchanged', calls[0]['system'][0]['cache_control'] and 'Give a discount' in calls[0]['system'][0]['text']
   and last[-2]['content'][0].type == 'thinking')
ok('…every tool looks up or prepares', {t['name'] for t in A.TOOLS} == set(A.RUN) | set(A.PREPARE) and set(A.RUN) == {'find_quotations', 'read_quotation', 'find_rates', 'read_settings'} and d['made'] is None)

r = ask(admin, 'rates?', use('find_rates'), say('Here.'))
ok('its rates, for an admin', '₹' in calls[-1]['messages'][-1]['content'][0]['content'])

# A new quotation: a button that opens the form filled in; nothing is saved
def count():
    with app.app_context():
        return Project.query.count()
n0, notes = count(), 'Mr Rao. Master bedroom: wardrobe 7 x 8 ft in laminate'
d = ask(admin, 'Make a quotation', use('prepare_quotation', requirements=notes, discount_percent=5), say('Tap the button.')).get_json()
ok('it prepares a quotation: what to quote goes to the button, nothing is saved', d['made'] == {'requirements': notes, 'discount': 5} and count() == n0)
real, got = ai_tools._ask, []
def fake_draft(feature, prompt, schema, max_tokens, n=1):
    got.append(prompt); ai_tools._count(feature, n)
    return schema(job_title='Bedroom', questions=[], customer_name='Mr Rao', rooms=[{'name': 'Master Bedroom', 'items': [
        {'kind': 'measured', 'name': 'Wardrobe', 'length_ft': 7, 'width_ft': 8, 'material': 'Laminates', 'work_type': 'Box Work'}]}]), {'in': 1, 'out': 1}
ai_tools._ask = fake_draft
page = admin.post('/projects/draft', data={'message': d['made']['requirements'], 'discount': '5'}).text
ai_tools._ask = real
ok('…the button opens the new quotation form filled in, with the discount, though Draft from a message is off', notes in got[0]
   and 'aiDraftNotes' in page and 'Mr Rao' in page and 'Wardrobe' in page and count() == n0 and not ai_tools.FEATURES['draft']['env'] in os.environ
   and __import__('re').search(r'name="discount_value"[^>]*value="5(\.0)?"', page))
ok('…too little to quote: no button', ask(admin, 'Make a quotation', use('prepare_quotation', requirements='a'), say('Which rooms?')).get_json()['made'] is None)
os.environ['AI_USES_MONTH'] = '0'
ok('…no AI uses left: no button', ask(admin, 'Make a quotation', use('prepare_quotation', requirements=notes), say('None left.')).get_json()['made'] is None
   and 'AI uses' in calls[-1]['messages'][-1]['content'][0]['content'])
os.environ.pop('AI_USES_MONTH'); setting(ai_tools.USAGE_KEY, '{}')

# …or from one of their templates: a button for each
none = ask(admin, 'Make a quotation', use('offer_templates'), say('Which rooms?'))
ok('no templates: none offered', none.get_json()['made'] is None and 'templates: none' in calls[0]['messages'][-1]['content'])
from app import quote_templates as QT
with app.test_request_context():
    room = lambda n: [{'name': n, 'items': [{'type': 'measured', 'name': 'Wardrobe', 'wood_type': 'Laminates', 'work_type': 'Box Work', 'count': 1, 'length': 7, 'width': 8}]}]
    QT.put('2 BHK basic', room('Template Room')); QT.put('Kitchen only', room('Other Room')); db.session.commit()
q = ask(admin, 'Make a quotation for Mr Rao', use('offer_templates', customer_name='Mr Rao', customer_mobile='98765 43210'), say('Start from one?')).get_json()['made']
ok('its templates are offered, with the customer they gave', {t['name'] for t in q['templates']} == {'2 BHK basic', 'Kitchen only'}
   and q['customer'] == {'name': 'Mr Rao', 'mobile': '98765 43210'} and '2 BHK basic' in calls[0]['messages'][-1]['content'])
q1 = ask(admin, 'the 2 bhk one', use('offer_templates', names=['2 bhk basic']), say('Here.')).get_json()['made']
ok('…only the one they chose', [t['name'] for t in q1['templates']] == ['2 BHK basic'])
page = admin.post('/assistant/template', data={'template': q1['templates'][0]['id'], 'name': 'Mr Rao', 'mobile': '98765 43210'}).text
ok('…its button opens the form with the template and the customer, nothing saved', 'Template Room' in page and 'value="Mr Rao"' in page and 'value="9876543210"' in page and count() == n0)
ok('…a deleted template: back to a new quotation', admin.post('/assistant/template', data={'template': 'gone'}).status_code == 302)

# Changing a saved quotation: a button that opens its edit form with the changes in it; nothing is saved
from app import extra_charges
from app.projects import _build_rooms_json
def saved():
    with app.test_request_context():
        p_ = db.session.get(Project, pid)
        return json.loads(_build_rooms_json(p_)), p_.discount_type, p_.customer_name
with app.test_request_context():
    extra_charges.save(pid, json.dumps([{'name': 'Delivery charges', 'amount': 2500}])); db.session.commit()
rooms0 = saved()[0]
i0 = next(n for n, i in enumerate(rooms0[0]['items']) if i['type'] == 'measured')
form_rooms = lambda html: json.loads(__import__('html').unescape(__import__('re').search(r'id="existing-rooms-data"[^>]*>(.*?)</script>', html, __import__('re').S).group(1)))
want = [{'do': 'change', 'room': 1, 'line': i0 + 1, 'length_ft': 9, 'width_ft': 7}, {'do': 'add', 'room': 1, 'kind': 'measured', 'name': 'Shoe Rack', 'length_ft': 3, 'width_ft': 4, 'material': 'Acrylic', 'work_type': 'Box Work'},
        {'do': 'add', 'room_name': 'Balcony', 'kind': 'measured', 'name': 'Storage'}]
m = ask(admin, 'change it', use('change_quotation', id=pid, changes=want, discount_percent=7, customer_name='New Name'), say('Tap it.')).get_json()['made']['edit']
page = admin.post('/assistant/edit', data={'token': m['token']}).text
now = form_rooms(page)
ok('a saved quotation: the changes are listed, and its edit form opens with them', len(m['said']) == 5 and 'aiChanges' in page and 'value="New Name"' in page
   and (now[0]['items'][i0]['length'], now[0]['items'][i0]['width'], now[0]['items'][i0]['area']) == (9, 7, 63 * (now[0]['items'][i0]['count'] or 1))
   and now[0]['items'][-1]['name'] == 'Shoe Rack' and now[0]['items'][-1]['wood_type'] == 'Acrylic' and now[-1]['name'] == 'Balcony' and now[-1]['items'][0]['pending'])
ok('…its other lines, discount and extra charges as they should be', [i for n, i in enumerate(now[0]['items'][:-1]) if n != i0] == [i for n, i in enumerate(rooms0[0]['items']) if n != i0]
   and now[1:-1] == rooms0[1:] and 'Delivery charges' in page and __import__('re').search(r'name="discount_value"[^>]*value="7(\.0)?"', page) and f'action="/projects/{pid}/edit"' in page)
ok('…nothing is saved yet', saved()[0] == rooms0 and saved()[2] == name)
m2 = ask(admin, 'remove', use('change_quotation', id=pid, changes=[{'do': 'remove', 'room': 1, 'line': 1}, {'do': 'rename_room', 'room': 1, 'room_name': 'Guest Room'}]), say('Ok')).get_json()['made']['edit']
now = form_rooms(admin.post('/assistant/edit', data={'token': m2['token']}).text)
ok('…a line removed, a room renamed', now[0]['name'] == 'Guest Room' and now[0]['items'] == rooms0[0]['items'][1:])
with app.app_context():
    db.session.get(Project, pid).customer_name = 'Someone Else'; db.session.commit()
r = admin.post('/assistant/edit', data={'token': m2['token']}, follow_redirects=True).text
ok('…changed by someone since: not opened', 'has changed since' in r and 'aiChanges' not in r)
with app.app_context():
    db.session.get(Project, pid).customer_name = name; db.session.commit()
bad = [ask(admin, 'x y', use('change_quotation', id=pid, **a), say('No')) for a in (
    {'changes': [{'do': 'remove', 'room': 1, 'line': 99}]}, {'changes': [{'do': 'change', 'room': 1, 'line': i0 + 1, 'material': 'Unobtainium'}]}, {'changes': []},
    {'changes': [{'do': 'change', 'room': 1, 'line': i0 + 1, 'rate': 5}]}, {'discount_percent': 200}, {'changes': [{'do': 'remove_room', 'room': n + 1} for n in range(len(rooms0))]})]
ok('…a wrong line, material or discount is told to the AI, with no button', all(b.get_json()['made'] is None for b in bad))
staff_try = ask(staff, 'x y', use('change_quotation', id=pid, discount_percent=5), say('No')).get_json()['made']
ok('…not for an employee without access, nor with another person\'s button', staff_try is None and 'aiChanges' not in staff.post('/assistant/edit', data={'token': m2['token']}, follow_redirects=True).text)

# The quotation form open on their screen: filled in there, from what the page sent; nothing saved
sheet = {'action': '/projects/new', 'customer': {'customer_name': '', 'mobile': '', 'email': '', 'address': ''}, 'discount': {'type': 'none', 'value': 0},
         'rooms': [{'k': 'room_1', 'name': 'Bedroom', 'items': [{'type': 'measured', 'k': 'item_1', 'name': 'Wardrobe', 'wood_type': 'Laminates', 'work_type': 'Box Work', 'count': 1, 'pending': True, 'half': [7, '', '', '']},
                                                               {'type': 'fixed', 'k': 'item_2', 'name': 'Hinges', 'quantity': 4, 'unit_price': 4321}]},
                   {'k': 'room_2', 'name': 'Hall', 'items': []}]}
setting(A.USAGE_KEY, '{}')
on_form = lambda c, form, **a: ask(c, 'fill it', use('change_open_form', **a), say('It is on the form.'), path='/projects/new', form=form)
got = on_form(admin, sheet, customer_name='Harshith', customer_mobile='98765 43210', discount_percent=5,
              changes=[{'do': 'change', 'room': 1, 'line': 1, 'length_ft': 7, 'width_ft': 8}, {'do': 'add', 'room': 2, 'kind': 'measured', 'name': 'TV Unit'}]).get_json()['made']['form']
text = calls[0]['messages'][-1]['content']
text = text if isinstance(text, str) else text[0]['text']
w = got['rooms'][0]['items']
ok('an open form: the AI is told what is on it', 'form is open' in text and 'Room 1: Bedroom' in text and '1. Wardrobe (size to fill in' in text and 'Hall (no lines)' in text and 'name: empty' in text)
ok('…the customer, discount and lines come back for the page to fill in, with their keys', got['customer'] == {'customer_name': 'Harshith', 'mobile': '9876543210'} and got['discount'] == ['percentage', 5]
   and w[0]['k'] == 'item_1' and (w[0]['length'], w[0]['width'], w[0]['area']) == (7, 8, 56) and 'pending' not in w[0] and 'half' not in w[0]
   and w[1] == sheet['rooms'][0]['items'][1] and got['rooms'][1]['k'] == 'room_2' and got['rooms'][1]['items'][0]['name'] == 'TV Unit' and 'k' not in got['rooms'][1]['items'][0])
loft = on_form(admin, sheet, changes=[{'do': 'add', 'room': 1, 'kind': 'line', 'name': 'Loft', 'length_ft': 2, 'width_ft': 8}]).get_json()['made']['form']['rooms'][0]['items'][-1]
ok('…furniture the AI calls a line keeps its size', (loft['type'], loft['length'], loft['width']) == ('measured', 2, 8))
only = on_form(admin, sheet, customer_name='Harshith').get_json()['made']['form']
ok('…only the name: the lines are left alone', only['rooms'] is None and only['discount'] is None and only['said'] == ["Customer's name: Harshith"])
ok('…no form open, or a broken one: told to the AI, nothing filled in', all(on_form(admin, f, customer_name='X').get_json()['made'] is None
   for f in (None, 'x', {}, {'rooms': [1], 'customer': {}}, {'rooms': [{'items': [{'name': 'x'}]}], 'customer': {}}, {**sheet, 'customer': {}})))
saving = lambda c, form: ask(c, 'save it', use('save_form'), say('Tap Save.'), path='/projects/new', form=form).get_json()['made']
ok('…asked to save it: a button for that, only with a form open', saving(admin, sheet) == {'save': True} and saving(admin, None) is None and count() == n0)

# A payment received: a card with the balance before and after, recorded once, by an admin
from app import billing
from app.models import Payment
def paid():
    with app.test_request_context():
        return [(p_.amount, p_.note) for p_ in Payment.query.filter_by(project_id=pid).order_by(Payment.id)], billing.balance(db.session.get(Project, pid))
pay = lambda c, **a: ask(c, '50000 advance received', use('record_payment', **{'id': pid, **a}), say('Tap it.')).get_json()['made']
had, due = paid()
tapped = lambda c, card: c.post('/assistant/apply', json={'token': card['token']})
card = pay(admin, amount=1000, note='Advance payment')['apply']
ok('a payment: a card with the balance before and after, not recorded yet', card['button'] == 'Record payment' and '1,000' in card['title'] and name in card['title']
   and card['rows'][1]['old'] == ai_tools._money(due) and card['rows'][1]['new'] == ai_tools._money(due - 1000) and card['rows'][2]['new'] == 'Advance payment' and paid() == (had, due))
ok('…not by an employee', pay(staff, amount=1000) is None and tapped(staff, card).status_code == 409 and paid() == (had, due))
twice = (tapped(admin, card).status_code, tapped(admin, card).status_code)
ok('…its button records it, once', twice == (200, 409) and paid() == (had + [(1000, 'Advance payment')], round(due - 1000, 2)) and 'Advance payment' in admin.get(f'/projects/{pid}').text)
ok('…more than the balance is pointed out', 'more than the balance' in pay(admin, amount=due + 5000)['apply']['note'])
ok('…no amount, a wrong quotation: no card', all(pay(admin, **a) is None for a in ({'amount': 0}, {'amount': -5}, {'amount': 'x'}, {'amount': 0.001}, {'amount': 5, 'id': 999999})))
with app.app_context():
    db.session.get(Project, pid).status = 'draft'; db.session.commit()
draft = pay(admin, amount=5)
with app.app_context():
    db.session.get(Project, pid).status = 'complete'; Payment.query.filter_by(project_id=pid, amount=1000).delete(); db.session.commit()
ok('…nor on a draft', draft is None)
setting(A.USAGE_KEY, '{}')
on_form(staff, sheet, customer_name='X')
text = calls[0]['messages'][-1]['content']
ok('…an employee who can\'t see rates: no prices in it', '4,321' not in str(text) and 'Hinges' in str(text))

# Rates and settings: a card with old and new, changed only by Apply, by an admin
from app import assistant_make as K, layout, units
def rates_now():
    with app.test_request_context():
        return {v['label']: v['rate'] for v in K.rate_rows().values()}
r0 = rates_now(); lam = [n for n in r0 if 'laminate' in n.lower() and 'Work' in n]
applied = lambda c, card: c.post('/assistant/apply', json={'token': card['token']})
card = ask(admin, 'raise', use('change_rates', changes=[{'do': 'percent', 'kind': 'material', 'name': 'laminate', 'percent': 10}, {'do': 'add', 'kind': 'fitting', 'name': 'Bottle Rack', 'rate': 1800, 'unit': 'nos'},
                                                  {'do': 'add', 'kind': 'material', 'name': 'Lacquer', 'rate': 1500}]), say('Tap Apply.')).get_json()['made']['apply']
ok('rates: a card with each old and new, not changed yet', len(card['rows']) == len(lam) + 2 and lam and rates_now() == r0 and any(x['old'] == 'new' for x in card['rows']))
ok('…an employee can\'t apply it, nor prepare one', applied(staff, card).status_code == 409 and rates_now() == r0
   and ask(staff, 'x y', use('change_rates', changes=[{'do': 'percent', 'kind': 'material', 'percent': 10}]), say('No')).get_json()['made'] is None)
ok('…nor one that was tampered with', admin.post('/assistant/apply', json={'token': card['token'][:-3] + 'abc'}).status_code == 409 and rates_now() == r0)
done, r1 = applied(admin, card), rates_now()
ok('…Apply changes them, and only them', done.status_code == 200 and all(r1[n] == int(r0[n] * 1.1 + 0.5) for n in lam) and r1['Bottle Rack'] == 1800
   and any(n.startswith('Lacquer') and v == 1500 for n, v in r1.items()) and all(r1[n] == v for n, v in r0.items() if n not in lam))
ok('…a second tap changes nothing', applied(admin, card).status_code == 409 and rates_now() == r1)
ok('…a name that isn\'t there: no card', ask(admin, 'x y', use('change_rates', changes=[{'do': 'set', 'kind': 'material', 'name': 'Nope', 'rate': 5}]), say('No')).get_json()['made'] is None)
setting('payment_terms', '<ol><li>50% <b>advance</b></li><li>50% on delivery</li></ol>'); setting('bank_name', 'Test Bank')
ask(admin, 'terms?', use('read_settings'), say('Here.'))
seen = calls[-1]['messages'][-1]['content'][0]['content']
ok('settings: the ones it can change are read, as plain lines; never the bank', '50% advance\n50% on delivery' in seen and 'Test Bank' not in seen)
card = ask(admin, 'change', use('change_settings', changes=[{'setting': 'payment_terms', 'value': '50% advance\n40% on delivery\n10% after'}, {'setting': 'quote_valid_days', 'value': '15'}]), say('Tap.')).get_json()['made']['apply']
with app.test_request_context():
    before_apply = K._get('payment_terms')
ok('…a card; Apply saves them', before_apply == '50% advance\n50% on delivery' and 'formatting' in card['note'] and applied(admin, card).status_code == 200)
with app.test_request_context():
    ok('…saved', K._get('payment_terms') == '50% advance\n40% on delivery\n10% after' and layout.valid_days() == 15)
ok('…not the company name, bank or a wrong value; not by an employee', all(ask(c, 'x y', use('change_settings', changes=[{'setting': k, 'value': v}]), say('No')).get_json()['made'] is None
   for c, k, v in ((admin, 'company_name', 'X'), (admin, 'bank_name', 'X'), (admin, 'quote_valid_days', 'soon'), (admin, 'area_unit', 'acre'), (staff, 'quote_valid_days', '9')))
   and 'admin' in (ask(staff, 'x y', use('read_settings'), say('No')), calls[-1]['messages'][-1]['content'][0]['content'])[1])
with app.test_request_context():
    extra_charges.save(pid, '[]'); db.session.commit()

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
setting(A.USAGE_KEY, '{}')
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
