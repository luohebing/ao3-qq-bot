"""Obtain a Pixiv refresh token with piglig/pixiv-token.

This is deliberately an interactive local script.  Credentials are requested
with a hidden password prompt and are never written to the bot's files.  The
token fetcher's browser cache is kept under ``data/pixiv-token-cache``; the bot
itself receives only the refresh token in ``data/pixiv_auth.json``.

Run from the project root:
    .venv-bot\\Scripts\\python.exe scripts\\pixiv_login.py
"""

from __future__ import annotations

import getpass
import json
import os
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from ao3_qq_bot.settings import Settings  # noqa: E402


def main() -> int:
    try:
        import pixiv_token_fetcher
        from cloakbrowser import launch as cloak_launch
    except ImportError as exc:
        print(f"缺少登录工具依赖：{exc}")
        print(r"请运行：.venv-bot\Scripts\python.exe -m pip install -e .[pixiv-auth]")
        print(r"然后安装 token 获取器：.venv-bot\Scripts\python.exe -m pip install git+https://github.com/piglig/pixiv-token.git")
        return 1

    settings = Settings(_env_file=str(PROJECT_ROOT / ".env"))
    # The fetcher exchanges the captured OAuth code with ``requests`` (outside
    # Playwright), so route that request through Clash as well.
    os.environ.setdefault("HTTP_PROXY", settings.proxy_url)
    os.environ.setdefault("HTTPS_PROXY", settings.proxy_url)
    chrome = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe"
    if chrome.is_file():
        # Avoid a second Chromium download; piglig/pixiv-token still applies
        # its Playwright automation and stealth arguments to the local Chrome.
        os.environ.setdefault("CLOAKBROWSER_BINARY_PATH", str(chrome))

    # The upstream fetcher does not expose a proxy argument.  Bind its browser
    # launcher to the same Clash HTTP proxy used by the bot.
    pixiv_token_fetcher.launch = lambda headless=True: cloak_launch(  # type: ignore[assignment]
        headless=headless,
        proxy=settings.proxy_url,
        locale="ja-JP",
    )

    cache_dir = settings.resolved_data_dir / "pixiv-token-cache"
    mode = input("登录方式：1=自动填写账号密码，2=在浏览器窗口手动登录 [1]：").strip() or "1"
    if mode == "2":
        account = input("用于缓存命名的 Pixiv 邮箱（可留空）：").strip() or "manual"
        fetcher = pixiv_token_fetcher.PixivTokenFetcher(
            username=None,
            password=None,
            headless=False,
            cache_dir=cache_dir,
            account=account,
        )
    else:
        email = input("Pixiv 登录邮箱：").strip()
        if not email:
            print("邮箱不能为空。")
            return 1
        password = getpass.getpass("Pixiv 密码（不会显示，也不会保存）：")
        if not password:
            print("密码不能为空。")
            return 1
        fetcher = pixiv_token_fetcher.PixivTokenFetcher(
            username=email,
            password=password,
            # Visible mode lets you manually complete CAPTCHA/2FA if Pixiv asks.
            headless=False,
            cache_dir=cache_dir,
            account=email,
        )
        password = ""
    try:
        print("正在打开 Pixiv 登录窗口；如出现验证，请在窗口中完成。")
        if mode == "2":
            code = fetcher.fetch_code()
            if not code:
                raise RuntimeError("没有捕获到授权回调；请在 120 秒内完成登录并确认跳转")
            token_info = fetcher.exchange_token(code)
            if "access_token" not in token_info:
                raise RuntimeError(f"Token exchange failed: {token_info}")
            token = fetcher._save_cache(token_info, fetcher.account or "manual")
        else:
            token = fetcher.get_token()
    except Exception as exc:
        print(f"Pixiv 登录失败：{exc}")
        return 1

    refresh_token = str(token.get("refresh_token") or "").strip()
    if not refresh_token:
        print("登录工具没有返回 refresh token。")
        return 1
    auth_file = settings.resolved_pixiv_auth_file
    auth_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = auth_file.with_suffix(auth_file.suffix + ".tmp")
    temporary.write_text(
        json.dumps({"refresh_token": refresh_token}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(auth_file)
    try:
        auth_file.chmod(0o600)
    except OSError:
        pass
    print("登录成功。refresh token 已保存到 data\\pixiv_auth.json；现在可以重启机器人。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
