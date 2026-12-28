"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/health.py` ده هو "جهاز قياس النبض والفحص الطبي بتاع السيرفر" —
بيوفّر نقطتين فحص قياسيتين للـ Docker وKubernetes و`run_all.ps1` علشان يعرفوا
النظام شغال ولا لأ من غير ما يبعتوا طلب شات حقيقي يستهلك رصيد Groq:
1) `/api/v1/health/live` (هل السيرفر عايش؟): فحص خفيف جداً، لو رد 200 يبقى بايثون
   والـ Event Loop شغالين ومش متجمدين؛ لو ماردش يبقى Docker يعمل Restart للحاوية.
2) `/api/v1/health/ready` (هل السيرفر جاهز يستقبل عملاء؟): بيفحص الـ 3 أعمدة
   الأساسية للنظام (Qdrant وPostgreSQL وRedis)؛ لو واحدة بس واقعة بيرجّع كود 503
   وحالة `"degraded"` علشان الـ Load Balancer أو `run_all.ps1` يعرفوا إنه لسه مش جاهز.

ليه التعديلات دي شغل شركات وبروداكشن؟
- الأمان ومنع تسريب البيانات: شيلنا رقم تليفون الواتساب الخام من `/live` لأنه مسار
  مفتوح بدون مصادقة، واستبدلناه بمؤشر آمن (`whatsapp_configured: true/false`)،
  ومنعنا إرجاع أي رسائل أخطاء تقنية أو عناوين قواعد بيانات في رد `/ready` (بتتسجل
  في اللوجات الداخلية بس).
- الأداء مع `asyncio`: بدل ما نفحص Qdrant ثم PostgreSQL ثم Redis ورا بعض (التتابع
  البطيء)، بنشغّلهم التلاتة **في نفس اللحظة** بـ `asyncio.gather` ومع كل واحد سقف
  زمني `asyncio.wait_for` (3 ثواني) علشان لو خدمة واحدة مهنّجة متعلّقش الفحص كله.
- التوافق الكامل: حافظنا على نفس شكل `"dependencies": {"qdrant": "ok" | "unreachable", ...}`
  علشان أي سكريبت أو اختبار قديم يفضل شغال، وضفنا عليه `latencies_ms` لقياس سرعة كل خدمة.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/router.py`: بيركّب `health.router` تحت `/api/v1` وبيديها هيدر `no-store` علشان الحالة متتكيشش.
2) `app/api/dependencies.py`: بنجيب منه `ServiceContainer` عبر `Depends(get_container)` للوصول لـ Qdrant وRedis.
3) `app/db/session.py`: بنستورد منه `check_database_health()` لفحص PostgreSQL.
4) `app/rag/qdrant_store.py` و`app/memory/redis_client.py`: بننادي منهم `check_health()` و`ping()`.
5) `docker-compose.yml` و`run_all.ps1`: بينادوا `/api/v1/health/ready` علشان يتأكدوا إن السيرفر جاهز.
==============================================================================
"""  # شرح معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق مع بايثون 3.11+
)

import asyncio  # لتشغيل فحوصات الـ 3 قواعد بالتوازي (gather) ووضع مهلة زمنية لكل فحص (wait_for)
import time  # لقياس سرعة استجابة كل قاعدة بيانات بالمللي ثانية بدقة عالية
from collections.abc import Awaitable  # نوع المعامل غير المتزامن اللي بنمرره لدالة الفحص الآمنة
from datetime import (  # لتوليد توقيت الفحص الموحد بتوقيت UTC (مدعوم رسمياً من بايثون 3.11)
    UTC,
    datetime,
)
from typing import (  # Annotated لصيغة Depends الحديثة، وLiteral لحصر القيم النصية المسموحة
    Annotated,
    Literal,
)

from fastapi import (  # أدوات بناء المسارات وحقن الخدمات وضبط كود HTTP
    APIRouter,
    Depends,
    Response,
    status,
)
from pydantic import (  # تعريف نماذج رد منظمة ومحققة الأنواع تظهر باحترافية في Swagger
    BaseModel,
    Field,
)

from app.api.dependencies import (  # صندوق الخدمات المشتركة (Qdrant وRedis) ودالة جلبه
    ServiceContainer,
    get_container,
)
from app.core.config import get_settings  # جلب الإعدادات الموثقة (اسم الخدمة وهل الواتساب مضبوط)
from app.core.logging import (
    get_logger,  # المسجّل المنظم لتسجيل سبب فشل أي خدمة داخلياً بدون فضحه للعميل
)
from app.db.session import check_database_health  # دالة فحص PostgreSQL الخفيفة (SELECT 1)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.api.v1.health)
router = APIRouter(prefix="/health", tags=["Health"])  # تجميع مسارات الفحص تحت /health وتصنيفها في Swagger

_PROBE_TIMEOUT_SECONDS = 3.0  # أقصى مهلة انتظار (3 ثواني) لكل قاعدة بيانات علشان فحص Docker ميعلّقش أبداً
_DependencyState = Literal["ok", "unreachable"]  # القيم الوحيدة المسموحة لحالة كل خدمة في الرد (متوافقة مع المشروع)


class LivenessResponse(BaseModel):  # نموذج رد مسار الحياة /live (بيمنع تسريب أي بيانات حساسة أو أرقام هواتف)
    """Safe liveness payload proving the FastAPI event loop is responsive."""  # وصف النموذج

    status: Literal["alive"] = "alive"  # إشارة ثابتة إن السيرفر والـ Event Loop صاحيين وبيردّوا
    service: str = Field(..., description="Application service name.")  # اسم الخدمة من config.py
    whatsapp_configured: bool = Field(..., description="Whether WhatsApp integration is configured.")  # مؤشر آمن بديل لرقم الهاتف الخام
    checked_at: str = Field(..., description="UTC ISO-8601 timestamp of the probe.")  # لحظة الفحص بتوقيت UTC


class DependencyHealthMap(BaseModel):  # خريطة حالة الـ 3 خدمات بنفس أسماء الحقول القديمة للحفاظ على التوافق
    """Health status for each core backing service."""  # وصف النموذج

    qdrant: _DependencyState  # حالة قاعدة بيانات المتجهات Qdrant ("ok" أو "unreachable")
    postgres: _DependencyState  # حالة قاعدة بيانات الذاكرة الدائمة PostgreSQL
    redis: _DependencyState  # حالة ذاكرة الكاش والـ Rate Limit السريعة Redis


class DependencyLatencyMap(BaseModel):  # زمن استجابة كل فحص بالمللي ثانية لاكتشاف البطء قبل ما الخدمة تقع فعلاً
    """Round-trip probe latency in milliseconds per backing service."""  # وصف النموذج

    qdrant: float = Field(..., ge=0.0)  # زمن رد Qdrant بالمللي ثانية
    postgres: float = Field(..., ge=0.0)  # زمن رد PostgreSQL بالمللي ثانية
    redis: float = Field(..., ge=0.0)  # زمن رد Redis بالمللي ثانية


class ReadinessResponse(BaseModel):  # نموذج الرد الكامل لمسار الجاهزية /ready
    """Aggregated readiness status across all critical infrastructure dependencies."""  # وصف النموذج

    status: Literal["ready", "degraded"]  # "ready" لو التلاتة تمام، و"degraded" لو واحدة على الأقل واقعة
    dependencies: DependencyHealthMap  # حالة كل خدمة بشكل مختصر وآمن
    latencies_ms: DependencyLatencyMap  # سرعة استجابة كل خدمة للمراقبة واكتشاف البطء المبكر
    checked_at: str = Field(..., description="UTC ISO-8601 timestamp of the readiness check.")  # توقيت الفحص الموحد


async def _run_dependency_probe(  # دالة غلاف ذكية بتشغّل أي فحص بمهلة أمان وتقيس سرعته وتمنع انهيار المسار
    dependency_name: str,  # اسم الخدمة (qdrant / postgres / redis) علشان يظهر بوضوح في اللوج لو فشلت
    probe_coro: Awaitable[bool],  # العملية غير المتزامنة الفعلية اللي بترجّع True لو الخدمة شغالة
    timeout_seconds: float = _PROBE_TIMEOUT_SECONDS,  # مهلة الانتظار القصوى قبل اعتبار الخدمة غير متاحة
) -> tuple[bool, float]:  # بترجّع (الخدمة شغالة ولا لأ؟ ، الوقت اللي أخده الفحص بالمللي ثانية)
    """Execute one health probe with strict timeout, latency timing, and safe error isolation."""  # وصف الدالة
    started_at = time.perf_counter()  # تشغيل ساعة توقيت دقيقة قبل بدء الاتصال
    try:  # عزل أي خطأ أو تأخير في الخدمة دي علشان ميوقعش فحص باقي الخدمات
        is_healthy = bool(await asyncio.wait_for(probe_coro, timeout=timeout_seconds))  # انتظار الرد بحد أقصى 3 ثواني بدون تجميد Event Loop
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب زمن الاستجابة بالمللي ثانية
        if not is_healthy:  # لو الخدمة ردت بـ False من غير ما ترمي استثناء
            logger.warning("readiness_probe_unhealthy", dependency=dependency_name, latency_ms=elapsed_ms)  # تسجيل تحذير واضح
        return is_healthy, elapsed_ms  # إرجاع النتيجة والزمن
    except TimeoutError:  # لو الخدمة ماردتش خلال الـ 3 ثواني (في بايثون 3.11 TimeoutError يشمل asyncio.TimeoutError)
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن المستغرق حتى انتهاء المهلة
        logger.warning(  # تسجيل إن الخدمة مهنّجة داخلياً في اللوج فقط
            "readiness_probe_timeout",  # اسم الحدث للبحث في اللوجات
            dependency=dependency_name,  # اسم الخدمة اللي مهنّجة
            timeout_seconds=timeout_seconds,  # المهلة اللي انتهت
            latency_ms=elapsed_ms,  # الزمن الفعلي
        )  # نهاية التسجيل
        return False, elapsed_ms  # اعتبار الخدمة غير جاهزة وإرجاع False بأمان
    except Exception as exc:  # لو حصل خطأ شبكة أو اتصال (مع ترك CancelledError تمر طبيعي لأنها BaseException)
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن حتى لحظة الفشل
        logger.warning(  # تسجيل نوع وسبب الخطأ في اللوج الداخلي فقط بدون إرساله للعميل
            "readiness_probe_failed",  # اسم الحدث
            dependency=dependency_name,  # اسم الخدمة الفاشلة
            error_type=exc.__class__.__name__,  # نوع الخطأ للتشخيص السريع
            error=str(exc),  # تفاصيل الخطأ (وفلتر logging.py بيمسح أي باسورد أو توكن لو ظهر فيها)
            latency_ms=elapsed_ms,  # الزمن المستغرق
        )  # نهاية التسجيل
        return False, elapsed_ms  # إرجاع False علشان /ready يرد 503 منظم بدل ما يقع بـ 500


@router.get("/live", summary="Liveness probe", response_model=LivenessResponse)  # مسار خفيف يتأكد إن FastAPI عايش ومش متجمد
async def liveness_probe() -> LivenessResponse:  # async def خفيفة جداً مبتربطش بأي قاعدة بيانات علشان متعملش Restart وهمي لو Postgres وقع
    """Return 200 if the FastAPI event loop is alive without leaking sensitive configuration."""  # وصف المسار
    settings = get_settings()  # قراءة الإعدادات المخزنة في الرام لحظياً (من غير شبكة ولا هارد)
    return LivenessResponse(  # إرجاع رد منظم وآمن بدون كشف رقم الهاتف أو المفاتيح
        status="alive",  # تأكيد إن الـ Event Loop شغال وبيرد
        service=settings.app_name,  # اسم المنصة
        whatsapp_configured=bool(settings.whatsapp_business_number),  # فقط True/False بدل تسريب الرقم الخام
        checked_at=datetime.now(UTC).isoformat(),  # وقت الفحص بصيغة ISO-8601 الموحدة
    )  # نهاية رد /live


@router.get(  # مسار فحص الجاهزية الكاملة للـ 3 قواعد (Qdrant وPostgreSQL وRedis)
    "/ready",  # المسار النهائي يصبح /api/v1/health/ready
    summary="Readiness probe across Qdrant, PostgreSQL, and Redis",  # العنوان الظاهر في Swagger
    response_model=ReadinessResponse,  # ضمان مطابقة الرد للنموذج الموثق
    responses={503: {"model": ReadinessResponse, "description": "One or more dependencies are unreachable."}},  # توثيق حالة 503 في Swagger
)  # نهاية تعريف المسار
async def readiness_probe(  # الدالة غير المتزامنة لفحص الجاهزية بالتوازي
    response: Response,  # كائن الاستجابة علشان نقدر نغير كود الحالة إلى 503 لو خدمة واقعة
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات بالصيغة الحديثة النظيفة (بدون تحذير Ruff B008)
) -> ReadinessResponse:  # ترجّع حالة كل خدمة وزمنها
    """Verify connectivity to Qdrant, PostgreSQL, and Redis concurrently with bounded timeouts."""  # وصف المسار
    (qdrant_ok, qdrant_ms), (postgres_ok, postgres_ms), (redis_ok, redis_ms) = await asyncio.gather(  # تشغيل الفحوصات التلاتة معاً في نفس اللحظة
        _run_dependency_probe("qdrant", container.qdrant_store.check_health()),  # فحص Qdrant بمهلة 3 ثواني
        _run_dependency_probe("postgres", check_database_health(timeout_seconds=_PROBE_TIMEOUT_SECONDS)),  # فحص PostgreSQL بمهلة 3 ثواني
        _run_dependency_probe("redis", container.redis_client.ping()),  # فحص Redis بمهلة 3 ثواني
    )  # انتظار انتهاء التلاتة معاً في وقت أبطأ واحد فيهم فقط بدل مجموعهم

    all_ready = qdrant_ok and postgres_ok and redis_ok  # النظام يعتبر جاهز 100% بس لو الأعمدة التلاتة كلها صاحية
    if not all_ready:  # لو أي قاعدة بيانات واقعة أو بطيئة عن المهلة
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE  # إرجاع كود 503 علشان Docker وLoad Balancer يوقفوا إرسال ترافيك مؤقتاً

    return ReadinessResponse(  # إرجاع تقرير الجاهزية الكامل بشكل منظم ومتوافق مع السكريبتات والاختبارات
        status="ready" if all_ready else "degraded",  # الحالة الإجمالية للنظام
        dependencies=DependencyHealthMap(  # حالة كل خدمة ("ok" أو "unreachable" فقط بدون تسريب أخطاء داخلية)
            qdrant="ok" if qdrant_ok else "unreachable",  # نتيجة Qdrant
            postgres="ok" if postgres_ok else "unreachable",  # نتيجة PostgreSQL
            redis="ok" if redis_ok else "unreachable",  # نتيجة Redis
        ),  # نهاية خريطة الحالات
        latencies_ms=DependencyLatencyMap(  # زمن رد كل خدمة بالمللي ثانية لاكتشاف الاختناقات بدري
            qdrant=qdrant_ms,  # زمن Qdrant
            postgres=postgres_ms,  # زمن PostgreSQL
            redis=redis_ms,  # زمن Redis
        ),  # نهاية خريطة الأزمنة
        checked_at=datetime.now(UTC).isoformat(),  # توقيت الفحص الموحد بتوقيت UTC
    )  # نهاية رد /ready
