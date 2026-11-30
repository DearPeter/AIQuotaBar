#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从本机 Chrome 的 Cookies 库导出 MiniMax 控制台会话，写入 AIQuotaBar 配置。
需要在有「完全磁盘访问」的终端里运行（Terminal/iTerm 默认可以）。"""
import hashlib, json, os, shutil, sqlite3, subprocess, sys, tempfile

ROOT = os.path.expanduser('~/Library/Application Support/Google/Chrome')
CFG = os.path.expanduser('~/Library/Application Support/AIQuotaBar/config.json')

def keychain():
    p = subprocess.run(['security', 'find-generic-password', '-w', '-s', 'Chrome Safe Storage', '-a', 'Chrome'],
                       capture_output=True, text=True)
    return p.stdout.strip().encode()

def dec(enc, key):
    d = enc[3:]
    p = subprocess.run(['openssl', 'enc', '-aes-128-cbc', '-d', '-K', key.hex(),
                        '-iv', (' ' * 16).encode().hex(), '-nopad'], input=d, capture_output=True)
    out = p.stdout
    if out and 1 <= out[-1] <= 16:
        out = out[:-out[-1]]
    if len(out) > 32 and any(c < 32 or c > 126 for c in out[:32]):
        out = out[32:]
    return out.decode('utf-8', 'ignore')

def main():
    pw = keychain()
    if not pw:
        print('读不到 Chrome Safe Storage 密钥'); return 1
    key = hashlib.pbkdf2_hmac('sha1', pw, b'saltysalt', 1003, 16)
    profiles = [d for d in os.listdir(ROOT) if d in ('Default', 'Guest Profile') or d.startswith('Profile ')]
    for prof in profiles:
        ck = os.path.join(ROOT, prof, 'Cookies')
        if not os.path.exists(ck):
            continue
        fd, tmp = tempfile.mkstemp(suffix='.db'); os.close(fd)
        try:
            shutil.copy2(ck, tmp)
            con = sqlite3.connect(tmp)
            rows = con.execute("select name,encrypted_value from cookies where name in ('_token','_sid') and host_key like '%minimax%'").fetchall()
            con.close()
        finally:
            os.unlink(tmp)
        vals = {}
        for name, enc in rows:
            v = dec(enc, key)
            if v and len(v) > 8:
                vals.setdefault(name, v)
        if not vals.get('_token'):
            continue
        cookie = '; '.join('%s=%s' % (k, v) for k, v in vals.items())
        cfg = json.load(open(CFG))
        cfg['points']['cookie'] = cookie
        json.dump(cfg, open(CFG, 'w'), ensure_ascii=False, indent=1)
        os.chmod(CFG, 0o600)
        print('已更新 Cookie（来源 %s，长度 %d）' % (prof, len(cookie)))
        print('重启 AIQuotaBar 生效：killall AIQuotaBar && open -a AIQuotaBar')
        return 0
    print('未在 Chrome 中找到 MiniMax 登录 Cookie，请先在 Chrome 登录 platform.minimax.cn')
    return 1

if __name__ == '__main__':
    sys.exit(main())