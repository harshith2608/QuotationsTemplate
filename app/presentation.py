"""Presentation pages on the customer's quotation PDF: a title page (the firm, then "Quotation for" the client), an
"About us" page, the quotation, the terms, and a last page with the next steps and a thank-you note.

Turned on per business from the console (Features → Presentation pages), off by default. The business writes its own
About us and Next steps in Settings → Quotation PDFs, in a rich text editor (app/richtext.py: headings, colours,
alignment, lists), or they come as plain text with its price list file. Up to MAX_PHOTOS photos fill the rest of the
About us page, under the text. No About us text and no photos leaves that page out; empty Next steps prints the usual
steps (DEFAULT_STEPS).
"""
import json

KEY = 'feature_cover_pages'
ABOUT_KEY = 'about_us'
NEXT_KEY = 'next_steps'
TEXT_MAX = 20000
PHOTOS_KEY = 'about_photos'     # JSON [image ids], in order (stored in item_images, like the front page)
MAX_PHOTOS = 6
PHOTO_SIDE = 1400               # px on the long side: sharp across the page, and six of them keep the PDF light
PHOTO_GAP = 9                   # pt between photos

DEFAULT_STEPS = [
    'Go through this quotation and tell us any changes you would like.',
    'Confirm the quotation and pay the booking advance.',
    'Site measurement, then the final design and material selection.',
    'Production and installation, as per the agreed timeline.',
    'Handover, with a final walkthrough together.',
]


def enabled():
    from .models import AppSetting
    return AppSetting.get(KEY, '') == '1'


def console_status():
    return {'on': enabled()}


def set_enabled(on):
    from .models import AppSetting
    AppSetting.set(KEY, '1' if on else '')


def content():
    """{'about': [paragraphs], 'steps': [lines], 'about_html', 'steps_html'} for the PDF; the *_html ones (formatted in
    the editor) are used instead when set."""
    from . import richtext
    from .models import AppSetting
    s = AppSetting.get_many([ABOUT_KEY, NEXT_KEY])
    html = {k: richtext.clean(s[k]) if richtext.is_html(s[k]) else '' for k in (ABOUT_KEY, NEXT_KEY)}
    s = {k: '' if richtext.is_html(s[k]) else s[k] for k in (ABOUT_KEY, NEXT_KEY)}       # plain text (older / price list)
    about_html, steps_html = html[ABOUT_KEY], html[NEXT_KEY]
    about = [p.strip() for p in (s[ABOUT_KEY] or '').replace('\r', '').split('\n\n') if p.strip()]
    import re
    steps = [re.sub(r'^\s*(\d+[.)]|[•●\-–*])\s*', '', line).strip() for line in (s[NEXT_KEY] or '').splitlines()]
    steps = [x for x in steps if x] or DEFAULT_STEPS
    return {'about': about, 'steps': steps, 'about_html': about_html, 'steps_html': steps_html}


def texts():
    """The texts for the Settings editors, as HTML (plain text saved before is turned into HTML)."""
    from . import richtext
    from .models import AppSetting
    s = AppSetting.get_many([ABOUT_KEY, NEXT_KEY])
    as_html = lambda v, numbered: richtext.clean(v) if richtext.is_html(v) else richtext.from_plain(v, numbered)
    return {'about_us': as_html(s[ABOUT_KEY], False), 'next_steps': as_html(s[NEXT_KEY], True)}


def save_texts(about, steps):
    """From the editors (HTML, cleaned) or plain text."""
    from . import richtext
    from .models import AppSetting
    tidy = lambda v: richtext.clean(v) if richtext.is_html(v) else (v or '').strip()[:TEXT_MAX]
    AppSetting.set(ABOUT_KEY, tidy(about))
    AppSetting.set(NEXT_KEY, tidy(steps))


# ── Photos on the About us page ──

def photos():
    """[image ids] for the About us page, in order (only ones that still exist)."""
    from . import item_images
    from .models import AppSetting
    try:
        ids = [int(i) for i in json.loads(AppSetting.get(PHOTOS_KEY, '') or '[]')]
    except (ValueError, TypeError):
        return []
    if not ids or not item_images.ready():
        return []
    have = item_images.valid_ids(ids)
    return [i for i in ids if i in have]


def save_photos(keep, uploads):
    """From Settings: the photos kept (ids, in their order), then the new ones (bytes). A photo that can't be used is
    left out and the rest are saved. Returns the errors."""
    from . import item_images
    from .models import AppSetting
    if not item_images.ready():
        return []
    current, errors = photos(), []
    ids = list(dict.fromkeys(int(i) for i in keep if str(i).isdigit() and int(i) in current))
    if len(ids) + len(uploads) > MAX_PHOTOS:
        errors.append(f'Up to {MAX_PHOTOS} photos on the About us page: the extra ones were left out.')
    for raw in uploads[:MAX_PHOTOS - len(ids)]:
        try:
            ids.append(item_images.save_upload(raw, max_side=PHOTO_SIDE).id)
        except item_images.ImageError as exc:
            errors.append(str(exc))
    AppSetting.set(PHOTOS_KEY, json.dumps(ids) if ids else '')
    return errors


def photo_layout(sizes, width, height):
    """Photos (their (w, h), in order) in rows that fill width × height as well as they can: every way of splitting
    them into rows is tried. A row spans the width; to fill the height, photos are trimmed by a fifth at most, and rows
    that would still be too tall are made narrower and centred. Returns [(index, x, y, w, h)], y from the top."""
    n, best = len(sizes), None
    aspects = [min(max(w / h, 0.4), 3.0) for w, h in sizes]       # (a very long or tall photo is trimmed to this)
    for cuts in range(2 ** (n - 1)):
        rows, row = [], [0]
        for i in range(1, n):
            if cuts >> (i - 1) & 1:
                rows.append(row)
                row = []
            row.append(i)
        rows.append(row)
        room = height - PHOTO_GAP * (len(rows) - 1)
        if room <= 0:
            continue
        natural = [(width - PHOTO_GAP * (len(r) - 1)) / sum(aspects[i] for i in r) for r in rows]
        stretch = min(max(room / sum(natural), 0.8), 1.25)        # rows this much shorter / taller than the photos
        shrink = min(1.0, room / (sum(natural) * stretch))        # still too tall: narrower too
        placed, y, areas = [], 0.0, []
        for r, h0 in zip(rows, natural):
            h = h0 * stretch * shrink
            x = (width - sum(aspects[i] * h0 * shrink for i in r) - PHOTO_GAP * (len(r) - 1)) / 2
            for i in r:
                w = aspects[i] * h0 * shrink
                placed.append((i, x, y, w, h))
                areas.append(w * h)
                x += w + PHOTO_GAP
            y += h + PHOTO_GAP
        # the page covered, less a little for trimming and for photos of very different sizes
        score = sum(areas) / (width * height) - 0.3 * abs(1 - stretch) - 0.1 * (1 - min(areas) / max(areas))
        if best is None or score > best[0]:
            best = (score, placed)
    return best[1] if best else []


def photo_block(images):
    """A PDF flowable with the photos (jpeg bytes, in order) filling what's left of the page under the text; on a page of
    their own when there's too little room left."""
    import io
    from reportlab.lib.units import cm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Flowable

    class PhotoBlock(Flowable):
        TOP = 8                                   # pt under the text
        least = (5 if len(images) <= 3 else 8) * cm

        def __init__(self):
            super().__init__()
            self.pics = [ImageReader(io.BytesIO(d)) for d in images]
            self.placed = []

        def wrap(self, width, height):
            self.width = width
            if height < self.least:               # (taller than what's left: goes to the next page)
                self.height = self.least
                return width, self.height
            self.placed = photo_layout([p.getSize() for p in self.pics], width, height - self.TOP - 1)
            self.height = self.TOP + max((y + h for _, _, y, _, h in self.placed), default=0)
            return width, self.height

        def draw(self):
            c = self.canv
            for i, x, y, w, h in self.placed:
                iw, ih = self.pics[i].getSize()
                s = max(w / iw, h / ih)           # fills its frame; what's over is trimmed equally on both sides
                by = self.height - self.TOP - y - h
                c.saveState()
                path = c.beginPath()
                path.roundRect(x, by, w, h, 6)
                c.clipPath(path, stroke=0, fill=0)
                c.drawImage(self.pics[i], x + (w - iw * s) / 2, by + (h - ih * s) / 2, width=iw * s, height=ih * s)
                c.restoreState()

    return PhotoBlock()
