# Zotero Radar 第一次全流程测试指南

这套测试把 Zotero、公开文献来源、本地筛选、AI 和邮箱分开验证，最后再串成完整流程。请在 PowerShell 中执行命令；项目根目录固定为 `E:\codex\zotero-radar`。

## 0. 测试目标与建议参数

第一次测试建议：

- 只关注材料科学、计算材料与 AI，不启用 Europe PMC。
- 抓取最近 14 天，避免刚好没有新论文。
- 机器初筛最多 15 篇，最终最多保留 5 篇，控制首轮 API 消耗。
- 先生成但不发送邮件，人工查看结果后再发送同一份留档，避免重复调用 AI。

验证通过后，再把窗口和数量恢复为日常配置。

## 1. 准备三个账户信息

### 1.1 Zotero

当前版本读取的是已经同步到 Zotero 云端的文献库，不直接读取本机 `zotero.sqlite`。请先在 Zotero 客户端确认同步完成。

1. 打开 [Zotero API Keys](https://www.zotero.org/settings/keys)。
2. 页面会显示数字形式的 **User ID**，它不是用户名。
3. 新建一个专用 key，例如命名为 `Zotero Radar`。
4. 只授予个人文献库的读取权限，不需要写入、修改或删除权限。
5. 记下 User ID 和生成的 key；key 离开页面后可能无法再次完整查看。

如果使用群组库，把 `library_type` 改为 `group`，并把 `library_id` 填为数字 Group ID。

### 1.2 AI API

首测默认使用 OpenAI Responses API：

```yaml
ai:
  enabled: true
  active_provider: openai
  language: zh-CN
  batch_size: 5
  providers:
    openai:
      type: openai_compatible
      api_mode: responses
      structured_output: json_schema
      base_url: https://api.openai.com/v1
      api_key: ${OPENAI_API_KEY}
      model: gpt-5.6-luna
      timeout_seconds: 90
      max_retries: 3
      extra_headers: {}
      generation_params: {}
```

如果使用其他 OpenAI 兼容服务，只需改 `base_url`、`model` 和环境变量名。第三方服务不支持 Responses 或严格 JSON Schema 时，依次尝试：

```yaml
api_mode: chat_completions
structured_output: json_object
```

仍不支持时可把 `structured_output` 改为 `none`。接口抽象不变，后续更换供应商不影响画像、抓取和邮件模块。

### 1.3 发件邮箱

首测优先建议使用 QQ 邮箱授权码或 Gmail 应用专用密码，不要填写邮箱网页登录密码。

QQ 邮箱示例：

```yaml
email:
  enabled: true
  sender: ${SMTP_SENDER}
  sender_name: Zotero Radar
  recipients: ["${EMAIL_RECIPIENT}"]
  subject_prefix: "每日文献雷达"
  smtp_host: smtp.qq.com
  smtp_port: 465
  security: ssl
  password: ${SMTP_PASSWORD}
  send_empty: false
```

Gmail 示例只需改为：

```yaml
smtp_host: smtp.gmail.com
smtp_port: 465
security: ssl
```

Gmail 账户需要开启两步验证并创建应用专用密码。当前版本使用 SMTP 密码/授权码登录，尚未实现 OAuth2，因此不建议把要求 OAuth2 的 Outlook.com 作为第一次测试邮箱。

## 2. 安装并生成配置

```powershell
Set-Location E:\codex\zotero-radar
uv sync --extra dev
uv run zotero-radar init
```

如果已经有 `config.yaml`，`init` 会保护它而不覆盖。确实要重新生成模板时才使用 `uv run zotero-radar init --force`。

`config.yaml` 和 `secrets.env` 都已被 Git 忽略。`config.yaml` 中继续保留 `${环境变量}` 占位符，真实值统一写入 `secrets.env`；不要在聊天或问题报告中粘贴密钥。

## 3. 填写本地密钥文件

`init` 会在项目根目录生成 `secrets.env`。打开它，把等号右侧的示例替换为真实值：

```dotenv
ZOTERO_USER_ID=你的数字 User ID
ZOTERO_API_KEY=你的 Zotero 只读 key

OPENAI_API_KEY=你的 AI API key
OPENALEX_API_KEY=

SMTP_SENDER=你的发件邮箱
SMTP_PASSWORD=邮箱授权码或应用专用密码
EMAIL_RECIPIENT=你的收件邮箱
```

程序每次启动都会自动读取与 `config.yaml` 同目录的 `secrets.env`。不需要重新打开或设置 PowerShell 环境变量。OpenAlex API key 是可选项，没有就保持空白。系统环境变量若存在同名项，会覆盖文件中的值，方便以后部署到 GitHub Actions。

`secrets.env` 是普通文本，不加密；它已被 `.gitignore` 排除。不要提交、分享或截图展示这个文件。

## 4. 修改 `config.yaml` 的首测参数

### 4.1 Zotero 与画像

先保持全库读取：

```yaml
zotero:
  library_id: ${ZOTERO_USER_ID}
  library_type: user
  api_key: ${ZOTERO_API_KEY}
  include_collections: []
  exclude_collections: []
```

画像参数保持默认即可：14 天更新一次，近期窗口 120 天，近期兴趣权重 0.30。离群判断采用保守策略，默认仅对局部语义密度最低约 5% 的文献降权，其最低权重为 0.15；如果结果仍被某个无关收藏夹明显干扰，再用 `exclude_collections` 排除它。

### 4.2 材料 + AI 期刊

首测把下面四个期刊的 `enabled` 改为 `true`：

- npj Computational Materials
- Computational Materials Science
- Acta Materialia
- Nature Machine Intelligence

保留 `providers: [crossref, openalex]`。不要增加 `europe_pmc`，它主要服务生命科学和生物医学。

为保证首测有样本，把来源窗口临时改为：

```yaml
sources:
  lookback_days: 14
  overlap_hours: 24
  per_journal_limit: 100
  providers: [crossref, openalex]
```

### 4.3 首测筛选规模

```yaml
screening:
  machine_candidate_limit: 15
  daily_limit: 5
  min_machine_score: 0.03
  min_final_score: 35
  machine_weight: 0.35
  ai_weight: 0.65
  max_per_journal: 3
  library_neighbor_count: 20
```

这里降低阈值只是为了观察首轮评分分布，并不代表正式推荐标准。

## 5. 配置检查

```powershell
uv run zotero-radar doctor
```

预期看到“配置格式：正常”。这个命令只检查配置完整性和本地状态，不会访问外部服务，也不会发送邮件。

如果此时还不想配置 AI，可运行 `uv run zotero-radar doctor --no-ai`；不过邮箱启用时仍需填好邮箱配置。也可以暂时把 `email.enabled` 改为 `false`，待第 10 步再启用。

## 6. 单独测试 Zotero 并生成本地画像

先不调用 AI：

```powershell
uv run zotero-radar profile --force --no-ai
```

这个命令用于验证 Zotero 读取和本地数值画像，`summary_source` 会是 `local`，不应把这份短文本当作最终 AI 画像。确认本地统计正常后，再执行：

```powershell
uv run zotero-radar profile
```

程序会复用刚生成的向量，只调用一次 AI，把全库统计和代表文献整理成结构化画像；完成后 `summary_source` 应显示实际 provider/model。

成功后应生成：

- `data/profile/current.joblib`：本地向量模型和画像中心。
- `data/profile/current.json`：结构化画像、主题簇和统计数据。
- `data/profile/current.txt`：方便阅读的纯文本画像。

打开文本画像：

```powershell
Invoke-Item .\data\profile\current.txt
```

重点判断：长期主题是否以材料、性质预测、计算/实验方法、机器学习等为主；近期主题是否符合最近几个月的兴趣；偶发的生命科学或其他主题是否只占很小比例。

如果这里报 401/403，优先检查数字 User ID、只读 key 和 Zotero 云端同步；如果文献数明显偏少，检查文献类型和收藏夹过滤设置。

## 7. 查看画像产生的期刊建议

```powershell
uv run zotero-radar journals --limit 20
Invoke-Item .\data\journal_suggestions.json
```

这个列表不是自动启用清单。请人工确认建议期刊是否真的希望每天追踪，再把名称和 ISSN 加到 `sources.journals`。首轮可以先保留前述四本，后续根据画像建议逐步增减。

## 8. 单独测试公开文献抓取

```powershell
$testUntil = (Get-Date).ToString("yyyy-MM-dd")
$testSince = (Get-Date).AddDays(-14).ToString("yyyy-MM-dd")
uv run zotero-radar fetch --since $testSince --until $testUntil --output .\data\first-test-fetched.json
Invoke-Item .\data\first-test-fetched.json
```

检查内容中是否有标题、作者、期刊、发布日期、DOI/网页链接；摘要允许为空。相同 DOI 或标题会在 Crossref 与 OpenAlex 之间合并。

如果是 0 篇：确认至少一个期刊 `enabled: true`、ISSN 无误，并把日期窗口临时扩大到 30 天。某一个来源报错但另一个有结果时，软件会继续运行并把错误留档。

## 9. 单独测试本地机器筛选

```powershell
uv run zotero-radar screen --input .\data\first-test-fetched.json --output .\data\first-test-machine.json --no-ai
Invoke-Item .\data\first-test-machine.json
```

预期最多保留 15 篇。可查看每篇的机器总分和长期兴趣、近期兴趣、库内近邻、期刊偏好、标题证据、证据充分度等分项。证据充分度仅用于审计，不直接降低相关性；此步骤完全不调用 AI。

## 10. AI 审查演练，但暂不发邮件

`--dry-run` 只用于定位抓取、评分或渲染问题，不算端到端测试完成。Zotero Radar 的完整测试必须继续执行第 11 步，实际发送同一份留档并确认邮箱收到；除非测试者明确要求，否则不能以审核页生成成功代替邮件验收。

确保 `ai.enabled: true`，然后运行：

```powershell
uv run zotero-radar run --dry-run
```

它会执行抓取、机器初筛、AI 复评、最终选择、摘要/匹配理由生成和邮件渲染，但不会发信，也不会把论文标记为已发送。

找到最新运行目录并打开审核页：

```powershell
$latestRun = Get-ChildItem .\data\runs -Directory |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 1
Invoke-Item ($latestRun.FullName + "\review.html")
Invoke-Item ($latestRun.FullName + "\email.html")
```

重点审核：

- `manifest.json` 中是否有 `source_errors` 或 `ai_errors`。
- `machine_candidates.json` 的前 15 篇是否大体合理。
- `ai_candidates.json` 中 AI 分数、中文简要总结和匹配理由是否有区分度。
- `selected.json` 是否不超过 5 篇，且没有被单一宽泛期刊占满。
- `email.html` 的标题、链接、摘要、画像说明和模型信息是否完整。

如果没有论文达到阈值，先看候选评分分布，不要急着继续降低阈值；这本身可能说明期刊选择过宽或当天没有真正相关论文。

## 11. 发送刚才那一份结果

确认邮箱配置并把 `email.enabled` 设为 `true`。继续使用第 10 步的 `$latestRun`：

```powershell
uv run zotero-radar send --run-dir $latestRun.FullName
```

这个命令直接发送已经审核过的留档，不会再次抓取或调用 AI。收到邮件后检查网页链接、中文字符、移动端排版和垃圾邮件目录。

只有邮件实际收到并正常渲染后，本轮才可标记为“完整测试成功”。如果 AI 结果已经生成，应优先使用这个 `send --run-dir` 命令，不要为了补测邮件而重新运行抓取和 AI 复评。

注意：`send` 会把该留档中的最终论文加入已发送历史，防止下一次日报重复推荐。

## 12. 恢复日常参数并做一次正式运行

首测满意后建议恢复：

```yaml
sources:
  lookback_days: 3
  per_journal_limit: 200

screening:
  machine_candidate_limit: 40
  daily_limit: 10
  min_machine_score: 0.08
  min_final_score: 45
  max_per_journal: 4

ai:
  batch_size: 8
```

正式运行命令：

```powershell
uv run zotero-radar run
```

第一次正式运行成功后，再配置 Windows 计划任务或 GitHub Actions，避免把尚未验证的账户和评分问题带入自动任务。

## 13. 后续优化时需要保留的材料

如果推荐结果需要调优，可以提供以下文件；它们不应包含账户密钥：

- `data/profile/current.json`
- 最新运行目录的 `manifest.json`
- `machine_candidates.json`
- `ai_candidates.json`
- `selected.json`

同时说明哪些论文“应该入选但没入选”、哪些“入选了但不相关”。这两类人工反馈比单独说“结果不准”更适合调整近期权重、离群权重、机器阈值、AI 提示词与期刊范围。

不要分享 Zotero key、AI key、SMTP 授权码，或包含真实密钥的终端截图。

## 常见错误速查

| 现象 | 最常见原因 | 处理方式 |
|---|---|---|
| Zotero 401/403 | User ID 填成用户名、key 权限错误 | 回到 API Keys 页面核对数字 ID 和只读权限 |
| 画像文献很少 | Zotero 未同步、文献类型不在列表、收藏夹过滤过严 | 先同步，清空收藏夹过滤并检查 `item_types` |
| 抓取 0 篇 | 期刊未启用、ISSN 错误、窗口太短 | 启用期刊并临时扩大到 30 天 |
| AI 401 | API key 无效或账户无 API 权限 | 更换正确 key，确认 API 账户可用 |
| AI 404/model not found | 模型名或 `base_url` 与供应商不匹配 | 按供应商控制台填写，第三方可切换 Chat Completions |
| AI JSON 解析失败 | 第三方不支持严格 Schema | 改为 `json_object`，仍失败再改 `none` |
| SMTP 535 | 填了网页登录密码、SMTP 未开启 | 使用授权码/应用专用密码并启用 SMTP |
| 邮件未收到 | 进入垃圾邮件、发件服务限流 | 检查垃圾邮件和邮箱安全日志，再看运行日志 |
