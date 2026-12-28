"""Offline chronological evaluation. No bot instance, Telegram calls or persistent state."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from guard_store import GuardStore
from storage import Store
from vision import Scan


def rate(count, total):
    return round(100 * count / total, 2) if total else None


def metrics(counts):
    ads, normal = sum(counts["ad"].values()), sum(counts["normal"].values())
    positives = counts["ad"]["hold"] + counts["ad"]["verify"]
    interventions = counts["normal"]["hold"] + counts["normal"]["verify"]
    return {
        "counts": {key: {k: group[k] for k in ("allow", "verify", "hold")} for key, group in counts.items()},
        "identified_pct": rate(positives, ads),
        "isolated_pct": rate(counts["ad"]["hold"], ads),
        "missed_pct": rate(counts["ad"]["allow"], ads),
        "false_hold_pct": rate(counts["normal"]["hold"], normal),
        "false_intervention_pct": rate(interventions, normal),
        "precision_pct": rate(positives, positives + interventions),
    }


def _buckets():
    return {label: Counter() for label in ("ad", "normal", "unknown", "neutral", "business")}


def replay(rows, split):
    """Stream chronological, pseudonymous events. Labels are only read after scoring.

    'score' describes the individual decision. 'gate' also counts earlier pending
    checks and time-limited restrictions, assuming no one solved a challenge.
    No historical blacklist or future disposition may be used as a feature.
    """
    store = Store(":memory:", 1, 2)
    try:
        guard = GuardStore(store)
        counts = {part: {kind: _buckets() for kind in ("score", "gate")} for part in ("train", "validation")}
        accounts = {part: {} for part in counts}
        totals = {part: Counter() for part in counts}
        replied = set()
        previous = 0
        for index, row in enumerate(rows, 1):
            ts, uid = row["at"], row["person"]
            if type(ts) is not int or ts < previous or type(uid) is not int or uid < 1:
                raise ValueError("Nonchronological or invalid data")
            previous = ts
            part = "train" if ts < split else "validation"
            kind = row.get("kind", "message")
            totals[part][kind if kind in ("message", "reply", "command", "unsupported") else "invalid"] += 1
            if kind == "reply":
                replied.add(uid)
                guard.recent.pop(uid, None)
                continue
            if kind in ("command", "unsupported"):
                continue
            if kind != "message":
                raise ValueError("unknown event kind")
            features, decision = guard.assess(uid, row["message"], ts, Scan(**row.get("scan", {})), uid in replied)
            event, _ = guard.record(uid, index, ts, features, decision)
            gate = "hold" if event["action"] == "limited" else event["action"]
            label = row["label"]
            if label not in ("normal", "ad", "unknown", "neutral"):
                raise ValueError("unknown label")
            for key, action in (("score", decision.action), ("gate", gate)):
                counts[part][key][label][action] += 1
                if label == "normal" and row.get("business"):
                    counts[part][key]["business"][action] += 1
            if label == "ad":
                accounts[part][uid] = accounts[part].get(uid, False) or decision.action != "allow"
        result = {}
        for part, values in counts.items():
            result[part] = {key: metrics(v) for key, v in values.items()}
            result[part]["events"] = dict(totals[part])
            result[part]["ad_accounts"] = len(accounts[part])
            result[part]["identified_accounts"] = sum(accounts[part].values())
        return result
    finally:
        store.db.close()


def main():
    parser = argparse.ArgumentParser(description="断网回放已脱敏、按时间排序的 JSONL。只输出汇总。")
    parser.add_argument("input", type=Path)
    parser.add_argument("--split", type=int, required=True, help="验证集开始时间，Unix 秒")
    args = parser.parse_args()
    # CLI fail-safe. The scoring library itself contains no network calls.
    def offline(event, _args):
        if event.startswith(("socket.", "subprocess.")) or event in ("os.system", "os.exec"):
            raise PermissionError("offline only")
    sys.addaudithook(offline)
    try:
        with args.input.open(encoding="utf-8") as handle:
            result = replay((json.loads(line) for line in handle if line.strip()), args.split)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as exc:
        # A parser exception can contain private input. Never echo it.
        sys.exit(f"回放失败（{type(exc).__name__}），请检查本机输入结构和排序。")


if __name__ == "__main__":
    main()
