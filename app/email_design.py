"""The designed look of every email QuoteRoom sends to businesses (trial requests, trials, customers): the website's
pine green header with the QuoteRoom name and its yellow line, the words in a white card, links as green buttons,
"Label: value" lines (Business:, Plan:, Receipt:…) in a soft green box, and the website and WhatsApp in the footer.

The words stay plain text everywhere (console → Messages edits them, app/texts.py; the email to new requests is edited
in console → Features): page() turns them into the HTML copy sent with the text, so the email reads the same in a mail
app that shows only text. In the text:
    * a blank line starts a new paragraph;
    * a line that is only a link becomes a button (its label from `buttons`, else "Open link");
    * a line that ends with a link listed in `buttons` ("Choose a plan in your app: https://…") keeps its words and the
      link becomes that button under them;
    * a paragraph whose every line is "Label: value" becomes a details box;
    * other links stay links in the text.
Not for the operator's own notes (payment received, call booked…) or a business's emails to its customers.
"""
import html as html_lib
import os
import re

# The website's colours (templates/marketing/_base.html)
PINE, PINE_SOFT, TAPE, PAPER, INK, MUTED, LINE = '#1f4d3f', '#e3ece7', '#f2b705', '#f5f6f2', '#16231f', '#56655f', '#d8ddd7'
URL_RE = re.compile(r'https?://[^\s<>"\')\]]+')
_DETAIL_RE = re.compile(r'^([A-Z][A-Za-z ]{1,24}):\s+(\S.*)$')
TAGLINE = 'Quotations for interior businesses, made simple'


def website():
    return (os.environ.get('MARKETING_SITE_ADDRESS') or 'https://quote-room.co.in').strip().rstrip('/')


def whatsapp():
    """The business WhatsApp number for the footer (MARKETING_WHATSAPP, digits with the country code), or ''."""
    digits = re.sub(r'\D', '', os.environ.get('MARKETING_WHATSAPP') or '') or '916301598072'
    return '' if digits.endswith('9999999999') else digits


def _e(s):
    return html_lib.escape(s or '')


def button(url, label, href=None):
    """A green button (also for callers' own extra buttons)."""
    href = href or (lambda u: u)
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:6px 0 18px 0"><tr>'
            f'<td style="background:{PINE};border-radius:8px">'
            f'<a href="{_e(href(url))}" style="display:inline-block;padding:12px 22px;color:#ffffff;text-decoration:none;'
            f'font-weight:bold;font-size:15px;font-family:Arial,Helvetica,sans-serif">{_e(label)}</a></td></tr></table>')


def _inline(text, href):
    parts, last = [], 0
    for m in URL_RE.finditer(text):
        url = m.group(0).rstrip('.,;:!?')
        parts.append(_e(text[last:m.start()]))
        parts.append(f'<a href="{_e(href(url))}" style="color:{PINE};font-weight:bold;word-break:break-all">{_e(url)}</a>')
        last = m.start() + len(url)
    parts.append(_e(text[last:]))
    return ''.join(parts)


def _details(lines, href):
    rows = []
    for line in lines:
        label, value = _DETAIL_RE.match(line).groups()
        rows.append(f'<tr><td style="padding:6px 14px 6px 0;color:{MUTED};font-size:14px;white-space:nowrap;vertical-align:top">'
                    f'{_e(label)}</td><td style="padding:6px 0;color:{INK};font-size:14px;font-weight:bold">'
                    f'{_inline(value, href)}</td></tr>')
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="background:{PINE_SOFT};'
            f'border-radius:8px;margin:0 0 18px 0"><tr><td style="padding:10px 16px">'
            f'<table role="presentation" cellpadding="0" cellspacing="0">{"".join(rows)}</table></td></tr></table>')


def body_html(body, buttons=None, href=None):
    """The words as HTML blocks (paragraphs, buttons, details boxes)."""
    buttons = buttons or {}
    href = href or (lambda u: u)
    out = []
    for para in re.split(r'\n\s*\n', (body or '').strip()):
        lines = [l.rstrip() for l in para.split('\n') if l.strip()]
        if not lines:
            continue
        if len(lines) >= 2 and all(_DETAIL_RE.match(l) for l in lines):
            out.append(_details(lines, href))
            for l in lines:                       # a value that is a button's link: the button under the box
                v = _DETAIL_RE.match(l).group(2).strip().rstrip('.')
                if v in buttons:
                    out.append(button(v, buttons[v], href))
            continue
        text_lines = []

        def flush():
            if text_lines:
                out.append(f'<p style="margin:0 0 16px 0">{"<br>".join(_inline(l, href) for l in text_lines)}</p>')
                text_lines.clear()

        for line in lines:
            only = URL_RE.fullmatch(line.strip().rstrip('.'))
            tail = URL_RE.search(line)
            if only:
                flush()
                url = only.group(0)
                out.append(button(url, buttons.get(url, 'Open link'), href))
            elif tail and tail.end() >= len(line.rstrip('. ')) and tail.group(0).rstrip('.,;:!?') in buttons:
                url = tail.group(0).rstrip('.,;:!?')
                words = line[:tail.start()].rstrip(' :')
                if words:
                    text_lines.append(words + ':' if not words.endswith((':', '.', '!', '?')) else words)
                flush()
                out.append(button(url, buttons[url], href))
            else:
                text_lines.append(line)
        flush()
    return ''.join(out)


def page(body, subject='', heading=None, buttons=None, href=None, pixel='', extra='', note='', site=None):
    """The whole email as HTML. heading: the big line at the top (default: the subject; '' for none). buttons: {url:
    label}. href: how links are written (the console's click tracking). pixel: the open image's address. extra: more
    HTML after the words (e.g. a reply button). note: a small line in the footer (why they're getting it). site: the
    website's address for the footer (default quote-room.co.in)."""
    head = subject if heading is None else heading
    site, wa = (site or website()).rstrip('/'), whatsapp()
    href_ = href or (lambda u: u)
    wa_line = (f' &nbsp;·&nbsp; <a href="https://wa.me/{wa}" style="color:{PINE};text-decoration:none">WhatsApp '
               f'+{wa[:2]} {_e(wa[2:])}</a>') if wa else ''
    head_row = (f'<tr><td style="padding:0 32px 10px 32px;font-size:22px;line-height:1.3;font-weight:bold;color:{INK};'
                f'font-family:Arial,Helvetica,sans-serif">{_e(head)}</td></tr>') if head else ''
    img = f'<img src="{_e(pixel)}" width="1" height="1" alt="" style="display:block;border:0">' if pixel else ''
    note_row = f'<div style="margin-top:4px">{_e(note)}</div>' if note else ''
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_e(subject)}</title></head>
<body style="margin:0;padding:0;background:{PAPER}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{PAPER}">
<tr><td align="center" style="padding:24px 12px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:600px;background:#ffffff;border:1px solid {LINE};border-radius:12px;overflow:hidden;font-family:Arial,Helvetica,sans-serif">
    <tr><td style="background:{PINE};padding:26px 32px">
      <span style="font-size:24px;font-weight:bold;color:#ffffff;letter-spacing:.3px">Quote<span style="color:{TAPE}">Room</span></span>
      <div style="font-size:13px;color:{PINE_SOFT};margin-top:4px">{TAGLINE}</div>
    </td></tr>
    <tr><td style="height:5px;background:{TAPE};font-size:0;line-height:0">&nbsp;</td></tr>
    <tr><td style="height:28px;font-size:0;line-height:0">&nbsp;</td></tr>
    {head_row}
    <tr><td style="padding:8px 32px 12px 32px;font-size:15px;line-height:1.6;color:{INK}">{body_html(body, buttons, href_)}{extra}</td></tr>
    <tr><td style="background:{PINE_SOFT};padding:16px 32px;font-size:13px;line-height:1.5;color:{MUTED}">
      <a href="{_e(href_(site))}" style="color:{PINE};font-weight:bold;text-decoration:none">{_e(site.replace('https://', ''))}</a>{wa_line}
      {note_row}{img}
    </td></tr>
  </table>
</td></tr>
</table>
</body></html>"""
