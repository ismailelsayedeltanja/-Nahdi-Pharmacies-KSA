"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/integrations/whatsapp/service.py` ده هو "منسّق محادثات واتساب الخلفي"
(WhatsApp Webhook Orchestration Service) بتاع صيدليات النهدي — بيستلم إشعارات
Meta Cloud API أو رسايل Twilio بعد ما تعدّي من بوابة التوقيع الأمني في
`app/api/v1/whatsapp.py`، وبعدين يدير دورة حياة كل رسالة في الخلفية بـ 5 خطوات:
1) استخراج وتوحيد رسائل العملاء النصية من هيكل Meta JSON المتداخل مع ربط كل
   رسالة باسم المرسل المطابق لـ `wa_id` بتاعه.
2) منع التكرار الذري (Idempotency) عبر مفتاح Redis `SET NX` علشان لو Meta أو
   Twilio أعادوا إرسال نفس الـ Webhook، العميل ميوصلوش ردين متكررين.
3) إرسال علامة القراءة (Read Receipt) بأمان بدون ما عطل فيها يعطّل الرد.
4) تمرير السؤال إلى `AdvancedRAGPipeline` بجلسة DB معزولة ومعرف جلسة موحد
   (`wa:+966...`) مرتبط ببروفايل العميل الدائم.
5) تقسيم الرد الطويل حسب سقف كل مزود (4000 حرف لـ Meta و1500 حرف لـ Twilio)
   وإرساله للعميل وتحديث عدادات المراقبة في Prometheus.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) عزل أعطال علامة القراءة (`mark_message_as_read`) ومهل زمنية صارمة:
   في الكود القديم كانت `mark_message_as_read` برّه الـ `try/except`؛ فلو API
   علامة القراءة عند Meta اتأخر أو رجّع 5xx، المهمة الخلفية بتقع كلها والعميل
   مش بيوصله أي رد! دلوقتي بقت معزولة بـ `try/except` ومهلة 5 ثواني، ومعاها
   مهل صارمة لخط الـ RAG (45 ثانية) والإرسال (15 ثانية) ومحدّد تزامن
   (`asyncio.Semaphore`) يحمي جراج اتصالات PostgreSQL وقت العواصف.
2) تحصين استخراج رسائل Meta ضد التلف والـ Batch Fan-Out DoS:
   لو Meta بعتت `changes: null` أو `contacts: null` أو عنصر واحد معطوب في دفعة
   فيها 10 رسايل، الكود القديم كان بيضرب `AttributeError` أو `ValidationError`
   ويضيّع الـ 9 رسايل السليمة! دلوقتي بنفحص نوع كل عقدة بدقة، ونعزل أخطاء
   التحقق لكل رسالة على حدة، ونربط كل `sender_name` برقم `wa_id` بتاعه بدقة،
   ونطبّق سقف 50 رسالة لكل إشعار Webhook.
3) حماية خصوصية العملاء ومنع تصادم الجلسات (Zero PII in Logs):
   - منع تكوين جلسة فارغة (`wa:`) لو رقم المرسل طلع غير صالح بعد التوحيد.
   - استبدال `sender=normalized_sender` و`message_id` الخام في اللوجات ببصمات
     مشفرة قصيرة (`hash_sensitive_identifier`) علشان أرقام تليفونات عملاء
     الصيدلية متتسجلش خام في اللوجات أبداً.
4) تقسيم الردود الطويلة تلقائياً + حماية Prometheus + إغلاق نظيف للمزود:
   - تقسيم الردود اللي تتجاوز سقف Twilio (1500 حرف) أو Meta (4000 حرف) على
     حدود الفقرات والجمل علشان الإرسال ما يترفضش بـ 400.
   - توحيد `provider` عبر `sanitize_metric_label` لمنع تضخم Labels في Prometheus،
     وإضافة `close()` لإغلاق اتصالات مزود الواتساب بنظافة وقت إيقاف السيرفر.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/dependencies.py`: بينشئ نسخة واحدة من `WhatsAppWebhookService` ويحقنها في `ServiceContainer`.
2) `app/api/v1/whatsapp.py`: بينادي `extract_messages_from_meta_payload` ثم يجدول `handle_inbound_whatsapp_message` كمهمة خلفية.
3) `app/integrations/whatsapp/` (`base.py`, `meta_cloud.py`, `twilio_provider.py`): طبقة الإرسال الفعلية لـ Meta أو Twilio.
4) `app/rag/pipeline.py` و`app/memory/redis_client.py` و`app/db/session.py`: خط الـ RAG ومنع التكرار وجلسات PostgreSQL.
5) `app/core/metrics.py` و`app/core/security.py`: عدادات `WHATSAPP_MESSAGES_TOTAL` وتوحيد الأرقام وتجهيل الهويات.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لمحدّد التزامن (Semaphore) وفرض المهل الزمنية (wait_for) على الـ RAG وإرسال رسائل واتساب
import inspect  # للتحقق هل مزود الواتساب يوفّر دالة close() غير متزامنة وقت إيقاف السيرفر
from typing import Any  # نوع مرن لفحص القواميس المتداخلة القادمة من Meta قبل الوصول لحقولها

from pydantic import (
    ValidationError,  # لعزل أي رسالة فردية تالفة داخل دفعة Meta بدون تعطيل باقي رسائل الدفعة
)

from app.core.config import get_settings  # جلب اسم مزود الواتساب المفعّل وإعدادات الخدمة
from app.core.exceptions import (
    RateLimitExceededError,  # تمييز حالة تجاوز حد الطلبات (429) عن الأعطال التقنية في المقاييس واللوجات
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.core.metrics import (  # عدّاد رسائل واتساب وقائمة المزودين المسموحة لمنع انفجار التعدد في Prometheus
    ALLOWED_WHATSAPP_PROVIDERS,  # القائمة الثابتة ("meta", "twilio", "other")
    WHATSAPP_MESSAGES_TOTAL,  # عدّاد الرسائل الواردة والصادرة وحالتها
    sanitize_metric_label,  # دالة قفل قيمة الـ Label على القائمة المسموحة فقط
)  # نهاية استيراد مقاييس المراقبة
from app.core.security import (  # تجهيل الأرقام للوج وتوحيدها لصيغة E.164
    hash_sensitive_identifier,
    normalize_phone_number,
)
from app.db.session import get_session_factory  # مصنع جلسات PostgreSQL المعزولة لكل مهمة خلفية
from app.integrations.whatsapp.base import (
    WhatsAppProvider,  # الواجهة القياسية لمزودي الواتساب (Meta / Twilio)
)
from app.integrations.whatsapp.meta_cloud import (
    MetaWhatsAppCloudProvider,  # مزود Meta WhatsApp Cloud API الرسمي
)
from app.integrations.whatsapp.twilio_provider import (
    TwilioWhatsAppProvider,  # مزود Twilio WhatsApp API
)
from app.memory.redis_client import (
    RedisMemoryClient,  # عميل Redis لمنع تكرار رسائل الـ Webhook ذرياً (SET NX)
)
from app.rag.pipeline import (
    AdvancedRAGPipeline,  # المايسترو الرئيسي لمعالجة سؤال العميل وإنتاج الإجابة
)
from app.schemas.chat import ChatRequest  # نموذج طلب الشات المحقّق الممرّر لخط الـ RAG
from app.schemas.whatsapp import (  # نماذج إشعار Meta والرسالة الموحدة
    MetaWebhookPayload,
    WhatsAppInboundMessage,
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.integrations.whatsapp.service)

_MAX_MESSAGES_PER_PAYLOAD = 50  # سقف أقصى لعدد الرسائل المستخرجة من إشعار Meta واحد لمنع هجمات إغراق المهام الخلفية
_MAX_CONCURRENT_WHATSAPP_JOBS = 20  # أقصى عدد رسائل واتساب تُعالج بالتوازي لحماية DB Pool ورصيد Groq
_READ_RECEIPT_TIMEOUT_SECONDS = 5.0  # مهلة قصيرة لعلامة القراءة علشان متأخرش بدء الـ RAG أبداً
_RAG_DISPATCH_TIMEOUT_SECONDS = 45.0  # مهلة قصوى لتنفيذ خط الـ RAG الكامل داخل المهمة الخلفية
_SEND_REPLY_TIMEOUT_SECONDS = 15.0  # مهلة إرسال رسالة الرد الواحدة عبر Meta أو Twilio
_META_MAX_REPLY_CHARS = 4_000  # سقف آمن أقل قليلاً من حد Meta الرسمي (4096 حرف) لتفادي رفض الرسائل الطويلة
_TWILIO_MAX_REPLY_CHARS = 1_500  # سقف آمن أقل قليلاً من حد Twilio WhatsApp الرسمي (1600 حرف)
_MAX_REPLY_PARTS = 5  # سقف عدد الأجزاء المرسلة لرد واحد لمنع إغراق شاشة العميل برسائل متتالية
_SPLIT_SEPARATORS: tuple[str, ...] = ("\n\n", "\n", ".", "؟", "!", "؛", "،", " ")  # نقاط القطع الطبيعية المفضلة لتقسيم الردود الطويلة


def build_whatsapp_provider() -> WhatsAppProvider:  # مصنع اختيار مزود الواتساب المعتمد حسب إعدادات البيئة (.env)
    """Factory returning the configured WhatsApp provider (Meta Cloud API or Twilio)."""  # وصف الدالة
    settings = get_settings()  # قراءة الإعدادات الموثّقة من الرام
    provider_name = (settings.whatsapp_provider or "meta").strip().lower()  # توحيد اسم المزود لحروف صغيرة بدون فراغات
    if provider_name == "twilio":  # اختيار مزود Twilio عند ضبطه صراحةً
        return TwilioWhatsAppProvider()  # إرجاع نسخة Twilio
    return MetaWhatsAppCloudProvider()  # الافتراضي الرسمي: Meta WhatsApp Cloud API


def _extract_contact_names_map(raw_contacts: Any) -> tuple[dict[str, str], str | None]:  # بناء خريطة ربط كل wa_id باسم المرسل بدقة
    """Map contact wa_id values to profile names while safely handling malformed Meta contact entries."""  # وصف الدالة
    names_by_id: dict[str, str] = {}  # خريطة الرقم (الخام والموحد) -> اسم البروفايل
    single_fallback_name: str | None = None  # احتياطي فقط لو الإشعار فيه جهة اتصال واحدة بدون wa_id
    if not isinstance(raw_contacts, list):  # حماية ضد contacts=None أو نوع غير قائمة
        return names_by_id, single_fallback_name  # خريطة فارغة آمنة

    for contact in raw_contacts:  # المرور على جهات الاتصال داخل قيمة التغيير
        if not isinstance(contact, dict):  # تخطي أي عنصر غير قاموسي
            continue  # الانتقال للتالي
        profile = contact.get("profile")  # قراءة كائن البروفايل
        raw_name = profile.get("name") if isinstance(profile, dict) else None  # استخراج الاسم بأمان بدون AttributeError
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None  # تنظيف الاسم
        if not name:  # لو جهة الاتصال بدون اسم نتخطاها
            continue  # الانتقال للتالي
        if len(raw_contacts) == 1:  # حفظ الاحتياطي فقط عند وجود جهة اتصال وحيدة في التغيير
            single_fallback_name = name  # تعيين الاسم الاحتياطي
        raw_wa_id = contact.get("wa_id")  # قراءة معرف رقم واتساب الخاص بهذه الجهة
        if isinstance(raw_wa_id, str) and raw_wa_id.strip():  # ربط الاسم بالصيغة الخام والموحّدة معاً لدقة المطابقة
            clean_wa_id = raw_wa_id.strip()  # الرقم الخام كما أرسلته Meta
            names_by_id[clean_wa_id] = name  # ربط بالصيغة الخام
            normalized_wa_id = normalize_phone_number(clean_wa_id)  # توحيد لصيغة E.164
            if normalized_wa_id:  # ربط بالصيغة الموحّدة أيضاً
                names_by_id[normalized_wa_id] = name  # حفظ الربط الموحّد
    return names_by_id, single_fallback_name  # إرجاع الخريطة والاحتياطي


def _split_whatsapp_message(text: str, *, max_chars: int) -> list[str]:  # تقسيم الرد الطويل بذكاء على حدود الفقرات والجمل حسب سقف المزود
    """Split an outbound reply cleanly along paragraph/sentence boundaries within provider character limits."""  # وصف الدالة
    cleaned = (text or "").strip()  # تنظيف أطراف الرد
    if not cleaned:  # لا يوجد نص للإرسال
        return []  # قائمة فارغة
    safe_limit = max(100, int(max_chars))  # ضمان حد أدنى منطقي للقطعة الواحدة
    if len(cleaned) <= safe_limit:  # معظم ردود النهدي المختصرة تمر في رسالة واحدة مباشرة
        return [cleaned]  # رسالة واحدة بدون تقسيم

    parts: list[str] = []  # تجميع الأجزاء المقسمة
    remaining = cleaned  # النص المتبقي للتقسيم
    while remaining and len(parts) < _MAX_REPLY_PARTS:  # الاستمرار حتى ينتهي النص أو نبلغ سقف 5 أجزاء
        if len(remaining) <= safe_limit:  # آخر جزء يدخل بالكامل
            parts.append(remaining)  # إضافته
            break  # اكتمال التقسيم
        window = remaining[:safe_limit]  # النافذة المسموحة للجزء الحالي
        split_at = safe_limit  # نقطة القطع الافتراضية عند الحد الأقصى
        min_accept = int(safe_limit * 0.5)  # تفضيل نقطة قطع في النصف الثاني فقط لتفادي رسائل قصيرة جداً
        for sep in _SPLIT_SEPARATORS:  # البحث عن أفضل فاصل طبيعي (فقرة -> سطر -> نقطة -> علامة استفهام -> مسافة)
            idx = window.rfind(sep)  # آخر ظهور للفاصل داخل النافذة
            if idx >= min_accept:  # لو في النصف الثاني من النافذة
                split_at = idx + len(sep)  # القطع مباشرة بعد الفاصل
                break  # اعتماد أفضل فاصل
        piece = remaining[:split_at].strip()  # استخراج الجزء الحالي
        if piece:  # إضافته لو غير فارغ
            parts.append(piece)  # حفظ الجزء
        next_remaining = remaining[split_at:].strip()  # النص المتبقي للجزء التالي
        if len(next_remaining) >= len(remaining):  # ضمان رياضي لتقدم المؤشر ومنع أي حلقة لا نهائية
            next_remaining = remaining[safe_limit:].strip()  # تقدم إجباري مضمون
        remaining = next_remaining  # تحديث المتبقي
    return parts  # إرجاع قائمة الرسائل الجاهزة للإرسال المتتابع


class WhatsAppWebhookService:  # المنسّق الخلفي لرسائل واتساب: الاستخراج، منع التكرار، تشغيل الـ RAG، تقسيم وإرسال الرد
    """Parses Meta/Twilio webhooks, deduplicates retries, invokes AdvancedRAGPipeline, and replies."""  # وصف الكلاس

    def __init__(  # حقن خط الـ RAG وعميل Redis ومزود الواتساب وضبط محدّد التزامن
        self,  # النسخة الحالية
        *,  # إجبار التمرير بالاسم لوضوح الحقن
        rag_pipeline: AdvancedRAGPipeline,  # محرك الـ RAG الرئيسي
        redis_client: RedisMemoryClient,  # عميل Redis لمنع التكرار الذري
        provider: WhatsAppProvider | None = None,  # مزود الإرسال (Meta أو Twilio؛ يمكن تمرير Mock في الاختبارات)
        max_concurrent_jobs: int = _MAX_CONCURRENT_WHATSAPP_JOBS,  # سقف المهام الخلفية المتزامنة
    ) -> None:  # لا ترجع قيمة
        self._pipeline = rag_pipeline  # حفظ خط الـ RAG
        self._redis = redis_client  # حفظ عميل Redis
        self._provider = provider or build_whatsapp_provider()  # اختيار المزود الممرّر أو المصنوع من الإعدادات
        self._settings = get_settings()  # جلب إعدادات الخدمة
        self._semaphore = asyncio.Semaphore(max(1, int(max_concurrent_jobs)))  # محدّد تزامن يحمي DB Pool وGroq وقت الذروة

    @staticmethod  # استخراج رسائل العملاء النصية من إشعار Meta المتداخل بأمان تام ضد الحقول الناقصة والتالفة
    def extract_messages_from_meta_payload(
        payload: MetaWebhookPayload,  # الإشعار المحقق مبدئياً من Pydantic
    ) -> list[WhatsAppInboundMessage]:  # ترجّع قائمة الرسائل الموحدة والصالحة فقط ضمن سقف 50 رسالة
        """Extract normalized inbound text messages from a Meta Cloud API webhook payload safely."""  # وصف الدالة
        inbound: list[WhatsAppInboundMessage] = []  # تجميع الرسائل السليمة
        for entry in payload.entry:  # المرور على عناصر entry في الإشعار
            if not isinstance(entry, dict):  # حماية ضد أي عنصر غير قاموسي
                continue  # تخطي العنصر
            raw_changes = entry.get("changes")  # قراءة مصفوفة التغييرات
            if not isinstance(raw_changes, list):  # حماية ضد changes=None أو نوع خاطئ
                continue  # الانتقال للـ entry التالي

            for change in raw_changes:  # المرور على كل تغيير داخل الـ entry
                if not isinstance(change, dict):  # تخطي أي عنصر غير قاموسي
                    continue  # الانتقال للتغيير التالي
                value = change.get("value")  # قراءة كائن القيمة الفعلي
                if not isinstance(value, dict):  # حماية ضد value=None
                    continue  # الانتقال للتغيير التالي
                raw_messages = value.get("messages")  # قراءة قائمة الرسائل الواردة (إشعارات الحالة مثل delivered لا تحتوي messages)
                if not isinstance(raw_messages, list) or not raw_messages:  # تجاهل إشعارات الحالة أو القوائم الفارغة بنظافة
                    continue  # الانتقال للتغيير التالي

                contact_names, fallback_name = _extract_contact_names_map(value.get("contacts"))  # بناء خريطة أسماء المرسلين

                for msg in raw_messages:  # المرور على كل رسالة واردة داخل التغيير
                    if len(inbound) >= _MAX_MESSAGES_PER_PAYLOAD:  # حماية السيرفر من إغراق المهام الخلفية في إشعار واحد
                        logger.warning(  # تسجيل بلوغ السقف بدون تسريب أي بيانات عملاء
                            "whatsapp_meta_payload_messages_capped",  # اسم الحدث
                            max_messages=_MAX_MESSAGES_PER_PAYLOAD,  # السقف الأقصى
                        )  # نهاية التسجيل
                        return inbound  # إرجاع الرسائل المجمّعة ضمن السقف
                    if not isinstance(msg, dict):  # تخطي أي عنصر رسالة تالف
                        continue  # الانتقال للرسالة التالية

                    msg_type = str(msg.get("type") or "").strip().lower()  # نوع الرسالة (text / image / audio / reaction...)
                    if msg_type != "text":  # حالياً نعالج الرسائل النصية فقط ونتجاهل الوسائط والتفاعلات بأمان
                        continue  # الانتقال للرسالة التالية

                    text_obj = msg.get("text")  # كائن النص الفرعي
                    raw_body = text_obj.get("body") if isinstance(text_obj, dict) else None  # قراءة النص بأمان ضد text=None
                    text_body = raw_body.strip() if isinstance(raw_body, str) else ""  # تنظيف نص الرسالة
                    if not text_body:  # تجاهل الرسائل النصية الفارغة
                        continue  # الانتقال للرسالة التالية

                    raw_from = str(msg.get("from") or "").strip()  # رقم المرسل كما أرسلته Meta
                    normalized_from = normalize_phone_number(raw_from)  # توحيده لمطابقة خريطة الأسماء
                    sender_name = (  # مطابقة دقيقة لاسم صاحب هذه الرسالة تحديداً عبر wa_id
                        contact_names.get(raw_from)
                        or (contact_names.get(normalized_from) if normalized_from else None)
                        or fallback_name
                    )  # نهاية استخراج اسم المرسل
                    raw_timestamp = msg.get("timestamp")  # قراءة التوقيت الاختياري
                    clean_timestamp = str(raw_timestamp).strip() if raw_timestamp is not None else None  # تحويل None بأمان بدل "None"

                    try:  # عزل خطأ تحقق أي رسالة فردية حتى لا تضيع باقي رسائل الدفعة السليمة
                        inbound.append(  # إضافة الرسالة الموثّقة
                            WhatsAppInboundMessage(  # التحقق عبر Pydantic v2 (يوحّد الرقم ويفحص المعرف والتوقيت والنص)
                                message_id=str(msg.get("id") or "").strip(),  # معرف الرسالة لمنع التكرار
                                from_number=raw_from,  # رقم المرسل (يُوحّد تلقائياً لـ E.164 داخل النموذج)
                                sender_name=sender_name,  # اسم المرسل المنضّف
                                text=text_body,  # نص السؤال
                                provider="meta",  # المزود الرسمي
                                timestamp=clean_timestamp or None,  # التوقيت أو None
                            )
                        )  # نهاية الإضافة
                    except ValidationError as exc:  # تسجيل تحذير منظم بدون طباعة رقم أو نص العميل (Zero PII/PHI)
                        logger.warning(  # تسجيل تخطي الرسالة المعطوبة فقط
                            "whatsapp_meta_message_validation_skipped",  # اسم الحدث
                            error_count=len(exc.errors()),  # عدد أخطاء التحقق فقط
                        )  # نهاية التسجيل
        return inbound  # إرجاع جميع الرسائل الصالحة والموحدة

    async def _mark_read_safely(self, message_id: str, message_hash: str) -> None:  # إرسال علامة القراءة معزولة تماماً عن مسار الرد
        """Send a read receipt with a short timeout; never allow read-receipt failures to block replies."""  # وصف الدالة
        try:  # عزل أي عطل أو مهلة في علامة القراءة حتى لا تمنع وصول إجابة الصيدلية للعميل
            await asyncio.wait_for(  # سقف 5 ثواني فقط
                self._provider.mark_message_as_read(message_id),  # طلب وضع علامة مقروء عند المزود
                timeout=_READ_RECEIPT_TIMEOUT_SECONDS,  # سقف المهلة
            )  # اكتمال الطلب
        except Exception as exc:  # تسجيل تحذير منظم ومتابعة تنفيذ خط الـ RAG فوراً
            logger.warning(  # تسجيل بدون تسريب معرف خام أو رقم هاتف
                "whatsapp_mark_read_failed",  # اسم الحدث
                message_hash=message_hash,  # بصمة الرسالة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل (مؤمنة بفلتر logging.py)
            )  # نهاية التسجيل

    async def handle_inbound_whatsapp_message(self, message: WhatsAppInboundMessage) -> None:  # المعالجة الخلفية الكاملة لرسالة واتساب واحدة
        """Process a single WhatsApp message asynchronously in the background with full resilience."""  # وصف الدالة
        provider_label = sanitize_metric_label(message.provider, ALLOWED_WHATSAPP_PROVIDERS)  # قفل قيمة المزود في Prometheus
        message_hash = hash_sensitive_identifier(message.message_id)  # بصمة مشفرة آمنة لمعرف الرسالة في اللوجات

        normalized_sender = normalize_phone_number(message.from_number)  # توحيد رقم العميل لصيغة E.164 القياسية
        if not normalized_sender:  # حماية حرجة: منع إنشاء جلسة فارغة "wa:" تجمع عملاء مختلفين معاً
            WHATSAPP_MESSAGES_TOTAL.labels(direction="inbound", provider=provider_label, status="invalid").inc()  # عداد الرسائل غير الصالحة
            logger.warning("whatsapp_invalid_sender_skipped", message_hash=message_hash, provider=provider_label)  # تحذير آمن بدون PII
            return  # إيقاف آمن
        sender_hash = hash_sensitive_identifier(normalized_sender)  # بصمة مشفرة لرقم العميل (ممنوع طباعة الرقم الخام في اللوج)

        # 1. منع معالجة نفس رسالة Meta/Twilio مرتين عبر مفتاح Redis ذري (SET NX)
        is_new = await self._redis.mark_webhook_message_processed(message.message_id)  # حجز ذري لمدة ساعة
        if not is_new:  # لو الرسالة مكررة نحدّث المقياس ونسجل بالبصمة ونخرج فوراً
            WHATSAPP_MESSAGES_TOTAL.labels(direction="inbound", provider=provider_label, status="duplicate").inc()  # عداد التكرارات
            logger.info("whatsapp_duplicate_message_skipped", message_hash=message_hash, provider=provider_label)  # لوج نظيف
            return  # خروج فوري بدون استهلاك Groq

        WHATSAPP_MESSAGES_TOTAL.labels(direction="inbound", provider=provider_label, status="received").inc()  # تسجيل استلام رسالة جديدة

        async with self._semaphore:  # حجز خانة تزامن لحماية جراج اتصالات DB ومعدل طلبات Groq وقت الذروة
            await self._mark_read_safely(message.message_id, message_hash)  # علامة القراءة معزولة بمهلة 5 ثواني

            session_id = f"wa:{normalized_sender}"  # معرف جلسة واتساب الموحّد المرتبط ببروفايل العميل الدائم
            reply_char_limit = _TWILIO_MAX_REPLY_CHARS if provider_label == "twilio" else _META_MAX_REPLY_CHARS  # سقف طول الرسالة لكل مزود
            session_factory = get_session_factory()  # مصنع جلسات PostgreSQL

            async with session_factory() as db:  # جلسة DB مستقلة ونظيفة لكل رسالة خلفية
                try:  # تنفيذ خط الـ RAG وتقسيم وإرسال الرد بمهل زمنية صارمة
                    rag_response = await asyncio.wait_for(  # مهلة 45 ثانية لخط الـ RAG الكامل
                        self._pipeline.process_chat_request(  # تشغيل المراحل العشرة (حماية، ذاكرة، لهجة، بحث، توليد)
                            db=db,  # جلسة DB
                            request=ChatRequest(  # بناء طلب شات قياسي محقّق
                                session_id=session_id,  # معرف الجلسة الموحّد
                                message=message.text,  # سؤال العميل
                                channel="whatsapp",  # القناة
                                user_phone=normalized_sender,  # رقم العميل لربط تفضيلات اللهجة والبروفايل
                            ),
                        ),
                        timeout=_RAG_DISPATCH_TIMEOUT_SECONDS,  # سقف المهلة
                    )  # استلام استجابة الـ RAG الكاملة

                    reply_parts = _split_whatsapp_message(rag_response.answer, max_chars=reply_char_limit)  # تقسيم آمن لو الرد طويل
                    for part in reply_parts:  # إرسال الأجزاء بالترتيب بمهلة 15 ثانية لكل جزء
                        await asyncio.wait_for(  # فرض مهلة أمان على طلب الإرسال الشبكي
                            self._provider.send_text_message(  # إرسال الرد الفعلي عبر Meta أو Twilio
                                recipient_phone=normalized_sender,  # رقم العميل الموحّد بصيغة E.164
                                text=part,  # نص الرد المنضّف والمقسّم
                            ),
                            timeout=_SEND_REPLY_TIMEOUT_SECONDS,  # سقف المهلة
                        )  # اكتمال إرسال الجزء

                    WHATSAPP_MESSAGES_TOTAL.labels(direction="outbound", provider=provider_label, status="sent").inc()  # تسجيل نجاح التوصيل
                    logger.info(  # تسجيل مقاييس التوصيل ببصمات مشفرة فقط بدون أي رقم عميل أو نص طبي (Zero PII/PHI)
                        "whatsapp_reply_dispatched",  # اسم الحدث الموحّد
                        provider=provider_label,  # المزود
                        message_hash=message_hash,  # بصمة الرسالة
                        sender_hash=sender_hash,  # بصمة رقم العميل (بدل الرقم الخام!)
                        dialect=rag_response.detected_dialect.value,  # اللهجة المكتشفة
                        parts_sent=len(reply_parts),  # عدد أجزاء الرد
                        latency_ms=rag_response.latency_ms,  # زمن الاستجابة بالمللي ثانية
                    )  # نهاية التسجيل
                except RateLimitExceededError:  # حالة تجاوز العميل لحد الطلبات (429): رصد مستقل بدون خلطها بالأعطال التقنية
                    WHATSAPP_MESSAGES_TOTAL.labels(direction="outbound", provider=provider_label, status="rate_limited").inc()  # عداد التقييد
                    logger.warning(  # تحذير منظم بالبصمات فقط
                        "whatsapp_message_rate_limited",  # اسم الحدث
                        provider=provider_label,  # المزود
                        message_hash=message_hash,  # بصمة الرسالة
                        sender_hash=sender_hash,  # بصمة العميل
                    )  # نهاية التسجيل
                except TimeoutError:  # لو خط الـ RAG أو إرسال الرد عدّى المهلة الزمنية
                    try:  # ضمان نظافة جلسة DB قبل الإغلاق
                        await db.rollback()  # التراجع عن أي معاملة مفتوحة
                    except Exception as rollback_exc:
                        logger.debug("db_rollback_failed", error_type=rollback_exc.__class__.__name__)
                    WHATSAPP_MESSAGES_TOTAL.labels(direction="outbound", provider=provider_label, status="timeout").inc()  # عداد المهل
                    logger.error(  # تسجيل العطل ببصمات آمنة بدون PII
                        "whatsapp_message_processing_timeout",  # اسم الحدث
                        provider=provider_label,  # المزود
                        message_hash=message_hash,  # بصمة الرسالة
                        sender_hash=sender_hash,  # بصمة العميل
                    )  # نهاية التسجيل
                except Exception as exc:  # أي عطل آخر في الـ RAG أو قاعدة البيانات أو بوابة Meta/Twilio
                    try:  # ضمان Rollback نظيف لعدم ترك اتصال DB في حالة معلّقة
                        await db.rollback()  # التراجع النظيف
                    except Exception as rollback_exc:
                        logger.debug("db_rollback_failed", error_type=rollback_exc.__class__.__name__)
                    WHATSAPP_MESSAGES_TOTAL.labels(direction="outbound", provider=provider_label, status="failed").inc()  # عداد الفشل
                    logger.error(  # تسجيل تفاصيل العطل بالبصمات الآمنة فقط (مؤمنة بفلتر logging.py)
                        "whatsapp_message_processing_failed",  # اسم الحدث
                        provider=provider_label,  # المزود
                        message_hash=message_hash,  # بصمة الرسالة
                        sender_hash=sender_hash,  # بصمة العميل
                        error_type=exc.__class__.__name__,  # نوع الخطأ
                        error=str(exc),  # التفاصيل للوج الداخلي فقط
                    )  # نهاية التسجيل

    async def close(self) -> None:  # إغلاق موارد مزود الواتساب (مثل httpx.AsyncClient) بنظافة وقت إيقاف السيرفر
        """Gracefully close underlying WhatsApp provider HTTP resources on shutdown if supported."""  # وصف الدالة
        close_fn = getattr(self._provider, "close", None)  # فحص هل المزود يوفّر دالة close
        if close_fn is None:  # لو المزود لا يحتفظ باتصال دائم نخرج بأمان
            return  # خروج نظيف
        try:  # عزل أي خطأ إغلاق بدون تعطيل إيقاف باقي خدمات السيرفر
            if inspect.iscoroutinefunction(close_fn):  # استدعاء غير متزامن لو دالة async
                await close_fn()  # انتظار الإغلاق
            elif callable(close_fn):  # استدعاء مباشر لو دالة عادية
                close_fn()  # تنفيذ الإغلاق
            logger.info("whatsapp_provider_closed")  # تسجيل نجاح الإغلاق
        except Exception as exc:  # تسجيل تحذير منظم فقط
            logger.warning("whatsapp_provider_close_failed", error_type=exc.__class__.__name__, error=str(exc))  # تحذير آمن
