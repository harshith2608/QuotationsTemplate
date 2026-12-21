"""The contact footer on the quotation PDFs (app/pdf_footer.py): off by default; when on, Instagram, WhatsApp and email
(and website) at the bottom of every page but the first, as links; Company phone / email when those boxes are empty; not on invoices."""
import io
from pypdf import PdfReader
from app import create_app, db, pdf_footer, presentation
from app.models import AppSetting, Invoice, Project

ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
app = create_app('development'); app.config['WTF_CSRF_ENABLED'] = False
c = app.test_client(); c.post('/login', data={'username': 'demo-admin', 'password': 'demo1234'})

with app.app_context():
    p = next(x for x in Project.query.filter(Project.status != 'draft').all() if x.final_total > 0)
    inv = Invoice.query.first()
    pid, inv_url = p.id, f'/projects/{inv.project_id}/invoices/{inv.id}/pdf'
    presentation.set_enabled(True)                       # a title page first: the PDF has several pages
    AppSetting.set('company_mobile', '98480 12345'); AppSetting.set('company_email', 'office@nest.example')
    db.session.commit()


def pages(url):
    r = c.get(url)
    assert r.status_code == 200, (url, r.status_code)
    reader = PdfReader(io.BytesIO(r.data))
    out = []
    for pg in reader.pages:
        links = [a.get_object().get('/A', {}).get('/URI') for a in (pg.get('/Annots') or [])]
        out.append((pg.extract_text() or '', [u for u in links if u]))
    return out


s = c.get('/admin/settings?tab=documents').text
ok('Settings → Quotation PDFs: a "Footer with your contacts" card, off, Company phone and email shown as the defaults',
   'Footer with your contacts' in s and 'id="pdf_footer" value="1" >' in s.replace('  ', ' ')
   and 'placeholder="98480 12345"' in s and 'placeholder="office@nest.example"' in s)
ok('off: no footer on the quotation PDF', not any('Instagram' in t for t, _ in pages(f'/projects/{pid}/pdf/customer')))

r = c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'pdf_footer': ['0', '1'],
                                    'pdf_footer_instagram': 'https://www.instagram.com/nest.grain/?hl=en',
                                    'pdf_footer_whatsapp': '', 'pdf_footer_email': '', 'pdf_footer_website': ''},
           follow_redirects=True)
with app.app_context():
    ok('switched on; an Instagram link is kept as @name', pdf_footer.on() and pdf_footer.saved()['instagram'] == '@nest.grain')
cust = pages(f'/projects/{pid}/pdf/customer')
rest = cust[1:]
ok('page 1 has no footer', 'Instagram' not in cust[0][0] and not any('instagram.com' in u for u in cust[0][1]))
ok(f'every other page ({len(rest)}) has Instagram, WhatsApp and email (Company phone and email: the boxes are empty)',
   len(rest) >= 1 and all('@nest.grain' in t and '98480 12345' in t and 'office@nest.example' in t for t, _ in rest))
ok('…each one a link: instagram.com, wa.me (with 91), mailto', all(
    'https://instagram.com/nest.grain' in u and 'https://wa.me/919848012345' in u and 'mailto:office@nest.example' in u
    for _, u in rest))
full = pages(f'/projects/{pid}/pdf')
ok('no website typed: none in the footer', not any('Website' in t for t, _ in rest))
ok('the full quotation PDF has it too (not page 1)', 'Instagram' not in full[0][0] and all('@nest.grain' in t for t, _ in full[1:]))
ok('invoices don\'t', not any('@nest.grain' in t for t, _ in pages(inv_url)))

c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'pdf_footer': ['0', '1'],
                                'pdf_footer_instagram': '@nest.grain', 'pdf_footer_whatsapp': '+91 90000 11111',
                                'pdf_footer_email': 'hello@nest.example', 'pdf_footer_website': 'https://www.nestgrain.example/'})
t, links = pages(f'/projects/{pid}/pdf/customer')[1]
ok('a website: shown without https://, as a link', 'www.nestgrain.example' in t and 'https://' not in t
   and 'https://www.nestgrain.example' in links)
ok('their own WhatsApp and email are used instead of Company\'s', '+91 90000 11111' in t and 'hello@nest.example' in t
   and '98480 12345' not in t)
r = c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'pdf_footer': ['0', '1'],
                                    'pdf_footer_instagram': 'nest grain!', 'pdf_footer_whatsapp': '12',
                                    'pdf_footer_email': 'not-an-email', 'pdf_footer_website': 'not a site'},
           follow_redirects=True)
with app.app_context():
    kept = pdf_footer.saved()
ok('a wrong Instagram name, number or email is refused with a message, and the old one kept',
   'Instagram name like @yourfirm' in r.text and 'WhatsApp number' in r.text and 'doesn&#39;t look right' in r.text
   and 'www.yourfirm.com.' in r.text and kept == {'instagram': '@nest.grain', 'whatsapp': '+91 90000 11111',
                                                  'email': 'hello@nest.example', 'website': 'www.nestgrain.example'})
c.post('/admin/settings', data={'section': 'documents', 'initial_layout': 'rooms', 'pdf_footer': '0'})
with app.app_context():
    ok('switched off again: the details stay saved', not pdf_footer.on() and pdf_footer.saved()['instagram'] == '@nest.grain')
ok('…and the PDF has no footer', not any('@nest.grain' in t for t, _ in pages(f'/projects/{pid}/pdf/customer')))
with app.app_context():
    ok('instagram_handle / wa_digits', pdf_footer.instagram_handle('@a.b_c') == '@a.b_c'
       and pdf_footer.instagram_handle('instagram.com/xyz') == '@xyz' and pdf_footer.instagram_handle('a b') == ''
       and pdf_footer.wa_digits('98480 12345') == '919848012345' and pdf_footer.wa_digits('+91 98480-12345') == '919848012345')
