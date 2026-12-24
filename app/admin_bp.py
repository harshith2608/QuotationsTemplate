import re
from datetime import date
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import login_required, current_user
from werkzeug.security import generate_password_hash
from types import SimpleNamespace
from sqlalchemy import func
from sqlalchemy.orm import load_only
from . import db
from .models import User, Project, Item, Room, WoodRate, WorkTypeRate, ItemRate, MasterRoom, MasterItem, AppSetting, Notification, PriceListItem, Material
from .forms import CreateUserForm, ChangePasswordForm
from .decorators import admin_required
from .pdf_utils import DEFAULT_TERMS
from .catalog import WORK_TYPES, STAGES
from . import branding, pdf_look

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


@admin_bp.before_request
@login_required
def require_admin():
    if not current_user.is_admin:
        abort(403)


@admin_bp.after_request
def note_setup_progress(response):
    """A page in the setup guide was saved (POST answered with a redirect): its step is done."""
    if request.method == 'POST' and response.status_code == 302 and request.endpoint:
        from . import setup_guide
        try:
            if any(s.saved and s.saved.split(':')[0] == request.endpoint for s in setup_guide.STEPS):
                setup_guide.page_saved(request.endpoint, request.form)
                db.session.commit()
        except Exception:               # never get in the way of the save itself
            db.session.rollback()
    return response


# ── Setup guide ──────────────────────────────────────────────────────────────

@admin_bp.route('/setup')
def setup():
    from . import setup_guide
    setup_guide.note_seen()
    setup_guide.stop()
    db.session.commit()
    from . import welcome
    return render_template('admin/setup.html', title='Setup guide', guide=setup_guide.status(),
                           welcome_steps=len(welcome.ORDER))


@admin_bp.route('/import', methods=['GET', 'POST'])
def ai_import():
    """Bring your old quotation (app/ai_import.py): upload a PDF or Excel file, then check what was read."""
    from . import ai_import as AI, quote_gst
    if not AI.available():
        abort(404)
    left, limit = AI.left()
    if request.method == 'POST':
        f = request.files.get('file')
        try:
            data = AI.read_upload(f.filename if f else '', f.read() if f else b'')
        except AI.ImportProblem as exc:
            flash(str(exc), 'danger')
            return redirect(url_for('admin.ai_import'))
        return render_template('admin/import_review.html', data=data,
                               title='Check your rates' if data['rate_list'] else 'Check your quotation',
                               mat=AI.by_material(data) if data['pricing'] == 'material' else None,
                               left=AI.left()[0], gst_rates=quote_gst.RATES)
    return render_template('admin/import.html', title='Bring your old quotation', left=left, limit=limit)


@admin_bp.route('/import/set-up', methods=['POST'])
def ai_import_set_up():
    from . import ai_import as AI, price_list as PL
    if not AI.available():
        abort(404)
    data = AI.from_form(request.form)
    if not data['sections']:
        flash('Keep at least one line to set up your app.', 'danger')
        return redirect(url_for('admin.ai_import'))
    try:
        result, project_id = AI.set_up(data)
    except PL.PriceListError as exc:
        db.session.rollback()
        flash(f'Your app couldn\'t be set up from it: {exc}', 'danger')
        return redirect(url_for('admin.ai_import'))
    from . import welcome
    if welcome.step() == 'rates':                 # the guided first setup: back to "These are your rates"
        if project_id:
            welcome.remember_project(project_id)
        db.session.commit()
        flash('Read from your file. These are your rates: check them and change anything.', 'success')
        return redirect(url_for('welcome.check'))
    if data['pricing'] == 'material':
        flash(f'Your app is set up by material: {result["materials"]} material{"" if result["materials"] == 1 else "s"} '
              f'with their rates, {result["fittings"]} fitting{"" if result["fittings"] == 1 else "s"}'
              + ('' if data['rate_list'] else f', and the starting quotation "{data["job_title"]}"') + '. Check them below.',
              'success')
        return redirect(url_for('admin.rates'))
    if data['rate_list']:
        flash(f'Your rates are set up: {result["added"] + result["updated"]} items with their rates. Check them below.',
              'success')
        return redirect(url_for('admin.rates'))
    else:
        flash(f'Your app is set up from your quotation: {result["added"] + result["updated"]} items with their rates, '
              f'the starting quotation "{data["job_title"]}", and your quotation rebuilt below.', 'success')
    return redirect(url_for('projects.view_project', project_id=project_id) if project_id
                    else url_for('projects.list_projects'))


@admin_bp.route('/setup/<key>/open')
def setup_open(key):
    """Open a step's page with the guide banner on it."""
    from . import setup_guide
    step = setup_guide.BY_KEY.get(key) or abort(404)
    setup_guide.follow(key)
    return redirect(step.url())


@admin_bp.route('/setup/<key>/done', methods=['POST'])
def setup_done(key):
    """Mark a step done (or not done again); from the banner, go on to the next step."""
    from . import setup_guide
    if key not in setup_guide.BY_KEY:
        abort(404)
    setup_guide.mark(key, request.form.get('undo') != '1')
    db.session.commit()
    if request.form.get('next') == '1':
        nxt = setup_guide.status()['next']
        if nxt:
            setup_guide.follow(nxt.key)
            return redirect(nxt.url())
        flash('Your setup is complete. You can open this guide again any time from the menu.', 'success')
    return redirect(url_for('admin.setup'))


@admin_bp.route('/setup/hide', methods=['POST'])
def setup_hide():
    """Hide (or show again) the "Finish setting up" card on the quotations list. The guide stays in the menu."""
    from . import setup_guide
    setup_guide.set_hidden(request.form.get('show') != '1')
    db.session.commit()
    return redirect(request.form.get('back') == 'setup' and url_for('admin.setup') or url_for('projects.list_projects'))


@admin_bp.route('/setup/stop', methods=['POST'])
def setup_stop():
    from . import setup_guide
    setup_guide.stop()
    return redirect(request.referrer if (request.referrer or '').startswith(request.host_url) else url_for('admin.setup'))


@admin_bp.route('/dashboard')
def dashboard():
    # Amounts and mobiles are encrypted, so totals are added up here rather than in SQL
    projects = Project.query.options(load_only(
        Project.id, Project.created_by, Project.stage, Project.status, Project.mobile,
        Project.grand_total, Project.discount_type, Project.discount_value)).all()
    __import__('app.extra_charges', fromlist=['prefetch']).prefetch([p.id for p in projects])   # (in one query)

    # Employee performance stats
    per_user = {}
    for p in projects:
        count, value = per_user.get(p.created_by, (0, 0.0))
        per_user[p.created_by] = (count + 1, value + p.final_total)
    employee_stats = [
        SimpleNamespace(id=u.id, username=u.username, project_count=per_user.get(u.id, (0, 0))[0],
                        total_value=round(per_user.get(u.id, (0, 0.0))[1], 2))
        for u in User.query.filter_by(role='employee').order_by(User.id).all()
    ]

    # Wood type distribution (total area per wood type)
    wood_dist = (
        db.session.query(Item.wood_type, func.sum(Item.area).label('total_area'))
        .filter(Item.item_type == 'measured')          # fittings have no material/area
        .group_by(Item.wood_type)
        .all()
    )
    wood_labels = [w.wood_type for w in wood_dist]
    from . import units
    wood_data = [round(units.area_value(w.total_area), 2) for w in wood_dist]   # in the business's area unit

    # Room type distribution (top 8)
    room_dist = (
        db.session.query(Room.name, func.count(Room.id).label('count'))
        .group_by(Room.name)
        .order_by(func.count(Room.id).desc())
        .limit(8)
        .all()
    )
    room_labels = [r.name for r in room_dist]
    room_data = [r.count for r in room_dist]

    # Overall stats
    total_projects = len(projects)
    total_value = round(sum(p.final_total for p in projects), 2)
    total_customers = len({p.mobile for p in projects})
    total_employees = User.query.filter_by(role='employee').count()

    # Pipeline: count and value per workflow stage (excluding unfinished drafts)
    by_stage = {}
    for p in projects:
        if p.status != 'draft':
            count, value = by_stage.get(p.stage, (0, 0.0))
            by_stage[p.stage] = (count + 1, round(value + p.final_total, 2))
    pipeline = [{'key': key, 'label': st[0], 'icon': st[1], 'color': st[2], 'bg': st[3],
                 'count': by_stage.get(key, (0, 0))[0], 'value': by_stage.get(key, (0, 0))[1]}
                for key, st in STAGES.items()]
    pipeline_max = max([p['count'] for p in pipeline] + [1])

    return render_template(
        'admin/dashboard.html',
        title='Admin Dashboard',
        employee_stats=employee_stats,
        wood_labels=wood_labels,
        wood_data=wood_data,
        room_labels=room_labels,
        room_data=room_data,
        total_projects=total_projects,
        total_value=total_value,
        total_customers=total_customers,
        total_employees=total_employees,
        pipeline=pipeline,
        pipeline_max=pipeline_max
    )


@admin_bp.route('/users')
def users():
    all_users = User.query.order_by(User.created_at.desc()).all()
    form = CreateUserForm()
    from . import rate_access
    pending = rate_access.requests('pending')
    names = {u.id: (u.full_name or u.username) for u in all_users}
    titles = {p.id: p for p in Project.query.filter(Project.id.in_([r['project_id'] for r in pending] or [0])).all()}
    asks = [dict(r, who=names.get(r['user_id'], 'A user'), project=titles.get(r['project_id'])) for r in pending
            if titles.get(r['project_id'])]
    return render_template('admin/users.html', title='User Management',
                           users=all_users, form=form, rate_asks=asks,
                           can_rates={u.id for u in all_users if rate_access.allowed_everywhere(u)})


@admin_bp.route('/users/<int:user_id>/rates', methods=['POST'])
def user_rates(user_id):
    """Can see rates (and line amounts) on every quotation: ticked per employee (app/rate_access.py)."""
    from . import rate_access
    user = User.query.get_or_404(user_id)
    on = request.form.get('on') == '1'
    rate_access.set_allowed(user.id, on)
    db.session.commit()
    flash(f'{user.full_name or user.username} {"can now see" if on else "no longer sees"} rates and line amounts.', 'success')
    return redirect(url_for('admin.users'))


@admin_bp.route('/rate-requests/<int:req_id>', methods=['POST'])
def rate_request(req_id):
    """Approve (or decline) an employee's request for one quotation's rates."""
    from . import rate_access
    approve = request.form.get('approve') == '1'
    req = rate_access.decide(req_id, approve, current_user)
    if req is None:
        flash('That request was already answered.', 'info')
    else:
        user = db.session.get(User, req['user_id'])
        project = db.session.get(Project, req['project_id'])
        who = (user.full_name or user.username) if user else 'The employee'
        what = (project.customer_name + "'s quotation") if project else 'the quotation'
        db.session.commit()
        flash(f'{who} can now see the rates on {what}.' if approve else f'Declined: {who} won\'t see the rates on {what}.',
              'success')
    return redirect(_back_to(url_for('admin.users')))


def _back_to(default):
    nxt = request.form.get('next', '')
    return nxt if nxt.startswith('/') and not nxt.startswith('//') else default


@admin_bp.route('/approvals/<int:project_id>', methods=['POST'])
def quote_approval(project_id):
    """Approve, reject or ask for changes on an employee's quotation (app/approvals.py): from the notification or
    the quotation."""
    from . import approvals
    project = Project.query.get_or_404(project_id)
    action = request.form.get('action')
    note = request.form.get('note', '')
    if action == 'changes' and not note.strip():
        flash('Write what should change, then tap Make changes.', 'warning')
        return redirect(_back_to(url_for('admin.notifications')))
    s = approvals.decide(project.id, action, current_user, note)
    if s is None:
        flash('That quotation isn\'t waiting for approval (already answered?).', 'info')
    else:
        db.session.commit()
        user = db.session.get(User, s.get('user_id') or 0)
        who = (user.full_name or user.username) if user else 'the employee'
        flash({'approved': f'Approved. {who} can now send and download {project.customer_name}\'s quotation.',
               'rejected': f'Rejected. {who} sees it on the quotation.',
               'changes': f'Changes asked. {who} sees your note on the quotation; it comes back to you once saved.'}
              [s['status']], 'success')
    return redirect(_back_to(url_for('admin.notifications')))


@admin_bp.route('/users/new', methods=['POST'])
def create_user():
    form = CreateUserForm()
    if form.validate_on_submit():
        existing = User.query.filter_by(username=form.username.data.strip()).first()
        if existing:
            flash('Username already exists.', 'danger')
        else:
            user = User(
                username=form.username.data.strip(),
                password_hash=generate_password_hash(form.password.data, method='pbkdf2:sha256'),
                role=form.role.data
            )
            db.session.add(user)
            db.session.commit()
            flash(f'"{user.username}" added as {"an admin" if user.is_admin else "an employee"}.', 'success')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                flash(f'{error}', 'danger')
    return redirect(url_for('admin.users'))


@admin_bp.route('/users/<int:user_id>/delete', methods=['POST'])
def delete_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('You cannot delete your own account.', 'danger')
        return redirect(url_for('admin.users'))
    if user.role == 'admin' and User.query.filter_by(role='admin').count() <= 1:
        flash('Cannot delete the last admin account.', 'danger')
        return redirect(url_for('admin.users'))
    # Re-assign projects to current admin before deleting
    Project.query.filter_by(created_by=user.id).update({'created_by': current_user.id})
    db.session.delete(user)
    db.session.commit()
    flash(f'User "{user.username}" deleted. Their projects were reassigned to you.', 'success')
    return redirect(url_for('admin.users'))


@admin_bp.route('/users/<int:user_id>/rename', methods=['POST'])
def rename_user(user_id):
    user = User.query.get_or_404(user_id)
    new_username = request.form.get('new_username', '').strip()
    full_name     = request.form.get('full_name', '').strip()
    if not new_username:
        flash('Username cannot be empty.', 'danger')
    elif User.query.filter(User.username == new_username, User.id != user_id).first():
        flash(f'Username "{new_username}" is already taken.', 'danger')
    else:
        old_name = user.username
        user.username  = new_username
        user.full_name = full_name or None
        role, now = request.form.get('role'), ''
        if role in ('employee', 'admin') and role != user.role:
            if user.id == current_user.id:            # (so there is always an admin left)
                db.session.rollback()
                flash('You can\'t change your own role. Another admin can.', 'danger')
                return redirect(url_for('admin.users'))
            user.role = role
            now = f' They are now {"an admin" if role == "admin" else "an employee"}.'
        db.session.commit()
        flash(f'User "{old_name}" updated.{now}', 'success')
    return redirect(url_for('admin.users'))


@admin_bp.route('/users/<int:user_id>/change-password', methods=['POST'])
def change_user_password(user_id):
    user = User.query.get_or_404(user_id)
    form = ChangePasswordForm()
    if form.validate_on_submit():
        user.password_hash = generate_password_hash(form.new_password.data, method='pbkdf2:sha256')
        db.session.commit()
        flash(f'Password for "{user.username}" updated.', 'success')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                flash(error, 'danger')
    return redirect(url_for('admin.users'))


def _save_price_list():
    """Apply edits, additions and deletions from the price-list form. Returns error messages."""
    errors = []
    ids, names = request.form.getlist('pl_id'), request.form.getlist('pl_name')
    prices, units = request.form.getlist('pl_price'), request.form.getlist('pl_unit')
    delete_ids = {d for d in request.form.getlist('pl_delete') if d}
    existing = {str(p.id): p for p in PriceListItem.query.all()}
    seen = set()
    for item_id, name, price, unit in zip(ids, names, prices, units):
        name, unit = name.strip()[:100], unit.strip()[:30]
        if item_id in delete_ids:
            if item_id in existing:
                db.session.delete(existing[item_id])
            continue
        if not name:
            continue                       # blank "add" rows are simply ignored
        if name.lower() in seen:
            errors.append(f'"{name}" appears twice in the price list.')
            continue
        try:
            price_val = max(0.0, float(price or 0))
        except ValueError:
            errors.append(f'Price for "{name}" must be a number.')
            continue
        seen.add(name.lower())
        row = existing.get(item_id)
        if row:
            row.name, row.price, row.unit = name, price_val, unit or None
        else:
            clash = PriceListItem.query.filter(func.lower(PriceListItem.name) == name.lower()).first()
            if clash and str(clash.id) not in ids:
                errors.append(f'"{name}" is already in the price list.')
                continue
            db.session.add(PriceListItem(name=name, price=price_val, unit=unit or None))
    return errors


def _save_boq_lines():
    """Apply edits, additions and deletions from the saved BOQ lines form. Returns error messages."""
    from sqlalchemy import func
    from . import boq
    from .models import BoqItem
    errors = []
    ids, names = request.form.getlist('bq_id'), request.form.getlist('bq_name')
    descs, units, rates = request.form.getlist('bq_desc'), request.form.getlist('bq_unit'), request.form.getlist('bq_rate')
    cats = request.form.getlist('bq_cat') or [''] * len(ids)
    delete_ids = {d for d in request.form.getlist('bq_delete') if d}
    existing = {str(b.id): b for b in BoqItem.query.all()}
    sec_names = request.form.getlist('bq_secname')      # the item options' sections shown as tick columns
    new_ticks = {}                         # each new row's box per section: a "0", then a "1" when ticked
    for k in range(len(sec_names)):
        ticks = new_ticks[k] = []
        for v in request.form.getlist(f'bq_new_{k}'):
            if v == '0':
                ticks.append(False)
            elif v == '1' and ticks:
                ticks[-1] = True
    new_rows, new_ticked = 0, {k: set() for k in range(len(sec_names))}
    seen = set()
    for item_id, name, desc, unit, rate, cat in zip(ids, names, descs, units, rates, cats):
        ticked_new = []
        if not item_id:
            ticked_new = [k for k, t in new_ticks.items() if new_rows < len(t) and t[new_rows]]
            new_rows += 1
        name = ' '.join(name.split())[:100]
        if item_id in delete_ids:
            if item_id in existing:
                db.session.delete(existing[item_id])
            continue
        if not name:
            continue                       # blank "add" rows are simply ignored
        if name.lower() in seen:
            errors.append(f'"{name}" appears twice in your BOQ lines.')
            continue
        try:
            rate_val = max(0.0, float(rate or 0))
        except ValueError:
            errors.append(f'Rate for "{name}" must be a number.')
            continue
        seen.add(name.lower())
        values = dict(name=name, description=boq.clean_description(desc), unit=boq.clean_unit(unit), rate=rate_val,
                      category=' '.join(cat.split())[:60] or None)
        row = existing.get(item_id)
        if row:
            for k, v in values.items():
                setattr(row, k, v)
        else:
            clash = BoqItem.query.filter(func.lower(BoqItem.name) == name.lower()).first()
            if clash and str(clash.id) not in ids:
                errors.append(f'"{name}" is already in your BOQ lines.')
                continue
            added = BoqItem(**values)
            db.session.add(added)
            if ticked_new:
                db.session.flush()
                for k in ticked_new:
                    new_ticked[k].add(added.id)
    if not errors and sec_names:            # the item options' columns are shown: which lines come in each section
        from . import finishes
        ticks = {n: set() | new_ticked[k] for k, n in enumerate(sec_names)}
        for v in request.form.getlist('bq_opt'):
            sec, _, i = v.rpartition('|')
            if sec in ticks and i.isdigit() and i not in delete_ids:
                ticks[sec].add(int(i))
        errors += finishes.set_lines(ticks)
    return errors


def _save_finishes():
    """Item options from Admin → Rates: sections (Finish, Board…), each with its options (the base first). A section's
    ticked lines stay with it. Returns error messages."""
    from . import finishes
    had = finishes.all_sections()
    drop_secs = set(request.form.getlist('sec_delete'))
    per_quote = set(request.form.getlist('sec_quote'))
    old_costs = {o['name'].lower(): o['cost'] for s in had for o in s['options']}   # set in Costs & profit: kept
    secs = []
    for s, name in enumerate(request.form.getlist('sec_name')):
        if str(s) in drop_secs:
            continue
        names, vals = request.form.getlist(f'opt_name_{s}'), request.form.getlist(f'opt_val_{s}')
        kinds = request.form.getlist(f'opt_kind_{s}')
        drop = set(request.form.getlist(f'opt_delete_{s}'))
        opts = [(n, v, k, old_costs.get(' '.join(n.split()).lower())) for i, (n, v, k) in enumerate(zip(names, vals, kinds))
                if str(i) not in drop]
        secs.append({'name': name, 'options': opts, 'lines': had[s]['lines'] if s < len(had) else set(),
                     'quote': str(s) in per_quote})
    return finishes.save_sections(secs)


@admin_bp.route('/rates', methods=['GET', 'POST'])
def rates():
    from . import materials as M
    if not M.table_ready():
        # Right after an update is deployed, before "Update all" has run: price list only, for a few minutes
        if request.method == 'POST' and 'price_list_submit' not in request.form:
            flash('Materials can be edited again in a few minutes (a database update is pending).', 'warning')
            return redirect(url_for('admin.rates'))
        if request.method == 'GET':
            flash('A database update is pending: material rates can\'t be edited for a few minutes.', 'warning')
            return render_template('admin/rates.html', title='Manage Rates', materials=[],
                                   price_list=PriceListItem.query.order_by(PriceListItem.name).all(),
                                   work_types=WORK_TYPES)

    from . import boq
    if request.method == 'POST' and 'boq_submit' in request.form and (boq.enabled() or boq.ready()):
        lump = not boq.enabled()                 # priced by material: the lump sums list (BOQ lines, unit "lump sum")
        errors = _save_boq_lines()
        if errors:
            db.session.rollback()
            for err in errors:
                flash(err, 'danger')
        else:
            db.session.commit()
            flash('Lump sums updated. New quotations use these amounts.' if lump else
                  'BOQ lines updated. New quotations use these as defaults.', 'success')
        return redirect(url_for('admin.rates') + ('#lump-sums' if lump else '#boq-lines'))

    if request.method == 'POST' and 'units_submit' in request.form and (boq.enabled() or boq.ready()):
        drop = set(request.form.getlist('unit_delete'))
        errors = boq.save_own_units([u for i, u in enumerate(request.form.getlist('unit_name')) if str(i) not in drop])
        if errors:
            for err in errors:
                flash(err, 'danger')
        else:
            db.session.commit()
            flash('Units saved. Pick them for your items below.', 'success')
        return redirect(url_for('admin.rates') + '#boq-lines')

    if request.method == 'POST' and 'finish_submit' in request.form and boq.enabled():
        errors = _save_finishes()
        if errors:
            for err in errors:
                flash(err, 'danger')
        else:
            db.session.commit()
            flash('Item options saved. Tick the items that come in each section under "Your items & rates".', 'success')
        return redirect(url_for('admin.rates') + '#finishes')

    if request.method == 'POST' and 'price_list_submit' in request.form:
        errors = _save_price_list()
        db.session.commit()
        for err in errors:
            flash(err, 'danger')
        if not errors:
            flash('Price list updated.', 'success')
        return redirect(url_for('admin.rates') + '#price-list')

    from . import plywood
    if plywood.table_ready():
        plywood.ensure_options()
    if request.method == 'POST' and 'plywood_submit' in request.form:
        if not plywood.table_ready():
            flash('Plywood can be set up after the database update (Updates).', 'warning')
            return redirect(url_for('admin.rates'))
        errors = _save_plywood()
        if errors:
            db.session.rollback()
            for err in errors:
                flash(err, 'danger')
        else:
            db.session.commit()
            flash('Plywood updated. New and edited quotations use these prices.', 'success')
        return redirect(url_for('admin.rates') + '#plywood')

    if request.method == 'POST' and 'material_add' in request.form:
        try:
            name = M.clean_name(request.form.get('mat_name'))
        except ValueError as exc:
            flash(str(exc), 'danger')
            return redirect(url_for('admin.rates') + '#materials')
        if Material.query.filter(db.func.lower(Material.name) == name.lower()).first():
            flash(f'"{name}" already exists.', 'danger')
            return redirect(url_for('admin.rates') + '#materials')
        uses_work = bool(request.form.get('mat_uses_work'))
        rate = _rate(request.form.get('mat_rate'))
        top = db.session.query(db.func.max(Material.sort_order)).scalar() or 0
        mat = Material(name=name, uses_work_types=uses_work, active=True, sort_order=top + 1)
        if plywood.table_ready():
            mat.uses_plywood = bool(request.form.get('mat_uses_plywood'))
        db.session.add(mat)
        for work in (WORK_TYPES if uses_work else ['']):
            existing = ItemRate.query.filter_by(wood_type=name, work_type=work).first()
            if existing:
                existing.rate_per_sqft = rate
            else:
                db.session.add(ItemRate(wood_type=name, work_type=work, rate_per_sqft=rate))
        db.session.commit()
        flash(f'Added "{name}". It now appears in the material list on quotations.', 'success')
        return redirect(url_for('admin.rates') + '#materials')

    if request.method == 'POST' and 'item_rates_submit' in request.form:
        errors = _save_materials_and_rates()
        action = request.form.get('item_rates_submit', '')
        if not errors and ':' in action:
            errors += _material_action(*action.split(':', 1))
        if errors:
            db.session.rollback()
            for err in errors:
                flash(err, 'danger')
        else:
            db.session.commit()
            if ':' not in action:
                flash('Materials and rates updated.', 'success')
        return redirect(url_for('admin.rates') + '#materials')

    rate_map = {(r.wood_type, r.work_type): r.rate_per_sqft for r in ItemRate.query.all()}
    rows = []
    ply_ready = plywood.table_ready()
    q = Material.query.order_by(db.func.lower(Material.name), Material.id)   # A to Z (easier to find in a long list)
    if ply_ready:
        from sqlalchemy.orm import undefer
        q = q.options(undefer(Material.uses_plywood))
    used = M.names_in_use()                    # one query for all materials, not one per material
    for m in q.all():
        works = WORK_TYPES if m.uses_work_types else ['']
        rows.append({'m': m, 'in_use': used is None or m.name in used, 'on_plywood': ply_ready and m.uses_plywood,
                     'rates': [(i, w, rate_map.get((m.name, w), 0.0)) for i, w in enumerate(works)]})
    ply_rows = []
    if ply_ready:
        from .models import PlywoodOption
        ply_used = plywood.names_in_use()
        for o in plywood.context()['options']:
            ply_rows.append(dict(o, in_use=o['name'] in ply_used))
    return render_template('admin/rates.html', title='Manage Rates', materials=rows, mat_desc=M.descriptions(),
                           price_list=PriceListItem.query.order_by(PriceListItem.name).all(),
                           work_types=WORK_TYPES, ply_ready=ply_ready, plywood_rows=ply_rows,
                           ply_details=ply_ready and plywood.details_ready(),
                           boq_lines=_boq_lines() if boq.enabled() else None, boq_units=boq.UNITS, unit_choices=boq.unit_choices() if boq.enabled() else [],
                           own_units=boq.own_units() if boq.enabled() else [],
                           lump_lines=_lump_lines() if boq.ready() and not boq.enabled() else None,
                           **(_finish_context() if boq.enabled() else {}))


def _lump_lines():
    """Priced by material: the saved lump sums (Pooja civil works, debris removal…), BOQ lines with unit "lump sum"."""
    from . import boq
    from .models import BoqItem
    return BoqItem.query.filter(BoqItem.unit == boq.LUMP_SUM).order_by(BoqItem.category, BoqItem.name).all()


def _presentation_texts():
    """About us / Next steps for Settings, when presentation pages are on for this business (else None)."""
    from . import presentation
    if not presentation.enabled():
        return None
    from . import item_images
    return dict(presentation.texts(), photos=presentation.photos(), photos_ready=item_images.ready(),
                max_photos=presentation.MAX_PHOTOS)


def _finish_context():
    from . import finishes
    return {'option_sections': finishes.all_sections(), 'tick_sections': finishes.sections(),
            'max_sections': finishes.MAX_SECTIONS}


def _boq_lines():
    from .models import BoqItem
    return BoqItem.query.order_by(BoqItem.category, BoqItem.name).all()


def _plywood_ready():
    from . import plywood
    return plywood.table_ready()


def _adjustment(raw):
    """'+100', '-200', '' → float (₹/sqft, may be negative), or None if not a number."""
    from . import units
    raw = str(raw if raw is not None else '').strip().replace(',', '').replace('₹', '').replace(' ', '')
    if raw in ('', '+', '-'):
        return 0.0
    try:
        return units.rate_to_sqft(round(float(raw), 2))      # typed per the area unit; stored per sqft
    except ValueError:
        return None


def _save_plywood():
    """Names, adjustments, default, show/hide, delete and a new one, from the Plywood card. Returns errors.
    The default is always ₹0: choosing another default re-bases every adjustment on it, so the same plywood keeps
    the same price difference to the others."""
    from . import plywood
    from .models import PlywoodOption
    errors = []
    rows = PlywoodOption.query.order_by(PlywoodOption.sort_order, PlywoodOption.id).all()
    by_id = {str(r.id): r for r in rows}
    deleting = set(request.form.getlist('ply_delete'))
    for r in rows:
        sid = str(r.id)
        name = ' '.join((request.form.get(f'ply_name_{sid}', r.name) or '').split())[:plywood.NAME_MAX]
        if len(name) < 2:
            errors.append('Give every plywood a name (at least 2 characters).')
            continue
        if '|' in name:
            errors.append('A plywood name can\'t contain "|".')
            continue
        raw_adj = request.form.get(f'ply_adj_{sid}')
        adj = (r.adjustment or 0.0) if raw_adj is None else _adjustment(raw_adj)
        if adj is None:
            errors.append(f'{r.name}: enter the price difference as a number, e.g. 100 or -200.')
            continue
        if name != r.name:
            if any(o.name.lower() == name.lower() and o.id != r.id for o in rows):
                errors.append(f'"{name}" already exists.')
                continue
            # Quotations follow a renamed plywood
            Project.query.filter(Project.plywood == r.name).update({'plywood': name}, synchronize_session=False)
            Item.query.filter(Item.plywood == r.name).update({'plywood': name}, synchronize_session=False)
            r.name = name
        r.adjustment = adj
        r.active = bool(request.form.get(f'ply_active_{sid}'))
        if plywood.details_ready() and f'ply_details_{sid}' in request.form:
            r.details = ' '.join((request.form.get(f'ply_details_{sid}') or '').split())[:500] or None
    if errors:
        return errors
    new_default = by_id.get(request.form.get('ply_default') or '') or next((r for r in rows if r.is_default), None)
    for sid in deleting:
        r = by_id.get(sid)
        if not r:
            continue
        if r is new_default:
            errors.append(f'"{r.name}" is the default. Choose another default first.')
        elif plywood.in_use(r.name):
            errors.append(f'"{r.name}" is used on quotations, so it can\'t be deleted. Untick "Show" to hide it instead.')
        else:
            db.session.delete(r)
            rows.remove(r)
    if errors:
        return errors
    new_name = ' '.join((request.form.get('ply_new_name') or '').split())[:plywood.NAME_MAX]
    if new_name:
        adj = _adjustment(request.form.get('ply_new_adj'))
        if len(new_name) < 2 or '|' in new_name:
            errors.append('Give the new plywood a name (at least 2 characters, no "|").')
        elif adj is None:
            errors.append('Enter the new plywood\'s price difference as a number, e.g. 100 or -200.')
        elif any(o.name.lower() == new_name.lower() for o in rows):
            errors.append(f'"{new_name}" already exists.')
        else:
            base = new_default.adjustment if new_default else 0.0
            row = PlywoodOption(name=new_name, adjustment=adj + (base or 0.0), active=True,
                                is_default=not rows, sort_order=max([r.sort_order for r in rows] or [0]) + 1)
            if plywood.details_ready():
                row.details = ' '.join((request.form.get('ply_new_details') or '').split())[:500] or None
            db.session.add(row)
            rows.append(row)
            new_default = new_default or row
    if errors or not new_default:
        return errors
    if not new_default.active:
        new_default.active = True
    base = new_default.adjustment or 0.0
    cbase = new_default.cost_adjustment if new_default.cost_adjustment is not None else base
    if base or cbase:
        _shift_plywood_rates(base, cbase)
        if base:
            from . import units
            flash(f'Material rates priced on plywood moved by {round(units.rate_value(base), 2):+g} ₹{units.rate_label()}, '
                  f'so they\'re for {new_default.name} and every quotation keeps the same price.', 'info')
    for r in rows:                                     # re-base: the default is ₹0, others keep their difference
        old_cost = r.cost_adjustment if r.cost_adjustment is not None else (r.adjustment or 0.0)
        r.is_default = r is new_default
        r.adjustment = round((r.adjustment or 0.0) - base, 6)
        new_cost = round(old_cost - cbase, 6)          # the same extra cost relative to the new default
        if r.cost_adjustment is not None or abs(new_cost - r.adjustment) > 1e-6:
            r.cost_adjustment = new_cost               # (unset costs keep following the price difference when it fits)
    plywood.clear_cache()
    return errors


def _shift_plywood_rates(delta, cost_delta):
    """A new default plywood: rates (and costs) of materials priced on plywood move by its difference, so every
    plywood keeps exactly the price (and cost) it had."""
    from sqlalchemy.orm import undefer
    from . import billing
    from .models import CostRate
    names = {m.name for m in Material.query.options(undefer(Material.uses_plywood)).all() if m.uses_plywood}
    for r in ItemRate.query.all():
        if r.wood_type in names:
            r.rate_per_sqft = round(max((r.rate_per_sqft or 0.0) + delta, 0.0), 6)
    if billing.ready() and cost_delta:
        for c in CostRate.query.filter_by(kind='material'):
            if c.name.split('|', 1)[0] in names:
                c.cost = round(max((c.cost or 0.0) + cost_delta, 0.0), 6)


def _rate(raw):
    """A rate typed per the business's area unit (Settings → Units) → ₹ per sqft, as stored. Only the typed number
    is rounded, so ₹1,000/sq m shows as ₹1,000/sq m again."""
    from . import units
    try:
        return units.rate_to_sqft(max(0.0, round(float(raw or 0), 2)))
    except (TypeError, ValueError):
        return 0.0


def _save_materials_and_rates():
    """Renames and rates from the materials table. Returns error messages (caller commits / rolls back)."""
    from . import materials as M
    errors = []
    mats = Material.query.all()
    taken = {m.name.lower(): m.id for m in mats}
    descs = M.descriptions()
    descs_changed = False
    for m in mats:
        old_name = m.name
        new_name = request.form.get(f'name_{m.id}')
        if new_name is not None:
            try:
                new_name = M.clean_name(new_name)
            except ValueError as exc:
                errors.append(f'{m.name}: {exc}')
                continue
            if new_name != m.name:
                if taken.get(new_name.lower(), m.id) != m.id:
                    errors.append(f'"{new_name}" already exists.')
                    continue
                # Keep every quotation and rate pointing at the renamed material
                Item.query.filter(Item.wood_type == m.name).update({'wood_type': new_name}, synchronize_session=False)
                ItemRate.query.filter(ItemRate.wood_type == m.name).update({'wood_type': new_name},
                                                                          synchronize_session=False)
                _rename_material_costs(m.name, new_name)
                taken.pop(m.name.lower(), None)
                taken[new_name.lower()] = m.id
                m.name = new_name
        if m.name != old_name and old_name in descs:           # its description follows a rename
            descs[m.name] = descs.pop(old_name)
            descs_changed = True
        if f'desc_{m.id}' in request.form:                     # filled in on quotation lines when picked
            text = (request.form.get(f'desc_{m.id}') or '').strip()
            if text != descs.get(m.name, ''):
                descs[m.name] = text
                descs_changed = True
        if f'ply_seen_{m.id}' in request.form and _plywood_ready():
            m.uses_plywood = bool(request.form.get(f'ply_{m.id}'))
        for i, work in enumerate(WORK_TYPES if m.uses_work_types else ['']):
            field = f'rate_{m.id}_{i}'
            if field not in request.form:
                continue
            rate = _rate(request.form.get(field))
            row = ItemRate.query.filter_by(wood_type=m.name, work_type=work).first()
            if row:
                row.rate_per_sqft = rate
            else:
                db.session.add(ItemRate(wood_type=m.name, work_type=work, rate_per_sqft=rate))
    if descs_changed:
        M.set_descriptions(descs)
    return errors


def _material_action(action, mid):
    from . import materials as M
    m = db.session.get(Material, int(mid)) if mid.isdigit() else None
    if not m:
        return ['That material no longer exists.']
    if action == 'toggle':
        if m.active and Material.query.filter_by(active=True).count() <= 1:
            return ['Keep at least one material visible.']
        m.active = not m.active
        flash(f'"{m.name}" is now {"shown on new quotations" if m.active else "hidden from new quotations"}.', 'success')
        return []
    if action == 'delete':
        if M.in_use(m.name):
            return [f'"{m.name}" is used in existing quotations, so it can\'t be deleted. Hide it instead.']
        if m.active and Material.query.filter_by(active=True).count() <= 1:
            return ['Keep at least one material.']
        ItemRate.query.filter(ItemRate.wood_type == m.name).delete(synchronize_session=False)
        _rename_material_costs(m.name, None)
        db.session.delete(m)
        flash(f'Deleted "{m.name}".', 'success')
        return []
    return ['Unknown action.']


def _material_cost_rows(name):
    from . import billing
    from .models import CostRate
    if not billing.ready():
        return []
    return [c for c in CostRate.query.filter_by(kind='material') if c.name.split('|', 1)[0] == name]


def _rename_material_costs(old, new):
    """Costs follow a renamed material (new=None: the material was deleted)."""
    for c in _material_cost_rows(old):
        if new is None:
            db.session.delete(c)
        else:
            c.name = new + '|' + c.name.split('|', 1)[1]


# ── Costs & profit (owner only) ──────────────────────────────────────────────

def _parse_cost(raw):
    """'' → None (no cost set); otherwise a number ≥ 0, or False if invalid."""
    raw = (raw or '').strip().replace(',', '')
    if raw == '':
        return None
    try:
        value = float(raw)
    except ValueError:
        return False
    return value if value >= 0 else False


@admin_bp.route('/costs', methods=['GET', 'POST'])
def costs():
    """What each material and fitting costs you, so quotations show their estimated profit (admins only)."""
    from . import billing
    from . import materials as M
    from .models import CostRate
    if not billing.ready():
        flash('Costs & profit are available after the next database update.', 'warning')
        return redirect(url_for('admin.rates'))
    rates = {f'{r.wood_type}|{r.work_type}': r.rate_per_sqft for r in ItemRate.query.all()}
    existing = {(c.kind, c.name): c for c in CostRate.query.all()}
    combos = [(M.key(w, k), label) for w, k, label in M.combos(include_hidden=True)]
    fittings = PriceListItem.query.order_by(PriceListItem.name).all()
    from . import boq, finishes
    from .models import BoqItem
    by_item = boq.enabled()                  # priced by item: your items (saved lines) and item options have costs
    lines = BoqItem.query.order_by(BoqItem.category, BoqItem.name).all() if by_item else []
    opt_secs = [s for s in finishes.sections() if len(s['options']) > 1] if by_item else []
    if request.method == 'POST':
        errors = []

        def put(kind, name, raw, label):
            value = _parse_cost(raw)
            if kind == 'material' and value not in (None, False):
                from . import units
                value = units.rate_to_sqft(value)         # typed per the area unit; stored per sqft
            row = existing.get((kind, name))
            if value is False:
                errors.append(f'Enter a number for {label}.')
            elif value is None:
                if row:
                    db.session.delete(row)
            elif row:
                row.cost = value
            else:
                db.session.add(CostRate(kind=kind, name=name, cost=value))
        for i, (key, label) in enumerate(combos):
            if f'm_{i}' in request.form:            # (priced by item, the materials card is shown only on request)
                put('material', key, request.form.get(f'm_{i}'), label)
        for b in lines:                             # your items: cost per unit
            if f'l_{b.id}' in request.form:
                put('line', b.name, request.form.get(f'l_{b.id}'), b.name)
        opt_costs = {}
        for s in opt_secs:                          # item options: what each costs you extra ('' = as its price)
            for n, o in enumerate(s['options'][1:], 1):
                field = f"oc_{s['name']}|{o['name']}"
                if field not in request.form:
                    continue
                raw = (request.form.get(field) or '').strip().replace(',', '')
                if raw == '':
                    opt_costs[o['name'].lower()] = None
                    continue
                try:
                    opt_costs[o['name'].lower()] = round(float(raw), 2)
                except ValueError:
                    errors.append(f'Enter the extra cost of {o["name"]} as a number, e.g. 300 or -80.')
        if opt_costs and not errors:
            errors += finishes.set_costs(opt_costs)
        listed = {f.name.lower() for f in fittings}
        for f in fittings:
            if f'f_{f.id}' in request.form:
                put('fitting', f.name, request.form.get(f'f_{f.id}'), f.name)
        # Fittings typed on quotations that aren't on the price list
        for (kind, name), row in existing.items():
            if kind == 'fitting' and name.lower() not in listed:
                if f'x_{row.id}' in request.form:
                    put('fitting', name, request.form.get(f'x_{row.id}'), name)
        # What each other plywood costs you extra per sqft ('' = same as its price difference)
        from . import plywood
        if plywood.table_ready():
            from .models import PlywoodOption
            for o in PlywoodOption.query.filter_by(is_default=False):
                if f'pc_{o.id}' not in request.form:
                    continue
                raw = (request.form.get(f'pc_{o.id}') or '').strip()
                if raw == '':
                    o.cost_adjustment = None
                else:
                    value = _adjustment(raw)
                    if value is None:
                        errors.append(f'Enter the extra cost of {o.name} as a number, e.g. 80 or -150.')
                    else:
                        o.cost_adjustment = value
        extra_name = ' '.join((request.form.get('new_fitting') or '').split())[:120]
        if extra_name:
            if any(k == 'fitting' and n.lower() == extra_name.lower() for k, n in existing):
                errors.append(f'"{extra_name}" already has a cost.')
            else:
                put('fitting', extra_name, request.form.get('new_fitting_cost'), extra_name)
        if errors:
            db.session.rollback()
            for e in errors:
                flash(e, 'danger')
        else:
            db.session.commit()
            flash('Costs saved. Each quotation now shows its estimated profit (only admins see it).', 'success')
        return redirect(url_for('admin.costs'))
    listed = {f.name.lower() for f in fittings}
    extra = sorted([row for (kind, name), row in existing.items() if kind == 'fitting' and name.lower() not in listed],
                   key=lambda r: r.name.lower())
    from . import plywood
    ply_rows = []
    if plywood.table_ready():
        ply_rows = [o for o in plywood.context()['options'] if not o['default']]
    from . import item_costs
    line_costs = None
    if item_costs.enabled():                 # your cost on each line (console): which staff may see and type it
        line_costs = {'staff': User.query.filter_by(role='employee').order_by(User.id).all(),
                      'allowed': item_costs.staff_ids()}
    return render_template('admin/costs.html', title='Costs & profit', combos=combos, rates=rates,
                           fittings=fittings, extra=extra, plywood_rows=ply_rows, plywood_default=plywood.default_name(),
                           costs={k: v.cost for k, v in existing.items()}, line_costs=line_costs,
                           by_item=by_item, lines=lines, opt_secs=opt_secs)


@admin_bp.route('/costs/staff', methods=['POST'])
def cost_staff():
    """Which staff may see and type your cost on each line of a quotation (and so see its profit)."""
    from . import item_costs
    staff = {u.id for u in User.query.filter_by(role='employee')}
    ids = {int(x) for x in request.form.getlist('staff') if x.isdigit() and int(x) in staff}
    item_costs.set_staff(ids)
    db.session.commit()
    flash(f'{len(ids)} staff member{"" if len(ids) == 1 else "s"} can now see and enter costs on quotations.'
          if ids else 'Only admins can now see and enter costs on quotations.', 'success')
    return redirect(url_for('admin.costs') + '#line-costs')


PAYMENT_KEYS = ['razorpay_key_id', 'razorpay_key_secret', 'webhook_secret',
                'upi_id', 'bank_name', 'account_name', 'account_number', 'ifsc_code']
EMAIL_KEYS = ['admin_email', 'smtp_host', 'smtp_port', 'smtp_user', 'smtp_pass']
SECRET_KEYS = {'razorpay_key_secret', 'webhook_secret', 'smtp_pass'}
SETTINGS_TABS = ('company', 'appearance', 'pricing', 'documents', 'units', 'invoices', 'email')


def _save_plain_settings(keys):
    for key in keys:
        val = request.form.get(key, '').strip()
        # Don't blank out secrets if the field was left empty
        if key in SECRET_KEYS and not val:
            continue
        AppSetting.set(key, val)


@admin_bp.route('/payment-settings', methods=['GET', 'POST'])
def payment_settings():
    if request.method == 'POST':
        _save_plain_settings(PAYMENT_KEYS)
        db.session.commit()
        flash('Payment settings updated.', 'success')
        return redirect(url_for('admin.payment_settings'))
    settings = AppSetting.get_many(PAYMENT_KEYS)
    webhook_url = url_for('projects.razorpay_webhook', _external=True)
    status = {
        'has_keys': bool(settings['razorpay_key_id'] and settings['razorpay_key_secret']),
        'has_secret': bool(settings['webhook_secret']),
        'mode': razorpay_mode(settings['razorpay_key_id']),
    }
    return render_template('admin/payment_settings.html', title='Payment Settings',
                           settings=settings, webhook_url=webhook_url, status=status)


def razorpay_mode(key_id):
    """'test', 'live' or None, from the Razorpay key prefix."""
    key_id = (key_id or '').strip()
    if key_id.startswith('rzp_test_'):
        return 'test'
    if key_id.startswith('rzp_live_'):
        return 'live'
    return None


@admin_bp.route('/payment-settings/test', methods=['POST'])
def test_razorpay():
    """Check the saved Razorpay keys by making a harmless read-only API call."""
    import base64
    import urllib.error
    import urllib.request
    key_id = AppSetting.get('razorpay_key_id', '').strip()
    secret = AppSetting.get('razorpay_key_secret', '').strip()
    if not key_id or not secret:
        flash('Save your Razorpay Key ID and Key Secret first, then test the connection.', 'warning')
        return redirect(url_for('admin.payment_settings'))
    token = base64.b64encode(f'{key_id}:{secret}'.encode()).decode()
    req = urllib.request.Request('https://api.razorpay.com/v1/payment_links?count=1',
                                 headers={'Authorization': f'Basic {token}'})
    try:
        with urllib.request.urlopen(req, timeout=10):
            pass
        mode = razorpay_mode(key_id)
        flash(f'Connected to Razorpay{" in " + mode.upper() + " mode" if mode else ""}. Your keys work.', 'success')
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            flash('Razorpay rejected these keys. Check the Key ID and Key Secret, and that they belong to the same mode (test or live).', 'danger')
        else:
            flash(f'Razorpay answered with error {exc.code}. Make sure Payment Links are enabled on your Razorpay account.', 'danger')
    except Exception:
        flash('Could not reach Razorpay. Please try again in a minute.', 'danger')
    return redirect(url_for('admin.payment_settings'))


@admin_bp.route('/settings/test-email', methods=['POST'])
def test_email():
    """Send a test message to the admin email using the saved SMTP settings."""
    import smtplib
    import socket
    from .projects import _send_email, EmailNotConfigured
    to = AppSetting.get('admin_email', '').strip() or AppSetting.get('smtp_user', '').strip()
    try:
        _send_email(to, f'Test email from {branding.get_brand()["name"]}',
                    'Your email settings work. Payment notifications will be sent from this account.',
                    raise_errors=True)
        flash(f'Test email sent to {to}. Check the inbox (and spam folder).', 'success')
    except EmailNotConfigured as exc:
        flash(str(exc), 'warning')
    except smtplib.SMTPAuthenticationError:
        flash('The email server rejected the username or password. For Gmail, use an App Password, not your normal password.', 'danger')
    except (socket.gaierror, ConnectionRefusedError):
        flash('Could not find or connect to that SMTP host. Check the host name and port.', 'danger')
    except (socket.timeout, TimeoutError):
        flash('The connection timed out. Check the SMTP host and port (587 or 465).', 'danger')
    except Exception as exc:
        flash(f'Email could not be sent: {exc}', 'danger')
    return redirect(url_for('admin.settings', tab='email'))


def _save_brand_fields(brand_keys):
    """Save validated brand fields. Blank = fall back to env/default. Returns list of error messages."""
    errors = []
    for key in brand_keys:
        app_key = branding.FIELDS[key][0]
        raw = request.form.get(app_key, '').strip()
        value = branding.clean_value(key, raw)
        if value is None:
            errors.append(f'Invalid value for {key.replace("_", " ")}: "{raw}".')
            continue
        if key == 'background' and value and branding.luminance(value) < branding.MIN_BACKGROUND_LUMINANCE:
            errors.append('Page background is too dark for text to stay readable — pick a lighter shade.')
            continue
        # Store blank when it equals the deployment default, so env changes still apply
        AppSetting.set(app_key, '' if value == branding.env_default(key) and key in branding.THEME_KEYS else value)
    return errors


def _save_company_fields():
    """
    Save the Company tab. Company name and GSTIN lock once saved (see branding.locked_fields);
    saving a new value for them requires ticking the confirmation box. Returns error messages.
    """
    errors = []
    locked = branding.locked_fields()
    confirmed = bool(request.form.get('confirm_identity'))
    needs_confirm = []
    for key in branding.COMPANY_KEYS:
        app_key = branding.FIELDS[key][0]
        raw = request.form.get(app_key, '').strip()
        if key in ('name', 'gstin'):
            if key in locked:
                continue                       # read-only: ignore whatever was submitted
            if key == 'gstin' and raw:
                raw = raw.upper().replace(' ', '')
                if not branding.GSTIN_RE.match(raw):
                    errors.append(f'"{raw}" doesn\'t look like a valid GSTIN (15 characters, e.g. 29ABCDE1234F1Z5).')
                    continue
            current = (AppSetting.get(app_key, '') or '').strip()
            if branding.lock_enabled() and raw and raw != current and not confirmed:
                needs_confirm.append('company name' if key == 'name' else 'GSTIN')
                continue
            AppSetting.set(app_key, raw)
            if raw:
                branding.relock(key)
        else:
            AppSetting.set(app_key, raw)
    if needs_confirm:
        errors.append(f'Tick "These details are correct" to save your {" and ".join(needs_confirm)}. '
                      'They can\'t be changed later without contacting support.')
    return errors


def _save_invoice_settings():
    from . import billing
    errors = []
    prefix = billing.clean_prefix(request.form.get('invoice_prefix', ''))
    AppSetting.set('invoice_prefix', prefix or billing.DEFAULT_PREFIX)
    try:
        rate = float(request.form.get('invoice_gst_rate', billing.DEFAULT_GST_RATE))
    except ValueError:
        rate = -1
    if rate in billing.GST_RATES:
        AppSetting.set('invoice_gst_rate', f'{rate:g}')
    else:
        errors.append('Choose a GST rate.')
    AppSetting.set('invoice_hsn', re.sub(r'[^0-9A-Za-z]', '', request.form.get('invoice_hsn', ''))[:10])
    prices = request.form.get('invoice_prices')
    AppSetting.set('invoice_prices', prices if prices in (billing.PRICES_EXCLUSIVE, billing.PRICES_INCLUSIVE)
                   else billing.PRICES_EXCLUSIVE)
    AppSetting.set('invoice_notes', request.form.get('invoice_notes', '').strip()[:1500])
    AppSetting.set('invoice_with_gst', 'no' if request.form.get('invoice_with_gst') == 'no' else 'yes')
    AppSetting.set('invoice_layout', 'summary' if request.form.get('invoice_layout') == 'summary' else 'rooms')
    return errors


def _pdf_footer():
    """For Settings → Quotation PDFs → Footer: on/off, what they typed, and their Company phone and email (used when
    those boxes are empty)."""
    from . import pdf_footer
    brand = branding.get_brand()
    return {'on': pdf_footer.on(), **pdf_footer.saved(), 'company_phone': brand.get('phone') or '',
            'company_email': brand.get('email') or ''}


@admin_bp.route('/settings', methods=['GET', 'POST'])
def settings():
    tab = request.args.get('tab') or request.form.get('section') or 'company'
    tab = tab if tab in SETTINGS_TABS else 'company'

    if request.method == 'POST':
        errors = []
        if tab == 'company':
            errors = _save_company_fields()
            if not errors:                      # their own details now (even if the name is the one from their request)
                from .ops import PREFILLED_NAME_KEY
                AppSetting.set(PREFILLED_NAME_KEY, '')
        elif tab == 'appearance':
            if 'home_page' in request.form:          # where admins land after signing in
                from .auth import HOME_KEY
                AppSetting.set(HOME_KEY, 'dashboard' if request.form.get('home_page') == 'dashboard' else '')
            if request.form.get('reset_theme'):
                for key in branding.THEME_KEYS:
                    AppSetting.set(branding.FIELDS[key][0], '')
            else:
                errors = _save_brand_fields(branding.THEME_KEYS)
            uploading = request.files.get('logo') and request.files['logo'].filename
            logo_locked = 'logo' in branding.locked_fields()
            if (uploading or request.form.get('remove_logo')) and logo_locked:
                errors.append('Your logo is locked. Contact support to change it.')
            elif request.form.get('remove_logo'):
                branding.remove_logo()
            elif uploading:
                if branding.lock_enabled() and not request.form.get('confirm_logo'):
                    errors.append('Tick "This is my company\'s logo" to upload it. It can\'t be changed later without contacting support.')
                else:
                    try:
                        png, version = branding.process_logo_upload(request.files['logo'].read())
                        branding.save_logo_png(png, version)
                        branding.relock('logo')
                    except branding.LogoError as exc:
                        errors.append(str(exc))
        elif tab == 'documents':
            # Multi-line fields — preserve newlines, allow blanking
            from . import layout
            from . import richtext
            for key in ('material_specs', 'payment_terms', 'delivery_terms', 'important_notes', 'terms_conditions',
                        layout.DESCRIPTIONS_KEY):
                if key not in request.form:
                    continue
                value = request.form.get(key, '').strip()
                if key != layout.DESCRIPTIONS_KEY and richtext.is_html(value):
                    value = richtext.clean(value)   # from the rich text editor: only its formatting kept
                AppSetting.set(key, value)
            if request.form.get('initial_layout') in layout.layouts():
                AppSetting.set(layout.LAYOUT_KEY, request.form.get('initial_layout'))
            if 'customer_work_types' in request.form:   # Box Work / Frame Work on what the customer sees
                from .materials import SHOW_WORK_KEY
                AppSetting.set(SHOW_WORK_KEY, '1' if request.form.get('customer_work_types') == '1' else '')
            if 'quote_valid_days' in request.form:  # Validity: "Valid until" on the PDFs (empty: not shown)
                err = layout.set_valid_days(request.form.get('quote_valid_days'))
                if err:
                    errors.append(err)
            if 'page_breaks_shown' in request.form:     # which sections start on a new page in the PDF
                layout.set_page_breaks(request.form.getlist('page_break'))
            if 'quote_number_format' in request.form:   # Quotation numbers: the business's own format
                from . import quote_numbers
                err = quote_numbers.set_format(request.form.get('quote_number_format'), request.form.get('quote_number_start'))
                if 'quote_number_on_pdf_shown' in request.form:
                    quote_numbers.set_on_pdf(request.form.get('quote_number_on_pdf') == '1')
                if err:
                    errors.append(err)
            if request.form.get('front_page_remove') == '1' or request.files.get('front_page'):
                from . import item_images, photo_pages     # the business's own front page, page 1 of every PDF
                if request.form.get('front_page_remove') == '1':
                    photo_pages.set_front_page(None)
                else:
                    try:
                        raw = request.files['front_page'].read()
                        photo_pages.set_front_page(item_images.save_upload(raw, max_side=photo_pages.PAGE_SIDE).id)
                    except item_images.ImageError as exc:
                        errors.append(str(exc))
            if 'cover_slogan' in request.form:      # the designed cover page (app/photo_pages.py)
                from . import photo_pages
                photo_pages.save_texts(request.form.get('cover_slogan'), request.form.get('cover_tagline'))
            if 'about_us' in request.form:          # presentation pages (shown when turned on from the console)
                from . import presentation
                presentation.save_texts(request.form.get('about_us'), request.form.get('next_steps'))
                if 'about_photos_shown' in request.form:      # the photos under About us: kept ones in order, then new
                    raws = [f.read() for f in request.files.getlist('about_photos_new') if f and f.filename]
                    errors.extend(presentation.save_photos(request.form.getlist('about_photo'), raws))
            pdf_look.save(request.form)
            from . import pdf_footer                 # the contact footer (Instagram, WhatsApp, email)
            errors.extend(pdf_footer.save(request.form))
            if 'boq_rate_shown' in request.form:     # the BOQ's Rate column (only offered with the BOQ layout)
                shown = '1' in request.form.getlist('boq_rate_shown')
                AppSetting.set(layout.HIDE_RATE_KEY, '' if shown else '1')
            if 'boq_room_totals' in request.form:    # one amount per room, none on the lines
                AppSetting.set(layout.ROOM_TOTALS_KEY, '1' if '1' in request.form.getlist('boq_room_totals') else '')
            if 'boq_board_shown' in request.form:    # the plywood on each line, or once in the Terms
                AppSetting.set(layout.HIDE_BOARD_KEY, '' if '1' in request.form.getlist('boq_board_shown') else '1')
        elif tab == 'pricing':
            from . import boq
            mode = request.form.get('pricing_mode')
            if mode not in (boq.MATERIAL, boq.ITEM):
                errors.append('Choose how you price your work.')
            elif mode == boq.ITEM and not boq.ready():
                errors.append('Pricing by item needs the latest update of your app. Please contact support.')
            elif mode != boq.pricing_mode():                 # (saved unchanged: the PDF layout stays as chosen)
                boq.set_pricing(mode)
            else:
                __import__('app.setup_guide', fromlist=['mark']).mark('pricing')
            from . import rate_access
            AppSetting.set(rate_access.SCREEN_KEY, '1' if request.form.get('hide_rates_on_screen') == '1' else '0')
            if 'nos_on_rate_shown' in request.form:     # No's on area lines: pieces, or a factor on the rate
                AppSetting.set(boq.NOS_RATE_KEY, '1' if request.form.get('nos_on_rate') == '1' else '')
            if 'boms_shown' in request.form:            # BOMs: room-wise measurements, then quotations from them
                from . import boms
                AppSetting.set(boms.KEY, '1' if request.form.get('boms_on') == '1' else '')
                AppSetting.set(boms.STAFF_OFF_KEY, '' if request.form.get('boms_staff') == '1' else '1')
        elif tab == 'units':
            from . import units
            size, area = request.form.get('size_unit'), request.form.get('area_unit')
            if size not in units.SIZE_UNITS or area not in units.AREA_UNITS:
                errors.append('Choose a unit for sizes and for areas & rates.')
            else:
                AppSetting.set('size_unit', size)
                AppSetting.set('area_unit', area)
                units.clear_cache()
        elif tab == 'invoices':
            errors = _save_invoice_settings()
        elif tab == 'email':
            _save_plain_settings(EMAIL_KEYS)

        db.session.commit()
        for err in errors:
            flash(err, 'danger')
        if not errors:
            flash('Theme reset to defaults.' if request.form.get('reset_theme') else 'Settings saved.', 'success')
        back_to = request.form.get('back_to', '')            # a section's own Save button: back to that section
        return redirect(url_for('admin.settings', tab=tab,
                                _anchor=back_to if re.fullmatch(r'[\w-]{1,40}', back_to) else None))

    saved_keys = ([branding.FIELDS[k][0] for k in branding.COMPANY_KEYS + branding.THEME_KEYS]
                  + EMAIL_KEYS + ['material_specs', 'terms_conditions', 'payment_terms', 'delivery_terms', 'important_notes',
                                  'room_descriptions', 'home_page'])
    saved = AppSetting.get_many(saved_keys)
    from .pdf_utils import terms_text
    from . import layout as layout_mod
    saved['terms_conditions'] = terms_text()          # defaults until first saved; empty stays empty
    if tab == 'documents':                            # the rich text editors open with HTML (plain text: a numbered list)
        for key in ('material_specs', 'payment_terms', 'delivery_terms', 'important_notes', 'terms_conditions'):
            saved[key + '_html'] = layout_mod.section_editor_html(saved.get(key) or '')
    defaults = {branding.FIELDS[k][0]: branding.env_default(k)
                for k in branding.COMPANY_KEYS + branding.THEME_KEYS}
    from . import billing
    invoice_settings = billing.invoice_settings()
    support_display, support_url = branding.support_contact()
    support_links = {key: branding.support_message_url(what, current_user, request.host_url)
                     for key, what in (('name', 'company name'), ('gstin', 'GSTIN'), ('logo', 'logo'))}
    from . import layout, boq
    pricing = {'mode': boq.pricing_mode(), 'item_ready': boq.ready(),
               'hide_on_screen': __import__('app.rate_access', fromlist=['hidden_on_screen']).hidden_on_screen(),
               'nos_on_rate': boq.nos_on_rate(),
               'boms': __import__('app.boms', fromlist=['enabled']).enabled(),
               'boms_staff': __import__('app.boms', fromlist=['staff_allowed']).staff_allowed(),
               'boms_ready': __import__('app.boms', fromlist=['ready']).ready()} \
        if tab == 'pricing' else None
    return render_template('admin/settings.html', title='Settings', tab=tab, support_links=support_links, pricing=pricing,
                           initial_layout=layout.initial_layout(), layouts=layout.layouts(),
                           show_rate=layout.show_rate() if tab == 'documents' else True,
                           room_totals=layout.room_totals_only() if tab == 'documents' else False,
                           valid_days=layout.valid_days() if tab == 'documents' else None,
                           numbering=_numbering() if tab == 'documents' else None,
                           page_breaks=layout.page_breaks() if tab == 'documents' else None,
                           front_page=__import__('app.photo_pages', fromlist=['front_page']).front_page()
                           if tab == 'documents' else None,
                           front_page_ready=tab == 'documents' and __import__('app.item_images', fromlist=['ready']).ready(),
                           cover_texts=__import__('app.photo_pages', fromlist=['texts']).texts()
                           if tab == 'documents' and __import__('app.photo_pages', fromlist=['enabled']).enabled() else None,
                           show_board=layout.show_board() if tab == 'documents' else True,
                           single_pdf=layout.single_pdf(), choosing_pdf=layout.choosing(),
                           show_work_types=AppSetting.get('customer_work_types') == '1',
                           pdf_look=pdf_look.choices() if tab == 'documents' else None,
                           logo_mark=pdf_look.logo_mark() if tab == 'documents' else False,
                           pdf_footer=_pdf_footer() if tab == 'documents' else None,
                           approvals_on=__import__('app.approvals', fromlist=['enabled']).enabled() if tab == 'documents' else False,
                           preview_pid=db.session.query(db.func.max(Project.id)).scalar() if tab == 'documents' else None,
                           presentation=_presentation_texts() if tab == 'documents' else None,
                           section_variables=layout.variable_buttons() if tab == 'documents' else layout.VARIABLES,
                           var_example=layout.example_variable() if tab == 'documents' else 'plywood_details',
                           saved=saved, defaults=defaults, options=branding.ui_options(),
                           locked=branding.locked_fields(), lock_enabled=branding.lock_enabled(),
                           support_display=support_display, support_url=support_url,
                           invoice_settings=invoice_settings, gst_rates=billing.GST_RATES,
                           fy_example=billing.financial_year(date.today()),
                           business_state=billing.STATES.get(billing.business_state_code(), ''))


@admin_bp.route('/support')
def support():
    """Help: common questions, and the ways to reach us (WhatsApp, a free call for trials, email)."""
    from . import callbook, mailer
    return render_template('admin/support.html', title='Support', whatsapp=callbook.whatsapp_url(),
                           can_book=callbook.available(), email=mailer.sender())


@admin_bp.route('/reports')
def reports():
    """Sales, collections, invoices and estimated profit by financial year, with a projection (admins only)."""
    from . import reports as R
    return render_template('admin/reports.html', title='Reports', r=R.build())


def _numbering():
    from . import quote_numbers as QN
    return {'format': QN.fmt(), 'start': QN.start(), 'presets': QN.PRESETS, 'preview': QN.preview(),
            'resets': QN.resets(QN.fmt()), 'on_pdf': QN.on_pdf()}


@admin_bp.route('/notifications')
def notifications():
    from . import approvals
    all_notifs = Notification.query.order_by(Notification.created_at.desc()).all()
    acts = approvals.actions(all_notifs)
    # Mark all as read when page is opened
    Notification.query.filter_by(is_read=False).update({'is_read': True})
    db.session.commit()
    return render_template('admin/notifications.html', title='Notifications', notifications=all_notifs,
                           acts=acts, labels=approvals.LABELS, badges=approvals.BADGES)


@admin_bp.route('/notifications/clear', methods=['POST'])
def clear_notifications():
    Notification.query.delete()
    db.session.commit()
    flash('All notifications cleared.', 'success')
    return redirect(url_for('admin.notifications'))


@admin_bp.route('/projects')
def all_projects():
    return redirect(url_for('projects.list_projects'))


# ── Other companies (app/profiles.py): turned on per business by the operator ───────────────────────────────────

@admin_bp.route('/companies', methods=['GET', 'POST'])
def companies():
    """The business's other companies: each one's name, contact, GSTIN, tagline and logo, chosen per quotation."""
    from . import profiles
    if not profiles.enabled():
        abort(404)
    if request.method == 'POST':
        action = request.form.get('action')
        pid = request.form.get('id', type=int)
        try:
            if action == 'add':
                p = profiles.add(request.form)
                _profile_logo(p['id'])
                flash(f'"{p["name"]}" added. Choose it on a quotation (under the customer\'s name).', 'success')
            elif action == 'save' and pid:
                p = profiles.update(pid, request.form)
                _profile_logo(pid)
                flash(f'"{p["name"]}" saved.', 'success')
            elif action == 'delete' and pid:
                profiles.delete(pid)
                flash('Company deleted.', 'success')
            db.session.commit()
        except profiles.ProfileError as exc:
            db.session.rollback()
            flash(str(exc), 'danger')
        return redirect(url_for('admin.companies'))
    return render_template('admin/companies.html', title='Other companies', profiles=profiles.all_profiles(),
                           limit=profiles.limit(), can_add=profiles.can_add(), enabled=profiles.enabled(),
                           lock=branding.lock_enabled(), main=branding.get_brand(),
                           used={p['id']: profiles.quotations_using(p['id']) for p in profiles.all_profiles()},
                           pays={p['id']: profiles.payment_details(p) for p in profiles.all_profiles()},
                           locks={p['id']: profiles.locked(p) for p in profiles.all_profiles()})


def _profile_logo(pid):
    from . import profiles
    f = request.files.get('logo')
    if f and f.filename:
        if branding.lock_enabled() and not request.form.get('confirm_logo'):
            raise profiles.ProfileError('Tick "This is this company\'s logo" to upload it. It can\'t be changed later '
                                        'without contacting support.')
        profiles.set_logo(pid, f.read())
