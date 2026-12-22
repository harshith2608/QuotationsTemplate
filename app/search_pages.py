"""The website's pages for people searching Google (app/marketing.py serves them): one for each thing buyers look for,
with a worked example. Every name, size and rate here is made up. The 2 BHK example is also the free sample PDF
(static/samples, made from these same figures by tools/sample_quotation_pdf.py: run it again after changing them).
"""

GST = 18
SAMPLE_PDF = 'samples/interior-quotation-format-2bhk-sample.pdf'

# address (and its template in templates/marketing/search): its name in the footer
PAGES = {
    'interior-quotation-software': 'Interior quotation software',
    'modular-kitchen-quotation': 'Modular kitchen quotation',
    'upvc-window-quotation': 'uPVC window quotation',
    'interior-quotation-format': 'Interior quotation format (free PDF)',
}

MM_PER_FT = 304.8


def _size(name, description, a, b, rate, count=1, mm=False):
    """A line priced by area: a × b (feet, or mm), × count pieces."""
    k = MM_PER_FT if mm else 1
    return {'name': name, 'description': description, 'length': a / k, 'width': b / k, 'count': count, 'unit': 'sqft',
            'quantity': round(a / k * b / k * count, 2), 'rate': rate,
            'size': (f'{a:,} × {b:,} mm' if mm else f'{a:g} × {b:g} ft') + (f' × {count} nos' if count > 1 else '')}


def _qty(name, description, quantity, unit, rate):
    return {'name': name, 'description': description, 'quantity': quantity, 'unit': unit, 'rate': rate, 'size': ''}


TWO_BHK = [
    ('Living & dining', [
        _size('TV unit', 'BWR plywood, laminate finish, two drawers', 8, 6, 1500),
        _size('Shoe rack', 'BWR plywood, laminate outside, liner inside', 4, 4, 1650),
        _size('Crockery unit', 'Glass shutters, drawers below', 4, 7, 1800),
    ]),
    ('Kitchen', [
        _size('Base units', 'BWP plywood, laminate shutters, soft-close hinges', 14, 2.75, 2300),
        _size('Wall units', 'BWR plywood, laminate shutters, one shelf', 12, 2, 1800),
        _qty('Countertop', 'Granite, with edge moulding', 14, 'rft', 1800),
        _qty('Tandem drawer', 'Soft-close, supplied and fixed', 3, 'nos', 4500),
    ]),
    ('Master bedroom', [
        _size('Wardrobe', 'BWR plywood, laminate outside, liner inside', 8, 7, 1750),
        _size('Loft above wardrobe', 'Same finish as the wardrobe', 8, 2, 900),
        _size('Bed with storage', 'Hydraulic storage, upholstered headboard', 6, 6.5, 1900),
    ]),
    ('Bedroom 2', [
        _size('Wardrobe', 'BWR plywood, laminate outside, liner inside', 6, 7, 1750),
        _size('Study table', 'With a drawer and an open shelf above', 4, 2.5, 1600),
    ]),
    ('Services', [
        _qty('False ceiling', 'Gypsum board on GI framework', 320, 'sqft', 110),
        _qty('Electrical points', 'Concealed wiring, switches and plates included', 24, 'point', 850),
        _qty('Painting', 'Putty, primer and two coats of emulsion', 1800, 'sqft', 38),
    ]),
]

KITCHEN = [
    ('Cabinets', [
        _size('Base units', 'BWP plywood, acrylic shutters, soft-close hinges', 4200, 850, 2300, mm=True),
        _size('Wall units', 'BWR plywood, acrylic shutters, one shelf', 3600, 600, 1800, mm=True),
        _size('Loft shutters', 'Laminate finish', 3600, 600, 950, mm=True),
        _size('Tall unit', 'Pantry, with wire baskets', 600, 2100, 2100, mm=True),
    ]),
    ('Hardware & countertop', [
        _qty('Tandem drawer', 'Soft-close', 3, 'nos', 4500),
        _qty('Magic corner', 'Soft-close corner pull-out', 1, 'nos', 18000),
        _qty('Bottle pull-out', 'Stainless steel', 1, 'nos', 5500),
        _qty('Countertop', 'Granite, with edge moulding', 14, 'rft', 1800),
    ]),
]

UPVC = [
    ('Hall', [
        _size('Sliding window, 3 track', '5 mm clear glass, with sliding mosquito mesh', 1800, 1200, 650, 2, mm=True),
        _size('Sliding door', 'Toughened glass', 2400, 2100, 650, mm=True),
    ]),
    ('Bedrooms', [
        _size('Casement window', '5 mm clear glass, multi-point locking', 1200, 1200, 700, 3, mm=True),
    ]),
    ('Bathrooms', [
        _size('Ventilator', 'With louvres', 600, 450, 600, 2, mm=True),
    ]),
    ('Extras', [
        _qty('Old frame removal', 'Per opening, with debris removal', 5, 'nos', 500),
    ]),
]


def _rupees(value):
    return int(value + 0.5)


def amount(line):
    return _rupees(line['quantity'] * line['rate'])


def sample(sections):
    """What a page's worked example shows, in whole rupees: [{name, lines, total}], the subtotal, GST and total."""
    out = [{'name': name, 'lines': [dict(l, amount=amount(l)) for l in lines], 'total': sum(amount(l) for l in lines)}
           for name, lines in sections]
    subtotal = sum(s['total'] for s in out)
    gst = _rupees(subtotal * GST / 100)
    return {'sections': out, 'subtotal': subtotal, 'gst_rate': GST, 'gst': gst, 'total': subtotal + gst}


# (the software page shows two rooms of the 2 BHK; the format page shows all of it, like the PDF)
SAMPLES = {'interior-quotation-software': [TWO_BHK[0], TWO_BHK[2]], 'interior-quotation-format': TWO_BHK,
           'modular-kitchen-quotation': KITCHEN, 'upvc-window-quotation': UPVC}
