"""Workshop pages: a quotation's cut list, the file for cutting software, the supplier order, and Admin → Workshop
(the boards, prices and rules the cut list uses). Logic in app/cutlist.py; who sees what in app/workshop.py."""
from urllib.parse import quote

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from . import access, cutlist, db, workshop
from .decorators import admin_required

workshop_bp = Blueprint('workshop', __name__)


def _guard():
    if not workshop.available():
        abort(404)


def _project(project_id):
    _guard()
    from .models import Project
    project = db.session.get(Project, project_id) or abort(404)
    if not access.can_view(project, current_user):
        abort(403)
    return project


def _plan_url():
    """Where a business on another plan chooses the Workshop plan: Plan & billing (shared app, admins), else ''."""
    from . import subscription, tenancy
    if current_user.is_admin and subscription.enabled() and tenancy.current_slug():
        return url_for('plan.plan_page') + '#planOptionsWS'
    return ''


def _cabinet_json(cabs, bd, settings):
    """What the page's drawings need for each cabinet (sizes in mm)."""
    out = []
    for cab, row in zip(cabs, bd['cabinets']):
        t = cutlist.type_of(settings, cab.cab_type)
        out.append({'W': cab.width, 'H': cab.height, 'type': cab.cab_type, 'back': cab.back_panel,
                    'style': {'top': t['top'], 'drawers': t['drawers'], 'legs': t['legs']},
                    'layout': cab.layout, 'qty': cab.qty})
    return out


@workshop_bp.route('/projects/<int:project_id>/cut-list')
@login_required
def cut_list(project_id):
    project = _project(project_id)
    settings = cutlist.load_settings()
    items = cutlist.designed_items(project)
    cabs = [cutlist.Cabinet.from_item(i, room) for room, i in items]
    bd = cutlist.breakdown(cabs, settings)
    full = workshop.full()
    return render_template('workshop/cut_list.html', project=project, bd=bd, full=full, settings=settings,
                           drawings=_cabinet_json(cabs, bd, settings), cut=settings['rules'],
                           can_edit=access.can_edit(project, current_user), plan_url=_plan_url(),
                           show_cost=current_user.is_admin, order=cutlist.order_text(_title(project), bd) if full else '')


def _title(project):
    return f'{project.customer_name} (Quotation #{project.id})'


@workshop_bp.route('/projects/<int:project_id>/cut-list.csv')
@login_required
def cut_list_csv(project_id):
    project = _project(project_id)
    if not workshop.full():
        abort(403)
    bd = cutlist.project_breakdown(project)
    name = f'cut-list-{project.id}.csv'
    return Response(cutlist.optimizer_csv(bd['parts']), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{name}"'})


@workshop_bp.route('/projects/<int:project_id>/cut-list/order')
@login_required
def order_whatsapp(project_id):
    project = _project(project_id)
    if not workshop.full():
        abort(403)
    text = cutlist.order_text(_title(project), cutlist.project_breakdown(project))
    return redirect('https://wa.me/?text=' + quote(text))


@workshop_bp.route('/workshop/check', methods=['POST'])
@login_required
def check():
    """The designer on the quotation form: notes about one design (drawer heights that don't fit…) and its counts."""
    _guard()
    data = request.get_json(silent=True) or {}
    d = cutlist.clean_design(data.get('design'))
    try:
        w, h = float(data.get('width') or 0), float(data.get('height') or 0)
    except (TypeError, ValueError):
        w = h = 0
    if not d:
        return jsonify({'ok': True, 'notes': [], 'summary': ''})
    cab = cutlist.Cabinet('', '', w, h, d, 1)
    row = cutlist.cabinet_parts(cab, cutlist.load_settings())
    bits = []
    if row['parts']:
        bits.append(f"{sum(p['qty'] for p in row['parts'])} parts to cut")
    for key, word in (('hinges', 'hinges'), ('handles', 'handles'), ('channels', 'pairs of drawer channels')):
        if row[key]:
            bits.append(f'{row[key]} {word}')
    return jsonify({'ok': True, 'notes': row['notes'], 'summary': ' · '.join(bits)})


@workshop_bp.route('/admin/workshop', methods=['GET', 'POST'])
@login_required
@admin_required
def settings():
    _guard()
    current = cutlist.load_settings()
    if request.method == 'POST':
        data, errors = cutlist.settings_from_form(request.form)
        if errors:
            for e in errors:
                flash(e, 'danger')
        else:
            cutlist.save_settings(data)
            db.session.commit()
            flash('Workshop settings saved. Cut lists use them straight away.', 'success')
            return redirect(url_for('workshop.settings'))
        current = cutlist.merge(data)
    return render_template('workshop/settings.html', s=current, cut_fields=cutlist.CUT_FIELDS,
                           choice_fields=cutlist.CUT_CHOICE_FIELDS, choices=cutlist.CUT_CHOICES, roles=cutlist.ROLES,
                           hardware=cutlist.HARDWARE, tops=cutlist.TOPS, drawer_styles=cutlist.DRAWER_STYLES,
                           full=workshop.full(), plan_url=_plan_url())
