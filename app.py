#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AIQuotaBar (额度条) — macOS 菜单栏额度监控
实时显示: DeepSeek 余额 · 百炼 Token Plan 用量 · MiniMax Token Plan 用量与积分
数据源: 官方 HTTP API + 现有 CLI (bl / mmx 配置优先) ; 无第三方依赖 (PyObjC + stdlib)
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import urllib.error

import objc
from Foundation import (
    NSObject, NSRunLoop, NSTimer, NSDate, NSOperationQueue, NSURL,
    NSUserDefaults, NSRunLoopCommonModes,
)
from AppKit import (
    NSApplication, NSStatusBar, NSMenu, NSMenuItem, NSImage, NSTextField,
    NSButton, NSWindow, NSGridView, NSSecureTextField, NSFont, NSColor,
    NSWorkspace, NSApp, NSStackView, NSLayoutConstraint, NSAlert,
    NSFloatingWindowLevel,
)

APP_NAME = "AIQuotaBar"
APP_TITLE = "额度条"
BUNDLE_ID = "com.local.aiquotabar"

# ---------------------------------------------------------------- paths
def app_support_dir() -> str:
    base = os.environ.get("HOME", ".")
    d = os.path.join(base, "Library", "Application Support", APP_NAME)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d

CONFIG_PATH = os.path.join(app_support_dir(), "config.json")
SNAPSHOT_PATH = os.path.join(app_support_dir(), "snapshot.json")
LOG_PATH = os.path.join(app_support_dir(), "quota.log")

DEFAULT_CONFIG = {
    "refreshMinutes": 5,
    "deepseek": {"enabled": True, "apiKey": ""},
    "bailian": {"enabled": True, "source": "auto", "consoleSite": "domestic"},
    "minimax": {"enabled": True, "region": "cn", "apiKey": ""},
    "points": {"enabled": False, "mode": "cookie", "url": "", "cookie": "", "command": ""},
    "display": {"mode": "text"},
}

DEEPSEEK_BASE = "https://api.deepseek.com"
MINIMAX_BASES = {"cn": "https://api.minimaxi.com", "global": "https://api.minimax.io"}
MINIMAX_REMAINS = "/v1/api/openplatform/coding_plan/remains"
BL_PATHS = ["/opt/homebrew/bin/bl", "/usr/local/bin/bl", "/usr/bin/bl"]

WEB = {
    "deepseek": "https://platform.deepseek.com/top_up",
    "bailian": "https://bailian.console.aliyun.com/?tab=plan#/efm/subscription/token-plan",
    "minimax": "https://platform.minimaxi.com/console/usage",
}

# ---------------------------------------------------------------- logging
def log(msg: str):
    try:
        # 日志可能包含接口响应，先脱敏再落盘（历史版本曾把 api_key 写进日志）
        s = re.sub(r"sk-[A-Za-z0-9_\-]{16,}", "sk-***", str(msg))
        s = re.sub(r'"(api_key|cookie|token|access_token|refresh_token)"\s*:\s*"[^"]*"',
                   r'"\1":"***"', s)
        with open(LOG_PATH, "a") as f:
            f.write("%s %s\n" % (datetime.datetime.now().strftime("%H:%M:%S"), s))
        try:
            os.chmod(LOG_PATH, 0o600)
        except Exception:
            pass
    except Exception:
        pass


# ---------------------------------------------------------------- config
def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user = json.load(f)
        for k in cfg:
            if k in user and isinstance(user[k], dict):
                cfg[k].update({kk: vv for kk, vv in user[k].items() if vv is not None})
            elif k in user:
                cfg[k] = user[k]
    except FileNotFoundError:
        pass
    except Exception as e:
        log("config load error: %s" % e)
    return cfg


def save_config(cfg: dict):
    c = json.loads(json.dumps(DEFAULT_CONFIG))
    for k in c:
        if k in cfg and isinstance(cfg[k], dict):
            c[k].update(cfg[k])
        elif k in cfg:
            c[k] = cfg[k]
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)


def save_snapshot(snap: dict):
    try:
        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_snapshot() -> dict:
    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ---------------------------------------------------------------- env / cli helpers
def find_bl_path() -> str:
    for p in BL_PATHS:
        if os.path.exists(p):
            return p
    try:
        out = subprocess.run(["which", "bl"], capture_output=True, text=True, timeout=5)
        p = out.stdout.strip()
        if p and os.path.exists(p):
            return p
    except Exception:
        pass
    return ""


def mmx_config() -> dict:
    """Read ~/.mmx/config.json (MiniMax CLI) for key + region as a fallback."""
    try:
        p = os.path.join(os.environ.get("HOME", "."), ".mmx", "config.json")
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def http_get(url: str, headers: dict, timeout: int = 12) -> bytes:
    req = urllib.request.Request(url, headers=dict(headers))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def run_cmd(args, timeout=25, env_extra=None) -> tuple:
    env = {
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": os.environ.get("HOME", ""),
        "LANG": "zh_CN.UTF-8",
        "LC_ALL": "zh_CN.UTF-8",
        "NO_COLOR": "1",
    }
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
    return p.returncode, p.stdout, p.stderr


# ---------------------------------------------------------------- fetch: deepseek
def fetch_deepseek(api_key: str) -> dict:
    headers = {"Authorization": "Bearer %s" % api_key, "Accept": "application/json"}
    raw = http_get(DEEPSEEK_BASE + "/user/balance", headers)
    data = json.loads(raw.decode("utf-8"))
    info = (data.get("balance_infos") or [{}])[0]
    return {
        "ok": True,
        "is_available": bool(data.get("is_available", True)),
        "currency": info.get("currency", "CNY"),
        "total": _num(info.get("total_balance")),
        "granted": _num(info.get("granted_balance")),
        "topped_up": _num(info.get("topped_up_balance")),
    }


def _num(v):
    try:
        if v is None:
            return None
        return float(str(v))
    except Exception:
        return None


# ---------------------------------------------------------------- fetch: bailian (bl CLI)
BAILIAN_FIELD_SETS = [
    (["per5HourPercentage", "per5HourResetTime", "per1WeekPercentage", "per1WeekResetTime"], "token-plan"),
    (["per5Hour", "perWeek", "perBillMonth", "instanceType"], "coding-plan"),
]


BAILIAN_CS_GATEWAYS = {
    ("cn-beijing", "domestic"): ("bailian-cs.console.aliyun.com", "BroadScopeAspnGateway"),
    ("cn-beijing", "international"): ("bailian-cs.console.alibabacloud.com", "BroadScopeAspnGateway"),
    ("ap-southeast-1", "domestic"): ("modelstudio-cs.console.aliyun.com", "IntlBroadScopeAspnGateway"),
    ("ap-southeast-1", "international"): ("bailian-singapore-cs.console.alibabacloud.com", "IntlBroadScopeAspnGateway"),
}


def bailian_console_session():
    """读取 bl 控制台登录态(access_token/region/switchAgent)"""
    try:
        p = os.path.join(os.environ.get("HOME", "."), ".bailian", "config.json")
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        name = raw.get("active_config") or "default"
        prof = raw.get(name) or raw.get("token-plan") or {}
        tok = prof.get("access_token")
        if not tok:
            return None
        return {
            "token": tok,
            "region": prof.get("console_region", "cn-beijing"),
            "site": prof.get("console_site", "domestic"),
            "agent": prof.get("console_switch_agent"),
            "workspace": prof.get("workspace_id"),
        }
    except Exception:
        return None


def bailian_console_call(sess, api, timeout=20):
    """直连百炼控制台网关 (与 bl CLI 同一协议)"""
    host, action = BAILIAN_CS_GATEWAYS.get((sess["region"], sess["site"]),
                                           BAILIAN_CS_GATEWAYS[("cn-beijing", "domestic")])
    corner = {
        "protocol": "V2", "console": "ONE_CONSOLE", "productCode": "p_efm",
        "switchUserType": 3, "consoleSite": "BAILIAN_ALIYUN" if sess["site"] == "domestic" else "BAILIAN_ALIBABACLOUD",
    }
    if sess.get("agent"):
        corner["switchAgent"] = sess["agent"]
    params = {"Api": api, "V": "1.0", "Data": {"cornerstoneParam": corner}}
    body = urllib.parse.urlencode({
        "params": json.dumps(params, separators=(",", ":")),
        "region": sess["region"],
    }).encode()
    url = ("https://%s/cli/api.json?action=%s&product=sfm_bailian&api=%s"
           % (host, action, urllib.parse.quote(api, safe="")))
    req = urllib.request.Request(url, data=body, headers={
        "Accept": "*/*",
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": "Bearer " + sess["token"],
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def _console_payload(root):
    """剥掉网关外壳, 取业务数据"""
    try:
        return root["data"]["DataV2"]["data"]["data"]
    except Exception:
        return None


BAILIAN_WINDOW_LABELS = [
    ("per5Hour", "5小时"),
    ("per1Week", "7天"),
    ("per1Month", "本月"),
    ("perBillMonth", "本月"),
]


def fetch_bailian_console(sess):
    """直连控制台: 解析 per*Percentage / per*ResetTime 全部窗口(不依赖 bl CLI 的字段映射)"""
    usage = _console_payload(bailian_console_call(sess, "zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage"))
    if not isinstance(usage, dict):
        return {"ok": False, "error": "控制台未返回用量数据", "source": "console"}
    windows = []
    for prefix, label in BAILIAN_WINDOW_LABELS:
        pct = usage.get(prefix + "Percentage")
        if pct is None:
            continue
        fv = _num(pct)
        rawp = None if fv is None else round(fv * 100.0 if fv <= 1 else fv, 2)
        windows.append({
            "label": label,
            "percent": _pct(pct),
            "percentRaw": rawp,
            "resetTime": usage.get(prefix + "ResetTime"),
        })
    if not windows:
        return {"ok": False, "error": "套餐无额度数据（可能未订阅或已全额使用）", "source": "console"}
    out = {"ok": True, "source": "console", "windows": windows}
    try:
        sub = _console_payload(bailian_console_call(sess, "zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/subscription"))
        if isinstance(sub, dict):
            out["spec"] = sub.get("specCode")
            out["remainingDays"] = sub.get("remainingDays")
            out["instance"] = sub.get("instanceCode")
    except Exception:
        pass
    return out


def fetch_bailian(cfg: dict) -> dict:
    bl = find_bl_path()
    if not bl:
        return {"ok": False, "error": "未找到 bl CLI，请先安装 bailian-cli", "source": "none"}
    source = cfg.get("source", "auto")
    candidates = []
    if source == "auto":
        candidates = ["token-plan", "coding-plan"]
    elif source in ("token-plan", "coding-plan"):
        candidates = [source]
    else:
        candidates = []
    last_err = ""
    # 优先直连控制台接口: 新版个人套餐按月计量(per1Month*), bl CLI 只认按周/5小时字段会返回空
    if source in ("auto", "console", "token-plan"):
        sess = bailian_console_session()
        if sess:
            try:
                got = fetch_bailian_console(sess)
                if got.get("ok"):
                    return got
                last_err = got.get("error", "")
            except Exception as e:
                last_err = "控制台接口: %s" % str(e)[:80]
    for kind in candidates:
        args = [bl, "usage", kind, "--output", "json", "--quiet"]
        site = cfg.get("consoleSite")
        if site:
            args += ["--console-site", site]
        try:
            code, out, err = run_cmd(args)
        except subprocess.TimeoutExpired:
            last_err = "bl 执行超时"
            continue
        except Exception as e:
            last_err = "bl 执行失败: %s" % e
            continue
        if code != 0:
            lines = [ln.strip() for ln in (err or out or "").strip().splitlines() if ln.strip()]
            last_err = lines[0][:120] if lines else "bl exit %d" % code
            if any(k in last_err.lower() for k in ("console", "auth", "401", "403", "login")):
                last_err += "（请先执行 bl auth login --console 登录百炼控制台）"
            continue
        try:
            data = json.loads(out)
        except Exception:
            last_err = "bl 输出不是 JSON: %s" % out[:100]
            continue
        if kind == "token-plan":
            per5 = data.get("per5HourPercentage")
            per1w = data.get("per1WeekPercentage")
            if per5 is None and per1w is None:
                last_err = "套餐无额度数据（可能未订阅或已全额使用）"
                continue
            return {
                "ok": True, "source": "token-plan",
                "per5HourPercentage": _pct(per5), "per5HourResetTime": data.get("per5HourResetTime"),
                "per1WeekPercentage": _pct(per1w), "per1WeekResetTime": data.get("per1WeekResetTime"),
            }
        else:  # coding-plan
            if not isinstance(data, dict) or not any(k in data for k in ("per5Hour", "perWeek", "perBillMonth")):
                last_err = "Coding Plan 无有效数据"
                continue
            def w(obj):
                if not isinstance(obj, dict):
                    return None
                return {
                    "used": _num(obj.get("usedQuota")),
                    "total": _num(obj.get("totalQuota")),
                    "percentage": _pct(obj.get("percentage")),
                    "resetTime": obj.get("resetTime"),
                }
            return {
                "ok": True, "source": "coding-plan",
                "instanceType": data.get("instanceType"),
                "per5Hour": w(data.get("per5Hour")),
                "perWeek": w(data.get("perWeek")),
                "perBillMonth": w(data.get("perBillMonth")),
            }
    return {"ok": False, "error": last_err or "查询失败", "source": cfg.get("source", "auto")}


def _pct(v):
    """Percentages may be fractions (0.42) or ints (42). Return rounded percent."""
    f = _num(v)
    if f is None:
        return None
    if f <= 1.0:
        return int(round(f * 100))
    return int(round(f))


# ---------------------------------------------------------------- fetch: minimax
def fetch_minimax_plan(cfg: dict, api_key: str, region: str) -> dict:
    base = MINIMAX_BASES.get(region, MINIMAX_BASES["cn"])
    headers = {"Authorization": "Bearer %s" % api_key}
    raw = http_get(base + MINIMAX_REMAINS, headers)
    data = json.loads(raw.decode("utf-8"))
    br = data.get("base_resp") or {}
    if br.get("status_code") not in (0, None):
        return {"ok": False, "error": "MiniMax: %s" % br.get("status_msg", "未知错误")}
    rows = []
    for m in data.get("model_remains") or []:
        # 过滤占位桶：非文本模型且无任何配额计数(total=0)时不展示（多为未开通该模态）
        _name = str(m.get("model_name", "")).lower()
        _tot = _num(m.get("current_interval_total_count"))
        _wk = _num(m.get("current_weekly_total_count"))
        if _name not in ("general", "text", "通用") and not _tot and not _wk:
            continue
        total = _num(m.get("current_interval_total_count"))
        remain_raw = _num(m.get("current_interval_usage_count"))  # 官方字段名误导: 实为剩余
        remain_pct = _pct(m.get("current_interval_remaining_percent"))
        if total is not None and remain_raw is not None and remain_pct is None:
            remain_pct = int(round((remain_raw / total) * 100)) if total > 0 else None
        wk_total = _num(m.get("current_weekly_total_count"))
        wk_remain = _num(m.get("current_weekly_usage_count"))
        wk_pct = _pct(m.get("current_weekly_remaining_percent"))
        if wk_total is not None and wk_remain is not None and wk_pct is None:
            wk_pct = int(round((wk_remain / wk_total) * 100)) if wk_total > 0 else None
        rows.append({
            "model": m.get("model_name", "?"),
            "total": total, "remain": remain_raw, "remainPercent": remain_pct,
            "weeklyTotal": wk_total, "weeklyRemain": wk_remain, "weeklyPercent": wk_pct,
            "remainsTime": m.get("remains_time"),
            "intervalEnd": m.get("current_interval_end_time"),
            "weeklyEnd": m.get("weekly_end_time"),
        })
    result = {"ok": True, "rows": rows}
    plan = data.get("current_subscribe_title") or data.get("plan_name") or data.get("plan")
    if isinstance(plan, str) and plan.strip():
        result["plan"] = plan.strip()
    return result


def fetch_points(cfg: dict) -> dict:
    mode = cfg.get("mode", "cookie")
    if mode == "cookie":
        url = cfg.get("url", "").strip()
        if not url:
            return {"ok": False, "error": "未配置积分查询 URL"}
        headers = {}
        if cfg.get("cookie"):
            headers["Cookie"] = cfg["cookie"]
        headers["Accept"] = "application/json, text/plain, */*"
        raw = http_get(url, headers)
        return {"ok": True, "value": _extract_points(raw.decode("utf-8", "ignore"))}
    if mode == "command":
        cmd = cfg.get("command", "").strip()
        if not cmd:
            return {"ok": False, "error": "未配置积分查询命令"}
        code, out, _ = run_cmd(["bash", "-lc", cmd])
        if code != 0:
            return {"ok": False, "error": "命令退出码 %d" % code}
        return {"ok": True, "value": _extract_points(out)}
    return {"ok": False, "error": "积分已关闭"}


MINIMAX_HOSTS = {"cn": "https://www.minimaxi.com", "global": "https://www.minimax.io"}
# 积分/余额候选接口(从 MiniMax 控制台前端逆向; openplatform 系支持 Bearer Key, backend 系可能需 Cookie)
POINTS_CANDIDATES = [
    ("/v1/api/openplatform/charge/token_plan/usage", ""),
    ("/backend/account/token_plan_credit", ""),
    ("/backend/account/token_plan_credit/my_credit_usage", ""),
    ("/account/amount", "?page=1&limit=5&aggregate=false"),
    ("/v1/api/openplatform/charge/combo/cycle_audio_resource_package",
     "?biz_line=2&cycle_type=1&resource_package_type=7"),
]


def fetch_points_auto(api_key, region, cookie=""):
    """自动探测 MiniMax 积分/余额隐藏接口"""
    host = MINIMAX_HOSTS.get(region) or MINIMAX_HOSTS["cn"]
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer %s" % api_key
    if cookie:
        headers["Cookie"] = cookie
    if not api_key and not cookie:
        return {"ok": False, "error": "自动模式需要 MiniMax API Key 或 Cookie"}
    vals, errors = [], []
    for path, query in POINTS_CANDIDATES:
        try:
            raw = http_get(host + path + query, headers)
            snippet = raw.decode("utf-8", "ignore")
            log("points probe %s -> %s" % (path, snippet[:200].replace("\n", " ")))
            for item in _extract_points(snippet):
                if item not in vals:
                    vals.append(item)
        except BaseException as e:
            log("points probe %s ERR %s" % (path, str(e)[:150]))
            errors.append("%s:%s" % (path.rsplit("/", 1)[-1], str(e)[:50]))
    if vals:
        return {"ok": True, "value": vals, "source": "auto"}
    return {"ok": False, "error": ("; ".join(errors)[:160]) or "接口未返回积分字段"}


# ---------------------------------------------------------------- minimax web credit
# 「赠送积分 / 订阅积分」只在控制台登录态(session Cookie)下可见：
#   GET https://www.minimaxi.com/backend/account/token_plan_credit
# 用 API Key 调这个后端接口一律 401 not login，所以这里从本机 Chrome 的
# Cookies 库里解出 platform.minimax.cn 的 _token/_sid，只读、只用于查询本账号积分。
MINIMAX_WEB_HOSTS = {"cn": "https://www.minimaxi.com", "global": "https://www.minimax.io"}
MINIMAX_CREDIT_PATH = "/backend/account/token_plan_credit"

CHROME_PROFILES = [
    ("Chrome", "Chrome Safe Storage", "~/Library/Application Support/Google/Chrome"),
    ("Edge", "Microsoft Edge Safe Storage", "~/Library/Application Support/Microsoft Edge"),
    ("Brave", "Brave Safe Storage", "~/Library/Application Support/BraveSoftware/Brave-Browser"),
    ("Chromium", "Chromium Safe Storage", "~/Library/Application Support/Chromium"),
]

_COOKIE_CACHE = {"ts": 0.0, "cookie": "", "error": ""}


def _keychain_secret(service, account):
    for acc in (account, None):
        args = ["security", "find-generic-password", "-w", "-s", service]
        if acc:
            args += ["-a", acc]
        try:
            code, out, _ = run_cmd(args, timeout=10)
        except Exception:
            continue
        if code == 0 and out.strip():
            return out.strip().encode()
    return None


def _chrome_decrypt(enc, key):
    """Chrome macOS 的 v10 Cookie: AES-128-CBC + PBKDF2(saltysalt,1003,pw)"""
    if not enc or enc[:3] not in (b"v10", b"v11"):
        return ""
    try:
        p = subprocess.run(
            ["openssl", "enc", "-aes-128-cbc", "-d", "-K", key.hex(),
             "-iv", (" " * 16).encode().hex(), "-nopad"],
            input=enc[3:], capture_output=True, timeout=10)
        out = p.stdout
    except Exception:
        return ""
    if not out:
        return ""
    if 1 <= out[-1] <= 16:
        out = out[:-out[-1]]
    # 新版 Chrome 在明文前拼 32 字节 SHA256(host_key)
    if len(out) > 32 and any(c < 32 or c > 126 for c in out[:32]):
        out = out[32:]
    return out.decode("utf-8", "ignore")


def chrome_minimax_cookie(force=False):
    """从本机 Chrome/Edge/Brave 的 Cookies 库读取 MiniMax 控制台会话（只读）。"""
    now = time.time()
    if (not force) and now - _COOKIE_CACHE["ts"] < 120 and (_COOKIE_CACHE["cookie"] or _COOKIE_CACHE["error"]):
        return _COOKIE_CACHE["cookie"], _COOKIE_CACHE["error"]
    errs = []
    expires_now = (now + 11644473600) * 1000000
    log("credit: scanning browser cookies")
    for name, service, root in CHROME_PROFILES:
        root = os.path.expanduser(root)
        if not os.path.isdir(root):
            continue
        pw = _keychain_secret(service, name)
        if not pw:
            log("credit: %s keychain unavailable" % name)
            errs.append("%s:无钥匙串密钥" % name)
            continue
        log("credit: %s keychain ok" % name)
        key = hashlib.pbkdf2_hmac("sha1", pw, b"saltysalt", 1003, 16)
        try:
            profiles = [d for d in os.listdir(root)
                        if d in ("Default", "Guest Profile") or d.startswith("Profile ")]
        except Exception as e:
            log("credit: listdir %s err %s" % (root, str(e)[:80]))
            continue
        log("credit: %s profiles=%d" % (name, len(profiles)))
        for prof in profiles:
            ck_path = os.path.join(root, prof, "Cookies")
            if not os.path.exists(ck_path):
                continue
            log("credit: read %s/%s" % (name, prof))
            tmp = ""
            rows = []
            try:
                fd, tmp = tempfile.mkstemp(suffix=".db")
                os.close(fd)
                shutil.copy2(ck_path, tmp)
                con = sqlite3.connect(tmp)
                rows = con.execute(
                    "select host_key,name,encrypted_value,expires_utc from cookies "
                    "where name in ('_token','_sid') and host_key like '%minimax%'").fetchall()
                con.close()
            except Exception as e:
                log("credit: %s/%s err %s" % (name, prof, str(e)[:60]))
                errs.append("%s:%s" % (name, str(e)[:30]))
            finally:
                if tmp and os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except Exception:
                        pass
            found = {}
            for host, cname, enc, exp in rows:
                if exp and exp < expires_now:
                    continue
                v = _chrome_decrypt(enc, key)
                if v and len(v) > 8:
                    found.setdefault(cname, v)
            if found.get("_token"):
                ck = "; ".join("%s=%s" % (k, v) for k, v in found.items())
                _COOKIE_CACHE.update({"ts": now, "cookie": ck, "error": ""})
                log("minimax cookie from %s/%s" % (name, prof))
                return ck, ""
    msg = "未找到 MiniMax 登录 Cookie"
    _COOKIE_CACHE.update({"ts": now, "cookie": "", "error": msg})
    return "", msg


def fetch_minimax_credit(region="cn", cookie=""):
    log("credit: start")
    host = MINIMAX_WEB_HOSTS.get(region) or MINIMAX_WEB_HOSTS["cn"]
    ck = (cookie or "").strip()
    src = "设置中的 Cookie"
    if not ck:
        ck, err = chrome_minimax_cookie()
        src = "浏览器登录态"
        if not ck:
            return {"ok": False, "error": err or "无登录 Cookie"}
    headers = {
        "Cookie": ck,
        "Accept": "application/json, text/plain, */*",
        "Referer": host + "/console/usage",
        "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"),
    }
    try:
        raw = http_get(host + MINIMAX_CREDIT_PATH, headers, timeout=15)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "error": "登录态失效，请在浏览器重新登录 platform.minimax.cn"}
        return {"ok": False, "error": "HTTP %d" % e.code}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    try:
        data = json.loads(raw.decode("utf-8", "ignore"))
    except Exception:
        return {"ok": False, "error": "接口返回非 JSON"}
    base = data.get("base_resp") or {}
    if base.get("status_code") not in (None, 0):
        return {"ok": False, "error": "%s" % (base.get("status_msg") or "接口报错")}

    def _i(v):
        try:
            return int(float(v))
        except Exception:
            return None

    pkgs = data.get("credit_packages_details") or []
    buckets = ((data.get("balance_breakdown") or {}).get("buckets")) or []
    total = _i(data.get("total_credits"))
    used = _i(data.get("used_credits"))
    rem = _i(data.get("remaining_credits"))
    bucket_sum = sum(_i(b.get("balance")) or 0 for b in buckets)
    pkg_rem = sum(_i(p.get("remains_count")) or 0 for p in pkgs)
    if bucket_sum:
        rem = bucket_sum
    elif pkg_rem:
        rem = pkg_rem
    times = [_i(p.get("expiration_time")) for p in pkgs if _i(p.get("expiration_time"))]
    times += [_i(b.get("expire_time_ms")) for b in buckets if _i(b.get("expire_time_ms"))]
    # source 3 = 赠送积分；其余(1 订阅/2 充值)分开统计
    gift = sum(_i(b.get("balance")) or 0 for b in buckets if _i(b.get("source")) == 3)
    paid = sum(_i(b.get("balance")) or 0 for b in buckets if _i(b.get("source")) in (1, 2))
    return {"ok": True, "remaining": rem, "total": total, "used": used,
            "gift": gift, "paid": paid, "expire": min(times) if times else None,
            "packages": len(pkgs), "source": src}

POINTS_KEYS = ("point", "credit", "coin", "score", "integral", "balance", "bonus",
               "amount", "cash", "money", "wallet", "积分", "点数", "余额", "金额")

# 账单/消费流水字段不是积分。不加过滤时 /account/amount 的 consume_cash 会被误认成积分，
# 导致菜单栏和详情里显示一串假的「积分 0」。
BILLING_KEYS = ("consume_cash", "consume_token", "invoice_amount", "charge_amount",
                "reload_time", "cash_after_voucher")


def _extract_points(text: str) -> list:
    """Recursively find numeric values under points-like keys."""
    text = text.strip()
    if text.startswith("{"):
        try:
            return _walk_points(json.loads(text))
        except Exception:
            pass
    # fallback: regex for 「积分」-ish patterns
    found = []
    for m in re.finditer(r'(?:积分|points?|credits?|coins?|score|balance)s?[\s:：=]+"?([\d,.]+)"?', text, re.I):
        try:
            found.append(float(m.group(1).replace(",", "")))
        except Exception:
            pass
    return found or []


def _walk_points(obj, keys=POINTS_KEYS):
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if any(t in kl for t in BILLING_KEYS):
                continue
            if any(t in kl for t in keys):
                out.append((str(k), _num(v)))
            else:
                out.extend(_walk_points(v, keys))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_walk_points(item, keys))
    return out


# ---------------------------------------------------------------- snapshot model
def build_snapshot(cfg: dict) -> dict:
    snap = {"fetchedAt": time.time(), "providers": {}}
    threads = []
    results = {}

    def worker(key, fn):
        try:
            results[key] = fn()
        except Exception as e:
            results[key] = {"ok": False, "error": "%s" % e}

    if cfg["deepseek"].get("enabled"):
        k = cfg["deepseek"].get("apiKey") or os.environ.get("DEEPSEEK_API_KEY", "")
        if k:
            threads.append(("deepseek", lambda: fetch_deepseek(k)))
        else:
            results["deepseek"] = {"ok": False, "error": "未配置 DeepSeek API Key"}
    if cfg["bailian"].get("enabled"):
        threads.append(("bailian", lambda: fetch_bailian(cfg["bailian"])))
    mx = cfg["minimax"]
    mk = mx.get("apiKey") or os.environ.get("MINIMAX_CN_API_KEY") or os.environ.get("MINIMAX_API_KEY", "")
    mregion = mx.get("region", "cn")
    if not mk:
        mc = mmx_config()
        mk = mc.get("api_key", "") or mk
        mregion = mc.get("region", mregion) or mregion
    if cfg["minimax"].get("enabled"):
        if mk:
            threads.append(("minimax", lambda: fetch_minimax_plan(mx, mk, mregion)))
        else:
            results["minimax"] = {"ok": False, "error": "未配置 MiniMax API Key（可自动读取 ~/.mmx 配置）"}
    if cfg["points"].get("enabled"):
        pm = dict(cfg["points"])
        # 积分余额(赠送/订阅积分)走控制台登录态接口，与 Key 探测并行跑
        threads.append(("credit", lambda: fetch_minimax_credit(mregion, pm.get("cookie", ""))))
        if pm.get("mode") == "auto":
            threads.append(("points", lambda: fetch_points_auto(mk, mregion, pm.get("cookie", ""))))
        else:
            threads.append(("points", lambda: fetch_points(pm)))

    ts = [threading.Thread(target=worker, args=(k, fn), daemon=True) for k, fn in threads]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=40)
    cred = results.pop("credit", None)
    if isinstance(cred, dict):
        mxres = results.get("minimax")
        if isinstance(mxres, dict):
            mxres["credit"] = cred
        else:
            results["minimax_credit"] = cred
    snap["providers"] = results
    return snap


# ---------------------------------------------------------------- formatting
def fmt_money(v, currency="CNY"):
    if v is None:
        return "—"
    sym = "¥" if currency in ("CNY", "RMB") else (currency + " ")
    return "%s%.2f" % (sym, v)


def fmt_int(v):
    if v is None:
        return "—"
    try:
        return "{:,}".format(int(round(float(v))))
    except Exception:
        return str(v)


def fmt_date(ts):
    if ts is None:
        return ""
    try:
        v = float(ts)
        if v > 1e12:
            v /= 1000.0
        return datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d")
    except Exception:
        return ""

def fmt_dt(iso):
    if not iso:
        return ""
    try:
        dt = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%m-%d %H:%M")
    except Exception:
        return str(iso)


def fmt_until(ts):
    """把重置时间戳(秒/毫秒 epoch 或 ISO 字符串)转成「x天后重置」"""
    if ts is None or ts == "":
        return ""
    t = None
    try:
        v = float(ts)
        if v > 1e12:
            v /= 1000.0
        t = datetime.datetime.fromtimestamp(v)
    except Exception:
        try:
            d = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            t = d.astimezone().replace(tzinfo=None)
        except Exception:
            return ""
    delta = (t - datetime.datetime.now()).total_seconds()
    if delta <= 0:
        return "即将重置"
    days, rem = divmod(int(delta), 86400)
    h = rem // 3600
    m = (rem % 3600) // 60
    if days > 0:
        return "%d天%d小时后重置" % (days, h)
    if h > 0:
        return "%d小时%d分后重置" % (h, m)
    return "%d分后重置" % max(1, m)


def fmt_dur(millis):
    """毫秒倒计时(MiniMax remains_time) -> 「x天x小时后重置」"""
    try:
        s = int(float(millis)) // 1000
    except Exception:
        return ""
    if s <= 0:
        return "即将重置"
    d, r = divmod(s, 86400)
    h = r // 3600
    m = (r % 3600) // 60
    if d > 0:
        return "%d天%d小时后重置" % (d, h)
    if h > 0:
        return "%d小时%d分后重置" % (h, m)
    return "%d分后重置" % max(1, m)


def fmt_remains(seconds):
    if seconds is None:
        return ""
    try:
        s = int(float(seconds))
    except Exception:
        return ""
    if s <= 0:
        return "已重置"
    h, m = divmod(s // 60, 60)
    if h > 0:
        return "%dh%02dm" % (h, m)
    return "%dm" % max(1, m)


def bar_text(pct, width=10):
    if pct is None:
        return "░" * width + " --"
    p = max(0, min(100, pct))
    filled = int(round(p / 100 * width))
    return "█" * filled + "░" * (width - filled) + " %3d%%" % p


def color_for_pct(pct):
    if pct is None:
        return NSColor.systemGrayColor()
    if pct >= 60:
        return NSColor.systemGreenColor()
    if pct >= 30:
        return NSColor.systemOrangeColor()
    return NSColor.systemRedColor()


def summary_text(snap: dict) -> str:
    parts = []
    p = snap.get("providers", {})
    ds = p.get("deepseek")
    if ds and ds.get("ok"):
        try:
            _v = float(ds.get("total"))
            parts.append("\u00a5%d" % int(_v) if _v >= 10 else "\u00a5%.1f" % _v)
        except Exception:
            parts.append("--")
    bl = p.get("bailian")
    if bl and bl.get("ok"):
        if bl.get("source") == "console":
            wins = bl.get("windows") or []
            pcv = wins[0].get("percentRaw") if wins else None
            if pcv is None and wins:
                pcv = wins[0].get("percent")
            parts.append("百剩%d" % round(100 - pcv) if pcv is not None else "百--")
        elif bl.get("source") == "token-plan":
            v = bl.get("per1WeekPercentage")
            if v is None:
                v = bl.get("per5HourPercentage")
            if v is not None:
                parts.append("百%d" % v)
            else:
                parts.append("百--")
        else:
            w = bl.get("perWeek") or bl.get("per5Hour") or {}
            v = (w or {}).get("percentage")
            parts.append("百%d" % v if v is not None else "百--")
    mx = p.get("minimax")
    if mx and mx.get("ok"):
        rows = mx.get("rows") or []
        if rows:
            v = rows[0].get("remainPercent")   # 5 小时窗口剩余
            w = rows[0].get("weeklyPercent")   # 周额度剩余（图片/视频只扣这个）
            seg = "MM%d" % v if v is not None else "MM--"
            if w is not None:
                seg += "·W%d" % w
            parts.append(seg)
        else:
            parts.append("MM--")
        cr_s = mx.get("credit") or {}
        if isinstance(cr_s, dict) and cr_s.get("ok") and cr_s.get("remaining") is not None:
            r_s = cr_s["remaining"]
            parts.append("积分" + ("%.1fk" % (r_s / 1000.0) if r_s >= 10000 else str(int(r_s))))
    pts = p.get("points")
    mx_credit_ok = isinstance(p.get("minimax"), dict) and bool(
        (p["minimax"].get("credit") or {}).get("ok"))
    if pts and pts.get("ok") and not mx_credit_ok:
        vals = pts.get("value") or []
        pick = None
        for item in vals:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                k, v = item
                if v is not None and ("credit" in str(k).lower() or "point" in str(k).lower() or "积分" in str(k)):
                    pick = v
                    break
        if pick is None:
            for item in vals:
                if isinstance(item, (list, tuple)) and len(item) == 2 and item[1] is not None:
                    pick = item[1]
                    break
        if pick not in (None, 0, 0.0):
            parts.append("积分%g" % pick)
    if not parts:
        return APP_TITLE
    return "\u00b7".join(parts)


# ---------------------------------------------------------------- UI helpers
def make_menu_item(title, action=None, key="", enabled=True, attributed=None):
    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
    item.setEnabled_(enabled)
    if attributed is not None:
        item.setAttributedTitle_(attributed)
    item.setTarget_(None)  # responder chain -> app delegate
    return item


def attr_text(parts):
    """parts: list of (text, font, color)"""
    from Foundation import NSMutableAttributedString
    from AppKit import NSFontAttributeName, NSForegroundColorAttributeName
    s = NSMutableAttributedString.alloc().init()
    for text, font, color in parts:
        attrs = {}
        if font is not None:
            attrs[NSFontAttributeName] = font
        if color is not None:
            attrs[NSForegroundColorAttributeName] = color
        s.appendAttributedString_(
            NSMutableAttributedString.alloc().initWithString_attributes_(text, attrs)
        )
    return s


def mono_font(size=12.0, bold=False):
    return NSFont.monospacedDigitSystemFontOfSize_weight_(size, 9 if bold else 5)


def ui_font(size=13.0, bold=False):
    return NSFont.systemFontOfSize_weight_(size, 9 if bold else 5)


class AppDelegate(NSObject):
    def init(self):
        self = objc.super(AppDelegate, self).init()
        if self is None:
            return None
        self.status_item = None
        self.menu = None
        self.cfg = load_config()
        self.snapshot = load_snapshot() or {}
        self.timer = None
        self.lock = threading.Lock()
        self.settings_panel = None
        self.bailian_login_pending = False
        self.bailian_proc = None
        return self

    # ---------------- lifecycle
    def applicationDidFinishLaunching_(self, notification):
        try:
            self._enforce_single_instance()
            bar = NSStatusBar.systemStatusBar()
            self.status_item = bar.statusItemWithLength_(-1)  # variable
            self.status_item.button().setFont_(mono_font(11.5))
            self.apply_ui()
            self.refresh()
            self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                float(self.cfg.get("refreshMinutes", 5)) * 60.0,
                self, "tick:", None, True)
            NSRunLoop.mainRunLoop().addTimer_forMode_(self.timer, NSRunLoopCommonModes)
            log("started, refresh=%s min" % self.cfg.get("refreshMinutes", 5))
        except Exception as e:
            import traceback
            log("init error: %s\n%s" % (e, traceback.format_exc()))
            raise

    def applicationWillTerminate_(self, notification):
        log("quit")

    def _enforce_single_instance(self):
        """已有同 bundle 实例在跑时退出，避免菜单栏出现多个图标"""
        from AppKit import NSRunningApplication, NSWorkspace
        me = NSRunningApplication.runningApplicationWithProcessIdentifier_(os.getpid())
        if not me or not me.bundleURL():
            return
        url = me.bundleURL().path()
        for app in NSWorkspace.sharedWorkspace().runningApplications():
            try:
                if app.processIdentifier() == me.processIdentifier():
                    continue
                if app.bundleURL() and app.bundleURL().path() == url:
                    log("duplicate instance detected, exiting")
                    NSApp.terminate_(self)
                    return
            except Exception:
                pass

    def applicationShouldHandleReopen_hasVisibleWindows_(self, sender, flag):
        """双击已运行实例(或从访达再次打开)时直接弹出菜单"""
        try:
            if self.status_item:
                self.status_item.button().performClick_(None)
        except BaseException as e:
            log("reopen error: %s" % e)
        return True

    # tick selector
    def tick_(self, timer):
        self.refresh()

    # ---------------- refresh
    def refresh(self):
        def do_fetch():
            snap = build_snapshot(self.cfg)
            with self.lock:
                old = dict(self.snapshot or {})
                old.update(snap)
                old["fetchedAt"] = time.time()
                self.snapshot = old
            save_snapshot(old)
            NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: self.apply_ui())

        threading.Thread(target=do_fetch, daemon=True).start()

    # ---------------- menu build
    def apply_ui(self):
        try:
            self._apply_ui_inner()
        except Exception as e:
            import traceback
            log("apply_ui error: %s\n%s" % (e, traceback.format_exc()))
            try:
                m = NSMenu.alloc().init()
                m.addItem_(make_menu_item("额度条出错 → 查看 ~/Library/Application Support/AIQuotaBar/quota.log"))
                if self.status_item:
                    self.status_item.setMenu_(m)
                    self.set_bar_display("额度条⚠")
            except Exception:
                pass

    def set_bar_display(self, summary):
        """按 display.mode 渲染菜单栏条目: text=文字 icon=仅图标 iconText=图标+文字"""
        mode = (self.cfg.get("display") or {}).get("mode", "text")
        btn = self.status_item.button()
        if mode in ("icon", "iconText"):
            try:
                img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                    "gauge.with.dots.needle.50percent", "AI额度")
                btn.setImage_(img)
            except Exception:
                pass
        else:
            btn.setImage_(None)
        btn.setTitle_("" if mode == "icon" else (summary or ""))

    def _apply_ui_inner(self):
        snap = self.snapshot or {}
        updated = snap.get("fetchedAt")
        p = snap.get("providers", {})

        menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)

        def sec(title, bold=True):
            menu.addItem_(make_menu_item(title, attributed=attr_text(
                [(title, ui_font(12.5, bold=True), NSColor.secondaryLabelColor())])))

        def kv(left, right, color=None, left_font=None):
            menu.addItem_(make_menu_item("", attributed=attr_text(
                [(left, left_font or ui_font(13.0), NSColor.labelColor()),
                 ("   " + right, mono_font(12.0), color or NSColor.labelColor())])))

        # DeepSeek
        ds = p.get("deepseek")
        sec("DeepSeek 余额")
        if ds is None:
            kv("未启用", "")
        elif not ds.get("ok"):
            kv("查询失败", ds.get("error", "?")[:40], NSColor.systemRedColor())
        else:
            total = fmt_money(ds.get("total"), ds.get("currency", "CNY"))
            kv("总余额", total, color_for_pct(100 if ds.get("is_available", True) else 0))
            kv("充值/赠送", "%s / %s" % (
                fmt_money(ds.get("topped_up"), "CNY") if ds.get("topped_up") is not None else "—",
                fmt_money(ds.get("granted"), "CNY") if ds.get("granted") is not None else "—"))
        menu.addItem_(NSMenuItem.separatorItem())

        # Bailian
        bl = p.get("bailian")
        sec("百炼 Token Plan")
        if bl is None:
            kv("未启用", "")
        elif self.bailian_login_pending:
            kv("登录中", "请在浏览器完成阿里云授权…", NSColor.systemBlueColor())
        elif not bl.get("ok"):
            kv("查询失败", bl.get("error", "?")[:40], NSColor.systemRedColor())
            kv("提示", "点下方「重新登录百炼」一键授权", NSColor.systemOrangeColor())
        elif bl.get("source") == "console":
            for w in (bl.get("windows") or []):
                pc = w.get("percent")
                pcv = w.get("percentRaw")
                if pcv is None:
                    pcv = pc
                if pcv is None:
                    txt = "不限/—"
                else:
                    used_txt = ("%.1f%%" % pcv) if pcv < 10 else ("%d%%" % round(pcv))
                    rem = 100.0 - pcv
                    rem_txt = ("%.1f%%" % rem) if rem < 10 else ("%d%%" % round(rem))
                    txt = "已用 %s · 剩 %s" % (used_txt, rem_txt)
                rt = fmt_until(w.get("resetTime"))
                if rt and pcv is not None:
                    txt += " · " + rt
                kv(w.get("label", "额度"), txt,
                   color_for_pct(100 - pcv) if pcv is not None else None)
            tail = []
            if bl.get("spec"):
                tail.append(str(bl["spec"]))
            if bl.get("remainingDays") is not None:
                tail.append("剩 %s 天" % bl["remainingDays"])
            if tail:
                kv("订阅", " · ".join(tail), NSColor.secondaryLabelColor())
        elif bl.get("source") == "token-plan":
            v5 = bl.get("per5HourPercentage")
            vw = bl.get("per1WeekPercentage")
            s5 = "已用 %d%% · 剩 %d%%" % (v5, 100 - v5) if v5 is not None else "不限/—"
            r5 = fmt_until(bl.get("per5HourResetTime"))
            if r5 and v5 is not None:
                s5 += " · " + r5
            sw = "已用 %d%% · 剩 %d%%" % (vw, 100 - vw) if vw is not None else "不限/—"
            rw = fmt_until(bl.get("per1WeekResetTime"))
            if rw and vw is not None:
                sw += " · " + rw
            kv("5小时", s5, color_for_pct(100 - v5) if v5 is not None else None)
            kv("7天  ", sw, color_for_pct(100 - vw) if vw is not None else None)
        else:
            def row(name, w):
                if not w:
                    kv(name, "—")
                    return
                u = w.get("used"); t = w.get("total"); pc = w.get("percentage")
                if u is not None and t is not None:
                    kv(name, "%s / %s · %d%%" % (_ic(u), _ic(t), pc or 0), color_for_pct(100 - (pc or 0)))
                else:
                    kv(name, ("%d%%" % pc) if pc is not None else "—", color_for_pct(100 - pc) if pc is not None else None)
            row("5小时", bl.get("per5Hour"))
            row("1周  ", bl.get("perWeek"))
            row("月额  ", bl.get("perBillMonth"))
        menu.addItem_(NSMenuItem.separatorItem())

        # MiniMax
        mx = p.get("minimax")
        sec("MiniMax Token Plan")
        if mx is None:
            kv("未启用", "")
        elif not mx.get("ok"):
            kv("查询失败", mx.get("error", "?")[:40], NSColor.systemRedColor())
        else:
            rows = mx.get("rows") or []
            if not rows:
                kv("无套餐数据", "可能未订阅 Token Plan")

            def mx_quota(label, pct, tail):
                menu.addItem_(make_menu_item("", attributed=attr_text([
                    ("   " + label + " ", ui_font(12.5), NSColor.secondaryLabelColor()),
                    (bar_text(pct), mono_font(11.5), color_for_pct(pct)),
                    (("  " + tail) if tail else "", mono_font(11.0), NSColor.secondaryLabelColor()),
                ])))

            for r in rows:
                rp = r.get("remainPercent")      # 5 小时窗口剩余
                wp = r.get("weeklyPercent")      # 周额度剩余（图片/视频只扣这个）
                name = r.get("model", "?")
                plan = mx.get("plan")
                title = name + ("  ·  " + plan if plan else "")
                head = NSMenuItem.alloc().init()
                head.setAttributedTitle_(attr_text([
                    (title, ui_font(13.0, True), NSColor.labelColor()),
                ]))
                menu.addItem_(head)
                iend = fmt_until(r.get("intervalEnd")) or fmt_dur(r.get("remainsTime"))
                mx_quota("5 小时", rp, iend)
                mx_quota("本周　", wp, fmt_until(r.get("weeklyEnd")))
            cr = mx.get("credit") or {}
            if not isinstance(cr, dict):
                cr = {}
            if cr.get("ok"):
                rem_c = cr.get("remaining")
                tot_c = cr.get("total")
                pct_c = int(round(rem_c * 100.0 / tot_c)) if (rem_c is not None and tot_c) else None
                tail_c = []
                if rem_c is not None and tot_c:
                    tail_c.append("%s / %s" % (fmt_int(rem_c), fmt_int(tot_c)))
                elif rem_c is not None:
                    tail_c.append(fmt_int(rem_c))
                if cr.get("expire"):
                    tail_c.append("%s 到期" % fmt_date(cr.get("expire")))
                menu.addItem_(make_menu_item("", attributed=attr_text([
                    ("   积分　", ui_font(12.5), NSColor.secondaryLabelColor()),
                    (bar_text(pct_c), mono_font(11.5),
                     color_for_pct(pct_c) if pct_c is not None else NSColor.labelColor()),
                    ("  " + " · ".join(tail_c), mono_font(11.0), NSColor.secondaryLabelColor()),
                ])))
            elif cr.get("error"):
                kv("积分", cr.get("error")[:40], NSColor.systemOrangeColor())
            if rows:
                menu.addItem_(make_menu_item("", attributed=attr_text([
                    ("   图片/视频只扣周额度，5 小时窗口只算文本与 agent",
                     ui_font(11.0), NSColor.tertiaryLabelColor()),
                ])))
        menu.addItem_(NSMenuItem.separatorItem())

        # footer
        if updated:
            ago = time.time() - float(updated)
            kv("更新于", "%s · %gs前" % (time.strftime("%H:%M:%S", time.localtime(updated)), int(ago)),
               left_font=ui_font(11.5))
        else:
            kv("更新于", "尚未获取", left_font=ui_font(11.5))
        menu.addItem_(NSMenuItem.separatorItem())

        r = make_menu_item("立即刷新", "refreshClicked:", "r")
        menu.addItem_(r)
        menu.addItem_(make_menu_item("打开 DeepSeek 控制台", "openDeepSeek:"))
        menu.addItem_(make_menu_item("打开百炼 Token Plan 页面", "openBailian:"))
        menu.addItem_(make_menu_item("重新登录百炼 (bl 授权)", "reloginBailian:"))
        menu.addItem_(make_menu_item("打开 MiniMax 用量页", "openMiniMax:"))
        menu.addItem_(NSMenuItem.separatorItem())
        menu.addItem_(make_menu_item("设置…", "settingsClicked:", ","))
        menu.addItem_(make_menu_item("退出", "quitClicked:", "q"))

        self.menu = menu
        self.status_item.setMenu_(menu)
        self.set_bar_display(summary_text(snap))

    # ---------------- actions
    def refreshClicked_(self, sender):
        self.refresh()

    def reloginBailian_(self, sender):
        try:
            proc = self.bailian_proc
            if proc is not None and proc.poll() is None:
                log("bailian relogin already running")
                return
            bl = find_bl_path()
            if not bl:
                self.show_alert("未找到 bl CLI，请先安装 bailian-cli")
                return
            self.bailian_login_pending = True
            self.apply_ui()
            log("bailian relogin started via %s" % bl)
            env = {
                "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
                "HOME": os.environ.get("HOME", ""),
                "LANG": "zh_CN.UTF-8",
                "NO_COLOR": "1",
            }

            def worker():
                lines = []
                p = None
                try:
                    p = subprocess.Popen([bl, "auth", "login", "--console"],
                                         stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT,
                                         text=True, env=env)
                    self.bailian_proc = p

                    def watchdog():
                        try:
                            if p.poll() is None:
                                p.kill()
                                log("bailian relogin watchdog kill")
                        except Exception:
                            pass
                    wt = threading.Timer(600, watchdog)
                    wt.daemon = True
                    wt.start()
                    opened = False
                    for ln in p.stdout:
                        ln = ln.rstrip()
                        if ln:
                            lines.append(ln)
                        if not opened:
                            m = re.search(r"https?://\S+", ln)
                            if m:
                                opened = True
                                url = m.group(0)
                                NSOperationQueue.mainQueue().addOperationWithBlock_(
                                    lambda: self.open_url(url))
                    rc = p.wait()
                    wt.cancel()
                    log("bailian relogin finished rc=%s tail=%s" % (rc, " | ".join(lines[-2:])[:160]))
                except BaseException as e:
                    log("bailian relogin error: %s" % e)
                finally:
                    self.bailian_proc = None
                    self.bailian_login_pending = False
                    NSOperationQueue.mainQueue().addOperationWithBlock_(
                        lambda: (self.apply_ui(), self.refresh()))

            threading.Thread(target=worker, daemon=True).start()
        except BaseException as e:
            self.bailian_login_pending = False
            log("reloginBailian error: %s" % e)

    def openDeepSeek_(self, sender):
        self.open_url(WEB["deepseek"])

    def openBailian_(self, sender):
        self.open_url(WEB["bailian"])

    def openMiniMax_(self, sender):
        self.open_url(WEB["minimax"])

    def open_url(self, url):
        NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(url))

    def quitClicked_(self, sender):
        NSApp.terminate_(self)

    # ---------------- settings
    def settingsClicked_(self, sender):
        try:
            if self.settings_panel and self.settings_panel.isVisible():
                self.settings_panel.makeKeyAndOrderFront_(self)
                return
            self.build_settings_panel()
            panel = self.settings_panel
            # 后台代理应用需要临时切换为普通应用才能拿到激活权
            NSApp.setActivationPolicy_(0)
            NSApp.activateIgnoringOtherApps_(True)
            panel.center()
            panel.setLevel_(NSFloatingWindowLevel)
            panel.makeKeyAndOrderFront_(self)
            log("settings window shown")
        except BaseException as e:
            import traceback
            log("settings error: %s\n%s" % (e, traceback.format_exc()))
            try:
                self.show_alert("设置窗口打开失败:\n%s\n详见 quota.log" % e)
            except BaseException:
                pass

    def build_settings_panel(self):
        cfg = self.cfg
        panel = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            ((0, 0), (560, 660)), 15, 2, False)
        panel.setTitle_("额度条 - 设置")
        panel.setReleasedWhenClosed_(False)
        cv = panel.contentView()

        grid = NSGridView.gridViewWithNumberOfColumns_rows_(2, 0)
        grid.setColumnSpacing_(10)
        grid.setRowSpacing_(10)
        rows = []
        fields = {}

        def add_row(row_items):
            grid.addRowWithViews_(row_items)
            rows.append(row_items)

        add_row([self.make_label("DeepSeek API Key"), self.make_field(fields, "deepseek_key", cfg["deepseek"].get("apiKey", ""), secure=True)])
        add_row([self.make_label("DeepSeek 开启"), self.make_check(fields, "deepseek_on", bool(cfg["deepseek"].get("enabled", True)))])

        add_row([self.make_label("百炼 用量来源"), self.make_popup(fields, "bailian_source",
                  [("auto", "自动 (token-plan → coding-plan)"), ("token-plan", "Token Plan (个人版)"),
                   ("coding-plan", "Coding Plan")], cfg["bailian"].get("source", "auto"))])
        add_row([self.make_label("百炼 控制台站点"), self.make_popup(fields, "bailian_site",
                  [("domestic", "国内 (bailian.console.aliyun.com)"), ("international", "国际")],
                  cfg["bailian"].get("consoleSite", "domestic"))])
        add_row([self.make_label("百炼 开启"), self.make_check(fields, "bailian_on", bool(cfg["bailian"].get("enabled", True)))])

        add_row([self.make_label("MiniMax API Key"), self.make_field(fields, "minimax_key", cfg["minimax"].get("apiKey", ""), secure=True)])
        add_row([self.make_label("MiniMax 区域"), self.make_popup(fields, "minimax_region",
                  [("cn", "国内 api.minimaxi.com"), ("global", "国际 api.minimax.io")],
                  cfg["minimax"].get("region", "cn"))])
        add_row([self.make_label("MiniMax 开启"), self.make_check(fields, "minimax_on", bool(cfg["minimax"].get("enabled", True)))])

        add_row([self.make_label("积分 模式"), self.make_popup(fields, "points_mode",
                  [("auto", "自动(开放平台隐藏接口)"), ("off", "关闭"),
                   ("cookie", "URL + Cookie"), ("command", "自定义命令")],
                  cfg["points"].get("mode", "auto"))])
        add_row([self.make_label("积分 开启"), self.make_check(fields, "points_on", bool(cfg["points"].get("enabled", False)))])
        add_row([self.make_label("积分 URL"), self.make_field(fields, "points_url", cfg["points"].get("url", ""))])
        add_row([self.make_label("积分 Cookie"), self.make_field(fields, "points_cookie", cfg["points"].get("cookie", ""), secure=True)])
        add_row([self.make_label("积分 命令"), self.make_field(fields, "points_command", cfg["points"].get("command", ""))])

        add_row([self.make_label("菜单栏显示"), self.make_popup(fields, "display_mode",
                  [("text", "文字摘要"), ("icon", "仅图标(防刘海遮挡)"), ("iconText", "图标+文字")],
                  cfg.get("display", {}).get("mode", "text"))])
        add_row([self.make_label("刷新间隔(分钟)"), self.make_field(fields, "refresh_min", str(cfg.get("refreshMinutes", 5)))])

        note = self.make_label("提示：百炼需先执行 bl auth login --console 登录控制台一次（浏览器授权）。\nMiniMax Key 留空时自动读取 ~/.mmx/config.json。", size=11.0)
        note.setTextColor_(NSColor.secondaryLabelColor())

        save_btn = NSButton.buttonWithTitle_target_action_("保存", self, "saveSettings:")
        cancel_btn = NSButton.buttonWithTitle_target_action_("取消", self, "cancelSettings:")

        stack = NSStackView.alloc().init()
        stack.setOrientation_(0)  # vertical
        stack.setAlignment_(0)    # leading
        stack.setSpacing_(10)
        stack.addArrangedSubview_(grid)
        stack.addArrangedSubview_(note)
        stack.addArrangedSubview_(save_btn)
        stack.addArrangedSubview_(cancel_btn)
        cv.addSubview_(stack)
        stack.setTranslatesAutoresizingMaskIntoConstraints_(False)
        cnts = [
            stack.leadingAnchor().constraintEqualToAnchor_constant_(cv.leadingAnchor(), 16),
            stack.trailingAnchor().constraintEqualToAnchor_constant_(cv.trailingAnchor(), -16),
            stack.topAnchor().constraintEqualToAnchor_constant_(cv.topAnchor(), 16),
        ]
        NSLayoutConstraint.activateConstraints_(cnts)

        self.settings_panel = panel
        self.settings_fields = fields

    def make_label(self, text, size=13.0):
        l = NSTextField.labelWithString_(text)
        l.setFont_(ui_font(size))
        return l

    def make_field(self, fields, key, value, secure=False):
        if secure:
            f = NSSecureTextField.alloc().initWithFrame_(((0, 0), (300, 24)))
        else:
            f = NSTextField.alloc().initWithFrame_(((0, 0), (300, 24)))
        f.setStringValue_(value or "")
        f.setFont_(ui_font(13.0))
        f.setBezeled_(True)
        fields[key] = f
        return f

    def make_popup(self, fields, key, options, current):
        from AppKit import NSPopUpButton
        pb = NSPopUpButton.alloc().initWithFrame_(((0, 0), (280, 26)))
        idx = 0
        for i, (val, title) in enumerate(options):
            pb.addItemWithTitle_(title)
            if val == current:
                idx = i
        pb.selectItemAtIndex_(idx)
        fields[key] = pb
        fields[key + "_opts"] = options
        return pb

    def make_check(self, fields, key, state):
        from AppKit import NSButtonTypeSwitch
        c = NSButton.alloc().initWithFrame_(((0, 0), (24, 24)))
        c.setButtonType_(NSButtonTypeSwitch)
        c.setState_(1 if state else 0)
        fields[key] = c
        return c

    def saveSettings_(self, sender):
        try:
            self._save_settings_inner(sender)
        except BaseException as e:
            import traceback
            log("saveSettings error: %s\n%s" % (e, traceback.format_exc()))
            try:
                self.show_alert("保存设置出错:\n%s" % e)
            except BaseException:
                pass

    def _save_settings_inner(self, sender):
        f = self.settings_fields
        def popup_val(key):
            pb = f[key]
            opts = f[key + "_opts"]
            return opts[pb.indexOfSelectedItem()][0]

        try:
            rm = int(f["refresh_min"].stringValue())
            if rm < 1 or rm > 1440:
                raise ValueError("1-1440")
        except Exception:
            self.show_alert("刷新间隔需为 1-1440 的整数")
            return

        cfg = load_config()
        cfg["refreshMinutes"] = rm
        cfg["deepseek"] = {"enabled": bool(f["deepseek_on"].state()), "apiKey": f["deepseek_key"].stringValue().strip()}
        cfg["bailian"] = {"enabled": bool(f["bailian_on"].state()),
                          "source": popup_val("bailian_source"),
                          "consoleSite": popup_val("bailian_site")}
        cfg["minimax"] = {"enabled": bool(f["minimax_on"].state()),
                          "apiKey": f["minimax_key"].stringValue().strip(),
                          "region": popup_val("minimax_region")}
        cfg["display"] = {"mode": popup_val("display_mode")}
        cfg["points"] = {"enabled": bool(f["points_on"].state()),
                         "mode": popup_val("points_mode"),
                         "url": f["points_url"].stringValue().strip(),
                         "cookie": f["points_cookie"].stringValue().strip(),
                         "command": f["points_command"].stringValue().strip()}
        save_config(cfg)
        self.cfg = load_config()
        if self.timer:
            self.timer.invalidate()
            self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                float(self.cfg.get("refreshMinutes", 5)) * 60.0, self, "tick:", None, True)
            NSRunLoop.mainRunLoop().addTimer_forMode_(self.timer, NSRunLoopCommonModes)
        if self.settings_panel:
            self.settings_panel.orderOut_(self)
        NSApp.setActivationPolicy_(2)
        self.refresh()
        log("settings saved")

    def cancelSettings_(self, sender):
        try:
            if self.settings_panel:
                self.settings_panel.orderOut_(self)
            NSApp.setActivationPolicy_(2)
        except BaseException as e:
            log("cancelSettings error: %s" % e)

    def show_alert(self, msg):
        NSApp.activateIgnoringOtherApps_(True)
        panel = NSAlert.alloc().init()
        panel.setMessageText_(msg)
        panel.runModal()


def _ic(v):
    if v is None:
        return "—"
    if isinstance(v, float) and v == int(v):
        return "%d" % int(v)
    return "%g" % v


def selftest():
    """GUI 环境诊断: 打印 bundle 与 WindowServer 状态"""
    from Foundation import NSBundle
    print("bundle:", NSBundle.mainBundle().bundlePath(), flush=True)
    try:
        import Quartz
        print("CGMainDisplayID:", Quartz.CGMainDisplayID(), flush=True)
    except Exception as e:
        print("Quartz unavailable:", e, flush=True)
    try:
        from AppKit import NSApplication
        app = NSApplication.sharedApplication()
        print("NSApplication OK:", bool(app), flush=True)
    except BaseException as e:
        print("NSApplication FAILED:", repr(e), flush=True)
    print("selftest done", flush=True)
    return 0


def main():
    if "--check" in sys.argv:
        # 命令行自检: 读取配置并抓取一次数据(JSON 输出)
        cfg = load_config()
        snap = build_snapshot(cfg)
        print(json.dumps(snap, ensure_ascii=False, indent=1, default=str))
        return 0
    if "--selftest" in sys.argv:
        return selftest()

    app = NSApplication.sharedApplication()
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    app.setActivationPolicy_(2)  # accessory
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
