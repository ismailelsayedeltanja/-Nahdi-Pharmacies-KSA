"""
الصورة الكبيرة في سطر واحد:
ملف `app/db/session.py` ده هو "مكتب إدارة اتصالات PostgreSQL" (الذاكرة الدائمة L2) —
بدل ما كل طلب شات يفتح اتصال جديد بقاعدة البيانات من الصفر ويقفله (عملية تقيلة وبطيئة)،
الملف ده بيعمل "جراج اتصالات جاهزة" (Connection Pool) مرة واحدة بس، وأي مسار يحتاج
يقرأ أو يحفظ رسايل وملخصات بياخد منه `AsyncSession` جاهز، يخلص شغله، ويرجّع الاتصال للجراج.

إزاي `asyncio` شغال هنا؟
- بنستخدم `create_async_engine` مع `asyncpg` علشان كل استعلام SQL يشتغل بـ `await`؛
  يعني وقت ما السيرفر مستني رد PostgreSQL، الـ Event Loop مبيتجمدش وبيخدم باقي العملاء.
- دالة `Base.metadata.create_all` نفسها مكتوبة Sync جوه SQLAlchemy، علشان كده في
  `initialize_database_tables` بنشغلها جوه `await conn.run_sync(...)` علشان تشتغل بأمان
  من غير ما تجمّد الـ Event Loop.
- دالة `check_database_health` محمية بـ `asyncio.wait_for` علشان لو PostgreSQL مهنج،
  فحص الجاهزية يرد بـ `False` خلال 3 ثواني بدل ما يعلّق Docker.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/db/models.py`: بنستورد منه `Base` اللي متسجلة عليه كل جداول قاعدة البيانات.
2) `app/core/config.py`: بنجيب منه `database_url` و`app_debug` و`is_production`.
3) `app/main.py`: بينادي `initialize_database_tables()` عند الإقلاع و`close_database_engine()` عند الإيقاف.
4) `app/api/v1/health.py`: بينادي `check_database_health()` علشان يتأكد إن PostgreSQL شغال.
5) `app/memory/tiered_memory_manager.py` و`app/api/v1/memory.py`: بيستخدموا `get_session_factory()`
 أو `Depends(get_db_session)` لحفظ وقراءة تاريخ المحادثات والملخصات.
"""  # وصف شامل لوظيفة الملف وربطه بباقي المشروع (محفوظ رسمياً في __doc__)

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق مع بايثون 3.11+
)

import asyncio  # نستخدمه هنا لوضع مهلة زمنية (wait_for) لفحص صحة قاعدة البيانات علشان ميعلّقش
from collections.abc import AsyncGenerator  # نوع الإرجاع الصحيح لدالة async def اللي جواها yield
from typing import Any  # نوع مرن لقاموس إعدادات إنشاء المحرك (engine_kwargs)

from sqlalchemy import (
    text,  # تغليف استعلام SQL النصي الخام ("SELECT 1") بشكل آمن يفهمه SQLAlchemy 2.0
)
from sqlalchemy.ext.asyncio import (  # أدوات SQLAlchemy 2.0 الخاصة بالتعامل غير المتزامن (async/await)
    AsyncEngine,  # الكلاس اللي بيدير "جراج الاتصالات" (Connection Pool) مع قاعدة البيانات
    AsyncSession,  # الجلسة المؤقتة اللي بننفذ جواها استعلامات طلب واحد بس (قراءة/كتابة/Rollback)
    async_sessionmaker,  # المصنع اللي بيطلّع AsyncSession جديدة ونظيفة لكل طلب
    create_async_engine,  # الدالة اللي بتبني الـ AsyncEngine وتضبط إعدادات الاتصال والـ Pool
)  # نهاية استيراد أدوات SQLAlchemy غير المتزامنة

from app.core.config import get_settings  # جلب نسخة الإعدادات الواحدة (database_url وبيئة التشغيل)
from app.core.logging import get_logger  # جلب المسجّل المنظّم لتسجيل أعطال الصحة أو إغلاق الاتصالات
from app.db.models import (
    Base,  # الكلاس الأب لكل جداول المشروع؛ متخزن جواه خريطة الجداول (Base.metadata)
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.db.session)

_engine: AsyncEngine | None = None  # متغير Singleton يحفظ نسخة المحرك الواحدة (يبدأ فاضي ويتبني عند أول طلب)
_session_factory: async_sessionmaker[AsyncSession] | None = None  # متغير Singleton يحفظ مصنع الجلسات الواحد


def get_database_engine() -> AsyncEngine:  # دالة تبني محرك الاتصالات مرة واحدة بس وترجّع نفس النسخة لكل المشروع
    """Create or return the singleton async SQLAlchemy engine."""  # وصف الدالة
    global _engine  # السماح بتعديل المتغير العام _engine المحفوظ على مستوى الملف
    if _engine is None:  # لو لسه متبناش قبل كده، نجهّزه دلوقتي (Lazy Initialization)
        settings = get_settings()  # جلب الإعدادات المحققة مسبقاً من الرام
        database_url = settings.database_url  # قراءة رابط الاتصال (سواء PostgreSQL أو SQLite للاختبارات)
        is_sqlite = database_url.startswith("sqlite")  # فحص نوع القاعدة لأن SQLite مش بتقبل إعدادات pool_size
        engine_kwargs: dict[str, Any] = {  # تجميع إعدادات المحرك المشتركة بين كل قواعد البيانات
            "echo": settings.app_debug and not settings.is_production,  # منع طباعة استعلامات SQL وبيانات العملاء في الإنتاج حتى لو debug مفتوح
            "pool_pre_ping": True,  # اختبار سريع للاتصال قبل تسليمه للطلب علشان نكتشف الاتصالات المقطوعة أوتوماتيك
        }  # نهاية الإعدادات المشتركة
        if not is_sqlite:  # إعدادات جراج الاتصالات (Connection Pool) بتشتغل مع PostgreSQL فقط
            engine_kwargs.update(  # إضافة حدود وضوابط الحماية ضد ضغط الطلبات أو تهنيج الشبكة
                {
                    "pool_size": 10,  # الاحتفاظ بـ 10 اتصالات مفتوحة وجاهزة باستمرار للسرعة
                    "max_overflow": 20,  # السماح بفتح لحد 20 اتصال مؤقت زيادة وقت الذروة (إجمالي 30 اتصال)
                    "pool_timeout": 30,  # أقصى مدة ينتظرها الطلب لو كل الاتصالات مشغولة قبل ما يرجع خطأ بدل التجميد
                    "pool_recycle": 1800,  # تجديد كل اتصال كل 30 دقيقة علشان الجدار الناري أو Docker ميقطعوش فجأة
                }  # نهاية إعدادات الـ Pool
            )  # نهاية تحديث القاموس
        if database_url.startswith("postgresql+asyncpg://"):  # مهل أمان خاصة بمحرك asyncpg في PostgreSQL
            engine_kwargs["connect_args"] = {  # معاملات بتتباصى مباشرة لمكتبة asyncpg وقت فتح الاتصال
                "timeout": 10,  # مهلة 10 ثواني لفتح الاتصال نفسه لو سيرفر Postgres مش بيرد
                "command_timeout": 30,  # مهلة 30 ثانية لأي استعلام SQL علشان استعلام بطيء ميحجزش الاتصال للأبد
            }  # نهاية إعدادات asyncpg
        _engine = create_async_engine(database_url, **engine_kwargs)  # إنشاء المحرك وحفظه في المتغير Singleton
    return _engine  # إرجاع النسخة الجاهزة للمستدعي


def get_session_factory() -> async_sessionmaker[AsyncSession]:  # دالة بتبني مصنع الجلسات مرة واحدة وتربطه بالمحرك
    """Create or return the async session factory."""  # وصف الدالة
    global _session_factory  # السماح بتحديث المتغير العام _session_factory
    if _session_factory is None:  # لو المصنع لسه متعملش
        _session_factory = async_sessionmaker(  # إنشاء مصنع بيطلّع جلسات غير متزامنة (AsyncSession)
            bind=get_database_engine(),  # ربط المصنع بنفس محرك الاتصالات الواحد
            class_=AsyncSession,  # تحديد نوع الجلسة الناتجة علشان تدعم await session.execute(...)
            expire_on_commit=False,  # مهم جداً مع async: إبقاء بيانات الكائنات مقروءة بعد commit من غير استعلام إضافي خفي
        )  # نهاية إنشاء المصنع
    return _session_factory  # إرجاع المصنع الجاهز


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:  # Dependency لـ FastAPI تفتح جلسة لكل طلب وتقفلها بأمان بعد ما يخلص
    """FastAPI dependency yielding an async database session with rollback safety."""  # وصف الدالة
    factory = get_session_factory()  # جلب مصنع الجلسات
    async with factory() as session:  # فتح جلسة جديدة وضمان إغلاقها وإرجاع اتصالها للـ Pool أوتوماتيك عند الخروج
        try:  # مراقبة تنفيذ مسار الـ API أثناء استخدام الجلسة
            yield session  # تسليم الجلسة لمسار الـ API وانتظاره يخلص شغله
        except Exception:  # لو حصل أي خطأ وسط المسار قبل ما يقفل المعاملة
            await session.rollback()  # التراجع عن أي تغييرات غير مكتملة علشان الاتصال يرجع للـ Pool نظيف
            raise  # إعادة تمرير الخطأ لمعالجات exceptions.py علشان ترد بالـ JSON المناسب


async def initialize_database_tables() -> None:  # دالة تُنادى وقت إقلاع السيرفر لإنشاء الجداول لو لسه مش موجودة
    """Create database tables if they do not exist (for dev/bootstrap; use Alembic in prod)."""  # ملاحظة: في الإنتاج التعديلات بتتم بـ Alembic
    engine = get_database_engine()  # جلب محرك الاتصالات
    async with engine.begin() as conn:  # فتح اتصال ومعاملة (Transaction) تتعمل commit تلقائي لو نجحت أو rollback لو فشلت
        await conn.run_sync(Base.metadata.create_all)  # تشغيل create_all المتزامنة داخل جسر run_sync علشان متجمّدش الـ Event Loop


async def check_database_health(timeout_seconds: float = 3.0) -> bool:  # فحص سريع لجاهزية قاعدة البيانات لمسار /health/ready
    """Execute a bounded lightweight SELECT 1 probe for Docker/Kubernetes readiness checks."""  # وصف الدالة

    async def _probe() -> None:  # دالة داخلية تنفذ أبسط استعلام ممكن ("SELECT 1") للتأكد إن Postgres صاحي وبيرد
        engine = get_database_engine()  # جلب محرك الاتصالات
        async with engine.connect() as conn:  # سحب اتصال خفيف من الجراج بدون فتح معاملة كتابة
            await conn.execute(text("SELECT 1"))  # تنفيذ استعلام اختبار خفيف لا يلمس أي جدول

    try:  # التقاط أي عطل أو انتهاء مهلة وتحويله إلى False بدل انهيار مسار الـ health
        await asyncio.wait_for(_probe(), timeout=timeout_seconds)  # فرض سقف زمني (3 ثواني) علشان الفحص ميعلّقش أبداً
        return True  # قاعدة البيانات صاحية وتستقبل استعلامات
    except Exception as exc:  # لو الاتصال فشل أو عدّى الـ 3 ثواني
        logger.warning("database_health_check_failed", error=str(exc))  # تسجيل سبب الفشل في اللوجات للتشخيص
        return False  # إبلاغ /health/ready إن قاعدة البيانات غير جاهزة حالياً


async def close_database_engine() -> None:  # دالة تُنادى من app_lifespan وقت إيقاف السيرفر لقفل كل الاتصالات بنظافة
    """Dispose the database engine cleanly on application shutdown."""  # وصف الدالة
    global _engine, _session_factory  # السماح بتصفير المتغيرات العامة بعد الإغلاق
    if _engine is not None:  # تنفيذ الإغلاق فقط لو المحرك كان اتفتح فعلاً
        try:  # محاولة إغلاق كل الاتصالات المفتوحة داخل الـ Pool
            await _engine.dispose()  # إغلاق جميع اتصالات PostgreSQL بسلام قبل خروج الحاوية
            logger.info("database_engine_disposed")  # تسجيل نجاح إغلاق محرك قاعدة البيانات
        finally:  # تصفير المراجع دايماً حتى لو حصل خطأ وقت dispose علشان لو اتعمل إعادة تشغيل أو اختبارات متبقاش عالقة
            _engine = None  # مسح مرجع المحرك القديم
            _session_factory = None  # مسح مرجع مصنع الجلسات المرتبط بيه
