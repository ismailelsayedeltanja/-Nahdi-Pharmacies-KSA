"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/memory.py` ده هو "مكتب الأرشيف وإدارة ذاكرة الجلسات" بتاع المنصة —
من خلاله تقدر تستعلم عن حالة ذاكرة أي محادثة (اللهجة المفضلة + الملخص التراكمي من
PostgreSQL + آخر الرسايل من Redis) عبر `GET /api/v1/memory/{session_id}`، أو تمسح
الذاكرة بالكامل من الطبقتين (Redis وPostgreSQL) عبر `DELETE /api/v1/memory/{session_id}`
سواء لإعادة ضبط المحادثة أو تلبيةً لطلب خصوصية بحذف بيانات العميل.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد ثغرة كشف وحذف بيانات المرضى (IDOR / Broken Access Control): في الكود القديم
   أي حد يخمن `session_id` (أو رقم واتساب عميل) كان يقدر يقرأ ملخص محادثاته الطبية
   أو يمسحها! ضفنا حارس مصادقة `_verify_memory_access` بنفس سياسة `ingest.py`
   (Fail-Closed في الإنتاج بكود 503 لو `ADMIN_API_KEY` مش مضبوط، ومقارنة مشفرة
   بزمن ثابت `secrets.compare_digest` ضد هجمات التوقيت، مع سماح تحذيري في التطوير فقط).
2) حماية معرف الجلسة (`session_id`) ضد الحقن وتجاوز الطول: قيدنا المعرف بنمط صارم
   بطول أقصاه 128 حرف (مطابق لعمود `ConversationSession.id` في `models.py`) علشان
   نمنع حقن مفاتيح Redis (زي `*` و`?` والمسافات) أو حقن سطور جديدة في اللوجات.
3) حماية خصوصية العملاء في اللوجات (PII Protection): لأن `session_id` ممكن يحتوي
   على رقم تليفون واتساب العميل، بنسجّل بصمة مشفرة قصيرة (`SHA-256`) بدل الرقم الخام،
   وممنوع تماماً طباعة الملخص التراكمي أو نص الرسايل الطبية في اللوجات.
4) مهلة أمان ضد التعليق (`asyncio.wait_for`): لأن قراءة أو مسح الذاكرة بيكلّموا
   Redis وPostgreSQL مع بعض، حطينا سقف 15 ثانية علشان لو قاعدة منهم مهنّجة
   ما يفضلش اتصال الـ DB محجوز للأبد، ولو حصل خطأ `get_db_session` بتعمل Rollback تلقائي.
5) توحيد الأنواع والـ Swagger: استبدلنا `-> dict` بنموذج `MemoryClearResponse` موثق
   وصيغة `Annotated[...]` الحديثة علشان `mypy` و`Ruff` يعدّوا بدون ولا تحذير.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/router.py`: بيركّب `memory.router` تحت `/api/v1` وبيديه حارس حجم 1 MB وهيدر `Cache-Control: no-store` لمنع تخزين البيانات الطبية في الكاش.
2) `app/api/dependencies.py`: بنجيب منه `ServiceContainer` اللي جواه `memory_manager`.
3) `app/db/session.py`: بنجيب منه `AsyncSession` لـ PostgreSQL مع ضمان Rollback لو حصل خطأ.
4) `app/memory/tiered_memory_manager.py`: ده المحرك الفعلي اللي بننادي منه `load_tiered_conversation_memory` و`clear_session_memory`.
5) `app/schemas/memory.py`: بنستورد منه `SessionMemoryResponse` للتحقق وتوثيق رد قراءة الذاكرة.
6) `app/core/config.py` و`logging.py` و`exceptions.py`: للإعدادات واللوجات المنظمة وردود 504 الموحدة.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لفرض مهلة أمان (wait_for) على عمليات قراءة ومسح الذاكرة من Redis وPostgreSQL
import hashlib  # لتوليد بصمة SHA-256 مختصرة لـ session_id في اللوجات علشان متتسربش أرقام هواتف العملاء
import os  # قراءة ADMIN_API_KEY كاحتياطي لو اتضبط في متغيرات البيئة مباشرة
import re  # التحقق الصارم من صيغة session_id ومنع رموز الحقن أو المسافات أو الـ Wildcards
import secrets  # مقارنة مفاتيح الـ API بزمن ثابت (Constant-Time) لمنع هجمات التوقيت (Timing Attacks)
import time  # قياس زمن تنفيذ عمليات الذاكرة بالمللي ثانية لمراقبة أداء Redis وPostgreSQL
from typing import (  # Annotated لصيغة FastAPI الحديثة بدون تحذيرات Ruff، وLiteral لحصر القيمة الثابتة
    Annotated,
    Literal,
)

from fastapi import (  # أدوات المسارات والحماية والتحقق
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Path,
    Request,
    status,
)
from pydantic import BaseModel, Field  # تعريف نموذج رد موثّق ومحدد الأنواع لمسار مسح الذاكرة
from sqlalchemy.ext.asyncio import (
    AsyncSession,  # نوع جلسة PostgreSQL غير المتزامنة لتمريرها لمدير الذاكرة
)

from app.api.dependencies import (  # صندوق الخدمات المشتركة (اللي جواه memory_manager)
    ServiceContainer,
    get_container,
)
from app.core.config import (
    get_settings,  # جلب الإعدادات (ADMIN_API_KEY وهل السيرفر في بيئة الإنتاج)
)
from app.core.exceptions import (
    NahdiRAGError,  # الكلاس الأب لأخطاء المنصة لإرجاع رد 504 موحّد عند انتهاء المهلة
)
from app.core.logging import get_logger  # المسجّل المنظّم (JSON + request_id + فلتر إخفاء الأسرار)
from app.db.session import (
    get_db_session,  # توفير جلسة PostgreSQL نظيفة لكل طلب مع Rollback تلقائي عند أي استثناء
)
from app.schemas.memory import SessionMemoryResponse  # نموذج Pydantic الموثق لرد استعلام الذاكرة

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.api.v1.memory)
router = APIRouter(prefix="/memory", tags=["Conversation Memory"])  # تجميع مسارات الذاكرة تحت /memory وتصنيفها في Swagger

_MEMORY_TIMEOUT_SECONDS = 15.0  # سقف زمني 15 ثانية لقراءة أو مسح الذاكرة علشان ميعلّقش اتصال قاعدة البيانات
_SESSION_ID_REGEX = r"^[A-Za-z0-9._:@+-]{1,128}$"  # يسمح بـ UUID وأرقام واتساب (whatsapp:+966...) ويمنع المسافات والنجوم والحقن بطول 128 كعمود DB
_SESSION_ID_PATTERN = re.compile(_SESSION_ID_REGEX)  # تجهيز التعبير النمطي مرة واحدة عند التحميل لسرعة الفحص


class MemoryClearResponse(BaseModel):  # نموذج رد موثّق لعملية مسح الجلسة (يحافظ على نفس مفاتيح الـ JSON القديمة بالظبط)
    """Confirmation payload returned after clearing a session from Redis and PostgreSQL."""  # وصف النموذج في Swagger

    status: Literal["cleared"] = "cleared"  # تأكيد ثابت إن ذاكرة الجلسة اتمسحت من الطبقتين
    session_id: str = Field(..., description="Identifier of the cleared conversation session.")  # معرف الجلسة اللي اتمسحت


def _session_fingerprint(session_id: str) -> str:  # تحويل معرف الجلسة لبصمة مشفرة قصيرة للوجات علشان أرقام هواتف واتساب متظهرش خام
    """Return a short non-reversible hash of session_id safe for structured logs."""  # وصف الدالة
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:12]  # أول 12 حرف من SHA-256 كافية للربط في اللوجات بدون كشف PII


def _validate_session_id(session_id: str) -> str:  # فحص إضافي لمعرف الجلسة يشتغل حتى لو الدالة اتنادت مباشرة في اختبارات pytest
    """Ensure session_id fits the DB column limit and contains no Redis wildcard or control chars."""  # وصف الدالة
    if not _SESSION_ID_PATTERN.fullmatch(session_id):  # رفض أي معرف فاضي أو أطول من 128 حرف أو فيه رموز خطرة
        raise HTTPException(  # رد 422 واضح للعميل بدون تسجيل النص المرفوض الخام
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,  # كود 422 خطأ تحقق من المدخلات
            detail="Invalid session_id format. Allowed characters: letters, digits, '.', '_', ':', '@', '+', '-' (1-128 chars).",  # شرح الصيغة المقبولة
        )  # نهاية الرفض
    return session_id  # إرجاع المعرف السليم


async def _verify_memory_access(  # حارس حماية بيانات المحادثات الطبية (Fail-Closed في الإنتاج + سماح تحذيري في التطوير المحلي فقط)
    request: Request,  # كائن الطلب لتسجيل المسار عند أي محاولة دخول غير مصرح بها
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,  # قراءة مفتاح المصادقة من هيدر X-API-Key بالصيغة الحديثة
) -> None:  # تسمح بالمرور لو المفتاح سليم أو ترفض فوراً بـ 401/503
    """Enforce X-API-Key on memory endpoints; fail closed in production if ADMIN_API_KEY is unset."""  # وصف الدالة
    settings = get_settings()  # جلب إعدادات السيرفر الحالية من الرام
    expected_key = (settings.admin_api_key or os.getenv("ADMIN_API_KEY") or "").strip()  # قراءة المفتاح المعتمد من الإعدادات أو البيئة
    if not expected_key:  # لو المفتاح مش مضبوط في .env
        if settings.is_production:  # قاعدة أمان شركات (Fail-Closed): ممنوع كشف أو مسح ذاكرة المرضى بدون مفتاح في الإنتاج
            logger.error("memory_admin_api_key_missing_in_production", path=request.url.path)  # تسجيل خطأ أمني حرج
            raise HTTPException(  # إغلاق المسار فوراً بكود 503 حتى يُضبط ADMIN_API_KEY
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # كود 503 الخدمة غير مهيأة أمنياً
                detail="Memory management endpoints are disabled until ADMIN_API_KEY is configured.",  # رسالة واضحة
            )  # نهاية الرفض
        logger.warning("memory_admin_api_key_not_configured_dev_bypass", path=request.url.path)  # تحذير أمني في بيئة التطوير فقط
        return  # السماح مؤقتاً محلياً علشان واجهة Streamlit وrun_all.ps1 ما يتعطلوش أثناء التطوير
    provided_key = (x_api_key or "").strip()  # تنظيف المفتاح القادم في الهيدر
    if not provided_key or not secrets.compare_digest(  # مقارنة آمنة بزمن ثابت على بايتات UTF-8 ضد هجمات التوقيت
        provided_key.encode("utf-8"),  # المفتاح القادم من العميل
        expected_key.encode("utf-8"),  # المفتاح الحقيقي في السيرفر
    ):  # لو المفتاح مفقود أو غير مطابق
        logger.warning("memory_auth_failed", path=request.url.path)  # تسجيل محاولة الوصول المرفوضة بدون طباعة المفتاح نفسه
        raise HTTPException(  # رفض فوري بكود 401 مع هيدر WWW-Authenticate القياسي
            status_code=status.HTTP_401_UNAUTHORIZED,  # كود 401 غير مصرح
            detail="Invalid or missing X-API-Key.",  # رسالة موحدة لا تكشف أي تفاصيل عن المفتاح
            headers={"WWW-Authenticate": "ApiKey"},  # توضيح نوع المصادقة المطلوب للعملاء
        )  # نهاية الرفض


@router.get(  # مسار استعلام ذاكرة جلسة محددة (GET /api/v1/memory/{session_id})
    "/{session_id}",  # معامل المسار الذي يحمل معرف الجلسة
    response_model=SessionMemoryResponse,  # نموذج الرد الموثق في Swagger
    summary="Inspect session memory",  # العنوان المختصر في Swagger
    dependencies=[Depends(_verify_memory_access)],  # تفعيل حارس الحماية قبل قراءة أي بيانات محادثة
)  # نهاية تعريف المسار
async def get_session_memory(  # دالة غير متزامنة تجلب بيانات الجلسة من Redis وPostgreSQL بمهلة أمان
    session_id: Annotated[  # التحقق من معرف الجلسة تلقائياً في FastAPI قبل دخول الدالة
        str,  # نوع المعرف نصي
        Path(min_length=1, max_length=128, pattern=_SESSION_ID_REGEX, description="Conversation session identifier."),  # قيود الطول والنمط في Swagger
    ],  # نهاية تعريف session_id
    db: Annotated[AsyncSession, Depends(get_db_session)],  # حقن جلسة PostgreSQL بالصيغة الحديثة النظيفة
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات (اللي جواه memory_manager)
) -> SessionMemoryResponse:  # ترجّع نموذج ذاكرة الجلسة الكامل
    """Return user dialect profile, rolling summary, and recent turns for a session."""  # وصف المسار
    validated_id = _validate_session_id(session_id)  # فحص مزدوج يحمي الدالة حتى عند الاستدعاء المباشر في الاختبارات
    session_hash = _session_fingerprint(validated_id)  # بصمة آمنة للوجات بدون كشف رقم تليفون العميل
    started_at = time.perf_counter()  # تشغيل ساعة التوقيت لقياس سرعة قراءة الذاكرة
    try:  # تغليف عملية القراءة من Redis + PostgreSQL بمهلة 15 ثانية لمنع التعليق
        memory = await asyncio.wait_for(  # انتظار تحميل الذاكرة بدون تجميد الـ Event Loop
            container.memory_manager.load_tiered_conversation_memory(db, validated_id),  # القراءة من L1 (Redis) وL2 (PostgreSQL)
            timeout=_MEMORY_TIMEOUT_SECONDS,  # سقف المهلة الزمنية
        )  # استلام كائن SessionMemoryResponse
    except TimeoutError as exc:  # لو Redis أو PostgreSQL اتأخروا عن 15 ثانية
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن حتى انتهاء المهلة
        logger.error("session_memory_load_timeout", session_hash=session_hash, latency_ms=elapsed_ms)  # تسجيل العطل بدون PII
        raise NahdiRAGError(  # رد 504 موحد تتولاه مصيدة app/core/exceptions.py
            "Timed out while loading session memory. Please try again shortly.",  # رسالة واضحة وآمنة للعميل
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,  # كود 504 انتهاء مهلة خدمة خلفية
            internal_detail=f"load_tiered_conversation_memory exceeded {_MEMORY_TIMEOUT_SECONDS}s",  # تفاصيل للوج الداخلي فقط
        ) from exc  # ربط سبب الاستثناء الأصلي

    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب زمن القراءة الناجحة
    logger.info("session_memory_loaded", session_hash=session_hash, latency_ms=elapsed_ms)  # تسجيل الحدث بدون طباعة المحتوى الطبي
    return memory  # إرجاع كائن الذاكرة للعميل


@router.delete(  # مسار مسح ذاكرة جلسة محددة بالكامل (DELETE /api/v1/memory/{session_id})
    "/{session_id}",  # معامل المسار
    response_model=MemoryClearResponse,  # نموذج رد موثق يضمن نفس الشكل {"status": "cleared", "session_id": ...}
    summary="Clear session memory from Redis & PostgreSQL",  # العنوان المختصر في Swagger
    dependencies=[Depends(_verify_memory_access)],  # تفعيل حارس الحماية قبل السماح بأي عملية حذف
)  # نهاية تعريف المسار
async def delete_session_memory(  # دالة غير متزامنة تمسح تاريخ وملخص الجلسة من Redis وPostgreSQL بمهلة أمان
    session_id: Annotated[  # التحقق من معرف الجلسة تلقائياً في FastAPI
        str,  # نوع المعرف
        Path(min_length=1, max_length=128, pattern=_SESSION_ID_REGEX, description="Conversation session identifier."),  # قيود الطول والنمط
    ],  # نهاية تعريف session_id
    db: Annotated[AsyncSession, Depends(get_db_session)],  # حقن جلسة PostgreSQL (وتعمل Rollback تلقائي لو حصل خطأ أو Timeout)
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات
) -> MemoryClearResponse:  # ترجّع تأكيد الحذف الموثق
    """Delete all stored turns and rolling summary for the specified session."""  # وصف المسار
    validated_id = _validate_session_id(session_id)  # التحقق المزدوج من صيغة المعرف
    session_hash = _session_fingerprint(validated_id)  # بصمة مشفرة آمنة للوجات بدون PII
    started_at = time.perf_counter()  # بدء قياس زمن عملية الحذف
    try:  # تغليف عملية الحذف بمهلة 15 ثانية لمنع تعليق المعاملة في PostgreSQL
        await asyncio.wait_for(  # انتظار الحذف من الطبقتين بدون تجميد باقي المستخدمين
            container.memory_manager.clear_session_memory(db, validated_id),  # مسح مفاتيح Redis وسجل PostgreSQL للجلسة
            timeout=_MEMORY_TIMEOUT_SECONDS,  # سقف المهلة الزمنية
        )  # اكتمال الحذف
    except TimeoutError as exc:  # لو الحذف عدّى 15 ثانية (ورفع الاستثناء يخلّي get_db_session تعمل rollback تلقائياً)
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن قبل انتهاء المهلة
        logger.error("session_memory_clear_timeout", session_hash=session_hash, latency_ms=elapsed_ms)  # تسجيل العطل
        raise NahdiRAGError(  # رد 504 موحد عبر exceptions.py
            "Timed out while clearing session memory. Please try again shortly.",  # رسالة آمنة للعميل
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,  # كود 504
            internal_detail=f"clear_session_memory exceeded {_MEMORY_TIMEOUT_SECONDS}s",  # تفاصيل للوج الداخلي فقط
        ) from exc  # ربط سبب الاستثناء

    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب زمن الحذف الناجح
    logger.warning("session_memory_cleared", session_hash=session_hash, latency_ms=elapsed_ms)  # تسجيل الحذف كـ warning للمراجعة الرقابية
    return MemoryClearResponse(status="cleared", session_id=validated_id)  # إرجاع التأكيد الموثق بنفس الشكل القديم
