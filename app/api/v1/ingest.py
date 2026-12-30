r"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/ingest.py` ده هو "مطبعة ومخزن المعرفة بتاع الصيدلية" —
من خلاله الإدارة أو واجهة Streamlit بترفع ملفات الكتالوجات والسياسات (PDF, DOCX,
JSON, CSV, MD, TXT) أو نصوص خام، والملف يفحصها أمنياً، يقطّعها لفقرات (Chunks)،
يحوّلها لمتجهات هجينة (Dense + BM25)، ويخزّنها في Qdrant — مع مسار بث حي
(`/file/stream`) يبعت نسبة التقدم الحقيقية من 0% لـ 100% للواجهة لحظة بلحظة،
ومسار لعرض إحصائيات المخزن ومسار إداري لتصفير المجموعة.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) إغلاق ثغرة فتح الإدارة في الإنتاج (Fail-Closed Auth): في الكود القديم لو
   `ADMIN_API_KEY` فاضي، كان أي حد يقدر يمسح Qdrant كله حتى في الإنتاج! دلوقتي
   في الإنتاج بيرفض فوراً بكود 503 لو المفتاح مش مضبوط، ويسمح بالمرور التحذيري
   في التطوير المحلي فقط، مع مقارنة مشفرة بالبايت (`secrets.compare_digest`).
2) حماية كاملة ضد الملفات الخبيثة (Malicious Uploads):
   - تنضيفة أسماء الملفات ضد Path Traversal حتى لو جاية بـ `\` من Windows على سيرفر Linux.
   - فحص التوقيع الثنائي لـ PDF وDOCX، ومنع هجمات Zip Bomb داخل ملفات DOCX (فحص
     حجم فك الضغط الأقصى وعدد الملفات قبل ما `python-docx` تفجر الرام).
   - منع إرسال ملفات ثنائية متنكرة كملفات نصية (فحص Null Bytes)، وتقييد طول
     وحروف `category` و`language`.
3) منع تسريب أسرار السيرفر في البث الحي + حفظ `request_id`: بدل ما نرجّع `str(exc)`
   الخام للعميل في `/file/stream` (ممكن يكشف IP أو مسار داخلي)، بنسجّل الخطأ
   الكامل في `structlog` مع `request_id` المربوط بالبث، ونبعت رسالة آمنة للواجهة.
4) كشف قطع اتصال العميل والمهل الزمنية (`asyncio`): لو المستخدم قفل Streamlit في نص
   فهرسة ملف كبير، `await request.is_disconnected()` بتوقف الشغل فوراً، ومع كل
   مرحلة سقف زمني (`asyncio.timeout` / `wait_for`) يمنع تعليق العمال للأبد.
5) توحيد اللوجات والأنواع: التحول من `logging` العادي إلى `structlog`، واستخدام
   `Annotated[...]` و`AsyncGenerator[bytes, None]` و`CollectionResetResponse` علشان
   `mypy` و`Ruff` يعدّوا بدون ولا تحذير.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/router.py`: بيركّب `ingest.router` تحت `/api/v1` وبيديها حارس حجم 50 MB وهيدرات منع الكاش.
2) `app/core/config.py`: بنجيب منه `qdrant_collection_name` و`admin_api_key` و`is_production`.
3) `app/core/logging.py` و`app/core/exceptions.py`: للوجات JSON الموحدة وإخفاء الأسرار ورمي `NahdiRAGError`.
4) `app/api/dependencies.py`: بنجيب منه `ServiceContainer` للوصول لمخزن `qdrant_store`.
5) `app/rag/chunker.py`: بنستورد منه دوال استخراج النصوص وتقطيعها (`build_chunks_from_document` و`parse_uploaded_file_to_chunks`).
6) `app/schemas/ingest.py` و`streamlit_app/` و`run_all.ps1`: نماذج الطلب والرد والواجهة اللي بتستهلك بث NDJSON.
==============================================================================
"""  # وصف معماري وأمني شامل في أول سطر قبل __future__ علشان بايثون يحفظه رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # ترحيل الشغل الثقيل (تقطيع الملفات) لـ Thread منفصل + فرض مهل زمنية ومنع تعليق الـ Event Loop
import io  # تغليف بايتات ملفات DOCX في مجرى ذاكرة لفحصها بـ zipfile بدون كتابة ملفات مؤقتة على الهارد
import json  # ترميز أحداث التقدم الحقيقية بصيغة NDJSON لإرسالها سطراً بسطر لواجهة Streamlit
import math  # حساب حجم دفعات الـ Embedding بدقة لضمان تحديثات تقدم سلسة وحقيقية
import os  # قراءة ADMIN_API_KEY كاحتياطي لو اتضبط في متغيرات البيئة مباشرة
import re  # التحقق الصارم من أسماء التصنيف واللغة وتنضيفة أسماء الملفات من الرموز الخطرة
import secrets  # مقارنة مفاتيح الـ API بزمن ثابت (Constant-Time) لمنع هجمات التوقيت (Timing Attacks)
import time  # قياس زمن كل مرحلة من مراحل الفهرسة بالمللي ثانية للمراقبة واكتشاف البطء
import zipfile  # فحص ملفات DOCX (وهي أصلاً أرشيف ZIP) ضد التلف وهجمات Zip Bomb قبل فك ضغطها
from collections.abc import (
    AsyncGenerator,  # نوع الإرجاع الصحيح لدالة async def التي تحتوي على yield في بايثون 3.11+
)
from pathlib import Path  # استخراج اسم الملف وامتداده بأمان بعد توحيد الفواصل
from typing import (  # Annotated لصيغة FastAPI الحديثة وAny للـ JSON وLiteral لحصر القيم الثابتة
    Annotated,
    Any,
    Literal,
)

import structlog  # لقراءة request_id من contextvars وربطه بالمسجّل قبل بدء StreamingResponse
from fastapi import (  # مكونات FastAPI الأساسية
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import (
    StreamingResponse,  # بث استجابة متدفقة لحظية (NDJSON) لتقدم الـ Embedding الحقيقي
)
from pydantic import BaseModel, Field  # تعريف نموذج رد موحد وموثق لمسار حذف وإعادة بناء المجموعة

from app.api.dependencies import (  # حقن صندوق الخدمات المشتركة للوصول لمخزن Qdrant
    ServiceContainer,
    get_container,
)
from app.core.config import (
    get_settings,  # قراءة إعدادات المشروع (اسم المجموعة ومفتاح الإدارة وبيئة التشغيل)
)
from app.core.exceptions import (
    NahdiRAGError,  # الكلاس الأب لأخطاء المنصة للتمييز بين الأخطاء الآمنة والأعطال الداخلية
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.rag.chunker import (  # استخراج النصوص وتقطيعها إلى Chunks
    build_chunks_from_document,
    parse_uploaded_file_to_chunks,
)
from app.schemas.ingest import (
    CollectionStatsResponse,
    IngestJobAcceptedResponse,
    IngestJobStatusResponse,  # نماذج Pydantic للطلبات والردود
    IngestResponse,
    IngestTextRequest,
)
from app.workers.arq_worker import enqueue_ingest_file_job, get_ingest_job_status

logger = get_logger(__name__)  # إنشاء مسجّل أحداث منظم باسم الملف الحالي (app.api.v1.ingest)

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx", ".json", ".csv", ".md", ".txt"})  # قائمة بيضاء صارمة للامتدادات المسموحة فقط
TEXT_EXTENSIONS: frozenset[str] = frozenset({".json", ".csv", ".md", ".txt"})  # الامتدادات النصية التي نمنع وجود بايتات ثنائية (null bytes) داخلها
MAX_UPLOAD_SIZE_BYTES: int = 20 * 1024 * 1024  # سقف حجم الملف المرفوع (20 MB) لمنع استنزاف الرام (OOM DoS)
READ_CHUNK_SIZE_BYTES: int = 1024 * 1024  # قراءة الملف على دفعات 1 MB علشان نرفض الملف الضخم فوراً قبل ما يتحمل كله
MAX_EMBED_BATCH_SIZE: int = 16  # أقصى عدد فقرات في كل دفعة Embedding لتقليل ذروة الرام وبث تقدم لحظي حقيقي

_HTTP_413_PAYLOAD_TOO_LARGE = 413  # كود HTTP قياسي ثابت يتفادى تحذيرات تغيير أسماء الثوابت بين إصدارات Starlette
_MAX_FILENAME_LENGTH = 180  # حد أقصى لطول اسم الملف لمنع أسماء خبيثة ضخمة في اللوجات وبيانات Qdrant
_MAX_DOCX_ARCHIVE_ENTRIES = 2000  # أقصى عدد ملفات داخل أرشيف DOCX للحماية من هجمات Zip Bomb
_MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # سقف 100 MB لإجمالي حجم فك ضغط DOCX لمنع انفجار الذاكرة
_ZIP_MAGIC_HEADERS: tuple[bytes, ...] = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")  # التوقيعات الثنائية القياسية لأي أرشيف ZIP/DOCX سليم
_PARSE_TIMEOUT_SECONDS = 60.0  # مهلة 60 ثانية لاستخراج وتقطيع النص لمنع تعليق الـ Thread على ملف PDF تالف أو معقد
_UPSERT_TIMEOUT_SECONDS = 120.0  # مهلة 120 ثانية لرفع الدفعة الواحدة إلى Qdrant
_STREAM_TIMEOUT_SECONDS = 300.0  # سقف إجمالي 5 دقائق لجلسة الفهرسة المتدفقة كاملة
_SAFE_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u0600-\u06FF ]{1,64}$")  # السماح بحروف إنجليزية/عربية وأرقام وشرطات فقط في category
_SAFE_LANG_PATTERN = re.compile(r"^[A-Za-z]{2,16}(?:-[A-Za-z0-9]{2,8})?$")  # صيغة كود لغة قياسي مثل ar أو en أو ar-SA
_CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x1f\x7f]")  # لاكتشاف وإزالة محارف التحكم والأسطر الجديدة من أسماء الملفات
_NDJSON_HEADERS: dict[str, str] = {  # هيدرات بروداكشن تضمن وصول تحديثات التقدم لحظياً بدون تجميع في Nginx أو البروكسي
    "Cache-Control": "no-store, no-cache, no-transform",  # منع أي كاش أو تعديل على البث المتدفق
    "Connection": "keep-alive",  # إبقاء الاتصال مفتوحاً بسلاسة حتى وصول 100%
    "X-Accel-Buffering": "no",  # أمر مباشر لـ Nginx بعدم تجميع السطور وإرسال كل حدث فور إنتاجه
}  # نهاية هيدرات البث

router = APIRouter(prefix="/ingest", tags=["Knowledge Base Ingestion"])  # تعريف راوتر مسارات الفهرسة وإدارة Qdrant


class CollectionResetResponse(BaseModel):  # نموذج رد موثّق ومحدد الأنواع لمسار إعادة تهيئة مجموعة Qdrant
    """Confirmation payload returned after resetting the Qdrant collection."""  # وصف النموذج في Swagger

    status: Literal["recreated"] = "recreated"  # تأكيد ثابت إن المجموعة اتحذفت واتبنت من جديد
    collection_name: str = Field(..., description="Active Qdrant collection name.")  # اسم المجموعة اللي تم تصفيرها


def _sanitize_filename(raw_name: str | None) -> str:  # تنضيفة اسم الملف من أي محاولة Path Traversal أو حقن سطور جديدة
    """Strip directory traversal segments (POSIX & Windows) and control characters from a filename."""  # وصف الدالة
    normalized = (raw_name or "uploaded_doc.txt").replace("\\", "/")  # توحيد فواصل Windows إلى POSIX علشان Path.name تقص المسار صح على Linux
    cleaned = _CONTROL_CHARS_PATTERN.sub("", Path(normalized).name).strip()  # أخذ اسم الملف فقط وحذف محارف التحكم والفراغات الطرفية
    if not cleaned or cleaned in {".", ".."}:  # لو الاسم فاضي أو محاولة تنقل في المجلدات
        return "uploaded_doc.txt"  # اسم افتراضي آمن
    if len(cleaned) > _MAX_FILENAME_LENGTH:  # قص الأسماء الطويلة جداً مع الحفاظ على الامتداد الأصلي
        suffix = Path(cleaned).suffix[:16]  # حفظ الامتداد بحد أقصى 16 حرف
        stem = Path(cleaned).stem[: _MAX_FILENAME_LENGTH - len(suffix)]  # قص باقي الاسم ليطابق السقف
        return f"{stem}{suffix}"  # إعادة تجميع الاسم الآمن
    return cleaned  # إرجاع الاسم المنضّف


def _validate_ingest_labels(category: str, language: str) -> tuple[str, str]:  # فحص وتنضيفة معاملات التصنيف واللغة القادمة من الـ Form
    """Normalize and validate category and language form fields against safe patterns."""  # وصف الدالة
    clean_category = category.strip()  # إزالة المسافات الزائدة من التصنيف
    clean_language = language.strip().lower()  # توحيد كود اللغة لحروف صغيرة
    if not _SAFE_LABEL_PATTERN.fullmatch(clean_category):  # رفض أي رموز حقن أو نصوص ضخمة في التصنيف
        raise HTTPException(  # رد 422 واضح للعميل
            status_code=422,  # كود خطأ تحقق من المدخلات
            detail="Invalid category format. Use letters, digits, spaces, '-' or '_' (max 64 chars).",  # رسالة واضحة
        )  # نهاية الرفض
    if not _SAFE_LANG_PATTERN.fullmatch(clean_language):  # رفض أي كود لغة غير قياسي
        raise HTTPException(  # رد 422
            status_code=422,  # كود خطأ تحقق
            detail="Invalid language code format (e.g., 'ar', 'en', 'ar-sa', 'bilingual').",  # أمثلة مقبولة
        )  # نهاية الرفض
    return clean_category, clean_language  # إرجاع القيمتين الموثقتين


def _verify_docx_archive_safety(raw_bytes: bytes) -> None:  # فحص ملفات DOCX ضد التلف وهجمات Zip Bomb قبل تمريرها لـ python-docx
    """Validate DOCX ZIP signature and enforce entry count and uncompressed size ceilings."""  # وصف الدالة
    if not raw_bytes.startswith(_ZIP_MAGIC_HEADERS):  # التأكد من أن بداية الملف هي فعلاً توقيع أرشيف ZIP/DOCX
        raise HTTPException(  # رفض أي ملف منتحل امتداد .docx
            status_code=status.HTTP_400_BAD_REQUEST,  # كود 400
            detail="Invalid DOCX header: file is not a valid Word archive.",  # رسالة واضحة
        )  # نهاية الرفض
    try:  # فتح فهرس الأرشيف في الذاكرة فقط (بدون فك ضغط فعلي) لحساب حجمه بأمان
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as archive:  # قراءة جدول محتويات الأرشيف
            infos = archive.infolist()  # جلب قائمة الملفات الداخلية داخل الـ DOCX
            if len(infos) > _MAX_DOCX_ARCHIVE_ENTRIES:  # رفض أي أرشيف يحتوي على آلاف الملفات المشبوهة
                raise HTTPException(  # رد 400
                    status_code=status.HTTP_400_BAD_REQUEST,  # طلب مرفوض
                    detail="DOCX archive contains too many internal entries.",  # رسالة آمنة
                )  # نهاية الرفض
            total_uncompressed = sum(info.file_size for info in infos)  # حساب إجمالي الحجم بعد فك الضغط قبل لمس الرام
            if total_uncompressed > _MAX_DOCX_UNCOMPRESSED_BYTES:  # صد هجمة Zip Bomb (ملف مضغوط صغير يفك لجيجابايت)
                raise HTTPException(  # رد 413 لأن المحتوى الفعلي يتجاوز الحد الآمن
                    status_code=_HTTP_413_PAYLOAD_TOO_LARGE,  # كود 413
                    detail="DOCX uncompressed content exceeds safe memory limits.",  # رسالة واضحة
                )  # نهاية الرفض
    except zipfile.BadZipFile as exc:  # لو الأرشيف معطوب أو مقصوص
        raise HTTPException(  # رفضه مبكراً بـ 400 بدل ما يقع لاحقاً
            status_code=status.HTTP_400_BAD_REQUEST,  # كود 400
            detail="Corrupted DOCX archive.",  # رسالة واضحة
        ) from exc  # ربط سبب الاستثناء


async def _verify_ingestion_access(  # حارس المصادقة الإدارية (Fail-Closed في الإنتاج + سماح تحذيري في التطوير فقط)
    request: Request,  # كائن الطلب لتسجيل المسار عند أي محاولة دخول غير مصرح بها
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,  # قراءة مفتاح الإدارة من هيدر X-API-Key بالصيغة الحديثة
) -> None:  # تسمح بالمرور لو المفتاح مطابق أو ترفض فوراً بـ 401/503
    """Enforce X-API-Key authentication; fail closed in production if ADMIN_API_KEY is unset."""  # وصف الدالة
    settings = get_settings()  # جلب إعدادات السيرفر الحالية
    expected_key = (settings.admin_api_key or os.getenv("ADMIN_API_KEY") or "").strip()  # قراءة المفتاح المعتمد من الإعدادات أو البيئة
    if not expected_key:  # لو المفتاح مش مضبوط في .env
        if settings.is_production:  # قاعدة أمان شركات (Fail-Closed): ممنوع فتح مسارات التعديل والحذف بدون مفتاح في الإنتاج
            logger.error("admin_api_key_missing_in_production", path=request.url.path)  # تسجيل خطأ أمني حرج
            raise HTTPException(  # إغلاق المسار فوراً بكود 503 لحد ما المفتاح يتضبط
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # كود 503 الخدمة غير مهيأة أمنياً
                detail="Administrative ingestion endpoint is disabled until ADMIN_API_KEY is configured.",  # رسالة واضحة
            )  # نهاية الرفض
        logger.warning("admin_api_key_not_configured_dev_bypass", path=request.url.path)  # تحذير واضح في بيئة التطوير فقط
        return  # السماح مؤقتاً في التطوير لعدم تعطيل التشغيل المحلي
    provided_key = (x_api_key or "").strip()  # تنظيف المفتاح القادم من العميل
    if not provided_key or not secrets.compare_digest(  # مقارنة بزمن ثابت على بايتات UTF-8 لتجنب Timing Attacks وTypeError مع غير ASCII
        provided_key.encode("utf-8"),  # المفتاح القادم من الطلب
        expected_key.encode("utf-8"),  # المفتاح الحقيقي في السيرفر
    ):  # لو المفتاح مفقود أو غير مطابق
        logger.warning("ingestion_auth_failed", path=request.url.path)  # تسجيل محاولة الوصول المرفوضة كحدث أمني بدون طباعة المفتاح
        raise HTTPException(  # رفض فوري بكود 401 مع هيدر WWW-Authenticate القياسي
            status_code=status.HTTP_401_UNAUTHORIZED,  # كود 401 غير مصرح
            detail="Invalid or missing X-API-Key.",  # رسالة موحدة لا تكشف تفاصيل إضافية
            headers={"WWW-Authenticate": "ApiKey"},  # هيدر قياسي يوضح نوع المصادقة المطلوب
        )  # نهاية الرفض


async def _read_upload_safely(file: UploadFile) -> bytes:  # قراءة متدفقة للملف بدفعات 1 MB مع فرض سقف 20 MB وإغلاق مضمون
    """Stream-read an uploaded file while enforcing MAX_UPLOAD_SIZE_BYTES."""  # وصف الدالة
    buffer = bytearray()  # مخزن مؤقت مرن لتجميع البايتات المقروءة
    try:  # ضمان إغلاق مؤشر الملف في finally مهما حصل
        while chunk := await file.read(READ_CHUNK_SIZE_BYTES):  # قراءة 1 MB فقط في كل دورة بدون تجميد الـ Event Loop
            buffer.extend(chunk)  # إلحاق الدفعة بالمخزن
            if len(buffer) > MAX_UPLOAD_SIZE_BYTES:  # التحقق الفوري قبل استهلاك باقي الرام
                raise HTTPException(  # إيقاف القراءة ورفض الملف الضخم فوراً بكود 413
                    status_code=_HTTP_413_PAYLOAD_TOO_LARGE,  # كود 413
                    detail=f"File exceeds maximum allowed size of {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB.",  # توضيح الحد المسموح
                )  # نهاية الرفض
    finally:  # تُنفّذ دايماً لمنع تسريب الملفات المؤقتة على السيرفر
        await file.close()  # إغلاق UploadFile بنظافة
    return bytes(buffer)  # إرجاع البايتات النهائية غير القابلة للتعديل


async def _validate_and_read_file(file: UploadFile) -> tuple[str, bytes]:  # بوابة فحص موحدة للامتداد والحجم والتوقيع الثنائي لكل ملف مرفوع
    """Sanitize filename, validate extension/size/file signatures, and return raw bytes."""  # وصف الدالة
    safe_filename = _sanitize_filename(file.filename)  # تنظيف الاسم ضد Path Traversal ومحارف التحكم
    extension = Path(safe_filename).suffix.lower()  # استخراج الامتداد بحروف صغيرة للمطابقة
    if extension not in ALLOWED_EXTENSIONS:  # رفض الصيغ غير المدعومة مبكراً قبل قراءة البايتات في الرام
        await file.close()  # إغلاق الملف فوراً
        raise HTTPException(  # رد 415 نوع وسائط غير مدعوم
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,  # كود 415
            detail=f"Unsupported file type '{extension}'. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}",  # الصيغ المسموحة
        )  # نهاية الرفض
    raw_bytes = await _read_upload_safely(file)  # قراءة متدفقة آمنة بسقف 20 MB
    if not raw_bytes:  # رفض الملف الفارغ (0 bytes)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")  # رد 400
    if extension == ".pdf" and not raw_bytes.lstrip().startswith(b"%PDF-"):  # التحقق من التوقيع الثنائي الحقيقي لملفات PDF
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid PDF header: file is not a valid PDF.")  # رفض PDF مزيف
    if extension == ".docx":  # التحقق من سلامة أرشيف DOCX ومنع هجمات Zip Bomb
        await asyncio.to_thread(_verify_docx_archive_safety, raw_bytes)  # تنفيذ فحص الـ ZIP في Thread جانبي لعدم تعطيل الـ Event Loop
    if extension in TEXT_EXTENSIONS and b"\x00" in raw_bytes[:8192]:  # رفض ملفات تنفيذية أو ثنائية متنكرة بامتداد .txt/.csv/.json/.md
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Binary content is not allowed in text files.")  # رد 400
    return safe_filename, raw_bytes  # إرجاع الاسم الآمن والبايتات المفحوصة


def _ndjson_line(payload: dict[str, Any]) -> bytes:  # تحويل قاموس حدث التقدم إلى سطر NDJSON صالح للبث اللحظي
    """Serialize a progress event dictionary to a newline-delimited JSON line."""  # وصف الدالة
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")  # ترميز UTF-8 بحروف عربية واضحة مع سطر جديد فاصل


@router.post(  # مسار فهرسة النصوص الخام مباشرة (POST /api/v1/ingest/text)
    "/text",  # مسار النص الخام
    response_model=IngestResponse,  # نموذج الرد الموحد
    summary="Index raw text into Qdrant",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة (Fail-Closed في الإنتاج)
)  # نهاية تعريف المسار
async def ingest_raw_text(  # معالجة إدخال النص الخام وتقطيعه وتخزينه في Qdrant
    payload: IngestTextRequest,  # حمولة النص المحققة عبر Pydantic
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات بالصيغة الحديثة
) -> IngestResponse:  # نوع الرد الموثق
    """Chunk, embed (dense + sparse), and upsert a text document into Qdrant."""  # وصف المسار
    started_at = time.perf_counter()  # تسجيل لحظة بداية العملية لقياس الأداء
    clean_category, clean_language = _validate_ingest_labels(payload.category, payload.language)  # التحقق من سلامة التصنيف واللغة
    try:  # تغليف التقطيع بمهلة زمنية لحماية الـ Thread Pool
        chunks = await asyncio.wait_for(  # فرض سقف 60 ثانية على التقطيع
            asyncio.to_thread(  # تشغيل التقطيع في Thread جانبي لعدم تجميد الـ Event Loop
                build_chunks_from_document,  # دالة تقطيع النص إلى فقرات متداخلة
                title=payload.title,  # عنوان المستند
                content=payload.content,  # المحتوى النصي
                category=clean_category,  # التصنيف المفحوص
                language=clean_language,  # اللغة المفحوصة
                metadata=payload.metadata,  # البيانات الوصفية
            ),  # نهاية استدعاء الخيط الجانبي
            timeout=_PARSE_TIMEOUT_SECONDS,  # سقف المهلة
        )  # استلام قائمة القطع
    except TimeoutError as exc:  # لو التقطيع عدّى المهلة
        logger.error("raw_text_chunking_timeout", title=payload.title)  # تسجيل العطل في اللوجات
        raise NahdiRAGError(  # رد 504 موحد عبر exceptions.py
            "Text chunking timed out. Please split the document into smaller parts.",  # رسالة واضحة وآمنة
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,  # كود 504
        ) from exc  # ربط الاستثناء
    if not chunks:  # رفض النص الفارغ الذي لم ينتج أي فقرات صالحة للفهرسة
        raise HTTPException(status_code=422, detail="No indexable text chunks extracted.")  # رد 422
    indexed = await asyncio.wait_for(  # توليد المتجهات والرفع لـ Qdrant بمهلة أمان
        container.qdrant_store.upsert_document_chunks(chunks),  # عملية الـ Embedding والـ Upsert
        timeout=_UPSERT_TIMEOUT_SECONDS,  # سقف المهلة
    )  # استلام عدد المتجهات المخزنة
    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن الإجمالي بالمللي ثانية
    collection_name = get_settings().qdrant_collection_name  # قراءة اسم المجموعة النشطة في Qdrant
    logger.info(  # تسجيل حدث الفهرسة بصيغة JSON منظمة (ومعاه request_id تلقائياً)
        "raw_text_indexed",  # اسم الحدث الموحد
        title=payload.title,  # عنوان المستند
        chunks_indexed=indexed,  # عدد المتجهات المخزنة
        collection_name=collection_name,  # اسم المجموعة
        latency_ms=elapsed_ms,  # زمن الفهرسة
    )  # نهاية التسجيل
    return IngestResponse(collection_name=collection_name, documents_processed=1, chunks_indexed=indexed)  # إرجاع الملخص الموثق


@router.post(  # المسار التقليدي لرفع الملفات دفعة واحدة (POST /api/v1/ingest/file — محفوظ للتوافق مع run_all.ps1 والـ API)
    "/file",  # مسار رفع الملف
    response_model=IngestResponse,  # نموذج الرد الموحد
    summary="Upload PDF/DOCX/JSON/CSV/MD/TXT to Qdrant",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة
)  # نهاية تعريف المسار
async def ingest_uploaded_file(  # معالجة رفع وفهرسة ملف كامل برد واحد
    file: Annotated[UploadFile, File(...)],  # الملف المرفوع بالصيغة الحديثة (بدون تحذير Ruff B008)
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات
    category: Annotated[str, Form(min_length=1, max_length=64)] = "general",  # التصنيف مع حد طول صارم
    language: Annotated[str, Form(min_length=2, max_length=16)] = "ar",  # اللغة مع حد طول صارم
) -> IngestResponse:  # نوع الرد
    """Parse an uploaded Nahdi catalog or policy document and index it into Qdrant."""  # وصف المسار
    started_at = time.perf_counter()  # بدء قياس زمن الفهرسة
    clean_category, clean_language = _validate_ingest_labels(category, language)  # فحص التصنيف واللغة قبل قراءة الملف
    safe_filename, raw_bytes = await _validate_and_read_file(file)  # فحص الاسم والامتداد والتوقيع والحجم
    try:  # استخراج النصوص وتقطيعها في Thread منفصل بمهلة أمان
        chunks = await asyncio.wait_for(  # فرض سقف 60 ثانية للاستخراج
            asyncio.to_thread(  # منع تجميد Event Loop أثناء تحليل PDF/DOCX
                parse_uploaded_file_to_chunks,  # دالة الاستخراج والتقطيع
                filename=safe_filename,  # الاسم المنضّف
                raw_bytes=raw_bytes,  # بايتات الملف
                category=clean_category,  # التصنيف المفحوص
                language=clean_language,  # اللغة المفحوصة
            ),  # نهاية استدعاء الخيط الجانبي
            timeout=_PARSE_TIMEOUT_SECONDS,  # سقف المهلة
        )  # استلام قائمة القطع
    except TimeoutError as exc:  # لو تحليل الملف عدّى المهلة
        logger.error("file_parsing_timeout", filename=safe_filename, size_bytes=len(raw_bytes))  # تسجيل العطل
        raise NahdiRAGError(  # رد 504 موحد
            "Document parsing timed out. Please try a smaller or simpler file.",  # رسالة واضحة وآمنة
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,  # كود 504
        ) from exc  # ربط الاستثناء
    except ValueError as exc:  # تحويل أخطاء صيغة الملف (مثل JSON تالف) لرد 400 واضح
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc  # رد 400
    if not chunks:  # تنبيه واضح عند رفع ملف PDF صوري بلا نص قابل للاستخراج
        raise HTTPException(  # رد 422
            status_code=422,  # كود 422
            detail=f"No text extracted from '{safe_filename}'. If scanned PDF, OCR is required.",  # توضيح السبب
        )  # نهاية الرفض
    indexed = await asyncio.wait_for(  # توليد المتجهات ورفعها إلى Qdrant بمهلة أمان
        container.qdrant_store.upsert_document_chunks(chunks),  # عملية الـ Embedding والـ Upsert
        timeout=_UPSERT_TIMEOUT_SECONDS,  # سقف المهلة
    )  # عدد النقاط المخزنة فعلياً
    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن الكلي
    collection_name = get_settings().qdrant_collection_name  # اسم المجموعة النشطة
    logger.info(  # تسجيل إتمام الفهرسة بصيغة JSON منظمة
        "uploaded_file_indexed",  # اسم الحدث
        filename=safe_filename,  # اسم الملف
        size_bytes=len(raw_bytes),  # حجم الملف بالبايت
        chunks_indexed=indexed,  # عدد المتجهات المفهرسة
        collection_name=collection_name,  # اسم المجموعة
        latency_ms=elapsed_ms,  # الزمن المستغرق
    )  # نهاية التسجيل
    return IngestResponse(collection_name=collection_name, documents_processed=1, chunks_indexed=indexed)  # إرجاع الملخص


@router.post(  # المسار المتدفق لبث تقدم الفهرسة الحقيقي (0% -> 100%) لحظياً لواجهة Streamlit بصيغة NDJSON
    "/file/stream",  # POST /api/v1/ingest/file/stream
    summary="Stream real-time chunking, embedding, and Qdrant indexing progress (NDJSON)",  # وصف Swagger
    dependencies=[Depends(_verify_ingestion_access)],  # حماية بمفتاح الإدارة
)  # نهاية تعريف المسار
async def ingest_uploaded_file_stream(  # فحص الملف مبكراً ثم بث تقدم الاستخراج والـ Embedding دفعة بدفعة
    request: Request,  # كائن الطلب لاكتشاف لو العميل قطع الاتصال في نص الرفع (is_disconnected)
    file: Annotated[UploadFile, File(...)],  # الملف المرفوع
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات
    category: Annotated[str, Form(min_length=1, max_length=64)] = "general",  # التصنيف المفحوص
    language: Annotated[str, Form(min_length=2, max_length=16)] = "ar",  # اللغة المفحوصة
) -> StreamingResponse:  # استجابة متدفقة من سطور NDJSON
    """Validate file, then stream genuine stage and batch embedding progress up to 100%."""  # وصف المسار
    clean_category, clean_language = _validate_ingest_labels(category, language)  # فحص التصنيف واللغة قبل بدء البث
    safe_filename, raw_bytes = await _validate_and_read_file(file)  # التحقق المبكر لإرجاع HTTP 400/413/415 قبل فتح البث
    collection_name = get_settings().qdrant_collection_name  # قراءة اسم المجموعة النشطة
    raw_request_id = structlog.contextvars.get_contextvars().get("request_id")  # حفظ request_id قبل ما الـ Middleware ينضّفه عند خروج الدالة
    request_id = str(raw_request_id) if raw_request_id else None  # تحويله لنص آمن أو None
    bound_logger = logger.bind(  # مسجّل مربوط ببيانات العملية ليبقى request_id في كل سجل طوال فترة البث
        request_id=request_id,  # رقم تتبع الطلب
        filename=safe_filename,  # اسم الملف
        collection_name=collection_name,  # اسم المجموعة
    )  # نهاية ربط المسجّل

    def _error_event(detail: str) -> bytes:  # دالة مساعدة تبني حدث خطأ NDJSON آمن ومعاه request_id للدعم
        payload: dict[str, Any] = {"stage": "error", "percent": 0, "filename": safe_filename, "detail": detail}  # نفس مفاتيح الواجهة الحالية
        if request_id:  # إضافة رقم التتبع لو متاح لتسهيل الرجوع للوجات Docker
            payload["request_id"] = request_id  # ربط الخطأ باللوج
        return _ndjson_line(payload)  # تحويله لسطر NDJSON جاهز للبث

    async def _progress_stream() -> AsyncGenerator[bytes, None]:  # المولّد غير المتزامن الذي يبث كل خطوة حقيقية فور اكتمالها
        started_at = time.perf_counter()  # تسجيل وقت بداية العملية الكلي
        try:  # تغليف كامل البث بمهلة أمان ومعالجة منظمة للأخطاء والإلغاء
            async with asyncio.timeout(_STREAM_TIMEOUT_SECONDS):  # سقف 5 دقائق للجلسة كلها لمنع تعليق الموارد للأبد
                yield _ndjson_line(  # الحدث 1 (10%): تأكيد استلام وفحص الملف وبدء مرحلة استخراج النص
                    {
                        "stage": "parsing",  # اسم المرحلة الحالية
                        "percent": 10,  # نسبة حقيقية بعد اكتمال الرفع والتحقق الأمني
                        "filename": safe_filename,  # اسم الملف النظيف
                        "processed_chunks": 0,  # القطع المنجزة حتى الآن
                        "total_chunks": 0,  # سيُعرف بعد انتهاء التقطيع
                        "indexed_chunks": 0,  # المتجهات المخزنة حتى الآن
                        "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي بالمللي ثانية
                    }
                )  # نهاية بث حدث parsing

                try:  # استخراج النص وتقطيعه في Thread جانبي بمهلة أمان 60 ثانية
                    chunks = await asyncio.wait_for(  # مهلة الاستخراج
                        asyncio.to_thread(  # منع تجميد السيرفر أثناء تحليل الملف
                            parse_uploaded_file_to_chunks,  # دالة الاستخراج والتقطيع
                            filename=safe_filename,  # الاسم النظيف
                            raw_bytes=raw_bytes,  # محتوى الملف بالبايت
                            category=clean_category,  # التصنيف المفحوص
                            language=clean_language,  # اللغة المفحوصة
                        ),  # نهاية استدعاء الخيط الجانبي
                        timeout=_PARSE_TIMEOUT_SECONDS,  # سقف 60 ثانية
                    )  # استلام القطع
                except ValueError as exc:  # خطأ صيغة مفهوم من ملف المستخدم نفسه (مثل JSON تالف)
                    bound_logger.warning("stream_ingest_parse_value_error", detail=str(exc))  # تسجيل التحذير
                    yield _error_event(str(exc)[:300])  # إبلاغ الواجهة بالسبب المختصر الآمن
                    return  # إنهاء البث
                except TimeoutError:  # لو تحليل الملف عدّى 60 ثانية
                    bound_logger.error("stream_ingest_parse_timeout", size_bytes=len(raw_bytes))  # تسجيل العطل
                    yield _error_event("Document parsing timed out. Please try a smaller or simpler file.")  # رسالة آمنة للواجهة
                    return  # إنهاء البث
                except Exception as exc:  # أي خطأ غير متوقع أثناء التحليل بدون تسريب تفاصيل السيرفر
                    bound_logger.exception("stream_ingest_parse_failed", error_type=exc.__class__.__name__)  # تسجيل الخطأ الكامل داخلياً
                    yield _error_event(f"Failed to parse '{safe_filename}'. Please verify the file is not corrupted.")  # رسالة آمنة
                    return  # إنهاء البث

                total_chunks = len(chunks)  # العدد الحقيقي للفقرات المستخرجة
                if total_chunks == 0:  # تنبيه واضح عند رفع PDF صوري (Scanned) بلا نص قابل للاستخراج
                    yield _error_event(f"No extractable text found in '{safe_filename}'. If scanned PDF, OCR is required.")  # إبلاغ الواجهة
                    return  # إنهاء البث

                yield _ndjson_line(  # الحدث 2 (25%): اكتمال التقطيع ومعرفة العدد الحقيقي للقطع قبل بدء الـ Embedding
                    {
                        "stage": "chunked",  # اكتمال التقطيع وبداية التجهيز للمتجهات
                        "percent": 25,  # نسبة حقيقية لنهاية مرحلة التقطيع
                        "filename": safe_filename,  # اسم الملف
                        "processed_chunks": 0,  # لم يبدأ الـ Embedding بعد
                        "total_chunks": total_chunks,  # إجمالي القطع المطلوب فهرستها
                        "indexed_chunks": 0,  # المتجهات المخزنة حتى الآن
                        "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي
                    }
                )  # نهاية بث حدث chunked

                batch_size = max(1, min(MAX_EMBED_BATCH_SIZE, math.ceil(total_chunks / 8)))  # حجم دفعة متوازن لتحديثات تقدم سلسة وسقف رام آمن
                processed_chunks = 0  # عداد القطع التي تم عمل Embedding لها فعلياً
                total_indexed = 0  # عداد المتجهات المؤكد تخزينها في Qdrant

                for start in range(0, total_chunks, batch_size):  # المرور على القطع دفعة تلو الأخرى وبث النتيجة بعد كل دفعة
                    if await request.is_disconnected():  # لو العميل قفل واجهة Streamlit في النص نوقف فوراً بدل استنزاف الـ CPU وQdrant
                        bound_logger.info(  # تسجيل توقف البث بسبب قطع الاتصال
                            "stream_ingest_client_disconnected",  # اسم الحدث
                            processed_chunks=processed_chunks,  # عدد القطع اللي اتفهرست قبل القطع
                            total_chunks=total_chunks,  # الإجمالي
                        )  # نهاية التسجيل
                        return  # إنهاء المولّد فوراً
                    batch = chunks[start : start + batch_size]  # شريحة القطع للدفعة الحالية
                    indexed = await asyncio.wait_for(  # توليد المتجهات (Dense + BM25) ورفعها لـ Qdrant بمهلة أمان
                        container.qdrant_store.upsert_document_chunks(batch),  # تنفيذ الدفعة
                        timeout=_UPSERT_TIMEOUT_SECONDS,  # سقف المهلة للدفعة الواحدة
                    )  # عدد النقاط المخزنة في الدفعة دي
                    processed_chunks += len(batch)  # تحديث عدد القطع المعالجة فعلياً
                    total_indexed += indexed  # تحديث إجمالي النقاط المخزنة في Qdrant
                    pct = 25 + int((processed_chunks / total_chunks) * 73)  # حساب النسبة الحقيقية بين 26% و98%
                    yield _ndjson_line(  # بث التحديث اللحظي للواجهة فور اكتمال الدفعة فعلياً
                        {
                            "stage": "embedding",  # مرحلة توليد المتجهات والتخزين
                            "percent": min(pct, 98),  # حجز 100% حصراً لحدث الاكتمال النهائي
                            "filename": safe_filename,  # اسم الملف
                            "processed_chunks": processed_chunks,  # عدد القطع المنجزة فعلياً
                            "total_chunks": total_chunks,  # إجمالي القطع
                            "indexed_chunks": total_indexed,  # إجمالي المتجهات المخزنة
                            "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المنقضي
                        }
                    )  # نهاية بث حدث الدفعة

                elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن الكلي النهائي بالمللي ثانية
                bound_logger.info(  # تسجيل اكتمال الفهرسة المتدفقة بنجاح
                    "stream_ingest_completed",  # اسم الحدث الموحد
                    size_bytes=len(raw_bytes),  # حجم الملف
                    total_chunks=total_chunks,  # إجمالي القطع
                    indexed_chunks=total_indexed,  # إجمالي المتجهات المخزنة
                    latency_ms=elapsed_ms,  # الزمن الكلي
                )  # نهاية التسجيل
                yield _ndjson_line(  # الحدث النهائي (100%): تأكيد اكتمال الـ Embedding والتخزين في Qdrant بالكامل
                    {
                        "stage": "done",  # مرحلة الاكتمال
                        "percent": 100,  # وصول حقيقي إلى 100%
                        "filename": safe_filename,  # اسم الملف
                        "collection_name": collection_name,  # اسم مجموعة Qdrant
                        "processed_chunks": total_chunks,  # جميع القطع منجزة
                        "total_chunks": total_chunks,  # إجمالي القطع
                        "indexed_chunks": total_indexed,  # إجمالي المتجهات المفهرسة
                        "elapsed_ms": elapsed_ms,  # الزمن الكلي
                    }
                )  # نهاية بث حدث الاكتمال
        except asyncio.CancelledError:  # لو Uvicorn أو العميل ألغى المهمة على مستوى asyncio
            bound_logger.info("stream_ingest_cancelled")  # تسجيل الإلغاء
            raise  # قاعدة asyncio: عدم ابتلاع CancelledError أبداً وإعادة رفعها للنظام
        except TimeoutError:  # لو الجلسة كلها أو دفعة الـ Upsert عدّت المهلة الزمنية
            bound_logger.error("stream_ingest_timeout", timeout_seconds=_STREAM_TIMEOUT_SECONDS)  # تسجيل انتهاء المهلة
            yield _error_event("Indexing timed out before completion. Please retry or split the file.")  # رسالة آمنة للواجهة
        except NahdiRAGError as exc:  # لو Qdrant رمى خطأ دومين معروف (مثل VectorStoreError)
            bound_logger.error(  # تسجيل التفاصيل الداخلية في اللوج فقط
                "stream_ingest_domain_error",  # اسم الحدث
                error_type=exc.__class__.__name__,  # نوع الخطأ
                detail=exc.message,  # الرسالة الآمنة
                internal_detail=exc.internal_detail,  # التفاصيل التقنية للوج فقط
            )  # نهاية التسجيل
            yield _error_event(exc.message)  # إرسال الرسالة الآمنة فقط للواجهة
        except Exception as exc:  # شبكة الأمان الأخيرة لأي خطأ مفاجئ بدون تسريب تفاصيل السيرفر
            bound_logger.exception("stream_ingest_unexpected_error", error_type=exc.__class__.__name__)  # تسجيل الـ Traceback كاملاً في اللوج
            yield _error_event("An internal error occurred while indexing the file. Please retry later.")  # رسالة عامة وآمنة للواجهة

    return StreamingResponse(  # إرجاع استجابة البث المتدفق مع تعطيل الكاش وتجميع البروكسي
        _progress_stream(),  # المولّد غير المتزامن للأحداث
        media_type="application/x-ndjson",  # صيغة JSON المفصول بسطور لقراءة فورية سطراً بسطر
        headers=_NDJSON_HEADERS,  # هيدرات منع الكاش ومنع Nginx Buffering
    )  # نهاية المسار


@router.get(
    "/stats",
    dependencies=[Depends(_verify_ingestion_access)], response_model=CollectionStatsResponse, summary="Inspect Qdrant collection stats")  # عرض إحصائيات مجموعة Qdrant
async def get_qdrant_stats(  # قراءة عدد المتجهات وحالة المجموعة (متاح لواجهة Streamlit والمراقبة)
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات بالصيغة الحديثة
) -> CollectionStatsResponse:  # نوع الرد الموثق
    """Return total indexed vectors and collection status."""  # وصف المسار
    return await container.qdrant_store.get_collection_stats()  # جلب الإحصائيات من Qdrant


@router.delete(  # عملية إدارية خطيرة: مسح وإعادة بناء مجموعة Qdrant بالكامل (DELETE /api/v1/ingest/collection)
    "/collection",  # مسار المجموعة
    response_model=CollectionResetResponse,  # نموذج الرد الموثق في Swagger
    summary="Reset Qdrant collection (admin)",  # وصف العملية الحساسة
    dependencies=[Depends(_verify_ingestion_access)],  # محمية بمفتاح الإدارة (ومقفولة تماماً في الإنتاج لو المفتاح ناقص)
)  # نهاية تعريف المسار
async def reset_qdrant_collection(  # مسح وإعادة إنشاء المجموعة الفارغة بنفس إعدادات المتجهات
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات
) -> CollectionResetResponse:  # ترجّع تأكيد إعادة التهيئة
    """Delete and recreate the Qdrant collection."""  # وصف المسار
    collection_name = get_settings().qdrant_collection_name  # قراءة اسم المجموعة النشطة
    logger.warning("qdrant_collection_reset_requested", collection_name=collection_name)  # تسجيل تحذير أمني قبل المسح للرقابة
    await container.qdrant_store.delete_collection()  # حذف المجموعة القديمة بكل متجهاتها
    await container.qdrant_store.ensure_collection_exists()  # إعادة إنشائها فارغة بنفس إعدادات Dense + BM25
    logger.info("qdrant_collection_reset_completed", collection_name=collection_name)  # تأكيد اكتمال إعادة التهيئة في اللوج
    return CollectionResetResponse(status="recreated", collection_name=collection_name)  # إرجاع التأكيد الموثق
_JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{6,128}$")


@router.post(
    "/file/async",
    response_model=IngestJobAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a heavy document for background ingestion via ARQ/Redis",
    dependencies=[Depends(_verify_ingestion_access)],
)
async def ingest_uploaded_file_async(
    file: Annotated[UploadFile, File(...)],
    category: Annotated[str, Form(min_length=1, max_length=64)] = "general",
    language: Annotated[str, Form(min_length=2, max_length=16)] = "ar",
) -> IngestJobAcceptedResponse:
    """Validate an uploaded document and offload parsing + indexing to the ARQ worker."""
    clean_category, clean_language = _validate_ingest_labels(category, language)
    safe_filename, raw_bytes = await _validate_and_read_file(file)
    try:
        job_id = await enqueue_ingest_file_job(
            filename=safe_filename,
            raw_bytes=raw_bytes,
            category=clean_category,
            language=clean_language,
        )
    except Exception as exc:
        logger.error("arq_enqueue_failed", filename=safe_filename, error=str(exc))
        raise NahdiRAGError(
            "Background ingestion queue is temporarily unavailable.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc

    logger.info("ingest_job_queued", job_id=job_id, filename=safe_filename)
    return IngestJobAcceptedResponse(
        job_id=job_id,
        status="queued",
        filename=safe_filename,
        category=clean_category,
        language=clean_language,
    )


@router.get(
    "/jobs/{job_id}",
    response_model=IngestJobStatusResponse,
    summary="Check status of an async ARQ ingestion job",
    dependencies=[Depends(_verify_ingestion_access)],
)
async def check_ingest_job_status(job_id: str) -> IngestJobStatusResponse:
    """Return queued/in_progress/complete/failed status for a background ingestion job."""
    if not _JOB_ID_PATTERN.match(job_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid job_id format.",
        )
    try:
        payload = await get_ingest_job_status(job_id)
    except Exception as exc:
        logger.error("arq_status_check_failed", job_id=job_id, error=str(exc))
        raise NahdiRAGError(
            "Unable to query background job queue.",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc
    return IngestJobStatusResponse(**payload)
