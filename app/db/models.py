"""

الصورة الكبيرة في سطر واحد:
ملف `app/db/models.py` ده هو "خريطة ورسمة جداول PostgreSQL" (الذاكرة الدائمة L2) —
بدل ما نكتب أوامر SQL يدوي عشان نبني الجداول أو نرجّع بياناتها كقواميس ملخبطة، بنعرّف
هنا 4 كلاسات بايثون بتمثل الـ 4 جداول الحقيقية في قاعدة البيانات (بروفايل العميل، جلسة
المحادثة وملخصها، كل رسالة لوحدها، وسجل الرقابة والأمان `AuditLog`)، وSQLAlchemy بتحولهم
تلقائي لجداول حقيقية وكائنات بايثون منظّمة ومحمية.

إزاي `asyncio` شغال مع الملف ده؟
- الكلاسات دي مجرد "قوالب بيانات" مفيش فيها `async def`، لكن في SQLAlchemy غير المتزامن
  فيه فخ مشهور اسمه `MissingGreenlet` (بيحصل لو الكود حاول يقرأ علاقة زي `session.messages`
  بشكل خفي بدون `await`). علشان كده ورّثنا `Base` من `AsyncAttrs` اللي بتوفر
  `await obj.awaitable_attrs.messages` بأمان، وفعلنا `passive_deletes=True` علشان
  PostgreSQL ينفذ الحذف بنفسه من غير ما يجبر SQLAlchemy تعمل استعلام خفي يوقع الـ async.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/db/session.py`: بيستورد `Base` علشان ينفذ `Base.metadata.create_all` وقت إقلاع السيرفر.
2) `alembic/` (تحديثات القاعدة في الإنتاج): بيقرأ `Base.metadata` ونظام تسمية القيود (`_NAMING_CONVENTION`) علشان يولّد migrations نظيفة.
3) `app/memory/tiered_memory_manager.py`: بيكتب ويقرأ من `UserProfile` و`ConversationSession` و`ConversationMessage` لتخزين المحادثات والتلخيص التراكمي.
4) `app/api/v1/memory.py`: بيقرأ منه ملخص الجلسة وتاريخ الرسايل بالصفحات (Pagination).
5) طبقات الـ RAG وواتساب وحماية الطوارئ: بتسجل أي تنبيه طبي أو حدث مهم في جدول `AuditLog`.

"""  # وصف شامل لوظيفة الملف وارتباطه بباقي المشروع محفوظ في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف عشان نكتب list[ConversationSession] بدون علامات تنصيص
)

from datetime import datetime  # نوع التاريخ والوقت لأعمدة created_at وupdated_at
from uuid import (
    uuid4,  # توليد معرف فريد عشوائي (UUID) لكل صف جديد بدل أرقام متسلسلة سهل تخمينها (1, 2, 3)
)

from sqlalchemy import (  # أدوات تعريف الأعمدة والقيود والفهارس في SQLAlchemy 2.0
    CheckConstraint,  # قيد فحص على مستوى قاعدة البيانات نفسها يمنع حفظ قيم غير منطقية (زي عدد أدوار سالب)
    DateTime,  # نوع عمود التاريخ والوقت في PostgreSQL
    Float,  # نوع الأرقام العشرية لقياس زمن استجابة الـ RAG بالمللي ثانية
    ForeignKey,  # مفتاح أجنبي يربط جدول بجدول تاني ويحافظ على سلامة البيانات
    Index,  # فهرس مركّب لتسريع الاستعلامات المتكررة بدل فحص الجدول كله من أوله لآخره
    Integer,  # نوع الأرقام الصحيحة لعداد رسائل الجلسة
    MetaData,  # حاوية وصف كل الجداول والقيود؛ بنضبط فيها قواعد التسمية عشان Alembic
    String,  # نص بطول أقصى محدد (VARCHAR) مناسب للمعرفات واللغات والقنوات
    Text,  # نص مفتوح الطول مناسب لمحتوى الرسائل وملخص المحادثة وتفاصيل الرقابة
    func,  # استدعاء دوال قاعدة البيانات نفسها مثل NOW() عشان التوقيت ييجي من ساعة PostgreSQL الموحدة
    text,  # تغليف تعبيرات SQL الثابتة مثل "0" في server_default لتشتغل صح على PostgreSQL وSQLite
)  # نهاية استيراد مكونات الجداول
from sqlalchemy.ext.asyncio import (
    AsyncAttrs,  # إضافة رسمية من SQLAlchemy 2.0 تمنع أخطاء async عند الوصول للعلاقات
)
from sqlalchemy.orm import (  # أدوات ربط كلاسات بايثون بجداول قاعدة البيانات (ORM)
    DeclarativeBase,  # الكلاس الأب الذي يحول أي كلاس يورث منه إلى جدول حقيقي في القاعدة
    Mapped,  # تعريف نوع العمود بطريقة SQLAlchemy 2.0 الحديثة اللي تفهمها أداة mypy أوتوماتيك
    mapped_column,  # تحديد تفاصيل العمود (المفتاح الأساسي، الطول، الفهرس، القيمة الافتراضية)
    relationship,  # تعريف العلاقة البرمجية بين الكلاسات (مثل: العميل له عدة جلسات، والجلسة لها عدة رسائل)
)  # نهاية استيراد أدوات ORM

_NAMING_CONVENTION: dict[str, str] = {  # قواعد تسمية موحدة لكل فهرس وقيد في قاعدة البيانات علشان Alembic يقدر يعدلهم أو يحذفهم بأمان
    "ix": "ix_%(column_0_label)s",  # صيغة اسم أي Index تلقائي
    "uq": "uq_%(table_name)s_%(column_0_name)s",  # صيغة اسم أي قيد تفرد (Unique)
    "ck": "ck_%(table_name)s_%(constraint_name)s",  # صيغة اسم أي قيد فحص (Check)
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",  # صيغة اسم أي مفتاح أجنبي (ForeignKey)
    "pk": "pk_%(table_name)s",  # صيغة اسم المفتاح الأساسي (PrimaryKey)
}  # نهاية قواعد التسمية القياسية


class Base(AsyncAttrs, DeclarativeBase):  # الكلاس الأب لكل الجداول: يجمع دعم async الآمن (AsyncAttrs) مع نظام ORM الحديث
    """Declarative base for all Nahdi RAG database tables."""  # وصف الكلاس الأب

    metadata = MetaData(naming_convention=_NAMING_CONVENTION)  # ربط قواعد التسمية بكل الجداول اللي هتورث من Base


class UserProfile(Base):  # جدول رقم 1: بيانات العميل الدائمة وتفضيلاته (لغة/لهجة) علشان البوت يفتكره بين الجلسات
    """Persistent customer profile keyed by normalized phone number or user identifier."""  # وصف الجدول

    __tablename__ = "user_profiles"  # اسم الجدول الفعلي داخل PostgreSQL

    id: Mapped[str] = mapped_column(  # المفتاح الأساسي الفريد للعميل
        String(36), primary_key=True, default=lambda: str(uuid4())  # UUID طوله 36 حرف يتولد تلقائي لكل عميل جديد
    )  # نهاية عمود id
    phone_number: Mapped[str | None] = mapped_column(  # رقم هاتف العميل الموحد (اختياري لعملاء الويب، وأساسي لواتساب)
        String(32), unique=True, index=True, nullable=True  # unique تمنع تكرار نفس الرقم، وindex تسرّع البحث بالرقم
    )  # نهاية عمود phone_number
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)  # اسم العميل الظاهر في واتساب أو الواجهة إن وُجد
    preferred_language: Mapped[str] = mapped_column(  # اللغة المفضلة للعميل (ar أو en)
        String(16), default="ar", server_default="ar"  # افتراضي "ar" في بايثون وفي قاعدة البيانات نفسها
    )  # نهاية عمود preferred_language
    preferred_dialect: Mapped[str] = mapped_column(  # اللهجة المفضلة (saudi / egyptian / english) لتخصيص أسلوب الرد
        String(16), default="saudi", server_default="saudi"  # افتراضي "saudi" لطبيعة صيدليات النهدي في السعودية
    )  # نهاية عمود preferred_dialect
    created_at: Mapped[datetime] = mapped_column(  # توقيت تسجيل العميل أول مرة
        DateTime(timezone=True), server_default=func.now()  # حفظ التوقيت مع المنطقة الزمنية (UTC) من ساعة PostgreSQL
    )  # نهاية عمود created_at
    updated_at: Mapped[datetime] = mapped_column(  # توقيت آخر تحديث لتفضيلات العميل
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()  # يتحدث تلقائي مع أي تعديل على الصف
    )  # نهاية عمود updated_at

    sessions: Mapped[list[ConversationSession]] = relationship(  # علاقة 1-إلى-متعدد: العميل الواحد ممكن يكون له أكتر من جلسة
        back_populates="user_profile",  # ربطها بالخاصية المقابلة داخل كلاس ConversationSession
        cascade="save-update, merge",  # إزالة delete-orphan علشان نحترم ondelete="SET NULL" وما نمسحش سجل المحادثات لو البروفايل اتحذف
        passive_deletes=True,  # ترك قاعدة البيانات تنفذ SET NULL بنفسها بدون استعلام lazy-load يكسر async
    )  # نهاية علاقة sessions

    def __repr__(self) -> str:  # تمثيل آمن للكائن لو اتطبع في لوج أو خطأ (بيخفي رقم التليفون والاسم حماية لخصوصية العميل)
        return (  # إرجاع المعرف وتفضيل اللهجة فقط بدون أي بيانات شخصية (PII)
            f"UserProfile(id={self.id!r}, lang={self.preferred_language!r}, dialect={self.preferred_dialect!r})"
        )  # نهاية التمثيل الآمن


class ConversationSession(Base):  # جدول رقم 2: كل جلسة محادثة مع ملخصها التراكمي اللي بيولده Groq للذاكرة الطويلة L2
    """Tracks an ongoing session along with its rolling LLM-generated conversation summary."""  # وصف الجدول

    __tablename__ = "conversation_sessions"  # اسم الجدول الفعلي في PostgreSQL
    __table_args__ = (  # فهارس وقيود إضافية على مستوى الجدول كله
        CheckConstraint("turn_count >= 0", name="turn_count_non_negative"),  # منع حفظ عدد رسائل بالسالب
        Index("ix_conv_sessions_profile_updated", "user_profile_id", "updated_at"),  # تسريع جلب أحدث جلسات عميل معين
    )  # نهاية إعدادات الجدول

    id: Mapped[str] = mapped_column(String(128), primary_key=True)  # معرف الجلسة القادم من الويب أو واتساب (session_id)
    user_profile_id: Mapped[str | None] = mapped_column(  # ربط اختياري بجدول العملاء
        String(36),  # نفس طول id في user_profiles
        ForeignKey("user_profiles.id", ondelete="SET NULL"),  # لو العميل اتحذف، الجلسة تفضل موجودة والرابط بس يبقى NULL
        nullable=True,  # مسموح يكون فاضي لجلسات الـ API المجهولة بدون تسجيل
        index=True,  # مهم جداً: PostgreSQL مبتفهرسش الـ ForeignKey تلقائي، فالفهرس ده بيمنع البطء عند البحث أو الحذف
    )  # نهاية عمود user_profile_id
    channel: Mapped[str] = mapped_column(  # القناة اللي جاية منها الجلسة (api / streamlit / whatsapp)
        String(32), default="api", server_default="api", index=True  # مفهرس لتسريع الإحصائيات والفلترة حسب القناة
    )  # نهاية عمود channel
    rolling_summary: Mapped[str] = mapped_column(  # ملخص المحادثة المتراكم (ذاكرة L2) اللي بيتحدث كل عدة رسائل
        Text, default="", server_default=""  # يبدأ نص فاضي لحد ما توصل الجلسة لعتبة التلخيص في config.py
    )  # نهاية عمود rolling_summary
    turn_count: Mapped[int] = mapped_column(  # عدد الرسائل في الجلسة لتحديد متى نطلق التلخيص التلقائي
        Integer, default=0, server_default=text("0")  # يبدأ من صفر في بايثون وقاعدة البيانات
    )  # نهاية عمود turn_count
    last_language: Mapped[str] = mapped_column(  # آخر لغة اتكلم بيها العميل في الجلسة دي
        String(16), default="ar", server_default="ar"  # افتراضي عربي
    )  # نهاية عمود last_language
    last_dialect: Mapped[str] = mapped_column(  # آخر لهجة اتكشفت للعميل علشان الردود تحافظ على نفس الأسلوب
        String(16), default="saudi", server_default="saudi"  # افتراضي سعودي
    )  # نهاية عمود last_dialect
    created_at: Mapped[datetime] = mapped_column(  # توقيت بداية الجلسة
        DateTime(timezone=True), server_default=func.now()  # توقيت UTC من القاعدة
    )  # نهاية عمود created_at
    updated_at: Mapped[datetime] = mapped_column(  # توقيت آخر نشاط أو تلخيص في الجلسة
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()  # يتحدث تلقائي مع كل رسالة جديدة
    )  # نهاية عمود updated_at

    user_profile: Mapped[UserProfile | None] = relationship(back_populates="sessions")  # الوصول لكائن العميل صاحب الجلسة
    messages: Mapped[list[ConversationMessage]] = relationship(  # علاقة 1-إلى-متعدد: كل رسائل الجلسة مرتبة زمنياً
        back_populates="session",  # ربطها بالخاصية المقابلة داخل ConversationMessage
        cascade="all, delete-orphan",  # لو الجلسة اتحذفت، رسائلها تتحذف معاها بالتبعية
        passive_deletes=True,  # السماح لـ PostgreSQL ينفذ ON DELETE CASCADE بسرعة بدون تحميل كل الرسائل في الرام
        order_by="ConversationMessage.created_at",  # ترتيب الرسائل دايماً من الأقدم للأحدث عند قراءتها
    )  # نهاية علاقة messages

    def __repr__(self) -> str:  # تمثيل آمن يخفي نص rolling_summary عشان ما يسربش تفاصيل صحية للعميل في اللوجات
        return (  # عرض المعرف والقناة وعدد الأدوار فقط
            f"ConversationSession(id={self.id!r}, channel={self.channel!r}, turns={self.turn_count})"
        )  # نهاية التمثيل الآمن


class ConversationMessage(Base):  # جدول رقم 3: سجل كل رسالة فردية (سؤال المستخدم أو رد المساعد) للتاريخ والتحليلات
    """Individual user or assistant turn persisted for long-term memory and analytics."""  # وصف الجدول

    __tablename__ = "conversation_messages"  # اسم الجدول الفعلي في PostgreSQL
    __table_args__ = (  # قيود وفهارس مركبة للأداء وسلامة البيانات
        CheckConstraint("role IN ('user', 'assistant', 'system')", name="valid_message_role"),  # حصر الدور في القيم القياسية فقط
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_non_negative"),  # منع تسجيل زمن استجابة سالب
        Index("ix_conv_messages_session_created", "session_id", "created_at"),  # فهرس أساسي لتسريع جلب تاريخ جلسة مرتب بالوقت
    )  # نهاية إعدادات الجدول

    id: Mapped[str] = mapped_column(  # المفتاح الأساسي الفريد لكل رسالة
        String(36), primary_key=True, default=lambda: str(uuid4())  # UUID عشوائي لكل رسالة
    )  # نهاية عمود id
    session_id: Mapped[str] = mapped_column(  # ربط إجباري بالجلسة اللي الرسالة دي جزء منها
        String(128),  # نفس طول id في conversation_sessions
        ForeignKey("conversation_sessions.id", ondelete="CASCADE"),  # حذف الرسالة تلقائي في القاعدة لو الجلسة اتحذفت
        index=True,  # فهرس لتسريع الربط والحذف
    )  # نهاية عمود session_id
    role: Mapped[str] = mapped_column(String(16))  # مين صاحب الرسالة: "user" أو "assistant" أو "system"
    content: Mapped[str] = mapped_column(Text)  # النص الكامل للرسالة (سؤال العميل أو إجابة المساعد)
    detected_language: Mapped[str | None] = mapped_column(String(16), nullable=True)  # اللغة المكتشفة في الرسالة دي تحديداً
    detected_dialect: Mapped[str | None] = mapped_column(String(16), nullable=True)  # اللهجة المكتشفة في الرسالة دي
    rewritten_query: Mapped[str | None] = mapped_column(Text, nullable=True)  # الصيغة المحسّنة للسؤال بعد query rewrite لتحسين البحث
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)  # الزمن اللي أخده النظام للرد بالمللي ثانية (لمراقبة الأداء)
    created_at: Mapped[datetime] = mapped_column(  # لحظة حفظ الرسالة
        DateTime(timezone=True), server_default=func.now()  # توقيت UTC موحد من قاعدة البيانات
    )  # نهاية عمود created_at

    session: Mapped[ConversationSession] = relationship(back_populates="messages")  # الوصول لكائن الجلسة التابعة لها الرسالة

    def __repr__(self) -> str:  # تمثيل آمن يمنع طباعة content (أسئلة الأدوية والأعراض) في اللوجات أو Tracebacks
        return (  # عرض المعرف والجلسة والدور فقط بدون النص الطبي
            f"ConversationMessage(id={self.id!r}, session_id={self.session_id!r}, role={self.role!r})"
        )  # نهاية التمثيل الآمن


class AuditLog(Base):  # جدول رقم 4: سجل الرقابة والامتثال لحفظ أحداث الطوارئ الطبية (997/937) وتفعيل الـ Guardrails وواتساب
    """Compliance audit log for guardrail triggers, medical escalations, and WhatsApp events."""  # وصف الجدول

    __tablename__ = "audit_logs"  # اسم الجدول الفعلي في PostgreSQL
    __table_args__ = (  # فهارس مركبة لتسريع تقارير المراجعة الطبية والأمنية بالوقت
        Index("ix_audit_logs_session_created", "session_id", "created_at"),  # تسريع تتبع كل أحداث جلسة واحدة بالترتيب الزمني
        Index("ix_audit_logs_event_created", "event_type", "created_at"),  # تسريع استخراج كل حالات الطوارئ أو الرفض خلال فترة زمنية
    )  # نهاية إعدادات الجدول

    id: Mapped[str] = mapped_column(  # المفتاح الأساسي الفريد لكل سجل رقابي
        String(36), primary_key=True, default=lambda: str(uuid4())  # UUID عشوائي لكل حدث
    )  # نهاية عمود id
    session_id: Mapped[str] = mapped_column(  # معرف الجلسة بدون ForeignKey عن قصد علشان سجل الرقابة يفضل محفوظ حتى لو الجلسة اتحذفت
        String(128), index=True  # مفهرس لسرعة البحث عن أحداث الجلسة
    )  # نهاية عمود session_id
    channel: Mapped[str] = mapped_column(String(32), index=True)  # القناة اللي حصل فيها الحدث (api / whatsapp / streamlit)
    event_type: Mapped[str] = mapped_column(String(64), index=True)  # نوع الحدث (مثل medical_emergency_escalation أو guardrail_blocked)
    details: Mapped[str] = mapped_column(Text)  # وصف أو JSON مختصر لتفاصيل الحدث للرجوع إليه وقت المراجعة
    created_at: Mapped[datetime] = mapped_column(  # لحظة تسجيل الحدث الرقابي
        DateTime(timezone=True), server_default=func.now()  # توقيت UTC من ساعة قاعدة البيانات لضمان دقة التوثيق
    )  # نهاية عمود created_at

    def __repr__(self) -> str:  # تمثيل آمن يخفي حقل details من الطباعة العشوائية حمايةً للبيانات الحساسة
        return (  # عرض المعرف ونوع الحدث والقناة فقط
            f"AuditLog(id={self.id!r}, event_type={self.event_type!r}, channel={self.channel!r})"
        )  # نهاية التمثيل الآمن
