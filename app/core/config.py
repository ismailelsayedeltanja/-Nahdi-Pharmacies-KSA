from __future__ import annotations  # يأجّل  (Type Hints) لحد ما الملف كله يتحمّل

from functools import lru_cache  # ذاكرة تخزين مؤقت في الرام

from typing import Literal  # حصر القيم المسموحة  بخيارات محددة فقط

from urllib.parse import quote_plus  # تشفير اسم المستخدم وكلمة السر بأمان داخل رابط PostgreSQL

from pydantic import Field, computed_field, field_validator, model_validator  # أدوات التحقق والربط بين الحقول في Pydantic v2
from pydantic_settings import BaseSettings, SettingsConfigDict  # دي أدوات pydantic-settings اللي بتخلّي الكلاس يقرأ القيم تلقائي من متغيرات البيئة وملف .env
_INSECURE_MARKERS: frozenset[str] = frozenset(  # كلمات تدل على أن القيمة مجرد placeholder وليست سراً حقيقياً
    {"change-me", "change_me", "your_groq", "nahdi_secure_password", "example"} 
)  # نهاية مجموعة الكلمات التحذيرية


class Settings(BaseSettings):  # كلاس الإعدادات الرئيسي يقرأ المتغيرات ويحقق صحتها عند الإقلاع
    #Validated, immutable runtime configuration for the Nahdi Advanced RAG platform 

    model_config = SettingsConfigDict(  # ضبط سلوك قراءة ملف البيئة وحماية الكائن
        env_file=".env",  # قراءة القيم من ملف .env المحلي تلقائياً إن وُجد
        env_file_encoding="utf-8",  # ضمان قراءة صحيحة لأي نص عربي أو رموز داخل .env
        case_sensitive=False,  # قبول GROQ_API_KEY أو groq_api_key بدون حساسية لحالة الأحرف
        str_strip_whitespace=True,  # حذف المسافات الزائدة تلقائياً حول أي قيمة منسوخة في .env
        frozen=True,  # جعل الإعدادات للقراءة فقط بعد التحميل لمنع تعديلها وقت تشغيل async
        extra="ignore",  # تجاهل المتغيرات الأخرى الموجودة في .env مثل إعدادات ngrok أو Streamlit
        ) 

    #  Application 
    app_name: str = "Nahdi Pharmacy Advanced RAG"  # اسم الخدمة المعروض في Swagger واللوجات
    app_env: Literal["development", "staging", "production"] = "production"  # بيئة التشغيل المسموحة فقط
    app_debug: bool = False  # إيقاف وضع التصحيح افتراضياً لحماية تفاصيل الأخطاء الداخلية
    api_v1_prefix: str = "/api/v1"  # البادئة الموحدة لجميع مسارات الإصدار الأول
    api_host: str = "0.0.0.0"  # عنوان الاستماع داخل حاوية Docker
    api_port: int = Field(default=8000, ge=1, le=65535)  # منفذ الـ API مع التأكد أنه ضمن نطاق المنافذ الصالحة
    api_secret_key: str = Field(default="", repr=False)  # مفتاح التطبيق السري (مخفي عن الطباعة واللوجات)
    admin_api_key: str = Field(default="", repr=False)  # مفتاح حماية مسارات الإدارة والفهرسة في ingest.py
    allowed_origins: str = "http://localhost:8501,http://127.0.0.1:8501"  # نطاقات المتصفح المسموح لها بالاتصال (CORS)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"  # مستوى تفصيل السجلات

    # --- Groq LLM ---  # إعدادات نماذج اللغة السحابية
    groq_api_key: str = Field(default="", repr=False)  # مفتاح Groq السري ويُقرأ من .env فقط
    groq_primary_model: str = "llama-3.3-70b-versatile"  # النموذج الرئيسي لتوليد الإجابات الدقيقة
    groq_fast_model: str = "llama-3.1-8b-instant"  # النموذج السريع للمهام الخفيفة مثل إعادة صياغة السؤال
    groq_temperature: float = Field(default=0.2, ge=0.0, le=1.5)  # درجة العشوائية (منخفضة لدقة المعلومات الدوائية)
    groq_max_tokens: int = Field(default=1024, ge=64, le=8192)  # الحد الأقصى لطول رد النموذج الواحد
    groq_timeout_seconds: int = Field(default=30, ge=5, le=120)  # مهلة انتظار رد Groq قبل إلغاء الطلب

    # --- Embeddings & Reranking ---  # إعدادات المتجهات وإعادة الترتيب
    embedding_provider: Literal["fastembed", "hash_fallback"] = "fastembed"  # مزود توليد المتجهات
    embedding_model_name: str = "intfloat/multilingual-e5-large"  # اسم نموذج المتجهات الدلالية متعدد اللغات
    embedding_dimension: int = Field(default=1024, ge=64, le=4096)  # بُعد المتجه الدلالي ويجب أن يطابق النموذج وQdrant
    sparse_embedding_model: str = "Qdrant/bm25"  # نموذج البحث المعجمي للكلمات والجرعات الدقيقة
    reranker_enabled: bool = True  # تفعيل طبقة إعادة الترتيب لرفع دقة النتائج النهائية
    reranker_model_name: str = "BAAI/bge-reranker-v2-m3"  # اسم نموذج الـ Cross-Encoder لإعادة الترتيب

    # --- Qdrant Vector Database ---  # إعدادات قاعدة بيانات المتجهات والاسترجاع
    qdrant_url: str = "http://localhost:6333"  # رابط خادم Qdrant (في Docker يتغير إلى http://qdrant:6333)
    qdrant_api_key: str = Field(default="", repr=False)  # مفتاح Qdrant عند استخدام نسخة سحابية أو محمية
    qdrant_collection_name: str = Field(default="nahdi_pharmacy_kb", min_length=1)  # اسم مجموعة المعرفة داخل Qdrant
    rag_top_k_retrieval: int = Field(default=12, ge=1, le=50)  # عدد النتائج الأولية المسترجعة من Qdrant
    rag_top_k_rerank: int = Field(default=5, ge=1, le=20)  # عدد أفضل النتائج بعد إعادة الترتيب
    rag_min_score_threshold: float = Field(default=0.25, ge=0.0, le=1.0)  # أقل درجة تشابه لقبول الفقرة المسترجعة
    rag_enable_query_rewrite: bool = True  # تفعيل إعادة صياغة سؤال المستخدم لتحسين البحث
    rag_enable_multi_query: bool = True  # تفعيل توليد عدة صيغ بحث لرفع نسبة الاستدعاء (Recall)
    rag_enable_hybrid_search: bool = True  # تفعيل دمج البحث الدلالي (Dense) والمعجمي (BM25)

    # --- PostgreSQL ---  # إعدادات الذاكرة الدائمة L2
    postgres_host: str = "localhost"  # عنوان خادم PostgreSQL (في Docker يتغير إلى postgres)
    postgres_port: int = Field(default=5432, ge=1, le=65535)  # منفذ PostgreSQL مع التحقق من النطاق
    postgres_user: str = "nahdi_rag"  # اسم مستخدم قاعدة البيانات
    postgres_password: str = Field(default="", repr=False)  # كلمة السر من .env فقط ومخفية عن الطباعة
    postgres_db: str = "nahdi_rag_db"  # اسم قاعدة البيانات
    database_url: str = Field(default="", repr=False)  # رابط الاتصال الكامل؛ يُبنى تلقائياً لو تُرك فارغاً

    # --- Redis & Memory ---  # إعدادات الذاكرة السريعة L1 والكاش وحماية المعدل
    redis_url: str = Field(default="redis://localhost:6379/0", repr=False)  # رابط Redis (مخفي لاحتمال احتوائه على باسورد)
    memory_short_term_window: int = Field(default=10, ge=2, le=50)  # عدد الرسائل الأخيرة المحفوظة في الذاكرة القصيرة
    memory_summary_trigger_turns: int = Field(default=12, ge=4, le=100)  # عدد الرسائل الذي يُطلق تلخيص L2 التلقائي
    memory_ttl_seconds: int = Field(default=86400, ge=60)  # مدة بقاء ذاكرة الجلسة في Redis (24 ساعة افتراضياً)
    semantic_cache_ttl_seconds: int = Field(default=1800, ge=60)  # مدة بقاء الإجابات المخبأة في الكاش (30 دقيقة)
    rate_limit_requests_per_minute: int = Field(default=30, ge=1)  # سقف الطلبات في الدقيقة لحماية السيرفر والتكلفة

    # --- WhatsApp Business Integration ---  # إعدادات ربط واتساب (الأرقام والتوكنات تُقرأ من .env)
    whatsapp_provider: Literal["meta", "twilio"] = "meta"  # مزود الواتساب النشط
    whatsapp_business_number: str = ""  # رقم الواتساب المحلي (يُضبط في .env بدلاً من تثبيته بالكود)
    whatsapp_business_number_e164: str = ""  # رقم الواتساب بالصيغة الدولية E.164 (من .env)
    whatsapp_verify_token: str = Field(default="", repr=False)  # توكن التحقق الخاص بـ Webhook ميتا
    meta_whatsapp_access_token: str = Field(default="", repr=False)  # توكن الوصول لإرسال رسائل عبر Meta Cloud
    meta_whatsapp_phone_number_id: str = ""  # معرف رقم الهاتف داخل لوحة Meta Developer
    meta_whatsapp_app_secret: str = Field(default="", repr=False)  # السر المستخدم للتحقق من توقيع HMAC لرسائل ميتا
    meta_whatsapp_api_version: str = "v21.0"  # إصدار واجهة Meta Graph API
    twilio_account_sid: str = Field(default="", repr=False)  # معرف حساب Twilio (مخفي عن اللوجات)
    twilio_auth_token: str = Field(default="", repr=False)  # مفتاح مصادقة Twilio السري
    twilio_whatsapp_from: str = ""  # مرسل Twilio؛ يُشتق تلقائياً من E.164 إن تُرك فارغاً

    # --- Optional Langfuse ---  # إعدادات تتبع جودة الـ LLM الاختيارية
    langfuse_enabled: bool = False  # تفعيل أو إيقاف إرسال بيانات التتبع إلى Langfuse
    langfuse_public_key: str = ""  # المفتاح العام لـ Langfuse
    langfuse_secret_key: str = Field(default="", repr=False)  # المفتاح السري لـ Langfuse
    langfuse_host: str = "https://cloud.langfuse.com"  # رابط خادم Langfuse

    @field_validator("log_level", mode="before")  # توحيد حالة أحرف log_level قبل التحقق من Literal
    @classmethod  # متطلب Pydantic v2 لدوال التحقق على مستوى الحقول
    def _normalize_log_level(cls, value: object) -> object:  # تحويل "info" إلى "INFO"
        return value.strip().upper() if isinstance(value, str) else value  # إبقاء غير النصي لفحص Pydantic العادي

    @field_validator("api_v1_prefix")  # تنظيف بادئة المسارات لمنع تكرار الشرطات مثل //api/v1//chat
    @classmethod  # دالة صف
    def _normalize_api_prefix(cls, value: str) -> str:  # ضمان بدء البادئة بـ / وانتهائها بدون /
        cleaned = value.rstrip("/")  # إزالة الشرطة المائلة الأخيرة
        if not cleaned:  # في حال كان الحقل فارغاً في .env
            return "/api/v1"  # الرجوع للقيمة القياسية
        return cleaned if cleaned.startswith("/") else f"/{cleaned}"  # ضمان وجود / في البداية

    @field_validator("qdrant_url", "langfuse_host")  # التحقق من صحة بروتوكول روابط HTTP
    @classmethod  # دالة صف
    def _validate_http_url(cls, value: str) -> str:  # منع الروابط الناقصة وإزالة / الأخيرة
        cleaned = value.rstrip("/")  # إزالة الشرطة المائلة لتجنب أخطاء بناء المسارات
        if not cleaned.startswith(("http://", "https://")):  # اشتراط http أو https فقط
            raise ValueError(f"Expected http:// or https:// URL, got '{cleaned}'.")  # رفض الرابط الخاطئ مبكراً
        return cleaned  # إرجاع الرابط النظيف

    @field_validator("redis_url")  # التحقق من بروتوكول Redis مع دعم rediss المشفر للإنتاج
    @classmethod  # دالة صف
    def _validate_redis_url(cls, value: str) -> str:  # فحص البروتوكول دون طباعة الرابط لأن به باسورد محتملاً
        if not value.startswith(("redis://", "rediss://")):  # قبول الاتصال العادي أو المشفر TLS فقط
            raise ValueError("redis_url must start with redis:// or rediss://.")  # رسالة خطأ آمنة بدون تسريب
        return value  # إرجاع الرابط الصالح

    @field_validator("database_url")  # فحص رابط قاعدة البيانات لو مُرّر يدوياً
    @classmethod  # دالة صف
    def _validate_database_url(cls, value: str) -> str:  # قبول الفراغ (ليُبنى لاحقاً) أو البروتوكولات المعتمدة
        if value and not value.startswith(("postgresql+asyncpg://", "postgresql://", "sqlite+aiosqlite://")):  # السماح بـ Postgres وSQLite للاختبارات
            raise ValueError("database_url must use postgresql+asyncpg://, postgresql://, or sqlite+aiosqlite://.")  # رسالة آمنة
        return value  # إرجاع الرابط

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
            )  # نهاية التجميع
            object.__setattr__(self, "database_url", built_db_url)  # تعديل الحقل داخل كائن frozen بأسلوب Pydantic v2

        if not self.twilio_whatsapp_from and self.whatsapp_business_number_e164:  # اشتقاق مرسل Twilio تلقائياً
            object.__setattr__(  # حفظ القيمة المشتقة داخل الكائن المجمد
                self, "twilio_whatsapp_from", f"whatsapp:{self.whatsapp_business_number_e164}"  # صيغة Twilio القياسية
            )  # نهاية الضبط
        return self  # إرجاع نسخة الإعدادات النهائية الموثوقة

    @computed_field  # type: ignore[prop-decorator]  # إشراك الحقل المحسوب في model_dump/JSON مع إسكات تعارض mypy المعروف
    @property  # خاصية محسوبة تُقرأ كمتغير عادي settings.cors_origins_list
    def cors_origins_list(self) -> list[str]:  # تحويل نص النطاقات المفصول بفاصلة إلى قائمة نظيفة بدون تكرار
        """Parse comma-separated CORS origins into a deduplicated clean list."""  # توثيق الخاصية
        origins = (origin.strip().rstrip("/") for origin in self.allowed_origins.split(","))  # تنظيف كل نطاق
        return list(dict.fromkeys(origin for origin in origins if origin))  # حذف الفراغات والتكرار مع حفظ الترتيب

    @property  # خاصية مساعدة سريعة لفحص بيئة الإنتاج في باقي الملفات
    def is_production(self) -> bool:  # ترجع True فقط عند تشغيل النظام في وضع production
        """Return True when running in production environment."""  # توثيق الخاصية
        return self.app_env == "production"  # مقارنة البيئة الحالية

    def validate_runtime_security(self) -> list[str]:  # فحص جاهزية الأمان عند الإقلاع بدون كسر اختبارات الوحدة
        """Return a list of security or configuration warnings for startup checks."""  # ترجع قائمة بالمشاكل المكتشفة
        issues: list[str] = []  # تجميع جميع الملاحظات الأمنية لإظهارها في اللوج أو إيقاف التشغيل
        if self.is_production and self.app_debug:  # كشف تفعيل Debug في الإنتاج
            issues.append("APP_DEBUG is enabled in production.")  # قد يكشف تفاصيل النظام الداخلية
        if self.is_production and "*" in self.cors_origins_list:  # كشف فتح CORS لجميع المواقع في الإنتاج
            issues.append("ALLOWED_ORIGINS contains wildcard '*' in production.")  # خطر CSRF/تسريب بيانات
        if self.is_production and not self.api_secret_key:  # التحقق من ضبط المفتاح السري للتطبيق
            issues.append("API_SECRET_KEY is empty in production.")  # تنبيه نقص مفتاح التطبيق
        if self.is_production and not self.admin_api_key:  # التحقق من حماية مسارات الفهرسة والإدارة
            issues.append("ADMIN_API_KEY is empty; ingestion/admin routes are unauthenticated.")  # تنبيه أمني لمسارات ingest
        if not self.groq_api_key:  # تنبيه نقص مفتاح LLM الأساسي
            issues.append("GROQ_API_KEY is empty; LLM chat responses will fail.")  # لن تعمل المحادثة بدونه
        if self.rag_enable_hybrid_search and self.embedding_provider != "fastembed":  # تنبيه لو البحث الهجين يعتمد على fallback
            issues.append("Hybrid search is enabled without 'fastembed'; retrieval quality will degrade.")  # تنبيه جودة الاسترجاع
        if self.memory_summary_trigger_turns < self.memory_short_term_window:  # تنبيه عدم اتساق نوافذ الذاكرة
            issues.append("MEMORY_SUMMARY_TRIGGER_TURNS is smaller than MEMORY_SHORT_TERM_WINDOW.")  # تلخيص قبل امتلاء النافذة
        for label, val in (  # فحص الحقول الحساسة ضد ترك قيم placeholder بالخطأ
            ("API_SECRET_KEY", self.api_secret_key),  # فحص مفتاح التطبيق
            ("ADMIN_API_KEY", self.admin_api_key),  # فحص مفتاح الإدارة
            ("POSTGRES_PASSWORD", self.postgres_password),  # فحص كلمة سر القاعدة
            ("DATABASE_URL", self.database_url),  # فحص رابط القاعدة
            ("WHATSAPP_VERIFY_TOKEN", self.whatsapp_verify_token),  # فحص توكن واتساب
        ):  # نهاية قائمة الحقول المفحوصة
            if val and any(marker in val.lower() for marker in _INSECURE_MARKERS):  # البحث عن أي كلمة تدل على قيمة تجريبية
                issues.append(f"{label} appears to use an insecure placeholder value.")  # تسجيل التنبيه بدون طباعة القيمة نفسها
        return issues  # إرجاع القائمة للمستدعي (مثل lifespan في app/main.py)


@lru_cache(maxsize=1)  # نمط Singleton: قراءة .env والتحقق مرة واحدة فقط وإعادة نفس النسخة لكل الطلبات
def get_settings() -> Settings:  # الدالة الرسمية التي تستوردها جميع ملفات المشروع
    """Return cached singleton Settings instance."""  # توثيق الدالة
    return Settings()  # إنشاء وتخزين نسخة الإعدادات الواحدة