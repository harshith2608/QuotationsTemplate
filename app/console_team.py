"""Console team: people other than the owner who sign in to the console with their own username and password (no
authenticator code: the owner's sign-in keeps its code), and see and do only what the owner ticked for them (PERMS):
e.g. the website's requests and their follow-ups, setting up trials, seeing customers, payments. Team itself, a
customer's database link and key, and database updates stay the owner's (OWNER_ONLY). A change applies at once.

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
    # What the owner lets them see and do (PERMS keys); members added before this got Requests, Set up trials and
    # See customers
    "ALTER TABLE public.console_members ADD COLUMN IF NOT EXISTS perms TEXT NOT NULL DEFAULT 'requests,requests_trial,customers_see'",
    'ALTER TABLE public.console_members ADD COLUMN IF NOT EXISTS max_trial_days INTEGER NOT NULL DEFAULT 14',
]

# What the owner can let a team member see and do (Team → their permissions). Each is a set of console pages and
# actions (endpoints). Some pages are the owner's alone, whatever is ticked: OWNER_ONLY.
PERMS = [
    # (key, group, label, what it means, endpoints)
    ('requests', 'Sales', 'Requests', 'Everyone who filled in the website form: call, WhatsApp, notes, next call date',
     {'console.requests_page', 'console.request_followup', 'console.dismiss_lead', 'console.restore_lead'}),
    ('requests_trial', 'Sales', 'Set up trials', 'Make a trial for a request (up to the days you choose below)',
     {'console.create_trial', 'console.trial_email_login'}),
    ('calls', 'Sales', 'Sales calls', 'The call list and call notes, demo bookings',
     {'console.calls_page', 'console.calls_mode', 'console.calls_log', 'console.calls_demo'}),
    ('trials_see', 'Trials', 'See trials', 'The trials list and each trial\'s page, the follow-ups list',
     {'console.dashboard', 'console.trial_detail', 'console.followups_page', 'console.followups_queue'}),
    ('trials_followup', 'Trials', 'Follow up trials', 'Send the follow-up WhatsApps and emails, mark them done',
     {'console.followups_whatsapp', 'console.followups_mark', 'console.email_compose'}),
    ('trials_change', 'Trials', 'Change trials', 'Extend, new password, unlock, switch features, price lists, ready-made trials',
     {'console.extend_trial', 'console.reset_password', 'console.trial_email_message', 'console.unlock_company', 'console.trial_boq', 'console.trial_costs',
      'console.trial_photos', 'console.trial_gst', 'console.trial_rate_column', 'console.trial_photo_pages',
      'console.trial_approvals', 'console.trial_pdf_choices', 'console.trial_presentation', 'console.trial_price_list',
      'console.trial_price_list_export', 'console.top_up_spares'}),
    ('trials_delete', 'Trials', 'Delete trials', 'Delete a trial and its data',
     {'console.delete_trial'}),
    ('customers_see', 'Customers', 'See customers', 'Paying customers (converted trials): their plan, app and contact',
     {'console.customers_list', 'console.customer_detail', 'console.customer_price_list_export'}),
    ('customers_change', 'Customers', 'Change customers', 'Renew, renewal reminders, new password, unlock, switch features, price lists, check their app',
     {'console.customer_retry', 'console.customer_leftovers', 'console.customer_renew', 'console.customer_remind', 'console.customer_reset_password',
      'console.customer_email_message',
      'console.customer_unlock', 'console.customer_costs', 'console.customer_assistant', 'console.customer_companies', 'console.customer_company_unlock',
      'console.customer_photos', 'console.customer_gst', 'console.customer_photo_pages', 'console.customer_approvals',
      'console.customer_pdf_choices', 'console.customer_rate_column', 'console.customer_presentation',
      'console.customer_boq', 'console.customer_price_list', 'console.customer_diagnose'}),
    ('customers_create', 'Customers', 'Make customers', 'Move a paid trial to its own app, make a new customer',
     {'console.customers_create', 'console.payments_move'}),
    ('customers_delete', 'Customers', 'Delete customers', 'Delete a customer\'s app, database and login',
     {'console.customer_delete'}),
    ('payments_see', 'Money', 'See payments', 'Payments received, receipts',
     {'console.payments', 'console.payment_receipt', 'console.payment_link'}),
    ('payments_change', 'Money', 'Payment links and records', 'Make and send payment links and proformas, record or delete a payment, email receipts',
     {'console.payment_link_create', 'console.payment_proforma', 'console.payment_link_email', 'console.payments_manual',
      'console.payments_delete', 'console.payments_receipt_email'}),
    ('refunds', 'Money', 'Refunds', 'Refund a payment through Razorpay (their plan ends today)',
     {'console.payments_refund'}),
    ('pricing', 'Money', 'Pricing', 'See and change the plan prices',
     {'console.pricing_page'}),
    ('partners', 'Money', 'Partner program', 'Partners, their links, earnings and payouts',
     {'console.partners_page', 'console.partner_detail', 'console.partner_action', 'console.partner_link',
      'console.partner_waiver', 'console.partner_earning', 'console.partner_payout_delete'}),
    ('messages', 'Content', 'Messages and announcements', 'Change the WhatsApp/email wording, in-app announcements',
     {'console.messages_page', 'console.messages_save', 'console.messages_reset', 'console.announcements_page',
      'console.announcement_action'}),
    ('tutorials', 'Content', 'Tutorials', 'The website\'s tutorial videos',
     {'console.tutorials', 'console.tutorial_add', 'console.tutorial_starters', 'console.tutorial_save',
      'console.tutorial_move', 'console.tutorial_delete'}),
    ('usage', 'Other', 'Usage', 'How much each app is used',
     {'console.usage_page', 'console.usage_refresh'}),
    ('activity', 'Other', 'Activity', 'Everything done in the console, by whom',
     {'console.activity'}),
    ('features', 'Other', 'Features and settings', 'Website sign-ups, AI, call hours, Telegram alerts and other switches',
     {'console.features_page', 'console.telegram_alerts', 'console.ai_import_switch', 'console.material_list_switch',
      'console.call_hours', 'console.call_blocks', 'console.business_kinds', 'console.self_serve_switch',
      'console.ai_helper_switch', 'console.assistant_switch'}),
]
PERM_KEYS = [p[0] for p in PERMS]
DEFAULT_PERMS = ('requests', 'requests_trial', 'customers_see')
# Never for a team member, whatever is ticked: Team itself, a customer's database link and key, database updates,
# Today, Spends and Sources (the business's own money)
OWNER_ONLY = {'console.team_page', 'console.team_action', 'console.customer_reveal', 'console.updates',
              'console.ai_calls_page', 'console.ai_calls_action', 'console.ai_call_lead',
              'console.today_page', 'console.today_telegram', 'console.spends_page', 'console.spends_action', 'console.sources_page'}
# Every signed-in member: signing out, the "nothing to show yet" page
ALWAYS = {'console.logout', 'console.no_access'}
# Where a member lands after signing in: the first of these they may open
HOME_ORDER = ['console.dashboard', 'console.requests_page', 'console.customers_list', 'console.calls_page',
              'console.followups_page', 'console.payments', 'console.partners_page', 'console.usage_page',
              'console.messages_page', 'console.tutorials', 'console.features_page', 'console.pricing_page',
              'console.activity']
MAX_TRIAL_DAYS = 90


def perm_set(member):
    raw = (member or {}).get('perms')
    if raw is None:
        return set(DEFAULT_PERMS)
    return {k for k in raw.split(',') if k in PERM_KEYS}


def endpoints_for(member):
    """The console pages and actions this member may open."""
    keys = perm_set(member)
    out = set(ALWAYS)
    for key, _g, _l, _h, eps in PERMS:
        if key in keys:
            out |= eps
    return out - OWNER_ONLY


def trial_days_cap(member):
    try:
        return max(1, min(int((member or {}).get('max_trial_days') or 14), MAX_TRIAL_DAYS))
    except (TypeError, ValueError):
        return 14


def perm_groups():
    """[(group, [(key, label, hint)])] in order, for the Team page."""
    out = []
    for key, group, label, hint, _eps in PERMS:
        if not out or out[-1][0] != group:
            out.append((group, []))
        out[-1][1].append((key, label, hint))
    return out


def clean_perms(keys):
    return ','.join(k for k in PERM_KEYS if k in set(keys or ()))


def describe(keys):
    """'Requests, See customers' for Activity."""
    keys = set(keys or ())
    return ', '.join(label for key, _g, label, _h, _e in PERMS if key in keys) or 'nothing'


def set_perms(member_id, keys, max_trial_days):
    try:
        days = max(1, min(int(max_trial_days), MAX_TRIAL_DAYS))
    except (TypeError, ValueError):
        days = 14
    with db.engine.begin() as conn:
        conn.execute(text('UPDATE public.console_members SET perms = :p, max_trial_days = :d WHERE id = :i'),
                     {'p': clean_perms(keys), 'd': days, 'i': member_id})
    return days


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
            'SELECT id, username, name, active, created_at, last_login_at, perms, max_trial_days '
            'FROM public.console_members ORDER BY created_at')).mappings()]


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


def add(username, name, perms=DEFAULT_PERMS, max_trial_days=14):
    """(member id, password): the password is shown to the owner once."""
    ensure_tables()
    password = _new_password()
    with db.engine.begin() as conn:
        taken = conn.execute(text('SELECT 1 FROM public.console_members WHERE username = :u'), {'u': username}).scalar()
        if taken:
            raise ValueError(f'"{username}" is taken.')
        mid = conn.execute(text('INSERT INTO public.console_members (username, name, password_hash, perms, max_trial_days) '
                                'VALUES (:u, :n, :p, :k, :d) RETURNING id'),
                           {'u': username, 'n': name, 'p': generate_password_hash(password), 'k': clean_perms(perms),
                            'd': max(1, min(int(max_trial_days or 14), MAX_TRIAL_DAYS))}).scalar()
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
