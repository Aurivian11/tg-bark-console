# 服务器验证记录

验证日期：2026-11-04（北京时间）。

## 验证方式

在 Debian 12 x86_64 服务器的隔离目录中验证。基线是 GitHub 提交 `c3a0c9b81f22afd1907a0745917ebb9fd30a00ec`：读取仓库全部 37 个文件，复用同一服务器上哈希一致的文件并补齐差异，逐文件核对 Git blob SHA。随后在隔离副本修复以下问题，使用全新 Python 虚拟环境重新安装依赖；没有把生产配置或 Telegram 会话复制进测试环境。

## 修复的问题

- 新机安装时，私有 umask 导致静态资源目录及 Python 环境无法被非 root 服务账号读取、执行。现在明确设置代码目录权限，venv／pip 子进程使用正确 umask，并可修复此前失败安装的 venv 权限。
- 安装器不再依赖极简系统可能缺少的 `ss`；读取 Linux `/proc` 检查端口。SSH 和安装器的磁盘要求统一为 600 MB。
- 安装失败后可在原任务中重试，刷新网页后仍能继续；重新连接按钮明确表示放弃当前任务。
- Telegram 登录失败使用专属错误文案，不再误报网页管理密码错误。
- 保存、切换登录及服务操作的网页超时与后端长操作匹配。
- 铃声名称校验符合现代浏览器规则，前后端允许字符一致。
- 免打扰结束时间支持 `24:00`，可回显、保存全天区间。
- 网页说明明确：私聊提醒包括机器人。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| 全新 Python 环境安装 requirements、Telethon 与 aiohttp | 成功；pip check 无依赖冲突 |
| tests_backend.py | 22 项通过 |
| tests_control.py | 20 项通过 |
| tests_installer.py | 5 项通过 |
| tests_console_installer.py | 11 项通过 |
| Python 编译、JavaScript 语法检查 | 通过 |
| 当前服务器安装器只读预检 | 通过 |
| 真实非 root 用户读取安装源码、执行 venv | 通过；先复现旧权限失败再验证修复 |
| Chromium + HTTPS + FastAPI 网页流程 | 11 项通过 |
| 正式网页 HTTPS、管理登录、配置／状态读取 | 通过 |

Chromium 场景覆盖：正确／错误管理密码、Secure/HttpOnly/SameSite Cookie、匿名访问拒绝、铃声校验、机器人说明、`00:00–24:00` 保存重载、群选择、私聊开关、Telegram 错误提示与验证码／两步验证流程、原任务失败重试、部署向导绑定完成、长操作超时、退出登录、390px 手机布局。没有页面脚本异常或测试页面向外部服务发起请求。

## 验证边界

- 网页测试真实运行浏览器和后端；SSH、Telegram、Bark 和服务启停使用合成替身，未真实安装第二台服务器、请求 Telegram 验证码或发送测试推送。
- 正式网页只做登录和读取检查。更新不改变现有通知配置，未重启 Telegram 转发或 Bark。
- 另一台空白服务器的证书申请、真实 Telegram 登录、手机 Bark 注册及最终接收，仍需要在实际目标机器完成验收。
- 通过当前检查不代表不存在其他 bug，也不保证所有浏览器、服务商网络或 iOS 推送时延。


## 2026-11-05 隔离复测

从提交 `27a116d77aa62a5bd226f16b60444a41e6ebe305` 的干净源码开始，在 Debian 12 x86_64、Python 3.11.2 中创建独立虚拟环境，安装 `requirements.txt`、`Telethon==1.45.0`、`aiohttp==3.14.5` 和 `tzdata`；`pip check` 无依赖冲突。

四个测试脚本分别串行执行：`tests_backend.py` 22 项、`tests_control.py` 20 项、`tests_installer.py` 5 项、`tests_console_installer.py` 11 项，合计 **58 项通过，0 失败、0 跳过**。安装器测试使用系统 Python，并在可遍历的专用临时根目录中完成真实 `nobody` 读取及临时 venv 权限检查。全部 17 个 Python 文件通过内存编译检查，`static/app.js` 通过 Node.js 24.20.0 语法检查。

只读 `install_console.py --check` 使用合成公网 IP 参数检查本机状态，因既有服务占用默认 HTTPS 端口及 80/443 正确拒绝全新安装；这是部署冲突保护，未关闭或改动已有服务。没有执行不带 `--check` 的安装命令；`install_remote.py` 没有只读预检选项，未将其当作 smoke 命令运行。

本轮未复现需要修改应用代码的问题，仅补充验证记录。SSH、Telegram、Bark、服务启停和安装操作均由测试替身完成，测试认证数据及 session 只存在临时目录。未重跑上文历史记录中的 Chromium 界面场景，也未验证真实通知投递、证书签发或完整新机部署。临时环境和测试进程已清理。

## 2026-11-06 登录数据中心迁移修复

新登录会话发送验证码时，Telegram 可能要求切换数据中心。原登录助手设置 `request_retries=0`，会在切换后耗尽请求机会；Telethon 抛出的 `ValueError` 又被误判为输入错误，网页因此只显示通用失败提示。

登录助手现使用 3 次有限重试并保留最后一次 RPC 错误，维持原有超时及限流限制；输入校验改用独立异常类型，运行错误不再误报为填写有误。网页补齐输入错误文案。控制台和新服务器安装包的助手同步更新。

新增 `tests_login_flow.py`，使用真实 Telethon `send_code_request/_call`、内存会话和模拟传输，禁止 socket 连接。8 项检查通过：复现旧参数切换失败；验证新参数迁移成功；确认实际助手到达 `code_required`；限流时不睡眠、不再次申请；重试耗尽保留 RPC 异常；运行异常与输入异常分别处理。现有后端 22 项、控制助手 20 项检查也通过。

发布到正式网页后，用户已确认收到真实 Telegram 验证码并进入填写验证码界面。验证码／两步验证及“切换到新登录并应用配置”仍由用户本人在网页完成；这次测试不代表全部新机部署流程均已验收。

## 2026-11-11 代码审查修复

在 Debian 12 x86_64、Python 3.11 的独立工作副本中完成以下修改，并串行运行全部测试脚本：

- 转发：已退出、已静音和启用前的频道消息在进入 outbox 之前就被过滤；频道通知设置缓存 30 分钟，由 `UpdateNotifySettings` 实时更新；私聊“禁止转发”查询按用户缓存 5 分钟；新增 `TG_QUIET_MODE=defer`，安静时段结束后补发；无用户名的私聊跳转改为 `tg://user?id=`；兼容 Telethon 1.45 没有 `NotifyAll` 的情况。
- 控制台：故障与恢复提醒改为可在网页开关（默认开启），关闭期间清除过时的故障状态；重启转发服务不再阻塞等待，最长等待 150 秒并要求新进程健康；重新登录成功后注销被替换的旧 Telegram 会话并删除备份；登录失败记录按时间淘汰；手机号与两步验证密码校验与登录助手一致。
- 部署向导：先在不认证的情况下读取主机指纹并请用户核对，确认后才以固定指纹的策略发送 root 密码，指纹不符时在认证前中止。
- 代码结构：`control.py` 与 `login_bridge.py` 只在仓库根目录保留一份；安装时写入 `MANIFEST.json`，总览显示已部署程序版本及与源码的差异；新增 `sync_local.py` 用于同步与重启；`app.py`、`broker.py` 使用 black 格式化。

| 测试脚本 | 结果 |
| --- | --- |
| tests_backend.py | 28 项通过 |
| tests_control.py | 26 项通过 |
| tests_relay.py（新增） | 27 项通过 |
| tests_login_flow.py | 8 项通过 |
| tests_installer.py | 5 项通过 |
| tests_console_installer.py | 11 项通过 |

合计 **105 项通过，0 失败**。

## 2026-11-11 多系统支持与随机端口

- 安装器按发行版系列（apt / dnf）、systemd 版本（≥ 247）和可用的 Python（≥ 3.10）判断能否安装，支持 Debian 12+、Ubuntu 22.04+、RHEL / Rocky / AlmaLinux / CentOS Stream / Oracle Linux 9+、Fedora 38+，架构为 x86_64 或 ARM64。ARM64 的 Bark 程序使用 GitHub 发布页公布的 sha256 校验值固定。
- 全新安装时 Bark 端口、网页端口和内部端口在 10000–32767 中随机生成并写入安装记录；已有安装沿用现有端口。证书签发与续期仍需要 TCP 80。
- RHEL 系：按需并行安装 Python 3.12 / 3.11，SELinux 强制模式下登记网页端口并允许 nginx 代理，全新安装的 nginx 改用精简主配置。启用 firewalld / ufw 时放行所用端口。

**验证范围：** 以上逻辑由自动测试覆盖（发行版识别矩阵、端口选择与沿用、模板渲染、SELinux 与防火墙分支、远程预检），并在 Debian 12 x86_64 上通过只读预检确认现有安装的端口被正确识别和沿用。除 Debian 12 x86_64 外，其他系统与 ARM64 **尚未实机安装验证**。

合计 **122 项自动测试通过，0 失败**（tests_backend 30、tests_control 26、tests_relay 27、tests_installer 15、tests_console_installer 16、tests_login_flow 8）。
