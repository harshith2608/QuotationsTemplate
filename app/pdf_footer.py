"""The firm's contact line at the foot of the quotation PDFs (Settings → Quotation PDFs → Footer): Instagram, WhatsApp,
email and website (each only if they have one), centred under a thin line, on every page except the first (the title page, or page 1 with the header that
already has their details). Each one is a link (instagram.com, wa.me, mailto, the website). Off until they switch it on.

Empty WhatsApp / email: their Company phone and email are used. A quotation from another company (Other companies)
shows that company's phone and email, and no Instagram or website (they are the main firm's).

Quotation PDFs only (both, and revisions); not invoices or the photo pages (pictures of their own). The PDF's bottom
margin (2 cm) has room for it, also inside a page border (20 pt in from the edge).

Stored in app_settings (no database update needed): pdf_footer ('1' on), pdf_footer_instagram, pdf_footer_whatsapp,
pdf_footer_email, pdf_footer_website.
"""
import re

ON_KEY = 'pdf_footer'
FIELDS = {'instagram': 'pdf_footer_instagram', 'whatsapp': 'pdf_footer_whatsapp', 'email': 'pdf_footer_email',
          'website': 'pdf_footer_website'}
MAX_LEN = 80
BASELINE = 30            # points up from the paper's bottom edge (a page border sits at 20)
SIZE = 8


def on():
    from .models import AppSetting
    return AppSetting.get(ON_KEY, '') == '1'


def saved():
    """{'instagram', 'whatsapp', 'email', 'website'}: as typed in Settings ('' when empty)."""
    from .models import AppSetting
    return {k: AppSetting.get(key, '') or '' for k, key in FIELDS.items()}


def instagram_handle(value):
    """'@handle' from '@handle', 'handle' or an instagram.com link; '' if it isn't one."""
    v = (value or '').strip()
    m = re.match(r'^(?:https?://)?(?:www\.)?instagram\.com/([^/?#\s]+)', v, re.I)
    if m:
        v = m.group(1)
    v = v.lstrip('@').strip()
    return f'@{v}' if re.fullmatch(r'[A-Za-z0-9._]{1,30}', v) else ''


def website(value):
    """'www.firm.com' (shown) from 'https://www.firm.com/' or 'firm.com'; '' if it isn't a web address."""
    v = re.sub(r'^https?://', '', (value or '').strip(), flags=re.I).rstrip('/')
    return v if re.fullmatch(r'[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/[^\s]*)?', v) else ''


def wa_digits(phone):
    """The number for a wa.me link: digits only, with India's 91 in front of a 10-digit mobile."""
    d = re.sub(r'\D', '', phone or '')
    return '91' + d if len(d) == 10 else d


def save(form):
    """From Settings → Quotation PDFs. Returns a list of problems (nothing saved for a field that has one)."""
    from .models import AppSetting
    errors = []
    if ON_KEY not in form:
        return errors
    AppSetting.set(ON_KEY, '1' if '1' in form.getlist(ON_KEY) else '')
    for k, key in FIELDS.items():
        if key not in form:                          # (switched on or off by itself: the details stay)
            continue
        value = (form.get(key) or '').strip()[:MAX_LEN]
        if k == 'instagram' and value:
            handle = instagram_handle(value)
            if not handle:
                errors.append('Footer: type your Instagram name like @yourfirm (letters, numbers, dots and underscores).')
                continue
            value = handle
        elif k == 'email' and value and not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', value):
            errors.append('Footer: that email address doesn\'t look right.')
            continue
        elif k == 'website' and value:
            if not website(value):
                errors.append('Footer: type your website like www.yourfirm.com.')
                continue
            value = website(value)
        elif k == 'whatsapp' and value and len(re.sub(r'\D', '', value)) < 8:
            errors.append('Footer: type the WhatsApp number with its digits (like +91 98480 12345).')
            continue
        AppSetting.set(key, value)
    return errors


def items(project_id=None):
    """[(label, text, link)] for this quotation's footer, or [] when it's off or there is nothing to show."""
    if not on():
        return []
    from .branding import get_brand
    mine = saved()
    brand = get_brand()                            # the quotation's company (profiles.apply), else the main one
    other = bool(brand.get('profile_id'))
    insta = '' if other else instagram_handle(mine['instagram'])
    phone = (brand.get('phone') or '') if other else (mine['whatsapp'] or brand.get('phone') or '')
    email = (brand.get('email') or '') if other else (mine['email'] or brand.get('email') or '')
    out = []
    if insta:
        out.append(('Instagram', insta, f'https://instagram.com/{insta[1:]}'))
    if phone.strip():
        out.append(('WhatsApp', phone.strip(), f'https://wa.me/{wa_digits(phone)}' if wa_digits(phone) else ''))
    if email.strip():
        out.append(('Email', email.strip(), f'mailto:{email.strip()}'))
    site = '' if other else website(mine['website'])
    if site:
        out.append(('Website', site, f'https://{site}'))
    return out


def draw(c, parts, colour, page_size, left=None, right=None):
    """The contact line, centred, under a thin line: bold labels in `colour`, values in dark grey; links on each."""
    from reportlab.lib import colors
    from . import pdf_look
    w, _ = page_size
    left = 1.5 * 72 / 2.54 if left is None else left
    right = w - left if right is None else right
    bold, regular = pdf_look.fonts()['b'], pdf_look.fonts()['r']
    gap = '   •   '
    size = SIZE
    while True:
        segs = []
        for i, (label, text, link) in enumerate(parts):
            if i:
                segs.append((gap, regular, colors.HexColor('#9e9e9e'), ''))
            segs.append((label + '  ', bold, colour, link))
            segs.append((text, regular, colors.HexColor('#424242'), link))
        total = sum(c.stringWidth(s, f, size) for s, f, _, _ in segs)
        if total <= right - left or size <= 6:
            break
        size -= 0.5
    c.saveState()
    c.setStrokeColor(colors.HexColor('#d6d6d6'))
    c.setLineWidth(0.5)
    c.line(left, BASELINE + size + 5, right, BASELINE + size + 5)
    x = left + max(0, (right - left - total) / 2)
    for s, font, col, link in segs:
        c.setFont(font, size)
        c.setFillColor(col)
        c.drawString(x, BASELINE, s)
        sw = c.stringWidth(s, font, size)
        if link:
            c.linkURL(link, (x, BASELINE - 2, x + sw, BASELINE + size), relative=0)
        x += sw
    c.restoreState()


def canvas_class(parts, colour, base=None):
    """A canvas that puts the footer on each finished page but the first."""
    if base is None:
        from reportlab.pdfgen.canvas import Canvas as base

    class FooterCanvas(base):
        def showPage(self):
            if self.getPageNumber() > 1:
                draw(self, parts, colour, self._pagesize)
            super().showPage()

    return FooterCanvas
