# 安装、试运行与停用

## 按用途安装

只制作单本学习包时，单独安装 deep-book-tutor 即可。要定时或批量制作，把两份已核对校验值的压缩包解压到同一个技能根目录，得到同级的 `deep-book-tutor/SKILL.md` 和 `giometry-agent/SKILL.md`。不要多套一层同名目录。首次使用或升级后重新加载宿主，核对调用的是哪一处副本。以下命令从 giometry-agent 目录运行。

1. 使用 Python 3.10 或更新版本，安装 Codex CLI 并用执行任务的账号登录。用同一个 Python 运行 `python -m pip install playwright` 和 `python -m playwright install chromium`。制作正文型 PDF 时另需 pdftotext 或 pypdf。扫描页须先取得可靠文字。
2. 执行 `python -X utf8 scripts/agent.py doctor`。逐项读 JSON。storage 试写本机计划目录，tutor 核对同级协议 1、抽取和构建模块与阅读器文件，browser 实际启动 Chromium，model 核对 CLI 登录状态。local_ready 只表示这些基础项通过。PDF 单列，模型额度、真实调用和成品质量尚未验证。缺少制作能力时可用 create 清点，不能启动或宣称已交付。
3. 按授权选择附加项。定时用户加 `--check-scheduler`，在 Windows 以当前用户创建并注销一个七天后到期的测试任务。若被强行中断，核对任务计划程序中指向临时 probe 目录的 Giometry-Agent 任务，确认归属再清理。获准访问公共镜像时加 `--check-network`，只向内置 Crito 地址请求 HEAD，不下载书或上传私人数据。两项默认显示 null，未测不能视为通过。镜像可达也不能证明具体版本、私人站或模型可用。
4. 用 `python -X utf8 scripts/agent.py list` 核对旧计划。首次试跑可把自己写的完整短文保存成当前目录的 `示例.md`，执行 `python -X utf8 scripts/agent.py create "示例.md" --calls 4`。检查草稿里只有该文件、状态 draft、registered 为 false。获得对模型处理正文和用量的授权后，把返回的 id 代入 `python -X utf8 scripts/agent.py start ID --allow-model`。用 show 核实结果，打开 entry、做一次自查并刷新续读。失败先看 error，额度耗尽按原计划恢复。此例不绑定书屋、不公开。

## 升级、卸载与恢复

M4 等旧版没有 disable。先把核验后的新版双包解压到独立暂存目录，用原 Windows 账号，在暂存的 giometry-agent 目录执行下述 disable。保持原计划目录不动。触发器按原计划路径和账号识别。确认停用成功、在途进程退出并完成备份后，再替换旧安装。不可先覆盖正在执行的脚本。

- 暂停单项用 `pause ID`。卸载或升级前先停止新建和启动，执行 `python -X utf8 scripts/agent.py disable`。它遍历当前用户的本机计划，暂停运行项、注销属于这些计划的触发器，保留断点和成果。若 stopped 为 false，逐项处理错误，等在途进程退出后重试。核对系统任务列表中是否还有指向旧安装或遗失账本的任务，不能据此命令推断其他设备已停。已提交请求仍可能扣费。
- 本机停用不撤销书屋授权，也不撤下作品。永久退役时先在书屋停用或撤销对应设备和计划，核对远端回执、待审核与已公开作品。离线时明确标记尚未确认的操作。备份技能版本、原书、整个 `~/.giometry-agent/` 私人目录和阅读器导出的学习记录，按敏感资料隔离保管。不要把凭据或账本混入安装包。
- 只替换或移走对应技能目录。普通单本用户可保留 deep-book-tutor。重装后重新 doctor、list、show，逐项核对原 ID、断点、时区、回执与授权。使用原账号、原设备和原计划路径，不复制到第二台并行运行。保留最新账本，禁止用旧备份直接覆盖现状或恢复 active 自动运行。必须恢复时先隔离调度和网络，在原设备运行 disable 后逐笔核对备份后的执行、撤权和下架，无法确认的保持停用。已撤权须重新配对并经会员授权。
- 需要回滚时保持停用，成对还原与账本兼容的技能，核对服务端仍执行撤权与禁发规则。旧版不认识当前格式或权限时仅使用兼容版本查阅成果。确认仍获授权且需要继续时只启动原 ID 一次，核对唯一任务和下次时间。不要重建相同计划，也不要批量删除前缀相同的系统任务。
