#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端运行失败告警（飞书，Actions 侧运行）
========================================

由 workflow 的 `if: failure()` 步骤调用，把失败摘要脱敏后推送到飞书，
避免「令牌被吊销 → 连续多天静默失败、只有用户发现没卡片才知道」的情况。

设计要点
--------
· 纯标准库，复用 buddy_station 的飞书签名与清洗逻辑；
· 从 run.log 抽取关键错误行，并做脱敏（长串一律替换为 ***）；
· 退出码 2（凭据/令牌问题）给出本机一键修复命令提示；
· 本脚本绝不抛异常、绝不改变 workflow 的失败结论。
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import buddy_station as bs  # noqa: E402

KEYWORDS = ("[token]", "[签到]", "整体结论", "失败", "revoked", "invalid_grant",
            "HTTP 401", "HTTP 403", "::error::", "凭据", "刷新")
SECRETLIKE_RE = re.compile(r"\b[A-Za-z0-9_\-\.=]{28,}\b")


def sanitize_line(line):
    """脱敏：长串（可能是令牌/签名/requestId）一律替换，防止误入飞书。"""
    line = SECRETLIKE_RE.sub("***", line)
    return line.strip()[:260]


def extract_digest(log_path="run.log", limit=8):
    """从运行日志中抽取关键行（去重、脱敏）。"""
    if not os.path.isfile(log_path):
        return ["未找到 run.log，请直接查看 Actions 日志。"]
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except Exception as e:
        return ["读取 run.log 失败：%s" % str(e)[:100]]

    picked, seen = [], set()
    for raw in lines:
        if not any(k in raw for k in KEYWORDS):
            continue
        # 跳过 workflow 回显的命令源码本身
        if "echo \"" in raw or "::error::" in raw and "echo" in raw:
            continue
        s = sanitize_line(raw)
        if not s or s in seen:
            continue
        seen.add(s)
        picked.append(s)
        if len(picked) >= limit:
            break
    return picked or ["日志中未匹配到明确错误行，请查看 Actions 完整日志。"]


def build_alert(digest, exit_code):
    run_num = os.environ.get("GITHUB_RUN_NUMBER", "?")
    repo = os.environ.get("GITHUB_REPOSITORY", "?")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    sha = os.environ.get("GITHUB_SHA", "")[:7]
    event = os.environ.get("GITHUB_EVENT_NAME", "schedule")
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    meaning = {
        "2": "凭据缺失或长效令牌刷新失败（通常是 refresh token 被吊销）",
        "1": "签到失败（接口异常或令牌权限不足）",
    }.get(str(exit_code), "任务执行失败")

    lines = [
        "**⚠️ Buddy 加油站自动任务失败**",
        "· 运行：#%s（%s，commit %s）" % (run_num, event, sha or "未知"),
        "· 时间：%s" % now,
        "· 判定：退出码 %s —— %s" % (exit_code or "未知", meaning),
        "· 仓库：%s" % repo,
        "",
        "**失败摘要（已脱敏）**",
    ]
    lines += ["· %s" % x for x in digest]

    if str(exit_code) == "2":
        lines += [
            "",
            "**修复方法**",
            "· 在 WorkBuddy 客户端退出并重新登录一次（确保内存中有新令牌）",
            "· 本机执行：`python scripts/repair_token.py`",
            "· 脚本会自动从登录态/进程内存取新令牌 → 验证 → 写回 GitHub Secret → 触发验证",
        ]
    else:
        lines += ["", "· 请到 Actions 页面查看完整日志定位原因。"]

    if run_id:
        lines += ["", "[查看本次运行](%s/%s/actions/runs/%s)" % (server, repo, run_id)]

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "red",
                "title": {"tag": "plain_text", "content": "Buddy 加油站 · 失败告警"},
            },
            "elements": [
                {"tag": "div",
                 "text": {"tag": "lark_md", "content": "\n".join(lines)}},
                {"tag": "note", "elements": [{"tag": "plain_text",
                                              "content": "GitHub Actions · 失败自动告警"}]},
            ],
        },
    }


def send(card):
    webhook = bs.sanitize_value(os.environ.get("FEISHU_WEBHOOK", ""))
    if not webhook:
        return "skipped", "未配置 FEISHU_WEBHOOK，跳过告警"
    secret = bs.sanitize_value(os.environ.get("FEISHU_SECRET", ""))
    if secret:
        ts = str(int(time.time()))
        sign = bs.feishu_sign(secret, ts)
        sep = "&" if "?" in webhook else "?"
        webhook = "%s%stimestamp=%s&sign=%s" % (
            webhook, sep, urllib.parse.quote(ts), urllib.parse.quote(sign))
    try:
        with urllib.request.urlopen(
                urllib.request.Request(
                    webhook,
                    data=json.dumps(card, ensure_ascii=False).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"}),
                timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8", "replace"))
            if body.get("code") == 0 or body.get("StatusCode") == 0:
                return "ok", "告警推送成功"
            return "failed", "飞书返回 code=%s msg=%s" % (body.get("code"), body.get("msg"))
    except urllib.error.HTTPError as e:
        return "failed", "飞书 HTTP %s" % e.code
    except Exception as e:
        return "failed", "推送异常 %s" % str(e)[:120]


def main():
    exit_code = os.environ.get("ALERT_EXIT_CODE", "")
    digest = extract_digest()
    card = build_alert(digest, exit_code)
    if "--dry-run" in sys.argv:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0
    status, detail = send(card)
    print("[告警] %s —— %s" % (status, detail))
    return 0  # 告警失败绝不改变 workflow 原有失败结论


if __name__ == "__main__":
    sys.exit(main())
