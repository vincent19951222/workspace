"""hit-style 显式双语服务端渲染适配层。"""

from .hit_style_adapter import hs, render_serialized_hit_style

LAYOUT_IMAGES = hs.LAYOUT_IMAGES

__all__ = ["render_serialized_hit_style", "LAYOUT_IMAGES"]
