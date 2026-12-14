"""Self-serve trials: a business that asks for a free trial on the website sets up its own app straight away.

The website (MARKETING_SITE) stores the request as before. For every business ("Other" too), its thank-you
step offers "Set up your app now": a link to the console's public /start page carrying only a signed, single-use
token for that request (no name, phone or email in the address). There they choose their web address, login and
password; the console renames a ready-made trial (ops.claim_trial) and they sign in. No one waits for the
operator. Every self-started trial appears in the console linked to its request, with the WhatsApp follow-ups.

Buying on the website: the plan buttons open the same form (any business), then /start?plan=6m|1y. After the app is
made, the console sends them to a Razorpay payment link for that plan and back to /start/paid, which adds the plan.

    Website:  AUTO_TRIALS=1, SIGNUP_URL=https://ops.quote-room.co.in, SIGNUP_SECRET=<same as the console>
    Console:  SIGNUP_SECRET, TURNSTILE_SITE_KEY + TURNSTILE_SECRET_KEY (optional: Cloudflare's free bot check),
              SPARE_TRIALS=3 (ready-made trials kept, topped up by the daily tick and the dashboard)
"""
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request

ELIGIBLE = {'interiors', 'kitchens', 'turnkey', 'furniture', 'upvc', 'glass', 'tiles', 'construction', 'painting',
            'ceiling', 'fabrication', 'curtains', 'other'}  # marketing.BUSINESS_TYPES: everyone sets up their own app
def plan_ok(plan):
    """A plan the website's pricing cards offer now (the console's Pricing)."""
    from . import pricing
    return plan in pricing.offered()
TOKEN_HOURS = 72
MAX_PER_IP_PER_HOUR = 3


def _env(name, default=''):
    return (os.environ.get(name) or default).strip()


def _sign(text):
    return hmac.new(_env('SIGNUP_SECRET').encode(), text.encode(), hashlib.sha256).hexdigest()[:32]


def make_token(lead_id, now=None):
    exp = int((now or time.time()) + TOKEN_HOURS * 3600)
    body = f'{int(lead_id)}.{exp}'
    return f'{body}.{_sign(body)}'


def read_token(token, now=None):
    """The request's id, or None if the token is altered, expired or SIGNUP_SECRET isn't set."""
    if not _env('SIGNUP_SECRET'):
        return None
    try:
        lead_id, exp, sig = (token or '').split('.')
        if not hmac.compare_digest(sig, _sign(f'{lead_id}.{exp}')) or int(exp) < (now or time.time()):
            return None
        return int(lead_id)
    except ValueError:
        return None


SELF_SERVE_KEY = 'website_self_serve'   # the console's Features → Website sign-ups (a copy in the website's app_settings)


def self_serve_on():
    """The console's switch: businesses set up their own trial or buy a plan on the website. Off (the default): the
    website only takes their details and says we'll reach out; we call, demo, then set up a trial or a plan."""
    try:
        from .models import AppSetting
        return AppSetting.get(SELF_SERVE_KEY) == '1'
    except Exception:
        return False


def website_sells():
    """True when the website's plan buttons set up the app and take the payment (else they open WhatsApp)."""
    return (_env('AUTO_TRIALS') in ('1', 'true', 'yes', 'on') and bool(_env('SIGNUP_URL')) and bool(_env('SIGNUP_SECRET'))
            and self_serve_on())


def website_offers(business_type):
    """True if the website should offer "Set up your app now" for this request: every business, no waiting for us."""
    return website_sells() and business_type in ELIGIBLE


def setup_url(lead_id, base=None, plan=None):
    """base: the console's address (the website uses SIGNUP_URL; the console its own). plan: buying 6m / 1y."""
    url = f'{(base or _env("SIGNUP_URL")).rstrip("/")}/start?t={urllib.parse.quote(make_token(lead_id))}'
    return url + (f'&plan={plan}' if plan_ok(plan) else '')


def turnstile_site_key():
    return _env('TURNSTILE_SITE_KEY') if _env('TURNSTILE_SECRET_KEY') else ''


def turnstile_ok(response, ip=''):
    """Cloudflare Turnstile's check (only when its keys are set)."""
    secret = _env('TURNSTILE_SECRET_KEY')
    if not secret:
        return True
    data = urllib.parse.urlencode({'secret': secret, 'response': response or '', 'remoteip': ip}).encode()
    try:
        with urllib.request.urlopen('https://challenges.cloudflare.com/turnstile/v0/siteverify', data=data, timeout=8) as r:
            return bool(json.loads(r.read()).get('success'))
    except Exception:
        return False


def email_setup_link(email, name, company, url, lead_id=None):
    """Email the set-up link (a copy of the one the website shows, once email is set up). True if sent.
    lead_id: the request, so the console can see the email opened (app/emails.py)."""
    from . import emails, mailer
    first = (name or '').split(' ')[0] or 'there'
    body = f"""Hi {first},

Thanks for asking for a QuoteRoom free trial{f' for {company}' if company else ''}.

If you haven't set up your app yet, do it here (choose a password; it takes a minute):
{url}

The link works for {TOKEN_HOURS // 24} days. Your free 7-day trial starts when you set it up.

Any questions? Just reply to this email or message us on WhatsApp.

QuoteRoom
"""
    subject = 'Set up your QuoteRoom app'
    html = emails.setup_html(body, lead_id, url, subject) if lead_id else None
    return mailer.send(email, subject, body, bcc=mailer.sender(), html=html)
