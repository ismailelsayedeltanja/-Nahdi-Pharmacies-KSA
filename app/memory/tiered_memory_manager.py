"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/memory/tiered_memory_manager.py` ده هو "العقل المدبّر للذاكرة الهرمية"
في المنصة — بيربط بين طبقتين مختلفتين عشان البوت يبقى سريع زي البرق وفي نفس
الوقت ما ينساش تاريخ العميل أبداً:
- الطبقة الأولى L1 (Redis): ذاكرة قصيرة فائقة السرعة (أجزاء من المللي ثانية)
  بتحتفظ بآخر رسايل الجلسة (Sliding Window).
- الطبقة الثانية L2 (PostgreSQL): ذاكرة دائمة بتخزّن بروفايل العميل وتفضيلات
  لهجته، كل رسالة بالتفصيل، والملخص التراكمي طويل المدى (`rolling_summary`)
  اللي بيحدّثه Groq كل عدة أدوار، بالإضافة لسجل الرقابة والأمان (`AuditLog`).

ليه التعديلات دي شغل شركات وبروداكشن؟
1) فك قفل قاعدة البيانات قبل استدعاء Groq (منع اختناق الـ Connection Pool):
   في الكود القديم كان التلخيص التراكمي (`summarizer_fn`) بيتنادى وسط نفس معاملة
   PostgreSQL قبل `commit()`، وده بيحجز اتصال الـ DB وصفوف الجلسة لـ 10-20 ثانية!
   دلوقتي بنعمل `commit()` للرسايل فوراً أولاً، وبعدها نحدّث Redis L1، وبعدها
   بس ننفّذ التلخيص خارج قفل الكتابة بمهلة أمان 25 ثانية ثم نحدّث عمود الملخص
   بأمر `UPDATE` سريع ومنفصل.
2) حماية كاملة من السباقات المتزامنة (Concurrent Upsert Race Conditions):
   لو عميل واتساب بعت رسالتين ورا بعض في نفس الثانية، الاتنين كانوا بيحاولوا
   ينشئوا نفس `UserProfile` أو `ConversationSession` فيضرب `IntegrityError`!
   عزلنا الإنشاء جوه `SAVEPOINT` (`db.begin_nested()`) يرجّع نقطة الحفظ بس
   ويعيد قراءة الصف الفائز بأمان بدون إسقاط المعاملة.
3) إغلاق ثغرة ربط العملاء برقم هاتف فارغ + حماية من بيانات Redis التالفة:
   - لو `normalize_phone_number` رجّعت نص فاضي (رقم غير صالح)، ممنوع البحث عن
     أو إنشاء `UserProfile` بـ `phone_number=""` عشان عملاء مختلفين ميترابطوش ببعض.
   - لو عنصر واحد في Redis تالف، بنعزله بـ `ValidationError` ونسقط تلقائياً
     لـ PostgreSQL L2 بدون ما يقع الطلب، وبنغذي التلخيص من L2 لو Redis فاضي.
4) التوافق الصارم مع قيود القاعدة وخصوصية المرضى (PHI/PII):
   - فحص وتنظيف كل المدخلات (`session_id`, `channel`, `latency_ms >= 0`, `details`)
     لمنع كسر قيود `CheckConstraint` أو أطوال الأعمدة في `models.py`.
   - منع طباعة `session_id` الخام أو أرقام الهواتف أو تفاصيل `AuditLog` في اللوجات
     واستبدالها ببصمة مشفرة قصيرة (`hash_sensitive_identifier`).
   - في `clear_session_memory` بنمسح `ConversationMessage` ثم `ConversationSession`
     بصراحة علشان الحذف يكون مضمون 100% في PostgreSQL وحتى في SQLite للاختبارات.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/dependencies.py`: بينشئ نسخة واحدة من `TieredMemoryManager` ويمررلها `RedisMemoryClient`.
2) `app/api/v1/memory.py`: بينادي `load_tiered_conversation_memory` و`clear_session_memory`.
3) `app/rag/pipeline.py`: بيقرأ منه السياق قبل البحث، ويحفظ فيه كل محادثة، ويسجل أحداث الطوارئ والـ Guardrails عبر `record_audit_event`.
4) `app/memory/redis_client.py` و`app/db/models.py` و`app/schemas/memory.py`: الطبقتان الفعليتان ونماذج التحقق.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لفرض مهلة زمنية (wait_for) على استدعاء التلخيص عبر Groq لمنع تعليق المعالجة
import math  # للتحقق من أن latency_ms رقم محدود وسليم (ليست NaN أو Infinity) قبل حفظه في PostgreSQL
import re  # لتنظيف النصوص والمعرفات من محارف التحكم والـ Null Bytes قبل الكتابة في قاعدة البيانات
from collections.abc import (  # تعريف نوع دالة التلخيص غير المتزامنة (SummarizerFn)
    Awaitable,
    Callable,
)
from datetime import (  # توقيت UTC الموحّد المتوافق مع بايثون 3.11+ وأعمدة DateTime(timezone=True)
    UTC,
    datetime,
)

from pydantic import ValidationError  # لعزل أي عنصر تالف داخل كاش Redis بدون إسقاط قراءة الذاكرة
from sqlalchemy import (  # أوامر ORM القياسية للبحث والحذف وتحديث عمود الملخص بذرية
    delete,
    select,
    update,
)
from sqlalchemy.exc import (
    IntegrityError,  # لالتقاط سباق الإنشاء المتزامن (UniqueViolation) ومعالجته عبر Savepoint
)
from sqlalchemy.ext.asyncio import (
    AsyncSession,  # نوع جلسة PostgreSQL غير المتزامنة المحقونة في كل طلب
)

from app.core.config import get_settings  # جلب إعدادات حجم نافذة L1 وعتبة إطلاق التلخيص التراكمي
from app.core.logging import get_logger  # المسجّل المنظّم (JSON + request_id + فلتر إخفاء الأسرار)
from app.core.security import (  # تجهيل المعرفات للوج وتوحيد أرقام E.164
    hash_sensitive_identifier,
    normalize_phone_number,
)
from app.db.models import (  # الجداول الأربعة في PostgreSQL
    AuditLog,
    ConversationMessage,
    ConversationSession,
    UserProfile,
)
from app.memory.redis_client import RedisMemoryClient  # عميل الطبقة الأولى L1 السريعة في Redis
from app.schemas.memory import (  # نماذج Pydantic للتحقق والتسلسل
    ConversationTurnSchema,
    SessionMemoryResponse,
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.memory.tiered_memory_manager)

SummarizerFn = Callable[[str, list[dict[str, str]]], Awaitable[str]]  # عقد دالة التلخيص: تستقبل (الملخص القديم، آخر الرسائل) وترجّع الملخص الجديد

_SUMMARIZER_TIMEOUT_SECONDS = 25.0  # مهلة قصوى لاستدعاء نموذج التلخيص علشان تأخير Groq ميعلّقش حفظ المحادثة
_MAX_WINDOW_SIZE = 100  # سقف أمان لعدد رسايل النافذة القصيرة لمنع تحميل آلاف الصفوف في الرام
_MAX_MESSAGE_CHARS = 32_000  # سقف طول آمن لمحتوى الرسالة الواحدة متطابق مع schemas/memory.py
_MAX_SUMMARY_CHARS = 32_000  # سقف طول آمن للملخص التراكمي المخزن في PostgreSQL
_MAX_AUDIT_DETAILS_CHARS = 16_000  # سقف طول لتفاصيل سجل الرقابة لحماية مساحة جدول AuditLog
_ALL_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")  # حذف كل محارف التحكم والأسطر الجديدة من المعرفات والأكواد القصيرة
_UNSAFE_TEXT_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم الخطرة مع إبقاء السطور الجديدة


def _clean_identifier(value: str, *, max_length: int, default: str = "") -> str:  # تنظيف المعرفات القصيرة وتحديد طولها لمطابقة أعمدة DB
    """Strip control characters and bound length for database identifier/code columns."""  # وصف الدالة
    cleaned = _ALL_CONTROL_CHARS.sub("", value).strip()  # إزالة محارف التحكم والمسافات الطرفية
    return (cleaned or default)[:max_length]  # استخدام القيمة الافتراضية لو فاضية ثم القص لحد العمود


def _clean_text(value: str, *, max_length: int) -> str:  # تنظيف النصوص الطويلة (رسائل/ملخص/تفاصيل) مع الحفاظ على تنسيق الفقرات
    """Strip unsafe control bytes while preserving newlines and enforcing a length ceiling."""  # وصف الدالة
    return _UNSAFE_TEXT_CHARS.sub("", value).strip()[:max_length]  # إزالة البايتات الخطرة والقص للسقف الآمن


def _sanitize_latency(latency_ms: float | None) -> float | None:  # ضمان توافق زمن الاستجابة مع قيد CheckConstraint (غير سالب ولا NaN)
    """Return a non-negative finite latency value or None for database safety."""  # وصف الدالة
    if latency_ms is None:  # لو الزمن مش مبعوت
        return None  # يُحفظ NULL في القاعدة
    try:  # تحويل آمن لرقم عشري والتحقق من محدوديته
        numeric = float(latency_ms)  # تحويل القيمة لـ float
    except (TypeError, ValueError):  # لو القيمة غير رقمية
        return None  # تجاهلها بأمان بدل كسر الحفظ
    if not math.isfinite(numeric):  # رفض NaN وInfinity
        return None  # حفظ NULL بأمان
    return max(0.0, numeric)  # ضمان عدم حفظ أي قيمة سالبة تكسر CheckConstraint في models.py


class TieredMemoryManager:  # المدير المركزي للذاكرة الهرمية (L1 Redis + L2 PostgreSQL + التلخيص التراكمي + سجل الرقابة)
    """Manages short-term sliding window (Redis) and long-term persistent memory (PostgreSQL).

    Features:
    - Sub-millisecond L1 context retrieval from Redis with automatic PostgreSQL fallback.
    - Persistent user dialect & language preference tracking per WhatsApp number / session.
    - Automatic rolling conversation summarization outside DB write locks when due.
    - Concurrency-safe upserts and compliance audit logging without PII log leaks.
    """  # وصف قدرات المدير

    def __init__(self, redis_client: RedisMemoryClient) -> None:  # حقن عميل Redis وقراءة إعدادات الذاكرة الموحدة
        self._redis = redis_client  # عميل الطبقة السريعة L1
        self._settings = get_settings()  # إعدادات النافذة القصيرة وعتبة التلخيص

    @property  # خاصية مساعدة ترجّع حجم النافذة القصيرة مضموناً بين 1 و100
    def _window_size(self) -> int:  # حماية ضد أي قيمة إعدادات غير منطقية
        return max(1, min(int(self._settings.memory_short_term_window), _MAX_WINDOW_SIZE))  # حد أدنى 1 وأقصى 100

    async def _fetch_l2_recent_turns(  # قراءة أحدث N رسالة من PostgreSQL L2 بترتيب زمني تصاعدي سليم
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة قاعدة البيانات
        session_id: str,  # معرف الجلسة المنضّف
        limit: int,  # عدد الرسائل المطلوبة
    ) -> list[ConversationTurnSchema]:  # ترجّع قائمة نماذج محققة جاهزة للعرض أو حقن الـ RAG
        """Fetch and validate the most recent turns for a session from PostgreSQL L2."""  # وصف الدالة
        stmt = (  # استعلام مفهرس يستخدم الفهرس المركّب ix_conv_messages_session_created لسرعة عالية
            select(ConversationMessage)  # اختيار صفوف الرسائل
            .where(ConversationMessage.session_id == session_id)  # حصر الاستعلام في الجلسة المطلوبة فقط
            .order_by(ConversationMessage.created_at.desc())  # الأحدث أولاً لأخذ آخر نافذة
            .limit(limit)  # تقييد العدد بحجم النافذة القصيرة
        )  # نهاية بناء الاستعلام
        result = await db.execute(stmt)  # تنفيذ الاستعلام غير المتزامن على PostgreSQL
        rows = list(reversed(result.scalars().all()))  # عكس الترتيب ليصبح من الأقدم للأحدث كما يتوقع LLM والواجهة
        session_hash = hash_sensitive_identifier(session_id)  # بصمة آمنة للوج لو صادفنا صفاً شاذاً
        validated_turns: list[ConversationTurnSchema] = []  # تجميع الرسائل السليمة فقط
        for row in rows:  # تحويل وتحقق كل صف من قاعدة البيانات عبر Pydantic v2
            try:  # عزل أي صف قديم بدور غير قياسي علشان ميوقعش الجلسة كلها
                validated_turns.append(  # إضافة النموذج الموثّق
                    ConversationTurnSchema.model_validate(  # صيغة Pydantic v2 المتوافقة تماماً مع mypy
                        {
                            "role": row.role,  # صاحب الرسالة (user / assistant / system)
                            "content": row.content,  # نص الرسالة
                            "detected_language": row.detected_language,  # اللغة المكتشفة
                            "detected_dialect": row.detected_dialect,  # اللهجة المكتشفة
                            "created_at": row.created_at or datetime.now(UTC),  # توقيت الرسالة الموحّد UTC
                        }
                    )
                )  # نهاية الإضافة
            except ValidationError:  # تسجيل تخطي الصف المعطوب بدون طباعة محتواه الطبي
                logger.warning("l2_turn_validation_skipped", session_hash=session_hash, message_id=row.id)  # تحذير آمن
        return validated_turns  # إرجاع القائمة الموثّقة

    async def _get_or_create_user_profile(  # جلب أو إنشاء بروفايل العميل بأمان ضد سباق الطلبات المتزامنة (Savepoint)
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة قاعدة البيانات
        normalized_phone: str,  # رقم هاتف موحّد بصيغة E.164 (مضمون غير فاضي)
        detected_language: str,  # أحدث لغة للعميل
        detected_dialect: str,  # أحدث لهجة للعميل
    ) -> str:  # يرجّع معرف البروفايل (profile.id)
        """Upsert UserProfile by normalized E.164 phone safely under concurrent requests."""  # وصف الدالة
        stmt = select(UserProfile).where(UserProfile.phone_number == normalized_phone)  # البحث بالفهرس الفريد لرقم الهاتف
        profile = (await db.execute(stmt)).scalar_one_or_none()  # محاولة جلب البروفايل الموجود
        if profile is None:  # لو العميل بيكلمنا لأول مرة
            new_profile = UserProfile(  # تجهيز كائن بروفايل جديد
                phone_number=normalized_phone,  # الرقم الموحّد
                preferred_language=detected_language,  # حفظ لغته المكتشفة
                preferred_dialect=detected_dialect,  # حفظ لهجته المكتشفة
            )  # نهاية بناء الكائن
            if isinstance(db, AsyncSession):  # استخدام Savepoint حقيقي في PostgreSQL/SQLite لامتصاص أي سباق متزامن بدون إسقاط المعاملة
                try:  # محاولة الإدراج داخل نقطة حفظ فرعية
                    async with db.begin_nested():  # فتح SAVEPOINT معزول
                        db.add(new_profile)  # إضافة الصف الجديد
                        await db.flush()  # تنفيذ الإدراج فوراً لاكتشاف أي تعارض Unique مبكراً
                    return new_profile.id  # نجح الإدراج؛ إرجاع المعرف الجديد
                except IntegrityError:  # لو طلب متزامن تاني سبقنا وأنشأ نفس الرقم في نفس اللحظة
                    profile = (await db.execute(stmt)).scalar_one()  # إعادة قراءة الصف اللي أنشأه الطلب المنافس بأمان
            else:  # مسار مبسّط لدعم اختبارات الوحدة التي تمرّر AsyncMock بدل جلسة SQLAlchemy حقيقية
                db.add(new_profile)  # إضافة الصف
                await db.flush()  # مزامنة الجلسة
                return new_profile.id  # إرجاع المعرف
        profile.preferred_language = detected_language  # تحديث اللغة المفضلة للعميل لآخر اختيار له
        profile.preferred_dialect = detected_dialect  # تحديث اللهجة المفضلة للعميل
        return profile.id  # إرجاع معرف البروفايل القائم

    async def _get_or_create_session(  # جلب أو إنشاء جلسة المحادثة بأمان ضد السباق المتزامن (Savepoint)
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة قاعدة البيانات
        *,  # إجبار التمرير بالاسم لوضوح الاستدعاء
        session_id: str,  # معرف الجلسة المنضّف
        profile_id: str | None,  # معرف بروفايل العميل إن وُجد
        channel: str,  # القناة (api / streamlit / whatsapp)
        detected_language: str,  # اللغة المكتشفة
        detected_dialect: str,  # اللهجة المكتشفة
    ) -> ConversationSession:  # يرجّع كائن الجلسة المرتبط بالمعاملة الحالية
        """Fetch or create a ConversationSession safely under concurrent requests."""  # وصف الدالة
        session_obj = await db.get(ConversationSession, session_id)  # بحث فوري بالمفتاح الأساسي
        if session_obj is not None:  # لو الجلسة موجودة بالفعل
            return session_obj  # إرجاعها مباشرة
        new_session = ConversationSession(  # تجهيز جلسة جديدة
            id=session_id,  # معرف الجلسة
            user_profile_id=profile_id,  # ربطها ببروفايل العميل إن وُجد
            channel=channel,  # القناة
            turn_count=0,  # عداد يبدأ من صفر
            last_language=detected_language,  # اللغة الابتدائية
            last_dialect=detected_dialect,  # اللهجة الابتدائية
        )  # نهاية بناء الجلسة
        if isinstance(db, AsyncSession):  # حماية الإنشاء بـ SAVEPOINT ضد رسالتين متزامنتين على نفس الجلسة
            try:  # محاولة الإدراج المعزول
                async with db.begin_nested():  # فتح SAVEPOINT
                    db.add(new_session)  # إضافة الجلسة
                    await db.flush()  # مزامنة الإدراج مبكراً
                return new_session  # نجح الإنشاء
            except IntegrityError:  # لو طلب موازٍ أنشأ نفس الجلسة قبلنا بمللي ثانية
                existing = await db.get(ConversationSession, session_id)  # إعادة جلب الجلسة الفائزة
                if existing is not None:  # تأكيد لـ mypy ولسلامة التشغيل
                    return existing  # إرجاع الجلسة القائمة
                raise  # إعادة رفع الخطأ فقط لو كان السبب قيداً آخر غير متوقع
        db.add(new_session)  # مسار الاختبارات مع AsyncMock
        await db.flush()  # مزامنة الجلسة
        return new_session  # إرجاع الجلسة الجديدة

    async def load_tiered_conversation_memory(  # تحميل ذاكرة الجلسة الكاملة (L1 السريع أولاً مع سقوط تلقائي وتغذية من L2)
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL
        session_id: str,  # معرف الجلسة المطلوبة
    ) -> SessionMemoryResponse:  # ترجع تقرير الذاكرة الكامل والموثّق
        """Load rolling summary, user preferences, and recent sliding-window turns."""  # وصف الدالة
        clean_session_id = _clean_identifier(session_id, max_length=128)  # تنظيف المعرف ومطابقته لطول عمود DB
        if not clean_session_id:  # حماية دفاعية لو وصل معرف فاضي
            return SessionMemoryResponse(session_id="unknown")  # إرجاع ذاكرة فارغة آمنة

        session_hash = hash_sensitive_identifier(clean_session_id)  # بصمة مشفرة آمنة للوجات بدون PII
        session_obj = await db.get(ConversationSession, clean_session_id)  # قراءة بيانات الجلسة وملخصها من PostgreSQL L2
        rolling_summary = session_obj.rolling_summary if session_obj else ""  # الملخص التراكمي
        total_turns = max(0, session_obj.turn_count) if session_obj else 0  # إجمالي عدد الأدوار
        preferred_language = session_obj.last_language if session_obj else None  # آخر لغة في الجلسة
        preferred_dialect = session_obj.last_dialect if session_obj else None  # آخر لهجة في الجلسة
        user_phone: str | None = None  # رقم الهاتف لو مرتبط ببروفايل عميل

        if session_obj and session_obj.user_profile_id:  # لو الجلسة مربوطة ببروفايل عميل دائم (مثل واتساب)
            profile = await db.get(UserProfile, session_obj.user_profile_id)  # جلب تفضيلات العميل الدائمة
            if profile:  # أولوية تفضيلات البروفايل الدائم على الجلسة الفردية
                user_phone = profile.phone_number  # الرقم الموحّد
                preferred_language = profile.preferred_language  # لغته المفضلة
                preferred_dialect = profile.preferred_dialect  # لهجته المفضلة

        # 1. محاولة القراءة من الطبقة الأولى السريعة L1 (Redis) أولاً مع عزل أي عنصر تالف
        l1_turns = await self._redis.get_short_term_turns(clean_session_id)  # قراءة النافذة القصيرة من Redis
        recent_turns: list[ConversationTurnSchema] = []  # تجميع الرسائل السليمة
        if l1_turns:  # لو الكاش فيه رسايل
            for raw_turn in l1_turns:  # التحقق من كل رسالة على حدة لمنع سطر معطوب واحد من إسقاط الطلب كله
                try:  # فحص النموذج عبر Pydantic v2
                    recent_turns.append(ConversationTurnSchema.model_validate(raw_turn))  # إضافة الرسالة الموثّقة
                except ValidationError:  # لو لقينا عنصر غير صالح في Redis نعدّيه ونسجل تحذير
                    logger.warning("l1_turn_validation_skipped", session_hash=session_hash)  # تحذير آمن بدون PII

        # 2. لو Redis فاضي أو كل عناصره تالفة: السقوط التلقائي لـ PostgreSQL L2 وإعادة تسخين (Hydrate) كاش Redis
        if not recent_turns and session_obj is not None:  # لا نرهق DB باستعلام رسائل لو الجلسة نفسها غير موجودة أصلاً
            window = self._window_size  # حجم النافذة القصيرة المحمي
            recent_turns = await self._fetch_l2_recent_turns(db, clean_session_id, limit=window)  # قراءة أحدث الرسائل من PostgreSQL
            for turn in recent_turns:  # إعادة تعبئة Redis L1 علشان الطلبات الجاية تبقى فائقة السرعة
                await self._redis.append_short_term_turn(  # دفع كل رسالة لنافذة Redis
                    clean_session_id,  # معرف الجلسة
                    turn.model_dump(mode="json"),  # تسلسل JSON قياسي بالتوقيت UTC
                    window,  # حجم النافذة
                )  # نهاية تغذية الكاش

        return SessionMemoryResponse(  # تجميع وإرجاع مشهد الذاكرة الكامل والموثّق
            session_id=clean_session_id,  # معرف الجلسة
            user_phone=user_phone,  # رقم الهاتف (إن وُجد)
            preferred_language=preferred_language,  # اللغة المفضلة
            preferred_dialect=preferred_dialect,  # اللهجة المفضلة
            rolling_summary=rolling_summary,  # الملخص التراكمي من L2
            total_turns=total_turns,  # إجمالي الأدوار
            recent_turns=recent_turns,  # أحدث رسايل المحادثة
        )  # نهاية الرد

    async def save_turn_and_update_summary(  # حفظ دور المستخدم والمساعد في L2 ثم L1 ثم تحديث الملخص التراكمي خارج قفل DB
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL
        *,  # معاملات مسماة لمنع أي لخبطة في ترتيب النصوص
        session_id: str,  # معرف الجلسة
        channel: str,  # القناة (api / streamlit / whatsapp)
        user_message: str,  # سؤال العميل
        assistant_message: str,  # إجابة المساعد
        detected_language: str,  # اللغة المكتشفة
        detected_dialect: str,  # اللهجة المكتشفة
        rewritten_query: str | None = None,  # صياغة السؤال المحسنة للبحث (اختياري)
        latency_ms: float | None = None,  # زمن استجابة الـ RAG بالمللي ثانية (اختياري)
        user_phone: str | None = None,  # رقم هاتف العميل لربط بروفايل دائم (اختياري)
        summarizer_fn: SummarizerFn | None = None,  # دالة التلخيص عبر Groq (اختياري)
    ) -> None:  # لا ترجع قيمة وتضمن نظافة المعاملة عند أي خطأ
        """Persist user & assistant turns in PostgreSQL + Redis, then update rolling summary outside DB locks."""  # وصف الدالة
        clean_session_id = _clean_identifier(session_id, max_length=128)  # تنظيف معرف الجلسة
        if not clean_session_id:  # حماية ضد حفظ محادثة بدون معرف جلسة صالح
            logger.warning("save_turn_skipped_empty_session_id")  # تسجيل التحذير
            return  # خروج آمن

        session_hash = hash_sensitive_identifier(clean_session_id)  # بصمة مشفرة آمنة للوجات بدون تسريب PII
        clean_channel = _clean_identifier(channel, max_length=32, default="api").lower()  # تنظيف وتوحيد القناة
        clean_language = _clean_identifier(detected_language, max_length=16, default="ar").lower()  # تنظيف وتوحيد اللغة
        clean_dialect = _clean_identifier(detected_dialect, max_length=16, default="saudi").lower()  # تنظيف وتوحيد اللهجة
        clean_user_msg = _clean_text(user_message, max_length=_MAX_MESSAGE_CHARS)  # تنظيف سؤال العميل
        clean_assistant_msg = _clean_text(assistant_message, max_length=_MAX_MESSAGE_CHARS)  # تنظيف إجابة المساعد
        clean_rewritten = (  # تنظيف صياغة البحث إن وُجدت
            _clean_text(rewritten_query, max_length=_MAX_MESSAGE_CHARS) if rewritten_query else None
        )  # نهاية تنظيف rewritten_query
        safe_latency = _sanitize_latency(latency_ms)  # ضمان رقم موجب محدود أو None لمطابقة قيود DB
        now = datetime.now(UTC)  # توقيت موحد بتوقيت UTC لحفظه في Redis وPostgreSQL

        # المرحلة 1: معاملة PostgreSQL سريعة ونظيفة (بدون انتظار أي مكالمة شبكة خارجية لـ Groq وسط القفل!)
        try:  # ضمان Rollback نظيف لو فشل الحفظ في قاعدة البيانات
            profile_id: str | None = None  # معرف بروفايل العميل إن توفر رقم هاتف صالح
            if user_phone:  # توحيد رقم الهاتف والتأكد إنه غير فاضي قبل لمس جدول UserProfile
                normalized = normalize_phone_number(user_phone)  # تحويله لصيغة E.164 الآمنة
                if normalized:  # مهم جداً: عدم البحث أو الإنشاء برقم فاضي حتى لا تتداخل حسابات العملاء
                    profile_id = await self._get_or_create_user_profile(  # جلب أو إنشاء البروفايل بأمان ضد التزامن
                        db, normalized, clean_language, clean_dialect  # المعاملات المنضّفة
                    )  # استلام معرف البروفايل

            session_obj = await self._get_or_create_session(  # جلب أو إنشاء الجلسة بأمان ضد التزامن
                db,  # جلسة DB
                session_id=clean_session_id,  # معرف الجلسة
                profile_id=profile_id,  # معرف البروفايل
                channel=clean_channel,  # القناة
                detected_language=clean_language,  # اللغة
                detected_dialect=clean_dialect,  # اللهجة
            )  # استلام كائن الجلسة

            previous_turns = max(0, session_obj.turn_count)  # حفظ العداد القديم قبل الزيادة لحساب عبور عتبة التلخيص بدقة
            new_turn_count = previous_turns + 2  # زيادة العداد بدورين (سؤال العميل + رد المساعد)
            existing_summary = session_obj.rolling_summary or ""  # قراءة الملخص الحالي قبل الـ commit

            session_obj.turn_count = new_turn_count  # تحديث عداد الجلسة
            session_obj.last_language = clean_language  # تحديث آخر لغة
            session_obj.last_dialect = clean_dialect  # تحديث آخر لهجة
            if profile_id and not session_obj.user_profile_id:  # ربط الجلسة بالبروفايل لو لم تكن مربوطة بعد
                session_obj.user_profile_id = profile_id  # حفظ الرابط

            user_row = ConversationMessage(  # صف رسالة العميل الدائم في L2
                session_id=clean_session_id,  # معرف الجلسة
                role="user",  # دور المستخدم
                content=clean_user_msg,  # محتوى السؤال المنضّف
                detected_language=clean_language,  # اللغة
                detected_dialect=clean_dialect,  # اللهجة
                rewritten_query=clean_rewritten,  # صياغة البحث المحسنة
            )  # نهاية صف العميل
            assistant_row = ConversationMessage(  # صف رد المساعد الدائم في L2
                session_id=clean_session_id,  # معرف الجلسة
                role="assistant",  # دور المساعد
                content=clean_assistant_msg,  # محتوى الرد المنضّف
                detected_language=clean_language,  # اللغة
                detected_dialect=clean_dialect,  # اللهجة
                latency_ms=safe_latency,  # زمن الاستجابة المحقق
            )  # نهاية صف المساعد
            db.add_all([user_row, assistant_row])  # إضافة الرسالتين معاً في نفس المعاملة
            await db.commit()  # اعتماد الحفظ وتحرير أقفال واتصال PostgreSQL فوراً قبل أي استدعاء شبكة خارجي
        except Exception:  # في حال فشل الكتابة في PostgreSQL نرجّع المعاملة نظيفة ونعيد رفع الخطأ
            await db.rollback()  # منع بقاء جلسة SQLAlchemy في حالة معطوبة
            raise  # إبلاغ الطبقة الأعلى بفشل الحفظ

        # المرحلة 2: تحديث نافذة الذاكرة السريعة L1 (Redis) فوراً لتصبح جاهزة لأي رسالة فورية تالية
        window = self._window_size  # حجم النافذة القصيرة المحمي
        await self._redis.append_short_term_turn(  # دفع رسالة العميل لـ Redis
            clean_session_id,  # معرف الجلسة
            {
                "role": "user",  # الدور
                "content": clean_user_msg,  # المحتوى
                "detected_language": clean_language,  # اللغة
                "detected_dialect": clean_dialect,  # اللهجة
                "created_at": now.isoformat(),  # التوقيت بصيغة ISO-8601 UTC
            },
            window,  # حجم النافذة
        )  # نهاية دفع رسالة العميل
        await self._redis.append_short_term_turn(  # دفع رد المساعد لـ Redis
            clean_session_id,  # معرف الجلسة
            {
                "role": "assistant",  # الدور
                "content": clean_assistant_msg,  # المحتوى
                "detected_language": clean_language,  # اللغة
                "detected_dialect": clean_dialect,  # اللهجة
                "created_at": now.isoformat(),  # التوقيت بصيغة ISO-8601 UTC
            },
            window,  # حجم النافذة
        )  # نهاية دفع رد المساعد

        # المرحلة 3: إطلاق التلخيص التراكمي خارج قفل DB كلما عبر العداد مضاعفاً جديداً لعتبة التلخيص (يعمل مع الأعداد الزوجية والفردية)
        trigger_turns = max(2, int(self._settings.memory_summary_trigger_turns))  # ضمان عتبة تلخيص لا تقل عن 2 لتفادي القسمة على صفر
        crossed_threshold = (previous_turns // trigger_turns) < (new_turn_count // trigger_turns)  # كشف دقيق لعبور عتبة التلخيص
        if summarizer_fn is not None and crossed_threshold:  # تشغيل التلخيص فقط عند توفير الدالة وعبور العتبة
            await self._refresh_rolling_summary(  # تنفيذ التلخيص بمهلة أمان وتحديث عمود الملخص في معاملة قصيرة منفصلة
                db=db,  # جلسة DB
                session_id=clean_session_id,  # معرف الجلسة
                session_hash=session_hash,  # البصمة الآمنة للوج
                existing_summary=existing_summary,  # الملخص السابق لدمجه مع الجديد
                fallback_pair=(clean_user_msg, clean_assistant_msg),  # احتياطي أخير لو تعذر جلب النافذة
                summarizer_fn=summarizer_fn,  # دالة Groq للتلخيص
            )  # نهاية تحديث الملخص التراكمي

    async def _refresh_rolling_summary(  # دالة معزولة لتشغيل تلخيص Groq بمهلة 25 ثانية وتحديث عمود rolling_summary بأمان
        self,  # النسخة الحالية
        *,  # إجبار التمرير بالاسم
        db: AsyncSession,  # جلسة PostgreSQL
        session_id: str,  # معرف الجلسة
        session_hash: str,  # بصمة الجلسة للوجات
        existing_summary: str,  # الملخص التراكمي السابق
        fallback_pair: tuple[str, str],  # (سؤال العميل، رد المساعد) كاحتياطي لو Redis وL2 فاضيين
        summarizer_fn: SummarizerFn,  # دالة التلخيص عبر LLM
    ) -> None:  # لا ترمي أخطاء للعميل لأن المحادثة نفسها تم حفظها بنجاح بالفعل
        """Generate an updated rolling summary with a bounded timeout and persist it cleanly."""  # وصف الدالة
        try:  # عزل أي خطأ في التلخيص علشان ميأثرش على رد العميل المحفوظ أصلاً
            recent_l1 = await self._redis.get_short_term_turns(session_id)  # قراءة أحدث الرسائل (متضمنة آخر دورين اتضافوا في المرحلة 2)
            recent_pairs = [  # استخراج أزواج صالحة فقط بدون خطر KeyError لو عنصر في Redis ناقص
                {"role": str(t["role"]), "content": str(t["content"])}  # شكل الإدخال القياسي لدالة التلخيص
                for t in recent_l1  # المرور على رسايل L1
                if isinstance(t, dict) and t.get("role") and t.get("content")  # تخطي أي عنصر ناقص أو تالف
            ]  # نهاية استخراج رسايل L1
            if not recent_pairs:  # لو Redis كان واقع وقت الحفظ، نسحب آخر الرسائل من PostgreSQL L2 علشان التلخيص يفضل دقيق
                l2_turns = await self._fetch_l2_recent_turns(db, session_id, limit=self._window_size)  # قراءة من L2
                recent_pairs = [{"role": t.role, "content": t.content} for t in l2_turns]  # تحويلها لصيغة التلخيص
            if not recent_pairs:  # احتياطي أخير يضمن وجود آخر دور على الأقل للتلخيص
                recent_pairs = [  # استخدام آخر سؤال وإجابة
                    {"role": "user", "content": fallback_pair[0]},  # سؤال العميل
                    {"role": "assistant", "content": fallback_pair[1]},  # رد المساعد
                ]  # نهاية الاحتياطي

            raw_summary = await asyncio.wait_for(  # استدعاء دالة التلخيص بمهلة 25 ثانية خارج أي قفل DB
                summarizer_fn(existing_summary, recent_pairs),  # تمرير الملخص القديم وآخر الرسائل لـ Groq
                timeout=_SUMMARIZER_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام الملخص الجديد
            cleaned_summary = _clean_text(raw_summary, max_length=_MAX_SUMMARY_CHARS) if raw_summary else ""  # تنظيف وتحديد سقف الملخص
            if not cleaned_summary:  # لو النموذج رجّع نصاً فارغاً نحتفظ بالملخص القديم ولا نمسحه
                return  # خروج آمن

            await db.execute(  # تحديث ذري وسريع لعمود rolling_summary فقط في معاملة قصيرة منفصلة
                update(ConversationSession)  # الجدول المستهدف
                .where(ConversationSession.id == session_id)  # الجلسة المحددة
                .values(rolling_summary=cleaned_summary)  # حفظ الملخص الجديد المنضّف
            )  # نهاية أمر التحديث
            await db.commit()  # اعتماد تحديث الملخص فوراً
            logger.info(  # تسجيل نجاح تحديث الملخص ببصمة مشفرة وبدون طباعة النص الطبي
                "rolling_memory_summary_updated",  # اسم الحدث
                session_hash=session_hash,  # بصمة الجلسة
                summary_chars=len(cleaned_summary),  # طول الملخص للمراقبة فقط
            )  # نهاية التسجيل
        except TimeoutError:  # لو Groq اتأخر عن 25 ثانية في التلخيص
            logger.warning("rolling_summary_timeout", session_hash=session_hash, timeout_seconds=_SUMMARIZER_TIMEOUT_SECONDS)  # تحذير آمن
        except Exception as exc:  # أي خطأ آخر في التلخيص أو تحديث العمود
            try:  # ضمان نظافة جلسة DB لو فشل التحديث بعد استدعاء التلخيص
                await db.rollback()  # التراجع عن تحديث الملخص فقط
            except Exception as rollback_exc:
                logger.debug("db_rollback_failed", error_type=rollback_exc.__class__.__name__)
            logger.warning(  # تسجيل الفشل ببصمة آمنة بدون إسقاط الطلب
                "rolling_summary_failed",  # اسم الحدث
                session_hash=session_hash,  # بصمة الجلسة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل (مؤمنة بفلتر logging.py)
            )  # نهاية التسجيل

    async def clear_session_memory(self, db: AsyncSession, session_id: str) -> None:  # مسح كامل لذاكرة الجلسة من PostgreSQL وRedis
        """Delete a session's messages and summary from both PostgreSQL and Redis."""  # وصف الدالة
        clean_session_id = _clean_identifier(session_id, max_length=128)  # تنظيف معرف الجلسة
        if not clean_session_id:  # لا حاجة لأي عملية لو المعرف فاضي
            return  # خروج آمن
        session_hash = hash_sensitive_identifier(clean_session_id)  # بصمة مشفرة للوجات
        try:  # حذف الرسائل ثم الجلسة في معاملة واحدة (يضمن الحذف حتى في SQLite لو PRAGMA foreign_keys مقفولة)
            await db.execute(delete(ConversationMessage).where(ConversationMessage.session_id == clean_session_id))  # مسح كل رسايل الجلسة
            await db.execute(delete(ConversationSession).where(ConversationSession.id == clean_session_id))  # مسح سجل الجلسة وملخصها
            await db.commit()  # اعتماد الحذف في PostgreSQL L2
        except Exception:  # ضمان Rollback نظيف لو حصل خطأ في قاعدة البيانات
            await db.rollback()  # تنظيف الجلسة
            raise  # إعادة رفع الخطأ ليبلغ مسار الـ API
        await self._redis.clear_session_cache(clean_session_id)  # مسح ذاكرة الجلسة القصيرة من Redis L1
        logger.info("tiered_session_memory_cleared", session_hash=session_hash)  # تسجيل الحذف ببصمة آمنة بدون PII

    async def record_audit_event(  # تسجيل حدث رقابي أو أمني (طوارئ طبية 997/937، حظر Guardrail، أحداث واتساب) في AuditLog
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL
        session_id: str,  # معرف الجلسة
        channel: str,  # القناة
        event_type: str,  # نوع الحدث الرقابي (مثلاً medical_emergency_escalation)
        details: str,  # وصف أو JSON مختصر للحدث
    ) -> None:  # يحفظ السجل بأمان ويضمن Rollback عند أي عطل
        """Record a compliance/safety event in PostgreSQL audit_logs with bounded sanitized fields."""  # وصف الدالة
        clean_session_id = _clean_identifier(session_id, max_length=128, default="unknown")  # تنظيف المعرف لحد عمود DB
        clean_channel = _clean_identifier(channel, max_length=32, default="api").lower()  # تنظيف القناة
        clean_event_type = _clean_identifier(event_type, max_length=64, default="unknown_event")  # تنظيف نوع الحدث
        clean_details = _clean_text(details, max_length=_MAX_AUDIT_DETAILS_CHARS)  # تنظيف وتقييد طول التفاصيل
        try:  # حفظ السجل الرقابي مع Rollback مضمون عند أي خطأ
            db.add(  # إضافة صف جديد في جدول AuditLog الدائم
                AuditLog(  # إنشاء كائن السجل الرقابي
                    session_id=clean_session_id,  # معرف الجلسة
                    channel=clean_channel,  # القناة
                    event_type=clean_event_type,  # نوع الحدث
                    details=clean_details,  # التفاصيل النظيفة
                )
            )  # نهاية الإضافة
            await db.commit()  # اعتماد الحفظ فوراً في سجل الرقابة
            logger.info(  # تسجيل إتمام التوثيق الرقابي بدون طباعة حقل details الحساس في اللوجات
                "audit_event_recorded",  # اسم الحدث
                session_hash=hash_sensitive_identifier(clean_session_id),  # بصمة آمنة للجلسة
                channel=clean_channel,  # القناة
                event_type=clean_event_type,  # نوع الحدث المسجل
            )  # نهاية التسجيل
        except Exception:  # تنظيف الجلسة قبل إعادة رفع الخطأ
            await db.rollback()  # منع تسمم جلسة SQLAlchemy
            raise  # إبلاغ الطبقة الأعلى
