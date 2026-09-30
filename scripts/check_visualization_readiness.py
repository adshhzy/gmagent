"""Read-only readiness check: process, data source, local build and one real graph."""
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gmagent.visualization.runtime_info import build_visualization_runtime_info


def check(profile):
    port = profile["port"]
    if type(port) is not int or not 1 <= port <= 65535 or profile.get("readOnly") is not True:
        raise ValueError("Only explicitly read-only loopback profiles are supported")
    root, database = Path(profile["codeRoot"]), Path(profile["database"])
    if not root.is_absolute() or not database.is_absolute() or not database.is_file():
        raise ValueError("Profile requires absolute existing paths")
    expected = build_visualization_runtime_info(SimpleNamespace(path=database), root / "web")
    if expected["sourceId"] != profile["expectedSourceId"] or expected["status"] != "ok":
        raise ValueError("Profile source/build validation failed")
    def get(path):
        with urlopen(f"http://127.0.0.1:{port}{path}", timeout=15) as response:
            return json.load(response)
    if get("/healthz").get("readOnlyPreview") is not True:
        raise ValueError("Service is not the selected read-only preview")
    ready, runtime = get("/readyz"), get("/api/v1/visualization/info")
    if any(runtime.get(key) != expected[key] for key in ("sourceId", "buildId", "frontendVersion")) or ready.get("status") != "ready":
        raise ValueError("Running source/build differs from profile; explicit restart required")
    query = urlencode({"scope": "all", "includeEvidence": "true", "representation": "workstreams", "historyMode": "deferred", "expectedSourceId": expected["sourceId"]})
    from urllib.parse import quote
    graph = get(f"/api/v1/groups/{quote(profile['groupKey'], safe='')}/state-graph?{query}")
    count = sum(node.get("kind") == "workstream" for node in graph["nodes"])
    if graph.get("groupKey") != profile["groupKey"] or not count:
        raise ValueError("Selected demo group has no visible workstreams")
    return {"status": "ready", "port": port, "sourceId": runtime["sourceId"], "buildId": runtime["buildId"], "workstreams": count, "readOnly": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--profile", required=True)
    args = parser.parse_args()
    try:
        profiles = json.loads(args.manifest.read_text(encoding="utf-8-sig"))["profiles"]
        result = check(profiles[args.profile])
    except Exception as exc:
        print(json.dumps({"status": "not_ready", "errorType": type(exc).__name__}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
