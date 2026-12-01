"""Production Vision & Image Optimization Service for Medication Photo Inquiries.

Handles:
1. High-ratio image optimization (EXIF auto-orient, proportional resize <= 1024px, WebP compression).
   Converts 5-10 MB mobile photos down to ~50-120 KB WebP before storage, transmission, or display.
2. Medication label/box extraction via Groq Vision model (Llama 4 Scout Vision).
3. Grounding the extracted medication details through the existing AdvancedRAGPipeline.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass

from PIL import Image, ImageOps

from app.core.config import get_settings
from app.core.logging import get_logger
from app.rag.groq_client import GroqLLMClient

logger = get_logger(__name__)


@dataclass
class OptimizedImageResult:
    """Metadata and compressed payload for an uploaded medication image."""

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
    """Resize and compress any uploaded photo (JPEG/PNG/HEIC/WebP) into lightweight WebP.

    Prevents 5-10 MB raw uploads from bloating network payloads, LLM vision tokens, or UI rendering.
    """
    settings = get_settings()
    max_dim = max_dimension or settings.image_max_dimension
    quality = webp_quality or settings.image_webp_quality

    orig_size = len(raw_bytes)
    with Image.open(io.BytesIO(raw_bytes)) as img:
        # Fix mobile camera rotation metadata
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        elif img.mode == "RGBA":
            background = Image.new("RGB", img.size, (255, 255, 255))
            background.paste(img, mask=img.split()[3])
            img = background

        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        width, height = img.size

        out_buf = io.BytesIO()
        img.save(out_buf, format="WEBP", quality=quality, method=6)
        webp_bytes = out_buf.getvalue()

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


async def extract_medication_details_from_image(
    groq_client: GroqLLMClient,
    optimized_image: OptimizedImageResult,
    user_question: str,
) -> str:
    """Inspect a compressed medication photo via Groq Vision and extract structured clinical text.

    The extracted text is then passed into AdvancedRAGPipeline so answers stay 100% grounded
    in Nahdi's Knowledge Base and obey Saudi SFDA medical guardrails.
    """
    settings = get_settings()
    vision_prompt = (
        "You are a pharmacy packaging reader assisting Nahdi Pharmacies (Saudi Arabia). "
        "Carefully read the medication or skincare box/bottle in this image and extract ONLY what is visibly printed:\n"
        "- Brand / Product Name (Arabic and English if visible)\n"
        "- Active Ingredient(s) and Strength/Concentration (e.g., Paracetamol 500mg, SPF 50+)\n"
        "- Dosage Form (tablets, syrup, cream, drops, etc.)\n"
        "- Any visible warnings or prescription-only indicators.\n"
        "Do NOT diagnose or prescribe. If the image is blurry or not a pharmacy product, state that clearly.\n"
        f"Customer question: {user_question}"
    )

    messages = [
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
    return extracted
