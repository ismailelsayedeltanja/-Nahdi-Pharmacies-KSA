"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/core/metrics.py` ده هو "لوحة عدادات ومؤشرات المراقبة (Prometheus
Observability)" بتاعة منصة صيدليات النهدي بالكامل — بيجمع أرقام الأداء الفورية
اللي بتتسحب عبر مسار `/metrics` وتتعرض في Grafana للتنبيهات والمراقبة الحية:
1) `RAG_REQUESTS_TOTAL`: إجمالي طلبات الشات مقسّمة حسب القناة واللغة واللهجة والحالة.
2) `RAG_PIPELINE_LATENCY_SECONDS`: توزيع زمن الاستجابة (Histogram) لكل مرحلة
   لوحدها (`query_rewrite`, `qdrant_hybrid_retrieve`, `rerank`, `groq_generation`, `total`).
3) `SEMANTIC_CACHE_EVENTS_TOTAL`: نسبة إصابات وإخفاقات كاش Redis (`hit` / `miss`).
4) `GUARDRAIL_TRIGGERS_TOTAL`: عدّاد تفعيل حائط الصد الطبي والأمني (طوارئ 997،
   حقن البرومبت، ومنع تسرب المخرجات).
5) `WHATSAPP_MESSAGES_TOTAL`: إجمالي رسايل واتساب الواردة والصادرة وحالتها عبر Meta وTwilio.
6) `ACTIVE_RAG_REQUESTS`: عدّاد لحظي (`Gauge`) لعدد طلبات الـ RAG الشغالة حالياً.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) حماية التسجيل المكرر (Idempotent Metric Registration):
   في اختبارات `pytest` أو وقت الـ Hot-Reload في Uvicorn، إعادة استيراد الملف
   كانت بتضرب `ValueError: Duplicated timeseries in CollectorRegistry`. دلوقتي
   دوال `_get_or_create_*` بتفحص السجل الأول وترجّع المقياس القائم بأمان.
2) جاهزية كاملة لتشغيل عدة Workers (Gunicorn / Uvicorn Multiprocess Mode):
   ضفنا دالة `export_prometheus_metrics()` اللي بتكشف تلقائياً وجود متغير البيئة
   `PROMETHEUS_MULTIPROC_DIR` وتبني `CollectorRegistry` جديد جوه كل سحب `/metrics`
   مع `MultiProcessCollector` لتجميع الأرقام من كل العمال بدون تكرار، وضبطنا
   `ACTIVE_RAG_REQUESTS` بـ `multiprocess_mode="livesum"` للجمع الدقيق عبر العمليات.
3) حماية ذاكرة Prometheus من انفجار التعدد (Low-Cardinality Label Guard):
   ضفنا القوائم المسموحة ودالة `sanitize_metric_label()` لتقييد قيم الـ Labels
   وحظر أي نص عشوائي أو `session_id` أو رقم جوال يوصل لـ Prometheus (حماية للرام
   وحماية خصوصية المرضى PII في نفس الوقت).
4) دقة أعلى لذيل زمن الاستجابة (Tail Latency Buckets):
   مدّدنا شرائح الـ Histogram لحد `30.0` ثانية مع شرائح متدرجة دقيقة من `50ms`
   علشان نرصد زمن Cache Hit السريع وزمن استجابة Groq أو Cross-Encoder البطيئة بدقة.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/rag/pipeline.py`: بيحدّث `RAG_REQUESTS_TOTAL` و`RAG_PIPELINE_LATENCY_SECONDS`
   و`SEMANTIC_CACHE_EVENTS_TOTAL` و`GUARDRAIL_TRIGGERS_TOTAL` في كل طلب شات وبث.
2) `app/integrations/whatsapp/service.py`: بيحدّث `WHATSAPP_MESSAGES_TOTAL` عند
   استقبال وإرسال كل رسالة واتساب عبر Meta أو Twilio.
3) `app/main.py`: بيستخدم `export_prometheus_metrics()` (أو السجل العام `REGISTRY`)
   في مسار `/metrics` لتقديم البيانات لـ Prometheus وGrafana.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import annotations  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+

import os  # لقراءة متغير البيئة PROMETHEUS_MULTIPROC_DIR عند تشغيل عدة Workers في الإنتاج
from typing import Any, Literal  # نوع مرن لقراءة القاموس الداخلي لـ CollectorRegistry بأمان أمام mypy

from prometheus_client import (  # أدوات Prometheus الرسمية لبايثون (العدادات، الهيستوجرام، السجل، والتصدير متعدد العمليات)
    CONTENT_TYPE_LATEST,  # ترويسة Content-Type القياسية التي يتوقعها سيرفر Prometheus في مسار /metrics
    REGISTRY,  # السجل الافتراضي الموحد للعملية الواحدة
    CollectorRegistry,  # سجل معزول يُنشأ لكل سحب /metrics في وضع تعدد العمليات لتفادي تصادم المقاييس
    Counter,  # عدّاد تراكمي تصاعدي فقط (مناسب لعدد الطلبات والأخطاء والرسائل)
    Gauge,  # مؤشر لحظي يصعد ويهبط (مناسب لعدد الطلبات النشطة حالياً)
    Histogram,  # توزيع زمن الاستجابة عبر شرائح (Buckets) لحساب P50 / P95 / P99 في Grafana
    generate_latest,  # تحويل المقاييس لصيغة النص القياسية لـ Prometheus
    multiprocess,  # مجمّع المقاييس الرسمي عبر عدة عمليات Uvicorn / Gunicorn
)  # نهاية استيرادات prometheus_client

# قوائم ثابتة لقيم الـ Labels المسموحة لمنع انفجار الذاكرة (High-Cardinality DoS) ومنع تسرب PII إلى Prometheus
ALLOWED_CHANNELS: frozenset[str] = frozenset({"api", "streamlit", "whatsapp", "other"})  # القنوات المعتمدة فقط
ALLOWED_LANGUAGES: frozenset[str] = frozenset({"ar", "en", "other", "unknown"})  # اللغات المعتمدة فقط
ALLOWED_DIALECTS: frozenset[str] = frozenset({"saudi", "egyptian", "msa", "n/a", "other"})  # اللهجات المعتمدة فقط
ALLOWED_REQUEST_STATUSES: frozenset[str] = frozenset(  # حالات انتهاء طلبات الـ RAG الموحدة
    {"success", "cache_hit", "guardrail_override", "rate_limited", "error", "other"}
)  # نهاية حالات الطلبات
ALLOWED_CACHE_RESULTS: frozenset[str] = frozenset({"hit", "miss", "error"})  # نتائج فحص الكاش
ALLOWED_PIPELINE_STAGES: frozenset[str] = frozenset(  # أسماء مراحل خط الـ RAG المعتمدة في الهيستوجرام
    {"query_rewrite", "qdrant_hybrid_retrieve", "rerank", "groq_generation", "total", "other"}
)  # نهاية مراحل الخط
ALLOWED_WHATSAPP_DIRECTIONS: frozenset[str] = frozenset({"inbound", "outbound", "other"})  # اتجاه رسالة واتساب
ALLOWED_WHATSAPP_PROVIDERS: frozenset[str] = frozenset({"meta", "twilio", "other"})  # مزود بوابة واتساب

# شرائح زمن الاستجابة بالثواني: تبدأ من 50ms (للكاش السريع) وتصل حتى 30s (لرصد ذيل زمن Groq وCross-Encoder بدقة)
_LATENCY_BUCKETS: tuple[float, ...] = (0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0)  # شرائح قياسية متدرجة


def _lookup_registered_collector(name: str, registry: CollectorRegistry) -> Any | None:  # البحث الآمن عن مقياس مسجّل مسبقاً لمنع تصادم الإعادة
    """Return an existing collector from registry if already registered (handles Counter _total suffix)."""  # وصف الدالة
    collectors = getattr(registry, "_names_to_collectors", None)  # قراءة جدول الأسماء المسجلة بدون كسر mypy
    if not isinstance(collectors, dict):  # حماية دفاعية لو تغيّر الهيكل الداخلي للمكتبة مستقبلاً
        return None  # لا يوجد مقياس مسجّل
    base_name = name[:-6] if name.endswith("_total") else name  # Counter يُسجَّل داخلياً باسمه بدون لاحقة _total أيضاً
    return collectors.get(name) or collectors.get(base_name)  # إرجاع المقياس القائم إن وُجد


def _get_or_create_counter(  # إنشاء أو استرجاع Counter بأمان تام ضد خطأ Duplicated timeseries وقت الـ Reload أو الاختبارات
    name: str,  # الاسم القياسي للمقياس (يفضل أن ينتهي بـ _total حسب معيار Prometheus)
    documentation: str,  # وصف المقياس الظاهر في /metrics
    labelnames: list[str],  # أسماء الـ Labels منخفضة التعدد
    *,  # معاملات مسماة
    registry: CollectorRegistry = REGISTRY,  # السجل الافتراضي العام
) -> Counter:  # يرجّع كائن Counter جاهز وآمن
    """Idempotently register and return a Prometheus Counter."""  # وصف الدالة
    existing = _lookup_registered_collector(name, registry)  # فحص وجود المقياس مسبقاً
    if isinstance(existing, Counter):  # إعادة استخدام المقياس القائم بدون خطأ تكرار
        return existing  # إرجاع الموجود
    return Counter(name, documentation, labelnames, registry=registry)  # تسجيل مقياس جديد


def _get_or_create_histogram(  # إنشاء أو استرجاع Histogram بأمان ضد التكرار مع شرائح زمن محددة
    name: str,  # الاسم القياسي للمقياس (ينتهي بوحدة القياس _seconds)
    documentation: str,  # وصف المقياس
    labelnames: list[str],  # أسماء الـ Labels
    *,  # معاملات مسماة
    buckets: tuple[float, ...],  # شرائح زمن الاستجابة
    registry: CollectorRegistry = REGISTRY,  # السجل الافتراضي العام
) -> Histogram:  # يرجّع كائن Histogram جاهز وآمن
    """Idempotently register and return a Prometheus Histogram."""  # وصف الدالة
    existing = _lookup_registered_collector(name, registry)  # فحص وجود المقياس مسبقاً
    if isinstance(existing, Histogram):  # إعادة استخدام المقياس القائم
        return existing  # إرجاع الموجود
    return Histogram(name, documentation, labelnames, buckets=buckets, registry=registry)  # تسجيل مقياس جديد


_MultiprocessMode = Literal[
    "all", "liveall", "min", "livemin", "max", "livemax",
    "sum", "livesum", "mostrecent", "livemostrecent",
]


def _get_or_create_gauge(  # إنشاء أو استرجاع Gauge بأمان مع دعم وضع تعدد العمليات (livesum)
    name: str,  # الاسم القياسي للمقياس
    documentation: str,  # وصف المقياس
    labelnames: list[str],  # أسماء الـ Labels
    *,  # معاملات مسماة
    multiprocess_mode: _MultiprocessMode = "livesum",  # جمع القيم من العمليات الحية فقط عند تشغيل عدة Workers
    registry: CollectorRegistry = REGISTRY,  # السجل الافتراضي العام
) -> Gauge:  # يرجّع كائن Gauge جاهز وآمن
    """Idempotently register and return a Prometheus Gauge configured for multiprocess safety."""  # وصف الدالة
    existing = _lookup_registered_collector(name, registry)  # فحص وجود المقياس مسبقاً
    if isinstance(existing, Gauge):  # إعادة استخدام المقياس القائم
        return existing  # إرجاع الموجود
    return Gauge(  # تسجيل مقياس جديد متوافق مع تشغيل Worker واحد أو عدة Workers
        name,  # الاسم
        documentation,  # الوصف
        labelnames,  # الـ Labels
        registry=registry,  # السجل
        multiprocess_mode=multiprocess_mode,  # وضع الجمع الصحيح عبر العمليات الحية
    )  # نهاية التسجيل


def sanitize_metric_label(value: str | None, allowed: frozenset[str], default: str = "other") -> str:  # توحيد وقفل قيمة Label ضد انفجار التعدد
    """Normalize a metric label value against an explicit allowlist to prevent cardinality explosion."""  # وصف الدالة
    normalized = (value or "").strip().lower()  # تنظيف وتوحيد حالة الأحرف
    return normalized if normalized in allowed else default  # إرجاع القيمة فقط لو ضمن القائمة المسموحة وإلا القيمة الآمنة


def export_prometheus_metrics() -> tuple[bytes, str]:  # دالة تصدير جاهزة لمسار /metrics تدعم تلقائياً وضع العملية الواحدة وتعدد العمليات
    """Serialize metrics in Prometheus exposition format, automatically aggregating multiprocess workers."""  # وصف الدالة
    multiproc_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR") or os.environ.get("prometheus_multiproc_dir")  # فحص متغير تعدد العمليات الرسمي
    if multiproc_dir and os.path.isdir(multiproc_dir):  # في الإنتاج مع عدة Workers ننشئ سجل جديد لكل سحب لمنع تكرار المقاييس
        registry = CollectorRegistry()  # سجل طازج معزول لكل طلب /metrics
        multiprocess.MultiProcessCollector(registry, path=multiproc_dir)  # تجميع ملفات مقاييس كل الـ Workers
        return generate_latest(registry), CONTENT_TYPE_LATEST  # إرجاع النص القياسي مع ترويسة Content-Type الصحيحة
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST  # الوضع الافتراضي (عملية واحدة مثل التطوير أو Docker بـ Worker واحد)


# --- المقاييس الرسمية المصدّرة لمنصة صيدليات النهدي (نفس الأسماء والـ Labels المعتمدة في pipeline.py وwhatsapp) ---

RAG_REQUESTS_TOTAL: Counter = _get_or_create_counter(  # إجمالي طلبات الشات المعالجة حسب القناة واللغة واللهجة والحالة
    "nahdi_rag_requests_total",  # الاسم الرسمي في Prometheus
    "Total number of RAG chat requests processed",  # وصف المقياس
    ["channel", "language", "dialect", "status"],  # الـ Labels منخفضة التعدد
)

RAG_PIPELINE_LATENCY_SECONDS: Histogram = _get_or_create_histogram(  # توزيع زمن الاستجابة بالثواني لكل مرحلة في خط الـ RAG
    "nahdi_rag_pipeline_latency_seconds",  # الاسم الرسمي في Prometheus
    "End-to-end and per-stage latency of the Advanced RAG pipeline in seconds",  # وصف المقياس
    ["stage"],  # اسم المرحلة (rewrite / retrieve / rerank / generation / total)
    buckets=_LATENCY_BUCKETS,  # شرائح زمن الاستجابة الممتدة من 50ms حتى 30s
)

SEMANTIC_CACHE_EVENTS_TOTAL: Counter = _get_or_create_counter(  # قياس فعالية كاش Redis (نسبة الـ Hit Rate لتقليل تكلفة وزمن Groq)
    "nahdi_rag_cache_events_total",  # الاسم الرسمي في Prometheus
    "Semantic response cache hits and misses",  # وصف المقياس
    ["result"],  # hit أو miss
)

GUARDRAIL_TRIGGERS_TOTAL: Counter = _get_or_create_counter(  # رصد فوري لحالات الطوارئ الطبية (997) وهجمات حقن البرومبت وتسرب المخرجات
    "nahdi_rag_guardrail_triggers_total",  # الاسم الرسمي في Prometheus
    "Count of medical safety or security guardrail activations",  # وصف المقياس
    ["trigger_type"],  # نوع التفعيل (medical_emergency_escalation / prompt_injection_detected / output_leakage_intercepted)
)

WHATSAPP_MESSAGES_TOTAL: Counter = _get_or_create_counter(  # متابعة حركة رسائل واتساب الواردة والصادرة ومعدل نجاح التوصيل لكل مزود
    "nahdi_whatsapp_messages_total",  # الاسم الرسمي في Prometheus
    "Total inbound and outbound WhatsApp messages",  # وصف المقياس
    ["direction", "provider", "status"],  # الاتجاه (inbound/outbound)، المزود (meta/twilio)، والحالة
)

ACTIVE_RAG_REQUESTS: Gauge = _get_or_create_gauge(  # عدّاد لحظي لعدد طلبات الـ RAG النشطة الآن لرصد الاختناقات تحت الضغط
    "nahdi_rag_active_requests",  # الاسم الرسمي في Prometheus
    "Current number of in-flight RAG requests",  # وصف المقياس
    ["channel"],  # القناة المحصورة
    multiprocess_mode="livesum",  # جمع دقيق عبر كل الـ Workers الحية في بيئة الإنتاج متعددة العمليات
)