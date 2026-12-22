"""Makes the website's free sample PDF (static/samples) with the app itself, from app/search_pages.py's 2 BHK example.

    python tools/sample_quotation_pdf.py        (a throwaway SQLite database; never a real one)
"""
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

NOTES = {
    'payment_terms': '10% on booking.\n50% before the carpentry starts.\n30% when the carpentry is done.\n10% at handover.',
    'delivery_terms': '45 working days from the booking and the final design sign-off.',
    'important_notes': 'The final bill is as per actual measurement at site.\nAppliances, gas piping and civil changes '
                       'are not included.\nThis quotation is valid for 30 days.',
    'terms_conditions': 'Changes after the design is signed off may change the cost and the time.\n'
                        'Hardware warranty is as per the maker.',
    'material_specs': 'Cabinets: BWR plywood (BWP for the kitchen base units).\nShutters: 18 mm plywood with 1 mm laminate.\n'
                      'Hardware: soft-close hinges and channels.',
}

with tempfile.TemporaryDirectory() as tmp:
    for k in list(os.environ):
        if k.startswith(('COMPANY_', 'BRAND_', 'MARKETING_', 'TENANT_', 'PLAN_', 'DEMO_')):
            del os.environ[k]
    os.environ.update(DATABASE_URL=f'sqlite:///{tmp}/sample.db', SECRET_KEY='sample', FLASK_APP='run.py',
                      DATA_ENCRYPTION_KEY='q8b1iX0Hn6Jx7m0lF3Yp9cG2sV5tR4wK1zA0eD6uB3o=',     # (the tests' key)
                      ADMIN_USERNAME='Designer', ADMIN_PASSWORD='sample-only-123', FLASK_ENV='development')
    for cmd in ('db upgrade', 'bootstrap'):
        subprocess.run([sys.executable, '-m', 'flask', *cmd.split()], check=True, capture_output=True)
    from pypdf import PdfWriter
    from app import boq, create_app, db, quote_gst, search_pages
    from app.models import AppSetting, Project
    app = create_app('development')
    app.config['WTF_CSRF_ENABLED'] = False
    with app.app_context():
        boq.set_pricing(boq.ITEM)
        quote_gst.set_gst(True, search_pages.GST)
        for k, v in {'company_name': 'Your Company Name', 'company_address': 'Your address, City',
                     'company_mobile': 'Your phone number', **NOTES}.items():
            AppSetting.set(k, v)
        db.session.commit()
    rooms = [{'name': name, 'items': [{
        'type': 'boq', 'name': l['name'], 'description': l['description'], 'unit': l['unit'], 'quantity': l['quantity'],
        'unit_price': l['rate'], 'length': l.get('length', 0), 'width': l.get('width', 0), 'count': l.get('count', 1),
    } for l in lines]} for name, lines in search_pages.TWO_BHK]
    c = app.test_client()
    c.post('/login', data={'username': 'Designer', 'password': 'sample-only-123'})
    r = c.post('/projects/new', data={'customer_name': 'Sample Customer', 'mobile': '0000000000', 'address': '2 BHK flat, City',
                                      'rooms_data': json.dumps(rooms), 'discount_type': 'none', 'discount_value': '0'})
    with app.app_context():
        p = Project.query.first()
        assert p, f'not saved: {r.status_code}'
        want = search_pages.sample(search_pages.TWO_BHK)['subtotal']
        assert abs(p.grand_total - want) < 1, (p.grand_total, want)
        pid = p.id
    pdf = c.get(f'/projects/{pid}/pdf').data
    assert pdf[:4] == b'%PDF'
    out = ROOT / 'static' / search_pages.SAMPLE_PDF
    out.parent.mkdir(parents=True, exist_ok=True)
    w = PdfWriter(clone_from=io.BytesIO(pdf))
    w.add_metadata({'/Title': 'Interior quotation format: 2 BHK sample', '/Author': 'QuoteRoom', '/Creator': 'QuoteRoom'})
    w.write(out)
    print(f'{out.relative_to(ROOT)}: {len(pdf) // 1024} KB')
