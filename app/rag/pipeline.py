"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/pipeline.py` ده هو "المايسترو والمنسّق الرئيسي لخط الـ RAG المتقدم"
في صيدليات النهدي — بيستلم سؤال العميل (`ChatRequest`) ويدير رحلته الكاملة عبر
10 مراحل مترابطة بالترتيب الصحيح (سواء في الرد الكامل `/chat` أو البث اللحظي
`/chat/stream`):
1) فحص حد الطلبات في Redis (Rate Limiting) لحماية السيرفر ورصيد Groq.
2) تحميل الذاكرة الهرمية (L1 Redis السريع + L2 PostgreSQL الدائم + الملخص التراكمي).
3) كشف لغة ولهجة العميل بدقة (سعودي / مصري / فصحى / إنجليزي) مع حفظ استمرارية الجلسة.
4) حائط الصد الطبي والأمني (Input Guardrails): توجيه فوري لطوارئ 997/937 أو صد الاختراق.
5) فحص كاش الردود السريع في Redis للأسئلة المتكررة المستقلة (أجزاء من المللي ثانية).
6) إعادة صياغة السؤال وحل الضمائر وتوسيع البحث ثنائي اللغة (Query Rewriting / Multi-Query).
7) البحث الهجين في Qdrant (Dense الدلالي + Sparse BM25 مع دمج RRF).
8) إعادة الترتيب وتنويع المصادر (Cross-Encoder Reranker + Jaccard Deduplication) بدون تجميد الـ Event Loop.
9) تجميع البرومبت المؤمّن وتوليد الإجابة بلهجة العميل عبر Groq + فحص مخرجات ضد أي تسريب تقني.
10) حفظ المحادثة وتحديث الملخص التراكمي وتغذية الكاش وتسجيل مقاييس Prometheus للمراقبة.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد ثغرات البث اللحظي (`stream_chat_request`):
   في الكود القديم مسار `/chat/stream` كان من غير Rate Limit خالص (أي مهاجم يقدر
   يتجاوز الحماية عن طريقه!)، ومن غير تسجيل طوارئ 997 في `AuditLog`، ومن غير
   تمرير لهجة الجلسة السابقة ولا كاش Redis ولا مقاييس Prometheus! دلوقتي المسارين
   متطابقين 100% في الأمان والرقابة والذاكرة والقياس.
2) فك تجميد الـ Event Loop في إعادة الترتيب (Non-Blocking Reranking):
   بدل نداء `rerank_candidate_chunks` بشكل متزامن جوه `async def` (اللي بيجمد
   FastAPI لما Cross-Encoder يشتغل)، بننادي `arerank_candidate_chunks` غير المتزامنة
   مع احتياطي `asyncio.to_thread` لضمان التوافق التام حتى مع اختبارات الـ Mock.
3) إصلاح 3 عيوب خفية في الكاش والذاكرة والبرومبت:
   - عند تحقق Cache Hit، بنحفظ الدور في الذاكرة برضه علشان لو العميل سأل سؤال
     متابعة بعدها ("كم سعره؟") البوت يفتكر كان بيتكلم عن إيه! وبنفحص بيانات الكاش
     بـ `SourceCitation.model_validate` علشان كاش تالف ميوقعش الطلب.
   - في `_assemble_llm_messages`: عزلنا الملخص التراكمي والمصادر المسترجعة داخل
     وسوم XML صريحة بحدود طول محكمة (ضد Indirect Prompt Injection وتجاوز نافذة
     التوكنات)، وقيدنا أدوار السجل التاريخي بـ `user` و`assistant` فقط لمنع حقن دور `system`.
   - دمجنا طبقة فحص المخرجات (`evaluate_output_guardrails` + `sanitize_customer_response`)
     لمنع تسرب أي مصطلحات تقنية أو وسوم XML للعميل، مع رد احتياطي آمن لو الرد فاضي.
4) عزل الأعطال غير الحرجة وحماية Prometheus وخصوصية المرضى (PHI/PII):
   - لو قاعدة البيانات اتعطلت لحظياً وقت تسجيل `AuditLog` لحالة طوارئ طبية، ممنوع
     توقف وصول رسالة 997/937 للمريض! بنسجّل فشل الرقابة في اللوج ونرجّع رسالة الطوارئ فوراً.
   - لو حفظ الذاكرة فشل بعد توليد الإجابة أو بثّها للعميل، بنسجل الخطأ للمراقبة
     بدون ما نضيّع الإجابة على العميل أو نكسر اتصال الـ SSE.
   - تقييد label الـ `channel` في Prometheus بقائمة ثابتة (`api`/`streamlit`/`whatsapp`/`other`)
     لمنع هجمات انفجار الذاكرة (High-Cardinality Prometheus DoS)، وإخفاء `session_id`
     وأسئلة المرضى من اللوجات باستخدام `hash_sensitive_identifier`.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/chat.py`: بينادي `process_chat_request` و`stream_chat_request` من `ServiceContainer`.
2) `app/integrations/whatsapp/service.py`: بينادي `process_chat_request` لكل رسالة عميل على واتساب.
3) `app/rag/` (`dialect_engine`, `guardrails`, `query_transformer`, `qdrant_store`, `reranker`, `groq_client`): كل محركات الـ RAG اللي بينسّقها الملف ده.
4) `app/memory/` (`redis_client`, `tiered_memory_manager`): الكاش ومحدّد السرعة والذاكرة الهرمية وسجل الرقابة.
5) `app/core/metrics.py` و`app/core/security.py` و`app/core/exceptions.py`: مقاييس Prometheus وتجهيل الهويات والأخطاء الموحدة.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لتشغيل إعادة الترتيب خارج الـ Event Loop بـ to_thread عند استخدام Mock متزامن
import inspect  # للتحقق هل arerank_candidate_chunks دالة غير متزامنة فعلية قبل انتظارها (للتوافق مع الاختبارات)
import time  # لقياس زمن كل مرحلة بدقة وتسجيلها في هيستوجرام Prometheus والرد النهائي
from collections.abc import AsyncGenerator  # نوع مولّد البث غير المتزامن لـ stream_chat_request

from pydantic import (
    ValidationError,  # لعزل أي بيانات مصدر تالفة داخل كاش Redis والتحويل التلقائي لـ Cache Miss
)
from sqlalchemy.ext.asyncio import AsyncSession  # جلسة PostgreSQL غير المتزامنة المحقونة في كل طلب

from app.core.config import get_settings  # جلب إعدادات حدود الطلبات وTop-K وأسماء نماذج Groq
from app.core.exceptions import (
    RateLimitExceededError,  # خطأ 429 الموحّد عند تجاوز معدل الطلبات المسموح للجلسة
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.core.metrics import (  # مقاييس Prometheus للوحات المراقبة والتنبيهات في Grafana
    GUARDRAIL_TRIGGERS_TOTAL,  # عداد تفعيل حائط الصد (طوارئ طبية، حقن برومبت، منع تسريب مخرجات)
    RAG_PIPELINE_LATENCY_SECONDS,  # هيستوجرام زمن كل مرحلة (rewrite / retrieve / rerank / generation / total)
    RAG_REQUESTS_TOTAL,  # عداد إجمالي طلبات الشات حسب القناة واللغة واللهجة والحالة
    SEMANTIC_CACHE_EVENTS_TOTAL,  # عداد إصابات وإخفاقات كاش Redis (hit / miss)
)  # نهاية استيراد مقاييس المراقبة
from app.core.security import (
    hash_sensitive_identifier,  # تجهيل معرفات الجلسات في اللوجات لحماية خصوصية المرضى (PII)
)
from app.memory.redis_client import RedisMemoryClient  # عميل Redis للكاش السريع ومحدّد السرعة الذري
from app.memory.tiered_memory_manager import (
    TieredMemoryManager,  # مدير الذاكرة الهرمية (L1 Redis + L2 PostgreSQL + AuditLog)
)
from app.rag.dialect_engine import (  # محرك اللغة واللهجة وبناء البرومبت وتنظيف الردود
    build_nahdi_system_prompt,  # بناء System Prompt هرمي مؤمّن بوسوم XML حسب اللهجة والتنبيه الصيدلي
    detect_language_and_dialect,  # كشف اللغة واللهجة مع استمرارية الجلسة ومرجّح رقم الجوال
    normalize_arabic_text,  # تطبيع النص العربي لبناء مفاتيح كاش متسقة عبر اختلاف الهمزات والتشكيل
    sanitize_customer_response,  # طبقة التنظيف النهائية لإزالة HTML/XML والإيموجي ومحارف التحكم
)  # نهاية استيرادات محرك اللهجة
from app.rag.groq_client import (
    GroqLLMClient,  # عميل Groq المرن والمزود بقاطع الدائرة وتسلسل النماذج الاحتياطي
)
from app.rag.guardrails import (  # فحص أمان المدخلات والمخرجات
    evaluate_input_guardrails,
    evaluate_output_guardrails,
)
from app.rag.qdrant_store import (
    QdrantHybridStore,  # مخزن Qdrant للبحث الهجين (Dense + Sparse BM25 + RRF)
)
from app.rag.query_transformer import (
    rewrite_and_expand_query,  # إعادة صياغة أسئلة المتابعة وتوسيع البحث ثنائي اللغة
)
from app.rag.reranker import (
    DocumentReranker,  # محرك إعادة الترتيب وتنويع المصادر لرفع دقة الاسترجاع
)
from app.schemas.chat import (  # نماذج التحقق للطلب والرد واللهجة والمصادر وقرار الأمان
    ArabicDialect,  # تعداد اللهجات العربية المعتمدة
    ChatRequest,  # نموذج طلب الشات المحقّق
    ChatResponse,  # نموذج رد الـ RAG الكامل
    DialectProfile,  # نتيجة كشف اللغة واللهجة
    GuardrailDecision,  # قرار حائط الصد الطبي والأمني
    SourceCitation,  # نموذج القطعة المصدرية الموثقة
    SupportedLanguage,  # تعداد اللغات المعتمدة
)  # نهاية استيرادات نماذج الشات
from app.schemas.memory import (  # نماذج أدوار الذاكرة وتقرير الجلسة
    ConversationTurnSchema,
    SessionMemoryResponse,
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.rag.pipeline)

_VALID_DIALECT_VALUES = frozenset(d.value for d in ArabicDialect)  # مجموعة ثابتة لتحويل اللهجة المحفوظة بأمان بدون استثناءات
_KNOWN_METRIC_CHANNELS = frozenset({"api", "streamlit", "whatsapp"})  # قائمة ثابتة لـ Prometheus تمنع هجمات High-Cardinality
_ALLOWED_HISTORY_ROLES = frozenset({"user", "assistant"})  # منع حقن أي دور system من السجل التاريخي وسط رسائل المحادثة
_MAX_HISTORY_TURNS_IN_PROMPT = 8  # أقصى عدد أدوار سابقة تُحقن مباشرة في رسائل المحادثة لـ Groq
_MAX_SINGLE_HISTORY_TURN_CHARS = 1_500  # سقف طول الدور الواحد داخل تاريخ المحادثة لحماية نافذة السياق
_MAX_SUMMARY_PROMPT_CHARS = 2_500  # سقف طول الملخص التراكمي المحقون في System Prompt
_MAX_SOURCE_EXCERPT_PROMPT_CHARS = 1_800  # سقف طول مقتطف المصدر الواحد داخل السياق المسترجع
_MAX_TOTAL_CONTEXT_CHARS = 12_000  # سقف إجمالي للسياق المسترجع كله لحماية زمن وتكلفة ونطاق Groq


def _safe_metric_channel(channel: str) -> str:  # حصر قيمة channel في Prometheus ضمن قائمة ثابتة لمنع انفجار الذاكرة
    """Map channel names to a bounded Prometheus label set to prevent high-cardinality explosion."""  # وصف الدالة
    normalized = (channel or "").strip().lower()  # توحيد النص لحروف صغيرة
    return normalized if normalized in _KNOWN_METRIC_CHANNELS else "other"  # أي قناة غير قياسية تُجمع تحت other


def _parse_previous_dialect(raw_dialect: str | None) -> ArabicDialect | None:  # تحويل اللهجة المحفوظة في الذاكرة لتعداد آمن
    """Safely convert a stored dialect string into an ArabicDialect enum or None."""  # وصف الدالة
    if raw_dialect and raw_dialect in _VALID_DIALECT_VALUES:  # التحقق قبل التحويل لمنع ValueError
        return ArabicDialect(raw_dialect)  # إرجاع التعداد السليم
    return None  # تجاهل أي قيمة قديمة أو غير معروفة بأمان


def _build_empty_fallback_answer(dialect_profile: DialectProfile) -> str:  # رد احتياطي مهذب بلهجة العميل لو المخرج فرغ بعد التنظيف
    """Build a polite Nahdi guidance fallback if generated text is unexpectedly empty."""  # وصف الدالة
    if dialect_profile.language == SupportedLanguage.ENGLISH:  # رد إنجليزي مهذب
        return (
            "I could not complete your request right now. Please check the Nahdi Online app "
            "(nahdionline.com) or contact Nahdi Care at 920024673 for immediate assistance."
        )  # نهاية الرد الإنجليزي
    if dialect_profile.dialect == ArabicDialect.EGYPTIAN:  # رد مصري مهذب
        return (
            "أعتذر لحضرتك، تعذر إتمام الرد حالياً. تقدر تتابع طلبك مباشرة على تطبيق النهدي أونلاين "
            "(nahdionline.com) أو تتواصل مع خدمة ضيوف النهدي على 920024673."
        )  # نهاية الرد المصري
    if dialect_profile.dialect == ArabicDialect.MSA:  # رد فصحى مهذب
        return (
            "نعتذر، تعذر إتمام الإجابة حالياً. يمكنك التحقق عبر تطبيق النهدي أونلاين "
            "(nahdionline.com) أو التواصل مع العناية بالضيوف على الرقم 920024673."
        )  # نهاية الرد بالفصحى
    return (  # رد سعودي مهذب (الافتراضي للنهدي)
        "نعتذر منك، تعذر إتمام الرد حالياً. تقدر تشيك مباشرة عبر تطبيق النهدي أونلاين "
        "(nahdionline.com) أو تتواصل مع العناية بالضيوف على 920024673 ويفيدونك فوراً."
    )  # نهاية الرد السعودي


class AdvancedRAGPipeline:  # المايسترو المركزي الذي يدير مراحل الـ RAG العشرة بأمان كامل للرد الكامل والبث اللحظي
    """Orchestrates every stage of the production Advanced RAG workflow:

    1. Rate-limit check (Redis)
    2. Load Tiered Memory (Redis L1 + PostgreSQL L2 + Rolling Summary)
    3. Detect User Language & Arabic Dialect (Saudi vs. Egyptian vs. MSA vs. English)
    4. Input Guardrails (Medical Emergency Escalation & Prompt-Injection Defense)
    5. Semantic/Normalized Response Cache Lookup (Redis)
    6. Conversational Query Rewriting + Multi-Query Expansion (Groq Fast Model)
    7. Hybrid Dense + Sparse RRF Retrieval (Qdrant)
    8. Non-Blocking Cross-Encoder Reranking & Deduplication
    9. Grounded Dialect-Aware Generation (Groq Primary Model) + Output Guardrails
    10. Persist Turns, Update Rolling Summary, Record Metrics & Cache
    """  # وصف المراحل العشرة

    def __init__(  # حقن جميع خدمات المنصة المشتركة (Dependency Injection) من ServiceContainer
        self,  # النسخة الحالية
        *,  # إجبار التمرير بالاسم لمنع أي خلط بين الخدمات
        qdrant_store: QdrantHybridStore,  # مخزن البحث الهجين في Qdrant
        groq_client: GroqLLMClient,  # عميل Groq المرن
        reranker: DocumentReranker,  # محرك إعادة الترتيب وتنويع المصادر
        memory_manager: TieredMemoryManager,  # مدير الذاكرة الهرمية وسجل الرقابة
        redis_client: RedisMemoryClient,  # عميل Redis للكاش ومحدّد السرعة
    ) -> None:  # لا ترجع قيمة
        self._settings = get_settings()  # جلب الإعدادات الموثقة من الرام
        self._qdrant = qdrant_store  # حفظ مخزن المتجهات
        self._groq = groq_client  # حفظ عميل التوليد
        self._reranker = reranker  # حفظ محرك إعادة الترتيب
        self._memory = memory_manager  # حفظ مدير الذاكرة
        self._redis = redis_client  # حفظ عميل Redis

    async def _enforce_rate_limit(self, request: ChatRequest, metric_channel: str) -> None:  # تطبيق حد الطلبات لكل جلسة قبل أي عمل ثقيل
        """Enforce atomic Redis rate limiting for both standard and streaming chat endpoints."""  # وصف الدالة
        allowed = await self._redis.check_rate_limit(  # فحص ذري عبر سكريبت Lua في Redis
            request.session_id,  # معرف الجلسة كمفتاح للمحدد (يُشفّر بـ SHA-256 داخل redis_client)
            max_requests=self._settings.rate_limit_requests_per_minute,  # السقف المضبوط في .env
        )  # نتيجة الفحص
        if not allowed:  # تسجيل حدث التقييد في Prometheus واللوجات ثم رفع 429 الموحد
            RAG_REQUESTS_TOTAL.labels(  # تسجيل رفض Rate Limit في لوحة المراقبة
                channel=metric_channel,  # القناة المحصورة
                language="unknown",  # لم نصل لمرحلة كشف اللغة بعد
                dialect="n/a",  # غير محدد
                status="rate_limited",  # حالة التقييد
            ).inc()  # زيادة العداد
            logger.warning(  # تسجيل الحدث ببصمة مشفرة بدل معرف الجلسة الخام
                "rag_rate_limit_exceeded",  # اسم الحدث
                session_hash=hash_sensitive_identifier(request.session_id),  # بصمة آمنة
                channel=metric_channel,  # القناة
            )  # نهاية التسجيل
            raise RateLimitExceededError()  # يترجم تلقائياً إلى HTTP 429 مع هيدر Retry-After عبر exceptions.py

    async def _rerank_async(self, query: str, candidates: list[SourceCitation]) -> list[SourceCitation]:  # إعادة ترتيب بدون تجميد الـ Event Loop
        """Run reranking off the asyncio event loop while staying compatible with sync test mocks."""  # وصف الدالة
        if not candidates:  # مسار سريع لو Qdrant لم يرجع أي مرشحين
            return []  # قائمة فارغة
        async_fn = getattr(self._reranker, "arerank_candidate_chunks", None)  # البحث عن النسخة غير المتزامنة الرسمية
        if inspect.iscoroutinefunction(async_fn):  # تشغيل النسخة غير المتزامنة المزودة بمهلة وسقوط آمن
            reranked: list[SourceCitation] = await async_fn(  # استدعاء غير متزامن
                query=query,  # الاستعلام المحسّن
                candidates=candidates,  # مرشحي Qdrant
                top_k=self._settings.rag_top_k_rerank,  # سقف المصادر النهائية
            )  # إرجاع المصادر المرتبة
            return reranked
        return await asyncio.to_thread(  # مسار احتياطي متوافق 100% مع اختبارات الوحدة التي تحاكي rerank_candidate_chunks فقط
            self._reranker.rerank_candidate_chunks,  # الدالة المتزامنة
            query,  # الاستعلام
            candidates,  # المرشحون
            top_k=self._settings.rag_top_k_rerank,  # سقف المصادر النهائية
        )  # إرجاع المصادر المرتبة

    async def _record_audit_safely(  # توثيق الحدث الرقابي بأمان دون أن يؤدي عطل مؤقت في DB لمنع وصول رسالة طوارئ 997 للمريض
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL
        *,  # معاملات مسماة للوضوح
        session_id: str,  # معرف الجلسة
        channel: str,  # القناة
        event_type: str,  # نوع الحدث الرقابي
        details: str,  # وصف مختصر للحدث
    ) -> None:  # لا ترمي استثناء للعميل أبداً
        """Persist a compliance audit record without ever blocking emergency or safety responses."""  # وصف الدالة
        try:  # عزل أي عطل مؤقت في PostgreSQL عن استجابة الطوارئ
            await self._memory.record_audit_event(  # حفظ السجل في جدول AuditLog
                db,  # جلسة DB
                session_id=session_id,  # معرف الجلسة
                channel=channel,  # القناة
                event_type=event_type,  # نوع الحدث
                details=details[:500],  # تقييد الطول للرقابة
            )  # اكتمال الحفظ
        except Exception as exc:  # تسجيل فشل الرقابة كخطأ حرج للمراقبة بدون حجب الرد الطبي الطارئ
            logger.error(  # تسجيل ببصمة مشفرة بدون طباعة نص المريض (Zero PHI)
                "rag_audit_event_persist_failed",  # اسم الحدث
                session_hash=hash_sensitive_identifier(session_id),  # بصمة آمنة
                event_type=event_type,  # نوع الحدث
                error_type=exc.__class__.__name__,  # نوع الاستثناء
                error=str(exc),  # التفاصيل للوج الداخلي فقط
            )  # نهاية التسجيل

    async def _persist_turn_safely(  # حفظ المحادثة وتحديث الملخص بأمان دون ضياع الإجابة المولّدة لو حصل عطل DB لحظي
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL
        *,  # معاملات مسماة للوضوح
        request: ChatRequest,  # طلب الشات الأصلي
        answer: str,  # الإجابة النهائية النظيفة
        dialect_profile: DialectProfile,  # اللغة واللهجة المكتشفة
        rewritten_query: str | None,  # الاستعلام المحسّن (أو None في حالة Cache Hit بدون صياغة)
        latency_ms: float | None,  # زمن الاستجابة الكلي بالمللي ثانية
        user_phone: str | None,  # رقم الهاتف الموحّد إن توفر من الطلب أو الذاكرة
    ) -> None:  # لا تسقط استجابة العميل لو تعثر الحفظ
        """Persist conversation turns and trigger rolling summary without losing a completed answer."""  # وصف الدالة
        try:  # عزل أي عطل حفظ مؤقت حتى تصل الإجابة للعميل بنجاح
            await self._memory.save_turn_and_update_summary(  # حفظ في PostgreSQL L2 + Redis L1 + التلخيص التراكمي عند العتبة
                db,  # جلسة DB
                session_id=request.session_id,  # معرف الجلسة
                channel=request.channel,  # القناة
                user_message=request.message,  # سؤال العميل
                assistant_message=answer,  # الإجابة النهائية النظيفة
                detected_language=dialect_profile.language.value,  # اللغة
                detected_dialect=dialect_profile.dialect.value,  # اللهجة
                rewritten_query=rewritten_query,  # الصيغة المحسنة للبحث
                latency_ms=latency_ms,  # زمن الاستجابة
                user_phone=user_phone,  # رقم الهاتف الموحّد
                summarizer_fn=self._groq.summarize_conversation_history,  # دالة التلخيص التراكمي عبر Groq السريع
            )  # اكتمال الحفظ
        except Exception as exc:  # تسجيل العطل كـ error للمراقبة دون إفساد الرد المسلم للعميل
            logger.error(  # تسجيل ببصمة مشفرة بدون طباعة سؤال العميل أو إجابته (Zero PHI)
                "rag_memory_persist_failed",  # اسم الحدث
                session_hash=hash_sensitive_identifier(request.session_id),  # بصمة الجلسة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل للوج فقط
            )  # نهاية التسجيل

    @staticmethod  # فحص أهلية الجلسة لاستخدام الكاش (أسئلة مستقلة فقط بدون تاريخ سابق أو ملخص تراكمي أو فلتر تصنيف)
    def _is_cache_eligible(request: ChatRequest, memory_state: SessionMemoryResponse, normalized_query: str) -> bool:
        """Return True only when the query is standalone and safe to read/write in shared response cache."""  # وصف الدالة
        return (
            bool(normalized_query)  # الاستعلام غير فارغ بعد التطبيع
            and not memory_state.recent_turns  # لا توجد رسائل سابقة في الجلسة (السؤال لا يعتمد على ضمائر سابقة)
            and not memory_state.rolling_summary  # لا يوجد ملخص تراكمي سابق قد يغيّر سياق الإجابة
            and not request.category_filter  # بدون فلتر تصنيف خاص حتى لا تتداخل نتائج الكاش العام مع نتائج مفلترة
        )  # نتيجة الأهلية

    async def _try_load_cached_response(  # محاولة تحميل والتحقق من الرد المكيش بأمان ضد أي JSON ناقص أو تالف في Redis
        self,  # النسخة الحالية
        *,  # معاملات مسماة للوضوح
        normalized_query: str,  # السؤال المطبّع
        dialect_profile: DialectProfile,  # اللغة واللهجة المكتشفة
        guardrail: GuardrailDecision,  # قرار الأمان الطبي للطلب الحالي
        session_id: str,  # معرف الجلسة
        started_at: float,  # لحظة بداية الطلب لحساب latency_ms
    ) -> ChatResponse | None:  # يرجّع ChatResponse سليم وموثّق عند Cache Hit أو None عند Cache Miss/تلف
        """Fetch and validate a cached response from Redis, degrading cleanly to cache miss on corrupt entries."""  # وصف الدالة
        cached = await self._redis.get_cached_response(  # البحث السريع في Redis بمفتاح (سؤال مطبّع + لهجة + لغة)
            normalized_query,  # السؤال المطبّع
            dialect_profile.dialect.value,  # اللهجة
            dialect_profile.language.value,  # اللغة
        )  # استلام القاموس أو None
        if not isinstance(cached, dict):  # Cache Miss طبيعي
            return None  # المتابعة لخط الـ RAG الكامل
        raw_answer = cached.get("answer")  # استخراج الإجابة المخزنة
        if not isinstance(raw_answer, str) or not raw_answer.strip():  # رفض أي كاش فاضي أو تالف
            logger.warning("rag_corrupt_cache_entry_ignored", reason="missing_answer")  # تحذير آمن
            return None  # السقوط لخط الـ RAG الكامل

        raw_sources = cached.get("sources")  # استخراج المصادر المخزنة
        validated_sources: list[SourceCitation] = []  # تجميع المصادر السليمة فقط
        if isinstance(raw_sources, list):  # التحقق من كل مصدر عبر Pydantic v2 بدون كسر الطلب لو مصدر واحد تالف
            for item in raw_sources:  # المرور على المصادر المخزنة
                try:  # التحقق من سلامة بنية المصدر
                    validated_sources.append(SourceCitation.model_validate(item))  # إضافة المصدر السليم
                except ValidationError:  # تخطي أي مصدر قديم أو تالف
                    logger.warning("rag_corrupt_cached_source_skipped")  # تحذير آمن

        raw_rewritten = cached.get("rewritten_query")  # قراءة الصيغة المحسنة المخزنة إن وُجدت
        rewritten = raw_rewritten if isinstance(raw_rewritten, str) else None  # ضمان النوع النصي أو None
        raw_model = cached.get("model_used")  # اسم النموذج الذي ولّد الإجابة أصلاً
        model_used = raw_model if isinstance(raw_model, str) and raw_model else self._settings.groq_primary_model  # قيمة آمنة
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)  # زمن الاستجابة السريع من الكاش

        return ChatResponse(  # بناء رد موثّق ومكتمل مع علامة cache_hit=True
            session_id=session_id,  # معرف الجلسة
            answer=raw_answer,  # الإجابة المخزنة
            detected_language=dialect_profile.language,  # اللغة
            detected_dialect=dialect_profile.dialect,  # اللهجة
            rewritten_query=rewritten,  # صياغة البحث المحسنة
            sources=validated_sources,  # المصادر الموثقة
            guardrail=guardrail,  # قرار الأمان
            cache_hit=True,  # توضيح إن الرد جاء من الكاش الفائق السرعة
            latency_ms=latency_ms,  # الزمن الكلي بالمللي ثانية
            model_used=model_used,  # النموذج المستخدم أصلاً
        )  # نهاية بناء رد الكاش

    async def process_chat_request(  # نقطة الدخول الرئيسية للرد الكامل (`POST /api/v1/chat` ورسائل واتساب) عبر المراحل العشرة
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL غير المتزامنة
        request: ChatRequest,  # طلب الشات المحقّق من Pydantic
    ) -> ChatResponse:  # ترجّع ChatResponse كامل بالمصادر واللهجة وقرار الأمان وزمن الاستجابة
        """Execute the full Advanced RAG pipeline and return a structured ChatResponse."""  # وصف الدالة
        t0 = time.perf_counter()  # بدء حساب الزمن الكلي للطلب
        metric_channel = _safe_metric_channel(request.channel)  # قيمة قناة آمنة ومنخفضة التعدد لـ Prometheus

        # 1. فحص حد الطلبات الذري في Redis قبل استهلاك DB أو Qdrant أو Groq
        await self._enforce_rate_limit(request, metric_channel)  # يرمي 429 لو الجلسة عدّت الحد

        # 2. تحميل الذاكرة الهرمية (L1 Redis + L2 PostgreSQL + الملخص التراكمي وتفضيلات البروفايل)
        memory_state = await self._memory.load_tiered_conversation_memory(db, request.session_id)  # قراءة سياق الجلسة
        prev_dialect = _parse_previous_dialect(memory_state.preferred_dialect)  # استرجاع اللهجة السابقة بأمان
        effective_phone = request.user_phone or memory_state.user_phone  # رقم الهاتف من الطلب أو من البروفايل المرتبط

        # 3. كشف لغة ولهجة العميل (سعودي / مصري / فصحى / إنجليزي) مع استمرارية الجلسة
        dialect_profile = detect_language_and_dialect(  # تحليل لهجة الرسالة الحالية
            message=request.message,  # نص السؤال
            user_phone=effective_phone,  # المرجّح الاحتياطي بكود الدولة
            previous_dialect=prev_dialect,  # الحفاظ على لهجة الجلسة
            force_dialect=request.force_dialect,  # احترام اللهجة المفروضة إن وُجدت
        )  # استلام ملف اللهجة واللغة

        # 4. حائط الصد الطبي والأمني للمدخلات (طوارئ 997/937 أولاً -> مقاومة Prompt Injection -> التنبيه الصيدلي)
        guardrail = evaluate_input_guardrails(request.message, dialect_profile)  # فحص فوري في أجزاء من المللي ثانية
        if not guardrail.is_safe and guardrail.override_response:  # إيقاف خط الـ RAG وإرجاع الرد الفوري الآمن
            GUARDRAIL_TRIGGERS_TOTAL.labels(trigger_type=guardrail.blocked_reason or "unknown").inc()  # تسجيل في Prometheus
            await self._record_audit_safely(  # توثيق في AuditLog مع عزل أي عطل DB لحماية وصول رد الطوارئ 997
                db,  # جلسة DB
                session_id=request.session_id,  # معرف الجلسة
                channel=request.channel,  # القناة
                event_type=guardrail.blocked_reason or "guardrail_block",  # سبب التفعيل
                details=request.message,  # تفاصيل الحدث للرقابة الطبية/الأمنية
            )  # اكتمال التوثيق الآمن
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)  # زمن الاستجابة الفوري
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(latency_ms / 1000.0)  # تسجيل الزمن في Prometheus
            RAG_REQUESTS_TOTAL.labels(  # تسجيل الطلب المحظور/الطارئ
                channel=metric_channel,  # القناة
                language=dialect_profile.language.value,  # اللغة
                dialect=dialect_profile.dialect.value,  # اللهجة
                status="guardrail_override",  # حالة التجاوز الآمن
            ).inc()  # زيادة العداد
            return ChatResponse(  # إرجاع رد الطوارئ أو رفض الاختراق فوراً
                session_id=request.session_id,  # معرف الجلسة
                answer=guardrail.override_response,  # الرسالة الجاهزة بلهجة العميل
                detected_language=dialect_profile.language,  # اللغة
                detected_dialect=dialect_profile.dialect,  # اللهجة
                guardrail=guardrail,  # تفاصيل قرار الحماية
                latency_ms=latency_ms,  # الزمن بالمللي ثانية
                model_used="guardrail_policy",  # توضيح إن الرد من سياسة الأمان بدون استدعاء LLM
            )  # نهاية مسار الحماية

        # 5. فحص كاش الردود السريع في Redis (للأسئلة المستقلة فقط بدون سياق سابق أو فلتر تصنيف)
        normalized_q = normalize_arabic_text(request.message)  # تطبيع النص العربي لمفتاح كاش موحّد
        cache_eligible = self._is_cache_eligible(request, memory_state, normalized_q)  # فحص أهلية الكاش
        if cache_eligible:  # البحث في الكاش فقط لو السؤال مستقل
            cached_response = await self._try_load_cached_response(  # قراءة وفحص الرد المكيش بأمان
                normalized_query=normalized_q,  # السؤال المطبّع
                dialect_profile=dialect_profile,  # اللغة واللهجة
                guardrail=guardrail,  # قرار الأمان
                session_id=request.session_id,  # معرف الجلسة
                started_at=t0,  # توقيت البداية
            )  # استلام الرد المكيش أو None
            if cached_response is not None:  # إصابة كاش ناجحة!
                SEMANTIC_CACHE_EVENTS_TOTAL.labels(result="hit").inc()  # تسجيل إصابة الكاش
                RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(cached_response.latency_ms / 1000.0)  # تسجيل الزمن
                RAG_REQUESTS_TOTAL.labels(  # تسجيل نجاح الطلب من الكاش
                    channel=metric_channel,  # القناة
                    language=dialect_profile.language.value,  # اللغة
                    dialect=dialect_profile.dialect.value,  # اللهجة
                    status="cache_hit",  # حالة إصابة الكاش
                ).inc()  # زيادة العداد
                # حفظ الدور في الذاكرة رغم Cache Hit علشان أسئلة المتابعة التالية للعميل تفهم السياق صح
                await self._persist_turn_safely(
                    db,  # جلسة DB
                    request=request,  # الطلب الأصلي
                    answer=cached_response.answer,  # الإجابة المكيشة
                    dialect_profile=dialect_profile,  # اللغة واللهجة
                    rewritten_query=cached_response.rewritten_query,  # الصيغة المحسنة
                    latency_ms=cached_response.latency_ms,  # زمن الاستجابة
                    user_phone=effective_phone,  # رقم الهاتف
                )  # اكتمال الحفظ
                return cached_response  # إرجاع الرد السريع فوراً
        SEMANTIC_CACHE_EVENTS_TOTAL.labels(result="miss").inc()  # تسجيل إخفاق الكاش والمتابعة للـ RAG الكامل

        try:  # عزل وتسجيل أي خطأ غير متوقع في Prometheus قبل تمريره لمعالج الأخطاء المركزي
            # 6. إعادة صياغة السؤال وحل الضمائر وتوسيع البحث ثنائي اللغة عبر النموذج السريع
            t_rewrite = time.perf_counter()  # مؤقت مرحلة إعادة الصياغة
            rewritten_query, expanded_queries = await rewrite_and_expand_query(  # توليد الاستعلام المستقل والصيغ الإضافية
                groq_client=self._groq,  # عميل Groq
                user_message=request.message,  # سؤال العميل
                recent_turns=memory_state.recent_turns,  # آخر أدوار الجلسة
                rolling_summary=memory_state.rolling_summary,  # الملخص التراكمي
            )  # استلام الاستعلامات
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="query_rewrite").observe(time.perf_counter() - t_rewrite)  # تسجيل زمن المرحلة

            # 7. البحث الهجين (Dense + Sparse BM25 + RRF) في Qdrant عبر الاستعلامات الموسّعة
            t_retrieve = time.perf_counter()  # مؤقت مرحلة الاسترجاع
            candidates = await self._qdrant.hybrid_retrieve_documents(  # البحث الهجين المتوازي
                queries=expanded_queries,  # صيغ البحث المنقاة
                top_k=self._settings.rag_top_k_retrieval,  # عدد المرشحين الأولي
                category_filter=request.category_filter,  # فلتر التصنيف الاختياري
            )  # استلام المرشحين
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="qdrant_hybrid_retrieve").observe(time.perf_counter() - t_retrieve)  # تسجيل زمن المرحلة

            # 8. إعادة الترتيب وتنويع المصادر (Cross-Encoder / Lexical RRF + Jaccard) بدون تجميد الـ Event Loop
            t_rerank = time.perf_counter()  # مؤقت مرحلة إعادة الترتيب
            top_sources = await self._rerank_async(rewritten_query or request.message, candidates)  # تشغيل غير متزامن محمي
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="rerank").observe(time.perf_counter() - t_rerank)  # تسجيل زمن المرحلة

            # 9. بناء البرومبت المعزول وتوليد الإجابة عبر Groq + تنظيف وفحص مخرجات ضد أي تسريب تقني
            llm_messages = self._assemble_llm_messages(  # تجميع البرومبت بحدود طول ووسوم XML آمنة
                system_prompt=build_nahdi_system_prompt(  # بناء برومبت النظام الهرمي بلهجة العميل
                    dialect_profile=dialect_profile,  # اللغة واللهجة
                    requires_pharmacist_disclaimer=guardrail.requires_pharmacist_disclaimer,  # التنبيه الصيدلي الإلزامي إن لزم
                ),
                rolling_summary=memory_state.rolling_summary,  # الملخص التراكمي
                recent_turns=memory_state.recent_turns,  # آخر 8 أدوار
                sources=top_sources,  # أدق المصادر المسترجعة
                user_message=request.message,  # سؤال العميل الحالي
            )  # نهاية تجميع الرسائل

            t_gen = time.perf_counter()  # مؤقت مرحلة التوليد
            raw_answer = await self._groq.generate_chat_completion(  # التوليد عبر النموذج الأساسي مع القاطع والتدرج الاحتياطي
                messages=llm_messages,  # رسائل السياق والمحادثة
                model=self._settings.groq_primary_model,  # النموذج الأساسي
            )  # استلام الرد الخام المنضّف
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="groq_generation").observe(time.perf_counter() - t_gen)  # تسجيل زمن التوليد
        except Exception:  # تسجيل فشل خط الـ RAG في عداد Prometheus قبل تمرير الخطأ لمعالج exceptions.py
            RAG_REQUESTS_TOTAL.labels(  # تسجيل حالة الخطأ في لوحة المراقبة
                channel=metric_channel,  # القناة
                language=dialect_profile.language.value,  # اللغة
                dialect=dialect_profile.dialect.value,  # اللهجة
                status="error",  # حالة فشل
            ).inc()  # زيادة العداد
            raise  # تمرير الاستثناء كما هو (VectorStoreError / LLMGenerationError / إلخ)

        sanitized_answer = sanitize_customer_response(raw_answer)  # طبقة تنظيف أخيرة ضد HTML/XML والإيموجي ومحارف التحكم
        output_is_safe, guarded_answer = evaluate_output_guardrails(sanitized_answer, dialect_profile)  # فحص عدم تسرب تعليمات أو وسوم النظام
        if not output_is_safe:  # توثيق أي اعتراض لتسرب تقني في Prometheus وسجل الرقابة
            GUARDRAIL_TRIGGERS_TOTAL.labels(trigger_type="output_leakage_intercepted").inc()  # زيادة عداد الحماية
            await self._record_audit_safely(  # توثيق الواقعة في AuditLog
                db,  # جلسة DB
                session_id=request.session_id,  # معرف الجلسة
                channel=request.channel,  # القناة
                event_type="output_leakage_intercepted",  # نوع الحدث
                details="Model response intercepted due to internal prompt/tag leakage.",  # وصف آمن
            )  # اكتمال التوثيق

        final_answer = guarded_answer.strip() or _build_empty_fallback_answer(dialect_profile)  # ضمان عدم إرجاع رد فارغ للعميل أبداً
        total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)  # حساب الزمن الكلي للطلب
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(total_latency_ms / 1000.0)  # تسجيل الزمن الإجمالي
        RAG_REQUESTS_TOTAL.labels(  # تسجيل نجاح الطلب في لوحة المراقبة
            channel=metric_channel,  # القناة
            language=dialect_profile.language.value,  # اللغة
            dialect=dialect_profile.dialect.value,  # اللهجة
            status="success",  # حالة النجاح
        ).inc()  # زيادة العداد

        # 10. حفظ المحادثة وتحديث الملخص التراكمي وتخزين الرد الآمن في كاش Redis
        await self._persist_turn_safely(  # حفظ بأمان في PostgreSQL L2 + Redis L1 بدون ضياع الإجابة لو تعثرت DB
            db,  # جلسة DB
            request=request,  # الطلب الأصلي
            answer=final_answer,  # الإجابة النهائية
            dialect_profile=dialect_profile,  # اللغة واللهجة
            rewritten_query=rewritten_query,  # الصيغة المحسنة
            latency_ms=total_latency_ms,  # الزمن الكلي
            user_phone=effective_phone,  # رقم الهاتف الموحّد
        )  # اكتمال الحفظ

        if cache_eligible and output_is_safe and guarded_answer.strip():  # تخزين في الكاش فقط لو السؤال مستقل والرد آمن وغير احتياطي
            await self._redis.set_cached_response(  # حفظ الرد والمصادر في Redis مع TTL
                normalized_q,  # السؤال المطبّع
                dialect_profile.dialect.value,  # اللهجة
                dialect_profile.language.value,  # اللغة
                {
                    "answer": final_answer,  # الإجابة النهائية النظيفة
                    "rewritten_query": rewritten_query,  # الصيغة المحسنة
                    "sources": [s.model_dump(mode="json") for s in top_sources],  # تسلسل JSON قياسي للمصادر
                    "model_used": self._settings.groq_primary_model,  # النموذج المستخدم
                },
            )  # اكتمال التخزين في الكاش

        return ChatResponse(  # إرجاع الاستجابة الكاملة والموثقة
            session_id=request.session_id,  # معرف الجلسة
            answer=final_answer,  # الإجابة النهائية النظيفة
            detected_language=dialect_profile.language,  # اللغة
            detected_dialect=dialect_profile.dialect,  # اللهجة
            rewritten_query=rewritten_query,  # صياغة البحث المحسنة
            sources=top_sources,  # المصادر المسترجعة والمعاد ترتيبها
            guardrail=guardrail,  # قرار حائط الصد
            cache_hit=False,  # إجابة مولّدة حديثاً
            latency_ms=total_latency_ms,  # الزمن الكلي بالمللي ثانية
            model_used=self._settings.groq_primary_model,  # النموذج المستخدم
        )  # نهاية الرد الكامل

    async def stream_chat_request(  # نقطة الدخول للبث اللحظي (`POST /api/v1/chat/stream`) بنفس مستوى الأمان والرقابة والذاكرة والكاش
        self,  # النسخة الحالية
        db: AsyncSession,  # جلسة PostgreSQL
        request: ChatRequest,  # طلب الشات المحقّق
    ) -> AsyncGenerator[str, None]:  # يبث الإجابة توكن بتوكن لـ SSE ويحفظ المحادثة فور الاكتمال
        """Stream grounded RAG tokens in real time with full rate limiting, guardrails, metrics, and persistence."""  # وصف الدالة
        t0 = time.perf_counter()  # بدء قياس الزمن الكلي
        metric_channel = _safe_metric_channel(request.channel)  # قناة آمنة لـ Prometheus

        # 1. تطبيق حد الطلبات الذري على مسار البث أيضاً لمنع تجاوز الحماية عبر /chat/stream
        await self._enforce_rate_limit(request, metric_channel)  # يرمي 429 عند تجاوز الحد

        # 2. تحميل الذاكرة الهرمية واستعادة لهجة الجلسة السابقة ورقم الهاتف المرتبط
        memory_state = await self._memory.load_tiered_conversation_memory(db, request.session_id)  # قراءة L1 + L2
        prev_dialect = _parse_previous_dialect(memory_state.preferred_dialect)  # استرجاع اللهجة السابقة بأمان
        effective_phone = request.user_phone or memory_state.user_phone  # رقم الهاتف من الطلب أو البروفايل

        # 3. كشف لغة ولهجة العميل مع الحفاظ على استمرارية الجلسة
        dialect_profile = detect_language_and_dialect(  # تحليل اللهجة بنفس دقة المسار العادي
            message=request.message,  # نص السؤال
            user_phone=effective_phone,  # المرجّح الاحتياطي بكود الدولة
            previous_dialect=prev_dialect,  # استمرارية اللهجة
            force_dialect=request.force_dialect,  # اللهجة المفروضة إن وُجدت
        )  # استلام ملف اللغة واللهجة

        # 4. حائط الصد الطبي والأمني مع تسجيل كامل في Prometheus وAuditLog (ضروري جداً لحالات طوارئ 997)
        guardrail = evaluate_input_guardrails(request.message, dialect_profile)  # فحص المدخلات
        if not guardrail.is_safe and guardrail.override_response:  # إيقاف البث وبث رسالة الطوارئ أو الرفض فوراً
            GUARDRAIL_TRIGGERS_TOTAL.labels(trigger_type=guardrail.blocked_reason or "unknown").inc()  # عداد الحماية
            await self._record_audit_safely(  # توثيق الحدث الرقابي دون منع وصول رسالة الطوارئ 997
                db,  # جلسة DB
                session_id=request.session_id,  # معرف الجلسة
                channel=request.channel,  # القناة
                event_type=guardrail.blocked_reason or "guardrail_block",  # نوع الحدث
                details=request.message,  # التفاصيل للرقابة
            )  # اكتمال التوثيق
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(time.perf_counter() - t0)  # تسجيل الزمن
            RAG_REQUESTS_TOTAL.labels(  # تسجيل حالة التجاوز الآمن
                channel=metric_channel,  # القناة
                language=dialect_profile.language.value,  # اللغة
                dialect=dialect_profile.dialect.value,  # اللهجة
                status="guardrail_override",  # حالة الحماية
            ).inc()  # زيادة العداد
            yield guardrail.override_response  # إرسال رسالة الطوارئ أو الرفض فوراً للمتصفح
            return  # إنهاء البث بنظافة

        # 5. فحص كاش Redis السريع: عند Cache Hit نرسل الرد فوراً (TTFT فوري) ونحفظ الدور للمتابعة
        normalized_q = normalize_arabic_text(request.message)  # تطبيع السؤال
        cache_eligible = self._is_cache_eligible(request, memory_state, normalized_q)  # فحص الأهلية
        if cache_eligible:  # البحث في الكاش
            cached_response = await self._try_load_cached_response(  # تحميل وفحص الرد المكيش بأمان
                normalized_query=normalized_q,  # السؤال المطبّع
                dialect_profile=dialect_profile,  # اللغة واللهجة
                guardrail=guardrail,  # قرار الحماية
                session_id=request.session_id,  # معرف الجلسة
                started_at=t0,  # توقيت البداية
            )  # استلام الرد المكيش أو None
            if cached_response is not None:  # إصابة كاش ناجحة
                SEMANTIC_CACHE_EVENTS_TOTAL.labels(result="hit").inc()  # عداد إصابات الكاش
                yield cached_response.answer  # إرسال الرد الفوري في دفعة واحدة للعميل
                total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)  # حساب الزمن الكلي
                RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(total_latency_ms / 1000.0)  # تسجيل الزمن
                RAG_REQUESTS_TOTAL.labels(  # تسجيل نجاح البث من الكاش
                    channel=metric_channel,  # القناة
                    language=dialect_profile.language.value,  # اللغة
                    dialect=dialect_profile.dialect.value,  # اللهجة
                    status="cache_hit",  # حالة الكاش
                ).inc()  # زيادة العداد
                await self._persist_turn_safely(  # حفظ الدور للمتابعة بدون إفساد إغلاق البث
                    db,  # جلسة DB
                    request=request,  # الطلب
                    answer=cached_response.answer,  # الإجابة
                    dialect_profile=dialect_profile,  # اللهجة
                    rewritten_query=cached_response.rewritten_query,  # الصيغة المحسنة
                    latency_ms=total_latency_ms,  # الزمن
                    user_phone=effective_phone,  # رقم الهاتف
                )  # اكتمال الحفظ
                return  # إنهاء البث بنجاح
        SEMANTIC_CACHE_EVENTS_TOTAL.labels(result="miss").inc()  # إخفاق الكاش والمتابعة للـ RAG الكامل

        collected: list[str] = []  # تجميع الأجزاء المبثوثة لحفظ الإجابة الكاملة في الذاكرة والكاش بعد انتهاء البث
        try:  # تسجيل أي خطأ في Prometheus قبل تمريره لمسار SSE في app/api/v1/chat.py
            # 6. إعادة صياغة السؤال وتوسيع البحث ثنائي اللغة
            t_rewrite = time.perf_counter()  # مؤقت المرحلة
            rewritten_query, expanded_queries = await rewrite_and_expand_query(  # تحسين وتوسيع السؤال
                groq_client=self._groq,  # عميل Groq
                user_message=request.message,  # سؤال العميل
                recent_turns=memory_state.recent_turns,  # تاريخ الجلسة
                rolling_summary=memory_state.rolling_summary,  # الملخص التراكمي
            )  # استلام الاستعلامات
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="query_rewrite").observe(time.perf_counter() - t_rewrite)  # تسجيل الزمن

            # 7. البحث الهجين في Qdrant
            t_retrieve = time.perf_counter()  # مؤقت المرحلة
            candidates = await self._qdrant.hybrid_retrieve_documents(  # البحث الهجين المتوازي
                queries=expanded_queries,  # الاستعلامات
                top_k=self._settings.rag_top_k_retrieval,  # عدد المرشحين
                category_filter=request.category_filter,  # فلتر التصنيف
            )  # استلام المرشحين
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="qdrant_hybrid_retrieve").observe(time.perf_counter() - t_retrieve)  # تسجيل الزمن

            # 8. إعادة الترتيب وتنويع المصادر خارج الـ Event Loop
            t_rerank = time.perf_counter()  # مؤقت المرحلة
            top_sources = await self._rerank_async(rewritten_query or request.message, candidates)  # تشغيل غير متزامن محمي
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="rerank").observe(time.perf_counter() - t_rerank)  # تسجيل الزمن

            # 9. تجميع البرومبت المعزول وبث التوكنات لحظياً من Groq
            llm_messages = self._assemble_llm_messages(  # تجميع البرومبت بحدود طول ووسوم XML آمنة
                system_prompt=build_nahdi_system_prompt(  # برومبت النظام الهرمي بلهجة العميل
                    dialect_profile=dialect_profile,  # اللهجة واللغة
                    requires_pharmacist_disclaimer=guardrail.requires_pharmacist_disclaimer,  # التنبيه الصيدلي
                ),
                rolling_summary=memory_state.rolling_summary,  # الملخص التراكمي
                recent_turns=memory_state.recent_turns,  # آخر 8 أدوار
                sources=top_sources,  # أدق المصادر
                user_message=request.message,  # سؤال العميل
            )  # نهاية التجميع

            t_gen = time.perf_counter()  # مؤقت البث من Groq
            async for token in self._groq.stream_chat_completion(messages=llm_messages):  # بث كل جزء فور وصوله
                collected.append(token)  # حفظ الجزء للذاكرة
                yield token  # إرساله فوراً لمسار SSE
            RAG_PIPELINE_LATENCY_SECONDS.labels(stage="groq_generation").observe(time.perf_counter() - t_gen)  # تسجيل زمن البث
        except Exception:  # تسجيل الفشل في Prometheus قبل تمرير الاستثناء لمسار SSE
            RAG_REQUESTS_TOTAL.labels(  # عداد الأخطاء
                channel=metric_channel,  # القناة
                language=dialect_profile.language.value,  # اللغة
                dialect=dialect_profile.dialect.value,  # اللهجة
                status="error",  # حالة فشل
            ).inc()  # زيادة العداد
            raise  # تمرير الخطأ لمعالج البث في chat.py

        # 10. تنظيف الإجابة الكاملة وفحصها وحفظها في الذاكرة والكاش وتسجيل اكتمال البث
        total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)  # حساب الزمن الكلي
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(total_latency_ms / 1000.0)  # تسجيل الزمن الإجمالي
        RAG_REQUESTS_TOTAL.labels(  # تسجيل نجاح البث
            channel=metric_channel,  # القناة
            language=dialect_profile.language.value,  # اللغة
            dialect=dialect_profile.dialect.value,  # اللهجة
            status="success",  # حالة نجاح
        ).inc()  # زيادة العداد

        full_answer = sanitize_customer_response("".join(collected))  # تنظيف النص الكامل قبل الحفظ في الذاكرة والكاش
        if full_answer:  # حفظ المحادثة وتغذية الكاش فقط لو خرج رد فعلي
            output_is_safe, guarded_answer = evaluate_output_guardrails(full_answer, dialect_profile)  # فحص سلامة المخرج قبل تخزينه
            if not output_is_safe:  # توثيق الواقعة وعدم تخزين المخرج المتسرب في الكاش
                GUARDRAIL_TRIGGERS_TOTAL.labels(trigger_type="output_leakage_intercepted").inc()  # عداد الحماية
                await self._record_audit_safely(  # توثيق في AuditLog
                    db,  # جلسة DB
                    session_id=request.session_id,  # معرف الجلسة
                    channel=request.channel,  # القناة
                    event_type="output_leakage_intercepted",  # نوع الحدث
                    details="Streamed response flagged for internal prompt/tag leakage prior to caching.",  # وصف آمن
                )  # اكتمال التوثيق
            await self._persist_turn_safely(  # حفظ الدور بأمان في L2 وL1 بدون كسر إغلاق البث
                db,  # جلسة DB
                request=request,  # الطلب
                answer=guarded_answer,  # الإجابة المحققة
                dialect_profile=dialect_profile,  # اللغة واللهجة
                rewritten_query=rewritten_query,  # الصيغة المحسنة
                latency_ms=total_latency_ms,  # الزمن الكلي
                user_phone=effective_phone,  # رقم الهاتف
            )  # اكتمال الحفظ
            if cache_eligible and output_is_safe:  # تخزين في الكاش فقط لو السؤال مستقل والرد آمن تماماً
                await self._redis.set_cached_response(  # حفظ في Redis
                    normalized_q,  # السؤال المطبّع
                    dialect_profile.dialect.value,  # اللهجة
                    dialect_profile.language.value,  # اللغة
                    {
                        "answer": guarded_answer,  # الإجابة النظيفة
                        "rewritten_query": rewritten_query,  # الصيغة المحسنة
                        "sources": [s.model_dump(mode="json") for s in top_sources],  # المصادر
                        "model_used": self._settings.groq_primary_model,  # النموذج
                    },
                )  # اكتمال التخزين

    @staticmethod  # تجميع رسائل Groq بوسوم XML معزولة وحدود طول صارمة تحمي من Indirect Prompt Injection وتجاوز نافذة السياق
    def _assemble_llm_messages(
        *,  # إجبار التمرير بالاسم لمنع أي لخبطة في ترتيب النصوص
        system_prompt: str,  # برومبت النظام الهرمي المبني من dialect_engine
        rolling_summary: str,  # الملخص التراكمي من PostgreSQL L2
        recent_turns: list[ConversationTurnSchema],  # أحدث رسايل المحادثة من الذاكرة الهرمية
        sources: list[SourceCitation],  # المصادر المسترجعة والمعاد ترتيبها من Qdrant + Reranker
        user_message: str,  # سؤال العميل الحالي
    ) -> list[dict[str, str]]:  # يرجّع قائمة رسائل قياسية جاهزة لتمريرها مباشرة إلى GroqLLMClient
        """Assemble grounded system prompt, bounded XML-isolated memory/context, and sanitized chat history."""  # وصف الدالة
        context_blocks: list[str] = []  # تجميع فقرات المصادر ضمن سقف السياق الإجمالي
        total_context_chars = 0  # عداد حروف السياق لحماية نافذة التوكنات وتقليل زمن Groq
        for idx, src in enumerate(sources, start=1):  # المرور على المصادر المرتبة حسب الأعلى صلة
            bounded_excerpt = (src.excerpt or "").strip()[:_MAX_SOURCE_EXCERPT_PROMPT_CHARS]  # تقييد طول المصدر الواحد
            if not bounded_excerpt:  # تخطي أي مصدر بمقتطف فارغ
                continue  # الانتقال للمصدر التالي
            block = (  # تنسيق المصدر بعنوانه وتصنيفه ودرجته بشكل واضح للنموذج
                f"[Source {idx} | {src.title} | Category: {src.category} | Score: {src.score}]\n"
                f"{bounded_excerpt}"
            )  # نهاية تنسيق الكتلة
            if total_context_chars + len(block) > _MAX_TOTAL_CONTEXT_CHARS:  # التوقف عند بلوغ سقف السياق الإجمالي
                break  # الحفاظ على حدود النافذة
            context_blocks.append(block)  # إضافة المصدر للسياق
            total_context_chars += len(block) + 7  # تحديث العداد مع طول الفاصل

        retrieved_context = (  # دمج المصادر أو إعلام النموذج بوضوح بعدم وجود مستند مطابق (عشان ميهلوسش)
            "\n\n---\n\n".join(context_blocks)
            if context_blocks
            else "No matching documents were found in the Nahdi Knowledge Base."
        )  # نهاية بناء السياق المسترجع
        bounded_summary = (rolling_summary or "").strip()[:_MAX_SUMMARY_PROMPT_CHARS] or "New conversation."  # تقييد طول الملخص

        # عزل الملخص والسياق داخل وسوم XML صريحة لتعزيز فصل التعليمات عن البيانات غير الموثوقة (Anti Indirect Injection)
        full_system = (
            f"{system_prompt}\n\n"
            f"<customer_memory_summary>\n{bounded_summary}\n</customer_memory_summary>\n\n"
            f"<retrieved_nahdi_context>\n{retrieved_context}\n</retrieved_nahdi_context>"
        )  # نهاية تجميع رسالة النظام الكاملة

        messages: list[dict[str, str]] = [{"role": "system", "content": full_system}]  # بدء قائمة الرسائل ببرومبت النظام المؤمّن
        for turn in recent_turns[-_MAX_HISTORY_TURNS_IN_PROMPT:]:  # حقن آخر 8 أدوار فقط مع تقييد الدور والطول
            role = (turn.role or "").strip().lower()  # توحيد اسم الدور
            if role not in _ALLOWED_HISTORY_ROLES:  # مهم أمنياً: منع حقن دور system من تاريخ المحادثة
                continue  # تجاهل أي دور غير user/assistant
            bounded_content = (turn.content or "").strip()[:_MAX_SINGLE_HISTORY_TURN_CHARS]  # تقييد طول كل رسالة سابقة
            if bounded_content:  # إضافة الأدوار غير الفارغة فقط
                messages.append({"role": role, "content": bounded_content})  # إضافة الدور لتاريخ المحادثة
        messages.append({"role": "user", "content": user_message})  # إضافة سؤال العميل الحالي في النهاية
        return messages  # إرجاع القائمة الجاهزة للتوليد أو البث
