# 红蓝慢食碗：AO3 / Pixiv QQ 群订阅机器人

这是一个通过 NapCatQQ + OneBot 11 连接 QQ 的订阅机器人。AO3 请求可以经过本机 Clash/Mihomo，Pixiv 使用 App API 和 refresh token；Python 核心代码支持 Windows 和 Linux。

## 快速判断

- Windows：支持 Python 3.11/3.12，提供安装、启动、停止、重启和压缩备份入口。
- Linux：支持 Ubuntu 22.04/24.04、Debian 12 等 systemd 环境；NapCatQQ 和 Mihomo 仍需按各自平台方式安装。
- 数据：SQLite 订阅数据库、二分媒体和 Pixiv refresh token 可以迁移；QQ/NapCat 登录会话、Clash provider 运行状态和 GPU 模型缓存不保证跨设备可复制。
- 翻译：基础安装不包含 PyTorch/Transformers，也不下载本地模型。设置 DeepL/Azure token 后，`AO3_TRANSLATION_BACKEND=auto` 会优先调用远程服务；没有可用 token 时才尝试本地模型，模型不存在则保留原文。

## Windows

详见 [`docs/windows.md`](<E:/qq-ao3/docs/windows.md>)。最短流程：

```powershell
Copy-Item .env.example .env
.\scripts\setup.ps1
# 编辑 .env 后：
.\scripts\healthcheck.ps1
.\scripts\start-dev.ps1
```

日常入口：

- `双击重启机器人服务.cmd`：启动 NapCat/QQ，并重启机器人。
- `stop-bot-service.bat`：只停止机器人，不关闭 NapCat/QQ 和 Clash/Mihomo。
- `backup-bot-data.bat`：生成 `backups\*.zip`，数据库使用 SQLite Backup API，不需要先停机器人。

## Linux

详见 [`docs/linux.md`](<E:/qq-ao3/docs/linux.md>)。systemd 模板位于 [`deploy/systemd`](<E:/qq-ao3/deploy/systemd>)。在仓库根目录执行：

```bash
chmod +x scripts/*.sh
sudo systemctl stop ao3-qq-bot       # 停止机器人，NapCat/QQ 可保持运行
scripts/backup-bot.sh                 # 生成 backups/*.tar.gz
```

## 数据迁移

完整清单和恢复步骤见 [`docs/migration.md`](<E:/qq-ao3/docs/migration.md>)。Windows 压缩包默认包含：

- `database/ao3_qq_bot.db`：订阅、群设置、作品历史、冷却时间和翻译缓存；
- `data/erfen_cats`、`data/erfen_media`；
- `data/pixiv_auth.json`（如果存在，属于敏感凭据）；
- `config.env.example` 和 `MANIFEST.txt`。

默认不打包 `.env`、本地翻译模型、日志和渲染缓存。`.env` 应在新设备单独填写；模型可以重新下载。

## 外部依赖与安全

机器人本身不会安装 QQ、NapCatQQ、Clash/Mihomo 或 Pixiv/翻译服务账号。它们需要在目标设备单独准备：

1. NapCatQQ + 一个专用 QQ 账号，并配置 OneBot 11 反向 WebSocket；
2. Clash Verge Rev/Mihomo，AO3 相关域名走代理，控制器只监听 `127.0.0.1`；
3. 需要翻译时准备 DeepL 或 Azure Translator token；
4. 需要 Pixiv 登录可见内容时准备 refresh token，或在 Windows 上运行 `scripts/pixiv_login.py`。

不要把 `.env`、`data/pixiv_auth.json`、Mihomo secret、订阅 URL 或 API token 提交到 Git 或发到群里。
