"""Presentation pages (app/presentation.py): off by default; on, the customer's PDF opens with a title page (the firm,
then "Prepared for" the client) and About us, and ends with Next steps and the thank-you; texts from Settings or a
price list file; an empty About us leaves its page out."""
import io, json, re
from pypdf import PdfReader
from app import create_app, db, presentation, price_list
from app.models import Project

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})
pages = lambda u: [re.sub(r'\s+', ' ', p.extract_text()) for p in PdfReader(io.BytesIO(c.get(u).data)).pages]

with app.app_context():
    p = next(x for x in Project.query.filter(Project.status != 'draft').all() if x.final_total > 0)
    pid, cname = p.id, p.customer_name
before = pages(f'/projects/{pid}/pdf/customer')
ok('off by default: the PDF starts with the quotation, no title / About / Next steps pages',
   'CUSTOMER QUOTATION' in before[0] and not any('Next steps' in t or 'Prepared for' in t for t in before)
   and 'id="presentation"' not in c.get('/admin/settings?tab=documents').text)

with app.app_context():
    presentation.set_enabled(True); db.session.commit()
s = c.get('/admin/settings?tab=documents').text
ok('on: Settings → Quotation PDFs has About us and Next steps', 'id="presentation"' in s and 'name="about_us"' in s
   and 'name="next_steps"' in s)
c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms',
                                'about_us': 'We design homes in Pune since 2012.\n\n- 300+ homes\n- Own factory',
                                'next_steps': '1. Confirm the quotation\n2. Site measurement'})
after = pages(f'/projects/{pid}/pdf/customer')
ok('page 1: the firm, then "Prepared for" the client, the date (no quotation number)', 'Prepared for' in after[0]
   and cname in after[0] and 'Quotation no' not in after[0] and 'Prepared by' in after[0] and 'Demo Interiors' in after[0])
ok('page 2: About us, with the list', after[1].startswith('About ') and 'since 2012' in after[1] and '300+ homes' in after[1])
ok('page 3: the quotation (client details not repeated)', 'CUSTOMER QUOTATION' in after[2] and 'Customer Details' not in after[2])
ok('last page: Next steps (numbering cleaned) and the thank-you', 'Next steps' in after[-1] and 'Confirm the quotation' in after[-1]
   and '1. 1.' not in after[-1] and 'Thank you for choosing' in after[-1] and 'Thank you for choosing' not in after[-2])
# The rich text editors: headings, colours, alignment and lists, cleaned before saving
s2 = c.get('/admin/settings?tab=documents').text
ok('Settings: rich text editors (Quill), with the plain text saved before shown as formatted text',
   'quill@2.0.3' in s2 and 'class="ki-rich' in s2 and '&lt;ul&gt;&lt;li data-list=&#34;bullet&#34;&gt;300+ homes' in s2.replace('&quot;', '&#34;'))
c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms',
    'about_us': '<h2 class="ql-align-center">Our <span style="color: rgb(201, 162, 39);">story</span></h2>'
                '<p class="ql-align-justify" onclick="x()">We <strong>design</strong> homes.<script>alert(1)</script></p>'
                '<ol><li data-list="bullet"><span class="ql-ui" contenteditable="false"></span>Own factory</li></ol>'
                '<img src="https://evil.example/x.png"><a href="javascript:alert(1)">click</a>',
    'next_steps': '<ol><li data-list="ordered">Approve</li><li data-list="ordered">Pay the <u>advance</u></li></ol>'})
with app.app_context():
    from app.models import AppSetting
    saved = AppSetting.get('about_us')
ok('saved HTML is cleaned: no script, event, image or link; colour and alignment kept', '<script' not in saved
   and 'onclick' not in saved and '<img' not in saved and 'href' not in saved and 'ql-ui' not in saved
   and 'color: #c9a227' in saved and 'ql-align-center' in saved)
rich = pages(f'/projects/{pid}/pdf/customer')
ok('PDF: About us with the heading, text and list; Next steps numbered as written',
   'Our story' in rich[1] and 'We design homes.' in rich[1] and 'Own factory' in rich[1] and 'alert' not in rich[1]
   and '1. Approve' in rich[-1] and '2. Pay the advance' in rich[-1])
c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'about_us': '', 'next_steps': ''})
empty = pages(f'/projects/{pid}/pdf/customer')
ok('no About us written: that page is left out; no steps: the usual ones', not any(t.startswith('About ') for t in empty)
   and 'booking advance' in empty[-1] and 'Prepared for' in empty[0] and 'CUSTOMER QUOTATION' in empty[1])
# Photos under About us: they fill the rest of its page
from PIL import Image
def shot(w, h, colour='#8a6'):
    b = io.BytesIO(); Image.new('RGB', (w, h), colour).save(b, 'JPEG'); b.seek(0); return b
def save(about='', keep=(), new=()):
    return c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'about_us': about, 'next_steps': '',
        'about_photos_shown': '1', 'about_photo': [str(i) for i in keep],
        'about_photos_new': [(f, f'p{n}.jpg') for n, f in enumerate(new)]}, content_type='multipart/form-data', follow_redirects=True).text
def ids():
    with app.app_context():
        return presentation.photos()
def pics(page):
    return len(page.images)
reader = lambda: PdfReader(io.BytesIO(c.get(f'/projects/{pid}/pdf/customer').data)).pages
save('We design homes.', new=[shot(1600, 1200), shot(900, 1600), shot(3000, 2000)])
three = ids()
r3 = reader()
ok('About us photos: saved in order and printed on the About us page itself, no page added', len(three) == 3
   and 'We design homes.' in r3[1].extract_text() and pics(r3[1]) == 3 and len(r3) == len(empty) + 1)
s3 = c.get('/admin/settings?tab=documents').text
ok('Settings shows them, to reorder or remove', all(f'name="about_photo" value="{i}"' in s3 for i in three))
with app.app_context():
    from app.models import ItemImage
    ok('stored at print size, not full size', max(db.session.get(ItemImage, three[2]).width, 0) == presentation.PHOTO_SIDE)
save('We design homes.', keep=[three[2], three[0], 999999, 'x'])
ok('reordered and one removed; an id that was never theirs is ignored', ids() == [three[2], three[0]])
c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'about_us': 'Same.', 'next_steps': ''})
ok('a save without the photos part leaves them alone', len(ids()) == 2)
t = save('Same.', keep=ids(), new=[io.BytesIO(b'not a photo'), shot(800, 600)])
ok('a file that is not a photo is refused, the good one still added', 'readable photo' in t and len(ids()) == 3)
t = save('Same.', keep=ids(), new=[shot(800, 600, f'#{n}{n}8') for n in range(5)])
ok('six at most', len(ids()) == 6 and 'Up to 6 photos' in t)
save('<p>' + '</p><p>'.join(['A long line about our work and our homes. ' * 3] * 22) + '</p>', keep=ids())
rl = reader()
ok('text that fills the page: the photos go on the next one, before the quotation', pics(rl[1]) == 0 and pics(rl[2]) == 6
   and 'CUSTOMER QUOTATION' in rl[3].extract_text())
save('', keep=ids()[:1])
r1 = reader()
ok('photos without text: the page still prints', r1[1].extract_text().strip().startswith('About ') and pics(r1[1]) == 1)
save('')
ok('no text and no photos: the page is left out', ids() == [] and len(reader()) == len(empty))
good = True
for sizes in ([(4, 3)], [(3, 4)], [(4, 3)] * 2, [(3, 4), (4, 3), (4, 3)], [(16, 9)] * 4, [(3, 4)] * 5, [(4, 3), (3, 4)] * 3, [(10, 1), (1, 10)]):
    for height in (150, 330, 640):
        got = presentation.photo_layout(sizes, 500, height)
        inside = all(x > -.5 and x + w < 500.5 and y > -.5 and y + h < height + .5 for _, x, y, w, h in got)
        apart = all(a[1] + a[3] <= b[1] + .5 or b[1] + b[3] <= a[1] + .5 or a[2] + a[4] <= b[2] + .5 or b[2] + b[4] <= a[2] + .5
                    for k, a in enumerate(got) for b in got[k + 1:])
        good = good and inside and apart and [g[0] for g in got] == list(range(len(sizes)))
ok('any mix of photos fits the space, in order, none overlapping', good)

with app.app_context():
    r = price_list.apply(price_list.parse(json.dumps({'options': {'presentation': True},
                                                      'settings': {'about_us': 'From the file.'}}).encode()), replace_settings=True)
    ok('a price list file can turn them on and bring About us', presentation.enabled() and 'presentation pages on'
       in price_list.summary_text(r) and presentation.content()['about'] == ['From the file.'])
    presentation.set_enabled(False); db.session.commit()
ok('off again: back to the usual PDF', len(pages(f'/projects/{pid}/pdf/customer')) == len(before))

# Tables in the rich text editors (app/richtext.py): kept when saved, printed as a table in the PDF's sections
from app import richtext
from app.models import AppSetting
raw = ('<p>Stages:</p><table><tbody><tr><td data-row="row-a1"><strong>Stage</strong></td><td data-row="row-a1" '
       'onclick="x()">Share</td></tr><tr><td data-row="row-b2">Advance</td><td data-row="row-b2">10%</td></tr>'
       '<tr><td data-row="row-c3">Handover</td><td data-row="row-c3"><br></td></tr></tbody></table>')
kept = richtext.clean(raw)
ok('a table is kept when saved (cells keep their row; nothing else added)', '<table>' in kept and 'data-row="row-b2"' in kept
   and 'onclick' not in kept)
tb = [b for b in richtext.blocks(kept) if b['kind'] == 'table']
ok('read as rows of cells (an empty cell stays a cell)', tb and tb[0]['rows'] == [['<b>Stage</b>', 'Share'], ['Advance', '10%'],
                                                                                 ['Handover', '']])
with app.app_context():
    AppSetting.set('payment_terms', kept); db.session.commit()
text = ' '.join(pages(f'/projects/{pid}/pdf/customer'))
ok('the PDF prints the table under Payment Terms', 'Payment Terms' in text and 'Stage Share Advance 10% Handover' in text)
with app.app_context():
    AppSetting.set('payment_terms', ''); db.session.commit()
