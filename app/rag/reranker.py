"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/reranker.py` ده هو "مصفاة الدقة النهائية" (Precision@K Filter) بين
Qdrant وبين Groq — بعد ما Qdrant يرجّع مثلاً 10 أو 15 قطعة مرشحة بالبحث الهجين،
الملف ده بيعمل 3 خطوات حاسمة قبل ما نبعتهم لنموذج اللغة:
1) إعادة الترتيب الذكية (Cross-Encoder Reranking أو Lexical+Title+RRF Blending):
   بيقرأ السؤال مع كل قطعة سوا ويقيس مدى مطابقتها الحقيقية للإجابة (سواء عبر
   نموذج `BAAI/bge-reranker-v2-m3` العميق أو عبر المقيّم العربي/الإنجليزي السريع
   في أقل من 1 مللي ثانية).
2) معايرة الدرجات والفلترة بالعتبة الدنيا (Score Calibration & Thresholding):
   بيحوّل درجات الـ Cross-Encoder لنسب واضحة بين 0 و1 ويستبعد القطع الضعيفة مع
   الحفاظ على أفضل قطعة واحدة على الأقل علشان النموذج ميبقاش أعمى.
3) إزالة التكرار وزيادة التنوع (Jaccard Deduplication): بيحذف القطع المتشابهة
   أو المتداخلة بنسبة 80% فأكثر علشان سياق Groq ياخد أكبر قدر من الأدلة الفريدة
   والمفيدة بدل تكرار نفس المعلومة 3 مرات.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد ثغرة سباق التحميل متعدد الخيوط (Lazy-Load Race Condition):
   في الكود القديم كان بيثبّت `_attempted_load = True` **قبل** ما ينتهي تحميل
   نموذج Cross-Encoder (اللي حجمه جيجابايتس وبياخد ثواني)؛ فلو طلب تاني دخل في
   نفس اللحظة كان بيشوف العلم `True` و`_model is None` فيتخطى النموذج بصمت!
   دلوقتي مش بنرفع `_attempted_load = True` غير في `finally` بعد ما التحميل
   يخلص فعلاً، فالطلبات المتزامنة بتستنى على القفل بأمان.
2) إصلاح خلل معايرة الـ Sigmoid اللي كان بيقلب الترتيب حول الصفر:
   الكود القديم كان بيطبّق `sigmoid` فقط لو الدرجة خارج `[0, 1]`؛ فالـ logit
   `-0.01` كان بيبقى `0.4975` بينما الـ logit الأفضل `0.20` يفضل `0.20` — فكان
   بيقلب الترتيب! دلوقتي بنفحص الدفعة كلها معاً: لو فيها أي قيمة خارج `[0, 1]`
   بنطبّق `_sigmoid` على كل الدفعة بشكل موحّد ومتزايد رتيب يحفظ الترتيب 100%.
3) إصلاح خطأ التطبيع السالب ومنع انهيار NaN وحماية الرام والـ CPU:
   - في `_score_with_arabic_lexical_rrf` لو الدرجات القادمة سالبة أو صفرية،
     بنستخدم تطبيعاً آمناً بالترتيب بدل القسمة على رقم سالب يقلب النتائج.
   - فحص `math.isfinite` على كل درجة قبل تسليمها لـ `SourceCitation`، وسقف
     50 مرشح و4000 حرف للقطعة و1000 حرف للسؤال لحماية ONNX من هجمات الإغراق.
   - إضافة دالة `arerank_candidate_chunks` (تشتغل بـ `asyncio.to_thread` ومهلة
     أمان) علشان `pipeline.py` ميجمّدش الـ Event Loop وقت تشغيل الـ Cross-Encoder،
     وإضافة `warmup()` لتسخين النموذج عند الإقلاع.
   - منع تكرار نفس `chunk_id` في إزالة التكرار حتى لو مقتطف القطعة قصير أو فاضي،
     وعدم طباعة نص السؤال أو القطع الطبية في اللوجات (Zero PHI Leakage).

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/dependencies.py`: بينشئ نسخة واحدة (Singleton) من `DocumentReranker` ويحقنها في `ServiceContainer`.
2) `app/rag/pipeline.py`: بيمررله مرشحي `QdrantHybridStore` بعد البحث الهجين لاستخراج أدق Top-K قبل التوليد.
3) `app/rag/dialect_engine.py`: بنستورد منه `normalize_arabic_text` لتوحيد تطبيع العربي وإزالة التشكيل والكشيدة والمحارف الخفية.
4) `app/schemas/chat.py`: بنستورد منه `SourceCitation` (مع `model_copy` لتحديث الدرجات بدون تعديل الكائنات الأصلية).
5) `app/core/config.py` و`app/core/logging.py`: لجلب إعدادات التفعيل والعتبة والـ Top-K وتسجيل قياسات الأداء.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لتشغيل الـ Cross-Encoder الثقيل في خيط جانبي (to_thread) بمهلة أمان بدون تجميد FastAPI
import math  # لحساب دالة Sigmoid المستقرة عددياً والتحقق من محدودية الأرقام (isfinite)
import re  # لتجميع أنماط استخراج الكلمات العربية والإنجليزية وإزالة التشكيل مرة واحدة وقت الإقلاع
import threading  # قفل خيوط حقيقي يحمي التحميل الكسول لنموذج الـ Cross-Encoder تحت التزامن
import time  # قياس زمن إعادة الترتيب بالمللي ثانية للوحة المراقبة (Observability)
from typing import Any  # نوع مرن لمرجع نموذج FastEmbed TextCrossEncoder المحمّل كسولاً

from app.core.config import (
    get_settings,  # جلب إعدادات تفعيل واسم نموذج الـ Reranker وسقف Top-K والعتبة الدنيا
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.rag.dialect_engine import (
    normalize_arabic_text,  # التطبيع العربي الموحد (يزيل التشكيل والكشيدة والمحارف الخفية)
)
from app.schemas.chat import SourceCitation  # نموذج القطعة المصدرية الموثقة العائدة من Qdrant

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.rag.reranker)

TOKEN_PATTERN = re.compile(r"[\u0600-\u06FFa-zA-Z0-9]+")  # استخراج الكلمات العربية والإنجليزية والأرقام (مجمّع مسبقاً للسرعة)
ARABIC_DIACRITICS = re.compile(r"[\u0640\u064B-\u065F\u0670]")  # إزالة التشكيل والكشيدة (محفوظ للتوافق مع الاختبارات والاستيرادات)

_MAX_QUERY_CHARS = 1000  # سقف طول السؤال الممرّر للـ Cross-Encoder لحماية زمن الاستجابة ورام ONNX
_MAX_PASSAGE_CHARS = 4000  # سقف طول كل قطعة مرشحة قبل تمريرها لنموذج إعادة الترتيب
_MAX_RERANK_CANDIDATES = 50  # سقف عدد المرشحين في طلب واحد لمنع استهلاك مفرط للـ CPU
_MAX_TOP_K = 25  # سقف أقصى لعدد القطع النهائية الممرّرة إلى برومبت Groq
_ASYNC_RERANK_TIMEOUT_SECONDS = 20.0  # مهلة أمان للتشغيل غير المتزامن عبر arerank_candidate_chunks

STOPWORDS: frozenset[str] = frozenset(  # كلمات التوقف العربية والإنجليزية الشائعة التي لا تميّز صلة المستند بالسؤال
    {
        # كلمات توقف عربية شائعة (مطبّعة بدون همزات لمطابقة _normalize_for_lexical)
        "في", "من", "على", "الي", "الى", "عن", "مع", "هل", "ما", "هو", "هي", "هذا", "هذه",
        "ذلك", "تلك", "التي", "الذي", "ان", "او", "و", "ثم", "كان", "تكون", "لا", "لم",
        "لن", "قد", "كل", "بعد", "قبل", "بين", "عند", "حتى", "حتي", "اذا", "لو", "يا",
        # كلمات توقف إنجليزية شائعة
        "the", "is", "are", "was", "were", "a", "an", "of", "to", "in", "on", "for",
        "with", "and", "or", "at", "by", "from", "as", "it", "this", "that", "be", "do",
    }
)  # نهاية مجموعة كلمات التوقف


def _normalize_for_lexical(text: str) -> str:  # توحيد النص العربي والإنجليزي لمطابقة دقيقة بين اللهجات المختلفة
    """Normalize Arabic/English text for accurate cross-dialect lexical matching."""  # وصف الدالة
    if not isinstance(text, str) or not text:  # حماية دفاعية ضد النصوص الفارغة
        return ""  # نص فارغ آمن
    return normalize_arabic_text(text)  # استخدام دالة التطبيع الموحدة (تزيل التشكيل والكشيدة والمحارف الخفية وتوحد الهمزات)


def _tokenize(text: str) -> set[str]:  # استخراج مجموعة الكلمات الجوهرية المطبّعة بعد حذف كلمات التوقف والحروف المفردة
    """Extract normalized, stopword-filtered content tokens."""  # وصف الدالة
    norm = _normalize_for_lexical(text)  # تطبيع النص أولاً
    if not norm:  # مسار سريع للنص الفارغ
        return set()  # مجموعة فارغة
    return {tok for tok in TOKEN_PATTERN.findall(norm) if len(tok) > 1 and tok not in STOPWORDS}  # الاحتفاظ بالكلمات الدالة فقط


def _sigmoid(logit: float) -> float:  # دالة Sigmoid مستقرة عددياً (لا تضرب OverflowError) تحوّل أي logit إلى [0.0, 1.0]
    """Numerically stable sigmoid mapping raw Cross-Encoder logits into [0.0, 1.0]."""  # وصف الدالة
    if not math.isfinite(logit):  # حماية ضد NaN أو Infinity
        return 0.0  # قيمة آمنة متدنية لا تتصدر النتائج
    if logit >= 0.0:  # الفرع الموجب: نقيّد الأس لتفادي underflow/overflow
        z = math.exp(-min(logit, 60.0))  # حساب آمن لـ e^-x
        return 1.0 / (1.0 + z)  # إرجاع الاحتمال المعاير بين 0.5 و1.0
    z = math.exp(max(logit, -60.0))  # الفرع السالب: صيغة مكافئة ومستقرة عددياً بدون exp لقيمة موجبة ضخمة
    return z / (1.0 + z)  # إرجاع الاحتمال المعاير بين 0.0 و0.5


def _jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:  # قياس نسبة التشابه بين قطعتين لاكتشاف التكرار المتداخل
    """Compute Jaccard similarity in [0.0, 1.0] between two token sets."""  # وصف الدالة
    if not tokens_a or not tokens_b:  # لو أي قطعة بدون كلمات دالة لا نعتبرها متطابقة لفظياً هنا
        return 0.0  # صفر تشابه
    union = len(tokens_a | tokens_b)  # عدد الكلمات الفريدة المجمّعة
    return len(tokens_a & tokens_b) / union if union else 0.0  # نسبة التقاطع إلى الاتحاد


class DocumentReranker:  # المحرك المركزي لإعادة ترتيب وتنويع مرشحي Qdrant قبل تسليمهم لنموذج اللغة Groq
    """Reranks and deduplicates Qdrant hybrid candidates to maximize Precision@K."""  # وصف الكلاس

    def __init__(self, *, dedup_similarity_threshold: float = 0.80) -> None:  # تهيئة الإعدادات والقفل وحد التشابه الآمن
        self._settings = get_settings()  # جلب إعدادات التفعيل والنموذج والعتبة من config.py
        self._model: Any = None  # مرجع نموذج FastEmbed TextCrossEncoder (يُحمّل كسولاً مرة واحدة)
        self._attempted_load = False  # لا يُضبط إلى True إلا في finally بعد اكتمال التحميل لمنع سباق الخيوط
        self._load_lock = threading.Lock()  # قفل خيوط حقيقي يحمي التحميل عند الاستدعاء المتوازي من asyncio.to_thread
        self._dedup_threshold = max(0.05, min(1.0, float(dedup_similarity_threshold)))  # حصر عتبة التشابه في نطاق سليم (0.05..1.0]

    def _lazy_load_reranker(self) -> None:  # تحميل نموذج الـ Cross-Encoder مرة واحدة بأمان تام ضد سباق الخيوط المتزامنة
        """Thread-safe double-checked lazy loader for the Cross-Encoder model."""  # وصف الدالة
        if self._attempted_load or not self._settings.reranker_enabled:  # خروج فوري لو انتهت محاولة التحميل أو الميزة مطفية
            return  # لا حاجة للقفل
        with self._load_lock:  # حماية التحميل الثقيل بقفل يمنع التحميل المكرر ويمنع الخيوط الأخرى من تجاوز التحميل قبل اكتماله
            if self._attempted_load:  # فحص ثانٍ بعد دخول القفل (Double-Checked Locking)
                return  # خيط آخر أكمل المحاولة بالفعل
            started_at = time.perf_counter()  # قياس زمن تحميل نموذج إعادة الترتيب بالمللي ثانية
            try:  # محاولة استيراد وتحميل نموذج Cross-Encoder
                from fastembed.rerank.cross_encoder import (
                    TextCrossEncoder,  # استيراد كسول لتسريع إقلاع FastAPI والاختبارات
                )

                logger.info(  # تسجيل بدء التحميل باسم النموذج المضبوط
                    "loading_cross_encoder_reranker",  # اسم الحدث
                    model=self._settings.reranker_model_name,  # اسم النموذج (مثل BAAI/bge-reranker-v2-m3)
                )  # نهاية التسجيل
                self._model = TextCrossEncoder(model_name=self._settings.reranker_model_name)  # تحميل النموذج في الرام
                logger.info(  # تسجيل نجاح التحميل وزمنه للمراقبة
                    "cross_encoder_reranker_loaded",  # اسم الحدث
                    model=self._settings.reranker_model_name,  # اسم النموذج
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # زمن التحميل
                )  # نهاية التسجيل
            except Exception as exc:  # لو فشل التحميل نسقط بلطف للتقييم العربي/الإنجليزي السريع بدون إسقاط الشات
                self._model = None  # التأكد من بقاء المرجع فارغاً للانتقال التلقائي للبديل اللفظي
                logger.warning(  # تسجيل تحذير منظم بسبب الفشل
                    "cross_encoder_unavailable_using_lexical_rerank",  # اسم الحدث
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل
                )  # نهاية التسجيل
            finally:  # مهم جداً: نرفع العلم فقط بعد انتهاء التحميل أو فشله فعلياً علشان ولا خيط يعدّي قبل ما _model يجهز
                self._attempted_load = True  # إعلان انتهاء محاولة التهيئة

    def warmup(self) -> None:  # دالة اختيارية لتسخين نموذج الـ Cross-Encoder وقت الإقلاع لتفادي بطء أول سؤال عميل
        """Eagerly load the Cross-Encoder model when enabled to eliminate cold-start latency."""  # وصف الدالة
        self._lazy_load_reranker()  # استدعاء التحميل المحمي بالقفل

    def _deduplicate_chunks(  # اختيار أفضل Top-K قطعة متنوعة بحذف التكرارات بالـ chunk_id وبالتشابه اللفظي (Jaccard)
        self,  # النسخة الحالية
        ranked_chunks: list[SourceCitation],  # القطع المرتبة تنازلياً من الأعلى صلة للأقل
        limit: int,  # العدد النهائي المطلوب
    ) -> tuple[list[SourceCitation], int]:  # ترجّع (القطع الفريدة المختارة، عدد القطع المكررة المحذوفة)
        """Select Top-K diverse chunks by dropping duplicate IDs and near-duplicate overlapping passages."""  # وصف الدالة
        selected: list[SourceCitation] = []  # القائمة النهائية المتنوعة
        selected_ids: set[str] = set()  # منع تكرار نفس chunk_id مطلقاً حتى لو مقتطف القطعة فارغ أو قصير جداً
        selected_token_sets: list[set[str]] = []  # مجموعات كلمات القطع المختارة لحساب تشابه Jaccard
        dropped = 0  # عداد التكرارات المستبعدة للتتبع في اللوجات

        for chunk in ranked_chunks:  # المرور بالترتيب من أعلى درجة للأقل
            if len(selected) >= limit:  # التوقف فور امتلاء Top-K بقطع فريدة
                break  # اكتمال الاختيار
            if chunk.chunk_id in selected_ids:  # رفض أي قطعة بنفس المعرف فوراً
                dropped += 1  # زيادة عداد المحذوفات
                continue  # الانتقال للقطعة التالية
            chunk_tokens = _tokenize(chunk.excerpt)  # استخراج الكلمات الجوهرية للقطعة
            is_dup = bool(chunk_tokens) and any(  # فحص التشابه اللفظي ضد كل قطعة تم اختيارها بالفعل
                _jaccard_similarity(chunk_tokens, existing) >= self._dedup_threshold  # تجاوز عتبة التشابه (80%)
                for existing in selected_token_sets  # مقارنة مع المختارات السابقة
            )  # نتيجة فحص التكرار
            if is_dup:  # تخطي القطعة المتداخلة لتوفير سياق Groq لمعلومة جديدة
                dropped += 1  # زيادة عداد المحذوفات
                continue  # الانتقال للقطعة التالية
            selected.append(chunk)  # قبول القطعة الفريدة
            selected_ids.add(chunk.chunk_id)  # تسجيل معرفها
            selected_token_sets.append(chunk_tokens)  # حفظ كلماتها للمقارنات اللاحقة

        return selected, dropped  # إرجاع القطع المتنوعة وعدد المكررات المحذوفة

    def _score_with_arabic_lexical_rrf(  # مقيّم احتياطي سريع (<1ms) يدمج درجة RRF المطبّعة مع تطابق النص والعنوان والعبارة
        self,  # النسخة الحالية
        query: str,  # سؤال العميل
        candidates: list[SourceCitation],  # المرشحين المسترجعين من Qdrant
    ) -> list[SourceCitation]:  # ترجّع قائمة جديدة مرتبة تنازلياً بدرجات معايرة في [0.0, 1.0]
        """Fast (<1ms) Arabic/English-aware lexical + title + RRF rank-blended scorer."""  # وصف الدالة
        query_tokens = _tokenize(query)  # كلمات السؤال الجوهرية المطبّعة بدون كلمات توقف
        norm_query = _normalize_for_lexical(query)  # نص السؤال المطبّع لفحص التطابق العباري المباشر
        finite_scores = [c.score for c in candidates if math.isfinite(c.score)]  # عزل الدرجات المحدودة السليمة فقط
        max_rrf = max(finite_scores, default=0.0)  # أعلى درجة RRF في الدفعة للتطبيع الموجب

        scored: list[SourceCitation] = []  # تجميع النسخ المعاد تقييمها بدون تعديل الكائنات الأصلية
        for rank_idx, chunk in enumerate(candidates):  # المرور على كل مرشح مع حفظ ترتيبه الأصلي كاحتياطي
            if max_rrf > 0.0 and math.isfinite(chunk.score):  # التطبيع الطبيعي لما تكون درجات Qdrant موجبة
                rrf_norm = max(0.0, min(1.0, chunk.score / max_rrf))  # حصر الدرجة في [0.0, 1.0]
            else:  # حماية ضد الدرجات السالبة أو الصفرية: استخدام تطبيع بالترتيب يحفظ أولوية Qdrant بدون قلب النتائج
                rrf_norm = 1.0 / (1.0 + rank_idx)  # الأعلى ترتيباً ياخد 1.0 ثم 0.5 ثم 0.33...

            bounded_excerpt = chunk.excerpt[:_MAX_PASSAGE_CHARS]  # تقييد الطول لحماية الـ CPU
            doc_tokens = _tokenize(bounded_excerpt)  # كلمات نص القطعة
            title_tokens = _tokenize(chunk.title)  # كلمات عنوان المستند

            if query_tokens:  # حساب نسبة تغطية كلمات السؤال في النص والعنوان
                body_overlap = len(query_tokens & doc_tokens) / len(query_tokens)  # تطابق متن القطعة
                title_overlap = len(query_tokens & title_tokens) / len(query_tokens)  # تطابق العنوان (وزن إضافي لأسماء الأدوية والسياسات)
            else:  # لو السؤال كله كلمات توقف أو رقم قصير
                body_overlap = 0.0  # صفر تطابق نصي
                title_overlap = 0.0  # صفر تطابق عنوان

            # مكافأة خفيفة لو العبارة المطبّعة الكاملة ظهرت حرفياً داخل القطعة
            phrase_bonus = (
                0.08 if (len(norm_query) >= 6 and norm_query in _normalize_for_lexical(bounded_excerpt)) else 0.0
            )  # نهاية حساب مكافأة العبارة

            blended = min(  # دمج موزون: 55% RRF هجين + 30% تطابق المتن + 15% تطابق العنوان + مكافأة العبارة
                1.0,
                round(0.55 * rrf_norm + 0.30 * body_overlap + 0.15 * title_overlap + phrase_bonus, 4),
            )  # نهاية الدمج
            scored.append(chunk.model_copy(update={"score": blended}))  # نسخ نظيفة بدرجة محدثة بدون تعديل المدخلات

        scored.sort(key=lambda item: item.score, reverse=True)  # ترتيب تنازلي حسب الدرجة المدمجة
        return scored  # إرجاع المرشحين المرتبين

    def _score_with_cross_encoder(  # تشغيل نموذج الـ Cross-Encoder مع معايرة موحدة للدفعة كاملة ومنع أي قلب للترتيب
        self,  # النسخة الحالية
        query: str,  # سؤال العميل المنضّف والمحدود الطول
        candidates: list[SourceCitation],  # المرشحين ضمن سقف 50 قطعة
    ) -> list[SourceCitation]:  # ترجّع قائمة مرتبة بدرجات معايرة في [0.0, 1.0] أو قائمة فارغة عند الفشل للسقوط للبديل اللفظي
        """Score candidates via FastEmbed Cross-Encoder with monotonic batch-consistent calibration."""  # وصف الدالة
        if self._model is None or not query:  # لا يمكن تشغيل النموذج لو غير محمّل أو السؤال فاضي
            return []  # إشارة للانتقال للبديل اللفظي
        try:  # عزل أي عطل داخل ONNX بدون إسقاط الشات أو طباعة نص السؤال الطبي في اللوج
            passages = [c.excerpt[:_MAX_PASSAGE_CHARS] for c in candidates]  # تجهيز نصوص القطع بسقف طول آمن
            raw_scores = [float(s) for s in self._model.rerank(query, passages)]  # تشغيل التقييم العميق على الدفعة
            if len(raw_scores) != len(candidates):  # التحقق الصارم من تطابق عدد الدرجات مع عدد القطع
                logger.warning(  # تسجيل عدم التطابق والانتقال الآمن للبديل اللفظي
                    "cross_encoder_score_count_mismatch",  # اسم الحدث
                    expected=len(candidates),  # العدد المتوقع
                    actual=len(raw_scores),  # العدد الفعلي
                )  # نهاية التسجيل
                return []  # سقوط آمن للبديل

            finite_scores = [s for s in raw_scores if math.isfinite(s)]  # عزل الدرجات المحدودة لتحديد هل الدفعة raw logits أم احتمالات
            if not finite_scores:  # لو كل المخرجات NaN/Inf نسقط فوراً للبديل اللفظي
                logger.warning("cross_encoder_non_finite_scores_fallback")  # تسجيل الحدث
                return []  # سقوط آمن

            # معايرة موحدة على مستوى الدفعة بالكامل: لو أي درجة خارج [0, 1] نطبّق Sigmoid على الكل لحفظ الترتيب الرتيب 100%
            batch_uses_logits = any(s < 0.0 or s > 1.0 for s in finite_scores)  # كشف تلقائي وموحّد لنوع مخرجات النموذج
            scored: list[SourceCitation] = []  # تجميع القطع بدرجاتها المعايرة
            for chunk, raw_val in zip(candidates, raw_scores, strict=True):  # مطابقة كل قطعة بدرجتها
                if not math.isfinite(raw_val):  # استبدال أي NaN/Inf فردي بصفر آمن لا يكسر Pydantic
                    calibrated = 0.0  # درجة صفرية آمنة
                elif batch_uses_logits:  # تطبيق Sigmoid الموحّد على كل الدفعة بدون أي قفزة أو قلب ترتيب حول الصفر
                    calibrated = _sigmoid(raw_val)  # تحويل رتيب إلى (0.0, 1.0)
                else:  # لو النموذج أو الـ Mock يرجّع احتمالات جاهزة بالفعل في [0.0, 1.0] نحافظ عليها مباشرة
                    calibrated = raw_val  # الإبقاء على الاحتمال كما هو
                scored.append(chunk.model_copy(update={"score": round(calibrated, 4)}))  # نسخة محدثة بدرجة معايرة

            scored.sort(key=lambda item: item.score, reverse=True)  # ترتيب تنازلي حسب أعلى تطابق معاير
            return scored  # إرجاع الدفعة المرتبة
        except Exception as exc:  # أي خطأ في ONNX Runtime لا يوقف الرد على عميل الصيدلية
            logger.warning(  # تسجيل التحذير بدون طباعة سؤال العميل الطبي (Zero PHI Leakage)
                "cross_encoder_scoring_failed_fallback",  # اسم الحدث
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل
            return []  # سقوط تلقائي للبديل اللفظي السريع

    def rerank_candidate_chunks(  # الدالة الرئيسية المتزامنة: تعيد الترتيب وتعاير الدرجات وتفلتر وتزيل التكرار وترجّع Top-K
        self,  # النسخة الحالية
        query: str,  # سؤال العميل (يُقيد طوله تلقائياً لحماية الـ CPU)
        candidates: list[SourceCitation],  # مرشحي البحث الهجين القادمين من QdrantHybridStore
        *,  # إجبار تمرير top_k بالاسم
        top_k: int | None = None,  # عدد القطع النهائية المطلوبة (افتراضي من الإعدادات)
    ) -> list[SourceCitation]:  # ترجّع قائمة المصادر النهائية الأدق والأكثر تنوعاً
        """Score, calibrate, filter, deduplicate, and return the highest-precision Top-K chunks."""  # وصف الدالة
        if not candidates:  # مسار سريع عند غياب أي مرشحين
            return []  # قائمة فارغة

        t0 = time.perf_counter()  # بدء قياس زمن المرحلة بالمللي ثانية
        bounded_query = (query or "").strip()[:_MAX_QUERY_CHARS]  # تقييد طول السؤال لحماية الـ Cross-Encoder وRegex
        bounded_candidates = candidates[:_MAX_RERANK_CANDIDATES]  # سقف 50 مرشح لمنع إغراق الـ CPU
        requested_k = top_k if top_k is not None else self._settings.rag_top_k_rerank  # قراءة Top-K المطلوب
        limit = max(1, min(int(requested_k), _MAX_TOP_K))  # حصر العدد النهائي بين 1 و25

        mode = "arabic_lexical_rrf"  # الوضع الافتراضي لو الـ Cross-Encoder معطّل أو غير متاح
        scored: list[SourceCitation] = []  # تجميع المرشحين بعد التقييم

        if self._settings.reranker_enabled and bounded_query:  # محاولة التقييم العميق بالـ Cross-Encoder إذا كان مفعّلاً
            self._lazy_load_reranker()  # ضمان تحميل النموذج بأمان متعدد الخيوط
            scored = self._score_with_cross_encoder(bounded_query, bounded_candidates)  # تقييم ومعايرة الدفعة
            if scored:  # تأكيد نجاح التقييم العميق
                mode = "cross_encoder"  # تسجيل الوضع الفعلي في اللوجات

        if not scored:  # السقوط التلقائي للمقيّم العربي/الإنجليزي السريع (<1ms) عند التعطيل أو الفشل
            scored = self._score_with_arabic_lexical_rrf(bounded_query, bounded_candidates)  # تقييم سريع ومستقر

        # تطبيق عتبة الصلة الدنيا مع الحفاظ على أفضل قطعة واحدة على الأقل حتى لا يفقد النموذج كل السياق
        min_score = max(0.0, min(1.0, float(self._settings.rag_min_score_threshold)))  # حصر العتبة في النطاق السليم [0, 1]
        filtered = [c for c in scored if c.score >= min_score]  # الإبقاء على القطع التي تجاوزت العتبة فقط
        if not filtered and scored:  # ضمان وجود أفضل تطابق واحد على الأقل لو الكل تحت العتبة
            filtered = [scored[0]]  # الاحتفاظ بأعلى مرشح

        final_chunks, dropped_dups = self._deduplicate_chunks(filtered, limit=limit)  # إزالة التكرار واختيار Top-K متنوعة
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)  # حساب الزمن الكلي بالمللي ثانية

        logger.info(  # تسجيل مقاييس الأداء والدقة بدون طباعة أي نص طبي (Zero PHI Leakage)
            "reranking_completed",  # اسم الحدث الموحد
            mode=mode,  # cross_encoder أو arabic_lexical_rrf
            candidates_in=len(bounded_candidates),  # عدد المرشحين الداخلين
            candidates_out=len(final_chunks),  # عدد القطع المختارة النهائية
            duplicates_dropped=dropped_dups,  # عدد القطع المتكررة التي أُزيلت
            top_score=final_chunks[0].score if final_chunks else 0.0,  # أعلى درجة تطابق للمراقبة
            latency_ms=latency_ms,  # زمن إعادة الترتيب بالمللي ثانية
        )  # نهاية التسجيل
        return final_chunks  # إرجاع القطع النهائية الأعلى دقة وتنوعاً

    async def arerank_candidate_chunks(  # غلاف غير متزامن يشغّل إعادة الترتيب في خيط جانبي بمهلة أمان لمنع تجميد FastAPI
        self,  # النسخة الحالية
        query: str,  # سؤال العميل
        candidates: list[SourceCitation],  # مرشحي Qdrant
        *,  # إجبار تمرير المعاملات بالاسم
        top_k: int | None = None,  # عدد القطع النهائية المطلوبة
    ) -> list[SourceCitation]:  # ترجّع نفس نتيجة rerank_candidate_chunks بدون تعطيل الـ Event Loop
        """Run reranking off the asyncio event loop with a timeout and safe lexical fallback."""  # وصف الدالة
        if not candidates:  # خروج فوري لو مفيش مرشحين بدون تكلفة thread dispatch
            return []  # قائمة فارغة
        try:  # ترحيل الشغل الثقيل (Cross-Encoder ONNX) لخيط جانبي بمهلة 20 ثانية
            return await asyncio.wait_for(  # فرض سقف زمني علشان طلب واحد ميهنجش
                asyncio.to_thread(self.rerank_candidate_chunks, query, candidates, top_k=top_k),  # تشغيل متزامن معزول
                timeout=_ASYNC_RERANK_TIMEOUT_SECONDS,  # سقف المهلة
            )  # إرجاع النتيجة
        except TimeoutError:  # لو الـ Cross-Encoder اتأخر عن 20 ثانية نسقط فوراً للمقيّم اللفظي السريع (<1ms) بدون كسر الطلب
            logger.warning(  # تسجيل المهلة للمراقبة
                "reranking_async_timeout_lexical_fallback",  # اسم الحدث
                timeout_seconds=_ASYNC_RERANK_TIMEOUT_SECONDS,  # المهلة
                candidates_in=len(candidates),  # عدد المرشحين
            )  # نهاية التسجيل
            requested_k = top_k if top_k is not None else self._settings.rag_top_k_rerank  # قراءة Top-K
            limit = max(1, min(int(requested_k), _MAX_TOP_K))  # حصر العدد النهائي
            bounded_query = (query or "").strip()[:_MAX_QUERY_CHARS]  # تقييد السؤال
            scored = self._score_with_arabic_lexical_rrf(bounded_query, candidates[:_MAX_RERANK_CANDIDATES])  # تقييم فوري <1ms
            final_chunks, _ = self._deduplicate_chunks(scored, limit=limit)  # إزالة التكرار واختيار Top-K
            return final_chunks  # إرجاع النتيجة السريعة بأمان
