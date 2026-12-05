"""The website's demo video: a silent, looping laptop recording that plays in the hero of the home and landing pages
(like a product showcase, so visitors see the app without signing up).

Log in → All Quotations → New Quotation → pick a template (every line filled in) → type the customer and sizes →
remove a line → add a line → save → open the PDF. The same video plays on phones, so a "camera" zooms in on the part
being worked on (the text would be too small on a phone otherwise), with a mouse pointer and a short caption.

Recorded on a local copy loaded with the fictional sample in templates_reel_sample.json (every name is made up),
e.g. the database used for the templates ad.

    python tools/tutorials/site_demo.py record http://localhost:5250 <workdir> <admin password file>
    python tools/tutorials/site_demo.py render <workdir>      → static/video/quoteroom-demo.mp4 + .jpg (16:9, laptops)
                                                                and quoteroom-demo-phone.mp4 + .jpg (4:3, taller, phones)
"""
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'ad_video'))

from PIL import Image, ImageDraw  # noqa: E402

from recorder import FFMPEG, Recorder  # noqa: E402
from static_ads import PAPER, TAPE, background, brand, font  # noqa: E402

VIEW = {'width': 1280, 'height': 720}      # a laptop browser window, 16:9 like the video
DPR = 2                                    # 2560x1440 screenshots, sharp when the camera zooms in
SW, SH = VIEW['width'] * DPR, VIEW['height'] * DPR
OW, OH, FPS = 1280, 720, 30
OUT_DIR = os.path.join(ROOT, 'static', 'video')
TEMPLATE = '2 BHK Full Interiors'
CUSTOMER = 'Ananya Rao'

IK = """([room, name]) => {
  const card = [...document.querySelectorAll('.room-card')].find(c => c.querySelector('input[id^=room_name_]').value === room);
  const ta = [...card.querySelectorAll('textarea.ki-name')].find(t => t.value === name);
  return ta.id.replace('item_name_', '');
}"""
QUICK = """([ik, vals]) => Object.entries(vals).forEach(([id, v]) => {
  const el = document.getElementById(id.replace('IK', ik)); el.value = v; el.dispatchEvent(new Event('input', {bubbles: true}));
})"""


class SiteRecorder(Recorder):
    """Recorder for the laptop window; each shot also stores where the camera looks (cx, cy, zoom) in screenshot px."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.look = None

    def aim(self, locator=None, zoom=1.0):
        """Point the camera at an element (followed as the page scrolls), or the whole screen."""
        self.look = (locator, zoom)

    def _centre(self, locator):
        box = locator.bounding_box()
        return ((box['x'] + box['width'] / 2) * DPR, (box['y'] + box['height'] / 2) * DPR)

    def _snap(self, caption, hold, tap=None):
        cam = self.items[-1].get('cam') if self.items else None      # the element is gone (e.g. after a tap): stay put
        if self.look and self.look[0] is not None:
            try:
                box = self.look[0].bounding_box(timeout=300)
            except Exception:
                box = None
            if box:
                zoom = self.look[1]
                cx, cy = (box['x'] + box['width'] / 2) * DPR, (box['y'] + box['height'] / 2) * DPR
                # keep the element's left edge (e.g. the item name) in view when it is wider than the camera
                half = SW / zoom / 2
                left = box['x'] * DPR - 24 * DPR
                if cx - half > left:
                    cx = max(half, left + half)
                cam = (cx, cy, zoom, max(0, left))
        elif self.look:
            cam = (SW / 2, SH / 2, self.look[1], 0)
        super()._snap(caption, hold, tap)
        self.items[-1]['cam'] = cam

    @staticmethod
    def _page_caption(text):
        t = ' '.join(text.split())
        if 'Prepared for' in t:
            return 'Opens with your cover page'
        if t.startswith('About'):
            return 'About your firm'
        if 'Next steps' in t:
            return 'Next steps, and a thank-you'
        found = [label for key, label in (('Payment', 'Payment terms'), ('Material Specification', 'Material specifications'),
                                          ('Important Notes', 'Important notes'), ('Terms', 'Terms'),
                                          ('Delivery', 'Delivery'))
                 if key.lower() in t.lower()]
        if found and 'CUSTOMER QUOTATION' not in t:
            return ', '.join(found[:3])
        return 'Every room and item, priced'

    def pdf_pages(self, data):
        """The PDF open in a browser viewer, every page scrolled through (cover, About us, the quotation, payment
        terms, specifications, notes, Next steps), each with a caption from what is on it."""
        import fitz
        doc = fitz.open(stream=data, filetype='pdf')
        for n, pg in enumerate(doc):
            caption = self._page_caption(pg.get_text())
            k = (SW * 0.72) / pg.rect.width
            pix = pg.get_pixmap(matrix=fitz.Matrix(k, k))
            full = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
            bottom = max([b[3] for b in pg.get_text('blocks')] or [pg.rect.height])       # no scrolling into blank paper
            full = full.crop((0, 0, full.width, min(full.height, int((bottom + 36) * k))))
            travel = max(0, full.height + 80 - SH)
            steps = 20 if n < 3 or caption != 'Every room and item, priced' else 12
            stops = [int(travel * ease(i / steps)) for i in range(steps + 1)]
            for i, top in enumerate(stops):
                canvas = Image.new('RGB', (SW, SH), (82, 86, 89))
                canvas.paste(full, ((SW - full.width) // 2, 40 - top))
                path = os.path.join(self.dir, f'{len(self.items):04d}-pdf.png')
                canvas.save(path)
                hold = 1.1 if i == 0 else (0.8 if i == len(stops) - 1 else 2 / FPS)
                self.items.append({'png': path, 'hold': hold, 'caption': caption, 'tap': None,
                                   'cam': (SW / 2, SH * 0.45, 1.25, (SW - full.width) / 2 - 40), 'pdf': True})
        self.items[-1]['hold'] = 1.8


def ease(x):
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, x)))


def record(base, work, password_file):
    from playwright.sync_api import sync_playwright
    password = open(password_file).read().strip()
    out = os.path.join(work, 'site')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport=VIEW, device_scale_factor=DPR).new_page()
        page.on('dialog', lambda d: d.accept())
        rec = SiteRecorder(page, out, 'site', 'QuoteRoom demo')
        ik = lambda room, name: page.evaluate(IK, [room, name])
        quick = lambda room, name, vals: page.evaluate(QUICK, [ik(room, name), vals])

        # ── log in ──
        page.goto(base + '/login')
        page.wait_for_timeout(500)
        form = page.locator('form').first
        rec.aim(form, 1.9)
        rec.shot('Log in', 0.8)
        rec.type(page.locator('input[name=username]'), 'admin', 'Log in', per_frame=1, hold=0.2)
        rec.type(page.locator('input[name=password]'), password[:10], 'Log in', per_frame=2, hold=0.1)
        page.fill('input[name=password]', password)
        rec.tap(page.locator('button[type=submit]'), 'Log in', hold=0.7, after_hold=0.1, wait=900)
        page.goto(base + '/')
        page.wait_for_timeout(400)
        close = page.locator('button[aria-label="Close the setup"]')
        if close.count():
            close.first.click()
            page.wait_for_timeout(500)

        # ── all quotations → new ──
        rec.aim(None, 1.0)
        rec.shot('All your quotations in one place', 1.6)
        new = page.locator('a:visible', has_text='New Quotation').first
        rec.aim(new, 1.6)
        rec.tap(new, 'New quotation', hold=0.9, after_hold=0.2, wait=700)

        # ── pick a template ──
        cards = page.locator('.ki-start-cards')
        rec.aim(cards, 1.7)
        rec.shot('Start from one of your templates', 1.4)
        rec.tap(page.locator('.ki-start-cards a', has_text=TEMPLATE), 'Start from one of your templates',
                hold=0.8, after_hold=0.2, wait=1200)
        rec.aim(None, 1.0)
        rec.shot('Every room, item and rate is filled in', 1.4)
        rec.aim(page.locator('#customer_name'), 2.0)
        rec.type(page.locator('#customer_name'), CUSTOMER, 'Add the customer', per_frame=1, hold=0.5)
        page.fill('#mobile', '9876500022')

        # ── type the sizes ──
        k = ik('Living Room', 'TV Unit')
        row = page.locator(f'#item_row_{k}')
        rec.aim(row, 1.5)
        rec.scroll_to(row, 'Type the sizes', offset=260, steps=8)
        rec.type(page.locator(f'#boq_{k}_lft'), '6', 'Type the sizes', per_frame=1, hold=0.2)
        rec.type(page.locator(f'#boq_{k}_lin'), '6', 'Type the sizes', per_frame=1, hold=0.2)
        rec.type(page.locator(f'#boq_{k}_wft'), '7', 'The amount works itself out', per_frame=1, hold=1.4)
        k2 = ik('Living Room', 'Wall Paneling')
        row2 = page.locator(f'#item_row_{k2}')
        rec.aim(row2, 1.5)
        rec.type(page.locator(f'#boq_{k2}_lft'), '10', 'The amount works itself out', per_frame=1, hold=0.2)
        rec.type(page.locator(f'#boq_{k2}_wft'), '8', 'The amount works itself out', per_frame=1, hold=1.0)
        quick('Living Room', 'Safety Door', {'boq_IK_lft': 3, 'boq_IK_wft': 7})
        quick('Living Room', 'Shoe Rack', {'boq_IK_lft': 3, 'boq_IK_wft': 3})

        # ── remove what isn't needed ──
        k = ik('Living Room', 'Mandir')
        row = page.locator(f'#item_row_{k}')
        rec.aim(row, 1.5)
        rec.scroll_to(row, "Remove what you don't need", offset=300, steps=4)
        rec.tap(page.locator(f'#item_row_{k} .btn-remove-item'), "Remove what you don't need", hold=0.9, after_hold=0.9)

        # ── add what is ──
        add = page.locator('#room_card_room_2 button', has_text='Add line')
        rec.aim(add, 1.9)
        rec.scroll_to(add, 'Add what you do', offset=420, steps=5)
        rec.tap(add, 'Add what you do', hold=0.7, after_hold=0.2, wait=500)
        name = page.locator('#room_card_room_2 tbody tr.item-row').last.locator('textarea.ki-name')
        rec.aim(name, 1.8)
        rec.type(name, 'crock', 'Add what you do', per_frame=1, hold=0.4)
        rec.tap(page.locator('.ki-ac-dropdown li', has_text='Crockery Unit').first, 'Add what you do', hold=0.6, after_hold=0.3)
        new_ik = name.get_attribute('id').replace('item_name_', '')
        rec.aim(page.locator(f'#item_row_{new_ik}'), 1.5)
        rec.type(page.locator(f'#boq_{new_ik}_lft'), '4', 'Add what you do', per_frame=1, hold=0.2)
        rec.type(page.locator(f'#boq_{new_ik}_wft'), '7', 'Add what you do', per_frame=1, hold=1.1)

        # ── the rest, off camera ──
        for room, item, vals in [
                ('Services', 'False Ceiling', {'item_qty_IK': 650}), ('Services', 'Electrical Wiring', {'item_qty_IK': 45}),
                ('Services', 'Painting', {'item_qty_IK': 1850}),
                ('Kitchen', 'Kitchen Base Units', {'boq_IK_lft': 11, 'boq_IK_wft': 3}),
                ('Kitchen', 'Kitchen Wall Units', {'boq_IK_lft': 11, 'boq_IK_wft': 2, 'boq_IK_win': 6}),
                ('Kitchen', 'Loft Shutters', {'boq_IK_lft': 11, 'boq_IK_wft': 1, 'boq_IK_win': 6}),
                ('Kitchen', 'Tall Unit', {'boq_IK_lft': 2, 'boq_IK_wft': 7}),
                ('Master Bedroom', 'Wardrobe', {'boq_IK_lft': 8, 'boq_IK_wft': 8}),
                ('Master Bedroom', 'Bed with Storage', {'boq_IK_lft': 6, 'boq_IK_lin': 6, 'boq_IK_wft': 6, 'boq_IK_win': 3}),
                ('Master Bedroom', 'Side Table', {'item_qty_IK': 2}),
                ('Master Bedroom', 'Headboard', {'boq_IK_lft': 6, 'boq_IK_wft': 4}),
                ('Bedroom 2', 'Wardrobe', {'boq_IK_lft': 6, 'boq_IK_wft': 8}),
                ('Bedroom 2', 'Bed with Storage', {'boq_IK_lft': 5, 'boq_IK_wft': 6, 'boq_IK_win': 6}),
                ('Bedroom 2', 'Study Table', {'boq_IK_lft': 4, 'boq_IK_wft': 2})]:
            quick(room, item, vals)
        page.wait_for_timeout(400)

        # ── save ──
        save = page.locator('button:visible', has_text='Save Quotation').last
        rec.aim(save, 1.7)
        rec.tap(save, 'Save', hold=0.9, after_hold=0.1, wait=1800)
        pid = page.url.rstrip('/').split('/')[-1]
        page.wait_for_timeout(300)
        rec.aim(None, 1.0)
        rec.shot('Saved', 1.6)

        # ── open the PDF ──
        pdf_btn = page.locator(f'a[href$="/projects/{pid}/pdf/customer"]:visible, a[href$="/projects/{pid}/pdf"]:visible').first
        if pdf_btn.count():
            rec.aim(pdf_btn, 1.7)
            pdf_btn.scroll_into_view_if_needed()
            rec._snap('Open the PDF', 1.0, tap=rec._centre(pdf_btn))
        data = page.request.get(f'{base}/projects/{pid}/pdf/customer').body()
        rec.pdf_pages(data)
        rec.save()
        browser.close()
    print('recorded', len(rec.items), 'shots in', out)


# ── render ──

def _cursor(img, x, y, s=1.0):
    d = ImageDraw.Draw(img)
    pts = [(0, 0), (0, 25), (6.5, 19), (11, 29), (15, 27.5), (10.5, 18), (19, 18)]
    pts = [(x + px * 1.15 * s, y + py * 1.15 * s) for px, py in pts]
    d.polygon(pts, fill=(255, 255, 255), outline=(20, 20, 20), width=2)


def _ripple(img, x, y, t):
    r = 10 + 26 * min(1.0, t / 0.35)
    a = int(230 * (1 - min(1.0, t / 0.45)))
    layer = Image.new('RGBA', img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    ld.ellipse([x - r, y - r, x + r, y + r], outline=TAPE + (a,), width=5)
    ld.ellipse([x - 11, y - 11, x + 11, y + 11], fill=TAPE + (min(170, a),))
    img.alpha_composite(layer)


def _caption(img, text):
    d = ImageDraw.Draw(img)
    size = 40
    while size > 26 and font(size, 'demi').getlength(text) > OW - 120:
        size -= 2
    f = font(size, 'demi')
    w = f.getlength(text)
    x0, y1 = (OW - w) / 2 - 30, OH - 30
    d.rounded_rectangle([x0, y1 - 70, x0 + w + 60, y1], radius=35, fill=(14, 34, 28, 235))
    d.text((OW / 2, y1 - 35), text, font=f, fill=PAPER, anchor='mm')


def _end_card(t):
    img = background(OW, OH)
    a = min(1.0, t / 0.4)
    brand(img, OW // 2 - 190, 210, 60)
    line = 'Quotations in minutes, not hours.'
    size = 58
    while font(size).getlength(line) > OW - 80:
        size -= 2
    d = ImageDraw.Draw(img)
    col = lambda c: tuple(int(v * a + 14 * (1 - a)) for v in c)
    d.text((OW / 2, 400), line, font=font(size), fill=col(PAPER), anchor='mm')
    d.text((OW / 2, 480), 'quote-room.co.in', font=font(40, 'demi'), fill=col(TAPE), anchor='mm')
    return img


def render(work, ow=1280, name='quoteroom-demo'):
    """ow=1280: 16:9 for laptops; ow=960: 4:3 (taller) for phones, same shots, the camera keeps the left edge in view."""
    global OW
    OW = ow
    tl = json.load(open(os.path.join(work, 'site', 'timeline.json')))
    os.makedirs(OUT_DIR, exist_ok=True)
    mp4 = os.path.join(OUT_DIR, name + '.mp4')
    cmd = [FFMPEG, '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{OW}x{OH}', '-r', str(FPS),
           '-i', '-', '-an', '-c:v', 'libx264', '-preset', 'slow', '-crf', '27', '-pix_fmt', 'yuv420p',
           '-profile:v', 'main', '-movflags', '+faststart', mp4]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    cam = None                       # (cx, cy, zoom), eased towards each shot's target
    cur, cur_target = None, None     # pointer, in screenshot px
    cache, frames, poster = {}, 0, None
    for it in tl['items']:
        if it['png'] not in cache:
            cache.clear()
            cache[it['png']] = Image.open(it['png']).convert('RGBA')
        shot = cache[it['png']]
        target = tuple(it.get('cam') or (SW / 2, SH / 2, 1.0, 0))
        target = target + (0,) * (4 - len(target))
        if it.get('tap'):
            cur_target = it['tap']
        n = max(1, round(it['hold'] * FPS))
        for f in range(n):
            t = f / FPS
            cam = target if cam is None else tuple(c + (g - c) * 0.12 for c, g in zip(cam, target))
            if cur_target is not None:
                cur = cur_target if cur is None else tuple(c + (g - c) * 0.2 for c, g in zip(cur, cur_target))
            cw = SW / cam[2]
            ch = cw * OH / OW
            if ch > SH:                                   # taller frame (phones): as much height as the screen has
                ch = SH
                cw = ch * OW / OH
            x0 = min(max(min(cam[0] - cw / 2, cam[3]), 0), SW - cw)
            y0 = min(max(cam[1] - ch / 2, 0), SH - ch)
            img = shot.crop((int(x0), int(y0), int(x0 + cw), int(y0 + ch))).resize((OW, OH), Image.LANCZOS)
            k = OW / cw
            if cur is not None and not it.get('pdf'):
                px, py = (cur[0] - x0) * k, (cur[1] - y0) * k
                if it.get('tap') and t > it['hold'] - 0.35:
                    _ripple(img, px, py, t - (it['hold'] - 0.35))
                _cursor(img, px, py)
            _caption(img, it['caption'])
            if poster is None and it['caption'].startswith('Every room'):
                poster = img.copy()
            proc.stdin.write(img.convert('RGB').tobytes())
            frames += 1
    for f in range(round(2.4 * FPS)):
        proc.stdin.write(_end_card(f / FPS).convert('RGB').tobytes())
        frames += 1
    proc.stdin.close()
    proc.wait()
    (poster or _end_card(1)).convert('RGB').save(os.path.join(OUT_DIR, name + '.jpg'), quality=80, optimize=True)
    print('wrote', mp4, f'{frames / FPS:.1f}s', f'{os.path.getsize(mp4) / 1e6:.2f} MB')


if __name__ == '__main__':
    if sys.argv[1] == 'record':
        record(*sys.argv[2:5])
    else:
        render(sys.argv[2])
        render(sys.argv[2], 960, 'quoteroom-demo-phone')
