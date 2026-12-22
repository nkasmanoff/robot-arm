"""Summarise a run: ../xarm1s-agent/.venv/bin/python report.py runs/<folder> [-v]
-v lists every tool call. In simulation it also prints the ground truth, which the model never sees."""
import json
import sys
from pathlib import Path

run = Path(sys.argv[1])
calls, results, texts, cost, turns, stamps = [], {}, [], 0.0, 0, []
for line in (run / "events.jsonl").open():
    try:
        e = json.loads(line)
    except json.JSONDecodeError:
        continue
    if e.get("type") != "message_end":
        continue
    m = e["message"]
    if m.get("timestamp"):
        stamps.append(m["timestamp"])
    if m["role"] == "assistant":
        turns += 1
        cost += ((m.get("usage") or {}).get("cost") or {}).get("total") or 0
        for c in m["content"]:
            if c["type"] == "toolCall":
                calls.append(c)
            elif c["type"] == "text" and c["text"].strip():
                texts.append(c["text"].strip())
        if m.get("errorMessage"):
            texts.append("ERROR: " + m["errorMessage"])
    elif m["role"] == "toolResult":
        results[m["toolCallId"]] = m
names = {}
for c in calls:
    n = c["name"].replace("mcp__xarm1s__", "")
    names[n] = names.get(n, 0) + 1
print(f"{run.name}: {turns} turns, {len(calls)} tool calls, ${cost:.4f}"
      + (f", {(stamps[-1] - stamps[0]) / 60000:.1f} min" if len(stamps) > 1 else ""))
print("tools:", names)
if "-v" in sys.argv:
    for c in calls:
        r = results.get(c["id"], {})
        out = " ".join(p.get("text", "[picture]") for p in r.get("content", []))
        print(f"- {c['name'].replace('mcp__xarm1s__', '')} {json.dumps(c['arguments'])[:230]}\n    -> {out[:260]}")
truth = run / "truth.json"
if truth.exists():
    t = json.loads(truth.read_text())
    if t.get("scene") == "nespresso":
        print("TRUTH:", t.get("product_name"), "| complete", t["complete"], "| pod", t["pod_location"],
              "seated" if t["pod_seated"] else "not seated", "| lid locked", t["lid_locked"],
              "| brew", t["brew_state"], "| cup ml", t["cup_fill_ml"])
    else:
        print("TRUTH: held", t["held"], "| ink cm", t["ink_strokes_cm"], "| nib height cm", t["nib_height_cm"])
    print("events:", *t["events"], sep="\n  ")
print("MODEL SAID:", texts[-1] if texts else "(nothing)")
