import json
from datetime import datetime, timedelta
from urllib.parse import quote
from flask import (Blueprint, render_template, redirect, url_for, flash,
                   request, abort, send_file, current_app, make_response)
from flask_login import login_required, current_user
from . import db
from .models import (Project, Room, Item, MasterRoom, MasterItem, ItemRate,
                     ProjectEditLog, ProjectAccess, User, AppSetting, Payment,
                     PaymentLink, Notification, PriceListItem)
from .decorators import admin_required
from .catalog import STAGES, BOQ_ITEMS_LABEL, FIXED_ITEMS_LABEL
from .branding import get_brand
from . import billing
from .numbers import inr

projects_bp = Blueprint('projects', __name__)

def _get_price_list():
    """Fittings & accessories price list for the quotation form: [{name, price, unit}]."""
    return [{'name': p.name, 'price': p.price, 'unit': p.unit or ''}
            for p in PriceListItem.query.order_by(PriceListItem.name).all()]


def _get_item_rates():
    """{price key: rate per sqft}, including plywood variants (see plywood.rate_map)."""
    from . import plywood
    return plywood.rate_map()


class EmailNotConfigured(Exception):
    pass


def _send_email(to_address, subject, body, raise_errors=False, attachments=None):
    """
    Send a plain-text email via the SMTP settings in Admin → Settings → Email.
    Returns True on success. With raise_errors=True (used by "Send test email"),
    failures raise instead of returning False so the admin sees the reason.
    Port 465 uses SSL; any other port (normally 587) uses STARTTLS.
    attachments: [(filename, bytes, mime subtype e.g. 'pdf')]
    """
    import smtplib
    from email.mime.text import MIMEText
    from email.utils import formataddr
    smtp_host = AppSetting.get('smtp_host', '').strip()
    smtp_port = int(AppSetting.get('smtp_port', '587') or 587)
    smtp_user = AppSetting.get('smtp_user', '').strip()
    smtp_pass = AppSetting.get('smtp_pass', '').strip()
    from_addr = AppSetting.get('admin_email', '').strip() or smtp_user
    if not all([smtp_host, smtp_user, smtp_pass, to_address]):
        if raise_errors:
            raise EmailNotConfigured('Fill in SMTP host, username, password and admin email first.')
        return False
    try:
        if attachments:
            from email.mime.application import MIMEApplication
            from email.mime.multipart import MIMEMultipart
            msg = MIMEMultipart()
            msg.attach(MIMEText(body, 'plain', 'utf-8'))
            for filename, data, subtype in attachments:
                part = MIMEApplication(data, _subtype=subtype)
                part.add_header('Content-Disposition', 'attachment', filename=filename)
                msg.attach(part)
        else:
            msg = MIMEText(body, 'plain', 'utf-8')
        msg['Subject'] = subject
        msg['From']    = formataddr((get_brand()['name'], from_addr))
        msg['To']      = to_address
        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10) as s:
                s.login(smtp_user, smtp_pass)
                s.send_message(msg)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as s:
                s.ehlo()
                s.starttls()
                s.login(smtp_user, smtp_pass)
                s.send_message(msg)
        return True
    except Exception as exc:
        if raise_errors:
            raise
        current_app.logger.warning(f'Email send failed: {exc}')
        return False


def _ensure_creator_access(project, creator_user):
    """Auto-grant ProjectAccess to the creator if they are an employee and don't already have it."""
    if creator_user.is_admin:
        return  # admins see everything, no entry needed
    existing = ProjectAccess.query.filter_by(
        project_id=project.id, user_id=creator_user.id
    ).first()
    if not existing:
        db.session.add(ProjectAccess(
            project_id=project.id,
            user_id=creator_user.id,
            granted_by=creator_user.id   # self-granted (creator)
        ))


def _form_catalog(project, rooms=None):
    """Material options for the quotation form; keeps materials already used on `project` even if hidden since.
    `rooms`: the project's rooms if already loaded (rooms_with_items)."""
    from . import materials as M
    from . import plywood
    used = set()
    if project is not None:
        for room in (rooms if rooms is not None else project.rooms_with_items()):
            used |= {(i.wood_type, i.work_type) for i in room.item_list if not i.is_fixed}
    cat = M.form_catalog(used)
    if plywood.table_ready():
        plywood.ensure_options()
    ply = plywood.form_data()
    if request.method == 'POST' and request.form.get('plywood'):
        ply['selected'] = plywood.clean_choice(request.form.get('plywood'))
    else:
        ply['selected'] = plywood.project_plywood(project) if project is not None else None
    ply['selected'] = ply['selected'] or ply['default']
    ply['enabled'] = plywood.table_ready() and bool(ply['options'])
    cat['plywood_form'] = ply
    from . import layout
    cat['room_descriptions'] = layout.description_options()
    from . import cutlist, workshop
    cat['workshop_form'] = (dict(cutlist.designer_config(cutlist.load_settings()), checkUrl=url_for('workshop.check'))
                            if workshop.available() else None)
    from . import boq
    ready = boq.ready()
    has_boq = ready and project is not None and any(
        i.is_boq and i.unit != boq.LUMP_SUM                  # a lump sum is fine priced by material too
        for r in (rooms if rooms is not None else project.rooms_with_items()) for i in r.item_list)
    # BOQ lines on for the business, or already on this quotation (kept and editable if turned off later)
    on = ready and (boq.enabled() or has_boq)
    lump = ready and not on                                  # priced by material: one-off work as a lump sum
    cat['boq_form'] = {'enabled': on, 'units': boq.units_for_business(),
                       'saved': boq.saved_lines(lump_only=not on) if on or lump else [],
                       'by_item': boq.enabled(), 'lump_sum': lump}   # by_item: priced by item, BOQ lines only
    from . import item_images, quote_gst
    feats = AppSetting.get_many([item_images.KEY, quote_gst.KEY, quote_gst.RATE_KEY, 'feature_item_costs'])    # one query for both
    quote_gst.prime(feats)
    has_img = item_images.ready() and project is not None and any(
        i.image_id for r in (rooms if rooms is not None else project.rooms_with_items()) for i in r.item_list)
    cat['item_images'] = (feats[item_images.KEY] == '1' and item_images.ready()) or has_img   # photos (console)
    cat['quote_gst_rate'] = quote_gst.rate()                          # GST shown on quotations (console: per business)
    # Your cost on each line (console: per business; admins, and staff the admin allows) — or costs already typed
    from . import item_costs
    cat['item_costs'] = None
    if item_costs.can_edit() and (feats[item_costs.KEY] == '1' or (project is not None and any(
            i.own_cost is not None for r in (rooms if rooms is not None else project.rooms_with_items()) for i in r.item_list))):
        cat['item_costs'] = item_costs.form_data(_get_item_rates())
    if on:
        from . import finishes
        cat['boq_form']['finishes'] = finishes.for_form()     # Laminate / Acrylic +25%… (None: no finishes)
    cat['charge_suggestions'] = __import__('app.extra_charges', fromlist=['SUGGESTIONS']).SUGGESTIONS
    from . import depth
    cat['depth_on'] = depth.enabled()                     # the Depth box on each line (console: per business)
    return cat


def _set_project_plywood(project, form):
    """The quotation's plywood from the form (Admin → Rates → Plywood). The old free list is cleared once a
    quotation has a priced plywood, so the PDF shows one, not both."""
    from . import plywood
    if not plywood.table_ready() or not plywood.enabled() or 'plywood' not in form:
        return
    chosen = plywood.clean_choice(form.get('plywood')) or plywood.default_name()
    existing = project.status == 'complete' and project.id is not None
    if existing and project.plywood is None and chosen == plywood.default_name():
        return          # a quotation from before plywood pricing, left on the default: nothing changes
    project.plywood = chosen
    project.plywood_thickness = ''


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _set_cost(item, data, room_name, cost_ok, kept, per_area):
    """Your cost on the line (app/item_costs.py): as typed when the user may type costs and the form sent one
    (per the area unit for a measured item, stored per sqft); otherwise the cost already on that line, if any."""
    from . import item_costs
    if 'cost' in data and cost_ok:
        value = item_costs.clean(data.get('cost'))
        if value is not None and per_area:
            from . import units
            value = round(units.rate_to_sqft(value), 6)
    else:
        value = kept.get((room_name.lower(), item.name.lower()))
    if value is not None:
        item.cost_price = value


def _save_project_data(project, rooms_data, remember=True):
    """Delete existing rooms/items and save new ones. Returns grand_total. remember: learn its BOQ lines (not for
    auto-saved drafts, where a name may be half-typed)."""
    from . import item_costs
    cost_ok = item_costs.can_edit()            # may type costs; otherwise keep the ones already typed
    kept_costs = item_costs.own_costs(project) if item_costs.ready() else {}
    # Remove existing rooms (cascade deletes items)
    for room in project.rooms.all():
        db.session.delete(room)
    db.session.flush()

    item_rates_flat = _get_item_rates()
    grand_total = 0.0
    from . import materials as M
    from . import plywood
    from . import layout
    ply_ready = plywood.table_ready()
    desc_ready = layout.description_ready()
    project_ply = plywood.project_plywood(project)
    valid_combos = {(w, k) for w, k, _ in M.combos(include_hidden=True)}
    fallback_combo = M.default_combo()
    from . import boq, finishes, item_images
    boq_ready = boq.ready()
    boq_on = boq_ready and boq.enabled()
    boq_used = []
    # Photos on lines (kept even if the feature is turned off later: they're part of what was quoted)
    img_ok = item_images.valid_ids(i.get('image_id') for rd in rooms_data for i in rd.get('items', [])
                                   if i.get('image_id')) if item_images.ready() else set()
    from . import cutlist, workshop
    ws_ready = workshop.ready()        # designs are kept even if Workshop is turned off later

    from . import depth as _depth
    depth_ready = _depth.ready()       # a depth typed is kept even if the Depth box is turned off later

    def _set_depth(item, data):
        if depth_ready:
            d = _depth.clean(data.get('depth'))
            if d:
                item.depth = d

    def _set_design(item, data):
        d = cutlist.clean_design(data.get('design')) if ws_ready and data.get('design') else None
        if d and item.length and item.width:
            item.design = json.dumps(d)                        # BOQ lines on this quotation, to remember (boq.remember)

    for rd in rooms_data:
        room_name = rd.get('name', '').strip()
        if not room_name:
            continue
        room = Room(project_id=project.id, name=room_name)
        if desc_ready:                         # only once the database has the column
            # one or more of the admin's descriptions, one per line
            lines = [' '.join(l.split()) for l in str(rd.get('description') or '').splitlines()]
            room.description = '\n'.join(dict.fromkeys(l for l in lines if l))[:2000] or None
        db.session.add(room)
        db.session.flush()

        # Auto-learn room name (case-insensitive dedup)
        if not MasterRoom.query.filter(MasterRoom.name.ilike(room_name)).first():
            db.session.add(MasterRoom(name=room_name))

        for id_ in rd.get('items', []):
            item_name = id_.get('name', '').strip()
            if not item_name:
                continue
            description = boq.clean_description(id_.get('description')) if boq_ready else None
            kind = id_.get('type')
            if kind == 'boq' and not boq_on and not (boq_ready and boq.clean_unit(id_.get('unit')) == boq.LUMP_SUM):
                kind = 'fixed'                 # BOQ lines turned off: keep the line, priced the same way (a lump sum stays)
            if kind in ('fixed', 'boq'):
                # Fittings & accessories, or a BOQ line: quantity × unit price, no dimensions
                try:
                    quantity = float(id_.get('quantity', 1))
                    unit_price = float(id_.get('unit_price', 0))
                except (ValueError, TypeError):
                    continue
                if quantity < 0 or unit_price < 0 or (quantity == 0 and kind != 'boq'):
                    continue                   # a BOQ line with no quantity is a rate-only line (rate card)
                to_follow = kind == 'boq' and bool(id_.get('tbc'))     # "Price to follow": no rate yet
                if to_follow:
                    unit_price = 0.0
                finish = finishes.clean(id_.get('finish')) if kind == 'boq' else ''   # Acrylic|Century Bond…
                item = Item(room_id=room.id, name=item_name[:100], item_type=kind,
                            quantity=quantity, unit_price=None if to_follow else unit_price,
                            length=0, width=0, area=0, wood_type='', work_type='')
                finishes.store(item, finish)                    # kept in wood_type (and work_type when long)
                if boq_ready and kind == 'boq':
                    item.unit = boq.clean_unit(id_.get('unit'))
                    # A size: the quantity is worked out from it (length × width × No's, or length × No's)
                    try:
                        l_ = max(float(id_.get('length') or 0), 0.0)
                        w_ = max(float(id_.get('width') or 0), 0.0)
                        n_ = boq.clean_count(id_.get('count'), boq.clean_unit(id_.get('unit')))
                    except (ValueError, TypeError):
                        l_, w_, n_ = 0.0, 0.0, 1
                    mode = boq.size_mode(item.unit)
                    if mode and l_ > 0 and (mode == 'length' or w_ > 0):
                        item.length, item.width = l_, (w_ if mode == 'area' else 0)
                        item.quantity = quantity = boq.quantity_from_size(item.unit, l_, w_, n_)
                    boq_used.append((item_name[:100], description, item.unit,
                                     finishes.base_rate(unit_price, finish) if finish else unit_price,
                                     bool(id_.get('save_default')) and not to_follow,
                                     room_name))
                if description:
                    item.description = description
                if img_ok and _int(id_.get('image_id')) in img_ok:
                    item.image_id = _int(id_.get('image_id'))
                if kind == 'boq':
                    _set_design(item, id_)
                _set_depth(item, id_)
                _set_cost(item, id_, room_name, cost_ok, kept_costs, per_area=False)
                db.session.add(item)
                grand_total += quantity * unit_price
                continue
            try:
                length = float(id_.get('length', 0))
                width = float(id_.get('width', 0))
            except (ValueError, TypeError):
                continue
            typed_area = None                  # the area typed directly (no size): length and width stay 0
            if length <= 0 or width <= 0:
                try:
                    typed_area = float(id_.get('area') or 0) if id_.get('size_mode') == 'area' else 0
                except (ValueError, TypeError):
                    typed_area = 0
                if not (0 < typed_area <= 100000):
                    continue
                length = width = 0.0
            try:
                count = min(max(int(float(id_.get('count') or 1)), 1), 999)   # "No's": identical pieces
            except (ValueError, TypeError):
                count = 1
            if typed_area:
                count = 1
            area = round(typed_area, 4) if typed_area else round(length * width * count, 4)
            wood_type = str(id_.get('wood_type') or '')
            work_type = str(id_.get('work_type') or '')       # '' = a material with one rate (e.g. Glass)
            if (wood_type, work_type) not in valid_combos:
                wood_type, work_type = fallback_combo

            item = Item(
                room_id=room.id,
                name=item_name,
                length=length,
                width=width,
                area=area,
                wood_type=wood_type,
                work_type=work_type,
                quantity=count if count > 1 else None
            )
            if description:
                item.description = description
            if img_ok and _int(id_.get('image_id')) in img_ok:
                item.image_id = _int(id_.get('image_id'))
            _set_design(item, id_)
            _set_depth(item, id_)
            _set_cost(item, id_, room_name, cost_ok, kept_costs, per_area=True)
            item_ply = None
            if ply_ready:                      # only once the database has the column
                item_ply = plywood.clean_choice(id_.get('plywood'))
                if wood_type not in plywood.context()['materials'] or item_ply == project_ply:
                    item_ply = None            # same as the quotation's: follow it
                item.plywood = item_ply
            db.session.add(item)
            grand_total += area * item_rates_flat.get(
                plywood.key_for(wood_type, work_type, item_ply or project_ply), 0)

            # Auto-learn item name (case-insensitive dedup)
            if not MasterItem.query.filter(MasterItem.name.ilike(item_name)).first():
                db.session.add(MasterItem(name=item_name))

    if boq_used and remember:
        boq.remember(boq_used)
    return round(grand_total, 2)


@projects_bp.route('/projects')
@login_required
def list_projects():
    # Purge drafts older than 48 hours
    cutoff = datetime.utcnow() - timedelta(hours=48)
    old_drafts = Project.query.filter(
        Project.status == 'draft',
        Project.updated_at < cutoff
    ).all()
    for d in old_drafts:
        db.session.delete(d)
    if old_drafts:
        db.session.commit()

    page = request.args.get('page', 1, type=int)
    search = request.args.get('q', '').strip()
    stage = request.args.get('stage', '').strip()
    stage = stage if stage in STAGES else ''
    if current_user.is_admin:
        query = Project.query
    else:
        # Access is controlled entirely via ProjectAccess for employees
        # (creator is auto-added to ProjectAccess on save; admin can revoke it)
        accessible_ids = db.session.query(ProjectAccess.project_id).filter_by(user_id=current_user.id)
        query = Project.query.filter(Project.id.in_(accessible_ids))
    from . import quote_numbers
    numbers = quote_numbers.known()           # 2026111801… (numbered below when one on the page has none yet)
    if search:
        # Names and mobiles are encrypted, so match them in Python after decrypting; or a quotation number
        needle = search.lower()
        rows = query.with_entities(Project.id, Project.customer_name, Project.mobile).all()
        ids = [r.id for r in rows if needle in (r.customer_name or '').lower() or needle in (r.mobile or '')
               or needle.split('/')[0] in (numbers.get(r.id) or '-')]
        query = query.filter(Project.id.in_(ids))
    # Stage counts for the filter pills (drafts are unfinished forms, so they have no real stage)
    stage_counts = dict(
        query.filter(Project.status != 'draft')
             .with_entities(Project.stage, db.func.count(Project.id))
             .group_by(Project.stage).all()
    )
    all_count = query.count()
    if stage:
        query = query.filter(Project.stage == stage, Project.status != 'draft')
    projects = query.order_by(Project.created_at.desc()).paginate(
        page=page, per_page=15, error_out=False
    )

    # Admin extras: employee list + per-project access map for the modal
    employees = []
    access_map = {}
    creator_map = {}   # project_id → creator user_id (so modal can lock the creator)
    if current_user.is_admin:
        employees = User.query.filter_by(role='employee').order_by(User.username).all()
        page_ids = [p.id for p in projects.items]
        from . import access as _access
        q = ProjectAccess.query.filter(ProjectAccess.project_id.in_(page_ids))
        if _access.edit_ready():
            from sqlalchemy.orm import undefer
            q = q.options(undefer(ProjectAccess.can_edit))
        for row in q.all():                 # {project: {user: 'view' | 'edit'}}
            access_map.setdefault(row.project_id, {})[row.user_id] = \
                'edit' if _access.edit_ready() and row.can_edit else 'view'
        # Build creator map so the modal knows who made each quotation
        for p in projects.items:
            creator_map[p.id] = p.created_by

    employees_json = [{'id': e.id, 'username': e.username} for e in employees]
    from . import access as _access
    editable_ids = _access.edit_ids(current_user, [p.id for p in projects.items])
    setup = None
    if current_user.is_admin:                     # "Finish setting up" card until the guide is done or hidden
        from . import setup_guide
        st = setup_guide.status()
        setup = st if st['show_card'] else None
    if any(p.status != 'draft' and p.id not in numbers for p in projects.items):
        numbers = quote_numbers.assign()
    revs = quote_numbers.revisions([p.id for p in projects.items if p.status != 'draft'])
    __import__('app.extra_charges', fromlist=['prefetch']).prefetch([p.id for p in projects.items])
    quote_nos = {p.id: quote_numbers.label(numbers.get(p.id), revs.get(p.id)) for p in projects.items
                 if p.status != 'draft' and numbers.get(p.id)}
    from . import approvals as _ap
    approval_of = _ap.states()
    held_ids = {p.id for p in projects.items if _ap.blocks(p)}     # their PDF opens marked Draft (not for admins)
    return render_template('projects/list.html', projects=projects, search=search, setup=setup, quote_nos=quote_nos,
                           approval_of=approval_of, held_ids=held_ids, approval_labels=_ap.LABELS, approval_badges=_ap.BADGES,
                           stage=stage, stage_counts=stage_counts, all_count=all_count,
                           title='Quotations', employees=employees,
                           employees_json=employees_json,
                           access_map=access_map,
                           creator_map=creator_map, editable_ids=editable_ids,
                           edit_access_ready=_access.edit_ready())


@projects_bp.route('/projects/new', methods=['GET', 'POST'])
@login_required
def create_project():
    form_cat = _form_catalog(None)

    if request.method == 'POST':
        master_rooms = __import__('app.business', fromlist=['room_names']).room_names()
        master_items = __import__('app.business', fromlist=['item_names']).item_names()
        item_rates = _get_item_rates()
        customer_name  = request.form.get('customer_name', '').strip()
        mobile         = request.form.get('mobile', '').strip()
        email          = request.form.get('email', '').strip()
        address        = request.form.get('address', '').strip()
        discount_type  = request.form.get('discount_type', 'none').strip()
        try:
            discount_value = float(request.form.get('discount_value', 0) or 0)
        except ValueError:
            discount_value = 0.0
        rooms_json        = request.form.get('rooms_data', '[]')
        plywood_thickness = ','.join(request.form.getlist('plywood_thickness'))

        errors = []
        if not customer_name:
            errors.append('Customer name is required.')
        if not mobile:
            errors.append('Mobile number is required.')
        if not mobile.lstrip('+').replace('-', '').replace(' ', '').isdigit() and mobile:
            errors.append('Mobile number must contain only digits.')

        try:
            rooms_data = json.loads(rooms_json)
        except (json.JSONDecodeError, ValueError):
            rooms_data = []
            errors.append('Form data is invalid. Please try again.')

        valid_rooms = [
            r for r in rooms_data
            if r.get('name', '').strip() and
            any(i.get('name', '').strip() for i in r.get('items', []))
        ]
        if not valid_rooms:
            errors.append('At least one room with one item is required.')

        if errors:
            for err in errors:
                flash(err, 'danger')
            return render_template('projects/form.html',
                                   title='New Quotation',
                                   master_rooms=master_rooms,
                                   master_items=master_items,
                                   **form_cat,
                                   item_rates=item_rates,
                                   price_list=_get_price_list(),
                                   form_data={'customer_name': customer_name,
                                              'mobile': mobile,
                                              'alt_mobile': request.form.get('alt_mobile', ''),
                                              'email': email,
                                              'address': address,
                                              'plywood_thickness': plywood_thickness},
                                   rooms_json=rooms_json,
                                   from_bom=_from_bom(request.form.get('bom_id', type=int)),
                                   project=None)

        # If JS auto-saved a draft, promote it to complete instead of creating new
        draft_id = request.form.get('draft_id', '').strip()
        project = None
        if draft_id:
            project = Project.query.get(int(draft_id))
            if not project or project.created_by != current_user.id or project.status != 'draft':
                project = None

        if project:
            project.customer_name     = customer_name
            project.mobile            = mobile
            project.email             = email or None
            project.address           = address or None
            project.discount_type     = discount_type if discount_type in ('percentage', 'fixed') else 'none'
            project.discount_value    = discount_value
            project.plywood_thickness = plywood_thickness
        else:
            project = Project(
                customer_name=customer_name,
                mobile=mobile,
                email=email or None,
                address=address or None,
                created_by=current_user.id,
                grand_total=0.0,
                discount_type=discount_type if discount_type in ('percentage', 'fixed') else 'none',
                discount_value=discount_value,
                plywood_thickness=plywood_thickness,
            )
            db.session.add(project)
            db.session.flush()

        _set_project_plywood(project, request.form)
        grand_total = _save_project_data(project, rooms_data)
        project.grand_total = grand_total
        project.status = 'complete'
        if 'extra_charges' in request.form:                  # Delivery charges…: the whole quotation, never discounted
            __import__('app.extra_charges', fromlist=['save']).save(project.id, request.form.get('extra_charges'))
        if 'alt_mobile' in request.form:                     # optional, on the quotation beside the mobile
            __import__('app.alt_mobile', fromlist=['save']).save(project.id, request.form.get('alt_mobile'))
        _ensure_creator_access(project, current_user)
        from . import photo_pages                            # a template's / duplicated quotation's photo pages
        if request.form.get('photo_pages') and photo_pages.enabled():
            from . import item_images
            wanted = [v for v in request.form.get('photo_pages').split(',') if v.strip().isdigit()]
            have = item_images.valid_ids(wanted)
            photo_pages.set_for_project(project.id, [int(v) for v in wanted if int(v) in have])
        if photo_pages.enabled():                            # its cover photo and package name (a template's name)
            from . import item_images
            cp = request.form.get('cover_photo', '')
            if cp.isdigit() and item_images.valid_ids([cp]):
                photo_pages.set_cover_photo(project.id, int(cp))
            if request.form.get('package'):
                photo_pages.set_package(project.id, request.form.get('package'))
        bom = _from_bom(request.form.get('bom_id', type=int))
        if bom:                                              # made from a BOM: shown on it (app/boms.py)
            __import__('app.boms', fromlist=['link']).link(project.id, bom['bom'].id)
        db.session.commit()
        billing.record_revision(project, current_user)       # R1
        db.session.commit()
        _approval_changed(project)

        flash('Quotation created successfully!', 'success')
        return redirect(url_for('projects.view_project', project_id=project.id))

    # Start from an earlier quotation (Duplicate) or a template: everything but the customer
    from . import quote_templates as QT
    start, started_from, form_data, from_bom, bom_args = None, None, {}, None, ''
    from .demo import demo_enabled, sample_id
    if request.args.get('try') and demo_enabled() and sample_id():
        # Public demo, "Make your own": the sample's first room and a made-up customer, so a visitor only changes a size
        sample = Project.query.get(sample_id())
        if sample:
            rooms = sample.rooms_with_items()[:1]
            start = {'rooms_json': _build_rooms_json(sample, rooms=rooms), 'discount_type': 'none', 'discount_value': 0,
                     'plywood_thickness': sample.plywood_thickness or ''}
            form_cat = _form_catalog(sample, rooms)
            form_data = {'customer_name': 'My first customer', 'mobile': '9000000000'}
    elif request.args.get('from', type=int):
        from . import access, plywood as _ply
        src = Project.query.get(request.args.get('from', type=int))
        if src and src.status != 'draft' and access.can_view(src, current_user):
            start = QT.start_from_project(src)
            form_cat = _form_catalog(src)                       # its materials and plywood
            started_from = f'quotation #{src.id} ({src.customer_name})'
            from . import boms as _boms                         # a copy of a BOM's quotation (premium from basic)
            src_bom = _boms.linked_bom(src.id) if _boms.can_use(current_user) else None
            from_bom = _from_bom(src_bom.id) if src_bom else None
    elif request.args.get('template'):
        tpl = QT.get(request.args.get('template'))
        if tpl:
            start = QT.start_from_template(tpl)
            from . import plywood as _ply
            if tpl.get('plywood') and _ply.known(tpl['plywood']):
                form_cat['plywood_form']['selected'] = tpl['plywood']
            started_from = f'the "{tpl["name"]}" template'
    if request.args.get('bom', type=int):
        # Create quotation on a BOM: its customer, and a room for each area ticked (after a template's rooms, if any)
        from_bom = _from_bom(request.args.get('bom', type=int))
        if from_bom:
            from . import boms as _boms
            bom = from_bom['bom']
            rooms = _boms.start_rooms(bom, _boms.picked_indexes(request.args.get('areas')))
            existing = json.loads(start['rooms_json']) if start else []
            have = {str(r.get('name', '')).lower() for r in existing}
            merged = existing + [r for r in rooms if r['name'].lower() not in have]
            start = dict(start or {'discount_type': 'none', 'discount_value': 0, 'plywood_thickness': ''},
                         rooms_json=json.dumps(merged))
            form_data = {'customer_name': bom.customer_name, 'mobile': bom.mobile, 'email': bom.email or '',
                         'address': bom.address or ''}
            from_bom['rooms'] = len(rooms)
            from urllib.parse import urlencode
            bom_args = '&' + urlencode({'bom': bom.id, 'areas': request.args.get('areas', '')})
    return render_new_form(start, started_from, form_data, form_cat, from_bom=from_bom, bom_args=bom_args)


def _from_bom(bom_id):
    """{'bom', 'rows', 'total'} for a BOM the current user may make quotations from, else None."""
    if not bom_id:
        return None
    from . import boms as _boms
    if not _boms.can_use(current_user):
        return None
    bom = _boms.get(bom_id)
    if bom is None:
        return None
    rows = _boms.areas_of(bom)
    return {'bom': bom, 'rows': rows, 'total': _boms.total(rows)}


def render_new_form(start=None, started_from=None, form_data=None, form_cat=None, ai_draft=None, template_edit=None,
                    title='New Quotation', template_media=False, from_bom=None, bom_args=''):
    """The new quotation form, filled in from `start` (a quotation, template or AI draft: rooms_json, discount,
    plywood) when given. ai_draft: what the AI says to check (app/ai_tools.py)."""
    from . import ai_tools, quote_templates as QT
    from .demo import demo_enabled
    form_data = form_data or {}
    return render_template('projects/form.html',
                           title=title, template_edit=template_edit, template_media=template_media,
                           master_rooms=__import__('app.business', fromlist=['room_names']).room_names(),
                           master_items=__import__('app.business', fromlist=['item_names']).item_names(),
                           **(form_cat or _form_catalog(None)),
                           item_rates=_get_item_rates(),
                           price_list=_get_price_list(),
                           form_data={**form_data, 'plywood_thickness': start['plywood_thickness']} if start else form_data,
                           rooms_json=start['rooms_json'] if start else '[]',
                           start=start, started_from=started_from, templates=QT.all_templates(),
                           chosen_template=request.args.get('template', ''),
                           ai_draft=ai_draft, ai_draft_on=ai_tools.available('draft') or ai_tools.available('photos') or demo_enabled(),
                           from_bom=from_bom, bom_args=bom_args, project=None)


@projects_bp.route('/projects/<int:project_id>/template', methods=['POST'])
@login_required
@admin_required
def save_as_template(project_id):
    """Save this quotation's rooms, lines, discount and plywood as a template for new quotations."""
    from . import quote_templates as QT
    project = Project.query.get_or_404(project_id)
    try:
        QT.save(request.form.get('name'), project)
    except ValueError as exc:
        flash(str(exc), 'danger')
    else:
        db.session.commit()
        flash(f'Saved as the template "{" ".join(request.form.get("name", "").split())}". New quotations can start from it.', 'success')
    return redirect(url_for('projects.view_project', project_id=project_id))


@projects_bp.route('/templates', methods=['GET', 'POST'])
@login_required
@admin_required
def manage_templates():
    """Admin → Templates: make (New template), clone, rename or delete quotation templates."""
    from . import quote_templates as QT
    if request.method == 'POST':
        tid = request.form.get('id', '')
        try:
            if request.form.get('action') in ('new', 'clone'):
                new_id = QT.create(request.form.get('name')) if request.form.get('action') == 'new' \
                    else QT.clone(tid, request.form.get('name'))
                db.session.commit()
                flash('Template made. Add or change its rooms and lines, then Save template.'
                      if request.form.get('action') == 'new' else 'Template cloned. Change what differs, then Save template.', 'success')
                return redirect(url_for('projects.edit_template', template_id=new_id))
            if request.form.get('action') == 'delete':
                QT.delete(tid)
                flash('Template deleted.', 'success')
            else:
                QT.rename(tid, request.form.get('name'))
                flash('Template renamed.', 'success')
            db.session.commit()
        except ValueError as exc:
            flash(str(exc), 'danger')
        return redirect(url_for('projects.manage_templates'))
    return render_template('projects/templates.html', title='Quotation templates', templates=QT.all_templates())


@projects_bp.route('/templates/<template_id>/edit')
@login_required
@admin_required
def edit_template(template_id):
    """The quotation form in template mode: change a template's rooms, lines, descriptions and rates."""
    from . import quote_templates as QT
    tpl = QT.get(template_id)
    if not tpl:
        flash('That template no longer exists.', 'warning')
        return redirect(url_for('projects.manage_templates'))
    start = QT.start_from_template(tpl)
    from . import photo_pages
    return render_new_form(start, template_edit=tpl, title=f'Edit template: {tpl["name"]}',
                           template_media=photo_pages.enabled())


@projects_bp.route('/templates/<template_id>/media', methods=['POST'])
@login_required
@admin_required
def template_media(template_id):
    """A template's cover photo, package name and gallery (Edit lines → Cover & gallery)."""
    from . import item_images, photo_pages as PP, quote_templates as QT
    tpl = QT.get(template_id)
    if not tpl or not PP.enabled():
        abort(404)
    do = request.form.get('do', '')
    gallery = [i for i in (tpl.get('photo_pages') or [])]
    try:
        if do == 'cover':
            f = request.files.get('photo')
            if f and f.filename:
                QT.set_media(template_id, cover_photo=item_images.save_upload(f.read(), max_side=PP.PAGE_SIDE).id)
            if 'package' in request.form:
                QT.set_media(template_id, package=request.form.get('package'))
        elif do == 'cover_remove':
            QT.set_media(template_id, cover_photo=None)
        elif do == 'add':
            raws = [f.read() for f in request.files.getlist('photos') if f and f.filename]
            if len(gallery) + len(raws) > PP.MAX_PAGES:
                raise item_images.ImageError(f'Up to {PP.MAX_PAGES} gallery photos.')
            QT.set_media(template_id, photo_pages=gallery + [item_images.save_upload(r, max_side=PP.PAGE_SIDE).id for r in raws])
        elif do.startswith(('up:', 'down:', 'remove:')):
            act, img = do.split(':', 1)
            if img.isdigit() and int(img) in gallery:
                i = gallery.index(int(img))
                if act == 'remove':
                    gallery.pop(i)
                else:
                    j = max(0, min(len(gallery) - 1, i + (-1 if act == 'up' else 1)))
                    gallery[i], gallery[j] = gallery[j], gallery[i]
                QT.set_media(template_id, photo_pages=gallery)
    except (item_images.ImageError, ValueError) as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    else:
        db.session.commit()
        flash('Template saved: quotations made from it from now on get this cover and gallery.', 'success')
    return redirect(url_for('projects.edit_template', template_id=template_id) + '#templateMedia')


@projects_bp.route('/templates/<template_id>/save', methods=['POST'])
@login_required
@admin_required
def save_template(template_id):
    from . import quote_templates as QT, plywood
    try:
        rooms = json.loads(request.form.get('rooms_data') or '[]')
        QT.update(template_id, rooms, request.form.get('discount_type'), request.form.get('discount_value', type=float),
                  plywood.clean_choice(request.form.get('plywood')) if 'plywood' in request.form else None,
                  request.form.get('extra_charges') if 'extra_charges' in request.form else None)
    except (ValueError, TypeError) as exc:
        flash(str(exc) if isinstance(exc, ValueError) and str(exc) else 'The template could not be saved.', 'danger')
        return redirect(url_for('projects.edit_template', template_id=template_id))
    db.session.commit()
    flash(f'Template "{QT.get(template_id)["name"]}" saved. New quotations from it start with these lines.', 'success')
    return redirect(url_for('projects.manage_templates'))


def _approval_info(project):
    """The quotation's approval for its page (app/approvals.py), or None: status, label, note, who and whether this
    user is held back from sending it."""
    from . import approvals
    s = approvals.state(project.id)
    if not s:
        if not approvals.unsent(project):
            return None
        s = {'status': 'unsent', 'user_id': project.created_by}
    who = db.session.get(User, s.get('user_id') or 0)
    by = db.session.get(User, s.get('by') or 0) if s.get('by') else None
    return {'status': s['status'], 'label': approvals.LABELS.get(s['status'], s['status']),
            'badge': approvals.BADGES.get(s['status'], 'bg-secondary'), 'note': s.get('note', ''),
            'who': (who.full_name or who.username) if who else '', 'by': (by.full_name or by.username) if by else '',
            'held': approvals.blocks(project)}


def _approval_changed(project):
    """An employee saved it: it needs approval (again) before it's downloaded or shared (app/approvals.py)."""
    from . import approvals
    approvals.changed(project, current_user)
    db.session.commit()


def _send_for_approval(project):
    """The employee taps Send for approval: it waits for the admin (app/approvals.py, with approvals on)."""
    from . import approvals
    if approvals.submit(project, current_user):
        db.session.commit()
        flash('Sent to your admin for approval. You can download it and share it with the customer once they approve.', 'info')


def _send_quote_pdf(project, buf, filename):
    """The quotation's PDF: inline to look at (?download=1 to save). Before the admin approves an employee's quotation
    (app/approvals.py) it opens marked "Draft – not approved" on every page, and can't be downloaded."""
    from . import approvals
    if approvals.blocks(project):
        return send_file(approvals.mark_draft(buf), as_attachment=False, mimetype='application/pdf',
                         download_name='DRAFT_' + filename)
    return send_file(buf, as_attachment=request.args.get('download') == '1', download_name=filename,
                     mimetype='application/pdf')


def approval_gate(project):
    """A redirect back to the quotation while it waits for the admin (for sharing it with the customer), else None."""
    from . import approvals
    if not approvals.blocks(project):
        return None
    s = approvals.state(project.id) or {}
    flash({'changes': 'Your admin asked for changes. Make them, then tap Send for approval again.',
           'rejected': 'Your admin rejected this quotation. Change it, then tap Send for approval again.',
           'pending': 'Waiting for your admin\'s approval. You can download it and share it with the customer once they approve.'}
          .get(s.get('status'), 'Tap Send for approval first: you can download it and share it with the customer once '
                                'your admin approves.'),
          'warning')
    return redirect(url_for('projects.view_project', project_id=project.id))


@projects_bp.route('/projects/<int:project_id>/approval/submit', methods=['POST'])
@login_required
def submit_for_approval(project_id):
    """Send for approval (when it's ready, or again after changes were asked or it was rejected)."""
    project = Project.query.get_or_404(project_id)
    if not current_user.is_admin and not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
        abort(403)
    _send_for_approval(project)
    return redirect(url_for('projects.view_project', project_id=project.id))


@projects_bp.route('/projects/<int:project_id>/ask-rates', methods=['POST'])
@login_required
def ask_rates(project_id):
    """An employee who can't see rates asks the admin for this quotation's (app/rate_access.py): an email from
    QuoteRoom and a notification with Approve / Decline on it (also on the Users page)."""
    from . import rate_access, mailer
    project = Project.query.get_or_404(project_id)
    if not current_user.is_admin and not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
        abort(403)
    if rate_access.can_see(current_user, project.id):
        return redirect(url_for('projects.view_project', project_id=project.id))
    already = rate_access.pending_for(project.id, current_user.id)
    rate_access.ask(project, current_user)
    if not already:
        who = current_user.full_name or current_user.username
        req = rate_access.pending_for(project.id, current_user.id)
        n = Notification(title=f'{who} asks to see rates – {project.customer_name}',
                         message=f'{who} asked to see the rates and line amounts on {project.customer_name}\'s '
                                 f'quotation (#{project.id}). Approve or decline it here.',
                         project_id=project.id)
        db.session.add(n)
        db.session.flush()
        from . import approvals
        approvals.tag(n.id, f'rates:{req["id"]}')
        db.session.commit()
        to = rate_access.admin_email()
        link = url_for('admin.notifications', _external=True)
        mailer.send(to, f'{who} asks to see the rates on {project.customer_name}\'s quotation',
                    f'Hello,\n\n{who} asked to see the rates and line amounts on {project.customer_name}\'s quotation '
                    f'(#{project.id}) in {get_brand()["name"]}.\n\nApprove or decline it here (sign in as admin):\n{link}\n\n'
                    f'Approving shows {who} the rates on this one quotation only.\n\nQuoteRoom')
    db.session.commit()
    flash('Asked your admin. You\'ll see the rates on this quotation once they approve.', 'success')
    return redirect(url_for('projects.view_project', project_id=project.id))


@projects_bp.route('/projects/<int:project_id>')
@login_required
def view_project(project_id):
    from . import plywood as _ply
    project = _ply.load_project(project_id)
    if not current_user.is_admin:
        if not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
            abort(403)
    # Drafts have no content to view — send to edit form to complete them
    if project.status == 'draft':
        flash('This quotation is still in progress. Complete and save it.', 'warning')
        return redirect(url_for('projects.edit_project', project_id=project.id))
    item_rates_flat = _get_item_rates()
    rooms = project.rooms_with_items()
    item_totals = project.get_item_totals(rooms)  # { 'wood|work': area } — measured items only
    fixed_total = project.fixed_items_total(rooms)
    from . import materials as M
    from . import plywood
    project_ply = plywood.project_plywood(project)
    item_summary = []
    for key in M.ordered_keys(item_totals):
        area = item_totals.get(key, 0.0)
        if area > 0:
            rate = item_rates_flat.get(key, 0.0)
            wood, work, _ply = plywood.split_key(key)
            item_summary.append({
                'label': plywood.label(key, project),
                'wood_type': wood, 'work_type': work,
                'area': area, 'rate': rate, 'subtotal': round(area * rate, 2)
            })
    edit_logs = (ProjectEditLog.query
                 .filter_by(project_id=project.id)
                 .order_by(ProjectEditLog.edited_at.desc())
                 .all())
    payments = (Payment.query
                .filter_by(project_id=project.id)
                .order_by(Payment.recorded_at.desc())
                .all())
    total_paid = sum(p.amount for p in payments)
    all_invoices = billing.invoices(project)
    invoice    = next((i for i in all_invoices if i.status == 'issued'), None)
    amount_due = billing.amount_due_total(project, invoice) if invoice else project.total_payable
    balance    = max(amount_due - total_paid, 0)
    settings   = AppSetting.get_many(['upi_id', 'bank_name', 'account_name',
                                      'account_number', 'ifsc_code', 'razorpay_key_id', 'smtp_host', 'smtp_user',
                                      'smtp_pass'] + list(billing.INVOICE_KEYS))
    from .share import share_status
    history = billing.revision_history(project)
    q2c = {
        'ready': billing.ready(),
        'invoice': invoice,
        'invoices': all_invoices,
        'invoice_settings': billing.invoice_settings(settings),
        'business_state': billing.business_state_code(),
        'states': billing.STATES,
        'gst_rates': billing.GST_RATES,
        'history': history,
        'share': share_status(project, history[0][0].number if history else None),
        'last_reminder': billing.last_reminder(project) if balance > 0 else None,
        'profit': billing.profit(project, rooms, invoice=invoice, settings=billing.invoice_settings(settings))
                  if current_user.is_admin or _staff_sees_costs() else None,
        'wa_number': billing.whatsapp_number(project.mobile),
        'alt_mobile': __import__('app.alt_mobile', fromlist=['get']).get(project.id),
        'email_ready': billing.email_ready(settings),
    }
    from . import expenses as _exp
    exp = None
    if current_user.is_admin and _exp.ready():                 # money spent on the job: admins only
        rows = _exp.for_project(project.id)
        selling = billing.revenue_before_gst(project, invoice, billing.invoice_settings(settings))[0]
        exp = {'rows': rows, 'categories': _exp.CATEGORIES, 'modes': _exp.MODES, 'today': _exp.today_ist(),
               **_exp.summary(rows, total_paid, selling)}
    from .share import invoice_url
    invoice_links = {i.id: invoice_url(i) for i in all_invoices if i.status == 'issued'}
    latest_rev = q2c['history'][0][0] if q2c['history'] else None
    q2c['changed_after_invoice'] = bool(invoice and latest_rev and latest_rev.created_at > invoice.created_at)
    from . import layout as _layout
    from . import rate_access as _ra
    from . import quote_numbers as _qn
    quote_no = _qn.label(_qn.assign().get(project.id), q2c['history'][0][0].number if q2c['history'] else None)
    return render_template('projects/view.html', quote_no=quote_no, approval=_approval_info(project),
                           rates_asked=bool(not current_user.is_admin and _ra.pending_for(project.id, current_user.id)),
                           project=project, single_pdf=_layout.single_pdf(),
                           rooms=rooms,
                           item_summary=item_summary,
                           item_rates=item_rates_flat,
                           project_ply=project_ply,
                           ply_materials=plywood.context()['materials'],
                           plywood_enabled=plywood.enabled(),
                           edit_logs=edit_logs,
                           payments=payments,
                           total_paid=total_paid,
                           balance=balance,
                           amount_due=amount_due,
                           q2c=q2c, exp=exp,
                           invoice_links=invoice_links,
                           settings=settings,
                           stage_history=project.stage_changes.all(),
                           fixed_total=fixed_total,
                           boq_total=project.boq_items_total(rooms),
                           quote_gst_rate=__import__('app.quote_gst', fromlist=['rate']).rate(),
                           can_change_stage=_can_change_stage(project),
                           can_edit=__import__('app.access', fromlist=['can_edit']).can_edit(project, current_user),
                           material_list_on=__import__('app.material_list', fromlist=['available']).available(),
                           cost_sheet_on=__import__('app.cost_sheet', fromlist=['enabled']).enabled(),
                           cut_list_on=__import__('app.workshop', fromlist=['available']).available(),
                           ai_check_on=__import__('app.ai_tools', fromlist=['available']).available('check'),
                           company=_company_picker(project), pdf_pick=_pdf_pick(project),
                           pages=__import__('app.photo_pages', fromlist=['for_project']).for_project(project.id)
                           if __import__('app.photo_pages', fromlist=['enabled']).enabled() else None,
                           cover=_cover_info(project),
                           title=f'Quotation – {project.customer_name}')


def _company_picker(project):
    """{'choices', 'current', 'locked'} when the business has other companies (or this quotation is from one), else None."""
    from . import profiles
    current = profiles.for_project(project.id)
    if not (current or (profiles.enabled() and profiles.all_profiles())):
        return None
    return {'choices': profiles.choices(), 'current': current['id'] if current else 0,
            'locked': bool(billing.active_invoice(project))}


def _staff_sees_costs():
    """Staff the admin allowed to type costs on lines see the quotation's profit too (item_costs)."""
    from . import item_costs
    return item_costs.enabled() and item_costs.can_edit()


def _can_change_stage(project):
    """Admins, and employees who can see the quotation, may move it through the workflow."""
    if project.status == 'draft':
        return False
    if current_user.is_admin:
        return True
    return ProjectAccess.query.filter_by(project_id=project.id, user_id=current_user.id).first() is not None


def _safe_next(default):
    """Only allow redirects back to a path on this site."""
    nxt = request.form.get('next', '')
    return nxt if nxt.startswith('/') and not nxt.startswith('//') else default


@projects_bp.route('/projects/<int:project_id>/company', methods=['POST'])
@login_required
def set_company(project_id):
    """Which company the quotation is from (Admin → Other companies): its PDF, link, WhatsApp and email use it."""
    from . import access, profiles
    project = Project.query.get_or_404(project_id)
    if not access.can_edit(project, current_user):
        abort(403)
    if billing.active_invoice(project):
        flash('This quotation has an invoice, so the company it is from can\'t be changed. Cancel the invoice first.', 'warning')
        return redirect(url_for('projects.view_project', project_id=project.id))
    try:
        profiles.set_for_project(project.id, request.form.get('profile', type=int) or None)
    except profiles.ProfileError as exc:
        flash(str(exc), 'danger')
    else:
        db.session.commit()
        chosen = profiles.for_project(project.id)
        flash(f'This quotation is now from {chosen["name"] if chosen else get_brand_main()}.', 'success')
    return redirect(url_for('projects.view_project', project_id=project.id))


def get_brand_main():
    from flask import g
    return (g.get('app_brand') or get_brand())['name']


@projects_bp.route('/projects/<int:project_id>/stage', methods=['POST'])
@login_required
def update_stage(project_id):
    project = Project.query.get_or_404(project_id)
    if not _can_change_stage(project):
        abort(403)
    new_stage = request.form.get('stage', '')
    if new_stage not in STAGES:
        flash('Unknown stage.', 'danger')
    elif project.set_stage(new_stage, current_user, request.form.get('note')):
        db.session.commit()
        flash(f'Quotation #{project.id} moved to "{STAGES[new_stage][0]}".', 'success')
    return redirect(_safe_next(url_for('projects.view_project', project_id=project.id)))


@projects_bp.route('/projects/<int:project_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_project(project_id):
    from . import plywood as _ply
    project = _ply.load_project(project_id)
    from . import access
    if not access.can_edit(project, current_user):     # admin, its creator, or staff given "Can edit"
        abort(403)

    rooms = project.rooms_with_items()           # once, for the form's materials and (on GET) the rooms themselves
    form_cat = _form_catalog(project, rooms)

    if request.method == 'POST':
        master_rooms = __import__('app.business', fromlist=['room_names']).room_names()
        master_items = __import__('app.business', fromlist=['item_names']).item_names()
        item_rates = _get_item_rates()
        customer_name  = request.form.get('customer_name', '').strip()
        mobile         = request.form.get('mobile', '').strip()
        email          = request.form.get('email', '').strip()
        address        = request.form.get('address', '').strip()
        discount_type  = request.form.get('discount_type', 'none').strip()
        try:
            discount_value = float(request.form.get('discount_value', 0) or 0)
        except ValueError:
            discount_value = 0.0
        rooms_json        = request.form.get('rooms_data', '[]')
        plywood_thickness = ','.join(request.form.getlist('plywood_thickness'))

        errors = []
        if not customer_name:
            errors.append('Customer name is required.')
        if not mobile:
            errors.append('Mobile number is required.')

        try:
            rooms_data = json.loads(rooms_json)
        except (json.JSONDecodeError, ValueError):
            rooms_data = []
            errors.append('Form data is invalid.')

        valid_rooms = [
            r for r in rooms_data
            if r.get('name', '').strip() and
            any(i.get('name', '').strip() for i in r.get('items', []))
        ]
        if not valid_rooms:
            errors.append('At least one room with one item is required.')

        if errors:
            for err in errors:
                flash(err, 'danger')
            # Build existing rooms JSON for re-render
            existing_json = _build_rooms_json(project)
            return render_template('projects/form.html',
                                   title='Edit Quotation',
                                   master_rooms=master_rooms,
                                   master_items=master_items,
                                   **form_cat,
                                   item_rates=item_rates,
                                   price_list=_get_price_list(),
                                   form_data={'customer_name': customer_name,
                                              'mobile': mobile, 'email': email,
                                              'alt_mobile': request.form.get('alt_mobile', ''),
                                              'plywood_thickness': plywood_thickness},
                                   rooms_json=rooms_json,
                                   project=project)

        was_draft = project.status == 'draft'
        billing.ensure_first_revision(project, current_user)   # older quotations: keep how it was as R1
        project.customer_name     = customer_name
        project.mobile            = mobile
        project.email             = email or None
        project.address           = address or None
        project.discount_type     = discount_type if discount_type in ('percentage', 'fixed') else 'none'
        project.discount_value    = discount_value
        project.plywood_thickness = plywood_thickness
        _set_project_plywood(project, request.form)
        grand_total = _save_project_data(project, rooms_data)
        project.grand_total = grand_total
        project.status = 'complete'
        if 'extra_charges' in request.form:                  # Delivery charges…: the whole quotation, never discounted
            __import__('app.extra_charges', fromlist=['save']).save(project.id, request.form.get('extra_charges'))
        if 'alt_mobile' in request.form:                     # optional, on the quotation beside the mobile
            __import__('app.alt_mobile', fromlist=['save']).save(project.id, request.form.get('alt_mobile'))
        if not was_draft:
            db.session.add(ProjectEditLog(project_id=project.id, edited_by=current_user.id))
        # Ensure the creator (if employee) has a ProjectAccess entry
        _ensure_creator_access(project, current_user)
        db.session.commit()
        rev = billing.record_revision(project, current_user)
        db.session.commit()
        if rev and rev.number > 1 and not was_draft:
            flash(f'Saved as revision {rev.number - 1}.', 'info')
        _approval_changed(project)

        flash('Quotation saved successfully!' if was_draft else 'Quotation updated successfully!', 'success')
        return redirect(url_for('projects.view_project', project_id=project.id))

    return render_edit_form(project, rooms, form_cat)


def render_edit_form(project, rooms=None, form_cat=None, changed=None):
    """A saved quotation's edit form. changed: the assistant's changes, not saved yet (app/assistant_make.py):
    {'rooms', 'said', 'discount', 'customer'}."""
    from . import business, item_costs
    rooms = project.rooms_with_items() if rooms is None else rooms
    form_data = {'customer_name': project.customer_name, 'mobile': project.mobile,
                 'alt_mobile': __import__('app.alt_mobile', fromlist=['get']).get(project.id),
                 'email': project.email or '', 'address': project.address or '',
                 'plywood_thickness': project.plywood_thickness or ''}
    return render_template('projects/form.html', title='Edit Quotation', master_rooms=business.room_names(),
                           master_items=business.item_names(), **(form_cat or _form_catalog(project, rooms)),
                           item_rates=_get_item_rates(), price_list=_get_price_list(),
                           form_data={**form_data, **(changed['customer'] if changed else {})},
                           rooms_json=json.dumps(changed['rooms']) if changed else
                           _build_rooms_json(project, rooms, costs=item_costs.can_edit()),
                           changed=changed, project=project)


def _build_rooms_json(project, rooms=None, costs=False):
    """costs: include your cost on each line (only for someone allowed to see them: item_costs.can_edit())."""
    from . import boq, cutlist, plywood, item_images, units, workshop
    from . import layout
    boq_ready = boq.ready()
    img_ready = item_images.ready()
    ws_ready = workshop.ready()

    def design(item):
        d = cutlist.design_of(item) if ws_ready else None
        return {'design': d} if d else {}

    def cost(item):
        c = item.own_cost
        if not costs or c is None:
            return {}
        return {'cost': round(c if item.is_fixed else units.rate_value(c), 2)}
    rooms_data = []
    for room in (rooms if rooms is not None else project.rooms_with_items()):
        room_dict = {
            'name': room.name,
            'items': [
                {
                    'name': item.name,
                    'type': item.item_type,
                    'length': item.length,
                    'width': item.width,
                    'wood_type': item.wood_type,
                    'work_type': item.work_type,
                    'area': item.area,
                    'quantity': item.quantity,
                    'unit_price': item.unit_price,
                    **({'tbc': True} if item.price_to_follow else {}),
                    **({'finish': item.finish} if item.finish else {}),
                    **({'image_id': item.image_id} if img_ready and item.image_id else {}),
                    **design(item),
                    **({'depth': item.depth_ft} if item.depth_ft else {}),
                    **cost(item),
                    'plywood': plywood.item_plywood(item),
                    'count': (item.rate_factor if item.rate_factor != 1 else item.boq_count) if item.is_boq else item.count,
                    **({'description': item.description or '', 'unit': item.unit or ''} if boq_ready else {}),
                }
                for item in room.item_list
            ],
            'description': layout.room_description(room),
        }
        rooms_data.append(room_dict)
    return json.dumps(rooms_data)


@projects_bp.route('/projects/<int:project_id>/access', methods=['POST'])
@login_required
@admin_required
def set_project_access(project_id):
    project = Project.query.get_or_404(project_id)
    from . import access
    # access_<user id> = '' (no access) | 'view' | 'edit'. Older pop-ups send user_ids (view).
    levels = {}
    for key, value in request.form.items():
        if key.startswith('access_') and key[7:].isdigit() and value in ('view', 'edit'):
            levels[int(key[7:])] = value
    for uid in request.form.getlist('user_ids'):
        if uid.isdigit():
            levels.setdefault(int(uid), 'view')
    if not access.edit_ready():
        levels = {u: 'view' for u in levels}           # edit access arrives with the database update

    # Replace all existing access entries for this project
    ProjectAccess.query.filter_by(project_id=project_id).delete()
    viewers = editors = 0
    for uid, level in levels.items():
        user = db.session.get(User, uid)
        if user and user.role == 'employee':
            grant = ProjectAccess(project_id=project_id, user_id=uid, granted_by=current_user.id)
            if access.edit_ready():
                grant.can_edit = level == 'edit'
            db.session.add(grant)
            editors += level == 'edit'
            viewers += level == 'view'
    db.session.commit()
    parts = [f'{n} can {what}' for n, what in ((editors, 'edit'), (viewers, 'view')) if n]
    flash('Access updated: ' + (', '.join(parts) if parts else 'only admins') + '. Deleting stays admin-only.', 'success')
    return redirect(url_for('projects.list_projects'))


@projects_bp.route('/projects/<int:project_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_project(project_id):
    project = Project.query.get_or_404(project_id)
    if billing.invoices(project):
        flash('This quotation has invoices, so it can\'t be deleted (invoices must be kept for your records).', 'danger')
        return redirect(url_for('projects.view_project', project_id=project.id))
    from . import material_list
    material_list.delete_for(project)
    from . import profiles
    profiles.forget_project(project.id)
    __import__('app.pdf_choices', fromlist=['forget']).forget(project_id)
    __import__('app.photo_pages', fromlist=['forget']).forget(project_id)
    __import__('app.extra_charges', fromlist=['forget']).forget(project_id)
    __import__('app.alt_mobile', fromlist=['forget']).forget(project_id)
    __import__('app.cost_sheet', fromlist=['forget']).forget(project_id)
    __import__('app.boms', fromlist=['forget_project']).forget_project(project_id)
    __import__('app.expenses', fromlist=['delete_for']).delete_for(project_id)
    db.session.delete(project)
    db.session.commit()
    flash(f'Quotation for {project.customer_name} deleted.', 'success')
    return redirect(url_for('projects.list_projects'))


@projects_bp.route('/projects/<int:project_id>/payments/add', methods=['POST'])
@login_required
@admin_required
def add_payment(project_id):
    project = Project.query.get_or_404(project_id)
    try:
        amount = float(request.form.get('amount', 0))
    except ValueError:
        amount = 0
    if amount <= 0:
        flash('Please enter a valid payment amount.', 'danger')
        return redirect(url_for('projects.view_project', project_id=project_id))
    note = request.form.get('note', '').strip()
    db.session.add(Payment(
        project_id=project_id,
        amount=amount,
        note=note or None,
        recorded_by=current_user.id
    ))
    db.session.commit()
    flash(f'Payment of ₹{inr(amount)} recorded successfully.', 'success')
    return redirect(url_for('projects.view_project', project_id=project_id))


@projects_bp.route('/projects/<int:project_id>/payments/<int:payment_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_payment(project_id, payment_id):
    payment = Payment.query.get_or_404(payment_id)
    if payment.project_id != project_id:
        abort(404)
    db.session.delete(payment)
    db.session.commit()
    flash('Payment record removed.', 'success')
    return redirect(url_for('projects.view_project', project_id=project_id))


@projects_bp.route('/projects/<int:project_id>/expenses/add', methods=['POST'])
@login_required
@admin_required
def add_expense(project_id):
    Project.query.get_or_404(project_id)
    from . import expenses as _exp
    from .models import Expense
    back = url_for('projects.view_project', project_id=project_id) + '#expenses'
    if not _exp.ready():
        flash('Expenses arrive with a database update. Please try again later.', 'warning')
        return redirect(back)
    fields, error = _exp.parse(request.form)
    if error:
        flash(error, 'danger')
        return redirect(back)
    db.session.add(Expense(project_id=project_id, recorded_by=current_user.id, **fields))
    db.session.commit()
    flash(f'Expense of ₹{inr(fields["amount"])} added.', 'success')
    return redirect(back)


@projects_bp.route('/projects/<int:project_id>/expenses/<int:expense_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_expense(project_id, expense_id):
    from . import expenses as _exp
    from .models import Expense
    if not _exp.ready():
        abort(404)
    expense = Expense.query.get_or_404(expense_id)
    if expense.project_id != project_id:
        abort(404)
    db.session.delete(expense)
    db.session.commit()
    flash('Expense removed.', 'success')
    return redirect(url_for('projects.view_project', project_id=project_id) + '#expenses')


@projects_bp.route('/projects/<int:project_id>/payment-link', methods=['POST'])
@login_required
def generate_payment_link(project_id):
    from flask import jsonify

    project = Project.query.get_or_404(project_id)
    if not current_user.is_admin and project.created_by != current_user.id:
        if not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
            return jsonify({'error': 'Access denied.'}), 403

    api_key    = AppSetting.get('razorpay_key_id', '')
    api_secret = AppSetting.get('razorpay_key_secret', '')
    if not api_key or not api_secret:
        return jsonify({'error': 'Razorpay is not configured. Ask admin to add API keys in Payment Settings.'}), 400

    remaining  = billing.balance(project)
    if remaining <= 0:
        return jsonify({'error': 'This quotation is fully paid — no outstanding balance.'}), 400
    # Amount to collect: the whole balance by default, or a part (advance, stage payment)
    requested = (request.get_json(silent=True) or {}).get('amount')
    if requested in (None, ''):
        amount = remaining
    else:
        try:
            amount = round(float(requested), 2)
        except (TypeError, ValueError):
            return jsonify({'error': 'Enter the amount to collect, e.g. 50000.'}), 400
        if amount < 1:
            return jsonify({'error': 'The amount must be at least ₹1.'}), 400
        if amount > remaining:
            return jsonify({'error': f'That is more than the balance due (₹{inr(remaining)}).'}), 400

    try:
        short_url = create_razorpay_link(project, amount, remaining)
    except RazorpayLinkError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({'payment_link': short_url, 'amount': amount})


class RazorpayLinkError(Exception):
    pass


def create_razorpay_link(project, amount, remaining):
    """Create a Razorpay payment link for `amount` and remember it for the webhook. Returns the short URL."""
    import urllib.request, urllib.error
    import json as _json, base64
    api_key    = AppSetting.get('razorpay_key_id', '')
    api_secret = AppSetting.get('razorpay_key_secret', '')
    if not api_key or not api_secret:
        raise RazorpayLinkError('Razorpay is not configured. Ask admin to add API keys in Payment Settings.')
    inv = billing.active_invoice(project)
    mobile_clean = project.mobile.lstrip('+').replace(' ', '').replace('-', '')
    if not mobile_clean.startswith('91') and len(mobile_clean) == 10:
        mobile_clean = '91' + mobile_clean

    payload = _json.dumps({
        'amount': int(round(amount * 100)),
        'currency': 'INR',
        'accept_partial': True,
        'description': f"{get_brand()['name']} – " + (f'Invoice {inv.number}' if inv else 'Quotation')
                       + f" for {project.customer_name}" + ('' if amount == remaining else ' (part payment)'),
        'customer': {'name': project.customer_name, 'contact': '+' + mobile_clean,
                     'email': project.email or ''},
        'notify': {'sms': True, 'email': bool(project.email)},
        'reminder_enable': True,
        'notes': {'project_id': str(project.id)}
    }).encode()

    credentials = base64.b64encode(f'{api_key}:{api_secret}'.encode()).decode()
    req = urllib.request.Request(
        'https://api.razorpay.com/v1/payment_links',
        data=payload,
        headers={'Content-Type': 'application/json', 'Authorization': f'Basic {credentials}'},
        method='POST'
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            message = _json.loads(e.read()).get('error', {}).get('description') or 'Razorpay error.'
        except ValueError:
            message = f'Razorpay error (HTTP {e.code}).'
        if 'maximum amount' in message.lower():
            message = (f'Razorpay won\'t accept ₹{inr(amount, 0)} in one payment: it is above your Razorpay account\'s '
                       'per-payment limit. Request a smaller amount (e.g. the advance), or ask Razorpay support '
                       'to raise your maximum transaction amount.')
        raise RazorpayLinkError(message)
    link_id = data.get('id')
    # Store link so webhook can resolve the project
    if link_id and not PaymentLink.query.filter_by(razorpay_link_id=link_id).first():
        db.session.add(PaymentLink(project_id=project.id, razorpay_link_id=link_id, amount=amount))
        db.session.commit()
    return data.get('short_url')


@projects_bp.route('/item-images', methods=['POST'])
@login_required
def upload_item_image():
    """A photo for a quotation line (the form uploads it on choosing; the line keeps the returned id)."""
    from flask import jsonify
    from . import item_images
    if not item_images.enabled():
        return jsonify({'error': 'Photos on items are not turned on.'}), 403
    f = request.files.get('photo')
    try:
        row = item_images.save_upload(f.read() if f else b'')
    except item_images.ImageError as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400
    db.session.commit()
    return jsonify({'id': row.id, 'url': url_for('projects.item_image', image_id=row.id)})


@projects_bp.route('/item-images/library')
@login_required
def item_image_library():
    """The business's photos to pick from (newest first), each with the item names it's been used on."""
    from flask import jsonify
    from . import item_images
    if not item_images.ready():
        return jsonify({'photos': []})
    return jsonify({'photos': [dict(p, url=url_for('projects.item_image', image_id=p['id']))
                               for p in item_images.library()]})


@projects_bp.route('/item-images/<int:image_id>')
@login_required
def item_image(image_id):
    """A line's photo (never changes: cached for a year)."""
    from . import item_images
    from .models import ItemImage
    from sqlalchemy.orm import undefer
    if not item_images.ready():
        abort(404)
    row = ItemImage.query.options(undefer(ItemImage.data)).filter_by(id=image_id).first_or_404()
    resp = make_response(row.data)
    resp.headers['Content-Type'] = row.mime or 'image/jpeg'
    resp.headers['Cache-Control'] = 'private, max-age=31536000, immutable'
    return resp


@projects_bp.route('/projects/<int:project_id>/pdf')
@login_required
def download_pdf(project_id):
    project = Project.query.get_or_404(project_id)
    if not current_user.is_admin and project.created_by != current_user.id:
        if not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
            abort(403)
    from .pdf_utils import generate_customer_pdf, generate_pdf
    from . import layout
    pay_settings = AppSetting.get_many(['upi_id', 'bank_name', 'account_name', 'account_number', 'ifsc_code'])
    payments_list = Payment.query.filter_by(project_id=project_id).all()
    total_paid = sum(p.amount for p in payments_list)
    make = generate_customer_pdf if layout.single_pdf() else generate_pdf      # priced by item: one quotation PDF
    from . import rate_access
    if not rate_access.can_see(current_user, project.id):
        make = generate_customer_pdf                       # (the full one has every rate)
    pdf_buffer = make(project, payment_settings=pay_settings, total_paid=total_paid)
    from .pdf_utils import pdf_filename
    filename = pdf_filename(project)
    # ?download=1  → Content-Disposition: attachment  (force save to device)
    # default      → Content-Disposition: inline      (open in viewer / share sheet)
    return _send_quote_pdf(project, pdf_buffer, filename)


@projects_bp.route('/projects/<int:project_id>/pages', methods=['POST'])
@login_required
def add_photo_pages(project_id):
    """Upload full-page pictures for the front of this quotation's PDF (app/photo_pages.py)."""
    from . import access, item_images, photo_pages
    project = Project.query.get_or_404(project_id)
    if not photo_pages.enabled():
        abort(404)
    if not access.can_edit(project, current_user):
        abort(403)
    raws = [f.read() for f in request.files.getlist('pages') if f and f.filename]
    try:
        ids = photo_pages.add(project.id, raws)
    except item_images.ImageError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    else:
        db.session.commit()
        flash(f'Added {len(raws)} photo page{"s" if len(raws) != 1 else ""} ({len(ids)} in all).', 'success')
    return redirect(url_for('projects.view_project', project_id=project.id) + '#photoPages')


@projects_bp.route('/projects/<int:project_id>/cover', methods=['POST'])
@login_required
def quote_cover(project_id):
    """The designed cover page: its photo (upload / remove) and the package name."""
    from . import access, item_images, photo_pages
    project = Project.query.get_or_404(project_id)
    if not photo_pages.enabled():
        abort(404)
    if not access.can_edit(project, current_user):
        abort(403)
    try:
        f = request.files.get('photo')
        if f and f.filename:
            photo_pages.set_cover_photo(project.id, item_images.save_upload(f.read(), max_side=photo_pages.PAGE_SIDE).id)
        if request.form.get('remove'):
            photo_pages.set_cover_photo(project.id, None)
        if 'package' in request.form:
            photo_pages.set_package(project.id, request.form.get('package'))
        if 'print_seen' in request.form:              # "Print the cover" / "Print the gallery"
            photo_pages.set_printing(project.id, request.form.get('print_cover') == '1',
                                     request.form.get('print_gallery') == '1')
    except item_images.ImageError as exc:
        db.session.rollback()
        flash(str(exc), 'danger')
    else:
        db.session.commit()
        flash('Cover page saved.', 'success')
    return redirect(url_for('projects.view_project', project_id=project.id) + '#photoPages')


@projects_bp.route('/projects/<int:project_id>/pages/<int:image_id>', methods=['POST'])
@login_required
def photo_page(project_id, image_id):
    """Move a photo page earlier / later, or remove it from the quotation."""
    from . import access, photo_pages
    project = Project.query.get_or_404(project_id)
    if not photo_pages.enabled():
        abort(404)
    if not access.can_edit(project, current_user):
        abort(403)
    do = request.form.get('do')
    if do == 'remove':
        photo_pages.remove(project.id, image_id)
    elif do in ('up', 'down'):
        photo_pages.move(project.id, image_id, -1 if do == 'up' else 1)
    db.session.commit()
    return redirect(url_for('projects.view_project', project_id=project.id) + '#photoPages')


@projects_bp.route('/projects/<int:project_id>/pdf/choose', methods=['POST'])
@login_required
def choose_pdf(project_id):
    """The tick-boxes before the Quotation PDF (app/pdf_choices.py): kept for this quotation, then its PDF."""
    from . import pdf_choices
    project = Project.query.get_or_404(project_id)
    if not current_user.is_admin and project.created_by != current_user.id:
        if not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
            abort(403)
    if pdf_choices.enabled():
        pdf_choices.save(project.id, request.form)
        db.session.commit()
    if request.form.get('then') == 'link':                # changed for the customer's link: back to it
        flash('Saved. Your customer\'s link (and PDF) show these now.', 'success')
        return redirect(url_for('projects.view_project', project_id=project.id) + '#approval')
    return redirect(url_for('projects.download_customer_pdf', project_id=project.id))


def _cover_info(project):
    """{'photo', 'package', 'slogan', 'tagline'} for the cover controls (with photo pages on), else None."""
    from . import photo_pages
    if not photo_pages.enabled():
        return None
    return {'photo': photo_pages.cover_photo(project.id), 'package': photo_pages.package(project.id),
            'printing': photo_pages.printing(project.id), **photo_pages.texts()}


def _pdf_pick(project):
    """The tick-boxes for the Quotation PDF button (the BOQ table, with the feature on), else None."""
    from . import layout, pdf_choices
    if not pdf_choices.enabled() or layout.initial_layout() != layout.LAYOUT_BOQ:
        return None
    from . import item_images
    skip = set() if item_images.enabled() else {'photos'}
    return {'fields': [f for f in pdf_choices.FIELDS if f[0] not in skip], 'chosen': pdf_choices.for_project(project.id)}


@projects_bp.route('/projects/<int:project_id>/pdf/customer')
@login_required
def download_customer_pdf(project_id):
    project = Project.query.get_or_404(project_id)
    if not current_user.is_admin and project.created_by != current_user.id:
        if not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
            abort(403)
    from .pdf_utils import generate_customer_pdf
    pay_settings = AppSetting.get_many(['upi_id', 'bank_name', 'account_name', 'account_number', 'ifsc_code'])
    payments_list = Payment.query.filter_by(project_id=project_id).all()
    total_paid = sum(p.amount for p in payments_list)
    pdf_buffer = generate_customer_pdf(project, payment_settings=pay_settings, total_paid=total_paid)
    from .pdf_utils import pdf_filename
    filename = pdf_filename(project)
    return _send_quote_pdf(project, pdf_buffer, filename)


@projects_bp.route('/projects/<int:project_id>/whatsapp')
@login_required
def whatsapp_share(project_id):
    from flask import redirect as flask_redirect
    from . import plywood as _ply
    project = _ply.load_project(project_id)
    if not current_user.is_admin and project.created_by != current_user.id:
        if not ProjectAccess.query.filter_by(project_id=project_id, user_id=current_user.id).first():
            abort(403)
    held = approval_gate(project)
    if held:
        return held

    from . import plywood
    item_rates = _get_item_rates()
    rooms = project.rooms_with_items()
    combo_totals = project.get_item_totals(rooms)    # measured items, by material & work (& plywood)
    project_ply = plywood.project_plywood(project)
    fixed_total = project.fixed_items_total(rooms)

    # Payment info for WhatsApp
    pay_settings = AppSetting.get_many(['upi_id', 'bank_name', 'account_name', 'account_number', 'ifsc_code'])
    payments_list = Payment.query.filter_by(project_id=project_id).all()
    total_paid = sum(p.amount for p in payments_list)
    balance = billing.balance(project)
    from .share import active_share_url
    approval_url = active_share_url(project)

    lines = [
        f"Hello {project.customer_name}! 👋",
        f"",
        f"Thank you for considering *{get_brand()['name']}* for your home.",
        f"Here is your interior design quotation summary:",
        f"",
        f"📋 *Your quotation*",
        f"📅 Date: {(project.created_at + timedelta(hours=5, minutes=30)).strftime('%d %b %Y')}",
    ]
    if project.address:
        lines.append(f"📍 Address: {project.address}")
    if project_ply and plywood.enabled():
        lines.append(f"🪵 Plywood: {project_ply}")
    lines += ["", "*Room-wise Breakdown:*"]
    from . import units
    _ft_in = units.length

    from . import layout as _layout_wa
    _show_rate = _layout_wa.show_rate()        # some firms show quantities and amounts only
    _per_room = _layout_wa.room_totals_only()  # or an amount per room only
    if _layout_wa.choosing():                  # the quotation's own tick-boxes (What should the PDF show?)
        _shown = __import__('app.pdf_choices', fromlist=['for_project']).for_project(project.id)
        _show_rate, _per_room = _shown['rate'], not _shown['amount']
    if not __import__('app.rate_access', fromlist=['can_see']).can_see(current_user, project.id):
        _per_room = True                       # an employee who can't see rates: room totals, no rates or line amounts
    _per_room_secs = _layout_wa.boq_rows(billing.quotation_snapshot(project, rooms)) if _per_room else []
    for _r_i, room in enumerate(rooms):
        lines.append(f"\n🏠 *{room.name}*")
        if _per_room:                          # the same lines as the PDF, without prices; the room's amount
            _sec = _per_room_secs[_r_i] if _r_i < len(_per_room_secs) else {}
            for ln in _sec.get('lines', []):
                _first = (ln['description'] or '').split('\n')[0]
                lines.append(f"  • {ln['title']}" + (f": {_first}" if _first else '')
                             + (': price to follow' if ln.get('tbc') else ''))
            if _sec.get('total'):
                lines.append(f"  *Amount: Rs.{inr(_sec['total'], 0)}*")
            continue
        for item in room.item_list:
            if item.price_to_follow:
                lines.append(f"  • {item.display_name}: price to follow")
            elif item.is_boq:
                _size = (_ft_in(item.length) + (f" × {_ft_in(item.width)}" if item.width else '') + ' = ') if item.length else ''
                lines.append((f"  • {item.display_name}: {_size}{item.shown_quantity:g} {item.unit_text} × Rs.{inr(item.shown_rate, 0)}"
                              if _show_rate else
                              f"  • {item.display_name}: {_size}{item.shown_quantity:g} {item.unit_text} = Rs.{inr(item.quantity * item.unit_price, 0)}")
                             if item.unit_price and item.quantity else
                             f"  • {item.display_name}: rate Rs.{inr(item.unit_price, 0)} per {item.unit_text}" if item.unit_price
                             else f"  • {item.display_name}")
            elif item.is_fixed:
                lines.append(f"  • {item.name}: {item.quantity:g} × Rs.{inr(item.unit_price, 0)}")
            else:
                own_ply = plywood.item_plywood(item)
                ply_note = f", {own_ply}" if own_ply and item.wood_type in plywood.context()['materials'] else ''
                count_note = f" × {item.count}" if item.count > 1 else ''
                _sz = f"{_ft_in(item.length)} × {_ft_in(item.width)}{count_note} = " if item.length else ''
                lines.append(f"  • {item.name}: {_sz}{units.area(item.area)} ({item.wood_type}{ply_note})")

    from . import materials as M
    if not _per_room:
        lines += ["", "*Material Summary:*"]
    for key in (M.ordered_keys(combo_totals) if not _per_room else []):
        area = combo_totals[key]
        if area > 0:
            rate = item_rates.get(key, 0.0)
            lines.append(f"  • {plywood.label(key, project)}: {units.area(area)} × Rs.{inr(units.rate_value(rate), 0)}{units.rate_label()} = Rs.{inr(area * rate, 0)}")
    if fixed_total > 0 and not _per_room:
        lines.append(f"  • {FIXED_ITEMS_LABEL}: Rs.{inr(fixed_total, 0)}")
    boq_total = project.boq_items_total(rooms)
    if boq_total > 0 and not _per_room:
        lines.append(f"  • {BOQ_ITEMS_LABEL}: Rs.{inr(boq_total, 0)}")

    lines.append("")
    if project.discount_amount > 0:
        lines.append(f"Subtotal: Rs.{inr(project.grand_total)}")
        lines.append(f"Discount: - Rs.{inr(project.discount_amount)}")
    for c in project.extra_charges:
        lines.append(f"{c['name']}: Rs.{inr(c['amount'])}")
    if project.gst_amount:
        from . import quote_gst
        lines.append(f"Total: Rs.{inr(project.final_total)}")
        lines.append(f"GST @ {quote_gst.rate():g}%: Rs.{inr(project.gst_amount)}")
        lines.append(f"💰 *Grand Total (incl. GST): Rs.{inr(project.total_payable)}*")
    else:
        lines.append(f"💰 *Grand Total: Rs.{inr(project.final_total)}*")

    if total_paid > 0:
        lines.append(f"✅ Amount Paid: Rs.{inr(total_paid)}")
        lines.append(f"⏳ Balance Due: Rs.{inr(balance)}")

    # Payment instructions
    pay_lines = []
    if pay_settings.get('upi_id'):
        pay_lines.append(f"📱 UPI: *{pay_settings['upi_id']}*")
    if pay_settings.get('account_number'):
        pay_lines.append(
            f"🏦 Bank: {pay_settings.get('bank_name', '')} | "
            f"{pay_settings.get('account_name', '')} | "
            f"A/C: {pay_settings['account_number']} | "
            f"IFSC: {pay_settings.get('ifsc_code', '')}"
        )
    if pay_lines:
        lines += ["", "*Payment Details:*"] + pay_lines

    if approval_url:
        lines += ["", "👉 *View and accept your quotation online:*", approval_url]
    lines += [
        "",
        "_Please find the detailed PDF quotation attached._",
        "",
        f"Thank you for choosing {get_brand()['name']}! 🏡",
        __import__('app.business', fromlist=['profile']).profile()['thank_you'] + '.'
    ]

    from .demo import demo_enabled
    if demo_enabled():
        lines = ['*DEMO — NOT A VALID QUOTATION*', ''] + lines
    message = '\n'.join(lines)
    mobile = project.mobile.lstrip('+').replace(' ', '').replace('-', '')
    if not mobile.startswith('91') and len(mobile) == 10:
        mobile = '91' + mobile
    wa_url = f"https://wa.me/{mobile}?text={quote(message)}"
    return flask_redirect(wa_url)


@projects_bp.route('/webhook/razorpay', methods=['POST'])
def razorpay_webhook():
    """
    Razorpay sends a POST here whenever a payment link is paid.
    We verify the signature, auto-record the payment, create an in-app
    notification, and email both the customer and the admin.
    This endpoint is CSRF-exempt (Razorpay is the caller, not a browser).
    """
    import hmac as _hmac
    import hashlib as _hashlib
    import json as _json
    from flask import jsonify

    # ── 1. Read raw body for signature verification
    raw_body = request.get_data()
    signature = request.headers.get('X-Razorpay-Signature', '')
    webhook_secret = AppSetting.get('webhook_secret', '').strip()

    # Without a secret we can't tell Razorpay from a forger, so refuse rather than record fake payments
    if not webhook_secret:
        current_app.logger.warning('Razorpay webhook rejected: no webhook secret configured in Payment Settings')
        return jsonify({'error': 'Webhook secret not configured'}), 400
    expected = _hmac.new(webhook_secret.encode('utf-8'), raw_body, _hashlib.sha256).hexdigest()
    if not _hmac.compare_digest(expected, signature):
        current_app.logger.warning('Razorpay webhook: invalid signature')
        return jsonify({'error': 'Invalid signature'}), 400

    try:
        payload = _json.loads(raw_body)
    except Exception:
        return jsonify({'error': 'Bad JSON'}), 400

    event = payload.get('event', '')
    if event != 'payment_link.paid':
        # We only care about paid events; acknowledge others silently
        return jsonify({'status': 'ignored'}), 200

    # ── 2. Extract data from webhook payload
    pl_entity  = payload.get('payload', {}).get('payment_link', {}).get('entity', {})
    pay_entity = payload.get('payload', {}).get('payment', {}).get('entity', {})

    link_id        = pl_entity.get('id', '')
    notes          = pl_entity.get('notes') or {}
    razorpay_pay_id = pay_entity.get('id', '')
    amount_paise   = pay_entity.get('amount', 0)
    amount_rupees  = amount_paise / 100.0

    # ── 3. Find project — first via notes, fallback to PaymentLink table
    project = None
    proj_id_str = notes.get('project_id') if isinstance(notes, dict) else None
    if proj_id_str:
        try:
            project = Project.query.get(int(proj_id_str))
        except (ValueError, TypeError):
            pass
    if project is None and link_id:
        pl_record = PaymentLink.query.filter_by(razorpay_link_id=link_id).first()
        if pl_record:
            project = pl_record.project

    if project is None:
        current_app.logger.warning(f'Razorpay webhook: project not found for link {link_id}')
        return jsonify({'error': 'Project not found'}), 404
    __import__('app.profiles', fromlist=['apply']).apply(project.id)   # the receipt names the quotation's company

    # ── 4. Deduplicate — skip if this Razorpay payment ID was already recorded
    if razorpay_pay_id and Payment.query.filter_by(razorpay_payment_id=razorpay_pay_id).first():
        return jsonify({'status': 'duplicate'}), 200

    # ── 5. Auto-record payment (use first admin as recorded_by). Totals are taken before it's added: once added, the
    # query below would already include it (autoflush) and count it twice.
    total_paid = sum(p.amount for p in Payment.query.filter_by(project_id=project.id).all()) + amount_rupees
    balance    = max(billing.amount_due_total(project) - total_paid, 0)
    admin_user = User.query.filter_by(role='admin').order_by(User.id).first()
    payment = Payment(
        project_id=project.id,
        amount=amount_rupees,
        note=f'Auto-recorded via Razorpay (Payment ID: {razorpay_pay_id})',
        recorded_by=admin_user.id if admin_user else None,
        source='razorpay',
        razorpay_payment_id=razorpay_pay_id or None
    )
    db.session.add(payment)

    # ── 6. In-app notification for admin
    notif_msg = (
        f"₹{inr(amount_rupees)} received from {project.customer_name} "
        f"(Quotation #{project.id}) via Razorpay.\n"
        f"Total Paid: ₹{inr(total_paid)}  |  Balance: ₹{inr(balance)}"
    )
    db.session.add(Notification(
        title=f'Payment received – {project.customer_name}',
        message=notif_msg,
        project_id=project.id
    ))
    db.session.commit()

    # ── 7. Email — customer
    if project.email:
        customer_body = (
            f"Dear {project.customer_name},\n\n"
            f"We have received your payment of ₹{inr(amount_rupees)} for "
            f"Quotation #{project.id}.\n\n"
            f"Total Paid : ₹{inr(total_paid)}\n"
            f"Balance Due: ₹{inr(balance)}\n\n"
            f"{'Thank you — your account is fully settled!' if balance == 0 else 'Please clear the remaining balance at your earliest convenience.'}\n\n"
            f"Thank you for choosing {get_brand()['name']}!\n"
            f"{__import__('app.business', fromlist=['profile']).profile()['thank_you']}."
        )
        _send_email(
            project.email,
            f"Payment Received – Quotation #{project.id} | {get_brand()['name']}",
            customer_body
        )

    # ── 8. Email — admin
    admin_email = AppSetting.get('admin_email', '').strip()
    if admin_email:
        admin_body = (
            f"New payment received via Razorpay:\n\n"
            f"Customer   : {project.customer_name}\n"
            f"Mobile     : {project.mobile}\n"
            f"Quotation  : #{project.id}\n"
            f"Amount Paid: ₹{inr(amount_rupees)}\n"
            f"Total Paid : ₹{inr(total_paid)}\n"
            f"Balance Due: ₹{inr(balance)}\n"
            f"Razorpay ID: {razorpay_pay_id}\n\n"
            f"{'✅ Fully Paid' if balance == 0 else '⏳ Partial Payment'}"
        )
        _send_email(
            admin_email,
            f"[{get_brand()['name']}] Payment ₹{inr(amount_rupees)} – {project.customer_name}",
            admin_body
        )

    current_app.logger.info(
        f'Razorpay webhook: recorded ₹{amount_rupees} for project {project.id}'
    )
    return jsonify({'status': 'ok'}), 200
