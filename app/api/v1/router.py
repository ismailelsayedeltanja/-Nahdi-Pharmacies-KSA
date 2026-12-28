"""
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/router.py` ده هو "لوحة توزيع وتأمين الإصدار الأول (API v1 Gateway)" —
بدل ما يكون مجرد سطور بتجمع الـ 5 راوترات وخلاص، بنحوّله هنا لبوابة بروداكشن حقيقية بتعمل
4 حاجات شغل شركات قبل ما أي طلب يوصل لكود الشات أو الذاكرة أو واتساب:
1) حماية ضد هجمات إغراق الذاكرة (DoS / OOM): كل مجموعة مسارات لها سقف حجم محدد للطلب
   (مثلاً 1 MB للذاكرة و2 MB لواتساب و15 MB للشات بالصور و50 MB لرفع ملفات PDF)؛ لو حد بعت
   طلب أضخم أو هيدر Content-Length مضروب بيترفض فوراً بكود 413 أو 400 قبل ما يتحمّل في الرام.
2) حماية خصوصية البيانات الطبية (Healthcare Cache Control): بنضيف هيدر `Cache-Control: no-store`
   علشان المتصفحات أو البروكسيات متخزّنش أسئلة أدوية وأعراض العملاء في الكاش، وعلشان فحوصات
   `/health/ready` تفضل لحظية ومحدش يقرأ حالة قديمة متخزّنة.
3) كشف تعارض المسارات وقت الإقلاع (Fail-Fast Collision Check): لو مطورين اتنين عملوا نفس
   المسار ونفس الـ Method بالغلط، السيرفر يكتشفها ويوقف فوراً بدل ما مسار يخفي التاني بصمت.
4) توثيق موحّد لردود الأخطاء في OpenAPI/Swagger يطابق شكل الردود اللي بنرجعها في `exceptions.py`.

ليه مفيش `async def` أو `await` هنا؟
لأن فحص هيدر `Content-Length` وضبط هيدرات `Response` وتجميع الراوترات عمليات فورية في الرام
بدون أي انتظار شبكة أو قاعدة بيانات؛ فكتابتها دوال خفيفة وسريعة بتخلي FastAPI يشغّلها بدون
أي حمل إضافي على الـ Event Loop.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/main.py`: بيستورد `api_v1_router` ويركّبه تحت البادئة `/api/v1` (اللي جاية من `config.py`).
2) `app/core/exceptions.py`: شكل نموذج `ErrorResponse` هنا بيطابق بالظبط الـ JSON اللي بترجعه مصايد الأخطاء.
3) الـ 5 راوترات الفرعية داخل `app/api/v1/`:
   - `health.py`: فحوصات جاهزية وحياة السيرفر لـ Docker وKubernetes (`/health/live`, `/health/ready`).
   - `chat.py`: محادثات الـ RAG النصية وبالصور (`/chat`, `/chat/vision`).
   - `ingest.py`: رفع وفهرسة ملفات المعرفة وبث التقدم الحي وإدارة Qdrant (`/ingest/...`).
   - `memory.py`: قراءة ملخصات وتاريخ الجلسات من Redis وPostgreSQL (`/memory/...`).
   - `whatsapp.py`: استقبال والتحقق من رسايل Meta Cloud API وTwilio (`/whatsapp/...`).
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

from collections.abc import (
    Callable,  # نوع الدالة الراجعة من مصنع حارس حجم الطلبات (_make_body_size_guard)
)
from dataclasses import (
    dataclass,  # لتعريف مواصفة ربط كل راوتر (اسمه + الكائن + سقف الحجم المسموح) بشكل نظيف
)
from typing import Any  # نوع مرن لقاموس توصيفات أخطاء OpenAPI اللي بيطلبه FastAPI

from fastapi import (  # أدوات بناء الموجهات والحماية والـ Dependencies
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.routing import (
    APIRoute,  # لفحص المسارات المسجلة فعلياً والتأكد من عدم وجود أي تعارض بينها
)
from pydantic import (  # تعريف نموذج خطأ موحد يظهر باحترافية في توثيق Swagger/OpenAPI
    BaseModel,
    Field,
)

from app.api.v1 import (  # استيراد الـ 5 وحدات الأساسية اللي بتمثل خدمات الإصدار الأول
    chat,
    health,
    ingest,
    memory,
    whatsapp,
)
from app.core.logging import (
    get_logger,  # المسجّل المنظم لتسجيل رفض الطلبات الضخمة أو المشبوهة كأحداث أمنية
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.api.v1.router)

_API_VERSION = "v1"  # رقم إصدار الـ API اللي بنرجعه في الهيدر لتسهيل التتبع لو طلعنا v2 مستقبلاً
_BYTES_PER_MB = 1024 * 1024  # ثابت واضح لتحويل الميجابايت لبايت بدون أرقام سحرية غامضة في الكود
_HTTP_413_PAYLOAD_TOO_LARGE = 413  # كود HTTP القياسي لرفض الطلبات الضخمة (ثابت رقمي لتجنب فروق إصدارات Starlette)

_HEALTH_MAX_BODY_BYTES = 16 * 1024  # 16 KB كحد أقصى لمسارات الصحة (أصلاً GET بدون body لكن بنقفلها احتياطاً)
_MEMORY_MAX_BODY_BYTES = 1 * _BYTES_PER_MB  # 1 MB كحد أقصى لمسارات قراءة/تحديث الذاكرة
_WHATSAPP_MAX_BODY_BYTES = 2 * _BYTES_PER_MB  # 2 MB كحد أقصى لرسائل Webhook القادمة من Meta أو Twilio
_CHAT_MAX_BODY_BYTES = 15 * _BYTES_PER_MB  # 15 MB كحد أقصى للشات (يكفي النص + صور الأدوية في /chat/vision)
_INGEST_MAX_BODY_BYTES = 50 * _BYTES_PER_MB  # 50 MB كحد أقصى لرفع ملفات PDF وDOCX في مسارات الفهرسة


class ErrorResponse(BaseModel):  # نموذج Pydantic يوثّق شكل رد الخطأ الموحد في Swagger ليطابق app/core/exceptions.py
    """Standardized error payload returned by Nahdi RAG API v1 handlers."""  # وصف النموذج في التوثيق

    error: str = Field(..., description="Machine-readable error class name.")  # اسم نوع الخطأ (مثل RateLimitExceededError)
    detail: str = Field(..., description="Safe human-readable error description.")  # رسالة واضحة وآمنة للعميل
    request_id: str | None = Field(default=None, description="Correlation ID for log tracing.")  # رقم التتبع للبحث في لوجات Docker


_COMMON_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {  # خريطة ردود الأخطاء القياسية الموثقة أوتوماتيك لكل مسارات v1
    400: {"model": ErrorResponse, "description": "Malformed request or invalid headers."},  # طلب أو هيدر بصيغة غير صالحة
    413: {"model": ErrorResponse, "description": "Request payload exceeds route size limit."},  # حجم الطلب أكبر من السقف المسموح
    422: {"model": ErrorResponse, "description": "Request payload validation failed."},  # نقص أو خطأ نوع في الحقول المرسلة
    429: {"model": ErrorResponse, "description": "Rate limit exceeded."},  # تجاوز الحد المسموح للطلبات في الدقيقة
    500: {"model": ErrorResponse, "description": "Unexpected internal server error."},  # خطأ داخلي غير متوقع بدون تسريب تفاصيل
    502: {"model": ErrorResponse, "description": "Upstream LLM or WhatsApp gateway error."},  # عطل في خدمة خارجية (Groq/Meta/Twilio)
    503: {"model": ErrorResponse, "description": "Vector store or service dependency unavailable."},  # عطل مؤقت في Qdrant أو التهيئة
}  # نهاية خريطة ردود الأخطاء الموحدة


@dataclass(frozen=True, slots=True)  # هيكل مقفول وخفيف يربط كل راوتر باسمه وسقف الحجم الأمني الخاص به
class _RouterMountSpec:  # مواصفة تركيب راوتر فرعي واحد داخل بوابة v1
    """Declarative mounting spec pairing a sub-router with its security guardrails."""  # وصف الكلاس

    name: str  # اسم منطقي للراوتر يُستخدم في اللوجات ورسائل كشف التعارض
    router: APIRouter  # كائن APIRouter المستورد من الملف الفرعي
    max_body_bytes: int  # الحد الأقصى المسموح لحجم جسم الطلب بالبايت لحماية الرام من الإغراق


def _apply_security_response_headers(response: Response) -> None:  # Dependency بتنفذ مع كل طلب لإضافة هيدرات الخصوصية والإصدار
    """Prevent proxy/browser caching of medical data and expose the active API version."""  # وصف الدالة
    response.headers.setdefault("Cache-Control", "no-store, no-cache, must-revalidate")  # منع تخزين الأسئلة الطبية أو حالة الصحة في أي كاش
    response.headers.setdefault("Pragma", "no-cache")  # دعم التوافق العكسي لمنع الكاش في بروكسيات HTTP/1.0 القديمة
    response.headers.setdefault("X-API-Version", _API_VERSION)  # توضيح إصدار الـ API النشط في كل استجابة للتتبع والرقابة


def _make_body_size_guard(route_group: str, max_bytes: int) -> Callable[[Request], None]:  # مصنع يولّد حارس حجم مخصص لكل مجموعة مسارات
    """Build a FastAPI dependency that rejects malformed or oversized Content-Length headers."""  # وصف المصنع

    def _verify_content_length(request: Request) -> None:  # الدالة الفعلية اللي بتتفحّص الهيدر قبل ما FastAPI يقرأ جسم الطلب في الرام
        raw_length = request.headers.get("content-length")  # قراءة حجم الطلب المعلن في الهيدر (غير حساس لحالة الأحرف في Starlette)
        if raw_length is None:  # الطلبات اللي بدون جسم (زي GET) أو بنقل chunked مفيهاش content-length فبتعدّي طبيعي
            return  # السماح باستكمال الطلب
        try:  # محاولة تحويل النص لرقم صحيح لاكتشاف أي هيدر مضروب أو محاولة HTTP Request Smuggling
            content_length = int(raw_length.strip())  # إزالة المسافات والتحويل لرقم صحيح
        except ValueError as exc:  # لو المهاجم بعت نص غير رقمي في Content-Length
            logger.warning(  # تسجيل المحاولة المشبوهة في اللوجات الأمنية
                "invalid_content_length_header",  # اسم الحدث الأمني
                route_group=route_group,  # المجموعة اللي استقبلت الطلب
                path=request.url.path,  # المسار المستهدف
            )  # نهاية التسجيل
            raise HTTPException(  # رفض الطلب فوراً بكود 400 قبل ما يدخل للمعالجة
                status_code=status.HTTP_400_BAD_REQUEST,  # كود 400 طلب تالف
                detail="Invalid Content-Length header.",  # رسالة واضحة وآمنة
            ) from exc  # ربط سبب الاستثناء للوضوح
        if content_length < 0:  # رفض أي حجم بالسالب لأنه غير قانوني في بروتوكول HTTP
            logger.warning("negative_content_length_header", route_group=route_group, path=request.url.path)  # تسجيل الحدث الأمني
            raise HTTPException(  # رفض فوري بكود 400
                status_code=status.HTTP_400_BAD_REQUEST,  # كود 400
                detail="Content-Length cannot be negative.",  # رسالة آمنة
            )  # نهاية الرفض
        if content_length > max_bytes:  # لو حجم الطلب أكبر من السقف المسموح للمجموعة دي
            logger.warning(  # تسجيل محاولة تجاوز الحجم لحماية السيرفر ومراقبة أي هجوم إغراق
                "request_payload_too_large",  # اسم الحدث الأمني
                route_group=route_group,  # اسم المجموعة (chat/memory/ingest/whatsapp)
                path=request.url.path,  # المسار
                content_length=content_length,  # الحجم الفعلي اللي العميل حاول يبعته
                max_bytes=max_bytes,  # السقف المسموح به
            )  # نهاية التسجيل
            raise HTTPException(  # رفض الطلب فوراً بكود 413 قبل استهلاك الرام والـ CPU
                status_code=_HTTP_413_PAYLOAD_TOO_LARGE,  # كود 413: جسم الطلب أكبر من المسموح
                detail=f"Request payload exceeds the maximum allowed size ({max_bytes // _BYTES_PER_MB or 1} MB).",  # رسالة واضحة بدون كشف تفاصيل داخلية
            )  # نهاية الرفض

    return _verify_content_length  # إرجاع الحارس المجهّز ليُربط بـ Depends على الراوتر الفرعي


def _assert_no_route_collisions(router: APIRouter) -> None:  # حارس جودة وقت الإقلاع يمنع تسجيل مسارين بنفس الـ Method والـ Path بالغلط
    """Fail fast at startup if two sub-routers register the same HTTP method and path."""  # وصف الدالة
    seen: dict[tuple[str, str], str] = {}  # قاموس يسجل كل (Method, Path) واسم الدالة اللي حجزته أولاً
    for route in router.routes:  # المرور على كل المسارات المجمّعة جوه api_v1_router
        if not isinstance(route, APIRoute):  # فحص مسارات HTTP فقط وتجاهل أي WebSocket أو Mount خاص
            continue  # الانتقال للمسار التالي
        for method in sorted(route.methods or ()):  # المرور على كل Methods المسجلة للمسار (GET/POST/DELETE...)
            key = (method, route.path)  # المفتاح الفريد لكل نقطة نهاية (Endpoint)
            if key in seen:  # لو لقينا نفس الـ Method والـ Path متسجلين قبل كده
                raise RuntimeError(  # إيقاف الإقلاع فوراً بخطأ واضح بدل ما مسار يغطّي على التاني في صمت
                    f"Duplicate API v1 route detected for {method} {route.path}: "  # توضيح المسار المتكرر
                    f"'{seen[key]}' collides with '{route.name}'."  # ذكر اسم الدالتين المتعارضتين لتصليحهم فوراً
                )  # نهاية خطأ التعارض
            seen[key] = route.name  # تسجيل المسار كمحجوز باسم دالته


_ROUTER_MOUNTS: tuple[_RouterMountSpec, ...] = (  # القائمة الرسمية المرتبة لكل راوترات الإصدار الأول وحدود أمانها
    _RouterMountSpec(name="health", router=health.router, max_body_bytes=_HEALTH_MAX_BODY_BYTES),  # 1) فحوصات الجاهزية والحياة
    _RouterMountSpec(name="chat", router=chat.router, max_body_bytes=_CHAT_MAX_BODY_BYTES),  # 2) شات الـ RAG النصي وبالصور
    _RouterMountSpec(name="ingest", router=ingest.router, max_body_bytes=_INGEST_MAX_BODY_BYTES),  # 3) رفع وفهرسة ملفات المعرفة
    _RouterMountSpec(name="memory", router=memory.router, max_body_bytes=_MEMORY_MAX_BODY_BYTES),  # 4) استعلام وإدارة ذاكرة الجلسات
    _RouterMountSpec(name="whatsapp", router=whatsapp.router, max_body_bytes=_WHATSAPP_MAX_BODY_BYTES),  # 5) بوابة Webhook لواتساب
)  # tuple ثابتة غير قابلة للتعديل أثناء التشغيل


def build_api_v1_router() -> APIRouter:  # مصنع يبني ويؤمّن الموجه الجامع للإصدار الأول (سهل الاستدعاء في الاختبارات كمان)
    """Assemble and harden the aggregated API v1 router with guards and collision checks."""  # وصف المصنع
    router = APIRouter(  # إنشاء الموجه الأب لكل مسارات /api/v1
        dependencies=[Depends(_apply_security_response_headers)],  # تطبيق هيدرات منع الكاش ورقم الإصدار على كل مسار في v1
        responses=_COMMON_ERROR_RESPONSES,  # توثيق ردود الأخطاء القياسية أوتوماتيك في Swagger لكل المسارات
    )  # نهاية إنشاء الموجه الأب
    for spec in _ROUTER_MOUNTS:  # تركيب كل راوتر فرعي مع حارس الحجم المخصص لطبيعة شغله
        router.include_router(  # دمج مسارات الراوتر الفرعي داخل الموجه الجامع بدون تغيير أي مسار أو بادئة
            spec.router,  # كائن الراوتر الفرعي نفسه
            dependencies=[Depends(_make_body_size_guard(spec.name, spec.max_body_bytes))],  # ربط حارس الحجم قبل دخول أي طلب للراوتر ده
        )  # نهاية تركيب الراوتر الفرعي
    _assert_no_route_collisions(router)  # التحقق الفوري من عدم وجود أي مسار مكرر قبل تسليم الموجه لـ main.py
    return router  # إرجاع الموجه الجاهز والمؤمّن


api_v1_router = build_api_v1_router()  # النسخة الرسمية اللي بيستوردها app/main.py بالسطر: from app.api.v1.router import api_v1_router
