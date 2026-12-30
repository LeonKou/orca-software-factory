"""Validate stored, read-only Orca question/reply pairs against the current registry."""
import re


def verified(role, entry):
    check = entry.get('verification') or {}
    bot_id = check.get('bot_id')
    session = check.get('session_id')
    question = check.get('question', {})
    reply = check.get('reply', {})
    request_id = check.get('request_id')
    reply_id = check.get('reply_id')
    if not all((bot_id, session, request_id, reply_id, question.get('delivered_at'), reply.get('delivered_at'))):
        return False
    handle = 'orca_session_id:' + session
    body = reply.get('body', '')
    challenge = check.get('challenge')
    return all((
        entry.get('registered') == [bot_id], entry.get('paused') is False,
        entry.get('home_session') == session,
        check.get('run_id'), request_id != reply_id,
        question.get('type') == 'question', question.get('id') == request_id,
        question.get('to_handle') == handle, reply.get('from_handle') == handle,
        reply.get('id') == reply_id, reply.get('type') == 'status',
        reply.get('thread_id') == request_id, reply.get('request_id') == request_id,
        reply.get('bot_name') == entry.get('name'),
        reply['delivered_at'] >= question['delivered_at'],
        re.search(r'(?<![a-zA-Z])' + re.escape(role) + r'(?![a-zA-Z])',body,re.I),
        challenge and challenge in question.get('body','') and challenge in body,
    ))


def summary(ledger):
    matched = [role for role,entry in ledger.items() if verified(role,entry)]
    for field in ('bot_id','session_id','request_id','reply_id','challenge'):
        values = [ledger[role]['verification'][field] for role in matched]
        if len(set(values))!=len(values):
            raise ValueError('原生回执重复绑定 '+field)
    return dict(registered=sum(len(x['registered'])==1 for x in ledger.values()),
                verified=len(matched),pending=[k for k in ledger if k not in matched])
