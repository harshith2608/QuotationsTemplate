"""What QuoteRoom costs to run (console → Spends): ads, hosting, databases, AI, the domain…, month by month, next to the
money received.

Two kinds of rows:
- Items typed in (public.console_spend_items): once, every month or every year. A monthly one counts in each month from
  its start until it's stopped; when a month's bill was different, that month's own amount is kept in
  console_spend_bills (Neon, say, bills by use).
- Read automatically (public.console_spend_auto), by the daily job and Refresh now: Meta ads and Vercel.
    Meta ads: META_ADS_TOKEN (a token that can read the ad account: ads_read) and META_ADS_ACCOUNT (its number)
    Vercel:   VERCEL_TOKEN and VERCEL_TEAM_ID (the console has them already for making customers' apps)
  Only the money spent is read; nothing is ever changed there. Neon has no address that gives a bill's amount, so it's
  typed in.

Amounts stay in their own currency; dollars are turned into rupees at the rate set on the page. Meta's figure is before
GST: the GST % set on the page is added.
"""
import gzip
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from . import db

DDL = [
    """CREATE TABLE IF NOT EXISTS public.console_spend_items (
        id         SERIAL PRIMARY KEY,
        name       VARCHAR(80) NOT NULL,
        category   VARCHAR(20) NOT NULL,
        currency   VARCHAR(3) NOT NULL DEFAULT 'INR',
        amount     NUMERIC(12,2) NOT NULL,
        every      VARCHAR(6) NOT NULL DEFAULT 'once',      -- once / month / year
        starts_on  DATE NOT NULL,
        ends_on    DATE,                                    -- stopped: the last month it counts in
        note       VARCHAR(200),
        created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'))""",
    """CREATE TABLE IF NOT EXISTS public.console_spend_bills (
        item_id INTEGER NOT NULL,
        month   VARCHAR(7) NOT NULL,                        -- '2026-12'
        amount  NUMERIC(12,2) NOT NULL,
        PRIMARY KEY (item_id, month))""",
    """CREATE TABLE IF NOT EXISTS public.console_spend_auto (
        source   VARCHAR(10) NOT NULL,                      -- meta / vercel
        month    VARCHAR(7) NOT NULL,
        name     VARCHAR(120) NOT NULL,                     -- the campaign / the Vercel product
        currency VARCHAR(3) NOT NULL,
        amount   NUMERIC(14,4) NOT NULL,
        read_at  TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
        PRIMARY KEY (source, month, name))""",
]
CATEGORIES = {'ads': 'Ads', 'hosting': 'Hosting', 'database': 'Database', 'ai': 'AI', 'domain': 'Domain and email',
              'tools': 'Tools and apps', 'people': 'People', 'fees': 'Payment fees', 'other': 'Other'}
EVERY = {'month': 'Every month', 'year': 'Every year', 'once': 'Once'}
CURRENCIES = {'INR': '₹', 'USD': '$'}
AUTO = {'meta': ('Meta ads', 'ads'), 'vercel': ('Vercel', 'hosting')}
# Quick fills on the form: (name, category, currency, every)
IDEAS = [('Neon database', 'database', 'USD', 'month'), ('Vercel Pro', 'hosting', 'USD', 'month'),
         ('Claude API (AI features)', 'ai', 'USD', 'month'), ('Claude subscription', 'tools', 'USD', 'month'),
         ('Domain name', 'domain', 'INR', 'year'), ('Email', 'domain', 'INR', 'month'),
         ('Razorpay fees', 'fees', 'INR', 'month'), ('Business phone', 'tools', 'INR', 'month'),
         ('Google Ads', 'ads', 'INR', 'month'), ('Salary or commission', 'people', 'INR', 'month')]
RATE_KEY, GST_KEY, ERRORS_KEY = 'spend_usd_rate', 'spend_meta_gst', 'spend_auto_status'
DEFAULT_RATE, DEFAULT_GST = Decimal('90'), Decimal('18')
META_API = 'https://graph.facebook.com/v26.0'
VERCEL_API = 'https://api.vercel.com/v1/billing/charges'

_ready = False


def _env(name):
    return (os.environ.get(name) or '').strip()


def ensure_tables():
    global _ready
    if not _ready:
        with db.engine.begin() as conn:
            for ddl in DDL:
                conn.execute(text(ddl))
        _ready = True


# ── Months ───────────────────────────────────────────────────────────────────

def month_of(d):
    return d.strftime('%Y-%m')


def month_start(month):
    return datetime.strptime(month + '-01', '%Y-%m-%d').date()


def add_months(month, n):
    y, m = int(month[:4]), int(month[5:7]) - 1 + n
    return f'{y + m // 12:04d}-{m % 12 + 1:02d}'


def last_months(n, today):
    """['2026-12', '2026-11', …]: this month first."""
    return [add_months(month_of(today), -i) for i in range(n)]


def clean_month(value, today):
    try:
        return month_of(month_start((value or '')[:7]))
    except ValueError:
        return month_of(today)


# ── Settings ─────────────────────────────────────────────────────────────────

def _number(key, default):
    from . import platform_switch
    try:
        return Decimal(platform_switch.console_value(key, raw=True) or '')
    except InvalidOperation:
        return default


def settings():
    return {'rate': _number(RATE_KEY, DEFAULT_RATE), 'gst': _number(GST_KEY, DEFAULT_GST)}


def save_settings(form):
    from . import platform_switch
    rate = _amount(form.get('rate'), 'The dollar rate')
    if not 1 <= rate <= 1000:
        raise ValueError('The dollar rate should be the rupees for one dollar, like 90.')
    gst = _amount(form.get('gst') or '0', 'The GST %', zero=True)
    if gst > 50:
        raise ValueError('The GST % should be 0 to 50.')
    platform_switch.set_value(RATE_KEY, str(rate))
    platform_switch.set_value(GST_KEY, str(gst))


def _amount(value, label='The amount', zero=False):
    try:
        n = Decimal((value or '').replace(',', '').replace('₹', '').replace('$', '').strip())
        if not n.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        raise ValueError(f'{label} should be a number.')
    if n < 0 or (n == 0 and not zero):
        raise ValueError(f'{label} should be more than 0.')
    if n >= 10 ** 9:
        raise ValueError(f'{label} is too large.')
    return n.quantize(Decimal('0.01'))


# ── Items typed in ───────────────────────────────────────────────────────────

def items():
    ensure_tables()
    with db.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            'SELECT * FROM public.console_spend_items ORDER BY ends_on IS NOT NULL, name, id')).mappings()]


def get(item_id):
    return next((i for i in items() if i['id'] == item_id), None)


def add_item(form, today):
    """Adds the form's spend. Returns its name; ValueError with what to correct."""
    ensure_tables()
    name = ' '.join((form.get('name') or '').split())[:80]
    if not name:
        raise ValueError('Enter what it was for.')
    category = form.get('category') if form.get('category') in CATEGORIES else 'other'
    currency = form.get('currency') if form.get('currency') in CURRENCIES else 'INR'
    every = form.get('every') if form.get('every') in EVERY else 'once'
    amount = _amount(form.get('amount'))
    try:
        starts = date.fromisoformat(form.get('starts_on') or today.isoformat())
    except ValueError:
        raise ValueError('Choose the date it was paid.')
    with db.engine.begin() as conn:
        conn.execute(text('INSERT INTO public.console_spend_items (name, category, currency, amount, every, starts_on, note) '
                          'VALUES (:n, :c, :cur, :a, :e, :s, :note)'),
                     {'n': name, 'c': category, 'cur': currency, 'a': amount, 'e': every, 's': starts,
                      'note': ' '.join((form.get('note') or '').split())[:200] or None})
    return name


def set_bill(item, month, value):
    """What this month's bill really was; empty: back to the usual amount."""
    with db.engine.begin() as conn:
        amount = _amount(value, zero=True) if (value or '').strip() else None
        conn.execute(text('DELETE FROM public.console_spend_bills WHERE item_id = :i AND month = :m'),
                     {'i': item['id'], 'm': month})
        if amount is not None and amount != item['amount']:
            conn.execute(text('INSERT INTO public.console_spend_bills (item_id, month, amount) VALUES (:i, :m, :a)'),
                         {'i': item['id'], 'm': month, 'a': amount})


def stop(item_id, today):
    """No longer paid: this month is the last it counts in."""
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.console_spend_items SET ends_on = :d WHERE id = :i'), {'d': today, 'i': item_id})


def resume(item_id):
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.console_spend_items SET ends_on = NULL WHERE id = :i'), {'i': item_id})


def delete(item_id):
    with db.engine.begin() as conn:
        conn.execute(text('DELETE FROM public.console_spend_bills WHERE item_id = :i'), {'i': item_id})
        conn.execute(text('DELETE FROM public.console_spend_items WHERE id = :i'), {'i': item_id})


def counts_in(item, month):
    """Does this item have a bill in `month`?"""
    first = month_of(item['starts_on'])
    if item['every'] == 'once':
        return month == first
    if month < first or (item['ends_on'] and month > month_of(item['ends_on'])):
        return False
    return item['every'] == 'month' or month[5:] == first[5:]


# ── The months, with everything in rupees ────────────────────────────────────

def by_month(months):
    """{month: {'rows': [...], 'total': ₹, 'categories': [(label, ₹)], 'ads': ₹}}, amounts in whole paise (Decimal ₹)."""
    ensure_tables()
    conf = settings()
    with db.engine.connect() as conn:
        bills = {(r[0], r[1]): r[2] for r in conn.execute(text('SELECT item_id, month, amount FROM public.console_spend_bills'))}
        auto = conn.execute(text('SELECT source, month, SUM(amount) AS amount, currency FROM public.console_spend_auto '
                                 'GROUP BY source, month, currency')).mappings().all()
    every = items()
    out = {}
    for m in months:
        rows = []
        for a in auto:
            if a['month'] == m:
                label, cat = AUTO[a['source']]
                amount = Decimal(a['amount'])
                rows.append({'name': label, 'category': cat, 'currency': a['currency'], 'amount': amount, 'auto': a['source'],
                             'item': None, 'inr': rupees(amount, a['currency'], conf, a['source'])})
        for i in every:
            if counts_in(i, m):
                own = bills.get((i['id'], m))
                amount = own if own is not None else i['amount']
                rows.append({'name': i['name'], 'category': i['category'], 'currency': i['currency'], 'amount': amount,
                             'auto': '', 'item': i, 'own': own is not None, 'inr': rupees(amount, i['currency'], conf)})
        rows.sort(key=lambda r: -r['inr'])
        cats = {}
        for r in rows:
            cats[r['category']] = cats.get(r['category'], 0) + r['inr']
        out[m] = {'rows': rows, 'total': sum((r['inr'] for r in rows), Decimal(0)),
                  'categories': sorted(((CATEGORIES.get(k, k), v) for k, v in cats.items()), key=lambda x: -x[1]),
                  'ads': cats.get('ads', Decimal(0)),
                  'meta': sum((r['inr'] for r in rows if r['auto'] == 'meta' or (
                      r['category'] == 'ads' and any(w in r['name'].lower() for w in ('meta', 'facebook', 'instagram')))), Decimal(0))}
    return out


def rupees(amount, currency, conf, source=''):
    n = Decimal(amount) * (conf['rate'] if currency == 'USD' else 1)
    if source == 'meta':
        n *= 1 + conf['gst'] / 100
    return n.quantize(Decimal('0.01'))


def auto_detail(month):
    """{source: [(name, currency, amount)]} for the month: each campaign / Vercel product."""
    ensure_tables()
    out = {}
    with db.engine.connect() as conn:
        for r in conn.execute(text('SELECT source, name, currency, amount FROM public.console_spend_auto '
                                   'WHERE month = :m AND amount <> 0 ORDER BY amount DESC'), {'m': month}):
            out.setdefault(r[0], []).append((r[1], r[2], r[3]))
    return out


# ── Read automatically ───────────────────────────────────────────────────────

def connected():
    return {'meta': bool(_env('META_ADS_TOKEN') and _env('META_ADS_ACCOUNT')), 'vercel': bool(_env('VERCEL_TOKEN'))}


def _get(url, headers):
    req = urllib.request.Request(url, headers=dict(headers, **{'Accept-Encoding': 'gzip'}))
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw = r.read()
            return (gzip.decompress(raw) if r.headers.get('Content-Encoding') == 'gzip' else raw).decode()
    except urllib.error.HTTPError as exc:            # never the address: only what they answered
        try:
            err = json.loads(exc.read()).get('error') or {}
            why = err.get('message') or err.get('code') or ''
        except Exception:
            why = ''
        raise ValueError(f'HTTP {exc.code} {why}'.strip()[:200]) from None
    except urllib.error.URLError as exc:
        raise ValueError(f'not reachable ({exc.reason})'[:200]) from None


def read_meta(first, today):
    """[(month, campaign, currency, amount)] since the first day of `first`."""
    account = _env('META_ADS_ACCOUNT').removeprefix('act_')
    if not account.isdigit():
        raise ValueError('META_ADS_ACCOUNT should be the ad account number.')
    query = {'fields': 'campaign_name,spend,account_currency', 'level': 'campaign', 'time_increment': 'monthly', 'limit': 500,
             'time_range': json.dumps({'since': month_start(first).isoformat(), 'until': today.isoformat()})}
    base = f'{META_API}/act_{account}/insights'
    out, after = [], None
    for _ in range(20):
        page = json.loads(_get(base + '?' + urllib.parse.urlencode(dict(query, **({'after': after} if after else {}))),
                               {'Authorization': 'Bearer ' + _env('META_ADS_TOKEN')}))
        out += [(r['date_start'][:7], r.get('campaign_name') or 'Campaign', r.get('account_currency') or 'INR',
                 Decimal(str(r.get('spend') or 0))) for r in page.get('data') or []]
        paging = page.get('paging') or {}
        after = (paging.get('cursors') or {}).get('after') if paging.get('next') else None
        if not after:
            return out
    raise ValueError('too many pages')


def read_vercel(first, today):
    """[(month, product, 'USD', amount)] since the first day of `first`. One JSON line per charge and day."""
    query = {'from': month_start(first).isoformat() + 'T00:00:00.000Z',
             'to': (today + timedelta(days=1)).isoformat() + 'T00:00:00.000Z'}
    if _env('VERCEL_TEAM_ID'):
        query['teamId'] = _env('VERCEL_TEAM_ID')
    out = []
    for line in _get(VERCEL_API + '?' + urllib.parse.urlencode(query), {'Authorization': 'Bearer ' + _env('VERCEL_TOKEN')}).splitlines():
        if line.strip():
            r = json.loads(line)
            # A day starts at midnight in Los Angeles (7 or 8 am UTC): its UTC date is that day
            out.append((r['ChargePeriodStart'][:7], r.get('ServiceName') or r.get('ChargeDescription') or 'Vercel',
                        r.get('BillingCurrency') or 'USD', Decimal(str(r.get('BilledCost') or 0))))
    return [r for r in out if r[0] >= first]


READERS = {'meta': read_meta, 'vercel': read_vercel}


def refresh(today):
    """Read what's connected: the last 12 months the first time, then this month and the one before. A source that
    fails keeps what was read before. {'meta': 'ok' or why not}; kept for the page."""
    from . import platform_switch
    ensure_tables()
    status = {}
    for source, on in connected().items():
        if not on:
            continue
        try:
            with db.engine.connect() as conn:
                seen = conn.execute(text('SELECT 1 FROM public.console_spend_auto WHERE source = :s LIMIT 1'), {'s': source}).scalar()
            first = add_months(month_of(today), -1 if seen else -11)
            sums = {}
            for month, name, currency, amount in READERS[source](first, today):
                key = (month, name[:120])
                sums[key] = (currency[:3], sums.get(key, ('', Decimal(0)))[1] + amount)
            with db.engine.begin() as conn:
                conn.execute(text('DELETE FROM public.console_spend_auto WHERE source = :s AND month >= :m'), {'s': source, 'm': first})
                for (month, name), (currency, amount) in sums.items():
                    conn.execute(text('INSERT INTO public.console_spend_auto (source, month, name, currency, amount) '
                                      'VALUES (:s, :m, :n, :c, :a)'),
                                 {'s': source, 'm': month, 'n': name, 'c': currency, 'a': amount})
            status[source] = 'ok'
        except Exception as exc:
            status[source] = str(exc)[:200] or type(exc).__name__
    platform_switch.set_value(ERRORS_KEY, json.dumps({'at': datetime.utcnow().replace(microsecond=0).isoformat(), 'status': status}))
    return status


def last_read():
    """{'at': datetime or None, 'status': {source: 'ok' / why not}}"""
    from . import platform_switch
    try:
        d = json.loads(platform_switch.console_value(ERRORS_KEY, raw=True) or '{}')
        return {'at': datetime.fromisoformat(d['at']) if d.get('at') else None, 'status': d.get('status') or {}}
    except (ValueError, TypeError):
        return {'at': None, 'status': {}}
