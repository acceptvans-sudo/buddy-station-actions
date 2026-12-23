#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一键修复长效令牌（本机运行，Windows 优先）
=========================================

解决 GitHub Actions 反复报 `refresh token revoked` 的问题。

为什么会失效
------------
WorkBuddy 服务端对令牌链有约 8～9 天的实际吊销周期（JWT 上写的 30 天
只是名义有效期），而且本机客户端重新登录或自行轮换令牌时，可能只把新令牌
留在进程内存里、没有写回登录态文件 `workbuddy-desktop.info`。
因此常见的「重新导出登录态文件」会拿到旧令牌，写回后依旧失败。

本脚本按以下顺序自动找可用令牌
------------------------------
1. 登录态文件（复用 export_credentials.load_credentials，支持 AES-GCM 信封解密）；
2. 客户端进程内存扫描（Windows，默认 `WorkBuddy-app.exe`），从可读内存中
   提取 JWT，按 `exp - iat >= 29 天` 且 `iss` 含 copilot 识别 refresh_token，
   按签发时间 `iat` 从新到旧排序；
3. 逐个调用官方刷新端点验证，拿到服务端轮换后的新令牌（第一个通过即停止）；
4. 用 GitHub API + libsodium sealed box 把新令牌写回 `WB_REFRESH_TOKEN` Secret；
5. 可选手动触发 workflow 并等待结果确认。

安全约定
--------
· 令牌全程只在内存，绝不落盘、不打印明文、不进日志；
· 终端只输出脱敏指纹（前 6 后 4 + sha256 前 12 位）；
· GitHub 写权限凭据优先取环境变量 GH_TOKEN / GH_PAT，其次 git credential，
  最后 gh auth token；不会打印任何凭据。

用法
----
  python scripts/repair_token.py --check        # 只探测和验证，不写回（最安全）
  python scripts/repair_token.py                # 写回 Secret 并触发验证（默认）
  python scripts/repair_token.py --no-dispatch  # 只写回，不触发 workflow
  python scripts/repair_token.py --repo owner/name
"""

import argparse
import base64
import csv
import ctypes
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import export_credentials as ec  # noqa: E402

REFRESH_URL = "https://copilot.tencent.com/v2/plugin/auth/token/refresh"
DEFAULT_REPO = "acceptvans-sudo/buddy-station-actions"
SECRET_NAME = "WB_REFRESH_TOKEN"

JWT_RE = re.compile(
    rb"eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}")
SCAN_TIMEOUT = 300


def mask(t):
    if not t:
        return "<empty>"
    return "%s...%s (len=%d, sha256=%s)" % (
        t[:6], t[-4:], len(t), hashlib.sha256(t.encode()).hexdigest()[:12])


def jwt_payload(token):
    parts = token.split(".")
    if len(parts) < 2:
        return None
    p = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:
        return None


def is_refresh_jwt(token):
    """refresh_token 特征：有效期 >= 29 天，iss 含 copilot。"""
    d = jwt_payload(token)
    if not isinstance(d, dict):
        return False
    iat, exp = d.get("iat"), d.get("exp")
    if not isinstance(iat, int) or not isinstance(exp, int):
        return False
    return (exp - iat) >= 29 * 86400 and "copilot" in str(d.get("iss", "")).lower()


def fmt_ts(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).astimezone().isoformat(timespec="seconds")


# ----------------------------------------------------------------------------
# 1) 发现候选令牌
# ----------------------------------------------------------------------------

def from_auth_file():
    """从登录态文件取 refresh_token（可能已吊销，也放进候选队列）。"""
    try:
        path, rt, _at, _domain = ec.load_credentials()
    except SystemExit as e:
        print("[文件] 登录态不可用：%s" % str(e).splitlines()[0])
        return []
    except Exception as e:
        print("[文件] 登录态读取异常：%s" % str(e)[:120])
        return []
    print("[文件] %s" % path)
    if not rt:
        print("[文件] 无 refreshToken")
        return []
    d = jwt_payload(rt) or {}
    iat = d.get("iat") or 0
    print("[文件] refresh_token 指纹：%s，签发：%s" % (mask(rt), fmt_ts(iat) if iat else "未知"))
    return [(iat, rt, "登录态文件")]


def _list_pids(names):
    if os.name != "nt":
        return []
    pids = []
    for name in names:
        try:
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq %s" % name, "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=20,
                encoding="utf-8", errors="replace").stdout
        except Exception:
            continue
        for row in csv.reader(out.lstrip("﻿").splitlines()):
            if len(row) >= 2 and row[1].strip().isdigit():
                pids.append(int(row[1].strip()))
    return sorted(set(pids))


def _iter_readable_regions(kernel32, handle):
    """遍历 Windows 进程可读内存区域（仅标准库 ctypes）。"""
    class MBI(ctypes.Structure):
        _fields_ = [
            ("BaseAddress", ctypes.c_size_t),
            ("AllocationBase", ctypes.c_size_t),
            ("AllocationProtect", ctypes.c_uint32),
            ("PartitionId", ctypes.c_uint16),
            ("_align1", ctypes.c_uint16),
            ("RegionSize", ctypes.c_size_t),
            ("State", ctypes.c_uint32),
            ("Protect", ctypes.c_uint32),
            ("Type", ctypes.c_uint32),
            ("_align2", ctypes.c_uint32),
        ]

    MEM_COMMIT = 0x1000
    PAGE_NOACCESS = 0x01
    PAGE_GUARD = 0x100
    addr = 0
    mbi = MBI()
    max_addr = (1 << 63) if ctypes.sizeof(ctypes.c_void_p) == 8 else (1 << 31)
    while addr < max_addr:
        if kernel32.VirtualQueryEx(handle, ctypes.c_void_p(addr),
                                   ctypes.byref(mbi), ctypes.sizeof(mbi)) == 0:
            break
        size = mbi.RegionSize
        if size == 0:
            break
        if (mbi.State == MEM_COMMIT
                and (mbi.Protect & (PAGE_NOACCESS | PAGE_GUARD)) == 0
                and (mbi.Protect & 0xFF) != 0
                and 0 < size <= 512 * 1024 * 1024):
            buf = ctypes.create_string_buffer(size)
            got = ctypes.c_size_t(0)
            if kernel32.ReadProcessMemory(handle, ctypes.c_void_p(addr),
                                          buf, size, ctypes.byref(got)):
                yield buf.raw[:got.value]
        addr += size


def from_process_memory():
    """扫描 WorkBuddy 客户端进程内存，提取最新 refresh_token。"""
    if os.name != "nt":
        print("[内存] 非 Windows 平台，跳过内存扫描")
        return []
    from ctypes import wintypes

    extra = os.environ.get("WORKBUDDY_PROCESS_NAMES", "")
    names = ["WorkBuddy-app.exe", "WorkBuddy.exe", "CodeBuddy.exe"]
    names += [x.strip() for x in extra.split(",") if x.strip()]
    names = list(dict.fromkeys(names))
    pids = _list_pids(names)
    if not pids:
        print("[内存] 未找到运行中的客户端进程")
        return []

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.VirtualQueryEx.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    kernel32.VirtualQueryEx.restype = ctypes.c_size_t
    kernel32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    print("[内存] 扫描 %d 个客户端进程：%s" % (len(pids), pids), flush=True)
    deadline = time.time() + SCAN_TIMEOUT
    found = {}
    for pid in pids:
        if time.time() > deadline:
            print("[内存] 达到扫描时限，提前结束")
            break
        h = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
        if not h:
            continue
        try:
            for data in _iter_readable_regions(kernel32, h):
                if time.time() > deadline:
                    break
                for m in JWT_RE.finditer(data):
                    t = m.group(0).decode("ascii", "ignore")
                    fp = hashlib.sha256(t.encode()).hexdigest()[:12]
                    if fp in found:
                        continue
                    if not is_refresh_jwt(t):
                        continue
                    d = jwt_payload(t)
                    found[fp] = (d.get("iat") or 0, t)
        except Exception as e:
            print("[内存] 进程 %s 扫描跳过：%s" % (pid, str(e)[:80]))
        finally:
            kernel32.CloseHandle(h)

    items = sorted(found.values(), key=lambda x: -x[0])
    print("[内存] 找到 %d 个候选长效令牌" % len(items))
    for iat, t in items[:5]:
        print("  · %s，签发：%s" % (mask(t), fmt_ts(iat)))
    return [(iat, t, "进程内存") for iat, t in items[:8]]


# ----------------------------------------------------------------------------
# 2) 验证并取轮换后的新令牌
# ----------------------------------------------------------------------------

def verify_and_rotate(rt):
    """调用官方刷新端点；成功返回新 refresh_token，失败返回 (None, 原因)。"""
    req = urllib.request.Request(
        REFRESH_URL, data=b"{}", method="POST",
        headers={
            "X-Refresh-Token": rt,
            "X-Auth-Refresh-Source": "plugin",
            "X-Domain": "copilot.tencent.com",
            "Content-Type": "application/json",
        })
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
            if resp.status == 200 and body.get("code") == 0:
                data = body.get("data") or {}
                new_rt = data.get("refreshToken") or rt
                return new_rt, "HTTP 200"
            return None, "HTTP %s code=%s msg=%s" % (
                resp.status, body.get("code"), body.get("msg"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")[:300]
        return None, "HTTP %s %s" % (e.code, raw)
    except Exception as e:
        return None, "请求异常 %s" % str(e)[:150]


# ----------------------------------------------------------------------------
# 3) 写回 GitHub Secret / 触发验证
# ----------------------------------------------------------------------------

def github_token():
    for k in ("GH_TOKEN", "GH_PAT"):
        v = os.environ.get(k, "").strip()
        if v:
            return v
    try:
        p = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            text=True, capture_output=True, timeout=20)
        cred = {}
        for line in p.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                cred[k] = v
        tok = cred.get("password") or cred.get("username")
        if tok:
            return tok
    except Exception:
        pass
    try:
        p = subprocess.run(["gh", "auth", "token"], capture_output=True,
                           text=True, timeout=15)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except Exception:
        pass
    return None


def api_headers(gh_token):
    return {
        "Authorization": "Bearer %s" % gh_token,
        "Accept": "application/vnd.github+json",
        "User-Agent": "wb-token-repair/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def write_secret(repo, name, value, gh_token):
    try:
        from nacl.public import PublicKey, SealedBox
    except ImportError:
        raise SystemExit(
            "缺少 PyNaCl（用于 GitHub Secret 加密），请执行：python -m pip install pynacl")
    base = "https://api.github.com/repos/%s/actions/secrets" % repo
    h = api_headers(gh_token)
    pk = json.loads(urllib.request.urlopen(
        urllib.request.Request(base + "/public-key", headers=h), timeout=20).read().decode())
    enc = base64.b64encode(
        SealedBox(PublicKey(base64.b64decode(pk["key"]))).encrypt(value.encode("utf-8"))
    ).decode("ascii")
    payload = json.dumps({"encrypted_value": enc, "key_id": pk["key_id"]}).encode()
    req = urllib.request.Request(
        base + "/" + name, data=payload, method="PUT",
        headers={**h, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError("写入返回 HTTP %s" % resp.status)
    meta = json.loads(urllib.request.urlopen(
        urllib.request.Request(base + "/" + name, headers=h), timeout=20).read().decode())
    print("✅ 已写回 Secret %s（updated_at=%s）" % (name, meta.get("updated_at")))


def _latest_run_id(h, base, event_filter=""):
    u = base + "/runs?per_page=10" + event_filter
    b = json.loads(urllib.request.urlopen(
        urllib.request.Request(u, headers=h), timeout=20).read().decode())
    return max((r.get("id", 0) for r in (b.get("workflow_runs") or [])), default=0)


def dispatch_and_wait(repo, gh_token, timeout=240):
    h = api_headers(gh_token)
    base = "https://api.github.com/repos/%s/actions" % repo
    baseline = _latest_run_id(h, base)
    req = urllib.request.Request(
        base + "/workflows/buddy-station.yml/dispatches",
        data=json.dumps({"ref": "main"}).encode(), method="POST",
        headers={**h, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        print("已触发 workflow 验证（HTTP %s）" % resp.status)
    deadline = time.time() + timeout
    while time.time() < deadline:
        # 只认 id 大于触发前的新 run，避免误读上一次手动运行的结果
        u = base + "/runs?per_page=10&event=workflow_dispatch"
        b = json.loads(urllib.request.urlopen(
            urllib.request.Request(u, headers=h), timeout=20).read().decode())
        fresh = [r for r in (b.get("workflow_runs") or []) if r.get("id", 0) > baseline]
        if fresh:
            r = fresh[0]
            if r["status"] == "completed":
                print("验证 run #%s：%s" % (r["run_number"], r["conclusion"]))
                print("  https://github.com/%s/actions/runs/%s" % (repo, r["id"]))
                return r["conclusion"] == "success"
        time.sleep(5)
    print("⚠️ 等待验证超时，请到 Actions 页面查看")
    return False


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="一键修复 WorkBuddy 长效令牌并写回 GitHub Secret")
    ap.add_argument("--check", action="store_true", help="只探测与验证，不写回也不触发")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="目标仓库 owner/name")
    ap.add_argument("--no-dispatch", action="store_true", help="写回后不触发 workflow")
    args = ap.parse_args()

    print("=" * 64)
    print("Buddy 加油站 · 长效令牌一键修复")
    print("=" * 64)

    candidates = []
    candidates.extend(from_auth_file())
    candidates.extend(from_process_memory())
    # 去重并按签发时间从新到旧
    seen, uniq = set(), []
    for iat, rt, src in sorted(candidates, key=lambda x: -x[0]):
        fp = hashlib.sha256(rt.encode()).hexdigest()
        if fp not in seen:
            seen.add(fp)
            uniq.append((iat, rt, src))
    if not uniq:
        raise SystemExit("❌ 未找到任何候选令牌。请先在 WorkBuddy 客户端退出并重新登录，再运行本脚本。")

    print("\n依次验证 %d 个候选令牌…" % len(uniq))
    good = None
    for iat, rt, src in uniq:
        print("· 验证 [%s] %s …" % (src, mask(rt)), end=" ", flush=True)
        new_rt, reason = verify_and_rotate(rt)
        if new_rt:
            print("✅ %s" % reason)
            good = (new_rt, rt, src, iat)
            break
        print("❌ %s" % reason[:160])

    if not good:
        raise SystemExit("\n❌ 所有候选令牌均已失效，请在 WorkBuddy 客户端退出并重新登录后重试。")

    new_rt, orig_rt, src, iat = good
    print("\n可用令牌来源：%s（签发 %s）" % (src, fmt_ts(iat)))
    print("轮换后指纹：%s" % mask(new_rt))
    if new_rt == orig_rt:
        print("（服务端未签发新令牌，直接使用原令牌）")

    if args.check:
        print("\n✅ --check 模式：令牌有效，未写回 Secret。")
        return 0

    tok = github_token()
    if not tok:
        raise SystemExit("❌ 未找到 GitHub 写权限凭据。请设置 GH_TOKEN 或执行 gh auth login。")
    write_secret(args.repo, SECRET_NAME, new_rt, tok)

    if not args.no_dispatch:
        ok = dispatch_and_wait(args.repo, tok)
        if not ok:
            raise SystemExit("\n⚠️ 令牌已写回，但验证运行未成功，请检查 Actions 日志。")
    print("\n🎉 修复完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
