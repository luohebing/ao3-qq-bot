from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont, ImageOps


class CardRenderer:
    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.font_path = self._find_font(
            Path(r"C:\Windows\Fonts\msyh.ttc"),
            Path(r"C:\Windows\Fonts\simhei.ttf"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
            Path("/System/Library/Fonts/PingFang.ttc"),
        )
        self.bold_font_path = self._find_font(
            Path(r"C:\Windows\Fonts\msyhbd.ttc"),
            Path(r"C:\Windows\Fonts\simhei.ttf"),
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc"),
            self.font_path,
        )

    @staticmethod
    def _find_font(*candidates: Path | None) -> Path | None:
        return next((path for path in candidates if path and path.is_file()), None)

    @staticmethod
    def _load_font(path: Path | None, size: int) -> ImageFont.ImageFont:
        if path:
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                pass
        # This keeps text-mode and image-mode usable on minimal systems. For
        # Chinese rendering, install fonts-noto-cjk (Linux) or a CJK font.
        return ImageFont.load_default()

    @staticmethod
    def _wrap(draw: ImageDraw.ImageDraw, source: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
        """Wrap by rendered pixel width, so CJK and Latin text align correctly."""
        if not source:
            return [""]
        lines: list[str] = []
        line = ""
        for char in source:
            candidate = line + char
            if line and draw.textlength(candidate, font=font) > max_width:
                lines.append(line.rstrip())
                line = char.lstrip()
            else:
                line = candidate
        if line or not lines:
            lines.append(line.rstrip())
        return lines

    def render(self, text: str, cover: Path | None = None) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        width, padding = 1080, 48
        regular = self._load_font(self.font_path, 28)
        title_font = self._load_font(self.bold_font_path, 36)
        measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        lines: list[tuple[str, ImageFont.FreeTypeFont, int]] = []
        for number, source in enumerate(text[:5000].splitlines()):
            font = title_font if number == 0 else regular
            line_height = font.getbbox("Hg")[3] + 16
            lines.extend((line, font, line_height) for line in self._wrap(measure, source, font, width - padding * 2))
        cover_height = 0
        cover_image: Image.Image | None = None
        if cover and cover.exists():
            try:
                with Image.open(cover) as opened:
                    cover_image = ImageOps.fit(opened.convert("RGB"), (width - padding * 2, 420))
                cover_height = 444
            except OSError:
                cover_image = None
        height = max(260, padding * 2 + cover_height + sum(line_height for _, _, line_height in lines))
        image = Image.new("RGB", (width, height), "#fffaf2")
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((12, 12, width - 12, height - 12), radius=24, fill="#ffffff", outline="#ddc8a8", width=2)
        y = padding
        if cover_image:
            image.paste(cover_image, (padding, y))
            y += cover_height
        for line, font, line_height in lines:
            draw.text((padding, y), line, font=font, fill="#2f2925")
            y += line_height
        target = self.cache_dir / f"card-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.jpg"
        image.save(target, "JPEG", quality=90, optimize=True)
        return target

    def cleanup(self, days: int = 2) -> None:
        if not self.cache_dir.exists():
            return
        cutoff = datetime.now().timestamp() - days * 86400
        for item in self.cache_dir.iterdir():
            if item.is_file() and item.stat().st_mtime < cutoff:
                item.unlink(missing_ok=True)
