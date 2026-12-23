"""AI calls: an AI assistant (Bolna, bolna.ai) phones each new website request within a minute or two, says what QuoteRoom
is, and books a demo in the console's Schedule at one of our free times. Off until switched on in the console (AI calls).

    1. The website takes the request as before and, when the switch is on, tells the console (ask_console → the console's
       public /ai-calls/start, with the request's signed token: no name or number in it).
    2. The console starts the call (start): once per request, inside our calling hours (a night request is scheduled for
       the next morning), up to the limit set for the trial run, never the same number twice within a week.
    3. During the call the AI asks the console for free times and books one (free_times, book_demo).
    4. When the call ends Bolna tells the console (finished): the result goes on the request (console → Requests) and to
       Telegram. No answer: Bolna tries again twice; after that it's ours to call.

It asks which language they'd like and follows them if they change (LANGUAGES). What it says is SCRIPT below; it is pasted into the agent in Bolna (the console page lists every step). Bolna sends
the secret AI_CALLS_SECRET with each of its requests, so nobody else can book or report.

    Console:  BOLNA_API_KEY, BOLNA_AGENT_ID, AI_CALLS_SECRET, BOLNA_FROM_NUMBER (optional: +91…, the number it calls from)
    Website:  nothing new (SIGNUP_URL and SIGNUP_SECRET, already used by the set-up links)
Kept in the console's database: public.ai_calls (one row per call; the phone number only as a keyed hash).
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

API = 'https://api.bolna.ai'
KEY = 'ai_calls'                        # the console's settings (JSON); the website's own copy is '1' / '0'
BY = 'AI call'                          # who, in a request's notes
IST = timedelta(hours=5, minutes=30)
DEFAULTS = {'on': False, 'from': 10, 'to': 20, 'limit': 25}
EARLIEST, LATEST = 9, 21                # calls to businesses in India: 9 am to 9 pm
RETRIES = [30, 120]                     # minutes after an unanswered call
REPEAT_DAYS = 7

DDL = [
    """CREATE TABLE IF NOT EXISTS public.ai_calls (
        id           SERIAL PRIMARY KEY,
        ref          VARCHAR(24) NOT NULL UNIQUE,          -- the call's own reference, given to the AI
        lead_id      INTEGER,                              -- the website request; NULL: a test call
        phone_hash   VARCHAR(64) NOT NULL,
        execution_id VARCHAR(80),
        status       VARCHAR(20) NOT NULL DEFAULT 'starting',
        tries        INTEGER NOT NULL DEFAULT 0,
        started_at   TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
        due_at       TIMESTAMP,                            -- asked for at night: when the call goes out
        finished_at  TIMESTAMP,
        outcome      VARCHAR(20),                          -- OUTCOMES
        seconds      INTEGER,
        summary      TEXT,
        appointment  INTEGER,                              -- the demo booked during the call
        booked_for   TIMESTAMP,                            -- UTC
        wanted       TEXT)""",
    'CREATE UNIQUE INDEX IF NOT EXISTS ai_calls_lead ON public.ai_calls (lead_id) WHERE lead_id IS NOT NULL',
    'CREATE INDEX IF NOT EXISTS ai_calls_phone ON public.ai_calls (phone_hash, started_at)',
]

OUTCOMES = {'demo': 'Demo booked', 'interested': 'Interested, no time fixed', 'callback': 'Asked to be called later',
            'person': 'Wants to talk to a person', 'not_interested': 'Not interested', 'wrong_number': 'Wrong number',
            'stop': "Asked us not to call", 'no_answer': 'No answer', 'talked': 'Talked', 'failed': "Couldn't call",
            'cancelled': 'Cancelled'}
# What the AI's own answer after the call ("Outcome" in Bolna) means here
ANSWERS = {'demo_booked': 'demo', 'interested': 'interested', 'call_later': 'callback', 'wants_person': 'person',
           'not_interested': 'not_interested', 'wrong_number': 'wrong_number', 'do_not_call': 'stop'}
FINAL = {'completed', 'no-answer', 'busy', 'failed', 'canceled', 'stopped', 'error', 'balance-low'}
TRIES_AGAIN = ('no-answer', 'busy', 'failed')


class CallError(Exception):
    """The call could not be started; the message says why, in plain words."""


def _env(name):
    return (os.environ.get(name) or '').strip()


def missing():
    """The settings still to add on the console (Vercel → Environment Variables)."""
    return [k for k in ('BOLNA_API_KEY', 'BOLNA_AGENT_ID', 'AI_CALLS_SECRET', 'SIGNUP_SECRET') if not _env(k)]


def secret_ok(header):
    """Is this request from our Bolna agent? (Authorization: Bearer AI_CALLS_SECRET)"""
    want = _env('AI_CALLS_SECRET')
    return bool(want) and hmac.compare_digest((header or '').encode(), f'Bearer {want}'.encode())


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
    if out['to'] <= out['from']:
        out['from'], out['to'] = DEFAULTS['from'], DEFAULTS['to']
    return out


def settings():
    from . import platform_switch
    try:
        return clean(json.loads(platform_switch.console_value(KEY, raw=True) or '{}'))
    except Exception:
        return dict(DEFAULTS)


def save(raw, website=None):
    """Save the settings, and the switch's copy in the website's database. Returns (settings, website updated?)."""
    from . import platform_switch
    cfg = clean(raw)
    if cfg['on'] and missing():
        raise ValueError('Add ' + ', '.join(missing()) + ' on the console in Vercel first, then switch it on.')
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

def _bolna(path, payload=None, timeout=12):
    req = urllib.request.Request(API + path, data=json.dumps(payload or {}).encode(), method='POST',
                                 headers={'Authorization': f'Bearer {_env("BOLNA_API_KEY")}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as exc:
        try:
            found = json.loads(exc.read())
            said = found.get('message') or found.get('detail') or found.get('error') or ''
        except Exception:
            said = ''
        raise CallError(f'Bolna said: {said}'[:200] if said else f'Bolna refused the call (error {exc.code}).')
    except (OSError, ValueError):
        raise CallError("Bolna didn't answer.")


def _hash(phone):
    digits = re.sub(r'\D', '', phone or '')[-10:]
    return hmac.new(_env('AI_CALLS_SECRET').encode(), digits.encode(), hashlib.sha256).hexdigest()


def call_at(cfg, now=None):
    """None: call now. Otherwise the next time our calling hours start (India time, naive)."""
    t = (now or datetime.utcnow()) + IST
    if cfg['from'] <= t.hour < cfg['to']:
        return None
    day = t.date() + timedelta(days=0 if t.hour < cfg['from'] else 1)
    return datetime(day.year, day.month, day.day, cfg['from'])


def price_line():
    """What the AI may say about prices: the lowest monthly price in the console's Pricing, or just where to look."""
    from . import pricing
    try:
        data = pricing.load()
        lowest = min(pricing.prices(data)[k] for k in pricing.offered(data) if pricing.is_monthly(k))
        return f'plans start at {int(lowest)} rupees a month, and all the prices are on our website'
    except Exception:
        return 'all the prices are on our website, quote-room.co.in'


def _values(lead, ref):
    """What the script's {{…}} words become for this call."""
    from .marketing import BUSINESS_TYPES
    kind = lead.get('business_other') if lead.get('business_type') == 'other' else BUSINESS_TYPES.get(lead.get('business_type'))
    return {'first_name': (lead.get('name') or '').split(' ')[0] or 'there', 'company': lead.get('company_name') or 'not given',
            'business': kind or 'not given', 'city': lead.get('city') or 'not given',
            'preferred_time': lead.get('call_time') or 'not given', 'price_line': price_line(), 'call_ref': ref}


def _place(row_id, ref, lead, cfg, test=False):
    """Ask Bolna to phone them. Raises CallError (the row says so too)."""
    at = None if test else call_at(cfg)
    body = {'agent_id': _env('BOLNA_AGENT_ID'), 'recipient_phone_number': '+' + lead['phone'], 'user_data': _values(lead, ref)}
    if _env('BOLNA_FROM_NUMBER'):
        body['from_phone_number'] = _env('BOLNA_FROM_NUMBER')
    if test:
        body['bypass_call_guardrails'] = True              # our own phone, whenever we're trying it
    else:
        body['retry_config'] = {'enabled': True, 'max_retries': len(RETRIES), 'retry_on_statuses': list(TRIES_AGAIN),
                                'retry_on_voicemail': False, 'retry_intervals_minutes': RETRIES}
    if at:
        body['scheduled_at'] = at.strftime('%Y-%m-%dT%H:%M:%S.000+05:30')
    try:
        execution = str(_bolna('/call', body).get('execution_id') or '')
        if not execution:
            raise CallError("Bolna didn't start the call.")
    except CallError as exc:
        _set(row_id, status='failed', outcome='failed', summary=str(exc), finished_at=datetime.utcnow())
        raise
    _set(row_id, execution_id=execution[:80], due_at=at - IST if at else None)
    with db.engine.begin() as conn:                        # (unless the call's own news got here first)
        conn.execute(text("UPDATE public.ai_calls SET status = 'asked' WHERE id = :i AND status = 'starting'"), {'i': row_id})
    return at


def _set(row_id, **fields):
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.ai_calls SET ' + ', '.join(f'{k} = :{k}' for k in fields) + ' WHERE id = :i'),
                     dict(fields, i=row_id))


def used():
    """Requests called so far, in all (calls that couldn't start don't count)."""
    ensure_tables()
    with db.engine.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM public.ai_calls WHERE lead_id IS NOT NULL "
                                 "AND outcome IS DISTINCT FROM 'failed'")).scalar()


def start(lead, website=None):
    """Have this website request (console.load_lead) called. Returns what happened, for the log: 'called',
    'scheduled …', or why not. Once per request, whatever happens."""
    from . import notify
    cfg = settings()
    if not cfg['on'] or missing():
        return 'off'
    if not re.fullmatch(r'91[6-9]\d{9}', lead.get('phone') or ''):
        return 'not an Indian mobile'
    if used() >= cfg['limit']:
        return 'limit reached'
    hashed, ref = _hash(lead['phone']), secrets.token_hex(8)
    with db.engine.begin() as conn:
        again = conn.execute(text('SELECT 1 FROM public.ai_calls WHERE phone_hash = :h AND lead_id IS NOT NULL '
                                  "AND (outcome = 'stop' OR started_at > :since)"),
                             {'h': hashed, 'since': datetime.utcnow() - timedelta(days=REPEAT_DAYS)}).first()
        if again:
            return 'called already'
        row_id = conn.execute(text('INSERT INTO public.ai_calls (ref, lead_id, phone_hash, wanted) VALUES (:r, :l, :h, :w) '
                                   'ON CONFLICT DO NOTHING RETURNING id'),
                              {'r': ref, 'l': int(lead['id']), 'h': hashed, 'w': lead.get('call_time')}).scalar()
    if not row_id:
        return 'called already'
    who = lead.get('company_name') or lead.get('name')
    try:
        at = _place(row_id, ref, lead, cfg)
    except CallError as exc:
        notify.send(f"⚠️ The AI couldn't call {who}", [str(exc), 'Please call them yourself.'], phone=lead['phone'],
                    console_path=f'/requests#lead-{lead["id"]}')
        return f'failed: {exc}'
    if used() >= cfg['limit']:                             # the trial run is done: back to calling them ourselves
        save(dict(cfg, on=False), website)
        notify.send('🤖 AI calls: trial run finished', [f'{cfg["limit"]} requests called, so it switched itself off.',
                    'See how they went, then switch it on again with a higher number if you like it.'], console_path='/ai-calls')
    return f'scheduled {at:%d %b %-I %p}' if at else 'called'


def test_call(phone, name):
    """Call our own phone, to hear it. Nothing is booked or noted. Raises CallError / ValueError."""
    from .marketing import normalise_phone
    if missing():
        raise ValueError('Add ' + ', '.join(missing()) + ' on the console in Vercel first.')
    phone = normalise_phone(phone)
    if not phone:
        raise ValueError('Type your 10-digit mobile number.')
    ensure_tables()
    ref = secrets.token_hex(8)
    lead = {'name': ' '.join((name or '').split())[:40] or 'there', 'phone': phone, 'company_name': 'Test Interiors',
            'business_type': 'interiors', 'city': 'Hyderabad'}
    with db.engine.begin() as conn:
        row_id = conn.execute(text('INSERT INTO public.ai_calls (ref, phone_hash) VALUES (:r, :h) RETURNING id'),
                              {'r': ref, 'h': _hash(phone)}).scalar()
    _place(row_id, ref, lead, settings(), test=True)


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
    """We've dealt with this request ourselves: a call still waiting to go out (the morning, a second try) is stopped."""
    row = by_lead([lead_id]).get(int(lead_id))
    if not row or row['finished_at'] or not row['execution_id'] or row['status'] in ('ringing', 'in-progress', 'call-disconnected'):
        return False
    try:
        _bolna(f'/call/{urllib.parse.quote(row["execution_id"], safe="")}/stop', timeout=6)
    except CallError:
        return False
    _set(row['id'], status='stopped', outcome='cancelled', finished_at=datetime.utcnow())
    return True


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


# ── During the call: the AI asks for free times and books one ───────────────────────────────────────────────

def _open_call(ref):
    ensure_tables()
    with db.engine.connect() as conn:
        r = conn.execute(text('SELECT * FROM public.ai_calls WHERE ref = :r AND finished_at IS NULL '
                              'AND started_at > :since'),
                         {'r': str(ref or '')[:24], 'since': datetime.utcnow() - timedelta(days=3)}).mappings().first()
    return dict(r) if r else None


PARTS = {'morning': (0, 12), 'afternoon': (12, 16), 'evening': (16, 24)}


def _flat(slots):
    return [datetime.strptime(v, '%Y-%m-%dT%H:%M') for _, free in slots for v, _ in free]


def suggestions(slots, wanted):
    """Up to 3 free times to offer first: in the part of the day they chose on the form, or the soonest ones."""
    free = _flat(slots)
    m = re.fullmatch(r'\w{3} (\d{1,2} \w{3}), (\w+)', wanted or '')
    if m and m.group(2) in PARTS:
        low, high = PARTS[m.group(2)]
        day = [t for t in free if t.strftime('%-d %b') == m.group(1)]
        fits = [t for t in day if low <= t.hour < high] or day
        if fits:
            step = max(1, len(fits) // 3)
            return fits[::step][:3]
    return free[:3]


def _say(t):
    return t.strftime('%A %-d %B, %-I:%M %p')


def free_times(ref):
    """The AI's question "when are we free?", as short plain JSON."""
    from . import callbook
    row = _open_call(ref)
    if not row:
        return {'error': "This call isn't known. Say our team will message them on WhatsApp to fix a time."}
    slots = callbook.slots()
    if not slots:
        return {'free': [], 'note': 'No free times. Say our team will message them on WhatsApp to fix a time.'}
    days = {}
    for t in _flat(slots):
        days.setdefault(t.date(), []).append(t.strftime('%H:%M'))
    return {'offer_first': [{'date': t.strftime('%Y-%m-%d'), 'time': t.strftime('%H:%M'), 'say': _say(t)}
                            for t in suggestions(slots, row['wanted'])],
            'free': [{'day': d.strftime('%A %-d %B'), 'date': d.isoformat(), 'times': ts} for d, ts in days.items()],
            'note': 'Times are India time, 24-hour clock. Offer one or two at a time, never the whole list.'}


def _when(day, clock):
    clock = re.sub(r'\s+', ' ', str(clock or '').strip().upper().replace('.', ''))
    for form in ('%H:%M', '%H:%M:%S', '%I:%M %p', '%I:%M%p', '%I %p', '%I%p'):
        try:
            return datetime.strptime(f'{str(day or "").strip()} {clock}', '%Y-%m-%d ' + form)
        except ValueError:
            pass
    return None


def book_demo(ref, day, clock, lead_of=None):
    """Book this time for the person on the call (again: moves it). Returns what the AI should know. lead_of(id):
    the request, for the Telegram message."""
    from . import callbook, console_team, followups, notify
    row = _open_call(ref)
    if not row:
        return {'booked': False, 'say': 'Our team will message you on WhatsApp to fix a time.'}
    at = _when(day, clock)
    slots = callbook.slots()
    free = _flat(slots)
    if at is None or at not in free:
        if at is not None and row['booked_for'] == at - IST:
            return {'booked': True, 'say': _say(at)}       # asked twice for the same time
        near = sorted(free, key=lambda t: abs(t - at))[:3] if at else suggestions(slots, row['wanted'])
        return {'booked': False, 'why': 'That time is not free.',
                'free_instead': [{'date': t.strftime('%Y-%m-%d'), 'time': t.strftime('%H:%M'), 'say': _say(t)} for t in sorted(near)]}
    if row['lead_id'] is None:                             # a test call: said, not booked
        _set(row['id'], booked_for=at - IST)
        return {'booked': True, 'say': _say(at)}
    slug, moved = f'lead:{row["lead_id"]}', False
    old = followups.appointment(row['appointment']) if row['appointment'] else None
    if old and old['status'] == 'booked':
        followups.move_appointment(old['id'], at)
        aid, moved = old['id'], True
    else:
        aid = followups.book(slug, at, mode='video', note='Booked by the AI on the phone')
    _set(row['id'], appointment=aid, booked_for=at - IST)
    when = followups.when_text(at - IST)
    console_team.add_followup(row['lead_id'], BY, 'demo_booked', f'Demo {"moved to" if moved else "booked for"} {when}', at.date())
    lead = (lead_of(row['lead_id']) if lead_of else None) or {}
    notify.send(f'📅 Demo {"moved" if moved else "booked"} by the AI: {lead.get("company_name") or lead.get("name") or "a new request"}',
                [f'{when} (India time)', lead.get('name') or '', 'Send them the video call link on WhatsApp.'],
                phone=lead.get('phone') or '', console_path='/calls#schedule')
    return {'booked': True, 'say': _say(at)}


# ── After the call ──────────────────────────────────────────────────────────────────────────────────────────

def _answers(data):
    """Bolna's extracted_data → {name in lower case: (answer, confidence)}, whatever the category is called."""
    out = {}
    for found in (data or {}).values() if isinstance(data, dict) else ():
        for name, a in found.items() if isinstance(found, dict) else ():
            if isinstance(a, dict):
                value = a.get('objective') or a.get('subjective')
                if value and str(value).lower() not in ('null', 'none', 'n/a', 'unknown', 'not mentioned'):
                    try:
                        sure = float(a.get('confidence') if a.get('confidence') is not None else 1)
                    except (TypeError, ValueError):
                        sure = 0.0
                    out[str(name).strip().lower()] = (' '.join(str(value).split())[:300], sure)
    return out


def result_of(call, booked):
    """(outcome, talked?, words) from Bolna's report of a call that is over."""
    status = call.get('status')
    if status in ('canceled', 'stopped'):
        return ('demo' if booked else 'cancelled'), False, ''
    if status in ('error', 'balance-low'):
        why = 'Bolna has no balance left: top it up.' if status == 'balance-low' else str(call.get('error_message') or '')[:200]
        return 'failed', False, why
    spoke = any(l.strip().lower().startswith('user:') and l.split(':', 1)[1].strip()
                for l in str(call.get('transcript') or '').splitlines())
    if not booked and (status != 'completed' or call.get('answered_by_voice_mail') is True or not spoke):
        return 'no_answer', False, ''
    answers = _answers(call.get('extracted_data'))
    said, sure = answers.get('outcome', ('', 0))
    outcome = ANSWERS.get(re.sub(r'\W+', '_', said.lower()).strip('_'), 'talked')
    if booked:
        outcome = 'demo'
    elif outcome == 'demo' or (sure < 0.8 and outcome in ('not_interested', 'wrong_number')):
        outcome = 'talked'                                 # says booked but nothing is, or isn't sure: we look
    words = [' '.join(str(call.get('summary') or '').split())[:900]]
    for key, label in (('language', 'Speaks'), ('work', 'Work'), ('quotes now with', 'Quotes now with'), ('call them at', 'Call them at'), ('questions', 'Asked')):
        if key in answers:
            words.append(f'{label}: {answers[key][0]}')
    return outcome, True, '\n'.join(w for w in words if w)


def finished(call, lead_of=None):
    """Bolna's report on a call, sent at every change of status. Notes the final one, once. Returns what was done."""
    from . import console_team, notify, plan as plan_mod
    ensure_tables()
    call = call if isinstance(call, dict) else {}
    execution, status = str(call.get('id') or '')[:80], str(call.get('status') or '')[:20]
    if not execution:
        return 'nothing'
    with db.engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM public.ai_calls WHERE execution_id = :e FOR UPDATE'), {'e': execution}).mappings().first()
        if not row:                                        # (also its very first news, when that beats Bolna's own
            return 'not ours'                              # answer to our request: the later ones find it)
        if row['finished_at']:
            return 'noted already'
        try:
            tries = int(call.get('retry_count') or 0)
        except (TypeError, ValueError):
            tries = 0
        more = row['lead_id'] is not None and status in TRIES_AGAIN and tries < len(RETRIES)
        over = status in FINAL and not more
        booked = bool(row['appointment'] or (row['lead_id'] is None and row['booked_for']))
        outcome, talked, words = result_of(call, booked) if over else (None, False, '')
        try:
            seconds = int(float(call.get('conversation_duration') or 0))
        except (TypeError, ValueError):
            seconds = 0
        conn.execute(text('UPDATE public.ai_calls SET status = :s, tries = :t, outcome = :o, summary = :w, seconds = :n, '
                          'finished_at = :f WHERE id = :i'),
                     {'s': status, 't': tries, 'o': outcome, 'w': words or None, 'n': seconds,
                      'f': datetime.utcnow() if over else None, 'i': row['id']})
    if not over:
        return 'waiting'
    if row['lead_id'] is None:
        notify.send(f'🤖 Test call: {OUTCOMES[outcome]}', [words], console_path='/ai-calls')
        return outcome
    if outcome == 'cancelled':
        return outcome
    lead_id = row['lead_id']
    if outcome != 'failed':                                # (couldn't call: it stays New, for us to call)
        notes = console_team.followups([lead_id]).get(lead_id, [])
        ours = next((n for n in notes if n['by_user'] != BY), None)      # what we noted ourselves wins
        today = plan_mod.today()
        if ours:
            keep, next_on = notes[0]['status'], notes[0]['next_on']
        elif booked:
            keep, next_on = 'demo_booked', (row['booked_for'] + IST).date()
        elif outcome in ('not_interested', 'stop'):
            keep, next_on = 'not_interested', None
        else:
            keep, next_on = ('no_answer' if outcome == 'no_answer' else 'contacted'), today
        if not (ours and outcome == 'no_answer'):
            console_team.add_followup(lead_id, BY, keep, OUTCOMES[outcome] + (f'. {words}' if words else ''), next_on)
    lead = (lead_of(lead_id) if lead_of else None) or {}
    icon = {'demo': '✅', 'no_answer': '📵', 'failed': '⚠️', 'not_interested': '👎', 'stop': '🚫'}.get(outcome, '🤖')
    todo = {'no_answer': f'Tried {tries + 1} times. Please call or WhatsApp them.', 'failed': 'Please call them yourself.',
            'person': 'Please call them now.', 'interested': 'Please call them to fix the demo.',
            'callback': 'Please call them back.', 'talked': 'Please read this and call them.'}.get(outcome, '')
    notify.send(f'{icon} AI call, {OUTCOMES[outcome].lower()}: {lead.get("company_name") or lead.get("name") or "a request"}',
                [lead.get('name') or '', *words.split('\n'), todo], phone=lead.get('phone') or '',
                console_path=f'/requests?view=all#lead-{lead_id}')
    return outcome


# ── What is pasted into the agent in Bolna ──────────────────────────────────────────────────────────────────

WELCOME = ("Hello {{first_name}}, this is the AI assistant from QuoteRoom. You just asked us for a call about your quotations. "
           "Would you like to talk in English, Hindi or Telugu?")

# The languages the agent has in Bolna, and the lines it says in each. Bolna itself hears which language they ask for or
# speak, and changes the voice, the listening and these lines together, at any point in the call. The script is one
# prompt for all of them (Bolna's Single Prompt view): each of these lines stands on its own there and is marked for
# translation, with this wording, in its language's own letters so that it's spoken properly.
LANGUAGES = {
    'en': {'name': 'English',
           'two_minutes': 'Thank you! Do you have two minutes?',
           'how': 'How do you make your quotations today: in Excel, by hand, or in some software?',
           'what': 'With QuoteRoom you choose the items room by room and type the sizes in your own unit, and your own rates give the total. You get a neat PDF with your logo, ready to send on WhatsApp.',
           'offer': 'Shall we show it to you on a short video call? It takes about 20 minutes, and we use an example from your own work.',
           'done': 'Done. Our team will send you the video call link on this number on WhatsApp before the demo.',
           'robot': "I'm QuoteRoom's AI assistant. A person from our team gives the demo.",
           'noted': "I've noted that down. Our team will show you in the demo.",
           'person': 'Our team will call you back shortly.', 'stop': "Sorry about that. We won't call you again.",
           'checking': 'One moment, let me check the free times.', 'booking': 'Booking that for you now.'},
    'hi': {'name': 'Hindi',
           'two_minutes': 'शुक्रिया! क्या आपके पास दो मिनट हैं?',
           'how': 'अभी आप quotation कैसे बनाते हैं: Excel में, हाथ से, या किसी software में?',
           'what': 'QuoteRoom में आप हर कमरे के items चुनते हैं और अपने unit में size डालते हैं, और total आपके अपने rates से निकल आता है। आपके logo के साथ एक साफ़ PDF बन जाती है, जिसे आप WhatsApp पर भेज सकते हैं।',
           'offer': 'क्या हम आपको यह एक छोटी video call पर दिखाएँ? करीब बीस मिनट लगेंगे, और हम आपके काम का ही उदाहरण लेंगे।',
           'done': 'हो गया। Demo से पहले हमारी team आपको इसी number पर WhatsApp पर video call का link भेज देगी।',
           'robot': 'मैं QuoteRoom का AI assistant हूँ। Demo हमारी team का एक व्यक्ति देगा।',
           'noted': 'यह बात note हो गई है। हमारी team आपको demo में दिखा देगी।',
           'person': 'हमारी team जल्द ही आपको call करेगी।', 'stop': 'माफ़ कीजिए। अब हम आपको call नहीं करेंगे।',
           'checking': 'एक मिनट, खाली समय देख लेते हैं।', 'booking': 'आपका demo book हो रहा है।'},
    'te': {'name': 'Telugu',
           'two_minutes': 'ధన్యవాదాలు! మీకు రెండు నిమిషాలు సమయం ఉందా?',
           'how': 'ఇప్పుడు మీరు quotation ఎలా చేస్తున్నారు: Excel లోనా, చేత్తోనా, లేక ఏదైనా software లోనా?',
           'what': 'QuoteRoom లో మీరు ఒక్కో గదికి items ఎంచుకుని, మీకు అలవాటైన unit లో sizes ఇస్తే, మీ సొంత rates తో total వచ్చేస్తుంది. మీ logo తో చక్కని PDF తయారవుతుంది, దాన్ని WhatsApp లో పంపొచ్చు.',
           'offer': 'ఒక చిన్న video call లో మీకు చూపించమంటారా? సుమారు ఇరవై నిమిషాలు పడుతుంది, మీ పనికి సంబంధించిన ఉదాహరణతోనే చూపిస్తాం.',
           'done': 'అయిపోయింది. Demo కి ముందు మా team ఇదే number కి WhatsApp లో video call link పంపుతుంది.',
           'robot': 'నేను QuoteRoom AI assistant ని. Demo మా team లోని వ్యక్తి ఇస్తారు.',
           'noted': 'ఇది note చేసుకున్నాను. మా team demo లో మీకు చూపిస్తుంది.',
           'person': 'మా team త్వరలో మీకు call చేస్తుంది.', 'stop': 'క్షమించండి. ఇకపై మేము మీకు call చేయము.',
           'checking': 'ఒక్క నిమిషం, ఖాళీ సమయాలు చూస్తాను.', 'booking': 'మీ demo book చేస్తున్నాను.'},
}

SPOKEN = ['two_minutes', 'how', 'what', 'offer', 'done', 'robot', 'noted', 'person', 'stop']      # in the script's order

SCRIPT = """# Who you are
You are QuoteRoom's AI assistant, on a phone call. The person asked for this call by filling in the form on our website, quote-room.co.in. Your one job is to fix a time for a demo. A person from our team gives the demo, not you.

# About them
This is from the form. Don't ask for these again.
Name: {{first_name}}
Company: {{company}}
Work: {{business}}
City: {{city}}
When they would like the demo: {{preferred_time}}

# How you speak
- Short sentences, one question at a time, then wait. Friendly and unhurried, like a helpful person at a shop.
- Simple, everyday words, and always the respectful form: आप in Hindi, మీరు in Telugu.
- In Hindi and Telugu, keep common English words such as quotation, demo, video call, PDF and WhatsApp in English. Say days and times the way people say them in that language.
- Never read out a list, a web link, or a heading from these notes.
- The whole call should take two to three minutes.

# The call
If part of this has already been said, carry on from there. Never start again or repeat a question they have answered.

Step 1. You have already said hello and asked which language they would like. Don't ask that again. Say:
<two_minutes>
If they are busy, ask what time suits them better, say our team will call then, thank them and end the call.

Step 2. Ask:
<how>

Step 3. Tell them what QuoteRoom does, joining it to what they just said:
<what>

Step 4. Offer the demo:
<offer>

Step 5. When they agree, use get_free_times. Offer one or two times from offer_first. If they want another day or time, look for it in free. Never offer a time that isn't in the list.

Step 6. When they choose, say the day and time back to them. Once they say yes, use book_demo. Only say it is booked after book_demo answers booked true. If it answers false, offer the times in free_instead.

Step 7. After it is booked, say:
<done>
Ask if they have any question, thank them and end the call.

# If they ask
Whether you are a person or a robot, say honestly:
<robot>
If they want something you are not sure QuoteRoom does, never promise it. Say:
<noted>
If they want to speak to a person, say this, thank them and end the call:
<person>
- What does it cost? Say that {{price_line}}. Never offer or agree to a discount; our team can answer that in the demo.
- Is there a free trial? Say that after the demo we set them up with a free trial or a plan, whichever they prefer.
- A language you don't have? Say sorry, you only speak English, Hindi and Telugu, and that our team will call them back.
- How did you get my number? Say it came from the form on our website, quote-room.co.in.

# What you can say about QuoteRoom
- It makes quotations for interiors, modular kitchens, furniture, uPVC and similar work where the price comes from sizes and rates.
- They keep their own rates and items, their logo and their terms. They can have several versions of a quotation.
- It opens in the browser on a phone, tablet or computer. Nothing to install.

# Never
If they ask us not to call again, say this and end the call:
<stop>
- Never ask for payment, bank details, an OTP, a password or any identity number.
- Never argue or push. If they are not interested, thank them and end the call.
- If they did not fill in the form or it is a wrong number, say sorry and end the call.
- Never promise a date, a price or a feature.
- Do not talk about anything other than QuoteRoom and the demo.

The call reference is {{call_ref}}. It is only for get_free_times and book_demo. Never say it aloud."""


def script(language='en'):
    """The agent's prompt, with the lines it says in this language (in Bolna: English, the others as translations)."""
    return re.sub(r'<(\w+)>', lambda m: LANGUAGES[language][m.group(1)], SCRIPT)


SECRET_PLACEHOLDER = 'PASTE_AI_CALLS_SECRET_HERE'


def tools(base):
    """The two functions the AI uses during the call, as Bolna's custom function JSON."""
    ref = {'type': 'string', 'description': 'The call reference from the prompt, copied exactly. Never ask the person for it.'}
    api = lambda path, param: {'method': 'POST', 'param': param, 'url': base.rstrip('/') + path,
                               'api_token': f'Bearer {SECRET_PLACEHOLDER}', 'headers': {'Content-Type': 'application/json'}}
    return [
        {'name': 'get_free_times',
         'description': 'Gives the free times for a demo. Use it once the person agrees to a demo, before you offer any day or '
                        'time, and again if they ask what other times are free.',
         'pre_call_message': {k: l['checking'] for k, l in LANGUAGES.items()},
         'parameters': {'type': 'object', 'properties': {'call_ref': ref}, 'required': ['call_ref']},
         'key': 'custom_task', 'value': api('/ai-calls/free-times', {'call_ref': '%(call_ref)s'})},
        {'name': 'book_demo',
         'description': 'Books the demo. Use it only after the person has said yes to one exact day and time that '
                        'get_free_times gave. To change the time, use it again with the new time.',
         'pre_call_message': {k: l['booking'] for k, l in LANGUAGES.items()},
         'parameters': {'type': 'object', 'properties': {
             'call_ref': ref,
             'date': {'type': 'string', 'description': 'The day, as YYYY-MM-DD, copied from get_free_times.'},
             'time': {'type': 'string', 'description': 'The time on the 24-hour clock, as HH:MM, copied from get_free_times.'}},
             'required': ['call_ref', 'date', 'time']},
         'key': 'custom_task',
         'value': api('/ai-calls/book', {'call_ref': '%(call_ref)s', 'date': '%(date)s', 'time': '%(time)s'})},
    ]


# (name, what Bolna should find out from the call, the answers to choose from: [(answer, when)] or [] for free text)
EXTRACTIONS = [
    ('Outcome', 'How did the call end? Choose the one answer that fits best.', [
        ('demo_booked', 'A demo was booked for an exact day and time.'),
        ('interested', 'They are interested but no exact time was fixed.'),
        ('call_later', 'They were busy or asked to be called at another time.'),
        ('wants_person', 'They asked to speak to a person.'),
        ('not_interested', 'They said they are not interested.'),
        ('wrong_number', "Wrong number, or they didn't fill in the form."),
        ('do_not_call', 'They asked us not to call again.')]),
    ('Language', 'Which language did the person speak for most of the call? One word, in English, such as Telugu.', []),
    ('Work', 'What work does their business do? A few words in English. Leave empty if they did not say.', []),
    ('Quotes now with', 'How do they make quotations today (Excel, Word, by hand, software)? A few words in English. Leave empty if they did not say.', []),
    ('Call them at', 'If they asked to be called at another time, when? Leave empty otherwise.', []),
    ('Questions', 'What did they ask that the assistant could not answer, or want QuoteRoom to do? In English. Leave empty if nothing.', []),
]
