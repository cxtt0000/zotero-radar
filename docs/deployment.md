# 自动部署说明

## 方案 A：GitHub Actions

这是最省维护的方案，适合每天一次的个人文献日报。仓库已经包含 `.github/workflows/daily.yml`，默认每天北京时间约 08:30 运行；GitHub 的定时调度使用 UTC，并可能有少量排队延迟。

1. 把项目推送到你自己的私有 GitHub 仓库。
2. 在仓库 Settings → Secrets and variables → Actions 中创建 Secrets：
   - `ZOTERO_USER_ID`
   - `ZOTERO_API_KEY`
   - `OPENAI_API_KEY`
   - `SMTP_SENDER`
   - `SMTP_PASSWORD`
   - `EMAIL_RECIPIENT`
   - 可选：`OPENALEX_API_KEY`
   - 可选：`SEMANTIC_SCHOLAR_API_KEY`（无 key 也可使用公开额度）
3. 把已经人工审核好的完整 `config.yaml` 内容保存为 Repository variable `ZOTERO_RADAR_CONFIG`。配置中继续使用 `${ZOTERO_API_KEY}` 这类占位符，不要把密钥直接写进去。
4. 如果此前已经在本机实际发送过邮件，可临时把本机 `data/state.json` 的 Base64 内容保存为 Repository variable `ZOTERO_RADAR_BOOTSTRAP_STATE`。它只会在云端没有 runtime cache 时使用；第一次云端运行成功并保存缓存后，应删除该变量，避免以后误用过期状态。
5. 如需先审核，可手动用 `dry_run: true` 运行一次并下载 `zotero-radar-run-...` artifact；这只是调试，不算完整验收。
6. 完整云端测试必须再以 `dry_run: false` 运行并确认邮件实际收到。后续端到端测试也默认包含真实邮件发送，除非测试者明确要求跳过。

工作流用带版本号的滚动 cache 保存 `data/profile`、`data/state.json` 和 `data/metadata_cache.sqlite3`。每天恢复最近缓存并在结束时写入新缓存，因此 `profile.refresh_days: 14` 会在云端正常生效，已经找到的摘要也不会重复请求；失败途中产生的 AI 分批画像缓存会保留，下一次可以续跑。每次运行还会把这些运行状态作为私有 runtime artifact 备份 21 天，把完整审核目录作为 artifact 保存 30 天。

如果某次 `dry_run` 的结果已经满意，不要重新执行抓取和 AI。手动运行 `Zotero Radar send existing report`，填写原 `Zotero Radar daily` 的 run ID；该工作流会下载现成报告、真实发送邮件并更新云端已发送历史，不调用 AI。

cache 仍不是永久数据库。如果缓存被平台清理，软件会自动从 Zotero 重建画像；可从最近的 runtime artifact 人工恢复。首次云端运行没有本机缓存，也会执行一次完整画像构建。手动运行工作流时，`force_profile` 默认关闭，只有明确需要提前重建画像时才打开。

## 方案 B：Windows 本机计划任务

适合更重视隐私，且电脑通常每天开机的情况。先在交互式终端中完成一次 `uv run zotero-radar run --dry-run`，然后以普通 PowerShell 运行：

```powershell
.\scripts\install_windows_task.ps1 -ProjectPath "E:\path\to\zotero-radar" -DailyAt "07:30"
```

脚本会创建当前用户的每日计划任务，并启用“错过后尽快补跑”。任务仅在当前用户登录时运行，避免把邮箱或 API 密钥写入计划任务参数。请确保这些密钥已经写入当前用户的 Windows 环境变量，而不只是某个临时终端。

卸载任务：

```powershell
Unregister-ScheduledTask -TaskName "Zotero Radar Daily" -Confirm:$false
```

## 方案 C：常开 Linux 主机

在服务器项目目录中创建只允许当前用户读取的环境变量文件，并使用 cron 或 systemd timer 运行：

```text
30 7 * * * cd /opt/zotero-radar && /usr/local/bin/uv run zotero-radar run >> data/scheduler.log 2>&1
```

cron 使用服务器本地时区。服务器方案的数据持久性最好，也便于集中备份 `data/profile`、`data/state.json` 和运行报告。

## 为什么不首选 ChatGPT 定时任务

这个任务不只是“每天问一次 AI”：它需要可持久化的二进制画像、跨日发送历史、多个开放 API 的增量窗口、SMTP 密钥以及确定性的本地向量计算。把 ChatGPT 作为其中可替换的 AI API 很合适；让普通聊天定时任务承担整个运行时，会使状态、密钥和审计文件的管理更脆弱。
