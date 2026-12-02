import pytest
import ai.codeblock as mod

CASES = [
    ("cbr_fence_closed", (1,)),
    ("cbr_copy_source", (1,)),
    ("cbr_hint_completeness", (1,)),
    ("cbr_delta_merge", (1,)),
    ("cbr_line_key", (1,)),
    ("cbr_overflow_reserve", (1,)),
    ("load_codeblock", (1,)),
    ("build_codeblock", (1,)),
    ("render_codeblock", (1,)),
    ("validate_codeblock", (1,)),
    ("metrics_codeblock", (1,)),
    ("audit_codeblock", (1,)),
    ("fallback_codeblock", (1,)),
    ("determinism_codeblock", (1,)),
    ("replay_codeblock", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
