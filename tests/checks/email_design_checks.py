"""The designed look of QuoteRoom's emails to businesses (app/email_design.py) and Messages' Preview email."""
from app import create_app, email_design, texts, subscription

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development')

body = ("Hello Ravi,\n\nThanks!\n\nBusiness: Kumar Woodcraft\nYour app: https://k.example\nPlan: 12 months\n\n"
        "Choose a plan in your app: https://k.example/plan\n\nhttps://pay.example/x\n\nSee https://docs.example for more.")
h = email_design.page(body, 'Payment received', buttons={'https://k.example': 'Open your app',
                                                          'https://k.example/plan': 'Choose a plan',
                                                          'https://pay.example/x': 'Pay now'})
ok('the website\'s header (pine, yellow line, QuoteRoom) and the subject as the heading',
   '#1f4d3f' in h and '#f2b705' in h and 'Quote<span' in h and 'Payment received</td>' in h)
ok('"Label: value" lines become a details box, with its link\'s button under it',
   'Kumar Woodcraft</td>' in h and h.index('Kumar Woodcraft') < h.index('>Open your app<'))
ok('a line ending with a button\'s link keeps its words, the link becomes the button', 'Choose a plan in your app:' in h
   and '>Choose a plan<' in h and '>Pay now<' in h)
ok('other links stay links in the text; the footer has the website and WhatsApp', 'href="https://docs.example"' in h
   and 'quote-room.co.in' in h and 'wa.me/916301598072' in h)
ok('no page title (some mail apps show it as a line above the email); the tagline', '<title>' not in h
   and 'Quotating made simpler' in h)
ok('text is escaped', '&lt;b&gt;' in email_design.page('<b>hi</b>'))
tracked = []
h2 = email_design.page('Open:\nhttps://k.example', href=lambda u: (tracked.append(u), f'https://c/e/c/t/{len(tracked)-1}')[1],
                       buttons={'https://k.example': 'Open your app'}, pixel='https://c/e/o/t.gif')
ok('tracked links and the open image (console emails)', 'https://c/e/c/t/0' in h2 and 'https://c/e/o/t.gif' in h2)

with app.app_context():
    s, p = texts.preview('pay_receipt')
    ok('Preview email (Messages): the receipt with example values, details box and button', 'Kumar Woodcraft' in p
       and '>Open your app<' in p and s.startswith('Payment received'))
    s, p = texts.preview('pay_link', 'Pay {amount} today', 'Hi! Pay here:\n\n{link}')
    ok('…what\'s typed, before saving (the payment link as a Pay now button)', s == 'Pay ₹5,999 today' and '>Pay now<' in p)
    s, p = texts.preview('remind_trial_end')
    ok('…the trial-ended reminder with Choose a plan', '>Choose a plan<' in p)
