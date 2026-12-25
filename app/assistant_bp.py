"""The assistant's chat (app/assistant.py): the page's script sends each question here."""
from flask import Blueprint, jsonify, request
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
        answer = assistant.ask(current_user, question, data.get('history'), data.get('path'), data.get('title'))
    except ai_tools.AIProblem as exc:
        left = assistant.pool()['left']
        return jsonify(error=str(exc), left=left, buy=_buy_url() if not left else ''), 429 if not left else 502
    return jsonify(answer=answer, left=assistant.pool()['left'])


def _buy_url():
    from flask import url_for
    from .ai_tools_bp import _plan_page_on
    return url_for('plan.plan_page') + '#aiUses' if _plan_page_on() and ai_tools.pool()['can_buy'] else ''
