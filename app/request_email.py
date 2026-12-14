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
import html as html_lib
import json
import os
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

# The website's colours (templates/marketing/_base.html): pine, its soft tint, the yellow tape, paper, ink
PINE, PINE_SOFT, TAPE, PAPER, INK, MUTED, LINE = '#1f4d3f', '#e3ece7', '#f2b705', '#f5f6f2', '#16231f', '#56655f', '#d8ddd7'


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


def _whatsapp():
    digits = re.sub(r'\D', '', os.environ.get('MARKETING_WHATSAPP') or '')
    return digits if len(digits) >= 10 and not digits.endswith('9999999999') else ''


def compose(cfg, name, company):
    """(subject, text, html) for this request."""
    from . import mailer
    subject = _fill(cfg['subject'], name, company)
    body = _fill(cfg['body'], name, company)
    heading = _fill(cfg.get('heading') or '', name, company)
    site, wa = _website(), _whatsapp()
    footer_text = '\n'.join(filter(None, ['', '—', site.replace('https://', ''),
                                          f'WhatsApp: +{wa[:2]} {wa[2:]}' if wa else '']))
    text = body.rstrip() + '\n' + footer_text + '\n'
    return subject, text, _html(subject, heading, body, site, wa, mailer.sender())


def _paras(body):
    out = []
    url_re = re.compile(r'https?://[^\s<>"\')\]]+')
    for para in re.split(r'\n\s*\n', body.strip()):
        parts, last = [], 0
        for m in url_re.finditer(para):
            url = m.group(0).rstrip('.,;:!?')
            parts.append(html_lib.escape(para[last:m.start()]))
            parts.append(f'<a href="{html_lib.escape(url)}" style="color:{PINE};font-weight:bold">{html_lib.escape(url)}</a>')
            last = m.start() + len(url)
        parts.append(html_lib.escape(para[last:]))
        out.append(f'<p style="margin:0 0 16px 0">{"".join(parts).replace(chr(10), "<br>")}</p>')
    return ''.join(out)


def _html(subject, heading, body, site, wa, reply_to):
    e = html_lib.escape
    reply = f'mailto:{reply_to}?subject={quote("Re: " + subject)}&body={quote("My convenient time for the demo: ")}'
    wa_line = (f' &nbsp;·&nbsp; <a href="https://wa.me/{wa}" style="color:{PINE};text-decoration:none">WhatsApp '
               f'+{wa[:2]} {e(wa[2:])}</a>') if wa else ''
    head = (f'<tr><td style="padding:0 32px 8px 32px;font-size:22px;line-height:1.3;font-weight:bold;color:{INK}">'
            f'{e(heading)}</td></tr>') if heading else ''
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(subject)}</title></head>
<body style="margin:0;padding:0;background:{PAPER}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PAPER}">
<tr><td align="center" style="padding:24px 12px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:600px;background:#ffffff;border:1px solid {LINE};border-radius:12px;overflow:hidden;font-family:Arial,Helvetica,sans-serif">
    <tr><td style="background:{PINE};padding:26px 32px">
      <span style="font-size:24px;font-weight:bold;color:#ffffff;letter-spacing:.3px">Quote<span style="color:{TAPE}">Room</span></span>
      <div style="font-size:13px;color:{PINE_SOFT};margin-top:4px">Quotations for interior businesses, made simple</div>
    </td></tr>
    <tr><td style="height:5px;background:{TAPE};font-size:0;line-height:0">&nbsp;</td></tr>
    <tr><td style="height:28px;font-size:0;line-height:0">&nbsp;</td></tr>
    {head}
    <tr><td style="padding:8px 32px 4px 32px;font-size:15px;line-height:1.6;color:{INK}">{_paras(body)}</td></tr>
    <tr><td style="padding:4px 32px 30px 32px">
      <a href="{e(reply)}" style="display:inline-block;background:{PINE};color:#ffffff;text-decoration:none;font-weight:bold;
         font-size:15px;padding:12px 22px;border-radius:8px">Reply with a time that suits you</a>
    </td></tr>
    <tr><td style="background:{PINE_SOFT};padding:16px 32px;font-size:13px;line-height:1.5;color:{MUTED}">
      <a href="{e(site)}" style="color:{PINE};font-weight:bold;text-decoration:none">{e(site.replace('https://', ''))}</a>{wa_line}
      <div style="margin-top:4px">You're getting this email because you asked for a QuoteRoom free trial.</div>
    </td></tr>
  </table>
</td></tr>
</table>
</body></html>"""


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
