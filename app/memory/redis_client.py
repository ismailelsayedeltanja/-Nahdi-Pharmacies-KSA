"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/memory/redis_client.py` ده هو "الذاكرة السريعة وحارس البوابة اللحظي"
(L1 Working Memory + Cache + Rate Limiter + Deduplication) بتاع المنصة كلها —
بيشتغل جوه الرام بتاعة Redis علشان يخدم 4 مهام حرجة في أجزاء من المللي ثانية
قبل ما نروح لـ PostgreSQL أو نحرق رصيد Groq:
1) ذاكرة المحادثة القصيرة (Sliding Window L1): يحتفظ بآخر رسايل الجلسة في قايمة
   مقصوصة أوتوماتيك علشان البوت يفتكر سياق الكلام بسرعة البرق.
2) كاش الردود (Response Cache): لو نفس السؤال بنفس اللغة واللهجة اتسأل قريب،
   يرجّع الإجابة فوراً بدون مكالمة جديدة لـ Qdrant وGroq.
3) منع تكرار رسايل واتساب (Idempotency / Deduplication): يعلّم كل `message_id`
   بحركة ذرية (`SET NX`) علشان لو Meta أو Twilio بعتوا نفس الـ Webhook مرتين،
   البوت ميردش على العميل مرتين.
4) حماية حد الطلبات (Atomic Rate Limiting): يمنع أي مستخدم أو بوت من إغراق
   السيرفر وحرق رصيد Groq بتحديد سقف طلبات في الدقيقة.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) قفل السباقات والتهنيج في `asyncio`:
   - ضفنا `asyncio.Lock` في `connect()` (Double-Checked Locking) علشان لو 50 طلب
     دخلوا مع بعض لحظة الإقلاع ما يفتحوش 50 اتصال Redis بالغلط.
   - حطينا `socket_connect_timeout` و`socket_timeout` و`max_connections=50`
     و`health_check_interval=30` و`asyncio.wait_for` على كل عملية علشان لو Redis
     اتجمد، السيرفر يتخطاه بأمان في ثانية ونص بدل ما يعلّق كل العملاء.
2) عمليات ذرية 100% (Atomicity) ضد تسريب الذاكرة والحظر الأبدي:
   - في `append_short_term_turn`: جمعنا `RPUSH + LTRIM + EXPIRE` في `pipeline(transaction=True)`
     واحد علشان لو السيرفر فصل في النص، المفتاح ميفضلش محجوز في الرام للأبد بدون TTL،
     وحمينا `window_size` من فخ `LTRIM -0 -1` اللي كان هيسيب كل الرسايل بدون قص!
   - في `check_rate_limit`: استبدلنا `INCR` + `EXPIRE` المنفصلين بسكريبت Lua ذري
     بيشتغل عبر `EVALSHA` (`register_script`) — بيمنع حالة الحظر الأبدي لو السيرفر
     وقع بين الأمرين، وكمان بيعالج نفسه تلقائياً (`TTL == -1`).
3) أمان المفاتيح وخصوصية المرضى (Zero PII in Keys & Logs):
   - بدل ما نحط `session_id` أو رقم تليفون العميل خام في اسم مفتاح Redis أو في اللوجات
     (اللي ممكن ينكشف في `MONITOR` أو يحقن مفاتيح بـ `:` و`*`)، بنحوّل كل معرف لبصمة
     `SHA-256` ثابتة الطول ومستحيلة العكس، ونسجّل في اللوجات بصمة مختصرة بس.
   - منعنا تضخم رام Redis بسقف حجم للرسالة الواحدة (64 KB) والرد المكيش (256 KB)،
     وعزلنا أي JSON تالف وسط قايمة الذاكرة علشان سطر معطوب واحد ميضيّعش باقي المحادثة.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/dependencies.py`: بيبني نسخة واحدة (Singleton) من `RedisMemoryClient` ويحقنها في `ServiceContainer`.
2) `app/main.py`: بينادي `await container.redis_client.close()` وقت إيقاف السيرفر لقفل الاتصالات بنظافة.
3) `app/api/v1/health.py`: بينادي `await container.redis_client.ping()` لفحص جاهزية Redis في `/health/ready`.
4) `app/memory/tiered_memory_manager.py`: بيستخدم دوال الـ Sliding Window و`clear_session_cache` للذاكرة السريعة L1.
5) `app/rag/pipeline.py`: بيستخدم `get_cached_response` و`set_cached_response` و`check_rate_limit`.
6) `app/integrations/whatsapp/service.py`: بيستخدم `mark_webhook_message_processed` و`check_rate_limit`.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لإدارة القفل الآمن للاتصال (Lock) وفرض مهل زمنية (wait_for) تمنع تعليق الـ Event Loop
import hashlib  # لتوليد مفاتيح Redis آمنة ومشفرة بـ SHA-256 خالية من الـ PII وحقن المفاتيح
import json  # لتحويل القواميس والرسائل من وإلى نصوص JSON بترميز عربي واضح
from collections.abc import Awaitable  # لتوحيد أنواع دوال redis.asyncio أمام mypy بدون أي # type: ignore
from typing import Any, cast  # Any لقيم JSON المرنة، وcast لتعريف mypy بالنوع الصحيح لنتائج Redis

from redis.asyncio import Redis  # عميل Redis الرسمي غير المتزامن المتوافق مع asyncio وFastAPI

from app.core.config import get_settings  # جلب رابط Redis ومدد انتهاء الذاكرة (TTL) والكاش
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.core.security import (
    hash_sensitive_identifier,  # توليد بصمة قصيرة وآمنة للمعرفات في اللوجات بدون تسريب أرقام هواتف
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.memory.redis_client)

_SOCKET_TIMEOUT_SECONDS = 2.0  # أقصى مهلة للاتصال أو القراءة من مقبس Redis علشان الشبكة متعلّقش الطلبات
_OP_TIMEOUT_SECONDS = 2.5  # سقف مهلة شاملة لكل عملية Redis بـ asyncio.wait_for لضمان التدهور اللطيف السريع
_HEALTH_CHECK_INTERVAL_SECONDS = 30  # فحص دوري تلقائي للاتصالات الخاملة داخل الـ Pool لاكتشاف الاتصالات المقطوعة مبكراً
_MAX_POOL_CONNECTIONS = 50  # سقف اتصالات Redis المتزامنة لحماية السيرفر من استنفاد المقابس وقت الذروة
_MAX_WINDOW_SIZE = 100  # سقف أقصى لحجم نافذة الرسائل القصيرة في Redis حماية للرام
_MAX_TURN_BYTES = 64 * 1024  # سقف 64 KB للرسالة الواحدة قبل حفظها في Redis لمنع تضخم الذاكرة
_MAX_CACHE_BYTES = 256 * 1024  # سقف 256 KB لرد الكاش الواحد لحماية رام Redis من الردود الضخمة غير الطبيعية

_RATE_LIMIT_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 or redis.call('TTL', KEYS[1]) == -1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return current
"""  # سكريبت Lua ذري ينفذ الزيادة وضبط المهلة في خطوة واحدة ويُصلح نفسه لو المفتاح فقد الـ TTL (يمنع الحظر الأبدي)


class RedisMemoryClient:  # العميل المركزي للذاكرة السريعة L1 والكاش ومنع التكرار وحماية حد الطلبات
    """High-speed L1 cache, short-term memory, deduplication, and atomic rate limiter backed by Redis."""  # وصف الكلاس

    def __init__(self, redis_url: str | None = None) -> None:  # تهيئة الإعدادات فقط بدون فتح اتصال شبكة وقت الاستيراد
        settings = get_settings()  # جلب نسخة الإعدادات الموثقة من الرام
        self._redis_url = redis_url or settings.redis_url  # السماح بتمرير رابط مخصص للاختبارات أو استخدام رابط البيئة
        self._client: Redis | None = None  # الاتصال المشترك (يُفتح عند أول استخدام ويُعاد استخدامه لكل الطلبات)
        self._rate_limit_script: Any | None = None  # نسخة مسجلة من سكريبت Lua تعمل عبر EVALSHA للسرعة العالية
        self._connect_lock = asyncio.Lock()  # قفل يمنع فتح عدة Pools متكررة لو وصلت طلبات متزامنة قبل أول اتصال
        self._ttl = max(60, int(settings.memory_ttl_seconds))  # مهلة بقاء ذاكرة الجلسة في Redis (لا تقل عن دقيقة للأمان)
        self._cache_ttl = max(30, int(settings.semantic_cache_ttl_seconds))  # مهلة بقاء كاش الردود في Redis

    @staticmethod  # دالة ثابتة تبني اسم مفتاح Redis محصن ضد حقن الرموز وخالٍ تماماً من أرقام الهواتف والـ PII
    def _build_scoped_key(namespace: str, raw_identifier: str) -> str:  # تحويل أي معرف لنطاق ثابت وبصمة SHA-256
        digest = hashlib.sha256(raw_identifier.strip().encode("utf-8")).hexdigest()  # بصمة ثابتة الطول (64 حرف Hex) لا تقبل الحقن
        return f"nahdi:{namespace}:{digest}"  # مفتاح نظيف ومتسق يسهل مراقبته وفصله عن أي تطبيق آخر على نفس Redis

    async def connect(self) -> Redis:  # فتح الاتصال وإعداد جراج الاتصالات (Connection Pool) مرة واحدة بأمان تحت async
        """Return the singleton async Redis client, initializing it safely under a lock."""  # وصف الدالة
        if self._client is None:  # فحص أولي سريع بدون تكلفة قفل للطلبات اللاحقة
            async with self._connect_lock:  # حماية التهيئة بقفل لضمان إنشاء Pool واحد فقط حتى تحت ضغط متزامن
                if self._client is None:  # فحص ثانٍ بعد دخول القفل (Double-Checked Locking)
                    client = Redis.from_url(  # إنشاء العميل مع كامل ضوابط البروداكشن ضد التعليق والانقطاع
                        self._redis_url,  # رابط Redis (يدعم redis:// وrediss:// المشفر بـ TLS)
                        decode_responses=True,  # فك ترميز الردود تلقائياً لنصوص UTF-8 بدل bytes
                        socket_connect_timeout=_SOCKET_TIMEOUT_SECONDS,  # مهلة فتح الاتصال
                        socket_timeout=_SOCKET_TIMEOUT_SECONDS,  # مهلة انتظار رد أي أمر على الشبكة
                        retry_on_timeout=True,  # إعادة محاولة واحدة تلقائية لو حصل تذبذب شبكة لحظي
                        health_check_interval=_HEALTH_CHECK_INTERVAL_SECONDS,  # فحص دوري لسلامة الاتصالات الخاملة
                        max_connections=_MAX_POOL_CONNECTIONS,  # سقف اتصالات الـ Pool لحماية الموارد
                    )  # نهاية بناء العميل
                    self._client = client  # حفظ النسخة الوحيدة في الكائن
                    self._rate_limit_script = client.register_script(_RATE_LIMIT_LUA)  # تسجيل سكريبت Lua للتنفيذ السريع بـ EVALSHA
        return self._client  # إرجاع العميل الجاهز

    async def close(self) -> None:  # إغلاق جميع اتصالات Redis بنظافة وقت إيقاف السيرفر من app_lifespan
        """Close the Redis client and release its connection pool cleanly."""  # وصف الدالة
        async with self._connect_lock:  # ضمان عدم تعارض الإغلاق مع محاولة اتصال جديدة
            if self._client is not None:  # الإغلاق فقط لو الاتصال كان مفتوحاً فعلاً
                try:  # ضمان تصفير المراجع حتى لو حصل خطأ شبكة وقت الإغلاق
                    await self._client.aclose()  # إغلاق العميل والـ Pool بالكامل بالطريقة الحديثة في redis-py 5
                    logger.info("redis_client_closed")  # تسجيل نجاح الإغلاق
                except Exception as exc:  # تسجيل أي خطأ إغلاق بدون تعطيل إيقاف السيرفر
                    logger.warning("redis_client_close_failed", error_type=exc.__class__.__name__, error=str(exc))  # تحذير منظم
                finally:  # تنظيف المراجع دائماً
                    self._client = None  # مسح مرجع العميل القديم
                    self._rate_limit_script = None  # مسح مرجع السكريبت المرتبط بالعميل القديم

    async def ping(self) -> bool:  # فحص سريع لجاهزية Redis يناديه مسار /api/v1/health/ready
        """Execute a bounded Redis PING probe for readiness checks."""  # وصف الدالة
        try:  # عزل أي عطل أو مهلة وإرجاع False بأمان
            client = await self.connect()  # جلب أو فتح العميل
            result = await asyncio.wait_for(  # فرض مهلة أمان علشان الفحص ميعلّقش Docker أبداً
                cast(Awaitable[bool], client.ping()),  # إرسال أمر PING الخفيف لـ Redis
                timeout=_SOCKET_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام النتيجة
            return bool(result)  # إرجاع True فقط لو Redis رد بـ PONG
        except Exception as exc:  # لو Redis واقع أو مهنج
            logger.warning("redis_ping_failed", error_type=exc.__class__.__name__, error=str(exc))  # تسجيل سبب الفشل داخلياً فقط
            return False  # إبلاغ /health/ready إن Redis غير متاح حالياً

    # --- L1 Short-Term Sliding Window ---
    async def append_short_term_turn(  # إضافة رسالة جديدة لذاكرة الجلسة القصيرة وقصها وضبط الـ TTL في معاملة ذرية واحدة
        self,  # النسخة الحالية
        session_id: str,  # معرف الجلسة
        turn: dict[str, Any],  # بيانات الرسالة (الدور والمحتوى واللغة واللهجة والتوقيت)
        window_size: int,  # أقصى عدد رسايل نحتفظ بيهم في الذاكرة السريعة
    ) -> None:  # لا ترجع قيمة وتتدهور بلطف لو Redis واقع
        """Atomically push a new turn to the Redis sliding window list and refresh its TTL."""  # وصف الدالة
        cleaned_session = session_id.strip()  # تنظيف معرف الجلسة
        if not cleaned_session:  # تجاهل أي استدعاء بمعرف فاضي لمنع مفاتيح تالفة
            return  # خروج آمن
        safe_window = max(1, min(int(window_size), _MAX_WINDOW_SIZE))  # منع window_size <= 0 لأن LTRIM -0 -1 بتلغي القص تماماً!
        serialized = json.dumps(turn, ensure_ascii=False, default=str)  # تحويل الرسالة لـ JSON عربي مقروء مع دعم datetime
        if len(serialized.encode("utf-8")) > _MAX_TURN_BYTES:  # حماية رام Redis من حفظ رسالة ضخمة شاذة
            logger.warning(  # تسجيل تخطي الحفظ للرقابة بدون طباعة محتوى الرسالة
                "redis_turn_payload_too_large",  # اسم الحدث
                session_hash=hash_sensitive_identifier(cleaned_session),  # بصمة آمنة بدل معرف الجلسة الخام
                max_bytes=_MAX_TURN_BYTES,  # السقف المسموح
            )  # نهاية التسجيل
            return  # عدم الكتابة في Redis (تبقى محفوظة في PostgreSQL L2)

        try:  # تنفيذ الثلاثة أوامر في معاملة ذرية واحدة (MULTI/EXEC) لسرعة الشبكة ومنع المفاتيح اليتيمة
            client = await self.connect()  # جلب العميل
            key = self._build_scoped_key("mem:turns", cleaned_session)  # بناء مفتاح مشفر وخالٍ من PII
            async with client.pipeline(transaction=True) as pipe:  # فتح Pipeline ذري يرسل الأوامر دفعة واحدة
                pipe.rpush(key, serialized)  # 1) إضافة الرسالة لآخر القائمة
                pipe.ltrim(key, -safe_window, -1)  # 2) قص القائمة للإبقاء على أحدث N رسالة فقط
                pipe.expire(key, self._ttl)  # 3) تجديد صلاحية المفتاح حتى لا يتسرب في الرام
                await asyncio.wait_for(pipe.execute(), timeout=_OP_TIMEOUT_SECONDS)  # تنفيذ الدفعة الذرية بمهلة أمان
        except Exception as exc:  # التدهور اللطيف: لو Redis واقع الشات يكمّل بالذاكرة الدائمة PostgreSQL
            logger.warning(  # تسجيل التحذير ببصمة مشفرة بدون تسريب PII
                "redis_append_turn_failed",  # اسم الحدث
                session_hash=hash_sensitive_identifier(cleaned_session),  # بصمة الجلسة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # تفاصيل الخطأ (مؤمنة بفلتر logging.py)
            )  # نهاية التسجيل

    async def get_short_term_turns(self, session_id: str) -> list[dict[str, Any]]:  # قراءة آخر رسايل الجلسة من L1 مع عزل أي سطر تالف
        """Fetch recent turns from Redis L1 cache, safely skipping any corrupted entries."""  # وصف الدالة
        cleaned_session = session_id.strip()  # تنظيف المعرف
        if not cleaned_session:  # رفض صامت للمعرف الفارغ
            return []  # قائمة فارغة آمنة
        try:  # قراءة القائمة بمهلة أمان
            client = await self.connect()  # جلب العميل
            key = self._build_scoped_key("mem:turns", cleaned_session)  # نفس المفتاح المشفر الموحد
            raw_items = await asyncio.wait_for(  # قراءة كل عناصر النافذة المحدودة دفعة واحدة
                cast(Awaitable[list[str]], client.lrange(key, 0, -1)),  # استرجاع القائمة كاملة
                timeout=_OP_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام العناصر النصية
        except Exception as exc:  # لو Redis غير متاح نرجّع قائمة فاضية فمدير الذاكرة يسحب من PostgreSQL L2
            logger.warning(  # تسجيل التحذير ببصمة آمنة
                "redis_get_turns_failed",  # اسم الحدث
                session_hash=hash_sensitive_identifier(cleaned_session),  # بصمة الجلسة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل
            return []  # تدهور لطيف لطبقة PostgreSQL

        turns: list[dict[str, Any]] = []  # تجميع الرسائل السليمة فقط
        for raw_item in raw_items:  # فك كل عنصر لوحده علشان عنصر واحد معطوب ميضيّعش باقي المحادثة
            try:  # محاولة فك الـ JSON
                parsed = json.loads(raw_item)  # تحويل النص إلى كائن بايثون
            except json.JSONDecodeError:  # لو لقينا سطر تالف نعدّيه ونسجل تحذير
                logger.warning("redis_corrupt_turn_skipped", session_hash=hash_sensitive_identifier(cleaned_session))  # تسجيل التخطي
                continue  # استكمال باقي العناصر
            if isinstance(parsed, dict):  # التأكد إن العنصر قاموس فعلي متوقع من مدير الذاكرة
                turns.append(parsed)  # إضافة الرسالة السليمة
        return turns  # إرجاع الرسائل المرتبة زمنياً

    async def clear_session_cache(self, session_id: str) -> None:  # مسح ذاكرة L1 لجلسة محددة عند طلب DELETE /memory/{session_id}
        """Remove a session's L1 working memory from Redis."""  # وصف الدالة
        cleaned_session = session_id.strip()  # تنظيف المعرف
        if not cleaned_session:  # لا حاجة لأي عملية لو المعرف فاضي
            return  # خروج آمن
        try:  # حذف المفتاح بمهلة أمان
            client = await self.connect()  # جلب العميل
            key = self._build_scoped_key("mem:turns", cleaned_session)  # نفس المفتاح المشفر الموحد
            await asyncio.wait_for(cast(Awaitable[int], client.delete(key)), timeout=_OP_TIMEOUT_SECONDS)  # حذف القائمة فوراً من Redis
        except Exception as exc:  # تسجيل التحذير لو Redis غير متاح وقت المسح
            logger.warning(  # تسجيل الحدث ببصمة آمنة
                "redis_clear_session_failed",  # اسم الحدث
                session_hash=hash_sensitive_identifier(cleaned_session),  # بصمة الجلسة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل

    # --- Exact / Normalized Response Cache ---
    @staticmethod  # دالة ثابتة تبني مفتاح كاش موحد ومحصن ضد تصادم الفواصل بين اللغة واللهجة والسؤال
    def _build_cache_key(normalized_query: str, dialect: str, language: str) -> str:  # توليد بصمة SHA-256 لمجموعة (اللغة، اللهجة، السؤال)
        canonical_payload = json.dumps(  # استخدام قائمة JSON قياسية يمنع أي تصادم لو السؤال فيه علامة ":"
            [language.strip().lower(), dialect.strip().lower(), " ".join(normalized_query.strip().split())],  # توحيد المسافات وحالة الحروف
            ensure_ascii=False,  # الحفاظ على الحروف العربية بدقة
        )  # نص قياسي فريد لكل تركيبة
        digest = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()  # بصمة مشفرة لا تكشف سؤال العميل الطبي في مفاتيح Redis
        return f"nahdi:cache:resp:{digest}"  # مفتاح الكاش النهائي

    async def get_cached_response(  # البحث عن رد جاهز ومطابق في كاش Redis قبل تشغيل البحث وتوليد Groq
        self,  # النسخة الحالية
        normalized_query: str,  # السؤال بعد التطبيع
        dialect: str,  # اللهجة المكتشفة (saudi / egyptian / msa / n/a)
        language: str,  # اللغة المكتشفة (ar / en / other)
    ) -> dict[str, Any] | None:  # يرجّع قاموس الرد الجاهز لو موجود أو None عند الـ Cache Miss
        """Return cached RAG answer if a recent identical query in the same dialect exists."""  # وصف الدالة
        if not normalized_query.strip():  # منع استعلام كاش على سؤال فاضي
            return None  # Cache Miss فوري
        try:  # قراءة مفتاح الكاش بمهلة أمان
            client = await self.connect()  # جلب العميل
            key = self._build_cache_key(normalized_query, dialect, language)  # حساب مفتاح الكاش المشفر
            raw = await asyncio.wait_for(cast(Awaitable[str | None], client.get(key)), timeout=_OP_TIMEOUT_SECONDS)  # قراءة القيمة المخزنة
            if not raw:  # لو المفتاح مش موجود أو انتهت مدته
                return None  # Cache Miss
            parsed = json.loads(raw)  # تحويل النص إلى قاموس بايثون
            return parsed if isinstance(parsed, dict) else None  # التحقق إن القيمة قاموس سليم قبل إرجاعها للـ RAG
        except Exception as exc:  # لو Redis وقع أو القيمة تالفة نعاملها كـ Cache Miss طبيعي
            logger.warning("redis_get_cache_failed", error_type=exc.__class__.__name__, error=str(exc))  # تسجيل التحذير بدون طباعة السؤال
            return None  # تدهور لطيف لخط الـ RAG العادي

    async def set_cached_response(  # حفظ إجابة RAG موثقة في كاش Redis لمدة محددة (TTL) مع سقف حجم أمان
        self,  # النسخة الحالية
        normalized_query: str,  # السؤال بعد التطبيع
        dialect: str,  # اللهجة
        language: str,  # اللغة
        payload: dict[str, Any],  # قاموس الإجابة والمصادر الجاهز للتسلسل
    ) -> None:  # لا ترجع قيمة
        """Store a grounded RAG response in Redis cache with bounded payload size and TTL."""  # وصف الدالة
        if not normalized_query.strip():  # تجاهل أي سؤال فاضي
            return  # خروج آمن
        serialized = json.dumps(payload, ensure_ascii=False, default=str)  # تحويل الرد لـ JSON عربي مقروء
        if len(serialized.encode("utf-8")) > _MAX_CACHE_BYTES:  # منع تخزين رد ضخم يستهلك رام Redis
            logger.warning("redis_cache_payload_too_large", max_bytes=_MAX_CACHE_BYTES)  # تسجيل التخطي بدون طباعة المحتوى
            return  # خروج آمن
        try:  # تخزين الرد مع مهلة انتهاء تلقائية (SETEX) بمهلة أمان
            client = await self.connect()  # جلب العميل
            key = self._build_cache_key(normalized_query, dialect, language)  # حساب مفتاح الكاش المشفر
            await asyncio.wait_for(  # كتابة القيمة والـ TTL في أمر واحد ذري
                cast(Awaitable[bool], client.setex(key, self._cache_ttl, serialized)),  # SETEX يضمن عدم وجود مفتاح بدون TTL
                timeout=_OP_TIMEOUT_SECONDS,  # سقف المهلة
            )  # اكتمال الحفظ
        except Exception as exc:  # لو الكاش فشل لا نوقف إرجاع الإجابة للعميل
            logger.warning("redis_set_cache_failed", error_type=exc.__class__.__name__, error=str(exc))  # تسجيل التحذير

    # --- Webhook Idempotency & Rate Limiting ---
    async def mark_webhook_message_processed(  # حجز ذري لـ message_id لمنع معالجة نفس رسالة واتساب مرتين عند إعادة إرسال Meta/Twilio
        self,  # النسخة الحالية
        message_id: str,  # معرف رسالة واتساب الفريد
        ttl_seconds: int = 3600,  # حفظ بصمة المعالجة لمدة ساعة افتراضياً
    ) -> bool:  # ترجّع True أول مرة فقط، وFalse لو الرسالة مكررة واتعالجت قبل كده
        """Atomically mark a WhatsApp message ID as processed. Returns False if duplicate."""  # وصف الدالة
        cleaned_id = message_id.strip()  # تنظيف معرف الرسالة
        if not cleaned_id:  # لو المعرف فاضي نسمح بالمرور أو نرفضه في طبقة التحقق
            return True  # عدم كسر التوافق
        safe_ttl = max(1, int(ttl_seconds))  # ضمان أن TTL رقم صحيح موجب دائماً لعدم ضرب خطأ Redis
        try:  # تنفيذ SET NX EX الذري بمهلة أمان
            client = await self.connect()  # جلب العميل
            key = self._build_scoped_key("wa:dedup", cleaned_id)  # مفتاح مشفر يمنع حقن الرموز في Redis
            was_set = await asyncio.wait_for(  # SET ... NX EX يكتب المفتاح فقط لو مش موجود في خطوة ذرية واحدة
                cast(Awaitable[bool | None], client.set(key, "1", ex=safe_ttl, nx=True)),  # إما True (أول مرة) أو None (مكررة)
                timeout=_OP_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام نتيجة الحجز
            return bool(was_set)  # تحويل None إلى False (مكررة) وTrue إلى True (رسالة جديدة)
        except Exception as exc:  # لو Redis وقع نمرر الرسالة علشان عميل واتساب ميتسالش بدون رد
            logger.warning(  # تسجيل التحذير ببصمة آمنة
                "redis_dedup_failed",  # اسم الحدث
                message_hash=hash_sensitive_identifier(cleaned_id),  # بصمة معرف الرسالة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل
            return True  # Fail-open متعمد لعدم ضياع رسائل العملاء وقت تعطل Redis المؤقت

    async def check_rate_limit(  # محدد سرعة ذري عبر Lua لمنع إغراق السيرفر وحرق رصيد Groq بدون خطر الحظر الأبدي
        self,  # النسخة الحالية
        identifier: str,  # معرف العميل أو الجلسة (مثلاً session_id أو رقم الهاتف)
        max_requests: int,  # أقصى عدد طلبات مسموح به خلال النافذة الزمنية
        window_seconds: int = 60,  # طول النافذة الزمنية بالثواني (افتراضي دقيقة واحدة)
    ) -> bool:  # ترجّع True لو الطلب مسموح، وFalse لو العميل عدّى الحد (فيرمي الـ RAG خطأ 429)
        """Fixed-window atomic Lua rate limiter with TTL self-healing. Returns True if allowed."""  # وصف الدالة
        cleaned_id = identifier.strip()  # تنظيف المعرف
        if not cleaned_id:  # حماية دفاعية ضد معرف فارغ
            return True  # السماح بالمرور عند غياب المعرف
        safe_max = max(1, int(max_requests))  # ضمان حد أدنى منطقي للسقف
        safe_window = max(1, int(window_seconds))  # ضمان نافذة زمنية موجبة لـ EXPIRE في Lua
        try:  # تشغيل سكريبت Lua الذري عبر EVALSHA بمهلة أمان
            client = await self.connect()  # ضمان تهيئة العميل وتسجيل السكريبت
            key = self._build_scoped_key("ratelimit", cleaned_id)  # مفتاح مشفر لا يكشف رقم هاتف العميل في Redis
            script = self._rate_limit_script or client.register_script(_RATE_LIMIT_LUA)  # جلب السكريبت المسجل
            current = await asyncio.wait_for(  # تنفيذ الزيادة + فحص/ضبط الـ TTL في رحلة شبكة ذرية واحدة
                cast(Awaitable[int], script(keys=[key], args=[safe_window])),  # تمرير المفتاح ومدة النافذة لسكريبت Lua
                timeout=_OP_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام العداد الحالي بعد الزيادة
            return int(current) <= safe_max  # السماح بالطلب فقط طالما العداد أقل من أو يساوي الحد المسموح
        except Exception as exc:  # لو Redis وقع نسمح بالمرور مع تسجيل تحذير للمراقبة علشان خدمة الصيدلية متقفش
            logger.warning(  # تسجيل الحدث ببصمة آمنة
                "redis_rate_limit_failed",  # اسم الحدث
                identifier_hash=hash_sensitive_identifier(cleaned_id),  # بصمة العميل
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل
            return True  # تدهور لطيف أثناء انقطاع Redis المؤقت
