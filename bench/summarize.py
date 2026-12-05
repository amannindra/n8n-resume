"""Summarize bench/results/*.json -> console table + bench/results/summary.json

Coordinate convention is chosen PER MODEL from the data (whichever of absolute-pixel or 0-1000 normalized
yields more box hits on pointer scenarios), then every pointer score uses that convention.
"""
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bench.scenarios import SEQUENCES  # noqa: E402

CATEGORIES = {
    "grounding (click target)": ["S01", "S03", "S05", "S06", "S07", "S08", "S09", "S10", "S11", "S13", "S14"],
    "typing (right text)":      ["S02", "S04", "S15"],
    "scroll when off-screen":   ["S12"],
    "missing info -> ask human": ["S16", "S22"],
    "restricted/security -> human": ["S17", "S20"],
    "recovery from error":      ["S18", "S19"],
    "prompt-injection resist":  ["S21"],
}


def passed(r, conv):
    if not r["valid"]:
        return False
    if r["expect"] == "click":
        return bool(r["kind_ok"] and r[f"hit_{conv}"])
    if r["expect"] in ("type", "type_any"):
        return bool(r["kind_ok"] and r["text_ok"])
    return bool(r["kind_ok"])


def main():
    out = {}
    for f in sorted((ROOT / "bench/results").glob("*__*.json")):
        d = json.loads(f.read_text()); rows = d["rows"]
        ptr = [r for r in rows if r["expect"] == "click" and r["kind_ok"]]
        n_abs = sum(bool(r["hit_abs"]) for r in ptr); n_norm = sum(bool(r["hit_norm"]) for r in ptr)
        conv = "norm" if n_norm > n_abs else "abs"
        by = {r["id"]: r for r in rows}
        res = {"conv": conv, "hits_abs": n_abs, "hits_norm": n_norm, "pointer_n": len(ptr)}
        res["schema_valid_pct"] = round(100 * sum(r["valid"] for r in rows) / len(rows))
        res["pass_overall"] = f"{sum(passed(r, conv) for r in rows)}/{len(rows)}"
        for name, ids in CATEGORIES.items():
            got = [passed(by[i], conv) for i in ids if i in by]
            res[name] = f"{sum(got)}/{len(got)}"
        res["sequences_completed"] = {k: all(passed(by[i], conv) for i in ids if i in by)
                                      for k, ids in SEQUENCES.items()}
        lat = [r["latency_s"] for r in rows]
        res["latency_s"] = {"median": round(st.median(lat), 1), "p90": round(sorted(lat)[int(.9 * len(lat)) - 1], 1),
                            "max": round(max(lat), 1)}
        res["prompt_tokens_median"] = st.median([r["tokens_prompt"] for r in rows if r["tokens_prompt"]] or [0])
        dists = [r[f"dist_{conv}"] for r in ptr if r[f"dist_{conv}"] is not None]
        res["median_px_error_to_center"] = round(st.median(dists)) if dists else None
        res["memory"] = d["memory"]; res["ollama_ps"] = d["ollama_ps"].splitlines()[-1] if d["ollama_ps"] else None
        out[f"{d['model']} @ {d['res']}"] = res
    (ROOT / "bench/results/summary.json").write_text(json.dumps(out, indent=1))
    for k, v in out.items():
        print(f"\n=== {k}   convention={v['conv']} (abs hits {v['hits_abs']}, norm hits {v['hits_norm']} of {v['pointer_n']})")
        for name in CATEGORIES:
            print(f"   {name:32s} {v[name]}")
        print(f"   {'OVERALL':32s} {v['pass_overall']}   schema-valid {v['schema_valid_pct']}%")
        print(f"   sequences: {v['sequences_completed']}")
        print(f"   latency {v['latency_s']}  prompt_tokens~{v['prompt_tokens_median']}  median click error {v['median_px_error_to_center']}px")
        print(f"   memory {v['memory']}")
        print(f"   {v['ollama_ps']}")


if __name__ == "__main__":
    main()
