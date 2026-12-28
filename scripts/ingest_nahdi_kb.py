"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `scripts/ingest_nahdi_kb.py` ده هو "أداة الفهرسة الأولية والتشغيل من الطرفية
(CLI Seeding Tool)" لقاعدة معرفة صيدليات النهدي — بيقرأ ملف قاعدة المعرفة
الافتراضي (`data/nahdi_knowledge_base.json`) أو أي ملف/مجلد تمرره له (PDF,
DOCX, JSON, CSV, MD, TXT)، يقطّعه باستخدام `app/rag/chunker.py`، ويولّد له
متجهات Dense + Sparse BM25 ويرفعها على دفعات منظمة داخل Qdrant، مع إمكانية
إعادة التهيئة (`--reset`) أو التجربة بدون كتابة (`--dry-run`).

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد تسريب المقابس والاتصالات (`try ... finally: await store.close()`):
   في الكود القديم لو حصل أي عطل في Qdrant أو في قراءة الملف، `await store.close()`
   ما كانتش بتتنفذ أبداً فتفضل اتصالات HTTP مفتوحة وتطبع تحذيرات عند الخروج!
   دلوقتي الإغلاق مضمون داخل `finally` في كل الحالات (نجاح، خطأ، أو `Ctrl+C`).
2) منع انتهاء المهلة على الكتالوجات الضخمة (Batched Upserts):
   بما إن `QdrantHybridStore.upsert_document_chunks` فيها مهلة أمان 60 ثانية
   لتوليد المتجهات للدفعة الواحدة، تمرير آلاف القطع دفعة واحدة كان ممكن يضرب
   Timeout! دلوقتي بنرفع على دفعات مضبوطة (افتراضياً 64 قطعة في كل دفعة) مع
   طباعة نسبة التقدم الحقيقية (`percent`) في اللوجات.
3) مرونة تشغيلية كاملة للـ DevOps والـ CI/CD (`argparse` CLI):
   - تقدر تمرر ملف واحد أو مجلد كامل عبر `--path` (يدعم JSON وPDF وDOCX وCSV وMD وTXT).
   - خيار `--reset` لمسح وإعادة بناء المجموعة بنظافة قبل الفهرسة.
   - خيار `--dry-run` للتحقق من سلامة الملفات وعدد القطع بدون لمس Qdrant.
   - أكواد خروج قياسية (`0` للنجاح، `1` للفشل، `130` عند `Ctrl+C`) علشان أوامر
     Docker وCI/CD تعرف فوراً هل الفهرسة نجحت أم فشلت.
4) تحصين قراءة الملفات والـ JSON ضد التلف وترميز ويندوز:
   - فحص وجود الملف وحجمه (سقف 20 MB)، وقراءة UTF-8 مع دعم BOM (`utf-8-sig`)
     اللي بتحفظه أدوات ويندوز وPowerShell.
   - عزل أي عنصر تالف أو ناقص داخل مصفوفة JSON بدون إسقاط باقي المستندات،
     وعدم تكرار القطع عند إعادة تشغيل السكريبت بفضل معرفات UUID5 الحتمية.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/rag/chunker.py`: بنستورد منه `DocumentChunk` و`build_chunks_from_document`
   و`parse_uploaded_file_to_chunks` لتوحيد التقطيع ومعرفات UUID5 مع الـ API.
2) `app/rag/embeddings.py` و`app/rag/qdrant_store.py`: توليد المتجهات الهجينة
   والرفع إلى Qdrant وفحص الإحصائيات وإغلاق الاتصال.
3) `app/core/config.py` و`app/core/logging.py`: قراءة مستوى اللوج وتنسيق السجلات المنظمة.
4) التشغيل من جذر المشروع: `python -m scripts.ingest_nahdi_kb` (أو مع `--path` / `--reset` / `--dry-run`).
==============================================================================
"""  # وصف معماري وتشغيلي شامل لدور أداة الفهرسة من الطرفية محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import argparse  # بناء واجهة أوامر احترافية (CLI Flags) لتمرير المسار وخيارات إعادة التهيئة والتجربة
import asyncio  # لتشغيل مهام الإدخال/الإخراج والرفع غير المتزامن لـ Qdrant وترحيل قراءة الملفات لخيط جانبي
import json  # تحليل ملفات قاعدة المعرفة المنظمة بصيغة JSON
import time  # قياس الزمن الكلي للفهرسة بالمللي ثانية للتوثيق والمراقبة
from collections.abc import (
    Sequence,  # نوع قياسي مرن لقائمة معاملات سطر الأوامر في main() والاختبارات
)
from pathlib import Path  # التعامل الآمن مع المسارات عبر Windows وLinux وDocker
from typing import Any  # نوع مرن لفحص كائنات JSON قبل تحويلها لقطع DocumentChunk

from app.core.config import get_settings  # جلب إعدادات المشروع ومستوى اللوج الرسمي من .env
from app.core.logging import (  # تهيئة السجلات المنظمة وإنشاء مسجّل الأحداث
    configure_structured_logging,
    get_logger,
)
from app.rag.chunker import (  # توحيد منطق التقطيع ومعرفات UUID5 الحتمية مع مسار /api/v1/ingest
    DocumentChunk,  # هيكل القطعة المفهرسة الموحّد
    build_chunks_from_document,  # بناء قطع DocumentChunk من مستند نصي منظم
    parse_uploaded_file_to_chunks,  # استخراج وتقطيع PDF وDOCX وCSV وMD وTXT بأمان
)  # نهاية استيرادات المقطّع
from app.rag.embeddings import (
    HybridEmbeddingService,  # خدمة توليد المتجهات الكثيفة والمتناثرة (FastEmbed + BM25)
)
from app.rag.qdrant_store import QdrantHybridStore  # مخزن Qdrant الهجين للفهرسة وجلب الإحصائيات

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم السكريبت الحالي (scripts.ingest_nahdi_kb)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]  # المسار الجذري للمشروع (مستوى أعلى من مجلد scripts/)
_DEFAULT_KB_PATH = _PROJECT_ROOT / "data" / "nahdi_knowledge_base.json"  # المسار الافتراضي لقاعدة معرفة صيدليات النهدي
_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".json", ".pdf", ".docx", ".csv", ".md", ".txt"})  # الصيغ المدعومة
_DEFAULT_BATCH_SIZE = 64  # حجم الدفعة المثالي لـ FastEmbed وQdrant لمنع تجاوز مهلة الـ 60 ثانية على الكتالوجات الكبيرة
_MAX_BATCH_SIZE = 256  # سقف أقصى لحجم الدفعة الواحدة حمايةً للرام ومهلة الـ Embedding
_MAX_FILE_BYTES = 20 * 1024 * 1024  # سقف 20 MB لكل ملف (مطابق تماماً لسقف app/api/v1/ingest.py وchunker.py)


def _discover_input_files(target_path: Path) -> list[Path]:  # اكتشاف الملفات المدعومة سواء كان المسار ملفاً واحداً أو مجلداً كاملاً
    """Resolve a file or directory path into a sorted list of supported knowledge-base files."""  # وصف الدالة
    resolved = target_path.expanduser().resolve()  # توحيد المسار وحل أي اختصارات نسبية
    if not resolved.exists():  # التحقق المبكر من وجود المسار برسالة واضحة
        raise FileNotFoundError(f"Knowledge base path does not exist: {resolved}")  # خطأ مسار واضح

    if resolved.is_file():  # حالة تمرير ملف واحد محدد
        if resolved.suffix.lower() not in _SUPPORTED_EXTENSIONS:  # رفض الامتدادات غير المدعومة قبل القراءة
            allowed = ", ".join(sorted(_SUPPORTED_EXTENSIONS))  # تنسيق القائمة المسموحة
            raise ValueError(f"Unsupported file extension '{resolved.suffix}'. Allowed: {allowed}")  # خطأ صيغة واضح
        return [resolved]  # قائمة تحتوي الملف الواحد

    if resolved.is_dir():  # حالة تمرير مجلد كامل (مثل data/) لفهرسة كل ملفات المعرفة بداخله
        files = sorted(  # ترتيب أبجدي حتمي لثبات سلوك الفهرسة واللوجات
            p for p in resolved.rglob("*") if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTENSIONS
        )  # تجميع الملفات المدعومة فقط
        if not files:  # تنبيه واضح لو المجلد خالٍ من أي صيغة مدعومة
            raise ValueError(f"No supported knowledge base files found inside directory: {resolved}")  # خطأ واضح
        return files  # إرجاع القائمة المرتبة

    raise ValueError(f"Unsupported path type (expected file or directory): {resolved}")  # رفض أي مسار غير عادي


def _load_chunks_from_json(  # تحليل ملف JSON منظّم وبناء قطعه بأمان مع عزل العناصر الناقصة أو التالفة
    file_path: Path,  # مسار الملف للتوثيق في metadata
    raw_bytes: bytes,  # محتوى الملف بالبايت
    *,  # معاملات مسماة للوضوح
    default_category: str,  # التصنيف الافتراضي عند غياب حقل category
    default_language: str,  # اللغة الافتراضية عند غياب حقل language
) -> tuple[int, list[DocumentChunk]]:  # ترجّع (عدد المستندات الصالحة، قائمة قطع DocumentChunk)
    """Decode and validate a JSON knowledge base object or array into DocumentChunk objects."""  # وصف الدالة
    try:  # فك ترميز UTF-8 (مع دعم BOM الشائع في Windows/PowerShell) وتحليل JSON
        payload: Any = json.loads(raw_bytes.decode("utf-8-sig"))  # تحليل JSON
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:  # رسالة خطأ واضحة ومحددة
        raise ValueError(f"Invalid UTF-8 JSON in '{file_path.name}': {exc}") from exc  # رفع خطأ صيغة

    if isinstance(payload, dict):  # دعم ملف يحتوي مستنداً واحداً أو قائمة مستندات
        raw_docs: list[Any] = [payload]  # تحويل لقائمة بعنصر واحد
    elif isinstance(payload, list):  # الشكل القياسي لملف nahdi_knowledge_base.json
        raw_docs = payload  # استخدام المصفوفة مباشرة
    else:  # رفض JSON جذره قيمة أولية فقط
        raise ValueError(f"JSON root in '{file_path.name}' must be an object or a list of objects.")  # رسالة واضحة

    valid_docs = 0  # عداد المستندات الصالحة فعلياً
    chunks: list[DocumentChunk] = []  # تجميع القطع الناتجة

    for idx, doc in enumerate(raw_docs):  # المرور على كل مستند في الملف مع عزل العناصر التالفة
        if not isinstance(doc, dict):  # تخطي أي عنصر غير قاموسي بتحذير واضح بدون إسقاط باقي الملف
            logger.warning("seed_json_item_skipped_non_dict", filename=file_path.name, index=idx)  # تحذير منظم
            continue  # الانتقال للعنصر التالي
        raw_content = doc.get("content")  # قراءة المحتوى بأمان بدون KeyError
        content_text = (  # لو مفيش حقل content صريح نحول كامل الكائن لنص مقروء بدلاً من إسقاط السكريبت
            str(raw_content).strip() if raw_content is not None else json.dumps(doc, ensure_ascii=False)
        )  # نهاية تجهيز المحتوى
        if not content_text:  # تجاهل المستندات الفارغة
            logger.warning("seed_json_item_skipped_empty", filename=file_path.name, index=idx)  # تحذير منظم
            continue  # الانتقال للعنصر التالي

        title = str(doc.get("title") or doc.get("name") or f"{file_path.name} #{idx + 1}").strip()  # استخراج العنوان بأمان
        category = str(doc.get("category") or default_category).strip() or default_category  # التصنيف
        language = str(doc.get("language") or default_language).strip() or default_language  # اللغة
        raw_meta = doc.get("metadata")  # قراءة البيانات الوصفية الاختيارية
        safe_meta: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}  # حماية ضد metadata=None
        safe_meta.setdefault("source_file", file_path.name)  # توثيق اسم الملف المصدر
        safe_meta.setdefault("doc_index", idx)  # توثيق ترتيب المستند

        doc_chunks = build_chunks_from_document(  # تقطيع المستند وتوليد معرفات UUID5 الحتمية
            title=title,  # عنوان المستند
            content=content_text,  # النص
            category=category,  # التصنيف
            language=language,  # اللغة
            metadata=safe_meta,  # البيانات الوصفية المحمية
        )  # استلام قطع المستند
        if doc_chunks:  # احتساب المستند فقط لو أنتج قطعاً صالحة
            valid_docs += 1  # زيادة عداد المستندات
            chunks.extend(doc_chunks)  # إضافة القطع

    return valid_docs, chunks  # إرجاع عدد المستندات وقائمة القطع


async def _load_chunks_from_file(  # قراءة وتقطيع أي ملف مدعوم خارج الـ Event Loop مع فرض سقف الحجم
    file_path: Path,  # مسار الملف المراد فهرسته
    *,  # معاملات مسماة للوضوح
    default_category: str,  # التصنيف الافتراضي
    default_language: str,  # اللغة الافتراضية
) -> tuple[int, list[DocumentChunk]]:  # ترجّع (عدد المستندات، قائمة القطع)
    """Read a single supported KB file off the event loop and convert it into DocumentChunk items."""  # وصف الدالة
    file_size = await asyncio.to_thread(lambda: file_path.stat().st_size)  # فحص الحجم قبل تحميل الملف في الرام
    if file_size == 0:  # تجاهل الملف الفارغ بتحذير واضح
        logger.warning("seed_file_skipped_empty", filename=file_path.name)  # تحذير منظم
        return 0, []  # صفر مستندات وصفر قطع
    if file_size > _MAX_FILE_BYTES:  # فرض سقف 20 MB حمايةً للرام
        raise ValueError(f"File '{file_path.name}' exceeds the {_MAX_FILE_BYTES // (1024 * 1024)} MB safety ceiling.")

    raw_bytes = await asyncio.to_thread(file_path.read_bytes)  # قراءة بايتات الملف بدون تجميد الـ Event Loop
    if file_path.suffix.lower() == ".json":  # مسار ملفات JSON المنظمة
        return await asyncio.to_thread(  # تشغيل التحليل والتقطيع في خيط جانبي
            _load_chunks_from_json,
            file_path,
            raw_bytes,
            default_category=default_category,
            default_language=default_language,
        )  # إرجاع النتيجة

    # مسار باقي الصيغ المدعومة (PDF / DOCX / CSV / MD / TXT) باستخدام نفس محلّل الـ API الموحّد
    chunks = await asyncio.to_thread(
        parse_uploaded_file_to_chunks,
        file_path.name,
        raw_bytes,
        category=default_category,
        language=default_language,
    )  # استلام القطع المستخرجة بأمان
    return (1 if chunks else 0), chunks  # اعتبار الملف مستنداً واحداً (أو صفراً لو فارغ)


async def seed_nahdi_knowledge_base(  # الدالة الرئيسية لفهرسة ملف أو مجلد في Qdrant على دفعات مع إغلاق مضمون للموارد
    kb_path: Path,  # مسار ملف المعرفة أو المجلد المطلوب فهرسته
    *,  # خيارات إضافية مسماة مع الحفاظ التام على توافق الاستدعاء القديم seed_nahdi_knowledge_base(path)
    reset_collection: bool = False,  # خيار مسح وإعادة إنشاء المجموعة قبل الفهرسة
    batch_size: int = _DEFAULT_BATCH_SIZE,  # عدد القطع في كل دفعة Embedding + Upsert لتفادي Timeout
    dry_run: bool = False,  # خيار الفحص والتقطيع فقط بدون الكتابة في Qdrant
    default_category: str = "general",  # التصنيف الافتراضي للملفات التي لا تحدد تصنيفاً
    default_language: str = "bilingual",  # اللغة الافتراضية للملفات التي لا تحدد لغة
) -> int:  # ترجّع إجمالي عدد القطع المفهرسة (أو المجهزة في وضع dry_run)
    """Load KB files, chunk documents, and upsert dense+sparse vectors into Qdrant in safe batches."""  # وصف الدالة
    settings = get_settings()  # قراءة إعدادات المشروع ومستوى اللوج المعتمد
    configure_structured_logging(settings.log_level)  # تهيئة السجلات المنظمة حسب إعداد البيئة
    started_at = time.perf_counter()  # بدء قياس الزمن الكلي للفهرسة

    files = _discover_input_files(kb_path)  # اكتشاف الملف أو الملفات المدعومة والتحقق من وجودها
    total_docs = 0  # عداد إجمالي المستندات المعالجة
    all_chunks: list[DocumentChunk] = []  # تجميع القطع الجاهزة للفهرسة

    for file_path in files:  # قراءة وتقطيع كل ملف بالترتيب
        doc_count, file_chunks = await _load_chunks_from_file(  # استخراج وتقطيع آمن
            file_path,
            default_category=default_category,
            default_language=default_language,
        )  # استلام مستندات وقطع الملف
        total_docs += doc_count  # تحديث عداد المستندات
        all_chunks.extend(file_chunks)  # إضافة القطع
        logger.info(  # توثيق تجهيز كل ملف
            "seed_file_chunked",  # اسم الحدث
            filename=file_path.name,  # اسم الملف
            documents=doc_count,  # عدد المستندات
            chunks=len(file_chunks),  # عدد القطع الناتجة
        )  # نهاية التسجيل

    if not all_chunks:  # خروج نظيف لو لم تُستخرج أي قطع صالحة من الملفات
        logger.warning("nahdi_kb_seed_no_chunks_extracted", files_scanned=len(files))  # تحذير واضح
        return 0  # صفر قطع مفهرسة

    if dry_run:  # وضع التجربة: عرض الإحصائيات والخروج بدون لمس Qdrant أو تحميل نماذج FastEmbed
        logger.info(  # تسجيل نتيجة الفحص الجاف
            "nahdi_kb_dry_run_completed",  # اسم الحدث
            files=len(files),  # عدد الملفات
            documents=total_docs,  # عدد المستندات
            chunks_ready=len(all_chunks),  # عدد القطع الجاهزة للفهرسة
            elapsed_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي
        )  # نهاية التسجيل
        return len(all_chunks)  # إرجاع عدد القطع التي كانت ستُفهرس

    safe_batch_size = max(1, min(int(batch_size), _MAX_BATCH_SIZE))  # حصر حجم الدفعة في النطاق الآمن [1, 256]
    embedding_service = HybridEmbeddingService()  # إنشاء خدمة المتجهات الهجينة (Dense + BM25)
    store = QdrantHybridStore(embedding_service=embedding_service)  # إنشاء عميل Qdrant الهجين

    try:  # ضمان إغلاق عميل Qdrant في finally مهما حدث (نجاح، عطل شبكة، أو مقاطعة Ctrl+C)
        if reset_collection:  # مسح المجموعة القديمة أولاً فقط عند طلب --reset صراحةً
            logger.warning("nahdi_kb_resetting_collection", collection=settings.qdrant_collection_name)  # توثيق المسح
            await store.delete_collection()  # حذف آمن للمجموعة القائمة

        await store.ensure_collection_exists()  # إنشاء المجموعة الهجينة وفهارس التصنيف واللغة عند الحاجة

        indexed_count = 0  # عداد القطع المرفوعة فعلياً
        total_chunks = len(all_chunks)  # الإجمالي لحساب النسبة المئوية للتقدم
        total_batches = (total_chunks + safe_batch_size - 1) // safe_batch_size  # عدد الدفعات الكلي

        for batch_num, start in enumerate(range(0, total_chunks, safe_batch_size), start=1):  # الرفع دفعة بدفعة لمنع Timeout
            batch = all_chunks[start : start + safe_batch_size]  # شريحة القطع الحالية
            indexed_count += await store.upsert_document_chunks(batch)  # توليد المتجهات والرفع لـ Qdrant
            percent = min(100, int((indexed_count / total_chunks) * 100))  # نسبة التقدم الحقيقية
            logger.info(  # طباعة تقدم الفهرسة في اللوجات لسهولة المتابعة في الطرفية وDocker Logs
                "nahdi_kb_seed_batch_completed",  # اسم الحدث
                batch=batch_num,  # رقم الدفعة الحالية
                total_batches=total_batches,  # إجمالي الدفعات
                processed_chunks=indexed_count,  # القطع المكتملة حتى الآن
                total_chunks=total_chunks,  # إجمالي القطع
                percent=percent,  # النسبة المئوية
            )  # نهاية تسجيل الدفعة

        stats = await store.get_collection_stats()  # قراءة إحصائيات Qdrant الحية بعد انتهاء الفهرسة
        logger.info(  # تسجيل النجاح النهائي الكامل
            "nahdi_kb_seeded_successfully",  # اسم الحدث الموحّد
            files=len(files),  # عدد الملفات
            documents=total_docs,  # عدد المستندات
            chunks_indexed=indexed_count,  # عدد القطع المفهرسة في هذه العملية
            total_points=stats.points_count,  # إجمالي النقاط المخزنة في Qdrant الآن
            collection=stats.collection_name,  # اسم المجموعة
            elapsed_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن الكلي بالمللي ثانية
        )  # نهاية التسجيل
        return indexed_count  # إرجاع إجمالي القطع المفهرسة
    finally:  # إغلاق مضمون لمقابس httpx داخل QdrantHybridStore حتى لو حدث استثناء
        await store.close()  # إغلاق نظيف


def _build_arg_parser() -> argparse.ArgumentParser:  # بناء خيارات سطر الأوامر (CLI) بوضوح وتوثيق كامل
    """Build the CLI argument parser for seeding the Nahdi Qdrant knowledge base."""  # وصف الدالة
    parser = argparse.ArgumentParser(  # إعداد محلّل الأوامر
        description="Seed Qdrant with Nahdi Pharmacies KSA knowledge base files (JSON/PDF/DOCX/CSV/MD/TXT).",
    )  # نهاية التوصيف
    parser.add_argument(  # مسار ملف واحد أو مجلد كامل (الافتراضي data/nahdi_knowledge_base.json)
        "--path",
        type=Path,
        default=_DEFAULT_KB_PATH,
        help=f"Path to a supported KB file or directory (default: {_DEFAULT_KB_PATH}).",
    )
    parser.add_argument(  # خيار مسح المجموعة قبل إعادة الفهرسة
        "--reset",
        action="store_true",
        help="Delete and recreate the Qdrant collection before indexing.",
    )
    parser.add_argument(  # حجم الدفعة في كل استدعاء upsert
        "--batch-size",
        type=int,
        default=_DEFAULT_BATCH_SIZE,
        help=f"Chunks per embedding/upsert batch (default: {_DEFAULT_BATCH_SIZE}, max: {_MAX_BATCH_SIZE}).",
    )
    parser.add_argument(  # خيار فحص وتقطيع الملفات بدون الكتابة في Qdrant
        "--dry-run",
        action="store_true",
        help="Validate and chunk input files without writing vectors to Qdrant.",
    )
    parser.add_argument(  # التصنيف الافتراضي عند غيابه داخل الملف
        "--category",
        type=str,
        default="general",
        help="Default category for files/items without an explicit category.",
    )
    parser.add_argument(  # اللغة الافتراضية عند غيابها داخل الملف
        "--language",
        type=str,
        default="bilingual",
        help="Default language tag (e.g., ar, en, bilingual).",
    )
    return parser  # إرجاع المحلّل الجاهز


def main(argv: Sequence[str] | None = None) -> int:  # نقطة الدخول الرئيسية للـ CLI مع أكواد خروج قياسية للـ Docker وCI/CD
    """Parse CLI arguments, execute async KB seeding, and return a POSIX exit code."""  # وصف الدالة
    args = _build_arg_parser().parse_args(argv)  # قراءة معاملات سطر الأوامر
    try:  # تشغيل الدالة غير المتزامنة والتقاط أي خطأ بأكواد خروج واضحة
        asyncio.run(  # تنفيذ الفهرسة
            seed_nahdi_knowledge_base(
                args.path,
                reset_collection=bool(args.reset),
                batch_size=int(args.batch_size),
                dry_run=bool(args.dry_run),
                default_category=str(args.category),
                default_language=str(args.language),
            )
        )  # اكتمال الفهرسة
        return 0  # كود نجاح قياسي
    except KeyboardInterrupt:  # خروج نظيف عند ضغط Ctrl+C
        logger.warning("nahdi_kb_seed_interrupted_by_user")  # تسجيل المقاطعة
        return 130  # كود خروج SIGINT القياسي
    except (FileNotFoundError, ValueError) as exc:  # أخطاء مسار أو صيغة واضحة للمستخدم
        logger.error("nahdi_kb_seed_input_error", error=str(exc))  # تسجيل السبب بوضوح
        return 1  # كود فشل قياسي
    except Exception as exc:  # أي عطل شبكة أو Qdrant غير متوقع
        logger.error("nahdi_kb_seed_failed", error_type=exc.__class__.__name__, error=str(exc))  # تسجيل العطل
        return 1  # كود فشل قياسي


if __name__ == "__main__":  # تشغيل السكريبت وإرجاع كود الخروج الحقيقي لنظام التشغيل أو Docker
    raise SystemExit(main())  # إنهاء العملية بكود الخروج القياسي
