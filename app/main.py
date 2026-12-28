"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/main.py` ده هو "نقطة الدخول الرئيسية ومركز القيادة" لتطبيق FastAPI
في منصة صيدليات النهدي — هو اللي بيشغّله `uvicorn app.main:app` جوه Docker
ويجمع كل طبقات المشروع في نظام واحد متماسك:
1) إدارة دورة حياة التطبيق (`app_lifespan`): يضبط السجلات المنظمة، يفحص أمان
   الإعدادات، يبني حاوية الخدمات الوحيدة (`ServiceContainer`)، يهيّئ جداول
   PostgreSQL ومجموعة Qdrant بالتوازي وقت الإقلاع، ويقفل كل الاتصالات بنظافة
   عند إيقاف الحاوية (Graceful Shutdown).
2) مصنع التطبيق (`create_application`): يبني تطبيق FastAPI، يضبط CORS بأمان،
   يشغّل Middleware تتبع الطلبات (`X-Request-ID`) وهيدرات الحماية الأمنية،
   يربط معالجات الأخطاء الموحّدة وراوتر `/api/v1`، ويقدّم مسار `/metrics` لـ Prometheus.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) إصلاح الأخطاء الخفية في النسخة السابقة:
   - حذف الاستيراد المكرر وغير المستخدم (`AsyncIterator` وتكرار `Awaitable, Callable`)
     اللي كان هيعمل تحذير/خطأ في Ruff الصارم.
   - إضافة إغلاق `container.whatsapp_service.close()` وقت إيقاف السيرفر علشان
     جراج اتصالات `httpx.AsyncClient` بتاع Meta/Twilio يتقفل بنظافة مع باقي الخدمات.
2) تسريع وتحصين الإقلاع والإيقاف ضد التهنيج (Bounded Startup & Graceful Shutdown):
   - فرض مهلة 15 ثانية على تهيئة PostgreSQL وQdrant وقت الإقلاع علشان لو خدمة
     لسه بتقوم في Docker، السيرفر ميعلّقش للأبد ويفتح `/health/live` بنظافة.
   - تشغيل إغلاق الخدمات الخمسة (`whatsapp_service`, `groq_client`, `qdrant_store`,
     `redis_client`, `postgres_engine`) بالتوازي وبمهلة 5 ثواني لكل خدمة علشان
     الإيقاف يخلص قبل مهلة `SIGTERM` بتاعة Docker (10 ثواني).
3) تأمين الإنتاج ومسار `/metrics` والـ Middleware:
   - إخفاء Swagger (`/docs` و`/redoc` و`/openapi.json`) تلقائياً في بيئة الإنتاج
     (`is_production`) ما لم يُفعّل صراحةً عبر `ENABLE_API_DOCS=true`.
   - ربط `/metrics` بدالة `export_prometheus_metrics()` الجديدة من `app/core/metrics.py`
     لدعم تشغيل عدة Workers (`PROMETHEUS_MULTIPROC_DIR`) تلقائياً، مع دعم اختياري
     لحماية المسار بـ `METRICS_API_KEY` (مقارنة ثابتة الزمن) وهيدر `Cache-Control: no-store`.
   - ترتيب `CORSMiddleware` كطبقة خارجية (Outermost) علشان حتى ردود الأخطاء
     والرفض تاخد ترويسات CORS صح في المتصفح، مع تخزين `request.state.request_id`
     وإضافة هيدر `Strict-Transport-Security` تلقائياً في الإنتاج فوق HTTPS.

إزاي الملف ده مربوط بباقي المشروع؟
1) `docker/Dockerfile.api` و`docker-compose.yml`: يشغّلان `uvicorn app.main:app`.
2) `app/api/dependencies.py`: بنستورد منه `build_service_container` لبناء الخدمات وحقنها في `app.state.container`.
3) `app/api/v1/router.py`: بنربط منه `api_v1_router` تحت البادئة `/api/v1`.
4) `app/core/` (`config`, `logging`, `exceptions`, `metrics`, `security`): الإعدادات واللوجات والأخطاء والمقاييس والمقارنة الآمنة.
5) `app/db/session.py`: بنستورد منه `initialize_database_tables` و`close_database_engine`.
==============================================================================
"""  # وصف معماري وأمني شامل لدور نقطة الدخول الرئيسية في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لدعم بايثون 3.11+ بدون مشاكل ترتيب التعريفات
)

import asyncio  # لتشغيل تهيئة وإغلاق الخدمات بالتوازي (gather) وفرض مهل زمنية (wait_for) وترحيل التجميع لخيط جانبي
import os  # لقراءة أعلام التشغيل الاختيارية مثل ENABLE_API_DOCS وMETRICS_API_KEY في الإنتاج
import re  # لفحص ترويسة X-Request-ID بنمط صارم يمنع حقن السجلات (Log Injection)
import time  # قياس زمن معالجة كل طلب HTTP بدقة عالية بالمللي ثانية
from collections.abc import (  # أنواع المولّد غير المتزامن ودالة call_next بدون تكرار
    AsyncGenerator,
    Awaitable,
    Callable,
)
from contextlib import (
    asynccontextmanager,  # تحويل دالة async تحتوي yield إلى مدير دورة حياة للتطبيق (lifespan)
)
from uuid import uuid4  # توليد رقم تتبع فريد عشوائي للطلبات التي لا تحمل X-Request-ID صالحاً

import structlog  # تسجيل أحداث منظمة (JSON) وربط بيانات الطلب عبر contextvars
from fastapi import (  # إطار FastAPI وكائنا الطلب والاستجابة وأكواد الحالة القياسية
    FastAPI,
    Request,
    Response,
    status,
)
from fastapi.middleware.cors import (
    CORSMiddleware,  # وسيط ضبط النطاقات المسموح لها باستدعاء الـ API من المتصفح
)
from fastapi.responses import (
    JSONResponse,  # لإرجاع رد 401 منظم لو مسار /metrics محمي بـ METRICS_API_KEY والمفتاح خاطئ
)

from app.api.dependencies import (
    build_service_container,  # بناء حاوية الخدمات المشتركة (Groq وQdrant وRedis وWhatsApp)
)
from app.api.v1.router import api_v1_router  # الموجه الجامع لكل مسارات الإصدار الأول (/api/v1)
from app.core.config import get_settings  # جلب نسخة الإعدادات الواحدة (Singleton) من الرام
from app.core.exceptions import (
    register_exception_handlers,  # تسجيل معالجات الأخطاء الموحدة لحماية تفاصيل السيرفر
)
from app.core.logging import (  # تهيئة السجلات المنظمة وإنشاء مسجل أحداث
    configure_structured_logging,
    get_logger,
)
from app.core.metrics import (
    export_prometheus_metrics,  # تصدير المقاييس بدعم تلقائي للعملية الواحدة وتعدد الـ Workers
)
from app.core.security import (
    constant_time_equals,  # مقارنة ثابتة الزمن للتحقق من مفتاح /metrics الاختياري ضد Timing Attacks
)
from app.db.session import (  # تهيئة جداول PostgreSQL وإغلاق اتصالاته
    close_database_engine,
    initialize_database_tables,
)

logger = get_logger(__name__)  # إنشاء مسجل أحداث خاص بملف main.py

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")  # السماح بحروف وأرقام ونقطة وشرطة بطول 1 إلى 64 فقط لمنع Log Injection
_ALLOWED_CORS_METHODS: list[str] = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]  # طرق HTTP المسموحة للمتصفح صراحةً
_ALLOWED_CORS_HEADERS: list[str] = ["Authorization", "Content-Type", "X-API-Key", "X-Request-ID"]  # الهيدرات المسموحة بالطلب
_QUIET_PATHS: frozenset[str] = frozenset({"/metrics", "/api/v1/health/ready", "/api/v1/health/live"})  # مسارات فحص متكررة نخفض ضجيجها في اللوج
_STARTUP_DEP_TIMEOUT_SECONDS = 15.0  # سقف مهلة تهيئة PostgreSQL وQdrant وقت الإقلاع لمنع تعليق تشغيل الحاوية
_SHUTDOWN_CLOSE_TIMEOUT_SECONDS = 5.0  # سقف مهلة إغلاق كل خدمة وقت الإيقاف لضمان الخروج النظيف قبل SIGKILL من Docker


async def _run_bounded_bootstrap(dep_name: str, coro: Awaitable[object]) -> None:  # تشغيل تهيئة خدمة واحدة بمهلة أمان واضحة
    """Run one startup bootstrap task within a bounded timeout so startup never hangs indefinitely."""  # وصف الدالة
    await asyncio.wait_for(coro, timeout=_STARTUP_DEP_TIMEOUT_SECONDS)  # انتظار التهيئة بحد أقصى 15 ثانية
    logger.info("startup_dependency_ready", dependency=dep_name)  # توثيق جاهزية الخدمة وقت الإقلاع


async def _safe_close(service_name: str, close_coro: Awaitable[object]) -> None:  # إغلاق كل خدمة بشكل مستقل وبمهلة أمان
    """Close a single dependency safely with a timeout so one hung socket never blocks shutdown."""  # وصف الدالة
    try:  # محاولة إغلاق الخدمة ضمن مهلة 5 ثواني
        await asyncio.wait_for(close_coro, timeout=_SHUTDOWN_CLOSE_TIMEOUT_SECONDS)  # إغلاق محدد المهلة
    except TimeoutError:  # تسجيل انتهاء المهلة دون تعطيل إغلاق باقي الخدمات
        logger.warning(  # تحذير منظم
            "shutdown_dependency_close_timeout",  # اسم الحدث
            dependency=service_name,  # اسم الخدمة
            timeout_seconds=_SHUTDOWN_CLOSE_TIMEOUT_SECONDS,  # المهلة المنقضية
        )  # نهاية التسجيل
    except Exception as exc:  # التقاط أي خطأ وقت الإغلاق بدون إسقاط تسلسل الـ Shutdown
        logger.warning(  # تسجيل التحذير واستكمال إغلاق باقي الخدمات
            "shutdown_dependency_close_failed",  # اسم الحدث
            dependency=service_name,  # اسم الخدمة
            error_type=exc.__class__.__name__,  # نوع الخطأ
            error=str(exc),  # التفاصيل
        )  # نهاية التسجيل


def _should_expose_api_docs(is_production: bool) -> bool:  # تحديد هل نفتح Swagger وOpenAPI (مفتوحة في التطوير ومقفولة في الإنتاج افتراضياً)
    """Disable public Swagger/ReDoc in production unless ENABLE_API_DOCS is explicitly enabled."""  # وصف الدالة
    if not is_production:  # في التطوير والاختبار نفتح /docs دايماً لسهولة العمل
        return True  # السماح بالتوثيق
    return os.environ.get("ENABLE_API_DOCS", "").strip().lower() in {"1", "true", "yes"}  # في الإنتاج تُفتح فقط بقرار صريح


def _is_metrics_authorized(request: Request) -> bool:  # التحقق من مفتاح /metrics الاختياري بمقارنة ثابتة الزمن إذا كان مضبوطاً في البيئة
    """Authorize /metrics scraping when optional METRICS_API_KEY is configured."""  # وصف الدالة
    expected_key = os.environ.get("METRICS_API_KEY", "").strip()  # قراءة المفتاح الاختياري (فارغ افتراضياً لتوافق Docker/Prometheus)
    if not expected_key:  # لو غير مضبوط يظل المسار متاحاً لشبكة Prometheus الداخلية بدون كسر أي إعداد قائم
        return True  # السماح بالسحب
    header_key = (request.headers.get("X-API-Key") or "").strip()  # دعم التمرير عبر X-API-Key
    if header_key and constant_time_equals(header_key, expected_key):  # مقارنة آمنة ضد Timing Attacks
        return True  # مصرح به
    auth_header = (request.headers.get("Authorization") or "").strip()  # دعم التمرير عبر Authorization: Bearer <token> القياسي في Prometheus
    if auth_header.lower().startswith("bearer "):  # فحص بادئة Bearer
        bearer_token = auth_header[7:].strip()  # استخراج التوكن
        if bearer_token and constant_time_equals(bearer_token, expected_key):  # مقارنة آمنة
            return True  # مصرح به
    return False  # رفض أي سحب غير مصرح به عند تفعيل METRICS_API_KEY


@asynccontextmanager  # تحويل دالة الإقلاع والإغلاق لمدير سياق غير متزامن يفهمه FastAPI
async def app_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:  # إدارة الإقلاع المتوازي والإغلاق النظيف لكل خدمات المنصة
    """Initialize shared services on startup and close all pools cleanly on shutdown."""  # وصف الدالة
    settings = get_settings()  # جلب الإعدادات المحققة مسبقاً من الرام
    configure_structured_logging(settings.log_level)  # ضبط شكل ومستوى السجلات قبل طباعة أي سجل

    for issue in settings.validate_runtime_security():  # تشغيل فحص الأمان المعرّف داخل config.py
        logger.warning("runtime_security_warning", issue=issue)  # طباعة أي إعداد ناقص أو غير آمن كتحذير في اللوج

    container = build_service_container()  # إنشاء كائنات الخدمات المشتركة مرة واحدة لكل السيرفر
    app.state.container = container  # تخزين الحاوية داخل التطبيق لتستخدمها باقي المسارات عبر get_container

    bootstrap_results = await asyncio.gather(  # تشغيل تهيئة PostgreSQL وQdrant معاً بالتوازي بمهلة 15 ثانية لتسريع الإقلاع
        _run_bounded_bootstrap("postgres", initialize_database_tables()),  # التأكد من جاهزية جداول PostgreSQL للذاكرة الدائمة
        _run_bounded_bootstrap("qdrant", container.qdrant_store.ensure_collection_exists()),  # التأكد من وجود مجموعة المتجهات في Qdrant
        return_exceptions=True,  # إرجاع أي خطأ كعنصر داخل القائمة بدل إسقاط السيرفر أو تعطيل الخدمة الأخرى
    )  # انتظار انتهاء التهيئتين معاً

    failed_deps: list[str] = []  # قائمة لحفظ أسماء الخدمات التي لم تجهز بعد لحظة الإقلاع
    for dep_name, result in zip(("postgres", "qdrant"), bootstrap_results, strict=True):  # ربط كل نتيجة باسم خدمتها
        if isinstance(result, BaseException) and not isinstance(result, Exception):  # عدم ابتلاع إشارات الإيقاف الحرجة مثل Ctrl+C
            raise result  # إعادة تمرير الإشارة للنظام فوراً
        if isinstance(result, Exception):  # إذا فشلت هذه الخدمة وحدها وقت الإقلاع
            failed_deps.append(dep_name)  # إضافتها لقائمة المؤجلات (وسيرصدها /health/ready حتى تتعافى)
            logger.warning(  # تسجيل السبب دون إسقاط التطبيق
                "startup_dependency_bootstrap_deferred",  # اسم الحدث
                dependency=dep_name,  # اسم الخدمة
                error_type=result.__class__.__name__,  # نوع الخطأ
                error=str(result),  # التفاصيل
            )  # نهاية التسجيل

    logger.info(  # تسجيل حدث بدء التشغيل بصيغة منظمة للمراقبة بدون كشف أي رقم هاتف أو سر
        "nahdi_rag_service_started",  # اسم الحدث الثابت
        env=settings.app_env,  # بيئة التشغيل الحالية
        whatsapp_provider=settings.whatsapp_provider,  # مزود الواتساب النشط
        whatsapp_configured=bool(settings.whatsapp_business_number),  # مؤشر فقط هل الرقم مضبوط في .env
        qdrant_collection=settings.qdrant_collection_name,  # اسم مجموعة Qdrant النشطة
        api_docs_enabled=_should_expose_api_docs(settings.is_production),  # توثيق حالة Swagger في اللوج
        deferred_dependencies=failed_deps,  # الخدمات المتأخرة وقت الإقلاع (تكون فارغة عند الجاهزية الكاملة)
    )  # نهاية سجل الإقلاع

    try:  # ضمان تنفيذ قسم الإغلاق في finally حتى عند حدوث خطأ غير متوقع
        yield  # هنا يفتح السيرفر أبوابه ويستقبل الطلبات حتى يصله أمر إيقاف (SIGTERM / Ctrl+C)
    finally:  # الإغلاق الآمن المتوازي (Graceful Shutdown) لكل مجمّعات الاتصالات بمهلة 5 ثواني لكل خدمة
        await asyncio.gather(  # إغلاق كل الخدمات بالتوازي للانتهاء بسرعة قبل مهلة SIGTERM بتاعة Docker
            _safe_close("whatsapp_service", container.whatsapp_service.close()),  # إغلاق httpx Pool بتاع Meta/Twilio
            _safe_close("groq_client", container.groq_client.close()),  # إغلاق اتصالات HTTP لعميل Groq
            _safe_close("qdrant_store", container.qdrant_store.close()),  # إغلاق عميل Qdrant
            _safe_close("redis_client", container.redis_client.close()),  # إغلاق جراج اتصالات Redis
            _safe_close("postgres_engine", close_database_engine()),  # إغلاق جراج اتصالات PostgreSQL
        )  # اكتمال إغلاق جميع الخدمات
        app.state.container = None  # تصفير مرجع الحاوية بعد الإغلاق النظيف
        logger.info("nahdi_rag_service_stopped")  # تسجيل اكتمال إغلاق كل الخدمات


def create_application() -> FastAPI:  # مصنع التطبيق (Application Factory): يبني ويضبط نسخة FastAPI كاملة للإنتاج
    """Build and configure the FastAPI application instance with security middleware and routers."""  # وصف الدالة
    settings = get_settings()  # جلب الإعدادات اللازمة لضبط العنوان وCORS والتوثيق وبادئة المسارات
    expose_docs = _should_expose_api_docs(settings.is_production)  # إخفاء Swagger في الإنتاج افتراضياً لحماية سطح الهجوم

    app = FastAPI(  # إنشاء كائن تطبيق FastAPI
        title=settings.app_name,  # عنوان التطبيق داخل توثيق Swagger
        version="1.0.0",  # رقم إصدار الـ API
        description=(  # وصف المنصة داخل /docs بدون تضمين أي بيانات خاصة أو أرقام هواتف
            "Production-grade Advanced RAG Platform for Nahdi Pharmacies (KSA) featuring "  # تعريف عام بالمنصة
            "Hybrid Qdrant Search (Dense + BM25 RRF), Cross-Encoder Reranking, Groq LLM, "  # قدرات البحث والتوليد
            "Saudi/Egyptian/English Dialect Adaptation, Tiered Redis+PostgreSQL Memory, "  # دعم اللهجات والذاكرة
            "and WhatsApp Business integration."  # تكامل واتساب للأعمال
        ),  # نهاية الوصف
        docs_url="/docs" if expose_docs else None,  # تعطيل Swagger UI تلقائياً في الإنتاج ما لم يُفعّل صراحةً
        redoc_url="/redoc" if expose_docs else None,  # تعطيل ReDoc في الإنتاج
        openapi_url="/openapi.json" if expose_docs else None,  # تعطيل مخطط OpenAPI العام في الإنتاج
        lifespan=app_lifespan,  # ربط دالة دورة الحياة بالتطبيق
    )  # نهاية إنشاء FastAPI

    @app.middleware("http")  # يُسجّل قبل CORSMiddleware ليصبح CORS هو الطبقة الخارجية (Outermost) فيشمل ردود الأخطاء أيضاً
    async def attach_request_correlation_id(  # نقطة تفتيش لكل طلب HTTP: رقم تتبع آمن + قياس زمن + ترويسات أمان المتصفح
        request: Request,  # كائن الطلب القادم من المستخدم
        call_next: Callable[[Request], Awaitable[Response]],  # الدالة التي تمرر الطلب للمسار الفعلي وترجع الرد
    ) -> Response:  # ترجع استجابة HTTP النهائية
        raw_request_id = request.headers.get("X-Request-ID", "").strip()  # قراءة رقم التتبع إن أرسله العميل أو Reverse Proxy
        request_id = raw_request_id if _REQUEST_ID_PATTERN.fullmatch(raw_request_id) else str(uuid4())  # اعتماده فقط لو سليم وإلا توليد جديد
        request.state.request_id = request_id  # حفظه في request.state ليصل إليه أي مسار أو معالج أخطاء بسهولة
        started_at = time.perf_counter()  # تسجيل لحظة دخول الطلب بدقة عالية

        structlog.contextvars.clear_contextvars()  # مسح أي بيانات قديمة عالقة من طلب سابق
        structlog.contextvars.bind_contextvars(  # إرفاق بيانات الطلب تلقائياً بكل سجل سيُطبع أثناء معالجته
            request_id=request_id,  # رقم تتبع الطلب
            method=request.method,  # نوع الطلب (GET/POST/...)
            path=request.url.path,  # المسار المطلوب (بدون Query Params لتفادي تسريب توكنات أو أرقام)
        )  # نهاية ربط السياق
        try:  # ضمان تنظيف السياق في finally مهما كانت النتيجة
            response = await call_next(request)  # تمرير الطلب للمسار الفعلي وانتظار الرد بدون تعطيل باقي المستخدمين
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب زمن المعالجة بالمللي ثانية
            response.headers["X-Request-ID"] = request_id  # إرجاع رقم التتبع في الرد لتسهيل تشخيص أي مشكلة
            response.headers.setdefault("X-Content-Type-Options", "nosniff")  # منع المتصفح من تخمين نوع المحتوى وتنفيذ سكربت ضار
            response.headers.setdefault("X-Frame-Options", "DENY")  # منع وضع صفحات الـ API داخل iframe للحماية من Clickjacking
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")  # تقليل تسريب تفاصيل الرابط عند التحويل
            response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")  # تعطيل صلاحيات المتصفح غير اللازمة
            forwarded_proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()  # فحص البروتوكول خلف Reverse Proxy
            if settings.is_production and (request.url.scheme == "https" or forwarded_proto == "https"):  # تفعيل HSTS في الإنتاج فوق HTTPS فقط
                response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")  # إلزام المتصفح بـ HTTPS لمدة سنة
            if request.url.path not in _QUIET_PATHS:  # تجاهل تسجيل مسارات الفحص المتكررة في كل ثانية لتقليل ضجيج اللوج
                logger.info("http_request_completed", status_code=response.status_code, latency_ms=elapsed_ms)  # تسجيل الكود والزمن
            return response  # إرجاع الرد النهائي للمستخدم
        except Exception:  # التقاط أي خطأ غير متوقع لتسجيله مع request_id قبل تمريره لمعالجات FastAPI
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن حتى لحظة الخطأ
            logger.exception("http_request_unhandled_error", latency_ms=elapsed_ms)  # تسجيل تفاصيل الخطأ والزمن
            raise  # إعادة رفع الخطأ لتعالجه FastAPI
        finally:  # تُنفّذ دائماً بعد الرد أو بعد الخطأ
            structlog.contextvars.clear_contextvars()  # مسح بيانات الطلب من السياق لمنع اختلاطه بأي طلب آخر

    cors_origins = settings.cors_origins_list  # استخراج قائمة النطاقات المسموحة من .env
    app.add_middleware(  # إضافتها أخيراً فتكون الطبقة الخارجية (Outermost) لضمان وجود ترويسات CORS حتى على ردود الخطأ
        CORSMiddleware,  # الوسيط الرسمي لـ CORS داخل FastAPI
        allow_origins=cors_origins,  # السماح فقط بالنطاقات المحددة
        allow_credentials=("*" not in cors_origins),  # تعطيل credentials تلقائياً إذا وُجد '*' لتجنب مخالفة معيار CORS
        allow_methods=_ALLOWED_CORS_METHODS,  # تحديد طرق HTTP المسموحة صراحةً
        allow_headers=_ALLOWED_CORS_HEADERS,  # تحديد الهيدرات المسموحة بالطلب
        expose_headers=["X-Request-ID"],  # السماح للمتصفح بقراءة رقم تتبع الطلب من الرد
    )  # نهاية ضبط CORS

    register_exception_handlers(app)  # تفعيل معالجات الأخطاء الموحدة لتحويل الأعطال لردود JSON نظيفة وآمنة
    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)  # ربط كل مسارات الإصدار الأول تحت البادئة /api/v1

    @app.get("/metrics", include_in_schema=False)  # مسار مقاييس Prometheus (مخفي عن توثيق Swagger ويدعم تعدد العمليات تلقائياً)
    async def prometheus_metrics(request: Request) -> Response:  # دالة تصدير المقاييس عند استدعاء أداة المراقبة
        if not _is_metrics_authorized(request):  # التحقق من المفتاح الاختياري METRICS_API_KEY لو مفعّل في الإنتاج
            return JSONResponse(  # رد 401 منظم بدون تسريب أي مقاييس داخلية
                status_code=status.HTTP_401_UNAUTHORIZED,  # كود غير مصرح
                content={"error": "Unauthorized", "detail": "Valid metrics API key is required."},  # رسالة واضحة
                headers={"Cache-Control": "no-store"},  # منع تخزين رد الخطأ
            )  # نهاية رد الرفض
        payload, media_type = await asyncio.to_thread(export_prometheus_metrics)  # التجميع المتزامن في Thread جانبي لعدم تجميد Event Loop
        return Response(  # إرجاع المقاييس بصيغة Prometheus القياسية مع منع الكاش
            content=payload,  # نص المقاييس المجمّع
            media_type=media_type,  # ترويسة CONTENT_TYPE_LATEST القياسية
            headers={"Cache-Control": "no-store"},  # منع أي Proxy من تخزين لقطة مقاييس قديمة
        )  # نهاية رد المقاييس

    return app  # إرجاع التطبيق الجاهز للتشغيل أو الاختبار


app = create_application()  # النسخة الرسمية التي يشغّلها Uvicorn: uvicorn app.main:app
