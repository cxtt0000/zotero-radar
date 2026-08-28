# Zotero Radar：基于 Zotero 画像的每日文献雷达

Zotero Radar 会读取 Zotero 文献库，形成一个低频更新的长期/近期双兴趣画像；随后从配置的期刊抓取新文章，先在本地做语义筛选，再把少量候选交给可替换的 AI API 评审，最后生成审核报告和每日邮件。

它借鉴了 [zotero-arxiv-daily](https://github.com/TideDra/zotero-arxiv-daily) 的“Zotero 语料 + 时间权重 + 相似度推荐”思路，但面向指定期刊，并增加了离群兴趣降权、双画像、两阶段评分、来源合并、失败降级和完整审计留档。实现为独立原创代码，不包含参考项目的源码。

## 核心流程

```text
Zotero 全库
   │  每 14 天（可配置）
   ▼
长期画像 + 近期画像 + 主题簇 + 期刊偏好
   │
   ├── 生成待审核的期刊建议
   │
Crossref / OpenAlex / Europe PMC
   │  按 ISSN、日期抓取并跨来源去重/补摘要
   │  Semantic Scholar 批量补全 + DOI 落地页通用解析 + SQLite 缓存
   ▼
本地机器初筛（默认 40 篇）
   │  原始语义分 + 候选池校准分 + 小幅期刊质量先验
   ▼
AI 批量复评与总结
   │  分批精读摘要，再对全部候选做跨批全局复核
   ▼
每日精选（默认 10 篇）→ HTML 邮件 + 本地审核报告 + JSON 留档
```

## 为什么这样设计

- **减少偶发兴趣干扰**：每篇库内文献会按其与邻近文献的密度获得权重，孤立主题不会被直接删除，但会明显降权。
- **兼顾稳定方向与最近关注**：长期中心和最近 120 天中心分别参与评分，最近添加的文献有温和加权，不会完全覆盖长期画像。
- **节省 Token**：昂贵的全库 AI 画像默认 14 天更新一次并缓存分批结果；每日只有机器筛出的 40 篇进入 AI。
- **可解释、可调试**：每次运行保存原始抓取、机器候选、AI 候选、最终选择、评分分项、邮件和 `review.html`。
- **AI 可替换**：支持 OpenAI 兼容的 Chat Completions 与 Responses API；模型、地址、密钥和附加请求头都在配置中切换。

### 为什么第一版没有直接读取 `zotero.sqlite`

当前默认使用 Zotero Web API，是为了让同一套流程既能在本机运行，也能迁移到 GitHub Actions 或独立服务器，并避免绑定 Zotero 会随版本变化的内部数据库结构。直接 SQLite 读取并非不可行，但只能只读使用，还要处理 Zotero 运行时的一致性、数据库位置和版本兼容问题。

对于纯本机部署，后续更适合优先增加 Zotero Local API 后端：它直接从本地数据库提供与 Web API 接近的结构，离线、无云端请求且没有远程 API 速率限制，同时比直接解析 SQLite 更稳定。直接 SQLite 可作为 Zotero 未运行时的高级只读后备方案。

## 支持的公开文献来源

| 来源 | 适用范围 | 摘要情况 | 软件中的用法 |
|---|---|---|---|
| [Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | 跨学科 DOI 期刊 | 由出版商提交，可能缺失 | 按 ISSN 和索引时间增量抓取，适合作为主源 |
| [OpenAlex API](https://developers.openalex.org/) | 跨学科学术索引 | 部分记录含可还原的摘要倒排索引 | 按 ISSN 与出版日期补充文章、主题和开放获取链接 |
| [Europe PMC API](https://europepmc.org/RestfulWebService) | 生物医学与生命科学 | 通常比通用源更完整 | 可选能力；材料 + AI 默认不启用 |
| [Semantic Scholar Academic Graph API](https://www.semanticscholar.org/product/api) | 跨学科 DOI 文献 | 可批量返回摘要，最新论文可能尚未入库 | 对缺摘要 DOI 做批量补全；API key 可选 |
| DOI 出版社落地页 | 各出版社公开网页 | 取决于网页公开的标准元数据 | 通用读取 `citation_abstract`、Dublin Core、JSON-LD 或 Abstract 段落，不维护逐刊爬虫 |

不同来源的覆盖和入库时间并不一致，所以默认保留 24 小时重叠窗口，并用 DOI 或规范化标题去重。补全结果保存在 `data/metadata_cache.sqlite3`，成功结果长期复用，未找到结果默认 7 天后重试。没有摘要的论文不会因“缺摘要”被扣相关性分：本地评分改用独立的标题模型，AI 也必须把主题相关性与证据充分度分开，只是摘要总结会明确说明证据不足。

## 快速开始

需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。

```powershell
uv sync --extra dev
uv run zotero-radar init
```

`init` 会同时生成 `config.yaml` 和 `secrets.env`。把 Zotero、AI 与邮箱密钥填进 `secrets.env` 后，Zotero Radar 每次启动都会自动读取；不需要反复在命令行设置环境变量。系统环境变量与 GitHub Secrets 中的同名值优先于本地文件，因此部署方式仍可平滑切换。`secrets.env` 已被 Git 忽略，不要提交或分享它。

编辑 `config.yaml` 后先检查：

```powershell
uv run zotero-radar doctor
```

首次生成画像：

```powershell
uv run zotero-radar profile
uv run zotero-radar journals
```

`data/journal_suggestions.json` 会列出基于核心文献加权得到的期刊建议。人工确认后，把需要的期刊名称和 ISSN 填进 `sources.journals`，并设 `enabled: true`。建议用 ISSN，名称只用于展示和 Europe PMC 的后备查询。

先做一次不发送邮件的完整演练：

```powershell
uv run zotero-radar run --dry-run
```

确认最新 `data/runs/<时间>/review.html` 和 `email.html` 后正式运行：

```powershell
uv run zotero-radar run
```

第一次使用建议不要直接跳到正式运行。请按 [第一次全流程测试指南](docs/first-run.md) 依次验证 Zotero、期刊来源、本地筛选、AI 和邮箱；这样某一步出错时能立即定位原因。

## 可单独调用的模块

```powershell
# 强制重建画像（通常不需要高频执行）
uv run zotero-radar profile --force

# 单独抓取一个日期窗口
uv run zotero-radar fetch --since 2026-08-20 --until 2026-08-26 --output fetched.json

# 单独为已抓取数据补摘要（复用 SQLite 缓存）
uv run zotero-radar enrich --input fetched.json --output enriched.json

# 对已有抓取结果重新筛选
uv run zotero-radar screen --input fetched.json --output screened.json

# 暂时禁用 AI，只检验本地筛选
uv run zotero-radar run --dry-run --no-ai

# 重新发送一次已留档的运行结果
uv run zotero-radar send --run-dir data/runs/2026-08-26T00-00-00Z
```

## 评分方式

本地原始机器分由五部分构成：

- 核心库文献近邻相似度：42%
- 长期兴趣中心：30%
- 近期兴趣中心：22%
- 已有个人期刊偏好：5%
- 人工配置的期刊质量先验：1%

原始 TF-IDF 余弦相似度通常只有 0.1–0.3，它不是概率。软件保留原始分用于调试，再结合当日最终候选池百分位生成 0–100 的校准机器分。有摘要时，主题证据由全文字段模型与标题模型共同给出；没有摘要时直接使用标题专用模型，不设置任何固定名额，也不把缺失值当成零相关。AI 会先分批精读摘要，再对全部候选统一复核，避免各批评分尺度不一致。默认综合分为机器校准分 35% + AI 相关度 65%；最终还会执行 AI 决策、最低阈值、每日篇数和单一期刊篇数限制。

每本期刊可配置 `quality_score: 0.0–1.0`。它表示人工设定的学术声誉、编辑选择性和本领域认可度先验，不等同于影响因子，只占机器原始分 1%，并在 AI 提示词中明确限定为相关性接近时的次要决胜项。

画像的二进制文件是 `data/profile/current.joblib`，包含 TF-IDF 词表、SVD 降维器、长期/近期中心、867 条库内向量及其权重；纯文本版是 `current.txt`，结构化说明是 `current.json`。这些是已经训练好的 NumPy/scikit-learn 对象和矩阵，不是适合关系查询的业务表，因此使用 joblib 比把大量数组拆成 SQLite 表或 BLOB 更直接。SQLite 更适合后续保存反馈、运行历史和可查询元数据。二进制文件只应从本软件本机生成和读取，不要加载不可信来源提供的 joblib 文件。

画像构建分为两层：全部库内文献先在本地生成确定性的数值画像；启用 `profile.ai_summary` 时，AI 会按默认每批 50 篇读取全部合格文献的标题、作者、期刊、摘要和加入时间，逐批提取证据后再做一次全局综合。分批结果写入磁盘缓存，避免失败后从头消耗 Token。`current.json` 的 `summary_source` 会明确记录 `local` 或实际 AI provider/model。

## AI 接口切换

在 `ai.providers` 下增加任意 OpenAI 兼容服务，再修改 `active_provider`：

```yaml
ai:
  enabled: true
  active_provider: my_provider
  providers:
    my_provider:
      type: openai_compatible
      api_mode: chat_completions
      structured_output: json_schema
      base_url: https://your-provider.example/v1
      api_key: ${MY_PROVIDER_API_KEY}
      model: your-model-name
      extra_headers: {}
      generation_params: {}
```

官方 OpenAI 接口建议使用 `json_schema`；部分兼容服务只实现了旧式 JSON mode，可改成 `json_object`，再不支持则设为 `none`，软件仍会从文本中提取 JSON。`generation_params` 可传入具体服务支持的生成参数。接口返回异常时会重试并拆分批次；个别文献仍失败时会保留其机器评分。错误会记录在当次 `manifest.json` 与 `review.html`，不会静默丢失。

## 自动运行

项目已经附带两种方案：

- **GitHub Actions**：最省心，适合愿意把配置放在 GitHub Variables、密钥放 Secrets 的情况。工作流会缓存画像和去重状态，并上传每次审核报告。参见 [部署说明](docs/deployment.md)。
- **本机 Windows 计划任务**：数据和密钥都留在本地，适合电脑每天会开机的情况；机器关机时会在下次可用时补跑。

不建议把它直接做成普通 ChatGPT 定时任务：该流程需要稳定访问 Zotero/SMTP 密钥、保存二进制画像和跨日去重状态，还要执行确定性的本地筛选。ChatGPT 更适合参与 AI 评审，而不是充当整个任务的持久运行环境。

## 数据目录

```text
data/
├── metadata_cache.sqlite3 # DOI 摘要补全正/负缓存
├── profile/
│   ├── current.joblib     # 可复用的二进制画像
│   ├── current.json       # 画像指标与文本说明
│   └── current.txt
├── journal_suggestions.json
├── state.json             # 已发送指纹与最后成功时间
└── runs/<UTC 时间>/
    ├── manifest.json
    ├── profile_used.json
    ├── fetched.json
    ├── machine_candidates.json
    ├── ai_candidates.json
    ├── selected.json
    ├── review.html
    ├── email.html
    └── email.txt
```

## 隐私与成本

本地数值画像不会上传。若启用 `profile.ai_summary`，画像更新时配置的 AI 服务会收到全部合格 Zotero 文献的标题、作者、期刊、摘要和加入时间；附件 PDF 与笔记不会发送。每日复评时，AI 会收到结构化画像以及机器筛出的新文献标题、作者、期刊和摘要。请根据所选 API 服务的隐私政策决定是否启用；关闭 AI 后仍可完成本地画像、抓取、机器筛选和邮件渲染。

## 测试

```powershell
uv run pytest
```

## License

MIT
