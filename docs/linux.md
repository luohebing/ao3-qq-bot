# Linux 部署（Ubuntu 22.04/24.04、Debian 12）

Linux 支持 Python 服务和 systemd 运行，但 QQ/NapCatQQ、Mihomo 的安装方式取决于发行版和上游版本，不能把 Windows 的 QQ/NapCat 目录直接复制过来。

## 1. 外部依赖

以 Ubuntu/Debian 为例，先准备：

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip curl ca-certificates fonts-noto-cjk tar gzip
```

还需要单独安装并配置：

1. Linux 可用的 NapCatQQ/QQ 方案，并用专用 QQ 账号重新扫码登录；
2. Linux 版 Mihomo，监听 `127.0.0.1` 的 mixed-port 和 external-controller；
3. OneBot 11 反向 WebSocket，使 NapCat 连接到 `ws://127.0.0.1:8080/onebot/v11/ws`；
4. 可选的 DeepL/Azure Translator token。

项目不自动安装 QQ、NapCat、Mihomo，也不负责绕过发行版或上游的登录限制。

## 2. 创建服务用户和目录

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin ao3bot || true
sudo install -d -o ao3bot -g ao3bot /opt/ao3-qq-bot /var/lib/ao3-qq-bot
sudo install -d -m 700 /etc/ao3-qq-bot
```

将项目复制到 `/opt/ao3-qq-bot`，创建独立 Python 环境：

```bash
sudo -u ao3bot python3 -m venv /opt/ao3-qq-bot/.venv
sudo -u ao3bot /opt/ao3-qq-bot/.venv/bin/python -m pip install --upgrade pip
sudo -u ao3bot /opt/ao3-qq-bot/.venv/bin/pip install -e /opt/ao3-qq-bot
```

这一步是 token-only 基础安装，不包含 PyTorch、Transformers 或本地模型依赖。确实需要本地模型时再选择一个 extra：

```bash
# NLLB
sudo -u ao3bot /opt/ao3-qq-bot/.venv/bin/pip install -e '/opt/ao3-qq-bot[translation-local]'
# TranslateGemma（还需要匹配 GPU/量化后端）
sudo -u ao3bot /opt/ao3-qq-bot/.venv/bin/pip install -e '/opt/ao3-qq-bot[translation-gemma]'
```

本地翻译模型默认不安装、不下载。推荐在 `/etc/ao3-qq-bot/secrets.env` 中填写远程 token：

```dotenv
AO3_BOT_DATA_DIR=/var/lib/ao3-qq-bot
AO3_BOT_LOG_DIR=/var/log/ao3-qq-bot
AO3_PROXY_URL=http://127.0.0.1:7897
AO3_MIHOMO_API_URL=http://127.0.0.1:9090
AO3_MIHOMO_API_SECRET=你的secret
AO3_ADMIN_QQ_IDS=机器人管理员QQ号
AO3_TRANSLATION_BACKEND=auto
DEEPL_API_KEY=你的DeepLKey
AZURE_TRANSLATOR_KEY=你的AzureKey
AZURE_TRANSLATOR_REGION=你的Azure区域
```

设置权限：

```bash
sudo chown root:ao3bot /etc/ao3-qq-bot/secrets.env
sudo chmod 640 /etc/ao3-qq-bot/secrets.env
```

DeepL 不可用时会尝试 Azure；两者都不可用且没有本地模型时，机器人发送原文，不会因为翻译依赖缺失而无法启动。

## 3. systemd

仓库的 [`deploy/systemd`](<E:/qq-ao3/deploy/systemd>) 文件是模板，安装前请检查：

- `ao3-qq-bot.service` 的 Python 路径、用户和数据目录；
- `mihomo.service` 的二进制路径和配置目录；
- `napcat.service` 的启动命令。`/opt/napcat/napcat.sh` 只是示例路径，必须替换成实际命令。

安装：

```bash
sudo cp deploy/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mihomo
sudo systemctl enable --now napcat
sudo systemctl enable --now ao3-qq-bot
sudo journalctl -u ao3-qq-bot -f
```

如果 NapCat 不是 systemd 服务，先手动启动并登录 QQ，再只启用 `ao3-qq-bot`。

## 4. 停止和备份

只停止机器人：

```bash
sudo systemctl stop ao3-qq-bot
# 或：scripts/stop-bot.sh
```

生成压缩备份（SQLite 使用 Backup API）：

```bash
chmod +x scripts/*.sh
scripts/backup-bot.sh
```

备份脚本默认生成 `backups/ao3_qq_bot_时间.tar.gz`，不包含 `.env`、日志、渲染缓存和本地模型，但可能包含 `data/pixiv_auth.json`，因此仍需按密钥处理。

## 5. Linux 与 Windows 的差异

- `.bat` 文件不能在 Linux 使用；使用 `scripts/stop-bot.sh`、`scripts/backup-bot.sh` 或 systemd 命令；
- QQ/NapCat 登录状态建议重新扫码，不能依赖跨系统复制；
- 图片渲染需要 `fonts-noto-cjk` 等中文字体；
- 本地模型需另行安装 PyTorch/Transformers、模型权重和 GPU 后端，默认不安装；
- Mihomo provider、系统服务路径和桌面登录组件不能直接从 Windows 复制。

完整恢复流程见 [`docs/migration.md`](<E:/qq-ao3/docs/migration.md>)。
