"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/schemas/chat.py` ده هو "حارس البوابة وعقد البيانات الرسمي بتاع الشات" —
أي سؤال داخل من Streamlit أو الـ API أو واتساب لازم يعدّي على نماذج Pydantic v2 اللي
هنا الأول علشان نضمن إن بياناته سليمة وآمنة قبل ما توصل لـ Redis أو Qdrant أو Groq،
وفي نفس الوقت بيوحّد شكل الرد اللي راجع (`ChatResponse`) بالمصادر واللهجة وقرار
الأمان الطبي وزمن الاستجابة.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) قفل ثغرة Mass Assignment (`extra="forbid"`): في `ChatRequest` بنرفض أي حقول
   زيادة مشبوهة يبعتها العميل بدل ما نعدّيها بصمت.
2) حماية المدخلات من الحقن والبيانات التالفة:
   - تقييد `session_id` بنمط صارم وطول 2-128 حرف (مطابق لـ `memory.py` وعمود DB)
     لمنع حقن مفاتيح Redis (`*` و`?`) أو حقن سطور جديدة في اللوجات.
   - تنظيف `message` من محارف التحكم والـ Null Bytes (`\x00`) ورفض الرسايل الفاضية
     اللي كلها مسافات قبل ما تضيع مكالمة على Groq.
   - توحيد `user_phone` تلقائياً لصيغة E.164 عبر `normalize_phone_number` من
     `app/core/security.py`، وفحص `category_filter` و`channel` لمنع أي حقن في
     فلاتر Qdrant أو قواعد البيانات.
3) حماية خصوصية المرضى (PHI/PII): حطينا `repr=False` على `message` و`user_phone`
   و`answer` و`rewritten_query` علشان لو كائن الطلب أو الرد اتطبع بالغلط في Traceback
   أو لوج، أسئلة الأدوية وأرقام تليفونات العملاء متتفضحش أبداً.
4) إصلاح عيوب بروداكشن خفية في بايثون 3.11+/3.12+:
   - استبدال `datetime.utcnow` (المهجورة والتي تنتج توقيت بدون منطقة زمنية) بـ
     `datetime.now(UTC)` علشان تتطابق مع أعمدة `DateTime(timezone=True)` في PostgreSQL.
   - التحول لـ `StrEnum` بدلاً من `(str, Enum)` لتسلسل نصي أنظف في JSON واللوجات.
   - إضافة `allow_inf_nan=False` على `score` و`confidence` و`latency_ms` لمنع انهيار
     تحويل الـ JSON لو نموذج إعادة الترتيب رجّع `NaN` أو `Inf` (مع السماح بدرجات
     Reranker السالبة أو الأكبر من 1 زي مخرجات `bge-reranker-v2-m3`).

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/chat.py`: بيستورد `ChatRequest` و`ChatResponse` للتحقق من طلبات `/chat` و`/chat/stream` وتوثيق Swagger.
2) `app/rag/pipeline.py`: بيستقبل `ChatRequest` ويبني ويرجّع `ChatResponse` ومعاه `SourceCitation` و`GuardrailDecision`.
3) `app/rag/dialect.py` و`app/rag/guardrails.py`: بيستخدموا `SupportedLanguage` و`ArabicDialect` و`DialectProfile` و`GuardrailDecision`.
4) `app/core/security.py`: بنستورد منه `normalize_phone_number` لتوحيد رقم الهاتف القادم في `ChatRequest`.
5) `app/integrations/whatsapp/service.py` و`streamlit_app/`: بيبنوا `ChatRequest` ويعرضوا `ChatResponse` ومصادره.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import re  # للتعبيرات النمطية الصارمة لتنظيف محارف التحكم وفحص صيغة الجلسة والقناة والتصنيف
from datetime import (  # UTC لتوقيت موحّد مع منطقة زمنية بديل آمن لـ datetime.utcnow المهجورة
    UTC,
    datetime,
)
from enum import (
    StrEnum,  # الصيغة الحديثة من Enum في بايثون 3.11+ التي تتصرف كنص صافي مباشرة في JSON واللوجات
)
from typing import Any  # نوع مرن لقيم metadata الديناميكية القادمة من مستندات Qdrant

from pydantic import (  # أدوات Pydantic v2 لبناء وتأمين وفحص النماذج
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from app.core.security import (
    normalize_phone_number,  # دالة توحيد أرقام الهواتف المصرية/السعودية لصيغة E.164 القياسية
)

_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:@+-]{2,128}$")  # نمط آمن لمعرف الجلسة مطابق لـ memory.py وعمود DB ويمنع حقن Redis
_CHANNEL_PATTERN = re.compile(r"^[a-z0-9_-]{2,32}$")  # نمط آمن لاسم القناة مطابق لعمود String(32) في models.py
_CATEGORY_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u0600-\u06FF ]{1,64}$")  # نمط آمن لفلتر التصنيف مطابق لـ ingest.py لمنع حقن فلاتر Qdrant
_UNSAFE_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # إزالة محارف التحكم والـ Null Bytes مع الإبقاء على \n و\t و\r


class SupportedLanguage(StrEnum):  # اللغات المدعومة رسمياً في محرك الكشف والرد داخل المنصة
    """ISO language codes supported by the dialect and RAG pipeline."""  # وصف التعداد

    ARABIC = "ar"  # اللغة العربية (السعودية والمصرية والفصحى)
    ENGLISH = "en"  # اللغة الإنجليزية
    OTHER = "other"  # أي لغة أخرى للتعامل الاحتياطي الآمن


class ArabicDialect(StrEnum):  # اللهجات العربية المدعومة لتكييف أسلوب الصيدلي مع العميل
    """Supported Arabic dialect classifications for response style adaptation."""  # وصف التعداد

    SAUDI = "saudi"  # اللهجة السعودية (الافتراضية لعملاء صيدليات النهدي في المملكة)
    EGYPTIAN = "egyptian"  # اللهجة المصرية
    MSA = "msa"  # العربية الفصحى المعاصرة
    NOT_APPLICABLE = "n/a"  # تُستخدم عندما تكون الرسالة بالإنجليزية أو لغة غير عربية


class DialectProfile(BaseModel):  # نتيجة وحدة كشف اللغة واللهجة لرسالة العميل
    """Detected language and dialect of an incoming user message."""  # وصف النموذج

    model_config = ConfigDict(extra="ignore")  # تجاهل أي حقول غير معروفة بأمان في الكائنات الداخلية

    language: SupportedLanguage = SupportedLanguage.ARABIC  # اللغة المكتشفة (افتراضي عربي)
    dialect: ArabicDialect = ArabicDialect.SAUDI  # اللهجة المكتشفة (افتراضي سعودي)
    confidence: float = Field(  # درجة ثقة نموذج الكشف بين 0 و1
        default=0.85, ge=0.0, le=1.0, allow_inf_nan=False  # منع القيم الخارجة عن النطاق أو NaN/Inf التي تكسر JSON
    )  # نهاية حقل confidence
    matched_signals: list[str] = Field(  # الكلمات أو الإشارات الدالة التي حسمت اختيار اللهجة
        default_factory=list, max_length=50  # سقف 50 إشارة لمنع تضخم حجم الكائن أو الرد
    )  # نهاية حقل matched_signals


class GuardrailDecision(BaseModel):  # قرار نظام الحماية الطبية وحماية Prompt Injection قبل أو بعد التوليد
    """Outcome of medical safety and prompt-injection guardrail evaluation."""  # وصف النموذج

    model_config = ConfigDict(extra="ignore")  # إعدادات مرنة للكائن الداخلي

    is_safe: bool = True  # هل الطلب آمن للاستمرار في خط الـ RAG؟ (False تعني تم إيقافه)
    requires_pharmacist_disclaimer: bool = False  # هل نُلحق تنبيه استشارة الصيدلي/الطبيب بنهاية الإجابة؟
    is_medical_emergency: bool = False  # هل اكتشفنا حالة طارئة تستدعي التوجيه الفوري لأرقام 997 / 937؟
    blocked_reason: str | None = Field(default=None, max_length=256)  # سبب الرفض المختصر للتسجيل في AuditLog
    override_response: str | None = Field(default=None, repr=False)  # الرد البديل الجاهز (مثل رسالة الطوارئ) مع إخفائه من repr


class SourceCitation(BaseModel):  # تمثيل كل فقرة مسترجعة من Qdrant ومعاد ترتيبها كدليل موثق للإجابة
    """Retrieved and reranked knowledge-base chunk returned as grounding evidence."""  # وصف النموذج

    model_config = ConfigDict(extra="ignore")  # تجاهل أي مفاتيح إضافية غير مطلوبة

    chunk_id: str = Field(..., min_length=1, max_length=128)  # المعرف الفريد للفقرة داخل Qdrant
    title: str = Field(..., max_length=300)  # عنوان المستند أو المنتج المصدر
    category: str = Field(..., max_length=64)  # تصنيف المستند (أدوية، سياسات، توصيل، ولاء...)
    score: float = Field(  # درجة التطابق من RRF أو Cross-Encoder (تسمح بسالب أو >1 لأن logits قد تكون خارج [0,1])
        ..., allow_inf_nan=False  # منع NaN/Infinity فقط لضمان سلامة تحويل JSON دائماً
    )  # نهاية حقل score
    excerpt: str = Field(..., max_length=4000)  # مقتطف نصي من الفقرة المستشهد بها لعرضه للمستخدم في الواجهة
    metadata: dict[str, Any] = Field(default_factory=dict)  # بيانات وصفية إضافية مخزنة مع الفقرة في Qdrant


class ChatRequest(BaseModel):  # عقد استقبال طلب الشات من API أو Streamlit أو واتساب مع تشديد أمني كامل
    """Inbound chat request from API, Streamlit, or WhatsApp."""  # وصف النموذج في Swagger

    model_config = ConfigDict(  # قواعد أمان صارمة لمدخلات المستخدم غير الموثوقة
        extra="forbid",  # منع Mass Assignment وParameter Pollution برفض أي حقل غير معرّف في النموذج
        str_strip_whitespace=True,  # إزالة المسافات الزائدة من أطراف النصوص تلقائياً قبل التحقق
    )  # نهاية إعدادات النموذج

    session_id: str = Field(  # معرف الجلسة الفريد لربط الذاكرة القصيرة (Redis) والطويلة (PostgreSQL)
        ...,  # حقل إجباري
        min_length=2,  # أقل طول مقبول
        max_length=128,  # مطابق لطول عمود ConversationSession.id في models.py
        pattern=r"^[A-Za-z0-9._:@+-]{2,128}$",  # منع المسافات ورموز Wildcards (* و?) وحقن اللوجات
        description="Unique conversation/user session ID",  # وصف Swagger
    )  # نهاية حقل session_id
    message: str = Field(  # سؤال العميل النصي الموجه لمساعد صيدلية النهدي
        ...,  # حقل إجباري
        min_length=1,  # منع الرسائل الفارغة
        max_length=4000,  # سقف 4000 حرف لحماية سياق Groq وتكلفة التوكنات ومنع DoS
        repr=False,  # حماية خصوصية المرضى: منع طباعة السؤال الطبي في اللوجات أو Tracebacks
        description="User message text",  # وصف Swagger
    )  # نهاية حقل message
    channel: str = Field(  # القناة القادمة منها الرسالة للتحليلات وسجل الرقابة
        default="api",  # الافتراضي api عند الاستدعاء المباشر
        min_length=2,  # أقل طول
        max_length=32,  # مطابق لطول عمود channel في models.py
        description="Originating channel: api, streamlit, whatsapp",  # وصف Swagger
    )  # نهاية حقل channel
    user_phone: str | None = Field(  # رقم هاتف العميل الاختياري لربط بروفايل واتساب/CRM
        default=None,  # اختياري لعملاء الويب
        max_length=32,  # مطابق لعمود UserProfile.phone_number في models.py
        repr=False,  # حماية PII: منع طباعة رقم الهاتف في اللوجات أو Tracebacks
        description="Optional phone number for WhatsApp/CRM profile",  # وصف Swagger
    )  # نهاية حقل user_phone
    category_filter: str | None = Field(  # فلتر اختياري لحصر البحث داخل Qdrant في تصنيف محدد فقط
        default=None,  # افتراضي بدون فلتر (البحث في كل قاعدة المعرفة)
        max_length=64,  # سقف طول مطابق لـ ingest.py
        description="Optional Qdrant metadata category filter",  # وصف Swagger
    )  # نهاية حقل category_filter
    force_dialect: ArabicDialect | None = Field(  # إجبار النظام على لهجة معينة (مفيد في الاختبارات أو تفضيل الواجهة)
        default=None,  # افتراضي تلقائي حسب كشف اللهجة
        description="Optional override for testing specific dialect behavior",  # وصف Swagger
    )  # نهاية حقل force_dialect

    @field_validator("session_id")  # فحص إضافي مزدوج لمعرف الجلسة لضمان تطابقه مع النمط الآمن
    @classmethod  # متطلب أساسي في Pydantic v2 لدوال التحقق
    def _validate_session_id(cls, value: str) -> str:  # التحقق من خلو المعرف من أي رموز خطرة
        if not _SESSION_ID_PATTERN.fullmatch(value):  # رفض أي معرف يخالف الحروف المسموحة
            raise ValueError("session_id contains invalid characters.")  # تتحول تلقائياً لرد 422 منظم
        return value  # إرجاع المعرف السليم

    @field_validator("message")  # تنظيف رسالة العميل من محارف التحكم الخطرة ورفض الرسائل الفارغة بعد التنظيف
    @classmethod  # متطلب Pydantic v2
    def _sanitize_message(cls, value: str) -> str:  # تنضيفة النص مع الحفاظ على السطور الجديدة الطبيعية
        cleaned = _UNSAFE_CONTROL_CHARS.sub("", value).strip()  # حذف Null Bytes ومحارف التحكم المخفية ثم قص الفراغات
        if not cleaned:  # لو الرسالة كانت كلها مسافات أو محارف تحكم فقط
            raise ValueError("Message cannot be empty or whitespace only.")  # رفض مبكر بـ 422 قبل لمس Groq
        return cleaned  # إرجاع السؤال النظيف الجاهز للـ RAG

    @field_validator("channel", mode="before")  # توحيد اسم القناة لحروف صغيرة وفحصه قبل الحفظ في DB واللوج
    @classmethod  # متطلب Pydantic v2
    def _normalize_channel(cls, value: Any) -> Any:  # فحص وتطبيع القناة
        if isinstance(value, str):  # التعامل مع النصوص فقط وترك الأنواع الخاطئة لـ Pydantic ليرفضها
            normalized = value.strip().lower()  # إزالة المسافات وتوحيد الحروف للصغيرة (API -> api)
            if not _CHANNEL_PATTERN.fullmatch(normalized):  # رفض أي رموز غير الحروف والأرقام والشرطات
                raise ValueError("Invalid channel format. Use lowercase letters, digits, '-' or '_'.")  # رد 422 واضح
            return normalized  # إرجاع اسم القناة الموحّد
        return value  # تمرير غير النص ليتولى Pydantic رفضه بنوعه

    @field_validator("user_phone", mode="before")  # توحيد رقم الهاتف لصيغة E.164 أو تحويل النص الفارغ إلى None
    @classmethod  # متطلب Pydantic v2
    def _normalize_user_phone(cls, value: Any) -> Any:  # فحص وتوحيد الرقم عبر security.py
        if value is None:  # لو الرقم مش مبعوت
            return None  # إبقاءه None
        if isinstance(value, str):  # لو مبعوت كنص
            stripped = value.strip()  # إزالة المسافات
            if not stripped:  # لو الواجهة بعتت نص فاضي "" نعامله كأنه غير موجود
                return None  # إرجاع None نظيف بدل تخزين نص فاضي في DB
            normalized = normalize_phone_number(stripped)  # توحيد الرقم المصري/السعودي/الدولي لصيغة E.164 الآمنة
            if not normalized:  # لو الرقم غير صالح أو مخالف لمعيار E.164
                raise ValueError("Invalid phone number format.")  # رفض مبكر بـ 422 بدون كشف تفاصيل داخلية
            return normalized  # إرجاع الرقم الموحّد (+966... / +20...)
        return value  # تمرير أي نوع غير نصي ليرفضه Pydantic

    @field_validator("category_filter", mode="before")  # تنظيف وفحص فلتر التصنيف لمنع حقن فلاتر Qdrant
    @classmethod  # متطلب Pydantic v2
    def _validate_category_filter(cls, value: Any) -> Any:  # فحص الفلتر الاختياري
        if value is None:  # لو مش مبعوت
            return None  # لا يوجد فلتر
        if isinstance(value, str):  # لو مبعوت كنص
            cleaned = value.strip()  # إزالة الفراغات
            if not cleaned:  # تحويل النص الفاضي "" إلى None علشان ميفلترش على تصنيف فاضي
                return None  # بدون فلتر
            if not _CATEGORY_PATTERN.fullmatch(cleaned):  # رفض أي رموز حقن أو نصوص ضخمة
                raise ValueError("Invalid category_filter format.")  # رد 422 واضح
            return cleaned  # إرجاع الفلتر النظيف
        return value  # تمرير غير النص ليرفضه Pydantic


class ChatResponse(BaseModel):  # الهيكل الرسمي الكامل لرد محرك الـ RAG المتقدم للمستخدم والواجهة
    """Structured Advanced RAG response with dialect metadata, citations, and latency breakdown."""  # وصف النموذج

    model_config = ConfigDict(extra="ignore")  # إعدادات مرنة لاستقرار التسلسل

    session_id: str  # معرف الجلسة المرتبطة بالرد
    answer: str = Field(..., repr=False)  # الإجابة النهائية المولدة مع إخفائها من repr حمايةً لخصوصية المحتوى الطبي
    detected_language: SupportedLanguage  # اللغة التي تم الرد بها
    detected_dialect: ArabicDialect  # اللهجة التي تم تكييف الرد عليها
    rewritten_query: str | None = Field(default=None, repr=False)  # السؤال بعد إعادة صياغته للبحث (مخفي من repr)
    sources: list[SourceCitation] = Field(default_factory=list)  # قائمة الفقرات والمصادر التي استندت إليها الإجابة
    guardrail: GuardrailDecision = Field(default_factory=GuardrailDecision)  # نتيجة فحص الأمان الطبي والطوارئ
    cache_hit: bool = False  # هل الإجابة جت من كاش Redis الدلالي السريع أم من استدعاء جديد لـ Groq؟
    latency_ms: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)  # زمن الاستجابة الإجمالي بالمللي ثانية (غير سالب ولا NaN)
    model_used: str = ""  # اسم نموذج Groq الذي ولّد الإجابة (مثلاً llama-3.3-70b-versatile)
    timestamp: datetime = Field(  # توقيت توليد الرد بصيغة UTC Aware متوافقة مع بايثون 3.12+ وPostgreSQL
        default_factory=lambda: datetime.now(UTC)  # توليد لحظي وقت إنشاء كل رد جديد بدون الاعتماد على datetime.utcnow المهجورة
    )  # نهاية حقل timestamp
