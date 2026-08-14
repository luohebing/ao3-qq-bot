from __future__ import annotations

import asyncio
import logging
import re
import shlex
import time
from datetime import UTC, datetime, timedelta, timezone

from nonebot import get_driver, on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageSegment
from nonebot.exception import FinishedException
from nonebot.params import CommandArg

from .ao3 import AO3Error, WorkData, normalize_work_url
from .app import Application, configure_logging
from .models import GroupService
from .settings import Settings

settings = Settings()
app: Application | None = None
_recent_usage: dict[tuple[str, str], float] = {}
RECENT_COOLDOWN_SECONDS = 120
logger = logging.getLogger(__name__)


async def send_group(group_id: str, items) -> None:  # type: ignore[no-untyped-def]
    bot = next(iter(get_driver().bots.values()))
    signature = "\n——红蓝慢食碗嗷嗷"
    message = Message()
    for index, (text, image) in enumerate(items):
        if image:
            message.append(MessageSegment.image(file=image.resolve().as_uri()))
        if text:
            if index:
                message.append("\n\n")
            message.append(text)
    message.append(signature)
    await bot.send_group_msg(group_id=int(group_id), message=message)


async def send_pixiv_group(group_id: str, items) -> None:  # type: ignore[no-untyped-def]
    bot = next(iter(get_driver().bots.values()))
    message = Message()
    signature = "\n——红蓝慢食碗嗷嗷"
    for index, (text, cover) in enumerate(items):
        if cover:
            message.append(MessageSegment.image(file=cover.resolve().as_uri()))
        if index:
            message.append("\n\n")
        message.append(text)
    message.append(signature)
    await bot.send_group_msg(group_id=int(group_id), message=message)


async def send_erfen_group(group_id: str, payload) -> None:  # type: ignore[no-untyped-def]
    bot = next(iter(get_driver().bots.values()))
    if isinstance(payload, list):
        message = Message()
        for part in payload:
            if part.get("type") == "image" and part.get("path"):
                message.append(MessageSegment("image", {"file": part["path"], "sub_type": part.get("sub_type", "0")}))
            else:
                message.append(MessageSegment(part.get("type", "text"), part.get("data", {})))
    else:
        message = Message(str(payload))
    await bot.send_group_msg(group_id=int(group_id), message=message)


async def send_erfen_cat(group_id: str, image_path) -> None:  # type: ignore[no-untyped-def]
    bot = next(iter(get_driver().bots.values()))
    await bot.send_group_msg(
        group_id=int(group_id),
        # NapCat uses sub_type=1 for QQ's animated-expression presentation.
        message=MessageSegment("image", {"file": image_path.resolve().as_uri(), "sub_type": "1"}),
    )


@get_driver().on_startup
async def startup() -> None:
    global app
    configure_logging()
    app = Application(settings, send_group, send_pixiv_group, send_erfen_group, send_erfen_cat)
    await app.start()


@get_driver().on_shutdown
async def shutdown() -> None:
    if app:
        await app.stop()


ao3 = on_command("ao3", priority=10, block=True)
pixiv = on_command("pixiv", priority=10, block=True)
erfen = on_command("erfen", priority=10, block=True)
cooldown = on_command("cooldown", priority=10, block=True)
erfen_listener = on_message(priority=99, block=False)


def bot_admin(event: GroupMessageEvent) -> bool:
    return str(event.user_id) in settings.admin_qq_ids


def group_manager(event: GroupMessageEvent) -> bool:
    return bot_admin(event) or event.sender.role in {"owner", "admin"}


_CHINA_TZ = timezone(timedelta(hours=8))


def _format_cooldown(last: datetime | None, interval_seconds: int, now: datetime) -> str:
    interval_seconds = max(0, int(interval_seconds))
    interval_minutes = interval_seconds // 60
    if last is None:
        return (
            f"\u95f4\u9694 {interval_minutes} \u5206\u949f\uff1b"
            "\u4e0a\u6b21\u68c0\u67e5\uff1a\u65e0\u8bb0\u5f55\uff1b\u72b6\u6001\uff1a\u7acb\u5373\u53ef\u68c0\u67e5"
        )
    if last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    due_at = last + timedelta(seconds=interval_seconds)
    remaining = int((due_at - now).total_seconds())
    last_text = last.astimezone(_CHINA_TZ).strftime("%m-%d %H:%M:%S")
    due_text = due_at.astimezone(_CHINA_TZ).strftime("%m-%d %H:%M:%S")
    if remaining > 0:
        status = f"\u8fd8\u6709 {remaining // 3600}\u65f6{remaining % 3600 // 60}\u5206{remaining % 60}\u79d2"
    else:
        overdue = abs(remaining)
        status = f"\u5df2\u5230\u671f {overdue // 3600}\u65f6{overdue % 3600 // 60}\u5206{overdue % 60}\u79d2"
    return (
        f"\u95f4\u9694 {interval_minutes} \u5206\u949f\uff1b"
        f"\u4e0a\u6b21 {last_text}\uff1b\u9884\u8ba1 {due_text}\uff1b{status}"
    )


def _cooldown_report(group_id: str) -> str:
    if app is None:
        return "\u673a\u5668\u4eba\u6b63\u5728\u542f\u52a8\uff0c\u8bf7\u7a0d\u540e\u518d\u8bd5\u3002"
    now = datetime.now(UTC)
    with app.db.session() as session:
        group = session.get(GroupService, group_id)
    group_status = "\u5f00\u542f" if group and group.enabled else "\u5173\u95ed"
    ao3_rows = app.list_subscriptions(group_id)
    pixiv_rows = app.list_pixiv_subscriptions(group_id)
    lines = [f"\u7fa4 {group_id} \u5b9a\u65f6\u76d1\u542c：{group_status}"]
    if not ao3_rows and not pixiv_rows:
        lines.append("\u672c\u7fa4\u6682\u65e0 AO3/Pixiv \u8ba2\u9605\u3002")
        return "\n".join(lines)
    for row in ao3_rows:
        state = "\u542f\u7528" if row.enabled else "\u505c\u7528"
        lines.append(f"AO3 \u300c{row.name}\u300d（{state}\uff0c{row.mode}\uff09")
        lines.append(f"  \u65b0\u4f5c：{_format_cooldown(row.last_new_check_at, row.new_check_interval, now)}")
        lines.append(f"  \u66f4\u65b0：{_format_cooldown(row.last_updated_check_at, row.updated_check_interval, now)}")
    for row in pixiv_rows:
        state = "\u542f\u7528" if row.enabled else "\u505c\u7528"
        lines.append(f"Pixiv \u300c{row.name}\u300d（{state}\uff0c\u6807\u7b7e：{row.tag}\uff09")
        lines.append(f"  \u68c0\u67e5：{_format_cooldown(row.last_check_at, row.check_interval, now)}")
    return "\n".join(lines)


@cooldown.handle()
async def handle_cooldown(event: GroupMessageEvent, args: Message = CommandArg()) -> None:
    if not bot_admin(event):
        await cooldown.finish("\u6b64\u8c03\u8bd5\u6307\u4ee4\u4ec5\u9650\u673a\u5668\u4eba\u7ba1\u7406\u5458\u4f7f\u7528\u3002")
    try:
        parts = shlex.split(args.extract_plain_text().strip())
    except ValueError:
        await cooldown.finish("\u7fa4\u53f7\u53c2\u6570\u4e0d\u6b63\u786e\u3002")
    if len(parts) > 1 or (parts and not re.fullmatch(r"\d+", parts[0])):
        await cooldown.finish("\u7528\u6cd5\uff1a/cooldown [\u7fa4\u53f7]\u3002")
    target_group = parts[0] if parts else str(event.group_id)
    await cooldown.finish(_cooldown_report(target_group))


async def _add_erfen_reply(event: GroupMessageEvent) -> str:
    """Store the single image/animated-expression message being replied to.

    NoneBot's command parser does not match a command when a QQ reply segment
    precedes the text (the incoming message then goes only through the generic
    ``on_message`` matcher).  Keep the actual add operation in one helper so
    both matcher paths behave identically.
    """
    if app is None:
        return "机器人正在启动，请稍后再试。"
    if not bot_admin(event):
        return "仅机器人管理员可添加二分表情。"

    raw_event = str(event.message)
    # OneBot's adapter removes the reply segment from ``event.message`` and
    # exposes it as ``event.reply`` instead.  The event description still shows
    # ``[reply:id=...]``, which made the previous segment-only lookup look as
    # if the quoted message had disappeared.
    reply = getattr(event, "reply", None)
    reply_id = str(getattr(reply, "message_id", "")) if reply is not None else ""
    # ``original_message`` is preserved before the adapter removes the reply
    # segment.  It is the reliable fallback when NapCat/NoneBot does not keep
    # the parsed Reply object on the event delivered to a matcher.
    original_message = getattr(event, "original_message", None)
    if not reply_id and original_message is not None:
        original_reply = next(
            (segment for segment in original_message if str(segment.type) == "reply"),
            None,
        )
        if original_reply is not None:
            reply_id = str(original_reply.data.get("id", ""))
    if not reply_id:
        match = re.search(r"\[reply:id=(\d+)\]", raw_event)
        reply_id = match.group(1) if match else ""
    logging.getLogger(__name__).warning(
        "Erfen add request: raw=%r reply_id=%r segments=%s",
        raw_event,
        reply_id,
        [(str(segment.type), sorted(segment.data.keys())) for segment in event.message],
    )
    if not reply_id:
        return "请回复一条单张图片或动画表情后发送 /erfen add"

    bot = next(iter(get_driver().bots.values()), None)
    # Prefer the fully parsed message carried by the Reply model.  It already
    # contains the image URL and avoids a second API call in most NapCat builds.
    message = getattr(reply, "message", None) if reply is not None else None
    if message is None or len(message) == 0:
        try:
            if bot is None:
                raise RuntimeError("no connected OneBot instance")
            replied = await bot.get_msg(message_id=int(reply_id))
            raw_message = replied.get("message", [])
            if isinstance(raw_message, str):
                message = Message(raw_message)
            else:
                message = Message(
                    MessageSegment(str(segment.get("type", "text")), dict(segment.get("data", {})))
                    for segment in raw_message
                    if isinstance(segment, dict)
                )
        except Exception:
            logging.getLogger(__name__).warning("Unable to fetch replied Erfen message", exc_info=True)
            return "读取被回复消息失败，请稍后重试喵。"
    logging.getLogger(__name__).warning(
        "Erfen add replied message segments: %s",
        [(str(segment.type), dict(segment.data)) for segment in message],
    )
    # NapCat may omit image.url in get_msg and expose only the file token.
    for segment in message:
        if str(segment.type) == "image" and not segment.data.get("url") and segment.data.get("file"):
            try:
                image_info = await bot.get_image(file=str(segment.data["file"]))
                logging.getLogger(__name__).info(
                    "Erfen add get_image returned keys: %s", sorted(image_info.keys())
                )
                if image_info.get("url"):
                    segment.data["url"] = image_info["url"]
            except Exception:
                logging.getLogger(__name__).warning("Unable to resolve replied Erfen image", exc_info=True)
    try:
        added = await app.erfen_service.add_cat(message)
    except Exception:
        logging.getLogger(__name__).warning("Erfen add failed", exc_info=True)
        return "保存表情失败，请稍后重试喵。"
    logging.getLogger(__name__).warning("Erfen add result: %s", added)
    return "已加入二分关键词的随机表情池，喵。" if added else "只能添加一条只含图片或动画表情的被回复消息。"


@ao3.handle()
async def handle(event: GroupMessageEvent, args: Message = CommandArg()) -> None:
    if app is None:
        await ao3.finish("红蓝慢食碗正在启动，请稍后再试，喵。")
    try:
        parts = shlex.split(args.extract_plain_text())
    except ValueError:
        await ao3.finish("命令参数引号不完整。")
    if not parts:
        await ao3.finish("请输入 /ao3 help 查看帮助，喵。")
    action, group_id = parts[0].lower(), str(event.group_id)
    if action == "cooldown":
        if not bot_admin(event):
            await ao3.finish("\u6b64\u8c03\u8bd5\u6307\u4ee4\u4ec5\u9650\u673a\u5668\u4eba\u7ba1\u7406\u5458\u4f7f\u7528\u3002")
        if len(parts) > 2 or (len(parts) == 2 and not re.fullmatch(r"\d+", parts[1])):
            await ao3.finish("\u7528\u6cd5\uff1a/ao3 cooldown [\u7fa4\u53f7]\u3002")
        await ao3.finish(_cooldown_report(parts[1] if len(parts) == 2 else group_id))
    manager_actions = {"add", "remove", "rename", "list", "check", "enable", "disable", "interval", "format", "translate"}
    if action in manager_actions and not group_manager(event):
        await ao3.finish("订阅管理仅限本群群主、群管理员或机器人管理员使用，喵。")
    if action in {"on", "off", "preview"} and not bot_admin(event):
        await ao3.finish("此命令仅限机器人管理员使用，喵。")
    try:
        if action == "translate" and len(parts) == 2:
            value = parts[1].lower()
            if value not in {"on", "off"}:
                await ao3.finish("\u7528\u6cd5\uff1a/ao3 translate on|off")
            enabled = value == "on"
            app.set_translation_enabled(group_id, "ao3", enabled)
            await ao3.finish("\u672c\u7fa4 AO3 \u7684\u53cc\u8bed\u5bf9\u7167\u5df2\u5f00\u542f\uff1b\u8ba2\u9605\u3001recent \u4e0e preview \u5747\u4f1a\u4fdd\u7559\u539f\u6587\u5e76\u5728\u540e\u65b9\u9644\u4e0a\u8bd1\u6587\uff0c\u55b5\u3002" if enabled else "\u672c\u7fa4 AO3 \u7684\u53cc\u8bed\u5bf9\u7167\u5df2\u5173\u95ed\uff0c\u55b5\u3002")
        if action == "format" and len(parts) == 3:
            mode = parts[2].lower()
            if mode not in {"text", "image"}:
                await ao3.finish("\u6a21\u5f0f\u53ea\u80fd\u662f text \u6216 image\u3002")
            done = app.set_ao3_message_mode(group_id, parts[1], mode)
            await ao3.finish(f"\u5df2\u5c06\u8ba2\u9605\u300c{parts[1]}\u300d\u7684\u63a8\u9001\u683c\u5f0f\u8bbe\u4e3a {mode}\uff0c\u55b5\u3002" if done else "\u672a\u627e\u5230\u8be5\u8ba2\u9605\uff0c\u55b5\u3002")
        if action == "interval" and len(parts) == 3:
            minutes = int(parts[2])
            if not 5 <= minutes <= 1440:
                await ao3.finish("\u95f4\u9694\u5fc5\u987b\u662f 5 \u5230 1440 \u5206\u949f\u4e4b\u95f4\u7684\u6574\u6570\u3002")
            done = app.set_ao3_interval(group_id, parts[1], minutes)
            await ao3.finish(f"\u5df2\u5c06\u8ba2\u9605\u300c{parts[1]}\u300d\u7684\u76d1\u542c\u95f4\u9694\u8bbe\u4e3a {minutes} \u5206\u949f\uff0c\u55b5\u3002" if done else "\u672a\u627e\u5230\u8be5\u8ba2\u9605\uff0c\u55b5\u3002")
        if action == "help":
            await ao3.finish(
                "\u53cc\u8bed\u5bf9\u7167\uff1a/ao3 translate on|off\uff0c\u4ec5\u63a7\u5236\u672c\u7fa4 AO3 \u7684\u8ba2\u9605\u3001recent \u4e0e preview\uff1b\u9ed8\u8ba4\u5173\u95ed\uff0c\u4fdd\u7559\u539f\u6587\u5e76\u5728\u5176\u540e\u9644\u8bd1\u6587\u3002\n\n"
                "\u7ffb\u8bd1\u6a21\u578b\u7531 .env \u4e2d AO3_TRANSLATION_BACKEND \u5207\u6362\uff1aauto \u4f1a\u6309 DeepL \u2192 Azure \u2192 \u672c\u5730\u6a21\u578b \u2192 \u539f\u6587\u964d\u7ea7\uff1b\u4e5f\u53ef\u624b\u52a8\u6307\u5b9a nllb \u6216 translategemma\uff0c\u4fee\u6539\u540e\u9700\u91cd\u542f\u3002\n"
                "TranslateGemma \u53ef\u7528 AO3_TRANSLATION_QUANTIZATION=bf16\u3001torchao-int4 \u6216 torchao-int8\uff1b\u65e7 4bit/8bit bitsandbytes \u8def\u5f84\u4f1a\u81ea\u52a8\u9000\u56de bf16\u3002\n"
                "torchao-int4 \u9ed8\u8ba4\u7ec4\u5927\u5c0f\u4e3a 32\uff1b\u53ef\u7528 AO3_TRANSLATION_TORCHAO_GROUP_SIZE \u8c03\u6574\u3002\n\n"
                "红蓝慢食碗的 AO3 订阅帮助喵（以下指令仅群管理员可用）\n"
                "/ao3 add <名称> <AO3 Tag 链接> [模式] [首次策略]\n"
                "  新建或更新本群订阅。Tag 链接可使用 AO3 标签页或 feed.atom 链接。\n"
                "  模式：new=仅新作品；updated=仅新章节/更新；both=两者都推送（默认）。\n"
                "  首次策略：silent=只建立基线、不推送历史作品（默认）；latest_n=推送最近 N 条；recent_days=推送最近 N 天。\n"
                "  latest_n / recent_days 的数量目前由机器人默认配置决定。\n\n"
                "/ao3 list\n"
                "  列出本群全部订阅及其模式、启用状态和初始化状态。\n\n"
                "/ao3 check [名称]\n"
                "  立即检查本群全部订阅；提供名称时只检查指定订阅。\n\n"
                "/ao3 enable <名称>｜/ao3 disable <名称>\n"
                "  启用或暂停指定订阅，保留已有记录和去重状态。\n\n"
                "/ao3 remove <名称>\n"
                "  删除指定订阅及其推送记录，之后重新添加会重新建立基线。\n\n"
                "/ao3 rename <旧名称> <新名称>\n"
                "  修改当前群内订阅的显示名称，不影响订阅内容、状态或去重记录。\n\n"
                "/ao3 help\n"
                "  显示本帮助。\n\n"
                "权限说明：add、list、check、enable、disable、remove 仅限群主、群管理员或机器人管理员；\n"
                "on、off 仅限机器人管理员；recent 对所有群成员开放，普通成员每 2 分钟最多使用一次。\n\n"
                "/ao3 on｜/ao3 off\n"
                "  启用或暂停机器人对当前群的定时订阅监测；默认关闭，暂停不会删除订阅或已有记录。\n\n"
                "/ao3 recent <订阅名称> [n] [new|updated]\n"
                "  查看指定订阅最近记录的作品。n 为 1 到 10，默认 3；new 按发布时间排序，updated 按 AO3 更新时间排序（默认）。\n\n"
                "/cooldown [群号]\n"
                "  仅机器人管理员可用；查询指定群（留空则查询当前群）的 AO3/Pixiv 监听冷却。"
            )
        if action in {"on", "off"} and len(parts) == 1:
            app.set_group_service_enabled(group_id, action == "on")
            await ao3.finish("已启用本群定时订阅监测，嗷嗷。" if action == "on" else "已暂停本群定时订阅监测；订阅和历史记录已保留，喵。")
        if action == "recent" and 2 <= len(parts) <= 4:
            limit = int(parts[2]) if len(parts) >= 3 else 3
            order = parts[3].lower() if len(parts) == 4 else "updated"
            if not 1 <= limit <= 10:
                raise ValueError("n 必须是 1 到 10 之间的整数")
            if order not in {"new", "updated"}:
                raise ValueError("排序类型只能是 new 或 updated")
            if not group_manager(event):
                import time

                key = (group_id, str(event.user_id))
                now = time.monotonic()
                remaining = RECENT_COOLDOWN_SECONDS - (now - _recent_usage.get(key, 0))
                if remaining > 0:
                    await ao3.finish(f"查询过于频繁，请在 {int(remaining) + 1} 秒后再试。")
                _recent_usage[key] = now
            await ao3.send("正在翻找最近作品信息，请稍候，喵…")
            works = await app.recent_works(group_id, parts[1], limit, order)
            if not works:
                await ao3.finish("该订阅尚未记录到作品；请先完成一次检查，喵。")
            heading = "最近发布作品" if order == "new" else "最近更新作品"
            messages = [f"【{heading}｜{parts[1]}】"]
            for work in works:
                message = app.service.format_message(work, "new" if order == "new" else "chapter")
                translated = await app.translate_ao3_for_group(
                    group_id, app.service.translation_source(work), work.work_id
                )
                messages.append(f"{message}\n{translated}" if translated else message)
            if app.ao3_message_mode(group_id, parts[1]) == "image":
                await send_group(group_id, [("", app.renderer.render(message)) for message in messages[1:]])
                await ao3.finish()
            await ao3.finish("\n\n".join(messages))
        if action == "add" and len(parts) >= 3:
            app.add_subscription(group_id, parts[1], parts[2], parts[3] if len(parts) > 3 else "both", parts[4] if len(parts) > 4 else "silent", str(event.user_id))
            await ao3.finish(f"已创建订阅 {parts[1]}；首次检查将按 {parts[4] if len(parts)>4 else 'silent'} 建立基线，喵。")
        if action == "list":
            rows = app.list_subscriptions(group_id)
            text = "\n".join(f"{x.name}｜{x.mode}｜{'启用' if x.enabled else '停用'}｜{'已初始化' if x.initialized else '待初始化'}" for x in rows) or "本群暂无订阅。"
            await ao3.finish(text)
        if action in {"enable", "disable", "remove"} and len(parts) == 2:
            done = app.remove_subscription(group_id, parts[1]) if action == "remove" else app.set_enabled(group_id, parts[1], action == "enable")
            await ao3.finish("操作完成，嗷嗷。" if done else "未找到该订阅，喵。")
        if action == "rename" and len(parts) == 3:
            done = app.rename_subscription(group_id, parts[1], parts[2])
            await ao3.finish("订阅名称已修改，嗷嗷。" if done else "未找到该订阅，喵。")
        if action == "check":
            names = parts[1:]
            rows = [x for x in app.list_subscriptions(group_id) if not names or x.name in names]
            if not rows:
                await ao3.finish("未找到要检查的订阅。")
            await ao3.send(f"正在检查 {len(rows)} 个订阅，请稍候，喵…")
            results: list[str | None] = []
            recovered = False
            for row in rows:
                result = await app.service.check(row.id)
                if result and not recovered:
                    recovered = True
                    await ao3.send("AO3 路由异常，正在切换节点并重试当前订阅，嗷嗷…")
                    if await app.recover_route_for_error(result):
                        result = await app.service.check(row.id)
                results.append(result)
            failures = [result for result in results if result]
            if failures:
                await ao3.finish("检查完成，但存在失败：\n" + "\n".join(failures))
            await ao3.finish(f"检查完成：{len(rows)} 个订阅已处理，嗷嗷。")
        if action == "preview" and 2 <= len(parts) <= 3:
            preview_mode = parts[2].lower() if len(parts) == 3 else "image"
            if preview_mode not in {"text", "image"}:
                raise ValueError("preview format must be text or image")
            work_id, work_url = normalize_work_url(parts[1])
            await ao3.send("正在生成测试新作推送，请稍候，喵…")
            try:
                work = await app.collector.details(WorkData(work_id=work_id, title="", url=work_url))
            except AO3Error as exc:
                await ao3.send("AO3 路由异常，正在切换节点并重试测试作品，嗷嗷…")
                if not await app.recover_route_for_error(str(exc)):
                    raise
                work = await app.collector.details(WorkData(work_id=work_id, title="", url=work_url))
            message = app.service.format_message(work, "new")
            translated = await app.translate_ao3_for_group(
                group_id, app.service.translation_source(work), work.work_id
            )
            if translated:
                message = f"{message}\n{translated}"
            if preview_mode == "image":
                await send_group(group_id, [("", app.renderer.render(message))])
                await ao3.finish()
            await ao3.finish(message.replace("【AO3 新作品】", "【测试：模拟 AO3 新作品】", 1))
    except (ValueError, AO3Error) as exc:
        await ao3.finish(str(exc))
    await ao3.finish("用法错误。")
@erfen.handle()
async def handle_erfen(event: GroupMessageEvent, args: Message = CommandArg()) -> None:
    if app is None:
        await erfen.finish("\u673a\u5668\u4eba\u6b63\u5728\u542f\u52a8\uff0c\u8bf7\u7a0d\u540e\u518d\u8bd5\u3002")
    try:
        raw_args = args.extract_plain_text().strip()
        raw_event = str(event.message)
        # Some NapCat reply messages keep the command text in the rendered
        # event but not in CommandArg. Use that lossless representation as a
        # fallback for the one action that must be tied to a reply.
        if re.search(r"/erfen\s+add\b", raw_event, flags=re.IGNORECASE):
            raw_args = "add"
        # In a quoted QQ message the reply marker may be folded into the
        # CommandArg text, e.g. `[reply:id=...]/erfen add`.
        marker = raw_args.lower().rfind("/erfen")
        if marker >= 0:
            raw_args = raw_args[marker + len("/erfen"):].strip()
        elif raw_args.lower().startswith("erfen"):
            raw_args = raw_args[len("erfen"):].strip()
        parts = shlex.split(raw_args)
    except ValueError:
        await erfen.finish("\u547d\u4ee4\u53c2\u6570\u5f15\u53f7\u4e0d\u5b8c\u6574\u3002")
    # When a QQ reply segment precedes the command text, OneBot/NoneBot can
    # leave the command prefix in CommandArg. Normalize both forms:
    # `add` and `/erfen add`.
    if parts and parts[0].lower() in {"/erfen", "erfen"}:
        parts = parts[1:]
    if not parts or parts[0].lower() == "help":
        await erfen.finish("\u4e8c\u5206\uff1a\u5f00\u542f\u540e\uff0c\u4f1a\u5076\u5c14\u91c7\u6837\u4e00\u6761\u7fa4\u6d88\u606f\uff0c\u5728 3 \u5c0f\u65f6\u81f3 3 \u5929\u540e\u533f\u540d\u539f\u6837\u53d1\u51fa\u3002\n/erfen on|off\uff1a\u542f\u505c\u672c\u7fa4\uff08\u9ed8\u8ba4\u5173\u95ed\uff09\u3002\n/erfen mode text|all\uff1a\u8bbe\u7f6e\u590d\u8bfb消息类型\uff1btext \u53ea\u6536\u96c6\u6587\u5b57\u3001QQ \u8868\u60c5\u548c\u52a8\u753b\u8868\u60c5\uff0c\u6392\u9664\u666e\u901a\u56fe\u7247\u53ca\u56fe\u6587\u6df7\u5408\uff1ball \u624d\u4f1a\u8fde\u56fe\u7247\u3001\u8f6c\u53d1\u3001\u5c0f\u7a0b\u5e8f\u7b49\u6d88\u606f\u4e00\u8d77\u590d\u8bfb\uff08\u9ed8\u8ba4 text\uff09\u3002\n/erfen test\uff1a\u6d4b\u8bd5\u53d1\u9001\u4e00\u6761\u5df2\u91c7\u6837\u6d88\u606f\u3002\n/erfen add\uff1a\u673a\u5668\u4eba\u7ba1\u7406\u5458\u56de\u590d\u4e00\u6761\u53ea\u542b\u56fe\u7247\u6216\u52a8\u753b\u8868\u60c5\u7684\u6d88\u606f\uff0c\u52a0\u5165\u4e8c\u5206\u5173\u952e\u8bcd\u7684\u968f\u673a\u8868\u60c5\u6c60\u3002\n\u524d\u56db\u9879\u4ec5\u7fa4\u4e3b\u3001\u7fa4\u7ba1\u7406\u5458\u548c\u673a\u5668\u4eba\u7ba1\u7406\u5458\u53ef\u7528\uff1badd \u4ec5\u9650\u673a\u5668\u4eba\u7ba1\u7406\u5458\u3002")
    group_id, action = str(event.group_id), parts[0].lower()
    if action == "add":
        if len(parts) != 1:
            await erfen.finish("\u7528\u6cd5\uff1a\u56de\u590d\u4e00\u6761\u5355\u5f20\u56fe\u7247\u6216\u52a8\u753b\u8868\u60c5\u540e\u53d1\u9001 /erfen add")
        await erfen.finish(await _add_erfen_reply(event))
    if not group_manager(event):
        await erfen.finish("\u4ec5\u7fa4\u4e3b\u3001\u7fa4\u7ba1\u7406\u5458\u548c\u673a\u5668\u4eba\u7ba1\u7406\u5458\u53ef\u4f7f\u7528\u3002")
    if action in {"on", "off"} and len(parts) == 1:
        app.erfen_service.set_enabled(group_id, action == "on")
        await erfen.finish("\u672c\u7fa4\u4e8c\u5206\u5df2\u5f00\u542f\u3002" if action == "on" else "\u672c\u7fa4\u4e8c\u5206\u5df2\u5173\u95ed\u3002")
    if action in {"mode", "type"} and len(parts) == 2:
        mode = parts[1].lower()
        if mode not in {"text", "all"}:
            await erfen.finish("\u7528\u6cd5\uff1a/erfen mode text|all\u3002")
        app.erfen_service.set_mode(group_id, mode)
        description = ("\u666e\u901a\u6a21\u5f0f\uff08\u4ec5\u6587\u5b57/QQ\u8868\u60c5/\u52a8\u753b\u8868\u60c5\uff09"
                       if mode == "text" else "\u5168\u91cf\u6a21\u5f0f\uff08\u5305\u62ec\u56fe\u7247\u3001\u8f6c\u53d1\u3001\u5c0f\u7a0b\u5e8f\u7b49\uff09")
        await erfen.finish(f"\u5df2\u5c06\u672c\u7fa4\u4e8c\u5206\u590d\u8bfb\u7c7b\u578b\u8bbe\u4e3a {mode}\uff0c{description}\u3002")
    if action == "test" and len(parts) == 1:
        sample = app.erfen_service.sample_for_test(group_id)
        if sample is None:
            await erfen.finish("\u6682\u65e0\u5df2\u91c7\u6837\u6d88\u606f\uff0c\u8bf7\u5f00\u542f\u540e\u7b49\u7fa4\u91cc\u6b63\u5e38\u804a\u4e00\u4f1a\u513f\u518d\u8bd5\u3002")
        await send_erfen_group(group_id, app.erfen_service.payload_for(sample))
        await erfen.finish()
    await erfen.finish("\u7528\u6cd5\uff1a/erfen on|off|test\uff0c/erfen mode text|all\uff0c\u6216\u56de\u590d\u5355\u5f20\u56fe\u7247\u540e\u4f7f\u7528 /erfen add")


@erfen_listener.handle()
async def record_erfen_message(event: GroupMessageEvent) -> None:
    if not isinstance(event, GroupMessageEvent):
        return
    if app is None or str(event.user_id) == str(getattr(event, "self_id", "")):
        return
    content = str(event.message)
    # A QQ reply segment before the command prevents on_command("erfen") from
    # matching.  Handle that exact form here instead of treating it as a
    # normal chat message.  This is the path used by NapCat for reply cards.
    if re.search(r"(?:/)?erfen\s+add\b", content, flags=re.IGNORECASE):
        bot = next(iter(get_driver().bots.values()), None)
        if bot is not None:
            await bot.send_group_msg(
                group_id=int(event.group_id),
                message=Message(await _add_erfen_reply(event)),
            )
        return
    if not content or content.lstrip().startswith("/"):
        return
    await app.erfen_service.maybe_send_cat(str(event.group_id), content)
    await app.erfen_service.maybe_record_message(str(event.group_id), event.message)


@pixiv.handle()
async def handle_pixiv(event: GroupMessageEvent, args: Message = CommandArg()) -> None:
    if app is None:
        await pixiv.finish("机器人正在启动，请稍后再试，喵。")
    try:
        parts = shlex.split(args.extract_plain_text())
    except ValueError:
        await pixiv.finish("命令参数引号不完整。")
    if not parts:
        await pixiv.finish("请输入 /pixiv help 查看帮助，喵。")
    action, group_id = parts[0].lower(), str(event.group_id)
    if action == "cooldown":
        if not bot_admin(event):
            await pixiv.finish("\u6b64\u8c03\u8bd5\u6307\u4ee4\u4ec5\u9650\u673a\u5668\u4eba\u7ba1\u7406\u5458\u4f7f\u7528\u3002")
        if len(parts) > 2 or (len(parts) == 2 and not re.fullmatch(r"\d+", parts[1])):
            await pixiv.finish("\u7528\u6cd5\uff1a/pixiv cooldown [\u7fa4\u53f7]\u3002")
        await pixiv.finish(_cooldown_report(parts[1] if len(parts) == 2 else group_id))
    if action == "auth":
        if not bot_admin(event):
            await pixiv.finish("Pixiv 登录状态仅机器人管理员可查看，喵。")
        if len(parts) != 2 or parts[1].lower() != "status":
            await pixiv.finish("用法：/pixiv auth status；首次登录请在项目目录运行 scripts\\pixiv_login.py。")
        status = app.pixiv_auth_status()
        if status["authenticated"]:
            await pixiv.finish(f"Pixiv 已登录（账号 ID：{status['user_id']}），会自动持久化刷新令牌，喵。")
        if status["configured"]:
            detail = str(status["error"] or "令牌尚未登录成功")
            await pixiv.finish(f"Pixiv 已配置刷新令牌，但当前未登录：{detail}。请检查代理或重新运行登录脚本。")
        await pixiv.finish("Pixiv 尚未登录。请在项目目录运行 scripts\\pixiv_login.py 获取并保存刷新令牌。")
    if action == "cover":
        if not group_manager(event):
            await pixiv.finish("\u672c\u7fa4\u5c01\u9762\u5f00\u5173\u4ec5\u9650\u7fa4\u4e3b\u3001\u7fa4\u7ba1\u7406\u5458\u6216\u673a\u5668\u4eba\u7ba1\u7406\u5458\u4f7f\u7528\u3002")
        if len(parts) != 2 or parts[1].lower() not in {"on", "off"}:
            await pixiv.finish("\u7528\u6cd5\uff1a/pixiv cover on|off")
        enabled = parts[1].lower() == "on"
        app.set_pixiv_show_cover(group_id, enabled)
        await pixiv.finish("\u672c\u7fa4 Pixiv \u5c01\u9762\u5df2\u5f00\u542f\u3002" if enabled else "\u672c\u7fa4 Pixiv \u5c01\u9762\u5df2\u5173\u95ed\u3002")
    if action == "recent" and 2 <= len(parts) <= 3:
        limit = int(parts[2]) if len(parts) == 3 else 3
        if not 1 <= limit <= 10:
            await pixiv.finish("n must be between 1 and 10")
        if not group_manager(event):
            key = (group_id, str(event.user_id))
            now = time.monotonic()
            remaining = RECENT_COOLDOWN_SECONDS - (now - _recent_usage.get(key, 0))
            if remaining > 0:
                await pixiv.finish(f"Too frequent; try again in {int(remaining) + 1} seconds.")
            _recent_usage[key] = now
        recent_started = time.perf_counter()
        await pixiv.send(f"\u6b63\u5728\u8bfb\u53d6\u300c{parts[1]}\u300d\u7684 Pixiv \u6700\u65b0 {limit} \u7bc7\u5c0f\u8bf4\uff0c\u8bf7\u7a0d\u5019\uff0c\u55b5\u2026")
        novels = await app.recent_pixiv_novels(group_id, parts[1], limit)
        fetch_elapsed = time.perf_counter() - recent_started
        logger.info("Pixiv recent fetched group=%s subscription=%s count=%d elapsed=%.2fs", group_id, parts[1], len(novels), fetch_elapsed)
        if not novels:
            await pixiv.finish("\u8fd8\u6ca1\u6709\u8bb0\u5f55\u5230\u5c0f\u8bf4\uff0c\u8bf7\u5148\u8fd0\u884c /pixiv check\uff0c\u55b5\u3002")
        translation_started = time.perf_counter()
        translations = await app.translate_pixiv_many_for_group(
            group_id,
            [app.pixiv_service.translation_source(novel) for novel in novels],
            [novel.novel_id for novel in novels],
        )
        translation_elapsed = time.perf_counter() - translation_started
        logger.info("Pixiv recent translated group=%s count=%d elapsed=%.2fs", group_id, len(novels), translation_elapsed)
        items = []
        render_started = time.perf_counter()
        for novel, translated in zip(novels, translations, strict=False):
            cover = await app.pixiv_collector.cache_cover(novel) if app.pixiv_show_cover(group_id) else None
            text = app.pixiv_service.format_message(novel, [parts[1]])
            if translated:
                text = f"{text}\n{translated}"
            item = ("", app.renderer.render(text, cover)) if app.pixiv_message_mode(group_id, parts[1]) == "image" else (text, cover)
            items.append(item)
        logger.info("Pixiv recent rendered group=%s count=%d elapsed=%.2fs", group_id, len(items), time.perf_counter() - render_started)
        send_started = time.perf_counter()
        await send_pixiv_group(group_id, items)
        logger.info("Pixiv recent complete group=%s count=%d total=%.2fs send=%.2fs", group_id, len(items), time.perf_counter() - recent_started, time.perf_counter() - send_started)
        await pixiv.finish()
    if action == "help":
        await pixiv.finish(
            "\u7ea2\u767d\u6162\u98df\u7897\u7684 Pixiv \u5c0f\u8bf4\u8ba2\u9605\u5e2e\u52a9\uff0c\u55b5\n\n"
            "/pixiv add <\u540d\u79f0> <\u6807\u7b7e>\n  \u65b0\u589e\u5c0f\u8bf4\u6807\u7b7e\u8ba2\u9605\uff1b\u9996\u6b21\u68c0\u67e5\u53ea\u5efa\u7acb\u57fa\u7ebf\uff0c\u4e0d\u63a8\u9001\u65e7\u4f5c\u54c1\u3002\n"
            "/pixiv list\n  \u67e5\u770b\u672c\u7fa4 Pixiv \u8ba2\u9605\u72b6\u6001\u3002\n"
            "/pixiv check [\u540d\u79f0]\n  \u7acb\u5373\u68c0\u67e5\u5168\u90e8\u6216\u6307\u5b9a\u8ba2\u9605\u3002\n"
            "/pixiv enable|disable|remove <\u540d\u79f0>\n  \u542f\u505c\u6216\u5220\u9664\u8ba2\u9605\u3002\n"
            "/pixiv interval <\u540d\u79f0> <\u5206\u949f>\n  \u8bbe\u7f6e\u6b64\u8ba2\u9605\u7684\u76d1\u542c\u95f4\u9694\uff1b\u9ed8\u8ba4 60 \u5206\u949f\uff0c\u53ef\u8bbe 5-1440 \u5206\u949f\u3002\n"
            "/pixiv rename <\u65e7\u540d\u79f0> <\u65b0\u540d\u79f0>\n  \u4fee\u6539\u8ba2\u9605\u663e\u793a\u540d\u3002\n"
            "/pixiv recent <\u8ba2\u9605\u540d\u79f0> [n]\n  \u67e5\u770b\u5df2\u8bb0\u5f55\u7684\u6700\u65b0\u5c0f\u8bf4\uff0c\u9ed8\u8ba4 3 \u7bc7\uff0c\u6700\u591a 10 \u7bc7\uff1b\u4f1a\u9644\u5c01\u9762\u3002\n"
            "/cooldown [\u7fa4\u53f7]\n  \u4ec5\u673a\u5668\u4eba\u7ba1\u7406\u5458\u53ef\u7528\uff1b\u67e5\u8be2\u6307\u5b9a\u7fa4\uff08\u7559\u7a7a\u5219\u67e5\u8be2\u5f53\u524d\u7fa4\uff09\u7684 AO3/Pixiv \u76d1\u542c\u51b7\u5374\u3002\n"
            "/pixiv preview <\u5c0f\u8bf4\u94fe\u63a5\u6216 ID>\n  \u53d1\u9001\u4e00\u6761\u6a21\u62df\u63a8\u9001\u4f9b\u6d4b\u8bd5\u3002\n\n"
            "/pixiv auth status\n  \u67e5\u770b Pixiv \u767b\u5f55\u72b6\u6001\uff1b\u767b\u5f55\u811a\u672c\u4f1a\u628a refresh token \u4fdd\u5b58\u5728\u9879\u76ee\u6570\u636e\u76ee\u5f55\uff0c\u91cd\u542f\u81ea\u52a8\u6062\u590d\u3002\n\n"
            "/pixiv translate on|off\n  \u5f00\u542f\u6216\u5173\u95ed\u672c\u7fa4 Pixiv \u7684\u8ba2\u9605\u3001recent \u4e0e preview \u53cc\u8bed\u5bf9\u7167\uff1b\u9ed8\u8ba4\u5173\u95ed\uff0c\u539f\u6587\u4fdd\u7559\u5e76\u5728\u540e\u65b9\u9644\u8bd1\u6587\u3002\n\n"
            "\u7ffb\u8bd1\u6a21\u578b\u7531 .env \u4e2d AO3_TRANSLATION_BACKEND \u5207\u6362\uff1aauto \u4f1a\u6309 DeepL \u2192 Azure \u2192 \u672c\u5730\u6a21\u578b \u2192 \u539f\u6587\u964d\u7ea7\uff1b\u4e5f\u53ef\u624b\u52a8\u6307\u5b9a nllb \u6216 translategemma\uff0c\u4fee\u6539\u540e\u9700\u91cd\u542f\u3002\n"
            "TranslateGemma \u53ef\u7528 AO3_TRANSLATION_QUANTIZATION=bf16\u3001torchao-int4 \u6216 torchao-int8\uff1b\u65e7 4bit/8bit bitsandbytes \u8def\u5f84\u4f1a\u81ea\u52a8\u9000\u56de bf16\u3002\n"
            "torchao-int4 \u9ed8\u8ba4\u7ec4\u5927\u5c0f\u4e3a 32\uff1b\u53ef\u7528 AO3_TRANSLATION_TORCHAO_GROUP_SIZE \u8c03\u6574\u3002\n\n"
            "\u6743\u9650\uff1aadd/list/check/enable/disable/remove/rename \u4ec5\u9650\u7fa4\u4e3b\u3001\u7fa4\u7ba1\u7406\u5458\u6216\u673a\u5668\u4eba\u7ba1\u7406\u5458\uff1bpreview \u4ec5\u9650\u673a\u5668\u4eba\u7ba1\u7406\u5458\uff1brecent \u5bf9\u5168\u4f53\u7fa4\u6210\u5458\u5f00\u653e\uff0c\u666e\u901a\u6210\u5458\u6bcf 2 \u5206\u949f\u4e00\u6b21\u3002\n"
            "\u5b9a\u65f6\u68c0\u67e5\u7ea6\u6bcf\u5c0f\u65f6\u4e00\u6b21\uff1b/ao3 on \u548c /ao3 off \u63a7\u5236\u5f53\u524d\u7fa4\u7684\u5168\u90e8\u8ba2\u9605\u670d\u52a1\u3002"
        )
    if action in {"add", "remove", "rename", "list", "check", "enable", "disable", "interval", "format", "translate"} and not group_manager(event):
        await pixiv.finish("Pixiv 订阅管理仅限群主、群管理员或机器人管理员使用，喵。")
    if action == "preview" and not bot_admin(event):
        await pixiv.finish("预览命令仅限机器人管理员使用，喵。")
    try:
        if action == "translate" and len(parts) == 2:
            value = parts[1].lower()
            if value not in {"on", "off"}:
                await pixiv.finish("\u7528\u6cd5\uff1a/pixiv translate on|off")
            enabled = value == "on"
            app.set_translation_enabled(group_id, "pixiv", enabled)
            await pixiv.finish("\u672c\u7fa4 Pixiv \u7684\u53cc\u8bed\u5bf9\u7167\u5df2\u5f00\u542f\uff1b\u8ba2\u9605\u3001recent \u4e0e preview \u5747\u4f1a\u4fdd\u7559\u539f\u6587\u5e76\u5728\u540e\u65b9\u9644\u4e0a\u8bd1\u6587\uff0c\u55b5\u3002" if enabled else "\u672c\u7fa4 Pixiv \u7684\u53cc\u8bed\u5bf9\u7167\u5df2\u5173\u95ed\uff0c\u55b5\u3002")
        if action == "format" and len(parts) == 3:
            mode = parts[2].lower()
            if mode not in {"text", "image"}:
                await pixiv.finish("\u6a21\u5f0f\u53ea\u80fd\u662f text \u6216 image\u3002")
            done = app.set_pixiv_message_mode(group_id, parts[1], mode)
            await pixiv.finish(f"\u5df2\u5c06 Pixiv \u8ba2\u9605\u300c{parts[1]}\u300d\u7684\u63a8\u9001\u683c\u5f0f\u8bbe\u4e3a {mode}\uff0c\u55b5\u3002" if done else "\u672a\u627e\u5230\u8be5 Pixiv \u8ba2\u9605\uff0c\u55b5\u3002")
        if action == "interval" and len(parts) == 3:
            minutes = int(parts[2])
            if not 5 <= minutes <= 1440:
                await pixiv.finish("\u95f4\u9694\u5fc5\u987b\u662f 5 \u5230 1440 \u5206\u949f\u4e4b\u95f4\u7684\u6574\u6570\u3002")
            done = app.set_pixiv_interval(group_id, parts[1], minutes)
            await pixiv.finish(f"\u5df2\u5c06 Pixiv \u8ba2\u9605\u300c{parts[1]}\u300d\u7684\u76d1\u542c\u95f4\u9694\u8bbe\u4e3a {minutes} \u5206\u949f\uff0c\u55b5\u3002" if done else "\u672a\u627e\u5230\u8be5 Pixiv \u8ba2\u9605\uff0c\u55b5\u3002")
        if action == "help":
            await pixiv.finish("红蓝慢食碗的 Pixiv 小说订阅帮助喵\n/pixiv add <名称> <标签>：新增小说标签订阅，首次检查静默建立基线。\n/pixiv list：列出订阅。\n/pixiv check [名称]：立即检查。\n/pixiv enable|disable|remove <名称>：启停或删除。\n/pixiv rename <旧名称> <新名称>：修改显示名。\n/pixiv preview <小说链接或ID>：机器人管理员测试推送。\n定时检查约每小时一次；/ao3 on 与 /ao3 off 控制本群所有订阅服务。\n同一小说命中多个订阅标签时只推送一次，并列出全部订阅名称。")
        if action == "add" and len(parts) == 3:
            app.add_pixiv_subscription(group_id, parts[1], parts[2], str(event.user_id))
            await pixiv.finish(f"已创建 Pixiv 小说订阅「{parts[1]}」；首次检查将静默建立基线，喵。")
        if action == "list" and len(parts) == 1:
            rows = app.list_pixiv_subscriptions(group_id)
            text = "\n".join(f"{row.name}｜标签：{row.tag}｜{'启用' if row.enabled else '停用'}｜{'已初始化' if row.initialized else '待初始化'}" for row in rows) or "本群暂无 Pixiv 小说订阅。"
            await pixiv.finish(text)
        if action in {"enable", "disable", "remove"} and len(parts) == 2:
            done = app.remove_pixiv_subscription(group_id, parts[1]) if action == "remove" else app.set_pixiv_enabled(group_id, parts[1], action == "enable")
            await pixiv.finish("操作完成，嗷嗷。" if done else "未找到该 Pixiv 订阅，喵。")
        if action == "rename" and len(parts) == 3:
            done = app.rename_pixiv_subscription(group_id, parts[1], parts[2])
            await pixiv.finish("订阅名称已修改，嗷嗷。" if done else "未找到该 Pixiv 订阅，喵。")
        if action == "check":
            names = parts[1:]
            rows = [row for row in app.list_pixiv_subscriptions(group_id) if not names or row.name in names]
            if not rows:
                await pixiv.finish("未找到要检查的 Pixiv 订阅。")
            await pixiv.send(f"正在检查 {len(rows)} 个 Pixiv 小说订阅，请稍候，喵…")
            failures = await app.pixiv_service.check_many(rows)
            if failures:
                await pixiv.finish("检查完成，但存在失败：\n" + "\n".join(dict.fromkeys(failures)))
            await pixiv.finish(f"检查完成：{len(rows)} 个 Pixiv 订阅已处理，嗷嗷。")
        if action == "preview" and 2 <= len(parts) <= 3:
            preview_mode = parts[2].lower() if len(parts) == 3 else "image"
            if preview_mode not in {"text", "image"}:
                raise ValueError("preview format must be text or image")
            await pixiv.send("正在生成 Pixiv 小说测试推送，请稍候，喵…")
            novel, cover = await app.pixiv_service.preview(parts[1])
            if not app.pixiv_show_cover(group_id):
                cover = None
            text = app.pixiv_service.format_message(novel, ["测试预览"]).replace("【Pixiv 小说更新", "【测试：模拟 Pixiv 小说更新", 1)
            translated = await app.translate_pixiv_for_group(
                group_id, app.pixiv_service.translation_source(novel), novel.novel_id
            )
            if translated:
                text = f"{text}\n{translated}"
            item = ("", app.renderer.render(text, cover)) if preview_mode == "image" else (text, cover)
            await send_pixiv_group(group_id, [item])
            await pixiv.finish()
    except FinishedException:
        # Matcher.finish() deliberately raises this to stop command handling.
        raise
    except Exception as exc:
        await pixiv.finish(str(exc))
    await pixiv.finish("用法错误。请输入 /pixiv help，喵。")
