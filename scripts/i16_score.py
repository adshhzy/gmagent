"""Score the unchanged primary35 within the verified runtime39 input bundle.

Only the offline context verifier receives the full runtime bundle. The scorer
still receives primary35 and its exact frozen contracts; diagnostics are not scored.
"""
from pathlib import Path
import sys
from unittest.mock import patch


def subset_context(delegate, runtime, selected):
    if not set(selected['case_ids']).issubset(runtime['case_ids']):
        raise ValueError('selected_cases_not_in_runtime_bundle')
    for cid in selected['case_ids']:
        for key in ('cases', 'contracts', 'clocks'):
            if selected[key][cid] != runtime[key][cid]:
                raise ValueError('selected_case_contract_clock_changed')

    def restore(original, job, bundle, cid, historical):
        if bundle['sha256'] != selected['sha256'] or cid not in selected['case_ids']:
            raise ValueError('unexpected_scoring_selection')
        # Delegate still verifies the actual job fixture hash and original clock.
        # Historical saved clocks remain untouched, as in the original scorer.
        return delegate(original, job, bundle if historical else runtime, cid, historical)
    return restore


def main():
    import narrow_focus_eval as score
    pos = sys.argv.index('--runtime-bundle')
    runtime_path = Path(sys.argv[pos + 1])
    del sys.argv[pos:pos + 2]
    selected_path = Path(sys.argv[sys.argv.index('--bundle') + 1])
    runtime, selected = map(score.validate_bundle, (runtime_path, selected_path))
    sys.path.insert(0, str(score.legacy.SOURCE / 'scripts'))
    import o1_compare
    restore = subset_context(o1_compare.restored_context, runtime, selected)
    with patch.object(o1_compare, 'restored_context', restore):
        return score.main()


if __name__ == '__main__':
    raise SystemExit(main())
