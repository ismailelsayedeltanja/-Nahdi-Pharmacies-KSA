"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/integrations/whatsapp/twilio_provider.py` ده هو "بوابة الإرسال البديلة
عبر Twilio Programmable Messaging API" بتاعة صيدليات النهدي — بيطبّق نفس عقد
`WhatsAppProvider` الموحّد علشان نقدر نبدّل بين Meta Cloud API وTwilio من
متغير واحد في `.env` (`WHATSAPP_PROVIDER=twilio`) بدون تعديل سطر واحد في
منطق الـ RAG أو `WhatsAppWebhookService`.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) إعادة استخدام اتصالات الشبكة (`httpx.AsyncClient` Singleton Pool):
   بدل فتح عميل HTTP جديد مع كل رسالة (TCP + TLS Handshake كامل في كل مرة)،
   بقينا بنستخدم عميل واحد مشترك محمي بـ `asyncio.Lock` مع حدود اتصالات
   (`max_connections=30`) وإغلاق نظيف عبر `close()` وقت إيقاف السيرفر.
2) حماية بيانات المصادقة ومنع SSRF وحقن الرابط (Security Hardening):
   - قفلنا `follow_redirects=False` علشان لو حصل أي Redirect غير متوقع، ترويسة
     `Basic Auth` (`TWILIO_ACCOUNT_SID:TWILIO_AUTH_TOKEN`) متتسربش أبداً
     لسيرفر خارجي.
   - فحص صارم لصيغة `TWILIO_ACCOUNT_SID` (يبدأ بـ `AC` متبوعاً بـ 32 خانة Hex)
     قبل دمجه في رابط Twilio REST API لمنع حقن المسار (Path Injection).
   - توحيد رقم المرسل (`TWILIO_WHATSAPP_FROM`) والمستلم (`recipient_phone`)
     لصيغة `whatsapp:+...` القياسية عبر `normalize_phone_number`، وشيلنا الرقم
     الشخصي اللي كان مكتوب في وصف الملف لمنع وجود أي Hardcoded PII.
3) سياسة Fail-Closed في الإنتاج + إعادة محاولة ذكية بدون هدر:
   - لو بيانات Twilio (`SID` أو `Auth Token` أو `From`) ناقصة في بيئة الإنتاج
     (`is_production`)، بنرمي `WhatsAppDeliveryError` فوري بدل `dry_run` صامت،
     ونحتفظ بالـ `dry_run` للتطوير المحلي فقط بدون طباعة الرقم أو محتوى الرسالة.
   - إعادة محاولة حتى 3 مرات للأعطال المؤقتة فقط (429 / 5xx / انقطاع شبكة)
     مع تراجع أسي وعشوائية آمنة (`secrets`) واحترام ترويسة `Retry-After`،
     وإيقاف فوري لأخطاء 400/401/403/404.
4) حماية خصوصية العملاء (Zero PII/PHI in Logs) وفحص أخطاء Twilio المنظّمة:
   - استبدال أرقام الهواتف في اللوجات ببصمة مشفرة قصيرة (`hash_sensitive_identifier`).
   - استخراج أكواد خطأ Twilio المنظّمة (`code` / `status` / `more_info`) للوج
     الداخلي و`internal_detail` فقط، وإرجاع رسالة آمنة ثابتة في `WhatsAppDeliveryError`
     بدون تسريب جسم رد Twilio الخام، وتوافق كامل مع `mypy` بدون `# type: ignore`.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/integrations/whatsapp/base.py`: يرث من `WhatsAppProvider` ويطبّق `send_text_message` و`mark_message_as_read` و`close`.
2) `app/integrations/whatsapp/service.py`: مصنع `build_whatsapp_provider()` ينشئه عند ضبط `WHATSAPP_PROVIDER=twilio`، و`WhatsAppWebhookService` يناديه ويغلقه عند الإيقاف.
3) `app/core/config.py`: يجلب منه `twilio_account_sid` و`twilio_auth_token` و`twilio_whatsapp_from` و`is_production`.
4) `app/core/security.py` و`app/core/exceptions.py` و`app/core/logging.py`: توحيد الأرقام، تجهيل الهويات، `WhatsAppDeliveryError`، واللوج المنظم.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في طبقة تكامل واتساب محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لقفل تهيئة عميل httpx بأمان تحت التزامن (Lock) وانتظار فترات إعادة المحاولة (sleep)
import re  # للتحقق الصارم من صيغة Account SID وتنظيف محارف التحكم الخطرة من نص الرسالة
import secrets  # لتوليد عشوائية Jitter آمنة ومتوافقة 100% مع فحوصات أمان Ruff الصارمة (بدون تحذير S311)
from typing import Any  # نوع مرن لاستجابات JSON العائدة من Twilio REST API

import httpx  # عميل HTTP غير المتزامن لإدارة Connection Pool وإرسال طلبات Twilio API

from app.core.config import (
    get_settings,  # جلب إعدادات Twilio (Account SID، Auth Token، رقم From) وبيئة التشغيل
)
from app.core.exceptions import (
    WhatsAppDeliveryError,  # خطأ الدومين الموحّد (كود 502) الذي يفصل الرسالة الآمنة عن التفاصيل الداخلية
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.core.security import (  # تجهيل الهويات للوج وتوحيد أرقام E.164
    hash_sensitive_identifier,
    normalize_phone_number,
)
from app.integrations.whatsapp.base import WhatsAppProvider  # العقد المجرّد الموحّد لمزودي الواتساب

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.integrations.whatsapp.twilio_provider)

_TWILIO_API_BASE_URL = "https://api.twilio.com/2010-04-01"  # النطاق الرسمي الوحيد لـ Twilio Programmable Messaging (HTTPS فقط)
_ACCOUNT_SID_PATTERN = re.compile(r"^AC[0-9a-fA-F]{32}$")  # الصيغة الرسمية لمعرف حساب Twilio لمنع حقن المسار في الرابط
_UNSAFE_TEXT_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم مع الإبقاء على السطور الجديدة

_MAX_TWILIO_TEXT_CHARS = 1600  # السقف الرسمي لطول رسالة واتساب النصية الواحدة في Twilio Messaging API
_SEND_TIMEOUT_SECONDS = 15.0  # المهلة الكلية لإرسال رسالة واحدة عبر Twilio API
_CONNECT_TIMEOUT_SECONDS = 5.0  # مهلة فتح الاتصال وتبادل TLS مع سيرفرات Twilio
_MAX_SEND_ATTEMPTS = 3  # أقصى 3 محاولات إرسال للأعطال الشبكية/المؤقتة فقط (429 / 5xx / Timeout)
_MAX_RETRY_AFTER_SECONDS = 5.0  # سقف أمان لانتظار Retry-After علشان المهمة الخلفية متتعطّلش طويلاً
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})  # الأكواد المؤقتة فقط التي تستحق إعادة المحاولة
_POOL_LIMITS = httpx.Limits(max_connections=30, max_keepalive_connections=15, keepalive_expiry=30.0)  # حدود اتصالات متوازنة للإنتاج


def _format_twilio_whatsapp_address(raw_phone: str) -> str:  # توحيد أي رقم (ببادئة whatsapp: أو بدونها) إلى صيغة Twilio الرسمية whatsapp:+E164
    """Normalize a phone number into Twilio's strict 'whatsapp:+E164' address format."""  # وصف الدالة
    normalized = normalize_phone_number(raw_phone)  # إزالة whatsapp: والأصفار والرموز وتوحيد الأرقام العربية لصيغة +E164
    if not normalized or not normalized.startswith("+"):  # رفض أي رقم لم ينجح توحيده لصيغة E.164 دولية
        return ""  # إشارة لعدم صلاحية الرقم
    return f"whatsapp:{normalized}"  # إرجاع الصيغة القياسية المطلوبة في حقلي From وTo لدى Twilio


def _extract_twilio_error_summary(response: httpx.Response) -> tuple[dict[str, Any], str]:  # استخراج تفاصيل خطأ Twilio المنظّمة بأمان للوج الداخلي فقط
    """Parse Twilio REST API error JSON safely into structured log fields and a bounded internal detail string."""  # وصف الدالة
    summary: dict[str, Any] = {"status_code": response.status_code}  # تجميع الحقول الآمنة للوج
    try:  # محاولة تحليل استجابة الخطأ القياسية من Twilio ({"code": ..., "message": ..., "more_info": ...})
        body = response.json()  # فك JSON
    except ValueError:  # لو الرد HTML أو نص عادي من بوابة شبكة
        snippet = (response.text or "").strip()[:240]  # قص المقتطف لـ 240 حرف للوج الداخلي فقط
        return summary, f"Twilio HTTP {response.status_code}: {snippet or 'non-JSON error response'}"  # إرجاع ملخص محدود

    if isinstance(body, dict):  # استخراج المعرفات التشخيصية المفيدة بدون طباعة جسم ضخم أو تسريب بيانات حساسة
        twilio_code = body.get("code")  # كود خطأ Twilio الرسمي (مثل 63016 لنافذة 24 ساعة أو 20003 لخطأ المصادقة)
        more_info = body.get("more_info")  # رابط توثيق الخطأ لدى Twilio
        twilio_msg = str(body.get("message") or "").strip()[:200]  # رسالة الخطأ مقصوصة للوج الداخلي فقط
        if twilio_code is not None:  # إرفاق الكود لو موجود
            summary["twilio_error_code"] = twilio_code  # تسجيل الكود
        if isinstance(more_info, str) and more_info.strip():  # إرفاق رابط المرجع لو موجود
            summary["twilio_more_info"] = more_info.strip()[:160]  # تسجيل الرابط مقصوصاً
        detail = f"Twilio HTTP {response.status_code} (code={twilio_code}): {twilio_msg}"  # ملخص داخلي منضبط
        return summary, detail  # إرجاع الحقول والملخص

    snippet = (response.text or "").strip()[:240]  # احتياطي لو JSON ليس قاموساً
    return summary, f"Twilio HTTP {response.status_code}: {snippet}"  # إرجاع الملخص


def _compute_retry_delay(attempt: int, response: httpx.Response | None = None) -> float:  # حساب زمن انتظار التراجع الأسي مع Jitter آمن
    """Compute bounded exponential backoff with cryptographic jitter, honoring Retry-After when present."""  # وصف الدالة
    if response is not None:  # احترام ترويسة Retry-After لو Twilio طلبت التهدئة (مثلاً في حالة 429)
        retry_after = response.headers.get("retry-after")  # قراءة الترويسة
        if retry_after:  # محاولة تحويلها لثوانٍ ضمن السقف الآمن
            try:  # قبول الأرقام الموجبة فقط وتجاهل الصيغ التالفة
                parsed = float(retry_after.strip())  # تحويل لرقم عشري
                if parsed > 0.0:  # التأكد من إنها موجبة
                    return min(parsed, _MAX_RETRY_AFTER_SECONDS)  # حصرها بسقف 5 ثواني
            except ValueError:  # لو بصيغة تاريخ HTTP ننتقل للحساب الأسي
                pass  # متابعة الحساب الافتراضي
    base_delay = 0.5 * float(2 ** max(0, attempt - 1))  # تراجع أسي: 0.5s ثم 1.0s ثم 2.0s
    jitter = secrets.randbelow(250) / 1000.0  # عشوائية بين 0 و250 مللي ثانية لمنع تزامن العواصف بدون تحذير S311
    return min(base_delay + jitter, _MAX_RETRY_AFTER_SECONDS)  # إرجاع زمن الانتظار المحصور


class TwilioWhatsAppProvider(WhatsAppProvider):  # مزود Twilio WhatsApp الإنتاجي مع Connection Pool وإعادة المحاولة والتأمين الكامل
    """Sends WhatsApp replies via Twilio Programmable Messaging REST API."""  # وصف الكلاس

    provider_name: str = "twilio"  # اسم المزود القياسي للوجات ومقاييس Prometheus

    def __init__(self) -> None:  # تهيئة الإعدادات والقفل بدون فتح مقابس شبكة وقت الإنشاء
        self._settings = get_settings()  # جلب إعدادات Twilio وبيئة التشغيل
        self._client: httpx.AsyncClient | None = None  # عميل HTTP مشترك (Singleton) يعيد استخدام اتصالات TLS
        self._client_lock = asyncio.Lock()  # قفل يمنع إنشاء أكثر من AsyncClient عند وصول عدة رسائل متزامنة

    def _has_credentials(self) -> bool:  # التحقق من توفر جميع بيانات اعتماد Twilio المطلوبة للإرسال الفعلي
        """Return True when Account SID, Auth Token, and sender From address are configured."""  # وصف الدالة
        sid = (self._settings.twilio_account_sid or "").strip()  # تنظيف Account SID
        token = (self._settings.twilio_auth_token or "").strip()  # تنظيف Auth Token
        sender = (self._settings.twilio_whatsapp_from or "").strip()  # تنظيف رقم المرسل
        return bool(sid and token and sender)  # يجب توفر الثلاثة معاً للإرسال الفعلي

    @property  # بناء والتحقق الصارم من رابط Twilio REST API ضد حقن المسار
    def _messages_url(self) -> str:
        account_sid = (self._settings.twilio_account_sid or "").strip()  # قراءة Account SID من .env
        if not _ACCOUNT_SID_PATTERN.fullmatch(account_sid):  # رفض أي SID غير مطابق لصيغة Twilio القياسية (AC + 32 Hex)
            raise WhatsAppDeliveryError(  # خطأ 502 آمن للعميل وتفاصيل للوج فقط
                "WhatsApp gateway configuration is invalid.",  # رسالة آمنة
                internal_detail="Invalid TWILIO_ACCOUNT_SID format (expected AC followed by 32 hex chars).",  # تفاصيل للوج فقط
            )  # نهاية الرفع
        return f"{_TWILIO_API_BASE_URL}/Accounts/{account_sid}/Messages.json"  # الرابط الرسمي النهائي المحصّن

    async def _get_client(self) -> httpx.AsyncClient:  # إنشاء أو إرجاع عميل httpx المشترك بأمان تحت القفل
        """Return a shared, pooled httpx.AsyncClient with strict timeouts and redirects disabled."""  # وصف الدالة
        if self._client is None or self._client.is_closed:  # فحص أولي سريع بدون تكلفة قفل
            async with self._client_lock:  # حماية التهيئة ضد التزامن
                if self._client is None or self._client.is_closed:  # فحص ثانٍ داخل القفل (Double-Checked Locking)
                    self._client = httpx.AsyncClient(  # بناء عميل إنتاجي محصّن
                        timeout=httpx.Timeout(_SEND_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT_SECONDS),  # مهل صريحة للاتصال والقراءة
                        limits=_POOL_LIMITS,  # إعادة استخدام اتصالات TLS بكفاءة تحت الضغط
                        follow_redirects=False,  # مهم أمنياً: منع تسريب ترويسة Basic Auth لأي رابط خارجي عبر Redirect
                    )  # نهاية بناء العميل
        return self._client  # إرجاع العميل الجاهز

    async def close(self) -> None:  # إغلاق جراج اتصالات httpx بنظافة وقت إيقاف FastAPI
        """Close the shared httpx.AsyncClient connection pool cleanly."""  # وصف الدالة
        async with self._client_lock:  # ضمان عدم تعارض الإغلاق مع طلب جارٍ إنشاء العميل
            if self._client is not None and not self._client.is_closed:  # الإغلاق فقط لو العميل مفتوح فعلاً
                try:  # عزل أي خطأ إغلاق بدون تعطيل إيقاف باقي خدمات السيرفر
                    await self._client.aclose()  # إغلاق جميع المقابس المفتوحة
                    logger.info("twilio_whatsapp_http_client_closed")  # تسجيل نجاح الإغلاق
                except Exception as exc:  # تسجيل تحذير منظم
                    logger.warning("twilio_whatsapp_http_client_close_failed", error_type=exc.__class__.__name__, error=str(exc))  # تحذير
                finally:  # تصفير المرجع دائماً
                    self._client = None  # تحرير المرجع

    async def send_text_message(self, recipient_phone: str, text: str) -> dict[str, Any]:  # إرسال رد نصي عبر Twilio REST API مع إعادة محاولة مرنة
        """Deliver a WhatsApp text reply to recipient_phone via Twilio Programmable Messaging API."""  # وصف الدالة
        twilio_to = _format_twilio_whatsapp_address(recipient_phone)  # توحيد رقم العميل إلى whatsapp:+E164
        if not twilio_to:  # رفض فوري لأي رقم مستلم غير صالح قبل لمس الشبكة
            raise WhatsAppDeliveryError(  # خطأ واضح بدون تسريب الرقم الخام
                "Invalid WhatsApp recipient phone number.",  # رسالة آمنة
                internal_detail="Recipient phone failed E.164 normalization prior to Twilio dispatch.",  # تفاصيل للوج فقط
            )  # نهاية الرفع

        clean_text = _UNSAFE_TEXT_CHARS.sub("", text or "").strip()[:_MAX_TWILIO_TEXT_CHARS]  # تنظيف النص وقصه لسقف Twilio الرسمي (1600)
        if not clean_text:  # رفض إرسال رسالة نصية فارغة لـ Twilio
            raise WhatsAppDeliveryError(  # خطأ واضح
                "Cannot send an empty WhatsApp message.",  # رسالة آمنة
                internal_detail="Outbound Twilio WhatsApp message body was empty after sanitization.",  # تفاصيل للوج فقط
            )  # نهاية الرفع

        recipient_hash = hash_sensitive_identifier(twilio_to)  # بصمة مشفرة آمنة للوجات بدون تسريب رقم العميل

        if not self._has_credentials():  # التعامل مع غياب بيانات Twilio حسب بيئة التشغيل (Fail-Closed في الإنتاج)
            if self._settings.is_production:  # في الإنتاج ممنوع تماماً الإرسال الوهمي الصامت
                logger.error("twilio_credentials_missing_in_production", recipient_hash=recipient_hash)  # خطأ حرج
                raise WhatsAppDeliveryError(  # إيقاف واضح وتحديث عداد الفشل في Prometheus
                    "WhatsApp messaging service is not configured.",  # رسالة آمنة
                    internal_detail="TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, or TWILIO_WHATSAPP_FROM missing in production.",  # تفاصيل للوج
                )  # نهاية الرفع
            logger.warning(  # في التطوير المحلي فقط: وضع محاكاة آمن بدون طباعة الرقم الخام أو محتوى الرسالة الطبي
                "twilio_credentials_not_configured_dry_run",  # اسم الحدث
                recipient_hash=recipient_hash,  # بصمة المستلم فقط
                text_chars=len(clean_text),  # طول النص فقط
            )  # نهاية التسجيل
            return {"status": "dry_run", "recipient_hash": recipient_hash, "chars": len(clean_text)}  # رد محاكاة آمن

        twilio_from = _format_twilio_whatsapp_address(self._settings.twilio_whatsapp_from)  # توحيد والتحقق من رقم المرسل الرسمي
        if not twilio_from:  # رفض أي رقم مرسل غير صالح في .env برسالة واضحة
            raise WhatsAppDeliveryError(  # خطأ 502 آمن
                "WhatsApp gateway configuration is invalid.",  # رسالة آمنة
                internal_detail="Invalid TWILIO_WHATSAPP_FROM phone number format.",  # تفاصيل للوج فقط
            )  # نهاية الرفع

        url = self._messages_url  # التحقق المبكر من سلامة Account SID والرابط قبل فتح الاتصال
        auth = (  # بيانات Basic Auth المنضّفة لـ Twilio REST API
            (self._settings.twilio_account_sid or "").strip(),  # Account SID
            (self._settings.twilio_auth_token or "").strip(),  # Auth Token
        )  # نهاية بيانات المصادقة
        form_data = {  # جسم الطلب القياسي بصيغة application/x-www-form-urlencoded لـ Twilio API
            "From": twilio_from,  # رقم النهدي/Sandbox الموحّد بصيغة whatsapp:+...
            "To": twilio_to,  # رقم العميل الموحّد بصيغة whatsapp:+...
            "Body": clean_text,  # نص الرد المنضّف ضمن سقف 1600 حرف
        }  # نهاية جسم الطلب

        client = await self._get_client()  # جلب عميل httpx المشترك
        last_detail = "Unknown Twilio WhatsApp delivery failure."  # حفظ آخر سبب داخلي عند استنفاد المحاولات

        for attempt in range(1, _MAX_SEND_ATTEMPTS + 1):  # حتى 3 محاولات للأعطال المؤقتة فقط (429 / 5xx / شبكة)
            try:  # إرسال الطلب عبر Connection Pool المشترك
                resp = await client.post(url, auth=auth, data=form_data)  # إرسال POST لـ Twilio Messages API
            except (httpx.TimeoutException, httpx.NetworkError) as exc:  # أعطال شبكة أو مهلة مؤقتة قابلة لإعادة المحاولة
                last_detail = f"Twilio network error on attempt {attempt}: {exc.__class__.__name__}: {exc}"  # ملخص داخلي
                logger.warning(  # تسجيل محاولة فاشلة بدون PII
                    "twilio_whatsapp_send_transient_network_error",  # اسم الحدث
                    attempt=attempt,  # رقم المحاولة
                    max_attempts=_MAX_SEND_ATTEMPTS,  # الحد الأقصى
                    recipient_hash=recipient_hash,  # بصمة العميل
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                )  # نهاية التسجيل
                if attempt < _MAX_SEND_ATTEMPTS:  # انتظار محسوب قبل المحاولة التالية
                    await asyncio.sleep(_compute_retry_delay(attempt))  # تراجع أسي مع Jitter آمن
                    continue  # الانتقال للمحاولة التالية
                raise WhatsAppDeliveryError(  # استنفاد المحاولات -> رد 502 آمن بدون تفاصيل داخلية
                    "Failed to deliver WhatsApp message due to a temporary network error.",  # رسالة آمنة للعميل
                    internal_detail=last_detail,  # التفاصيل الداخلية للوج فقط
                ) from exc  # ربط الاستثناء
            except httpx.HTTPError as exc:  # أي خطأ بروتوكول HTTP غير قابل لإعادة المحاولة
                logger.error(  # تسجيل العطل بدون PII
                    "twilio_whatsapp_send_http_error",  # اسم الحدث
                    recipient_hash=recipient_hash,  # بصمة العميل
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل للوج فقط
                )  # نهاية التسجيل
                raise WhatsAppDeliveryError(  # رد 502 آمن
                    "Failed to deliver WhatsApp message.",  # رسالة آمنة
                    internal_detail=f"Twilio HTTP error: {exc}",  # تفاصيل للوج فقط
                ) from exc  # ربط الاستثناء

            if resp.status_code >= 400:  # التعامل مع ردود الخطأ من Twilio (تفريق المؤقت 429/5xx عن الدائم 400/401/403)
                err_fields, err_detail = _extract_twilio_error_summary(resp)  # استخراج أكواد Twilio التشخيصية بأمان
                last_detail = err_detail  # حفظ آخر تفاصيل داخلية
                if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < _MAX_SEND_ATTEMPTS:  # إعادة المحاولة فقط لـ 429/5xx
                    logger.warning(  # تسجيل تحذير وإعادة المحاولة
                        "twilio_whatsapp_send_retrying",  # اسم الحدث
                        attempt=attempt,  # رقم المحاولة
                        recipient_hash=recipient_hash,  # بصمة العميل
                        **err_fields,  # status_code وكود خطأ Twilio الآمن
                    )  # نهاية التسجيل
                    await asyncio.sleep(_compute_retry_delay(attempt, resp))  # احترام Retry-After أو التراجع الأسي
                    continue  # المحاولة التالية
                logger.error(  # خطأ نهائي (400/401/403/404 أو نفاد المحاولات): تسجيل منظم بدون تسريب PII أو توكن
                    "twilio_whatsapp_send_failed",  # اسم الحدث
                    attempt=attempt,  # رقم المحاولة
                    recipient_hash=recipient_hash,  # بصمة العميل
                    **err_fields,  # أكواد خطأ Twilio الآمنة فقط
                )  # نهاية التسجيل
                raise WhatsAppDeliveryError(  # رد 502 آمن لا يفضح جسم رد Twilio الخام للعميل
                    "Failed to deliver WhatsApp message via Twilio.",  # رسالة آمنة للعميل
                    internal_detail=last_detail,  # التفاصيل للوج الداخلي فقط
                )  # نهاية الرفع

            try:  # فك استجابة النجاح (201 Created) والتأكد إنها قاموس JSON سليم بدون أي # type: ignore
                parsed = resp.json()  # تحليل الرد
            except ValueError:  # لو الرد غير JSON نرجّع قاموس حالة نظيف بدل انهيار
                return {"status": "sent", "http_status": resp.status_code}  # رد متوافق
            return parsed if isinstance(parsed, dict) else {"status": "sent", "data": parsed}  # ضمان نوع dict[str, Any] دائماً

        raise WhatsAppDeliveryError(  # حارس أخير لـ mypy لو خرجت الحلقة بدون إرجاع
            "Failed to deliver WhatsApp message via Twilio.",  # رسالة آمنة
            internal_detail=last_detail,  # آخر تفاصيل داخلية
        )  # نهاية الدالة

    async def mark_message_as_read(self, message_id: str) -> None:  # Twilio Programmable Messaging لا يدعم إشعار القراءة الزرقاء بنفس مسار Meta
        """No-op read receipt handler because Twilio Programmable Messaging omits direct read receipts."""  # وصف الدالة
        return None  # إرجاع صريح ونظيف متوافق مع عقد WhatsAppProvider
