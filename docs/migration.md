# 数据备份与迁移

## 哪些内容可以迁移

| 内容 | 位置 | 是否建议迁移 | 说明 |
|---|---|---:|---|
| 订阅、群开关、冷却时间、作品历史、翻译缓存 | `data/ao3_qq_bot.db` | 是 | 使用 SQLite Backup API 生成，不要在运行中直接复制数据库 |
| 二分图片/动画表情 | `data/erfen_cats`、`data/erfen_media` | 是 | 目录可直接复制 |
| Pixiv 登录凭据 | `data/pixiv_auth.json` | 可选 | 是敏感 refresh token；迁移失败时在新设备重新登录 |
| Pixiv 封面和图片缓存 | `data/pixiv_covers` | 否 | 缓存会自动重新下载 |
| 本地模型 | `data/models` | 可选 | 默认不安装；约数 GB，且要匹配新设备 GPU/量化配置 |
| 日志、图片渲染缓存、测试缓存 | `logs`、`data/message_cards*` | 否 | 不影响订阅状态 |
| QQ/NapCat 登录会话 | NapCat 安装目录和 QQ 配置 | 否 | 不保证跨 Windows/Linux 复制；建议重新扫码登录 |
| Clash/Mihomo provider 状态 | Mihomo 安装目录 | 否 | 在新设备重新安装并填写订阅 URL |

## Windows 生成备份

双击项目根目录的 `backup-bot-data.bat`，或在 PowerShell 中运行：

```powershell
.\backup-bot-data.ps1
```

默认生成 `backups\ao3_qq_bot_时间戳.zip`。脚本会使用 SQLite Backup API，因此机器人可以保持运行；如果希望同时迁移配置文件，可明确执行：

```powershell
.\backup-bot-data.ps1 -IncludeEnv
```

`-IncludeEnv` 会把 API key、Mihomo secret 等写入压缩包，仅应在加密的私有存储中使用。

## Windows 恢复

先停止机器人（不要只关闭 QQ 窗口）：

```powershell
.\stop-bot-service.bat
```

然后在新项目目录执行：

```powershell
.\scripts\restore.ps1 -Source .\backups\ao3_qq_bot_YYYYMMDD_HHMMSS.zip
```

恢复脚本会在替换旧数据库前留下 `ao3_qq_bot.db.before-restore-时间戳.bak`，不会覆盖 `.env`。恢复完成后必须重新检查：

- `AO3_PROXY_URL`、`AO3_MIHOMO_API_URL` 和 Mihomo secret；
- `AO3_ADMIN_QQ_IDS`；
- OneBot 反向 WebSocket 地址和 token；
- DeepL/Azure token；
- 如果 Pixiv token 失效，重新执行登录流程。

## Linux 生成备份

安装依赖并创建虚拟环境后，在仓库根目录执行：

```bash
chmod +x scripts/*.sh
scripts/backup-bot.sh
```

也可以指定输出路径：

```bash
scripts/backup-bot.sh /var/backups/ao3_qq_bot_$(date +%Y%m%d).tar.gz
```

脚本输出 tar.gz，内容与 Windows 备份相同。systemd 部署时建议先停服务再恢复：

```bash
sudo systemctl stop ao3-qq-bot
tar -xzf /var/backups/ao3_qq_bot_YYYYMMDD.tar.gz -C /tmp/ao3-qq-restore
sudo install -d -o ao3bot -g ao3bot /var/lib/ao3-qq-bot
sudo cp /tmp/ao3-qq-restore/database/ao3_qq_bot.db /var/lib/ao3-qq-bot/ao3_qq_bot.db
sudo cp -a /tmp/ao3-qq-restore/data/. /var/lib/ao3-qq-bot/
sudo chown -R ao3bot:ao3bot /var/lib/ao3-qq-bot
sudo systemctl start ao3-qq-bot
```

不要把 `.env` 当作普通数据覆盖。Linux 的 secret 文件通常位于 `/etc/ao3-qq-bot/secrets.env`，应在新设备按当地端口和凭据重新填写。

## 迁移后检查

1. 先启动 Clash/Mihomo，确认 AO3 域名可以通过代理访问。
2. 启动 NapCatQQ，重新登录机器人 QQ，并确认反向 WebSocket 已连接。
3. 启动机器人，查看 `/ao3 list`、`/pixiv list` 和 `/cooldown <群号>`。
4. 先使用 `preview` 或手动 `check` 做小范围验证，再开启长期监听。
