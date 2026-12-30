"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/core/config.py` ده هو "مصدر الحقيقة الواحد للإعدادات" (Single Source
of Truth) لمنصة صيدليات النهدي بالكامل — بيقرأ كل متغيرات البيئة وملف `.env`
مرة واحدة بس وقت إقلاع السيرفر (`lru_cache`)، يتحقق من صحتها وترابطها عبر
Pydantic v2، ويجمّدها (`frozen=True`) علشان مفيش أي كود يقدر يغيّرها بالغلط
أثناء التشغيل، وكمان بيشغّل فحص أمان مبكر (`validate_runtime_security`) يكشف
أي مفتاح ناقص أو قيمة تجريبية قبل ما يستقبل السيرفر عملاء حقيقيين.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) جاهزية فورية للسحابة (Cloud PaaS Auto-Driver Upgrade):
   معظم مزودي PostgreSQL السحابيين (Neon / Supabase / Render / Railway) بيدوك
   `DATABASE_URL` بصيغة `postgresql://` أو `postgres://` اللي بتكسر محرك
   SQLAlchemy غير المتزامن؛ دلوقتي بتتحول تلقائياً لـ `postgresql+asyncpg://`.
2) مرونة قراءة `.env` بدون أخطاء حالة الأحرف (Case-Insensitive Enum Normalization):
   توحيد `app_env` و`whatsapp_provider` و`embedding_provider` و`log_level` قبل
   فحص `Literal` علشان أي حرف كبير بالخطأ في `.env` ما يوقفش الإقلاع، ومنع
   تكرار بادئة `whatsapp:whatsapp:` عند اشتقاق `twilio_whatsapp_from`.
3) منع تسريب الأسرار وتحصين المسارات (Zero Secret Leakage & Path Safety):
   - عدم طباعة الرابط الخام داخل رسالة `ValueError` لو الرابط فشل (تحسباً لوجود
     كلمة سر جوه الرابط)، وإخفاء جميع الحقول الحساسة وأرقام الهواتف بـ `repr=False`.
   - فحص صيغة `qdrant_collection_name` و`meta_whatsapp_api_version` مبكراً
     وقت الإقلاع لمنع أي خطأ مسار في Qdrant أو Meta Graph API.
4) فحص أمني شامل لوقت التشغيل (`validate_runtime_security`):
   رصد نقص `META_WHATSAPP_APP_SECRET` أو `TWILIO_AUTH_TOKEN` في الإنتاج، كشف
   مفاتيح الإدارة الضعيفة (أقل من 16 حرف)، كشف تشغيل SQLite في الإنتاج، فحص
   كل المفاتيح السرية (بما فيها Groq وMeta وTwilio وQdrant) ضد قيم الـ placeholder،
   والتحقق من مفاتيح Langfuse لو مفعّلة.
5) توافق كامل مع `check.ps1 -Strict`: خالٍ تماماً من أي `# type: ignore`
   ومحصّن ضد تحذيرات `Ruff -S` و`mypy --warn-unused-ignores`.

إزاي الملف ده مربوط بباقي المشروع؟
- جميع طبقات `app/` (`main.py`, `db/session.py`, `core/security.py`,
  `api/v1/*`, `memory/*`, `rag/*`, `integrations/whatsapp/*`) بتستورد
  `get_settings()` منه وبتعتمد على نفس أسماء الحقول والخصائص بالظبط.
==============================================================================
"""  # وصف معماري وأمني شامل لدور ملف الإعدادات المركزي محفوظ رسمياً في __doc__

from __future__ import annotations  # تأجيل قراءة أنواع البيانات (Type Hints) لحد ما الملف كله يتحمّل

import os
import re  # للتحقق الصارم من صيغة اسم مجموعة Qdrant وإصدار Meta Graph API وقت الإقلاع
from functools import (
    lru_cache,  # ذاكرة تخزين مؤقت في الرام لضمان قراءة .env مرة واحدة فقط (Singleton)
)
from typing import Literal  # حصر القيم المسموحة بخيارات محددة فقط
from urllib.parse import quote_plus  # تشفير اسم المستخدم وكلمة السر بأمان داخل رابط PostgreSQL

from pydantic import (  # أدوات التحقق والربط بين الحقول في Pydantic v2
    Field,
    field_validator,
    model_validator,
)
from pydantic_settings import (  # قراءة القيم تلقائياً من متغيرات البيئة وملف .env
    BaseSettings,
    SettingsConfigDict,
)

_INSECURE_MARKERS: frozenset[str] = frozenset(  # كلمات تدل على أن القيمة مجرد placeholder وليست سراً حقيقياً
    {"change-me", "change_me", "your_groq", "your-api-key", "nahdi_secure_password", "example", "replace_me"}
)  # نهاية مجموعة الكلمات التحذيرية
_COLLECTION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")  # صيغة آمنة لاسم مجموعة Qdrant بدون مسافات أو مسارات
_META_API_VERSION_PATTERN = re.compile(r"^v\d{1,2}\.\d{1,2}$")  # الصيغة الرسمية لإصدار Meta Graph API (مثل v21.0)
_MIN_PROD_SECRET_LENGTH = 16  # الحد الأدنى لطول مفاتيح الأمان والإدارة في بيئة الإنتاج لمنع المفاتيح الضعيفة



def _resolve_secrets_dir() -> str | None:
    """Read secrets from Docker/Kubernetes mounted secrets dir when present."""
    candidate = os.getenv("SECRETS_DIR", "/run/secrets").strip()
    return candidate if candidate and os.path.isdir(candidate) else None


class Settings(BaseSettings):  # كلاس الإعدادات الرئيسي يقرأ المتغيرات ويحقق صحتها عند الإقلاع
    """Validated, immutable runtime configuration for the Nahdi Advanced RAG platform."""  # وصف الكلاس

    model_config = SettingsConfigDict(  # ضبط سلوك قراءة ملف البيئة وحماية الكائن
        env_file=".env",
        secrets_dir=_resolve_secrets_dir(),  # قراءة القيم من ملف .env المحلي تلقائياً إن وُجد
        env_file_encoding="utf-8",  # ضمان قراءة صحيحة لأي نص عربي أو رموز داخل .env
        case_sensitive=False,  # قبول GROQ_API_KEY أو groq_api_key بدون حساسية لحالة الأحرف
        str_strip_whitespace=True,  # حذف المسافات الزائدة تلقائياً حول أي قيمة منسوخة في .env
        frozen=True,  # جعل الإعدادات للقراءة فقط بعد التحميل لمنع تعديلها وقت تشغيل async
        extra="ignore",  # تجاهل المتغيرات الأخرى الموجودة في .env مثل إعدادات ngrok أو Streamlit
    )  # نهاية إعدادات BaseSettings

    # --- Application ---
    app_name: str = "Nahdi Pharmacy Advanced RAG"  # اسم الخدمة المعروض في Swagger واللوجات
    app_env: Literal["development", "staging", "production"] = "production"  # بيئة التشغيل المسموحة فقط
    app_debug: bool = False  # إيقاف وضع التصحيح افتراضياً لحماية تفاصيل الأخطاء الداخلية
    api_v1_prefix: str = "/api/v1"  # البادئة الموحدة لجميع مسارات الإصدار الأول
    api_host: str = "0.0.0.0"  # noqa: S104  # عنوان الاستماع القياسي داخل حاوية Docker (مسموح صراحةً أمام Ruff S104)
    api_port: int = Field(default=8000, ge=1, le=65535)  # منفذ الـ API مع التأكد أنه ضمن نطاق المنافذ الصالحة
    api_secret_key: str = Field(default="", repr=False)  # مفتاح التطبيق السري (مخفي عن الطباعة واللوجات)
    admin_api_key: str = Field(default="", repr=False)  # مفتاح حماية مسارات الإدارة والفهرسة والذاكرة
    allowed_origins: str = "http://localhost:8501,http://127.0.0.1:8501"  # نطاقات المتصفح المسموح لها بالاتصال (CORS)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"  # مستوى تفصيل السجلات

    # --- Groq LLM ---
    groq_api_key: str = Field(default="", repr=False)  # مفتاح Groq السري ويُقرأ من .env فقط
    groq_primary_model: str = "llama-3.3-70b-versatile"  # النموذج الرئيسي لتوليد الإجابات الدقيقة
    groq_fast_model: str = "llama-3.1-8b-instant"  # النموذج السريع لإعادة الصياغة والتلخيص وكبديل احتياطي
    groq_temperature: float = Field(default=0.1, ge=0.0, le=1.5)  # درجة حرارة منخفضة لتقليل الهلوسة الطبية
    groq_max_tokens: int = Field(default=1024, ge=64, le=8192)  # السقف الأقصى لطول الإجابة المولّدة
    groq_timeout_seconds: int = Field(default=30, ge=5, le=120)  # مهلة انتظار رد Groq قبل إلغاء الطلب
    groq_vision_model: str = "meta-llama/llama-4-scout-17b-16e-instruct"  # نموذج Groq لقراءة عبوات الأدوية بالصور
    image_max_dimension: int = Field(default=1024, ge=256, le=2048)  # أقصى بُعد للصورة بعد التصغير لحماية الرام والتوكنات
    image_webp_quality: int = Field(default=80, ge=40, le=95)  # جودة ضغط WebP للتوازن بين وضوح الكتابة وصغر الحجم
    image_max_upload_mb: int = Field(default=10, ge=1, le=25)  # السقف الأقصى لحجم صورة الدواء المرفوعة بالميجابايت

    # --- Embeddings & Reranking ---
    embedding_provider: Literal["fastembed", "hash_fallback"] = "fastembed"  # مزود المتجهات (FastEmbed للإنتاج أو hash للاختبار المغلق)
    embedding_model_name: str = "intfloat/multilingual-e5-large"  # النموذج الدلالي متعدد اللغات للعربي والإنجليزي
    embedding_dimension: int = Field(default=1024, ge=64, le=4096)  # بُعد المتجه الدلالي ويجب أن يطابق النموذج وQdrant
    sparse_embedding_model: str = "Qdrant/bm25"  # نموذج البحث المعجمي للكلمات والجرعات والأسماء التجارية الدقيقة
    reranker_enabled: bool = True  # تفعيل طبقة إعادة الترتيب لرفع دقة النتائج النهائية
    reranker_model_name: str = "BAAI/bge-reranker-v2-m3"  # اسم نموذج Cross-Encoder لإعادة الترتيب

    # --- Qdrant Vector Database ---
    qdrant_url: str = "http://localhost:6333"  # رابط خادم Qdrant (في Docker يتغير إلى http://qdrant:6333)
    qdrant_api_key: str = Field(default="", repr=False)  # مفتاح Qdrant عند استخدام نسخة سحابية أو محمية
    qdrant_collection_name: str = Field(default="nahdi_pharmacy_kb", min_length=1, max_length=128)  # اسم مجموعة المعرفة داخل Qdrant
    rag_top_k_retrieval: int = Field(default=12, ge=1, le=50)  # عدد النتائج الأولية المسترجعة من Qdrant
    rag_top_k_rerank: int = Field(default=5, ge=1, le=20)  # عدد أفضل النتائج بعد إعادة الترتيب
    rag_min_score_threshold: float = Field(default=0.25, ge=0.0, le=1.0)  # أقل درجة تشابه لقبول الفقرة المسترجعة
    rag_enable_query_rewrite: bool = True  # تفعيل إعادة صياغة سؤال المستخدم لتحسين البحث
    rag_enable_multi_query: bool = True  # تفعيل توليد عدة صيغ بحث لرفع نسبة الاستدعاء (Recall)
    rag_enable_hybrid_search: bool = True  # تفعيل دمج البحث الدلالي (Dense) والمعجمي (BM25)

    # --- PostgreSQL (L2 Persistent Memory) ---
    postgres_host: str = "localhost"  # عنوان خادم PostgreSQL
    postgres_port: int = Field(default=5432, ge=1, le=65535)  # منفذ PostgreSQL مع التحقق من النطاق
    postgres_user: str = "nahdi_rag"  # اسم مستخدم قاعدة البيانات
    postgres_password: str = Field(default="", repr=False)  # كلمة السر من .env فقط ومخفية عن الطباعة
    postgres_db: str = "nahdi_rag_db"  # اسم قاعدة البيانات
    database_url: str = Field(default="", repr=False)  # رابط الاتصال الكامل؛ يُبنى تلقائياً لو تُرك فارغاً

    # --- Redis & Tiered Memory (L1 Fast Cache) ---
    redis_url: str = Field(default="redis://localhost:6379/0", repr=False)  # رابط Redis (يدعم rediss:// المشفر أيضاً)
    memory_short_term_window: int = Field(default=14, ge=2, le=50)  # عدد الرسائل الأخيرة المحفوظة في الذاكرة القصيرة
    memory_summary_trigger_turns: int = Field(default=14, ge=4, le=100)  # عدد الرسائل الذي يُطلق تلخيص L2 التلقائي
    memory_ttl_seconds: int = Field(default=86400, ge=60)  # مدة بقاء ذاكرة الجلسة في Redis (24 ساعة)
    semantic_cache_ttl_seconds: int = Field(default=1800, ge=60)  # مدة بقاء الإجابات المخبأة في الكاش (30 دقيقة)
    rate_limit_requests_per_minute: int = Field(default=30, ge=1, le=10_000)  # سقف الطلبات في الدقيقة لحماية السيرفر والتكلفة

    # --- WhatsApp Business Integration ---
    whatsapp_provider: Literal["meta", "twilio"] = "meta"  # مزود الواتساب النشط
    whatsapp_business_number: str = Field(default="", repr=False)  # رقم واتساب الأعمال (من .env ومخفي من repr)
    whatsapp_business_number_e164: str = Field(default="", repr=False)  # رقم واتساب الأعمال بصيغة E.164 (من .env)
    whatsapp_verify_token: str = Field(default="", repr=False)  # توكن التحقق من Webhook ميتا
    meta_whatsapp_access_token: str = Field(default="", repr=False)  # توكن إرسال رسائل Meta Cloud API
    meta_whatsapp_phone_number_id: str = ""  # معرف رقم الهاتف داخل لوحة Meta Developer (وليس App ID)
    meta_whatsapp_app_secret: str = Field(default="", repr=False)  # السر المستخدم للتحقق من توقيع HMAC لرسائل ميتا
    meta_whatsapp_api_version: str = "v21.0"  # إصدار Meta Graph API
    twilio_account_sid: str = Field(default="", repr=False)  # معرف حساب Twilio
    twilio_auth_token: str = Field(default="", repr=False)  # مفتاح مصادقة Twilio السري
    twilio_whatsapp_from: str = Field(default="", repr=False)  # مرسل Twilio (يُشتق تلقائياً من E.164 إن تُرك فارغاً)

    # --- Optional Langfuse Observability ---
    langfuse_enabled: bool = False  # تفعيل أو إيقاف إرسال بيانات التتبع إلى Langfuse
    langfuse_public_key: str = ""  # المفتاح العام لـ Langfuse
    langfuse_secret_key: str = Field(default="", repr=False)  # المفتاح السري لـ Langfuse
    langfuse_host: str = "https://cloud.langfuse.com"  # رابط خادم Langfuse

    @field_validator("log_level", mode="before")  # توحيد حالة أحرف log_level قبل التحقق من Literal
    @classmethod  # متطلب Pydantic v2 لدوال التحقق
    def _normalize_log_level(cls, value: object) -> object:  # تحويل "info" إلى "INFO"
        return value.strip().upper() if isinstance(value, str) else value  # إبقاء غير النصي لفحص Pydantic العادي

    @field_validator("app_env", "embedding_provider", "whatsapp_provider", mode="before")  # توحيد خيارات Literal لحروف صغيرة
    @classmethod  # متطلب Pydantic v2
    def _normalize_lowercase_literals(cls, value: object) -> object:  # منع انهيار الإقلاع لو كُتبت "Production" أو "META" في .env
        return value.strip().lower() if isinstance(value, str) else value  # إبقاء غير النصي لفحص Pydantic العادي

    @field_validator("api_v1_prefix")  # تنظيف بادئة المسارات لمنع تكرار الشرطات مثل //api/v1//chat
    @classmethod  # متطلب Pydantic v2
    def _normalize_api_prefix(cls, value: str) -> str:  # ضمان بدء البادئة بـ / وانتهائها بدون /
        cleaned = value.rstrip("/")  # إزالة الشرطة المائلة الأخيرة
        if not cleaned:  # في حال كان الحقل فارغاً في .env
            return "/api/v1"  # الرجوع للقيمة القياسية
        return cleaned if cleaned.startswith("/") else f"/{cleaned}"  # ضمان وجود / في البداية

    @field_validator("qdrant_collection_name")  # التحقق من سلامة اسم مجموعة Qdrant قبل بناء أي رابط استعلام
    @classmethod  # متطلب Pydantic v2
    def _validate_collection_name(cls, value: str) -> str:  # منع المسافات والشرطات المائلة داخل اسم المجموعة
        if not _COLLECTION_NAME_PATTERN.fullmatch(value):  # فحص النمط المسموح
            raise ValueError("qdrant_collection_name may only contain letters, digits, '.', '_', and '-'.")  # رسالة واضحة
        return value  # إرجاع الاسم السليم

    @field_validator("meta_whatsapp_api_version")  # التحقق المبكر من صيغة إصدار Meta Graph API (مثل v21.0)
    @classmethod  # متطلب Pydantic v2
    def _validate_meta_api_version(cls, value: str) -> str:  # مطابقة صيغة meta_cloud.py لمنع حقن الرابط
        if not _META_API_VERSION_PATTERN.fullmatch(value):  # رفض أي صيغة مشوهة
            raise ValueError("meta_whatsapp_api_version must match format 'v<major>.<minor>' (e.g. 'v21.0').")  # رسالة واضحة
        return value  # إرجاع الإصدار السليم

    @field_validator("qdrant_url", "langfuse_host")  # التحقق من صحة بروتوكول روابط HTTP بدون طباعة الرابط الخام عند الخطأ
    @classmethod  # متطلب Pydantic v2
    def _validate_http_url(cls, value: str) -> str:  # منع الروابط الناقصة وإزالة / الأخيرة
        cleaned = value.rstrip("/")  # إزالة الشرطة المائلة لتجنب أخطاء بناء المسارات
        if not cleaned.startswith(("http://", "https://")):  # اشتراط http أو https فقط
            raise ValueError("URL setting must start with http:// or https://.")  # رسالة آمنة لا تسرّب أي بيانات اعتماد في الرابط
        return cleaned  # إرجاع الرابط النظيف

    @field_validator("redis_url")  # التحقق من بروتوكول Redis مع دعم rediss:// المشفر بـ TLS
    @classmethod  # متطلب Pydantic v2
    def _validate_redis_url(cls, value: str) -> str:  # فحص البروتوكول دون طباعة الرابط لأن به باسورد محتملاً
        if not value.startswith(("redis://", "rediss://")):  # قبول الاتصال العادي أو المشفر TLS فقط
            raise ValueError("redis_url must start with redis:// or rediss://.")  # رسالة خطأ آمنة بدون تسريب
        return value  # إرجاع الرابط السليم

    @field_validator("database_url")  # فحص وتوحيد رابط قاعدة البيانات لدعم مزودي السحابة مع محرك asyncpg غير المتزامن
    @classmethod  # متطلب Pydantic v2
    def _validate_database_url(cls, value: str) -> str:  # تحويل تلقائي لروابط السحابة postgresql:// وpostgres:// إلى postgresql+asyncpg://
        if not value:  # لو فارغ يُبنى تلقائياً من حقول postgres_* في _finalize_and_cross_validate
            return value  # إبقاءه فارغاً للمرحلة التالية
        if value.startswith("postgres://"):  # صيغة شائعة في Heroku/Railway/Render
            return "postgresql+asyncpg://" + value[len("postgres://") :]  # ترقية تلقائية لمحرك asyncpg
        if value.startswith("postgresql://"):  # صيغة قياسية بدون تحديد السائق غير المتزامن
            return "postgresql+asyncpg://" + value[len("postgresql://") :]  # ترقية تلقائية لمحرك asyncpg
        if not value.startswith(("postgresql+asyncpg://", "sqlite+aiosqlite://")):  # رفض أي بروتوكول غير مدعوم
            raise ValueError(  # رسالة آمنة لا تسرّب كلمة السر داخل الرابط
                "database_url must use postgresql+asyncpg://, postgresql://, postgres://, or sqlite+aiosqlite://."
            )  # نهاية الرفع
        return value  # إرجاع الرابط المحقّق

    @model_validator(mode="after")  # تحقق وتكملة الحقول بعد قراءة كل المتغيرات معاً
    def _finalize_and_cross_validate(self) -> Settings:  # ضبط الاتساق بين الحقول المرتبطة
        if self.rag_top_k_rerank > self.rag_top_k_retrieval:  # منع خطأ منطقي: نتائج إعادة الترتيب أكبر من المسترجعة
            raise ValueError(  # إيقاف الإقلاع فوراً بخطأ واضح
                f"rag_top_k_rerank ({self.rag_top_k_rerank}) cannot exceed "  # عرض الرقم الأول
                f"rag_top_k_retrieval ({self.rag_top_k_retrieval})."  # عرض الرقم الثاني
            )  # نهاية الخطأ

        if not self.database_url:  # بناء رابط PostgreSQL تلقائياً إذا لم يُحدد DATABASE_URL في .env
            safe_user = quote_plus(self.postgres_user)  # ترميز اسم المستخدم لمنع كسر الرابط بالرموز الخاصة
            safe_pass = quote_plus(self.postgres_password)  # ترميز كلمة السر بأمان (مثلاً @ أو # أو :)
            built_db_url = (  # تجميع رابط الاتصال غير المتزامن لـ SQLAlchemy + asyncpg
                f"postgresql+asyncpg://{safe_user}:{safe_pass}"  # بيانات المصادقة المرمزة
                f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"  # المضيف والمنفذ واسم القاعدة
            )  # نهاية تجميع الرابط
            object.__setattr__(self, "database_url", built_db_url)  # تعديل الحقل داخل كائن frozen بأسلوب Pydantic v2

        if not self.twilio_whatsapp_from and self.whatsapp_business_number_e164:  # اشتقاق مرسل Twilio تلقائياً بدون تكرار بادئة whatsapp:
            raw_e164 = self.whatsapp_business_number_e164.removeprefix("whatsapp:").strip()  # إزالة البادئة لو موجودة أصلاً
            if raw_e164:  # تعيين الحقل فقط لو الرقم غير فارغ
                object.__setattr__(self, "twilio_whatsapp_from", f"whatsapp:{raw_e164}")  # صيغة Twilio القياسية
        return self  # إرجاع نسخة الإعدادات النهائية الموثوقة

    @property  # خاصية نظيفة (بدون الحاجة لأي # type: ignore) تُقرأ كمتغير عادي settings.cors_origins_list
    def cors_origins_list(self) -> list[str]:  # تحويل نص النطاقات المفصول بفاصلة إلى قائمة نظيفة بدون تكرار
        """Parse comma-separated CORS origins into a deduplicated clean list."""  # توثيق الخاصية
        origins = (origin.strip().rstrip("/") for origin in self.allowed_origins.split(","))  # تنظيف كل نطاق
        return list(dict.fromkeys(origin for origin in origins if origin))  # حذف الفراغات والتكرار مع حفظ الترتيب

    @property  # خاصية مساعدة سريعة لفحص بيئة الإنتاج في باقي الملفات
    def is_production(self) -> bool:  # ترجع True فقط عند تشغيل النظام في وضع production
        """Return True when running in production environment."""  # توثيق الخاصية
        return self.app_env == "production"  # مقارنة البيئة الحالية

    def validate_runtime_security(self) -> list[str]:  # فحص جاهزية الأمان والإعدادات عند الإقلاع بدون كسر اختبارات الوحدة
        """Return a list of security or configuration warnings for startup checks."""  # ترجع قائمة بالمشاكل المكتشفة
        issues: list[str] = []  # تجميع جميع الملاحظات الأمنية لإظهارها في اللوج وقت إقلاع السيرفر

        if self.is_production:  # فحوصات صارمة خاصة ببيئة الإنتاج فقط
            if self.app_debug:  # كشف تفعيل Debug في الإنتاج
                issues.append("APP_DEBUG is enabled in production.")  # قد يكشف تفاصيل النظام الداخلية
            if "*" in self.cors_origins_list:  # كشف فتح CORS لجميع المواقع في الإنتاج
                issues.append("ALLOWED_ORIGINS contains wildcard '*' in production.")  # خطر CSRF/تسريب بيانات
            if not self.api_secret_key:  # التحقق من ضبط المفتاح السري للتطبيق
                issues.append("API_SECRET_KEY is empty in production.")  # تنبيه نقص مفتاح التطبيق
            elif len(self.api_secret_key) < _MIN_PROD_SECRET_LENGTH:  # تنبيه المفتاح القصير والضعيف
                issues.append(f"API_SECRET_KEY is shorter than {_MIN_PROD_SECRET_LENGTH} characters in production.")  # تنبيه قوة المفتاح
            if not self.admin_api_key:  # التحقق من حماية مسارات الفهرسة والإدارة والذاكرة
                issues.append("ADMIN_API_KEY is empty; ingestion/memory admin routes will fail closed (503).")  # مطابق لسلوك ingest.py وmemory.py
            elif len(self.admin_api_key) < _MIN_PROD_SECRET_LENGTH:  # تنبيه مفتاح الإدارة الضعيف
                issues.append(f"ADMIN_API_KEY is shorter than {_MIN_PROD_SECRET_LENGTH} characters in production.")  # تنبيه قوة المفتاح
            if self.database_url.startswith("sqlite+aiosqlite://"):  # تحذير استخدام SQLite في الإنتاج بدل PostgreSQL
                issues.append("DATABASE_URL uses SQLite in production; PostgreSQL is required for concurrent workloads.")  # تحذير معماري
            if self.whatsapp_provider == "meta":  # فحص جاهزية أمان Webhook وإرسال Meta في الإنتاج
                if not self.meta_whatsapp_app_secret:  # التحقق من سر توقيع HMAC لأن security.py يرفض الطلبات بدونه
                    issues.append("META_WHATSAPP_APP_SECRET is empty; Meta webhook signatures will fail closed in production.")  # تحذير حرج
                if not self.meta_whatsapp_access_token or not self.meta_whatsapp_phone_number_id:  # التحقق من بيانات الإرسال
                    issues.append("Meta WhatsApp send credentials (access token / phone number ID) are incomplete in production.")  # تحذير حرج
            elif self.whatsapp_provider == "twilio" and (not self.twilio_auth_token or not self.twilio_account_sid):  # فحص جاهزية Twilio في الإنتاج
                issues.append("Twilio WhatsApp credentials (SID / auth token) are incomplete in production.")  # تحذير حرج

        if not self.groq_api_key:  # تنبيه نقص مفتاح LLM الأساسي في أي بيئة
            issues.append("GROQ_API_KEY is empty; LLM chat responses will fail.")  # لن تعمل المحادثة بدونه
        if self.rag_enable_hybrid_search and self.embedding_provider != "fastembed":  # تنبيه لو البحث الهجين يعتمد على fallback
            issues.append("Hybrid search is enabled without 'fastembed'; retrieval quality will degrade.")  # تنبيه جودة الاسترجاع
        if self.memory_summary_trigger_turns < self.memory_short_term_window:  # تنبيه عدم اتساق نوافذ الذاكرة
            issues.append("MEMORY_SUMMARY_TRIGGER_TURNS is smaller than MEMORY_SHORT_TERM_WINDOW.")  # تلخيص قبل امتلاء النافذة
        if self.langfuse_enabled and (not self.langfuse_public_key or not self.langfuse_secret_key):  # تنبيه تفعيل Langfuse بدون مفاتيحها
            issues.append("LANGFUSE_ENABLED is true but Langfuse public/secret keys are missing.")  # تنبيه تتبع

        for label, val in (  # فحص جميع الحقول السرية ضد ترك قيم placeholder تجريبية بالخطأ
            ("API_SECRET_KEY", self.api_secret_key),  # مفتاح التطبيق
            ("ADMIN_API_KEY", self.admin_api_key),  # مفتاح الإدارة
            ("GROQ_API_KEY", self.groq_api_key),  # مفتاح Groq
            ("QDRANT_API_KEY", self.qdrant_api_key),  # مفتاح Qdrant
            ("POSTGRES_PASSWORD", self.postgres_password),  # كلمة سر القاعدة
            ("DATABASE_URL", self.database_url),  # رابط القاعدة
            ("WHATSAPP_VERIFY_TOKEN", self.whatsapp_verify_token),  # توكن التحقق
            ("META_WHATSAPP_ACCESS_TOKEN", self.meta_whatsapp_access_token),  # توكن Meta
            ("META_WHATSAPP_APP_SECRET", self.meta_whatsapp_app_secret),  # سر توقيع Meta
            ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),  # توكن Twilio
        ):  # نهاية قائمة الحقول المفحوصة
            if val and any(marker in val.lower() for marker in _INSECURE_MARKERS):  # البحث عن أي كلمة تدل على قيمة تجريبية
                issues.append(f"{label} appears to use an insecure placeholder value.")  # تسجيل التنبيه بدون طباعة القيمة نفسها
        return issues  # إرجاع القائمة للمستدعي (مثل app_lifespan في app/main.py)


@lru_cache(maxsize=1)  # نمط Singleton: قراءة .env والتحقق مرة واحدة فقط وإعادة نفس النسخة لكل الطلبات
def get_settings() -> Settings:  # الدالة الرسمية التي تستوردها جميع ملفات المشروع
    """Return cached singleton Settings instance."""  # توثيق الدالة
    return Settings()  # إنشاء وتخزين النسخة الوحيدة في الكاش
