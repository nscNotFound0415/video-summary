# video-summary 端到端 SOP(v1.1.3 写死, 2026-07-06 撤锁实测)

## 📋 4 个固化流程

### 流程 1:代码 pipeline(已完成,v1.1.3 撤锁)

```
fetch_url → qwen_filetrans(全平台主路径, B 站也走 qwen_filetrans) → LLM(MiniMax-M3) → done.json
```

详见 `pipeline_version.py`

**v1.1.1 → v1.1.3 撤锁**(2026-07-06 实测):
- v1.1.1 当时下结论"Akamai ❌"是误判(URL 签名过期/服务端瞬时崩)
- 用户提醒"vlogdownloader 拿 URL 后为什么还要下载" → 重测确认 qwen_filetrans 对 B 站 Akamai + cosov 都 RUNNING → SUCCEEDED
- v1.1.3 撤销 v1.1.1 强拦截: 默认 ASR 重置 qwen_filetrans, B 站也走 qwen_filetrans, blocked CDN 改 warning-only

### 流程 2:沉淀询问(写死)

**触发时机**:视频报告产出后(dispatch.py 跑完、report.md + done.json 落盘)

**形式**:纯文字,**严禁飞书卡片按钮**

**话术模板**:
```
[视频报告完成]

报告源文件: <report_path>
视频标题: <title>
时长/句子: <stats>

是否沉淀到哈宝?
- (a) 沉淀
- (b) 不沉淀
- (c) 先看一遍报告再说
```

**用户答「沉淀」后**:
- 主 agent 写 entry 到自己的知识库(默认 `./wiki/entries/<slug>-YYYY-MM-DD.md`, 在 config.yaml: paths.knowledge_entries)
- 命名:中文 slug + 日期
- 主 agent 写完回执「已沉淀: <filename>」

**用户答「不沉淀」**:
- 不动 done.json(保留作 pipeline 验证记录)
- 不写 entry
- 报告留 outputs/ 后续可清理

### 流程 3:发送总结附件(写死)

**触发时机**:视频报告产出后,问沉淀之前(顺序:先发附件 → 再问沉淀)

**发送方式**:
```python
message(
    action="send",
    message="<一句话摘要 + 视频标题 + 时长 + 关键数据 + 来源 URL>",
    attachments=[{
        "type": "file",
        "media": "<report.md 绝对路径>",
        "name": "<report.md 文件名>"
    }]
)
```

**严禁**:
- ❌ 发 markdown 卡片(被折叠过)
- ❌ 发云文档链接(feishu_create_doc / update_doc)
- ❌ 只发文字不附带 .md 文件
- 卡片/链接可作为补充,但 .md 附件必发

**参数**:
- `text` 字段必填(message + text 二选一,推荐 text)
- `attachments` 数组必填,`type="file"`

### 流程 4:端到端 SOP(主 agent 完整工作流)

```
1. 用户在飞书 DM 发视频 URL
2. 主 agent 收到 URL → 识别是视频链接(B站/抖音/YouTube 等)
3. 主 agent 跑 dispatch.py(不派 subagent,主 agent 自己跑)
   - 命令: cd ~/.openclaw/skills/video-summary && python3 scripts/dispatch.py "<URL>"
   - 超时: 默认 600s,后台跑
4. 跑完检查 done.json:
   - status=ok → 走流程 4a
   - status=error → 走流程 4b
5a. (成功路径):
   - 读 done.json 拿 report_path + title + stats
   - 走流程 3:发 .md 附件(message action=send + attachments)
   - 走流程 2:文字询问「是否沉淀哈宝?」
   - 用户答「沉淀」→ 写 entry + 回执
   - 用户答「不沉淀」→ 不写 entry,留 outputs/

5b. (失败路径):
   - 读 dispatch 日志 / done.json 找失败原因
   - 文字告知用户:
     * B 站 / blocked CDN qwen_filetrans 拒接(v1.1.3 实测 B 站 Akamai/cosov 都通过, 通常不会到这里)→ 强制报错
     * 主引擎 qwen_filetrans 失败 → 自动降级 cloud_dashscope → 看错误码
     * LLM 超时 → 告诉用户「模型过载」+ 让用户决定等一会重跑 or 切换 fallback
     * 其他 → 贴出错码 + 可能根因
```

## 🛡️ 护栏总结(写死后)

| 流程 | 触发条件 | 形式 | 严禁 |
|---|---|---|---|
| pipeline v1.1.3 | 视频 URL | 代码 | v1.0/v1.1/v1.1.1 默默回退(v1.1.1 实测误判撤锁) |
| 沉淀询问 | report.md 产出 | 纯文字 | 飞书卡片按钮 |
| 总结附件 | report.md 产出 | .md 附件 | 卡片 / 云文档链接 / 只发文字 |
| 端到端 SOP | 用户发 URL | 4 步顺序执行 | 派 subagent |

## 📁 相关文件

- `scripts/pipeline_version.py` — 代码 pipeline 护栏(流程 1)
- `scripts/sop.md` — 本文档(流程 2/3/4)
- `SKILL.md` — 完整说明文档
- `MEMORY.md` — 主 agent 持久化铁律(主 agent 自己用,不在 skill 内)

## 🔄 唯一允许修改的方式

- 用户在飞书 DM 显式拍板「把 X 改了」
- 主 agent 收到后改 + 写 MEMORY 演化记录
- 不允许默默修改