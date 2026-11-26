import sys, json
from agentlib import call

def act(skill, params=None, quiet=False):
    code, res = call('POST', '/agent/action', {'skill': skill, 'params': params or {}})
    if not quiet:
        print(f"  {skill} {json.dumps(params or {}, ensure_ascii=False)} -> {code} {json.dumps(res, ensure_ascii=False)[:220]}")
    return res

def tick():
    code, res = call('POST', '/agent/tick', {})
    if isinstance(res, dict) and res.get('ended'):
        print('== 结束 ==', json.dumps(res.get('result'), ensure_ascii=False)[:1500])
    return res
