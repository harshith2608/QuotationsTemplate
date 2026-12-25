"""
Operator console: manage trials (and trial requests) with buttons instead of terminal commands.

Runs as its OWN Vercel project (never inside a customer or trials app):

    CONSOLE_MODE=1
    DATABASE_URL=<trials pooled URL>          DATA_ENCRYPTION_KEY=<trials key>
    TENANT_BASE_DOMAIN=quote-room.co.in
    CONSOLE_PASSWORD_HASH=...  CONSOLE_TOTP_SECRET=...   (from `flask console-setup`)
    LEADS_DATABASE_URL=<demo pooled URL>      LEADS_DATA_ENCRYPTION_KEY=<demo key>   (optional: trial requests)
    MARKETING_PRODUCT_NAME=QuoteRoom          (optional, used in the welcome message)
    MARKETING_SITE_URL=https://www.quote-room.co.in   (optional, for "View on the site" links)

Tutorials (the marketing site's videos) live in the demo database too, so they need LEADS_DATABASE_URL.

Sign-in needs the password AND a 6-digit code from an authenticator app (TOTP, RFC 6238).
5 failed sign-ins in 15 minutes lock sign-in for 15 minutes. Every action is written to
public.console_audit in the trials database. In console mode the app serves nothing else.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import quote, urlencode, urlsplit

from flask import (Blueprint, Response, abort, current_app, flash, g, has_request_context, jsonify, redirect, render_template, request,
                   session, url_for)
from sqlalchemy import create_engine, text
from werkzeug.security import check_password_hash

from . import db, ops, tenancy
from . import plan as plan_mod
from .numbers import inr

console_bp = Blueprint('console', __name__, template_folder='../templates')

SESSION_HOURS = 12
MAX_FAILURES, LOCK_MINUTES = 5, 15
EXTEND_CHOICES = ['3d', '7d', '14d', '30d']

CONSOLE_DDL = [
    """CREATE TABLE IF NOT EXISTS public.signups (
        lead_id    INTEGER PRIMARY KEY,
        slug       VARCHAR(40) NOT NULL,
        ip_hash    VARCHAR(64),
        created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
    )""",
    """CREATE TABLE IF NOT EXISTS public.console_audit (
        id      SERIAL PRIMARY KEY,
        at      TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
        action  VARCHAR(40) NOT NULL,
        target  VARCHAR(80),
        detail  TEXT,
        ip      VARCHAR(64))""",
    """CREATE TABLE IF NOT EXISTS public.console_state (
        key     VARCHAR(40) PRIMARY KEY,
        value   TEXT)""",
    """CREATE TABLE IF NOT EXISTS public.console_lead_links (
        lead_id    INTEGER PRIMARY KEY,
        status     VARCHAR(20) NOT NULL,          -- 'trial' or 'dismissed'
        slug       VARCHAR(40),
        updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'))""",
]


def console_mode():
    return (os.environ.get('CONSOLE_MODE') or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _env(name, default=''):
    return (os.environ.get(name) or default).strip()


# ── TOTP (authenticator app codes) ───────────────────────────────────────────

def _b32(secret):
    secret = re.sub(r'\s', '', secret).upper()
    return base64.b32decode(secret + '=' * (-len(secret) % 8))


def totp_code(secret, counter):
    digest = hmac.new(_b32(secret), struct.pack('>Q', counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return f'{value % 1_000_000:06d}'


def totp_match(secret, code, now=None, window=1):
    """The time-step counter the code matches (±1 step of 30 s), or None."""
    code = re.sub(r'\D', '', code or '')
    if len(code) != 6:
        return None
    counter = int((now or time.time()) // 30)
    for c in range(counter - window, counter + window + 1):
        if hmac.compare_digest(totp_code(secret, c), code):
            return c
    return None


def new_totp_secret():
    return base64.b32encode(os.urandom(20)).decode().rstrip('=')


# ── Storage in the trials database (public schema) ───────────────────────────

_tables_ready = False


def ensure_tables():
    global _tables_ready
    if _tables_ready:
        return
    with db.engine.begin() as conn:
        for ddl in CONSOLE_DDL:
            conn.execute(text(ddl))
    from . import console_team
    console_team.ensure_tables()                  # team members, request follow-ups, Activity's "who"
    _tables_ready = True


def _client_ip():
    return (request.headers.get('X-Forwarded-For') or request.remote_addr or '').split(',')[0].strip()[:64]


def _actor():
    """Who is acting: a team member's username, 'owner', or None (the public pages, the cron)."""
    if not has_request_context():
        return None
    m = getattr(g, 'console_member', None)
    if m:
        return m['username']
    return 'owner' if session.get('console_at') and not session.get('console_member') else None


def audit(action, target=None, detail=None):
    with db.engine.begin() as conn:
        conn.execute(text('INSERT INTO public.console_audit (action, target, detail, ip, actor) VALUES (:a, :t, :d, :ip, :w)'),
                     {'a': action, 't': target, 'd': detail, 'ip': _client_ip(), 'w': _actor()})


def _state(key):
    with db.engine.connect() as conn:
        return conn.execute(text('SELECT value FROM public.console_state WHERE key = :k'), {'k': key}).scalar()


def _set_state(key, value):
    with db.engine.begin() as conn:
        conn.execute(text('DELETE FROM public.console_state WHERE key = :k'), {'k': key})
        conn.execute(text('INSERT INTO public.console_state (key, value) VALUES (:k, :v)'), {'k': key, 'v': value})


def _recent_failures():
    with db.engine.connect() as conn:
        return conn.execute(text("SELECT COUNT(*) FROM public.console_audit WHERE action = 'login_failed' "
                                 "AND at > (now() AT TIME ZONE 'utc') - make_interval(mins => :m)"),
                            {'m': LOCK_MINUTES}).scalar()


# ── Auth ─────────────────────────────────────────────────────────────────────

def _two_factor():
    """Sign-in asks for a 6-digit code too. Always for the live console; the QA console (behind the QA key, on its own
    database: app/qa.py) may go without, when CONSOLE_TOTP_SECRET isn't set."""
    from . import qa
    return bool(_env('CONSOLE_TOTP_SECRET')) or not qa.enabled()


def _configured():
    return bool(_env('CONSOLE_PASSWORD_HASH') and (_env('CONSOLE_TOTP_SECRET') or not _two_factor()))


def _session_tag():
    """Changes when the password or 2FA secret changes, which signs out every existing session."""
    raw = (_env('CONSOLE_PASSWORD_HASH') + '|' + _env('CONSOLE_TOTP_SECRET')).encode()
    return hmac.new(current_app.config['SECRET_KEY'].encode(), raw, hashlib.sha256).hexdigest()[:24]


def _signed_in():
    """The owner, or a team member who is still switched on (g.console_member is then set)."""
    t = session.get('console_at')
    if not t or time.time() - t >= SESSION_HOURS * 3600:
        return False
    if session.get('console_member'):
        from . import console_team
        m = console_team.signed_in_member(session.get('console_member'), session.get('console_tag'))
        g.console_member = m
        return m is not None
    return hmac.compare_digest(session.get('console_tag', ''), _session_tag())


def is_member():
    """Signed in as a team member (not the owner): they see and do only what the owner ticked for them (Team)."""
    return bool(getattr(g, 'console_member', None))


def _member_endpoints():
    from . import console_team
    m = getattr(g, 'console_member', None)
    return console_team.endpoints_for(m) if m else None


def can(endpoint):
    """May whoever is signed in open this console page or action? The owner may open everything."""
    eps = _member_endpoints()
    return True if eps is None else endpoint in eps


def _home():
    if not is_member():
        return url_for('console.dashboard')           # (after signing in, the owner starts on Today)
    from . import console_team
    for e in console_team.HOME_ORDER:
        if can(e):
            return url_for(e)
    return url_for('console.no_access')


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _signed_in():
            return redirect(url_for('console.login'))
        if is_member() and not can(request.endpoint):
            home = _home()
            if request.endpoint != 'console.dashboard' or home == url_for('console.dashboard'):
                flash('Your login can\'t open that. Ask the owner if you need it.', 'error')
            back = request.referrer if request.method == 'POST' and request.referrer else None
            if back and urlsplit(back).netloc == request.host:
                return redirect(back)
            return redirect(home)
        return view(*args, **kwargs)
    return wrapper


def owner_only(view):
    """For pages a team member must never reach, whatever the owner ticks for them."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if is_member():
            abort(403)
        return view(*args, **kwargs)
    return wrapper


@console_bp.app_context_processor
def _console_who():
    return {'console_member': getattr(g, 'console_member', None), 'can': can, 'blocked_routes': _blocked_routes}


def _blocked_routes():
    """For a team member's pages: [pattern, methods, allowed] for each console address, so the page hides buttons and
    links to what their login can't open (the server refuses them anyway)."""
    eps = _member_endpoints()
    if eps is None:
        return []
    out = []
    for rule in current_app.url_map.iter_rules():
        if not rule.endpoint.startswith('console.') or rule.endpoint in ('console.static',):
            continue
        pattern = '^' + re.sub(r'<(?:(\w+)(?:\([^)]*\))?:)?\w+>',
                               lambda m: r'\d+' if m.group(1) == 'int' else ('.+' if m.group(1) == 'path' else '[^/]+'),
                               re.sub(r'([.+?^$|()\[\]{}\\*])', r'\\\1', rule.rule)) + '$'
        public = not hasattr(current_app.view_functions.get(rule.endpoint), '__wrapped__')   # no sign-in needed
        out.append([pattern, sorted(rule.methods - {'HEAD', 'OPTIONS'}), public or rule.endpoint in eps])
    return out


@console_bp.before_app_request
def _only_console():
    """In console mode the deployment serves the console and nothing else."""
    if request.endpoint == 'static':                      # the console's own icon files
        return None
    if request.endpoint is None or not request.endpoint.startswith('console.'):
        abort(404)
    if not _configured():
        abort(503, 'Console not configured: set CONSOLE_PASSWORD_HASH and CONSOLE_TOTP_SECRET.')
    ensure_tables()


@console_bp.after_app_request
def _headers(resp):
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    # same-origin, not no-referrer: Flask-WTF's HTTPS CSRF check needs the Referer on our own form posts
    resp.headers['Referrer-Policy'] = 'same-origin'
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return resp


@console_bp.route('/login', methods=['GET', 'POST'])
def login():
    if _signed_in():
        return redirect(_home())
    error = None
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip().lower()
        if _recent_failures() >= MAX_FAILURES:
            error = f'Too many failed attempts. Sign-in is locked for {LOCK_MINUTES} minutes.'
        elif username:                                   # a team member (the owner leaves the username empty)
            from . import console_team
            m, why = console_team.check_login(username, request.form.get('password', ''))   # no code for members
            if m:
                session.clear()
                session.permanent = True
                session['console_at'] = time.time()
                session['console_member'] = m['id']
                session['console_tag'] = console_team.session_tag(m)
                g.console_member = m
                audit('login')
                return redirect(_home())
            audit('login_failed', username[:80])
            error = 'Wrong username or password.'
        else:
            pw_ok = check_password_hash(_env('CONSOLE_PASSWORD_HASH'), request.form.get('password', ''))
            if _two_factor():
                counter = totp_match(_env('CONSOLE_TOTP_SECRET'), request.form.get('code', ''))
            else:
                counter = int(time.time())                   # QA without 2FA: the password alone
            last = int(_state('totp_last') or 0) if _two_factor() else 0
            if pw_ok and counter is not None and counter > last:
                if _two_factor():
                    _set_state('totp_last', str(counter))   # each code works once
                session.clear()
                session.permanent = True
                session['console_at'] = time.time()
                session['console_tag'] = _session_tag()
                audit('login')
                return redirect(url_for('console.today_page'))
            audit('login_failed')
            error = ('Wrong password or code.' if _two_factor() else 'Wrong password.') \
                if not (pw_ok and counter is not None) else 'That code was already used. Wait for the next one.'
    return render_template('console/login.html', error=error, two_factor=_two_factor(),
                           username=(request.form.get('username') or '') if request.method == 'POST' else '')


@console_bp.route('/logout', methods=['POST'])
def logout():
    if _signed_in():
        audit('logout')
    session.clear()
    return redirect(url_for('console.login'))


# ── Trial requests (leads) from the marketing site ───────────────────────────

_leads_engine = None


def _leads_engine_or_none():
    global _leads_engine
    url = _env('LEADS_DATABASE_URL')
    if not url:
        return None
    if _leads_engine is None:
        if url.startswith('postgres://'):
            url = url.replace('postgres://', 'postgresql+psycopg2://', 1)
        elif url.startswith('postgresql://'):
            url = url.replace('postgresql://', 'postgresql+psycopg2://', 1)
        _leads_engine = create_engine(url, pool_pre_ping=True)
    return _leads_engine


def load_leads(limit=100):
    """Newest trial requests with their console status. [] if LEADS_DATABASE_URL isn't set."""
    from . import crypto
    from .marketing import BUSINESS_TYPES
    from .models import Lead
    engine = _leads_engine_or_none()
    if engine is None:
        return None
    from sqlalchemy import inspect, select
    t = Lead.__table__
    with crypto.using_key(_env('LEADS_DATA_ENCRYPTION_KEY')), engine.connect() as conn:
        present = {c['name'] for c in inspect(conn).get_columns('leads')}   # company_name arrives with an update
        cols = [c for c in t.c if c.name in present]
        rows = [dict(r) for r in conn.execute(select(*cols).order_by(t.c.created_at.desc()).limit(limit)).mappings()]
    with db.engine.connect() as conn:
        links = {r.lead_id: r for r in conn.execute(text('SELECT lead_id, status, slug FROM public.console_lead_links'))}
    for r in rows:
        r['business'] = r['business_other'] if r['business_type'] == 'other' and r['business_other'] \
            else BUSINESS_TYPES.get(r['business_type'], r['business_type'])
        link = links.get(r['id'])
        r['link_status'], r['link_slug'] = (link.status, link.slug) if link else (None, None)
        for later in ('company_name', 'city', 'email', 'call_time'):   # columns added by later database updates
            r.setdefault(later, None)
        r['suggested_slug'] = suggest_slug(r['company_name'] or r['business_other'] or r['name'])
    return rows


def load_demo_stats(days=30):
    """Anonymous live-demo counts from the demo database: totals for today / 7 / 30 days and daily rows.
    None if not connected; {'pending': True} before the database update that adds the table."""
    from sqlalchemy import func, inspect, select
    from .models import DemoStat
    engine = _leads_engine_or_none()
    if engine is None:
        return None
    from .models import Lead
    t = DemoStat.__table__
    today = datetime.utcnow().date()
    since = today - timedelta(days=days)
    with engine.connect() as conn:
        if not inspect(conn).has_table('demo_stats'):
            return {'pending': True}
        present = {c['name'] for c in inspect(conn).get_columns('demo_stats')}   # site_visitors: a later update
        cols = [c for c in t.c if c.name in present]
        rows = [dict(r) for r in conn.execute(select(*cols).where(t.c.day > since).order_by(t.c.day.desc())).mappings()]
        # trial requests per day (only their dates are read: nothing encrypted is needed), from the day counting started
        # (the funnel's first day), so every column covers the same days
        started = conn.execute(select(func.min(t.c.day))).scalar()
        lead_days = [] if started is None else [
            d.date() for (d,) in conn.execute(select(Lead.__table__.c.created_at).where(
                Lead.__table__.c.created_at >= datetime.combine(max(since + timedelta(days=1), started), datetime.min.time())))]
    requests_by_day = {}
    for d in lead_days:
        requests_by_day[d] = requests_by_day.get(d, 0) + 1
    by_day = {r['day']: r for r in rows}
    for d, n in requests_by_day.items():                  # a day with requests but no demo use still shows
        by_day.setdefault(d, {'day': d, 'starts': 0, 'quotations': 0, 'pdfs': 0, 'sample_pdfs': 0, 'tried': 0})
    rows = sorted(by_day.values(), key=lambda r: r['day'], reverse=True)
    for r in rows:
        r.setdefault('site_visitors', None)
        if not r['site_visitors']:
            r['site_visitors'] = None                  # 0: since 2 Dec 2026 visitors are counted in Vercel Web Analytics
        r.setdefault('sample_pdfs', None)              # the guide's steps: a later update
        r.setdefault('tried', None)
        r['requests'] = requests_by_day.get(r['day'], 0)
    keys = ('site_visitors', 'starts', 'sample_pdfs', 'tried', 'quotations', 'pdfs', 'requests')

    def total(n):
        picked = [r for r in rows if r['day'] > today - timedelta(days=n)]
        out = {k: sum(r[k] or 0 for r in picked) for k in keys}
        if any(r['site_visitors'] is None for r in picked):
            out['site_visitors'] = None                # some of these days are only in Vercel Web Analytics
        out['pct'] = {k: (round(out[k] / out['site_visitors'] * 100) if out['site_visitors'] else None)
                      for k in ('starts', 'requests')}
        out['pct'].update({k: (round(out[k] / out['starts'] * 100) if out['starts'] else None)
                           for k in ('sample_pdfs', 'tried', 'quotations', 'pdfs')})
        return out
    return {'pending': False, 'visitors_ready': 'site_visitors' in present, 'steps_ready': 'tried' in present, 'today': total(1), 'week': total(7),
            'month': total(30), 'days': rows[:14], 'started': started}


# ── Tutorials on the marketing site (stored in the demo database) ──────────

_TUTORIALS_NARROW = None


def _tutorials_table():
    """(engine, table) or (None, reason) when not connected / before the database update. Before the update that
    adds tutorials.wide, the table is given without that column, so nothing reads or writes it."""
    global _TUTORIALS_NARROW
    from sqlalchemy import MetaData, Table, inspect
    from .models import Tutorial
    engine = _leads_engine_or_none()
    if engine is None:
        return None, 'not_connected'
    with engine.connect() as conn:
        if not inspect(conn).has_table('tutorials'):
            return None, 'pending'
        if 'wide' in {c['name'] for c in inspect(conn).get_columns('tutorials')}:
            return engine, Tutorial.__table__
    if _TUTORIALS_NARROW is None:
        _TUTORIALS_NARROW = Table('tutorials', MetaData(), *[c._copy() for c in Tutorial.__table__.columns if c.name != 'wide'])
    return engine, _TUTORIALS_NARROW


STARTER_TUTORIALS = [   # the first videos (tools/tutorials), offered when the list is empty
    ('Full walkthrough', 'Everything from setup to getting paid, in one video.', '4 min'),
    ('1 · Your company details', 'Log in, add your company name, contact details, logo and colours.', '1 min'),
    ('2 · Your rates & materials', 'Set your rates, add your own materials and fittings.', '33 sec'),
    ('3 · Your first quotation', 'Rooms, items in feet and inches, fittings and a discount.', '1.5 min'),
    ('4 · Send it & get it accepted', 'Share the PDFs and let your customer accept online.', '31 sec'),
    ('5 · Get paid', 'Record payments, issue a GST invoice and see who owes you.', '38 sec'),
]


def load_tutorials():
    engine, t = _tutorials_table()
    if engine is None:
        return t, []
    from sqlalchemy import select
    with engine.connect() as conn:
        return None, [dict(r) for r in conn.execute(select(t).order_by(t.c.position, t.c.id)).mappings()]


def _tutorial_values(form, t=None):
    """(values, error) from the add/edit form. `t`: the table, to include Landscape once that column exists."""
    from .marketing import youtube_id
    title = ' '.join((form.get('title') or '').split())[:120]
    link = (form.get('youtube') or '').strip()
    vid = youtube_id(link) if link else ''
    if len(title) < 2:
        return None, 'Give the video a title.'
    if link and not vid:
        return None, "That doesn't look like a YouTube link (e.g. https://youtu.be/AbCdEfGhIjK)."
    values = dict(title=title, about=' '.join((form.get('about') or '').split())[:300],
                  length=' '.join((form.get('length') or '').split())[:20], youtube_id=vid or None,
                  hidden=form.get('shown') != 'on', updated_at=datetime.utcnow())
    if t is not None and 'wide' in t.c:
        values['wide'] = form.get('wide') == 'on'
    return values, None


def _site_url():
    return _env('MARKETING_SITE_URL', 'https://www.quote-room.co.in').rstrip('/')


def lead_ref(lead_id):
    """The referral code typed on this website request (Partner program), or ''."""
    from .referrals import LEAD_REF_KEY, clean_code
    engine = _leads_engine_or_none()
    if engine is None or not lead_id:
        return ''
    try:
        with engine.connect() as conn:
            return clean_code(conn.execute(text('SELECT value FROM app_settings WHERE key = :k'),
                                           {'k': LEAD_REF_KEY.format(int(lead_id))}).scalar() or '')
    except Exception:
        return ''


def _referral_for(lead_id, lead):
    """The approved partner behind this request's code, or None (Partner program). A code that doesn't count is noted
    in Activity with why (same phone as the partner, the partner's plan lapsed…)."""
    from . import referrals
    try:
        code = lead_ref(lead_id)
        if not code:
            return None
        partner, why = referrals.check_signup(code, (lead or {}).get('phone') or '')
        if not partner:
            audit('referral_not_applied', None, f'request #{lead_id}, code {code}: {why}')
        return partner
    except Exception as exc:
        audit('referral_not_applied', None, f'request #{lead_id}: {exc}')
        return None


def _link_referral(partner, slug, business, lead_id):
    if not partner:
        return
    from . import referrals
    try:
        if referrals.link(slug, partner, business, lead_id):
            audit('referral', slug, f'{partner["code"]} ({partner["slug"]})')
    except Exception:
        pass


def _app_ready_email(lead, t, company, username, plan, lead_id):
    """"Your app is ready": the app's address, their username and the trial's end (or the plan they're buying), by
    email the moment they set it up on the website. Never the password. Sent while the page waits (a serverless
    function can't send after it answers); a failure is only logged."""
    from . import emails, mailer, texts
    to = ((lead or {}).get('email') or '').strip()
    if not to or not mailer.enabled():
        return False
    try:
        first = ((lead or {}).get('name') or '').split(' ')[0]
        ends = t.get('ends_on')
        if plan:
            from . import plan as plan_mod
            plan_line = (f'You chose the {plan_mod.PLANS.get(plan, plan)}. Your receipt comes in a separate email once '
                         'your payment goes through.')
        else:
            plan_line = (f'Your free trial runs until {ends.strftime("%d %b %Y")}, with every feature.' if ends
                         else 'Your free trial has every feature.')
        subject, body = texts.render('app_ready', hello=f'Hello {first}' if first else 'Hello', business=company,
                                     url=app_login_url(t['slug'], username), username=username, plan_line=plan_line)
        ok = emails.send(to, subject, body, kind='app_ready', slug=t['slug'], lead_id=lead_id,
                         buttons={app_login_url(t['slug'], username): 'Open your app'})
        if ok:
            audit('app_ready_email', t['slug'], mailer.mask(to))
        return ok
    except Exception:
        current_app.logger.exception('The app-ready email could not be sent')
        return False


def _link_lead(lead_id, status, slug=None):
    with db.engine.begin() as conn:
        conn.execute(text('DELETE FROM public.console_lead_links WHERE lead_id = :i'), {'i': lead_id})
        conn.execute(text('INSERT INTO public.console_lead_links (lead_id, status, slug) VALUES (:i, :s, :g)'),
                     {'i': lead_id, 's': status, 'g': slug})


def suggest_slug(text_):
    words = re.sub(r'[^a-z0-9 ]', ' ', (text_ or '').lower()).split()
    stop = {'interiors', 'interior', 'designs', 'design', 'designer', 'the', 'and', 'pvt', 'ltd', 'works', 'furniture'}
    base = '-'.join([w for w in words if w not in stop][:2] or words[:2])[:24].strip('-')
    if not base or not base[0].isalpha():
        base = 'trial-' + base if base else 'trial'
    return base


# ── Pages ────────────────────────────────────────────────────────────────────

def _product():
    return _env('MARKETING_PRODUCT_NAME', 'QuoteRoom')


def _tutorials_line():
    """'New here? …/tutorials' for welcome messages, only while the website shows at least one video."""
    try:
        problem, rows = load_tutorials()
    except Exception:                         # the demo database being unreachable mustn't block a welcome
        return ''
    if problem or not any(r['youtube_id'] and not r['hidden'] for r in rows):
        return ''
    return f"New here? Short setup videos (start with the 4-minute walkthrough): {_site_url()}/tutorials\n\n"


def _welcome_values(url, username, password, ends_on, company):
    ready = (f"I've already put in {company} and your contact details, so your quotations carry your name. "
             "Add your logo, full address and GSTIN in Settings → Company, and your own rates in Rates.\n\n") if company else ''
    return dict(product=_product(), for_company=f' for {company}' if company else '', url=url, username=username,
                password=password, company_note=ready, tutorials=_tutorials_line(), ends_on=ends_on.strftime('%d %b %Y'))


def _welcome_message(name, url, username, password, ends_on, company=''):
    from . import texts
    return texts.render('trial_welcome', hello=f'Hi {name}!' if name else 'Hi!',
                        **_welcome_values(url, username, password, ends_on, company))[1]


def _trial_ready_page(t, name, company, phone, email, lead_id, emailed=''):
    """The page after Create trial: the login (shown only now), and buttons to send it on WhatsApp or by email."""
    from . import mailer
    message = _welcome_message(name, t['url'], t['username'], t['password'], t['ends_on'], company)
    return render_template('console/result.html', title=f'Trial "{t["slug"]}" is ready', trial=t, message=message,
                           wa_url=_wa_link(phone, message), phone=phone, emailed=emailed,
                           mail=dict(name=name, company=company, phone=phone, to=email, lead_id=lead_id or '')
                           if mailer.enabled() else None)


def _on_computer():
    """A computer (not a phone or tablet): WhatsApp links open WhatsApp Web, where the Business account is (the
    desktop app that wa.me opens is the personal one)."""
    ua = (request.headers.get('User-Agent') or '') if has_request_context() else ''
    return 'Mozilla/' in ua and not re.search(r'Mobi|Android|iPhone|iPad|iPod|Tablet', ua)   # (a browser)


def _wa_link(phone, message):
    if not phone:
        return ''
    if _on_computer():
        return f"https://web.whatsapp.com/send?phone={phone}&text={quote(message)}"
    return f"https://wa.me/{phone}?text={quote(message)}"


# ── Follow-up messages on WhatsApp ───────────────────────────────────────────
# Drafts for the trial page's "Message on WhatsApp" card. {name} is filled in on the page (it can be edited there);
# the rest when the page is built. The message opens in the operator's own WhatsApp (wa.me): nothing is sent from here.


def _plan_prices():
    """The plans on, in one line, for the WhatsApp drafts' {prices} (the console's Pricing)."""
    from . import pricing
    return pricing.summary() + ', one price for your whole team'


def _follow_up_texts():
    """[(key, label, text)] for the WhatsApp drafts (console → Messages can change them)."""
    from . import texts
    return [(k[3:], texts.TEXTS[k][1], texts.get(k)[1]) for k in texts.TEXTS if k.startswith('fu_')]


def _first_name(name):
    words = (name or '').split()
    return words[0].title() if words and len(words[0]) > 1 else (name or '').strip()


CONTACT_KEYS = ['company_name', 'company_mobile', 'company_email', 'company_address', 'company_gstin',
                'signatory_name', 'signatory_title']


def full_contact(slugs, open_app=None, extra_phone=''):
    """Everything known about a business, for the top of its trial / customer page: [(label, value, kind, source)],
    kind 'wa' / 'tel' / 'mail' / '' (how to show it). slugs: its trial and customer addresses (the request is linked by
    either). open_app: a context manager into its app (company details, admins), or None. Values seen once only."""
    from . import crypto, subscription
    from .marketing import BUSINESS_TYPES
    from .models import Lead
    rows, seen = [], set()

    def add(label, value, kind='', source=''):
        value = ' '.join(str(value or '').split()) if kind != 'multi' else str(value or '').strip()
        key = (kind if kind in ('wa', 'tel', 'mail') else label, re.sub(r'\D', '', value)[-10:] if kind in ('wa', 'tel') else value.lower())
        if value and key not in seen:
            seen.add(key)
            rows.append((label, value, kind, source))

    slugs = [x for x in dict.fromkeys(slugs) if x]
    lead = None
    with db.engine.connect() as conn:
        lead_id = conn.execute(text("SELECT lead_id FROM public.console_lead_links WHERE slug = ANY(:s) AND status = 'trial' "
                                    'ORDER BY lead_id DESC LIMIT 1'), {'s': slugs}).scalar() if slugs else None
    if lead_id:
        try:
            lead = load_lead(lead_id)
        except Exception:
            lead = None
    if lead:
        src = 'trial request'
        add('Name', lead.get('name'), '', src)
        add('WhatsApp', lead.get('phone'), 'wa', src)
        add('Email', lead.get('email'), 'mail', src)
        add('Company', lead.get('company_name'), '', src)
        add('City', lead.get('city'), '', src)
        bt = lead.get('business_type')
        add('Business', lead.get('business_other') if bt == 'other' and lead.get('business_other') else BUSINESS_TYPES.get(bt, bt), '', src)
        add('Came from', lead.get('source'), '', src)
        if lead.get('created_at'):
            add('Asked for a trial', ist(lead['created_at']), '', src)
    if open_app is not None:
        try:
            from .models import AppSetting, User
            with open_app:
                st = AppSetting.get_many(CONTACT_KEYS)
                admins = [(u.username, u.full_name) for u in User.query.filter_by(role='admin').order_by(User.id)]
            src = 'their app'
            add('Company', st['company_name'], '', src)
            add('Phone', st['company_mobile'], 'tel', src)
            add('Email', st['company_email'], 'mail', src)
            add('Address', st['company_address'], '', src)
            add('GSTIN', st['company_gstin'], '', src)
            if st['signatory_name']:
                add('Signs as', f"{st['signatory_name']}{', ' + st['signatory_title'] if st['signatory_title'] else ''}", '', src)
            add('Admin logins', ', '.join(f'{u}{f" ({n})" if n else ""}' for u, n in admins), '', src)
        except Exception:                         # an unreachable app mustn't break the page
            pass
    add('Phone', extra_phone, 'tel', 'customer record')
    if slugs:
        try:
            subscription.ensure_table()
            with db.engine.connect() as conn:
                pay = conn.execute(text("SELECT payer_name, business_name, email, phone FROM public.platform_payments "
                                        "WHERE slug = ANY(:s) ORDER BY (status = 'paid') DESC, created_at DESC LIMIT 1"),
                                   {'s': slugs}).mappings().first()
            if pay:
                src = 'payment'
                add('Paid by', pay['payer_name'], '', src)
                add('Billing name', pay['business_name'], '', src)
                add('Email', pay['email'], 'mail', src)
                add('Phone', pay['phone'], 'tel', src)
        except Exception:
            pass
    return rows


def contact_name(slug):
    """The person's name from the trial request this business came from (console_lead_links), or ''."""
    try:
        return trial_contact({'slug': slug, 'status': ''})['name'] or ''
    except Exception:
        return ''


def trial_contacts(trials):
    """{slug: {'name', 'phone', 'company', 'email', 'city', 'business', 'source'}} for many trials, in one query to
    the trial requests (and each trial's own phone, company name and email where the request didn't have them)."""
    from . import crypto
    from .marketing import BUSINESS_TYPES
    from .models import Lead
    out = {t['slug']: {'name': '', 'phone': (t.get('usage') or {}).get('phone') or '', 'company': '',
                       'email': t.get('company_email') or '', 'city': '', 'business': '', 'source': ''} for t in trials}
    with db.engine.connect() as conn:
        links = {r[0]: r[1] for r in conn.execute(text(
            "SELECT DISTINCT ON (slug) slug, lead_id FROM public.console_lead_links WHERE status = 'trial' "
            "ORDER BY slug, lead_id DESC")) if r[0] in out}
    engine = _leads_engine_or_none() if links else None
    if engine is not None:
        try:
            from sqlalchemy import inspect, select
            lt = Lead.__table__
            with crypto.using_key(_env('LEADS_DATA_ENCRYPTION_KEY')), engine.connect() as conn:
                present = {c['name'] for c in inspect(conn).get_columns('leads')}
                cols = [lt.c.id, lt.c.name, lt.c.phone, lt.c.business_type, lt.c.business_other, lt.c.source] + \
                    [getattr(lt.c, c) for c in ('company_name', 'city', 'email') if c in present]
                by_id = {r['id']: r for r in conn.execute(select(*cols).where(lt.c.id.in_(list(links.values())))).mappings()}
            for slug, lead_id in links.items():
                r = by_id.get(lead_id)
                if r:
                    kind = r['business_other'] if r['business_type'] == 'other' and r['business_other'] else \
                        BUSINESS_TYPES.get(r['business_type'] or '', '')
                    out[slug].update(name=r['name'] or '', phone=r['phone'] or out[slug]['phone'],
                                     company=r.get('company_name') or '', city=r.get('city') or '',
                                     email=r.get('email') or out[slug]['email'], business=kind or '',
                                     source=r['source'] or '')
        except Exception:                       # the leads database being unreachable mustn't break the page
            pass
    return out


def _followup_trials():
    """Running trials with their usage, phone and company (one pass over the trials) and their contacts."""
    from .models import AppSetting
    trials = [t for t in ops.list_trials() if t['status'] == 'active']
    for t in trials:
        try:
            with tenancy.tenant_context(t['slug'], t['schema_name']):
                s = AppSetting.get_many(['company_mobile', 'company_name', 'company_email'])
            t.setdefault('usage', {})
            if t['usage'] is not None:
                t['usage']['phone'] = ''.join(ch for ch in s['company_mobile'] if ch.isdigit())
            t['company_name'] = s['company_name'] or ''
            t['company_email'] = s['company_email'] or ''
        except Exception:
            t['company_name'] = ''
    contacts = trial_contacts(trials)
    for t in trials:
        t['contact'] = contacts.get(t['slug'], {})
    return trials, contacts


def _followup_message(row, key=None):
    """The follow-up draft for a trial on the board (its stage's, or `key`), with their first name filled in."""
    drafts, _ = follow_ups(row)
    key = key or row['draft_key']
    body = next((b for k, _, b in drafts if k == key), drafts[0][2])
    return body.replace('{name}', _first_name(row['contact'].get('name')) or 'there')


def trial_contact(t):
    """{'name', 'phone', 'company'} for a trial: from the trial request it was made from (console_lead_links), else
    the phone and company name filled in on the trial."""
    from . import crypto
    from .models import AppSetting, Lead
    out = {'name': '', 'phone': '', 'company': '', 'email': '', 'lead_id': None}
    with db.engine.connect() as conn:
        lead_id = out['lead_id'] = conn.execute(text("SELECT lead_id FROM public.console_lead_links WHERE slug = :s AND status = 'trial' "
                                    'ORDER BY lead_id DESC LIMIT 1'), {'s': t['slug']}).scalar()
    engine = _leads_engine_or_none() if lead_id else None
    if engine is not None:
        try:
            from sqlalchemy import inspect, select
            lt = Lead.__table__
            with crypto.using_key(_env('LEADS_DATA_ENCRYPTION_KEY')), engine.connect() as conn:
                present = {c['name'] for c in inspect(conn).get_columns('leads')}
                cols = [lt.c.name, lt.c.phone] + [getattr(lt.c, c) for c in ('company_name', 'email') if c in present]
                row = conn.execute(select(*cols).where(lt.c.id == lead_id)).mappings().first()
            if row:
                out.update(name=row['name'] or '', phone=row['phone'] or '', company=row.get('company_name') or '',
                           email=row.get('email') or '')
        except Exception:                     # the leads database being unreachable mustn't break the trial page
            pass
    if t['status'] == 'active' and not (out['phone'] and out['company']):
        with tenancy.tenant_context(t['slug'], t['schema_name']):
            s = AppSetting.get_many(['company_mobile', 'company_name'])
        out['phone'] = out['phone'] or s['company_mobile'] or ''
        out['company'] = out['company'] or s['company_name'] or ''
    digits = re.sub(r'\D', '', out['phone'])
    out['phone'] = '91' + digits if len(digits) == 10 else digits
    out['name'] = _first_name(out['name'])
    return out


def follow_ups(t):
    """([(key, label, draft)], suggested key) for a trial, from its plan dates and usage."""
    st, u = t.get('status_obj'), t.get('usage') or {}
    fmt = lambda d: d.strftime('%d %b') if d else ''
    values = dict(product=_product(), sender=_env('CONSOLE_SENDER_NAME', 'Harshith'), url=t['url'], prices=_plan_prices(),
                  ends_on=fmt(st.ends_on) if st and st.has_limit else '',
                  delete_on=fmt(st.delete_on) if st and st.has_limit else '')
    from . import texts
    drafts = [(k, label, texts.fill(body, **values)) for k, label, body in _follow_up_texts()]   # {name}: on the page
    from . import followups                      # the same stages as Follow-ups
    stage = followups.stage_of(dict(t, status='active')) if t.get('status', 'active') == 'active' else None
    if stage == 'quoting':
        quiet = u.get('last_seen_at') and (datetime.utcnow() - u['last_seen_at'].replace(tzinfo=None)).days >= 3
        pick = 'checkin' if quiet else 'quote'
    elif stage:
        pick = followups.STAGES[stage][2]
    else:
        pick = 'signin'
    return drafts, pick


def _with_badges(trials):
    """(label, css class) per trial: running / ends today / ended / read-only / due for deletion."""
    today = plan_mod.today()
    for t in trials:
        st = t['status_obj']
        if t['status'] != 'active':
            t['badge'] = (t['status'], 'b-other')
        elif not (st and st.has_limit):
            t['badge'] = ('no plan', 'b-other')
        elif st.delete_on <= today:
            t['badge'] = ('due for deletion', 'b-due')
        elif st.state == 'read_only':
            t['badge'] = ('ended · read-only', 'b-read_only')
        elif st.state == 'grace':
            t['badge'] = ('ended · grace', 'b-grace')
        elif st.days_left <= 1:
            t['badge'] = ('ends today' if st.days_left == 0 else 'ends tomorrow', 'b-reminder')
        else:
            t['badge'] = ('running', 'b-active')
    return trials


@console_bp.route('/')
@login_required
def dashboard():
    trials = _with_badges(ops.list_trials())
    trials.sort(key=lambda t: t.get('created_at') or datetime.min, reverse=True)      # newest first
    try:
        contacts = trial_contacts(trials)       # name, phone, company: shown and searched
    except Exception:
        contacts = {}
    leads = load_leads()
    new_leads = [l for l in (leads or []) if not l['link_status']]
    # A request from someone who already has an app (they asked again, another day): matched by phone or email to a
    # trial, it isn't "not set up": it goes under "Asked again" with their app
    from .marketing import normalise_phone
    known = {}
    for slug, ct in contacts.items():
        for key in (normalise_phone(ct.get('phone') or ''), (ct.get('email') or '').strip().lower()):
            if key:
                known.setdefault(key, slug)
    asked_again = []
    for l in new_leads:
        slug = known.get(normalise_phone(l.get('phone') or '') or '') or known.get((l.get('email') or '').strip().lower())
        if slug:
            l['has_app'] = slug
            asked_again.append(l)
    new_leads = [l for l in new_leads if not l.get('has_app')]
    try:
        demo_stats = load_demo_stats()
    except Exception as exc:                 # the demo database being unreachable shouldn't break the dashboard
        demo_stats = {'error': str(exc)}
    from . import emails, signup
    try:
        email_seen = emails.by_lead() if new_leads else {}
        email_since = emails.tracking_since() if new_leads else None
    except Exception:
        email_seen, email_since = {}, None
    from . import texts
    return render_template('console/dashboard.html', trials=trials, leads=leads, new_leads=new_leads, demo_stats=demo_stats,
                           asked_again=asked_again,
                           lead_wa=texts.get('lead_whatsapp')[1],
                           email_seen=email_seen, email_since=email_since, contacts=contacts,
                           extend_choices=EXTEND_CHOICES, base_domain=tenancy.base_domain(),
                           spares=ops.spare_count(), self_serve=bool(signup._env('SIGNUP_SECRET')))


# ── Today, Spends, Sources (the owner's: app/insights.py, app/spends.py) ─────

@console_bp.route('/today')
@login_required
def today_page():
    from . import insights, notify, platform_switch
    return render_template('console/today.html', v=insights.today_view(), telegram=notify.enabled(),
                           morning=platform_switch.console_value(insights.MORNING_KEY, raw=True) == '1')


@console_bp.route('/today/telegram', methods=['POST'])
@login_required
def today_telegram():
    """The morning summary on Telegram: on, off, or one now to see it."""
    from . import insights, platform_switch
    action = request.form.get('action')
    if action == 'send':
        sent = insights.send_morning(force=True)
        flash('Sent to your Telegram.' if sent else 'Telegram did not take it. Check Features → Telegram alerts.', 'ok' if sent else 'error')
    else:
        platform_switch.set_switch(insights.MORNING_KEY, action == 'on')
        audit('today_telegram', None, 'on' if action == 'on' else 'off')
        flash('You\'ll get this on Telegram every morning, about 8:30.' if action == 'on' else 'The morning message is off.', 'ok')
    return redirect(url_for('console.today_page'))


@console_bp.route('/sources')
@login_required
def sources_page():
    from . import insights, spends
    today = plan_mod.today()
    month = '' if request.args.get('month') == 'all' else spends.clean_month(request.args.get('month'), today)
    months = spends.last_months(12, today)
    return render_template('console/sources.html', s=insights.sources(month or None), month=month, months=months,
                           month_start=spends.month_start,
                           meta_spend=spends.by_month([month])[month]['meta'] if month else None)


@console_bp.route('/spends')
@login_required
def spends_page():
    from . import insights, spends
    today = plan_mod.today()
    month = spends.clean_month(request.args.get('month'), today)
    months = spends.last_months(12, today)
    data = spends.by_month(list(dict.fromkeys(months + [month])))
    received = insights.received_by_month(insights.payments())
    typed = ' '.join(r['name'].lower() for r in data[month]['rows'] if r['item'])
    twice = [r['name'] for r in data[month]['rows'] if r['auto'] and r['auto'] in typed]
    return render_template('console/spends.html', month=month, months=months, data=data, received=received, now=data[month],
                           items=spends.items(), twice=twice, conf=spends.settings(), connected=spends.connected(), read=spends.last_read(),
                           detail=spends.auto_detail(month), categories=spends.CATEGORIES, every=spends.EVERY,
                           currencies=spends.CURRENCIES, ideas=spends.IDEAS, auto=spends.AUTO, today=today,
                           month_start=spends.month_start)


@console_bp.route('/spends/<action>', methods=['POST'])
@login_required
def spends_action(action):
    from . import spends
    today = plan_mod.today()
    month = spends.clean_month(request.form.get('month'), today)
    try:
        if action == 'add':
            done = f'Added {spends.add_item(request.form, today)}.'
        elif action == 'settings':
            spends.save_settings(request.form)
            done = 'Saved.'
        elif action == 'refresh':
            status = spends.refresh(today)
            bad = [f'{spends.AUTO[s][0]}: {why}' for s, why in status.items() if why != 'ok']
            if bad:
                raise ValueError('Could not read ' + '; '.join(bad))
            done = 'Read again: ' + ', '.join(spends.AUTO[s][0] for s in status) + '.' if status else 'Nothing is connected yet.'
        elif action in ('bill', 'stop', 'resume', 'delete'):
            item = spends.get(request.form.get('id', 0, type=int))
            if not item:
                abort(404)
            if action == 'bill':
                spends.set_bill(item, month, request.form.get('amount'))
                done = f'Saved the bill for {item["name"]}.'
            elif action == 'stop':
                spends.stop(item['id'], today)
                done = f'{item["name"]} stops after this month.'
            elif action == 'resume':
                spends.resume(item['id'])
                done = f'{item["name"]} counts every month again.'
            else:
                spends.delete(item['id'])
                done = f'Deleted {item["name"]} from every month.'
        else:
            abort(404)
        audit('spends_' + action, None, done[:200])
        flash(done, 'ok')
    except ValueError as exc:
        flash(str(exc), 'error')
    return redirect(url_for('console.spends_page', month=month))


# ── Partner program (app/referrals.py) ──────────────────────────────────────────

@console_bp.route('/partners', methods=['GET', 'POST'])
@login_required
def partners_page():
    """Partner program: the rules, applications to approve, partners, and the payouts due this month."""
    import json
    from . import platform_switch, referrals
    referrals.ensure_tables()
    try:
        rules = referrals.parse(json.loads(platform_switch.console_value(referrals.KEY, raw=True) or '{}'))
    except Exception:
        rules = referrals.parse({})
    if request.method == 'POST':
        rules, errors = referrals.validate(request.form)
        if errors:
            for e in errors:
                flash(e, 'error')
            return redirect(url_for('console.partners_page') + '#rules')
        value = json.dumps(rules)
        platform_switch.set_value(referrals.KEY, value)
        note = ''
        website = _leads_engine_or_none()
        if website is not None:                   # the website's trial form shows the Partner code box from its copy
            try:
                with website.begin() as conn:
                    conn.execute(text('DELETE FROM app_settings WHERE key = :k'), {'k': referrals.KEY})
                    conn.execute(text('INSERT INTO app_settings (key, value) VALUES (:k, :v)'), {'k': referrals.KEY, 'v': value})
            except Exception:
                note = ' The website could not be updated: save again.'
        audit('referrals_rules', None, value)
        flash('Saved. The apps follow within a minute, the website now.' + note, 'ok' if not note else 'error')
        return redirect(url_for('console.partners_page') + '#rules')
    try:
        referrals.sync()
    except Exception as exc:
        flash(f'Could not bring earnings up to date: {exc}', 'error')
    everyone = referrals.all_partners()
    counts = {}
    with db.engine.connect() as conn:
        for slug, n in conn.execute(text('SELECT partner, COUNT(*) FROM public.partner_referrals GROUP BY partner')):
            counts[slug] = n
    return render_template('console/partners.html', rules=rules, partners=everyone, counts=counts,
                           totals={p['slug']: referrals.totals(p['slug']) for p in everyone if p['status'] != 'applied'},
                           due=referrals.due(), pct_of=referrals.pct_of, months_of=referrals.months_of, STATUSES=referrals.STATUSES, waivers=referrals.waivers(),
                           eligibility={p['slug']: referrals.eligibility(p['slug']) for p in everyone if p['status'] == 'applied'})


@console_bp.route('/partners/<slug>', methods=['GET'])
@login_required
def partner_detail(slug):
    from . import referrals
    p = referrals.get(slug)
    if not p:
        abort(404)
    try:
        referrals.sync()
    except Exception:
        pass
    return render_template('console/partner.html', p=p, pct=referrals.pct_of(p), months=referrals.months_of(p), rules=referrals.settings(),
                           payout=referrals.payout_details(p), refs=referrals.referrals(slug),
                           earnings=referrals.earnings(slug), payouts=referrals.payouts(slug),
                           totals=referrals.totals(slug), active=referrals.plan_active(slug),
                           eligible=referrals.eligibility(slug), link=referrals.signup_link(p['code']) if p.get('code') else '',
                           STATUSES=referrals.STATUSES, EARNING=referrals.EARNING, today=date.today().isoformat())


def _months_field(raw):
    raw = (raw or '').strip()
    if not raw:
        return None
    if not raw.isdigit() or int(raw) > 120:
        raise __import__('app.referrals', fromlist=['ReferralError']).ReferralError('Months: a whole number from 0 (no limit) to 120.')
    return int(raw)


def _pct_field(raw):
    raw = (raw or '').strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        raise __import__('app.referrals', fromlist=['ReferralError']).ReferralError('The % is a number from 0 to 100.')
    if not 0 <= v <= 100:
        raise __import__('app.referrals', fromlist=['ReferralError']).ReferralError('The % is a number from 0 to 100.')
    return v


@console_bp.route('/partners/<slug>/<action>', methods=['POST'])
@login_required
def partner_action(slug, action):
    """approve (code, pct) · reject (note) · stop (note) · restart · update (code, pct) · paid (amount, reference, date)."""
    from . import referrals
    p = referrals.get(slug)
    if not p:
        abort(404)
    f = request.form
    try:
        if action == 'approve':
            p = referrals.approve(slug, f.get('code') or None, _pct_field(f.get('pct')), _months_field(f.get('months')))
            audit('partner_approve', slug, f'{p["code"]}, {referrals.pct_of(p)}%, {referrals.months_of(p)} months')
            flash(f'Approved: {p["business"] or slug} is a partner with code {p["code"]}. Let them know: '
                  'their Partner program page now shows the code and link.', 'ok')
        elif action in ('reject', 'stop'):
            referrals.decide(slug, 'rejected' if action == 'reject' else 'stopped', f.get('note'))
            audit(f'partner_{action}', slug, f.get('note') or '')
            flash('Not approved.' if action == 'reject' else 'Stopped: their code no longer takes sign-ups and their '
                  'referrals\' payments don\'t count from now.', 'ok')
        elif action == 'restart':
            referrals.decide(slug, 'approved')
            audit('partner_restart', slug)
            flash('Started again.', 'ok')
        elif action == 'update':
            referrals.update(slug, f.get('code'), _pct_field(f.get('pct')), _months_field(f.get('months')))
            audit('partner_update', slug, f'{f.get("code")}, {f.get("pct") or "default"}%, {f.get("months") or "default"} months')
            flash('Saved. New payments earn at this % and period; ones already recorded keep theirs.', 'ok')
        elif action == 'paid':
            try:
                paid_on = date.fromisoformat(f.get('paid_on') or date.today().isoformat())
            except ValueError:
                raise referrals.ReferralError('Choose the date it was paid.')
            referrals.mark_paid(slug, f.get('amount'), f.get('reference'), paid_on, f.get('note'))
            audit('partner_paid', slug, f'₹{f.get("amount")} {f.get("reference") or ""}')
            flash('Payout recorded: it shows on their Partner program page.', 'ok')
        else:
            abort(404)
    except referrals.ReferralError as exc:
        flash(str(exc), 'error')
    return redirect(request.form.get('next') or url_for('console.partner_detail', slug=slug))


@console_bp.route('/partners/<slug>/link', methods=['POST'])
@login_required
def partner_link(slug):
    """Attach a business to this partner by hand (it forgot the code, or the code didn't count): its payments count
    from now, the ones it already made included (within the partner's earning period)."""
    from . import referrals
    p = referrals.get(slug)
    if not p:
        abort(404)
    other = (request.form.get('business_slug') or '').strip().lower()
    with db.engine.connect() as conn:
        known = conn.execute(text('SELECT 1 FROM public.tenants WHERE slug = :s'), {'s': other}).first()
        if not known and conn.execute(text("SELECT to_regclass('public.customers')")).scalar():
            known = conn.execute(text('SELECT 1 FROM public.customers WHERE slug = :s'), {'s': other}).first()
        current = conn.execute(text('SELECT partner FROM public.partner_referrals WHERE slug = :s'), {'s': other}).scalar()
    if not known:
        flash(f'No app called "{other}".', 'error')
    elif other == slug:
        flash('A partner can\'t be its own referral.', 'error')
    elif current:
        flash(f'"{other}" is already linked to {current}.', 'error')
    elif not p.get('code'):
        flash('Approve the partner first (it needs a code).', 'error')
    else:
        referrals.link(other, p, request.form.get('business') or other)
        audit('referral_linked_by_hand', other, f'{p["code"]} ({slug})')
        try:
            referrals.sync()
        except Exception:
            pass
        flash(f'"{other}" is now linked to {p["business"] or slug}: its payments count (see below).', 'ok')
    return redirect(url_for('console.partner_detail', slug=slug))


@console_bp.route('/partners/waiver', methods=['POST'])
@login_required
def partner_waiver():
    """Let one paying business apply before its months on a paid plan are up (or take that back)."""
    from . import referrals
    slug = (request.form.get('slug') or '').strip().lower()
    on = request.form.get('on') == '1'
    if on:
        with db.engine.connect() as conn:
            known = conn.execute(text('SELECT 1 FROM public.tenants WHERE slug = :s'), {'s': slug}).first()
            if not known and conn.execute(text("SELECT to_regclass('public.customers')")).scalar():
                known = conn.execute(text('SELECT 1 FROM public.customers WHERE slug = :s'), {'s': slug}).first()
        if not known:
            flash(f'No app called "{slug}".', 'error')
            return redirect(url_for('console.partners_page') + '#waivers')
        if not referrals.paid_since(slug) or not referrals.plan_active(slug):
            flash(f'"{slug}" isn\'t on an active paid plan: it can apply once it is (the waiver only skips the months).', 'error')
            return redirect(url_for('console.partners_page') + '#waivers')
    referrals.set_waiver(slug, on)
    audit('partner_waiver', slug, 'on' if on else 'off')
    flash(f'"{slug}" can apply now (its Partner program page shows the form).' if on else f'Waiver removed for "{slug}".', 'ok')
    return redirect(url_for('console.partners_page') + '#waivers')


@console_bp.route('/partners/earnings/<int:earning_id>/<action>', methods=['POST'])
@login_required
def partner_earning(earning_id, action):
    """Leave a payment out (with the reason the partner sees), or count it again."""
    from . import referrals
    if action == 'exclude':
        referrals.exclude(earning_id, request.form.get('reason'))
        audit('partner_exclude', str(earning_id), request.form.get('reason') or '')
        flash('Left out. The partner sees the reason on their page.', 'ok')
    elif action == 'include':
        referrals.include(earning_id)
        audit('partner_include', str(earning_id))
        flash('Counted again.', 'ok')
    else:
        abort(404)
    return redirect(request.form.get('next') or url_for('console.partners_page'))


@console_bp.route('/partners/payouts/<int:payout_id>/delete', methods=['POST'])
@login_required
def partner_payout_delete(payout_id):
    from . import referrals
    referrals.delete_payout(payout_id)
    audit('partner_payout_delete', str(payout_id))
    flash('Payout removed (recorded by mistake).', 'ok')
    return redirect(request.form.get('next') or url_for('console.partners_page'))


@console_bp.route('/pricing', methods=['GET', 'POST'])
@login_required
def pricing_page():
    """Plans and prices (app/pricing.py): which plans are offered and at what price, in the app's Plan page, the
    website's pricing cards, the set-up and payment pages and the messages. No code change to change a price."""
    import json
    from . import platform_switch, pricing
    try:
        data = pricing.parse(json.loads(platform_switch.console_value(pricing.KEY, raw=True) or '{}'))
    except Exception:
        data = pricing.parse({})
    errors = []
    if request.method == 'POST':
        data, errors = pricing.validate(request.form)
        if not errors:
            value = json.dumps(data)
            platform_switch.set_value(pricing.KEY, value)
            website, note = _leads_engine_or_none(), ''
            if website is not None:                   # the website reads its own database (kept on the nightly reset)
                try:
                    with website.begin() as conn:
                        conn.execute(text('DELETE FROM app_settings WHERE key = :k'), {'k': pricing.KEY})
                        conn.execute(text('INSERT INTO app_settings (key, value) VALUES (:k, :v)'),
                                     {'k': pricing.KEY, 'v': value})
                except Exception:
                    note = ' The website could not be updated: save again.'
            audit('pricing', None, '; '.join(f'{k} ₹{v["price"]}{"" if v["on"] else " (off)"}'
                                             for k, v in data['plans'].items()) + f'; AI uses ₹{data["addon"]}')
            flash('Saved. The apps show the new prices within a minute, the website now. Monthly autopays already '
                  'running keep their amount.' + note, 'ok' if not note else 'error')
            return redirect(url_for('console.pricing_page'))
        for e in errors:
            flash(e, 'error')
    return render_template('console/pricing.html', data=data, pricing=pricing, website=_leads_engine_or_none() is not None,
                           summary=pricing.summary(data))


@console_bp.route('/announcements', methods=['GET', 'POST'])
@login_required
def announcements_page():
    """Announcements (app/announcements.py): a banner at the top of the apps, for trials, customers or both."""
    from . import announcements as ann
    form = {}
    if request.method == 'POST':
        values, errors = ann.validate(request.form)
        if errors:
            for e in errors:
                flash(e, 'error')
            form = request.form
        else:
            new_id = ann.add(**values)
            audit('announcement', f'#{new_id}', f'{values["audience"]}: {values["message"][:150]}')
            flash('Announcement on. The apps show it within a minute.', 'ok')
            return redirect(url_for('console.announcements_page'))
    return render_template('console/announcements.html', rows=ann.all_rows(), audiences=ann.AUDIENCES, levels=ann.LEVELS,
                           form=form, max_len=ann.MAX_LEN, today=plan_mod.today())


@console_bp.route('/announcements/<int:ann_id>/<action>', methods=['POST'])
@login_required
def announcement_action(ann_id, action):
    from . import announcements as ann
    if action == 'delete':
        ann.delete(ann_id)
    elif action in ('on', 'off'):
        ann.set_active(ann_id, action == 'on')
    else:
        abort(404)
    audit(f'announcement_{action}', f'#{ann_id}')
    return redirect(url_for('console.announcements_page'))


@console_bp.route('/features/telegram', methods=['POST'])
@login_required
def telegram_alerts():
    """Telegram alerts (app/notify.py): find the chat to send to, or send a test."""
    from . import notify
    if not os.environ.get('TELEGRAM_BOT_TOKEN'):
        flash('Set TELEGRAM_BOT_TOKEN on the console first (from @BotFather).', 'error')
    elif request.form.get('action') == 'find':
        try:
            chats = notify.find_chats()
        except Exception as exc:
            chats, err = [], str(exc)
            flash(f'Telegram didn\'t answer: {err}', 'error')
        else:
            flash(('Your chat: ' + '; '.join(f'{name}: {cid}' for cid, name in chats) + '. Set TELEGRAM_CHAT_ID to that number.')
                  if chats else 'No messages yet: open your bot in Telegram, tap Start (or send "hi"), then try again.',
                  'ok' if chats else 'error')
    else:
        sent = notify.send('✅ QuoteRoom alerts are on', ['New trials, booked calls and payments will come here.'],
                           console_path='/')
        flash('Test sent: check Telegram.' if sent else 'Not sent: check TELEGRAM_CHAT_ID (and that you tapped Start '
              'in your bot).', 'ok' if sent else 'error')
    audit('telegram_' + (request.form.get('action') or 'test'))
    return redirect(url_for('console.features_page') + '#telegram')


@console_bp.route('/features')
@login_required
def features_page():
    """The switches for every trial and customer in the shared app: Bring your old quotation, the AI helpers on
    quotations and the material list (each a switch in the trials database, app/platform_switch.py)."""
    from . import ai_import, ai_tools, material_list, platform_switch
    try:
        ai = {'on': ai_import.console_switch(), 'recent': ai_import.recent(10)}
    except Exception:
        ai = {'on': False, 'recent': []}
    try:
        mat_on = platform_switch.console_value(material_list.SWITCH_KEY)
        helpers = {k: platform_switch.console_value(f['switch']) for k, f in ai_tools.FEATURES.items()}
    except Exception:
        mat_on, helpers = False, {k: False for k in ai_tools.FEATURES}
    from . import assistant
    try:
        helper = {'on': platform_switch.console_value(assistant.SWITCH_KEY),
                  'limits': assistant.limits(platform_switch.console_value(assistant.LIMITS_KEY, raw=True) or '{}')}
    except Exception:
        helper = {'on': False, 'limits': assistant.LIMITS}
    helper['per_credit'] = assistant.PER_CREDIT
    from . import workshop
    try:
        ws_on = platform_switch.console_value(workshop.SWITCH_KEY)
    except Exception:
        ws_on = False
    from . import business, subscription, welcome
    try:
        saved = business.parse_kinds(platform_switch.console_value(business.KINDS_KEY, raw=True))
    except Exception:
        saved = None
    kinds = {'all': welcome.KINDS, 'always': business.ALWAYS_OFFERED, 'saved': saved is not None,
             'on': set(business.OFFERED_BEFORE if saved is None else saved) | set(business.ALWAYS_OFFERED),
             'website': _leads_engine_or_none() is not None}
    from . import callbook
    try:
        call_hours, call_next, call_blocks = callbook.hours(), callbook.slots()[:2], callbook.blocks()
    except Exception:
        call_hours, call_next, call_blocks = dict(callbook.DEFAULT_HOURS), [], []
    from . import notify, signup
    try:
        self_serve = platform_switch.console_value(signup.SELF_SERVE_KEY, raw=True) == '1'
    except Exception:
        self_serve = False
    try:
        auto_delete = {'on': platform_switch.console_value(AUTO_DELETE_KEY, raw=True) == '1',
                       'due': [t['slug'] for t in trials_to_delete()]}
    except Exception:
        auto_delete = {'on': False, 'due': []}
    telegram = {'token': bool(os.environ.get('TELEGRAM_BOT_TOKEN')), 'on': notify.enabled(),
                'console': bool(os.environ.get('CONSOLE_URL'))}
    from . import mailer, request_email
    request_mail = dict(request_email.settings(), mail_ready=mailer.enabled(), operator=mailer.operator())
    return render_template('console/features.html', ai=ai, mat_on=mat_on, ws_on=ws_on, helpers=helpers, helper=helper, kinds=kinds, telegram=telegram,
                           self_serve=self_serve, auto_delete=auto_delete, request_mail=request_mail,
                           call_hours=call_hours, call_days=callbook.DAYS, call_next=call_next, call_blocks=call_blocks,
                           today_ist=(datetime.utcnow() + callbook.IST).date().isoformat(),
                           allowance={k: ai_tools.allowance(k) for k in ai_tools.ALLOWANCE},
                           addon_price=subscription.prices()[plan_mod.ADDON])


@console_bp.route('/features/ai-import', methods=['POST'])
@login_required
def ai_import_switch():
    """Bring your old quotation (app/ai_import.py): on or off for every trial and customer in the shared app."""
    from . import ai_import
    on = request.form.get('on') == '1'
    ai_import.set_switch(on)
    audit('ai_import', None, 'on' if on else 'off')
    flash('Bring your old quotation is ' + ('on for every trial and customer (within a minute).' if on else
                                            'off for every trial and customer (within a minute).'), 'ok')
    return redirect(url_for('console.features_page') + '#ai-import')


@console_bp.route('/features/material-list', methods=['POST'])
@login_required
def material_list_switch():
    """Material list (app/material_list.py): on or off for every trial and customer in the shared app."""
    from . import material_list, platform_switch
    on = request.form.get('on') == '1'
    platform_switch.set_switch(material_list.SWITCH_KEY, on)
    audit('material_list', None, 'on' if on else 'off')
    flash('Material list is ' + ('on for every trial and customer (within a minute).' if on else
                                 'off for every trial and customer (within a minute).'), 'ok')
    return redirect(url_for('console.features_page') + '#material-list')


@console_bp.route('/features/workshop', methods=['POST'])
@login_required
def workshop_switch():
    """Workshop (app/workshop.py): the cabinet designer and cut list, on or off for every trial and customer."""
    from . import platform_switch, workshop
    on = request.form.get('on') == '1'
    platform_switch.set_switch(workshop.SWITCH_KEY, on)
    audit('workshop', None, 'on' if on else 'off')
    flash('Workshop is ' + ('on for every trial and customer (within a minute).' if on else
                            'off for every trial and customer (within a minute).'), 'ok')
    return redirect(url_for('console.features_page') + '#workshop')


@console_bp.route('/features/call-hours', methods=['POST'])
@login_required
def call_hours():
    """Call bookings (app/callbook.py): when trials can book a free set-up call with us, India time."""
    import json
    from . import callbook, platform_switch
    found = {}
    for d, day in enumerate(callbook.DAYS):
        text_ = ' '.join(request.form.get(f'day{d}', '').split())
        try:
            callbook.parse_ranges(text_)
        except ValueError as exc:
            flash(f'{day}: {exc}', 'error')
            return redirect(url_for('console.features_page') + '#calls')
        found[str(d)] = text_
    platform_switch.set_value(callbook.SWITCH_KEY, json.dumps(found))
    audit('call_hours', None, '; '.join(f'{callbook.DAYS[int(d)][:3]} {v or "off"}' for d, v in found.items()))
    flash('Call hours saved. Trials see the new times within a minute.', 'ok')
    return redirect(url_for('console.features_page') + '#calls')


@console_bp.route('/features/call-blocks', methods=['POST'])
@login_required
def call_blocks():
    """Block a day or a time for set-up calls (or unblock one): those slots go from what trials can book."""
    import json
    from . import callbook, platform_switch
    today = (datetime.utcnow() + callbook.IST).date().isoformat()
    found = [b for b in callbook.blocks() if b['date'] >= today]             # past ones dropped
    if request.form.get('remove') is not None:
        i = request.form.get('remove', type=int)
        if i is not None and 0 <= i < len(found):
            gone = found.pop(i)
            audit('call_unblock', None, f"{gone['date']} {gone.get('start') or 'all day'}")
            flash('Unblocked.', 'ok')
    else:
        try:
            block = callbook.new_block(request.form.get('date'), request.form.get('start'), request.form.get('end'),
                                       request.form.get('note'))
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('console.features_page') + '#calls')
        found.append(block)
        audit('call_block', None, f"{block['date']} {block['start'] + '-' + block['end'] if block['start'] else 'all day'}")
        flash('Blocked. Trials no longer see those times (within a minute).', 'ok')
    found.sort(key=lambda b: (b['date'], b.get('start') or ''))
    platform_switch.set_value(callbook.BLOCKS_KEY, json.dumps(found))
    return redirect(url_for('console.features_page') + '#calls')


@console_bp.route('/features/kinds', methods=['POST'])
@login_required
def business_kinds():
    """Kinds of business (app/business.py): which a new business can choose, on the website and in the guided setup."""
    import json
    from . import business, platform_switch, welcome
    on = [k for k in welcome.KINDS if k in request.form.getlist('kind') or k in business.ALWAYS_OFFERED]
    value = json.dumps(on)
    platform_switch.set_value(business.KINDS_KEY, value)
    website = _leads_engine_or_none()
    note = ''
    if website is not None:                       # the website reads its own database (kept on the nightly reset)
        try:
            with website.begin() as conn:
                conn.execute(text('DELETE FROM app_settings WHERE key = :k'), {'k': business.KINDS_KEY})
                conn.execute(text('INSERT INTO app_settings (key, value) VALUES (:k, :v)'),
                             {'k': business.KINDS_KEY, 'v': value})
        except Exception:
            note = ' The website could not be updated: try again.'
    audit('business_kinds', None, ', '.join(on))
    flash(f'Saved: {len(on)} kinds of business offered (the guided setup within a minute, the website now).' + note,
          'ok' if not note else 'error')
    return redirect(url_for('console.features_page') + '#kinds')


@console_bp.route('/features/request-email', methods=['POST'])
@login_required
def request_email_save():
    """Email to new requests (app/request_email.py): on/off and its words. Saved here and copied to the website."""
    import json
    from . import platform_switch, request_email
    cfg = request_email.clean({'on': request.form.get('on') == '1', 'subject': request.form.get('subject'),
                               'heading': request.form.get('heading'), 'body': request.form.get('body')})
    value = json.dumps(cfg)
    platform_switch.set_value(request_email.KEY, value)
    note = ''
    website = _leads_engine_or_none()
    if website is not None:                       # the website sends it, from its own copy
        try:
            with website.begin() as conn:
                conn.execute(text('DELETE FROM app_settings WHERE key = :k'), {'k': request_email.KEY})
                conn.execute(text('INSERT INTO app_settings (key, value) VALUES (:k, :v)'), {'k': request_email.KEY, 'v': value})
        except Exception:
            note = ' The website could not be updated: save again.'
    else:
        note = ' The website isn\'t connected (LEADS_DATABASE_URL), so it still sends the words it had.'
    audit('request_email', None, 'on' if cfg['on'] else 'off')
    flash(('Saved: new requests get this email.' if cfg['on'] else 'Saved: the email to new requests is off.') + note,
          'ok' if not note else 'error')
    return redirect(url_for('console.features_page') + '#request-email')


@console_bp.route('/features/request-email/preview')
@login_required
def request_email_preview():
    """The email as a new request sees it (the saved words, a sample name and company)."""
    from . import request_email
    _subject, _text, page = request_email.compose(request_email.settings(), 'Meera Shah', 'Shah Interiors')
    return page


@console_bp.route('/features/request-email/test', methods=['POST'])
@login_required
def request_email_test():
    """Send the saved email to our own mailbox, to see it in a real mail app."""
    from . import mailer, request_email
    cfg = dict(request_email.settings(), on=True)
    subject, text_, page = request_email.compose(cfg, 'Meera Shah', 'Shah Interiors')
    ok = mailer.enabled() and mailer.send(mailer.operator(), '[Test] ' + subject, text_, html=page)
    flash(f'Test sent to {mailer.mask(mailer.operator())}.' if ok else
          'Could not send the test: email isn\'t set up here (PLATFORM_SMTP_…), or the mail server refused it.',
          'ok' if ok else 'error')
    return redirect(url_for('console.features_page') + '#request-email')


@console_bp.route('/features/self-serve', methods=['POST'])
@login_required
def self_serve_switch():
    """Website sign-ups (app/signup.py): on, businesses set up their own trial or buy a plan on the website; off (the
    default), the website takes their details and says we'll reach out in a few hours, and we call them."""
    from . import platform_switch, signup
    on = request.form.get('on') == '1'
    value = '1' if on else '0'
    platform_switch.set_value(signup.SELF_SERVE_KEY, value)
    website = _leads_engine_or_none()
    note = ''
    if website is not None:                       # the website reads its own copy
        try:
            with website.begin() as conn:
                conn.execute(text('DELETE FROM app_settings WHERE key = :k'), {'k': signup.SELF_SERVE_KEY})
                conn.execute(text('INSERT INTO app_settings (key, value) VALUES (:k, :v)'), {'k': signup.SELF_SERVE_KEY, 'v': value})
        except Exception:
            note = ' The website could not be updated: try again.'
    else:
        note = ' The website isn\'t connected (LEADS_DATABASE_URL), so it was not changed.'
    audit('website_self_serve', None, 'on' if on else 'off')
    flash(('Website sign-ups: businesses set up their own trial or buy a plan.' if on else
           'Website sign-ups: businesses leave their details and are told we\'ll reach out in a few hours.') + note,
          'ok' if not note else 'error')
    return redirect(url_for('console.features_page') + '#self-serve')


@console_bp.route('/features/ai-<feature>', methods=['POST'])
@login_required
def ai_helper_switch(feature):
    """An AI helper on quotations (app/ai_tools.py: draft, check): on or off for every trial and customer."""
    from . import ai_tools, platform_switch
    if feature not in ai_tools.FEATURES:
        abort(404)
    on = request.form.get('on') == '1'
    f = ai_tools.FEATURES[feature]
    platform_switch.set_switch(f['switch'], on)
    audit(f['switch'], None, 'on' if on else 'off')
    flash(f'{f["label"]} is ' + ('on' if on else 'off') + ' for every trial and customer (within a minute).', 'ok')
    return redirect(url_for('console.features_page') + '#ai-helpers')


@console_bp.route('/features/assistant', methods=['POST'])
@login_required
def assistant_switch():
    """The assistant (app/assistant.py): on or off for every paying customer, or its messages a month by plan."""
    from . import assistant, platform_switch
    if 'on' in request.form:
        on = request.form['on'] == '1'
        assistant.set_everyone(on)
        audit('assistant', None, 'on' if on else 'off')
        flash('The assistant is on for every paying customer (within a minute).' if on else
              'The assistant is off (within a minute), except for customers you turned on yourself on their page.', 'ok')
    else:
        limits = assistant.clean_limits(request.form)
        platform_switch.set_value(assistant.LIMITS_KEY, json.dumps(limits))
        audit('assistant_limits', None, f'{limits["standard"]} / {limits["ai"]} with AI')
        flash(f'Assistant messages a month: {limits["standard"]}, or {limits["ai"]} on a plan with AI.', 'ok')
    return redirect(url_for('console.features_page') + '#assistant')


@console_bp.route('/spares', methods=['POST'])
@login_required
def top_up_spares():
    try:
        made = ops.top_up_spares()
    except ops.OpsError as exc:
        flash(f'Could not make ready-made trials: {exc}', 'error')
    else:
        audit('spares_top_up', None, f'{made} made')
        flash(f'{made} ready-made trial(s) made; {ops.spare_count()} ready.' if made else 'Already enough ready-made trials.', 'ok')
    return redirect(url_for('console.dashboard'))


@console_bp.route('/trials', methods=['POST'])
@login_required
def create_trial():
    slug = request.form.get('slug', '').strip().lower()
    username = request.form.get('admin_username', '').strip() or 'admin'
    days = request.form.get('days', '7')
    lead_id = request.form.get('lead_id', type=int)
    name = request.form.get('name', '').strip()[:80]
    company = request.form.get('company', '').strip()[:80]
    city = ' '.join(request.form.get('city', '').split())[:60]
    email = request.form.get('email', '').strip()[:120]
    phone = re.sub(r'\D', '', request.form.get('phone', ''))[:15]
    if lead_id:                                   # set up already, e.g. by them from the emailed link meanwhile
        with db.engine.connect() as conn:
            done = conn.execute(text("SELECT slug FROM public.console_lead_links WHERE lead_id = :i AND status = 'trial'"),
                                {'i': lead_id}).scalar()
        if done:
            flash(f'This request already has a trial: "{done}" (they may have set it up themselves from the email '
                  'link).' + (' Here it is.' if can('console.trial_detail') else ''), 'ok')
            return redirect(url_for('console.trial_detail', slug=done) if can('console.trial_detail') else _home())
    partner = _referral_for(lead_id, {'phone': phone}) if lead_id else None    # Partner program
    try:
        days = int(days)
        if is_member():                           # a team member: up to the days the owner allows them (Team)
            from . import console_team
            days = max(1, min(days, console_team.trial_days_cap(g.console_member)))
        if partner and days == 7:                 # the referral's longer trial, unless you chose another length
            days = __import__('app.referrals', fromlist=['settings']).settings()['trial_days']
        t = ops.create_trial(slug, username, None, days, company=company, phone=phone, city=city, email=email,
                             kind=request.form.get('business_type', '').strip()[:20] or None)
    except (ops.OpsError, ValueError) as exc:
        with db.engine.connect() as conn:
            existing = conn.execute(text('SELECT status FROM public.tenants WHERE slug = :s'), {'s': slug}).scalar()
        if existing == 'active':
            flash(f'"{slug}" is already a trial. For this request, choose another address name.', 'error')
            return redirect(url_for('console.trial_detail', slug=slug) if can('console.trial_detail') else _home())
        if existing:
            flash(f'Could not create trial: "{slug}" is taken by an app that is {existing} '
                  f'({"stopped half-way while being made: delete it on its page, then try again" if existing == "creating" else "see Customers"}).',
                  'error')
        else:
            flash(f'Could not create trial: {exc}', 'error')
        return redirect(_home())
    if lead_id:
        _link_lead(lead_id, 'trial', t['slug'])
        _link_referral(partner, t['slug'], company, lead_id)
    audit('trial_create', t['slug'], f'{days} days' + (f', lead #{lead_id}' if lead_id else ''))
    return _trial_ready_page(t, name, company, phone, email, lead_id)


@console_bp.route('/trials/<slug>/email-login', methods=['POST'])
@login_required
def trial_email_login(slug):
    """"Email it" on the page after Create trial: the login by email. The page sends back the password it shows (only
    its hash is kept), so the same page comes back with it. No copy to hello@: it has a password in it."""
    from . import emails, mailer, texts
    t = _trial_or_404(slug)
    f = request.form
    username, password = f.get('username', '').strip()[:80], f.get('password', '')[:200]
    if not username or not password or not t['status_obj'] or not t['status_obj'].ends_on:
        abort(400)
    name, company = f.get('name', '').strip()[:80], f.get('company', '').strip()[:80]
    phone, lead_id = re.sub(r'\D', '', f.get('phone', ''))[:15], f.get('lead_id', type=int)
    to = f.get('to', '').strip()[:120]
    t = dict(t, username=username, password=password, ends_on=t['status_obj'].ends_on)
    sent = False
    if not mailer.enabled():
        flash("Email isn't set up on the console (PLATFORM_SMTP_* in Vercel).", 'error')
    elif not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', to):
        flash('Enter a valid email address.', 'error')
    else:
        url = app_login_url(slug, username)
        first = _first_name(name)
        subject, body = texts.render('trial_ready_email', hello=f'Hello {first}' if first else 'Hello',
                                     **_welcome_values(url, username, password, t['ends_on'], company))
        sent = emails.send(to, subject, body, kind='trial_login', slug=slug, lead_id=lead_id, bcc=False,
                           buttons={url: 'Open your app'})
        if sent:
            audit('trial_login_email', slug, mailer.mask(to))
        else:
            flash('The email could not be sent. Try again, or send it on WhatsApp.', 'error')
    return _trial_ready_page(t, name, company, phone, to, lead_id, emailed=to if sent else '')


def _trial_or_404(slug):
    match = [t for t in _with_badges(ops.list_trials()) if t['slug'] == slug]
    if not match:
        abort(404)
    return match[0]


@console_bp.route('/trials/<slug>')
@login_required
def trial_detail(slug):
    t = _trial_or_404(slug)
    admins, locked, boq_state = [], set(), None
    if t['status'] == 'active':
        from . import branding
        admins = ops.admin_usernames(slug)
        with tenancy.tenant_context(slug, t['schema_name']):
            locked = branding.locked_fields()
        boq_state = ops.boq_status(slug)
    with db.engine.connect() as conn:
        history = conn.execute(text('SELECT at, action, detail FROM public.console_audit WHERE target = :s '
                                    'ORDER BY at DESC LIMIT 30'), {'s': slug}).mappings().all()
    contact = trial_contact(t)
    drafts, suggested = follow_ups(t)
    from . import subscription
    pay_email = ''
    if t['status'] == 'active':
        from .models import AppSetting
        with tenancy.tenant_context(slug, t['schema_name']):
            pay_email = AppSetting.get('company_email', '') or ''
    fu = None
    if t['status'] == 'active':
        from . import activity, followups
        try:
            with tenancy.tenant_context(slug, t['schema_name']):
                t2 = dict(t, status_obj=plan_mod.load_status(on=plan_mod.today()), usage=activity.usage())
            st_key = followups.stage_of(t2)
            fu = {'stage': st_key, 'label': followups.STAGES[st_key][0] if st_key else '',
                  'next': followups.STAGES[st_key][1] if st_key else '', 'history': followups.history(slug),
                  'mark': followups.marks().get(slug, {})}
        except Exception:
            fu = None
    info = full_contact([slug], tenancy.tenant_context(slug, t['schema_name']) if t['status'] == 'active' else None)
    from . import emails
    try:
        sent_emails = emails.for_trial(slug, contact.get('lead_id'))
    except Exception:
        sent_emails = []
    return render_template('console/trial.html', t=t, admins=admins, locked=locked, history=history, fu=fu,
                           sent_emails=sent_emails, info=info,
                           extend_choices=EXTEND_CHOICES, contact=contact, drafts=drafts, suggested=suggested,
                           boq=boq_state, links=subscription.links_enabled(), pay_email=pay_email,
                           prices=subscription.prices(), plan_groups=_plan_groups())


@console_bp.route('/follow-ups')
@login_required
def followups_page():
    from . import followups
    trials, contacts = _followup_trials()
    b = followups.board(trials, contacts)
    stage = request.args.get('stage', '')
    rows = [r for r in b['rows'] if r['stage'] == stage] if stage in followups.STAGES else b['rows']
    for r in b['due'][:200]:
        r['message'] = _followup_message(r)
        phone = re.sub(r'\D', '', r['contact'].get('phone') or '')
        r['phone'] = phone
    from . import emails
    try:
        email_stats = emails.stats(load_leads(500))
    except Exception:
        email_stats = None
    return render_template('console/followups.html', board=b, rows=rows, stage=stage, stages=followups.STAGES,
                           email_stats=email_stats,
                           order=followups.ORDER, base_domain=tenancy.base_domain())


@console_bp.route('/follow-ups/queue')
@login_required
def followups_queue():
    """One due trial at a time: the message to check, Open WhatsApp (logged), Skip, Next."""
    from . import followups
    trials, contacts = _followup_trials()
    b = followups.board(trials, contacts)
    skip = set(request.args.getlist('skip'))
    due = [r for r in b['due'] if r['slug'] not in skip]
    row = due[0] if due else None
    if row:
        row['message'] = _followup_message(row)
        row['phone'] = re.sub(r'\D', '', row['contact'].get('phone') or '')
    return render_template('console/followups_queue.html', row=row, left=len(due), skip=sorted(skip),
                           stages=followups.STAGES, base_domain=tenancy.base_domain())


@console_bp.route('/follow-ups/<slug>/whatsapp', methods=['POST'])
@login_required
def followups_whatsapp(slug):
    """Log the follow-up and open it in the operator's WhatsApp (nothing is sent from here)."""
    from . import followups
    _trial_or_404(slug)
    phone = re.sub(r'\D', '', request.form.get('phone', ''))[:15]
    message = request.form.get('message', '')[:3000]
    if not phone:
        flash('No WhatsApp number for this trial.', 'error')
        return redirect(url_for('console.followups_page'))
    followups.log(slug, request.form.get('stage', '')[:20], 'whatsapp', message[:300])
    audit('followup_whatsapp', slug, request.form.get('stage', ''))
    return redirect(_wa_link(phone, message))


# ── Sales calls: every running trial on one page, to phone them ─────────────

CALL_VIEWS = [('to_call', 'To call'), ('callbacks', 'Call-backs due'), ('never', 'Never called'), ('hot', 'Hot'),
              ('ending', 'Ending soon'), ('all', 'All running')]


def _call_rows(view, q='', with_all=False):
    """(rows for the view, counts) for Sales calls: the follow-up board plus history, talking points, phone and QR.
    with_all: also every running trial's row (for the schedule)."""
    from . import followups
    trials, contacts = _followup_trials()
    cl = followups.call_list(followups.board(trials, contacts)['rows'])
    for r in cl['rows']:
        digits = re.sub(r'\D', '', r['contact'].get('phone') or '')
        r['phone'] = '91' + digits if len(digits) == 10 else digits
        r['phone_shown'] = f"+{r['phone'][:2]} {r['phone'][2:7]} {r['phone'][7:]}" if len(r['phone']) == 12 else r['phone']
    keep = {'to_call': lambda r: r['to_call'], 'callbacks': lambda r: r['callback_due'],
            'never': lambda r: not r['calls'] and r['mark'].get('mark') != 'lost',
            'hot': lambda r: r['mark'].get('mark') == 'hot', 'ending': lambda r: r['stage'] in ('ending', 'ended'),
            'all': lambda r: True}.get(view, lambda r: r['to_call'])
    needle = q.strip().lower()
    rows = [r for r in cl['rows'] if keep(r) and (not needle or needle in ' '.join(
        str(x) for x in (r['slug'], r.get('company_name'), *r['contact'].values())).lower())]
    rows.sort(key=lambda r: r.get('stage') == 'ended')       # trials that have ended after the running ones (stable)
    return (rows, cl['counts'], cl['rows']) if with_all else (rows, cl['counts'])


def _call_qr(phone):
    """A QR code (inline SVG) that dials `phone` when scanned with a phone's camera: call from the phone while the
    details are on the laptop. Made here, so the number goes nowhere else."""
    if not phone:
        return ''
    import segno
    return segno.make(f'tel:+{phone}', error='m').svg_inline(scale=4, border=2, dark='#1f4d3f')


def _call_answers(name=''):
    """The quick answers for calls (console → Messages → Sales calls), with their first name and yours filled in."""
    from . import pricing, texts
    prices = pricing.fields()
    return [(texts.TEXTS[k][1], texts.render(k, name=_first_name(name) or 'there',
                                             sender=_env('CONSOLE_SENDER_NAME', 'Harshith'), **prices)[1])
            for k in texts.CALL_KEYS]


def _calendar_link(a, row):
    """Google Calendar, with the event filled in (the operator saves it there and gets the reminder)."""
    from . import followups
    end = a['at'] + timedelta(minutes=30)
    c = row['contact'] if row else {}
    who = c.get('company') or (row or {}).get('company_name') or a['slug']
    details = '\n'.join(x for x in (
        f"{c.get('name') or ''} · +{row['phone']}" if row and row.get('phone') else c.get('name'),
        f"{followups.MODES[a['mode']]}" + (f": {a['link']}" if a.get('link') else ''), a.get('note'),
        url_for('console.calls_page', show='all', q=a['slug'], _external=True)) if x)
    return 'https://calendar.google.com/calendar/render?' + urlencode({
        'action': 'TEMPLATE', 'text': f'QuoteRoom demo: {who}',
        'dates': f"{a['at']:%Y%m%dT%H%M%SZ}/{end:%Y%m%dT%H%M%SZ}", 'details': details})


def _demo_confirm(a, row):
    """The customer's WhatsApp confirmation of a booked demo (console → Messages)."""
    from . import followups, texts
    how = (f"on a video call: {a['link']}" if a.get('link') else 'on a video call (I\'ll send the link before we start)') \
        if a['mode'] == 'video' else 'on this number'
    body = texts.render('call_demo_confirm', name=_first_name(row['contact'].get('name')) or 'there',
                        when=followups.when_text(a['at']), how=how, sender=_env('CONSOLE_SENDER_NAME', 'Harshith'))[1]
    return _wa_link(row.get('phone'), body)


def _lead_row(slug):
    """A call booked on the website (slug 'lead:<id>', no trial yet): its trial request, shaped like a trial's row."""
    if not slug.startswith('lead:') or not slug[5:].isdigit():
        return None
    try:
        lead = load_lead(int(slug[5:]))
    except Exception:
        lead = None
    if not lead:
        return None
    phone = lead.get('phone') or ''
    return {'slug': slug, 'contact': {'name': lead.get('name'), 'company': lead.get('company_name')},
            'company_name': lead.get('company_name'), 'phone': phone,
            'phone_shown': f'+{phone[:2]} {phone[2:7]} {phone[7:]}' if len(phone) == 12 else phone,
            'qr': _call_qr(phone), 'last_call': None, 'mark': {}}


def _schedule(rows):
    """Booked demos and call-backs for the next 7 days, by day, each with what's needed to call (and the links)."""
    from . import followups
    by_slug = {r['slug']: r for r in rows}
    items = []
    for a in followups.appointments(days=7):
        r = by_slug.get(a['slug']) or _lead_row(a['slug'])
        if not r:
            continue
        items.append(dict(kind='demo', a=a, r=r, at=a['at'] + followups.IST, missed=a['missed'],
                          calendar=_calendar_link(a, r), confirm=_demo_confirm(a, r) if r.get('phone') else ''))
    today = plan_mod.today()
    for r in rows:
        snooze = r['mark'].get('snooze_until')
        if r['last_call'] and (r['last_call']['note'] or '').startswith('Call back') and snooze \
                and snooze <= today + timedelta(days=7):
            items.append(dict(kind='callback', r=r, at=datetime.combine(snooze, datetime.min.time()),
                              missed=snooze < today))
    items.sort(key=lambda i: (i['at'].date(), i['kind'] == 'callback', i['at']))
    days = {}
    for i in items:
        d = max(i['at'].date(), today)                      # missed ones show under today
        days.setdefault(d, []).append(i)
    return [(d, days[d]) for d in sorted(days)]


def _call_dates():
    """The call-back date picker: from tomorrow, two days ahead to start with."""
    today = plan_mod.today()
    return {'tomorrow': today + timedelta(days=1), 'callback_default': today + timedelta(days=2), 'today_ist': today,
            'ist_offset': timedelta(hours=5, minutes=30)}


@console_bp.route('/calls')
@login_required
def calls_page():
    from . import followups, notify
    view = request.args.get('show', 'to_call')
    q = request.args.get('q', '')
    rows, counts, every = _call_rows(view, q, with_all=True)
    schedule = _schedule(every)
    all_rows = len(rows)
    rows, trials_page = _page(rows, CALLS_PER_PAGE, 'page')     # running trials first, ended ones after (paged)
    for r in rows:
        r['message'] = _followup_message(r)
        r['qr'] = _call_qr(r['phone'])
    for _, items in schedule:
        for i in items:
            i['r'].setdefault('qr', _call_qr(i['r']['phone']))
    from . import console_team, texts
    requests_due, today = _due_requests(every) if can('console.request_followup') else (None, None)
    requests_page_ = None
    if requests_due is not None:
        requests_due, requests_page_ = _page(requests_due, REQUESTS_PER_PAGE, 'rp')
        for l in requests_due:
            l['qr'] = _call_qr(l.get('phone'))
        _with_ai_calls(requests_due)
    return render_template('console/calls.html', rows=rows, counts=counts, view=view, q=q, views=CALL_VIEWS,
                           all_rows=all_rows, trials_page=trials_page, requests_pg=requests_page_,
                           schedule=schedule, modes=followups.MODES, reminders=notify.enabled(), requests_due=requests_due,
                           statuses=console_team.STATUSES, today=today, lead_wa=texts.get('lead_whatsapp')[1],
                           trial_cap=console_team.trial_days_cap(g.console_member) if is_member() else 90,
                           outcomes=followups.OUTCOMES, stages=followups.STAGES, answers=_call_answers(),
                           **_call_dates())


@console_bp.route('/calls/next')
@login_required
def calls_mode():
    """Call mode: one trial at a time (the same order as the list), with the number as a QR code to dial from a phone."""
    from . import followups
    view = request.args.get('show', 'to_call')
    skip = request.args.getlist('skip')
    rows, counts = _call_rows(view)
    left = [r for r in rows if r['slug'] not in skip]
    row = left[0] if left else None
    if row:
        row['message'] = _followup_message(row)
        row['qr'] = _call_qr(row['phone'])
    return render_template('console/calls_mode.html', row=row, left=len(left), skip=skip, view=view, modes=followups.MODES,
                           answers=_call_answers(row['contact'].get('name') if row else ''),
                           views=dict(CALL_VIEWS), outcomes=followups.OUTCOMES, stages=followups.STAGES,
                           **_call_dates())


@console_bp.route('/calls/<slug>/log', methods=['POST'])
@login_required
def calls_log(slug):
    """How a call went: logged with its outcome and note (interested → hot, call back → that date, not interested)."""
    from . import followups
    _trial_or_404(slug)
    f = request.form
    nxt = f.get('next', '')
    back = nxt if nxt.startswith('/') and not nxt.startswith('//') else url_for('console.calls_page')
    if f.get('outcome') == 'demo':
        try:
            at = datetime.strptime(f'{f.get("demo_on", "")} {f.get("demo_time", "")}', '%Y-%m-%d %H:%M')
        except ValueError:
            at = None
        try:
            followups.book(slug, at, f.get('mode', 'call'), f.get('note', ''), f.get('link', ''), f.get('stage', '')[:20])
            audit('demo_booked', slug, f'{f.get("demo_on")} {f.get("demo_time")}')
            flash(f'Demo booked for {followups.when_text(at - followups.IST)}. It\'s on the schedule: add it to your '
                  'calendar and confirm it on WhatsApp from there.', 'ok')
            return redirect(url_for('console.calls_page') + '#schedule')
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(back)
    when = None
    if f.get('outcome') == 'callback' and f.get('callback_on'):
        try:
            when = datetime.strptime(f['callback_on'], '%Y-%m-%d').date()
        except ValueError:
            when = None
    try:
        followups.log_call(slug, f.get('outcome', ''), f.get('note', ''), when, f.get('stage', '')[:20])
        audit('call_logged', slug, f.get('outcome', ''))
        flash(f'Call logged: {followups.OUTCOMES[f["outcome"]]}.', 'ok')
    except ValueError as exc:
        flash(str(exc), 'error')
    return redirect(back)


@console_bp.route('/calls/demo/<int:aid>', methods=['POST'])
@login_required
def calls_demo(aid):
    """A booked demo: done (with how it went), moved to another time, or cancelled."""
    from . import followups
    f = request.form
    action = f.get('action')
    try:
        if action == 'move':
            try:
                at = datetime.strptime(f'{f.get("demo_on", "")} {f.get("demo_time", "")}', '%Y-%m-%d %H:%M')
            except ValueError:
                raise ValueError('Choose the new day and time.')
            a = followups.move_appointment(aid, at)
            flash(f'Moved to {followups.when_text(at - followups.IST)}. Update it in your calendar too.', 'ok')
        elif action in ('done', 'cancel'):
            a = followups.finish_appointment(aid, action == 'done', f.get('note', ''))
            flash('Demo done and logged.' if action == 'done' else 'Demo cancelled.', 'ok')
        else:
            abort(400)
        audit(f'demo_{action}', a['slug'], str(aid))
    except ValueError as exc:
        flash(str(exc), 'error')
    return redirect(url_for('console.calls_page') + '#schedule')


# ── Messages: every draft and email text, editable ───────────────────────────

@console_bp.route('/messages')
@login_required
def messages_page():
    from . import texts
    return render_template('console/messages.html', groups=texts.listing())


@console_bp.route('/messages/<key>', methods=['POST'])
@login_required
def messages_save(key):
    from . import texts
    if key not in texts.TEXTS:
        abort(404)
    has_subject = texts.TEXTS[key][3] is not None
    subject = ' '.join((request.form.get('subject') or '').split())[:200] if has_subject else None
    body = (request.form.get('body') or '').replace('\r', '')[:5000]
    bad = texts.unknown_fields(key, subject, body)
    if not body.strip():
        flash('The message can\'t be empty (use Reset to go back to the original).', 'error')
    elif bad:
        flash(f'Not saved: {", ".join("{" + b + "}" for b in bad)} isn\'t a placeholder this message can use. '
              f'It can use: {", ".join("{" + f + "}" for f in texts.TEXTS[key][5])}.', 'error')
    else:
        texts.save(key, subject, body)
        audit('message_edit', None, f'{key}: {texts.TEXTS[key][1]}'[:300])
        flash(f'Saved "{texts.TEXTS[key][1]}". It\'s used from now on.', 'ok')
    return redirect(url_for('console.messages_page') + f'#m-{key}')


@console_bp.route('/messages/<key>/preview', methods=['GET', 'POST'])
@login_required
def messages_preview(key):
    """An email as it's sent (the designed look), with example values: the saved wording, or what's typed (POST)."""
    from . import texts
    if key not in texts.TEXTS or texts.TEXTS[key][3] is None:
        abort(404)
    if request.method == 'POST':
        _s, page = texts.preview(key, request.form.get('subject'), (request.form.get('body') or '').replace('\r', ''))
    else:
        _s, page = texts.preview(key)
    return page


@console_bp.route('/messages/<key>/reset', methods=['POST'])
@login_required
def messages_reset(key):
    from . import texts
    if key not in texts.TEXTS:
        abort(404)
    texts.reset(key)
    audit('message_reset', None, key)
    flash(f'"{texts.TEXTS[key][1]}" is back to the original wording.', 'ok')
    return redirect(url_for('console.messages_page') + f'#m-{key}')


# ── Email from the console ───────────────────────────────────────────────────

def _email_signoff():
    from . import texts
    return texts.render('email_signoff', sender=_env('CONSOLE_SENDER_NAME', 'Harshith'), product=_product())[1]


def _email_drafts_trial(t):
    """([(key, label, subject, body)], suggested) for a trial: the WhatsApp follow-ups, as emails."""
    from . import activity
    with tenancy.tenant_context(t['slug'], t['schema_name']):
        t2 = dict(t, status_obj=plan_mod.load_status(on=plan_mod.today()), usage=activity.usage())
    drafts, pick = follow_ups(t2)
    st = t2['status_obj']
    ends = st.ends_on.strftime('%d %b') if st and st.has_limit else ''
    out = []
    from . import texts
    for key, label, body in drafts:
        subject = texts.render(f'fu_{key}', product=_product(), ends_on=ends)[0] or ''
        out.append((key, label, subject, (body.rstrip() + '\n\n' if key == 'custom' else body) + _email_signoff()))
    from . import followups
    return out, pick, followups.stage_of(t2) or ''


def _trial_email(t, contact):
    """Where to email a trial: the address in its Settings → Company, else the one on its request."""
    to = ''
    if t['status'] == 'active':
        from .models import AppSetting
        with tenancy.tenant_context(t['slug'], t['schema_name']):
            to = AppSetting.get('company_email', '') or ''
    return to or contact['email']


def _email_drafts_lead(lead):
    from . import emails, signup, texts
    out = []
    if lead.get('business_type') in signup.ELIGIBLE and signup._env('SIGNUP_SECRET'):
        link = signup.setup_url(lead['id'], base=emails.base_url() or None)
        subject, body = texts.render('lead_setup', product=_product(), link=link, days=signup.TOKEN_HOURS // 24)
        out.append(('setup', 'Set-up link again', subject, body + _email_signoff()))
    subject, body = texts.render('lead_hello', product=_product())
    out.append(('hello', 'Thanks for your interest', subject, body + _email_signoff()))
    out.append(('custom', 'Custom message', '', 'Hi {name},\n\n' + _email_signoff()))
    return out, out[0][0]


@console_bp.route('/email', methods=['GET', 'POST'])
@login_required
def email_compose():
    """Write an email to a trial (?slug=), a trial request (?lead=), a customer (?customer=) or anyone; sent from hello@ with a copy there,
    and you can see if it's opened (app/emails.py)."""
    from . import emails, mailer
    slug = (request.values.get('slug') or '').strip()
    lead_id = request.values.get('lead', type=int)
    t = _trial_or_404(slug) if slug else None
    lead = load_lead(lead_id) if lead_id else None
    if lead_id and not lead:
        abort(404)
    customer = None
    if request.values.get('customer') and not (t or lead):
        if not can('console.customer_detail'):
            abort(403)
        customer = _customer_or_404(request.values['customer'].strip())
    to, name, drafts, suggested, sent, back, stage = '', '', [], 'custom', [], url_for('console.dashboard'), ''

    if t:
        contact = trial_contact(t)
        name = contact['name']
        to = _trial_email(t, contact)
        lead_id = lead_id or contact['lead_id']
        drafts, suggested, stage = _email_drafts_trial(t) if t['status'] == 'active' else ([], 'custom', '')
        sent = emails.for_trial(slug, contact['lead_id'])
        back = url_for('console.trial_detail', slug=slug)
    elif lead:
        to, name = lead.get('email') or '', _first_name(lead.get('name'))
        drafts, suggested = _email_drafts_lead(lead)
        sent = emails.for_lead(lead_id)
    if customer:
        to, name = (request.args.get('to') or '').strip()[:200], _first_name(contact_name(customer['slug']))
        sent = emails.for_trial(customer['slug'])
        back = url_for('console.customer_detail', slug=customer['slug'])
    elif not (t or lead):
        to = (request.args.get('to') or '').strip()[:200]           # e.g. a paying customer's email
        name = (request.args.get('name') or '').strip()[:60]
    if not drafts:
        drafts = [('custom', 'Custom message', '', 'Hi {name},\n\n' + _email_signoff())]
    if request.method == 'POST':
        to = (request.form.get('to') or '').strip()[:200]
        subject = ' '.join((request.form.get('subject') or '').split())[:200]
        body = (request.form.get('body') or '').replace('\r', '').strip()[:10000]
        problem = None
        if not mailer.enabled():
            problem = 'Email isn\'t set up on the console (PLATFORM_SMTP_* in Vercel).'
        elif not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', to):
            problem = 'Enter a valid email address.'
        elif not subject or not body:
            problem = 'Write a subject and a message.'
        if problem:
            flash(problem, 'error')
        elif emails.send(to, subject, body, kind='console', slug=slug or (customer or {}).get('slug'), lead_id=lead_id,
                         buttons={t['url']: 'Open your app'} if t and t.get('url')
                         else {_customers().app_url(customer['slug']): 'Open your app'} if customer else None):
            if t:
                from . import followups
                followups.log(slug, stage, 'email', subject)
            audit('email_sent', slug or (f'lead {lead_id}' if lead_id else (customer or {}).get('slug')), f'{mailer.mask(to)}: {subject}'[:300])
            flash(f'Email sent to {to}. You\'ll see here when it\'s opened.', 'ok')
            return redirect(request.full_path if (t or lead or customer) else url_for('console.email_compose'))
        else:
            flash('The email could not be sent. Check the mail settings and try again.', 'error')
        return render_template('console/email.html', t=t, lead=lead, customer=customer, to=to, name=name, drafts=drafts,
                               suggested=suggested, sent=sent, back=back, form={'subject': subject, 'body': body})
    return render_template('console/email.html', t=t, lead=lead, customer=customer, to=to, name=name, drafts=drafts,
                           suggested=suggested, sent=sent, back=back, form=None)


# "Email this message" under a "Message for the customer" (a new password, a customer's login, thank you for subscribing)
MESSAGE_SUBJECTS = {'password': 'Your new {} password', 'login': 'Your {} app is ready', 'thanks': 'Thank you for subscribing to {}'}


def _mail_message(endpoint, slug, kind, to):
    from . import mailer
    return dict(url=url_for(endpoint, slug=slug), kind=kind, to=to or '') if mailer.enabled() and can(endpoint) else None


def _send_message(slug, url):
    """Send it and answer in JSON: the page stays open, as the password on it is shown only once. The words with a
    password in them are not copied to hello@, and only the subject is kept."""
    from . import emails, mailer
    f = request.form
    kind, to = f.get('kind', ''), f.get('to', '').strip()[:120]
    body = f.get('body', '').replace('\r', '').strip()[:5000]
    if kind not in MESSAGE_SUBJECTS or not body:
        return jsonify(ok=False, message='There is no message to send.'), 400
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', to):
        return jsonify(ok=False, message='Enter a valid email address.'), 400
    if not emails.send(to, MESSAGE_SUBJECTS[kind].format(_product()), body, kind='message', slug=slug, bcc=kind == 'thanks',
                       buttons={url: 'Open your app'}):
        return jsonify(ok=False, message='The email could not be sent. Try again, or send it on WhatsApp.'), 502
    audit('email_sent', slug, f'{mailer.mask(to)}: {MESSAGE_SUBJECTS[kind].format(_product())}')
    return jsonify(ok=True, message=f'Emailed to {to}.')


@console_bp.route('/trials/<slug>/email-message', methods=['POST'])
@login_required
def trial_email_message(slug):
    return _send_message(slug, _trial_or_404(slug)['url'])


@console_bp.route('/customers/<slug>/email-message', methods=['POST'])
@login_required
def customer_email_message(slug):
    _customer_or_404(slug)
    return _send_message(slug, _customers().app_url(slug))


@console_bp.route('/follow-ups/<slug>/mark', methods=['POST'])
@login_required
def followups_mark(slug):
    """Snooze, hot / not interested, a note, or "messaged another way"."""
    from . import followups
    _trial_or_404(slug)
    f = request.form
    if f.get('snooze'):
        followups.snooze(slug, max(1, min(int(f.get('snooze') or 1), 60)))
    if 'mark' in f:
        followups.set_mark(slug, mark=f.get('mark') if f.get('mark') in ('hot', 'lost', '') else '')
    if f.get('note', '').strip():
        followups.add_note(slug, f['note'], f.get('stage', '')[:20])
    if f.get('contacted'):
        followups.log(slug, f.get('stage', '')[:20], f.get('contacted')[:10], f.get('what', '')[:500])
    audit('followup_mark', slug, ', '.join(f'{k}={f.get(k)}' for k in ('snooze', 'mark', 'contacted') if f.get(k) is not None))
    nxt = f.get('next', '')
    return redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') else url_for('console.followups_page'))


@console_bp.route('/trials/<slug>/extend', methods=['POST'])
@login_required
def extend_trial(slug):
    length = request.form.get('length', '')
    if length not in EXTEND_CHOICES:
        abort(400)
    try:
        st = ops.extend_trial(slug, length)
    except ops.OpsError as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_extend', slug, f'+{length} → ends {st.ends_on.isoformat()}')
        flash(f'"{slug}" now ends {st.ends_on.strftime("%d %b %Y")} ({st.days_left} days left).', 'ok')
    return redirect(request.form.get('back') == 'detail' and url_for('console.trial_detail', slug=slug)
                    or url_for('console.dashboard'))


@console_bp.route('/trials/<slug>/reset-password', methods=['POST'])
@login_required
def reset_password(slug):
    t = _trial_or_404(slug)
    try:
        username, password = ops.reset_admin_password(slug, request.form.get('username') or None)
    except ops.OpsError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('console.trial_detail', slug=slug))
    audit('trial_reset_password', slug, username)
    st = t['status_obj']
    message = (f"Hi! Your new {_product()} password is ready.\n\nOpen: {t['url']}\nUsername: {username}\n"
               f"Password: {password}")
    contact = trial_contact(t)
    return render_template('console/result.html', title=f'New password for "{slug}"',
                           trial=dict(t, username=username, password=password, ends_on=st.ends_on if st else None),
                           message=message, wa_url=_wa_link(contact['phone'], message), phone=contact['phone'],
                           mail_message=_mail_message('console.trial_email_message', slug, 'password', _trial_email(t, contact)))


@console_bp.route('/trials/<slug>/unlock', methods=['POST'])
@login_required
def unlock_company(slug):
    from .branding import LOCKABLE
    fields = [f for f in request.form.getlist('fields') if f in LOCKABLE]
    if not fields:
        flash('Choose what to unlock.', 'error')
    else:
        try:
            ops.unlock_company(slug, fields)
        except ops.OpsError as exc:
            flash(str(exc), 'error')
        else:
            audit('trial_unlock', slug, ', '.join(fields))
            flash(f'Unlocked {", ".join(fields)} for one change.', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug))


@console_bp.route('/trials/<slug>/boq', methods=['POST'])
@login_required
def trial_boq(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        ops.set_boq(slug, on)
    except ops.OpsError as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_boq', slug, 'on' if on else 'off')
        flash(f'"{slug}" now prices {"by item (BOQ lines)" if on else "by material"}.', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/costs', methods=['POST'])
@login_required
def trial_costs(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        ops.set_item_costs(slug, on)
    except ops.OpsError as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_costs', slug, 'on' if on else 'off')
        flash(f'"Your cost" on each item is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/photos', methods=['POST'])
@login_required
def trial_photos(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        ops.set_photos(slug, on)
    except ops.OpsError as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_photos', slug, 'on' if on else 'off')
        flash(f'Photos on items are now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/gst', methods=['POST'])
@login_required
def trial_gst(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        ops.set_quote_gst(slug, on, request.form.get('rate', '18'))
    except ops.OpsError as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_gst', slug, f"on {request.form.get('rate')}%" if on else 'off')
        flash(f'GST on quotations is now {"on at " + request.form.get("rate", "18") + "%" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/rate-column', methods=['POST'])
@login_required
def trial_rate_column(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    ops.set_show_rate(slug, on)
    audit('trial_rate_column', slug, 'shown' if on else 'hidden')
    flash(f'The Rate column is now {"shown" if on else "hidden"} on "{slug}"\'s quotations.', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/photo-pages', methods=['POST'])
@login_required
def trial_photo_pages(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    ops.set_photo_pages(slug, on)
    audit('trial_photo_pages', slug, 'on' if on else 'off')
    flash(f'"Cover & gallery" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/approvals', methods=['POST'])
@login_required
def trial_approvals(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    ops.set_quote_approvals(slug, on)
    audit('trial_approvals', slug, 'on' if on else 'off')
    flash(f'"Quotation approvals" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/pdf-choices', methods=['POST'])
@login_required
def trial_pdf_choices(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    ops.set_pdf_choices(slug, on)
    audit('trial_pdf_choices', slug, 'on' if on else 'off')
    flash(f'"Choose what the PDF shows" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/presentation', methods=['POST'])
@login_required
def trial_presentation(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    ops.set_presentation(slug, on)
    audit('trial_presentation', slug, 'on' if on else 'off')
    flash(f'Presentation pages are now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/price-list', methods=['POST'])
@login_required
def trial_price_list(slug):
    _trial_or_404(slug)
    from . import price_list
    try:
        parsed = price_list.parse(request.files['file'].read() if 'file' in request.files else b'')
        result = ops.load_price_list(slug, parsed, request.form.get('remove_starter') == '1',
                                     request.form.get('replace_settings') == '1')
    except (price_list.PriceListError, ops.OpsError) as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_price_list', slug, f"{result['added']} added, {result['updated']} updated")
        flash(f'Price list loaded for "{slug}": ' + price_list.summary_text(result), 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/price-list.json')
@login_required
def trial_price_list_export(slug):
    """Download their current price list (Load price list's format), to keep or change and load back."""
    _trial_or_404(slug)
    import json as _json
    try:
        data = ops.export_price_list(slug)
    except Exception as exc:
        flash(f'Could not read their price list: {exc}', 'error')
        return redirect(url_for('console.trial_detail', slug=slug) + '#features')
    audit('trial_price_list_export', slug, f"{len(data.get('materials') or [])} materials, "
          f"{len(data.get('lines') or [])} lines, {len(data.get('fittings') or [])} fittings")
    body = _json.dumps(data, ensure_ascii=False, indent=1)
    stamp = datetime.utcnow().strftime('%Y-%m-%d')
    return Response(body, mimetype='application/json', headers={
        'Content-Disposition': f'attachment; filename="{slug}-price-list-{stamp}.json"',
        'Cache-Control': 'no-store'})


@console_bp.route('/trials/<slug>/delete', methods=['POST'])
@login_required
def delete_trial(slug):
    if request.form.get('confirm', '').strip().lower() != slug:
        flash(f'Type "{slug}" exactly to confirm the deletion.', 'error')
        return redirect(url_for('console.trial_detail', slug=slug))
    try:
        ops.delete_trial(slug)
    except ops.OpsError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('console.dashboard'))
    audit('trial_delete', slug)
    flash(f'Deleted trial "{slug}" and all its data.', 'ok')
    return redirect(url_for('console.dashboard'))


@console_bp.route('/leads/<int:lead_id>/dismiss', methods=['POST'])
@login_required
def dismiss_lead(lead_id):
    _link_lead(lead_id, 'dismissed')
    _stop_ai_call(lead_id)
    _lead_demo(lead_id, 'not_interested', {})              # its demo, if any, comes off the Schedule
    audit('lead_dismiss', f'lead #{lead_id}')
    flash('Removed from the list. It\'s under Requests → Not interested if you need it again.', 'ok')
    nxt = request.form.get('next') or ''
    return redirect(nxt if nxt.startswith(('/requests', '/calls')) and not nxt.startswith('//') else _home())


@console_bp.route('/leads/<int:lead_id>/restore', methods=['POST'])
@login_required
def restore_lead(lead_id):
    with db.engine.begin() as conn:
        conn.execute(text('DELETE FROM public.console_lead_links WHERE lead_id = :i'), {'i': lead_id})
    audit('lead_restore', f'lead #{lead_id}')
    return redirect(request.form.get('next') if (request.form.get('next') or '').startswith('/requests') else _home())


# ── Website requests and their follow-ups (owner and team members: app/console_team.py) ─────────────────

REQUEST_VIEWS = {'due': 'Follow up today', 'new': 'New', 'open': 'In progress', 'trial': 'Trial set up',
                 'closed': 'Not interested', 'all': 'All'}


def _with_followups(leads):
    """Adds each request's notes, status, next call, list (view: new / open / trial / closed) and whether it's due
    today. Returns today's date (India)."""
    from . import console_team
    notes = console_team.followups([l['id'] for l in leads])
    today = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
    from . import followups as schedule
    demos = {}
    try:
        for a in schedule.appointments(days=60):           # (soonest first; a missed one gives way to one to come)
            if demos.get(a['slug'], {'missed': True})['missed']:
                demos[a['slug']] = a
    except Exception:
        db.session.rollback()
    for l in leads:
        l['notes'] = notes.get(l['id'], [])
        a = demos.get(f"lead:{l['id']}")
        l['demo'] = dict(a, when=schedule.when_text(a['at']), ist=a['at'] + schedule.IST) if a else None
        last = l['notes'][0] if l['notes'] else None
        l['status'] = last['status'] if last else 'new'
        l['next_on'] = last['next_on'] if last else None
        if l['link_status'] == 'trial':
            l['view'] = 'trial'
        elif l['link_status'] == 'dismissed' or l['status'] == 'not_interested':
            l['view'] = 'closed'
        elif not last:
            l['view'] = 'new'
        else:
            l['view'] = 'open'
        l['due'] = l['view'] in ('new', 'open') and (l['view'] == 'new' or (l['next_on'] is not None and l['next_on'] <= today))
    return today


def _phone10(value):
    d = re.sub(r'\D', '', value or '')
    return d[-10:] if len(d) >= 10 else ''


def _due_requests(trial_rows=()):
    """Sales calls, at the top: website requests with no trial yet that are new or due a call today, the newest
    first. A request from someone who already has a trial (the same phone or email as a trial's, e.g. one set up
    before requests were linked to trials) is left out. None when the website's requests aren't connected."""
    try:
        leads = load_leads(500)
    except Exception:
        return None, None
    if leads is None:
        return None, None
    today = _with_followups(leads)
    phones = {_phone10(r.get('phone') or (r.get('contact') or {}).get('phone')) for r in trial_rows} - {''}
    emails = {((r.get('contact') or {}).get('email') or '').strip().lower() for r in trial_rows} - {''}
    due = [l for l in leads if l['due'] and _phone10(l.get('phone')) not in phones
           and (l.get('email') or '').strip().lower() not in emails]
    due.sort(key=lambda l: l['created_at'] or datetime.min, reverse=True)
    return due, today


CALLS_PER_PAGE, REQUESTS_PER_PAGE = 15, 10


def _page(items, per, arg):
    """(this page's items, {'n', 'pages', 'arg'}) from request.args[arg] (1 when missing or out of range)."""
    pages = max(1, -(-len(items) // per))
    n = min(max(request.args.get(arg, 1, type=int) or 1, 1), pages)
    return items[(n - 1) * per:n * per], {'n': n, 'pages': pages, 'arg': arg, 'total': len(items)}


@console_bp.route('/requests')
@login_required
def requests_page():
    """Everyone who filled in the website's form: call or WhatsApp them, note how it went and when to call next, and
    set up their trial after the demo. What a team member sees (and all they see)."""
    from . import console_team, texts
    leads = load_leads(500)
    if leads is None:
        return render_template('console/requests.html', leads=None, view='new', views=REQUEST_VIEWS, counts={})
    today = _with_followups(leads)
    counts = {v: sum(1 for l in leads if (l['due'] if v == 'due' else v == 'all' or l['view'] == v)) for v in REQUEST_VIEWS}
    view = request.args.get('view') if request.args.get('view') in REQUEST_VIEWS else 'due'
    shown = [l for l in leads if (l['due'] if view == 'due' else view == 'all' or l['view'] == view)]
    if view in ('due', 'open'):                  # the longest-waiting first
        shown.sort(key=lambda l: (l['next_on'] or date.min, l['created_at'] or datetime.min))
    _with_ai_calls(shown)
    return render_template('console/requests.html', leads=shown, view=view, views=REQUEST_VIEWS, counts=counts,
                           statuses=console_team.STATUSES, today=today, lead_wa=texts.get('lead_whatsapp')[1],
                           trial_cap=console_team.trial_days_cap(g.console_member) if is_member() else 90)


def _lead_demo(lead_id, status, f):
    """A request noted: its demo on the Schedule follows. Demo booked with a day and time: booked, or moved to it; demo
    done: done; not interested: cancelled. Returns the demo's time (UTC) when it was booked, moved or is still on."""
    from . import followups
    slug = f'lead:{lead_id}'
    now_on = followups.booked_for(slug)
    if status in ('demo_done', 'not_interested'):
        if now_on:
            followups.finish_appointment(now_on['id'], status == 'demo_done', f.get('note', ''))
        return None
    if status != 'demo_booked' or 'demo_on' not in f:
        return None
    if not (f.get('demo_on') or f.get('demo_time')) and now_on:
        return now_on['at']                                # just a note about it
    try:
        at = datetime.strptime(f'{f.get("demo_on", "")} {f.get("demo_time", "")}'[:16], '%Y-%m-%d %H:%M')
    except ValueError:
        raise ValueError('Choose the day and time of the demo.')
    if not now_on:
        followups.book(slug, at, f.get('mode', 'video'), f.get('note', ''), f.get('link', ''))
    else:
        if at - followups.IST != now_on['at']:
            followups.move_appointment(now_on['id'], at)
        followups.set_how(now_on['id'], f.get('mode', 'video'), f.get('link', ''))
    return at - followups.IST


@console_bp.route('/requests/<int:lead_id>/follow-up', methods=['POST'])
@login_required
def request_followup(lead_id):
    from . import console_team
    status = request.form.get('status', '')
    next_on = request.form.get('next_on') or None
    note, demo = request.form.get('note'), None
    try:
        if status not in console_team.STATUSES:
            raise ValueError('Choose a status.')
        demo = _lead_demo(lead_id, status, request.form)
        if demo:
            from . import followups
            next_on = (demo + followups.IST).date()
            note = '. '.join(filter(None, (followups.when_text(demo), (note or '').strip())))
        console_team.add_followup(lead_id, _actor() or 'owner', status, note, next_on)
    except ValueError as exc:
        flash(f'Not saved: {exc}', 'error')
        return redirect(url_for('console.requests_page', view=request.form.get('view') or 'due'))
    if status == 'not_interested':
        _link_lead(lead_id, 'dismissed')
    _stop_ai_call(lead_id)
    audit('lead_followup', f'lead #{lead_id}', console_team.STATUSES[status] + (f', next {next_on}' if next_on else ''))
    flash(f'Demo booked for {followups.when_text(demo)}. It\'s on the Schedule.' if demo else 'Saved.', 'ok')
    nxt = request.form.get('next') or ''
    if nxt.startswith('/calls') and can('console.calls_page'):          # from the top of Sales calls: back there
        return redirect(nxt)
    return redirect(url_for('console.requests_page', view=request.form.get('view') or 'due') + f'#lead-{lead_id}')


# ── Team: people who sign in with their own details (owner only) ─────────────

@console_bp.route('/team', methods=['GET', 'POST'])
@login_required
@owner_only
def team_page():
    from . import console_team
    shown = None
    if request.method == 'POST':
        username, name, errors = console_team.validate(request.form.get('username'), request.form.get('name'))
        perms = request.form.getlist('perm')
        if not errors and not perms:
            errors = ['Tick at least one thing they can see.']
        if not errors:
            try:
                mid, password = console_team.add(username, name, perms, request.form.get('max_trial_days', type=int) or 14)
            except ValueError as exc:
                errors = [str(exc)]
        if errors:
            for e in errors:
                flash(e, 'error')
            return redirect(url_for('console.team_page'))
        audit('team_add', username, f'{name}: {console_team.describe(perms)}')
        shown = _sign_in_card(username, name, password)
    return _team_page(shown)


def _team_page(shown=None):
    from . import console_team
    rows = console_team.members()
    for m in rows:
        m['perm_keys'] = console_team.perm_set(m)
    return render_template('console/team.html', members=rows, shown=shown, groups=console_team.perm_groups(),
                           defaults=set(console_team.DEFAULT_PERMS), labels={p[0]: p[2] for p in console_team.PERMS},
                           max_days=console_team.MAX_TRIAL_DAYS)


def _sign_in_card(username, name, password):
    return {'username': username, 'name': name, 'password': password,
            'url': request.host_url.rstrip('/') + url_for('console.login')}


@console_bp.route('/team/<int:member_id>/<action>', methods=['POST'])
@login_required
@owner_only
def team_action(member_id, action):
    from . import console_team
    m = console_team.get(member_id)
    if not m or action not in ('off', 'on', 'new', 'remove', 'perms'):
        abort(404)
    if action == 'perms':
        perms = request.form.getlist('perm')
        days = console_team.set_perms(member_id, perms, request.form.get('max_trial_days', type=int) or 14)
        audit('team_perms', m['username'], console_team.describe(perms) + f'; trials up to {days} days')
        flash(f'Saved what {m["name"]} can see and do (applies now).', 'ok')
        return redirect(url_for('console.team_page') + f'#member-{member_id}')
    if action in ('off', 'on'):
        console_team.set_active(member_id, action == 'on')
        audit('team_' + action, m['username'])
        flash(f'{m["name"]} can {"sign in again" if action == "on" else "no longer sign in (signed out now)"}.', 'ok')
    elif action == 'remove':
        console_team.remove(member_id)
        audit('team_remove', m['username'])
        flash(f'{m["name"]} removed (signed out now). Their notes on requests stay.', 'ok')
    else:
        password = console_team.new_password(member_id)
        audit('team_new_password', m['username'])
        return _team_page(_sign_in_card(m['username'], m['name'], password))
    return redirect(url_for('console.team_page'))


@console_bp.route('/no-access')
@login_required
def no_access():
    """A team member the owner hasn't given any page yet."""
    if not is_member():
        return redirect(_home())
    return render_template('console/no_access.html')


@console_bp.route('/tutorials')
@login_required
def tutorials():
    problem, rows = load_tutorials()
    engine, t = _tutorials_table()
    return render_template('console/tutorials.html', problem=problem, rows=rows, site_url=_site_url(),
                           live=sum(1 for r in rows if r['youtube_id'] and not r['hidden']),
                           wide_ready=engine is not None and 'wide' in t.c)


def _tutorial_or_404(engine, t, tid):
    with engine.connect() as conn:
        row = conn.execute(t.select().where(t.c.id == tid)).mappings().first()
    if not row:
        abort(404)
    return row


@console_bp.route('/tutorials/add', methods=['POST'])
@login_required
def tutorial_add():
    engine, t = _tutorials_table()
    if engine is None:
        abort(404)
    values, error = _tutorial_values(request.form, t)
    if error:
        flash(error, 'error')
        return redirect(url_for('console.tutorials'))
    from sqlalchemy import func, select
    with engine.begin() as conn:
        values['position'] = (conn.execute(select(func.max(t.c.position))).scalar() or 0) + 1   # at the end
        conn.execute(t.insert().values(**values))
    audit('tutorial_add', values['title'][:80], values['youtube_id'] or 'no link yet')
    flash(f'Added "{values["title"]}".' + ('' if values['youtube_id'] and not values['hidden'] else
                                          ' It shows on the site once it has a YouTube link and "Show" is ticked.'), 'ok')
    return redirect(url_for('console.tutorials'))


@console_bp.route('/tutorials/starters', methods=['POST'])
@login_required
def tutorial_starters():
    """Fill an empty list with the first six videos (no links yet: paste them in after uploading)."""
    engine, t = _tutorials_table()
    if engine is None:
        abort(404)
    from sqlalchemy import func, select
    with engine.begin() as conn:
        if not conn.execute(select(func.count()).select_from(t)).scalar():
            now = datetime.utcnow()
            conn.execute(t.insert(), [dict(position=i, title=a, about=b, length=n, youtube_id=None, hidden=False, updated_at=now)
                                      for i, (a, b, n) in enumerate(STARTER_TUTORIALS)])
            audit('tutorial_starters', None, f'{len(STARTER_TUTORIALS)} videos')
            flash('Added the first six videos. Paste each YouTube link and press Save.', 'ok')
    return redirect(url_for('console.tutorials'))


@console_bp.route('/tutorials/<int:tid>', methods=['POST'])
@login_required
def tutorial_save(tid):
    engine, t = _tutorials_table()
    if engine is None:
        abort(404)
    _tutorial_or_404(engine, t, tid)
    values, error = _tutorial_values(request.form, t)
    if error:
        flash(error, 'error')
        return redirect(url_for('console.tutorials') + f'#t{tid}')
    with engine.begin() as conn:
        conn.execute(t.update().where(t.c.id == tid).values(**values))
    audit('tutorial_save', values['title'][:80], ('hidden' if values['hidden'] else 'shown') + f', {values["youtube_id"] or "no link"}')
    flash(f'Saved "{values["title"]}". The site shows changes within a minute.', 'ok')
    return redirect(url_for('console.tutorials') + f'#t{tid}')


@console_bp.route('/tutorials/<int:tid>/move', methods=['POST'])
@login_required
def tutorial_move(tid):
    engine, t = _tutorials_table()
    if engine is None:
        abort(404)
    from sqlalchemy import select
    with engine.begin() as conn:
        ids = [r.id for r in conn.execute(select(t.c.id).order_by(t.c.position, t.c.id))]
        if tid not in ids:
            abort(404)
        i = ids.index(tid)
        j = i - 1 if request.form.get('dir') == 'up' else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            for pos, rid in enumerate(ids):            # renumber, so the order is always clean
                conn.execute(t.update().where(t.c.id == rid).values(position=pos))
    return redirect(url_for('console.tutorials') + f'#t{tid}')


@console_bp.route('/tutorials/<int:tid>/delete', methods=['POST'])
@login_required
def tutorial_delete(tid):
    engine, t = _tutorials_table()
    if engine is None:
        abort(404)
    row = _tutorial_or_404(engine, t, tid)
    with engine.begin() as conn:
        conn.execute(t.delete().where(t.c.id == tid))
    audit('tutorial_delete', row['title'][:80])
    flash(f'Removed "{row["title"]}" from the site. (The video stays on YouTube.)', 'ok')
    return redirect(url_for('console.tutorials'))


USAGE_KEYS = ['users', 'quotations', 'quotes_7d', 'quotes_30d', 'drafts', 'won', 'templates', 'links', 'responses',
              'invoices', 'payments', 'saved_lines', 'fittings', 'photos', 'material_lists']
USAGE_DDL = ('CREATE TABLE IF NOT EXISTS public.console_usage (slug VARCHAR(40) PRIMARY KEY, kind VARCHAR(10) NOT NULL, '
             'name TEXT, badge TEXT, data TEXT, error TEXT, taken_at TIMESTAMP NOT NULL)')


# One row per firm and day, kept (the snapshot above is replaced each time): how a firm's use changes over time
USAGE_DAYS_DDL = ('CREATE TABLE IF NOT EXISTS public.console_usage_days (day DATE NOT NULL, slug VARCHAR(40) NOT NULL, '
                  'kind VARCHAR(10) NOT NULL, data TEXT NOT NULL, PRIMARY KEY (day, slug))')
USAGE_DAY_KEYS = USAGE_KEYS + ['last_seen_at']


def collect_usage():
    """Read every running trial's and paying customer's app once (app/activity.py details()): [{kind, slug, name,
    badge: [label, css], u: {…} or None, error}]. Wakes each database, so it runs from the daily job (cron_tick) and
    the Usage page's Refresh now, never on just opening the page."""
    from . import activity
    rows = []
    for t in _with_badges([t for t in ops.list_trials() if t['status'] == 'active']):
        row = {'kind': 'trial', 'slug': t['slug'], 'name': '', 'badge': list(t['badge']), 'u': None, 'error': t.get('error')}
        if not row['error']:
            try:
                with tenancy.tenant_context(t['slug'], t['schema_name']):
                    row['u'] = activity.details()
            except Exception as exc:
                row['error'] = str(exc)[:200]
        rows.append(row)
    c = _customers()
    try:
        customers = [r for r in c.all_customers() if r['status'] == 'active']
    except Exception:
        customers = []
    for r in customers:
        row = {'kind': 'customer', 'slug': r['slug'], 'name': r.get('name') or '', 'badge': list(c.plan_badge(r)),
               'u': None, 'error': None}
        try:
            with c.open_customer(r['slug']):
                row['u'] = activity.details()
        except Exception as exc:
            row['error'] = str(exc)[:200]
        rows.append(row)
    return rows


def save_usage(rows):
    """Replace the stored snapshot with these rows (firms no longer running drop out)."""
    import json
    now = datetime.utcnow().replace(microsecond=0)
    enc = lambda u: json.dumps({k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in u.items()
                                if isinstance(v, (int, float, str, bool, type(None), datetime))}) if u else None
    with db.engine.begin() as conn:
        conn.execute(text(USAGE_DDL))
        conn.execute(text('DELETE FROM public.console_usage'))
        for r in rows:
            conn.execute(text('INSERT INTO public.console_usage (slug, kind, name, badge, data, error, taken_at) '
                              'VALUES (:slug, :kind, :name, :badge, :data, :error, :at)'),
                         {'slug': r['slug'], 'kind': r['kind'], 'name': r.get('name') or '',
                          'badge': json.dumps(r.get('badge') or ['', '']), 'data': enc(r.get('u')),
                          'error': r.get('error'), 'at': now})
        conn.execute(text(USAGE_DAYS_DDL))
        day = (now + timedelta(hours=5, minutes=30)).date()
        for r in rows:
            if r.get('u'):
                conn.execute(text('DELETE FROM public.console_usage_days WHERE day = :d AND slug = :s'), {'d': day, 's': r['slug']})
                conn.execute(text('INSERT INTO public.console_usage_days (day, slug, kind, data) VALUES (:d, :s, :k, :data)'),
                             {'d': day, 's': r['slug'], 'k': r['kind'],
                              'data': enc({k: r['u'].get(k) for k in USAGE_DAY_KEYS})})
    return now


def load_usage():
    """(rows, taken_at) from the stored snapshot; ([], None) before the first one. Only the console's own database."""
    import json
    with db.engine.begin() as conn:
        conn.execute(text(USAGE_DDL))
        found = conn.execute(text('SELECT slug, kind, name, badge, data, error, taken_at FROM public.console_usage '
                                  'ORDER BY kind DESC, slug')).mappings().all()
    rows, taken = [], None
    for f in found:
        u = json.loads(f['data']) if f['data'] else None
        for k in ('last_seen_at', 'last_login_at', 'last_active_at', 'last_quotation_at'):
            if u and u.get(k):
                try:
                    u[k] = datetime.fromisoformat(u[k])
                except ValueError:
                    u[k] = None
        at = f['taken_at']
        if isinstance(at, str):
            at = datetime.fromisoformat(at)
        taken = max(taken, at) if taken else at
        rows.append({'kind': f['kind'], 'slug': f['slug'], 'name': f['name'] or '', 'badge': json.loads(f['badge'] or '["",""]'),
                     'u': u, 'error': f['error']})
    return rows, taken


@console_bp.route('/usage')
@login_required
def usage_page():
    """How much each running trial and paying customer uses the app, from the snapshot the daily job takes (and
    Refresh now). Opening this page touches no one's database."""
    rows, taken = load_usage()
    for r in rows:
        r['href'] = url_for('console.trial_detail' if r['kind'] == 'trial' else 'console.customer_detail', slug=r['slug'])
    totals = {k: sum((r['u'] or {}).get(k) or 0 for r in rows) for k in USAGE_KEYS}
    return render_template('console/usage.html', rows=rows, totals=totals, taken_at=taken,
                           trials=sum(r['kind'] == 'trial' for r in rows),
                           customers=sum(r['kind'] == 'customer' for r in rows))


@console_bp.route('/usage/refresh', methods=['POST'])
@login_required
def usage_refresh():
    rows = collect_usage()
    save_usage(rows)
    audit('usage_refresh', None, f'{len(rows)} firms')
    flash(f'Usage read again from {len(rows)} trial{"" if len(rows) == 1 else "s"} and customers.', 'ok')
    return redirect(url_for('console.usage_page'))


@console_bp.route('/activity')
@login_required
def activity():
    with db.engine.connect() as conn:
        rows = conn.execute(text('SELECT at, action, target, detail, ip, actor FROM public.console_audit '
                                 'ORDER BY at DESC LIMIT 200')).mappings().all()
    return render_template('console/activity.html', rows=rows)


@console_bp.app_template_filter('ago')
def ago(dt):
    """'today', 'yesterday', '5 days ago' (IST calendar days)."""
    if not isinstance(dt, datetime):
        return 'never'
    days = ((datetime.utcnow() + timedelta(hours=5, minutes=30)).date() - (dt + timedelta(hours=5, minutes=30)).date()).days
    return 'today' if days <= 0 else 'yesterday' if days == 1 else f'{days} days ago'


@console_bp.app_template_filter('ist')
def ist(dt):
    return (dt + timedelta(hours=5, minutes=30)).strftime('%d %b %Y, %I:%M %p') if isinstance(dt, datetime) else '—'


# ── Paying customers ─────────────────────────────────────────────────────────

def _customers():
    from . import customers
    return customers


@console_bp.route('/customers')
@login_required
def customers_list():
    c = _customers()
    hosting = 'shared' if c.shared_ready() else 'own'
    rows = c.all_customers() if not c.missing_settings(hosting) else []
    for r in rows:
        r['badge'] = c.plan_badge(r)
        r['url'] = c.app_url(r['slug'])
    active_trials = [t for t in ops.list_trials() if t['status'] == 'active']
    return render_template('console/customers.html', rows=rows, missing=c.missing_settings(hosting),
                           missing_own=c.missing_settings('own'), shared_ready=c.shared_ready(),
                           links=__import__('app.subscription', fromlist=['links_enabled']).links_enabled(),
                           trials=active_trials, base_domain=tenancy.base_domain(), plans=c.PLANS)


@console_bp.route('/customers', methods=['POST'])
@login_required
def customers_create():
    c = _customers()
    source = request.form.get('source', 'new')
    trial = request.form.get('trial', '').strip() if source == 'trial' else None
    slug = trial or request.form.get('slug', '').strip().lower()
    phone = re.sub(r'\D', '', request.form.get('phone', ''))[:15]
    if request.form.get('collect') == 'link':        # pay first: the app is made when the payment arrives
        from . import subscription
        name, plan = request.form.get('name', '').strip(), request.form.get('plan', '')
        try:
            if trial:
                pay = subscription.create_payment_link(trial, plan, name, phone, request.form.get('email', '').strip())
            else:
                c.create_pending(slug, name, plan, request.form.get('admin_username', 'admin'), phone,
                                 hosting=request.form.get('hosting') or ('shared' if c.shared_ready() else 'own'))
                pay = subscription.create_payment_link(slug, plan, name, phone, request.form.get('email', '').strip(),
                                                       kind='new')
        except (c.CustomerError, subscription.PaymentError, tenancy.TenantError) as exc:
            flash(f'Could not make the payment link: {exc}', 'error')
            return redirect(url_for('console.customers_list'))
        audit('payment_link', pay['slug'], f'{plan}, {"new customer" if pay["kind"] == "new" else "trial"}')
        return redirect(url_for('console.payment_link', payment_id=pay['id']))
    try:
        row = c.start(slug, request.form.get('name', ''), request.form.get('plan', ''), source_trial=trial,
                      admin_username=request.form.get('admin_username', 'admin'), phone=phone,
                      hosting=request.form.get('hosting') or ('shared' if c.shared_ready() else 'own'))
    except (c.CustomerError, ops.OpsError, tenancy.TenantError) as exc:
        flash(f'Could not start: {exc}', 'error')
        return redirect(url_for('console.customers_list'))
    audit('customer_create', row['slug'], f'plan {row["plan"]}, {row.get("hosting") or "own"} app'
          + (f', from trial {trial}' if trial else ', new'))
    return redirect(url_for('console.customer_detail', slug=row['slug']))


def _mail_of(info):
    """The first email address in full_contact()."""
    return next((value for _, value, kind, _ in info if kind == 'mail'), '')


def _customer_or_404(slug):
    row = _customers().get(slug)
    if not row:
        abort(404)
    return row


@console_bp.route('/customers/<slug>')
@login_required
def customer_detail(slug):
    c = _customers()
    row = _customer_or_404(slug)
    if row['status'] == 'provisioning':
        row = c.resume(slug)                      # continues, e.g. connects the address once the build is ready
        if row['status'] == 'active':
            audit('customer_ready', slug)
    # Only once setup is finished: the setup page refreshes itself, which would hide a one-time password
    username, password = (c.take_pending_password(slug) if row['status'] == 'active' and row['secrets'] else (None, None))
    live, rev, admins, locked, live_error, boq_state = None, None, [], set(), None, None
    if row['status'] == 'active':
        try:
            live, rev = c.live_status(slug)
            admins = c.admin_usernames(slug)
            locked = c.locked_fields(slug)
            boq_state = c.boq_status(slug)
        except Exception as exc:
            live_error = str(exc)
    secrets_ = c.unseal(row['secrets']) if row['secrets'] else {}
    message = ''
    from . import texts
    if password:
        message = texts.render('customer_ready', product=_product(), url=c.app_url(slug), username=username,
                               password=password, tutorials=_tutorials_line())[1]
    elif row['status'] == 'active' and row['source_trial']:
        message = texts.render('customer_subscribed', product=_product(), url=c.app_url(slug))[1]
    with db.engine.connect() as conn:
        history = conn.execute(text("SELECT at, action, detail FROM public.console_audit WHERE target = :s "
                                    "ORDER BY at DESC LIMIT 30"), {'s': slug}).mappings().all()
    from . import subscription
    pending_link, pay_email = None, ''
    if row['status'] == 'awaiting_payment':
        subscription.ensure_table()
        with db.engine.connect() as conn:
            pending_link = conn.execute(text("SELECT id FROM public.platform_payments WHERE slug = :s AND kind = 'new' "
                                             "ORDER BY created_at DESC LIMIT 1"), {'s': slug}).mappings().first()
    elif row['status'] == 'active' and live is not None:
        try:
            from .models import AppSetting
            with c.open_customer(slug):
                pay_email = AppSetting.get('company_email', '') or ''
        except Exception:
            pass
    reminder = None
    if live is not None and live.has_limit:
        kind = subscription.manual_reminder_kind(live)
        if kind:
            subject, body = subscription.compose_reminder(slug, live, kind)
            reminder = {'subject': subject, 'body': body,
                        'sent': subscription.reminders_sent(slug), 'labels': subscription.REMINDER_LABELS,
                        'wa_url': _wa_link(row['phone'], body), 'mail_on': _mailer_on()}
    info = full_contact([slug, row.get('source_trial')], c.open_customer(slug) if row['status'] == 'active' and live is not None
                        else None, extra_phone=row.get('phone') or '')
    return render_template('console/customer.html', row=row, c=c, steps=c.steps_for(row), step_labels=c.STEP_LABELS, info=info,
                           links=subscription.links_enabled(), pending_link=pending_link, pay_email=pay_email,
                           prices=subscription.prices(), plan_groups=_plan_groups(), payments=subscription.history(slug),
                           can_refund=subscription.can_refund,
                           next_step=c.next_step(row) if row['status'] in ('provisioning', 'failed') else None,
                           username=username, password=password, message=message,
                           wa_url=_wa_link(row['phone'], message) if message else '', live=live, rev=rev,
                           head=c.head_revision(), admins=admins, locked=locked, live_error=live_error,
                           pooler_note=secrets_.get('pooler_note'), history=history, url=c.app_url(slug),
                           badge=c.plan_badge(row), boq=boq_state, contact_name=contact_name(slug),
                           reminder=reminder, mail_message=_mail_message(
                               'console.customer_email_message', slug, 'login' if password else 'thanks',
                               pay_email or _mail_of(info)) if message else None)


@console_bp.route('/customers/<slug>/retry', methods=['POST'])
@login_required
def customer_retry(slug):
    _customer_or_404(slug)
    row = _customers().resume(slug)
    audit('customer_retry', slug, row['error'] or row['status'])
    return redirect(url_for('console.customer_detail', slug=slug))


@console_bp.route('/customers/<slug>/leftovers', methods=['POST'])
@login_required
def customer_leftovers(slug):
    c = _customers()
    try:
        c.remove_leftovers(slug)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_remove_leftovers', slug)
        flash('Removed the half-created database. Press Retry.', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug))


@console_bp.route('/customers/<slug>/renew', methods=['POST'])
@login_required
def customer_renew(slug):
    c = _customers()
    try:
        st = c.renew(slug, request.form.get('length', ''))
    except Exception as exc:
        flash(f'Could not renew: {exc}', 'error')
    else:
        audit('customer_renew', slug, f'+{request.form.get("length")} → ends {st.ends_on.isoformat()}')
        flash(f'Renewed: plan {st.plan} now ends {st.ends_on.strftime("%d %b %Y")}.', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug))


def _plan_groups():
    """The plans for a plan picker (payment link, record a payment): app/pricing.py."""
    from . import pricing
    return pricing.console_groups()


def _mailer_on():
    from . import mailer
    return mailer.enabled()


@console_bp.route('/customers/<slug>/remind', methods=['POST'])
@login_required
def customer_remind(slug):
    """Email the plan reminder now (Plan → Renewal reminder), in the words shown there (they can be changed first)."""
    from . import mailer, subscription
    c = _customers()
    _customer_or_404(slug)
    to = (request.form.get('to') or '').strip()
    subject = (request.form.get('subject') or '').strip()
    body = (request.form.get('body') or '').strip()
    back = redirect(url_for('console.customer_detail', slug=slug) + '#plan')
    if '@' not in to or not subject or not body:
        flash('Fill in their email, the subject and the message.', 'error')
        return back
    try:
        st, _ = c.live_status(slug)
    except Exception as exc:
        flash(f"Couldn't read the app: {exc}", 'error')
        return back
    kind = subscription.manual_reminder_kind(st)
    if not subscription.email_reminder(slug, to, subject, body + '\n', bcc=mailer.sender()):
        flash('The email was not sent (is email set up on the console?).', 'error')
        return back
    if kind:
        subscription.mark_reminder(slug, kind, st.ends_on)    # the daily email won't send this one again
    audit('customer_remind', slug, f'{kind or "reminder"} → {to}')
    flash(f'Reminder emailed to {to} (a copy is in the mailbox).', 'ok')
    return back


@console_bp.route('/customers/<slug>/reset-password', methods=['POST'])
@login_required
def customer_reset_password(slug):
    c = _customers()
    try:
        username, password = c.reset_admin_password(slug, request.form.get('username') or None)
    except Exception as exc:
        flash(str(exc), 'error')
        return redirect(url_for('console.customer_detail', slug=slug))
    audit('customer_reset_password', slug, username)
    message = (f"Hi! Your new {_product()} password is ready.\n\nOpen: {c.app_url(slug)}\nUsername: {username}\n"
               f"Password: {password}")
    row = c.get(slug)
    info = full_contact([slug, row.get('source_trial')], c.open_customer(slug), extra_phone=row.get('phone') or '')
    return render_template('console/result.html', title=f'New password for "{slug}"',
                           trial={'slug': slug, 'url': c.app_url(slug), 'username': username, 'password': password,
                                  'ends_on': row['ends_on']}, message=message,
                           wa_url=_wa_link(row['phone'], message), phone=row['phone'], manage_endpoint='customer_detail',
                           mail_message=_mail_message('console.customer_email_message', slug, 'password', _mail_of(info)))


@console_bp.route('/customers/<slug>/unlock', methods=['POST'])
@login_required
def customer_unlock(slug):
    from .branding import LOCKABLE
    fields = [f for f in request.form.getlist('fields') if f in LOCKABLE]
    if fields:
        try:
            _customers().unlock_company(slug, fields)
        except Exception as exc:
            flash(str(exc), 'error')
        else:
            audit('customer_unlock', slug, ', '.join(fields))
            flash(f'Unlocked {", ".join(fields)} for one change.', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug))


@console_bp.route('/trials/<slug>/depth', methods=['POST'])
@login_required
def trial_depth(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        ops.set_depth(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_depth', slug, 'on' if on else 'off')
        flash(f'"Depth on lines" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/depth', methods=['POST'])
@login_required
def customer_depth(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_depth(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_depth', slug, 'on' if on else 'off')
        flash(f'"Depth on lines" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/trials/<slug>/cost-sheet', methods=['POST'])
@login_required
def trial_cost_sheet(slug):
    _trial_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        ops.set_cost_sheet(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('trial_cost_sheet', slug, 'on' if on else 'off')
        flash(f'"Your cost from materials" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.trial_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/cost-sheet', methods=['POST'])
@login_required
def customer_cost_sheet(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_cost_sheet(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_cost_sheet', slug, 'on' if on else 'off')
        flash(f'"Your cost from materials" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/assistant', methods=['POST'])
@login_required
def customer_assistant(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_assistant(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_assistant', slug, 'on' if on else 'off')
        flash(f'The assistant is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/costs', methods=['POST'])
@login_required
def customer_costs(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_item_costs(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_costs', slug, 'on' if on else 'off')
        flash(f'"Your cost" on each item is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/companies', methods=['POST'])
@login_required
def customer_companies(slug):
    _customer_or_404(slug)
    try:
        n = _customers().set_profiles(slug, request.form.get('limit', type=int) or 0)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_companies', slug, str(n))
        flash(f'Other companies are now {"off" if not n else "on, up to " + str(n)} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/companies/unlock', methods=['POST'])
@login_required
def customer_company_unlock(slug):
    from .profiles import LOCKABLE
    _customer_or_404(slug)
    fields = [f for f in request.form.getlist('fields') if f in LOCKABLE]
    if not fields:
        flash('Choose what to unlock.', 'error')
    else:
        try:
            name = _customers().unlock_profile(slug, request.form.get('id', type=int), fields)
        except Exception as exc:
            flash(str(exc), 'error')
        else:
            audit('customer_company_unlock', slug, f'{name}: {", ".join(fields)}')
            flash(f'Unlocked {", ".join(fields)} of "{name}" for one change.', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#companies')


@console_bp.route('/customers/<slug>/photos', methods=['POST'])
@login_required
def customer_photos(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_photos(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_photos', slug, 'on' if on else 'off')
        flash(f'Photos on items are now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/gst', methods=['POST'])
@login_required
def customer_gst(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_quote_gst(slug, on, request.form.get('rate', '18'))
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_gst', slug, f"on {request.form.get('rate')}%" if on else 'off')
        flash(f'GST on quotations is now {"on at " + request.form.get("rate", "18") + "%" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/photo-pages', methods=['POST'])
@login_required
def customer_photo_pages(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_photo_pages(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_photo_pages', slug, 'on' if on else 'off')
        flash(f'"Cover & gallery" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/approvals', methods=['POST'])
@login_required
def customer_approvals(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_quote_approvals(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_approvals', slug, 'on' if on else 'off')
        flash(f'"Quotation approvals" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/pdf-choices', methods=['POST'])
@login_required
def customer_pdf_choices(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_pdf_choices(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_pdf_choices', slug, 'on' if on else 'off')
        flash(f'"Choose what the PDF shows" is now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/rate-column', methods=['POST'])
@login_required
def customer_rate_column(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_show_rate(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_rate_column', slug, 'shown' if on else 'hidden')
        flash(f'The Rate column is now {"shown" if on else "hidden"} on "{slug}"\'s quotations.', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/presentation', methods=['POST'])
@login_required
def customer_presentation(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_presentation(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_presentation', slug, 'on' if on else 'off')
        flash(f'Presentation pages are now {"on" if on else "off"} for "{slug}".', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/boq', methods=['POST'])
@login_required
def customer_boq(slug):
    _customer_or_404(slug)
    on = request.form.get('on') == '1'
    try:
        _customers().set_boq(slug, on)
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_boq', slug, 'on' if on else 'off')
        flash(f'"{slug}" now prices {"by item (BOQ lines)" if on else "by material"}.', 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/price-list', methods=['POST'])
@login_required
def customer_price_list(slug):
    _customer_or_404(slug)
    from . import price_list
    try:
        parsed = price_list.parse(request.files['file'].read() if 'file' in request.files else b'')
        result = _customers().load_price_list(slug, parsed, request.form.get('remove_starter') == '1',
                                              request.form.get('replace_settings') == '1')
    except Exception as exc:
        flash(str(exc), 'error')
    else:
        audit('customer_price_list', slug, f"{result['added']} added, {result['updated']} updated")
        flash(f'Price list loaded for "{slug}": ' + price_list.summary_text(result), 'ok')
    return redirect(url_for('console.customer_detail', slug=slug) + '#features')


@console_bp.route('/customers/<slug>/price-list.json')
@login_required
def customer_price_list_export(slug):
    """Download their current price list (Load price list's format), to keep or change and load back."""
    _customer_or_404(slug)
    import json as _json
    try:
        data = _customers().export_price_list(slug)
    except Exception as exc:
        flash(f'Could not read their price list: {exc}', 'error')
        return redirect(url_for('console.customer_detail', slug=slug) + '#features')
    audit('customer_price_list_export', slug, f"{len(data.get('materials') or [])} materials, "
          f"{len(data.get('lines') or [])} lines, {len(data.get('fittings') or [])} fittings")
    body = _json.dumps(data, ensure_ascii=False, indent=1)
    stamp = datetime.utcnow().strftime('%Y-%m-%d')
    return Response(body, mimetype='application/json', headers={
        'Content-Disposition': f'attachment; filename="{slug}-price-list-{stamp}.json"',
        'Cache-Control': 'no-store'})


@console_bp.route('/customers/<slug>/delete', methods=['POST'])
@login_required
def customer_delete(slug):
    if request.form.get('confirm', '').strip().lower() != f'delete {slug}':
        flash(f'Type "delete {slug}" exactly to confirm.', 'error')
        return redirect(url_for('console.customer_detail', slug=slug))
    try:
        _customers().delete(slug)
    except Exception as exc:
        flash(f'Could not delete: {exc}', 'error')
        return redirect(url_for('console.customer_detail', slug=slug))
    audit('customer_delete', slug)
    flash(f'Deleted customer "{slug}": their app, database and login are gone.', 'ok')
    return redirect(url_for('console.customers_list'))


@console_bp.route('/customers/<slug>/reveal', methods=['POST'])
@login_required
@owner_only
def customer_reveal(slug):
    """Database link + key for manual jobs (data export, emergencies). Logged."""
    c = _customers()
    row = _customer_or_404(slug)
    s = c.unseal(row['secrets']) if row['secrets'] else {}
    if not s.get('direct_url'):
        flash('No database yet.', 'error')
        return redirect(url_for('console.customer_detail', slug=slug))
    audit('customer_reveal_secrets', slug)
    return render_template('console/reveal.html', row=row, direct_url=s['direct_url'], data_key=s['data_key'])


@console_bp.route('/customers/<slug>/diagnose', methods=['GET', 'POST'])
@login_required
def customer_diagnose(slug):
    row = _customer_or_404(slug)
    checks = None
    if request.method == 'POST':
        checks = _customers().diagnose(slug, request.form.get('password') or None)
        audit('customer_diagnose', slug)
    return render_template('console/diagnose.html', row=row, checks=checks)


# ── Database updates ─────────────────────────────────────────────────────────

@console_bp.route('/updates', methods=['GET', 'POST'])
@login_required
@owner_only
def updates():
    c = _customers()
    targets = c.update_targets()
    results = []
    if request.method == 'POST':
        wanted = request.form.get('target', 'all')
        keys = [k for k, _ in targets] if wanted == 'all' else [wanted]
        labels = dict(targets)
        started = time.time()
        for key in keys:
            if key not in labels:
                continue
            if time.time() - started > 40:                 # stay inside the function time limit
                results.append((labels[key], False, 'not run (time limit): press Update all again'))
                continue
            try:
                results.append((labels[key], True, c.run_update(key)))
            except Exception as exc:
                results.append((labels[key], False, str(exc)[:400]))
        audit('db_update', wanted, '; '.join(f'{l}: {"ok" if ok else "FAILED"}' for l, ok, _ in results))
    return render_template('console/updates.html', targets=targets, results=results, head=c.head_revision())


# ── Plans bought in the app (Razorpay, the platform's account): payments, moving paid trials ──────────────

@console_bp.route('/billing/razorpay-webhook', methods=['POST'])
def platform_webhook():
    """Razorpay → here on order.paid: record a payment whose browser closed before returning (once), add the plan,
    then move a paid trial to its own database. Signed with PLATFORM_RAZORPAY_WEBHOOK_SECRET; no sign-in."""
    import json
    from flask import jsonify
    from . import subscription
    body = request.get_data()
    if not subscription.verify_webhook(body, request.headers.get('X-Razorpay-Signature', '')):
        current_app.logger.warning('Platform webhook rejected: bad or missing signature')
        return jsonify({'error': 'invalid signature'}), 400
    try:
        result = subscription.handle_webhook(json.loads(body))
    except Exception:
        current_app.logger.exception('Platform webhook failed')
        return jsonify({'error': 'not recorded'}), 500              # Razorpay retries later
    moved = {}
    if result in ('already recorded',) or result.startswith(('paid', 'autopay charged')):   # (a retry carries on an
                                                                                              # unfinished move)
        moved = subscription.move_all_paid() if subscription.auto_move() else {}
    audit('platform_payment', None, f'{result}' + (f'; moved {moved}' if moved else ''))
    return jsonify({'ok': True, 'result': result})


@console_bp.route('/payments/<int:payment_id>/refund', methods=['POST'])
@login_required
def payments_refund(payment_id):
    """Refund a payment in full through Razorpay; their autopay stops and their plan ends today (as if it ran out)."""
    from . import subscription
    row = subscription.get(payment_id)
    if not row:
        abort(404)
    back = request.form.get('back') or url_for('console.payments')
    if not back.startswith('/'):
        back = url_for('console.payments')
    try:
        row = subscription.refund(row, end_plan=bool(request.form.get('end_plan')))
    except subscription.PaymentError as exc:
        flash(f'Not refunded: {exc}', 'error')
        return redirect(back)
    audit('payment_refund', row['slug'], f'{row["receipt_no"]}: ₹{row["refunded_paise"] // 100}'
          + ('; plan ended' if request.form.get('end_plan') else ''))
    flash(f'Refunded ₹{inr(row["refunded_paise"] / 100, 0)} ({row["receipt_no"]}). It reaches them in 5–7 working days.'
          + (' Their plan now ends today and any autopay is stopped.' if request.form.get('end_plan') else ''), 'ok')
    return redirect(back)


AUTO_DELETE_KEY = 'auto_delete_trials'      # console → Features → Delete ended trials (off until switched on)
AUTO_DELETE_MAX = 25                         # at most this many a day


def _paid_slugs():
    """Slugs with a paid platform payment: never deleted automatically (a payment waiting to be moved, say)."""
    try:
        with db.engine.connect() as conn:
            return {r[0] for r in conn.execute(text("SELECT DISTINCT slug FROM public.platform_payments WHERE status = 'paid'"))}
    except Exception:
        return None                              # can't tell: delete nothing


def trials_to_delete(trials=None):
    """Free trials (plan 'trial', never paid) whose deletion date (ended + 30 days) has passed, oldest first.
    Paying customers and anything on another plan are never in it: those you delete yourself."""
    paid = _paid_slugs()
    if paid is None:
        return []
    today = plan_mod.today()
    out = []
    for t in (trials if trials is not None else ops.list_trials()):
        st = t.get('status_obj')
        if t.get('status') == 'active' and st and st.is_trial and st.has_limit and st.delete_on <= today \
                and t['slug'] not in paid:
            out.append(t)
    out.sort(key=lambda t: t['status_obj'].delete_on)
    return out


def delete_ended_trials():
    """The daily job (when switched on): deletes free trials past their deletion date. {'deleted': [...]}"""
    from . import platform_switch
    if platform_switch.console_value(AUTO_DELETE_KEY, raw=True) != '1':
        return {}
    done, failed = [], []
    for t in trials_to_delete()[:AUTO_DELETE_MAX]:
        try:
            ops.delete_trial(t['slug'])
        except Exception as exc:
            failed.append(f"{t['slug']}: {exc}"[:120])
            continue
        done.append(t['slug'])
        try:
            audit('trial_auto_delete', t['slug'], f"ended {t['status_obj'].ends_on:%d %b %Y}")
        except Exception:
            pass                                 # deleted all the same (the daily run's own note lists it)
    return {k: v for k, v in (('deleted', done), ('delete_failed', failed)) if v}


@console_bp.route('/features/auto-delete', methods=['POST'])
@login_required
@owner_only
def auto_delete_switch():
    """Delete ended free trials 30 days after they end (the daily job), or leave them for you to delete."""
    from . import platform_switch
    on = request.form.get('on') == '1'
    platform_switch.set_switch(AUTO_DELETE_KEY, on)
    audit('auto_delete_trials', None, 'on' if on else 'off')
    flash('Ended free trials are deleted automatically 30 days after they end (once a day).' if on else
          'Ended trials are kept until you delete them.', 'ok')
    return redirect(url_for('console.features_page') + '#auto-delete')


@console_bp.route('/cron/tick')
def cron_tick():
    """Daily safety net (Vercel Cron, Authorization: Bearer CRON_SECRET): move paid trials not moved yet and carry
    on any customer setup that stopped half-way."""
    from flask import jsonify
    from . import subscription
    secret = (os.environ.get('CRON_SECRET') or '').strip()
    if not secret or not hmac.compare_digest(request.headers.get('Authorization', ''), f'Bearer {secret}'):
        abort(404)
    out = subscription.move_all_paid() if subscription.auto_move() else {}
    from . import signup
    if signup._env('SIGNUP_SECRET'):                # ready-made trials, only once self-serve trials are set up
        try:
            made = ops.top_up_spares()
            if made:
                out['spares'] = made
        except Exception as exc:
            out['spares'] = f'failed: {exc}'
    try:
        from . import followups
        trials_f, _ = _followup_trials()
        stage_mails = followups.send_stage_emails(trials_f)   # not signed in / no details / no quotation (once each)
        if stage_mails:
            out['stage_emails'] = stage_mails
    except Exception as exc:
        out['stage_emails'] = f'failed: {exc}'
    try:
        sent = subscription.send_reminders()             # trial / plan ending emails (once each)
        if sent:
            out['reminders'] = sent
    except Exception as exc:
        out['reminders'] = f'failed: {exc}'
    c = _customers()
    for row in c.all_customers():
        if row['status'] == 'provisioning' and row.get('hosting') == 'shared':
            out[row['slug']] = (c.resume(row['slug']) or {}).get('status')
    try:
        from . import insights
        insights.trial_milestones()                   # kept for Sources, before any trial is deleted
    except Exception as exc:
        db.session.rollback()
        out['milestones'] = f'failed: {exc}'[:200]
    try:
        out.update(delete_ended_trials())             # when switched on: free trials 30 days after they end
    except Exception as exc:
        out['delete_failed'] = f'failed: {exc}'[:200]
    try:
        rows = collect_usage()                        # the Usage page's daily snapshot
        save_usage(rows)
        out['usage'] = len(rows)
    except Exception as exc:
        out['usage'] = f'failed: {exc}'[:200]
    from . import insights, spends
    for key, job in (('spends', lambda: spends.refresh(plan_mod.today())),       # Meta ads
                     ('morning', insights.send_morning)):                         # Today, on Telegram (when switched on)
        try:
            done = job()
            if done:
                out[key] = done
        except Exception as exc:
            db.session.rollback()
            out[key] = f'failed: {exc}'[:200]
    if out:
        audit('cron_tick', None, str(out)[:500])
    return jsonify({'ok': True, 'moved': out})


@console_bp.route('/payments')
@login_required
def payments():
    from . import subscription
    rows = subscription.history(limit=300)
    total = sum(r['amount_paise'] - (r.get('refunded_paise') or 0) for r in rows) / 100   # (less refunds)
    month = plan_mod.today().strftime('%Y-%m')
    this_month = sum(r['amount_paise'] - (r.get('refunded_paise') or 0) for r in rows if r['paid_at']
                     and (r['paid_at'] + timedelta(hours=5, minutes=30)).strftime('%Y-%m') == month) / 100   # (India time)
    businesses = [(t['slug'], 'trial') for t in ops.list_trials() if t['status'] == 'active']
    businesses += [(c['slug'], 'customer') for c in _customers().all_customers() if c['status'] == 'active']
    try:
        autopays = subscription.subscriptions()
    except Exception:
        autopays = []
    return render_template('console/payments.html', rows=rows, total=total, this_month=this_month, autopays=autopays,
                           pending=subscription.paid_trials(), keys_set=bool(os.environ.get('PLATFORM_RAZORPAY_WEBHOOK_SECRET')),
                           auto=subscription.auto_move(), base_domain=tenancy.base_domain(),
                           businesses=sorted(businesses), methods=subscription.MANUAL_METHODS, prices=subscription.prices(), plan_groups=_plan_groups(),
                           today=plan_mod.today().isoformat(), mail_ready=__import__('app.mailer', fromlist=['enabled']).enabled())


@console_bp.route('/payments/manual', methods=['POST'])
@login_required
def payments_manual():
    """Record a payment received outside Razorpay (UPI to you, bank transfer, cash)."""
    from datetime import date
    from . import subscription
    f = request.form
    try:
        paid_on = date.fromisoformat(f.get('paid_on', '')) if f.get('paid_on') else None
    except ValueError:
        paid_on = None
    try:
        row = subscription.record_manual(f.get('slug', ''), f.get('plan', ''), f.get('amount', ''), f.get('method', ''),
                                         f.get('reference', ''), paid_on, add_plan=f.get('add_plan') == '1',
                                         payer_name=f.get('payer', '').strip() or contact_name(f.get('slug', '')))
    except subscription.PaymentError as exc:
        flash(f'Could not record the payment: {exc}', 'error')
        return redirect(url_for('console.payments') + '#record')
    audit('payment_manual', row['slug'], f"{row['receipt_no']} ₹{inr(row['amount_paise'] / 100, 0)} {row['paid_by']}")
    if f.get('notify') == '1':
        subscription.notify_paid(row)
    moved = ''
    if f.get('add_plan') == '1' and subscription.auto_move():
        try:
            out = subscription.move_all_paid()
            moved = ' Moved to its own database.' if out.get(row['slug']) == 'active' else ''
        except Exception:
            pass
    flash(f"Payment recorded: {row['receipt_no']}, ₹{inr(row['amount_paise'] / 100, 0)} from {row['business_name'] or row['slug']}"
          + (f", plan until {row['plan_end']:%d %b %Y}." if row.get('plan_end') else '.') + moved, 'ok')
    return redirect(url_for('console.payments'))


@console_bp.route('/payments/<int:payment_id>/delete', methods=['POST'])
@login_required
def payments_delete(payment_id):
    """Remove a payment record (a test payment). Their plan isn't changed."""
    from . import subscription
    row = subscription.delete_payment(payment_id)
    if not row:
        abort(404)
    audit('payment_delete', row['slug'], f"{row.get('receipt_no') or row['order_id']} ₹{inr(row['amount_paise'] / 100, 0)}")
    flash(f"Removed payment {row.get('receipt_no') or ''} (₹{inr(row['amount_paise'] / 100, 0)}, {row['slug']}). "
          "Their plan wasn't changed.", 'ok')
    return redirect(url_for('console.payments'))


@console_bp.route('/payments/<int:payment_id>/receipt-email', methods=['POST'])
@login_required
def payments_receipt_email(payment_id):
    """Email (again) the receipt of a payment, to the address typed or the one on the payment / in their app."""
    from . import mailer, subscription
    row = subscription.get(payment_id)
    if not row or row['status'] != 'paid':
        abort(404)
    to = (request.form.get('to') or '').strip()[:120] or subscription.receipt_email(row)
    if not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', to or ''):
        flash('No email address for this payment: type one next to "Email receipt".', 'error')
    elif not mailer.enabled():
        flash('Email isn\'t set up on the console (PLATFORM_SMTP_*).', 'error')
    elif subscription.send_receipt(row, to):
        if not row.get('email'):
            with db.engine.begin() as conn:
                conn.execute(text('UPDATE public.platform_payments SET email = :e WHERE id = :i'), {'e': to, 'i': row['id']})
        audit('payment_receipt_email', row['slug'], f"{row['receipt_no']} to {mailer.mask(to)}")
        flash(f"Receipt {row['receipt_no']} emailed to {to}, with a copy in hello@.", 'ok')
    else:
        flash('The receipt could not be sent. Check the mail settings and try again.', 'error')
    return redirect(url_for('console.payments'))


@console_bp.route('/payments/move/<slug>', methods=['POST'])
@login_required
def payments_move(slug):
    from . import subscription
    try:
        row = subscription.move_paid_trial(slug)
    except Exception as exc:
        flash(f'Could not move "{slug}": {exc}', 'error')
        return redirect(url_for('console.payments'))
    audit('payment_move', slug, (row or {}).get('status', ''))
    flash(f'"{slug}" moved to its own database.' if (row or {}).get('status') == 'active'
          else f'"{slug}": {(row or {}).get("error") or "not finished"}', 'ok' if (row or {}).get('status') == 'active' else 'error')
    return redirect(url_for('console.customer_detail', slug=slug) if (row or {}).get('status') else url_for('console.payments'))


@console_bp.route('/payments/<int:payment_id>/receipt')
@login_required
def payment_receipt(payment_id):
    from flask import send_file
    from . import subscription
    row = subscription.get(payment_id)
    if not row or row['status'] != 'paid':
        abort(404)
    if not row.get('payer_name'):                  # paid before names were kept: from their trial request, and keep it
        name = contact_name(row['slug'])
        if name:
            row['payer_name'] = name
            subscription.set_payer_name(row['id'], name)
    return send_file(subscription.receipt_pdf(row), mimetype='application/pdf',
                     download_name=f'QuoteRoom-receipt-{row["receipt_no"]}.pdf')


# ── Self-serve trials: the public /start page (app/signup.py) ────────────────────────────────────────────────

def load_lead(lead_id):
    """One trial request from the website's database (decrypted), or None."""
    from sqlalchemy import inspect, select
    from . import crypto
    from .models import Lead
    engine = _leads_engine_or_none()
    if engine is None:
        return None
    t = Lead.__table__
    with crypto.using_key(_env('LEADS_DATA_ENCRYPTION_KEY')), engine.connect() as conn:
        present = {c['name'] for c in inspect(conn).get_columns('leads')}
        row = conn.execute(select(*[c for c in t.c if c.name in present]).where(t.c.id == lead_id)).mappings().first()
    if not row:
        return None
    lead = dict(row)
    for later in ('company_name', 'city', 'email', 'call_time'):
        lead.setdefault(later, None)
    return lead


def address_problem(slug):
    """Why this web address can't be used, or ''."""
    try:
        slug = tenancy.validate_slug(slug)
    except tenancy.TenantError as exc:
        return str(exc)
    if slug.startswith(ops.SPARE_PREFIX):
        return 'Choose another address.'
    tenancy.ensure_registry()
    with db.engine.connect() as conn:
        taken = conn.execute(text('SELECT 1 FROM public.tenants WHERE slug = :s'), {'s': slug}).first()
        if not taken and conn.execute(text("SELECT to_regclass('public.customers')")).scalar():
            taken = conn.execute(text("SELECT 1 FROM public.customers WHERE slug = :s AND status <> 'deleted'"),
                                 {'s': slug}).first()
    return f'{slug}.{tenancy.base_domain()} is taken. Try another.' if taken else ''


def _free_address(text_):
    base = suggest_slug(text_)
    for n in range(0, 50):
        slug = base if n == 0 else f'{base[:26]}-{n + 1}'
        if not address_problem(slug):
            return slug
    return ''


def _signup(lead_id, lead=None):
    """The app already made for this request: set up by them (/start) or by you from the console (Create trial on the
    request), so the emailed link opens it instead of making a second one. Only an app that still exists and was made
    after the request (a row left from a deleted trial, or from an older request with the same number, doesn't count)."""
    since = (lead or {}).get('created_at')
    since = since - timedelta(minutes=10) if since else None
    with db.engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT slug, created_at FROM public.signups WHERE lead_id = :i UNION ALL SELECT slug, updated_at "
            "FROM public.console_lead_links WHERE lead_id = :i AND status = 'trial' AND slug IS NOT NULL"),
            {'i': lead_id}).all()
    return next((slug for slug, at in rows if (since is None or at is None or at >= since) and _app_exists(slug)), None)


def _app_exists(slug):
    with db.engine.connect() as conn:
        if conn.execute(text("SELECT 1 FROM public.tenants WHERE slug = :s AND status <> 'spare'"), {'s': slug}).first():
            return True
        return bool(conn.execute(text("SELECT to_regclass('public.customers')")).scalar() and conn.execute(
            text("SELECT 1 FROM public.customers WHERE slug = :s AND status <> 'deleted'"), {'s': slug}).first())


def earlier_trial(lead_id, lead):
    """The app an earlier request with this phone number or email got, while it still counts, or None: one free
    trial per business, so a new request (another firm name, another link) doesn't start a second one. It stops
    counting once it's deleted or its deletion date (30 days after it ended) has passed: then they can start again."""
    return earlier_trial_how(lead_id, lead)[0]


def earlier_trial_how(lead_id, lead):
    """(earlier_trial's app or None, 'phone' / 'email': what matched)."""
    from sqlalchemy import inspect, select
    from . import crypto
    from .marketing import normalise_phone
    from .models import Lead
    phone = normalise_phone(lead.get('phone') or '')
    email = (lead.get('email') or '').strip().lower()
    with db.engine.connect() as conn:
        links = [r for r in conn.execute(text(
            "SELECT lead_id, slug, created_at FROM public.signups UNION ALL SELECT lead_id, slug, updated_at "
            "FROM public.console_lead_links WHERE status = 'trial' AND slug IS NOT NULL")) if r[0] != lead_id]
    apps = {r[0]: r[1] for r in links}
    made = {r[0]: r[2] for r in links}
    engine = _leads_engine_or_none() if apps and (phone or email) else None
    if engine is None:
        return None, ''
    t = Lead.__table__
    with crypto.using_key(_env('LEADS_DATA_ENCRYPTION_KEY')), engine.connect() as conn:
        cols = [t.c.id, t.c.phone, t.c.created_at] + ([t.c.email] if 'email' in {c['name'] for c in inspect(conn).get_columns('leads')}
                                      else [])
        rows = conn.execute(select(*cols).where(t.c.id.in_(list(apps)))).mappings().all()
    found = [(apps[r['id']], 'phone' if phone and normalise_phone(r['phone'] or '') == phone else 'email')
             for r in sorted(rows, key=lambda r: -r['id'])
             if (not made[r['id']] or made[r['id']] >= r['created_at'] - timedelta(minutes=10))   # not a stale link
             and ((phone and normalise_phone(r['phone'] or '') == phone)
                  or (email and (r.get('email') or '').strip().lower() == email))]
    return next(((s, how) for s, how in found if _app_exists(s) and not _past_deletion(s)), (None, ''))


def _past_deletion(slug):
    """True if this trial ended more than 30 days ago (its deletion date has passed). Paying customers: never."""
    with db.engine.connect() as conn:
        schema = conn.execute(text("SELECT schema_name FROM public.tenants WHERE slug = :s AND status = 'active'"),
                              {'s': slug}).scalar()
    if not schema:
        return False
    with tenancy.tenant_context(slug, schema):
        st = plan_mod.load_status(on=plan_mod.today())
    return bool(st and st.delete_on and st.delete_on <= plan_mod.today())


@console_bp.route('/e/o/<token>.gif')
def email_opened(token):
    """Public: the open image in an email (app/emails.py)."""
    from flask import Response
    from . import emails
    if re.fullmatch(r'[A-Za-z0-9._-]{10,60}', token):
        try:
            emails.record_open(token)
        except Exception:
            pass
    return Response(emails.GIF, mimetype='image/gif',
                    headers={'Cache-Control': 'no-store, max-age=0', 'X-Robots-Tag': 'noindex'})


@console_bp.route('/e/c/<token>/<int:n>')
def email_clicked(token, n):
    """Public: a link in an email; noted, then on to where it points (only links that email had)."""
    from . import emails
    url = None
    if re.fullmatch(r'[A-Za-z0-9._-]{10,60}', token):
        try:
            url = emails.record_click(token, n)
        except Exception:
            url = None
    return redirect(url if url and url.startswith(('https://', 'http://')) else _site_url())


def _in_app_browser():
    """'Facebook app' / 'Instagram app' when the page is open in their own browser (where ads open), else ''."""
    ua = request.headers.get('User-Agent', '')
    if 'Instagram' in ua:
        return 'Instagram app'
    if 'FBAN' in ua or 'FBAV' in ua or 'FB_IAB' in ua:
        return 'Facebook app'
    return ''


SETUP_REASONS = {'company': 'company name', 'username': 'username', 'password': 'password too short',
                 'password2': 'passwords didn\'t match', 'terms': 'terms not ticked'}


def _setup_failed(lead_id, lead, form, errors, in_app):
    """A set-up attempt that didn't go through: why, in the activity log, and a Telegram alert."""
    why = ', '.join(errors['form'] if k == 'form' else SETUP_REASONS.get(k, k) for k in errors)
    audit('trial_setup_failed', None, f'lead #{lead_id}, {form.get("company") or ""}: {why}' + (f' ({in_app})' if in_app else ''))
    try:
        from . import notify
        notify.send(f'⚠️ Set-up didn\'t go through: {form.get("company") or lead.get("company_name") or lead.get("name") or ""}',
                    [why, in_app], phone=lead.get('phone') or '', console_path='/#newRequests')
    except Exception:
        pass


@console_bp.route('/start', methods=['GET', 'POST'])
def start_trial():
    """Public: the business that asked for a trial on the website sets up its own app (signed, single-use link).
    ?plan=6m|1y: they chose a plan on the website, so after the app is made they go on to pay for it."""
    from . import signup, subscription
    token = request.values.get('t', '')
    plan = request.values.get('plan') if signup.plan_ok(request.values.get('plan')) else None
    lead_id = signup.read_token(token)
    lead = load_lead(lead_id) if lead_id else None
    if not lead or (lead.get('business_type') not in signup.ELIGIBLE and not plan):
        return render_template('console/start.html', problem='This link has expired or isn\'t valid. Request a free '
                               'trial again on the website, or message us on WhatsApp.', site=_site_url()), 404
    if request.method == 'GET':
        from . import emails
        try:
            emails.setup_link_opened(lead_id)       # the set-up email worked: they opened its link
        except Exception:
            pass
    price = subscription.prices()[plan] if plan else None
    done = _signup(lead_id, lead)
    if done:
        return render_template('console/start.html', ready=done, base=tenancy.base_domain(), site=_site_url(),
                               plan=plan, price=price, token=token, paid=_paid_plan(done), username=_admin_name(done))
    earlier, matched = earlier_trial_how(lead_id, lead)
    if earlier and plan and request.values.get('existing') != '1':   # say which app, before taking their money
        from . import subscription as _sub
        name = _sub._business_details(earlier)[0]
        ref = lead_ref(lead_id)
        again = f'{_site_url()}/free-trial?plan={plan}' + (f'&ref={ref}' if ref else '')
        audit('website_buy_existing_asked', earlier, f'lead #{lead_id}, {plan}, same {matched}')
        return render_template('console/start.html', existing=earlier, existing_name=name, matched=matched,
                               base=tenancy.base_domain(), site=_site_url(), plan=plan, price=price, token=token,
                               again=again)
    if earlier and plan:                          # buying: pay for the app they already have (their data is in it)
        with db.engine.begin() as conn:           # so /start/paid matches the payment to it
            conn.execute(text('INSERT INTO public.signups (lead_id, slug) VALUES (:i, :s) ON CONFLICT (lead_id) DO UPDATE '
                              "SET slug = :s, created_at = (now() AT TIME ZONE 'utc')"), {'i': lead_id, 's': earlier})
        audit('website_buy_existing', earlier, f'lead #{lead_id}, {plan}')
        _link_referral(_referral_for(lead_id, lead), earlier, lead.get('company_name') or '', lead_id)   # (unless linked already)
        return _go_pay(earlier, plan, lead, token)
    if earlier:                                   # one free trial per business: open the one they have
        audit('trial_again_blocked', earlier, f'lead #{lead_id}')
        return render_template('console/start.html', had_trial=earlier, base=tenancy.base_domain(), site=_site_url())
    form = {'company': lead.get('company_name') or '', 'username': 'admin'}
    errors = {}
    if request.method == 'POST':
        form = {k: (request.form.get(k) or '').strip() for k in ('company', 'username')}
        password = request.form.get('password') or ''
        ip_hash = hashlib.sha256(_client_ip().encode()).hexdigest()
        with db.engine.connect() as conn:
            recent = conn.execute(text("SELECT COUNT(*) FROM public.signups WHERE ip_hash = :h AND created_at > "
                                       "(now() AT TIME ZONE 'utc') - INTERVAL '1 hour'"), {'h': ip_hash}).scalar()
        if recent >= signup.MAX_PER_IP_PER_HOUR:
            errors['form'] = 'Too many new apps from here in the last hour. Please try again later.'
        if len(form['company']) < 2:
            errors['company'] = 'Enter your company name.'
        if not re.fullmatch(r'[A-Za-z0-9._-]{3,40}', form['username']):
            errors['username'] = 'Use 3–40 letters, numbers, dots, dashes or underscores.'
        if len(password) < 8:
            errors['password'] = 'Use at least 8 characters.'
        elif password != request.form.get('password2'):
            errors['password2'] = 'The passwords don\'t match.'
        if not request.form.get('terms'):
            errors['terms'] = 'Please accept the terms to continue.'
        if not errors and not signup.turnstile_ok(request.form.get('cf-turnstile-response'), _client_ip()):
            errors['form'] = 'Please complete the check that you\'re not a robot.'
        if errors:          # why set-ups stop: in the activity log, and an alert to call them while they're keen
            _setup_failed(lead_id, lead, form, errors, _in_app_browser())
        t = None
        partner = _referral_for(lead_id, lead) if not errors else None      # Partner program: a longer trial
        trial_days = __import__('app.referrals', fromlist=['settings']).settings()['trial_days'] if partner else 7
        for _ in range(3) if not errors else ():   # the address comes from the firm's name (a number added if taken)
            slug = _free_address(form['company'])
            if not slug:
                errors['company'] = 'Could not make a web address from this name. Add a word or two.'
                break
            try:
                t = ops.claim_trial(slug, form['username'], password, trial_days, company=form['company'],
                                    phone=lead.get('phone'), city=lead.get('city'), email=lead.get('email'),
                                    kind=lead.get('business_type'))
                break
            except ops.OpsError as exc:
                if 'is taken' not in str(exc):           # taken by someone else a moment ago: try the next one
                    errors['form'] = str(exc)
                    break
        if t is not None:
            with db.engine.begin() as conn:
                conn.execute(text('INSERT INTO public.signups (lead_id, slug, ip_hash) VALUES (:i, :s, :h) ON CONFLICT '
                                  "(lead_id) DO UPDATE SET slug = :s, ip_hash = :h, created_at = (now() AT TIME ZONE 'utc')"),
                             {'i': lead_id, 's': t['slug'], 'h': ip_hash})   # (replaces a link to an app since deleted)
            _link_lead(lead_id, 'trial', t['slug'])
            _link_referral(partner, t['slug'], form['company'], lead_id)
            _app_ready_email(lead, t, form['company'], form['username'], plan, lead_id)
            audit('trial_self_start', t['slug'], f'lead #{lead_id}, {form["company"]}' + (f', buying {plan}' if plan else ''))
            from . import notify
            from .marketing import BUSINESS_TYPES
            notify.send(f'🆕 New trial: {form["company"]}',
                        [' · '.join(filter(None, (lead.get('name'), lead.get('city')))),
                         BUSINESS_TYPES.get(lead.get('business_type') or '', ''),
                         f'{t["slug"]}.{tenancy.base_domain()}', f'Buying the {plan} plan' if plan else ''],
                        phone=lead.get('phone') or '', console_path=f'/trials/{t["slug"]}')
            if plan:
                return _go_pay(t['slug'], plan, lead, token, company=form['company'])
            return render_template('console/start.html', ready=t['slug'], base=tenancy.base_domain(),
                                   username=form['username'], site=_site_url(), new=True)
    return render_template('console/start.html', form=form, errors=errors, token=token, lead=lead, plan=plan, price=price,
                           address=_free_address(form['company'] or lead['name']), base=tenancy.base_domain(),
                           site=_site_url(), turnstile=signup.turnstile_site_key())


@console_bp.app_template_global('app_login_url')
def app_login_url(slug, username=''):
    """Their app's sign-in page with the username filled in (looked up when not given)."""
    from urllib.parse import quote
    name = username or _admin_name(slug)
    return f'https://{slug}.{tenancy.base_domain()}/login' + (f'?u={quote(name)}' if name else '')


@console_bp.app_template_global()
def app_ready_url(slug, username='', kind='trial'):
    """"Open my app" right after set-up: through the website's /ready (the ad pixel's CompleteRegistration, with
    their consent), then their app's sign-in page."""
    from urllib.parse import quote
    return f"{_site_url()}/ready?to={quote(app_login_url(slug, username), safe='')}&k={kind}"


def _admin_name(slug):
    """The trial's admin username (shown again when they reopen the set-up link), or '' if it can't be read."""
    try:
        from .models import User
        with tenancy.tenant_context(slug, tenancy.schema_for(slug)):
            user = User.query.filter_by(role='admin').order_by(User.id).first()
            return user.username if user else ''
    except Exception:
        db.session.rollback()
        return ''


CALL_PER_IP_PER_HOUR = 3


@console_bp.route('/call', methods=['GET', 'POST'])
def website_call():
    """Public: "Book a call with us" from the website: name, WhatsApp, company, business and a free time (our hours,
    blocks and bookings: app/callbook.py). Saved as a trial request (marked "Booked a call") and put on the Schedule."""
    from . import callbook, signup
    from .marketing import BUSINESS_TYPES, normalise_phone
    if _leads_engine_or_none() is None:
        abort(404)
    form = {k: ' '.join((request.form.get(k) or '').split()) for k in ('name', 'phone', 'company', 'business', 'slot',
                                                                         'note')}
    errors, booked = {}, None
    from . import business
    kinds = [(k, v) for k, v in BUSINESS_TYPES.items() if k != 'kitchens' and business.offered(k)]
    if request.method == 'POST' and not request.form.get('website'):            # (the honeypot: bots fill it)
        if len(form['name']) < 2:
            errors['name'] = 'Type your name.'
        phone = normalise_phone(form['phone'])
        if not phone:
            errors['phone'] = 'Type your 10-digit WhatsApp number.'
        if form['business'] not in BUSINESS_TYPES:
            errors['business'] = 'Choose your business.'
        if form['slot'] not in {v for _, free in callbook.slots() for v, _ in free}:
            errors['slot'] = 'That time was just taken or has passed. Please choose another.'
        with db.engine.connect() as conn:
            recent = conn.execute(text("SELECT count(*) FROM public.console_audit WHERE action = 'website_call' "
                                       "AND ip = :ip AND at > :since"),
                                  {'ip': _client_ip(), 'since': datetime.utcnow() - timedelta(hours=1)}).scalar()
        if not errors and recent >= CALL_PER_IP_PER_HOUR:
            errors['form'] = 'Too many bookings from here. Please message us on WhatsApp instead.'
        if not errors and not signup.turnstile_ok(request.form.get('cf-turnstile-response'), _client_ip()):
            errors['form'] = 'Please tick "I\'m not a robot" and try again.'
        if not errors:
            booked = _book_website_call(form, phone)
    return render_template('console/call.html', form=form, errors=errors, booked=booked, kinds=kinds,
                           slots=callbook.slots() if not booked else [], site=_site_url(),
                           whatsapp=_env('MARKETING_WHATSAPP') or _env('SUPPORT_WHATSAPP'),
                           turnstile=signup.turnstile_site_key())


def _book_website_call(form, phone):
    """Save the visitor as a trial request and book their call. Returns {'when', 'phone'}."""
    from sqlalchemy import inspect
    from . import crypto, followups, mailer
    from .models import Lead
    at_ist = datetime.strptime(form['slot'], '%Y-%m-%dT%H:%M')
    when = followups.when_text(at_ist - followups.IST)
    t = Lead.__table__
    values = {'name': form['name'][:80], 'phone': phone, 'business_type': form['business'], 'business_other': None,
              'company_name': form['company'][:80] or None, 'source': f'Booked a call: {when}'[:200]}
    with crypto.using_key(_env('LEADS_DATA_ENCRYPTION_KEY')), _leads_engine_or_none().begin() as conn:
        present = {c['name'] for c in inspect(conn).get_columns('leads')}
        lead_id = conn.execute(t.insert().values(**{k: v for k, v in values.items() if k in present})).inserted_primary_key[0]
    note = 'Booked a call on the website' + (f': {form["note"][:200]}' if form['note'] else '')
    followups.book(f'lead:{lead_id}', at_ist, mode='call', note=note)
    audit('website_call', f'lead #{lead_id}', when)
    shown = f'+91 {phone[2:7]} {phone[7:]}'
    from . import notify
    notify.send(f'📞 Call booked: {form["company"] or form["name"]}', [f'{when} (India time) · from the website',
                form['name'], form['business'], form['note'][:200]], phone=phone, console_path='/calls')
    if mailer.enabled():
        mailer.send(mailer.operator(), f'Call booked: {form["company"] or form["name"]}, {when}',
                    f'{form["name"]}{" (" + form["company"] + ")" if form["company"] else ""} booked a call on the website.'
                    f'\n\nWhen: {when} (India time)\nWhatsApp: {shown}\nBusiness: {form["business"]}\n'
                    + (f'Note: {form["note"]}\n' if form['note'] else '') + '\nIt\'s on the console\'s Schedule.\n')
    return {'when': when, 'phone': shown}


# ── AI calls: an AI assistant phones new website requests and books demos (app/ai_calls.py) ───────────────

def _stop_ai_call(lead_id):
    """We've dealt with this request ourselves: an AI call still waiting to go out is stopped."""
    from . import ai_calls
    try:
        if ai_calls.cancel(lead_id):
            audit('ai_call_stopped', f'lead #{lead_id}')
    except Exception:
        current_app.logger.exception('AI call not stopped')


def _with_ai_calls(leads):
    """Each request's AI call, for its card and the AI call button: l['ai'] = (words, may press?). Nothing until calling is
    set up, or for someone who can't use it."""
    from . import ai_calls
    try:
        if not leads or not can('console.ai_call_lead') or not _env('SARVAM_API_KEY') or ai_calls.missing():
            return
        rows = ai_calls.by_lead([l['id'] for l in leads])
        for l in leads:
            l['ai'] = ai_calls.button(rows.get(l['id']))
            if l.get('status') == 'demo_booked' and l['next_on'] and l['next_on'] >= plan_mod.today():
                l['ai'] = (l['ai'][0], False)              # a demo is agreed: no call to offer one
    except Exception:
        db.session.rollback()
        current_app.logger.exception('AI calls not read')


@console_bp.route('/requests/<int:lead_id>/ai-call', methods=['POST'])
@login_required
def ai_call_lead(lead_id):
    """Our own button: the AI phones this request now (or when our calling hours start)."""
    from . import ai_calls, console_team
    lead = load_lead(lead_id)
    if not lead:
        abort(404)
    try:
        with db.engine.connect() as conn:
            link = conn.execute(text('SELECT status FROM public.console_lead_links WHERE lead_id = :i'), {'i': lead_id}).scalar()
        latest = (console_team.followups([lead_id]).get(lead_id) or [{}])[0]
        last = latest.get('status')
        if last == 'demo_booked' and latest['next_on'] and latest['next_on'] >= plan_mod.today():
            raise ValueError('They already have a demo booked.')
        if link or last == 'not_interested':
            raise ValueError('They already have a trial.' if link == 'trial' else "They're under Not interested.")
        row = ai_calls.call_now(lead)
        audit('ai_call', f'lead #{lead_id}', 'by hand')
        who = lead.get('company_name') or lead.get('name')
        if row['status'] == 'waiting':
            when = ai_calls.button(row)[0].replace('AI call goes out ', '')
            flash(f'The AI will call {who}: {when}. Noting the request yourself (Save) stops it.', 'ok')
        else:
            flash(f'The AI is calling {who} now. The result comes here and on Telegram.', 'ok')
    except (ValueError, ai_calls.CallError) as exc:
        flash(f'Not called: {exc}', 'error')
    nxt = request.form.get('next') or ''
    return redirect(nxt if re.match(r'/(requests|calls|today)([?#]|$)', nxt) else url_for('console.requests_page') + f'#lead-{lead_id}')


@console_bp.route('/ai-calls')
@login_required
def ai_calls_page():
    from . import ai_calls
    cfg, rows = ai_calls.settings(), ai_calls.recent()
    try:
        names = {l['id']: l for l in load_leads(500) or []}
    except Exception:
        names = {}
    return render_template('console/ai_calls.html', cfg=cfg, missing=ai_calls.missing(cfg), rows=rows, names=names,
                           totals=ai_calls.totals(), outcomes=ai_calls.OUTCOMES, hours=list(range(ai_calls.EARLIEST, ai_calls.LATEST + 1)),
                           website=_leads_engine_or_none() is not None, ist=ai_calls.IST, has_key=bool(_env('SARVAM_API_KEY')),
                           inputs=ai_calls.INPUTS, outputs=ai_calls.OUTPUTS)


@console_bp.route('/ai-calls/<any(settings, test):action>', methods=['POST'])
@login_required
def ai_calls_action(action):
    from . import ai_calls
    f = request.form
    try:
        if action == 'settings':
            website = _leads_engine_or_none()
            was = ai_calls.settings()
            fresh = {k: f[k] for k in ('on', 'from', 'to', 'limit', *ai_calls.FIELDS) if k in f}
            cfg, copied = ai_calls.save(dict(was, **fresh), website)
            dropped = ai_calls.cancel_waiting() if was['on'] and not cfg['on'] else 0
            audit('ai_calls', None, 'on' if cfg['on'] else 'off')
            flash(('AI calls are on: new website requests get a call.' if cfg['on'] else 'Saved. AI calls are off: you call new requests yourself.')
                  + (f' {dropped} waiting call{"s" if dropped != 1 else ""} cancelled: please call them yourself.' if dropped else '')
                  + ('' if copied else ' The website could not be updated, so save again.'), 'ok' if copied else 'error')
        else:
            ai_calls.test_call(f.get('phone'), f.get('name'))
            audit('ai_calls_test')
            flash('Your phone should ring within a minute. Nothing you book in a test goes on the Schedule.', 'ok')
    except (ValueError, ai_calls.CallError) as exc:
        flash(str(exc), 'error')
    return redirect(url_for('console.ai_calls_page'))


@console_bp.route('/ai-calls/start', methods=['POST'])
def ai_calls_start():
    """Public: the website, as a request comes in. Its signed token says which one (once per request)."""
    from flask import jsonify
    from . import ai_calls, signup
    lead_id = signup.read_token(request.form.get('t', ''))
    lead = load_lead(lead_id) if lead_id else None
    if not lead:
        return jsonify({'ok': False}), 404
    done = ai_calls.start(lead, _leads_engine_or_none())
    if done != 'off':
        audit('ai_call', f'lead #{lead_id}', done[:200])
    return jsonify({'ok': done.startswith(('called', 'waiting')) and done != 'called already'})


@console_bp.route('/ai-calls/report', methods=['POST'])
def ai_calls_report():
    """Public: Sarvam, as a call ends. The signed reference we gave it with the call says which one; else 404."""
    from flask import jsonify
    from . import ai_calls
    done = ai_calls.finished(request.get_json(silent=True, force=True), load_lead)
    if done is None:
        abort(404)
    audit('ai_call_result', None, done)
    try:
        ai_calls.run_due(load_lead)                    # the next one waiting
    except Exception:
        current_app.logger.exception('Waiting AI calls not made')
    return jsonify({'ok': True, 'result': done})


def send_call_reminders(now=None):
    """Telegram, 30 to 45 minutes before each booked demo or call: who, when, their number and the link. Returns how many."""
    from . import followups, notify
    now, sent, rows = now or datetime.utcnow(), 0, None
    for a in followups.take_reminders(now):
        try:
            r = _lead_row(a['slug'])
            if r is None and not a['slug'].startswith('lead:'):
                if rows is None:
                    rows = _followup_trials()
                contact = rows[1].get(a['slug']) or {}
                own = next((t.get('company_name') for t in rows[0] if t['slug'] == a['slug']), '')
                r = {'contact': dict(contact, company=contact.get('company') or own), 'phone': contact.get('phone')}
        except Exception:                                  # a reminder without their details beats none
            db.session.rollback()
            current_app.logger.exception('Reminder: contact not read')
            r = None
        r = r or {'contact': {}, 'phone': ''}
        c, video = r['contact'], a['mode'] == 'video'
        minutes = max(1, round((a['at'] - now).total_seconds() / 60))
        ok = notify.send(
            f"⏰ In {minutes} minute{'' if minutes == 1 else 's'}: {c.get('company') or c.get('name') or a['slug']}",
            [f"{followups.when_text(a['at'])} · {followups.MODES.get(a['mode'], a['mode']).lower()}", c.get('name') if c.get('company') else '',
             a['link'] or ('Send them the video call link.' if video else ''), (a['note'] or '')[:300]],
            phone=r.get('phone') or '', console_path='/calls#schedule')
        if ok:
            sent += 1
        else:
            followups.untake_reminder(a['id'])
    return sent


@console_bp.route('/reminders/tick')
def reminders_tick():
    """Every 15 minutes in the day (Vercel Cron, Authorization: Bearer CRON_SECRET): Telegram reminders of booked demos and
    calls. Doesn't touch the database until Telegram is set up."""
    from flask import jsonify
    from . import notify
    secret = (os.environ.get('CRON_SECRET') or '').strip()
    if not secret or not hmac.compare_digest(request.headers.get('Authorization', ''), f'Bearer {secret}'):
        abort(404)
    return jsonify({'ok': True, 'sent': send_call_reminders() if notify.enabled() else 0})


@console_bp.route('/ai-calls/tick')
def ai_calls_tick():
    """Every half hour in the day (Vercel Cron, Authorization: Bearer CRON_SECRET): calls due now, from the night or for a
    second try. Doesn't touch the database until calling is set up."""
    from flask import jsonify
    from . import ai_calls
    secret = (os.environ.get('CRON_SECRET') or '').strip()
    if not secret or not hmac.compare_digest(request.headers.get('Authorization', ''), f'Bearer {secret}'):
        abort(404)
    if not _env('SARVAM_API_KEY'):
        return jsonify({'ok': True})
    done = ai_calls.run_due(load_lead)
    if done:
        audit('ai_calls_tick', None, str(done))
    return jsonify({'ok': True, 'done': done})


def _paid_plan(slug):
    """The plan this business has paid for (latest), or None."""
    from . import subscription
    subscription.ensure_table()
    with db.engine.connect() as conn:
        return conn.execute(text("SELECT plan FROM public.platform_payments WHERE slug = :s AND status = 'paid' "
                                 "ORDER BY paid_at DESC LIMIT 1"), {'s': slug}).scalar()


def _go_pay(slug, plan, lead, token, company=''):
    """Razorpay Checkout on the page for a business buying on the website, with the name, WhatsApp number and email
    from their request filled in (a payment link can't fill them in: Razorpay asks for them again there)."""
    from . import subscription
    from .marketing import normalise_phone
    from .plan import short
    # Every plan, monthly too, is one payment here (a month paid once); autopay is turned on later in the app
    business = company or lead.get('company_name') or ''
    try:
        row = subscription.create_order(slug, plan, business, paid_by='website', email=lead.get('email') or '',
                                        payer_name=lead.get('name') or '')
    except subscription.PaymentError as exc:
        current_app.logger.warning('Website plan order failed for %s: %s', slug, exc)
        audit('website_pay_failed', slug, str(exc)[:200])
        return render_template('console/start.html', ready=slug, base=tenancy.base_domain(), site=_site_url(), new=True,
                               plan=plan, pay_failed=True)
    phone = normalise_phone(lead.get('phone') or '')
    checkout = {'key_id': subscription._env('PLATFORM_RAZORPAY_KEY_ID'), 'order_id': row['order_id'],
                'amount': row['amount_paise'], 'description': f'QuoteRoom: {short(plan)}'[:255],
                'prefill': {k: v for k, v in (('name', (lead.get('name') or business)[:60]), ('email', lead.get('email') or ''),
                                              ('contact', '+' + phone if phone else '')) if v}}
    return render_template('console/start.html', ready=slug, base=tenancy.base_domain(), site=_site_url(), token=token,
                           plan=plan, price=row['amount_paise'] // 100,
                           pay_checkout=checkout)


@console_bp.route('/start/pay', methods=['POST'])
def start_pay():
    """Public: pay for the plan chosen on the website, for the app already made from this request."""
    from . import signup
    lead_id = signup.read_token(request.form.get('t', ''))
    plan = request.form.get('plan')
    lead = load_lead(lead_id) if lead_id else None
    slug = _signup(lead_id, lead) if lead else None
    if not slug or not signup.plan_ok(plan):
        abort(404)
    return _go_pay(slug, plan, lead, request.form.get('t', ''))


@console_bp.route('/start/subscribed', methods=['POST'])
def start_subscribed():
    """Public: Razorpay Checkout approved the monthly autopay on /start (first month paid). Recorded once: the
    webhook does the same if this never arrives."""
    from . import signup, subscription
    token = request.form.get('t', '')
    lead_id = signup.read_token(token)
    lead = load_lead(lead_id) if lead_id else None
    slug = _signup(lead_id, lead) if lead else None
    payment_id, sub_id = request.form.get('razorpay_payment_id', ''), request.form.get('razorpay_subscription_id', '')
    sub = subscription.get_subscription(sub_id)
    if not slug or not sub or sub['slug'] != slug or not subscription.verify_subscription_checkout(
            payment_id, sub_id, request.form.get('razorpay_signature', '')):
        return render_template('console/start.html', problem='We couldn\'t match this payment to your app. If you were '
                               'charged, message us on WhatsApp and we\'ll sort it out straight away.', site=_site_url()), 404
    amount = subscription.checkout_charge(sub, payment_id)
    try:
        if amount is not None:
            subscription.record_charge(sub, payment_id, amount, 'website')
        else:                                     # only the mandate check so far: the month comes with the charge
            subscription.set_autopay(slug, True)
    except Exception:
        current_app.logger.exception('Recording the website autopay failed (the webhook will retry)')
    audit('website_paid' if amount is not None else 'website_autopay_set', slug, sub['plan'])
    return render_template('console/start.html', ready=slug, base=tenancy.base_domain(), site=_site_url(), token=token,
                           plan=sub['plan'], price=subscription.prices()[sub['plan']], paid=sub['plan'], just_paid=True,
                           autopay_pending=amount is None)


@console_bp.route('/start/checkout-paid', methods=['POST'])
def start_checkout_paid():
    """Public: Razorpay Checkout on /start says the plan is paid. A valid signature adds the plan now (the webhook does
    the same if this never arrives; whichever comes first counts, once)."""
    from . import signup, subscription
    token = request.form.get('t', '')
    lead_id = signup.read_token(token)
    slug = _signup(lead_id, load_lead(lead_id)) if lead_id else None
    order_id, payment_id = request.form.get('razorpay_order_id', ''), request.form.get('razorpay_payment_id', '')
    row = subscription.get_by_order(order_id)
    if not slug or not row or row['slug'] != slug or not subscription.verify_checkout(
            order_id, payment_id, request.form.get('razorpay_signature', '')):
        return render_template('console/start.html', problem='We couldn\'t match this payment to your app. If you were '
                               'charged, message us on WhatsApp and we\'ll sort it out straight away.', site=_site_url()), 404
    try:
        subscription.settle(row, payment_id, 'website')
    except Exception:
        current_app.logger.exception('Recording the website payment failed (the webhook will retry)')
    audit('website_paid', slug, row['plan'])
    return render_template('console/start.html', ready=slug, base=tenancy.base_domain(), site=_site_url(), token=token,
                           plan=row['plan'], price=row['amount_paise'] // 100, paid=row['plan'], just_paid=True)


@console_bp.route('/start/paid')
def start_paid():
    """Public: Razorpay sends the payer back here from the payment link. A valid, paid callback adds the plan now
    (the webhook does the same if this page is never reached; whichever comes first counts, once)."""
    from . import signup, subscription
    token = request.args.get('t', '')
    lead_id = signup.read_token(token)
    slug = _signup(lead_id, load_lead(lead_id)) if lead_id else None
    row = subscription.get_by_order(request.args.get('razorpay_payment_link_id', ''))
    if not slug or not row or row['slug'] != slug:
        return render_template('console/start.html', problem='We couldn\'t match this payment to your app. If you were '
                               'charged, message us on WhatsApp and we\'ll sort it out straight away.', site=_site_url()), 404
    paid = (request.args.get('razorpay_payment_link_status') == 'paid' and subscription.verify_link_callback(request.args))
    if paid:
        try:
            subscription.settle(row, request.args.get('razorpay_payment_id', ''), 'callback')
        except Exception:
            current_app.logger.exception('Recording the website payment failed (the webhook will retry)')
        audit('website_paid', slug, row['plan'])
    return render_template('console/start.html', ready=slug, base=tenancy.base_domain(), site=_site_url(), token=token,
                           plan=row['plan'], price=row['amount_paise'] // 100, paid=row['plan'] if paid else _paid_plan(slug),
                           just_paid=paid)


@console_bp.route('/start/check')
def start_check():
    """Public: the web address this firm name gets (for the /start page as they type the name)."""
    from flask import jsonify
    from . import signup
    if not signup.read_token(request.args.get('t', '')):
        abort(404)
    slug = _free_address((request.args.get('company') or '').strip())
    return jsonify({'ok': bool(slug), 'slug': slug, 'address': f'{slug}.{tenancy.base_domain()}' if slug else ''})


# ── Payment links (the operator sends them on WhatsApp / email) ─────────────────────────────────────────────

@console_bp.route('/payments/link', methods=['POST'])
@login_required
def payment_link_create():
    """A payment link for a trial (to subscribe) or a customer (to renew), from their console page."""
    from . import subscription
    slug = request.form.get('slug', '')
    phone = re.sub(r'\D', '', request.form.get('phone', ''))[:15]
    try:
        pay = subscription.create_payment_link(slug, request.form.get('plan', ''), request.form.get('name', '').strip(),
                                               phone, request.form.get('email', '').strip(),
                                               payer_name=request.form.get('payer', '').strip() or contact_name(slug))
    except subscription.PaymentError as exc:
        flash(f'Could not make the payment link: {exc}', 'error')
        return redirect(request.referrer or url_for('console.payments'))
    audit('payment_link', slug, pay['plan'])
    return redirect(url_for('console.payment_link', payment_id=pay['id']))


@console_bp.route('/payments/<int:payment_id>/link')
@login_required
def payment_link(payment_id):
    from . import subscription
    row = subscription.get(payment_id)
    if not row or not row.get('link_url'):
        abort(404)
    message = subscription.link_message(row)
    return render_template('console/payment_link.html', row=row, message=message,
                           wa_url=_wa_link(row.get('phone') or '', message),
                           mail_ready=__import__('app.mailer', fromlist=['enabled']).enabled())


@console_bp.route('/payments/<int:payment_id>/proforma', methods=['POST'])
@login_required
def payment_proforma(payment_id):
    """A proforma invoice (PDF) for a payment link: for a customer who asks for an invoice before paying."""
    from flask import send_file
    from . import subscription
    row = subscription.get(payment_id)
    if not row:
        abort(404)
    bill_to = request.form.get('bill_to', '').strip()[:120]
    address = request.form.get('address', '').strip()[:400]
    buf = subscription.proforma_pdf(row, bill_to, address)
    audit('payment_proforma', row['slug'], subscription.proforma_no(row))
    return send_file(buf, mimetype='application/pdf', as_attachment=True,
                     download_name=f'QuoteRoom-proforma-{subscription.proforma_no(row)}.pdf')


@console_bp.route('/payments/<int:payment_id>/link/email', methods=['POST'])
@login_required
def payment_link_email(payment_id):
    from . import subscription
    row = subscription.get(payment_id)
    if not row or not row.get('link_url'):
        abort(404)
    to = request.form.get('email', '').strip()
    if subscription.email_link(row, to):
        audit('payment_link_email', row['slug'], to)
        flash(f'Payment link emailed to {to}.', 'ok')
    else:
        flash('Could not send the email (check the address, and the email settings: PLATFORM_SMTP_*).', 'error')
    return redirect(url_for('console.payment_link', payment_id=payment_id))
