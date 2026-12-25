"""The assistant's chat (app/assistant.py): the page's script sends each question here."""
from flask import Blueprint, flash, jsonify, redirect, request, url_for
from flask_login import current_user, login_required

from . import ai_tools, assistant

assistant_bp = Blueprint('assistant', __name__)


@assistant_bp.route('/assistant/ask', methods=['POST'])
@login_required
def ask():
    if not assistant.available():
        return jsonify(error='The assistant isn\'t available here.'), 404
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    question = str(data.get('q') or '').strip()[:assistant.QUESTION_MAX]
    if len(question) < 2:
        return jsonify(error='Type your question first.'), 400
    try:
        answer, quotation = assistant.ask(current_user, question, data.get('history'), data.get('path'), data.get('title'))
    except ai_tools.AIProblem as exc:
        left = assistant.pool()['left']
        return jsonify(error=str(exc), left=left, buy=_buy_url() if not left else ''), 429 if not left else 502
    return jsonify(answer=answer, quotation=quotation, left=assistant.pool()['left'])


@assistant_bp.route('/assistant/template', methods=['POST'])
@login_required
def from_template():
    """A template's button in the chat: the new quotation form filled in from it, with the customer they gave (posted,
    so a phone number is never in an address). Nothing is saved."""
    from . import plywood, projects, quote_templates
    from .marketing import normalise_phone
    template = quote_templates.get(request.form.get('template', ''))
    if not assistant.available() or template is None:
        flash('That template isn\'t there any more.', 'warning')
        return redirect(url_for('projects.create_project'))
    form_cat = projects._form_catalog(None)
    if template.get('plywood') and plywood.known(template['plywood']):
        form_cat['plywood_form']['selected'] = template['plywood']
    mobile = normalise_phone(request.form.get('mobile', '')) or ''
    customer = {'customer_name': ' '.join(request.form.get('name', '').split())[:80], 'mobile': mobile[2:]}
    return projects.render_new_form(quote_templates.start_from_template(template), f'the "{template["name"]}" template',
                                    {k: v for k, v in customer.items() if v}, form_cat)


def _buy_url():
    from .ai_tools_bp import _plan_page_on
    return url_for('plan.plan_page') + '#aiUses' if _plan_page_on() and ai_tools.pool()['can_buy'] else ''
