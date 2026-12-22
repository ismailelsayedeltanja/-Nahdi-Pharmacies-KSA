from __future__ import annotations  # تفعيل التقييم المؤجل لأنواع البيانات لضمان التوافق مع بايثون 3.11+

"""Knowledge Base Ingestion & Real-Time Streaming Embedding endpoints."""  # مسارات تغذية قاعدة المعرفة وبث تقدم الفهرسة الحقيقي

import asyncio  # ترحيل عمليات تحليل وتقطيع الملفات الثقيلة لـ Thread منفصل لمنع تجميد السيرفر
import json  # ترميز أحداث التقدم الحقيقية بصيغة NDJSON لإرسالها لحظياً للواجهة
import logging  # تسجيل أحداث الفهرسة والأخطاء وعمليات الإدارة في الإنتاج
import math  # حساب حجم دفعات الـ Embedding بدقة لضمان تحديثات تقدم سلسة وحقيقية
import os  # قراءة مفتاح الحماية ADMIN_API_KEY من متغيرات البيئة
import secrets  # مقارنة مفاتيح الـ API بزمن ثابت لمنع هجمات التوقيت
import time  # قياس زمن كل مرحلة من مراحل الفهرسة بالمللي ثانية
from collections.abc import AsyncIterator  # تحديد نوع المولد غير المتزامن لبث أحداث التقدم
from pathlib import Path  # تنظيف اسم الملف واستخراج الامتداد بأمان لمنع Path Traversal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile, status  # مكونات FastAPI الأساسية
from fastapi.responses import StreamingResponse  # بث استجابة متدفقة لحظية (NDJSON) لتقدم الـ Embedding الحقيقي

from app.api.dependencies import ServiceContainer, get_container  # حقن حاوية الخدمات للوصول لمخزن Qdrant
from app.core.config import get_settings  # قراءة إعدادات المشروع واسم المجموعة النشطة في Qdrant
from app.rag.chunker import build_chunks_from_document, parse_uploaded_file_to_chunks  # استخراج النصوص وتقطيعها إلى Chunks
from app.schemas.ingest import CollectionStatsResponse, IngestResponse, IngestTextRequest  # نماذج Pydantic للمدخلات والمخرجات

logger = logging.getLogger(__name__)  # إنشاء مسجل أحداث مخصص لمسارات الفهرسة

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".json", ".csv", ".md", ".txt"})  # الامتدادات المسموح بفهرستها
MAX_UPLOAD_SIZE_BYTES: int = 20 * 1024 * 1024  # سقف حجم الملف (20MB) لمنع استنزاف الذاكرة
READ_CHUNK_SIZE_BYTES: int = 1024 * 1024  # حجم دفعة القراءة المتدفقة للملف (1MB)
MAX_EMBED_BATCH_SIZE: int = 16  # حجم دفعة الـ Embedding القصوى لتقليل ذروة الرام وتحديث التقدم لحظياً

router = APIRouter(prefix="/ingest", tags=["Knowledge Base Ingestion"])  # تعريف راوتر مسارات الفهرسة وإدارة Qdrant


async def _verify_ingestion_access(  # دالة حماية اختيارية تتفعل تلقائياً عند ضبط ADMIN_API_KEY في .env
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),  # استلام مفتاح الحماية من الـ HTTP Header
) -> None:  # تسمح بالمرور أو ترفض بـ 401
    """Enforce X-API-Key when ADMIN_API_KEY is configured in environment."""
    expected_key = os.getenv("ADMIN_API_KEY") or getattr(get_settings(), "admin_api_key", None)  # قراءة المفتاح المتوقع
    if not expected_key:  # السماح المؤقت في التطوير لعدم كسر التوافق قبل تفعيل المفتاح
        logger.warning("ADMIN_API_KEY is not set; ingestion/admin endpoint running without auth.")  # تحذير أمني في اللوج
        return  # متابعة التنفيذ
    if not x_api_key or not secrets.compare_digest(x_api_key, expected_key):  # مقارنة آمنة بزمن ثابت
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing X-API-Key.")  # رفض الطلب غير المصرح


async def _read_upload_safely(file: UploadFile) -> bytes:  # قراءة متدفقة للملف مع سقف 20MB وإغلاق مضمون
    """Stream-read an uploaded file while enforcing MAX_UPLOAD_SIZE_BYTES."""
    buffer = bytearray()  # مخزن مؤقت مرن لتجميع دفعات البايتات
    try:  # ضمان إغلاق الملف في جميع الحالات
        while chunk := await file.read(READ_CHUNK_SIZE_BYTES):  # قراءة 1MB في كل دورة
            buffer.extend(chunk)  # إضافة الدفعة للمخزن
            if len(buffer) > MAX_UPLOAD_SIZE_BYTES:  # التحقق من عدم تجاوز سقف الحجم
                raise HTTPException(  # إيقاف القراءة فوراً عند تجاوز 20MB
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,  # كود 413
                    detail=f"File exceeds maximum allowed size of {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB.",  # رسالة الحد الأقصى
                )
    finally:  # تُنفّذ دائماً لمنع تسريب مؤشرات الملفات
        await file.close()  # إغلاق الملف المؤقت
    return bytes(buffer)  # إرجاع البايتات النهائية


async def _validate_and_read_file(file: UploadFile) -> tuple[str, bytes]:  # دالة موحدة لفحص الامتداد والحجم وتوقيع PDF قبل المعالجة
    """Sanitize filename, validate extension/size/PDF signature, and return raw bytes."""
    safe_filename = Path(file.filename or "uploaded_doc.txt").name  # تنظيف الاسم من أي مسارات خبيثة
    extension = Path(safe_filename).suffix.lower()  # استخراج الامتداد بحروف صغيرة
    if extension not in ALLOWED_EXTENSIONS:  # رفض الصيغ غير المدعومة مبكراً قبل القراءة
        await file.close()  # إغلاق الملف فوراً
        raise HTTPException(  # رد 415
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,  # نوع وسائط غير مدعوم
            detail=f"Unsupported file type '{extension}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",  # الصيغ المسموحة
        )
    raw_bytes = await _read_upload_safely(file)  # قراءة آمنة للملف بسقف 20MB
    if not raw_bytes:  # رفض الملف الفارغ
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")  # رد 400
    if extension == ".pdf" and not raw_bytes.lstrip().startswith(b"%PDF-"):  # فحص التوقيع الثنائي لملفات PDF
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid PDF header: file is not a valid PDF.")  # رفض PDF تالف
    return safe_filename, raw_bytes  # إرجاع الاسم الآمن والبايتات المقروءة


def _ndjson_line(payload: dict) -> bytes:  # تحويل قاموس حدث التقدم إلى سطر NDJSON صالح للبث اللحظي
    """Serialize a progress event dictionary to a newline-delimited JSON line."""
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")  # ترميز UTF-8 مع سطر جديد فاصل


@router.post(  # مسار فهرسة النصوص الخام مباشرة (متوافق مع النسخة السابقة)
    "/text",  # /api/v1/ingest/text
    response_model=IngestResponse,  # نموذج الرد الموحد
    summary="Index raw text into Qdrant",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة عند تفعيله
)
async def ingest_raw_text(  # معالجة إدخال النص الخام
    payload: IngestTextRequest,  # حمولة النص المفحوصة عبر Pydantic
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> IngestResponse:  # نوع الرد
    """Chunk, embed (dense + sparse), and upsert a text document into Qdrant."""
    started_at = time.perf_counter()  # تسجيل وقت البداية
    chunks = await asyncio.to_thread(  # تشغيل التقطيع في Thread منفصل لعدم تجميد الـ Event Loop
        build_chunks_from_document,  # دالة التقطيع
        title=payload.title,  # عنوان المستند
        content=payload.content,  # المحتوى النصي
        category=payload.category,  # التصنيف
        language=payload.language,  # اللغة
        metadata=payload.metadata,  # البيانات الوصفية
    )
    if not chunks:  # رفض النص الذي لم ينتج أي قطع صالحة
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="No indexable text chunks extracted.")
    indexed = await container.qdrant_store.upsert_document_chunks(chunks)  # توليد الـ Embeddings والرفع إلى Qdrant
    elapsed_ms = (time.perf_counter() - started_at) * 1000  # حساب زمن العملية
    collection_name = get_settings().qdrant_collection_name  # اسم المجموعة النشطة
    logger.info("Indexed raw text '%s' -> %d chunks in %.1f ms", payload.title, indexed, elapsed_ms)  # تسجيل النجاح
    return IngestResponse(collection_name=collection_name, documents_processed=1, chunks_indexed=indexed)  # إرجاع الملخص


@router.post(  # المسار التقليدي لرفع الملفات دفعة واحدة (محفوظ بالكامل للتوافق مع run_all.ps1 والـ API)
    "/file",  # /api/v1/ingest/file
    response_model=IngestResponse,  # نموذج الرد الموحد
    summary="Upload PDF/DOCX/JSON/CSV/MD/TXT to Qdrant",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة
)
async def ingest_uploaded_file(  # معالجة رفع وفهرسة ملف دفعة واحدة
    file: UploadFile = File(...),  # الملف المرفوع
    category: str = Form(default="general"),  # التصنيف
    language: str = Form(default="ar"),  # اللغة
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> IngestResponse:  # نوع الرد
    """Parse an uploaded Nahdi catalog or policy document and index it into Qdrant."""
    started_at = time.perf_counter()  # تسجيل وقت البداية
    safe_filename, raw_bytes = await _validate_and_read_file(file)  # التحقق من الملف وقراءته بأمان
    try:  # تشغيل الاستخراج والتقطيع في Thread منفصل
        chunks = await asyncio.to_thread(  # منع تجميد السيرفر
            parse_uploaded_file_to_chunks,  # دالة الاستخراج والتقطيع
            filename=safe_filename,  # الاسم الآمن
            raw_bytes=raw_bytes,  # بايتات الملف
            category=category,  # التصنيف
            language=language,  # اللغة
        )
    except ValueError as exc:  # تحويل أخطاء الصيغة لرد 400 واضح
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not chunks:  # تنبيه عند غياب النص القابل للاستخراج
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"No text extracted from '{safe_filename}'.")
    indexed = await container.qdrant_store.upsert_document_chunks(chunks)  # توليد المتجهات ورفعها لـ Qdrant
    elapsed_ms = (time.perf_counter() - started_at) * 1000  # حساب زمن العملية
    collection_name = get_settings().qdrant_collection_name  # اسم المجموعة النشطة
    logger.info("Indexed file '%s' (%d bytes) -> %d chunks in %.1f ms", safe_filename, len(raw_bytes), indexed, elapsed_ms)
    return IngestResponse(collection_name=collection_name, documents_processed=1, chunks_indexed=indexed)  # إرجاع الملخص


@router.post(  # المسار الحديث الجديد لبث التقدم الحقيقي (0% -> 100%) لحظياً أثناء الـ Chunking والـ Embedding والـ Upsert
    "/file/stream",  # /api/v1/ingest/file/stream
    summary="Stream real-time chunking, embedding, and Qdrant indexing progress (NDJSON)",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة
)
async def ingest_uploaded_file_stream(  # معالجة رفع الملف مع بث كل دفعة Embedding حقيقية للواجهة
    file: UploadFile = File(...),  # الملف المرفوع
    category: str = Form(default="general"),  # التصنيف
    language: str = Form(default="ar"),  # اللغة
    container: ServiceContainer = Depends(get_container),  # حقن حاوية الخدمات
) -> StreamingResponse:  # استجابة متدفقة بنوع NDJSON
    """Validate file, then stream genuine stage and batch embedding progress up to 100%."""
    safe_filename, raw_bytes = await _validate_and_read_file(file)  # التحقق المبكر لإرجاع HTTP 400/413/415 قبل بدء البث
    collection_name = get_settings().qdrant_collection_name  # قراءة اسم المجموعة النشطة

    async def _progress_stream() -> AsyncIterator[bytes]:  # مولد غير متزامن يبث كل خطوة حقيقية فور اكتمالها
        started_at = time.perf_counter()  # تسجيل وقت البداية الكلي للعملية
        yield _ndjson_line({  # الحدث 1 (10%): تأكيد استلام الملف والتحقق من سلامته وبدء استخراج النص
            "stage": "parsing",  # اسم المرحلة الحالية
            "percent": 10,  # نسبة حقيقية بعد اكتمال الرفع والتحقق
            "filename": safe_filename,  # اسم الملف
            "processed_chunks": 0,  # القطع المنجزة حتى الآن
            "total_chunks": 0,  # سيتم تحديد الإجمالي بعد التقطيع
            "indexed_chunks": 0,  # المتجهات المخزنة حتى الآن
            "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي
        })

        try:  # استخراج النص وتقطيعه فعلياً في Thread منفصل
            chunks = await asyncio.to_thread(  # تشغيل التقطيع بدون تجميد السيرفر
                parse_uploaded_file_to_chunks,  # دالة تحليل الملف وتقطيعه
                filename=safe_filename,  # اسم الملف النظيف
                raw_bytes=raw_bytes,  # محتوى الملف بالبايت
                category=category,  # التصنيف
                language=language,  # اللغة
            )
        except Exception as exc:  # إرسال حدث خطأ منظم إذا فشل تحليل الملف
            yield _ndjson_line({"stage": "error", "percent": 0, "filename": safe_filename, "detail": str(exc)})
            return  # إنهاء البث بعد الخطأ

        total_chunks = len(chunks)  # العدد الحقيقي الدقيق للقطع المستخرجة من الملف
        if total_chunks == 0:  # تنبيه واضح عند رفع ملف PDF صوري بلا نص
            yield _ndjson_line({  # بث رسالة الخطأ للواجهة
                "stage": "error",  # حالة خطأ
                "percent": 0,  # تصفير النسبة
                "filename": safe_filename,  # اسم الملف
                "detail": f"No extractable text found in '{safe_filename}'. If scanned PDF, OCR is required.",  # سبب واضح
            })
            return  # إنهاء البث

        yield _ndjson_line({  # الحدث 2 (25%): اكتمال الاستخراج والتقطيع ومعرفة عدد القطع الحقيقي قبل الـ Embedding
            "stage": "chunked",  # اكتمال التقطيع وبدء مرحلة المتجهات
            "percent": 25,  # نسبة حقيقية لنهاية مرحلة التقطيع
            "filename": safe_filename,  # اسم الملف
            "processed_chunks": 0,  # لم يبدأ الـ Embedding بعد
            "total_chunks": total_chunks,  # إجمالي القطع المطلوب تحويلها لمتجهات
            "indexed_chunks": 0,  # المتجهات المخزنة حتى الآن
            "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي
        })

        batch_size = max(1, min(MAX_EMBED_BATCH_SIZE, math.ceil(total_chunks / 8)))  # اختيار حجم دفعة ذكي لتحديث سلس وحقيقي
        processed_chunks = 0  # عداد القطع التي تم عمل Embedding لها فعلياً
        total_indexed = 0  # عداد المتجهات المؤكد تخزينها في Qdrant

        try:  # تنفيذ الـ Embedding والرفع على دفعات حقيقية وبث التقدم بعد كل دفعة
            for start in range(0, total_chunks, batch_size):  # المرور على القطع دفعة تلو الأخرى
                batch = chunks[start : start + batch_size]  # شريحة القطع للدفعة الحالية
                indexed = await container.qdrant_store.upsert_document_chunks(batch)  # توليد Embeddings (Dense+Sparse) ورفعها لـ Qdrant
                processed_chunks += len(batch)  # تحديث عدد القطع المعالجة فعلياً
                total_indexed += indexed  # تحديث عدد النقاط المخزنة فعلياً
                pct = 25 + int((processed_chunks / total_chunks) * 73)  # حساب النسبة الحقيقية بين 26% و98%
                yield _ndjson_line({  # بث التحديث اللحظي للواجهة بعد اكتمال الدفعة فعلياً
                    "stage": "embedding",  # مرحلة توليد المتجهات والتخزين
                    "percent": min(pct, 98),  # إبقاء 100% حصراً لحدث الاكتمال النهائي
                    "filename": safe_filename,  # اسم الملف
                    "processed_chunks": processed_chunks,  # عدد القطع المنجزة فعلياً
                    "total_chunks": total_chunks,  # إجمالي القطع
                    "indexed_chunks": total_indexed,  # إجمالي المتجهات المخزنة
                    "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي
                })
        except Exception as exc:  # التقاط أي خطأ من Qdrant أو نموذج FastEmbed وإبلاغ الواجهة فوراً
            logger.exception("Streaming ingestion failed for '%s'", safe_filename)  # تسجيل الاستثناء الكامل في لوج السيرفر
            yield _ndjson_line({"stage": "error", "percent": 0, "filename": safe_filename, "detail": str(exc)})  # إرسال الخطأ للواجهة
            return  # إنهاء البث

        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن الكلي النهائي بالمللي ثانية
        logger.info("Stream-indexed '%s' -> %d/%d chunks in %.1f ms", safe_filename, total_indexed, total_chunks, elapsed_ms)  # تسجيل النجاح
        yield _ndjson_line({  # الحدث النهائي (100%): تأكيد اكتمال الـ Embedding والفهرسة في Qdrant بالكامل
            "stage": "done",  # مرحلة الاكتمال
            "percent": 100,  # وصول حقيقي إلى 100%
            "filename": safe_filename,  # اسم الملف
            "collection_name": collection_name,  # اسم مجموعة Qdrant
            "processed_chunks": total_chunks,  # جميع القطع منجزة
            "total_chunks": total_chunks,  # إجمالي القطع
            "indexed_chunks": total_indexed,  # إجمالي المتجهات المفهرسة
            "elapsed_ms": elapsed_ms,  # الزمن الإجمالي المستغرق
        })

    return StreamingResponse(  # إرجاع استجابة البث المتدفق مع تعطيل التخزين المؤقت للبروكسي
        _progress_stream(),  # المولد غير المتزامن للأحداث
        media_type="application/x-ndjson",  # صيغة JSON المفصول بسطور لقراءة فورية سطراً بسطر
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},  # منع Nginx/Proxy من تجميع السطور وتأخير التقدم
    )


@router.get("/stats", response_model=CollectionStatsResponse, summary="Inspect Qdrant collection stats")  # إحصائيات Qdrant
async def get_qdrant_stats(container: ServiceContainer = Depends(get_container)) -> CollectionStatsResponse:  # جلب الإحصائيات
    """Return total indexed vectors and collection status."""
    return await container.qdrant_store.get_collection_stats()  # استدعاء إحصائيات المجموعة


@router.delete(  # إعادة تهيئة قاعدة المعرفة بالكامل
    "/collection",  # /api/v1/ingest/collection
    summary="Reset Qdrant collection (admin)",  # عملية إدارية حساسة
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة
)
async def reset_qdrant_collection(container: ServiceContainer = Depends(get_container)) -> dict:  # مسح وإعادة بناء المجموعة
    """Delete and recreate the Qdrant collection."""
    collection_name = get_settings().qdrant_collection_name  # اسم المجموعة النشطة
    logger.warning("Admin requested full reset of Qdrant collection '%s'.", collection_name)  # تسجيل تحذير أمني
    await container.qdrant_store.delete_collection()  # حذف المجموعة القديمة
    await container.qdrant_store.ensure_collection_exists()  # إعادة إنشائها فارغة بنفس إعدادات المتجهات
    return {"status": "recreated", "collection_name": collection_name}  # إرجاع تأكيد إعادة التهيئة