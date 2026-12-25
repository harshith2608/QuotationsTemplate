"""The console's Today page (what needs doing, yesterday's numbers, the morning Telegram) and Sources (which ad or link
brings requests that become paying customers). Days and months are Indian ones."""
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from . import db, spends
from . import plan as plan_mod

IST = timedelta(hours=5, minutes=30)
TRIAL_DAYS, RENEW_DAYS, LINK_DAYS, QUIET_DAYS = 3, 15, 14, 14
MORNING_KEY = 'today_telegram'
MILESTONES_DDL = """CREATE TABLE IF NOT EXISTS public.console_milestones (
    slug      VARCHAR(40) PRIMARY KEY,          -- a trial: kept after it's deleted
    signed_in BOOLEAN NOT NULL DEFAULT FALSE,
    quoted    BOOLEAN NOT NULL DEFAULT FALSE)"""


def ist_date(dt):
    return (dt + IST).date() if dt else None


def payments():
    """Every payment received, with what's left after a refund ('net', ₹) and its Indian date."""
    from . import subscription
    subscription.ensure_table()
    with db.engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(
            "SELECT slug, plan, amount_paise, refunded_paise, paid_at, business_name, kind FROM public.platform_payments "
            "WHERE status = 'paid' ORDER BY paid_at")).mappings()]
    for r in rows:
        r['net'] = Decimal(r['amount_paise'] - (r['refunded_paise'] or 0)) / 100
        r['day'] = ist_date(r['paid_at'])
    return rows


def received_by_month(rows):
    out = {}
    for r in rows:
        if r['day']:
            m = spends.month_of(r['day'])
            out[m] = out.get(m, Decimal(0)) + r['net']
    return out


# ── Today ────────────────────────────────────────────────────────────────────

def _customer_rows():
    from . import customers
    return [c for c in customers.all_customers() if c['status'] == 'active']


def today_view():
    """{'groups': [(title, link endpoint, [{'text', 'sub', 'href'}])], 'yesterday': {...}, 'month': {...}, 'problems': []}.
    A part that can't be read is named in problems; the rest still shows."""
    from flask import has_request_context, url_for
    from . import console, followups, ops, subscription
    today = plan_mod.today()
    groups, problems = [], []

    def part(title, endpoint, build):
        try:
            rows = build()
        except Exception as exc:
            db.session.rollback()
            problems.append(f'{title}: {str(exc)[:120]}')
            return
        if rows:
            groups.append({'title': title, 'endpoint': endpoint, 'rows': rows})

    try:
        trials = [t for t in ops.list_trials() if t['status'] == 'active']
        contacts = console.trial_contacts(trials)
    except Exception as exc:
        db.session.rollback()
        trials, contacts = [], {}
        problems.append(f'Trials: {str(exc)[:120]}')
    try:
        customers = _customer_rows()
    except Exception as exc:
        customers = []
        problems.append(f'Customers: {str(exc)[:120]}')
    try:
        paid = payments()
    except Exception as exc:
        paid = []
        problems.append(f'Payments: {str(exc)[:120]}')
    try:
        leads = console.load_leads(5000)
    except Exception as exc:
        leads = None
        problems.append(f'Website requests: {str(exc)[:120]}')
    trial_page = lambda slug: url_for('console.trial_detail', slug=slug)
    customer_page = lambda slug: url_for('console.customer_detail', slug=slug)
    is_customer = {c['slug'] for c in customers}
    who = {c['slug']: c['name'] for c in customers}
    who.update({s: c.get('company') or c.get('name') or s for s, c in contacts.items()})
    page = lambda slug: customer_page(slug) if slug in is_customer else trial_page(slug) if slug in contacts else url_for('console.payments')

    def calls(later=False):
        out = []
        for a in followups.appointments(days=8):
            if not later and (a['missed'] or ist_date(a['at']) <= today) or later and not a['missed'] and ist_date(a['at']) > today:
                lead = console._lead_row(a['slug']) if a['slug'].startswith('lead:') else None
                name = ((lead['contact'].get('company') or lead['contact'].get('name')) if lead else None) or who.get(a['slug'], a['slug'])
                out.append({'text': name, 'sub': ('Missed: ' if a['missed'] else '') + followups.when_text(a['at']),
                            'href': url_for('console.calls_page') + '#schedule', 'bad': a['missed']})
        return out

    def requests():
        rows = [{'phone': c.get('phone'), 'contact': c} for c in contacts.values()]
        due, _ = console._due_requests(rows)
        if has_request_context():                      # (not for the morning message)
            console._with_ai_calls(due)
        return [{'text': l.get('company_name') or l['name'],
                 'sub': ('New, asked ' + console.ago(l['created_at'])) if l['view'] == 'new' else 'Call again today',
                 'href': url_for('console.requests_page', view='due') + f'#lead-{l["id"]}', 'lead_id': l['id'], 'ai': l.get('ai')} for l in due or []]

    def ending():
        marks = followups.marks()
        rows = [t for t in trials if t.get('status_obj') and t['status_obj'].is_trial and t['status_obj'].has_limit
                and 0 <= (t['status_obj'].ends_on - today).days <= TRIAL_DAYS
                and (marks.get(t['slug']) or {}).get('mark') != 'lost']
        rows.sort(key=lambda t: t['status_obj'].ends_on)
        return [{'text': who.get(t['slug'], t['slug']), 'href': trial_page(t['slug']),
                 'sub': f"{_day(t['status_obj'].ends_on, today)} · {(t.get('usage') or {}).get('quotations') or 0} quotations made"}
                for t in rows]

    def failed_autopay():
        return [{'text': a['business_name'] or a['slug'], 'href': page(a['slug']), 'bad': True,
                 'sub': 'Payment failed, Razorpay is retrying' if a['status'] == 'pending' else 'Stopped: payments failed'}
                for a in subscription.subscriptions() if a['status'] in ('pending', 'halted')]

    def renewals():
        auto = {a['slug'] for a in subscription.subscriptions() if a['status'] == 'active'}
        rows = [c for c in customers if c['ends_on'] and -30 <= (c['ends_on'] - today).days <= RENEW_DAYS and c['slug'] not in auto]
        rows.sort(key=lambda c: c['ends_on'])
        return [{'text': c['name'], 'sub': 'Plan ' + _day(c['ends_on'], today).replace('Ende', 'ende', 1).replace('Ends', 'ends', 1), 'href': customer_page(c['slug']),
                 'bad': c['ends_on'] < today} for c in rows]

    def unpaid_links():
        subscription.ensure_table()
        with db.engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT DISTINCT ON (l.slug) l.slug, l.business_name, l.amount_paise, l.created_at FROM public.platform_payments l "
                "WHERE l.status = 'created' AND l.link_url IS NOT NULL AND l.created_at > :since AND NOT EXISTS ("
                "SELECT 1 FROM public.platform_payments p WHERE p.slug = l.slug AND p.status = 'paid' AND "
                # (one recorded by hand is dated noon that day: when it was recorded counts)
                "(CASE WHEN p.kind = 'manual' THEN p.created_at ELSE p.paid_at END) > l.created_at) "
                'ORDER BY l.slug, l.created_at DESC'), {'since': datetime.utcnow() - timedelta(days=LINK_DAYS)}).mappings().all()
        from .numbers import inr
        return [{'text': r['business_name'] or r['slug'], 'href': page(r['slug']),
                 'sub': f"₹{inr(r['amount_paise'] / 100, 0)}, link made {console.ago(r['created_at'])}"
                        + (' (links stop working after 7 days)' if datetime.utcnow() - r['created_at'] > timedelta(days=7) else '')}
                for r in sorted(rows, key=lambda r: r['created_at'], reverse=True)]

    def quiet():
        out = []
        for r in console.load_usage()[0]:
            seen = (r['u'] or {}).get('last_seen_at')
            if r['kind'] == 'customer' and r['slug'] in is_customer and r['u'] and (
                    seen is None or datetime.utcnow() - seen > timedelta(days=QUIET_DAYS)):
                out.append({'text': r['name'] or r['slug'], 'href': customer_page(r['slug']),
                            'sub': 'Last used ' + console.ago(seen) if seen else 'Never signed in'})
        return out

    def not_read():
        return [{'text': spends.AUTO[s][0], 'sub': 'Could not be read: ' + why, 'href': url_for('console.spends_page'), 'bad': True}
                for s, why in spends.last_read()['status'].items() if why != 'ok']

    part('Calls booked', 'console.calls_page', calls)
    part('Requests to call', 'console.requests_page', requests)
    part('Autopay failed', 'console.payments', failed_autopay)
    part('Trials ending', 'console.dashboard', ending)
    part('Renewals due', 'console.customers_list', renewals)
    part('Payment links not paid', 'console.payments', unpaid_links)
    part('Customers gone quiet', 'console.usage_page', quiet)
    part('Spends not read', 'console.spends_page', not_read)

    month = spends.month_of(today)
    made = []
    try:
        with db.engine.connect() as conn:
            # (a deleted trial has left public.tenants; the request it was made for still remembers it)
            at = {r[0]: r[1] for r in conn.execute(text(
                "SELECT slug, updated_at FROM public.console_lead_links WHERE status = 'trial' AND slug IS NOT NULL"))}
            at.update({r[0]: r[1] for r in conn.execute(text("SELECT slug, created_at FROM public.tenants WHERE status <> 'spare'"))})
            made = [ist_date(d) for d in at.values()]
    except Exception as exc:
        problems.append(f'Trials made: {str(exc)[:120]}')

    def numbers(match):
        return {'requests': None if leads is None else sum(1 for l in leads if match(ist_date(l['created_at']))),
                'trials': sum(1 for d in made if d and match(d)),
                'received': sum((p['net'] for p in paid if p['day'] and match(p['day'])), Decimal(0)),
                'payments': sum(1 for p in paid if p['day'] and match(p['day']))}
    yesterday = numbers(lambda d: d == today - timedelta(days=1))
    this_month = numbers(lambda d: spends.month_of(d) == month)
    try:
        this_month['spent'] = spends.by_month([month])[month]['total']
    except Exception as exc:
        this_month['spent'] = None
        problems.append(f'Spends: {str(exc)[:120]}')
    try:
        coming = calls(later=True)                 # the next days' (on the page; the morning message has today's)
    except Exception:
        db.session.rollback()
        coming = []
    return {'groups': groups, 'coming': coming, 'problems': problems, 'yesterday': yesterday, 'month': this_month, 'today': today}


def _day(d, today):
    n = (d - today).days
    return ('Ends today' if n == 0 else 'Ends tomorrow' if n == 1 else f'Ends in {n} days ({d:%d %b})' if n > 0
            else f'Ended {-n} day{"" if n == -1 else "s"} ago')


def send_morning(force=False):
    """The Today page in short, to the owner's Telegram (daily job, when switched on). True if sent."""
    from . import notify, platform_switch
    from .numbers import inr
    if not force and platform_switch.console_value(MORNING_KEY, raw=True) != '1':
        return None
    v = today_view()
    y, m = v['yesterday'], v['month']
    lines = [f"Yesterday: {y['requests'] if y['requests'] is not None else '?'} requests, {y['trials']} trials, ₹{inr(y['received'], 0)} received",
             f"This month: ₹{inr(m['received'], 0)} received" + (f", ₹{inr(m['spent'], 0)} spent" if m['spent'] is not None else ''), ' ']
    for g in v['groups']:
        names = ', '.join(r['text'] for r in g['rows'][:4])
        lines.append(f"{g['title']}: {len(g['rows'])} ({names}{'…' if len(g['rows']) > 4 else ''})")
    if not v['groups']:
        lines.append('Nothing waiting for you.')
    if v['problems']:
        lines.append('Could not read: ' + ', '.join(p.split(':')[0] for p in v['problems']))
    return notify.send(f"Good morning · {v['today']:%a %d %b}", lines, console_path='/today')


# ── Sources ──────────────────────────────────────────────────────────────────

def parse_source(source):
    """'instagram · oct-launch · /interiors · buying 1y' → ('Instagram', 'oct-launch'). The website stores the ad's
    source, its campaign and the page, leaving out what's empty; the page always starts with '/'."""
    parts = [p.strip() for p in (source or '').split(' · ') if p.strip()]
    ad = []
    for p in parts:
        if p.startswith('/') or p.startswith('buying '):
            break
        ad.append(p)
    if not ad:
        return 'Website, no ad link', ''
    key = ad[0].lower()
    name = {'ig': 'Instagram', 'instagram': 'Instagram', 'fb': 'Facebook', 'facebook': 'Facebook', 'meta': 'Facebook',
            'google': 'Google', 'whatsapp': 'WhatsApp', 'wa': 'WhatsApp', 'youtube': 'YouTube'}.get(key, ad[0])
    return name, ad[1] if len(ad) > 1 else ''


META_SOURCES = ('Instagram', 'Facebook')


def save_milestones(seen):
    """Remember which trials signed in and made a quotation ({slug: (signed_in, quoted)}): a deleted trial's own data is
    gone, and the report still needs to know. Once true, always true."""
    with db.engine.begin() as conn:
        conn.execute(text(MILESTONES_DDL))
        have = {r[0]: (bool(r[1]), bool(r[2])) for r in conn.execute(text('SELECT slug, signed_in, quoted FROM public.console_milestones'))}
        for slug, (s, q) in seen.items():
            old = have.get(slug, (False, False))
            new = (old[0] or bool(s), old[1] or bool(q))
            if new != old:
                conn.execute(text('DELETE FROM public.console_milestones WHERE slug = :s'), {'s': slug})
                conn.execute(text('INSERT INTO public.console_milestones (slug, signed_in, quoted) VALUES (:s, :i, :q)'),
                             {'s': slug, 'i': new[0], 'q': new[1]})
            have[slug] = new
    return have


def trial_milestones(trials=None):
    from . import ops
    seen = {}
    for t in (trials if trials is not None else ops.list_trials()):
        u = t.get('usage')
        if u:
            seen[t['slug']] = (bool(u.get('last_login_at') or u.get('quotations')), bool(u.get('quotations')))
    return save_milestones(seen)


STEPS = ('requests', 'trials', 'signed_in', 'quoted', 'paid')


def sources(month=None):
    """Requests (made in `month`, or all) by where they came from, and how far each person got since. One person
    asking twice (the same phone) counts once, under their first request. None: requests aren't connected."""
    from . import console, customers
    leads = console.load_leads(20000)
    if leads is None:
        return None
    miles = trial_milestones()
    people = {}
    for l in sorted(leads, key=lambda l: l['created_at']):
        key = console._phone10(l.get('phone')) or f"lead{l['id']}"
        p = people.setdefault(key, {'at': l['created_at'], 'source': l.get('source'), 'slugs': set()})
        if l['link_status'] == 'trial' and l['link_slug']:
            p['slugs'].add(l['link_slug'])
    moved = {}
    for c in customers.all_customers(include_deleted=True):
        if c['source_trial']:
            moved.setdefault(c['source_trial'], set()).add(c['slug'])
    paid, all_paid = {}, payments()
    for r in all_paid:
        paid[r['slug']] = paid.get(r['slug'], Decimal(0)) + r['net']
    blank = lambda: dict({k: 0 for k in STEPS}, money=Decimal(0), campaigns={})
    rows, matched = {}, set()
    for p in people.values():
        slugs = p['slugs'] | {x for s in p['slugs'] for x in moved.get(s, ())}
        fresh = slugs - matched
        matched |= slugs                            # (one app linked to two people: its money counts once)
        if month and spends.month_of(ist_date(p['at'])) != month:
            continue
        name, campaign = parse_source(p['source'])
        money = sum((paid.get(s, Decimal(0)) for s in fresh), Decimal(0))
        got = {'requests': 1, 'trials': int(bool(slugs)), 'paid': int(money > 0)}
        got['quoted'] = int(got['paid'] or any(miles.get(s, (0, 0))[1] for s in slugs))
        got['signed_in'] = int(got['quoted'] or any(miles.get(s, (0, 0))[0] for s in slugs))
        row = rows.setdefault(name, blank())
        for target in (row, row['campaigns'].setdefault(campaign or 'No campaign name', blank())):
            for k in STEPS:
                target[k] += got[k]
            target['money'] += money
    order = lambda d: sorted(d.items(), key=lambda kv: (-kv[1]['requests'], kv[0]))
    total = blank()
    for r in rows.values():
        for k in STEPS + ('money',):
            total[k] += r[k]
        r['campaigns'] = order(r['campaigns'])
    others = {r['slug'] for r in all_paid} - matched
    meta = {k: sum(rows[s][k] for s in META_SOURCES if s in rows) for k in STEPS}
    return {'rows': order(rows), 'total': total, 'meta': meta,
            'other_customers': len([s for s in others if paid[s] > 0]), 'other_money': sum((paid[s] for s in others), Decimal(0))}
