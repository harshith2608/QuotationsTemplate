"""Ad with voice-over 'Set up your templates once': QuoteRoom → six templates → pick one, every line filled in → type
the sizes → remove / add a line → save, PDF → the same quotation on a laptop → Connect with us.

The app is shown on a PHONE, from the screens recorded by tools/tutorials/templates_ad_screens.py. The voice-over is
Azure's Indian English voice "Rehaan" (15% quicker) (key in ~/.azure_speech_key, region Central India; generated once and kept in
ad-videos/vo-templates/). Each scene lasts as long as its line.

    python tools/ad_video/ad_templates_vo.py <workdir>          → ad-videos/ad-templates-9x16.mp4 (reels) and -4x5.mp4 (feed)
    python tools/ad_video/ad_templates_vo.py <workdir> stills   → ad-videos/ad-templates-frames-<fmt>.png
"""
import json
import math
import os
import subprocess
import sys
import wave

import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw

from carousel_lost_jobs import rich_pill, rich_text, rich_width
from music import make_music
from reel_tape_to_invoice import LOGO, back_out, ease, phase
from static_ads import MUTED, OUT, PAPER, TAPE, background, brand, font, phone, rounded_mask, shadowed

FPS = 30
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
VOICE = 'en-IN-RehaanNeural'
RATE = '+15%'                 # Rehaan reads slowly; the owner wanted it quicker
GAP_MS = 700
REGION = 'centralindia'
VO_DIR = os.path.join(OUT, 'vo-templates')

# (scene, spoken line, extra seconds after the line)
LINES = [
    ('intro', 'Meet QuoteRoom. Quotations for your interiors business, made in minutes.', 0.3),
    ('templates', 'Set up your templates once.', 2.2),
    ('pick', 'New quotation? Just pick one. Every room, item and rate is already filled in.', 0.3),
    ('sizes', 'Type the sizes, and the amounts work themselves out.', 0.8),
    ('edit', "Remove what you don't need. Add what you do.", 0.9),
    ('save', "Save, and it's ready. A clean PDF to send on WhatsApp.", 0.4),
    ('laptop', 'Same quotation on your laptop too.', 0.4),
    ('end', 'QuoteRoom. Quotations in minutes, not hours. Connect with us at quote-room dot co dot in.', 1.0),
]
TEMPLATE_NAMES = ['1 BHK Basic', '2 BHK Full Interiors', '3 BHK Premium', 'Modular Kitchen', 'Wardrobes Only', 'Office & Shop']

# Where things go. 9x16: heading on top, phone below. 4x5: heading on the left, phone on the right.
LAYOUTS = {
    '9x16': dict(size=(1080, 1920), side=False, text_x=60, text_w=960, title_y=220, title=74, sub=40,
                 phone_w=640, phone_x=220, phone_top=500, end_y=860),
    '4x5': dict(size=(1080, 1350), side=True, text_x=56, text_w=470, title_y=300, title=62, sub=34,
                phone_w=500, phone_x=548, phone_top=70, end_y=560),
}


# ── voice-over ──

def voice_lines():
    """[(wav path, seconds)] for LINES: the whole script read in ONE take (so it flows like one person talking), then
    cut into lines at the pauses between them. Made with Azure once; made again when the script or voice changes."""
    os.makedirs(VO_DIR, exist_ok=True)
    take = os.path.join(VO_DIR, 'take.wav')
    spec = f'{VOICE}|{RATE}|' + '|'.join(t for _, t, _ in LINES)
    if not (os.path.exists(take) and os.path.exists(take + '.txt') and open(take + '.txt').read() == spec):
        key = open(os.path.expanduser('~/.azure_speech_key')).read().strip()
        body = f'<break time="{GAP_MS}ms"/>'.join(t.replace('&', 'and') for _, t, _ in LINES)
        ssml = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-IN">'
                f'<voice name="{VOICE}"><prosody rate="{RATE}">{body}</prosody></voice></speak>')
        r = subprocess.run(['curl', '-s', '-o', take, '-w', '%{http_code}', '-X', 'POST',
                            f'https://{REGION}.tts.speech.microsoft.com/cognitiveservices/v1',
                            '-H', 'Ocp-Apim-Subscription-Key: ' + key, '-H', 'Content-Type: application/ssml+xml',
                            '-H', 'X-Microsoft-OutputFormat: riff-48khz-16bit-mono-pcm', '-H', 'User-Agent: quoteroom-ads',
                            '--data-binary', ssml], capture_output=True, text=True)
        if r.stdout != '200':
            sys.exit(f'Azure voice failed ({r.stdout})')
        open(take + '.txt', 'w').write(spec)
    with wave.open(take) as w:
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    # the pauses between lines: the longest quiet stretches (a line's own commas and full stops are shorter)
    win = int(rate * 0.02)
    loud = np.abs(data[:len(data) // win * win].reshape(-1, win).astype(float)).max(axis=1) > 600
    gaps, start = [], None
    for i, v in enumerate(loud):
        if not v and start is None:
            start = i
        elif v and start is not None:
            if start > 0:
                gaps.append((i - start, start, i))
            start = None
    gaps = sorted(sorted(gaps, reverse=True)[:len(LINES) - 1], key=lambda g: g[1])
    if len(gaps) != len(LINES) - 1:
        sys.exit('Could not find the pauses between the lines')
    cuts = [0] + [((a + b) // 2) * win for _, a, b in gaps] + [len(data)]
    out = []
    for i in range(len(LINES)):
        path = os.path.join(VO_DIR, f'line-{i}.wav')
        piece = data[cuts[i]:cuts[i + 1]]
        nz = np.nonzero(np.abs(piece) > 300)[0]                      # trim the quiet ends
        piece = piece[max(0, nz[0] - int(rate * 0.03)):nz[-1] + int(rate * 0.12)] if len(nz) else piece
        with wave.open(path, 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
            w.writeframes(piece.tobytes())
        out.append((path, len(piece) / rate))
    return out


def voice_track(lines, starts, total, path, rate=48000):
    track = np.zeros(int((total + 0.5) * rate))
    for (wav, _), start in zip(lines, starts):
        with wave.open(wav) as w:
            data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(float)
        i = int((start + 0.15) * rate)
        track[i:i + len(data)] += data[:len(track) - i]
    with wave.open(path, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(np.clip(track, -32767, 32767).astype(np.int16).tobytes())
    return path


# ── the recorded screens ──

def load(workdir):
    d = os.path.join(workdir, 'tplad')
    items = json.load(open(os.path.join(d, 'timeline.json')))['items']
    segs = {}
    for it in items:
        segs.setdefault(it['caption'], []).append(it)
    cache = {}

    def img(path):
        if path not in cache:
            cache[path] = Image.open(path).convert('RGB')
        return cache[path]
    import fitz
    doc = fitz.open(os.path.join(d, 'quotation.pdf'))
    pg = doc[0]
    pix = pg.get_pixmap(matrix=fitz.Matrix(1600 / pg.rect.width, 1600 / pg.rect.width))
    pdf = Image.frombytes('RGB', (pix.width, pix.height), pix.samples)
    return {'segs': segs, 'img': img, 'pdf': pdf, 'laptop': Image.open(os.path.join(d, 'laptop.png')).convert('RGB'),
            'buttons': template_buttons(img(segs['templates'][0]['png']))}


def template_buttons(screen):
    """The six template buttons on New Quotation (screenshot pixels): their dark blue boxes."""
    navy = lambda p: p[2] > 90 and p[0] < 70 and p[1] < 80
    boxes, start = [], None
    for y in range(300, screen.height - 300):
        on = navy(screen.getpixel((90, y)))
        if on and start is None:
            start = y
        elif not on and start is not None:
            if y - start > 40:
                xs = [x for x in range(40, screen.width - 40) if navy(screen.getpixel((x, (start + y) // 2)))]
                boxes.append((min(xs), start, max(xs), y))
            start = None
    return boxes[-6:]


def play(items, t, dur):
    """The recorded frame showing at t of a scene `dur` long (the recording's timing stretched to fit), its tap and
    how long ago the tap began."""
    total = sum(it['hold'] for it in items)
    k = dur / total
    acc = 0.0
    for it in items:
        h = it['hold'] * k
        if t < acc + h or it is items[-1]:
            return it, t - acc
        acc += h


# ── drawing ──

class Canvas:
    def __init__(self, fmt, S):
        self.L = L = LAYOUTS[fmt]
        self.W, self.H = L['size']
        self.bg = background(self.W, self.H).convert('RGBA')
        self.S = S

    def new(self):
        img = self.bg.copy()
        brand(img, self.L['text_x'], 70 if not self.L['side'] else 60, 44 if not self.L['side'] else 38)
        return img

    def wrap(self, text, size, weight, width):
        words, lines, cur = text.split(), [], ''
        for w in words:
            test = (cur + ' ' + w).strip()
            if rich_width(test, size, weight) > width and cur:
                lines.append(cur); cur = w
            else:
                cur = test
        return lines + [cur]

    def heading(self, img, title, sub, t, accent=None, y=None, width=None):
        L = self.L
        d = ImageDraw.Draw(img)
        a = phase(t, 0.0, 0.35)
        col = lambda c: tuple(int(v * a + 14 * (1 - a)) for v in c)
        y = (y or L['title_y']) + int(26 * (1 - a))
        size = L['title']
        width = width or L['text_w']
        lines = self.wrap(title, size, 'heavy', width)
        while len(lines) > (3 if L['side'] else 2) and size > 40:
            size -= 4
            lines = self.wrap(title, size, 'heavy', width)
        for i, line in enumerate(lines):
            rich_text(d, (L['text_x'], y), line, size, 'heavy', col(accent if (accent and i == len(lines) - 1) else PAPER))
            y += int(size * 1.15)
        if sub:
            y += 14
            for line in self.wrap(sub, L['sub'], 'demi', L['text_w']):
                rich_text(d, (L['text_x'], y), line, L['sub'], 'demi', col(MUTED))
                y += int(L['sub'] * 1.3)

    def phone(self, img, screen, tap=None, tap_t=None, rise=1.0, marks=()):
        L = self.L
        ph, pad = phone(screen, L['phone_w'])
        y0 = L['phone_top'] + int((self.H - L['phone_top']) * (1 - rise))
        img.alpha_composite(ph, (L['phone_x'] - pad, y0 - pad))
        bezel = int(L['phone_w'] * 0.03)
        k = (L['phone_w'] - 2 * bezel) / screen.width
        to = lambda x, y: (L['phone_x'] + bezel + x * k, y0 + bezel + y * k)
        layer = Image.new('RGBA', img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        for (x0, y_0, x1, y_1), alpha in marks:                 # yellow outlines round the template buttons
            if alpha > 0:
                (a, b), (c, e) = to(x0, y_0), to(x1, y_1)
                ld.rounded_rectangle([a - 6, b - 6, c + 6, e + 6], radius=14, outline=TAPE + (int(255 * alpha),), width=6)
        if tap is not None and tap_t is not None and tap_t < 0.9:
            cx, cy = to(*tap)
            r = 16 + 30 * min(1.0, tap_t / 0.6)
            alpha = int(230 * (1 - min(1.0, tap_t / 0.9)))
            ld.ellipse([cx - r, cy - r, cx + r, cy + r], outline=TAPE + (alpha,), width=6)
            ld.ellipse([cx - 12, cy - 12, cx + 12, cy + 12], fill=TAPE + (min(210, alpha),))
        img.alpha_composite(layer)

    def recorded(self, img, names, t, dur):
        items = [it for n in names for it in self.S['segs'][n]]
        it, since = play(items, t, dur)
        self.phone(img, self.S['img'](it['png']), it.get('tap'), since if it.get('tap') else None)

    def card(self, img, pic, box, t, start=0.0):
        """A picture as a big card (the PDF), popping in."""
        a = phase(t, start, start + 0.4)
        if a <= 0:
            return
        x, y, w, h = box
        k = min(w / pic.width, h / pic.height)
        pic = pic.resize((int(pic.width * k * (0.92 + 0.08 * a)), int(pic.height * k * (0.92 + 0.08 * a))), Image.LANCZOS)
        im = pic.convert('RGBA')
        im.putalpha(rounded_mask(im.size, 18))
        sh, pad = shadowed(im, 18, blur=26, alpha=int(170 * a), pad=40)
        if a < 1:
            sh.putalpha(sh.getchannel('A').point(lambda v: int(v * a)))
        img.alpha_composite(sh, (int(x + (w - im.width) / 2 - pad), int(y + (h - im.height) / 2 - pad + 30 * (1 - a))))

    def laptop(self, img, screen, t):
        L = self.L
        lw = 940 if not L['side'] else 760
        bez = 14
        sh_ = int(screen.height * lw / screen.width)
        lid = Image.new('RGBA', (lw + 2 * bez, sh_ + 2 * bez), (0, 0, 0, 0))
        d = ImageDraw.Draw(lid)
        d.rounded_rectangle([0, 0, lid.width - 1, lid.height - 1], radius=20, fill=(12, 20, 17, 255))
        d.rounded_rectangle([2, 2, lid.width - 3, lid.height - 3], radius=20, outline=(70, 92, 84, 255), width=3)
        lid.paste(screen.resize((lw, sh_), Image.LANCZOS), (bez, bez), rounded_mask((lw, sh_), 6))
        body = Image.new('RGBA', (lid.width + 80, lid.height + 30), (0, 0, 0, 0))
        body.alpha_composite(lid, (40, 0))
        d = ImageDraw.Draw(body)
        d.polygon([(0, lid.height + 4), (body.width, lid.height + 4), (body.width - 30, lid.height + 28), (30, lid.height + 28)],
                  fill=(150, 165, 158, 255))
        a = ease(t / 0.6)
        sh, pad = shadowed(body, 22, blur=26, alpha=160, pad=40)
        x, y = (self.W - body.width) // 2, 760 if not L['side'] else 640
        img.alpha_composite(sh, (x - pad, y - pad + int(80 * (1 - a))))


def scenes(C, lines):
    S, L, W, H = C.S, C.L, C.W, C.H

    def intro(t, dur):
        img = C.bg.copy()
        d = ImageDraw.Draw(img)
        k = back_out(t / 0.5)
        size = max(10, int((220 if not L['side'] else 180) * min(k, 1.05)))
        cy = (H * 0.30) if not L['side'] else H * 0.30
        img.alpha_composite(LOGO.resize((size, size)), (int(W / 2 - size / 2), int(cy - size / 2)))
        a = phase(t, 0.35, 0.8)
        col = lambda c: tuple(int(v * a + 14 * (1 - a)) for v in c)
        d.text((W / 2, cy + 190), 'QuoteRoom', font=font(104 if not L['side'] else 92), fill=col(PAPER), anchor='mm')
        b = phase(t, 1.6, 2.1)
        colb = lambda c: tuple(int(v * b + 14 * (1 - b)) for v in c)
        y = cy + 300
        for line in C.wrap('Quotations for your interiors business,', 50, 'demi', W - 140):
            rich_text(d, (W / 2, y), line, 50, 'demi', colb(MUTED), 'mt'); y += 64
        rich_text(d, (W / 2, y + 6), 'made in minutes.', 66, 'heavy', colb(TAPE), 'mt')
        return img

    def templates(t, dur):
        img = C.new()
        C.heading(img, 'Set up your templates once', None, t, accent=TAPE)
        boxes = S['buttons']
        marks = [(b, phase(t, 0.5 + i * 0.32, 0.7 + i * 0.32)) for i, b in enumerate(boxes)]
        C.phone(img, S['img'](S['segs']['templates'][0]['png']), rise=ease(t / 0.5), marks=marks)
        if L['side']:                                     # their names, one by one, under the heading
            d = ImageDraw.Draw(img)
            for i, name in enumerate(TEMPLATE_NAMES):
                a = phase(t, 0.5 + i * 0.32, 0.8 + i * 0.32)
                if a > 0:
                    rich_text(d, (L['text_x'], 560 + i * 62 + int(14 * (1 - a))), name, 38,
                              'demi', tuple(int(v * a + 14 * (1 - a)) for v in PAPER))
        return img

    def pick(t, dur):
        img = C.new()
        C.heading(img, 'Pick one. Everything is filled in.', 'Every room, item and rate', t)
        C.recorded(img, ['pick', 'filled'], t, dur)
        return img

    def sizes(t, dur):
        img = C.new()
        C.heading(img, 'Type the sizes', 'The amounts work themselves out', t)
        C.recorded(img, ['sizes'], t, dur)
        return img

    def edit(t, dur):
        img = C.new()
        C.heading(img, 'Remove what you don\'t need. Add what you do.', None, t)
        C.recorded(img, ['remove', 'add'], t, dur)
        return img

    def save(t, dur):
        img = C.new()
        cut = dur * 0.45
        if t < cut:
            C.heading(img, 'Save, and it\'s ready', None, t)
            C.recorded(img, ['save'], t, cut)
        else:
            pdf = S['pdf']
            top = pdf.crop((0, 0, pdf.width, int(pdf.height * 0.62)))
            if L['side']:
                C.heading(img, 'A clean PDF to send on WhatsApp', None, t - cut, y=150, width=W - 120)
                C.card(img, top, (40, 330, 1000, 990), t - cut)
            else:
                C.heading(img, 'A clean PDF to send on WhatsApp', None, t - cut)
                C.card(img, top, (60, 470, 960, 1380), t - cut)
        return img

    def laptop(t, dur):
        img = C.new()
        if L['side']:
            C.heading(img, 'Same quotation on your laptop too', None, t, y=170, width=W - 120)
        else:
            C.heading(img, 'Same quotation on your laptop too', None, t)
        C.laptop(img, S['laptop'], t)
        return img

    def end(t, dur):
        img = C.bg.copy()
        d = ImageDraw.Draw(img)
        k = back_out(t / 0.5)
        size = max(10, int(220 * min(k, 1.05)))
        ey = L['end_y']
        img.alpha_composite(LOGO.resize((size, size)), (int(W / 2 - size / 2), int(ey - 260 - size / 2)))
        a = phase(t, 0.3, 0.7)
        col = lambda c: tuple(int(v * a + 14 * (1 - a)) for v in c)
        d.text((W / 2, ey - 70), 'QuoteRoom', font=font(84), fill=col(PAPER), anchor='mm')
        d.text((W / 2, ey + 60), 'Quotations in minutes,', font=font(70), fill=col(PAPER), anchor='mm')
        d.text((W / 2, ey + 145), 'not hours.', font=font(70), fill=col(TAPE), anchor='mm')
        if t > 1.6:
            kk = back_out((t - 1.6) / 0.4)
            rich_pill(img, 'Connect with us', W / 2, ey + 330, max(20, int(54 * min(kk, 1.05))))
        if t > 2.0:
            d.text((W / 2, ey + 470), 'quote-room.co.in', font=font(52, 'demi'), fill=PAPER, anchor='mm')
        return img

    fns = {'intro': intro, 'templates': templates, 'pick': pick, 'sizes': sizes, 'edit': edit, 'save': save,
           'laptop': laptop, 'end': end}
    return [(fns[name], dur + extra) for (name, _, extra), (_, dur) in zip(LINES, lines)]


XFADE = 0.25


def timeline(SC):
    starts, acc = [], 0.0
    for _, dur in SC:
        starts.append(acc)
        acc += dur

    def frame_at(T):
        for i, ((fn, dur), start) in enumerate(zip(SC, starts)):
            if T < start + dur or i == len(SC) - 1:
                img = fn(T - start, dur)
                if i + 1 < len(SC) and T > start + dur - XFADE:
                    nxt = SC[i + 1][0](0.0, SC[i + 1][1])
                    img = Image.blend(img.convert('RGB'), nxt.convert('RGB'), (T - (start + dur - XFADE)) / XFADE)
                return img.convert('RGB')
    return frame_at, acc, starts


def render(frame_at, total, size, voice, path):
    music = make_music(total + 0.5, os.path.join(OUT, 'music-ad-templates.wav'), 'pop')
    cmd = [FFMPEG, '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{size[0]}x{size[1]}',
           '-r', str(FPS), '-i', '-', '-i', music, '-i', voice,
           '-filter_complex',
           '[1:a]volume=0.16[m];[2:a]volume=1.0[v];[m][v]amix=inputs=2:duration=longest:normalize=0,'
           'loudnorm=I=-15:TP=-1.5,aresample=48000[a]',
           '-map', '0:v', '-map', '[a]', '-c:v', 'libx264', '-preset', 'medium', '-crf', '17', '-pix_fmt', 'yuv420p',
           '-c:a', 'aac', '-b:a', '160k', '-shortest', '-movflags', '+faststart', path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for k in range(int(math.ceil(total * FPS))):
        proc.stdin.write(frame_at(k / FPS).tobytes())
    proc.stdin.close()
    proc.wait()
    print('wrote', path)


if __name__ == '__main__':
    os.makedirs(OUT, exist_ok=True)
    S = load(sys.argv[1])
    lines = voice_lines()
    stills = len(sys.argv) > 2 and sys.argv[2] == 'stills'
    for fmt in ('9x16', '4x5'):
        C = Canvas(fmt, S)
        frame_at, total, starts = timeline(scenes(C, lines))
        if stills:
            times = [s + min(d, 2.2) for s, (_, d) in zip(starts, lines)] + [starts[5] + lines[5][1]]
            tw = 300
            th = int(tw * C.H / C.W)
            sheet = Image.new('RGB', ((tw + 10) * len(times), th), 'white')
            for i, T in enumerate(times):
                sheet.paste(frame_at(T).resize((tw, th)), (i * (tw + 10), 0))
            sheet.save(os.path.join(OUT, f'ad-templates-frames-{fmt}.png'))
            print('stills', fmt, round(total, 1), 's')
        else:
            voice = voice_track(lines, starts, total, os.path.join(OUT, 'vo-ad-templates.wav'))
            render(frame_at, total, C.L['size'], voice, os.path.join(OUT, f'ad-templates-{fmt}.mp4'))
