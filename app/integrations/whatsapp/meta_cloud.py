"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/integrations/whatsapp/meta_cloud.py` ده هو "بوابة الإرسال الرسمية
عبر Meta WhatsApp Cloud API" بتاعة صيدليات النهدي — بيطبّق عقد
`WhatsAppProvider` ويتولى مهمتين أساسيتين مباشرة أمام Graph API بتاع Meta:
1) إرسال الردود النصية للعملاء (`send_text_message`) بعد توحيد رقم العميل
   وتنضيفة النص، مع إعادة محاولة ذكية للأعطال المؤقتة فقط (429 / 5xx / Timeout).
2) إرسال علامات القراءة الزرقاء (`mark_message_as_read`) بشكل معزول وسريع
   علشان العميل يعرف إن رسالته اتقرت وجاري تجهيز الرد.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) إعادة استخدام اتصالات الشبكة (`httpx.AsyncClient` Singleton Pool):
   في الكود القديم كان بيفتح `httpx.AsyncClient` جديد مع كل رسالة وكل علامة
   قراءة (يعني TCP + TLS Handshake كامل في كل طلب!). دلوقتي عندنا عميل واحد
   مشترك محمي بـ `asyncio.Lock` مع حدود اتصالات (`max_connections=30`) و
   `keepalive` وإغلاق نظيف عبر `close()` وقت إيقاف السيرفر.
2) حماية التوكن ومنع SSRF وحقن الرابط (Security Hardening):
   - قفلنا `follow_redirects=False` علشان لو حصل أي Redirect غير متوقع، ترويسة
     `Authorization: Bearer ...` متتسربش أبداً لطرف تالت.
   - فحص صارم لصيغة `meta_whatsapp_api_version` (مثل `v21.0`) و
     `meta_whatsapp_phone_number_id` (أرقام فقط) قبل دمجهم في رابط Graph API
     لمنع أي حقن مسار (Path Injection) لو الإعدادات اتكتبت غلط في `.env`.
   - شيلنا الرقم الشخصي المكتوب في أول الملف وتجنبنا أي Hardcoded PII.
3) سياسة Fail-Closed في الإنتاج + إعادة محاولة مرنة بدون هدر:
   - لو توكن Meta أو Phone Number ID ناقصين في بيئة الإنتاج (`is_production`)،
     ممنوع نعمل `dry_run` صامت ونوهم الخدمة إن الرسالة اتبعتت! بنرمي
     `WhatsAppDeliveryError` فوري، ونسيب الـ `dry_run` للتطوير المحلي فقط.
   - إعادة محاولة حتى 3 مرات مع Exponential Backoff + Jitter آمن (عبر `secrets`)
     واحترام ترويسة `Retry-After` للأعطال المؤقتة فقط (429/5xx/شبكة)، وعدم
     تضييع الوقت على أخطاء 400/401/403/404.
4) حماية خصوصية العملاء (Zero PII/PHI in Logs) وفحص أخطاء Meta بذكاء:
   - توحيد رقم المستلم عبر `normalize_phone_number` من `security.py` ثم إزالة `+`
     كما تطلب Meta، مع رفض الأرقام الفارغة أو غير الصالحة قبل لمس الشبكة.
   - استبدال أرقام الهواتف و`message_id` الخام في اللوجات ببصمات مشفرة
     (`hash_sensitive_identifier`)، واستخراج كود خطأ Meta المنظّم (`code` /
     `error_subcode` / `fbtrace_id`) بدل طباعة أو تسريب جسم الرد الكامل للعميل.
   - رصد أخطاء 4xx/5xx في `mark_message_as_read` وتسجيل تحذير منظم بدل تجاهلها.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/integrations/whatsapp/base.py`: يرث من `WhatsAppProvider` ويطبّق `send_text_message` و`mark_message_as_read` و`close`.
2) `app/integrations/whatsapp/service.py`: مصنع `build_whatsapp_provider()` ينشئه افتراضياً و`WhatsAppWebhookService` يناديه ويغلقه عند الإيقاف.
3) `app/core/config.py`: يجلب منه `meta_whatsapp_api_version` و`meta_whatsapp_phone_number_id` و`meta_whatsapp_access_token` و`is_production`.
4) `app/core/security.py` و`app/core/exceptions.py` و`app/core/logging.py`: توحيد الأرقام، تجهيل الهويات، `WhatsAppDeliveryError`، واللوج المنظم.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في طبقة تكامل واتساب محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لقفل تهيئة عميل httpx بأمان تحت التزامن (Lock) وانتظار فترات إعادة المحاولة (sleep)
import re  # للتحقق الصارم من صيغة إصدار Graph API ومعرف رقم الهاتف وتنظيف محارف التحكم الخطرة
import secrets  # لتوليد عشوائية Jitter آمنة ومتوافقة 100% مع قواعد أمان Ruff الصارمة (بدون تحذير S311)
from typing import Any  # نوع مرن لاستجابات JSON العائدة من Meta Graph API

import httpx  # عميل HTTP غير المتزامن لإدارة Connection Pool وإرسال طلبات Meta Cloud API

from app.core.config import (
    get_settings,  # جلب إعدادات توكن ومعرف وإصدار Meta WhatsApp وبيئة التشغيل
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

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.integrations.whatsapp.meta_cloud)

_GRAPH_API_BASE_URL = "https://graph.facebook.com"  # النطاق الرسمي الوحيد لـ Meta WhatsApp Cloud API (HTTPS فقط)
_API_VERSION_PATTERN = re.compile(r"^v\d{1,2}\.\d{1,2}$")  # فحص صارم لإصدار Graph API (مثل v21.0) لمنع حقن المسار
_PHONE_ID_PATTERN = re.compile(r"^\d{5,32}$")  # معرف رقم الهاتف في Meta دائماً أرقام فقط (يمنع Path Traversal في الرابط)
_UNSAFE_TEXT_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم مع الإبقاء على السطور الجديدة

_MAX_META_TEXT_CHARS = 4096  # السقف الرسمي لطول رسالة واتساب النصية في Meta Cloud API
_SEND_TIMEOUT_SECONDS = 15.0  # المهلة الكلية لإرسال رسالة واحدة عبر Graph API
_READ_RECEIPT_TIMEOUT_SECONDS = 6.0  # مهلة قصيرة لعلامة القراءة علشان متأخرش معالجة الرد
_CONNECT_TIMEOUT_SECONDS = 5.0  # مهلة فتح الاتصال وتبادل TLS مع سيرفرات Meta
_MAX_SEND_ATTEMPTS = 3  # أقصى 3 محاولات إرسال للأعطال الشبكية/المؤقتة فقط (429 / 5xx / Timeout)
_MAX_RETRY_AFTER_SECONDS = 5.0  # سقف أمان لانتظار Retry-After علشان المهمة الخلفية متتعطّلش لفترات طويلة
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})  # الأكواد المؤقتة فقط التي تستحق إعادة المحاولة
_POOL_LIMITS = httpx.Limits(max_connections=30, max_keepalive_connections=15, keepalive_expiry=30.0)  # حدود اتصالات متوازنة للإنتاج


def _extract_meta_error_summary(response: httpx.Response) -> tuple[dict[str, Any], str]:  # استخراج تفاصيل خطأ Meta المنظّمة بأمان بدون تسريب بيانات ضخمة
    """Parse Meta Graph API error JSON safely into structured log fields and a bounded internal detail string."""  # وصف الدالة
    summary: dict[str, Any] = {"status_code": response.status_code}  # تجميع الحقول الآمنة للوج
    try:  # محاولة قراءة كائن الخطأ القياسي من Meta ({"error": {"code": ..., "fbtrace_id": ...}})
        body = response.json()  # تحليل جسم الرد كـ JSON
    except ValueError:  # لو الرد HTML من وكيل شبكة أو CDN بدل JSON
        snippet = (response.text or "").strip()[:240]  # قص المقتطف لـ 240 حرف للوج الداخلي فقط
        return summary, f"HTTP {response.status_code}: {snippet or 'non-JSON error response'}"  # إرجاع ملخص محدود

    error_obj = body.get("error") if isinstance(body, dict) else None  # قراءة كائن الخطأ الفرعي بأمان
    if isinstance(error_obj, dict):  # استخراج المعرفات التشخيصية المفيدة لفريق التشغيل بدون تسريب نص كامل
        meta_code = error_obj.get("code")  # كود خطأ Graph API (مثل 190 لانتهاء التوكن، 131047 لنافذة 24 ساعة)
        meta_subcode = error_obj.get("error_subcode")  # الكود الفرعي الدقيق
        meta_type = error_obj.get("type")  # نوع الخطأ (OAuthException مثلاً)
        fbtrace_id = error_obj.get("fbtrace_id")  # معرف التتبع الرسمي لدى دعم Meta
        meta_msg = str(error_obj.get("message") or "").strip()[:200]  # رسالة الخطأ مقصوصة للوج الداخلي فقط
        if meta_code is not None:  # إرفاق الكود لو موجود
            summary["meta_error_code"] = meta_code  # تسجيل الكود
        if meta_subcode is not None:  # إرفاق الكود الفرعي لو موجود
            summary["meta_error_subcode"] = meta_subcode  # تسجيل الكود الفرعي
        if meta_type:  # إرفاق النوع لو موجود
            summary["meta_error_type"] = str(meta_type)[:64]  # تسجيل النوع
        if fbtrace_id:  # إرفاق معرف التتبع لو موجود
            summary["fbtrace_id"] = str(fbtrace_id)[:64]  # تسجيل معرف التتبع
        detail = f"Meta HTTP {response.status_code} (code={meta_code}, subcode={meta_subcode}): {meta_msg}"  # ملخص داخلي منضبط
        return summary, detail  # إرجاع الحقول والملخص

    snippet = (response.text or "").strip()[:240]  # احتياطي لو JSON بلا مفتاح error
    return summary, f"Meta HTTP {response.status_code}: {snippet}"  # إرجاع الملخص


def _compute_retry_delay(attempt: int, response: httpx.Response | None = None) -> float:  # حساب زمن انتظار التراجع الأسي مع Jitter آمن
    """Compute bounded exponential backoff with cryptographic jitter, honoring Retry-After when present."""  # وصف الدالة
    if response is not None:  # احترام ترويسة Retry-After لو Meta طلبت التهدئة (مثلاً في حالة 429)
        retry_after = response.headers.get("retry-after")  # قراءة الترويسة
        if retry_after:  # محاولة تحويلها لثوانٍ ضمن السقف الآمن
            try:  # قبول الأرقام الموجبة فقط وتجاهل الصيغ التالفة
                parsed = float(retry_after.strip())  # تحويل لرقم عشري
                if parsed > 0.0:  # التأكد من إنها موجبة
                    return min(parsed, _MAX_RETRY_AFTER_SECONDS)  # حصرها بسقف 5 ثواني
            except ValueError:  # لو بصيغة تاريخ HTTP أو نص غير رقمي ننتقل للحساب الأسي
                pass  # متابعة الحساب الافتراضي
    base_delay = 0.5 * float(2 ** max(0, attempt - 1))  # تراجع أسي: 0.5s ثم 1.0s ثم 2.0s
    jitter = secrets.randbelow(250) / 1000.0  # إضافة عشوائية بين 0 و250 مللي ثانية لمنع تزامن العواصف بدون تحذير S311
    return min(base_delay + jitter, _MAX_RETRY_AFTER_SECONDS)  # إرجاع زمن الانتظار المحصور


class MetaWhatsAppCloudProvider(WhatsAppProvider):  # مزود Meta WhatsApp Cloud API الإنتاجي مع Connection Pool وإعادة المحاولة
    """Sends replies and read receipts via Meta Graph API WhatsApp Business Cloud."""  # وصف الكلاس

    provider_name: str = "meta"  # اسم المزود القياسي للوجات ومقاييس Prometheus

    def __init__(self) -> None:  # تهيئة الإعدادات والقفل بدون فتح مقابس شبكة وقت الإنشاء
        self._settings = get_settings()  # جلب إعدادات Meta وبيئة التشغيل
        self._client: httpx.AsyncClient | None = None  # عميل HTTP مشترك (Singleton) يعيد استخدام اتصالات TLS
        self._client_lock = asyncio.Lock()  # قفل يمنع إنشاء أكثر من AsyncClient عند وصول عدة رسائل متزامنة

    def _has_credentials(self) -> bool:  # التحقق من توفر توكن Meta ومعرف رقم الهاتف المرسل
        """Return True when both Meta access token and phone number ID are configured."""  # وصف الدالة
        token = (self._settings.meta_whatsapp_access_token or "").strip()  # تنظيف التوكن
        phone_id = (self._settings.meta_whatsapp_phone_number_id or "").strip()  # تنظيف معرف الرقم
        return bool(token and phone_id)  # يجب توفر الاثنين معاً للإرسال الفعلي

    @property  # بناء والتحقق من رابط Graph API بشكل آمن ضد حقن المسارات في الإعدادات
    def _messages_url(self) -> str:
        api_version = (self._settings.meta_whatsapp_api_version or "").strip()  # قراءة إصدار API من .env
        phone_id = (self._settings.meta_whatsapp_phone_number_id or "").strip()  # قراءة Phone Number ID من .env
        if not _API_VERSION_PATTERN.fullmatch(api_version):  # رفض أي إصدار مشوّه لمنع حقن الرابط
            raise WhatsAppDeliveryError(  # خطأ 502 آمن للعميل وتفاصيل للوج فقط
                "WhatsApp gateway configuration is invalid.",  # رسالة آمنة
                internal_detail=f"Invalid META_WHATSAPP_API_VERSION format: {api_version!r}",  # تفاصيل للوج فقط
            )  # نهاية الرفع
        if not _PHONE_ID_PATTERN.fullmatch(phone_id):  # رفض أي معرف غير رقمي (مثل App ID بالخطأ أو مسار غير صالح)
            raise WhatsAppDeliveryError(  # خطأ 502 آمن
                "WhatsApp gateway configuration is invalid.",  # رسالة آمنة
                internal_detail="Invalid META_WHATSAPP_PHONE_NUMBER_ID format (expected digits only).",  # تفاصيل للوج فقط
            )  # نهاية الرفع
        return f"{_GRAPH_API_BASE_URL}/{api_version}/{phone_id}/messages"  # الرابط الرسمي النهائي المحصّن

    @property  # بناء ترويسات المصادقة الموحّدة لـ Meta Cloud API
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {(self._settings.meta_whatsapp_access_token or '').strip()}",  # توكن النظام الدائم
            "Content-Type": "application/json",  # صيغة الطلب القياسية لـ Graph API
        }  # نهاية الترويسات

    async def _get_client(self) -> httpx.AsyncClient:  # إنشاء أو إرجاع عميل httpx المشترك بأمان تحت القفل
        """Return a shared, pooled httpx.AsyncClient with strict timeouts and redirects disabled."""  # وصف الدالة
        if self._client is None or self._client.is_closed:  # فحص أولي سريع بدون تكلفة قفل
            async with self._client_lock:  # حماية التهيئة ضد التزامن
                if self._client is None or self._client.is_closed:  # فحص ثانٍ داخل القفل (Double-Checked Locking)
                    self._client = httpx.AsyncClient(  # بناء عميل إنتاجي محصّن
                        timeout=httpx.Timeout(_SEND_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT_SECONDS),  # مهل صريحة للاتصال والقراءة
                        limits=_POOL_LIMITS,  # إعادة استخدام اتصالات TLS بكفاءة تحت الضغط
                        follow_redirects=False,  # مهم أمنياً: منع توجيه ترويسة Bearer Token لأي رابط خارجي عبر Redirect
                    )  # نهاية بناء العميل
        return self._client  # إرجاع العميل الجاهز

    async def close(self) -> None:  # إغلاق جراج اتصالات httpx بنظافة وقت إيقاف FastAPI
        """Close the shared httpx.AsyncClient connection pool cleanly."""  # وصف الدالة
        async with self._client_lock:  # ضمان عدم تعارض الإغلاق مع طلب جارٍ إنشاء العميل
            if self._client is not None and not self._client.is_closed:  # الإغلاق فقط لو العميل مفتوح فعلاً
                try:  # عزل أي خطأ إغلاق بدون تعطيل إيقاف باقي خدمات السيرفر
                    await self._client.aclose()  # إغلاق جميع المقابس المفتوحة
                    logger.info("meta_whatsapp_http_client_closed")  # تسجيل نجاح الإغلاق
                except Exception as exc:  # تسجيل تحذير منظم
                    logger.warning("meta_whatsapp_http_client_close_failed", error_type=exc.__class__.__name__, error=str(exc))  # تحذير
                finally:  # تصفير المرجع دائماً
                    self._client = None  # تحرير المرجع

    async def send_text_message(self, recipient_phone: str, text: str) -> dict[str, Any]:  # إرسال رد نصي موثق عبر Meta Cloud API مع إعادة محاولة مرنة
        """Deliver a WhatsApp text reply to recipient_phone via Meta Cloud API."""  # وصف الدالة
        normalized_phone = normalize_phone_number(recipient_phone)  # توحيد رقم العميل لصيغة E.164 القياسية
        clean_to = normalized_phone.lstrip("+")  # Meta Graph API يتوقع أرقام E.164 بدون علامة "+" في حقل to
        if not clean_to or not clean_to.isdigit():  # رفض فوري لأي رقم مستلم غير صالح قبل لمس الشبكة
            raise WhatsAppDeliveryError(  # خطأ واضح بدون تسريب الرقم الخام
                "Invalid WhatsApp recipient phone number.",  # رسالة آمنة
                internal_detail="Recipient phone failed E.164 normalization prior to Meta dispatch.",  # تفاصيل للوج
            )  # نهاية الرفع

        clean_text = _UNSAFE_TEXT_CHARS.sub("", text or "").strip()[:_MAX_META_TEXT_CHARS]  # تنظيف النص وقصه لسقف Meta الرسمي
        if not clean_text:  # رفض إرسال رسالة نصية فارغة لـ Meta (التي سترفضها بـ 400 أصلاً)
            raise WhatsAppDeliveryError(  # خطأ واضح
                "Cannot send an empty WhatsApp message.",  # رسالة آمنة
                internal_detail="Outbound Meta WhatsApp message body was empty after sanitization.",  # تفاصيل للوج
            )  # نهاية الرفع

        recipient_hash = hash_sensitive_identifier(normalized_phone)  # بصمة مشفرة آمنة للوجات بدون تسريب رقم العميل

        if not self._has_credentials():  # التعامل مع غياب بيانات Meta حسب بيئة التشغيل (Fail-Closed في الإنتاج)
            if self._settings.is_production:  # في الإنتاج ممنوع تماماً الإرسال الوهمي الصامت
                logger.error("meta_whatsapp_credentials_missing_in_production", recipient_hash=recipient_hash)  # خطأ حرج
                raise WhatsAppDeliveryError(  # إيقاف واضح وتحديث عداد الفشل في Prometheus
                    "WhatsApp messaging service is not configured.",  # رسالة آمنة
                    internal_detail="META_WHATSAPP_ACCESS_TOKEN or META_WHATSAPP_PHONE_NUMBER_ID missing in production.",  # تفاصيل للوج
                )  # نهاية الرفع
            logger.warning(  # في التطوير المحلي فقط: وضع محاكاة آمن بدون طباعة الرقم الخام أو محتوى الرسالة الطبي
                "meta_whatsapp_credentials_not_configured_dry_run",  # اسم الحدث
                recipient_hash=recipient_hash,  # بصمة المستلم فقط
                text_chars=len(clean_text),  # طول النص فقط
            )  # نهاية التسجيل
            return {"status": "dry_run", "recipient_hash": recipient_hash, "chars": len(clean_text)}  # رد محاكاة آمن

        url = self._messages_url  # التحقق المبكر من سلامة الرابط قبل فتح الاتصال
        headers = self._headers  # ترويسات المصادقة
        payload: dict[str, Any] = {  # جسم الطلب القياسي المعتمد من Meta WhatsApp Cloud API
            "messaging_product": "whatsapp",  # المنتج الرسمي
            "recipient_type": "individual",  # إرسال لعميل فردي
            "to": clean_to,  # أرقام E.164 بدون علامة "+"
            "type": "text",  # رسالة نصية صافية
            "text": {"preview_url": False, "body": clean_text},  # تعطيل معاينة الروابط لسرعة ونظافة العرض الطبي
        }  # نهاية بناء الحمولة

        client = await self._get_client()  # جلب عميل httpx المشترك
        last_detail = "Unknown Meta WhatsApp delivery failure."  # حفظ آخر سبب داخلي للتسجيل عند استنفاد المحاولات

        for attempt in range(1, _MAX_SEND_ATTEMPTS + 1):  # حتى 3 محاولات للأعطال المؤقتة فقط (429 / 5xx / شبكة)
            try:  # إرسال الطلب عبر Connection Pool المشترك
                resp = await client.post(url, headers=headers, json=payload)  # إرسال POST لـ Graph API
            except (httpx.TimeoutException, httpx.NetworkError) as exc:  # أعطال شبكة أو مهلة مؤقتة قابلة لإعادة المحاولة
                last_detail = f"Meta network error on attempt {attempt}: {exc.__class__.__name__}: {exc}"  # ملخص داخلي
                logger.warning(  # تسجيل محاولة فاشلة بدون PII
                    "meta_whatsapp_send_transient_network_error",  # اسم الحدث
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
                    "meta_whatsapp_send_http_error",  # اسم الحدث
                    recipient_hash=recipient_hash,  # بصمة العميل
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل للوج فقط
                )  # نهاية التسجيل
                raise WhatsAppDeliveryError(  # رد 502 آمن
                    "Failed to deliver WhatsApp message.",  # رسالة آمنة
                    internal_detail=f"Meta HTTP error: {exc}",  # تفاصيل للوج فقط
                ) from exc  # ربط الاستثناء

            if resp.status_code >= 400:  # التعامل مع ردود الخطأ من Meta (تفريق المؤقت 429/5xx عن الدائم 400/401/403)
                err_fields, err_detail = _extract_meta_error_summary(resp)  # استخراج أكواد Meta التشخيصية بأمان
                last_detail = err_detail  # حفظ آخر تفاصيل داخلية
                if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < _MAX_SEND_ATTEMPTS:  # إعادة المحاولة فقط لـ 429/5xx
                    logger.warning(  # تسجيل تحذير وإعادة المحاولة
                        "meta_whatsapp_send_retrying",  # اسم الحدث
                        attempt=attempt,  # رقم المحاولة
                        recipient_hash=recipient_hash,  # بصمة العميل
                        **err_fields,  # status_code وأكواد Meta الآمنة
                    )  # نهاية التسجيل
                    await asyncio.sleep(_compute_retry_delay(attempt, resp))  # احترام Retry-After أو التراجع الأسي
                    continue  # المحاولة التالية
                logger.error(  # خطأ نهائي (400/401/403/404 أو نفاد المحاولات): تسجيل منظم بدون تسريب PII أو توكن
                    "meta_whatsapp_send_failed",  # اسم الحدث
                    attempt=attempt,  # رقم المحاولة
                    recipient_hash=recipient_hash,  # بصمة العميل
                    **err_fields,  # أكواد خطأ Meta وfbtrace_id فقط
                )  # نهاية التسجيل
                raise WhatsAppDeliveryError(  # رد 502 آمن لا يفضح جسم رد Meta الخام للعميل
                    "Failed to deliver WhatsApp message via Meta Cloud API.",  # رسالة آمنة للعميل
                    internal_detail=last_detail,  # التفاصيل للوج الداخلي فقط
                )  # نهاية الرفع

            try:  # فك استجابة النجاح (2xx) والتأكد إنها قاموس JSON سليم بدون أي # type: ignore
                parsed = resp.json()  # تحليل الرد
            except ValueError:  # لو Meta أو وكيل رجّع 200 بدون JSON سليم نرجّع قاموس حالة نظيف بدل انهيار
                return {"status": "sent", "http_status": resp.status_code}  # رد متوافق
            return parsed if isinstance(parsed, dict) else {"status": "sent", "data": parsed}  # ضمان نوع dict[str, Any] دائماً

        raise WhatsAppDeliveryError(  # حارس أخير لـ mypy لو خرجت الحلقة بدون إرجاع
            "Failed to deliver WhatsApp message via Meta Cloud API.",  # رسالة آمنة
            internal_detail=last_detail,  # آخر تفاصيل داخلية
        )  # نهاية الدالة

    async def mark_message_as_read(self, message_id: str) -> None:  # إرسال علامة القراءة الزرقاء بسرعة وبعزل تام للأخطاء
        """Mark an incoming WhatsApp message as read without ever disrupting reply delivery."""  # وصف الدالة
        clean_id = (message_id or "").strip()  # تنظيف معرف الرسالة
        if not clean_id or not self._has_credentials():  # تخطي صامت لو المعرف فارغ أو بيانات Meta غير مضبوطة
            return  # خروج آمن

        message_hash = hash_sensitive_identifier(clean_id)  # بصمة مشفرة للوجات بدون تسريب معرف خام
        payload = {  # جسم طلب علامة القراءة القياسي في Meta Cloud API
            "messaging_product": "whatsapp",  # المنتج الرسمي
            "status": "read",  # حالة القراءة الزرقاء
            "message_id": clean_id,  # معرف رسالة العميل الواردة
        }  # نهاية الحمولة

        try:  # تنفيذ الطلب عبر العميل المشترك بمهلة قصيرة (6 ثواني) وعزل كامل لأي خطأ
            url = self._messages_url  # التحقق من سلامة الرابط
            client = await self._get_client()  # جلب عميل httpx المشترك
            resp = await client.post(  # إرسال علامة القراءة
                url,  # رابط Graph API
                headers=self._headers,  # ترويسات المصادقة
                json=payload,  # حمولة القراءة
                timeout=_READ_RECEIPT_TIMEOUT_SECONDS,  # مهلة قصيرة مخصصة لعلامة القراءة فقط
            )  # استلام الرد
            if resp.status_code >= 400:  # رصد أي رفض من Meta (مثل توكن منتهي) وتسجيل تحذير منظم بدل تجاهله
                err_fields, _ = _extract_meta_error_summary(resp)  # استخراج أكواد Meta الآمنة
                logger.warning("meta_whatsapp_mark_read_rejected", message_hash=message_hash, **err_fields)  # تحذير منظم
        except Exception as exc:  # أي خطأ شبكة أو إعداد في علامة القراءة يُسجّل كتحذير فقط ولا يوقف الرد أبداً
            logger.warning(  # تسجيل آمن بالبصمة فقط
                "meta_whatsapp_mark_read_failed",  # اسم الحدث
                message_hash=message_hash,  # بصمة الرسالة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل للوج فقط
            )
