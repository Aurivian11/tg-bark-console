<div align="center">
  <h1>tg-bark-console · Telegram 通知管理控制台</h1>
  <p>按自己的规则接收 Telegram 提醒。</p>
  <p>网页配置 · 消息转发 · 服务器部署 · 自托管</p>
  <p>
    <a href="#项目介绍">项目介绍</a> ·
    <a href="#界面预览">界面预览</a> ·
    <a href="#功能介绍">功能介绍</a> ·
    <a href="#安装控制台">开始使用</a> ·
    <a href="#检查与测试">验证与边界</a>
  </p>
</div>

## 项目介绍

tg-bark-console（Telegram 通知管理控制台）是一个面向个人使用的自托管通知管理项目。它在自己的服务器上连接个人 Telegram 账号，按配置规则筛选新消息，再通过 Bark 发送到 iPhone。支持私聊（含机器人）、群内 @、回复自己的消息、未静音频道，以及为指定群单独开启全部普通新消息提醒。

项目把日常操作集中到一个带登录保护的网页中：可以查看服务与队列状态，调整 Bark 地址、铃声和免打扰时段，选择需要完整接收消息的群，或重新完成 Telegram 登录。完成配置后，转发服务独立运行，日常接收提醒无需一直打开管理网页。

除了管理当前服务器，项目还提供新服务器部署向导。填写 SSH 信息后，依次检查系统、端口和主机指纹，安装 Bark、消息转发程序及 HTTPS 证书，再引导完成 Telegram 验证和手机 Bark 绑定。自动安装支持多种 Debian 系与 RHEL 系发行版（x86_64 与 ARM64，见“运行要求”）；验证码、可能的两步验证密码和 Bark 设备注册仍需本人操作。

本仓库包含原生 HTML／CSS／JavaScript 网页、FastAPI 后端、固定操作权限助手、Telegram 转发程序、安装脚本和测试。Telegram 账号连接使用 Telethon，手机通知由 Bark 对接 Apple APNs。本项目是独立的个人管理工具，与 Telegram、Bark 官方维护者不存在官方隶属关系。

## 界面预览

以下截图由当前网页使用演示数据实际渲染。域名、群名和运行状态均为示例，不含真实服务器、账号或密钥。

### 桌面工作台

![桌面工作台：服务状态、转发链路和提醒范围（演示数据）](docs/images/desktop.png)

<details>
<summary>查看通知设置页</summary>

![通知设置：Bark 配置、群提醒和免打扰时段（演示数据）](docs/images/settings.png)

</details>

<details>
<summary>查看手机布局</summary>

<img src="docs/images/mobile.png" width="320" alt="手机工作台布局（演示数据）" />

</details>

## 适用场景

- **集中接收重要消息**：把个人私聊、群内提及、回复和所关注频道的提醒集中发送到 Bark。
- **接收固定群的播报**：为资讯群、日历群或机器人播报群开启全部普通新消息提醒，其他群继续按原有规则处理。
- **减少重复配置**：通过浏览器修改提醒设置，并为新服务器安装同一套通知服务。

## 工作方式

```text
Telegram 新消息 → 规则筛选与投递队列 → Bark → Apple APNs → iPhone
                         ↑
              网页控制台配置、查看状态
```

网页负责配置与管理，服务器上的转发服务负责持续接收和发送消息。通知是否推送取决于消息类型、群规则和免打扰设置；手机最终显示时间还受 Apple 推送链路及设备网络影响。具体通知规则、部署步骤和已验证范围见下文。

## 功能介绍

| 功能 | 可以做什么 |
| --- | --- |
| **Telegram 消息转发** | 按规则接收个人账号的私聊（含机器人）、群内 @、回复自己的消息和未静音频道的新帖子，再推送到 Bark。 |
| **指定群全部消息提醒** | 从缓存的聊天列表选择群，或填写群 ID，为指定群开启全部普通新消息提醒，包括群内机器人发言；其他群继续使用原有规则。 |
| **通知内容与跳转** | 私聊显示联系人名称，群消息显示群名与发言人；正文显示消息文字、图片说明或媒体类型提示，并附 Telegram 跳转链接。 |
| **铃声与免打扰** | 配置 Bark 铃声名称、私聊和频道提醒开关，以及按北京时间生效的免打扰时段；支持多个时段、跨午夜或关闭免打扰。 |
| **多个 Telegram 账号** | 同一台服务器最多管理 8 个账号，每个账号独立运行、独立登录和配置；通知标题带上账号名称，例如【工作号】，Bark 中按账号分组。 |
| **当前服务管理** | 在网页查看服务、Telegram 连接和投递队列状态，保存配置、发送测试通知、启动、停止或重启转发服务。 |
| **网页登录 Telegram** | 按步骤填写 API ID、API Hash 和手机号，完成验证码及可能的两步验证；取得新的独立会话后再应用，切换失败时尝试回滚。 |
| **新服务器自动部署** | 填写公网 IP、SSH 端口及 root 密码，先读取并核对主机指纹（此时尚未发送密码），确认后再连接预检，随后自动安装 Bark、转发程序、IP HTTPS 证书、续期任务和新服务器自己的网页控制台；完成后给出新控制台地址和初始管理密码，可直接跳转过去完成设置。 |
| **运行与隐私保护** | 按消息标识去重，记录投递状态并重试可恢复的错误；受保护内容只发送占位提醒。网页使用 HTTPS、密码登录和请求校验，敏感配置不回显。 |

### 哪些消息会提醒

以下是默认规则；私聊、频道和免打扰设置可以在网页调整。

| 消息场景 | 提醒规则 |
| --- | --- |
| 用户或机器人发来的私聊 | 开启私聊提醒时推送；Telegram 安全／服务账号等例外会被排除 |
| 群内明确 @ 你 | 提醒 |
| 群内回复你发出的消息 | 提醒，不要求正文再写一次 @ |
| 未静音频道发布新帖子 | 开启频道提醒时推送 |
| 普通群消息，没有 @ 或回复你 | 默认不提醒；将该群加入“全部消息提醒”列表后才提醒 |
| 自己发出的消息、置顶等服务事件 | 不额外提醒；被置顶的原消息若符合规则，仍按原消息处理 |
| 免打扰时段内的消息 | 默认跳过；可改为时段结束后补发（仅限 24 小时内的消息） |

每个新加入“全部消息提醒”的群从启用时刻开始生效，不补发历史普通消息。群内机器人发言同样按群规则判断，适合日历、资讯等机器人通知场景。

### 两种使用方式

- **管理当前服务器**：登录网页，在“当前服务”中调整提醒范围、Bark 地址和 Key、铃声、免打扰时段或 Telegram 登录。
- **部署新服务器**：在“部署新服务器”中填写 SSH 信息，依次完成连接检查、自动安装、Telegram 登录和手机 Bark 绑定。

自动部署支持多种 Debian 系与 RHEL 系发行版（见下方“运行要求”）。Telegram 验证码、可能的两步验证密码，以及手机 Bark 添加服务器后生成 Key，仍需按页面引导手动完成。新机的完整安装流程尚未完成实机端到端验收，具体测试范围见文末。

跳转效果受聊天类型和 Telegram 客户端支持情况影响，旧式普通群可能只能打开聊天列表。自定义三全音需先在手机 Bark 中导入。故障与恢复提醒默认开启，可在设置中关闭。

消息正文不写入投递队列；运行必需的 API Hash、Bark Key 和 Telegram 会话保存在目标服务器的私有配置中。SSH 密码、验证码和两步验证密码不写入项目或配置文件。

## 环境要求

自动安装需要 root 权限、至少 600 MB 可用磁盘、公网 IPv4 或 IPv6，以及 systemd 247 或更高版本。建议使用有充足空闲内存和稳定磁盘 I/O 的服务器。

| 系统 | 版本 | 架构 | 状态 |
| --- | --- | --- | --- |
| Debian | 12 | x86_64 | 已实机验证 |
| Debian | 13 及更新 | x86_64 / ARM64 | 已适配，未实机验证 |
| Ubuntu | 22.04、24.04 及更新 | x86_64 / ARM64 | 已适配，未实机验证 |
| RHEL / Rocky Linux / AlmaLinux / CentOS Stream / Oracle Linux | 9 及更新 | x86_64 / ARM64 | 已适配，未实机验证 |
| Fedora | 38 及更新 | x86_64 / ARM64 | 已适配，未实机验证 |

其他基于 Debian、Ubuntu 或 RHEL 的衍生版会按所属系列尝试安装。安装器按能力判断而不只看名称：两个 Python 环境需要 Python 3.10 或更高版本（RHEL 9 默认是 3.9，安装器会并行安装 `python3.12` 或 `python3.11`）；Debian 11、Ubuntu 20.04、RHEL / CentOS 8 及更早版本不满足要求。RHEL 系上，安装器会在 SELinux 强制模式下为网页端口登记 `http_port_t` 并允许 nginx 反向代理，全新安装的 nginx 会改用精简的 `nginx.conf`（原文件保留为 `nginx.conf.tg-bark-orig`），以免默认站点占用 80 端口。

### 端口

全新安装不再使用固定端口：

| 用途 | 端口 | 是否需要对外开放 |
| --- | --- | --- |
| IP 证书签发与续期 | TCP 80；80 被占用时自动改用 443 或与现有 nginx／Apache 共享 80（见下文） | 是 |
| Bark 推送服务 | 在 10000–32767 中随机生成 | 是 |
| 网页控制台 HTTPS | 在 10000–32767 中随机生成 | 是 |
| 控制台内部应用 | 在 10000–32767 中随机生成，只监听 `127.0.0.1` | 否 |

**证书申请方式**：安装器按以下顺序自动选择第一个可行的方式，都不会停止或改动现有网站：

1. 80 端口空闲：直接用 80 端口验证（HTTP-01）。
2. 80 被占用、443 空闲：改用 443 端口验证（TLS-ALPN-01），不碰占用 80 的程序。
3. 80 和 443 都被占用，且占用 80 的是 nginx：在 `/etc/nginx/conf.d/tg-bark-acme.conf` 新增一个只匹配本机 IP 的站点，只提供 `/.well-known/acme-challenge/`（其余路径返回 404），与现有 nginx 共享 80 端口。若已有监听 80 且 `server_name` 为本机 IP 的站点，会停止并提示手动在该站点加入验证路径。
4. 同上但占用 80 的是 Apache：新增全局 `Alias /.well-known/acme-challenge/`（Debian 系通过 `a2enconf` 启用，RHEL 系写入 `conf.d`）。

共享前会先做配置检查（`nginx -t`／`apachectl configtest`），重载后再从本机请求一次验证文件；任何一步失败都会删除新增的配置并恢复原状。共享方式下证书续期同样经由该 Web 服务器完成，请勿删除上述配置文件。80、443 都被其他程序（如 Caddy）占用时，预检会直接说明原因。

随机端口会避开已被占用的端口，安装结束时打印实际地址；Bark 地址形如 `https://服务器IP:端口`，需按此填入手机 Bark。可用 `--port` 和 `--bark-port` 指定端口。重新运行安装器时会沿用已安装的端口，不会重新生成；本项目早期安装的服务器继续使用原来的 443 和 9443。

本机启用了 firewalld 或 ufw 时，安装器会放行上述对外端口。云服务商的安全组需要自行放行。

遇到已有服务、端口冲突或不支持的系统，安装器会停止，不会自动覆盖其他业务。IPv6 地址传给命令行时不要加方括号；浏览器地址需要方括号。

## 安装控制台

先下载完整仓库并上传到目标服务器、解压，进入含 `install_console.py` 的源码目录。若仓库为私有仓库，需要先登录有访问权限的 GitHub 账号，再通过 **Code → Download ZIP** 下载；保留 `static`、`bundle` 和 `deploy` 等目录，不要只下载单个安装脚本。

服务器需已安装 Python 3。缺少时，Debian / Ubuntu 以 root 执行 `apt-get update && apt-get install -y python3 python3-venv`，RHEL 系执行 `dnf -y install python3`。以下占位内容需要替换为自己的公网 IP。

```sh
python3 install_console.py --host YOUR_PUBLIC_IP --check
python3 install_console.py --host YOUR_PUBLIC_IP
```

端口默认随机生成，预检输出里的 `url` 就是将要使用的网页地址。需要固定端口时：

```sh
python3 install_console.py --host YOUR_PUBLIC_IP --port 9444 --bark-port 8443 --check
python3 install_console.py --host YOUR_PUBLIC_IP --port 9444 --bark-port 8443
```

没有指定端口时，单独运行 `--check` 每次显示的随机端口可能不同；实际安装时选定的端口会保存下来。

`--check` 只读取系统、端口、源码及证书状态，不安装软件、不写生产配置、不启停任何服务。预检通过后再运行不带 `--check` 的命令。

安装器会把代码复制到 `/opt/tg-bark-console`，安装独立 Python 环境、非 root 网页用户、Unix socket 权限助手、nginx 独立端口和证书刷新定时器。它不添加 sudoers 授权。初始管理密码仅在终端显示一次，只保存 scrypt 哈希；重复安装保留原管理密码。

- **没有通知服务**：先调用固定安装器搭建 Bark、证书和转发环境。Telegram 转发保持未启动，等待网页完成登录和 Bark 绑定。
- **已有通知服务**：不会覆盖原 session、环境配置或 relay 源代码。当前版本要求 relay 支持 `BARK_SOUND`、`TG_PRIVATE`、`TG_QUIET_WINDOWS` 和 `TG_GROUP_ALL_MESSAGES`。旧版本会被预检阻止，需先在服务器备份并核对升级；不要直接覆盖正在工作的程序。
- **已有 nginx**：保留其他站点。仅新增或更新本控制台的配置，`nginx -t` 通过后才 reload。首次安装 nginx 时会移除该次安装生成的默认站点（RHEL 系为替换默认 `nginx.conf`），使 80 端口继续供证书续期使用。
- **更新控制台**：先完成或取消网页里正在进行的安装、登录与配置操作，再从新源码目录运行安装命令。更新会重启网页与权限助手，浏览器需要重新登录；不会自动重启 Telegram relay。

安装完成后打开终端显示的 HTTPS 地址，输入初始管理密码。现有证书必须覆盖填写的 IP；控制台使用 `/etc/bark/tls` 中的证书，并每五分钟检查证书变化后 reload nginx。Bark 的证书申请与续期仍由其自身安装流程或原有证书管理负责。

## 网页使用流程

### 管理当前服务

登录后先查看服务状态。API Hash 和 Bark Key 只显示“已配置”，不会回显原值；留空表示保留原值。保存配置会校验参数，必要时短暂重启 relay 并检查连接；失败时尝试恢复原配置。

更换 Telegram 登录需要先取得新的独立登录会话，再点击应用。原会话在新登录完成前继续工作；应用时才切换，新会话从启用时刻开始处理，不补推旧历史。

“发送测试”只发送固定测试内容；返回成功表示推送服务接受请求，需要在手机上确认实际收到。免打扰时段内测试也会被跳过。

### 多个账号

页面顶部的“Telegram 账号”可切换要管理的账号，总览、配置、测试、启停和 Telegram 登录都只作用于当前选中的账号。

1. 点“＋ 添加账号”，填写账号名称（会显示在通知标题里）。新账号默认沿用主账号的 Bark 地址、Key、铃声和安静时段，可再单独修改。
2. 在配置页的 Telegram 登录中，用这个账号的手机号完成验证，点击应用后开始转发。API ID 和 API Hash 可以与主账号相同。
3. 不再需要时点“删除此账号”：会停止它的转发和监控、注销服务器上的这个 Telegram 登录，并删除它的配置和队列，无法撤销。最初的主账号不能删除。

每个账号是一个独立进程，一个账号断线或登录失效不影响其他账号；故障提醒的标题也会带上账号名称。

### 为另一台服务器安装

1. 填公网 IP、SSH 端口、root 用户及密码，点“获取服务器指纹”并与服务商控制台核对；确认一致后才会用密码连接，并显示预检结果。
2. 确认安装，等待页面显示各阶段结果（通常 3–10 分钟）。向导会在目标服务器上运行 `install_console.py`，一次装好 Bark、转发程序和**新服务器自己的网页控制台**。已有 Bark／relay 时会停止；80 端口被占用时按上文自动改用 443 或与现有 nginx／Apache 共享；Bark 与控制台端口随机生成。
3. 完成页显示新控制台地址、**初始管理密码**和 Bark 地址。立即复制保存密码（只在这里显示，任务关闭或超时后无法再查看），点“打开新服务器控制台”。
4. 在新控制台中用初始密码登录，按“管理当前服务”的步骤登录 Telegram、在手机 Bark 添加服务器并填入 Key，然后发送测试。

请在云服务商安全组放行新控制台端口、Bark 端口和证书验证端口（80 或 443）。远程安装任务和 SSH 连接只在当前网页登录会话及限时任务中使用。不要在安装或登录途中刷新到另一个会话，也不要关闭正在等待验证的任务后期望它自动继续。任务失败时先看错误阶段；不要在已有服务上反复强制安装。

## 通知规则

默认提醒用户和机器人发来的私聊、群内明确 @、回复自己消息，以及未静音频道的新帖子。指定群可以单独开启全部新消息提醒，包括群内机器人发言。自己发出的消息、置顶等服务消息不会额外通知；同一消息会做去重。

默认免打扰时段为北京时间 `00:00–00:10` 和 `08:00–08:10`，时间区间包含开始、不包含结束。可配置跨午夜时段或关闭全部免打扰。免打扰期间的消息默认跳过；在设置中选择“结束后补发”时，会在时段结束后推送 24 小时内的消息。

受 Telegram 内容保护限制的消息只发送占位提醒；无法确认隐私状态时也不会转发正文。自定义 `tri_tone` 三全音需要事先导入手机 Bark；网页不会向手机安装铃声。

健康检查每分钟运行一次。“故障与恢复提醒”开启时（默认），连续两次检查异常会通过 Bark 告警，恢复后再通知一次，同一故障 30 分钟内不重复提醒。消息正文不存入 outbox，队列保存的是消息标识和投递元数据。

多台服务器同时运行同一账号的转发可能产生重复通知。新机验证成功后，迁移时请明确停止旧机的 relay；安装器不会擅自关闭另一台服务器。不要复制正在运行的 Telegram session 给另一台机器并同时使用。

## 目录和服务

| 路径／服务 | 用途 |
| --- | --- |
| `/opt/tg-bark-console` | 网页、安装器与独立 Python 环境 |
| `/opt/tg-bark-console-agent` | root 固定配置／登录助手 |
| `/etc/tg-bark-console` | 网页 Origin 和管理密码哈希 |
| `/run/tg-bark-console-ipc/control.sock` | 非 root 网页与 root 助手的 Unix socket |
| `/opt/tg-bark-relay` | Telegram 转发程序 |
| `/etc/tg-bark-relay/relay.env` | 主账号的 API 和 Bark 私有配置 |
| `/var/lib/tg-bark-relay` | 主账号的 Telegram 登录会话及投递元数据 |
| `/etc/tg-bark-relay/accounts/<id>.env` | 其他账号的私有配置 |
| `/var/lib/tg-bark-relay-accounts/<id>` | 其他账号的登录会话及投递元数据 |
| `/var/lib/tg-bark-console-agent` | 私有登录暂存与切换备份 |
| `/etc/bark/tls` | Bark／网页 HTTPS 证书 |
| `tg-bark-console.service` | 非 root 网页进程 |
| `tg-bark-console-agent.service` | 固定操作权限助手 |
| `tg-bark-console-cert-refresh.timer` | 证书变化检测与 nginx 刷新 |
| `tg-bark-relay.service` | 主账号的 Telegram 消息转发 |
| `tg-bark-relay@<id>.service` | 其他账号的消息转发（每个账号一个实例） |
| `tg-bark-monitor.timer`、`tg-bark-monitor@<id>.timer` | 每分钟健康检查，按设置推送故障与恢复提醒 |

不要把以上运行时配置、session、数据库、安装日志或备份提交到 Git。参考 `SECURITY.md` 和 `example.env`；示例不包含可用凭据。

## 版本

当前版本写在 `VERSION` 文件里，各版本的变化见 [CHANGELOG.md](CHANGELOG.md)。控制台总览会显示正在运行的版本和对应提交；GitHub 上每个版本都有同名标签（例如 `v1.1.0`）。

## 检查与测试

在服务器源码目录运行，测试使用临时目录、模拟 SSH／服务和合成消息，不发送 Telegram 消息，也不修改现有业务状态：

```sh
PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-console/venv/bin/python -B tests_backend.py
PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-relay/venv/bin/python -B tests_control.py
PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-relay/venv/bin/python -B tests_login_flow.py
PYTHONDONTWRITEBYTECODE=1 /opt/tg-bark-relay/venv/bin/python -B tests_relay.py
PYTHONDONTWRITEBYTECODE=1 python3 -B tests_installer.py
PYTHONDONTWRITEBYTECODE=1 python3 -B tests_console_installer.py
python3 install_console.py --host YOUR_PUBLIC_IP --check
```

测试文件可在开发源码中保留；生产核心不依赖它们。不要在生产机上用安装命令代替 `--check` 进行“测试”。

## 更新已部署的程序

转发程序（`bundle/*.py`）和配置助手（`control.py`、`login_bridge.py`）在源码中只保留一份。修改后在源码目录运行：

```sh
python3 sync_local.py --restart
```

脚本会先编译检查全部文件，再原子替换 `/opt/tg-bark-relay` 和 `/opt/tg-bark-console-agent` 中的副本并写入 `MANIFEST.json`，随后重启转发服务、等待新进程恢复健康，最后重启控制台。控制台总览会显示已部署程序的版本，副本与源码不一致时会给出提示。

2026-11-04 已在 Debian 12 服务器的隔离目录核对 GitHub 源码，重新安装依赖，通过 **58 项自动测试**及 **11 项 Chromium 网页操作场景**。验证覆盖登录、配置保存与重载、全天免打扰、安装失败重试、手机布局，以及真实非 root 账号执行安装后的 Python 环境；详见 [服务器验证记录](docs/validation.md)。

网页端到端检查使用真实浏览器和 FastAPI，SSH 安装、Telegram 验证及 Bark 投递使用模拟服务；正式网页的 HTTPS、登录和状态读取另做实机检查。此前已验证现有通知服务的真实配置保存和手机推送接收。**尚未完成另一台全新服务器从证书申请到 Telegram／手机 Bark 绑定的完整实机验收，也未覆盖所有浏览器。** iOS 最终展示通知的时间不由服务器保证；APNs 接受请求不代表手机已即时显示。
