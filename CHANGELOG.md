# 更新日志

## v1.1.0 — 2026-12-18 · 任务中心深度补全

- **ruleType 15 桌面端墨宝对话**：桌面作用域（appId 200 / platform desktop）`getBotListV3` → `new_session` → `chat_service`
- **ruleType 17 使用审校专家 3 次**：上传样本 PDF → `chat/upload_file` → 审校专家（agent 16）带附件 specialist 会话 ×3，每次轮询 `message_list_by_session_id` 等回复落地
- **ruleType 20 审校批注**：从审校结果消息的 `reviewPreview?taskId=` 链接取 taskId → `reviser/insert_annotation`（平台二次审核后发墨滴）
- **ruleType 22 试用个人知识库**：无个人库时 `createUpdateLibrary` → 上传 PDF `addContent` → 等 8s → `rag_chat` + `message_tags: knowledge_qa` 提问
- **ruleType 23 图片笔记 / 录音笔记**：1px PNG `addNote(IMAGE)`；TTS（`v3/tts/create`）→ `addNote(AUDIO)` → `startRealtimeTranscription` → 私有 OSS 上传 mp3 + 段落 JSON → `updateRealtimeTranscription` → stop → 总结快照
- `api_post` 支持 `platform` / `app_id_override`；账号 JSON 新增读取 `apiKey`
- 离线单测 53 条全过；实测主账号「审校批注 ✓」


## v1.0.0 — 2026-12-17

首个正式版：MoBook（墨宝）每日签到。

- **多账号**：环境变量 `MOBOOK_TOKENS`（每行一个：裸 token / 整段账号 JSON / `备注:token`），
  或 `--dir <总库目录>` 读取 `*.json`（`token` / `userId` / `appId` / `orgId` / `name`）。
- **JWT 身份解析**：解 JWT payload 取 `userId` / `appId` / `domainId` / `orgId`，
  `domainId` / `orgId` 缺省 `1000`，账号 JSON 字段兜底。
- **完整签到流程**：查询签到活动 `getUserCheckinActivity` → 未领则 `dailyCheckin` →
  **回读确认 `checkinStatus==1`** → 读取墨滴余额 `getUserPointAccount` → 中文报告。
- **只读模式**：`--query` 只查询、`--dry-run` 只读预览，均不发写请求。
- **CLI**：`--only N`、`--json`、`--dir DIR`、`--timeout SEC`、`--version`。
- **结果语义**：`claimed` / `already` / `pending` / `no_activity` / `failed`；
  领取接口 HTTP 200 不算成功，以回读为准；已领、无活动、失败都有明确文案。
- **脱敏**：日志与 JSON 只显示 token 前后几位（`eyJhbG…3f9a` 形态），异常文本中的 JWT 统一替换为 `[token]`。
- **重试**：网络错误 / 5xx 自动重试 2 次，401/403 不重试。
- **离线单测**：50 条 unittest（mock 响应，不联网）。
- **GitHub Actions**：每天 08:13（北京时间）定时 + 手动触发；push/PR 跑离线单测。
- **实测**：114426 今日已领（连签 1 天，余额 10999）；114433 本次签到成功 +1000 墨滴，
  回读 `checkinStatus=1`，余额 9977 → 10977；重跑幂等显示已领。
