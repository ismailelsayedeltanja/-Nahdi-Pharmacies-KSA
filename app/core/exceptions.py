"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/core/exceptions.py` ده هو "غرفة الطوارئ ومركز ترجمة الأخطاء" بتاع السيرفر كله —
بدل ما أي عطل في Qdrant أو Groq أو واتساب يوقع الطلب ويرجع للمستخدم صفحة Error غامضة
أو يفضح تفاصيل الكود وقاعدة البيانات، الملف ده بيلقط كل خطأ ويحوّله لرد JSON موحد ونضيف
وكود HTTP صح (زي 429 أو 502 أو 503) ويسجّله في اللوجات برقم الطلب (`request_id`).

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/main.py`: بينادي `register_exception_handlers(app)` وقت بناء التطبيق علشان يركّب المصايد دي على FastAPI.
2) `app/core/logging.py`: بنجيب منه `get_logger` علشان نسجّل الأعطال كـ JSON، وفلتر الأسرار هناك بينضّفها أوتوماتيك.
3) `app/rag/qdrant_store.py`: بيرمي `VectorStoreError` (503) لو سيرفر Qdrant واقع أو فشل البحث.
4) `app/rag/groq_client.py`: بيرمي `LLMGenerationError` (502) لو Groq فشل حتى بعد محاولات الإعادة.
5) `app/memory/redis_client.py` ومسارات الشات: بيرموا `RateLimitExceededError` (429) لو العميل عدّى حد الطلبات.
6) `app/integrations/whatsapp/*`: بيرموا `WhatsAppDeliveryError` (502) لو إرسال رسالة الواتساب فشل.
==============================================================================
"""  # وصف شامل للملف في أول سطر علشان بايثون يحفظه رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف علشان يشتغل بسلاسة على بايثون 3.11+
)

from typing import Any  # نوع مرن لقيم القواميس اللي بنبنيها في رد الـ JSON

import structlog  # نستخدمه هنا لقراءة request_id اللي الـ Middleware حطه في contextvars
from fastapi import (  # FastAPI وكائن الطلب وأكواد HTTP القياسية (422, 429, 502, 503, 500)
    FastAPI,
    Request,
    status,
)
from fastapi.exceptions import (
    RequestValidationError,  # الخطأ اللي FastAPI بترميه لما العميل يبعت JSON ناقص أو نوعه غلط
)
from fastapi.responses import JSONResponse  # الكلاس اللي بيرجّع رد HTTP بصيغة JSON للعميل

from app.core.logging import get_logger  # جلب مسجّل السجلات المنظمة من ملف logging.py

logger = get_logger(__name__)  # إنشاء مسجّل خاص بملف الأخطاء علشان نعرف في اللوج إن الخطأ اتلقط هنا


class NahdiRAGError(Exception):  # الكلاس الأب لكل أخطاء المشروع؛ لو أي كلاس ورث منه هيتلقط تلقائي في معالج واحد
    """Base exception for the Nahdi Advanced RAG platform."""  # وصف الكلاس الأب

    def __init__(  # دالة البناء اللي بتستقبل تفاصيل الخطأ عند رميه بـ raise
        self,  # النسخة الحالية من الخطأ
        message: str,  # الرسالة الآمنة اللي هتظهر للمستخدم في الرد
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,  # كود HTTP الافتراضي 500 لو الكلاس الابن مغيروش
        *,  # أي معامل بعد النجمة لازم يتبعت بالاسم فقط علشان ميحصلش لخبطة مع الكود القديم
        internal_detail: str | None = None,  # تفاصيل تقنية زيادة تتسجل في اللوج بس ومتتبعّتش للمستخدم حماية للأمان
        headers: dict[str, str] | None = None,  # هيدرات HTTP إضافية تتبعت مع الرد (زي Retry-After مع كود 429)
    ) -> None:  # دالة __init__ دايماً بترجع None
        super().__init__(message)  # تمرير الرسالة لكلاس Exception الأصلي علشان str(exc) تشتغل طبيعي
        self.message = message  # حفظ الرسالة الآمنة عشان المعالج يحطها في حقل detail
        self.status_code = status_code  # حفظ كود الحالة عشان المعالج يرجّعه في رد HTTP
        self.internal_detail = internal_detail  # حفظ التفاصيل الداخلية عشان تتطبع في اللوجات وقت التشخيص
        self.headers = headers  # حفظ الهيدرات الإضافية (لو None فالمعالج مش هيضيف حاجة)


class RateLimitExceededError(NahdiRAGError):  # خطأ مخصص لما مستخدم أو جلسة تتعدى سقف الطلبات في الدقيقة
    """Raised when a user or session exceeds the configured rate limit."""  # وصف الخطأ

    def __init__(  # بناء خطأ تجاوز الحد مع الحفاظ على التوافق لو اتنادى بدون أي معاملات
        self,  # النسخة الحالية
        message: str = "Rate limit exceeded. Please try again shortly.",  # رسالة افتراضية واضحة ومؤدبة للمستخدم
        retry_after: int = 60,  # عدد الثواني اللي ننصح العميل يستناها قبل ما يعيد المحاولة
    ) -> None:  # لا ترجع قيمة
        safe_retry = max(1, int(retry_after))  # ضمان إن قيمة الانتظار رقم صحيح أكبر من أو يساوي ثانية واحدة
        super().__init__(  # استدعاء الكلاس الأب بكود 429 القياسي وهيدر Retry-After
            message,  # تمرير الرسالة
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,  # كود 429 يعني "طلبات كتير، هدّي شوية"
            headers={"Retry-After": str(safe_retry)},  # هيدر HTTP قياسي تفهمه المتصفحات وStreamlit والعملاء تلقائياً
        )  # نهاية التمرير للأب


class VectorStoreError(NahdiRAGError):  # خطأ مخصص لأي فشل في الاتصال أو البحث أو الحفظ داخل Qdrant
    """Raised when Qdrant vector operations fail."""  # وصف الخطأ

    def __init__(  # دالة البناء مع دعم اختياري لتفاصيل داخلية للوجات
        self,  # النسخة الحالية
        message: str,  # وصف المشكلة
        *,  # معاملات بالاسم فقط للحفاظ على توافق الاستدعاءات القديمة
        internal_detail: str | None = None,  # تفاصيل تقنية إضافية للوجات فقط
    ) -> None:  # لا ترجع قيمة
        super().__init__(  # تمرير للأب بكود 503 (الخدمة غير متاحة مؤقتاً)
            message,  # الرسالة
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # 503 معناها قاعدة بيانات المتجهات مش جاهزة دلوقتي
            internal_detail=internal_detail,  # تمرير التفاصيل الداخلية
        )  # نهاية التمرير


class LLMGenerationError(NahdiRAGError):  # خطأ مخصص لما فشل استدعاء Groq حتى بعد كل محاولات الإعادة
    """Raised when Groq LLM inference fails after retries."""  # وصف الخطأ

    def __init__(  # دالة البناء
        self,  # النسخة الحالية
        message: str,  # وصف فشل التوليد
        *,  # معاملات بالاسم فقط
        internal_detail: str | None = None,  # تفاصيل الخطأ الخام من Groq لتسجيلها في اللوج فقط
    ) -> None:  # لا ترجع قيمة
        super().__init__(  # تمرير للأب بكود 502 (بوابة خارجية ردت بخطأ)
            message,  # الرسالة
            status_code=status.HTTP_502_BAD_GATEWAY,  # 502 معناها الخدمة الخارجية اللي بنكّلمها (Groq) هي اللي فشلت
            internal_detail=internal_detail,  # تمرير التفاصيل الداخلية
        )  # نهاية التمرير


class WhatsAppDeliveryError(NahdiRAGError):  # خطأ مخصص لما فشل إرسال رسالة واتساب عبر Meta أو Twilio
    """Raised when sending an outbound WhatsApp message fails."""  # وصف الخطأ

    def __init__(  # دالة البناء
        self,  # النسخة الحالية
        message: str,  # وصف فشل الإرسال
        *,  # معاملات بالاسم فقط
        internal_detail: str | None = None,  # تفاصيل رد Meta/Twilio للوج فقط بدون تسريب للعميل
    ) -> None:  # لا ترجع قيمة
        super().__init__(  # تمرير للأب بكود 502 لأنها خدمة خارجية أيضاً
            message,  # الرسالة
            status_code=status.HTTP_502_BAD_GATEWAY,  # 502 يعكس فشل الاتصال ببوابة الواتساب الخارجية
            internal_detail=internal_detail,  # تمرير التفاصيل الداخلية
        )  # نهاية التمرير


def _get_current_request_id() -> str | None:  # دالة مساعدة تجيب رقم تتبع الطلب المنظّف من سياق structlog
    raw_id = structlog.contextvars.get_contextvars().get("request_id")  # قراءة الرقم اللي main.py فحصه وربطه بالطلب الحالي
    return str(raw_id) if raw_id else None  # ترجّعه كنص لو موجود أو None لو الخطأ حصل خارج طلب HTTP عادي


def _build_error_payload(  # دالة موحّدة تبني شكل جسم الـ JSON لكل الأخطاء علشان العميل يلاقي نفس الهيكل دائماً
    error_name: str,  # اسم نوع الخطأ (مثل RateLimitExceededError)
    detail: str,  # رسالة واضحة تشرح اللي حصل
    extra_errors: list[dict[str, str]] | None = None,  # قائمة أخطاء الحقول في حالة أخطاء التحقق 422 فقط
) -> dict[str, Any]:  # ترجع قاموس جاهز للتحويل إلى JSON
    payload: dict[str, Any] = {"error": error_name, "detail": detail}  # الحقلان الأساسيان الثابتان المتوافقان مع كل الكود والاختبارات
    request_id = _get_current_request_id()  # جلب رقم تتبع الطلب الحالي لربط رد العميل باللوج
    if request_id:  # نضيفه بس لو موجود علشان الرد يفضل نضيف
        payload["request_id"] = request_id  # العميل أو المطور يقدر يبحث بالرقم ده في لوجات Docker في ثانية
    if extra_errors is not None:  # لو فيه أخطاء حقول محددة (في 422)
        payload["errors"] = extra_errors  # نضيفها بشكل مختصر وآمن بدون تسريب البيانات الخام اللي العميل بعتها
    return payload  # إرجاع القاموس النهائي


def register_exception_handlers(app: FastAPI) -> None:  # الدالة اللي main.py بيناديها لتركيب كل مصايد الأخطاء على التطبيق
    """Attach structured JSON exception handlers to the FastAPI application."""  # وصف الدالة

    @app.exception_handler(NahdiRAGError)  # مصيدة #1: تلقط NahdiRAGError وأي خطأ ابن وارث منها تلقائياً
    async def handle_domain_error(  # async def علشان تشتغل على Event Loop بتاع FastAPI بدون ما تجمّد باقي الطلبات
        request: Request,  # كائن الطلب علشان نسجّل المسار اللي حصل فيه الخطأ
        exc: NahdiRAGError,  # كائن الخطأ اللي اترمى ومعاه الرسالة وكود الحالة والهيدرات
    ) -> JSONResponse:  # ترجع رد JSON منظم
        log_method = logger.error if exc.status_code >= 500 else logger.warning  # أخطاء 5xx عطل حقيقي (error)، أما 4xx فمجرد تنبيه (warning)
        log_method(  # تسجيل الحدث في لوجات JSON (ومعاه request_id أوتوماتيك من contextvars)
            "domain_error_handled",  # اسم الحدث الموحد للبحث والمراقبة
            error_type=exc.__class__.__name__,  # اسم كلاس الخطأ (مثلاً VectorStoreError)
            status_code=exc.status_code,  # كود الحالة الراجع
            path=request.url.path,  # المسار اللي وقع فيه الطلب
            detail=exc.message,  # الرسالة الظاهرة للعميل
            internal_detail=exc.internal_detail,  # التفاصيل التقنية الإضافية (تتسجل هنا بس ومتظهرش للعميل)
        )  # نهاية التسجيل
        return JSONResponse(  # بناء وإرجاع الرد النهائي للعميل
            status_code=exc.status_code,  # ضبط كود HTTP المناسب (429 / 502 / 503 / 500)
            content=_build_error_payload(exc.__class__.__name__, exc.message),  # جسم الـ JSON الموحد
            headers=exc.headers,  # إرفاق أي هيدرات إضافية مثل Retry-After في حالة 429
        )  # نهاية الرد

    @app.exception_handler(RequestValidationError)  # مصيدة #2: تلقط أخطاء إدخال البيانات (JSON ناقص أو نوع حقل غلط)
    async def handle_validation_error(  # معالج غير متزامن لأخطاء 422
        request: Request,  # كائن الطلب
        exc: RequestValidationError,  # تفاصيل أخطاء التحقق اللي طلعت من Pydantic
    ) -> JSONResponse:  # ترجع رد 422 نضيف وآمن
        sanitized_errors: list[dict[str, str]] = [  # نجهّز قايمة مختصرة باسم الحقل ورسالة الخطأ بس (بدون إرجاع القيمة الخام input عشان متسربش أسرار)
            {  # كل عنصر يوضح أنهي حقل غلط وإيه السبب
                "field": ".".join(str(part) for part in err.get("loc", ())),  # تجميع مسار الحقل زي body.query بدل قائمة tuples
                "message": str(err.get("msg", "Invalid value")),  # رسالة الخطأ المقروءة
            }  # نهاية العنصر
            for err in exc.errors()  # المرور على جميع أخطاء التحقق المكتشفة
        ]  # نهاية القائمة المنضّفة
        logger.warning(  # تسجيلها كـ warning لأنها غلطة إدخال من العميل مش عطل في السيرفر
            "request_validation_failed",  # اسم الحدث
            path=request.url.path,  # المسار المطلوب
            error_count=len(sanitized_errors),  # عدد الحقول غير الصالحة
        )  # نهاية التسجيل
        return JSONResponse(  # إرجاع رد 422 بنفس الشكل الموحد للمنصة
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,  # كود 422 القياسي لأخطاء التحقق من البيانات
            content=_build_error_payload(  # بناء جسم الرد الموحد
                "RequestValidationError",  # اسم الخطأ
                "Invalid request payload. Please check the submitted fields.",  # رسالة واضحة للمستخدم
                extra_errors=sanitized_errors,  # إرفاق أسماء الحقول المطلوب تصحيحها
            ),  # نهاية جسم الرد
        )  # نهاية الرد

    @app.exception_handler(Exception)  # مصيدة #3 (شبكة الأمان الأخيرة): تلقط أي خطأ مفاجئ غير متوقع في الكود كله
    async def handle_unexpected_error(  # معالج غير متزامن يمنع تسريب Traceback أو تفاصيل قاعدة البيانات للعميل
        request: Request,  # كائن الطلب
        exc: Exception,  # أي استثناء غير معرّف مسبقاً
    ) -> JSONResponse:  # ترجع رد 500 عام وآمن
        logger.exception(  # تسجيل الخطأ كاملاً مع الـ Traceback في اللوجات (وفلتر logging.py بيمسح أي أسرار قبل الطباعة)
            "unhandled_server_exception",  # اسم الحدث الحرج للتنبيه عليه في المراقبة
            error_type=exc.__class__.__name__,  # نوع الاستثناء الحقيقي للتشخيص
            path=request.url.path,  # المسار اللي حصل فيه الانهيار
        )  # نهاية التسجيل
        return JSONResponse(  # إرجاع رسالة عامة للعميل بدون كشف أي تفاصيل داخلية عن السيرفر
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,  # كود 500 خطأ داخلي في السيرفر
            content=_build_error_payload(  # بناء جسم الـ JSON الموحد مع request_id علشان العميل يبلّغنا بيه
                "InternalServerError",  # اسم عام وآمن
                "An unexpected internal error occurred. Please try again later.",  # رسالة آمنة لا تكشف الكود أو قواعد البيانات
            ),  # نهاية جسم الرد
        )  # نهاية الرد
