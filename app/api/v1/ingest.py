"""Knowledge Base Ingestion & Qdrant Collection Management endpoints."""  # وصف الوحدة المسؤولة عن تغذية قاعدة المعرفة وإدارة Qdrant

import asyncio  # لتشغيل مهام التقطيع وقراءة الملفات الثقيلة في Thread منفصل بدون تجميد السيرفر
import logging  # لتسجيل أحداث الفهرسة والأخطاء وعمليات الحذف للمراقبة في البرودكشن
import os  # لقراءة مفتاح حماية الإدارة ADMIN_API_KEY من متغيرات البيئة عند تفعيله
import secrets  # لمقارنة مفاتيح الـ API بطريقة آمنة ضد هجمات التوقيت (Timing Attacks)
import time  # لحساب زمن معالجة وفهرسة كل ملف بالمللي ثانية (Latency Tracking)
from pathlib import Path  # لتنظيف اسم الملف واستخراج الامتداد بأمان ومنع ثغرة Path Traversal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile, status  # استيراد مكونات FastAPI لبناء المسارات والملفات والحماية

from app.api.dependencies import ServiceContainer, get_container  # استيراد حاوية الخدمات (Dependency Injection) للوصول لـ Qdrant
from app.core.config import get_settings  # استيراد إعدادات المشروع مثل اسم الـ Collection في Qdrant
from app.rag.chunker import build_chunks_from_document, parse_uploaded_file_to_chunks  # دوال استخراج النصوص وتقطيعها إلى Chunks جاهزة للـ Embedding
from app.schemas.ingest import CollectionStatsResponse, IngestResponse, IngestTextRequest  # نماذج Pydantic للتحقق من المدخلات والمخرجات

logger = logging.getLogger(__name__)  # إنشاء مسجل أحداث (Logger) مخصص لهذا الملف لتتبع عمليات الفهرسة

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".json", ".csv", ".md", ".txt"})  # قائمة الامتدادات المسموح برفعها لقاعدة المعرفة
MAX_UPLOAD_SIZE_BYTES: int = 20 * 1024 * 1024  # سقف حجم الملف المرفوع (20 ميجابايت) لمنع استنزاف الرام وهجمات DoS
READ_CHUNK_SIZE_BYTES: int = 1024 * 1024  # قراءة الملف على دفعات (1 ميجابايت لكل دفعة) بدل تحميله دفعة واحدة بالذاكرة

router = APIRouter(prefix="/ingest", tags=["Knowledge Base Ingestion"])  # تعريف الراوتر الفرعي لمسارات الفهرسة وتجميعها في Swagger


async def _verify_ingestion_access(  # دالة حماية (Dependency) لتأمين عمليات الكتابة والحذف في قاعدة المعرفة
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),  # استلام مفتاح الحماية من الـ HTTP Header اختيارياً
) -> None:  # لا ترجع قيمة، فقط تسمح بالمرور أو ترفض الطلب برمز 401
    """Enforce X-API-Key when ADMIN_API_KEY is configured in environment."""  # حماية مرنة لا تكسر التطوير وتعمل بصرامة في البرودكشن
    expected_key = os.getenv("ADMIN_API_KEY") or getattr(get_settings(), "admin_api_key", None)  # قراءة المفتاح السري من البيئة أو الإعدادات
    if not expected_key:  # إذا لم يتم ضبط المفتاح بعد في بيئة التطوير
        logger.warning("ADMIN_API_KEY is not set; ingestion/admin endpoint running without auth.")  # تحذير في اللوج بضرورة ضبط المفتاح قبل الإطلاق
        return  # السماح بالمرور مؤقتاً لعدم كسر التوافق مع Streamlit الحالي
    if not x_api_key or not secrets.compare_digest(x_api_key, expected_key):  # مقارنة آمنة للمفتاح لمنع هجمات التوقيت
        raise HTTPException(  # رفض الطلب عند غياب المفتاح أو عدم تطابقه
            status_code=status.HTTP_401_UNAUTHORIZED,  # كود 401 غير مصرح له
            detail="Invalid or missing X-API-Key for knowledge base administration.",  # رسالة خطأ واضحة بدون تسريب المفتاح المتوقع
        )  # نهاية إرجاع خطأ الصلاحية


async def _read_upload_safely(file: UploadFile) -> bytes:  # دالة مساعدة لقراءة الملف المرفوع بأمان مع سقف حجم وإغلاق مضمون
    """Stream-read an uploaded file while enforcing MAX_UPLOAD_SIZE_BYTES."""  # منع استهلاك الرام عند رفع ملفات ضخمة
    buffer = bytearray()  # مخزن مؤقت مرن لتجميع دفعات البايتات بكفاءة ذاكرة عالية
    try:  # بدء كتلة محمية لضمان إغلاق الملف في كل الحالات
        while chunk := await file.read(READ_CHUNK_SIZE_BYTES):  # قراءة الملف تدريجياً بمقدار 1 ميجابايت في كل دورة
            buffer.extend(chunk)  # إضافة الدفعة المقروءة للمخزن المؤقت
            if len(buffer) > MAX_UPLOAD_SIZE_BYTES:  # فحص تجاوز الحد الأقصى المسموح به للحجم
                raise HTTPException(  # إيقاف القراءة فوراً قبل امتلاء الرام
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,  # كود 413 حجم الملف أكبر من المسموح
                    detail=f"File exceeds maximum allowed size of {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB.",  # رسالة توضح الحد الأقصى بالميجابايت
                )  # 