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
