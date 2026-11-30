# -*- coding: utf-8 -*-
"""离线单元测试: mock HTTP/CLI 验证三个 provider 的解析逻辑"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as A

PASS = []

def check(name, cond, extra=""):
    assert cond, "%s FAIL %s" % (name, extra)
    PASS.append(name)
    print("ok -", name)

# ---- DeepSeek fixture
A.http_get = lambda url, headers, timeout=12: json.dumps({
    "is_available": True,
    "balance_infos": [{"currency": "CNY", "total_balance": "12.34",
                       "granted_balance": "2.34", "topped_up_balance": "10.00"}],
}).encode()
ds = A.fetch_deepseek("sk-test")
check("deepseek parse", ds["ok"] and abs(ds["total"] - 12.34) < 1e-9 and ds["topped_up"] == 10.0 and ds["granted"] == 2.34, ds)

# ---- MiniMax fixture (coding_plan/remains, cn)
A.http_get = lambda url, headers, timeout=12: json.dumps({
    "base_resp": {"status_code": 0, "status_msg": "success"},
    "model_remains": [
        {"model_name": "MiniMax-M3.6",
         "current_interval_total_count": 2000,
         "current_interval_usage_count": 840,          # mislabeled: this is REMAINING
         "current_interval_remaining_percent": 42,
         "current_interval_start_time": "2026-09-01 00:00:00",
         "current_interval_end_time": "2026-09-08 00:00:00",
         "remains_time": 7345,
         "current_weekly_total_count": 10000,
         "current_weekly_usage_count": 9400,
         "current_weekly_remaining_percent": 94,
         "weekly_start_time": "2026-09-01 00:00:00",
         "weekly_end_time": "2026-09-08 00:00:00"},
    ],
}).encode()
mx = A.fetch_minimax_plan({"region": "cn"}, "sk-test", "cn")
check("minimax ok", mx["ok"], mx)
row = mx["rows"][0]
check("minimax fields", row["model"] == "MiniMax-M3.6" and row["total"] == 2000 and row["remain"] == 840 and row["remainPercent"] == 42 and row["weeklyPercent"] == 94 and abs(row["remainsTime"] - 7345) < 1, row)

# ---- Bailian console (新版按月计量; 直连控制台网关)
A.bailian_console_session = lambda: {"token": "t", "region": "cn-beijing", "site": "domestic", "agent": 1}
A.bailian_console_call = lambda sess, api, timeout=20: {
    "data": {"DataV2": {"data": {"data": (
        {"per1MonthPercentage": 0.0084, "per1MonthResetTime": 1792684800000}
        if "usage" in api else
        {"specCode": "standard", "remainingDays": 28, "instanceCode": "sfm_tokenplansolo_public_cn-x"}
    )}}}
}
blcon = A.fetch_bailian({"source": "auto", "consoleSite": "domestic"})
check("bailian console monthly", (blcon["ok"] and blcon["source"] == "console"
                                 and blcon["windows"][0]["label"] == "本月"
                                 and blcon["windows"][0]["percentRaw"] == 0.84
                                 and blcon["spec"] == "standard"), blcon)

# ---- Bailian token-plan fixture (控制台不可用时回退 bl CLI)
A.bailian_console_session = lambda: None
A.run_cmd = lambda args, timeout=25, env_extra=None: (0, json.dumps({
    "per5HourPercentage": 0.58, "per5HourResetTime": "2026-09-04T20:30:00+08:00",
    "per1WeekPercentage": 0.35, "per1WeekResetTime": "2026-09-06T00:00:00+08:00",
}), "")
bl = A.fetch_bailian({"source": "token-plan", "consoleSite": "domestic"})
check("bailian token-plan", bl["ok"] and bl["per5HourPercentage"] == 58 and bl["per1WeekPercentage"] == 35, bl)

# ---- Bailian coding-plan fixture
A.run_cmd = lambda args, timeout=25, env_extra=None: (0, json.dumps({
    "instanceType": "personal",
    "per5Hour": {"usedQuota": 1200, "totalQuota": 3000, "resetTime": "2026-09-04T20:00:00+08:00", "percentage": 0.4},
    "perWeek": {"usedQuota": 3500, "totalQuota": 10000, "resetTime": "2026-09-06T00:00:00+08:00", "percentage": 0.35},
    "perBillMonth": {"usedQuota": 5000, "totalQuota": 12000, "resetTime": "2026-09-30T00:00:00+08:00", "percentage": 0.416},
}), "")
blc = A.fetch_bailian({"source": "coding-plan", "consoleSite": "domestic"})
check("bailian coding-plan", blc["ok"] and blc["per5Hour"]["used"] == 1200 and blc["perWeek"]["total"] == 10000, blc)

# ---- Bailian error path (console not logged in)
A.run_cmd = lambda args, timeout=25, env_extra=None: (1, "", "Error: Console gateway not configured.")
blx = A.fetch_bailian({"source": "auto", "consoleSite": "domestic"})
check("bailian error hint", (not blx["ok"]) and "auth login" in blx["error"], blx)

# ---- Points extraction
pts = A._extract_points('{"data":{"points_balance": 1234, "credits": 88}}')
check("points json walk", any(k and "point" in str(k).lower() and v == 1234 for k, v in pts), pts)
pts2 = A._extract_points('{"积分": 456}')
check("points cn key", any("积分" in str(k) and v == 456 for k, v in pts2), pts2)

# ---- summary_text formatting
snap = {
    "fetchedAt": time.time(),
    "providers": {
        "deepseek": {"ok": True, "total": 12.34, "currency": "CNY", "granted": 2.34, "topped_up": 10.0, "is_available": True},
        "bailian": {"ok": True, "source": "token-plan", "per5HourPercentage": 58, "per1WeekPercentage": 35,
                    "per5HourResetTime": "2026-09-04T20:30:00+08:00", "per1WeekResetTime": "2026-09-06T00:00:00+08:00"},
        "minimax": {"ok": True, "rows": [{"model": "MiniMax-M3.6", "total": 2000, "remain": 840, "remainPercent": 42,
                                          "weeklyPercent": 94, "remainsTime": 7345}]},
    },
}
s = A.summary_text(snap)
check("summary text", "¥12" in s and "百35" in s and "MM42" in s, s)
print("summary sample:", s)

# ---- fmt helpers
check("fmt money", A.fmt_money(12.345, "CNY") == "¥12.35")
check("fmt remains", A.fmt_remains(7345) == "2h02m", A.fmt_remains(7345))
check("bar text", "█" in A.bar_text(50) and "50%" in A.bar_text(50))
# 百炼控制台给的是「已用 4.19%」，菜单里要按剩余取整显示 96%，两家共用同一进度条
check("bar text rounds remain", "96%" in A.bar_text(100 - 4.19), A.bar_text(100 - 4.19))
check("bar text unknown", "--" in A.bar_text(None))

print("\nALL %d CHECKS PASSED" % len(PASS))
