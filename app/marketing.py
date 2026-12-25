"""
Public marketing page for the product itself (not for a client's business).

Every client deployment runs this same code, so the page is OFF by default and
returns 404. Turn it on only on your own demo/marketing deployment:

    MARKETING_SITE=1
    MARKETING_PRODUCT_NAME=QuoteRoom
    MARKETING_WHATSAPP=919876543210          # country code + number, digits only
    META_PIXEL_ID=...                        # optional
    META_LEAD_VALUE=1000                     # optional: ₹ value sent with each trial request (Lead event)
    GOOGLE_ADS_ID=AW-...                     # optional
    GOOGLE_ADS_CONVERSION=AW-.../label       # optional, fired on WhatsApp clicks
    MARKETING_LEGAL_NAME, MARKETING_CONTACT_EMAIL, MARKETING_ADDRESS,
    MARKETING_JURISDICTION, MARKETING_LEGAL_UPDATED  # used on /privacy and /terms
    MARKETING_PRIVACY_URL / MARKETING_TERMS_URL      # optional: link to externally hosted policies instead
    LEADS_PASSWORD=...                       # opens /leads (free-trial requests); unset → /leads is 404

Ad tags (Meta Pixel, Google) load only after the visitor accepts the cookie notice.
"Start free trial" opens a short form (name, phone, business type); requests are stored
encrypted in the leads table, which survives the nightly demo reset.

With MARKETING_SITE=1, signed-out visitors to / also see the landing page.

Tutorial videos (YouTube) are kept in the tutorials table and managed from the ops console
(Tutorials). No video with a YouTube link → no Tutorials page or header link.
"""
import csv
import hashlib
import hmac
import io
import os
import re
from datetime import datetime, timedelta
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import undefer
from flask import Blueprint, Response, abort, current_app, jsonify, redirect, render_template, request, url_for

from . import search_pages
from .numbers import inr

marketing_bp = Blueprint('marketing', __name__)


def _env(name, default=''):
    return (os.environ.get(name) or default).strip()


def marketing_enabled():
    return _env('MARKETING_SITE').lower() in ('1', 'true', 'yes', 'on')


def _display_number(digits):
    """919876543210 → +91 98765 43210 (falls back to +digits)."""
    if len(digits) == 12 and digits.startswith('91'):
        return f'+91 {digits[2:7]} {digits[7:]}'
    return f'+{digits}' if digits else ''


def _context():
    """Values shared by every marketing page, all from env vars."""
    wa_number = re.sub(r'\D', '', _env('MARKETING_WHATSAPP', '919999999999'))
    product = _env('MARKETING_PRODUCT_NAME', 'QuoteRoom')
    google_ads_id = _env('GOOGLE_ADS_ID')
    google_conv = _env('GOOGLE_ADS_CONVERSION')
    from .signup import website_sells
    from . import business
    offered = {k for k in BUSINESS_TYPES if business.offered(k)}   # the console's Features → Kinds of business
    from . import ai_calls, pricing
    price_data = pricing.load()                                     # the console's Pricing
    return dict(
        ai_calls=ai_calls.website_on(),    # the console's AI calls: the form and the privacy policy say who may call
        product=product,
        legal_name=_env('MARKETING_LEGAL_NAME', product),
        contact_email=_env('MARKETING_CONTACT_EMAIL'),
        business_address=_env('MARKETING_ADDRESS'),
        jurisdiction=_env('MARKETING_JURISDICTION'),
        legal_updated=_env('MARKETING_LEGAL_UPDATED', '25 December 2026'),
        wa_number=wa_number,
        wa_display=_display_number(wa_number),
        meta_pixel_id=re.sub(r'\D', '', _env('META_PIXEL_ID')),
        lead_value=_lead_value(),
        google_ads_id=google_ads_id if re.fullmatch(r'AW-\d+', google_ads_id) else '',
        google_ads_conversion=google_conv if re.fullmatch(r'AW-\d+/[\w-]+', google_conv) else '',
        privacy_url=_env('MARKETING_PRIVACY_URL') or url_for('marketing.privacy'),
        terms_url=_env('MARKETING_TERMS_URL') or url_for('marketing.terms'),
        home_url=url_for('main.index'), search_pages=search_pages.PAGES,
        year=datetime.utcnow().year,
        demo_video=youtube_id(_env('MARKETING_DEMO_VIDEO', 'cJgZoWVaB80')) or 'cJgZoWVaB80',
        has_tutorials=bool(tutorials()),
        business_types=[(k, 'Others' if k == 'other' else v) for k, v in BUSINESS_TYPES.items() if k in offered],
        sells=website_sells(),             # the plan buttons set up the app and take the payment (else WhatsApp)
        call_back=not website_sells(),     # self-serve off (console → Features → Website sign-ups): we call them
        ai_plans=ai_plans(), plan_names=plan_names(price_data), plan_values=pricing.prices(price_data),
        pricing=pricing, price_data=price_data, **_shown_plans(price_data),
        refer=_refer_settings(),           # the console's Partner program: the Partner code box on the trial form
        vercel_analytics=bool(os.environ.get('VERCEL')),   # visitors counted by Vercel Web Analytics (no cookie, no database)
    )


def _refer_settings():
    try:
        from . import referrals
        return referrals.settings()
    except Exception:
        return None


def _shown_plans(data):
    """The pricing cards: the plans shown (those with AI only with AI_PLANS=1; not the Workshop plans, sold in the
    app) and their lengths, in order."""
    from . import pricing
    shown = [k for k in pricing.offered(data, level='') + pricing.offered(data, level='_ai')
             if ai_plans() or not k.endswith('_ai')]
    shown.sort(key=pricing.ALL.index)
    return {'plans_shown': shown, 'plan_lengths': list(dict.fromkeys(pricing.length(k) for k in shown))}


def plan_names(data=None):
    """{'1y': ('12-month plan', '₹5,999'), …}: each plan offered now, as on the pricing cards."""
    from . import pricing
    from .plan import PLANS
    p = pricing.prices(data)
    return {k: (PLANS[k], f'₹{inr(p[k], 0)}') for k in pricing.offered(data)}


def call_url():
    """"Book a call with us": the console's public booking page (next to SIGNUP_URL's set-up page), or ''."""
    base = _env('SIGNUP_URL').rstrip('/')
    return f'{base}/call' if base and marketing_enabled() else ''


def ai_plans():
    """The pricing cards offer the plans with AI too (AI_PLANS=1 on the website: once the AI helpers are on)."""
    return _env('AI_PLANS').lower() in ('1', 'true', 'yes', 'on')


def _plan_ok(plan, ctx):
    return (ctx['sells'] and plan in ctx['plan_names'] and not plan.endswith('_ws')
            and (ctx['ai_plans'] or not plan.endswith('_ai')))


# ── Tutorials (videos hosted on YouTube, so the site stays light) ────────────

_YT_ID = re.compile(r'(?:v=|youtu\.be/|shorts/|embed/|live/)?([A-Za-z0-9_-]{11})(?:[?&#].*)?$')
TUTORIALS_CACHE_SECONDS = 60          # console edits show on the site within a minute
_tutorials_cache = {}


def youtube_id(value):
    """'https://youtu.be/abc…', 'https://www.youtube.com/watch?v=abc…', '/shorts/abc…' or a bare ID → the 11-character ID."""
    value = (value or '').strip()
    m = _YT_ID.search(value)
    return m.group(1) if value and m else ''


def tutorials_wide_ready(conn):
    """True once the database update that adds tutorials.wide has run."""
    from sqlalchemy import inspect
    return 'wide' in {c['name'] for c in inspect(conn).get_columns('tutorials')}


def tutorials():
    """[{title, about, length, id, wide}] for the shown videos that have a YouTube link, in page order.
    [] until the database update that adds the tutorials table has run."""
    import time
    hit = _tutorials_cache.get('v')
    if hit and time.time() - hit[0] < TUTORIALS_CACHE_SECONDS:
        return hit[1]
    from sqlalchemy import inspect
    from . import db
    from .models import Tutorial
    rows = []
    if inspect(db.session.connection()).has_table('tutorials'):
        q = select(Tutorial).where(Tutorial.hidden.is_(False), Tutorial.youtube_id.isnot(None), Tutorial.youtube_id != '') \
            .order_by(Tutorial.position, Tutorial.id)
        wide = tutorials_wide_ready(db.session.connection())
        if wide:
            q = q.options(undefer(Tutorial.wide))
        rows = [dict(title=t.title, about=t.about, length=t.length, id=t.youtube_id, wide=bool(wide and t.wide))
                for t in db.session.scalars(q)]
    _tutorials_cache['v'] = (time.time(), rows)
    return rows


# ── Keeping the website's database asleep (Neon bills by the hours it's awake) ─────────────────────────────────
# The public pages are the same for every visitor, so Vercel's CDN keeps each one for CDN_SECONDS: visitors and bots
# get the kept copy and the app (and its database) isn't woken. Changes from the console (pricing, tutorials, kinds
# of business) show within that time. Visits are counted by the page's script (demo.visit), and an unknown address
# (bots trying /wp-login.php, /.env…) gets a plain 404 that doesn't read the database (not_found_page).
CDN_SECONDS = 3600
CDN_PAGES = {'main.index', 'marketing.landing', 'marketing.tutorials_page', 'marketing.privacy', 'marketing.terms',
             'marketing.free_trial', 'marketing.search_page', 'marketing.sitemap', 'marketing.robots'}


def cache_public_page(response):
    """after_request hook (marketing deployment): let the CDN keep the public pages a signed-out visitor sees."""
    from flask_login import current_user
    if (marketing_enabled() and request.method in ('GET', 'HEAD') and request.endpoint in CDN_PAGES
            and response.status_code == 200 and 'Set-Cookie' not in response.headers
            and not getattr(current_user, 'is_authenticated', False)):
        response.headers['Cache-Control'] = f'public, max-age=0, s-maxage={CDN_SECONDS}, stale-while-revalidate=86400'
    return response


# Ad clicks arrive with their own ?fbclid=… / ?utm_…, and the CDN keeps one copy per full address, so each click
# missed it and the page was built again from the database (waking it for 5 minutes, ~100 times a day). These pages
# are the same whatever the query says (the trial form reads utm_ in the browser), so such a request is answered
# with the CDN's copy of the plain address instead (fetched over HTTPS: a cache hit, no database).
QUERY_FREE_PAGES = {'main.index', 'marketing.landing', 'marketing.tutorials_page', 'marketing.privacy',
                    'marketing.terms', 'marketing.search_page'}
CDN_COPY_HEADER = 'X-QR-Cdn-Copy'
CDN_COPY_TIMEOUT = 4


def _fetch_cdn_copy(url):
    """(body, content type) of the CDN's copy of url, or None."""
    import urllib.request
    req = urllib.request.Request(url, headers={CDN_COPY_HEADER: '1', 'Accept': 'text/html',
                                               'User-Agent': 'QuoteRoom-cdn-copy'})
    with urllib.request.urlopen(req, timeout=CDN_COPY_TIMEOUT) as r:
        if r.status != 200:
            return None
        return r.read(3_000_000), r.headers.get('Content-Type') or 'text/html; charset=utf-8'


def serve_cdn_copy():
    """before_request, first of all (website only): a public page asked for with a query string, by a browser with no
    session → the CDN's copy of the same page without it. Anything unusual → None (the page is built as before)."""
    if (request.method != 'GET' or not request.query_string or request.endpoint not in QUERY_FREE_PAGES
            or request.headers.get(CDN_COPY_HEADER) or not marketing_enabled()):
        return None
    if current_app.config.get('SESSION_COOKIE_NAME', 'session') in request.cookies or 'remember_token' in request.cookies:
        return None                              # may be signed in: their page is built for them
    from . import qa
    host = request.host.split(':')[0].lower()
    if qa.enabled() or host in ('localhost', '127.0.0.1') or not host:
        return None                              # QA's key page would answer instead; locally there is no CDN
    try:
        got = current_app.config.get('CDN_COPY_FETCH', _fetch_cdn_copy)(f'https://{request.host}{request.path}')
    except Exception:
        return None
    if not got or not got[0]:
        return None
    return Response(got[0], status=200, content_type=got[1])


def cdn_session_interface():
    """Flask's cookie session, except that a public page kept by the CDN (cache_public_page) doesn't say "Vary: Cookie":
    Vercel's CDN never stores a response that does. Flask adds it when saving the session, after the after_request
    hooks, so it is taken off here. Safe: those pages are only kept when the visitor is signed out and no cookie is
    set (a signed-in visitor on the website may then see the signed-out landing page; Sign in still opens the app)."""
    from flask.sessions import SecureCookieSessionInterface

    class CdnSessionInterface(SecureCookieSessionInterface):
        def save_session(self, app, session, response):
            super().save_session(app, session, response)
            if 's-maxage=' in (response.headers.get('Cache-Control') or '') and 'Set-Cookie' not in response.headers:
                response.vary.discard('Cookie')
                if not response.vary:
                    response.headers.pop('Vary', None)

    return CdnSessionInterface()


# ── Search engines ──────────────────────────────────────────────────────────────────────────────────────────────
# The website shares its address with the live demo, whose quotations (made by any visitor) had got into Google. Only
# the public pages may be listed: everything else says noindex. robots.txt must not block those addresses: a search
# engine has to open a page to see its noindex.
SEARCHABLE = CDN_PAGES | {'main.favicon'}


def keep_out_of_search(response):
    """after_request hook (website only): the demo's pages, sign-in and so on stay out of search engines."""
    if marketing_enabled() and request.endpoint not in SEARCHABLE:
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response


NOT_FOUND_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>Page not found</title><style>body{font-family:system-ui,sans-serif;text-align:center;padding:4rem 1rem;
color:#334155}a{color:#0f766e}</style></head><body><h1>Page not found</h1>
<p>The page you're looking for doesn't exist.</p><p><a href="/">Go to the home page</a></p></body></html>"""


def not_found_page():
    """An address no page answers, on the website: a plain 404 without the database (and kept by the CDN), else
    None (the app's own 404 page)."""
    if not marketing_enabled() or request.endpoint is not None:
        return None
    return Response(NOT_FOUND_HTML, status=404, mimetype='text/html',
                    headers={'Cache-Control': f'public, max-age=0, s-maxage={CDN_SECONDS}'})


def render_landing():
    """The landing page. Also served at / on the marketing deployment (see main.index)."""
    ctx = _context()
    ctx['home_url'] = ''   # on the landing page itself, nav links are plain #anchors
    return render_template('marketing/landing.html', **ctx)


@marketing_bp.route('/landingpage')
def landing():
    if not marketing_enabled():
        abort(404)
    return render_landing()


@marketing_bp.route('/tutorials')
def tutorials_page():
    if not marketing_enabled() or not tutorials():
        abort(404)
    return render_template('marketing/tutorials.html', videos=tutorials(), **_context())


@marketing_bp.route(f"/<any({', '.join(repr(k) for k in search_pages.PAGES)}):slug>")
def search_page(slug):
    """The pages for people searching Google (app/search_pages.py)."""
    if not marketing_enabled():
        abort(404)
    return render_template(f'marketing/search/{slug}.html', slug=slug,
                           sample=search_pages.sample(search_pages.SAMPLES[slug]),
                           sample_pdf=search_pages.SAMPLE_PDF, **_context())


@marketing_bp.route('/robots.txt')
def robots():
    if not marketing_enabled():
        abort(404)
    return Response(f"User-agent: *\nDisallow:\n\nSitemap: {url_for('marketing.sitemap', _external=True)}\n",
                    mimetype='text/plain')


@marketing_bp.route('/sitemap.xml')
def sitemap():
    if not marketing_enabled():
        abort(404)
    urls = [url_for('main.index', _external=True)]
    urls += [url_for('marketing.search_page', slug=k, _external=True) for k in search_pages.PAGES]
    urls += [url_for(e, _external=True) for e in
             (['marketing.tutorials_page'] if tutorials() else []) + ['marketing.free_trial', 'marketing.privacy', 'marketing.terms']]
    body = ''.join(f'  <url><loc>{u}</loc></url>\n' for u in urls)
    return Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                    f'{body}</urlset>\n', mimetype='application/xml')


@marketing_bp.route('/privacy')
def privacy():
    if not marketing_enabled():
        abort(404)
    return render_template('marketing/privacy.html', **_context())


@marketing_bp.route('/terms')
def terms():
    if not marketing_enabled():
        abort(404)
    return render_template('marketing/terms.html', **_context())


# ── Free-trial requests ──────────────────────────────────────────────────────

# The trial form's "Your business" choices (key: up to 20 letters, stored on the request). Everyone sets up their own app
# (signup.ELIGIBLE); every one but 'other' is a trade QuoteRoom is for and counts as a Lead for the ads.
# The trial form's choices (the app's own kinds: welcome.KINDS; 'kitchens' is set up as interiors)
BUSINESS_TYPES = {'interiors': 'Interiors (plywood, PVC, uPVC or WPC)', 'kitchens': 'Modular kitchens', 'turnkey': 'Turnkey interiors & civil',
                  'furniture': 'Furniture works', 'upvc': 'uPVC windows & doors (fabrication)', 'glass': 'Glass & aluminium works',
                  'tiles': 'Tiles, flooring & granite', 'construction': 'Construction', 'painting': 'Painting & waterproofing',
                  'ceiling': 'False ceiling & POP', 'fabrication': 'Steel fabrication & grills',
                  'curtains': 'Curtains, blinds & wallpaper', 'other': 'Other'}
MAX_PER_IP_PER_HOUR = 5
KEEP_LEADS_DAYS = 365          # stated in the privacy policy


def normalise_phone(raw):
    """Indian mobile → '91XXXXXXXXXX', or None. Accepts spaces, dashes, +91, 91 or 0 prefixes."""
    digits = re.sub(r'\D', '', raw or '')
    if len(digits) == 12 and digits.startswith('91'):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith('0'):
        digits = digits[1:]
    return '91' + digits if re.fullmatch(r'[6-9]\d{9}', digits) else None


CALL_PARTS = {'morning': 'morning', 'afternoon': 'afternoon', 'evening': 'evening'}
CALL_AHEAD_DAYS = 30


def call_time_text(day, part):
    """'Tue 16 Dec, evening' from the form's day (YYYY-MM-DD) and part of the day, or None if either is missing / wrong:
    from yesterday (India time; a page open overnight) to CALL_AHEAD_DAYS ahead."""
    from datetime import date as _date
    try:
        d = _date.fromisoformat((day or '').strip()[:10])
    except ValueError:
        return None
    today = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
    if part not in CALL_PARTS or not (today - timedelta(days=1) <= d <= today + timedelta(days=CALL_AHEAD_DAYS)):
        return None
    return f"{d:%a} {d.day} {d:%b}, {CALL_PARTS[part]}"


def _validate_lead(form, ask_call_time=False):
    """(clean dict, {field: error}). ask_call_time: the "Connect with us" form (we call them): when suits them. Not asked
    while the AI calls them (it agrees the time on the phone); a form loaded before the switch changed still goes through."""
    from . import ai_calls
    name = ' '.join((form.get('name') or '').split())[:80]
    company = ' '.join((form.get('company_name') or '').split())[:80]
    city = ' '.join((form.get('city') or '').split())[:60]
    email = (form.get('email') or '').strip()[:120]
    phone = normalise_phone(form.get('phone'))
    btype = (form.get('business_type') or '').strip()
    other = ' '.join((form.get('business_other') or '').split())[:80]
    errors = {}
    if len(name) < 2:
        errors['name'] = 'Please enter your name.'
    if len(company) < 2:
        errors['company_name'] = 'Please enter your company name.'
    if not phone:
        errors['phone'] = 'Please enter your 10-digit WhatsApp number.'
    if len(city) < 2:
        errors['city'] = 'Please enter your city.'
    if not email:
        errors['email'] = 'Please enter your email address.'
    elif not EMAIL_RE.match(email):
        errors['email'] = 'Please check your email address.'
    from . import business
    if btype not in BUSINESS_TYPES or not business.offered(btype):    # (a type switched off in the console)
        errors['business_type'] = 'Please choose your type of business.'
    elif btype == 'other' and len(other) < 2:
        errors['business_other'] = 'Please tell us what your business does.'
    call_time = None
    if ask_call_time:
        call_time = call_time_text(form.get('call_day'), form.get('call_part'))
        if form.get('ai_calls') == '1' or ai_calls.website_on():
            pass
        elif not (form.get('call_day') or '').strip():
            errors['call_day'] = 'Please choose a day.'
        elif form.get('call_part') not in CALL_PARTS:
            errors['call_day'] = 'Please choose morning, afternoon or evening.'
        elif not call_time:
            errors['call_day'] = f'Please choose a day from today to {CALL_AHEAD_DAYS} days ahead.'
    from . import referrals
    ref = (form.get('ref_code') or '').strip()
    if ref and not referrals.clean_code(ref):
        errors['ref_code'] = 'Check the referral code (like QR2345), or leave it empty.'
    return dict(name=name, company_name=company, city=city, email=email or None, phone=phone, business_type=btype,
                business_other=other if btype == 'other' else None, ref_code=referrals.clean_code(ref),
                call_time=call_time), errors


EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$')


def _business_label(lead):
    return lead.business_other if lead.business_type == 'other' and lead.business_other \
        else BUSINESS_TYPES.get(lead.business_type, lead.business_type)


_lead_columns = set()
LATER_LEAD_COLUMNS = ('company_name', 'city', 'email', 'call_time')     # added by database updates after the first release


def lead_has(column):
    """True once the database update that adds leads.<column> has run (until then it isn't stored)."""
    if column not in _lead_columns:
        from sqlalchemy import inspect
        from . import db
        _lead_columns.update(c['name'] for c in inspect(db.session.connection()).get_columns('leads'))
    return column in _lead_columns


def lead_has_company():
    return lead_has('company_name')


def _ip_hash():
    ip = (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[0].strip()
    key = (current_app.config.get('SECRET_KEY') or '').encode()
    return hmac.new(key, ip.encode(), hashlib.sha256).hexdigest()


def _lead_value():
    """₹ value Meta gets with each trial request: roughly plan price × the share of requests that subscribe."""
    try:
        value = float(_env('META_LEAD_VALUE', '1000'))
    except ValueError:
        value = 1000.0
    return value if value > 0 else 1000.0


def _ad_source(utm_source):
    """Where the ad ran: Meta's ads link says "facebook" for Instagram too, but Instagram's own browser names itself
    ("Instagram" in its User-Agent), as Facebook's does (FBAN / FBAV)."""
    ua = request.headers.get('User-Agent', '')
    meta = (utm_source or '').strip().lower() in ('', 'facebook', 'fb', 'meta', 'ig', 'instagram')
    if meta and 'Instagram' in ua:
        return 'instagram'
    if meta and ('FBAN' in ua or 'FBAV' in ua):
        return 'facebook'
    return utm_source


@marketing_bp.route('/ready')
def ready():
    """On the way from the set-up page to their new app: the ad pixel's CompleteRegistration (with their cookie
    consent, once per app), then their app's sign-in page. Only to a QuoteRoom app address."""
    if not marketing_enabled():
        abort(404)
    from urllib.parse import urlparse
    from . import tenancy
    to = request.args.get('to', '')
    u = urlparse(to)
    base = tenancy.base_domain() or request.host.split(':')[0].removeprefix('www.')
    app = (u.hostname or '')[:-len('.' + base)] if (u.hostname or '').endswith('.' + base) else ''
    if not (u.scheme == 'https' and re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}(\.qa)?', app) and u.path == '/login'
            and not u.netloc.count('@')):
        return redirect(url_for('main.index'))
    return render_template('marketing/ready.html', to=to, app_slug=app, kind=request.args.get('k', 'trial')[:12],
                           **_context())


@marketing_bp.route('/free-trial')
def free_trial():
    """The trial form as its own page: works without JavaScript and can be linked from ads."""
    if not marketing_enabled():
        abort(404)
    form = {k: request.args.get(k, '')[:60] for k in ('utm_source', 'utm_campaign')}
    form['ref_code'] = (request.args.get('ref') or '')[:12].upper()
    form['page'] = '/free-trial'
    ctx = _context()
    form['plan'] = request.args.get('plan') if _plan_ok(request.args.get('plan'), ctx) else ''
    return render_template('marketing/free_trial.html', standalone_trial=True, errors={}, form=form, **ctx)


AFTER_KEY = 'lead_after_{}'          # set once a request's alert and set-up email are sent (never twice)


def _after_request(lead_id, data, plan, setup, alert=True):
    """A new request's Telegram alert ("📝 Trial request") and its set-up link by email, sent together. Returns the
    masked address it was emailed to, or None."""
    from concurrent.futures import ThreadPoolExecutor
    from . import ai_calls, mailer, notify, signup

    def tell():
        if alert:                                # a "🆕 New trial" follows once they set up their app
            notify.send(f'📝 Trial request: {data.get("company_name") or data.get("name")}',
                        ['App not set up yet' + (f' · buying the {plan} plan' if plan else ''),
                         ' · '.join(filter(None, (data.get('name'), data.get('city')))),
                         *([f'📞 Call: {data["call_time"]}'] if data.get('call_time') else []),
                         data.get('business_other') or BUSINESS_TYPES.get(data.get('business_type'), '')],
                        phone=data.get('phone') or '', console_path='/#newRequests')

    def mail():
        if setup and mailer.enabled() and data.get('email'):     # the same link by email, to find it later
            if signup.email_setup_link(data['email'], data.get('name'), data.get('company_name'), setup, lead_id=lead_id):
                return mailer.mask(data['email'])
        elif not plan and alert and data.get('email'):         # we call them: thanks, and reply with a time for a demo
            from . import request_email                         # (once per request: not on a repeat within a day)
            if request_email.send(data['email'], data.get('name'), data.get('company_name')):
                return mailer.mask(data['email'])
        return None

    # Side by side: the alert (a plain call to Telegram) on its own thread while the email goes out here (the email
    # needs this request's app and database)
    from flask import current_app
    app = current_app._get_current_object()

    ai_call = alert and not plan and not setup and ai_calls.website_on()     # the AI phones them (console → AI calls)

    def tell_in_app():
        with app.app_context():
            tell()

    def call_in_app():
        with app.app_context():
            ai_calls.ask_console(lead_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        alert_done = pool.submit(tell_in_app)
        if ai_call:
            pool.submit(call_in_app)
        try:
            emailed = mail()
        except Exception:
            emailed = None
        try:
            alert_done.result()
        except Exception:
            pass
    return emailed


@marketing_bp.route('/trial-request/after', methods=['POST'])
def trial_request_after():
    """The page's script, as it moves on to set-up or payment: the request's alert and set-up email (once only)."""
    if not marketing_enabled():
        abort(404)
    from . import db, signup
    from .models import AppSetting, Lead
    lead_id = signup.read_token(request.form.get('t', ''))
    lead = db.session.get(Lead, lead_id) if lead_id else None
    if not lead or AppSetting.get(AFTER_KEY.format(lead_id)):
        return ('', 204)
    AppSetting.set(AFTER_KEY.format(lead_id), '1')
    db.session.commit()
    plan = request.form.get('plan') if signup.plan_ok(request.form.get('plan')) else None
    data = {'name': lead.name, 'phone': lead.phone, 'business_type': lead.business_type,
            'business_other': lead.business_other or '',
            **{c: (getattr(lead, c) or '') if lead_has(c) else '' for c in LATER_LEAD_COLUMNS}}
    setup = signup.setup_url(lead_id) if not plan and signup.website_offers(lead.business_type) else None
    _after_request(lead_id, data, plan, setup)
    return ('', 204)


@marketing_bp.route('/trial-request', methods=['POST'])
def trial_request():
    """The "Start free trial" form. Answers JSON for the page's script, or a thank-you page without JS."""
    if not marketing_enabled():
        abort(404)
    from . import db
    from .models import Lead
    wants_json = request.accept_mimetypes.best == 'application/json'
    ctx = _context()
    data, errors = _validate_lead(request.form, ask_call_time=ctx.get('call_back'))
    plan = request.form.get('plan') if _plan_ok(request.form.get('plan'), ctx) else None   # buying

    if request.form.get('website'):                      # honeypot filled in → a bot; pretend it worked
        errors = {}
        bot = True
    else:
        bot = False
    if errors:
        if wants_json:
            return jsonify({'ok': False, 'errors': errors}), 400
        return render_template('marketing/free_trial.html', standalone_trial=True, errors=errors, form=request.form, **ctx), 400

    lead_id, dup = None, None
    if not bot:
        ip_hash = _ip_hash()
        now = datetime.utcnow()
        recent = db.session.scalar(select(func.count(Lead.id)).where(   # count(id): works before company_name exists
            Lead.ip_hash == ip_hash, Lead.created_at > now - timedelta(hours=1)))
        if recent >= MAX_PER_IP_PER_HOUR:
            msg = 'Too many requests. Please try again later.'
            if wants_json:
                return jsonify({'ok': False, 'errors': {'form': msg}}), 429
            return render_template('marketing/free_trial.html', standalone_trial=True, errors={'form': msg}, form=request.form, **ctx), 429
        # Same number again within a day: don't store a duplicate (phones are encrypted, so compare in Python), but
        # keep what they typed this time (name, company, business…): the set-up page greets them with it
        dup = next((l for l in Lead.query.filter(Lead.created_at > now - timedelta(days=1)) if l.phone == data['phone']), None)
        lead_id = dup.id if dup else None
        if dup:
            for col in ('name', 'business_type', 'business_other') + tuple(c for c in LATER_LEAD_COLUMNS if lead_has(c)):
                if data.get(col) or col == 'business_other':
                    setattr(dup, col, data[col])
        if not dup:
            source = ' · '.join(filter(None, [
                _ad_source((request.form.get('utm_source') or '')[:60]), (request.form.get('utm_campaign') or '')[:60],
                (request.form.get('page') or '')[:60], f'buying {plan}' if plan else '']))[:200]
            values = dict(name=data['name'], phone=data['phone'], business_type=data['business_type'],
                          business_other=data['business_other'], source=source or None, ip_hash=ip_hash)
            for col in LATER_LEAD_COLUMNS:  # only once the database update has added the column
                if lead_has(col):
                    values[col] = data[col]
            lead_id = db.session.execute(Lead.__table__.insert().values(**values)).inserted_primary_key[0]
        if data.get('ref_code') and lead_id:      # Partner program: the console reads it when the app is set up
            from .models import AppSetting
            from .referrals import LEAD_REF_KEY
            AppSetting.set(LEAD_REF_KEY.format(lead_id), data['ref_code'])
        Lead.query.filter(Lead.created_at < now - timedelta(days=KEEP_LEADS_DAYS)).delete()
        db.session.commit()
    from . import ai_calls, signup
    setup = signup.setup_url(lead_id) if lead_id and not plan and signup.website_offers(data['business_type']) else None
    # The Telegram alert and the set-up email take a few seconds (they wait for Telegram and the mail server): the
    # page's script asks for them separately (/trial-request/after) while it moves on, so the next page comes at once
    after = signup.make_token(lead_id) if lead_id and wants_json and lead_has('email') and (
        setup or plan or (not dup and (data.get('email') or ai_calls.website_on()))) else None
    emailed = None
    if lead_id and not after:
        emailed = _after_request(lead_id, data, plan, setup, alert=not dup)

    # Buying a plan: straight on to set up the app and pay (Razorpay checks who's paying)
    if plan and lead_id:
        pay_url = signup.setup_url(lead_id, plan=plan)
        if wants_json:
            return jsonify({'ok': True, 'name': data['name'], 'pay_url': pay_url, 'after': after})
        return redirect(pay_url)
    if wants_json:
        return jsonify({'ok': True, 'name': data['name'], 'setup_url': setup, 'emailed_to': emailed, 'after': after})
    if setup:                                    # without JS too: straight on to choose a password
        return redirect(setup)
    return render_template('marketing/free_trial.html', standalone_trial=True, errors={}, name=data['name'],
                           setup_url=setup, emailed_to=emailed, **ctx)


def _leads_password():
    return _env('LEADS_PASSWORD')


def _leads_authorised():
    pw = _leads_password()
    auth = request.authorization
    return bool(pw) and auth is not None and hmac.compare_digest((auth.password or '').encode(), pw.encode())


def _leads_guard():
    if not marketing_enabled() or not _leads_password():
        abort(404)
    if not _leads_authorised():
        return Response('Sign in to see trial requests.', 401,
                        {'WWW-Authenticate': 'Basic realm="Trial requests", charset="UTF-8"'})
    return None


@marketing_bp.route('/leads')
def leads():
    """Trial requests, newest first. Protected by LEADS_PASSWORD (any username)."""
    denied = _leads_guard()
    if denied:
        return denied
    from .models import Lead
    present = [c for c in LATER_LEAD_COLUMNS if lead_has(c)]
    q = Lead.query.options(*[undefer(getattr(Lead, c)) for c in present])
    rows = q.order_by(Lead.created_at.desc()).limit(500).all()
    ctx = _context()
    items = [dict(lead=l, company=l.company_name if 'company_name' in present else None,
                  city=l.city if 'city' in present else None, email=l.email if 'email' in present else None,
                  call_time=l.call_time if 'call_time' in present else None,
                  business=_business_label(l), phone_display=_display_number(l.phone),
                  wa_url=f"https://wa.me/{l.phone}?text={quote(f'Hi {l.name}, thanks for your interest in ' + ctx['product'] + '!')}")
             for l in rows]
    resp = Response(render_template('marketing/leads.html', items=items, ist_offset=timedelta(hours=5, minutes=30), **ctx))
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Robots-Tag'] = 'noindex'
    return resp


@marketing_bp.route('/leads.csv')
def leads_csv():
    denied = _leads_guard()
    if denied:
        return denied
    from .models import Lead
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['Received (UTC)', 'Name', 'Company', 'City', 'Phone', 'Email', 'Business', 'Source', 'Call'])
    present = [c for c in LATER_LEAD_COLUMNS if lead_has(c)]
    q = Lead.query.options(*[undefer(getattr(Lead, c)) for c in present])
    later = lambda l, c: (getattr(l, c) if c in present else None) or ''
    for l in q.order_by(Lead.created_at.desc()).all():
        w.writerow([l.created_at.strftime('%Y-%m-%d %H:%M'), l.name, later(l, 'company_name'), later(l, 'city'),
                    '+' + l.phone, later(l, 'email'), _business_label(l), l.source or '', later(l, 'call_time')])
    return Response(out.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': 'attachment; filename=trial-requests.csv', 'Cache-Control': 'no-store'})
