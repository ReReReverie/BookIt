"""Bounded pypdfium2 page rendering and Pillow asset encoding."""

from __future__ import annotations

from io import BytesIO
from math import ceil, floor, isfinite, sqrt
from typing import Any

from PIL import Image

from ..domain.models import BoundingBox

THUMBNAIL_MAX_WIDTH = 480
"""Maximum preview width in pixels."""

THUMBNAIL_MAX_HEIGHT = 640
"""Maximum preview height in pixels."""

THUMBNAIL_MAX_PIXELS = 250_000
"""Maximum preview pixel count."""


def render_bounded_page(
    pdfium_page: Any,
    page_width: float,
    page_height: float,
    *,
    dpi: int,
    max_width: int,
    max_height: int,
    max_pixels: int,
) -> Image.Image:
    """Render a page after applying all output-size limits."""

    renderer_width, renderer_height = _renderer_page_dimensions(
        pdfium_page,
        page_width,
        page_height,
    )
    scale = bounded_scale(
        renderer_width,
        renderer_height,
        dpi=dpi,
        max_width=max_width,
        max_height=max_height,
        max_pixels=max_pixels,
    )
    bitmap = pdfium_page.render(scale=scale)
    try:
        rendered = bitmap.to_pil().copy()
    finally:
        bitmap.close()
    return _fit_image_within_limits(
        rendered,
        max_width=max_width,
        max_height=max_height,
        max_pixels=max_pixels,
    )


def bounded_scale(
    page_width: float,
    page_height: float,
    *,
    dpi: int,
    max_width: int,
    max_height: int,
    max_pixels: int,
) -> float:
    """Compute a scale whose rounded renderer dimensions stay within limits."""

    if not isfinite(page_width) or page_width <= 0:
        raise ValueError("page_width must be finite and greater than zero")
    if not isfinite(page_height) or page_height <= 0:
        raise ValueError("page_height must be finite and greater than zero")
    if dpi <= 0 or max_width <= 0 or max_height <= 0 or max_pixels <= 0:
        raise ValueError("rendering limits and dpi must be greater than zero")

    base_scale = dpi / 72.0
    candidate_scale = min(
        base_scale,
        max_width / page_width,
        max_height / page_height,
        sqrt(max_pixels / (page_width * page_height)),
    )
    if _scale_is_within_limits(
        page_width,
        page_height,
        candidate_scale,
        max_width=max_width,
        max_height=max_height,
        max_pixels=max_pixels,
    ):
        return candidate_scale

    lower_bound = 0.0
    upper_bound = candidate_scale
    for _ in range(64):
        midpoint = (lower_bound + upper_bound) / 2.0
        if _scale_is_within_limits(
            page_width,
            page_height,
            midpoint,
            max_width=max_width,
            max_height=max_height,
            max_pixels=max_pixels,
        ):
            lower_bound = midpoint
        else:
            upper_bound = midpoint

    if lower_bound <= 0:
        raise ValueError("rendering limits cannot accommodate a one-pixel page")
    return lower_bound


def _renderer_page_dimensions(
    pdfium_page: Any,
    fallback_width: float,
    fallback_height: float,
) -> tuple[float, float]:
    """Prefer the dimensions PDFium itself uses when rounding bitmap sizes."""

    get_size = getattr(pdfium_page, "get_size", None)
    if callable(get_size):
        try:
            width, height = get_size()
            width = float(width)
            height = float(height)
        except (TypeError, ValueError):
            pass
        else:
            if isfinite(width) and width > 0 and isfinite(height) and height > 0:
                return width, height
    return fallback_width, fallback_height


def _scale_is_within_limits(
    page_width: float,
    page_height: float,
    scale: float,
    *,
    max_width: int,
    max_height: int,
    max_pixels: int,
) -> bool:
    rendered_width = max(1, ceil(page_width * scale))
    rendered_height = max(1, ceil(page_height * scale))
    return (
        rendered_width <= max_width
        and rendered_height <= max_height
        and rendered_width * rendered_height <= max_pixels
    )


def _fit_image_within_limits(
    image: Image.Image,
    *,
    max_width: int,
    max_height: int,
    max_pixels: int,
) -> Image.Image:
    """Enforce the output postcondition for renderers with unexpected rounding."""

    if (
        image.width <= max_width
        and image.height <= max_height
        and image.width * image.height <= max_pixels
    ):
        return image

    reduction = min(
        max_width / image.width,
        max_height / image.height,
        sqrt(max_pixels / (image.width * image.height)),
    )
    target_width = max(1, min(max_width, floor(image.width * reduction)))
    target_height = max(1, min(max_height, floor(image.height * reduction)))
    while target_width * target_height > max_pixels:
        if target_width >= target_height and target_width > 1:
            target_width -= 1
        elif target_height > 1:
            target_height -= 1
        else:
            image.close()
            raise ValueError("max_pixels cannot accommodate a one-pixel image")

    resized = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
    image.close()
    return resized


def make_thumbnail(image: Image.Image) -> Image.Image:
    """Return a detached bounded RGB thumbnail."""

    thumbnail = image.copy()
    thumbnail.thumbnail(
        (THUMBNAIL_MAX_WIDTH, THUMBNAIL_MAX_HEIGHT),
        Image.Resampling.LANCZOS,
    )
    if thumbnail.width * thumbnail.height > THUMBNAIL_MAX_PIXELS:
        factor = sqrt(THUMBNAIL_MAX_PIXELS / (thumbnail.width * thumbnail.height))
        target = (
            max(1, floor(thumbnail.width * factor)),
            max(1, floor(thumbnail.height * factor)),
        )
        thumbnail = thumbnail.resize(target, Image.Resampling.LANCZOS)
    return thumbnail.convert("RGB")


def crop_page_image(
    rendered: Image.Image,
    bounds: BoundingBox,
    page_width: float,
    page_height: float,
) -> Image.Image | None:
    """Crop a page-space rectangle from a rendered top-left-origin image."""

    if page_width <= 0 or page_height <= 0:
        return None
    left = max(0, min(rendered.width - 1, floor(bounds.left / page_width * rendered.width)))
    top = max(0, min(rendered.height - 1, floor(bounds.top / page_height * rendered.height)))
    right = max(left + 1, min(rendered.width, ceil(bounds.right / page_width * rendered.width)))
    bottom = max(top + 1, min(rendered.height, ceil(bounds.bottom / page_height * rendered.height)))
    if right <= left or bottom <= top:
        return None
    return rendered.crop((left, top, right, bottom))


def encode_png(image: Image.Image) -> bytes:
    """Encode one detached image as a deterministic PNG payload."""

    output = BytesIO()
    try:
        image.save(output, format="PNG", optimize=True)
        return output.getvalue()
    finally:
        output.close()
