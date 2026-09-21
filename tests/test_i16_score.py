from copy import deepcopy
import pytest
from scripts.i16_score import subset_context


def bundles():
    primary = {'case_ids': ['a'], 'sha256': 'primary',
        **{k: {'a': {'value': 1}} for k in ('cases', 'contracts', 'clocks')}}
    runtime = deepcopy(primary)
    runtime.update(case_ids=['a', 'diagnostic'], sha256='runtime')
    return runtime, primary


def test_primary_subset_uses_real_runtime_identity_and_preserves_context():
    runtime, primary = bundles()
    calls = []
    def delegate(original, job, bundle, cid, historical):
        calls.append((bundle, historical))
        return original
    restore = subset_context(delegate, runtime, primary)
    context, job = {'clock': 'original'}, {'fixture': 'runtime'}
    assert restore(context, job, primary, 'a', False) is context
    assert calls[-1] == (runtime, False)
    assert restore(context, job, primary, 'a', True) is context
    assert calls[-1] == (primary, True)
    with pytest.raises(ValueError, match='unexpected_scoring_selection'):
        restore(context, job, primary, 'diagnostic', False)


@pytest.mark.parametrize('key', ['cases', 'contracts', 'clocks'])
def test_subset_never_bypasses_changed_case_contract_or_clock(key):
    runtime, primary = bundles()
    runtime[key]['a']['value'] = 2
    with pytest.raises(ValueError, match='selected_case_contract_clock_changed'):
        subset_context(lambda *args: None, runtime, primary)
