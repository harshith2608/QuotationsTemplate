"""The thank-you email to each new trial request: "Thank you for your interest in QuoteRoom… reply with a time for a
quick demo and we'll send a Google Meet link". Sent by the website as soon as a request comes in (once per request,
with its Telegram alert: marketing._after_request), when no set-up link goes out instead (self-serve off, or not a
kind of business the website sets up). Not sent to someone buying a plan.

The words are edited in the console (Features → Email to new requests): on/off, subject, a heading and the body, with
{name} (their first name) and {company} filled in. Saved in the console's state and copied to the website's
app_settings (the website reads its own copy), like the other website settings. Until saved it is on, with DEFAULTS.

Each email goes as plain text plus a designed HTML copy of the same words (the website's pine green header, a card,
a "Reply with a time" button that opens a reply, the website and WhatsApp in the footer). Replies go to the sending
mailbox (hello@…), and a hidden copy goes there too (app/mailer.py).
"""
import json
import re
from urllib.parse import quote

KEY = 'request_email'
MAX_SUBJECT, MAX_HEADING, MAX_BODY = 150, 120, 5000

DEFAULTS = {
    'on': True,
    'subject': 'Thank you for your interest in QuoteRoom',
    'heading': 'Thank you for your interest in QuoteRoom',
    'body': """Hi {name},

Thank you for your interest in QuoteRoom. We have received your free trial request for {company}.

QuoteRoom helps you make neat, accurate quotations in minutes: room by room, with your own rates, your logo and a professional PDF your customer can open on their phone.

The best way to get started is a quick demo (about 20 minutes) where we show you everything there is to know: making a quotation, your rates, the PDF, revisions, payments and more, and set up your free trial with you.

Please reply to this email with a day and time that suits you, and we'll send you a Google Meet link for it.

Looking forward to speaking with you.

Warm regards,
Team QuoteRoom""",
}



def _clip(v, n):
    return str(v if v is not None else '').replace('\r\n', '\n').strip()[:n]


def clean(raw):
    """The settings from the console's form (or stored JSON): {'on', 'subject', 'heading', 'body'}, empty fields
    falling back to the defaults."""
    raw = raw if isinstance(raw, dict) else {}
    on = raw.get('on')
    return {'on': on in (True, '1', 'on', 'true', 1) if on is not None else DEFAULTS['on'],
            'subject': ' '.join(_clip(raw.get('subject'), MAX_SUBJECT).split()) or DEFAULTS['subject'],
            'heading': ' '.join(_clip(raw.get('heading'), MAX_HEADING).split()),
            'body': _clip(raw.get('body'), MAX_BODY) or DEFAULTS['body']}


def parse(value):
    """Stored JSON → settings (the defaults when nothing is saved or it can't be read)."""
    if not value:
        return dict(DEFAULTS)
    try:
        return clean(json.loads(value))
    except (TypeError, ValueError):
        return dict(DEFAULTS)


def settings():
    """The settings this app sees: the console reads the console's copy, the website its own."""
    from . import platform_switch
    try:
        return parse(platform_switch.shared(KEY))
    except Exception:
        return dict(DEFAULTS)


def _fill(text, name, company):
    first = (name or '').strip().split(' ')[0] or 'there'
    return (text.replace('{name}', first)
                .replace('{company}', (company or '').strip() or 'your business'))


def _website():
    """The website's address: this request's (the website sends the email), else quote-room.co.in."""
    from flask import has_request_context, request
    from .marketing import marketing_enabled
    try:
        if has_request_context() and marketing_enabled() and not request.host.endswith('.vercel.app'):
            return request.url_root.rstrip('/')
    except Exception:
        pass
    return 'https://quote-room.co.in'


def compose(cfg, name, company):
    """(subject, text, html) for this request (the designed look: app/email_design.py)."""
    from . import email_design, mailer
    subject = _fill(cfg['subject'], name, company)
    body = _fill(cfg['body'], name, company)
    heading = _fill(cfg.get('heading') or '', name, company)
    site, wa = _website(), email_design.whatsapp()
    footer_text = '\n'.join(filter(None, ['', '—', site.replace('https://', ''),
                                          f'WhatsApp: +{wa[:2]} {wa[2:]}' if wa else '']))
    text = body.rstrip() + '\n' + footer_text + '\n'
    reply = (f'mailto:{mailer.sender()}?subject={quote("Re: " + subject)}'
             f'&body={quote("My convenient time for the demo: ")}')
    page = email_design.page(body, subject, heading=heading, site=site,
                             extra=email_design.button(reply, 'Reply with a time that suits you'),
                             note="You're getting this email because you asked for a QuoteRoom free trial.")
    return subject, text, page


def send(to, name, company):
    """Email this request (if switched on). True if sent; never raises."""
    from . import mailer
    try:
        cfg = settings()
        if not cfg['on'] or not to or '@' not in to or not mailer.enabled():
            return False
        subject, text, page = compose(cfg, name, company)
        return mailer.send(to, subject, text, html=page, bcc=mailer.sender())
    except Exception:
        return False
