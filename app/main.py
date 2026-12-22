from __future__ import annotations  # تأجيل قراءة أنواع البيانات لدعم بايثون 3.11+ بدون مشاكل ترتيب التعريفات

# Run Server: uvicorn app.main:app --host
import asyncio  # gather Thread to_thread بتشغل الموديل علي التوازي علشان مفيش خطوه تستني خطوه
import re  #   X-Request-ID   لمنع حقن اللوجات  
import time  # قياس زمن معالجة كل طلب HTTP بدقة عالية
from collections.abc import AsyncIterator, Awaitable, Callable  # أنواع المولد غير المتزامن ودالة call_next
from contextlib import asynccontextmanager  # تحويل دالة async تحتوي على yield إلى مدير دورة حياة للتطبيق
from uuid import uuid4  # توليد رقم تتبع فريد عشوائي للطلبات التي لا تحمل X-Request-ID صالحاً

import structlog  # تسجيل أحداث منظمة (JSON) وربط بيانات الطلب عبر contextvars
from fastapi import FastAPI, Request, Response  # إطار FastAPI وكائنا الطلب والاستجابة
from fastapi.middleware.cors import CORSMiddleware  # وسيط ضبط النطاقات المسموح لها باستدعاء  API من المتصفح
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest  # تصدير مقاييس الأداء بصيغة يفهمها Prometheus

from app.api.dependencies import build_service_container  # بناء حاوية الخدمات المشتركة (Groq وQdrant وRedis)
from app.api.v1.router import api_v1_router  # الموجه الجامع لكل مسارات الإصدار الأول (/api/v1)
from app.core.config import get_settings  # جلب نسخة الإعدادات الواحدة (Singleton) من الرام
from app.core.exceptions import register_exception_handlers  # تسجيل معالجات الأخطاء الموحدة لحماية تفاصيل السيرفر
from app.core.logging import configure_structured_logging, get_logger  # تهيئة السجلات المنظمة وإنشاء مسجل أحداث
from app.db.session import close_database_engine, initialize_database_tables  # تهيئة جداول PostgreSQL وإغلاق اتصالاته

from collections.abc import AsyncGenerator, Awaitable, Callable
logger = get_logger(__name__)  # إنشاء مسجل أحداث خاص بملف main.py
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")  # السماح بحروف وأرقام ونقطة وشرطة بطول 1 إلى 64 فقط
_ALLOWED_CORS_METHODS: list[str] = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]  # طرق HTTP المسموحة للمتصفح
_ALLOWED_CORS_HEADERS: list[str] = ["Authorization", "Content-Type", "X-API-Key", "X-Request-ID"]  # الهيدرات المسموحة بالطلب
_QUIET_PATHS: frozenset[str] = frozenset({"/metrics", "/api/v1/health/ready", "/api/v1/health/live"})  # مسارات فحص متكررة نخفض ضجيجها في اللوج


async def _safe_close(service_name: str, close_coro: Awaitable[object]) -> None:  # إغلاق كل خدمة بشكل مستقل حتى لا يمنع تعثر واحدة إغلاق الباقي
    try:  # محاولة انتظار إغلاق الخدمة بأمان
        await close_coro  # تسليم التحكم  Event Loop حتى تُغلق الاتصالات المفتوحة
    except Exception as exc:  # التقاط أي خطأ وقت الإغلاق
        logger.warning("shutdown_dependency_close_failed", dependency=service_name, error=str(exc))  # تسجيل التحذير واستكمال إغلاق باقي الخدمات


@asynccontextmanager
async def app_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    settings = get_settings()  # جلب الإعدادات المحققة مسبقاً من الرام
    configure_structured_logging(settings.log_level)  # ضبط شكل ومستوى السجلات قبل طباعة أي سجل

    for issue in settings.validate_runtime_security():  # تشغيل فحص الأمان المعرّف داخل config.py
        logger.warning("runtime_security_warning", issue=issue)  # طباعة أي إعداد ناقص أو غير آمن كتحذير في اللوج

    container = build_service_container()  # إنشاء كائنات الخدمات المشتركة مرة واحدة لكل السيرفر
    app.state.container = container  # تخزين الحاوية داخل التطبيق لتستخدمها باقي المسارات عبر get_container

    bootstrap_results = await asyncio.gather(  # تشغيل تهيئة PostgreSQL وQdrant معاً في نفس اللحظة لتسريع الإقلاع
        initialize_database_tables(),  # التأكد من جاهزية جداول PostgreSQL للذاكرة الدائمة
        container.qdrant_store.ensure_collection_exists(),  # التأكد من وجود مجموعة المتجهات داخل Qdrant
        return_exceptions=True,  # إرجاع أي خطأ كعنصر داخل القائمة بدل إيقاف السيرفر أو تعطيل الخدمة الأخرى
    )  # انتظار انتهاء التهيئتين معاً

    failed_deps: list[str] = []  # قائمة لحفظ أسماء الخدمات التي لم تجهز بعد لحظة الإقلاع
    for dep_name, result in zip(("postgres", "qdrant"), bootstrap_results, strict=True):  # ربط كل نتيجة باسم خدمتها
        if isinstance(result, BaseException) and not isinstance(result, Exception):  # عدم ابتلاع إشارات الإيقاف الحرجة مثل Ctrl+C
            raise result  # إعادة تمرير الإشارة للنظام فوراً
        if isinstance(result, Exception):  # إذا فشلت هذه الخدمة وحدها وقت الإقلاع
            failed_deps.append(dep_name)  # إضافتها لقائمة المؤجلات
            logger.warning("startup_dependency_bootstrap_deferred", dependency=dep_name, error=str(result))  # تسجيل السبب دون إسقاط التطبيق

    logger.info(  # تسجيل حدث بدء التشغيل بصيغة منظمة للمراقبة
        "nahdi_rag_service_started",  # اسم الحدث الثابت
        env=settings.app_env,  # بيئة التشغيل الحالية
        whatsapp_provider=settings.whatsapp_provider,  # مزود الواتساب النشط بدون كشف رقم الهاتف في اللوج
        whatsapp_configured=bool(settings.whatsapp_business_number),  # مؤشر فقط هل الرقم مضبوط في .env
        qdrant_collection=settings.qdrant_collection_name,  # اسم مجموعة Qdrant النشطة
        deferred_dependencies=failed_deps,  # الخدمات المتأخرة وقت الإقلاع (تكون فارغة عند الجاهزية الكاملة)
    )  # نهاية سجل الإقلاع

    try:  # ضمان تنفيذ قسم الإغلاق في finally حتى عند حدوث خطأ غير متوقع
        yield  # هنا يفتح السيرفر أبوابه ويستقبل الطلبات حتى يصله أمر إيقاف
    finally:  # يبدأ الإغلاق الآمن (Graceful Shutdown) عند إيقاف الحاوية
        await _safe_close("groq_client", container.groq_client.close())  # إغلاق اتصالات HTTP لعميل Groq
        await _safe_close("qdrant_store", container.qdrant_store.close())  # إغلاق عميل Qdrant
        await _safe_close("redis_client", container.redis_client.close())  # إغلاق اتصالات Redis
        await _safe_close("postgres_engine", close_database_engine())  # إغلاق تجمع اتصالات PostgreSQL
        logger.info("nahdi_rag_service_stopped")  # تسجيل اكتمال إغلاق كل الخدمات


def create_application() -> FastAPI:  # مصنع التطبيق (Application Factory): يبني ويضبط نسخة FastAPI كاملة
    settings = get_settings()  # جلب الإعدادات اللازمة لضبط العنوان وCORS وبادئة المسارات
    app = FastAPI(  # إنشاء كائن تطبيق FastAPI
        title=settings.app_name,  # عنوان التطبيق داخل توثيق Swagger
        version="1.0.0",  # رقم إصدار الـ API
        description=(  # وصف المنصة داخل /docs بدون تضمين أي بيانات خاصة أو أرقام هواتف
            "Production-grade Advanced RAG Platform for Nahdi Pharmacies (KSA) featuring "  # تعريف عام بالمنصة
            "Hybrid Qdrant Search (Dense + BM25 RRF), Cross-Encoder Reranking, Groq LLM, "  # قدرات البحث والتوليد
            "Saudi/Egyptian/English Dialect Adaptation, Tiered Redis+PostgreSQL Memory, "  # دعم اللهجات والذاكرة
            "and WhatsApp Business integration."  # تكامل واتساب للأعمال
        ),  # نهاية الوصف
        lifespan=app_lifespan,  # ربط دالة دورة الحياة بالتطبيق
    )  # نهاية إنشاء FastAPI

    cors_origins = settings.cors_origins_list  # استخراج قائمة النطاقات المسموحة من .env
    app.add_middleware(  # تفعيل حماية CORS للطلبات القادمة من المتصفحات
        CORSMiddleware,  # الوسيط الرسمي لـ CORS داخل FastAPI
        allow_origins=cors_origins,  # السماح فقط بالنطاقات المحددة
        allow_credentials=("*" not in cors_origins),  # تعطيل credentials تلقائياً إذا وُجد '*' لتجنب خطأ المتصفحات والأمان
        allow_methods=_ALLOWED_CORS_METHODS,  # تحديد طرق HTTP المسموحة صراحةً
        allow_headers=_ALLOWED_CORS_HEADERS,  # تحديد الهيدرات المسموحة بالطلب
        expose_headers=["X-Request-ID"],  # السماح للمتصفح بقراءة رقم تتبع الطلب من الرد
    )  # نهاية ضبط CORS

    @app.middleware("http")  # نقطة تفتيش يمر عليها كل طلب HTTP قبل الدخول للمسار وقبل خروج الرد
    async def attach_request_correlation_id(  # دالة تولد/تتحقق من X-Request-ID وتقيس الزمن وتضيف هيدرات الأمان
        request: Request,  # كائن الطلب القادم من المستخدم
        call_next: Callable[[Request], Awaitable[Response]],  # الدالة التي تمرر الطلب للمسار الفعلي وترجع الرد
    ) -> Response:  # ترجع استجابة HTTP النهائية
        raw_request_id = request.headers.get("X-Request-ID", "").strip()  # قراءة رقم التتبع إن أرسله العميل
        request_id = raw_request_id if _REQUEST_ID_PATTERN.fullmatch(raw_request_id) else str(uuid4())  # اعتماده فقط لو سليم وإلا توليد رقم جديد
        started_at = time.perf_counter()  # تسجيل لحظة دخول الطلب بدقة عالية
        structlog.contextvars.clear_contextvars()  # مسح أي بيانات قديمة عالقة من طلب سابق
        structlog.contextvars.bind_contextvars(  # إرفاق بيانات الطلب تلقائياً بكل سجل سيُطبع أثناء معالجته
            request_id=request_id,  # رقم تتبع الطلب
            method=request.method,  # نوع الطلب (GET/POST/...)
            path=request.url.path,  # المسار المطلوب
        )  # نهاية ربط السياق
        try:  # ضمان تنظيف السياق في finally مهما كانت النتيجة
            response = await call_next(request)  # تمرير الطلب للمسار الفعلي وانتظار الرد بدون تعطيل باقي المستخدمين
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب زمن المعالجة بالمللي ثانية
            response.headers["X-Request-ID"] = request_id  # إرجاع رقم التتبع في الرد لتسهيل تشخيص أي مشكلة
            response.headers.setdefault("X-Content-Type-Options", "nosniff")  # منع المتصفح من تخمين نوع المحتوى وتنفيذ سكربت ضار
            response.headers.setdefault("X-Frame-Options", "DENY")  # منع وضع صفحات الـ API داخل iframe للحماية من Clickjacking
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")  # تقليل تسريب تفاصيل الرابط عند التحويل
            if request.url.path not in _QUIET_PATHS:  # تجاهل تسجيل مسارات المراقبة المتكررة في كل ثانية
                logger.info("http_request_completed", status_code=response.status_code, latency_ms=elapsed_ms)  # تسجيل كود الحالة والزمن مع request_id تلقائياً
            return response  # إرجاع الرد للمستخدم
        except Exception:  # التقاط أي خطأ غير متوقع لتسجيله قبل تمريره لمعالجات FastAPI
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن حتى لحظة الخطأ
            logger.exception("http_request_unhandled_error", latency_ms=elapsed_ms)  # تسجيل تفاصيل الخطأ والزمن مع request_id
            raise  # إعادة رفع الخطأ لتعالجه FastAPI
        finally:  # تُنفّذ دائماً بعد الرد أو بعد الخطأ
            structlog.contextvars.clear_contextvars()  # مسح بيانات الطلب من السياق لمنع اختلاطها بأي طلب آخر

    register_exception_handlers(app)  # تفعيل معالجات الأخطاء الموحدة لتحويل الأعطال لردود JSON نظيفة وآمنة
    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)  # ربط كل مسارات الإصدار الأول تحت البادئة /api/v1

    @app.get("/metrics", include_in_schema=False)  # مسار مقاييس Prometheus (مخفي عن توثيق Swagger)
    async def prometheus_metrics() -> Response:  # دالة تصدير المقاييس عند استدعاء أداة المراقبة
        payload = await asyncio.to_thread(generate_latest)  # تنفيذ التجميع المتزامن في Thread جانبي لعدم تجميد Event Loop
        return Response(content=payload, media_type=CONTENT_TYPE_LATEST)  # إرجاع المقاييس بصيغة Prometheus القياسية

    return app 


app = create_application() # uvicorn app.main:app