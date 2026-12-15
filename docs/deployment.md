# 部署与维护

[返回首页](../README.md)

## 本地运行

需要 Python 3.10 或更新版本、SQLite 支持和能够连接 Telegram 的网络。使用 Linux、macOS 或 WSL 的交互式终端。建议先运行测试，再创建自己的配置。

```sh
python3 -B -m unittest -q
python3 activate
```

首次启动会在终端隐藏输入 Bot Token。新机器人可在数字 ID 提示处回车，使用限时三分钟的配对链接。用管理员本人账号打开链接并点击「开始」。配对只接受与本次随机码完全相符的私聊消息，忽略无关访客、群消息和转发。若待收更新超过 100 条，可能无法从首批消息里找到配对码，此时请手动输入自己的 Telegram 数字 ID。

如果机器人已绑定 Webhook，请先确认你确实要迁移这个机器人。此时需要两次输入收件人的 Telegram 数字 ID，收件人还要在私聊中启动机器人。只有输入 `start` 确认后才会解除旧 Webhook，并保留队列。启动时的账号校验会拒绝混用其他机器人的数据。已有轮询程序须提前停止。

| 操作 | 命令 |
| --- | --- |
| 启动或复用配置 | `python3 activate` |
| 轮换同一机器人的 Token、更新命令菜单 | `python3 activate --configure` |
| 为另一个机器人建立独立实例 | `python3 activate --data-dir "$HOME/.local/share/contact-second"` |
| 停止前台实例 | Ctrl+C |

本地模式把配置和 SQLite 放在 `~/.local/share/telegram-contact-bot`，目录权限为 0700。指定数据目录后，每次启动都要使用相同的路径。请将运行数据放在仓库以外，不要将 Token 放入源码、命令参数、截图、提交或问题反馈。

## systemd

适用于使用 systemd 的 Linux 主机。系统模式与本地模式使用独立的数据目录。不要让两种模式同时轮询同一机器人。以下步骤用于全新安装，若已有同名项目，先检查并备份自己的部署。

确认 `/usr/bin/python3` 满足版本要求。在项目根目录安装运行文件。

```sh
/usr/bin/python3 --version
sudo install -d -m 0755 /opt/telegram-contact-bot
sudo install -m 0644 contact.py service.py storage.py telegram_api.py telegram-contact-bot.service /opt/telegram-contact-bot/
sudo install -m 0755 activate /opt/telegram-contact-bot/
sudo /usr/bin/python3 -EBs /opt/telegram-contact-bot/activate --system
```

按照终端提示配对管理员并确认。脚本安装 [服务单元](../telegram-contact-bot.service)，注册私聊菜单，启动服务并启用开机启动。服务以动态用户运行，通过 systemd 的 LoadCredential 读取配置，不需要 root 身份处理消息。

- 系统配置文件为 `/etc/telegram-contact-bot/config.json`，权限 0600。
- 系统运行数据位于 `/var/lib/telegram-contact-bot/`。本地模式的会话不会自动迁移进来。
- 更新 Token 时重新运行上面的最后一条命令。若变更了服务单元，安装脚本不会覆盖内容不同的同名文件。请先人工核对差异。
- 如要保留会话，停止程序后再备份整个数据目录并单独保管凭据。数据库含有访客标识，不要公开分享。

查看状态与日志。

```sh
sudo systemctl status telegram-contact-bot.service --no-pager
sudo journalctl -u telegram-contact-bot.service -n 30 --no-pager
```

停止并取消自动启动。

```sh
sudo systemctl disable --now telegram-contact-bot.service
```

## 常见问题

| 现象 | 排查方式 |
| --- | --- |
| 无法识别管理员 | 先从收件账号向机器人发送 `/start`，核对数字 ID。配对链接过期后请重新运行。 |
| 401 | 核对 BotFather 发放的 Token。更换 Token 后使用原数据目录重新配置。 |
| 409 | 停止其他轮询进程，检查旧 Webhook 和旧主机。每个机器人只运行一个接收端。 |
| 返回 78 | 检查是否有重复实例、已绑定的 Webhook，或机器人和收件人是否与数据库绑定一致。 |
| 图标没有显示 | 确认账号满足自定义表情使用条件，或用 `/emoji reset` 恢复默认。 |
| 消息未确认 | 先检查聊天记录。对方屏蔽机器人、网络超时或进程中断都可能影响投递。 |

首次安装后，请用另一个账号发送无敏感信息的测试留言，确认引用回复返回正确会话，再测试附件和 `/status`。停止服务不会自动恢复之前的 Webhook 或菜单。
