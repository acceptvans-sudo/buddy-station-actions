# 接口实测证据（脱敏）

> 本文档所有内容均来自**真实请求**的脱敏返回，不采信任何网上流传的旧接口名。
> 采集时间：2026-10-22（北京时间），采集环境：Windows 本机已登录 WorkBuddy。
> 脱敏规则：令牌仅保留 `前6...后4`，`requestId` / `record_id` / `buddy_id` 保留原值以证明其为真实响应。

---

## 0. 结论速览

| 接口 | 方法 | 状态 |
|---|---|---|
| 令牌刷新 | POST | ✅ HTTP 200 / code 0 |
| 加油站状态查询 | POST | ✅ HTTP 200 / code 0 |
| 旅行状态 | GET | ✅ HTTP 200 / code 0 |
| 旅行地点配置 | GET | ✅ HTTP 200 / code 0 |
| 能量余额 | GET | ✅ HTTP 200 / code 0 |
| Buddy 配额 | GET | ✅ HTTP 200 / code 0 |
| 旅行领取（写） | POST | ✅ HTTP 200 / code 0（端到端运行中实测成功） |
| 旅行派出（写） | POST | ✅ HTTP 200 / code 0（端到端运行中实测成功） |

**关键差异（易错点）**：签到与旅行**不在同一域名**，且旅行路径**不带 `/v2` 前缀**。写错任一项均返回 404。

---

## 1. 令牌刷新（云端取凭据的入口）

```
POST https://copilot.tencent.com/v2/plugin/auth/token/refresh
Headers:
  X-Refresh-Token: <长效令牌>
  X-Auth-Refresh-Source: plugin
  X-Domain: copilot.tencent.com
```

实测返回（脱敏）：

```json
{
  "code": 0,
  "msg": "OK",
  "data": {
    "accessToken": "eyJhbG...NnSg",
    "refreshToken": "eyJhbG...Ch5A",
    "tokenType": "Bearer",
    "domain": "copilot.tencent.com",
    "scope": "...",
    "expiresIn": 2419200,
    "refreshExpiresIn": 2592000,
    "sessionState": "...",
    "notBeforePolicy": "..."
  }
}
```

**轮换行为实测**（决定了云端架构）：

```
初始 refresh_token：eyJhbG...4OTA (len=700)

[第1次刷新] HTTP 200 code=0 → 新令牌 eyJhbG...Ch5A，轮换=True
  refreshExpiresIn=2592000（≈30.0 天）
  accessToken expiresIn=2419200（≈28.0 天）

[用旧令牌再次刷新] HTTP 200 code=0 → 旧令牌仍可用：存在宽限期

[用新令牌刷新] HTTP 200 code=0 → 再次轮换=True
结论：轮换链可持续 = 是
```

> **架构含义**：长效令牌有效期约 30 天，且每次刷新都会轮换出新令牌。
> 旧令牌在宽限期内仍可用，因此**把长效令牌存进 Secret 即可长期运行**，
> 无需在每次运行后回写 Secret。约每 30 天在本机重新导出一次以续期。

**跨域可用性实测**（刷新出的 accessToken 可直接驱动两个域名的接口）：

```
刷新：HTTP 200 code=0  domain=copilot.tencent.com

签到状态查询 → HTTP 200 code=0 ✅（www.codebuddy.cn）
旅行状态     → HTTP 200 code=0 ✅（www.workbuddy.cn）

结论：刷新令牌可直接驱动业务接口 = 是
```

---

## 2. 加油站状态查询（签到前置判断）

```
POST https://www.codebuddy.cn/v2/billing/meter/checkin-activity-status
Authorization: Bearer <accessToken>
Content-Type: application/json
```

```json
{
  "code": 0,
  "msg": "OK",
  "requestId": "dd1b7ee9-fd98-47ee-9ab1-bd41214a6897",
  "data": {
    "active": true,
    "today_checked_in": true,
    "streak_days": 6,
    "daily_credit": 100,
    "today_credit": 100,
    "is_streak_day": false,
    "next_streak_day": 0,
    "streak_bonus_days": 0,
    "streak_bonus_credit": 0,
    "checkin_dates": ["2026-10-22", "2026-10-21", "2026-10-20",
                      "2026-10-16", "2026-10-15", "2026-10-14"],
    "week_checkin_days": 3,
    "week_progress": [false, true, true, true, false, false, false],
    "total_credits": 600,
    "start_time": "2026-09-30 00:00:00",
    "end_time": "2026-11-30 23:59:59",
    "theme_name": "Buddy加油站",
    "season": 10,
    "activity_name": "Buddy应用",
    "claim_button_text": "立即领取",
    "action_button": {
      "show": true,
      "text": "体验Buddy应用",
      "action": "workbuddy://home?openBuddySwitcher=true"
    }
  }
}
```

> `today_checked_in: true` 是本次运行「跳过写请求」的直接依据 —— 完成一次对话即记录当天，
> 此时再发签到写请求只会得到幂等拒绝。

---

## 3. 旅行状态（派猫决策依据）

```
GET https://www.workbuddy.cn/activity/growth/buddy/travel/status
```

```json
{
  "code": 0,
  "msg": "OK",
  "requestId": "d8d947a7-8a82-414d-8c98-1f987ebe7569",
  "data": {
    "state": "arrived",
    "buddy_id": 18006721,
    "record_id": 25434499,
    "location": { "id": 1, "code": "coffee", "name": "咖啡馆",
                  "duration_hours": 2, "cover_url": "" },
    "depart_at": 1792564369,
    "arrive_at": 1792571569,
    "server_now": 1792646938,
    "letter": { "id": 1, "text": "亲爱的铲屎官：…", "guide_text": "…" },
    "use_deeplink": "workbuddy://discover?cardId=interactive-annual-report",
    "daily_limit_reached": false,
    "duration_hours": 2,
    "reward_credit": 9
  }
}
```

> 本次运行前状态为 `arrived`（已到达待领取），`reward_credit: 9`，
> `daily_limit_reached: false` → 触发「先领后派」闭环。

**状态机**：`idle`（可派） / `traveling`（等待到达） / `arrived`（可领取）。

---

## 4. 旅行地点配置

```
GET https://www.workbuddy.cn/activity/growth/buddy/travel/config
```

```json
{
  "code": 0,
  "msg": "OK",
  "data": {
    "locations": [
      { "id": 1, "code": "coffee", "name": "咖啡馆",
        "duration_hours_min": 1, "duration_hours_max": 4,
        "reward_credit_min": 5, "reward_credit_max": 10, "sort": 1 },
      { "id": 2, "code": "mall", "name": "商场店铺", "...": "同上结构" },
      { "id": 3, "code": "gym", "name": "健身房", "...": "同上结构" },
      { "id": 4, "code": "ancient_town", "name": "古镇客栈", "...": "同上结构" }
    ]
  }
}
```

> 四个地点的时长区间（1–4 小时）与积分区间（5–10）**完全相同**，随机选择即可。

---

## 5. 能量与配额

```
GET https://www.workbuddy.cn/activity/growth/energy
```
```json
{ "code": 0, "msg": "OK",
  "data": { "balance": 3, "total_consumed": 60, "total_earned": 63 } }
```

```
GET https://www.workbuddy.cn/activity/growth/buddy/quota
```
```json
{ "code": 0, "msg": "OK",
  "data": { "affordable": 0, "balance": 3, "cost_per_open": 10, "max_open_count": 5 } }
```

> 能量/配额用于「开启 Buddy 盲盒」，**与旅行派遣无关**，派遣不消耗能量。

---

## 6. 写接口（端到端运行中实测成功）

本次真实运行中，两个写接口均返回 `code: 0`：

| 接口 | 方法 | 请求体 | 结果 |
|---|---|---|---|
| `/activity/growth/buddy/travel/claim` | POST | `{}` | ✅ code 0，领取 +9 积分 |
| `/activity/growth/buddy/travel/depart` | POST | `{"location_id": 3}` | ✅ code 0，派往健身房 |

签到写接口 `/v2/billing/meter/daily-checkin` 本次未发出 —— 因 `today_checked_in: true`
触发幂等短路，避免无谓写请求（符合幂等设计）。

---

## 7. 端到端运行结果（验收证据）

```
[token] refresh_token 刷新（eyJhbG...BMWQ (len=1318)）
[签到] skipped —— 今日已签到，无需重复签到
[旅行] ✅ 领取旅行积分 +9（到账前显示 9）
[旅行] ✅ 已派 Buddy 前往【健身房】
[旅行] 最终状态：旅行中 @ 健身房
[推送] skipped —— 未配置 FEISHU_WEBHOOK，跳过推送

整体结论：成功（签到=skipped，猫猫=成功）
```

结构化结果（`RESULT_JSON`，已脱敏）：

```json
{
  "started_at": "2026-10-22 13:36:18",
  "token_source": "refresh_token 刷新（eyJhbG...BMWQ (len=1318)）",
  "checkin": { "result": "skipped", "message": "今日已签到，无需重复签到",
               "credits": 600, "streak": 6 },
  "travel": {
    "available": true, "ok": true,
    "steps": ["✅ 领取旅行积分 +9（到账前显示 9）",
              "✅ 已派 Buddy 前往【健身房】"],
    "state": "traveling", "state_text": "旅行中",
    "location": "健身房", "remaining_text": "4 小时 0 分",
    "reward_credit": 5, "energy": 3, "claimed_credit": 9,
    "departed": true, "depart_location": "健身房",
    "letter": "亲爱的铲屎官：…——Buddy   来自 · 咖啡馆"
  },
  "overall_ok": true,
  "duration_sec": 3.2
}
```

**退出码：0（成功）**

### 失败隔离验证

将旅行域名指向不可达地址后重跑：

```json
{
  "checkin": { "result": "skipped", "message": "今日已签到，无需重复签到",
               "credits": 600, "streak": 6 },
  "travel": { "available": false, "ok": false,
              "steps": ["❌ 查询旅行状态失败，已跳过全部旅行写操作"],
              "error": "旅行状态接口不可用" },
  "overall_ok": true
}
```

→ 猫猫部分**完全失败**时，`overall_ok` 仍为 `true`，退出码仍为 0。
达成「猫猫部分失败不得影响签到结论」的要求。

### 凭据缺失验证

```
整体结论：失败（签到=failed）
message: 缺少凭据：请注入 WB_REFRESH_TOKEN（推荐）或 WB_ACCESS_TOKEN。…
退出码: 2
```

→ 配置问题与业务失败用不同退出码（2 vs 1）区分，便于告警定级。

---

## 8. 每日对话 / 活跃地图（2026-12-01 新增实测）

> 截图条件「完成一次对话才能被记录」对应的是**成长计划 → 活跃地图**，
> 与第 2 节的「加油站签到」不是同一套数据：前者看 `activity/growth/heatmap`，
> 后者看 `billing/meter/checkin-activity-status`。两者互不替代。

### 8.1 活跃地图与连续登录（只读）

```
GET https://www.codebuddy.cn/activity/growth/heatmap
GET https://www.codebuddy.cn/activity/growth/streak
Authorization: Bearer <accessToken>
```

实测返回（节选，脱敏）：

```json
{
  "code": 0,
  "msg": "OK",
  "data": {
    "cells": [
      { "date": "2026-11-30", "score": 50, "has_new_buddy": false },
      { "date": "2026-12-01", "score": 6,  "has_new_buddy": false }
    ]
  }
}
```

```json
{
  "code": 0,
  "msg": "OK",
  "data": {
    "streak": { "days": 1, "next_tier": "7d", "next_tier_remaining": 6,
                "makeup_dates": [] },
    "makeup_cards": { "balance": 0, "max": 4 },
    "redemption_status": {
      "tier_7d_status": "locked", "tier_14d_status": "locked",
      "tier_28d_status": "locked", "remaining_days": 1
    }
  }
}
```

**判定规则**：`cells` 中 `date == 北京时间今天` 且 `score > 0` → 视为当天已记录，
跳过对话写请求。GitHub runner 是 UTC，必须用 `Asia/Shanghai` 算日期，
否则北京时间 00:00–08:00 会判成前一天。

### 8.2 对话接口（写，最小请求）

```
POST https://copilot.tencent.com/v2/chat/completions
Authorization: Bearer <accessToken>
X-Domain: copilot.tencent.com
User-Agent: WorkBuddy/5.11.3
X-Client-Version: 5.11.3
X-Client-Platform: workbuddy
Content-Type: application/json
Accept: text/event-stream
x-requested-with: XMLHttpRequest
X-Conversation-ID: <uuid>
X-Conversation-Request-ID: <uuid>
X-Conversation-Message-ID: <uuid>
X-Request-ID: <uuid>
acp-connection-id: <uuid>
X-Agent-Intent: craft
X-Agent-Purpose: conversation
x-codebuddy-request: 1
X-IDE-Type: WorkBuddy
X-IDE-Name: WorkBuddy
X-IDE-Version: 5.11.3
X-Private-Data: true
X-Product: SaaS

{
  "model": "auto",
  "messages": [{"role": "user", "content": "你好，请简短回复一句。"}],
  "stream": true,
  "max_tokens": 16
}
```

实测结论：

| 变体 | 结果 |
|---|---|
| `stream: false` | ❌ HTTP 400 `code=11101` Non-stream chat request is currently not supported |
| 缺 UA / 版本头 | ❌ HTTP 400 `code=12403` check ua, get coding copilot version error |
| `stream: true` + 基础头 | ✅ HTTP 200 SSE，但**不保证被活跃地图记录** |
| `stream: true` + 上述完整会话头 | ✅ HTTP 200 SSE，收到 `data: {"id":"cmb-...","choices":[...],"usage":{...}}` |

**2026-12-02 修正**：最早只带 `Authorization / UA / X-Domain` 的「裸 completion」
虽然能收到有效响应，但当天 GitHub Actions 成功运行后活跃地图并未记录（用户确认
是随后手动聊天才点亮）。对照 WorkBuddy 客户端 `app.asar` 中
`VlmUpstream.send()` → `applyGatewayHeaders()` 的实现，真实请求必须携带上表
`X-Conversation-*` / `X-Agent-Purpose: conversation` 等会话头，服务端才会把它
算作「一次对话」。脚本 `chat_once()` 已按此补齐。

> 实测 `v3/config` 中默认模型为 `auto`（`isDefault: true`），可用模型含 `hy3`、
> `glm-5.1`、`kimi-k2.6` 等；选 `auto` + `max_tokens=16` 即可完成一次极低成本对话。
> 对话只发一次，不做多轮，也不读取/保存聊天内容，仅判断是否收到有效 `choices` chunk。

### 8.3 幂等与隔离

- 每天 4 个 cron 窗口共享同一份 `heatmap`：首个窗口若完成对话，后续窗口读数
  `score > 0` 直接跳过，不会重复聊天。
- 对话失败被收敛到 `report.chat`，不抛异常、不改变退出码；飞书卡片单独提示。
- 脚本不触碰「兑换奖励」「补登卡」「抽奖」等写接口，连登档位奖励仍需手动兑换。

---

## 9. 令牌吊销与进程内存提取（2026-12-23 实测）

| 现象 | 证据 |
|---|---|
| 服务端吊销 refresh token | `POST https://copilot.tencent.com/v2/plugin/auth/token/refresh` → `HTTP 401 {"code":12153,"msg":"12153:refresh token failed:idsvc token: invalid_grant: refresh token revoked (http 401)"}` |
| 吊销周期 | 12/11 修复 → 12/20 失败；12/23 修复 → 本机 12/14 登录态同日失效，约 8～9 天；远短于 JWT `exp - iat = 30 天` |
| 登录态文件滞后 | 用户重新登录后 `workbuddy-desktop.info` 仍停在 12/14 11:53，导出旧令牌刷新同样 `revoked` |
| 内存中有新令牌 | 扫描 `WorkBuddy-app.exe` 可读内存，提取 `exp - iat >= 29 天` 且 `iss` 含 `copilot` 的 JWT，找到 12/22 16:31 签发的新令牌；刷新验证 `HTTP 200`，写回 Secret 后 run #261 success |
| Windows 进程名 | 客户端进程实际名为 `WorkBuddy-app.exe`（非 `workbuddy.exe`），解密登录态需 `WORKBUDDY_PROCESS_NAMES="WorkBuddy-app.exe"` |
| 一键修复脚本 | `scripts/repair_token.py` 于 2026-12-23 实测：文件旧令牌验证失败 → 内存新令牌验证 HTTP 200 → SealedBox 加密写回 `WB_REFRESH_TOKEN`（Secret updated_at 更新） |

> GitHub Secret 写回走官方 REST：
> `GET /repos/{owner}/{repo}/actions/secrets/public-key` + libsodium `SealedBox` 加密 +
> `PUT /repos/{owner}/{repo}/actions/secrets/{name}`；不依赖 `gh` CLI。
