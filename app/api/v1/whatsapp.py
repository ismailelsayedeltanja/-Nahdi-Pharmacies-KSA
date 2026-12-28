"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/whatsapp.py` ده هو "بوابة استقبال رسايل واتساب للأعمال" —
بيستقبل مكالمات الـ Webhook اللي بتبعتها Meta Cloud API (المزود الأساسي) أو Twilio
(البديل الاحتياطي) أول ما عميل يبعت رسالة على واتساب الصيدلية، ويتحقق من هوية
المرسل بالتشفير، وبعدين يسلّم الرسالة لمهمة خلفية (`BackgroundTasks`) ترد على العميل
عبر محرك الـ RAG — فيرد على Meta/Twilio بـ 200 فوراً خلال أجزاء من الثانية علشان
ما يعملوش Retry ويعيدوا إرسال نفس الرسالة مراراً.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد ثغرة Twilio المفتوحة بدون مصادقة: في الكود القديم مسار `/twilio/webhook`
   كان مفتوح لأي حد على الإنترنت يزور رسايل ويسمّم ذاكرة العملاء ويحرق رصيد Groq!
   ضفنا تحقق رسمي لتوقيع Twilio (`X-Twilio-Signature` بـ HMAC-SHA1) مع مقارنة
   بزمن ثابت (`secrets.compare_digest`) وسياسة Fail-Closed في الإنتاج (503 لو التوكن ناقص).
2) تأمين مصافحة وتوقيع Meta بالكامل:
   - التحقق من `hub.verify_token` بقى بزمن ثابت (`secrets.compare_digest`) + رفض
     فوري لو التوكن مش مضبوط في `.env` + فحص `hub.challenge` بنمط صارم لمنع أي حقن.
   - قفل `/webhook` في الإنتاج (Fail-Closed 503) لو `META_WHATSAPP_APP_SECRET` فاضي
     حتى لو فيه سماح تطويري جوه `security.py`.
3) إزالة تسريب رقم التليفون الشخصي/التجاري: شيلنا الرقم الثابت من الـ docstring
   ووسوم Swagger (`tags`) ومن جسم الرد ومن اللوجات، واستبدلنا أرقام العملاء في
   اللوجات ببصمة مشفرة قصيرة (`SHA-256`) حماية لخصوصية المرضى (PII).
4) حماية الرام ومنع الـ 500 والـ Flood:
   - قراءة متدفقة محدودة بسقف 2 MB (`_read_bounded_body`) بتحمي حتى لو الطلب
     جاي `Transfer-Encoding: chunked` من غير هيدر `Content-Length`.
   - التقاط أخطاء JSON وUTF-8 وPydantic `ValidationError` وإرجاع 400/422 منظّم بدل 500.
   - سقف لعدد الرسايل في الدفعة الواحدة (50 رسالة) لمنع إغراق الـ BackgroundTasks.
5) عزل المهام الخلفية بمهلة زمنية + حفظ `request_id`: غلّفنا تنفيذ المهمة الخلفية
   بدالة `_dispatch_inbound_message` بمهلة 90 ثانية و`bound_logger` علشان أي خطأ
   أو Timeout في الخلفية يتسجل بأمان مع رقم الطلب الأصلي وميضيعش في صمت.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/router.py`: بيركّب `whatsapp.router` تحت `/api/v1` وبيديه حارس حجم 2 MB وهيدرات منع الكاش.
2) `app/core/security.py`: بنستورد منه `verify_meta_webhook_signature` للتحقق من توقيع Meta HMAC-SHA256.
3) `app/core/config.py`: بنجيب منه `whatsapp_verify_token` و`meta_whatsapp_app_secret` و`twilio_auth_token` و`is_production`.
4) `app/api/dependencies.py`: بنجيب منه `ServiceContainer` اللي جواه `whatsapp_service`.
5) `app/integrations/whatsapp/service.py`: فيه `extract_messages_from_meta_payload` و`handle_inbound_whatsapp_message`.
6) `app/schemas/whatsapp.py`: نماذج التحقق `MetaWebhookPayload` و`WhatsAppInboundMessage`.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لفرض مهلة زمنية (wait_for) على المهمة الخلفية لمعالجة رسالة واتساب ومنع تعليقها
import base64  # لترميز ناتج HMAC-SHA1 بصيغة Base64 كما يشترط بروتوكول توقيع Twilio
import hashlib  # لتوليد بصمة SHA-256 لأرقام الهواتف في اللوجات ولحساب HMAC-SHA1 لتوقيع Twilio
import hmac  # لحساب توقيع HMAC-SHA1 المشفر للتحقق من صحة طلبات Twilio Webhook
import json  # لتحويل جسم طلب Meta الخام (raw_body) من bytes إلى قاموس بايثون بأمان
import os  # قراءة TWILIO_AUTH_TOKEN كاحتياطي من البيئة لو لم يكن معرفاً كحقل في Settings
import re  # للتحقق الصارم من صيغة hub.challenge وتنظيف أسماء البروفايل من محارف التحكم
import secrets  # مقارنة التوكنات والتوقيعات بزمن ثابت (Constant-Time) لمنع هجمات التوقيت (Timing Attacks)
import time  # قياس زمن معالجة الرسالة في الخلفية بالمللي ثانية للمراقبة
from typing import (  # Annotated لصيغة FastAPI الحديثة بدون تحذيرات Ruff، وLiteral لحصر القيم الثابتة
    Annotated,
    Literal,
)

import structlog  # لقراءة request_id من contextvars وتمريره للمهمة الخلفية قبل انتهاء الطلب
from fastapi import (  # مكونات FastAPI الأساسية لبناء مسارات الـ Webhook ومعالجة المهام الخلفية
    APIRouter,  # إنشاء موجه مسارات واتساب تحت البادئة /whatsapp
    BackgroundTasks,  # تشغيل معالجة الـ RAG والرد على واتساب في الخلفية بعد الرد الفوري 200 على Meta/Twilio
    Depends,  # حقن صندوق الخدمات المشتركة (ServiceContainer)
    Form,  # استلام حقول النماذج المرسلة من Twilio بصيغة application/x-www-form-urlencoded
    Header,  # قراءة هيدرات التوقيع المشفرة (X-Hub-Signature-256 وX-Twilio-Signature)
    HTTPException,  # إرجاع أكواد رفض واضحة ومنظمة (400/401/403/413/422/503)
    Query,  # قراءة معاملات مصافحة التحقق الخاصة بـ Meta (hub.mode, hub.verify_token, hub.challenge)
    Request,  # قراءة جسم الطلب الخام والتحقق من التوقيع قبل أي تحويل
    Response,  # إرجاع رد نصي (text/plain لـ Meta) أو XML فارغ (application/xml لـ Twilio)
    status,  # أكواد HTTP القياسية
)  # نهاية استيراد مكونات FastAPI
from pydantic import (  # تعريف نموذج رد موثق والتقاط أخطاء بنية payload
    BaseModel,
    Field,
    ValidationError,
)

from app.api.dependencies import (  # صندوق الخدمات المشتركة (whatsapp_service) ودالة جلبه
    ServiceContainer,
    get_container,
)
from app.core.config import get_settings  # جلب إعدادات التشفير والمصادقة وبيئة التشغيل
from app.core.exceptions import (
    NahdiRAGError,  # الكلاس الأب لأخطاء المنصة للتمييز بين الأخطاء المتوقعة وغير المتوقعة في الخلفية
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.core.security import verify_meta_webhook_signature  # دالة التحقق من توقيع Meta HMAC-SHA256
from app.schemas.whatsapp import (  # نماذج التحقق لرسائل Meta وTwilio
    MetaWebhookPayload,
    WhatsAppInboundMessage,
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.api.v1.whatsapp)
router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Integration"])  # إزالة رقم الهاتف من وسم Swagger لحماية الخصوصية

_HTTP_413_PAYLOAD_TOO_LARGE = 413  # ثابت رقمي قياسي لرفض الطلبات الضخمة بدون تعارض إصدارات Starlette
_MAX_WEBHOOK_BODY_BYTES = 2 * 1024 * 1024  # سقف 2 MB لجسم Webhook لحماية الرام حتى في طلبات Transfer-Encoding: chunked
_MAX_MESSAGES_PER_WEBHOOK = 50  # حد أقصى لعدد الرسايل المجدولة من طلب واحد لمنع إغراق قائمة المهام الخلفية
_BACKGROUND_DISPATCH_TIMEOUT_SECONDS = 90.0  # سقف زمني 90 ثانية لمعالجة رسالة واحدة والرد عليها عبر RAG وواتساب
_CHALLENGE_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")  # السماح فقط بصيغة hub.challenge القياسية من Meta ومنع الحقن
_CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x1f\x7f]")  # لاكتشاف وإزالة محارف التحكم والأسطر الجديدة من أسماء الحسابات
_TWILIO_EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'  # رد TwiML قياسي يخبر Twilio باستلام الرسالة بنجاح


class MetaWebhookAckResponse(BaseModel):  # نموذج رد موثق لمسار Meta بدون كشف رقم الهاتف التجاري الخام
    """Acknowledgement returned immediately to Meta Cloud API after queuing inbound messages."""  # وصف النموذج

    status: Literal["accepted"] = "accepted"  # تأكيد قبول الطلب لكي لا تعيد Meta الإرسال
    provider: Literal["meta"] = "meta"  # توضيح المزود المعالج للطلب
    messages_queued: int = Field(..., ge=0, description="Number of inbound messages queued for async processing.")  # عدد الرسايل المجدولة


def _phone_fingerprint(phone: str) -> str:  # تحويل رقم هاتف العميل لبصمة مشفرة قصيرة للوجات لمنع تسريب PII
    """Return a short non-reversible SHA-256 prefix safe for structured logs."""  # وصف الدالة
    return hashlib.sha256(phone.encode("utf-8")).hexdigest()[:12]  # أول 12 حرف كافية لربط الأحداث في اللوج بدون كشف الرقم الحقيقي


def _sanitize_profile_name(name: str | None) -> str | None:  # تنضيفة اسم البروفايل القادم من واتساب من محارف التحكم والطول المفرط
    """Strip control characters and bound length for untrusted sender profile names."""  # وصف الدالة
    if not name:  # لو الاسم فاضي أو None
        return None  # إرجاع None نظيف
    cleaned = _CONTROL_CHARS_PATTERN.sub("", name).strip()[:128]  # حذف محارف التحكم وقص الطول لـ 128 حرف مطابق لعمود DB
    return cleaned or None  # إرجاع الاسم المنضّف أو None لو طلع فاضي بعد التنظيف


async def _read_bounded_body(request: Request, max_bytes: int = _MAX_WEBHOOK_BODY_BYTES) -> bytes:  # قراءة جسم الطلب بسقف حجم صارم
    """Read request body incrementally while enforcing a hard byte ceiling against chunked DoS."""  # وصف الدالة
    buffer = bytearray()  # مخزن مؤقت لتجميع الدفعات القادمة عبر الشبكة
    async for chunk in request.stream():  # قراءة متدفقة دفعة بدفعة بدون تحميل جسم ضخم دفعة واحدة في الرام
        buffer.extend(chunk)  # إضافة الدفعة للمخزن
        if len(buffer) > max_bytes:  # لو المهاجم بعت جسم أضخم من 2 MB عبر chunked encoding بدون Content-Length
            logger.warning("whatsapp_webhook_payload_too_large", path=request.url.path, max_bytes=max_bytes)  # تسجيل الحدث الأمني
            raise HTTPException(  # إيقاف القراءة ورفض الطلب فوراً بكود 413
                status_code=_HTTP_413_PAYLOAD_TOO_LARGE,  # كود 413
                detail=f"Webhook payload exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",  # رسالة آمنة
            )  # نهاية الرفض
    return bytes(buffer)  # إرجاع البايتات الخام بالظبط كما وصلت لحساب توقيع HMAC بدقة


def _compute_twilio_signature(url: str, params: dict[str, str], auth_token: str) -> str:  # تطبيق خوارزمية Twilio الرسمية للتحقق من التوقيع
    """Compute the official Twilio HMAC-SHA1 Base64 signature for a webhook URL and form fields."""  # وصف الدالة
    signing_base = url + "".join(f"{key}{params[key]}" for key in sorted(params.keys()))  # دمج الرابط ثم كل مفتاح+قيمة بترتيب أبجدي صارم
    digest = hmac.new(  # حساب التوقيع المشفر باستخدام مفتاح TWILIO_AUTH_TOKEN السري
        auth_token.encode("utf-8"),  # المفتاح السري كبايتات
        signing_base.encode("utf-8"),  # النص المجمع كبايتات
        hashlib.sha1,  # خوارزمية SHA-1 القياسية المعتمدة رسمياً في بروتوكول Twilio
    ).digest()  # استخراج البصمة الثنائية
    return base64.b64encode(digest).decode("ascii")  # ترميزها Base64 لمقارنتها مع هيدر X-Twilio-Signature


def _verify_twilio_signature(  # التحقق من توقيع Twilio مع دعم وجود السيرفر خلف Nginx/Reverse Proxy يحول HTTPS لـ HTTP داخلياً
    request: Request,  # كائن الطلب لاستخراج الرابط الأصلي وهيدر X-Forwarded-Proto
    form_params: dict[str, str],  # جميع حقول النموذج التي أرسلها Twilio فعلياً (مش بس 4 حقول)
    signature: str | None,  # قيمة هيدر X-Twilio-Signature القادم من الطلب
    auth_token: str,  # مفتاح TWILIO_AUTH_TOKEN السري من الإعدادات
) -> bool:  # ترجّع True فقط لو التوقيع مطابق 100%
    """Validate X-Twilio-Signature using constant-time comparison across direct and proxy-forwarded schemes."""  # وصف الدالة
    provided = (signature or "").strip()  # تنظيف التوقيع القادم من الهيدر
    if not provided:  # رفض فوري لو الهيدر غايب أو فاضي
        return False  # توقيع غير صالح
    direct_url = str(request.url)  # الرابط المباشر كما وصل لـ FastAPI
    candidate_urls = [direct_url]  # قائمة الروابط المرشحة للمقارنة (محدودة بالرابط الفعلي والـ scheme فقط لمنع Host Spoofing)
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()  # قراءة البروتوكول الأصلي خلف البروكسي
    if forwarded_proto in {"http", "https"} and forwarded_proto != request.url.scheme:  # لو Nginx استقبل HTTPS وحوّله لـ HTTP داخلياً
        candidate_urls.append(str(request.url.replace(scheme=forwarded_proto)))  # إضافة النسخة بالبروتوكول الخارجي اللي Twilio وقّع عليه
    for candidate_url in candidate_urls:  # فحص كل مرشح بمقارنة مشفرة بزمن ثابت
        expected = _compute_twilio_signature(candidate_url, form_params, auth_token)  # حساب التوقيع المتوقع
        if secrets.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):  # مقارنة آمنة ضد Timing Attacks
            return True  # التوقيع سليم وموثق من Twilio
    return False  # رفض الطلب لأن التوقيع غير مطابق


async def _dispatch_inbound_message(  # غلاف بروداكشن للمهمة الخلفية: يحفظ request_id ويفرض Timeout ويعزل الأخطاء بدون PII
    container: ServiceContainer,  # صندوق الخدمات المشتركة (whatsapp_service)
    message: WhatsAppInboundMessage,  # كائن الرسالة الواردة المحقق عبر Pydantic
    request_id: str | None,  # رقم تتبع الطلب الأصلي لربط لوجات الخلفية بلوج الاستقبال
) -> None:  # دالة خلفية لا ترجع قيمة لـ HTTP
    """Process one inbound WhatsApp message asynchronously with timeout, tracing, and safe error isolation."""  # وصف الدالة
    started_at = time.perf_counter()  # بدء قياس زمن المعالجة والرد على العميل
    bound_logger = logger.bind(  # ربط البيانات الأساسية بالمسجّل لأن contextvars بتتمسح بعد انتهاء طلب HTTP
        request_id=request_id,  # الحفاظ على رقم تتبع الطلب
        provider=message.provider,  # المزود (meta أو twilio)
        message_id=message.message_id,  # معرف رسالة واتساب
        sender_hash=_phone_fingerprint(message.from_number),  # بصمة مشفرة بدل رقم هاتف العميل
    )  # نهاية ربط المسجّل
    try:  # عزل أي عطل أو تأخير في المهمة الخلفية علشان متتسربش Tracebacks غير منظمة
        await asyncio.wait_for(  # فرض سقف 90 ثانية للمعالجة الكاملة (RAG + إرسال الرد عبر واتساب)
            container.whatsapp_service.handle_inbound_whatsapp_message(message),  # تشغيل خط الرد الفعلي
            timeout=_BACKGROUND_DISPATCH_TIMEOUT_SECONDS,  # سقف المهلة
        )  # اكتمال المعالجة والرد
        bound_logger.info(  # تسجيل نجاح معالجة الرسالة بدون طباعة نصها الطبي
            "whatsapp_inbound_message_processed",  # اسم الحدث الموحد
            latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن الإجمالي بالمللي ثانية
        )  # نهاية التسجيل
    except TimeoutError:  # لو معالجة الرسالة عدّت 90 ثانية
        bound_logger.error(  # تسجيل العطل كـ error للمراقبة
            "whatsapp_inbound_message_timeout",  # اسم الحدث
            timeout_seconds=_BACKGROUND_DISPATCH_TIMEOUT_SECONDS,  # السقف اللي انتهى
            latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المستغرق
        )  # نهاية التسجيل
    except NahdiRAGError as exc:  # لو حصل خطأ دومين معروف (زي RateLimit أو GroqError أو WhatsAppDeliveryError)
        log_method = bound_logger.error if exc.status_code >= 500 else bound_logger.warning  # تفريق 4xx عن 5xx
        log_method(  # تسجيل التفاصيل داخلياً
            "whatsapp_inbound_domain_error",  # اسم الحدث
            error_type=exc.__class__.__name__,  # نوع الخطأ
            status_code=exc.status_code,  # كود الحالة المنطقي
            detail=exc.message,  # الرسالة الآمنة
            internal_detail=exc.internal_detail,  # التفاصيل الداخلية للوج فقط
            latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن حتى الخطأ
        )  # نهاية التسجيل
    except Exception as exc:  # شبكة أمان أخيرة لأي خطأ مفاجئ في الخلفية
        bound_logger.exception(  # تسجيل الخطأ الكامل في اللوجات (مع فلتر إخفاء الأسرار في logging.py)
            "whatsapp_inbound_unexpected_error",  # اسم الحدث الحرج
            error_type=exc.__class__.__name__,  # نوع الاستثناء
            latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن حتى الانهيار
        )  # نهاية التسجيل


@router.get("/webhook", summary="Meta WhatsApp Cloud API Webhook Verification")  # مسار مصافحة تفعيل الـ Webhook مع لوحة تحكم Meta
async def verify_meta_whatsapp_webhook(  # دالة التحقق التي تناديها Meta مرة واحدة عند ربط رابط الـ Webhook
    hub_mode: Annotated[str | None, Query(alias="hub.mode", max_length=32)] = None,  # يجب أن تساوي "subscribe"
    hub_verify_token: Annotated[str | None, Query(alias="hub.verify_token", max_length=256)] = None,  # التوكن السري المضبوط في Meta
    hub_challenge: Annotated[str | None, Query(alias="hub.challenge", max_length=128)] = None,  # الرمز العشوائي اللي Meta مستنية نرجعه
) -> Response:  # ترجع hub.challenge كنص صافي عند نجاح التحقق
    """Respond to Meta's webhook verification handshake using constant-time token comparison."""  # وصف المسار
    settings = get_settings()  # جلب الإعدادات المحققة من الرام
    expected_token = (settings.whatsapp_verify_token or "").strip()  # قراءة التوكن المتوقع من .env
    if not expected_token:  # قاعدة Fail-Closed: ممنوع قبول المصافحة لو التوكن مش مضبوط في السيرفر أصلاً
        logger.error("whatsapp_verify_token_not_configured")  # تسجيل الخطأ الإعدادي
        raise HTTPException(  # إرجاع 503 بدل السماح بمطابقة نصين فاضيين
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # كود 503
            detail="WhatsApp webhook verification is not configured.",  # رسالة آمنة
        )  # نهاية الرفض
    provided_token = (hub_verify_token or "").strip()  # تنظيف التوكن القادم من Meta
    token_matches = bool(provided_token) and secrets.compare_digest(  # مقارنة بزمن ثابت لمنع هجمات التوقيت
        provided_token.encode("utf-8"),  # التوكن القادم
        expected_token.encode("utf-8"),  # التوكن الحقيقي
    )  # نتيجة المطابقة
    if hub_mode != "subscribe" or not token_matches:  # رفض أي طلب غير مصرح به أو mode غلط
        logger.warning("whatsapp_webhook_verification_failed", mode=hub_mode)  # تسجيل المحاولة الفاشلة بدون طباعة التوكن
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid WhatsApp verify token.")  # رد 403
    challenge = (hub_challenge or "").strip()  # تنظيف رمز التحدي القادم من Meta
    if not _CHALLENGE_PATTERN.fullmatch(challenge):  # التحقق إن الرمز نصي قياسي لمنع عكس محتوى ضار
        logger.warning("whatsapp_webhook_invalid_challenge")  # تسجيل الرمز المشبوه
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or missing hub.challenge.")  # رد 400
    logger.info("whatsapp_webhook_verified")  # تسجيل نجاح ربط الـ Webhook مع Meta
    return Response(content=challenge, media_type="text/plain; charset=utf-8")  # إرجاع التحدي نص صافي كما تشترط Meta


@router.post(  # مسار استقبال رسايل العملاء من Meta WhatsApp Cloud API (POST /api/v1/whatsapp/webhook)
    "/webhook",  # مسار الاستقبال
    response_model=MetaWebhookAckResponse,  # نموذج رد موثق بدون كشف أرقام هواتف
    summary="Receive Meta WhatsApp Cloud API inbound messages",  # وصف Swagger
)  # نهاية تعريف المسار
async def receive_meta_whatsapp_webhook(  # دالة التحقق من توقيع Meta وجدولة الرسايل للمعالجة في الخلفية
    request: Request,  # كائن الطلب لقراءة البايتات الخام كما وصلت تماماً
    background_tasks: BackgroundTasks,  # جدولة الرد بالـ RAG في الخلفية بعد الرد الفوري بـ 200
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات بالصيغة الحديثة
    x_hub_signature_256: Annotated[str | None, Header(alias="X-Hub-Signature-256", max_length=128)] = None,  # توقيع Meta المشفر
) -> MetaWebhookAckResponse:  # ترجّع تأكيد القبول وعدد الرسايل المجدولة
    """Verify Meta HMAC-SHA256 signature and dispatch inbound WhatsApp messages asynchronously."""  # وصف المسار
    settings = get_settings()  # جلب الإعدادات
    app_secret = (settings.meta_whatsapp_app_secret or "").strip()  # قراءة سر تطبيق Meta من .env
    if not app_secret and settings.is_production:  # قاعدة Fail-Closed في الإنتاج: ممنوع استقبال Webhooks بدون تحقق توقيع
        logger.error("meta_whatsapp_app_secret_missing_in_production")  # تسجيل خطأ أمني حرج
        raise HTTPException(  # إغلاق المسار فوراً بكود 503
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # كود 503
            detail="Meta WhatsApp webhook security is not configured.",  # رسالة آمنة
        )  # نهاية الرفض
    if not app_secret:  # تنبيه واضح في التطوير المحلي فقط لو السر مش مضبوط
        logger.warning("meta_whatsapp_app_secret_not_configured_dev_mode")  # تحذير أمني

    raw_body = await _read_bounded_body(request, _MAX_WEBHOOK_BODY_BYTES)  # قراءة البايتات الخام بسقف 2 MB ضد chunked DoS
    if not verify_meta_webhook_signature(raw_body, x_hub_signature_256, app_secret):  # التحقق التشفيري من توقيع Meta قبل لمس الـ JSON
        logger.warning("meta_webhook_invalid_signature", has_signature=bool(x_hub_signature_256))  # تسجيل المحاولة المرفوضة
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Meta HMAC signature.")  # رفض فوري 401

    try:  # فك ترميز UTF-8 وتحويل الـ JSON بأمان لمنع انهيار 500 على طلبات تالفة
        parsed_json = json.loads(raw_body.decode("utf-8"))  # تحويل البايتات إلى كائن بايثون
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:  # لو الجسم مش UTF-8 أو JSON تالف
        logger.warning("meta_webhook_malformed_json", error_type=exc.__class__.__name__)  # تسجيل الخطأ
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed JSON webhook payload.") from exc  # رد 400
    if not isinstance(parsed_json, dict):  # Meta تبعت دائماً كائن JSON (dict) وليس مصفوفة أو رقم
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Webhook payload must be a JSON object.")  # رد 400

    try:  # التحقق الصارم من هيكل الرسالة عبر نموذج Pydantic
        payload = MetaWebhookPayload.model_validate(parsed_json)  # صيغة Pydantic v2 القياسية للتحقق من البيانات
    except ValidationError as exc:  # تحويل خطأ بنية النموذج لرد 422 واضح بدل 500
        logger.warning("meta_webhook_schema_validation_failed", error_count=len(exc.errors()))  # تسجيل عدد أخطاء البنية فقط بدون نص
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid Meta webhook payload schema.") from exc  # رد 422

    messages = container.whatsapp_service.extract_messages_from_meta_payload(payload)  # استخراج الرسايل القابلة للمعالجة من الـ payload
    if len(messages) > _MAX_MESSAGES_PER_WEBHOOK:  # حماية قائمة المهام الخلفية لو وصلت دفعة ضخمة غير طبيعية
        logger.warning(  # تسجيل الاقتطاع الأمني للمراقبة
            "meta_webhook_batch_truncated",  # اسم الحدث
            received_count=len(messages),  # العدد القادم
            capped_at=_MAX_MESSAGES_PER_WEBHOOK,  # السقف المطبق
        )  # نهاية التسجيل
        messages = messages[:_MAX_MESSAGES_PER_WEBHOOK]  # أخذ الحد الأقصى المسموح فقط

    raw_request_id = structlog.contextvars.get_contextvars().get("request_id")  # التقاط request_id قبل تسليم المهام للخلفية
    request_id = str(raw_request_id) if raw_request_id else None  # تحويله لنص آمن أو None
    for msg in messages:  # جدولة كل رسالة داخل الغلاف المؤمّن بمهلة وتتبع
        background_tasks.add_task(_dispatch_inbound_message, container, msg, request_id)  # تشغيل غير متزامن بعد إرسال رد 200

    logger.info("meta_webhook_accepted", messages_queued=len(messages))  # تسجيل عدد الرسايل المجدولة بدون أي PII
    return MetaWebhookAckResponse(status="accepted", provider="meta", messages_queued=len(messages))  # رد فوري وموثق لـ Meta


@router.post("/twilio/webhook", summary="Receive Twilio WhatsApp inbound messages (fallback)")  # مسار استقبال رسايل Twilio الاحتياطي
async def receive_twilio_whatsapp_webhook(  # دالة التحقق من توقيع Twilio HMAC-SHA1 ومعالجة الرسالة في الخلفية
    request: Request,  # كائن الطلب لقراءة جميع حقول النموذج والرابط الأصلي لحساب توقيع Twilio
    background_tasks: BackgroundTasks,  # جدولة معالجة الـ RAG والرد في الخلفية
    MessageSid: Annotated[str, Form(min_length=1, max_length=64)],  # معرف رسالة Twilio الفريد مع حد طول آمن
    From: Annotated[str, Form(min_length=3, max_length=64)],  # رقم المرسل بصيغة whatsapp:+966...
    Body: Annotated[str, Form(max_length=4096)],  # نص الرسالة بسقف 4096 حرف لمنع هجمات إغراق السياق والذاكرة
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات المشتركة
    ProfileName: Annotated[str | None, Form(max_length=128)] = None,  # اسم بروفايل العميل (اختياري)
    x_twilio_signature: Annotated[str | None, Header(alias="X-Twilio-Signature", max_length=128)] = None,  # توقيع Twilio الرسمي
) -> Response:  # ترجع رد TwiML XML فارغ قياسي
    """Verify Twilio HMAC-SHA1 signature and handle inbound WhatsApp form payloads asynchronously."""  # وصف المسار
    settings = get_settings()  # جلب الإعدادات
    twilio_token = (getattr(settings, "twilio_auth_token", None) or os.getenv("TWILIO_AUTH_TOKEN") or "").strip()  # قراءة سر Twilio
    if not twilio_token:  # لو توكن التحقق مش مضبوط في .env
        if settings.is_production:  # قاعدة Fail-Closed: ممنوع فتح مسار Twilio بدون تحقق توقيع في الإنتاج
            logger.error("twilio_auth_token_missing_in_production")  # تسجيل خطأ أمني حرج
            raise HTTPException(  # إغلاق المسار فوراً بكود 503
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # كود 503
                detail="Twilio WhatsApp webhook security is not configured.",  # رسالة آمنة
            )  # نهاية الرفض
        logger.warning("twilio_auth_token_not_configured_dev_bypass")  # تحذير أمني واضح في بيئة التطوير المحلي فقط
    else:  # في حالة ضبط التوكن: نتحقق من توقيع Twilio على كامل حقول النموذج المرسلة
        raw_form = await request.form()  # Starlette تخزّن النموذج مؤقتاً فتقرأ جميع الحقول التي وقّعت عليها Twilio بدون إعادة قراءة الشبكة
        form_params = {str(key): str(val) for key, val in raw_form.multi_items() if isinstance(val, str)}  # استخراج كل الحقول النصية
        if not _verify_twilio_signature(request, form_params, x_twilio_signature, twilio_token):  # التحقق التشفيري من التوقيع
            logger.warning("twilio_webhook_invalid_signature", has_signature=bool(x_twilio_signature))  # تسجيل المحاولة المرفوضة
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Twilio webhook signature.")  # رفض فوري 401

    cleaned_text = Body.strip()  # إزالة الفراغات الطرفية من نص الرسالة
    if not cleaned_text:  # لو الرسالة جاية فاضية (مثلاً وسائط فقط بدون نص)، نرد TwiML سليم بدون جدولة طلب فارغ لـ Groq
        logger.info("twilio_webhook_empty_body_ignored", message_id=MessageSid, sender_hash=_phone_fingerprint(From))  # تسجيل التجاهل الآمن
        return Response(content=_TWILIO_EMPTY_TWIML, media_type="application/xml; charset=utf-8")  # إغلاق الطلب برد TwiML سليم

    inbound = WhatsAppInboundMessage(  # بناء كائن الرسالة الموحّد بعد تنظيف وتحديد أطوال المدخلات
        message_id=MessageSid.strip(),  # معرف الرسالة
        from_number=From.strip(),  # رقم المرسل
        sender_name=_sanitize_profile_name(ProfileName),  # اسم البروفايل المنضّف من محارف التحكم
        text=cleaned_text,  # النص الفعلي للرسالة
        provider="twilio",  # تحديد المزود كـ Twilio
    )  # نهاية بناء كائن الرسالة

    raw_request_id = structlog.contextvars.get_contextvars().get("request_id")  # التقاط request_id قبل الجدولة في الخلفية
    request_id = str(raw_request_id) if raw_request_id else None  # تحويله لنص آمن
    background_tasks.add_task(_dispatch_inbound_message, container, inbound, request_id)  # جدولة المعالجة المؤمّنة في الخلفية
    logger.info("twilio_webhook_accepted", message_id=inbound.message_id, sender_hash=_phone_fingerprint(inbound.from_number))  # تسجيل القبول
    return Response(content=_TWILIO_EMPTY_TWIML, media_type="application/xml; charset=utf-8")  # رد TwiML قياسي فوري لـ Twilio
