"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/embeddings.py` ده هو "مترجم النصوص إلى أرقام ومتجهات" بتاع محرك
البحث الهجين في صيدليات النهدي — بياخد أي فقرة من كتالوجات النهدي أو أي سؤال
من عميل (عربي أو إنجليزي) ويحوّلها في نفس الوقت لنوعين من المتجهات:
1) متجه دلالي كثيف (Dense Vector عبر `intfloat/multilingual-e5-large` من FastEmbed):
   بيفهم المعنى والمقصد حتى لو العميل كتب بكلمات أو لهجة مختلفة عن نص الكتالوج.
2) متجه نصي متناثر (Sparse Vector عبر `Qdrant/bm25`): بيلقط أسماء الأدوية الدقيقة
   والتركيزات والأرقام (زي Panadol 500mg أو 920024673) بدقة حرفية عالية.
ومعاه بديل حتمي خفيف (Hash Fallback) مخصص بس لبيئات الاختبار المحلية المغلقة.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) قفل سباق التحميل متعدد الخيوط (Thread-Safe Double-Checked Locking):
   لأن `qdrant_store.py` بينادي `embed_query` و`embed_documents` جوه
   `asyncio.to_thread` (وبالتوازي مع `asyncio.gather`)، الكود القديم كان بيثبّت
   `_initialized = True` قبل ما يخلص تحميل النموذج بدون `threading.Lock`! فلو
   طلبين دخلوا مع بعض وقت الإقلاع، التاني كان بيشوف `_dense_model is None`
   ويرجع متجهات عشوائية! دلوقتي قفلنا التحميل بـ `threading.Lock` وما بنرفعش
   العلم غير بعد ما النموذجين يجهزوا تماماً.
2) سياسة Fail-Closed في الإنتاج (ممنوع تسميم Qdrant بمتجهات وهمية):
   في بيئة الإنتاج (`settings.is_production`)، لو FastEmbed فشل يتحمل أو ملفات
   النموذج تالفة، ممنوع أبداً نكمل بصمت بـ hash fallback ونخزن متجهات مضروبة في
   Qdrant أو نرجع إجابات طبية غلط؛ بنرمي `VectorStoreError` فوري ونسمح بالـ
   fallback فقط في التطوير أو لما `embedding_provider == "hash_fallback"` صراحةً.
3) إصلاح ثغرة تصادم فهارس BM25 + توافق كامل مع SAST (Ruff S324):
   - استبدلنا `hashlib.md5` بـ `hashlib.sha256` علشان فحص الأمان الصارم
     (`check.ps1 -Strict`) يعدّي بدون ولا تحذير.
   - في `_deterministic_sparse_vector` جمعنا الأوزان في قاموس حسب الفهرس ورتبنا
     الفهارس علشان لو كلمتين تصادموا في نفس الفهرس ميطلعش فهرس مكرر يرفضه Qdrant.
4) تحصين المدخلات والمخرجات وحماية خصوصية المرضى (Zero PHI in Logs):
   - تقييد طول النص (8000 حرف) وحذف الـ Null Bytes ومحارف التحكم قبل ما تدخل
     للـ Tokenizer بتاع ONNX، ومعالجة القائمة الفارغة `embed_documents([])` فوراً.
   - التحقق من أن كل رقم في المتجهات محدود (`math.isfinite`) لمنع وصول `NaN/Inf`
     لـ Qdrant، ومنع تكرار بادئة `passage:` أو `query:` لو موجودة بالفعل.
   - عزل أخطاء FastEmbed بـ `VectorStoreError` آمن بدون طباعة سؤال العميل الطبي في اللوج.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/dependencies.py`: بينشئ نسخة واحدة (Singleton) من `HybridEmbeddingService` ويحقنها في `QdrantHybridStore`.
2) `app/rag/qdrant_store.py`: بينادي `embed_documents` (وقت الفهرسة) و`embed_query` (وقت البحث) داخل `asyncio.to_thread`.
3) `app/core/config.py`: بنجيب منه أسماء النماذج وأبعاد المتجه (`embedding_dimension`) و`embedding_provider` و`is_production`.
4) `app/core/exceptions.py` و`app/core/logging.py`: لرمي `VectorStoreError` الموحّد وتسجيل زمن تحميل النماذج.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import hashlib  # لتوليد بصمات SHA-256 آمنة ومتوافقة مع فحوصات SAST (بديل MD5 في وضع الاختبار المغلق)
import math  # لحساب معيار المتجه (L2 Norm) واللوغاريتم والتحقق من محدودية الأرقام (isfinite)
import re  # للتعبيرات النمطية المجمّعة مسبقاً لتنظيف النصوص وتقطيع الكلمات العربية والإنجليزية
import threading  # قفل خيوط (Lock) لحماية التحميل الكسول للنماذج عند استدعائها بالتوازي من asyncio.to_thread
import time  # قياس زمن تحميل نماذج FastEmbed بالمللي ثانية للمراقبة وقت إقلاع السيرفر
from collections import Counter  # حساب تكرار الكلمات بسرعة داخل البديل الحتمي لـ BM25
from typing import (  # TypedDict لتحديد شكل المتجه المتناثر بدقة أمام mypy بدون أخطاء أنواع
    Any,
    TypedDict,
)

from app.core.config import (
    get_settings,  # جلب أسماء نماذج الـ Embedding والأبعاد ومزود الخدمة وحالة الإنتاج
)
from app.core.exceptions import (
    VectorStoreError,  # خطأ الدومين الموحّد (كود 503) لعزل أعطال النماذج عن العميل
)
from app.core.logging import (
    get_logger,  # المسجّل المنظم لتسجيل أحداث التحميل والأعطال بدون طباعة نصوص طبية
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.rag.embeddings)

_MAX_EMBED_TEXT_CHARS = 8000  # سقف طول النص الممرّر لنموذج ONNX لمنع تضخم الرام واستنزاف الـ CPU
_SPARSE_HASH_BUCKETS = 100_000  # عدد خانات الفهرس في البديل الحتمي لـ BM25
_TOKEN_PATTERN = re.compile(r"[\u0600-\u06FFa-zA-Z0-9]+")  # استخراج الكلمات العربية والإنجليزية والأرقام (مجمّع مسبقاً للسرعة)
_UNSAFE_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # حذف Null Bytes ومحارف التحكم قبل التمرير لـ FastEmbed


class SparseVectorPayload(TypedDict):  # هيكل صارم للمتجه المتناثر يطابق تماماً توقعات Qdrant (`models.SparseVector`)
    """Strongly typed sparse vector representation with sorted unique indices and finite weights."""  # وصف الهيكل

    indices: list[int]  # قائمة فهارس الكلمات الفريدة المرتبة تصاعدياً
    values: list[float]  # قائمة أوزان BM25 المحدودة والمقابلة لكل فهرس


def _clean_embedding_text(text: str) -> str:  # تنظيف النص وتقييد طوله قبل دخوله لنموذج الـ Tokenizer في FastEmbed
    """Strip unsafe control bytes and bound text length before tokenization."""  # وصف الدالة
    if not isinstance(text, str) or not text:  # حماية دفاعية ضد القيم الفارغة
        return ""  # إرجاع نص فارغ آمن
    return _UNSAFE_CONTROL_CHARS.sub("", text).strip()[:_MAX_EMBED_TEXT_CHARS]  # إزالة البايتات الخطرة والقص للسقف الآمن


def _apply_e5_prefix(text: str, *, model_name: str, prefix: str) -> str:  # إضافة بادئة E5 القياسية بدون تكرارها لو موجودة بالفعل
    """Prepend E5 task prefix ('passage: ' or 'query: ') when using an E5 embedding model."""  # وصف الدالة
    if "e5" not in model_name.lower():  # النماذج غير E5 لا تحتاج بادئة خاصة
        return text  # إرجاع النص كما هو
    if text.lower().startswith(prefix.lower()):  # منع تكرار البادئة لو النص مسبوق بها مسبقاً
        return text  # إرجاع النص كما هو
    return f"{prefix}{text}"  # إلحاق البادئة المطلوبة لتحسين جودة متجهات multilingual-e5-large


def _validate_dense_vector(raw_vec: Any, *, expected_dim: int) -> list[float]:  # تحويل المتجه الكثيف لقائمة float والتحقق من سلامته لـ Qdrant
    """Convert dense embedding output to finite Python floats and check dimensionality."""  # وصف الدالة
    values = raw_vec.tolist() if hasattr(raw_vec, "tolist") else list(raw_vec)  # تحويل numpy array إلى قائمة بايثون قياسية
    cleaned: list[float] = []  # تجميع الأرقام العشرية المفحوصة
    for val in values:  # المرور على كل بُعد في المتجه
        numeric = float(val)  # تحويل صريح إلى float قياسي
        if not math.isfinite(numeric):  # رفض أي قيمة NaN أو Infinity قبل ما تسمّم Qdrant
            raise VectorStoreError(  # خطأ 503 آمن للعميل مع تفاصيل داخلية للوج فقط
                "Embedding generation produced invalid vector values.",  # رسالة آمنة
                internal_detail="Non-finite float detected in dense embedding vector",  # تفاصيل للوج فقط
            )  # نهاية الرفع
        cleaned.append(numeric)  # إضافة القيمة السليمة
    if not cleaned:  # رفض أي متجه فارغ تماماً
        raise VectorStoreError(  # خطأ 503 آمن
            "Embedding generation produced an empty vector.",  # رسالة آمنة
            internal_detail="Dense embedding model returned zero-length vector",  # تفاصيل للوج
        )  # نهاية الرفع
    if expected_dim > 0 and len(cleaned) != expected_dim:  # تسجيل تحذير واضح لو أبعاد النموذج لا تطابق إعداد config.py
        logger.warning(  # تحذير مبكر يساعد في اكتشاف خطأ الإعدادات بدون كسر اختبارات Mock
            "embedding_dimension_mismatch",  # اسم الحدث
            expected_dim=expected_dim,  # البعد المضبوط في الإعدادات
            actual_dim=len(cleaned),  # البعد الفعلي الناتج من النموذج
        )  # نهاية التسجيل
    return cleaned  # إرجاع المتجه السليم


def _validate_sparse_vector(raw_sparse: Any) -> SparseVectorPayload:  # تحويل وفحص المتجه المتناثر وتجميع أي فهارس مكررة قبل Qdrant
    """Convert sparse embedding output to deduplicated, sorted ints and finite positive floats."""  # وصف الدالة
    raw_indices = raw_sparse.indices.tolist() if hasattr(raw_sparse.indices, "tolist") else list(raw_sparse.indices)  # فهارس الكلمات
    raw_values = raw_sparse.values.tolist() if hasattr(raw_sparse.values, "tolist") else list(raw_sparse.values)  # أوزان الكلمات
    aggregated: dict[int, float] = {}  # قاموس يضمن عدم تكرار نفس الفهرس ويجمع وزنه لو تكرر
    for idx_val, weight_val in zip(raw_indices, raw_values, strict=True):  # مطابقة كل فهرس بوزنه
        idx = int(idx_val)  # تحويل الفهرس لرقم صحيح قياسي
        weight = float(weight_val)  # تحويل الوزن لرقم عشري قياسي
        if idx < 0 or not math.isfinite(weight) or weight == 0.0:  # تجاهل الفهارس السالبة أو الأوزان التالفة/الصفرية
            continue  # الانتقال للعنصر التالي
        aggregated[idx] = aggregated.get(idx, 0.0) + weight  # تجميع الوزن للفهرس
    sorted_indices = sorted(aggregated.keys())  # ترتيب الفهارس تصاعدياً لأفضل أداء وتوافق مع Qdrant
    return {  # إرجاع المتجه المتناثر الموثّق
        "indices": sorted_indices,  # قائمة الفهارس الفريدة المرتبة
        "values": [aggregated[i] for i in sorted_indices],  # الأوزان المقابلة بنفس الترتيب
    }  # نهاية الإرجاع


class HybridEmbeddingService:  # الخدمة المركزية لتوليد المتجهات الكثيفة والمتناثرة بأمان كامل تحت التزامن متعدد الخيوط
    """Produces both dense semantic vectors and sparse lexical vectors for Qdrant hybrid search.

    Uses FastEmbed (`intfloat/multilingual-e5-large` + `Qdrant/bm25`) in production,
    with a deterministic lightweight fallback strictly for offline test/dev environments.
    """  # وصف الكلاس

    def __init__(self) -> None:  # تهيئة الإعدادات والقفل بدون تحميل النماذج الضخمة وقت الاستيراد
        self._settings = get_settings()  # جلب إعدادات النماذج والأبعاد وبيئة التشغيل
        self._dense_model: Any = None  # نموذج FastEmbed الكثيف (يُحمّل كسولاً مرة واحدة بأمان تحت القفل)
        self._sparse_model: Any = None  # نموذج FastEmbed المتناثر BM25 (يُحمّل كسولاً مرة واحدة بأمان تحت القفل)
        self._initialized = False  # لا يُضبط إلى True إلا بعد اكتمال التهيئة فعلياً لمنع سباق الخيوط
        self._load_lock = threading.Lock()  # قفل خيوط حقيقي يحمي التحميل عند الاستدعاء المتوازي من asyncio.to_thread

    def _lazy_load_models(self) -> None:  # تحميل نموذجي FastEmbed مرة واحدة فقط بأمان تام مع سياسة Fail-Closed في الإنتاج
        """Thread-safely initialize FastEmbed models once; fail closed in production on load failure."""  # وصف الدالة
        if self._initialized:  # مسار فائق السرعة بدون تكلفة قفل لكل الاستدعاءات بعد أول تحميل
            return  # النماذج جاهزة بالفعل
        with self._load_lock:  # منع أي خيطين من تحميل نموذج بحجم 2GB في نفس اللحظة أو السقوط الوهمي للـ fallback
            if self._initialized:  # فحص ثانٍ بعد دخول القفل (Double-Checked Locking)
                return  # خيط آخر أكمل التحميل بالفعل
            provider = (self._settings.embedding_provider or "fastembed").strip().lower()  # قراءة مزود الـ Embeddings المعتمد
            if provider == "hash_fallback":  # السماح الصريح بالبديل الحتمي في الاختبارات المؤتمتة فقط
                logger.info("embedding_hash_fallback_explicitly_enabled")  # تسجيل واضح في اللوج
                self._initialized = True  # إتمام التهيئة على وضع الاختبار
                return  # خروج مبكر بدون تحميل FastEmbed

            started_at = time.perf_counter()  # قياس زمن تحميل النماذج لمراقبة وقت إقلاع أول طلب
            try:  # محاولة استيراد وتحميل نموذجي Dense وSparse معاً
                from fastembed import (  # استيراد كسول لتسريع إقلاع FastAPI والاختبارات
                    SparseTextEmbedding,
                    TextEmbedding,
                )

                logger.info(  # تسجيل بدء التحميل بأسماء النماذج المضبوطة
                    "loading_embedding_models",  # اسم الحدث
                    dense=self._settings.embedding_model_name,  # اسم النموذج الدلالي الكثيف
                    sparse=self._settings.sparse_embedding_model,  # اسم النموذج النصي المتناثر
                )  # نهاية التسجيل
                dense_model = TextEmbedding(model_name=self._settings.embedding_model_name)  # تحميل نموذج Dense ONNX
                sparse_model = SparseTextEmbedding(model_name=self._settings.sparse_embedding_model)  # تحميل نموذج BM25
                self._dense_model = dense_model  # حفظ النموذج الكثيف بعد نجاح الاثنين معاً
                self._sparse_model = sparse_model  # حفظ النموذج المتناثر
                self._initialized = True  # إعلان اكتمال الجاهزية فقط بعد تحميل النموذجين بالكامل
                logger.info(  # تسجيل نجاح التحميل وزمنه بالمللي ثانية
                    "embedding_models_loaded",  # اسم الحدث
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # الزمن المستغرق
                )  # نهاية التسجيل
            except Exception as exc:  # لو فشل تحميل FastEmbed (مثل انقطاع التحميل أو ملف نموذج معطوب)
                if self._settings.is_production:  # قاعدة أمان شركات (Fail-Closed): ممنوع تسميم Qdrant الإنتاج بمتجهات عشوائية
                    logger.error(  # تسجيل خطأ حرج في اللوج
                        "fastembed_load_failed_in_production",  # اسم الحدث الحرج
                        error_type=exc.__class__.__name__,  # نوع الخطأ
                        error=str(exc),  # التفاصيل للوج الداخلي فقط
                    )  # نهاية التسجيل
                    raise VectorStoreError(  # إيقاف العملية بكود 503 آمن مع ترك _initialized=False للمحاولة لاحقاً
                        "Search embedding engine failed to initialize.",  # رسالة آمنة للعميل
                        internal_detail=str(exc),  # التفاصيل التقنية للوج فقط
                    ) from exc  # ربط الاستثناء
                logger.warning(  # في التطوير والاختبار فقط: السقوط للبديل الحتمي مع تحذير واضح في اللوج
                    "fastembed_unavailable_using_fallback",  # اسم الحدث
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل
                )  # نهاية التسجيل
                self._dense_model = None  # التأكد من تصفير المرجعين معاً لتفادي حالة نصف محمّلة
                self._sparse_model = None  # تصفير النموذج المتناثر
                self._initialized = True  # إتمام التهيئة على وضع Fallback المحلي للتطوير

    def warmup(self) -> None:  # دالة اختيارية لتسخين وتحميل النماذج مسبقاً وقت إقلاع السيرفر لتفادي بطء أول سؤال عميل
        """Eagerly load embedding models so the first customer request avoids cold-start latency."""  # وصف الدالة
        self._lazy_load_models()  # استدعاء التحميل المحمي بالقفل

    def embed_documents(self, texts: list[str]) -> tuple[list[list[float]], list[SparseVectorPayload]]:  # توليد متجهات دفعة فقرات للفهرسة
        """Generate validated dense and sparse embeddings for document passages."""  # وصف الدالة
        if not texts:  # معالجة سريعة للقائمة الفارغة بدون لمس نماذج ONNX
            return [], []  # قوائم فارغة متوافقة
        self._lazy_load_models()  # ضمان جاهزية النماذج بأمان متعدد الخيوط
        cleaned_texts = [_clean_embedding_text(t) for t in texts]  # تنظيف وتقييد طول كل فقرة قبل الـ Tokenization
        model_name = self._settings.embedding_model_name  # قراءة اسم النموذج مرة واحدة للدفعة كلها
        prefixed = [_apply_e5_prefix(t, model_name=model_name, prefix="passage: ") for t in cleaned_texts]  # إضافة بادئة E5 للفقرات

        if self._dense_model is not None and self._sparse_model is not None:  # المسار الإنتاجي الحقيقي عبر FastEmbed
            try:  # عزل أي عطل أثناء التشغيل داخل ONNX وإرجاع خطأ دومين آمن بدون طباعة نصوص المستندات
                dense_vecs = [  # توليد وفحص كل متجه كثيف
                    _validate_dense_vector(vec, expected_dim=self._settings.embedding_dimension)
                    for vec in self._dense_model.embed(prefixed)
                ]  # نهاية توليد المتجهات الكثيفة
                sparse_vecs = [  # توليد وفحص وترتيب كل متجه متناثر BM25
                    _validate_sparse_vector(sv) for sv in self._sparse_model.embed(cleaned_texts)
                ]  # نهاية توليد المتجهات المتناثرة
            except VectorStoreError:  # تمرير أخطاء الفحص كما هي
                raise  # إعادة الرفع
            except Exception as exc:  # أي عطل غير متوقع في ONNX Runtime
                logger.error(  # تسجيل العطل داخلياً بعدد القطع فقط بدون تسريب النصوص
                    "embed_documents_inference_failed",  # اسم الحدث
                    batch_size=len(cleaned_texts),  # حجم الدفعة
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل
                )  # نهاية التسجيل
                raise VectorStoreError(  # رد 503 آمن للعميل
                    "Failed to compute embeddings for the document batch.",  # رسالة آمنة
                    internal_detail=str(exc),  # تفاصيل للوج فقط
                ) from exc  # ربط الاستثناء
            if len(dense_vecs) != len(cleaned_texts) or len(sparse_vecs) != len(cleaned_texts):  # التحقق من تطابق عدد النواتج مع المدخلات
                raise VectorStoreError(  # حماية ضد أي خلل في عدد المتجهات العائدة
                    "Embedding engine returned mismatched vector counts.",  # رسالة آمنة
                    internal_detail=f"input={len(cleaned_texts)}, dense={len(dense_vecs)}, sparse={len(sparse_vecs)}",  # تفاصيل للوج
                )  # نهاية الرفع
            return dense_vecs, sparse_vecs  # إرجاع المتجهات الكثيفة والمتناثرة المفحوصة

        return (  # مسار التطوير والاختبار المغلق (Hash Fallback الحتمي)
            [self._deterministic_dense_vector(t) for t in cleaned_texts],  # متجهات كثيفة حتمية
            [self._deterministic_sparse_vector(t) for t in cleaned_texts],  # متجهات متناثرة حتمية بدون تصادم فهارس
        )  # نهاية المسار البديل

    def embed_query(self, query: str) -> tuple[list[float], SparseVectorPayload]:  # توليد متجهي سؤال العميل الواحد لعملية البحث
        """Generate validated dense and sparse embeddings for a user query."""  # وصف الدالة
        self._lazy_load_models()  # ضمان جاهزية النماذج بأمان متعدد الخيوط
        cleaned_query = _clean_embedding_text(query)  # تنظيف وتقييد طول سؤال العميل
        prefixed = _apply_e5_prefix(  # إضافة بادئة "query: " القياسية لنماذج E5 لتحسين دقة الاسترجاع
            cleaned_query, model_name=self._settings.embedding_model_name, prefix="query: "
        )  # نهاية تطبيق البادئة

        if self._dense_model is not None and self._sparse_model is not None:  # المسار الإنتاجي الحقيقي عبر FastEmbed
            try:  # عزل أي عطل أثناء توليد متجهات السؤال بدون طباعة سؤال العميل الطبي في اللوج
                raw_dense = next(iter(self._dense_model.embed([prefixed])), None)  # سحب المتجه الكثيف بأمان بدون StopIteration
                raw_sparse = next(iter(self._sparse_model.embed([cleaned_query])), None)  # سحب المتجه المتناثر بأمان
                if raw_dense is None or raw_sparse is None:  # التأكد من وجود النتيجتين قبل التحويل
                    raise VectorStoreError(  # خطأ 503 آمن
                        "Search embedding engine returned no vector for query.",  # رسالة آمنة
                        internal_detail="FastEmbed returned empty iterator for embed_query",  # تفاصيل للوج فقط
                    )  # نهاية الرفع
                dense_vec = _validate_dense_vector(raw_dense, expected_dim=self._settings.embedding_dimension)  # فحص المتجه الكثيف
                sparse_vec = _validate_sparse_vector(raw_sparse)  # فحص وترتيب المتجه المتناثر
                return dense_vec, sparse_vec  # إرجاع المتجهين الجاهزين لـ Qdrant
            except VectorStoreError:  # تمرير أخطاء الفحص كما هي
                raise  # إعادة الرفع
            except Exception as exc:  # أي خطأ ONNX غير متوقع أثناء البحث
                logger.error(  # تسجيل العطل داخلياً فقط بدون طباعة نص سؤال المريض (حماية PHI)
                    "embed_query_inference_failed",  # اسم الحدث
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل
                )  # نهاية التسجيل
                raise VectorStoreError(  # رد 503 آمن للعميل
                    "Failed to encode search query.",  # رسالة آمنة
                    internal_detail=str(exc),  # تفاصيل للوج فقط
                ) from exc  # ربط الاستثناء

        return self._deterministic_dense_vector(cleaned_query), self._deterministic_sparse_vector(cleaned_query)  # مسار التطوير والاختبار المغلق

    def _deterministic_dense_vector(self, text: str) -> list[float]:  # متجه كثيف حتمي مطبّع (L2) للاختبارات المحلية فقط باستخدام SHA-256
        """Deterministic normalized SHA-256 hash vector used only as an offline test/dev fallback."""  # وصف الدالة
        dim = max(1, int(self._settings.embedding_dimension))  # ضمان بُعد موجب مطابق لإعداد Qdrant
        tokens = _TOKEN_PATTERN.findall(text.lower())  # استخراج الكلمات العربية والإنجليزية والأرقام بالنمط المجمّع
        vec = [0.0] * dim  # تهيئة المتجه بالأصفار
        for tok in tokens:  # توزيع كل كلمة على خانة ثابتة باستخدام SHA-256 (متوافق 100% مع Ruff S324)
            h = int.from_bytes(hashlib.sha256(tok.encode("utf-8")).digest()[:8], "big")  # استخراج رقم 64-بت سريع وحتمي من SHA-256
            vec[h % dim] += 1.0  # زيادة وزن الخانة المقابلة للكلمة
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0  # تطبيع L2 ليتوافق المتجه مع مسافة COSINE في Qdrant
        return [v / norm for v in vec]  # إرجاع المتجه المطبّع

    @staticmethod  # دالة ثابتة تبني متجه BM25 حتمي للاختبارات المحلية مع تجميع الفهارس المتصادمة وترتيبها
    def _deterministic_sparse_vector(text: str) -> SparseVectorPayload:  # متجه متناثر نظيف بلا فهارس مكررة
        """Deterministic BM25-like sparse bag-of-words vector fallback with deduplicated sorted indices."""  # وصف الدالة
        tokens = _TOKEN_PATTERN.findall(text.lower())  # استخراج الكلمات العربية والإنجليزية والأرقام
        counts = Counter(tokens)  # حساب تكرار كل كلمة في النص
        buckets: dict[int, float] = {}  # قاموس يمنع تكرار نفس الفهرس عند تصادم الهاش (Qdrant ترفض الفهارس المكررة)
        for tok, freq in counts.items():  # المرور على كل كلمة وتكرارها
            idx = int.from_bytes(hashlib.sha256(tok.encode("utf-8")).digest()[:4], "big") % _SPARSE_HASH_BUCKETS  # فهرس حتمي بـ SHA-256
            buckets[idx] = buckets.get(idx, 0.0) + float(1.0 + math.log(freq))  # تجميع الوزن اللوغاريتمي لو حصل تصادم فهرس
        sorted_indices = sorted(buckets.keys())  # ترتيب الفهارس تصاعدياً كما يفضل Qdrant
        return {  # إرجاع المتجه المتناثر الموحّد
            "indices": sorted_indices,  # فهارس فريدة ومرتبة
            "values": [buckets[i] for i in sorted_indices],  # الأوزان المقابلة بنفس الترتيب
        }  # نهاية الإرجاع
