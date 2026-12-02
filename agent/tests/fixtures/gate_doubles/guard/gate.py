from types import SimpleNamespace


def check_call(call, **_kw):
    return SimpleNamespace(decision="allow", reason=None, triggered=(), evidence_id=None)
