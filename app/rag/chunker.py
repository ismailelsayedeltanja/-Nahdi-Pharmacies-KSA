"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/chunker.py` ده هو "مطحنة وتجهيز المعرفة" بتاعة صيدليات النهدي —
بياخد أي ملف مرفوع (PDF, DOCX, JSON, CSV, MD, TXT) أو نص خام، يفحصه أمنياً،
يستخرج منه النص العربي والإنجليزي (بما فيه جداول Word وصفوف CSV)، ويقطّعه
بذكاء على حدود الفقرات والجمل العربية/الإنجليزية (`DocumentChunk`) مع تداخل
(Overlap) مدروس علشان محرك البحث الهجين في Qdrant يلاقي الإجابة الكاملة
من غير ما تتقطع المعلومة في نص جملة أو وسط كلمة.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد ثغرة الحلقة اللانهائية (Infinite Loop DoS) في التقطيع:
   في الكود القديم لو `chunk_overlap >= split_idx` أو لو `.strip()` رجّع نفس
   طول النص، حلقة `while` كانت بتلف للأبد وتجمّد السيرفر! دلوقتي بنضمن رياضياً
   تقلص النص في كل دورة وتقدم المؤشر + سقف أقصى لعدد القطع (`5000` قطعة).
2) حماية كاملة ضد الملفات الخبيثة والمشوهة (Defense-in-Depth):
   حتى لو `parse_uploaded_file_to_chunks` اتنادت مباشرة من سكريبت زي
   `scripts/ingest_nahdi_kb.py` بعيداً عن `ingest.py`، بتفحص هنا كمان:
   - توقيع PDF ورفض ملفات PDF المشفرة بكلمة سر وسقف 500 صفحة ضد Page Bombs.
   - فحص أرشيف DOCX ضد Zip Bomb (سقف ملفات داخلية وحجم فك ضغط) + استخراج
     **جداول Word** بجانب الفقرات علشان كتالوجات الأسعار والسياسات متضيعش!
   - حماية CSV من الأعمدة الزائدة (`key is None`) ومن أخطاء الترميز وسقف الصفوف.
   - تحويل كل أخطاء التلف والصيغ إلى `ValueError` منظم (يرجع HTTP 400 في `ingest.py` بدل 500).
3) فهرسة غير مكررة (Idempotent Deterministic UUIDs):
   استبدلنا `uuid4()` العشوائي بـ `uuid5()` مبني على بصمة المحتوى والعنوان
   والتصنيف والترتيب؛ فلو الإدارة رفعت نفس ملف الكتالوج مرتين، Qdrant يعمل
   Upsert على نفس النقاط بدل ما يدبل البيانات ويبوّظ نتائج البحث.
4) تحسين جودة التقطيع العربي وخصوصية اللوجات:
   - قص التداخل (`overlap_tail`) على بداية كلمة سليمة بدل ما تبدأ القطعة بنص كلمة عربية.
   - إزالة الـ Null Bytes والمحارف الخفية وBidi Spoofing اللي بتبوظ الـ Embeddings.
   - إضافة `repr=False` على `content` و`metadata` في `DocumentChunk` لمنع إغراق اللوجات.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/ingest.py`: بينادي `build_chunks_from_document` و`parse_uploaded_file_to_chunks`
   جوه `asyncio.to_thread` علشان ميجمدش الـ Event Loop.
2) `app/rag/qdrant_store.py`: بيستلم قائمة `list[DocumentChunk]` ويحول كل قطعة لمتجهات
   Dense + BM25 ويرفعها لـ Qdrant.
3) `scripts/ingest_nahdi_kb.py`: بيستخدمه لفهرسة قاعدة معرفة النهدي المبدئية.
4) `app/core/logging.py`: تسجيل تحذيرات منظمة عند تخطي صفحة تالفة أو بلوغ سقف القطع.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import csv  # قراءة ملفات جداول المنتجات والفروع بصيغة CSV بأمان
import hashlib  # لحساب بصمة SHA-256 لمحتوى كل قطعة وتوليد chunk_id حتمي يمنع التكرار في Qdrant
import io  # قراءة بايتات الملفات داخل الرام (BytesIO/StringIO) بدون كتابة ملفات مؤقتة على الهارد
import json  # قراءة ملفات المعرفة المنظمة بصيغة JSON
import re  # تنظيف المحارف الخطرة وتوحيد فواصل الأسطر والبحث عن حدود الجمل العربية/الإنجليزية
import zipfile  # طبقة حماية ثانية لفحص ملفات DOCX ضد التلف وهجمات Zip Bomb حتى عند الاستدعاء المباشر
from dataclasses import dataclass, field  # تعريف هيكل البيانات الخفيف DocumentChunk
from pathlib import Path  # استخراج اسم الملف النظيف وامتداده بدون ثغرة Path Traversal
from typing import Any  # نوع مرن لقاموس البيانات الوصفية metadata
from uuid import (  # توليد UUID قياسي حتمي (RFC 4122) متوافق مع Qdrant ويدعم الـ Upsert بدون تكرار
    NAMESPACE_URL,
    uuid5,
)

from pypdf import PdfReader  # قارئ ملفات PDF لاستخراج النصوص العربية والإنجليزية
from pypdf.errors import PdfReadError  # التقاط أخطاء ملفات PDF التالفة وتحويلها لـ ValueError واضح

from app.core.logging import get_logger  # المسجّل المنظم لتسجيل التحذيرات بدون تسريب محتوى الملفات

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.rag.chunker)

_CHUNK_ID_NAMESPACE = uuid5(NAMESPACE_URL, "https://nahdi-rag.internal/chunks/v1")  # نطاق ثابت لتوليد معرفات UUID5 فريدة وحتمية لكل قطعة
_MAX_RAW_FILE_BYTES = 20 * 1024 * 1024  # سقف 20 MB كطبقة حماية ثانية لو اتندت الدالة من سكريبت خارج ingest.py
_MAX_EXTRACTED_CHARS = 2_000_000  # سقف 2 مليون حرف مستخرج من ملف واحد لحماية الرام من قنابل فك الضغط
_MAX_CHUNKS_PER_DOCUMENT = 5_000  # سقف أقصى لعدد القطع الناتجة عن ملف واحد لحماية FastEmbed وQdrant
_MAX_PDF_PAGES = 500  # سقف عدد صفحات PDF لمنع استنزاف الـ CPU على ملفات ضخمة أو خبيثة
_MAX_DOCX_ARCHIVE_ENTRIES = 2_000  # سقف عدد الملفات الداخلية داخل أرشيف DOCX ضد Zip Bomb
_MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # سقف 100 MB للحجم غير المضغوط داخل DOCX
_MAX_JSON_ITEMS = 5_000  # سقف عدد العناصر داخل ملف JSON واحد
_MAX_CSV_ROWS = 5_000  # سقف عدد الصفوف داخل ملف CSV واحد
_ZIP_MAGIC_HEADERS: tuple[bytes, ...] = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")  # التوقيعات الثنائية القياسية لملفات ZIP/DOCX
_SENTENCE_SEPARATORS: tuple[str, ...] = ("\n", ".", "。", "؟", "!", "؛", "،", " ")  # فواصل التقطيع المفضلة مرتبة من الأقوى للأضعف
_ALL_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")  # حذف كل محارف التحكم من أسماء الملفات والعناوين
_UNSAFE_TEXT_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم مع الإبقاء على \n و\t و\r
_INVISIBLE_CHARS = re.compile(r"[\u200B-\u200D\u202A-\u202E\u2060\u2066-\u2069\uFEFF]")  # إزالة المحارف الخفية وBidi Spoofing التي تضر بالـ Embeddings
_EXCESSIVE_NEWLINES = re.compile(r"\n{3,}")  # تقليص أي 3 أسطر فارغة متتالية إلى سطرين فقط لتنسيق فقرات نظيف


@dataclass  # هيكل خفيف يمثل فقرة واحدة جاهزة للتحويل لمتجهات (Dense + BM25) والرفع إلى Qdrant
class DocumentChunk:
    """A single indexed text chunk with structured metadata."""  # وصف الكلاس

    chunk_id: str  # معرف UUID5 حتمي وفريد للقطعة (يمنع تكرار النقاط عند إعادة رفع نفس الملف)
    title: str  # عنوان المستند أو المنتج أو صف الجدول (يظهر للعميل في SourceCitation)
    content: str = field(repr=False)  # النص الكامل للقطعة (مخفي من repr لمنع إغراق اللوجات أو Tracebacks)
    category: str = "general"  # تصنيف المستند لتسهيل الفلترة في Qdrant عبر category_filter
    language: str = "ar"  # لغة القطعة (ar / en / bilingual)
    metadata: dict[str, Any] = field(default_factory=dict, repr=False)  # بيانات وصفية إضافية (رقم القطعة، المصدر...) مخفية من repr


def _sanitize_text(text: str) -> str:  # تنظيف النص المستخرج من محارف التحكم والـ BOM وتوحيد فواصل الأسطر
    """Normalize line endings and strip unsafe control bytes or invisible spoofing characters."""  # وصف الدالة
    if not isinstance(text, str) or not text:  # حماية دفاعية ضد القيم الفارغة
        return ""  # إرجاع نص فارغ آمن
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")  # توحيد فواصل سطور Windows/Mac إلى \n
    normalized = _UNSAFE_TEXT_CHARS.sub("", normalized)  # إزالة Null Bytes ومحارف التحكم الخطرة
    normalized = _INVISIBLE_CHARS.sub("", normalized)  # إزالة المحارف الخفية وBidi Spoofing التي تفسد الـ Embeddings
    return _EXCESSIVE_NEWLINES.sub("\n\n", normalized).strip()  # توحيد الفراغات بين الفقرات وقص الأطراف


def _sanitize_title(raw_title: str, *, fallback: str = "document", max_length: int = 256) -> str:  # تنضيفة العنوان أو اسم الملف بأمان
    """Strip path traversal segments, control chars, and bound title length."""  # وصف الدالة
    normalized = (raw_title or fallback).replace("\\", "/")  # توحيد فواصل المسارات لمنع Path Traversal عبر Windows/Linux
    cleaned = _ALL_CONTROL_CHARS.sub(" ", normalized).strip()  # إزالة محارف التحكم والأسطر الجديدة من العنوان
    return (cleaned or fallback)[:max_length]  # إرجاع عنوان نظيف بحد أقصى 256 حرف


def _extract_overlap_tail(text: str, overlap: int) -> str:  # استخراج ذيل التداخل على بداية كلمة سليمة حتى لا تبدأ القطعة بنصف كلمة
    """Slice a trailing overlap window aligned cleanly to a word boundary when possible."""  # وصف الدالة
    if overlap <= 0 or not text:  # لو التداخل مطفي أو النص فاضي
        return ""  # لا يوجد ذيل تداخل
    if len(text) <= overlap:  # لو النص كله أصغر من حجم التداخل
        return text.strip()  # أخذه بالكامل
    tail = text[-overlap:]  # اقتطاع آخر N حرف من القطعة السابقة
    first_space = tail.find(" ")  # البحث عن أول مسافة لتفادي البدء بنص كلمة عربية أو إنجليزية مقصوصة
    if 0 < first_space < len(tail) // 2:  # نتقدم لأول كلمة كاملة فقط لو مش هنخسر أكتر من نص التداخل
        tail = tail[first_space + 1 :]  # قص الجزء المقصوص من أول كلمة
    return tail.strip()  # إرجاع ذيل التداخل النظيف


def _find_best_split_index(text: str, max_len: int) -> int:  # تحديد أقرب نقطة قطع طبيعية (سطر جديد أو علامة ترقيم أو مسافة) قبل الحد الأقصى
    """Locate the nearest Arabic/English sentence boundary before max_len."""  # وصف الدالة
    if max_len <= 0:  # حماية دفاعية ضد قيمة غير صالحة
        return 1  # ضمان تقدم خطوة واحدة على الأقل
    window = text[:max_len]  # حصر البحث في النافذة المسموحة فقط
    min_acceptable = int(max_len * 0.5)  # عدم القبول بقطع قصير جداً يضيع أكثر من نصف حجم القطعة
    for sep in _SENTENCE_SEPARATORS:  # التجربة بالترتيب: سطر جديد -> نقطة -> علامة استفهام عربية -> فاصلة -> مسافة
        idx = window.rfind(sep)  # البحث عن آخر ظهور للفاصل داخل النافذة
        if idx >= min_acceptable:  # لو الفاصل في النصف الثاني من النافذة فهو نقطة قطع مثالية
            return idx + 1  # القطع مباشرة بعد علامة الترقيم أو المسافة
    return max_len  # القطع الإجباري عند max_len فقط لو كلمة ضخمة متصلة بدون أي مسافات


def split_text_into_semantic_chunks(  # تقطيع النص العربي والإنجليزي على حدود الفقرات والجمل مع ضمان رياضي ضد الحلقات اللانهائية
    text: str,  # النص الكامل المطلوب تقطيعه
    *,  # إجبار تمرير إعدادات التقطيع بالاسم لوضوح الاستدعاء
    chunk_size: int = 650,  # الحجم المستهدف لكل قطعة بالحروف (مثالي لـ multilingual-e5-large وBM25)
    chunk_overlap: int = 100,  # حجم التداخل بين القطع المتتالية لحفظ السياق عند الأطراف
) -> list[str]:  # يرجّع قائمة النصوص المقطّعة جاهزة للبناء والـ Embedding
    """Split Arabic or English text cleanly along paragraph and sentence boundaries."""  # وصف الدالة
    cleaned = _sanitize_text(text)  # تنظيف النص وتوحيد فواصل الفقرات قبل التقطيع
    if not cleaned:  # لو النص فارغ بعد التنظيف
        return []  # لا توجد قطع
    if len(cleaned) > _MAX_EXTRACTED_CHARS:  # حماية الرام لو وصل نص عملاق شاذ
        logger.warning("chunker_text_truncated", original_chars=len(cleaned), capped_at=_MAX_EXTRACTED_CHARS)  # تحذير منظم
        cleaned = cleaned[:_MAX_EXTRACTED_CHARS]  # اقتطاع آمن عند السقف الأقصى

    safe_chunk_size = max(1, int(chunk_size))  # ضمان حجم قطعة موجب دائماً
    safe_overlap = max(0, min(int(chunk_overlap), safe_chunk_size - 1))  # ضمان التداخل دائماً أقل من حجم القطعة لمنع الحلقات اللانهائية

    if len(cleaned) <= safe_chunk_size:  # لو النص كله يناسب قطعة واحدة لا نحتاج أي تقطيع
        return [cleaned]  # إرجاع القطعة الواحدة مباشرة

    # المرحلة 1: تقسيم النص لفقرات، ثم دمج الفقرات القصيرة وتقسيم الفقرات الطويلة على حدود الجمل
    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]  # استخراج الفقرات غير الفارغة فقط
    chunks: list[str] = []  # القائمة النهائية للقطع
    current_buffer = ""  # مخزن مؤقت يجمّع الفقرات حتى تصل للحجم المستهدف

    for paragraph in paragraphs:  # المرور على كل فقرة بالترتيب
        if len(chunks) >= _MAX_CHUNKS_PER_DOCUMENT:  # حماية السيرفر من التضخم الزائد عند بلوغ سقف القطع
            logger.warning("chunker_max_chunks_reached", max_chunks=_MAX_CHUNKS_PER_DOCUMENT)  # تسجيل بلوغ السقف
            return chunks  # إرجاع القطع المجمّعة بأمان

        if len(current_buffer) + len(paragraph) + 2 <= safe_chunk_size:  # لو الفقرة تدخل مع المخزن الحالي بدون تجاوز الحد
            current_buffer = f"{current_buffer}\n\n{paragraph}".strip()  # دمجها مع الفقرة السابقة
            continue  # الانتقال للفقرة التالية

        if current_buffer:  # لو المخزن الحالي مليان نغلقه كقطعة ونبدأ مخزن جديد بالتداخل + الفقرة الجديدة
            chunks.append(current_buffer)  # حفظ القطعة المكتملة
            overlap_tail = _extract_overlap_tail(current_buffer, safe_overlap)  # استخراج ذيل التداخل على بداية كلمة
            current_buffer = f"{overlap_tail}\n{paragraph}".strip() if overlap_tail else paragraph  # بناء المخزن الجديد
        else:  # لو المخزن كان فاضي والفقرة نفسها أطول من الحد
            current_buffer = paragraph  # وضع الفقرة مباشرة لبدء تقطيعها بالجمل

        # المرحلة 2: تقطيع أي فقرة فردية ضخمة على حدود الجمل مع ضمان رياضي لتقلّص المخزن في كل دورة
        while len(current_buffer) > safe_chunk_size:  # استمرار التقطيع طالما المخزن يتجاوز الحجم المسموح
            if len(chunks) >= _MAX_CHUNKS_PER_DOCUMENT:  # فحص السقف داخل الحلقة أيضاً
                logger.warning("chunker_max_chunks_reached", max_chunks=_MAX_CHUNKS_PER_DOCUMENT)  # تحذير منظم
                return chunks  # إيقاف فوري آمن
            split_idx = _find_best_split_index(current_buffer, safe_chunk_size)  # اختيار أفضل نقطة قطع طبيعية
            if split_idx <= 0:  # حماية إضافية لعدم التوقف عند صفر
                split_idx = safe_chunk_size  # القطع عند السقف
            piece = current_buffer[:split_idx].strip()  # استخراج القطعة الحالية
            if piece:  # حفظها فقط لو ليست فارغة
                chunks.append(piece)  # إضافة القطعة
            start_next = max(1, split_idx - safe_overlap)  # نقطة بداية القطعة التالية مضمونة >= 1 لضمان التقدم دائماً
            next_buffer = current_buffer[start_next:].strip()  # النص المتبقي مع التداخل
            if len(next_buffer) >= len(current_buffer):  # حارس تقدم مطلق: لو التنظيف أوقف التقلص نجبر التقدم بعد split_idx
                next_buffer = current_buffer[split_idx:].strip()  # تقدم مضمون للجزء التالي
            current_buffer = next_buffer  # تحديث المخزن للدورة التالية
            if not current_buffer:  # الخروج فور فراغ المخزن
                break  # نهاية تقطيع الفقرة الطويلة

    if current_buffer and len(chunks) < _MAX_CHUNKS_PER_DOCUMENT:  # إضافة آخر قطعة متبقية في المخزن لو لم نبلغ السقف
        chunks.append(current_buffer)  # حفظ القطعة الأخيرة
    return chunks  # إرجاع القائمة النهائية للقطع


def _build_deterministic_chunk_id(  # توليد معرف UUID5 حتمي وفريد للقطعة علشان إعادة رفع نفس الملف متعملش نسخ مكررة في Qdrant
    *,  # معاملات مسماة للوضوح
    title: str,  # عنوان المستند
    category: str,  # التصنيف
    language: str,  # اللغة
    chunk_index: int,  # ترتيب القطعة داخل المستند
    content: str,  # النص النهائي للقطعة
) -> str:  # يرجّع نص UUID قياسي صالح تماماً كـ Point ID في Qdrant
    """Generate a stable RFC 4122 UUID5 for idempotent Qdrant upserts."""  # وصف الدالة
    content_digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:24]  # بصمة مختصرة لمحتوى القطعة
    seed = f"{category}|{language}|{title}|{chunk_index}|{content_digest}"  # بذرة فريدة تجمع الهوية والمحتوى والترتيب
    return str(uuid5(_CHUNK_ID_NAMESPACE, seed))  # توليد UUID5 ثابت لنفس المدخلات


def build_chunks_from_document(  # تحويل مستند نصي واحد إلى قائمة كائنات DocumentChunk غنية بالبيانات الوصفية وجاهزة لـ Qdrant
    *,  # معاملات مسماة لمنع أي لخبطة في الترتيب
    title: str,  # عنوان المستند (يُلحق ببداية كل قطعة لتحسين دقة البحث الدلالي وBM25)
    content: str,  # النص الخام للمستند
    category: str = "general",  # تصنيف المستند
    language: str = "ar",  # لغة المستند
    metadata: dict[str, Any] | None = None,  # بيانات وصفية إضافية اختيارية
    chunk_size: int = 650,  # حجم القطعة المستهدف
    chunk_overlap: int = 100,  # حجم التداخل بين القطع
) -> list[DocumentChunk]:  # يرجّع قائمة القطع المجهّزة للفهرسة
    """Convert a single document into enriched, idempotent DocumentChunk objects."""  # وصف الدالة
    clean_title = _sanitize_title(title, fallback="document")  # تنظيف العنوان من محارف التحكم وتقييد طوله
    clean_category = _sanitize_title(category, fallback="general", max_length=64)  # تنظيف التصنيف
    clean_language = _sanitize_title(language, fallback="ar", max_length=24).lower()  # تنظيف وتوحيد كود اللغة
    pieces = split_text_into_semantic_chunks(  # تقطيع النص على حدود الفقرات والجمل بأمان
        content, chunk_size=chunk_size, chunk_overlap=chunk_overlap  # تمرير إعدادات التقطيع
    )  # استلام القطع النصية
    if not pieces:  # لو لم يُستخرج أي نص صالح
        return []  # قائمة فارغة آمنة

    base_meta: dict[str, Any] = dict(metadata) if isinstance(metadata, dict) else {}  # قبول القواميس فقط لمنع TypeError لو metadata=None أو نص
    total = len(pieces)  # إجمالي عدد القطع في المستند
    result: list[DocumentChunk] = []  # تجميع كائنات DocumentChunk
    for idx, piece in enumerate(pieces):  # بناء كل قطعة مع إرفاق العنوان ومعرفها الحتمي
        enriched_content = (  # دمج العنوان في أول القطعة لو مش موجود بالفعل علشان كل قطعة تحتفظ بسياقها
            f"{clean_title}\n{piece}" if clean_title and not piece.startswith(clean_title) else piece
        )  # نهاية بناء المحتوى المثرى
        chunk_id = _build_deterministic_chunk_id(  # توليد معرف UUID5 حتمي يمنع التكرار عند إعادة الفهرسة
            title=clean_title,  # العنوان
            category=clean_category,  # التصنيف
            language=clean_language,  # اللغة
            chunk_index=idx,  # رقم القطعة
            content=enriched_content,  # المحتوى النهائي
        )  # نهاية توليد المعرف
        result.append(  # إضافة كائن القطعة للقائمة
            DocumentChunk(  # إنشاء الكائن الموحّد
                chunk_id=chunk_id,  # المعرف الحتمي
                title=clean_title,  # العنوان النظيف
                content=enriched_content,  # النص المثرى بالعنوان
                category=clean_category,  # التصنيف
                language=clean_language,  # اللغة
                metadata={**base_meta, "chunk_index": idx, "total_chunks": total},  # إرفاق رقم القطعة وإجمالي القطع
            )
        )  # نهاية الإضافة
    return result  # إرجاع القائمة الجاهزة للـ Embedding


def _verify_docx_safety(raw_bytes: bytes) -> None:  # طبقة حماية ثانية لملفات DOCX ضد التلف وهجمات Zip Bomb عند الاستدعاء المباشر
    """Validate DOCX ZIP magic header, entry count, and uncompressed size ceiling."""  # وصف الدالة
    if not raw_bytes.startswith(_ZIP_MAGIC_HEADERS):  # التأكد من أن الملف أرشيف ZIP/DOCX حقيقي
        raise ValueError("Invalid DOCX header: file is not a valid Word archive.")  # خطأ صيغة واضح
    try:  # فحص فهرس الأرشيف في الذاكرة قبل تمريره لـ python-docx
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as archive:  # قراءة جدول الملفات الداخلية بدون فك ضغط فعلي
            infos = archive.infolist()  # جلب قائمة الملفات داخل الأرشيف
            if len(infos) > _MAX_DOCX_ARCHIVE_ENTRIES:  # صد أرشيف يحتوي آلاف الملفات المشبوهة
                raise ValueError("DOCX archive contains too many internal entries.")  # رفض آمن
            total_uncompressed = sum(info.file_size for info in infos)  # حساب الحجم الكلي بعد فك الضغط
            if total_uncompressed > _MAX_DOCX_UNCOMPRESSED_BYTES:  # صد هجمة Zip Bomb قبل استهلاك الرام
                raise ValueError("DOCX uncompressed content exceeds safe memory limits.")  # رفض آمن
    except zipfile.BadZipFile as exc:  # لو الأرشيف معطوب أو مقصوص
        raise ValueError("Corrupted DOCX archive.") from exc  # تحويله لـ ValueError واضح


def _extract_pdf_text(raw_bytes: bytes, safe_name: str) -> str:  # استخراج نص PDF بأمان مع فحص التوقيع والتشفير وسقف الصفحات
    """Extract text from a validated, unencrypted PDF within page and character ceilings."""  # وصف الدالة
    if not raw_bytes.lstrip().startswith(b"%PDF-"):  # التحقق من التوقيع الثنائي لملف PDF
        raise ValueError("Invalid PDF header: file is not a valid PDF.")  # رفض الملفات المنتحلة
    try:  # فتح قارئ PDF والتقاط أي تلف بنيوي
        reader = PdfReader(io.BytesIO(raw_bytes))  # تحميل الفهرس من الرام
    except (PdfReadError, Exception) as exc:  # تحويل أي خطأ فتح إلى ValueError مفهوم يرجع 400
        raise ValueError(f"Failed to read PDF '{safe_name}': file may be corrupted.") from exc  # رسالة آمنة
    if reader.is_encrypted:  # رفض ملفات PDF المحمية بكلمة مرور برسالة واضحة بدل خطأ داخلي غامض
        raise ValueError(f"Encrypted PDF '{safe_name}' is not supported. Please unlock it first.")  # رسالة واضحة
    if len(reader.pages) > _MAX_PDF_PAGES:  # حماية المعالج والرام من ملفات PDF عملاقة
        raise ValueError(f"PDF '{safe_name}' exceeds maximum allowed page limit ({_MAX_PDF_PAGES} pages).")  # رفض آمن

    parts: list[str] = []  # تجميع نصوص الصفحات
    total_chars = 0  # عدّاد الحروف لفرض سقف الذاكرة مبكراً
    for page_idx, page in enumerate(reader.pages):  # المرور على كل صفحة على حدة
        try:  # عزل أي صفحة واحدة معطوبة علشان متضيّعش باقي صفحات الكتالوج
            page_text = (page.extract_text() or "").strip()  # استخراج نص الصفحة
        except Exception as exc:  # تسجيل تحذير وتخطي الصفحة المعطوبة فقط
            logger.warning("pdf_page_extraction_failed", filename=safe_name, page=page_idx + 1, error=str(exc))  # تحذير منظم
            continue  # الانتقال للصفحة التالية
        if not page_text:  # تجاهل الصفحات الفارغة أو الصورية البحتة
            continue  # الانتقال للصفحة التالية
        parts.append(page_text)  # إضافة نص الصفحة
        total_chars += len(page_text)  # تحديث العداد
        if total_chars >= _MAX_EXTRACTED_CHARS:  # التوقف فوراً عند بلوغ سقف 2 مليون حرف
            logger.warning("pdf_text_ceiling_reached", filename=safe_name, page=page_idx + 1)  # تسجيل التوقف الآمن
            break  # إنهاء الاستخراج
    return "\n\n".join(parts)  # دمج الصفحات بفاصل فقرات واضح


def _extract_docx_text(raw_bytes: bytes, safe_name: str) -> str:  # استخراج فقرات وجداول Word بأمان بعد فحص Zip Bomb
    """Extract both paragraphs and tables from a validated DOCX archive."""  # وصف الدالة
    _verify_docx_safety(raw_bytes)  # فحص التوقيع الثنائي وZip Bomb أولاً
    from docx import Document  # استيراد كسول لـ python-docx لتسريع وقت إقلاع السيرفر

    try:  # فتح مستند Word من الرام
        doc = Document(io.BytesIO(raw_bytes))  # تحليل أرشيف DOCX
    except Exception as exc:  # تحويل أي ملف Word معطوب إلى ValueError واضح
        raise ValueError(f"Failed to read DOCX '{safe_name}': file may be corrupted.") from exc  # رسالة آمنة

    blocks: list[str] = []  # تجميع الفقرات وصفوف الجداول
    total_chars = 0  # عدّاد الحروف لفرض سقف الذاكرة
    for paragraph in doc.paragraphs:  # 1) استخراج جميع الفقرات النصية
        text = paragraph.text.strip()  # تنظيف الفقرة
        if text:  # تجاهل الفقرات الفارغة
            blocks.append(text)  # إضافة الفقرة
            total_chars += len(text)  # تحديث العداد
            if total_chars >= _MAX_EXTRACTED_CHARS:  # التوقف عند سقف الذاكرة
                return "\n\n".join(blocks)  # إرجاع ما تم استخراجه

    for table in doc.tables:  # 2) استخراج الجداول (أساسية في كتالوجات الأدوية والأسعار وسياسات النهدي!)
        for row in table.rows:  # المرور على كل صف في الجدول
            seen_cells: list[str] = []  # إزالة التكرار الناتج عن الخلايا المدمجة (Merged Cells) في Word
            for cell in row.cells:  # المرور على خلايا الصف
                cell_text = " ".join(cell.text.split())  # توحيد المسافات داخل الخلية الواحدة
                if cell_text and (not seen_cells or seen_cells[-1] != cell_text):  # تجنب تكرار نفس الخلية المدمجة
                    seen_cells.append(cell_text)  # إضافة قيمة الخلية
            if seen_cells:  # لو الصف يحتوي بيانات
                row_line = " | ".join(seen_cells)  # تنسيق الصف بشكل واضح ومفهوم للـ LLM وBM25
                blocks.append(row_line)  # إضافة الصف
                total_chars += len(row_line)  # تحديث العداد
                if total_chars >= _MAX_EXTRACTED_CHARS:  # التوقف عند سقف الذاكرة
                    return "\n\n".join(blocks)  # إرجاع النص المستخرج
    return "\n\n".join(blocks)  # دمج الفقرات والجداول بفاصل واضح


def _parse_json_chunks(  # تحليل ملف JSON (كائن واحد أو مصفوفة مستندات) مع حماية الترميز وسقف العناصر والقطع
    raw_bytes: bytes,  # بايتات ملف JSON
    safe_name: str,  # اسم الملف النظيف
    category: str,  # التصنيف الافتراضي
    language: str,  # اللغة الافتراضية
) -> list[DocumentChunk]:  # يرجّع قائمة القطع المستخرجة
    """Decode and chunk a JSON document object or array safely."""  # وصف الدالة
    try:  # فك ترميز UTF-8 (مع دعم BOM) وتحليل JSON بأمان
        payload = json.loads(raw_bytes.decode("utf-8-sig"))  # تحليل الملف
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:  # تحويل أخطاء الصيغة والترميز إلى ValueError واضح يرجع 400
        raise ValueError(f"Invalid UTF-8 JSON file '{safe_name}'.") from exc  # رسالة آمنة

    if isinstance(payload, dict):  # لو الملف كائن JSON واحد نضعه داخل قائمة لمعالجة موحدة
        items: list[Any] = [payload]  # تحويل لقائمة بعنصر واحد
    elif isinstance(payload, list):  # لو الملف مصفوفة مستندات/منتجات
        items = payload  # استخدام المصفوفة مباشرة
    else:  # رفض JSON جذره رقم أو نص أو boolean فقط
        raise ValueError(f"JSON file '{safe_name}' must contain an object or an array of objects.")  # رسالة واضحة

    if len(items) > _MAX_JSON_ITEMS:  # حماية الذاكرة من مصفوفات JSON عملاقة
        logger.warning("json_items_truncated", filename=safe_name, count=len(items), capped_at=_MAX_JSON_ITEMS)  # تحذير منظم
        items = items[:_MAX_JSON_ITEMS]  # اقتصار المعالجة على السقف الآمن

    all_chunks: list[DocumentChunk] = []  # تجميع كل القطع من جميع العناصر
    for idx, item in enumerate(items):  # المرور على كل عنصر داخل الملف
        if len(all_chunks) >= _MAX_CHUNKS_PER_DOCUMENT:  # التوقف الفوري عند بلوغ سقف القطع
            logger.warning("chunker_max_chunks_reached", filename=safe_name, max_chunks=_MAX_CHUNKS_PER_DOCUMENT)  # تحذير منظم
            break  # إنهاء المعالجة
        if not isinstance(item, dict):  # تجاهل العناصر غير القاموسية بأمان بدون إسقاط باقي الملف
            continue  # الانتقال للعنصر التالي
        raw_meta = item.get("metadata")  # قراءة البيانات الوصفية الاختيارية للعنصر
        safe_meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}  # حماية ضد metadata=None أو غير قاموس
        safe_meta.setdefault("source_file", safe_name)  # ربط كل قطعة باسم الملف الأصلي للتوثيق
        safe_meta.setdefault("item_index", idx)  # حفظ رقم العنصر لسهولة التتبع
        raw_content = item.get("content")  # قراءة حقل المحتوى الصريح إن وُجد
        content_text = (  # لو مفيش حقل content صريح نحول كامل كائن المنتج لنص JSON مقروء للبحث
            str(raw_content) if raw_content is not None else json.dumps(item, ensure_ascii=False)
        )  # نهاية تجهيز المحتوى
        item_chunks = build_chunks_from_document(  # تقطيع العنصر وبناء كائناته
            title=str(item.get("title") or item.get("name") or f"{safe_name} #{idx + 1}"),  # استخدام title أو name أو اسم افتراضي
            content=content_text,  # المحتوى النصي
            category=str(item.get("category") or category),  # التصنيف
            language=str(item.get("language") or language),  # اللغة
            metadata=safe_meta,  # البيانات الوصفية المحمية
        )  # استلام قطع العنصر
        remaining = _MAX_CHUNKS_PER_DOCUMENT - len(all_chunks)  # المساحة المتبقية ضمن سقف القطع
        all_chunks.extend(item_chunks[:remaining])  # إضافة القطع ضمن السقف فقط
    return all_chunks  # إرجاع جميع القطع المستخرجة


def _parse_csv_chunks(  # تحليل ملف CSV بأمان مع حماية الأعمدة الزائدة (`key is None`) وسقف الصفوف والقطع
    raw_bytes: bytes,  # بايتات ملف CSV
    safe_name: str,  # اسم الملف النظيف
    category: str,  # التصنيف الافتراضي
    language: str,  # اللغة الافتراضية
) -> list[DocumentChunk]:  # يرجّع قائمة القطع المستخرجة
    """Decode and chunk a CSV table safely while handling malformed rows and extra columns."""  # وصف الدالة
    try:  # فك ترميز الملف بـ UTF-8 (مع دعم BOM الشائع في ملفات Excel CSV العربية)
        decoded = raw_bytes.decode("utf-8-sig")  # تحويل البايتات لنص
    except UnicodeDecodeError as exc:  # رفض الملفات غير الصالحة بـ ValueError واضح
        raise ValueError(f"CSV file '{safe_name}' must be UTF-8 encoded.") from exc  # رسالة آمنة

    all_chunks: list[DocumentChunk] = []  # تجميع القطع
    try:  # قراءة صفوف الجدول بالتدريج (بدون list(reader) لتحاشي تحميل ملف ضخم دفعة واحدة)
        reader = csv.DictReader(io.StringIO(decoded))  # قارئ صفوف CSV بالاعتماد على صف العناوين
        for idx, row in enumerate(reader):  # المرور صفاً بصف
            if idx >= _MAX_CSV_ROWS:  # تطبيق سقف عدد الصفوف
                logger.warning("csv_rows_truncated", filename=safe_name, capped_at=_MAX_CSV_ROWS)  # تحذير منظم
                break  # إيقاف القراءة
            if len(all_chunks) >= _MAX_CHUNKS_PER_DOCUMENT:  # تطبيق سقف القطع
                logger.warning("chunker_max_chunks_reached", filename=safe_name, max_chunks=_MAX_CHUNKS_PER_DOCUMENT)  # تحذير منظم
                break  # إيقاف القراءة
            pairs: list[str] = []  # تجميع أعمدة الصف غير الفارغة فقط
            for col_key, col_val in row.items():  # المرور على خلايا الصف
                if col_key is None or col_val is None:  # مهم جداً: تجاهل الأعمدة الزائدة بدون عنوان (restkey=None) والخلايا الفاضية
                    continue  # الانتقال للعمود التالي
                clean_key = _ALL_CONTROL_CHARS.sub(" ", str(col_key)).strip()  # تنظيف اسم العمود
                clean_val = _sanitize_text(str(col_val))  # تنظيف قيمة الخلية
                if clean_key and clean_val:  # إضافة العمود فقط لو الاسم والقيمة غير فارغين
                    pairs.append(f"{clean_key}: {clean_val}")  # تنسيق العمود بصيغة مقروءة للبحث الدلالي وBM25
            if not pairs:  # تجاهل الصفوف الفارغة تماماً
                continue  # الانتقال للصف التالي
            content = " | ".join(pairs)  # دمج أعمدة الصف في نص واحد مترابط
            row_chunks = build_chunks_from_document(  # تقطيع الصف وبناء كائناته
                title=str(row.get("title") or row.get("name") or f"{safe_name} Row {idx + 1}"),  # عنوان الصف
                content=content,  # محتوى الصف
                category=str(row.get("category") or category),  # التصنيف
                language=str(row.get("language") or language),  # اللغة
                metadata={"source_file": safe_name, "row_index": idx + 1},  # ربط القطعة بالملف ورقم الصف
            )  # استلام قطع الصف
            remaining = _MAX_CHUNKS_PER_DOCUMENT - len(all_chunks)  # المساحة المتبقية في السقف
            all_chunks.extend(row_chunks[:remaining])  # الإضافة ضمن السقف فقط
    except csv.Error as exc:  # تحويل أخطاء صيغة CSV إلى ValueError واضح يرجع 400
        raise ValueError(f"Malformed CSV file '{safe_name}': {exc}") from exc  # رسالة آمنة
    return all_chunks  # إرجاع جميع القطع المستخرجة


def parse_uploaded_file_to_chunks(  # نقطة الدخول الموحّدة لاستخراج وتقطيع ملفات PDF وDOCX وJSON وCSV وMD وTXT
    filename: str,  # اسم الملف المرفوع (يُنظّف تلقائياً ضد Path Traversal)
    raw_bytes: bytes,  # محتوى الملف الخام بالبايت
    category: str = "general",  # التصنيف الافتراضي للمستند
    language: str = "ar",  # اللغة الافتراضية للمستند
) -> list[DocumentChunk]:  # يرجّع قائمة القطع المجهّزة للفهرسة أو يرمي ValueError عند تلف الملف
    """Extract text from PDF, DOCX, JSON, CSV, TXT, or Markdown uploads and chunk them safely."""  # وصف الدالة
    if not raw_bytes:  # حماية دفاعية لو وصل ملف فارغ (0 bytes)
        return []  # لا توجد قطع
    if len(raw_bytes) > _MAX_RAW_FILE_BYTES:  # طبقة حماية ثانية لحجم الملف لو اتنادت الدالة خارج ingest.py
        raise ValueError(f"File exceeds maximum allowed size ({_MAX_RAW_FILE_BYTES // (1024 * 1024)} MB).")  # رفض آمن

    safe_name = Path(_sanitize_title(filename, fallback="uploaded_doc.txt", max_length=180)).name or "uploaded_doc.txt"  # اسم ملف نظيف بلا مسارات
    lower_name = safe_name.lower()  # امتداد بحروف صغيرة للمطابقة الدقيقة

    if lower_name.endswith(".pdf"):  # مسار ملفات PDF
        extracted = _extract_pdf_text(raw_bytes, safe_name)  # استخراج مؤمّن مع فحص التشفير وسقف الصفحات
        return build_chunks_from_document(  # تقطيع النص المستخرج
            title=safe_name, content=extracted, category=category, language=language, metadata={"source_file": safe_name}
        )  # نهاية مسار PDF

    if lower_name.endswith(".docx"):  # مسار ملفات Word (.docx)
        extracted = _extract_docx_text(raw_bytes, safe_name)  # استخراج الفقرات والجداول بعد فحص Zip Bomb
        return build_chunks_from_document(  # تقطيع النص المستخرج
            title=safe_name, content=extracted, category=category, language=language, metadata={"source_file": safe_name}
        )  # نهاية مسار DOCX

    if lower_name.endswith(".json"):  # مسار ملفات JSON
        return _parse_json_chunks(raw_bytes, safe_name, category=category, language=language)  # استخراج وتقطيع JSON بأمان

    if lower_name.endswith(".csv"):  # مسار ملفات CSV
        return _parse_csv_chunks(raw_bytes, safe_name, category=category, language=language)  # استخراج وتقطيع CSV بأمان

    # المسار الافتراضي لملفات النص الصافي والماركداون (.txt / .md) مع رفض الملفات الثنائية المنتحلة
    if b"\x00" in raw_bytes[:8192]:  # كشف الملفات التنفيذية أو الثنائية المتنكرة بامتداد نصي
        raise ValueError(f"Binary content is not allowed in text file '{safe_name}'.")  # رفض واضح يرجع 400
    decoded = raw_bytes.decode("utf-8-sig", errors="replace")  # فك ترميز UTF-8 (مع دعم BOM) بأمان بدون انهيار
    return build_chunks_from_document(  # تقطيع النص وإرجاع القطع الجاهزة للـ Embedding
        title=safe_name, content=decoded, category=category, language=language, metadata={"source_file": safe_name}
    )  # نهاية الدالة
