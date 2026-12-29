#!/usr/bin/env python3
"""FRED 宏观（2026-12-27 用户方案）：国债/利率/通胀/就业。

免费 key 120次/分，helper 自限流+429硬停。原始序列逐序列版权，
只进私人版并带署名，公开版继续用 Treasury/BLS 政府源。
失败保留旧文件并标注 status，不模拟。Key 未修通前如实 error。
"""
import importlib.util, json, pathlib, sys
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = pathlib.Path(__file__).resolve().parent
OUT = BASE / "fred_macro.json"
SERIES = {"DGS10": "10年期国债收益率%", "DGS2": "2年期国债收益率%",
          "FEDFUNDS": "联邦基金利率%", "CPIAUCSL": "CPI指数",
          "UNRATE": "失业率%", "PAYEMS": "非农就业(千人)"}
ATTRIBUTION = ("This product uses the FRED® API but is not endorsed or "
               "certified by the Federal Reserve Bank of St. Louis.")


def main():
    raw = __import__("os").environ.get(
        "FRED_HELPER_PATH", "~/workspace/custom-connectors/custom.fred/bin/fred.py")
    p = pathlib.Path(raw).expanduser()
    now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    try:
        if not p.is_file():
            raise FileNotFoundError(
                f"FRED helper not found: {p}; set FRED_HELPER_PATH to the installed connector file")
        spec = importlib.util.spec_from_file_location("fred_helper", p)
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load FRED helper: {p}")
        m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    except Exception as e:
        prev = {}
        if OUT.exists():
            try: prev = json.loads(OUT.read_text())
            except Exception: pass
        prev["meta"] = {**(prev.get("meta") or {}), "status": "error",
                        "errors": {"helper": f"{type(e).__name__}: {str(e)[:180]}"},
                        "lastAttemptBeijing": now, "source": "FRED",
                        "attribution": ATTRIBUTION}
        OUT.write_text(json.dumps(prev, ensure_ascii=False))
        print(f"[fred] helper load failed: {type(e).__name__}: {str(e)[:180]}")
        return 1
    series, errors = {}, {}
    for sid, label in SERIES.items():
        try:
            out = m.cmd_observations(sid, None, None, 13, "desc", "lin",
                                     m.DEFAULT_DAILY_BUDGET)
            if not isinstance(out, dict) or out.get("status") != "ok":
                err = (out.get("http") or out.get("status") or "invalid_response") if isinstance(out, dict) else "invalid_response"
                errors[sid] = err
                if err in (401, 403, "not_connected", "unauthorized"):
                    break  # key/权限问题，整批停，不逐个烧请求
                continue
            obs = [o for o in ((out.get("data") or {}).get("observations") or [])
                   if o.get("value") not in (".", None)]
            if obs:
                series[sid] = {"label": label, "date": obs[0]["date"],
                               "value": float(obs[0]["value"]),
                               "prevDate": obs[1]["date"] if len(obs) > 1 else None,
                               "prevValue": float(obs[1]["value"]) if len(obs) > 1 else None}
            else:
                errors[sid] = "no_observations"
        except Exception as e:
            errors[sid] = f"{type(e).__name__}: {str(e)[:160]}"
            # HTTP 401/403 等异常同样立即停止，避免对无效凭据继续请求
            code = getattr(e, "code", None)
            if code in (401, 403):
                break
    prev = {}
    if OUT.exists():
        try: prev = json.loads(OUT.read_text())
        except Exception: pass
    if series:
        # 部分序列失败时保留上次成功值，但明确标记为旧值，避免页面因单项失败丢失全部历史数据。
        old_series = prev.get("series") or {}
        for sid, label in SERIES.items():
            if sid not in series and sid in old_series:
                kept = dict(old_series[sid])
                kept["stale"] = True
                kept["lastError"] = errors.get(sid, "not_updated")
                series[sid] = kept
        OUT.write_text(json.dumps({
            "meta": {"status": "ok" if not errors else "partial",
                     "source": "FRED (Federal Reserve Bank of St. Louis)",
                     "generatedAtBeijing": now, "attribution": ATTRIBUTION,
                     "license": "conditional_per_series_private_only",
                     "staleSeries": [sid for sid, value in series.items() if value.get("stale")]},
            "series": series, "errors": errors}, ensure_ascii=False))
        print(f"[fred] ok {len(series)}/{len(SERIES)} errors={errors}")
        return 0
    prev["meta"] = {**(prev.get("meta") or {}), "status": "error",
                    "errors": errors, "lastAttemptBeijing": now,
                    "source": "FRED", "attribution": ATTRIBUTION}
    OUT.write_text(json.dumps(prev, ensure_ascii=False))
    print(f"[fred] failed errors={errors} 保留旧数据不模拟")
    return 1


if __name__ == "__main__":
    sys.exit(main())
