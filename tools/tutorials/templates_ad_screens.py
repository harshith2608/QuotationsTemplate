"""Phone (and one laptop) screens for the voice-over ad 'Set up your templates once' (tools/ad_video/ad_templates_vo.py):
New Quotation with six templates → pick "2 BHK Full Interiors" → every line filled in → type sizes → remove a line →
add a line → save → the PDF; and the same quotation on a laptop.

Recorded on a FRESH local business priced by item, loaded with the fictional sample in templates_reel_sample.json
(its items and six starting quotations, as the console's Load price list sets a firm up). Every name is made up.

    python tools/tutorials/templates_ad_screens.py http://localhost:5240 <workdir> <admin password>
        → <workdir>/tplad/<n>.png and timeline.json (each frame's segment, hold and tap), <workdir>/tplad/laptop.png
"""
import os
import sys

from recorder import DPR, VIEW, Recorder
from walkthrough import WIN, WIN_DPR

TEMPLATE = '2 BHK Full Interiors'

IK = """([room, name]) => {
  const card = [...document.querySelectorAll('.room-card')].find(c => c.querySelector('input[id^=room_name_]').value === room);
  const ta = [...card.querySelectorAll('textarea.ki-name')].find(t => t.value === name);
  return ta.id.replace('item_name_', '');
}"""
QUICK = """([ik, vals]) => Object.entries(vals).forEach(([id, v]) => {
  const el = document.getElementById(id.replace('IK', ik)); el.value = v; el.dispatchEvent(new Event('input', {bubbles: true}));
})"""


def sign_in(page, base, password):
    page.goto(base + '/login')
    page.fill('input[name=username]', 'admin')
    page.fill('input[name=password]', password)
    page.click('button[type=submit]')
    page.wait_for_timeout(800)
    page.goto(base + '/')
    page.wait_for_timeout(400)
    close = page.locator('button[aria-label="Close the setup"]')
    if close.count():
        close.first.click()
        page.wait_for_timeout(500)


def record(base, work, password):
    from playwright.sync_api import sync_playwright
    out = os.path.join(work, 'tplad')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport=VIEW, device_scale_factor=DPR).new_page()
        page.on('dialog', lambda d: d.accept())
        sign_in(page, base, password)
        rec = Recorder(page, out, 'templates', 'Set up your templates once')
        ik = lambda room, name: page.evaluate(IK, [room, name])
        quick = lambda room, name, vals: page.evaluate(QUICK, [ik(room, name), vals])

        # ── the six templates ──
        page.goto(base + '/projects/new')
        page.wait_for_timeout(500)
        cards = page.locator('.ki-start-cards')
        page.evaluate("y => window.scrollTo(0, y)", cards.bounding_box()['y'] - 150)
        page.wait_for_timeout(300)
        rec.shot('templates', 2.0)
        rec.tap(page.locator('.ki-start-cards a', has_text=TEMPLATE), 'pick', hold=0.6, after_hold=0.6, wait=1200)

        # ── every room, item and rate filled in ──
        rec.type(page.locator('#customer_name'), 'Rohan Kapoor', 'pick', per_frame=3, hold=0.2)
        rec.scroll_to(page.locator('#room_card_room_1'), 'filled', offset=120, steps=8)
        rec.shot('filled', 1.2)
        rec.scroll_to(page.locator('#room_card_room_2'), 'filled', offset=120, steps=8)
        rec.shot('filled', 1.0)

        # ── type the sizes ──
        k = ik('Living Room', 'TV Unit')
        rec.scroll_to(page.locator(f'#item_row_{k}'), 'sizes', offset=130, steps=5)
        rec.type(page.locator(f'#boq_{k}_lft'), '6', 'sizes', per_frame=1, hold=0.15)
        rec.type(page.locator(f'#boq_{k}_lin'), '6', 'sizes', per_frame=1, hold=0.15)
        rec.type(page.locator(f'#boq_{k}_wft'), '7', 'sizes', per_frame=1, hold=1.0)
        k2 = ik('Living Room', 'Wall Paneling')
        rec.scroll_to(page.locator(f'#item_row_{k2}'), 'sizes', offset=130, steps=5)
        rec.type(page.locator(f'#boq_{k2}_lft'), '10', 'sizes', per_frame=1, hold=0.15)
        rec.type(page.locator(f'#boq_{k2}_wft'), '8', 'sizes', per_frame=1, hold=1.0)
        quick('Living Room', 'Safety Door', {'boq_IK_lft': 3, 'boq_IK_wft': 7})
        quick('Living Room', 'Shoe Rack', {'boq_IK_lft': 3, 'boq_IK_wft': 3})

        # ── remove what isn't needed ──
        k = ik('Living Room', 'Mandir')
        rec.scroll_to(page.locator(f'#item_row_{k}'), 'remove', offset=200, steps=4)
        rec.tap(page.locator(f'#item_row_{k} .btn-remove-item'), 'remove', hold=0.7, after_hold=0.8)

        # ── add what is ──
        add = page.locator('#room_card_room_2 button', has_text='Add line')
        rec.tap(add, 'add', hold=0.5, after_hold=0.3, wait=500)
        name = page.locator('#room_card_room_2 tbody tr.item-row').last.locator('textarea.ki-name')
        rec.type(name, 'crock', 'add', per_frame=1, hold=0.3)
        rec.tap(page.locator('.ki-ac-dropdown li', has_text='Crockery Unit').first, 'add', hold=0.4, after_hold=0.3)
        new_ik = name.get_attribute('id').replace('item_name_', '')
        rec.type(page.locator(f'#boq_{new_ik}_lft'), '4', 'add', per_frame=1, hold=0.1)
        rec.type(page.locator(f'#boq_{new_ik}_wft'), '7', 'add', per_frame=1, hold=0.9)

        # ── the rest, off camera ──
        page.fill('#mobile', '9876500011')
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
        rec.tap(page.locator('button:visible', has_text='Save Quotation').last, 'save', hold=0.6, after_hold=0.2, wait=1800)
        pid = page.url.rstrip('/').split('/')[-1]
        page.wait_for_timeout(300)
        rec.shot('save', 1.0)
        summary = page.locator('.card', has_text='Cost Summary').first
        if summary.count():
            rec.scroll_to(summary, 'save', offset=110, steps=8)
            rec.shot('save', 1.4)

        # ── the PDF ──
        url = f'{base}/projects/{pid}/pdf/customer'
        rec.pdf(url, 'pdf', pages=((0, 0.0), (0, 0.55)), hold=1.6)
        with open(os.path.join(out, 'quotation.pdf'), 'wb') as f:      # shown large in the ad
            f.write(page.request.get(url).body())
        rec.save()

        # ── the same quotation on a laptop ──
        lap = browser.new_context(viewport=WIN, device_scale_factor=WIN_DPR).new_page()
        sign_in(lap, base, password)
        lap.goto(f'{base}/projects/{pid}')
        lap.wait_for_timeout(900)
        lap.screenshot(path=os.path.join(out, 'laptop.png'))
        browser.close()
    print('recorded', out)


if __name__ == '__main__':
    record(*sys.argv[1:4])
