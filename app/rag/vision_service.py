"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/vision_service.py` ده هو "محرك الرؤية الدوائية وضغط الصور" في منصة
صيدليات النهدي — بيستقبل صور علب الأدوية أو مستحضرات العناية (5–10 MB من كاميرا
الموبايل)، يتحقق من سلامتها، يصحّح دورانها، يحذف بيانات الخصوصية (EXIF/GPS)،
يضغطها إلى WebP خفيف (~50–120 KB) في خيط جانبي بدون تجميد السيرفر، وبعدها يقرأ
الاسم التجاري والمادة الفعالة والتركيز فقط عبر Groq Vision لتمريرها لخط الـ RAG
الموثّق بقاعدة معرفة النهدي وضوابط هيئة الغذاء والدواء السعودية (SFDA).
==============================================================================
"""

from __future__ import annotations

import asyncio
import base64
import io
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import get_settings
from app.core.logging import get_logger
from app.rag.groq_client import GroqLLMClient

logger = get_logger(__name__)

_ALLOWED_IMAGE_FORMATS: frozenset[str] = frozenset({"JPEG", "PNG", "WEBP", "MPO", "BMP"})
_MAX_IMAGE_PIXELS = 25_000_000  # سقف 25 ميجابكسل حمايةً من هجمات Decompression Bomb


@dataclass(frozen=True, slots=True)
class OptimizedImageResult:
    """Metadata and compressed WebP payload for an uploaded medication image."""

    webp_bytes: bytes
    base64_webp: str
    data_uri: str
    original_bytes_size: int
    compressed_bytes_size: int
    width: int
    height: int
    compression_ratio_pct: float


def optimize_medication_image(
    raw_bytes: bytes,
    *,
    max_dimension: int | None = None,
    webp_quality: int | None = None,
) -> OptimizedImageResult:
    """Validate, EXIF-orient, strip metadata, resize, and compress a photo into WebP."""
    if not raw_bytes:
        raise ValueError("Uploaded image payload is empty.")

    settings = get_settings()
    max_dim = max_dimension or settings.image_max_dimension
    quality = webp_quality or settings.image_webp_quality
    orig_size = len(raw_bytes)

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            detected_format = (img.format or "").upper()
            if detected_format not in _ALLOWED_IMAGE_FORMATS:
                raise ValueError(f"Unsupported image format '{detected_format or 'unknown'}'.")
            if (img.width * img.height) > _MAX_IMAGE_PIXELS:
                raise ValueError("Image pixel dimensions exceed the safety limit.")

            oriented = ImageOps.exif_transpose(img)
            working: Image.Image = oriented if oriented is not None else img

            if working.mode in ("RGBA", "LA") or (
                working.mode == "P" and "transparency" in working.info
            ):
                rgba = working.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.getchannel("A"))
                working = background
            elif working.mode != "RGB":
                working = working.convert("RGB")

            working.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            width, height = working.size

            out_buf = io.BytesIO()
            working.save(out_buf, format="WEBP", quality=quality, method=6)
            webp_bytes = out_buf.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("Invalid, corrupted, or unsupported image file.") from exc

    comp_size = len(webp_bytes)
    ratio = round((1.0 - (comp_size / max(1, orig_size))) * 100.0, 1)
    b64 = base64.b64encode(webp_bytes).decode("ascii")

    logger.info(
        "medication_image_optimized",
        original_kb=round(orig_size / 1024, 1),
        compressed_kb=round(comp_size / 1024, 1),
        saved_pct=ratio,
        dimensions=f"{width}x{height}",
    )

    return OptimizedImageResult(
        webp_bytes=webp_bytes,
        base64_webp=b64,
        data_uri=f"data:image/webp;base64,{b64}",
        original_bytes_size=orig_size,
        compressed_bytes_size=comp_size,
        width=width,
        height=height,
        compression_ratio_pct=ratio,
    )


async def optimize_medication_image_async(
    raw_bytes: bytes,
    *,
    max_dimension: int | None = None,
    webp_quality: int | None = None,
) -> OptimizedImageResult:
    """Run CPU-bound Pillow image optimization off the asyncio event loop."""
    return await asyncio.to_thread(
        optimize_medication_image,
        raw_bytes,
        max_dimension=max_dimension,
        webp_quality=webp_quality,
    )


async def extract_medication_details_from_image(
    groq_client: GroqLLMClient,
    optimized_image: OptimizedImageResult,
    user_question: str,
) -> str:
    """Inspect a compressed medication photo via Groq Vision and extract visible packaging text."""
    settings = get_settings()
    safe_question = user_question.strip()[:500]
    vision_prompt = (
        "You are a pharmacy packaging reader assisting Nahdi Pharmacies (Saudi Arabia). "
        "Carefully read the medication or skincare box/bottle in this image and extract ONLY what is visibly printed:\n"
        "- Brand / Product Name (Arabic and English if visible)\n"
        "- Active Ingredient(s) and Strength/Concentration (e.g., Paracetamol 500mg, SPF 50+)\n"
        "- Dosage Form (tablets, syrup, cream, drops, etc.)\n"
        "- Any visible warnings or prescription-only indicators.\n"
        "Do NOT diagnose or prescribe. If the image is blurry or not a pharmacy product, state that clearly.\n"
        f"Customer question: {safe_question}"
    )

    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": vision_prompt},
                {"type": "image_url", "image_url": {"url": optimized_image.data_uri}},
            ],
        }
    ]

    extracted = await groq_client.generate_chat_completion(
        messages=messages,
        model=settings.groq_vision_model,
        temperature=0.1,
        max_tokens=350,
    )
    return extracted.strip() or "تعذر قراءة تفاصيل واضحة من الصورة المرفقة."
