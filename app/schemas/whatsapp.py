"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/schemas/whatsapp.py` ده هو "بوابة فحص وتوحيد رسايل واتساب الواردة" —
أي إشعار Webhook جاي من سيرفرات Meta Cloud API أو رسالة جاية من Twilio لازم
يعدّي على النماذج دي الأول علشان نتحقق من سلامة بنيته ونحوّله لشكل واحد موحّد
ونضيف (`WhatsAppInboundMessage`) يفهمه محرك الـ RAG وذاكرة المحادثات من غير ما
يفرق معاهم الرسالة جت من Meta ولا Twilio.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) حماية خصوصية العملاء والمرضى (PII/PHI Protection): حطينا `repr=False` على
   `from_number` و`sender_name` و`text` و`body` علشان لو حصل خطأ واتطبع الكائن
   في اللوجات أو Tracebacks، رقم تليفون العميل واسمه وأعراضه الطبية متتفضحش أبداً.
2) توحيد رقم المرسل ومنع الحقن (Normalization & Input Hardening):
   - توحيد `from_number` تلقائياً لصيغة E.164 عبر `normalize_phone_number` من
     `app/core/security.py` علشان نفس العميل سواء كلمنا من Meta (`9665...`) أو
     Twilio (`whatsapp:+9665...`) يتربط بنفس `UserProfile` في PostgreSQL.
   - فحص `message_id` بنمط يسمح بصيغة Meta (`wamid....=`) وصيغة Twilio (`SM...`)
     ويمنع أي رموز Wildcards (`*` و`?`) علشان مفتاح منع التكرار في Redis ميتحقنش.
   - حصر `provider` في القيم الرسمية فقط (`meta` أو `twilio`) وتنظيف نص الرسالة
     من محارف التحكم والـ Null Bytes مع الحفاظ على السطور الجديدة، وبسقف 4096 حرف.
3) مرونة الإنتاج ضد تحديثات Meta + الحماية من DoS:
   - في `MetaWebhookPayload` اخترنا `extra="ignore"` عن قصد لأن Meta بتضيف حقول
     جديدة لإشعارات الـ Webhook من وقت للتاني؛ فلو عملناها `forbid` رسايل العملاء
     هتقف فجأة! وفي نفس الوقت قفلناها بسقف أمان (50 `entry` وبعمق تداخل 12 مستوى)
     ضد هجمات إغراق الذاكرة والتداخل العميق.
   - أما `WhatsAppInboundMessage` و`WhatsAppTextBody` فـ `extra="forbid"` لأنهم
     نماذج داخلية محكمة بتكشف أي خطأ إملائي في الكود فوراً.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/whatsapp.py`: بيستورد `MetaWebhookPayload` (لفحص طلب Meta) و`WhatsAppInboundMessage` (لبناء رسالة Twilio وتمرير الرسايل للمهمة الخلفية).
2) `app/integrations/whatsapp/service.py`: بياخد `MetaWebhookPayload` ويستخرج منه قائمة `WhatsAppInboundMessage` ويشغّل عليها الـ RAG.
3) `app/core/security.py`: بنستورد منه `normalize_phone_number` لتوحيد أرقام المرسلين لصيغة E.164 القياسية.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import re  # للتعبيرات النمطية الصارمة لفحص معرف الرسالة والتوقيت وتنظيف محارف التحكم
from typing import (  # Any لبنية JSON المتداخلة من Meta، وLiteral لحصر أسماء المزودين المعتمدين فقط
    Any,
    Literal,
)

from pydantic import (  # أدوات Pydantic v2 لبناء وتأمين وفحص النماذج
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from app.core.security import (
    normalize_phone_number,  # دالة توحيد أرقام الهواتف المصرية/السعودية لصيغة E.164 الآمنة
)

_MAX_WHATSAPP_TEXT_CHARS = 4096  # السقف الرسمي لرسايل واتساب وحماية لسياق Groq وتكلفة التوكنات ومنع DoS
_MAX_META_ENTRIES = 50  # سقف عدد عناصر entry في إشعار Meta الواحد لحماية الرام وقائمة المهام الخلفية
_MAX_META_NESTING_DEPTH = 12  # سقف عمق التداخل في JSON (إشعارات Meta الحقيقية عمقها ~6 مستويات) لمنع Deep Nesting DoS
_MESSAGE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:=+/-]{1,128}$")  # يقبل wamid من Meta (Base64) وMessageSid من Twilio ويمنع المسافات والنجوم
_TIMESTAMP_PATTERN = re.compile(r"^[0-9TZ:.+-]{1,64}$")  # يقبل Unix epoch من Meta أو صيغة ISO-8601 ويمنع أي نص عشوائي أو حقن
_ALL_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")  # إزالة كل محارف التحكم والأسطر الجديدة من الأسماء والمعرفات لمنع Log Injection
_UNSAFE_TEXT_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم مع الإبقاء على السطور والـ Tab في نص الرسالة
_WhatsAppProvider = Literal["meta", "twilio"]  # المزودان المعتمدان فقط في المنصة لمنع تمرير قيم مجهولة


def _check_json_depth(node: Any, *, depth: int = 0) -> None:  # فحص عمق التداخل في قاموس Meta لمنع هجمات استهلاك المكدس والذاكرة
    """Ensure nested Meta webhook structures stay within a safe recursion depth ceiling."""  # وصف الدالة
    if depth > _MAX_META_NESTING_DEPTH:  # لو المهاجم بعت JSON متداخل عشرات المستويات لإسقاط المعالج
        raise ValueError(f"Webhook payload nesting exceeds maximum allowed depth ({_MAX_META_NESTING_DEPTH}).")  # رفض فوري بـ 422
    if isinstance(node, dict):  # المرور على قيم القاموس المتداخل
        for val in node.values():  # فحص كل قيمة داخل القاموس
            if isinstance(val, (dict, list)):  # الاستدعاء المتكرر فقط للعقد المركّبة لتسريع الفحص
                _check_json_depth(val, depth=depth + 1)  # زيادة مستوى العمق بواحد
    elif isinstance(node, list):  # المرور على عناصر القائمة المتداخلة
        for item in node:  # فحص كل عنصر داخل القائمة
            if isinstance(item, (dict, list)):  # فحص العناصر المركّبة فقط
                _check_json_depth(item, depth=depth + 1)  # زيادة مستوى العمق بواحد


class WhatsAppTextBody(BaseModel):  # تمثيل كائن النص الفرعي داخل رسالة Meta (`message["text"]`) بعد تنظيفه وتأمينه
    """Validated text body object inside a WhatsApp text message."""  # وصف النموذج

    model_config = ConfigDict(  # إعدادات صارمة لنموذج النص الداخلي
        extra="forbid",  # منع أي حقول مجهولة غير متوقعة داخل جسم النص
        str_strip_whitespace=True,  # إزالة المسافات الزائدة من الطرفين تلقائياً
    )  # نهاية إعدادات النموذج

    body: str = Field(  # محتوى الرسالة النصية
        ...,  # حقل إجباري
        min_length=1,  # منع الرسائل النصية الفارغة
        max_length=_MAX_WHATSAPP_TEXT_CHARS,  # سقف 4096 حرف مطابق لحدود واتساب وحماية لتكلفة Groq
        repr=False,  # حماية PHI/PII: منع طباعة سؤال العميل الطبي في اللوجات أو Tracebacks
        description="Sanitized WhatsApp text message body.",  # وصف Swagger
    )  # نهاية حقل body

    @field_validator("body")  # تنظيف النص من محارف التحكم الخطرة والتأكد إنه مش كله مسافات
    @classmethod  # متطلب أساسي في Pydantic v2
    def _sanitize_body(cls, value: str) -> str:  # تنضيفة جسم الرسالة
        cleaned = _UNSAFE_TEXT_CHARS.sub("", value).strip()  # إزالة Null Bytes ومحارف التحكم المخفية مع حفظ السطور الجديدة
        if not cleaned:  # لو الرسالة كانت فاضية بعد إزالة المحارف الخفية
            raise ValueError("WhatsApp message body cannot be empty.")  # رفض مبكر بـ 422
        return cleaned  # إرجاع النص النظيف


class WhatsAppInboundMessage(BaseModel):  # العقد الموحّد لكل رسالة واتساب واردة سواء من Meta أو Twilio قبل تسليمها للـ RAG
    """Normalized WhatsApp message extracted from Meta or Twilio webhook payloads."""  # وصف النموذج

    model_config = ConfigDict(  # قواعد تحقق محكمة لأن الكائن ده بيتبني داخلياً وبيتحول لطلب RAG
        extra="forbid",  # كشف أي حقل زائد أو خطأ إملائي مبكراً
        str_strip_whitespace=True,  # تنظيف الفراغات الطرفية تلقائياً
    )  # نهاية إعدادات النموذج

    message_id: str = Field(  # معرف الرسالة الفريد (يُستخدم كمفتاح في Redis لمنع معالجة نفس الرسالة مرتين)
        ...,  # حقل إجباري
        min_length=1,  # لا يقبل معرفاً فارغاً
        max_length=128,  # يكفي معرفات Meta الطويلة (wamid....) ومعرفات Twilio (SM...)
        description="Unique provider message ID used for Redis deduplication.",  # وصف Swagger
    )  # نهاية حقل message_id
    from_number: str = Field(  # رقم هاتف العميل المرسل (يُوحّد تلقائياً لصيغة E.164 مثل +966501234567)
        ...,  # حقل إجباري
        min_length=3,  # أقل طول ممكن لرقم هاتف
        max_length=64,  # يكفي الصيغ الخام مثل whatsapp:+966501234567 قبل التوحيد
        repr=False,  # حماية PII: منع ظهور رقم تليفون العميل في اللوجات أو Tracebacks
        description="Sender phone number normalized to E.164 format.",  # وصف Swagger
    )  # نهاية حقل from_number
    sender_name: str | None = Field(  # اسم بروفايل العميل الظاهر في واتساب (اختياري)
        default=None,  # قد لا يرسله المزود في بعض الحالات
        max_length=128,  # مطابق لعمود UserProfile.display_name في models.py
        repr=False,  # حماية PII: منع طباعة اسم العميل في اللوجات أو Tracebacks
        description="Optional sanitized sender profile display name.",  # وصف Swagger
    )  # نهاية حقل sender_name
    text: str = Field(  # نص سؤال العميل الفعلي اللي هيتبعت لمحرك الـ RAG
        ...,  # حقل إجباري
        min_length=1,  # منع إرسال رسايل فارغة لـ Groq
        max_length=_MAX_WHATSAPP_TEXT_CHARS,  # سقف 4096 حرف لمنع إغراق الذاكرة والسياق
        repr=False,  # حماية PHI: منع طباعة الاستفسار الطبي في اللوجات أو Tracebacks
        description="Sanitized inbound message text.",  # وصف Swagger
    )  # نهاية حقل text
    provider: _WhatsAppProvider = Field(  # مزود بوابة الواتساب ("meta" أو "twilio" فقط)
        default="meta",  # الافتراضي Meta Cloud API
        description="Originating WhatsApp gateway provider: meta or twilio.",  # وصف Swagger
    )  # نهاية حقل provider
    timestamp: str | None = Field(  # توقيت إرسال الرسالة كما أرسله المزود (اختياري)
        default=None,  # اختياري لأن Twilio لا ترسله بنفس شكل Meta
        max_length=64,  # طول كافٍ لـ Unix timestamp أو ISO-8601
        description="Optional provider message timestamp.",  # وصف Swagger
    )  # نهاية حقل timestamp

    @field_validator("message_id")  # فحص صيغة معرف الرسالة لمنع حقن مفاتيح Redis أو محارف التحكم
    @classmethod  # متطلب أساسي في Pydantic v2
    def _validate_message_id(cls, value: str) -> str:  # التحقق من سلامة المعرف
        cleaned = _ALL_CONTROL_CHARS.sub("", value).strip()  # إزالة أي محارف تحكم مخفية
        if not _MESSAGE_ID_PATTERN.fullmatch(cleaned):  # رفض المسافات ورموز Wildcards (* و?) والرموز الخطرة
            raise ValueError("Invalid WhatsApp message_id format.")  # رد 422 واضح
        return cleaned  # إرجاع المعرف النظيف

    @field_validator("from_number", mode="before")  # توحيد رقم المرسل لصيغة E.164 الآمنة عبر security.py
    @classmethod  # متطلب Pydantic v2
    def _normalize_from_number(cls, value: Any) -> Any:  # فحص وتوحيد رقم المرسل
        if isinstance(value, str):  # التعامل مع النصوص فقط وترك غير النص ليرفضه Pydantic
            cleaned = _ALL_CONTROL_CHARS.sub("", value).strip()  # إزالة محارف التحكم والمسافات
            normalized = normalize_phone_number(cleaned)  # تحويل الأرقام المصرية/السعودية وبادئة whatsapp: إلى +...
            if not normalized:  # رفض أي رقم غير صالح أو مخالف لمعيار E.164
                raise ValueError("Invalid WhatsApp sender phone number.")  # رد 422 واضح
            return normalized  # إرجاع الرقم الموحّد (+966... / +20...)
        return value  # تمرير غير النص ليتولى Pydantic رفضه

    @field_validator("sender_name", mode="before")  # تنظيف اسم البروفايل وتحويل الفارغ إلى None
    @classmethod  # متطلب Pydantic v2
    def _sanitize_sender_name(cls, value: Any) -> Any:  # تنضيفة اسم المرسل
        if value is None:  # لو غير مبعوت
            return None  # إبقاءه None
        if isinstance(value, str):  # معالجة النص فقط
            cleaned = _ALL_CONTROL_CHARS.sub(" ", value).strip()[:128]  # حذف محارف التحكم وقص الطول لحد عمود DB
            return cleaned or None  # تحويل النص الفارغ بعد التنظيف إلى None
        return value  # تمرير غير النص ليرفضه Pydantic

    @field_validator("text", mode="before")  # تنظيف نص الرسالة من محارف التحكم الخطرة ورفض الرسالة الفارغة
    @classmethod  # متطلب Pydantic v2
    def _sanitize_text(cls, value: Any) -> Any:  # تنضيفة نص الرسالة
        if isinstance(value, str):  # معالجة النصوص فقط
            cleaned = _UNSAFE_TEXT_CHARS.sub("", value).strip()  # حذف Null Bytes ومحارف التحكم مع الحفاظ على السطور الجديدة
            if not cleaned:  # لو الرسالة كلها مسافات أو محارف مخفية
                raise ValueError("WhatsApp message text cannot be empty.")  # رفض مبكر قبل استدعاء الـ RAG
            return cleaned  # إرجاع النص النظيف
        return value  # تمرير غير النص ليرفضه Pydantic

    @field_validator("provider", mode="before")  # توحيد اسم المزود لحروف صغيرة قبل فحص Literal ("META" -> "meta")
    @classmethod  # متطلب Pydantic v2
    def _normalize_provider(cls, value: Any) -> Any:  # تطبيع اسم المزود
        if isinstance(value, str):  # التعامل مع النصوص فقط
            return value.strip().lower()  # تحويل لحروف صغيرة للمطابقة
        return value  # تمرير غير النص ليرفضه Pydantic

    @field_validator("timestamp", mode="before")  # تنظيف وفحص صيغة التوقيت الاختياري ومنع أي نص ضار
    @classmethod  # متطلب Pydantic v2
    def _validate_timestamp(cls, value: Any) -> Any:  # فحص التوقيت القادم من المزود
        if value is None:  # لو غير مبعوت
            return None  # إبقاءه None
        if isinstance(value, int):  # أحياناً بعض المحاكيات تبعت Unix epoch كرقم صحيح
            return str(value)  # تحويله لنص متوافق مع الحقل
        if isinstance(value, str):  # معالجة النص
            cleaned = _ALL_CONTROL_CHARS.sub("", value).strip()  # إزالة محارف التحكم
            if not cleaned:  # تحويل الفارغ إلى None
                return None  # لا يوجد توقيت
            if not _TIMESTAMP_PATTERN.fullmatch(cleaned):  # رفض أي صيغة غير رقمية/زمنية
                raise ValueError("Invalid WhatsApp timestamp format.")  # رد 422 واضح
            return cleaned  # إرجاع التوقيت النظيف
        return value  # تمرير أي نوع آخر ليرفضه Pydantic


class MetaWebhookPayload(BaseModel):  # غلاف الإشعار الرئيسي القادم من Meta WhatsApp Cloud API (POST /api/v1/whatsapp/webhook)
    """Top-level Meta WhatsApp Cloud API webhook notification envelope."""  # وصف النموذج

    model_config = ConfigDict(  # مرونة محسوبة أمام تحديثات Meta مع حماية الحجم والعمق
        extra="ignore",  # مهم للإنتاج: تجاهل أي حقول جديدة تضيفها Meta مستقبلاً بدون تعطيل استقبال رسايل العملاء
        str_strip_whitespace=True,  # إزالة المسافات الطرفية تلقائياً
    )  # نهاية إعدادات النموذج

    object: str = Field(  # نوع الكائن القادم من Meta (القياسي دايماً "whatsapp_business_account")
        default="whatsapp_business_account",  # القيمة الافتراضية القياسية من توثيق Meta
        min_length=1,  # لا يقبل نصاً فارغاً
        max_length=64,  # سقف طول آمن
        description="Meta webhook object type (typically 'whatsapp_business_account').",  # وصف Swagger
    )  # نهاية حقل object
    entry: list[dict[str, Any]] = Field(  # قائمة الإشعارات والتغييرات المجمّعة في الطلب (بسقف 50 عنصر لحماية الرام)
        default_factory=list,  # قائمة فارغة مستقلة لكل طلب
        max_length=_MAX_META_ENTRIES,  # حماية من إغراق السيرفر بمئات العناصر في طلب واحد
        repr=False,  # حماية PII/PHI: منع طباعة جسم إشعار Meta الكامل بما فيه أرقام ورسائل العملاء في اللوجات
        description="Bounded list of Meta webhook entry notification objects.",  # وصف Swagger
    )  # نهاية حقل entry

    @field_validator("object")  # تنظيف حقل object من محارف التحكم لمنع Log Injection
    @classmethod  # متطلب Pydantic v2
    def _sanitize_object(cls, value: str) -> str:  # تنضيفة نوع الكائن
        cleaned = _ALL_CONTROL_CHARS.sub("", value).strip()  # إزالة أي محارف تحكم
        if not cleaned:  # التأكد من عدم فراغه بعد التنظيف
            raise ValueError("Meta webhook object cannot be empty.")  # رد 422 واضح
        return cleaned  # إرجاع النص النظيف

    @field_validator("entry")  # التحقق من إن عمق التداخل داخل كل entry آمن ضد هجمات Deep Nesting DoS
    @classmethod  # متطلب Pydantic v2
    def _validate_entry_depth(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:  # فحص عمق JSON لكل عنصر
        for item in value:  # المرور على كل عنصر في القائمة
            _check_json_depth(item, depth=1)  # فحص التداخل بسقف 12 مستوى
        return value  # إرجاع القائمة الموثّقة
