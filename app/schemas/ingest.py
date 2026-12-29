"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/schemas/ingest.py` ده هو "بوابة فحص جودة وأمان المعرفة اللي داخلة Qdrant" —
أي نص خام الإدارة تبعته للفهرسة عبر `/api/v1/ingest/text` لازم يعدّي على `IngestTextRequest`
الأول علشان نتأكد إن عنوانه ومحتواه وتصنيفه ولغته وبياناته الوصفية (`metadata`) نضيفة
ومحدودة الحجم ومفيش فيها أي محاولات إغراق رام أو حقن، وفي المقابل بيوحّد شكل الرد
اللي راجع بعد الفهرسة (`IngestResponse`) وشكل إحصائيات المخزن (`CollectionStatsResponse`).

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد ثغرة إغراق الرام والمعالج (Memory / CPU DoS): في الكود القديم `content` مكانش ليه
   حد أقصى خالص، فممكن حد يبعت نص بحجم عشرات الميجابايت يجمّد التقطيع والـ Embedding!
   حطينا سقف 500,000 حرف للنص الواحد، وسقف 8 KB و32 مفتاح فقط لـ `metadata` بعمق
   متداخل أقصاه مستويين.
2) قفل ثغرة Mass Assignment (`extra="forbid"`): رفض أي حقول زيادة غير معرّفة يبعتها
   العميل في `IngestTextRequest` بدل تجاهلها بصمت.
3) تنظيف المدخلات وحماية اللوجات وQdrant:
   - إزالة محارف التحكم والـ Null Bytes (`\x00`) من العنوان والمحتوى، ومنع الأسطر
     الجديدة جوه `title` علشان متعملش Log Injection.
   - التحقق الصارم من `category` و`language` (مع دعم `ar` و`en` و`ar-sa` و`bilingual`)
     ومنع القيم غير الصالحة في `metadata` مثل `NaN` و`Infinity` اللي بتكسر JSON وQdrant.
   - إضافة `repr=False` على `content` و`metadata` علشان نصوص الكتالوجات والسياسات
     الضخمة متتسربش أو تغرّق اللوجات لو حصل Traceback.
4) ضمان سلامة الأرقام في الردود (`ge=0`): التأكد إن `documents_processed` و`chunks_indexed`
   و`points_count` و`vectors_count` دايماً أرقام غير سالبة وموثّقة بوضوح في Swagger.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/ingest.py`: بيستورد الـ 3 نماذج (`IngestTextRequest` و`IngestResponse`
   و`CollectionStatsResponse`) للتحقق من طلبات `/text` و`/file` و`/stats` وتوثيق Swagger.
2) `app/rag/qdrant_store.py`: دالة `get_collection_stats()` بتبني وترجّع `CollectionStatsResponse`.
3) `app/rag/chunker.py`: بيستلم `title` و`content` و`category` و`language` و`metadata`
   النظيفة من `IngestTextRequest` ويقطّعها لفقرات جاهزة للفهرسة.
4) `streamlit_app/` و`scripts/ingest_nahdi_kb.py`: بيستهلكوا شكل `IngestResponse` و`CollectionStatsResponse`.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import json  # للتحقق من إن قاموس metadata قابل للتحويل لـ JSON بدون NaN/Inf وحساب حجمه بالبايت
import math  # لاكتشاف أي أرقام عائمة غير صالحة (NaN / Infinity) داخل metadata قبل إرسالها لـ Qdrant
import re  # للتعبيرات النمطية الصارمة لفحص التصنيف واللغة ومفاتيح metadata وتنظيف محارف التحكم
from typing import Any  # نوع مرن لقيم metadata الديناميكية بعد فحصها أمنياً

from pydantic import (  # أدوات Pydantic v2 لبناء وتأمين وفحص النماذج
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

_MAX_CONTENT_CHARS = 500_000  # سقف أمان (500 ألف حرف) للنص الخام الواحد لمنع استنزاف الرام والـ CPU وقت التقطيع
_MAX_METADATA_KEYS = 32  # أقصى عدد مفاتيح مسموح داخل قاموس metadata لمنع تضخم Payload داخل Qdrant
_MAX_METADATA_DEPTH = 2  # أقصى عمق تداخل داخل metadata لمنع هجمات التداخل العميق (Deep Nesting DoS)
_MAX_METADATA_LIST_ITEMS = 50  # أقصى عدد عناصر في أي قائمة داخل metadata لحماية حجم الفهرس
_MAX_METADATA_BYTES = 8 * 1024  # سقف 8 KB لحجم metadata بعد تحويله إلى JSON لضمان خفة نقاط Qdrant
_CATEGORY_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u0600-\u06FF ]{1,64}$")  # حروف إنجليزية/عربية وأرقام وشرطات فقط (مطابق لـ ingest.py)
_LANGUAGE_PATTERN = re.compile(r"^[A-Za-z]{2,16}(?:-[A-Za-z0-9]{2,8})?$")  # يدعم ar وen وar-sa وbilingual بدون رموز خطرة
_METADATA_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")  # صيغة آمنة لمفاتيح metadata في Qdrant بدون مسافات أو رموز حقن
_ALL_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")  # حذف كل محارف التحكم بما فيها \n و\r من العنوان لمنع Log Injection
_UNSAFE_CONTENT_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم الخطرة مع إبقاء \n و\t و\r في المحتوى


def _validate_metadata_node(value: Any, *, depth: int = 0) -> Any:  # فحص متكرر (Recursive) لكل قيمة داخل metadata لضمان أمانها لـ Qdrant
    """Verify metadata values are bounded, JSON-safe, and free of NaN/Infinity or deep nesting."""  # وصف الدالة
    if depth > _MAX_METADATA_DEPTH:  # منع التداخل العميق اللي ممكن يرهق التحليل أو يفشل فهرسة Qdrant
        raise ValueError(f"metadata nesting exceeds maximum allowed depth ({_MAX_METADATA_DEPTH}).")  # رسالة تحقق واضحة
    if value is None or isinstance(value, bool):  # القيم الفارغة والمنطقية آمنة تماماً (نفحص bool قبل int لأن bool يرث من int)
        return value  # تمرير القيمة كما هي
    if isinstance(value, int):  # الأرقام الصحيحة آمنة مباشرة في JSON وQdrant
        return value  # تمرير الرقم
    if isinstance(value, float):  # فحص الأرقام العشرية لمنع NaN وInfinity التي تكسر معيار JSON
        if not math.isfinite(value):  # لو الرقم NaN أو Inf أو -Inf
            raise ValueError("metadata float values must be finite numbers.")  # رفض فوري بـ 422
        return value  # تمرير الرقم العشري السليم
    if isinstance(value, str):  # تنظيف النصوص داخل metadata من محارف التحكم الخطرة
        return _UNSAFE_CONTENT_CHARS.sub("", value).strip()  # إرجاع النص النظيف
    if isinstance(value, list):  # فحص القوائم (مثل tags أو aliases) بحد أقصى للعناصر والعمق
        if len(value) > _MAX_METADATA_LIST_ITEMS:  # منع قوائم ضخمة تغرّق الـ Payload
            raise ValueError(f"metadata list exceeds maximum allowed length ({_MAX_METADATA_LIST_ITEMS}).")  # رفض بـ 422
        return [_validate_metadata_node(item, depth=depth + 1) for item in value]  # تنظيف وفحص كل عنصر داخل القائمة
    if isinstance(value, dict):  # فحص القواميس المتداخلة بنفس قواعد المفاتيح والحد الأقصى
        if len(value) > _MAX_METADATA_KEYS:  # فرض سقف عدد المفاتيح في كل مستوى
            raise ValueError(f"metadata object exceeds maximum allowed keys ({_MAX_METADATA_KEYS}).")  # رفض بـ 422
        cleaned_dict: dict[str, Any] = {}  # بناء قاموس جديد نظيف وموثّق
        for raw_key, nested_val in value.items():  # المرور على كل مفتاح وقيمة
            if not isinstance(raw_key, str) or not _METADATA_KEY_PATTERN.fullmatch(raw_key.strip()):  # فحص سلامة اسم المفتاح
                raise ValueError("metadata keys must be 1-64 characters using letters, digits, '.', '_' or '-'.")  # رسالة واضحة
            cleaned_dict[raw_key.strip()] = _validate_metadata_node(nested_val, depth=depth + 1)  # حفظ القيمة بعد فحصها
        return cleaned_dict  # إرجاع القاموس النظيف
    raise ValueError(f"Unsupported metadata value type: {type(value).__name__}.")  # رفض أي كائن غريب غير مدعوم في JSON


class IngestTextRequest(BaseModel):  # عقد استقبال النص الخام للفهرسة في /api/v1/ingest/text مع تشديد أمني كامل
    """Request payload for indexing raw text into Qdrant."""  # وصف النموذج في Swagger

    model_config = ConfigDict(  # قواعد أمان صارمة ضد الحقول المجهولة والمسافات الزائدة
        extra="forbid",  # منع Mass Assignment برفض أي حقل غير معرّف في العقد
        str_strip_whitespace=True,  # تنظيف الفراغات الطرفية من النصوص تلقائياً قبل التحقق
    )  # نهاية إعدادات النموذج

    title: str = Field(  # عنوان المستند أو المقال أو السياسة (يظهر لاحقاً في SourceCitation للعميل)
        ...,  # حقل إجباري
        min_length=2,  # أقل طول مقبول للعنوان
        max_length=256,  # سقف طول مناسب لـ Qdrant وSwagger
        description="Document title displayed in source citations.",  # وصف Swagger
    )  # نهاية حقل title
    content: str = Field(  # المحتوى النصي الكامل المطلوب تقطيعه وتحويله لمتجهات داخل Qdrant
        ...,  # حقل إجباري
        min_length=10,  # منع فهرسة جمل قصيرة جداً غير مفيدة للبحث
        max_length=_MAX_CONTENT_CHARS,  # سقف 500 ألف حرف لحماية الرام والمعالج من هجمات الإغراق
        repr=False,  # منع طباعة النص الضخم كامل في اللوجات أو Tracebacks
        description="Raw document text to chunk, embed, and index.",  # وصف Swagger
    )  # نهاية حقل content
    category: str = Field(  # تصنيف المستند لتسهيل الفلترة وقت البحث عبر category_filter في ChatRequest
        default="general",  # التصنيف الافتراضي لو المستخدم محددش تصنيف
        min_length=1,  # لا يقبل نصاً فارغاً
        max_length=64,  # سقف طول مطابق لـ ingest.py وchat.py
        description="e.g. branches, otc, skincare, nuhdeek, delivery, policy",  # أمثلة توضيحية في Swagger
    )  # نهاية حقل category
    language: str = Field(  # لغة المستند المرفوع لدعم البحث متعدد اللغات
        default="ar",  # الافتراضي عربي لطبيعة صيدليات النهدي
        min_length=2,  # أقل طول لكود لغة قياسي
        max_length=24,  # يكفي ar وen وar-sa وbilingual
        description="ar, en, or bilingual",  # القيم الشائعة في Swagger
    )  # نهاية حقل language
    metadata: dict[str, Any] = Field(  # بيانات وصفية إضافية اختيارية تُحفظ مع كل قطعة داخل Qdrant
        default_factory=dict,  # قاموس فارغ افتراضياً بدون مشاركة مرجع بين الطلبات
        repr=False,  # إخفاء البيانات الوصفية من repr لتفادي ازدحام أو تسريب في اللوجات
        description="Optional bounded JSON metadata attached to indexed chunks.",  # وصف Swagger
    )  # نهاية حقل metadata

    @field_validator("title")  # تنظيف العنوان من محارف التحكم والأسطر الجديدة والتأكد إنه مش فاضي بعد التنظيف
    @classmethod  # متطلب أساسي في Pydantic v2
    def _sanitize_title(cls, value: str) -> str:  # فحص وتنظيف العنوان
        cleaned = _ALL_CONTROL_CHARS.sub(" ", value).strip()  # استبدال أي محارف تحكم أو سطور جديدة بمسافة لمنع Log Injection
        if len(cleaned) < 2:  # التحقق من بقاء طول العنوان ضمن الحد الأدنى بعد التنظيف
            raise ValueError("title must contain at least 2 printable characters.")  # رد 422 واضح
        return cleaned  # إرجاع العنوان النظيف

    @field_validator("content")  # تنظيف المحتوى من Null Bytes ومحارف التحكم الخطرة مع حفظ تنسيق الفقرات
    @classmethod  # متطلب Pydantic v2
    def _sanitize_content(cls, value: str) -> str:  # فحص وتنظيف المحتوى
        cleaned = _UNSAFE_CONTENT_CHARS.sub("", value).strip()  # إزالة البايتات الخطرة فقط مع الإبقاء على الأسطر والفقرات
        if len(cleaned) < 10:  # التأكد من وجود محتوى فعلي لا يقل عن 10 حروف بعد إزالة المحارف المخفية
            raise ValueError("content must contain at least 10 printable characters.")  # رد 422 واضح
        return cleaned  # إرجاع المحتوى النظيف الجاهز للتقطيع

    @field_validator("category")  # التحقق من مطابقة التصنيف لنمط ingest.py لمنع رموز الحقن
    @classmethod  # متطلب Pydantic v2
    def _validate_category(cls, value: str) -> str:  # فحص التصنيف
        if not _CATEGORY_PATTERN.fullmatch(value):  # رفض أي رموز غير الحروف والأرقام والمسافات والشرطات
            raise ValueError("Invalid category format. Use letters, digits, spaces, '-' or '_'.")  # رد 422 واضح
        return value  # إرجاع التصنيف السليم

    @field_validator("language")  # توحيد كود اللغة لحروف صغيرة وفحصه ضد النمط الآمن
    @classmethod  # متطلب Pydantic v2
    def _validate_language(cls, value: str) -> str:  # فحص وتطبيع اللغة
        normalized = value.lower()  # توحيد AR/EN إلى ar/en
        if not _LANGUAGE_PATTERN.fullmatch(normalized):  # رفض أي نص عشوائي أو رموز حقن
            raise ValueError("Invalid language format (e.g., 'ar', 'en', 'ar-sa', or 'bilingual').")  # رد 422 واضح
        return normalized  # إرجاع اللغة الموحدة

    @field_validator("metadata")  # فحص وتنظيف قاموس metadata بالكامل وفرض سقف الحجم والعمق والمفاتيح
    @classmethod  # متطلب Pydantic v2
    def _validate_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:  # تأمين metadata قبل إرساله لـ Qdrant
        if not value:  # لو القاموس فاضي نرجّعه فوراً بدون شغل إضافي
            return {}  # قاموس فاضي نظيف
        cleaned = _validate_metadata_node(value, depth=0)  # فحص كل المفاتيح والقيم والعمق والأرقام العائمة
        if not isinstance(cleaned, dict):  # تأكيد لـ mypy إن الناتج قاموس
            raise ValueError("metadata must be a JSON object.")  # حماية إضافية
        try:  # حساب الحجم الفعلي بعد التحويل لـ JSON مع رفض NaN/Inf نهائياً
            encoded_size = len(json.dumps(cleaned, ensure_ascii=False, allow_nan=False).encode("utf-8"))  # الحجم بالبايت
        except (TypeError, ValueError) as exc:  # لو فيه قيمة غير قابلة للتسلسل في JSON
            raise ValueError("metadata must contain only JSON-serializable values.") from exc  # رد 422 واضح
        if encoded_size > _MAX_METADATA_BYTES:  # منع تخزين payloads ضخمة تبطئ البحث في Qdrant
            raise ValueError(f"metadata exceeds maximum allowed size ({_MAX_METADATA_BYTES // 1024} KB).")  # رد 422 واضح
        return cleaned  # إرجاع قاموس metadata النظيف والآمن


class IngestResponse(BaseModel):  # نموذج الرد الموحّد بعد اكتمال التقطيع والـ Embedding والرفع إلى Qdrant
    """Result summary after chunking, embedding, and upserting into Qdrant."""  # وصف النموذج

    model_config = ConfigDict(extra="ignore")  # إعدادات مرنة لاستقرار التسلسل

    status: str = Field(default="indexed", min_length=1, max_length=32)  # حالة العملية (الافتراضي "indexed")
    collection_name: str = Field(..., min_length=1, max_length=128)  # اسم مجموعة Qdrant اللي اتخزنت فيها المتجهات
    documents_processed: int = Field(..., ge=0)  # عدد المستندات التي تمت معالجتها بنجاح (غير سالب)
    chunks_indexed: int = Field(..., ge=0)  # إجمالي عدد القطع/المتجهات المؤكد تخزينها في Qdrant (غير سالب)


class CollectionStatsResponse(BaseModel):  # نموذج الرد الموحّد لإحصائيات مجموعة Qdrant الحية في /api/v1/ingest/stats
    """Live Qdrant collection statistics."""  # وصف النموذج

    model_config = ConfigDict(extra="ignore")  # إعدادات مرنة لاستقرار التسلسل

    collection_name: str = Field(..., min_length=1, max_length=128)  # اسم المجموعة النشطة في Qdrant
    points_count: int = Field(..., ge=0)  # إجمالي عدد النقاط (الفقرات) المخزنة حالياً في المجموعة
    vectors_count: int = Field(..., ge=0)  # إجمالي عدد المتجهات المفهرسة في المجموعة
    status: str = Field(..., min_length=1, max_length=64)  # حالة المجموعة في Qdrant (مثل green / yellow / not_found)
class IngestJobAcceptedResponse(BaseModel):
    """Response returned immediately when an ingestion job is queued to ARQ/Redis."""

    job_id: str = Field(..., min_length=1, max_length=128)
    status: str = Field(default="queued", min_length=1, max_length=32)
    filename: str = Field(..., min_length=1, max_length=255)
    category: str = Field(..., min_length=1, max_length=64)
    language: str = Field(..., min_length=2, max_length=16)


class IngestJobStatusResponse(BaseModel):
    """Status and optional result payload for an asynchronous ARQ ingestion job."""

    job_id: str = Field(..., min_length=1, max_length=128)
    status: str = Field(..., min_length=1, max_length=32)
    result: dict[str, Any] | None = Field(default=None)
    error: str | None = Field(default=None)
