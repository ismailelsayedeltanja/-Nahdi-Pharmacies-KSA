from __future__ import annotations  # تفعيل التقييم المؤجل للأنواع لضمان التوافق الكامل مع بايثون 3.11+

"""Knowledge Base Ingestion & Qdrant Collection Management endpoints."""  # مسارات تغذية قاعدة المعرفة وإدارة Qdrant

import asyncio  # تشغيل عمليات قراءة وتقطيع الملفات الثقيلة في Thread منفصل لمنع تجميد السيرفر
import logging  # تسجيل أحداث الفهرسة والتحذيرات الأمنية وزمن المعالجة في الإنتاج
import os  # قراءة مفتاح الحماية ADMIN_API_KEY من متغيرات البيئة عند تفعيله
import secrets  # مقارنة مفاتيح الحماية بزمن ثابت (Constant-Time) لمنع هجمات التوقيت
import time  # قياس زمن الفهرسة بالمللي ثانية لمراقبة الأداء
from pathlib import Path  # تنظيف اسم الملف واستخراج الامتداد بأمان ومنع Path Traversal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile, status  # مكونات FastAPI الأساسية

from app.api.dependencies import ServiceContainer, get_container  # حقن حاوية الخدمات للوصول لمخزن Qdrant
from app.core.config import get_settings  # قراءة إعدادات المشروع واسم الـ Collection النشط
from app.rag.chunker import build_chunks_from_document, parse_uploaded_file_to_chunks  # استخراج وتقطيع النصوص والملفات
from app.schemas.ingest import CollectionStatsResponse, IngestResponse, IngestTextRequest  # نماذج Pydantic للمدخلات والمخرجات

logger = logging.getLogger(__name__)  # إنشاء مسجل أحداث مخصص لهذا الملف

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".json", ".csv", ".md", ".txt"})  # الامتدادات المسموحة للرفع
MAX_UPLOAD_SIZE_BYTES: int = 20 * 1024 * 1024  # سقف حجم الملف (20MB) للحماية من استنزاف الذاكرة OOM
READ_CHUNK_SIZE_BYTES: int = 1024 * 1024  # قراءة الملف على دفعات 1MB بدلاً من تحميله دفعة واحدة

router = APIRouter(prefix="/ingest", tags=["Knowledge Base Ingestion"])  # راوتر مسارات الفهرسة وإدارة Qdrant


async def _verify_ingestion_access(  # دالة حماية اختيارية تعمل تلقائياً بمجرد ضبط ADMIN_API_KEY
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),  # استلام مفتاح الإدارة من الـ Header
) -> None:  # تسمح بالمرور أو ترفض بـ 401
    """Enforce X-API-Key when ADMIN_API_KEY is configured in environment."""
    expected_key = os.getenv("ADMIN_API_KEY") or getattr(get_settings(), "admin_api_key", None)  # قراءة المفتاح المتوقع
    if not expected_key:  # السماح المؤقت في التطوير لعدم كسر التوافق قبل ضبط المفتاح
        logger.warning("ADMIN_API_KEY is not set; ingestion/admin endpoint running without auth.")  # تحذير أمني في اللوج
        return  # متابعة التنفيذ
    if not x_api_key or not secrets.compare_digest(x_api_key, expected_key):  # مقارنة آمنة للمفتاح
        raise HTTPException(  # رفض الطلب غير المصرح به
            status_code=status.HTTP_401_UNAUTHORIZED,  # كود 401
            detail="Invalid or missing X-API-Key for knowledge base administration.",  # رسالة خطأ واضحة
        )


async def _read_upload_safely(file: UploadFile) -> bytes:  # قراءة متدفقة للملف مع سقف حجم وإغلاق مضمون
    """Stream-read an uploaded file while enforcing MAX_UPLOAD_SIZE_BYTES."""
    buffer = bytearray()  # مخزن مؤقت لتجميع الدفعات بكفاءة
    try:  # ضمان إغلاق الملف في جميع الحالات
        while chunk := await file.read(READ_CHUNK_SIZE_BYTES):  # قراءة دفعة 1MB في كل دورة
            buffer.extend(chunk)  # إضافة الدفعة للمخزن
            if len(buffer) > MAX_UPLOAD_SIZE_BYTES:  # التحقق من عدم تجاوز الحد الأقصى 20MB
                raise HTTPException(  # إيقاف القراءة فوراً عند تجاوز الحجم
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,  # كود 413
                    detail=f"File exceeds maximum allowed size of {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB.",  # تفاصيل السقف
                )
    finally:  # تُنفّذ دائماً حتى عند حدوث خطأ لمنع تسريب File Descriptors
        await file.close()  # إغلاق الملف المؤقت
    return bytes(buffer)  # إرجاع البايتات النهائية


@router.post(  # مسار فهرسة النصوص الخام مباشرة
    "/text",  # /api/v1/ingest/text
    response_model=IngestResponse,  # شكل الرد الموحد
    summary="Index raw text into Qdrant",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # ربط حماية الإدارة
)
async def ingest_raw_text(  # معالجة إدخال النص الخام
    payload: IngestTextRequest,  # البيانات المفحوصة عبر Pydantic
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> IngestResponse:  # نوع الرد
    """Chunk, embed (dense + sparse), and upsert a text document into Qdrant."""
    started_at = time.perf_counter()  # تسجيل وقت البداية
    chunks = await asyncio.to_thread(  # تشغيل التقطيع في Thread منفصل لعدم تجميد الـ Event Loop
        build_chunks_from_document,  # دالة التقطيع
        title=payload.title,  # عنوان المستند
        content=payload.content,  # النص الخام
        category=payload.category,  # التصنيف للفلترة
        language=payload.language,  # لغة النص
        metadata=payload.metadata,  # بيانات وصفية إضافية
    )
    if not chunks:  # التحقق من استخراج قطع فعلية
        raise HTTPException(  # رفض النص الفارغ
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,  # كود 422
            detail="No indexable text chunks could be extracted from the provided content.",  # سبب الرفض
        )
    indexed = await container.qdrant_store.upsert_document_chunks(chunks)  # توليد المتجهات وحفظها في Qdrant
    elapsed_ms = (time.perf_counter() - started_at) * 1000  # حساب زمن المعالجة
    collection_name = get_settings().qdrant_collection_name  # اسم الـ Collection النشط
    logger.info("Indexed raw text '%s' -> %d chunks in %.1f ms", payload.title, indexed, elapsed_ms)  # تسجيل النجاح
    return IngestResponse(  # إرجاع ملخص الفهرسة
        collection_name=collection_name,  # اسم المجموعة
        documents_processed=1,  # عدد المستندات
        chunks_indexed=indexed,  # عدد القطع المفهرسة
    )


@router.post(  # مسار رفع وفهرسة الملفات (PDF / DOCX / JSON / CSV / MD / TXT)
    "/file",  # /api/v1/ingest/file
    response_model=IngestResponse,  # شكل الرد الموحد
    summary="Upload PDF/DOCX/JSON/CSV/MD/TXT to Qdrant",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # ربط حماية الإدارة
)
async def ingest_uploaded_file(  # معالجة رفع وفهرسة الملف
    file: UploadFile = File(...),  # الملف المرفوع
    category: str = Form(default="general"),  # التصنيف الافتراضي
    language: str = Form(default="ar"),  # اللغة الافتراضية
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> IngestResponse:  # نوع الرد
    """Parse an uploaded Nahdi catalog or policy document and index it into Qdrant."""
    started_at = time.perf_counter()  # تسجيل وقت البداية
    safe_filename = Path(file.filename or "uploaded_doc.txt").name  # تنظيف اسم الملف من أي مسارات خبيثة
    extension = Path(safe_filename).suffix.lower()  # استخراج الامتداد بحروف صغيرة

    if extension not in ALLOWED_EXTENSIONS:  # رفض الامتداد غير المدعوم مبكراً
        await file.close()  # إغلاق الملف فوراً
        raise HTTPException(  # رد 415
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,  # نوع وسائط غير مدعوم
            detail=f"Unsupported file type '{extension}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",  # الصيغ المسموحة
        )

    raw_bytes = await _read_upload_safely(file)  # قراءة آمنة للملف بسقف 20MB
    if not raw_bytes:  # رفض الملف الفارغ
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")  # رد 400

    if extension == ".pdf" and not raw_bytes.lstrip().startswith(b"%PDF-"):  # فحص التوقيع الثنائي لملفات PDF
        raise HTTPException(  # رفض الملف التالف أو المزيف
            status_code=status.HTTP_400_BAD_REQUEST,  # كود 400
            detail="Invalid PDF header: uploaded file does not appear to be a valid PDF document.",  # رسالة واضحة
        )

    try:  # تشغيل التحليل والتقطيع في Thread منفصل مع التقاط أخطاء التنسيق
        chunks = await asyncio.to_thread(  # منع تجميد الـ API أثناء معالجة الملفات الكبيرة
            parse_uploaded_file_to_chunks,  # دالة استخراج النصوص وتقطيعها
            filename=safe_filename,  # الاسم النظيف للملف
            raw_bytes=raw_bytes,  # محتوى الملف بالبايت
            category=category,  # التصنيف
            language=language,  # اللغة
        )
    except ValueError as exc:  # تحويل أخطاء الصيغة لرد 400 مفهوم بدلاً من 500
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not chunks:  # تنبيه واضح عند رفع PDF صوري (Scanned) بلا نص قابل للاستخراج
        raise HTTPException(  # كود 422
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,  # غير قابل للمعالجة
            detail=f"No text could be extracted from '{safe_filename}'. If this is a scanned PDF, OCR is required.",  # تنبيه OCR
        )

    indexed = await container.qdrant_store.upsert_document_chunks(chunks)  # توليد المتجهات ورفعها إلى Qdrant
    elapsed_ms = (time.perf_counter() - started_at) * 1000  # حساب زمن العملية بالمللي ثانية
    collection_name = get_settings().qdrant_collection_name  # قراءة اسم المجموعة
    logger.info(  # تسجيل تفاصيل الفهرسة للمراقبة
        "Indexed file '%s' (%d bytes) -> %d chunks in %.1f ms",
        safe_filename,
        len(raw_bytes),
        indexed,
        elapsed_ms,
    )
    return IngestResponse(  # إرجاع ملخص العملية
        collection_name=collection_name,  # اسم المجموعة
        documents_processed=1,  # عدد الملفات
        chunks_indexed=indexed,  # عدد المتجهات المدرجة
    )


@router.get("/stats", response_model=CollectionStatsResponse, summary="Inspect Qdrant collection stats")  # إحصائيات Qdrant
async def get_qdrant_stats(  # جلب عدد المتجهات وحالة الفهرس
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> CollectionStatsResponse:  # نوع الرد
    """Return total indexed vectors and collection status."""
    return await container.qdrant_store.get_collection_stats()  # استدعاء إحصائيات المجموعة


@router.delete(  # إعادة تهيئة قاعدة المعرفة بالكامل
    "/collection",  # /api/v1/ingest/collection
    summary="Reset Qdrant collection (admin)",  # عملية إدارية حساسة
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة
)
async def reset_qdrant_collection(  # مسح وإعادة إنشاء الـ Collection
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> dict:  # قاموس تأكيد
    """Delete and recreate the Qdrant collection."""
    collection_name = get_settings().qdrant_collection_name  # اسم المجموعة
    logger.warning("Admin requested full reset of Qdrant collection '%s'.", collection_name)  # تسجيل تحذير أمني
    await container.qdrant_store.delete_collection()  # حذف المجموعة القديمة
    await container.qdrant_store.ensure_collection_exists()  # إعادة إنشائها فارغة بنفس الإعدادات
    return {"status": "recreated", "collection_name": collection_name}  # تأكيد إعادة التهيئة