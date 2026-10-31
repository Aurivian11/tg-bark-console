# tg-bark-console · Telegram 通知管理控制台

在自己的服务器上管理 Telegram 消息提醒，也可以通过网页为另一台服务器安装 Bark 和转发程序。网页、安装器、登录会话和必要配置均运行或保存在服务器上。

项目包含两个入口：

- **当前服务**：查看连接和队列状态，配置 Bark、铃声、私聊、频道、免打扰时段和指定群的全部消息提醒；保存配置、发送测试、启停服务或重新登录 Telegram。
- **部署新服务器**：填写公网 IP、SSH 端口和 root 密码，核对 SSH 指纹，完成预检和安装，再登录 Telegram、绑定手机 Bark 并启用。

“自动安装”不能绕过 Telegram 验证码、可能的两步验证密码，也不能替手机完成 Bark 设备注册。这些步骤在网页中分步完成。SSH 密码、验证码和两步验证密码不写入项目或配置文件。

## 环境要求

自动安装支持 **Debian 12 x86_64**，需要 root 权限、至少 600 MB 可用磁盘及公网 IPv4 或 IPv6。建议使用有充足空闲内存和稳定磁盘 I/O 的服务器。

全新部署要求 TCP 80、443 空闲且公网可访问，用于 IP 证书签发和 Bark。控制台默认使用 HTTPS 9443，内部应用只监听 `127.0.0.1:9088`。请开放实际选用的网页端口；无需对外开放 9088。

遇到已有服务、端口冲突或不支持的系统，安装器会停止，不会自动覆盖其他业务。IPv6 地址传给命令行时不要加方括号；浏览器地址需要方括号。

## 安装控制台

将完整源码放在目标服务器任意目录中，然后在源码目录执行。以下占位内容需要替换为自己的公网 IP。

```sh
python3 install_console.py --host YOUR_PUBLIC_IP --check
python3 install_console.py --host YOUR_PUBLIC_IP
```

自定义网页端口：

```sh
python3 install_console.py --host YOUR_PUBLIC_IP --port 9444 --check
python3 install_console.py --host YOUR_PUBLIC_IP --port 9444
```

`--check` 只读取系统、端口、源码及证书状态，不安装软件、不写生产配置、不启停任何服务。预检通过后再运行不带 `--check` 的命令。

安装器会把代码复制到 `/opt/tg-bark-console`，安装独立 Python 环境、非 root 网页用户、Unix socket 权限助手、nginx 独立端口和证书刷新定时器。它不添加 sudoers 授权。初始管理密码仅在终端显示一次，只保存 scrypt 哈希；重复安装保留原管理密码。

- **没有通知服务**：先调用固定安装器搭建 Bark、证书和转发环境。Telegram 转发保持未启动，等待网页完成登录和 Bark 绑定。
- **已有通知服务**：不会覆盖原 session、环境配置或 relay 源代码。当前版本要求 relay 支持 `BARK_SOUND`、`TG_PRIVATE`、`TG_QUIET_WINDOWS` 和 `TG_GROUP_ALL_MESSAGES`。旧版本会被预检阻止，需先在服务器备份并核对升级；不要直接覆盖正在工作的程序。
- **已有 nginx**：保留其他站点。仅新增或更新本控制台的配置，`nginx -t` 通过后才 reload。首次安装 nginx 时会移除该次安装生成的默认站点，使 80 端口继续供证书续期使用。
- **更新控制台**：先完成或取消网页里正在进行的安装、登录与配置操作，再从新源码目录运行安装命令。更新会重启网页与权限助手，浏览器需要重新登录；不会自动重启 Telegram relay。

安装完成后打开终端显示的 HTTPS 地址，输入初始管理密码。现有证书必须覆盖填写的 IP；控制台使用 `/etc/bark/tls` 中的证书，并每五分钟检查证书变化后 reload nginx。Bark 的证书申请与续期仍由其自身安装流程或原有证书管理负责。

## 网页使用流程

### 管理当前服务

登录后先查看服务状态。API Hash 和 Bark Key 只显示“已配置”，不会回显原值；留空表示保留原值。保存配置会校验参数，必要时短暂重启 relay 并检查连接；失败时尝试恢复原配置。

更换 Telegram 登录需要先取得新的独立登录会话，再点击应用。原会话在新登录完成前继续工作；应用时才切换，新会话从启用时刻开始处理，不补推旧历史。

“发送测试”只发送固定测试内容；返回成功表示推送服务接受请求，需要在手机上确认实际收到。免打扰时段内测试也会被跳过。

### 为另一台服务器安装

1. 填公网 IP、SSH 端口、root 用户及密码，查看预检结果和 SSH 指纹。
2. 确认安装，等待页面显示各阶段结果。已有 Bark／relay 或占用 80、443 时会停止。
3. 填自己的 Telegram `api_id`、`api_hash` 和带国家区号的手机号，输入收到的验证码；设置了两步验证时继续输入密码。
4. 在手机 Bark 的服务器列表添加新地址，复制该服务器生成的 Key，粘贴到网页。
5. 保存并启用，发送测试，再用一条真实 Telegram 消息检查接收与跳转。

远程安装任务和 SSH 连接只在当前网页登录会话及限时任务中使用。不要在安装或登录途中刷新到另一个会话，也不要关闭正在等待验证的任务后期望它自动继续。任务失败时先看错误阶段；不要在已有服务上反复强制安装。

## 通知规则

默认提醒人类账号的私聊、群内明确 @、回复自己消息，以及未静音频道的新帖子。指定群可以单独开启全部新消息提醒，包括群内机器人发言。自己发出的消息、置顶等服务消息不会额外通知；同一消息会做去重。

默认免打扰时段为北京时间 `00:00–00:10` 和 `08:00–08:10`，时间区间包含开始、不包含结束。可配置跨午夜时段或关闭全部免打扰。被免打扰过滤的消息不会在结束后补推。

受 Telegram 内容保护限制的消息只发送占位提醒；无法确认隐私状态时也不会转发正文。自定义 `tri_tone` 三全音需要事先导入手机 Bark；网页不会向手机安装铃声。

故障和恢复推送固定关闭。监控仍在服务器记录健康状态，不向手机发送告警。消息正文不存入 outbox，队列保存的是消息标识和投递元数据。

多台服务器同时运行同一账号的转发可能产生重复通知。新机验证成功后，迁移时请明确停止旧机的 relay；安装器不会擅自关闭另一台服务器。不要复制正在运行的 Telegram session 给另一台机器并同时使用。

## 目录和服务

| 路径／服务 | 用途 |
| --- | --- |
| `/opt/tg-bark-console` | 网页、安装器与独立 Python 环境 |
| `/opt/tg-bark-console-agent` | root 固定配置／登录助手 |
| `/etc/tg-bark-console` | 网页 Origin 和管理密码哈希 |
| `/run/tg-bark-console-ipc/control.sock` | 非 root 网页与 root 助手的 Unix socket |
| `/opt/tg-bark-relay` | Telegram 转发程序 |
| `/etc/tg-bark-relay/relay.env` | 必需的 API 和 Bark 私有配置 |
| `/var/lib/tg-bark-relay` | Telegram 登录会话及投递元数据 |
| `/var/lib/tg-bark-console-agent` | 私有登录暂存与切换备份 |
| `/etc/bark/tls` | Bark／网页 HTTPS 证书 |
| `tg-bark-console.service` | 非 root 网页进程 |
| `tg-bark-console-agent.service` | 固定操作权限助手 |
| `tg-bark-console-cert-refresh.timer` | 证书变化检测与 nginx 刷新 |
| `tg-bark-relay.service` | Telegram 消息转发 |
| `tg-bark-monitor.timer` | 不发送告警的健康检查 |

不要把以上运行时配置、session、数据库、安装日志或备份提交到 Git。参考 `SECURITY.md` 和 `example.env`；示例不包含可用凭据。

## 检查与测试

在服务器源码目录运行，测试使用临时目录、模拟 SSH／服务和合成消息，不发送 Telegram 消息，也不修改现有业务状态：

```sh
PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-console/venv/bin/python -B tests_backend.py
PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-relay/venv/bin/python -B tests_control.py
PYTHONDONTWRITEBYTECODE=1 python3 -B tests_installer.py
PYTHONDONTWRITEBYTECODE=1 python3 -B tests_console_installer.py
python3 install_console.py --host YOUR_PUBLIC_IP --check
```

测试文件可在开发源码中保留；生产核心不依赖它们。不要在生产机上用安装命令代替 `--check` 进行“测试”。

当前验证范围包括已有服务器上的真实认证、CSRF、脱敏读取、配置保存和推送接收，以及安装器的模拟测试和冲突预检。**尚未完成全新机器的完整安装端到端验收，也未做浏览器视觉自动化验收。** iOS 最终展示通知的时间不由服务器保证；APNs 接受请求不代表手机已即时显示。
