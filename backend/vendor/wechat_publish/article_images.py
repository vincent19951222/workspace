"""Find rendered images and prepare upload copies without changing originals."""

import html
import io
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageOps


@dataclass
class ImageTag:
    start: int
    end: int
    attrs: list[tuple[str, str | None]]

    @property
    def src(self) -> str:
        attrs = dict(self.attrs)
        return attrs.get("src") or attrs.get("data-src") or ""

    def with_src(self, url: str) -> str:
        attrs = [(key, value) for key, value in self.attrs if key not in {
            "src", "srcset", "data-src", "data-srcset",
        }]
        attrs.append(("src", url))
        serialized = "".join(
            f" {key}" if value is None else f' {key}="{html.escape(value, quote=True)}"'
            for key, value in attrs
        )
        return f"<img{serialized} />"


class ImageTags(HTMLParser):
    def __init__(self, fragment: str) -> None:
        super().__init__()
        self.line_starts = [0]
        for index, char in enumerate(fragment):
            if char == "\n":
                self.line_starts.append(index + 1)
        self.images: list[ImageTag] = []
        self.feed(fragment)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img":
            row, column = self.getpos()
            start = self.line_starts[row - 1] + column
            self.images.append(ImageTag(start, start + len(self.get_starttag_text()), attrs))


def wechat_url(src: str) -> bool:
    url = urlsplit(src)
    return url.scheme in {"http", "https"} and url.hostname in {"mmbiz.qpic.cn", "mmbiz.qlogo.cn"}


def resolve_image(target: str, source_dir: Path, root: Path) -> Path:
    if not target:
        raise ValueError("发现空图片地址")
    if target.startswith(("//", "\\\\")) or (
        not Path(target).is_absolute() and urlsplit(target).scheme
    ):
        raise ValueError("外链图片需要先保存为本地文件")
    decoded = Path(unquote(target))
    for candidate in (source_dir / decoded, root / decoded):
        if candidate.is_file():
            return candidate.resolve()
    if len(decoded.parts) == 1:
        matches = [
            match for match in (root / "media").rglob("*")
            if match.name == decoded.name and match.is_file()
        ]
        if len(matches) == 1:
            return matches[0].resolve()
        if matches:
            raise ValueError(f"存在多张同名图片，请在草稿中注明路径：{target}")
    raise ValueError(f"找不到图片：{target}")


def prepare_image(path: Path, limit: int) -> tuple[bytes, str]:
    original = path.read_bytes()
    with Image.open(io.BytesIO(original)) as image:
        image.load()
        if image.format not in {"JPEG", "PNG"}:
            raise ValueError(f"图片必须是 JPG 或 PNG：{path.name}")
        if len(original) < limit:
            mime = "image/png" if image.format == "PNG" else "image/jpeg"
            return original, mime
        if getattr(image, "is_animated", False):
            raise ValueError(f"动画图片超过上传大小限制：{path.name}")

        oriented = ImageOps.exif_transpose(image)
        if image.format == "PNG":
            output = io.BytesIO()
            oriented.save(output, "PNG", optimize=True)
            if output.tell() < limit:
                return output.getvalue(), "image/png"
        rgba = oriented.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        for max_side in (None, 2400, 1800, 1200, 800):
            if max_side:
                rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            for quality in (92, 85, 75):
                output = io.BytesIO()
                rgb.save(output, "JPEG", quality=quality, optimize=True)
                if output.tell() < limit:
                    return output.getvalue(), "image/jpeg"
    raise ValueError(f"图片压缩后仍超过上传大小限制：{path.name}")
