# 安全边界

控制台是单管理员服务器工具，不是面向不可信租户的托管平台。拥有网页管理密码的人可以变更通知账号、提醒规则和目标服务器部署；请把它当作服务器管理入口保护。

## 权限与数据

- 网页进程以 `tg-console` 用户运行，启用 `NoNewPrivileges`、空 capability 集合和文件系统保护。它不能通过 sudo 提权，也没有 sudoers 授权。
- 固定 root 助手通过私有 Unix socket 接收有限 JSON 操作；校验调用者 UID，仅允许状态、配置、测试、启停及登录切换。没有执行任意 shell 或自定义路径的接口。
- 管理密码只存 scrypt 哈希；网页会话使用 Secure、HttpOnly、SameSite Cookie，并检查 CSRF 和精确 Origin。登录有限速。不要通过明文 HTTP 暴露后端端口。
- SSH 密码、验证码及 Telegram 两步验证密码不做持久保存；网页输入和任务进程仍会短暂持有这些信息。关闭任务或超时后连接和任务数据清理。
- Telegram API Hash、Bark Key 和授权 session 是运行服务必要的秘密，保存在目标服务器私有目录。待应用的登录凭证有有效期，成功应用后消费；切换备份仍是敏感文件。
- Bark 请求正文和 URL 不写访问日志。outbox 仅保存消息标识及投递元数据。管理员仍有能力读取服务器上的必要会话与配置，不能把“网页不回显”理解成服务器没有这些数据。

## 运维建议

妥善保存管理密码，限制防火墙来源，及时更新依赖及系统。转售、销毁或迁移服务器前，停止旧服务并安全清理会话和配置；必要时在 Telegram 的“设备”中撤销旧授权。不要把仍在运行的 session 复制给另一台并发使用。

提交 Git 前只包含源码、模板和合成测试。不要包含 `.env`、`*.session*`、`*.db*`、`*.sqlite*`、私钥、管理哈希文件、备份、安装日志或浏览器存储。`example.env` 仅用于说明字段，不含可用凭据。

独立服务器和网络可能故障。自动恢复、重试与去重不能保证跨崩溃的绝对一次送达；苹果接受推送也不能保证手机即时显示。保护内容、静音频道和免打扰规则可能主动抑制正文或整条提醒。

## 重置网页管理密码

只能在已授权的服务器 root 终端执行。密码通过无回显交互输入，不放入 shell 命令参数或历史。以下操作只更新哈希，不改变 Telegram 登录与通知设置：

```sh
python3 - <<'PY'
import getpass, hashlib, json, os
from pathlib import Path
password = getpass.getpass('新的管理密码：')
if len(password) < 16:
    raise SystemExit('请使用至少 16 位密码。')
salt = os.urandom(16)
value = {'salt': salt.hex(), 'hash': hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32).hex(), 'n': 16384, 'r': 8, 'p': 1}
p = Path('/etc/tg-bark-console/admin.json')
tmp = p.with_suffix('.new')
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, 'w') as f:
    json.dump(value, f)
os.replace(tmp, p)
PY
systemctl restart tg-bark-console.service
```

重启网页服务会使已有网页会话失效；请先完成或取消正在进行的登录和安装任务。
