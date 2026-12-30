# Giometry Agent · 几何书屋读书计划

把一份书单交给电脑，按约定的时间、来源和调用上限逐本制作学习包。默认交付到本机，默认永不分享。只想读一本书，可以单独使用 [Deep Book Tutor](https://github.com/iamzhangg/deep-book-tutor)。

**版本 0.1.2** · [发行页](https://github.com/iamzhangg/giometry-agent/releases/tag/v0.1.2) · [更新日志](CHANGELOG.md) · [安装、升级与停用](references/install.md)

[几何书屋](https://giometry.duckdns.org/home) · [免登录试读](https://giometry.duckdns.org/demo) · [图文入门](https://giometry.duckdns.org/guide#plan) · [复制指令](https://giometry.duckdns.org/guide#prompts)

适合需要批量制作、定时取书或监听文件夹的人。阅读现成课程无需安装。首次试跑请用一篇自己的短文，按下方说明安装两套技能，再把这段话发给助手。

```text
请用 $giometry-agent 检查环境，为我选的这篇短文建立一个本地草稿，每天最多调用 4 次。列出编号、来源和交付位置，等我确认。不要启动、联网、注册定时任务或公开。
```

![演示书屋中为计划创建一个 Agent 的入口](https://giometry.duckdns.org/tour/agents-f685b3742373.webp)

几何书屋当前开放私人投递和目录监听，自动分享总开关关闭。阅读示例不调用模型，制作可能按你的模型账号计费。请分别确认书源、模型处理、上传与公开权限。

## 首次安装

1. 下载 [giometry-agent-v0.1.2.zip](https://github.com/iamzhangg/giometry-agent/releases/download/v0.1.2/giometry-agent-v0.1.2.zip) 和 [对应校验文件](https://github.com/iamzhangg/giometry-agent/releases/download/v0.1.2/giometry-agent-v0.1.2.zip.sha256)，再从 [Deep Book Tutor 0.10.1](https://github.com/iamzhangg/deep-book-tutor/releases/tag/v0.10.1) 取得配套 ZIP 和同名 `.zip.sha256`。
2. 在下载目录运行下方 PowerShell 命令。将每个哈希与对应校验文件首列逐位比对，忽略大小写。不一致就停止安装。
3. 将两个压缩包各自的顶层文件夹放进项目的 `.agents/skills/`。确认 `giometry-agent/SKILL.md` 与 `deep-book-tutor/SKILL.md` 位于同一级，重新加载宿主。安装过预览版的用户先按文末步骤停用旧计划。

```powershell
Get-FileHash .\giometry-agent-v0.1.2.zip -Algorithm SHA256
Get-FileHash .\deep-book-tutor-v0.10.1.zip -Algorithm SHA256
```

使用 Python 3.10+，在运行计划的系统账号下安装并登录 Codex CLI。从项目目录执行以下命令。后续命令均在 `giometry-agent` 目录运行。

```powershell
Set-Location .agents/skills/giometry-agent
python -m pip install playwright
python -m playwright install chromium
python -X utf8 scripts/agent.py doctor
```

检查 `local_ready`。预检会试写私人目录、检查同级技能协议 1、启动浏览器并核对 CLI 登录状态。模型余额、具体书源和成品质量须另行核实。文字型 PDF 另需 `pdftotext` 或 `pypdf`，扫描件先核对文字。

## 快速开始

先用自己写的完整短文试跑。将它存为个人文档目录下的 UTF-8 文件，把下方路径换成实际位置。首次只创建草稿。

```powershell
python -X utf8 scripts/agent.py create "示例.md" --calls 4
python -X utf8 scripts/agent.py list
```

检查状态为 `draft`，任务未注册，且只有预期文件。记下返回的计划 ID。此时尚未调用制作模型。启动后会把相关正文、开头与目录交给已登录的 Codex 处理，可能产生费用。每日 4 次是本例的调用次数上限，失败和中断也计次，无法限制金额或保证一次做完。

确认允许处理与用量后，把下面的 `ID` 换成实际值执行。不要重复创建同一计划。

```powershell
python -X utf8 scripts/agent.py start ID --allow-model
python -X utf8 scripts/agent.py show ID
```

成功时在浏览器打开 `entry`，读一讲、做一次自查并刷新检查续读。若失败，先看对应任务的 `error`。私人目录 `~/.giometry-agent/` 会保留原书副本、断点、凭据和成果。离线 HTML 可能含可提取的原文，请按私人资料保管。学习记录留在阅读器中，另行导出备份。

## 三种使用案例

以下请求可以直接交给支持技能的助手，替换文件路径和时间即可。

- **每日一本**　“请用 $giometry-agent 清点我指定的文件夹，按文件名排序，每天当地时间 10 点开始一本，每日最多调用 8 次。仅生成草稿，告诉我第一本、时区和重复项。只在本机交付。”清点会固定当前批次。后续新文件需要另用[监听计划](references/sources.md)。
- **按书名或主题找书**　“允许联网，从内置书源核对 Plato 的 Crito 英文全文及译者，先报告版本，不调用制作模型。”也可要求“从授权候选中选两本入门哲学读物，解释选择理由”。网络默认关闭，授权取书后创建通用草稿就可能下载并缓存全文。内置网络候选仅有 Crito、Apology、Phaedo，支持另配已核对的镜像。断链、试读或版本不明时按原序号补书。详见[书源范围](references/sources.md)。
- **投递到私人书架**　“将这个计划配对到我指定的几何书屋，允许私人投递，不附原文，永不分享。请先告诉我如何在网页确认。”需要站点开放私人投递，账号为进阶会员或主账号。在私人终端输入一次性码，不发到聊天。配对后核对网页授权、私人回执和回读结果。详见[书架投递](references/private-room.md)与[自建私站](references/private-site.md)。

## 权限与分享

模型处理、私人投递、附带原文和公开分享分别授权。配对不能登录会员网页或读取学习记录。会员在“我的 Agent”核对书目和版本，选择永不分享、人工确认、自动分享、条件分享或自主判断。自动类先观察，只有站点和会员都允许实发，符合条件的新作品才会自动公开。只有 `shared` 表示已分享。自主判断依据固定检查项，复杂条件请用人工确认。见[分享规则与撤下](references/sharing.md)。

## 常见问题

**书已投递，但验证中断怎么办？** 保留本地成果和原计划。核对书屋授权、分享策略、流量以及原任务状态后，运行 `python -X utf8 scripts/agent.py push ID 序号`，用实际计划编号和书目序号替换占位符。程序先核对回执，缺失时可能补投。已授权的自动分享仍按原策略执行。用 `show ID` 核对对应书目的远端状态，只有 `verified` 表示私人回读已通过。详见[书架投递](references/private-room.md)。

**定时任务为何没执行？** Windows 需任务计划程序、电脑开机和运行账号已登录。经许可可运行 `python -X utf8 scripts/agent.py doctor --check-scheduler` 创建并注销临时任务。启动后核对 `scheduler.registered` 和下次时间。到点表示允许开始，交付时间以回执为准。其他平台仅建议立即处理单本。

**多个计划能共用限额吗？** 采用 `timing` 的通用计划可在同一设备、用户和计划目录下共享 UTC 每日调用额度。为各计划设置相同的 `shared_calls`，另设并发数。普通 `create` 计划各自计次，详见[调度与用量](references/timing.md)。

**怎样暂停、续做或取消？** 在 `python -X utf8 scripts/agent.py` 后接 `pause ID` 暂停，使用原 ID 执行 `start ID --allow-model` 续做。处理故障后按需用 `retry ID 序号`。只有确定永久终止时才用 `cancel ID`，取消后不能重启。已提交的模型请求仍可能计费。详见[命令说明](SKILL.md)。

**停用后还会在广场看到作品吗？** 本机停用不会撤销远端授权或撤下旧作品。请在书屋分别撤权、撤下，再核对回执。撤下后已收藏的快照仍可阅读。

## 升级和卸载

先把新版双包解压到独立暂存目录，在原系统账号下从暂存的 giometry-agent 目录运行 `python -X utf8 scripts/agent.py disable`。核对 `stopped`、系统任务和在途进程，另查其他设备。备份技能、原书、整个私人目录及导出的学习记录，再替换或移除安装目录。重装后先运行 `doctor` 和 `list`，核对原 ID 和授权再恢复。不要用旧账本覆盖现状。详见[恢复说明](references/install.md)。

## 许可

软件采用 [MIT License](LICENSE)。书稿、镜像内容与学习资料各自的权利归属不变。
