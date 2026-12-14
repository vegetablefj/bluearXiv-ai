# bluearXiv

自动跟踪 arXiv 指定学科的论文，生成中文摘要和关键词精选日报。

## 核心功能

- **自动抓取**：工作日从 arXiv 获取最新公告，同一批论文只发布一期。
- **中文摘要与精选**：AI 根据 arXiv 原摘要译写中文摘要，并按跟踪关键词的相关性筛选论文。
- **多格式输出**：自动生成结构化的 LaTeX (`latest.tex`) 和 HTML 网页 (`docs/`)。
- **自动部署**：通过 GitHub Actions 工作流，每日自动运行并将生成的网页部署至 GitHub Pages。

## 自动运行与部署

系统通过 GitHub Actions 实现全自动化流程：
- **定时触发**：工作日北京时间 13:23 首次检查，16:23 和 20:23 复查。即使 GitHub Actions 延迟到次日，仍会检查并发布 arXiv 最新可用批次。日报使用该批次的北京时间日期，重复检查会跳过已发布的同一批次。
- **自动补录**：定时任务和普通手动发布处理完最新批次后，会在 `main` 上核对 arXiv 最近 5 个公告批次。即使最新一期已发布，也会按公告日期和论文 ID 查漏，从最早的缺刊开始生成摘要、精选和归档页。某一期失败时，其他成功的补录仍会发布。后续运行会重试仍在近期列表内的缺刊。QQ 只播报北京时间当天的日报。
- **日报日期**：以 arXiv 公告批次对应的北京时间日期为准。日期筛选和手动预览使用此日期。已经分享的旧归档链接仍指向原来那一期，即使链接中的日期与页面标题不同。
- **手动触发**：在 GitHub Actions 中可通过 `date` 核对目标日报日期（北京时间，`YYYY-MM-DD`）。实时抓取使用 arXiv 最新公告。
- **测试和复用**：`test_mode` 用示例中文摘要生成最多三篇论文的测试产物，仅供下载预览。勾选 `skip_fetch` 时填写 `source_run_id`，复用本仓库七天内的 `arxiv-source` 产物。正式发布接受当前或更新的公告批次。
- **补录历史日报**：手动运行时勾选 `backfill` 并填写日期，从 arXiv 近期公告恢复缺失的一期。可同时勾选 `test_mode` 预览。正式补录只更新网页归档，不覆盖最新 TeX 或再次发送 QQ。
- **网页部署**：成功生成的 HTML 通过仓库的 GitHub Pages 发布。

## 本地网页预览

在仓库根目录运行 `python -m http.server 8765 --bind 127.0.0.1 --directory docs`，然后访问 [本地首页](http://localhost:8765/)。现有日报可以直接预览。只重建归档首页时运行 `python scripts/generate_html.py --index-only`。

## QQ 群日报接口

在仓库根目录预览指定一期的群播报：

```bash
python -m scripts.qq_daily_report --date 2026-12-01
```

先发一条开场、统计和日报链接，再逐篇发送精选。每篇以 arXiv 原文链接开头，附带序号的标题、作者、分类和摘要。摘要过长时，群里显示节选，完整摘要可在日报中查看。`--docs-dir` 可指定单次生成产物中的 `docs` 目录。

确认当日没有新论文时，可以用 `--no-new-articles` 生成「今天arXiv没有新文章」的文案。当天有新论文但没有精选时，播报仍会包含论文总数和分学科统计。

需要实际试发时，在运行环境设置 `QQ_BOT_APP_ID`、`QQ_BOT_APP_SECRET`、`QQ_BOT_GROUP_OPENID`，并显式加上 `--send`。如果中途失败，接口会停止并显示此前已受理的条数。重试前先在群里核对已收到的消息。

自动播报使用仓库的 Actions Secrets 中同名的三项配置。工作日定时任务首次推送当期日报后，会等公开网页返回该版本，再提交群消息。发送前会再次核对北京时间日期。20:23 的复查成功取得当天批次且跟踪范围内为零篇时，会发「没有新文章」。手动运行、重跑和历史补录均跳过群播报。手动 `test_mode` 的报表产物包含 `qq-preview.txt`，供检查群消息文案。

## 输出文件

运行成功后，您将获得：
- **LaTeX 文档**：仓库中的 `latest.tex` 为最新一期，单次运行的 TeX 文件也包含在 GitHub Actions 产物中。
- **网页报告**：`docs/index.html`（导航页）与 `docs/daily_YYYY-MM-DD.html`（每日详情），可通过 GitHub Pages 访问。
- **中间数据**：`data/raw/` 目录下的各类 JSON 数据文件。

## 配置说明

1.  **学科与关键词**：
    - 在 `config/categories.txt` 中定义跟踪的学科类别（每行一个）。
    - 在 `config/keywords.txt` 中添加筛选关键词（每行一个）。

2.  **API 密钥**（用于 GitHub Actions）：
    在仓库设置中添加以下 Secrets：
    - `DEEPSEEK_API_KEY`
    - `MODEL_SCOPE_API_KEY`
    - 目前仅支持使用DeepSeek API
