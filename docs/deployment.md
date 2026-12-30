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
sudo install -m 0644 contact.py service.py storage.py telegram_api.py interface.py \
    guard.py guard_store.py challenge.py risk.py vision.py vision_worker.py \
    telegram-contact-bot.service VERSION /opt/telegram-contact-bot/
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

## 本机图片识别

文字和行为判断随程序运行。安装图片组件后，机器人会从 Telegram 获取适合检查的图片，在短时子进程内做 OCR、二维码和图像指纹检查。链接和二维码载荷仅作文本判断。不会访问外部识别服务，也不跟随重定向。

以下示例用于 Debian 系 Linux，使用与运行服务相同的 Python 3.11 或更新版本。使用虚拟环境的 pip 把固定版本的软件包安装到项目下的独立目录。已有 `.vision` 时请用新目录构建并测试，再随程序一起替换。

```sh
sudo apt-get install python3-venv tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng libseccomp2
/usr/bin/python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: --target .vision/packages -r requirements-vision.txt
tesseract --list-langs
/usr/bin/python3 -B -m unittest -v test_vision
```

核对语言列表有 `chi_sim` 和 `eng`。本地运行时让 `.vision` 与 `vision_worker.py` 位于同一目录。系统模式首次安装时，在启动服务前把独立目录一起部署，确保动态用户能读取库文件且不能写入。

```sh
sudo cp -R .vision /opt/telegram-contact-bot/
sudo chown -R root:root /opt/telegram-contact-bot/.vision
sudo chmod -R a+rX,go-w /opt/telegram-contact-bot/.vision
```

单次检查上限 3 MiB、600 万像素。优先检查照片的合适尺寸、JPEG/PNG/WebP 图片文档或支持的媒体缩略图。只看单帧，不检查完整视频、语音、压缩包或 PDF。小字、低对比度、遮挡或复杂二维码都可能漏检。组件缺失、超限、下载失败或超时将回退到其余信号，单凭检查失败不会封禁用户。通过 `/guard` 查看图片检查降级计数。

## 升级和回退

1. 先在独立目录准备新版本和可选图片组件，运行 `python3 -B -W default -m unittest -q`。核对配置路径、机器人和管理员绑定。不要让测试进程读取生产配置或接收更新。
2. 保留当前代码、服务单元、命令菜单和完整状态。备份 SQLite 请用 SQLite 的在线备份接口，或停止服务后备份整个数据目录，包含可能存在的 WAL。限制备份权限并验证副本完整性。
3. 停止旧实例后整体替换运行文件，保持配置和数据目录不变。按安装方式执行 `python3 activate --configure` 或 `sudo /usr/bin/python3 -EBs /opt/telegram-contact-bot/activate --system` 刷新菜单。新表和索引在启动时自动创建，无需重置数据。
4. 检查单实例、日志、`/inbox` 和 `/guard`，再用自己的测试账号检查双向引用及附件。服务启动不处理历史记录，也不会把已有拉黑状态当成内容标签。
5. 需要回退时先停服并另存最新状态。对于本次新增表的升级，可先恢复上一版程序与菜单并保留最新数据库，避免丢失上线后的路由与去重记录。旧版不会处理新增的验证、隔离和申诉。只有数据库受损时才在核对差异后从备份恢复。不要单独覆盖运行中的 SQLite 主文件。

## 常见问题

| 现象 | 排查方式 |
| --- | --- |
| 无法识别管理员 | 先从收件账号向机器人发送 `/start`，核对数字 ID。配对链接过期后请重新运行。 |
| 401 | 核对 BotFather 发放的 Token。更换 Token 后使用原数据目录重新配置。 |
| 409 | 停止其他轮询进程，检查旧 Webhook 和旧主机。每个机器人只运行一个接收端。 |
| 返回 78 | 检查是否有重复实例、已绑定的 Webhook，或机器人和收件人是否与数据库绑定一致。 |
| 图标没有显示 | 确认账号满足自定义表情使用条件，或用 `/emoji reset` 恢复默认。 |
| 未看到新菜单 | 检查管理员私聊与普通私聊的命令作用域。可直接发 `/guard` 或 `/appeal`。 |
| 验证过期 | 发送 `/status` 重新查看。已到期或已修改的暂存原件需要重新发送。 |
| 建连失败 | `sendMessage` 与 `copyMessage` 在提交请求前遇到暂时性建连故障，最多重连一次。若日志为 `not submitted`，本次请求未提交。检查域名解析、网络、系统时间和证书。 |
| 消息未确认 | 若提交请求或读取响应时连接中断，先核对双方聊天记录，再决定是否补发。不要直接重放更新。 |

首次安装后，请用另一个账号发送无敏感信息的测试留言，确认引用回复返回正确会话，再测试附件和 `/status`。停止服务不会自动恢复之前的 Webhook 或菜单。
