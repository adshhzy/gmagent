"""Re-score saved raw replay frames without provider calls; keep original recordings intact."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.visualization.evaluation.live_replay import evaluate_frame
from scripts.replay_visualization import recording_database, save_json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    target = args.output.resolve()
    if target.parent != (ROOT / "outputs/visualization_replay").resolve() or target.exists():
        parser.error("Output must be a NEW isolated replay directory")
    dataset_path = ROOT / "visualization_eval/replay_cases_v1.json"
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    dataset_hash = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    originals = [json.loads((path / "report.json").read_text(encoding="utf-8")) for path in args.input]
    if any(report["datasetSha256"] != dataset_hash or report.get("synthetic") is not True for report in originals):
        parser.error("Source dataset identity/provenance mismatch")
    models = {report["model"] for report in originals}
    if len(models) != 1:
        parser.error("Do not pool different model runs")
    target.mkdir(parents=True, exist_ok=False)
    results, checks = [], []
    for case in dataset["cases"]:
        sources = [path / case["id"] for path in args.input if (path / case["id"]).is_dir()]
        if len(sources) > 1:
            raise ValueError("Duplicate case recordings; no cherry-picking or pooling repeats")
        frames = []
        if sources:
            case_dir = target / case["id"]
            case_dir.mkdir()
            for file in sorted(sources[0].glob("turn-*.json")):
                frame = json.loads(file.read_text(encoding="utf-8"))
                frame["checks"] = evaluate_frame(frame, [check for check in case["checks"] if check["turn"] == frame["turn"]])
                frames.append(frame)
                checks.extend(frame["checks"])
                save_json(case_dir / file.name, frame)
        results.append({"id": case["id"], "title": case["title"], "frames": frames})
    expected = sum(len(case["checks"]) for case in dataset["cases"])
    op_expected = sum(bool(check.get("operation")) for case in dataset["cases"] for check in case["checks"])
    meta = {"model": next(iter(models)), "synthetic": True, "liveModel": True, "annotationStatus": dataset["annotationStatus"],
            "datasetSha256": dataset_hash, "physicalCalls": sum(report["physicalCalls"] for report in originals),
            "scope": dataset["scope"], "dispatchedTasks": 0, "rescoreModelCalls": 0}
    failed = [check for check in checks if not check["displayed"]]
    verdicts = Counter(code for check in failed for code in check["acceptanceVerdict"].get("reason_codes", []))
    report = {**meta, "successfulTurns": sum(not frame["error"] for case in results for frame in case["frames"]),
              "expectedTurns": sum(len(case["messages"]) for case in dataset["cases"]),
              "layers": {layer: {"passed": sum(check[layer] for check in checks), "total": expected} for layer in ("proposed", "accepted", "displayed")},
              "explicitOperations": {layer: {"passed": sum(check[layer] is True for check in checks), "total": op_expected} for layer in ("operationProposed", "operationAccepted")},
              "rejectionReasonCheckCounts": dict(verdicts), "checks": checks,
              "supersedesScoreReports": [str(path.resolve() / "report.json") for path in args.input],
              "scoreMethod": "alias_and_exact_lifecycle_v2; display fields text/value normalized; no model re-run"}
    save_json(target / "report.json", report)
    recording_database(target / "recording.db", results, run_meta=meta)
    lines = ["# 脑图逐句回放：核验报告", "", "合成口语对话／AI 草稿标注／预置任务跟踪；不是脱敏真人群聊准确率。", "",
             f"3 场景、12 句；真实模型 {meta['model']}；物理请求 {meta['physicalCalls']} 次；重评分调用 0 次；派发任务 0。", "",
             "| 检查层 | 命中 / 计划检查 |", "| --- | --- |"]
    lines.extend(f"| {layer} | {data['passed']} / {data['total']} |" for layer, data in report["layers"].items())
    lines.extend(f"| {layer} | {data['passed']} / {data['total']} |" for layer, data in report["explicitOperations"].items())
    lines += ["", "## 如何解释", "",
              "模型观察命中只看当句输出；系统接受、脑图展示看当前累积状态。后两者可以命中前文保留事实，不可将三列直接相减。",
              "这些是期望状态一致性检查，不是模型准确率：种子任务负责人是林晨，周宁的更正并不自动拥有变更授权。业务权限拒绝必须单独分析，不能为过测试而放宽。",
              "对于 correct/replace/withdraw/cancel 另列显式操作命中；仅改写摘要不算完成了生命周期操作。字段检查采用有限别名，需人工复核语义。",
              "", "## 当前暴露的缺口", "",
              "部分当句观察未生成显式更正／撤回操作；部分记录因 work authority 或未解除的整体 gate 被拦截。保留原始结果供复核，没有人工补齐成成功示例。",
              "", "## 性能与真实性边界", "",
              "动态播放读取逐句已录制快照，不是重新运行 LLM；本轮没有真人对话材料、人工可用性测试或浏览器渲染延迟结论。",
              "", "本报告取代 canary/stage-b 的临时评分。修正展示侧 text/value 字段匹配后对原始录制离线重评分，未修改模型原始响应。"]
    (target / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key not in {"checks", "supersedesScoreReports"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
