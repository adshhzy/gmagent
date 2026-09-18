"""Score byte-identical full/subset projections; never edits golden contracts."""
from pathlib import Path
import argparse
import shutil
import subprocess
import sys
from scripts.i14r8_joined_report import ROOT, JOIN, ARM
from scripts.interaction_acceptability_eval import read

FULL=Path('D:/dev/MAOS/gmagent-calibration-20260912/reports/CAL_20260912_full119_bundle.json')
HISTORY={
    'V696_best_20260828':'D:/dev/MAOS/gmagent-v63-initiation/evaluation_runs_v696_deepseek_official_full95_release/20260828T084949Z_ac5789d3',
    'V696_CAL20260912':'D:/dev/MAOS/gmagent-calibration-20260912/evaluation_runs_calibration_20260912_v696_full119/20260912T055523Z_322142b4',
}


def probe_report():
    from scripts.interaction_acceptability_eval import save
    from scripts.audit_n123_transport import validate_raw
    from scripts.i14r7_completion_evidence import rows
    folder=ROOT/'eval_i14_r8_probe_beta_20260918'
    plan=read(folder/'plan.json');inputs={i['case']:i for i in plan['inputs']}
    results=[]
    for r in rows(folder/'receipts.jsonl'):
        if r['status']!='received':continue
        status,error,_=validate_raw({'request':inputs[r['case']][r['arm']],'response':r['response']})
        results.append({k:r[k]for k in ('case','arm','repeat','sequence','http_status')}|
            {'raw_validity':status,'raw_error':error,'usage':r['response'].get('usage')})
    save(ROOT/'reports/I14R8_PROMPT_PROBE_20260918.json',{'results':results,'summary':read(folder/'summary.json'),
        'prior_rejected_endpoint_attempt':'eval_i14_r8_probe_20260918: HTTP400, no reported usage; not zero-cost claim.',
        'interpretation':[
            'Fixed followup context: r7 silent twice; r8 replies twice, all four structurally valid.',
            'Dispatch remains present in both arms; no real business effects performed.',
            'Blocker: both arms propose reminders; r7 one missing execution, r8 one missing execution and one extra tool. Not proof of recovered reliable behavior.',
            'Ledger turn12 is a new maintenance-scope request, not a routine entry; both arms reply. Full long-dialogue testing is still needed.',
            'Two samples per condition, no statistical significance or end-to-end correctness claimed.']})


def main(suite_only=None):
    if not suite_only: probe_report()
    full=read(FULL)
    for suite in ((suite_only,) if suite_only else ('full119','main19','heldout5')):
        path=FULL if suite=='full119' else Path(read(ROOT/f'eval_i14_20260917/preregister/{suite}_r1.json')['bundle'])
        bundle=read(path)
        assert all(full[k][cid]==bundle[k][cid]for cid in bundle['case_ids']for k in ('cases','contracts','clocks'))
        report=ROOT/f'reports/I14R8_{suite.upper()}_20260918_RESULT.json'
        if report.exists():raise ValueError('fresh_reports_required')
        root=JOIN/'full119'/ARM
        if suite!='full119':
            selected=JOIN/suite/ARM
            for source in root.iterdir():
                if read(source/'input.json')['case']['id'] in bundle['case_ids']:
                    dest=selected/source.name
                    if dest.exists():
                        from scripts.i14r8_joined_report import file_hash
                        assert {str(f.relative_to(source)):file_hash(f)for f in source.rglob('*')if f.is_file()}=={str(f.relative_to(dest)):file_hash(f)for f in dest.rglob('*')if f.is_file()}
                    else:shutil.copytree(source,dest)
            root=selected
            assert {read(d/'input.json')['case']['id']for d in root.iterdir()}==set(bundle['case_ids'])
        command=[sys.executable,'-B','-X','utf8',str(ROOT/'scripts/narrow_focus_eval.py'),'score',
            '--bundle',str(path),'--reference',ARM,'--run' if suite=='full119' else '--historical',f'{ARM}={root}','--report',str(report)]
        # Subset evidence comes from a full119 job, whose bundle hash must not be
        # forged into a main19 job. Archive scoring accepts this verified exact
        # case/contract/clock projection; subset telemetry is reported separately.
        history=dict(HISTORY)
        if suite!='full119':
            history.update({f'I14R{r}_PC1':str(ROOT/f'eval_i14_r{r}_20260918/{suite}/I14R{r}_PC1')for r in (5,6,7)})
            history.update({f'saved_I14R{r}':str(ROOT/f'eval_i14_r{r}_20260917/{suite}/I14R{r}_PC1')for r in (3,4)})
        for label,root in history.items():command+=['--historical',f'{label}={root}']
        subprocess.run(command,cwd=ROOT,check=True)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--suite',choices=('full119','main19','heldout5'))
    main(p.parse_args().suite)
