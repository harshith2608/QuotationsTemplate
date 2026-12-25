"""AI calls: an AI assistant (Sarvam Voice Agents, sarvam.ai) phones each new website request within a minute or two, says
what QuoteRoom is, and agrees a time for a demo from our free times. Off until switched on in the console (AI calls).

    1. The website takes the request as before and, when the switch is on, tells the console (ask_console → the console's
       public /ai-calls/start, with the request's signed token: no name or number in it).
    2. The console puts it in the queue (start) and calls at once, or the next morning when it's outside our hours: once
       per request, up to the limit set for the trial run, never the same number twice within a week.
    3. Our free times are given to the agent with the call (free_times). It offers those and nothing else.
    4. When the call ends Sarvam tells the console (finished): the time agreed is booked in the Schedule if it's still
       free, and the result goes on the request (console → Requests) and to Telegram. No answer: two more tries.

We can also have it call one request ourselves (call_now: the AI call button on Sales calls, Requests and Today), with the
switch on or off; those don't count towards the trial run's limit.

Sarvam makes one call at a time and tries once, so the queue is ours: rows with status 'waiting' and a due_at. run_due
makes the calls that are due; it runs when a request comes in, when a call ends and every half hour (vercel.json →
/ai-calls/tick). What the agent says is kept in Sarvam (a copy: docs/ai_calls_agent.txt); it needs our INPUTS and OUTPUTS.

    Console:  SARVAM_API_KEY; the agent's IDs and the number it calls from are typed on the console page (FIELDS)
    Both:     SIGNUP_SECRET (and SIGNUP_URL on the website), already used by the set-up links
Kept in the console's database: public.ai_calls (one row per request called; the phone number only as a keyed hash).
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from sqlalchemy import text

from . import db

API = 'https://apps.sarvam.ai/api/outbounds/v1'
KEY = 'ai_calls'                        # the console's settings (JSON); the website's own copy is '1' / '0'
BY = 'AI call'                          # who, in a request's notes
IST = timedelta(hours=5, minutes=30)
DEFAULTS = {'on': False, 'from': 10, 'to': 20, 'limit': 25}
EARLIEST, LATEST = 9, 21                # calls to businesses in India: 9 am to 9 pm
RETRIES = [30, 120]                     # minutes after an unanswered call
REPEAT_DAYS = 7
AT_ONCE = 1                             # one call at a time (the owner's choice): the next goes out when it ends
LOST_MINUTES = 15                       # no word from Sarvam this long after calling (5 minutes at most): it's ours to call
FIELDS = {'org': 'Organisation ID', 'workspace': 'Workspace ID', 'agent': 'Agent ID', 'version': 'Agent version',
          'connection': 'Connection ID', 'number': 'Number it calls from'}
INPUTS = ('first_name', 'company', 'business', 'city', 'preferred_time', 'today', 'free_times', 'price_line')
OUTPUTS = ('outcome', 'demo_time', 'call_back_time', 'makes_quotes_in', 'notes')

DDL = [
    """CREATE TABLE IF NOT EXISTS public.ai_calls (
        id           SERIAL PRIMARY KEY,
        ref          VARCHAR(24) NOT NULL UNIQUE,          -- the call's own reference, echoed back by Sarvam
        lead_id      INTEGER,                              -- the website request; NULL: a test call
        phone_hash   VARCHAR(64) NOT NULL,
        execution_id VARCHAR(80),                          -- Sarvam's attempt_id (the latest try)
        status       VARCHAR(20) NOT NULL DEFAULT 'waiting',   -- waiting (for due_at) | calling | noting | done
        tries        INTEGER NOT NULL DEFAULT 0,
        started_at   TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
        due_at       TIMESTAMP,                            -- when it is to go out; once calling: when it did
        finished_at  TIMESTAMP,
        outcome      VARCHAR(20),                          -- OUTCOMES
        seconds      INTEGER,
        summary      TEXT,
        appointment  INTEGER,                              -- the demo booked from it
        booked_for   TIMESTAMP,                            -- UTC
        wanted       TEXT)""",
    'ALTER TABLE public.ai_calls ADD COLUMN IF NOT EXISTS by_hand BOOLEAN NOT NULL DEFAULT false',     # our button (call_now)
    'CREATE UNIQUE INDEX IF NOT EXISTS ai_calls_lead ON public.ai_calls (lead_id) WHERE lead_id IS NOT NULL',
    'CREATE INDEX IF NOT EXISTS ai_calls_phone ON public.ai_calls (phone_hash, started_at)',
]

OUTCOMES = {'demo': 'Demo booked', 'interested': 'Wants a demo, time not fixed', 'callback': 'Asked to be called later',
            'person': 'Wants to talk to a person', 'not_interested': 'Not interested', 'wrong_number': 'Wrong number',
            'stop': 'Asked us not to call', 'no_answer': 'No answer', 'talked': 'Talked', 'failed': "Couldn't call",
            'cancelled': 'Cancelled'}
# What the agent's own answer after the call (its "outcome" variable) means here
ANSWERS = {'demo_booked': 'demo', 'call_later': 'callback', 'wants_person': 'person', 'not_interested': 'not_interested',
           'wrong_number': 'wrong_number', 'do_not_call': 'stop'}


class CallError(Exception):
    """The call could not be started; the message says why, in plain words."""


def _env(name):
    return (os.environ.get(name) or '').strip()


def missing(cfg=None):
    """What is still to add before it can call, in words."""
    cfg = cfg or settings()
    return [f'{k} (in Vercel)' for k in ('SARVAM_API_KEY', 'SIGNUP_SECRET') if not _env(k)] \
        + [label for k, label in FIELDS.items() if not cfg.get(k)]


_ready = False


def ensure_tables():
    global _ready
    if not _ready:
        with db.engine.begin() as conn:
            for ddl in DDL:
                conn.execute(text(ddl))
        _ready = True


# ── Settings ────────────────────────────────────────────────────────────────────────────────────────────────

def _whole(value, default, low, high):
    try:
        return min(max(int(value), low), high)
    except (TypeError, ValueError):
        return default


def clean(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = {'on': raw.get('on') in (True, '1', 'on'), 'from': _whole(raw.get('from'), DEFAULTS['from'], EARLIEST, LATEST - 1),
           'to': _whole(raw.get('to'), DEFAULTS['to'], EARLIEST + 1, LATEST),
           'limit': _whole(raw.get('limit'), DEFAULTS['limit'], 1, 100000)}
    for k in ('org', 'workspace', 'agent', 'connection'):
        out[k] = re.sub(r'[^\w.:-]', '', str(raw.get(k) or ''))[:120]
    out['version'] = _whole(raw.get('version'), 0, 0, 100000)
    digits = re.sub(r'\D', '', str(raw.get('number') or ''))
    digits = digits[2:] if len(digits) == 12 and digits.startswith('91') else digits.lstrip('0')
    out['number'] = f'+91{digits}' if len(digits) == 10 else ''
    if out['to'] <= out['from']:
        out['from'], out['to'] = DEFAULTS['from'], DEFAULTS['to']
    return out


def settings():
    from . import platform_switch
    try:
        return clean(json.loads(platform_switch.console_value(KEY, raw=True) or '{}'))
    except Exception:
        return clean(DEFAULTS)


def save(raw, website=None):
    """Save the settings, and the switch's copy in the website's database. Returns (settings, website updated?)."""
    from . import platform_switch
    cfg = clean(raw)
    if cfg['on'] and missing(cfg):
        raise ValueError('Still to add before switching it on: ' + ', '.join(missing(cfg)) + '.')
    if cfg['on'] and used() >= cfg['limit']:
        raise ValueError(f'{used()} requests have been called already. Type a higher number to stop after, then switch it on.')
    platform_switch.set_value(KEY, json.dumps(cfg))
    if website is None:
        return cfg, False
    try:
        with website.begin() as conn:
            conn.execute(text('DELETE FROM app_settings WHERE key = :k'), {'k': KEY})
            conn.execute(text('INSERT INTO app_settings (key, value) VALUES (:k, :v)'), {'k': KEY, 'v': '1' if cfg['on'] else '0'})
    except Exception:
        return cfg, False
    return cfg, True


# ── The website's side ──────────────────────────────────────────────────────────────────────────────────────

def website_on():
    """On the website: new requests get the AI's call (and the form and the privacy policy say so)."""
    from .models import AppSetting
    try:
        return AppSetting.get(KEY) == '1' and bool(_env('SIGNUP_URL')) and bool(_env('SIGNUP_SECRET'))
    except Exception:
        return False


def ask_console(lead_id):
    """Tell the console to have this request called. Never raises: the Telegram alert has gone out either way."""
    from . import signup
    body = urllib.parse.urlencode({'t': signup.make_token(lead_id)}).encode()
    try:
        with urllib.request.urlopen(f'{_env("SIGNUP_URL").rstrip("/")}/ai-calls/start', data=body, timeout=20) as r:
            return bool(json.loads(r.read()).get('ok'))
    except Exception as exc:
        try:
            from flask import current_app
            current_app.logger.warning('AI call not asked for: %s', exc)
        except Exception:
            pass
        return False


# ── Starting a call ─────────────────────────────────────────────────────────────────────────────────────────

def _sarvam(path, payload, timeout=15):
    req = urllib.request.Request(API + path, data=json.dumps(payload).encode(), method='POST',
                                 headers={'X-API-Key': _env('SARVAM_API_KEY'), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            found = json.loads(r.read() or b'{}')
            return found if isinstance(found, dict) else {}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise CallError("Sarvam didn't accept the key. Check SARVAM_API_KEY on the console in Vercel.")
        try:
            found = json.loads(exc.read())
            said = found.get('detail') or found.get('message') or found.get('error') or ''
            said = '; '.join(f'{(d.get("loc") or [""])[-1]}: {d.get("msg")}' for d in said) if isinstance(said, list) else str(said)
        except Exception:
            said = ''
        raise CallError(f'Sarvam said: {said}'[:200] if said else f'Sarvam refused the call (error {exc.code}).')
    except (OSError, ValueError):
        raise CallError("Sarvam didn't answer.")


def _sign(what):
    return hmac.new(_env('SIGNUP_SECRET').encode(), f'ai-calls:{what}'.encode(), hashlib.sha256).hexdigest()


def _hash(phone):
    return _sign('phone:' + re.sub(r'\D', '', phone or '')[-10:])


def call_at(cfg, when=None):
    """This moment (UTC; now when not given) if it's inside our calling hours, else the next time they start (UTC)."""
    when = when or datetime.utcnow()
    t = when + IST
    if cfg['from'] <= t.hour < cfg['to']:
        return when
    day = t.date() + timedelta(days=0 if t.hour < cfg['from'] else 1)
    return datetime(day.year, day.month, day.day, cfg['from']) - IST


def price_line():
    """What the AI may say about prices: the lowest monthly price in the console's Pricing, or just where to look."""
    from . import pricing
    try:
        data = pricing.load()
        lowest = min(pricing.prices(data)[k] for k in pricing.offered(data) if pricing.is_monthly(k))
        return f'plans start at {int(lowest)} rupees a month'
    except Exception:
        return 'all the prices are on our website, quote-room.co.in'


PARTS = {'morning': (0, 12), 'afternoon': (12, 16), 'evening': (16, 24)}


def _flat(slots):
    return [datetime.strptime(v, '%Y-%m-%dT%H:%M') for _, free in slots for v, _ in free]


def say_time(t):
    """'4 in the afternoon', '11:30 in the morning': as the agent should say it, in any language."""
    if (t.hour, t.minute) == (12, 0):
        return '12 noon'
    part = 'morning' if t.hour < 12 else 'afternoon' if t.hour < 16 or (t.hour, t.minute) == (16, 0) else 'evening'
    return f'{t.strftime("%-I:%M") if t.minute else t.strftime("%-I")} in the {part}'


def free_times(slots, wanted, days=5, each=4):
    """Our free times in words, for the agent: the next few days, a few times spread over each, and the day and part of
    the day they chose on the form first."""
    by_day = {}
    for t in _flat(slots):
        by_day.setdefault(t.date(), []).append(t)
    m = re.fullmatch(r'\w{3} (\d{1,2} \w{3}), (\w+)', wanted or '')
    chosen = next((d for d in by_day if m and d.strftime('%-d %b') == m.group(1)), None)
    order = ([chosen] if chosen else []) + [d for d in by_day if d != chosen]
    out = []
    for d in order[:days]:
        times = by_day[d]
        if d == chosen and m.group(2) in PARTS:
            low, high = PARTS[m.group(2)]
            times = [t for t in times if low <= t.hour < high] or times
        step = (len(times) - 1) / (each - 1) if len(times) > each else 1
        times = [times[round(i * step)] for i in range(min(each, len(times)))]
        said = [say_time(t) for t in times]
        out.append(f'{d.strftime("%A %-d %B")} at ' + (', '.join(said[:-1]) + ' or ' + said[-1] if len(said) > 1 else said[0]))
    return '; '.join(out) or 'none just now, so ask which day and time they prefer and say our team will confirm it on WhatsApp'


def _values(lead, now=None):
    """The agent's input variables for this call (INPUTS)."""
    from . import callbook
    from .marketing import BUSINESS_TYPES
    kind = lead.get('business_other') if lead.get('business_type') == 'other' else BUSINESS_TYPES.get(lead.get('business_type'))
    return {'first_name': (lead.get('name') or '').split(' ')[0] or 'there', 'company': lead.get('company_name') or 'not given',
            'business': kind or 'not given', 'city': lead.get('city') or 'not given',
            'preferred_time': lead.get('call_time') or 'not given',
            'today': ((now or datetime.utcnow()) + IST).strftime('%A %-d %B %Y'),
            'free_times': free_times(callbook.slots(), lead.get('call_time')), 'price_line': price_line()}


def _place(row, lead, cfg):
    """Ask Sarvam to phone them now (row: already marked as calling). Raises CallError (the row says so too)."""
    what = f'{row["ref"]}:{row["tries"]}'
    body = {'app_config': {'app_id': cfg['agent'], 'app_version': cfg['version'],
                           'connection_config': {'connection_id': cfg['connection'], 'agent_phone_number': cfg['number']},
                           'agent_variables': _values(lead)},
            'user_config': {'user_phone_number': '+' + lead['phone']},
            'webhook_config': {'url': f'{_base()}/ai-calls/report', 'metadata': {'call': what, 'sign': _sign(what)}}}
    try:
        quote = lambda k: urllib.parse.quote(cfg[k], safe='')
        attempt = str(_sarvam(f'/orgs/{quote("org")}/workspaces/{quote("workspace")}/outbounds', body).get('attempt_id') or '')
        if not attempt:
            raise CallError("Sarvam didn't start the call.")
    except CallError as exc:
        _set(row['id'], status='done', outcome='failed', summary=str(exc), finished_at=datetime.utcnow())
        raise
    _set(row['id'], execution_id=attempt[:80])


def _base():
    from flask import has_request_context, request
    return (_env('CONSOLE_URL') or (request.url_root if has_request_context() else '')).rstrip('/')


def _set(row_id, **fields):
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.ai_calls SET ' + ', '.join(f'{k} = :{k}' for k in fields) + ' WHERE id = :i'),
                     dict(fields, i=row_id))


def used():
    """Requests it has called by itself so far, in all (calls that couldn't start don't count)."""
    ensure_tables()
    with db.engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM public.ai_calls WHERE lead_id IS NOT NULL AND NOT by_hand "
                                 "AND outcome IS DISTINCT FROM 'failed'")).scalar()


def _who(lead):
    return lead.get('company_name') or lead.get('name') or 'a request'


def _tell_failed(lead, lead_id, why):
    from . import notify
    notify.send(f"⚠️ The AI couldn't call {_who(lead)}", [why, 'Please call them yourself.'], phone=lead.get('phone') or '',
                console_path=f'/requests?view=all#lead-{lead_id}')


def start(lead, website=None):
    """Have this website request (console.load_lead) called. Returns what happened, for the log: 'called',
    'waiting …', or why not. Once per request, whatever happens."""
    from . import notify
    cfg = settings()
    if not cfg['on'] or missing(cfg):
        return 'off'
    if not re.fullmatch(r'91[6-9]\d{9}', lead.get('phone') or ''):
        return 'not an Indian mobile'
    if used() >= cfg['limit']:
        return 'limit reached'
    hashed, due = _hash(lead['phone']), call_at(cfg)
    with db.engine.begin() as conn:
        again = conn.execute(text('SELECT 1 FROM public.ai_calls WHERE phone_hash = :h AND lead_id IS NOT NULL '
                                  "AND (outcome = 'stop' OR started_at > :since)"),
                             {'h': hashed, 'since': datetime.utcnow() - timedelta(days=REPEAT_DAYS)}).first()
        if again:
            return 'called already'
        row_id = conn.execute(text("INSERT INTO public.ai_calls (ref, lead_id, phone_hash, wanted, due_at, status) "
                                   "VALUES (:r, :l, :h, :w, :d, 'waiting') ON CONFLICT DO NOTHING RETURNING id"),
                              {'r': secrets.token_hex(8), 'l': int(lead['id']), 'h': hashed, 'w': lead.get('call_time'),
                               'd': due}).scalar()
    if not row_id:
        return 'called already'
    run_due(lambda i: lead if i == int(lead['id']) else None, only=row_id)
    row = by_lead([lead['id']])[int(lead['id'])]
    if row['outcome'] == 'failed':
        return f'failed: {row["summary"]}'
    if used() >= cfg['limit']:                             # the trial run is done: back to calling them ourselves
        save(dict(cfg, on=False), website)
        notify.send('🤖 AI calls: trial run finished', [f'{cfg["limit"]} requests called, so it switched itself off.',
                    'See how they went, then switch it on again with a higher number if you like it.'], console_path='/ai-calls')
    return f'waiting until {row["due_at"] + IST:%-d %b %-I:%M %p}' if row['status'] == 'waiting' else 'called'


def call_now(lead):
    """Our own button on a request: call them, or call them again. Works with the switch off. Returns the call's row
    (still 'waiting' outside our hours, or while the lines are busy). ValueError: why not; CallError: Sarvam said no."""
    cfg = settings()
    if missing(cfg):
        raise ValueError('Still to add on the AI calls page: ' + ', '.join(missing(cfg)) + '.')
    if not re.fullmatch(r'91[6-9]\d{9}', lead.get('phone') or ''):
        raise ValueError("That isn't an Indian mobile number.")
    ensure_tables()
    lead_id, hashed, now = int(lead['id']), _hash(lead['phone']), datetime.utcnow()
    with db.engine.begin() as conn:
        conn.execute(text('LOCK TABLE public.ai_calls IN SHARE ROW EXCLUSIVE MODE'))          # (pressed twice: one call)
        rows = conn.execute(text('SELECT * FROM public.ai_calls WHERE phone_hash = :h AND lead_id IS NOT NULL OR lead_id = :l'),
                            {'h': hashed, 'l': lead_id}).mappings().all()
        if any(r['outcome'] == 'stop' for r in rows):
            raise ValueError('They asked us not to call again.')
        if any(r['status'] != 'done' for r in rows):
            raise ValueError('The AI is already calling them, or about to.')
        if any(r['booked_for'] and r['booked_for'] > now for r in rows):
            raise ValueError('They already have a demo booked.')
        new = {'r': secrets.token_hex(8), 'h': hashed, 'w': lead.get('call_time'), 'd': call_at(cfg, now), 'n': now, 'l': lead_id}
        row_id = conn.execute(text(                        # called before: the same row, from the start
            "UPDATE public.ai_calls SET ref = :r, phone_hash = :h, wanted = :w, due_at = :d, started_at = :n, status = 'waiting', "
            'tries = 0, execution_id = NULL, finished_at = NULL, outcome = NULL, seconds = NULL, summary = NULL, appointment = NULL, '
            'booked_for = NULL WHERE lead_id = :l RETURNING id'), new).scalar() or conn.execute(text(
            'INSERT INTO public.ai_calls (ref, lead_id, phone_hash, wanted, due_at, started_at, by_hand) '
            'VALUES (:r, :l, :h, :w, :d, :n, true) RETURNING id'), new).scalar()
    run_due(lambda i: lead if i == lead_id else None, only=row_id, tell=False)
    row = by_lead([lead_id])[lead_id]
    if row['outcome'] == 'failed':
        raise CallError(row['summary'])
    return row


def button(row, now=None):
    """What a request's card says about its AI call: (words or '', may the button be pressed?)."""
    if not row:
        return '', True
    if row['status'] in ('calling', 'noting'):
        return 'AI is calling now', False
    if row['status'] == 'waiting':
        now = now or datetime.utcnow()
        return ('AI call goes out ' + (f'{row["due_at"] + IST:%a %-d %b, %-I:%M %p}' if row['due_at'] > now else 'when the one before ends')), False
    booked = bool(row['booked_for'] and row['booked_for'] > (now or datetime.utcnow()))
    return f'AI call: {OUTCOMES.get(row["outcome"], "done").lower()}', row['outcome'] != 'stop' and not booked


def run_due(lead_of, only=None, tell=True):
    """Make the calls that are due: inside our hours, AT_ONCE going on together. lead_of(id): the request. Returns
    {'called': n, …} for the log, {} when there was nothing to do. tell=False: whoever pressed sees why a call failed."""
    cfg, now, done = settings(), datetime.utcnow(), {}
    if missing(cfg):
        return done
    ensure_tables()
    with db.engine.begin() as conn:                        # Sarvam never told us how these ended
        lost = [dict(r) for r in conn.execute(text(
            "UPDATE public.ai_calls SET status = 'done', outcome = 'failed', finished_at = :n, "
            "summary = 'Sarvam did not say how the call went.' WHERE status IN ('calling', 'noting') AND due_at < :old "
            'RETURNING *'), {'n': now, 'old': now - timedelta(minutes=LOST_MINUTES)}).mappings()]
    for row in lost:
        done['lost'] = done.get('lost', 0) + 1
        if row['lead_id'] is not None:
            _tell_failed(lead_of(row['lead_id']) or {}, row['lead_id'], 'It called, but Sarvam did not say how it went.')
    if call_at(cfg, now) != now:
        return done
    for _ in range(AT_ONCE + 2):                           # (one that couldn't start: on to the next)
        with db.engine.begin() as conn:
            conn.execute(text('LOCK TABLE public.ai_calls IN SHARE ROW EXCLUSIVE MODE'))      # (one of us picks at a time)
            row = conn.execute(text(
                "UPDATE public.ai_calls SET status = 'calling', tries = tries + 1, due_at = :n WHERE id = ("
                "SELECT id FROM public.ai_calls WHERE status = 'waiting' AND due_at <= :n "
                + ('AND id = :only ' if only else '') +
                'ORDER BY due_at, id LIMIT 1) '
                "AND (SELECT count(*) FROM public.ai_calls WHERE status = 'calling') < :most RETURNING *"),
                dict({'n': now, 'most': AT_ONCE}, **({'only': only} if only else {}))).mappings().first()
        if not row:
            break
        lead = lead_of(row['lead_id'])
        if not lead or lead.get('status') == 'dismissed':
            _set(row['id'], status='done', outcome='cancelled', finished_at=datetime.utcnow())
            continue
        try:
            _place(row, lead, cfg)
            done['called'] = done.get('called', 0) + 1
        except CallError as exc:
            done['failed'] = done.get('failed', 0) + 1
            if tell:
                _tell_failed(lead, row['lead_id'], str(exc))
    return done


def test_call(phone, name):
    """Call our own phone, to hear it. Nothing is booked or noted. Raises CallError / ValueError."""
    from .marketing import normalise_phone
    cfg = settings()
    if missing(cfg):
        raise ValueError('Still to add: ' + ', '.join(missing(cfg)) + '.')
    phone = normalise_phone(phone)
    if not phone:
        raise ValueError('Type your 10-digit mobile number.')
    ensure_tables()
    lead = {'name': ' '.join((name or '').split())[:40] or 'there', 'phone': phone, 'company_name': 'Test Interiors',
            'business_type': 'interiors', 'city': 'Hyderabad'}
    with db.engine.begin() as conn:
        row = conn.execute(text("INSERT INTO public.ai_calls (ref, phone_hash, status, tries, due_at) "
                                "VALUES (:r, :h, 'calling', 1, :n) RETURNING *"),
                           {'r': secrets.token_hex(8), 'h': _hash(phone), 'n': datetime.utcnow()}).mappings().first()
    _place(row, lead, cfg)


def by_lead(lead_ids):
    """{lead_id: its call's row}"""
    ensure_tables()
    ids = [int(i) for i in lead_ids]
    if not ids:
        return {}
    with db.engine.connect() as conn:
        return {r['lead_id']: dict(r) for r in conn.execute(text('SELECT * FROM public.ai_calls WHERE lead_id = ANY(:ids)'),
                                                          {'ids': ids}).mappings()}


def cancel(lead_id):
    """We've dealt with this request ourselves: a call still waiting to go out (the morning, a second try) is dropped."""
    ensure_tables()
    with db.engine.begin() as conn:
        return conn.execute(text("UPDATE public.ai_calls SET status = 'done', outcome = 'cancelled', finished_at = :n "
                                 "WHERE lead_id = :l AND status = 'waiting'"),
                            {'n': datetime.utcnow(), 'l': int(lead_id)}).rowcount > 0


def cancel_waiting():
    """Switched off by hand: nothing still waiting goes out. Returns how many there were."""
    ensure_tables()
    with db.engine.begin() as conn:
        return conn.execute(text("UPDATE public.ai_calls SET status = 'done', outcome = 'cancelled', finished_at = :n "
                                 "WHERE status = 'waiting'"), {'n': datetime.utcnow()}).rowcount


def recent(limit=40):
    ensure_tables()
    with db.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text('SELECT * FROM public.ai_calls ORDER BY id DESC LIMIT :l'), {'l': limit}).mappings()]


def totals():
    """The trial run in numbers: {'called', 'reached', 'demos'} (requests only, not tests)."""
    ensure_tables()
    with db.engine.connect() as conn:
        r = conn.execute(text(
            "SELECT count(*) FILTER (WHERE outcome IS DISTINCT FROM 'failed') AS called, "
            "count(*) FILTER (WHERE appointment IS NOT NULL OR outcome NOT IN ('no_answer', 'failed', 'cancelled')) AS reached, "
            'count(*) FILTER (WHERE appointment IS NOT NULL) AS demos FROM public.ai_calls WHERE lead_id IS NOT NULL')).mappings().first()
    return dict(r)


# ── After the call ──────────────────────────────────────────────────────────────────────────────────────────

def _answers(found):
    """The agent's output variables, tidied: {name: text}, only those it filled in."""
    out = {}
    for k in OUTPUTS:
        v = ' '.join(str((found or {}).get(k) or '').split()) if isinstance(found, dict) else ''
        if v and v.lower() not in ('na', 'n/a', 'none', 'null', 'empty', 'unknown', 'not given', 'not mentioned', '-'):
            out[k] = v[:600]
    return out


def _when(said):
    m = re.search(r'(\d{4}-\d{2}-\d{2})[T ]+(\d{1,2}:\d{2})', said or '')
    try:
        return datetime.strptime(' '.join(m.groups()), '%Y-%m-%d %H:%M') if m else None
    except ValueError:
        return None


def _outcome(found):
    return re.sub(r'\W+', '_', _answers(found).get('outcome', '').lower()).strip('_')


RECORDED = re.compile(r"voice ?mail|leave (a|your) message|record your message|(at|after) the (tone|beep)|"
                      r"(person|number|customer|subscriber) (that )?you('re| are| have)? (calling|called|dial+ed|trying)", re.I)


def _voicemail(call):
    """A voicemail or a phone company's recorded message, not a person: the agent said so, or nothing was settled and
    that's what the few words from their side are."""
    outcome, turns = _outcome(call.get('final_agent_variables')), call.get('interaction_transcript')
    if outcome == 'voicemail':
        return True
    if outcome not in ('', 'unclear', 'call_later') or not isinstance(turns, list):
        return False
    said = [str(t.get('en_text') or '') for t in turns if isinstance(t, dict) and t.get('role') == 'user']
    return len(said) <= 3 and any(RECORDED.search(s) for s in said)


def _spoke(call):
    turns = call.get('interaction_transcript')
    return not isinstance(turns, list) or any(isinstance(t, dict) and t.get('role') == 'user' and str(t.get('en_text') or '').strip()
                                              for t in turns)


def _book(row, at):
    """Book the time agreed on the call, if it is still free. Returns the appointment's id or None."""
    from . import callbook, followups
    if at not in _flat(callbook.slots()):
        return None
    aid = followups.book(f'lead:{row["lead_id"]}', at, mode='video', note='Agreed with the AI on the phone')
    _set(row['id'], appointment=aid, booked_for=at - IST)
    return aid


def finished(report, lead_of):
    """Sarvam's report on a try that is over (its signed metadata says which). Notes it once; no answer: tries again.
    Returns what was done, for the log."""
    from . import console_team, followups, plan as plan_mod
    report = report if isinstance(report, dict) else {}
    meta = (report.get('webhook_config') or {}).get('metadata') if isinstance(report.get('webhook_config'), dict) else None
    what, sign = (str(meta.get(k) or '') for k in ('call', 'sign')) if isinstance(meta, dict) else ('', '')
    if not _env('SIGNUP_SECRET') or not what or not hmac.compare_digest(sign.encode(), _sign(what).encode()):
        return None                                        # not from a call of ours
    ref, _, attempt = what.partition(':')
    ensure_tables()
    with db.engine.begin() as conn:                        # (noting: the same report twice is noted once)
        row = conn.execute(text("UPDATE public.ai_calls SET status = 'noting' WHERE ref = :r AND tries = :t "
                                "AND status = 'calling' RETURNING *"), {'r': ref, 't': int(attempt)}).mappings().first()
    if not row:
        return 'noted already'
    status, cfg = report.get('status'), settings()
    test = row['lead_id'] is None
    try:
        seconds = int(float(report.get('duration') or 0))
    except (TypeError, ValueError):
        seconds = 0
    # A voicemail or a recorded message "connects" too: nobody answered, so it's tried again
    reached = status == 'connected' and _spoke(report) and not _voicemail(report)
    if not reached and status != 'failed' and not test and row['tries'] <= len(RETRIES):
        _set(row['id'], status='waiting', due_at=call_at(cfg, datetime.utcnow() + timedelta(minutes=RETRIES[row['tries'] - 1])))
        return 'no answer, trying again'
    lead = (lead_of(row['lead_id']) if not test else None) or {}
    said, booked, extra = _answers(report.get('final_agent_variables')) if reached else {}, None, ''
    if status == 'failed':
        outcome, extra = 'failed', ' '.join(str(report.get('failure_reason') or '').split())[:200]
    elif not reached:
        outcome = 'no_answer'
    else:
        outcome = ANSWERS.get(_outcome(said), 'talked')
        if outcome == 'demo':
            at = _when(said.get('demo_time'))
            if at and test:
                booked = at
            elif at:
                try:
                    booked = at if _book(row, at) else None
                except Exception:
                    from flask import current_app
                    current_app.logger.exception('AI booking failed')
            if not booked:                                 # it's gone, or the AI wasn't clear: we fix it with them
                outcome, extra = 'interested', f'They agreed to {at:%a %-d %b, %-I:%M %p}, but that time is not free.' if at \
                    else 'They agreed to a demo, but the time was not clear.'
    words = '\n'.join(w for w in [extra, said.get('notes'), said.get('makes_quotes_in') and f'Quotes now with: {said["makes_quotes_in"]}',
                                  said.get('call_back_time') and f'Call them: {said["call_back_time"]}'] if w)
    _set(row['id'], status='done', outcome=outcome, summary=words or None, seconds=seconds, finished_at=datetime.utcnow(),
         **({'booked_for': booked - IST} if booked else {}))
    when = followups.when_text(booked - IST) if booked else ''
    from . import notify
    if test:
        notify.send(f'🤖 Test call: {OUTCOMES[outcome]}', [when and f'{when} (a test, so not in the Schedule)', *words.split('\n')],
                    console_path='/ai-calls')
        return outcome
    lead_id = row['lead_id']
    if outcome == 'failed':                                # it stays New, for us to call
        _tell_failed(lead, lead_id, extra or 'The call did not go through.')
        return outcome
    notes = console_team.followups([lead_id]).get(lead_id, [])
    ours = next((n for n in notes if n['by_user'] != BY and n['at'] >= row['started_at']), None)     # noted since the call was asked for: ours wins
    if booked:
        keep, next_on = 'demo_booked', booked.date()
    elif ours:
        keep, next_on = notes[0]['status'], notes[0]['next_on']
    elif outcome in ('not_interested', 'stop'):
        keep, next_on = 'not_interested', None
    else:
        keep, next_on = ('no_answer' if outcome == 'no_answer' else 'contacted'), plan_mod.today()
    if not (ours and outcome == 'no_answer'):
        # The status is shown before the note, so it isn't said twice; a demo's time comes first
        first = when if booked else '' if OUTCOMES[outcome] == console_team.STATUSES[keep] else OUTCOMES[outcome]
        console_team.add_followup(lead_id, BY, keep, '. '.join(filter(None, (first, words))), next_on)
    icon = {'demo': '📅', 'no_answer': '📵', 'not_interested': '👎', 'stop': '🚫'}.get(outcome, '🤖')
    todo = {'demo': 'Send them the video call link on WhatsApp.', 'no_answer': f'Tried {row["tries"]} times. Please call or WhatsApp them.',
            'person': 'Please call them now.', 'interested': 'Please call them to fix the demo.', 'callback': 'Please call them back.',
            'talked': 'Please read this and call them.'}.get(outcome, '')
    notify.send(f'{icon} AI call, {OUTCOMES[outcome][0].lower() + OUTCOMES[outcome][1:]}: {_who(lead)}',
                [when and f'{when} (India time)', lead.get('name') or '', *words.split('\n'), todo], phone=lead.get('phone') or '',
                console_path='/calls#schedule' if booked else f'/requests?view=all#lead-{lead_id}')
    return outcome
