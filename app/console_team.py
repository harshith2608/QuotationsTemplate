"""Console team: people other than the owner who sign in to the console with their own username and password (no
authenticator code: the owner's sign-in keeps its code), and see only what a team member may (MEMBER_ENDPOINTS): the website's requests (people who filled
in the form), their follow-ups (status, notes, next call date), and setting up a trial for a request.

The owner (CONSOLE_PASSWORD_HASH + CONSOLE_TOTP_SECRET) adds, switches off and removes members on Team (owner only).
A member's password is made by the console and shown to the owner once, and stored hashed. Switching a member off,
removing them or giving them a new password signs them out at once. Everything they do is in Activity with their username.
"""
import hashlib
import hmac
import re
import secrets
from datetime import date, datetime

from flask import current_app
from sqlalchemy import text
from werkzeug.security import check_password_hash, generate_password_hash

from . import db

DDL = [
    """CREATE TABLE IF NOT EXISTS public.console_members (
        id            SERIAL PRIMARY KEY,
        username      VARCHAR(40) NOT NULL UNIQUE,
        name          VARCHAR(80) NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        active        BOOLEAN NOT NULL DEFAULT TRUE,
        created_at    TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
        last_login_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS public.lead_followups (
        id       SERIAL PRIMARY KEY,
        lead_id  INTEGER NOT NULL,
        at       TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
        by_user  VARCHAR(40) NOT NULL,
        status   VARCHAR(20) NOT NULL,
        note     TEXT,
        next_on  DATE)""",
    'CREATE INDEX IF NOT EXISTS lead_followups_lead ON public.lead_followups (lead_id, at)',
    'ALTER TABLE public.console_audit ADD COLUMN IF NOT EXISTS actor VARCHAR(40)',
]

# What a team member may open (endpoints); everything else in the console is the owner's
MEMBER_ENDPOINTS = {'console.requests_page', 'console.request_followup', 'console.create_trial',
                    'console.dismiss_lead', 'console.restore_lead', 'console.logout'}

# A request's follow-up status (the trial being set up comes from the request's link, not from here)
STATUSES = {
    'new': 'New',
    'no_answer': 'No answer',
    'contacted': 'Spoke to them',
    'demo_booked': 'Demo booked',
    'demo_done': 'Demo done',
    'wants_plan': 'Wants to buy a plan',
    'not_interested': 'Not interested',
}

USERNAME_RE = re.compile(r'^[a-z][a-z0-9._-]{2,29}$')

_ready = False


def ensure_tables():
    global _ready
    if _ready:
        return
    with db.engine.begin() as conn:
        for ddl in DDL:
            conn.execute(text(ddl))
    _ready = True


# ── Members ──────────────────────────────────────────────────────────────────

def members():
    ensure_tables()
    with db.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            'SELECT id, username, name, active, created_at, last_login_at FROM public.console_members ORDER BY created_at')).mappings()]


def get(member_id):
    ensure_tables()
    with db.engine.connect() as conn:
        r = conn.execute(text('SELECT * FROM public.console_members WHERE id = :i'), {'i': member_id}).mappings().first()
    return dict(r) if r else None


def _new_password():
    words = secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y')
    return f'{words[:4]}-{words[4:8]}-{words[8:12]}'


def validate(username, name):
    username = (username or '').strip().lower()
    name = ' '.join((name or '').split())[:80]
    errors = []
    if not USERNAME_RE.match(username):
        errors.append('Username: 3–30 lowercase letters, numbers, dots or hyphens, starting with a letter.')
    if username in ('owner', 'admin', 'root'):
        errors.append('Choose another username.')
    if not name:
        errors.append('Enter their name.')
    return username, name, errors


def add(username, name):
    """(member id, password): the password is shown to the owner once."""
    ensure_tables()
    password = _new_password()
    with db.engine.begin() as conn:
        taken = conn.execute(text('SELECT 1 FROM public.console_members WHERE username = :u'), {'u': username}).scalar()
        if taken:
            raise ValueError(f'"{username}" is taken.')
        mid = conn.execute(text('INSERT INTO public.console_members (username, name, password_hash) '
                                'VALUES (:u, :n, :p) RETURNING id'),
                           {'u': username, 'n': name, 'p': generate_password_hash(password)}).scalar()
    return mid, password


def new_password(member_id):
    """A new password (signs them out)."""
    password = _new_password()
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.console_members SET password_hash = :p WHERE id = :i'),
                     {'p': generate_password_hash(password), 'i': member_id})
    return password


def set_active(member_id, on):
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.console_members SET active = :a WHERE id = :i'), {'a': bool(on), 'i': member_id})


def remove(member_id):
    with db.engine.begin() as conn:
        conn.execute(text('DELETE FROM public.console_members WHERE id = :i'), {'i': member_id})


def check_login(username, password):
    """(member dict, None) if the username and password are right and they're switched on, else (None, 'wrong')."""
    ensure_tables()
    username = (username or '').strip().lower()
    with db.engine.connect() as conn:
        m = conn.execute(text('SELECT * FROM public.console_members WHERE username = :u'), {'u': username}).mappings().first()
    if not m or not m['active']:
        check_password_hash(generate_password_hash('x'), password or '')    # same time either way
        return None, 'wrong'
    if not check_password_hash(m['password_hash'], password or ''):
        return None, 'wrong'
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE public.console_members SET last_login_at = (now() AT TIME ZONE 'utc') WHERE id = :i"),
                     {'i': m['id']})
    return dict(m), None


def session_tag(member):
    """Changes when their password changes: a new password signs them out."""
    raw = f'{member["id"]}|{member["password_hash"]}'.encode()
    return hmac.new(current_app.config['SECRET_KEY'].encode(), raw, hashlib.sha256).hexdigest()[:24]


def signed_in_member(member_id, tag):
    """The member for this session, if still switched on and the tag matches; else None."""
    if not member_id:
        return None
    m = get(member_id)
    if not m or not m['active'] or not hmac.compare_digest(tag or '', session_tag(m)):
        return None
    return m


# ── Follow-ups on website requests ───────────────────────────────────────────

def followups(lead_ids):
    """{lead_id: [entries, newest first]} for these requests."""
    ensure_tables()
    ids = [int(i) for i in lead_ids if i is not None]
    if not ids:
        return {}
    out = {}
    with db.engine.connect() as conn:
        rows = conn.execute(text('SELECT id, lead_id, at, by_user, status, note, next_on FROM public.lead_followups '
                                 'WHERE lead_id = ANY(:ids) ORDER BY at DESC, id DESC'), {'ids': ids}).mappings()
        for r in rows:
            out.setdefault(r['lead_id'], []).append(dict(r))
    return out


def add_followup(lead_id, by_user, status, note, next_on):
    ensure_tables()
    if status not in STATUSES:
        raise ValueError('Choose a status.')
    note = (note or '').strip()[:2000] or None
    if next_on and not isinstance(next_on, date):
        next_on = datetime.strptime(next_on, '%Y-%m-%d').date()
    with db.engine.begin() as conn:
        conn.execute(text('INSERT INTO public.lead_followups (lead_id, by_user, status, note, next_on) '
                          'VALUES (:l, :b, :s, :n, :d)'),
                     {'l': int(lead_id), 'b': by_user[:40], 's': status, 'n': note, 'd': next_on or None})
