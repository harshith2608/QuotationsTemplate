"""Your cost from materials (app/cost_sheet.py): Admin → Cost materials, and a quotation's Your cost page. Admins only,
when the business has it switched on."""
import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import db

cost_sheet_bp = Blueprint('cost_sheet', __name__)


def _gate():
    from . import cost_sheet
    if not current_user.is_admin:
        abort(403)
    if not cost_sheet.enabled():
        abort(404)


@cost_sheet_bp.route('/admin/cost-materials', methods=['GET', 'POST'])
@login_required
def materials():
    from . import cost_sheet
    _gate()
    if request.method == 'POST':
        try:
            rows = json.loads(request.form.get('materials') or '[]')
        except ValueError:
            rows = None
        if rows is None:
            flash('The list could not be read. Please try again.', 'danger')
        else:
            saved = cost_sheet.save_materials(rows)
            db.session.commit()
            flash(f'Saved {len(saved)} material{"" if len(saved) == 1 else "s"}.', 'success')
        return redirect(url_for('cost_sheet.materials'))
    return render_template('cost_sheet/materials.html', title='Cost materials', materials=cost_sheet.materials(),
                           units=cost_sheet.UNITS)


@cost_sheet_bp.route('/projects/<int:project_id>/your-cost', methods=['GET', 'POST'])
@login_required
def quote(project_id):
    from . import billing, cost_sheet, plywood
    _gate()
    project = plywood.load_project(project_id)
    if project.status == 'draft':
        abort(404)
    if request.method == 'POST':
        try:
            rows = json.loads(request.form.get('lines') or '[]')
        except ValueError:
            rows = None
        if rows is None:
            flash('Your costs could not be read. Please try again.', 'danger')
        else:
            cost_sheet.save_lines(project.id, rows)
            db.session.commit()
            flash('Your costs are saved. The estimated profit on the quotation uses them.', 'success')
        return redirect(url_for('cost_sheet.quote', project_id=project.id))
    rooms = project.rooms_with_items()
    rates, ply = plywood.rate_map(), plywood.project_plywood(project)
    items = [{'key': key, 'room': room.name, 'name': it.name, 'size': _size(it), 'amount': round(it.cost(rates, ply), 2)}
             for key, room, it in cost_sheet.item_keys(rooms)]
    keys = {i['key'] for i in items}
    saved = cost_sheet.lines(project.id)
    orphans = sorted({l['target'] for l in saved if l['target'] != cost_sheet.WHOLE and l['target'] not in keys})
    pr = billing.profit(project, rooms)
    return render_template('cost_sheet/quote.html', title=f'Your cost – {project.customer_name}', project=project,
                           items=items, lines=saved, orphans=orphans, materials=cost_sheet.materials(),
                           units=cost_sheet.UNITS, area_units=cost_sheet.AREA_UNITS, length_units=cost_sheet.LENGTH_UNITS,
                           selling=pr['selling'] if pr else billing.revenue_before_gst(project)[0],
                           gst_removed=pr['gst_removed'] if pr else False)


def _size(it):
    """'8 ft × 7 ft · 56 sqft' (measured), '2 nos' / '120 sqft' (fittings, BOQ lines)."""
    from . import boq, units
    if it.is_fixed:
        size = boq.size_text({'length': getattr(it, 'length', 0), 'width': getattr(it, 'width', 0),
                              'count': getattr(it, 'count', 1)}) if it.is_boq else ''
        qty = f"{(it.quantity or 0):g} {getattr(it, 'unit', '') or 'nos'}"
        return f'{size} · {qty}' if size else qty
    size = boq.size_text({'length': it.length, 'width': it.width, 'count': getattr(it, 'count', 1)})
    return f'{size} · {units.area(it.area)}' if size else units.area(it.area)
