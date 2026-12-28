"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/schemas/memory.py` ده هو "قالب عرض وتأمين ذاكرة المحادثات" (L1 Redis +
L2 PostgreSQL) — بيوحّد شكل كل رسالة فردية (`ConversationTurnSchema`) وشكل التقرير
الكامل لذاكرة أي جلسة (`SessionMemoryResponse`: تفضيلات اللغة واللهجة + الملخص
التراكمي + آخر الرسايل) علشان يرجعوا نضاف وموثّقين ومحميين من التسريب للـ API
وواجهة Streamlit ومحرك الـ RAG نفسه.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) حماية خصوصية المرضى ومنع تسريب PII/PHI في اللوجات: حطينا `repr=False` على
   `content` و`user_phone` و`rolling_summary` علشان لو كائن الذاكرة اتطبع بالغلط
   في Traceback أو لوج، رقم تليفون العميل وأعراضه الطبية وملخص محادثاته متتفضحش أبداً.
2) التوافق الصارم مع قاعدة البيانات وPython 3.11+/3.12+:
   - استبدلنا `datetime.utcnow` (المهجورة والتي ترجع توقيت بدون منطقة زمنية) بـ
     `datetime.now(UTC)` مع محوّل يضمن إن أي توقيت قديم جاي من Redis أو SQLite
     يتوحّد تلقائياً لتوقيت UTC Aware مطابق لـ `DateTime(timezone=True)` في `models.py`.
   - فعّلنا `from_attributes=True` في Pydantic v2 علشان نقدر نحول صفوف SQLAlchemy
     (`ConversationMessage`) لنماذج الذاكرة مباشرة بسلاسة، وقيدنا `role` بالقيم
     القياسية فقط (`user` / `assistant` / `system`) مطابقة لقيد `CheckConstraint` في DB.
3) تنظيف النصوص وسقف أمان ضد التضخم (Payload DoS):
   - إزالة الـ Null Bytes ومحارف التحكم الخفية من محتوى الرسايل والملخص التراكمي
     مع الحفاظ على السطور الجديدة، وتوحيد `user_phone` لصيغة E.164 عند توفره
     من غير ما نكسر رد الـ API لو في قاعدة البيانات قيمة قديمة.
   - فرض سقف طول منطقي على `recent_turns` والمحتوى والملخص، وضمان `total_turns >= 0`.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/memory.py`: بيستورد `SessionMemoryResponse` كـ `response_model` لمسار `GET /api/v1/memory/{session_id}` وتوثيق Swagger.
2) `app/memory/tiered_memory_manager.py`: بيبني ويرجّع `SessionMemoryResponse` و`ConversationTurnSchema` بعد دمج L1 (Redis) مع L2 (PostgreSQL).
3) `app/rag/pipeline.py`: بيقرأ منه `rolling_summary` و`recent_turns` و`preferred_dialect` لحقن سياق المحادثة في برومبت Groq.
4) `app/db/models.py`: الحقول والقيود هنا متطابقة تماماً مع `ConversationSession` و`ConversationMessage` و`UserProfile`.
5) `app/core/security.py`: بنستورد منه `normalize_phone_number` لتوحيد رقم الهاتف بشكل آمن.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import re  # لتنظيف النصوص المسترجعة من Redis/PostgreSQL من محارف التحكم والـ Null Bytes
from datetime import (  # UTC لتوقيت موحد مع منطقة زمنية بديل آمن لـ datetime.utcnow المهجورة
    UTC,
    datetime,
)
from typing import (  # Any لمدخلات فلاتر mode="before"، وLiteral لحصر أدوار الرسائل بالقيم القياسية فقط
    Any,
    Literal,
)

from pydantic import (  # أدوات Pydantic v2 للتحقق والتأمين والتسلسل
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from app.core.security import (
    normalize_phone_number,  # توحيد أرقام الهواتف المصرية/السعودية لصيغة E.164 القياسية
)

_UNSAFE_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف محارف التحكم والـ Null Bytes مع إبقاء \n و\t و\r
_MAX_TURN_CONTENT_CHARS = 32_000  # سقف أمان لمحتوى الرسالة الواحدة لمنع تضخم استجابة الذاكرة من بيانات تالفة
_MAX_SUMMARY_CHARS = 32_000  # سقف أمان لطول الملخص التراكمي المخزن في PostgreSQL
_MAX_RECENT_TURNS = 100  # سقف أمان لعدد الرسائل الأخيرة الراجعة في رد واحد لحماية الرام والشبكة
_MessageRole = Literal["user", "assistant", "system"]  # القيم الوحيدة المسموحة لدور الرسالة مطابقة لقيد CheckConstraint في models.py


def _clean_optional_code(value: Any, *, max_length: int = 16) -> Any:  # تنظيف وتوحيد أكواد اللغة واللهجة الاختيارية بأمان
    """Normalize optional language/dialect tags and coerce blank strings to None."""  # وصف الدالة
    if value is None:  # لو الحقل غير موجود نبقيه None
        return None  # إرجاع None نظيف
    if isinstance(value, str):  # معالجة النصوص فقط وترك الأنواع الخاطئة ليرفضها Pydantic
        cleaned = _UNSAFE_CONTROL_CHARS.sub("", value).strip().lower()  # حذف محارف التحكم وتوحيد الحروف للصغيرة
        return cleaned[:max_length] if cleaned else None  # تحويل النص الفاضي إلى None وقص الطول لحد عمود DB
    return value  # تمرير غير النص ليتولى Pydantic التحقق من نوعه


def _ensure_utc_datetime(value: Any) -> Any:  # ضمان إن كل توقيت في الذاكرة يحمل منطقة زمنية UTC لمنع أخطاء المقارنة
    """Attach UTC timezone to naive datetime instances while leaving strings for Pydantic parsing."""  # وصف الدالة
    if isinstance(value, datetime):  # لو القيمة كائن datetime جاهز (من SQLAlchemy مثلاً)
        if value.tzinfo is None:  # لو جاي من SQLite أو كود قديم بدون منطقة زمنية (naive)
            return value.replace(tzinfo=UTC)  # إلحاق توقيت UTC مباشرة
        return value.astimezone(UTC)  # تحويل أي منطقة زمنية أخرى لتوقيت UTC الموحد
    return value  # لو جاي نص ISO من Redis نسيب Pydantic يحوله وبعدين يتحقق منه في validator اللاحق


class ConversationTurnSchema(BaseModel):  # تمثيل رسالة واحدة (سؤال العميل أو رد المساعد) مخزنة في Redis أو PostgreSQL
    """Single user or assistant turn stored in Redis/PostgreSQL."""  # وصف النموذج في Swagger

    model_config = ConfigDict(  # إعدادات Pydantic v2 للتكامل الآمن مع SQLAlchemy وRedis
        from_attributes=True,  # السماح ببناء النموذج مباشرة من كائن ORM مثل ConversationMessage عبر model_validate
        extra="ignore",  # تجاهل أي حقول إضافية مخزنة في Redis JSON لضمان التوافق عند تحديث الهيكل مستقبلاً
        str_strip_whitespace=True,  # إزالة المسافات الزائدة من أطراف النصوص تلقائياً
    )  # نهاية إعدادات النموذج

    role: _MessageRole = Field(  # صاحب الرسالة محصور في user أو assistant أو system فقط
        ...,  # حقل إجباري
        description="Turn author role: user, assistant, or system.",  # وصف Swagger
    )  # نهاية حقل role
    content: str = Field(  # نص الرسالة الفعلي (سؤال العميل أو إجابة المساعد)
        ...,  # حقل إجباري
        max_length=_MAX_TURN_CONTENT_CHARS,  # سقف أمان ضد الرسائل الضخمة غير الطبيعية
        repr=False,  # حماية خصوصية المرضى (PHI): منع طباعة المحتوى الطبي في اللوجات أو Tracebacks
        description="Text content of the conversation turn.",  # وصف Swagger
    )  # نهاية حقل content
    detected_language: str | None = Field(  # اللغة المكتشفة في الرسالة دي (مثلاً ar أو en)
        default=None,  # اختياري لأن بعض الرسائل القديمة أو رسائل النظام لا تحمل لغة مكتشفة
        max_length=16,  # مطابق لطول عمود detected_language في models.py
    )  # نهاية حقل detected_language
    detected_dialect: str | None = Field(  # اللهجة المكتشفة في الرسالة دي (مثلاً saudi أو egyptian أو msa)
        default=None,  # اختياري
        max_length=16,  # مطابق لطول عمود detected_dialect في models.py
    )  # نهاية حقل detected_dialect
    created_at: datetime = Field(  # توقيت حفظ الرسالة بصيغة UTC Aware متوافقة مع بايثون 3.12+ وPostgreSQL
        default_factory=lambda: datetime.now(UTC),  # بديل آمن وحديث لـ datetime.utcnow المهجورة
        description="UTC ISO-8601 timestamp when the turn was recorded.",  # وصف Swagger
    )  # نهاية حقل created_at

    @field_validator("role", mode="before")  # توحيد حالة أحرف الدور قبل التحقق من Literal (مثل "USER" -> "user")
    @classmethod  # متطلب أساسي في Pydantic v2
    def _normalize_role(cls, value: Any) -> Any:  # تنظيف وتطبيع الدور
        if isinstance(value, str):  # التعامل مع النصوص فقط
            return value.strip().lower()  # إزالة الفراغات وتحويلها لحروف صغيرة لتطابق القيم القياسية
        return value  # تمرير غير النص ليرفضه Pydantic

    @field_validator("content", mode="before")  # تنظيف نص الرسالة من محارف التحكم الخطرة قبل التحقق من الطول
    @classmethod  # متطلب Pydantic v2
    def _sanitize_content(cls, value: Any) -> Any:  # تنضيفة محتوى الرسالة
        if isinstance(value, str):  # التعامل مع النصوص فقط
            return _UNSAFE_CONTROL_CHARS.sub("", value).strip()  # إزالة Null Bytes ومحارف التحكم مع الحفاظ على تنسيق السطور
        return value  # تمرير غير النص ليرفضه Pydantic

    @field_validator("detected_language", "detected_dialect", mode="before")  # توحيد أكواد اللغة واللهجة وتحويل الفارغ إلى None
    @classmethod  # متطلب Pydantic v2
    def _normalize_language_tags(cls, value: Any) -> Any:  # فحص وتطبيع حقلي اللغة واللهجة معاً
        return _clean_optional_code(value, max_length=16)  # استخدام الدالة المساعدة الموحدة

    @field_validator("created_at", mode="after")  # ضمان إن التوقيت بعد تحويل Pydantic دايماً UTC Aware حتى لو جالنا نص بدون Z من Redis
    @classmethod  # متطلب Pydantic v2
    def _normalize_created_at(cls, value: datetime) -> datetime:  # توحيد المنطقة الزمنية
        _dt_result: datetime = _ensure_utc_datetime(value)
        return _dt_result  # إلحاق أو تحويل التوقيت إلى UTC


class SessionMemoryResponse(BaseModel):  # التقرير الكامل لذاكرة جلسة واحدة (البروفايل + الملخص التراكمي + الرسائل الأخيرة)
    """Full memory view for a session: profile, rolling summary, and recent turns."""  # وصف النموذج في Swagger

    model_config = ConfigDict(  # إعدادات Pydantic v2 للتكامل الآمن مع مدير الذاكرة والـ API
        from_attributes=True,  # السماح بالتحويل المباشر من كائنات البيانات أو ORM
        extra="ignore",  # تجاهل أي حقول زائدة بأمان بدون كسر الاستجابة
        str_strip_whitespace=True,  # تنظيف المسافات الطرفية من النصوص تلقائياً
    )  # نهاية إعدادات النموذج

    session_id: str = Field(  # معرف الجلسة الفريد (UUID للويب أو معرف جلسة واتساب)
        ...,  # حقل إجباري
        min_length=1,  # منع معرف جلسة فاضي
        max_length=128,  # مطابق لطول عمود ConversationSession.id في models.py
        description="Unique conversation session identifier.",  # وصف Swagger
    )  # نهاية حقل session_id
    user_phone: str | None = Field(  # رقم هاتف العميل الموحد (اختياري لعملاء الويب، وأساسي لواتساب)
        default=None,  # اختياري
        max_length=32,  # مطابق لطول عمود UserProfile.phone_number في models.py
        repr=False,  # حماية PII: منع طباعة رقم الهاتف في اللوجات أو Tracebacks
        description="Normalized E.164 phone number if linked to a customer profile.",  # وصف Swagger
    )  # نهاية حقل user_phone
    preferred_language: str | None = Field(  # اللغة المفضلة المحفوظة في بروفايل العميل أو آخر جلسة
        default=None,  # اختياري
        max_length=16,  # مطابق لعمود preferred_language في models.py
    )  # نهاية حقل preferred_language
    preferred_dialect: str | None = Field(  # اللهجة المفضلة المحفوظة لتخصيص أسلوب رد المساعد (saudi / egyptian / msa)
        default=None,  # اختياري
        max_length=16,  # مطابق لعمود preferred_dialect في models.py
    )  # نهاية حقل preferred_dialect
    rolling_summary: str = Field(  # الملخص التراكمي طويل المدى للمحادثة (ذاكرة L2 في PostgreSQL)
        default="",  # يبدأ فارغاً قبل الوصول لعتبة التلخيص التلقائي
        max_length=_MAX_SUMMARY_CHARS,  # سقف أمان ضد تضخم الملخص التراكمي
        repr=False,  # حماية PHI: منع طباعة ملخص الحالة الصحية للعميل في اللوجات أو Tracebacks
        description="LLM-maintained rolling summary of older conversation turns.",  # وصف Swagger
    )  # نهاية حقل rolling_summary
    total_turns: int = Field(  # إجمالي عدد الأدوار المسجلة للجلسة في قاعدة البيانات
        default=0,  # يبدأ من صفر للجلسات الجديدة
        ge=0,  # منع الأرقام السالبة مطابقة لقيد CheckConstraint في models.py
        description="Total recorded conversation turns for this session.",  # وصف Swagger
    )  # نهاية حقل total_turns
    recent_turns: list[ConversationTurnSchema] = Field(  # آخر رسائل الجلسة (من Redis L1 أو احتياطياً من PostgreSQL)
        default_factory=list,  # قائمة فارغة مستقلة لكل كائن جديد
        max_length=_MAX_RECENT_TURNS,  # سقف أمان يمنع إرجاع آلاف الرسائل في استجابة واحدة
        description="Most recent conversation turns ordered chronologically.",  # وصف Swagger
    )  # نهاية حقل recent_turns

    @field_validator("user_phone", mode="before")  # توحيد رقم الهاتف لصيغة E.164 بأمان مع تحويل الفارغ إلى None بدون إسقاط الرد
    @classmethod  # متطلب Pydantic v2
    def _normalize_user_phone(cls, value: Any) -> Any:  # فحص وتوحيد الرقم القادم من القاعدة أو الكاش
        if value is None:  # لو غير مرتبط برقم هاتف
            return None  # إرجاع None نظيف
        if isinstance(value, str):  # معالجة النصوص فقط
            cleaned = _UNSAFE_CONTROL_CHARS.sub("", value).strip()  # إزالة محارف التحكم والمسافات
            if not cleaned:  # تحويل النص الفارغ إلى None
                return None  # لا يوجد رقم
            normalized = normalize_phone_number(cleaned)  # محاولة توحيد الرقم لصيغة E.164 القياسية
            return normalized or cleaned[:32]  # إرجاع الرقم الموحّد، أو القيمة المنظفة بأمان عشان متضربش 500 على بيانات قديمة
        return value  # تمرير غير النص ليتولى Pydantic التحقق منه

    @field_validator("preferred_language", "preferred_dialect", mode="before")  # توحيد حقلي اللغة واللهجة المفضلة
    @classmethod  # متطلب Pydantic v2
    def _normalize_preferences(cls, value: Any) -> Any:  # تنظيف وتطبيع التفضيلات
        return _clean_optional_code(value, max_length=16)  # استخدام الدالة المساعدة الموحدة

    @field_validator("rolling_summary", mode="before")  # تنظيف الملخص التراكمي وتحويل None إلى نص فاضي لمنع أخطاء DB
    @classmethod  # متطلب Pydantic v2
    def _sanitize_summary(cls, value: Any) -> Any:  # تنضيفة الملخص
        if value is None:  # لو قاعدة البيانات رجّعت NULL في حقل الملخص
            return ""  # تحويله لنص فاضي متوافق مع نوع str
        if isinstance(value, str):  # لو نص طبيعي
            return _UNSAFE_CONTROL_CHARS.sub("", value).strip()  # إزالة محارف التحكم الخطرة مع إبقاء تنسيق الفقرات
        return value  # تمرير غير النص ليرفضه Pydantic
