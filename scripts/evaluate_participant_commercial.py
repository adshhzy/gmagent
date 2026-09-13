"""Recompute conservative candidate gates from existing sanitized replay reports."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from gmagent.group_formation.participant_commercial_metrics import assess_reports


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports",nargs="+",type=Path,required=True)
    parser.add_argument("--paired",type=Path)
    parser.add_argument("--frozen",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():
        parser.error("Evidence output already exists; use a new version")
    read=lambda path:json.loads(path.read_text(encoding="utf-8")) if path else None
    reports=[{**read(p),"_reportSha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in args.reports]
    result=assess_reports(reports,paired=read(args.paired),frozen=read(args.frozen))
    paths=[*args.reports,*([args.paired] if args.paired else []),*([args.frozen] if args.frozen else [])]
    result["inputs"]=[{"path":p.as_posix(),"sha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths]
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"output":str(args.output),"candidateGates":result["candidateGates"],
        "commercialAcceptancePassed":False},ensure_ascii=False))
    return 0 if result["candidatePromotionPassed"] else 1


if __name__=="__main__":
    raise SystemExit(main())
