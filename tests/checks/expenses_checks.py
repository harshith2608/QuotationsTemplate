"""Expenses (app/expenses.py): money spent on a quotation's job, next to the payments received. Admins only."""
from datetime import timedelta
from sqlalchemy import text
from app import create_app, db, expenses, reports
from app.models import Expense, Payment, Project

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})
staff = app.test_client(); staff.post('/login', data={'username': 'demo-staff', 'password': 'demo1234'})

with app.app_context():
    ok('the expenses table is there after the database update', expenses.ready())
    p = next(p for p in Project.query.filter(Project.status != 'draft').all()
             if sum(x.amount for x in Payment.query.filter_by(project_id=p.id)) > 0)
    pid, received = p.id, sum(x.amount for x in Payment.query.filter_by(project_id=p.id))
    today = expenses.today_ist()

v = c.get(f'/projects/{pid}').text
ok('the quotation shows the Expenses card and Add Expense to an admin', 'id="expenses"' in v and 'Add Expense' in v
   and 'No expenses yet' in v)
ok('the help manual explains it', 'Track what you spend on a job' in c.get('/help').text or
   'Track what you spend on a job' in c.get('/help?q=expense').text)

r = c.post(f'/projects/{pid}/expenses/add', data={'amount': '42000', 'spent_on': today.isoformat(), 'category': 'Material',
                                                  'paid_to': 'Sri Sai Plywoods', 'mode': 'UPI', 'note': '20 sheets 18 mm BWR'})
c.post(f'/projects/{pid}/expenses/add', data={'amount': '15,500', 'spent_on': (today - timedelta(days=3)).isoformat(),
                                              'category': 'Labour', 'paid_to': 'Carpenter Ramesh', 'mode': 'Cash'})
ok('Add Expense saves and goes back to the card', r.status_code == 302 and r.headers['Location'].endswith('#expenses'))
with app.app_context():
    rows = expenses.for_project(pid)
    raw = db.session.execute(text('SELECT amount, paid_to FROM expenses WHERE project_id = :p'), {'p': pid}).all()
ok('two expenses, newest first', [e.amount for e in rows] == [42000.0, 15500.0] and rows[0].category == 'Material')
ok('amount and who was paid are encrypted in the database', all('42000' not in (a or '') and 'Sri Sai' not in (t or '')
                                                               for a, t in raw))

v = c.get(f'/projects/{pid}').text
ok('the card: spent and in hand (received − spent)', '57,500' in v and
   f'{received - 57500:,.2f}'.lstrip('-')[:3] in v)
ok('by type and the list', 'Material: &#8377;42,000' in v and 'Labour: &#8377;15,500' in v and 'Carpenter Ramesh' in v
   and '20 sheets 18 mm BWR' in v)
ok('profit so far', 'Profit so far' in v)

ok('no amount: refused', 'Please enter the amount spent' in c.post(f'/projects/{pid}/expenses/add', data={'amount': '0'},
                                                                   follow_redirects=True).text)
ok('a date in the future: refused', 'be in the future' in c.post(
    f'/projects/{pid}/expenses/add', data={'amount': '10', 'spent_on': (today + timedelta(days=5)).isoformat()},
    follow_redirects=True).text)
c.post(f'/projects/{pid}/expenses/add', data={'amount': '900', 'category': 'Bribe', 'mode': 'Gold'})
with app.app_context():
    odd = Expense.query.filter_by(project_id=pid).order_by(Expense.id.desc()).first()
    oid = odd.id
ok('no date = today; an unknown type is Other, an unknown mode is left out', odd.spent_on == today and odd.category == 'Other'
   and odd.mode is None)

sv = staff.get(f'/projects/{pid}')
ok('staff never see expenses', 'id="expenses"' not in sv.text and 'Sri Sai' not in sv.text)
ok('staff can\'t add or delete one', staff.post(f'/projects/{pid}/expenses/add', data={'amount': '5'}).status_code in (302, 403)
   and staff.post(f'/projects/{pid}/expenses/{oid}/delete').status_code in (302, 403))
with app.app_context():
    ok('… and nothing changed', len(expenses.for_project(pid)) == 3)

other = None
with app.app_context():
    other = Project.query.filter(Project.id != pid).first().id
ok('deleting through another quotation: not found', c.post(f'/projects/{other}/expenses/{oid}/delete').status_code == 404)
c.post(f'/projects/{pid}/expenses/{oid}/delete')
with app.app_context():
    ok('delete removes it', [e.amount for e in expenses.for_project(pid)] == [42000.0, 15500.0])

rep = c.get('/admin/reports').text
with app.app_context():
    built = reports.build()
ok('Reports: Spent on jobs, by month and year', 'Spent on jobs' in rep and built['has_expenses']
   and built['total']['spent'] == 57500.0 and '57,500' in rep)

# a quotation without invoices can still be deleted, with its expenses
with app.app_context():
    from app import billing
    q = next(p for p in Project.query.filter(Project.id != pid).all() if not billing.invoices(p))
    qid = q.id
c.post(f'/projects/{qid}/expenses/add', data={'amount': '1000'})
r = c.post(f'/projects/{qid}/delete')
with app.app_context():
    ok('deleting a quotation deletes its expenses', db.session.get(Project, qid) is None
       and Expense.query.filter_by(project_id=qid).count() == 0)
