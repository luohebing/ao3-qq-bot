# Windows 安装、运行与迁移

## 1. 需要单独安装的组件

机器人项目只负责 Python 服务，不会自动安装下面的软件：

- Windows 10/11 x64；Python 3.12（推荐）或 3.11；Git；PowerShell 5.1 或 PowerShell 7；
- NapCatQQ 和 QQ 客户端，用于登录机器人 QQ；
- Clash Verge Rev 或 Mihomo，用于 AO3 代理访问；
- 可选：DeepL/Azure Translator token；
- 可选：本地翻译模型和对应 GPU 环境。

本地翻译模型默认不安装，也不会因为运行安装脚本而下载数 GB 的模型。优先使用远程 token：DeepL → Azure → 本地模型 → 原文。没有 token、没有本地模型时，机器人仍可运行，只是不追加中文译文。

## 2. Clash/Mihomo 配置

建议让 Mihomo 只监听本机：

```yaml
mixed-port: 7897       # 也可以是其他端口，必须与 .env 一致
allow-lan: false
bind-address: 127.0.0.1
external-controller: 127.0.0.1:9090
secret: <MIHOMO_API_SECRET>
```

将 `archiveofourown.org` 和 `transformativeworks.org` 路由到可访问 AO3 的代理组，其余流量可以保持直连。不要把 mixed-port 或 external-controller 映射到公网。

在 `.env` 中填写：

```dotenv
AO3_PROXY_URL=http://127.0.0.1:7897
AO3_MIHOMO_API_URL=http://127.0.0.1:9090
AO3_MIHOMO_API_SECRET=你的控制器secret
AO3_MIHOMO_SELECTOR_GROUP=AO3-AUTO
AO3_MIHOMO_AUTO_GROUP=AO3-AUTO
```

如果只需要固定代理、不需要自动切换节点，可以留空 Mihomo selector/auto group，但仍建议保留本机 API 地址。

## 3. NapCatQQ / OneBot 11

1. 用专用 QQ 账号在 NapCatQQ 中扫码登录；不要用日常个人 QQ 作为机器人账号。
2. 配置 OneBot 11 反向 WebSocket，地址为：

   ```text
   ws://127.0.0.1:8080/onebot/v11/ws
   ```

3. 如果设置了 OneBot token，必须在机器人 `.env` 中同步填写对应变量。
4. 不要把 NapCat 管理面板或 WebSocket 端口暴露到公网。

QQ/NapCat 登录会话不保证可以跨设备复制。迁移到新 Windows 或 Linux 时，最稳妥的做法是重新扫码登录。

Pixiv 登录脚本使用可选的 `piglig/pixiv-token`，它不会随本仓库打包：

```powershell
.\.venv-bot\Scripts\python.exe -m pip install -e ".[pixiv-auth]"
.\.venv-bot\Scripts\python.exe -m pip install git+https://github.com/piglig/pixiv-token.git
```

## 4. 安装项目

在项目根目录执行：

```powershell
Copy-Item .env.example .env
.\scripts\setup.ps1
```

脚本会优先寻找 Python 3.12，其次使用 3.11，并创建独立环境 `.venv-bot`。然后编辑 `.env`，至少填写：

```dotenv
AO3_ADMIN_QQ_IDS=机器人管理员QQ号
AO3_DEFAULT_GROUP_IDS=需要默认开启的群号（可留空）
```

## 5. 远程翻译（推荐默认方案）

```dotenv
AO3_TRANSLATION_BACKEND=auto
DEEPL_API_KEY=你的DeepLKey
AZURE_TRANSLATOR_KEY=你的AzureKey
AZURE_TRANSLATOR_REGION=你的Azure区域（如需要）
```

只填写 DeepL 也可以；DeepL 不可用或额度耗尽时会尝试 Azure。token 都不可用时，机器人尝试本地模型；本地模型目录不存在则直接保留原文。

基础安装不会安装 PyTorch、Transformers 或本地模型依赖。只有确实需要本地模型时才额外安装。

NLLB：

```powershell
.\.venv-bot\Scripts\python.exe -m pip install -e ".[translation-local]"
```

TranslateGemma：

```powershell
.\.venv-bot\Scripts\python.exe -m pip install -e ".[translation-gemma]"
```

然后再按 GPU、量化配置准备 `data/models`。不要把这一步作为普通安装流程。

## 6. 启动、停止和重启

前台调试：

```powershell
.\scripts\healthcheck.ps1
.\scripts\start-dev.ps1
```

日常使用：

- `双击重启机器人服务.cmd`：按现有任务启动 NapCat/QQ，并重启机器人；
- `stop-bot-service.bat`：只停止 `python -m ao3_qq_bot`，不会关闭 QQ、NapCat 或 Clash/Mihomo；
- `backup-bot-data.bat`：生成数据库和持久化媒体的 ZIP 压缩包。

## 7. Windows 不能直接兼容的部分

- NapCatQQ 的登录会话、QQ 客户端目录不保证跨系统复制；
- Mihomo 的 provider 缓存和系统服务路径需要在新设备重新配置；
- 本地模型是否能使用取决于新设备 GPU、CUDA、量化后端，默认不迁移模型；
- 图片模式需要可显示中文的字体。项目会自动寻找微软雅黑或 Noto CJK；找不到时会退回基础字体，建议安装中文字体。

数据备份和恢复见 [`docs/migration.md`](<E:/qq-ao3/docs/migration.md>)。
