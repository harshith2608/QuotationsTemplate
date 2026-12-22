"""The website for search engines: the pages for people searching, sitemap, robots.txt, and the demo kept out."""
import io, os, re
from pypdf import PdfReader
ok = lambda label, cond: print(('PASS ' if cond else 'FAIL ') + label)
from app import create_app, search_pages


def client(**env):
    for k in ('MARKETING_SITE', 'DEMO_MODE'):
        os.environ.pop(k, None)
    os.environ.update(env)
    return create_app('development').test_client()


c = client()
ok('a business\'s own app has none of it', all(c.get(u).status_code == 404 for u in
   ['/' + k for k in search_pages.PAGES] + ['/sitemap.xml', '/robots.txt']))
ok('and its pages get no search-engine header from here', 'X-Robots-Tag' not in c.get('/login').headers)

c = client(MARKETING_SITE='1', DEMO_MODE='1', MARKETING_WHATSAPP='919876543210')
pages = {k: c.get('/' + k) for k in search_pages.PAGES}
html = {k: r.text for k, r in pages.items()}
ok('every page opens, kept by the CDN, open to search engines', all(r.status_code == 200 and 'X-Robots-Tag' not in r.headers
   and 's-maxage=' in r.headers.get('Cache-Control', '') for r in pages.values()))
first = lambda pat, t: (re.search(pat, t, re.S) or [None, ''])[1].strip()
titles = {first(r'<title>(.*?)</title>', t) for t in html.values()}
abouts = {first(r'<meta name="description" content="(.*?)"', t) for t in html.values()}
ok(f'each has its own title and description, short enough to show {sorted(map(len, titles | abouts))}', len(titles) == len(abouts) == 4
   and all(0 < len(t) <= 65 for t in titles) and all(70 <= len(a) <= 165 for a in abouts))
ok('one h1, and its own address as canonical', all(t.count('<h1') == 1 and re.search(rf'rel="canonical" href="http[^"]*/{k}"', t)
   for k, t in html.items()))
ok('trial button and WhatsApp number on each', all('data-trial>' in t and '+91 98765 43210' in t for t in html.values()))
for k, t in html.items():
    s = search_pages.sample(search_pages.SAMPLES[k])
    ok(f'{k}: lines add up to its total', s['subtotal'] == sum(l['amount'] for x in s['sections'] for l in x['lines'])
       and s['total'] == s['subtotal'] + s['gst'])
home = c.get('/').text
ok('linked from the bottom of the home page', all(f'href="/{k}"' in home[home.index('<footer'):] for k in search_pages.PAGES))

pdf = c.get('/static/' + search_pages.SAMPLE_PDF)
text = '\n'.join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages)
total = search_pages.sample(search_pages.TWO_BHK)['total']
from app.numbers import inr
ok(f'free sample PDF: linked, and the same total as the page ({total})', search_pages.SAMPLE_PDF in html['interior-quotation-format']
   and pdf.status_code == 200 and inr(total, 0) in text and inr(total, 0) in html['interior-quotation-format'])

robots, sitemap = c.get('/robots.txt'), c.get('/sitemap.xml')
ok('robots.txt blocks nothing (noindex must be readable) and names the sitemap', robots.mimetype == 'text/plain'
   and re.search(r'^Disallow:\s*$', robots.text, re.M) and re.search(r'^Sitemap: http\S+/sitemap\.xml$', robots.text, re.M))
urls = re.findall(r'<loc>(.*?)</loc>', sitemap.text)
paths = ['/' + u.split('/', 3)[3] for u in urls]
ok(f'sitemap lists the public pages, each opens and may be listed {paths}', {'/', '/privacy', '/terms', *('/' + k for k in search_pages.PAGES)} <= set(paths)
   and all((r := c.get(p)).status_code == 200 and 'X-Robots-Tag' not in r.headers for p in paths))

d = c.get('/demo', follow_redirects=True)
hidden = [c.get(u) for u in ('/projects', '/projects/new', '/projects/1', '/projects/1/pdf', '/demo')]
ok('the demo\'s quotations and PDFs stay out of search engines', d.status_code == 200 and hidden[2].status_code == 200
   and all('noindex' in r.headers.get('X-Robots-Tag', '') for r in [d, *hidden]))
ok('sign-in too', 'noindex' in client(MARKETING_SITE='1').get('/login').headers.get('X-Robots-Tag', ''))
