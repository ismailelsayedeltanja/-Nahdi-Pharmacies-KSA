"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/qdrant_store.py` ده هو "مخزن ومحرّك البحث الهجين في قاعدة المعرفة"
بتاعة صيدليات النهدي — بيدير الاتصال غير المتزامن بقاعدة بيانات المتجهات Qdrant
ويجمع بين قوتين في نفس الوقت:
1) البحث الدلالي بالمعنى (Dense Vectors عبر `multilingual-e5-large`) اللي بيفهم
   مقصد العميل حتى لو كتب بلهجة سعودية أو مصرية أو كلمات مختلفة عن الكتالوج.
2) البحث الدقيق بالكلمات والأسماء التجارية والتركيزات (Sparse BM25 + IDF) اللي
   بيلقط أسماء الأدوية والأرقام (زي Panadol 500mg أو 920024673) بدقة 100%.
وبيدمج النتيجتين داخل سيرفر Qdrant نفسه بخوارزمية Reciprocal Rank Fusion (RRF).

ليه التعديلات دي شغل شركات وبروداكشن؟
1) فك تجميد الـ Event Loop (`asyncio.to_thread` + التوازي):
   في الكود القديم كان بينادي `embed_documents` و`embed_query` (شغل CPU/ONNX ثقيل)
   مباشرة جوه `async def`، وده بيجمد السيرفر كله و`/health/live` مع كل بحث أو فهرسة!
   دلوقتي بنرحّل كل حسابات الـ Embedding لـ Thread جانبي بمهلة أمان، وبننفّذ استعلامات
   الـ Multi-Query بالتوازي (`asyncio.gather`) مع سقف استعلامات لسرعة استجابة مضاعفة.
2) منع تسريب البنية التحتية وأسئلة المرضى (Zero Infrastructure & PHI Leakage):
   - بدل ما نرجّع `f"Qdrant retrieval failed: {exc}"` للعميل (اللي ممكن تفضح IP
     السيرفر أو بورت Qdrant أو تفاصيل داخلية)، بنبعت رسالة آمنة ثابتة ونحفظ `str(exc)`
     في `internal_detail` للوج الداخلي بس (ومؤمّن بفلتر `logging.py`).
   - شيلنا طباعة `query=q` من اللوجات علشان أسئلة الأدوية والأعراض الطبية متتسجلش خام.
3) حماية التهيئة من السباقات المتزامنة + تقليل رحلات الشبكة:
   ضفنا `asyncio.Lock` مع علم `_collection_ready` في `ensure_collection_exists` علشان
   لو طلبين وصلوا في نفس اللحظة والسيرفر جديد ميحصلش تعارض `409 Conflict`، وعلشان
   ما نسألش Qdrant في كل دفعة فهرسة هل المجموعة موجودة طالما اتأكدنا فعلاً.
4) تحصين البيانات المسترجعة ضد انهيار Pydantic:
   - التحقق من أن `score` رقم محدود (مش `NaN` أو `Inf`)، وقص `title` و`category`
     و`excerpt` على حدود `SourceCitation` في `app/schemas/chat.py`، وفحص `metadata`
     إنه `dict` فعلي قبل التحويل علشان أي نقطة قديمة أو ناقصة في Qdrant متوقعش البحث.
   - حماية `delete_collection` لو المجموعة أصلاً غير موجودة، وتصفير `_collection_ready`،
     وفرض مهل زمنية (`asyncio.wait_for`) على كل عملية Qdrant بما فيها `check_health`.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/dependencies.py`: بينشئ نسخة واحدة (Singleton) من `QdrantHybridStore` ويمررلها `HybridEmbeddingService`.
2) `app/main.py`: بينادي `ensure_collection_exists()` وقت الإقلاع و`close()` وقت الإيقاف.
3) `app/api/v1/health.py`: بينادي `check_health()` بالتوازي مع Redis وPostgreSQL.
4) `app/api/v1/ingest.py`: بينادي `upsert_document_chunks` و`get_collection_stats` و`delete_collection`.
5) `app/rag/pipeline.py`: بينادي `hybrid_retrieve_documents` لاسترجاع المصادر قبل إعادة الترتيب (Reranking).
6) `app/rag/embeddings.py` و`app/rag/chunker.py` و`app/core/exceptions.py`: نموذج المتجهات والقطع والأخطاء الموحدة.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import asyncio  # لترحيل الـ Embedding لخيط جانبي (to_thread)، وتشغيل الاستعلامات بالتوازي، وفرض المهل والأقفال
import math  # للتحقق من محدودية درجات التطابق ومنع تسرب NaN/Infinity لنماذج Pydantic وJSON
import re  # للتحقق الصارم من فلتر التصنيف category_filter قبل إرساله لـ Qdrant
from typing import Any  # نوع مرن لقواميس الـ payload والبيانات الوصفية المسترجعة من Qdrant

from qdrant_client import (  # العميل الرسمي غير المتزامن ونماذج استعلامات وفهارس Qdrant
    AsyncQdrantClient,
    models,
)

from app.core.config import (
    get_settings,  # جلب رابط ومفتاح واسم المجموعة وأبعاد المتجهات وإعدادات البحث الهجين
)
from app.core.exceptions import (
    VectorStoreError,  # خطأ الدومين الموحد (كود 503) الذي يفصل الرسالة الآمنة عن التفاصيل الداخلية
)
from app.core.logging import get_logger  # المسجّل المنظم (JSON + request_id + فلتر إخفاء الأسرار)
from app.rag.chunker import DocumentChunk  # هيكل الفقرة المقطّعة الجاهزة للفهرسة
from app.rag.embeddings import (
    HybridEmbeddingService,  # خدمة توليد المتجهات الكثيفة (Dense) والمتناثرة (Sparse BM25)
)
from app.schemas.chat import SourceCitation  # نموذج المصدر الموثق العائد لمحرك الـ RAG والواجهة
from app.schemas.ingest import CollectionStatsResponse  # نموذج إحصائيات مجموعة Qdrant الحية

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.rag.qdrant_store)

DENSE_VECTOR_NAME = "dense"  # الاسم المعتمد للمتجه الدلالي (multilingual-e5-large) داخل مجموعة Qdrant
SPARSE_VECTOR_NAME = "sparse"  # الاسم المعتمد للمتجه النصي المتناثر (BM25 + IDF) داخل مجموعة Qdrant

_QDRANT_HTTP_TIMEOUT_SECONDS = 15  # مهلة الاتصال الافتراضية لعميل AsyncQdrantClient بالثواني
_EMBED_TIMEOUT_SECONDS = 60.0  # سقف مهلة توليد المتجهات في الخيط الجانبي لحماية موارد الـ CPU
_UPSERT_BATCH_TIMEOUT_SECONDS = 30.0  # مهلة رفع دفعة واحدة (64 نقطة) إلى Qdrant
_SEARCH_TIMEOUT_SECONDS = 15.0  # مهلة تنفيذ استعلام بحث واحد في Qdrant
_HEALTH_TIMEOUT_SECONDS = 3.0  # مهلة فحص الجاهزية السريع لـ /api/v1/health/ready
_UPSERT_BATCH_SIZE = 64  # حجم الدفعة المثالي لرفع المتجهات إلى Qdrant بدون ضغط على الشبكة أو الرام
_MAX_QUERIES_PER_RETRIEVAL = 6  # سقف عدد صيغ السؤال الممررة للبحث المتعدد لمنع تضخم الاستعلامات
_MAX_TOP_K = 50  # سقف أقصى لعدد المصادر المسترجعة في طلب واحد حمايةً للرام ومرحلة الـ Reranker
_MAX_QUERY_CHARS = 1000  # سقف طول كل استعلام بحث مرسل لمحرك الـ Embedding
_MAX_EXCERPT_CHARS = 4000  # مطابق لسقف SourceCitation.excerpt في app/schemas/chat.py
_MAX_TITLE_CHARS = 300  # مطابق لسقف SourceCitation.title في app/schemas/chat.py
_MAX_CATEGORY_CHARS = 64  # مطابق لسقف SourceCitation.category في app/schemas/chat.py
_CATEGORY_FILTER_PATTERN = re.compile(r"^[A-Za-z0-9_\-\u0600-\u06FF ]{1,64}$")  # نمط آمن لفلتر التصنيف مطابق لـ chat.py وingest.py


class QdrantHybridStore:  # المدير المركزي لمخزن Qdrant الهجين (Dense + Sparse RRF) والفهرسة والبحث والإحصائيات
    """Manages Qdrant collections with named dense + sparse vectors and server-side RRF fusion."""  # وصف الكلاس

    def __init__(self, embedding_service: HybridEmbeddingService) -> None:  # حقن خدمة الـ Embeddings وتهيئة عميل Qdrant
        self._settings = get_settings()  # جلب إعدادات المشروع الموثقة من الرام
        self._embeddings = embedding_service  # خدمة توليد المتجهات الكثيفة والمتناثرة
        api_key = (self._settings.qdrant_api_key or "").strip() or None  # تحويل المفتاح الفارغ إلى None لتفادي إرسال هيدر فارغ
        self._client = AsyncQdrantClient(  # إنشاء العميل غير المتزامن الوحيد للخدمة (Singleton)
            url=self._settings.qdrant_url,  # عنوان سيرفر Qdrant (محلي في Docker أو Qdrant Cloud)
            api_key=api_key,  # مفتاح المصادقة لو مفعّل في الإنتاج
            timeout=_QDRANT_HTTP_TIMEOUT_SECONDS,  # مهلة HTTP قياسية لمنع تعليق الطلبات
        )  # نهاية بناء العميل
        self._collection = self._settings.qdrant_collection_name  # اسم المجموعة النشطة لقاعدة معرفة النهدي
        self._init_lock = asyncio.Lock()  # قفل يمنع تعارض إنشاء المجموعة لو طلبين دخلوا معاً وقت الإقلاع
        self._collection_ready = False  # مؤشر ذاكرة يتفادى فحص collection_exists الشبكي مع كل دفعة فهرسة

    async def ensure_collection_exists(self) -> None:  # إنشاء المجموعة الهجينة وفهارس التصنيف واللغة بأمان تام ضد التزامن
        """Idempotently create the hybrid dense+sparse Qdrant collection and payload indexes."""  # وصف الدالة
        if self._collection_ready:  # مسار سريع: لو اتأكدنا قبل كده إن المجموعة جاهزة نرجع فوراً بدون رحلة شبكة
            return  # خروج فوري
        async with self._init_lock:  # قفل متزامن يضمن إن طلب واحد بس يبني المجموعة عند الإقلاع
            if self._collection_ready:  # فحص ثانٍ بعد دخول القفل (Double-Checked Locking)
                return  # خروج فوري
            try:  # التحقق والإنشاء مع امتصاص أي سباق بين عدة Workers في Docker/Kubernetes
                exists = await asyncio.wait_for(  # فحص وجود المجموعة بمهلة أمان
                    self._client.collection_exists(self._collection),  # استعلام الوجود
                    timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
                )  # نتيجة الفحص
                if not exists:  # بناء المجموعة فقط لو غير موجودة فعلاً
                    logger.info("creating_qdrant_hybrid_collection", collection=self._collection)  # تسجيل بدء الإنشاء
                    try:  # عزل حالة لو Worker موازٍ أنشأ المجموعة في نفس اللحظة
                        await asyncio.wait_for(  # إنشاء المجموعة الهجينة بمتجه Dense + متجه Sparse BM25 IDF
                            self._client.create_collection(
                                collection_name=self._collection,  # اسم المجموعة
                                vectors_config={  # إعداد المتجه الدلالي الكثيف
                                    DENSE_VECTOR_NAME: models.VectorParams(
                                        size=self._settings.embedding_dimension,  # أبعاد النموذج (1024 لـ multilingual-e5-large)
                                        distance=models.Distance.COSINE,  # مسافة جيب التمام المثالية للبحث الدلالي
                                    )
                                },
                                sparse_vectors_config={  # إعداد المتجه المتناثر للكلمات الدقيقة (BM25)
                                    SPARSE_VECTOR_NAME: models.SparseVectorParams(
                                        modifier=models.Modifier.IDF,  # تفعيل وزن IDF داخل سيرفر Qdrant لرفع دقة المصطلحات الطبية
                                    )
                                },
                            ),
                            timeout=_UPSERT_BATCH_TIMEOUT_SECONDS,  # سقف المهلة
                        )  # اكتمال إنشاء المجموعة
                    except Exception as create_exc:  # التحقق لو الخطأ سببه إن Worker تاني سبقنا وأنشأ المجموعة (409 Conflict)
                        still_exists = await self._client.collection_exists(self._collection)  # إعادة الفحص
                        if not still_exists:  # لو المجموعة فعلاً ماتبنتش نعيد رفع الخطأ الأصلي
                            raise create_exc  # تمرير الخطأ لمعالج الفشل الخارجي
                    for field_name in ("category", "language"):  # بناء فهارس Keyword سريعة لتسريع الفلترة بالتصنيف واللغة
                        await asyncio.wait_for(  # إنشاء كل فهرس بمهلة أمان
                            self._client.create_payload_index(
                                collection_name=self._collection,  # اسم المجموعة
                                field_name=field_name,  # اسم الحقل المفهرس
                                field_schema=models.PayloadSchemaType.KEYWORD,  # نوع فهرس مطابقة نصية دقيقة وسريعة
                            ),
                            timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
                        )  # اكتمال إنشاء الفهرس
                self._collection_ready = True  # تعليم المجموعة كجاهزة لتسريع كل الطلبات التالية
            except VectorStoreError:  # تمرير خطأ الدومين كما هو بدون إعادة تغليفه
                raise  # إعادة الرفع
            except Exception as exc:  # تسجيل التفاصيل الداخلية وإرجاع رسالة آمنة للعميل بدون كشف عنوان Qdrant
                logger.error(  # تسجيل الخطأ في اللوج الداخلي فقط
                    "qdrant_collection_init_failed",  # اسم الحدث
                    collection=self._collection,  # اسم المجموعة
                    error_type=exc.__class__.__name__,  # نوع الاستثناء
                    error=str(exc),  # التفاصيل التقنية للوج فقط
                )  # نهاية التسجيل
                raise VectorStoreError(  # رد 503 آمن لا يكشف البنية التحتية للعميل
                    "Knowledge base storage could not be initialized.",  # رسالة آمنة للعميل
                    internal_detail=str(exc),  # التفاصيل الداخلية لـ exceptions.py/logs فقط
                ) from exc  # ربط سبب الاستثناء

    async def upsert_document_chunks(self, chunks: list[DocumentChunk]) -> int:  # توليد المتجهات في خيط جانبي ورفعها على دفعات لـ Qdrant
        """Embed chunks off the event loop and upsert dense + sparse vectors into Qdrant in batches."""  # وصف الدالة
        if not chunks:  # لا يوجد عمل لو القائمة فارغة
            return 0  # صفر نقاط مفهرسة
        await self.ensure_collection_exists()  # ضمان جاهزية المجموعة قبل الرفع

        texts = [c.content for c in chunks]  # استخراج النصوص للتمرير الدفعي لنماذج FastEmbed
        try:  # ترحيل حسابات الـ Embedding الثقيلة لخيط جانبي بمهلة أمان حتى لا يتجمد FastAPI
            dense_vecs, sparse_vecs = await asyncio.wait_for(  # سقف 60 ثانية لتوليد متجهات الدفعة
                asyncio.to_thread(self._embeddings.embed_documents, texts),  # تشغيل ONNX/CPU بعيداً عن الـ Event Loop
                timeout=_EMBED_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام المتجهات الكثيفة والمتناثرة
        except TimeoutError as exc:  # لو توليد المتجهات عدّى المهلة
            logger.error("qdrant_embed_documents_timeout", chunk_count=len(chunks))  # تسجيل العطل
            raise VectorStoreError(  # رد 503 آمن للعميل
                "Document embedding timed out. Please retry with a smaller batch.",  # رسالة آمنة
                internal_detail=f"embed_documents exceeded {_EMBED_TIMEOUT_SECONDS}s",  # تفاصيل للوج فقط
            ) from exc  # ربط الاستثناء
        except Exception as exc:  # أي عطل في محرك FastEmbed
            logger.error("qdrant_embed_documents_failed", chunk_count=len(chunks), error_type=exc.__class__.__name__, error=str(exc))  # تسجيل العطل
            raise VectorStoreError(  # رد 503 آمن
                "Failed to generate embeddings for uploaded documents.",  # رسالة آمنة للعميل
                internal_detail=str(exc),  # تفاصيل للوج فقط
            ) from exc  # ربط الاستثناء

        points: list[models.PointStruct] = []  # تجميع نقاط Qdrant الجاهزة للرفع
        for chunk, d_vec, s_vec in zip(chunks, dense_vecs, sparse_vecs, strict=True):  # مطابقة كل قطعة بمتجهاتها بالترتيب الصارم
            points.append(  # بناء كائن النقطة بالمتجهين الكثيف والمتناثر والبيانات الوصفية
                models.PointStruct(
                    id=chunk.chunk_id,  # معرف UUID5 الحتمي (يضمن Upsert نظيف بدون تكرار)
                    vector={  # قاموس المتجهات المسماة (Named Vectors)
                        DENSE_VECTOR_NAME: d_vec,  # المتجه الدلالي
                        SPARSE_VECTOR_NAME: models.SparseVector(  # المتجه النصي المتناثر BM25
                            indices=s_vec["indices"],  # فهارس الكلمات
                            values=s_vec["values"],  # أوزان الكلمات
                        ),
                    },
                    payload={  # البيانات المخزنة مع النقطة للاسترجاع والعرض والفلترة
                        "title": chunk.title,  # عنوان المستند أو المنتج
                        "content": chunk.content,  # نص الفقرة الكامل
                        "category": chunk.category,  # التصنيف المفهرس
                        "language": chunk.language,  # اللغة المفهرسة
                        "metadata": chunk.metadata if isinstance(chunk.metadata, dict) else {},  # ضمان سلامة قاموس البيانات الوصفية
                    },
                )
            )  # نهاية إضافة النقطة

        try:  # رفع النقاط على دفعات 64 نقطة بمهلة أمان لكل دفعة
            for start in range(0, len(points), _UPSERT_BATCH_SIZE):  # تقسيم القائمة لدفعات متوازنة
                batch = points[start : start + _UPSERT_BATCH_SIZE]  # الشريحة الحالية
                await asyncio.wait_for(  # فرض مهلة 30 ثانية لكل دفعة رفع
                    self._client.upsert(
                        collection_name=self._collection,  # المجموعة المستهدفة
                        points=batch,  # نقاط الدفعة
                        wait=True,  # انتظار تأكيد Qdrant قبل إعلان الفهرسة للعميل
                    ),
                    timeout=_UPSERT_BATCH_TIMEOUT_SECONDS,  # سقف المهلة
                )  # اكتمال رفع الدفعة
        except TimeoutError as exc:  # لو Qdrant اتأخر عن المهلة
            logger.error("qdrant_upsert_timeout", collection=self._collection, total_points=len(points))  # تسجيل العطل
            raise VectorStoreError(  # رد 503 آمن
                "Knowledge base indexing timed out. Please retry shortly.",  # رسالة آمنة
                internal_detail=f"upsert batch exceeded {_UPSERT_BATCH_TIMEOUT_SECONDS}s",  # تفاصيل للوج فقط
            ) from exc  # ربط الاستثناء
        except Exception as exc:  # أي خطأ شبكة أو اتصال مع Qdrant أثناء الرفع
            self._collection_ready = False  # إعادة فحص المجموعة في الطلب التالي تحسباً لو حُذفت خارجياً
            logger.error(  # تسجيل تفاصيل العطل في اللوج فقط
                "qdrant_upsert_failed",  # اسم الحدث
                collection=self._collection,  # اسم المجموعة
                total_points=len(points),  # عدد النقاط
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل
            raise VectorStoreError(  # رد 503 آمن بدون تسريب تفاصيل السيرفر
                "Failed to store indexed documents in the knowledge base.",  # رسالة آمنة للعميل
                internal_detail=str(exc),  # التفاصيل الداخلية للوج فقط
            ) from exc  # ربط الاستثناء

        logger.info("qdrant_chunks_upserted", count=len(points), collection=self._collection)  # تسجيل نجاح الفهرسة
        return len(points)  # إرجاع إجمالي النقاط المفهرسة

    async def _search_single_query(  # تنفيذ بحث هجين (Dense + Sparse RRF) لصيغة سؤال واحدة بعيداً عن تجميد الـ Event Loop
        self,  # النسخة الحالية
        query_text: str,  # نص الاستعلام النظيف
        *,  # معاملات مسماة للوضوح
        limit: int,  # عدد النتائج المطلوبة
        query_filter: models.Filter | None,  # فلتر التصنيف الاختياري
    ) -> list[Any]:  # ترجّع قائمة نقاط Qdrant المسترجعة (ScoredPoint)
        """Embed one query off the event loop and execute hybrid RRF or dense-only search in Qdrant."""  # وصف الدالة
        dense_vec, sparse_vec = await asyncio.wait_for(  # توليد متجهات السؤال في خيط جانبي بمهلة أمان
            asyncio.to_thread(self._embeddings.embed_query, query_text),  # عدم تجميد الـ Event Loop أثناء ONNX inference
            timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
        )  # استلام متجهي السؤال
        sparse_indices = sparse_vec.get("indices") or []  # قراءة فهارس BM25 بأمان
        sparse_values = sparse_vec.get("values") or []  # قراءة أوزان BM25 بأمان

        if self._settings.rag_enable_hybrid_search and sparse_indices and sparse_values:  # المسار الأساسي: بحث هجين Dense + Sparse ودمج RRF
            response = await asyncio.wait_for(  # استعلام هجين بمهلة أمان
                self._client.query_points(
                    collection_name=self._collection,  # اسم المجموعة
                    prefetch=[  # خطوتان استرجاع متوازيتان داخل سيرفر Qdrant قبل الدمج
                        models.Prefetch(  # استرجاع بالمعنى الدلالي (Dense)
                            query=dense_vec,  # متجه السؤال الكثيف
                            using=DENSE_VECTOR_NAME,  # اسم المتجه الكثيف
                            limit=limit * 2,  # سحب ضعف العدد لإعطاء خوارزمية RRF مساحة دمج أدق
                            filter=query_filter,  # تطبيق فلتر التصنيف إن وُجد
                        ),
                        models.Prefetch(  # استرجاع بالكلمات والتركيزات الدقيقة (Sparse BM25)
                            query=models.SparseVector(indices=sparse_indices, values=sparse_values),  # متجه السؤال المتناثر
                            using=SPARSE_VECTOR_NAME,  # اسم المتجه المتناثر
                            limit=limit * 2,  # سحب ضعف العدد للدمج
                            filter=query_filter,  # نفس فلتر التصنيف
                        ),
                    ],
                    query=models.FusionQuery(fusion=models.Fusion.RRF),  # دمج الترتيبين داخل Qdrant بخوارزمية RRF
                    limit=limit,  # الحد النهائي للنتائج
                    with_payload=True,  # جلب نص الفقرة والبيانات الوصفية مع النتيجة
                ),
                timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام الاستجابة الهجينة
        else:  # المسار الاحتياطي: بحث دلالي كثيف فقط إذا كان البحث الهجين معطلاً أو الاستعلام بلا كلمات متناثرة
            response = await asyncio.wait_for(  # استعلام كثيف بمهلة أمان
                self._client.query_points(
                    collection_name=self._collection,  # اسم المجموعة
                    query=dense_vec,  # متجه السؤال الكثيف
                    using=DENSE_VECTOR_NAME,  # اسم المتجه الكثيف
                    query_filter=query_filter,  # تطبيق الفلتر
                    limit=limit,  # عدد النتائج
                    with_payload=True,  # جلب النص والبيانات الوصفية
                ),
                timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام الاستجابة
        return list(response.points)  # إرجاع قائمة النقاط المسترجعة

    async def hybrid_retrieve_documents(  # البحث الهجين متعدد الصيغ بالتوازي مع إزالة التكرار وتحصين بيانات المصادر
        self,  # النسخة الحالية
        queries: list[str],  # قائمة صيغ السؤال (السؤال الأصلي + صيغة البحث المحسنة / Multi-Query)
        *,  # معاملات مسماة للوضوح
        top_k: int | None = None,  # عدد المصادر النهائية المطلوبة (افتراضي من الإعدادات)
        category_filter: str | None = None,  # فلتر تصنيف اختياري (مثل branches / otc / delivery)
    ) -> list[SourceCitation]:  # ترجّع قائمة مصادر موثقة ومرتبة تنازلياً حسب أعلى درجة تطابق
        """Run Hybrid Dense + Sparse RRF search concurrently across bounded expanded queries and deduplicate."""  # وصف الدالة
        # تنظيف وإزالة التكرار وتقييد عدد وطول الاستعلامات لمنع استهلاك مفرط للـ CPU وQdrant
        clean_queries: list[str] = []  # تجميع الاستعلامات الفريدة الصالحة فقط
        seen_queries: set[str] = set()  # منع تكرار نفس الاستعلام مرتين
        for raw_q in queries:  # المرور على الاستعلامات الواردة
            if not isinstance(raw_q, str):  # تخطي أي عنصر غير نصي
                continue  # الانتقال للتالي
            cleaned = raw_q.strip()[:_MAX_QUERY_CHARS]  # تنظيف وتقييد الطول
            if cleaned and cleaned not in seen_queries:  # قبول الاستعلامات غير الفارغة والفريدة فقط
                seen_queries.add(cleaned)  # تسجيله
                clean_queries.append(cleaned)  # إضافته للبحث
            if len(clean_queries) >= _MAX_QUERIES_PER_RETRIEVAL:  # التوقف عند سقف 6 استعلامات
                break  # نهاية الجمع
        if not clean_queries:  # لو لم تتبقَّ أي استعلامات صالحة نرجع قائمة فارغة فوراً
            return []  # لا توجد نتائج

        requested_k = top_k if top_k is not None else self._settings.rag_top_k_retrieval  # اختيار العدد المطلوب
        limit = max(1, min(int(requested_k), _MAX_TOP_K))  # حصر top_k بين 1 و50 لحماية الذاكرة والـ Reranker
        query_filter = self._build_metadata_filter(category_filter)  # بناء فلتر التصنيف بعد التحقق من سلامته

        try:  # تنفيذ استعلامات Multi-Query بالتوازي لتقليص زمن البحث لوقت أبطأ استعلام واحد فقط
            batch_points = await asyncio.gather(  # تشغيل كل استعلام معاً في نفس اللحظة
                *(self._search_single_query(q, limit=limit, query_filter=query_filter) for q in clean_queries)
            )  # استلام قائمة قوائم النقاط
        except TimeoutError as exc:  # لو البحث عدّى المهلة الزمنية
            logger.error(  # تسجيل العطل بدون طباعة نص سؤال العميل الطبي (حماية PHI)
                "qdrant_hybrid_search_timeout",  # اسم الحدث
                collection=self._collection,  # اسم المجموعة
                query_count=len(clean_queries),  # عدد الاستعلامات فقط
                category_filter=category_filter,  # الفلتر إن وُجد
            )  # نهاية التسجيل
            raise VectorStoreError(  # رد 503 آمن للعميل
                "Knowledge base search timed out. Please try again shortly.",  # رسالة آمنة
                internal_detail=f"query_points exceeded {_SEARCH_TIMEOUT_SECONDS}s",  # تفاصيل للوج فقط
            ) from exc  # ربط الاستثناء
        except Exception as exc:  # أي عطل في Qdrant أو الـ Embedding أثناء البحث
            logger.error(  # تسجيل العطل بدون طباعة سؤال العميل الطبي الخام
                "qdrant_hybrid_search_failed",  # اسم الحدث
                collection=self._collection,  # اسم المجموعة
                query_count=len(clean_queries),  # عدد الاستعلامات
                category_filter=category_filter,  # الفلتر
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل (مؤمنة بفلتر logging.py)
            )  # نهاية التسجيل
            raise VectorStoreError(  # رد 503 آمن لا يكشف تفاصيل Qdrant الداخلية للعميل
                "Knowledge base search is temporarily unavailable.",  # رسالة آمنة للعميل
                internal_detail=str(exc),  # التفاصيل التقنية للوج فقط
            ) from exc  # ربط الاستثناء

        merged_results: dict[str, SourceCitation] = {}  # قاموس دمج يمنع تكرار نفس القطعة ويحتفظ بأعلى درجة تطابق لها
        for points in batch_points:  # المرور على نتائج كل استعلام
            for point in points:  # المرور على كل نقطة مسترجعة
                payload: dict[str, Any] = point.payload if isinstance(point.payload, dict) else {}  # حماية ضد payload=None
                cid = str(point.id)[:128] or "unknown"  # ضمان توافق المعرف مع حدود SourceCitation
                raw_score = float(point.score) if point.score is not None else 0.0  # قراءة درجة التطابق
                safe_score = round(raw_score, 4) if math.isfinite(raw_score) else 0.0  # منع NaN/Inf اللي بتكسر Pydantic وJSON
                if cid not in merged_results or safe_score > merged_results[cid].score:  # الاحتفاظ بالنسخة الأعلى تقييماً لكل قطعة
                    raw_meta = payload.get("metadata")  # قراءة البيانات الوصفية المخزنة
                    safe_meta = dict(raw_meta) if isinstance(raw_meta, dict) else {}  # ضمان إنها dict سليم بدون TypeError
                    merged_results[cid] = SourceCitation(  # بناء كائن المصدر الموثق ضمن حدود Pydantic الصارمة
                        chunk_id=cid,  # معرف القطعة
                        title=str(payload.get("title") or "Nahdi Knowledge Base")[:_MAX_TITLE_CHARS],  # العنوان ضمن الحد الأقصى
                        category=str(payload.get("category") or "general")[:_MAX_CATEGORY_CHARS],  # التصنيف ضمن الحد الأقصى
                        score=safe_score,  # درجة التطابق المحدودة والسليمة
                        excerpt=str(payload.get("content") or "")[:_MAX_EXCERPT_CHARS],  # مقتطف القطعة ضمن الحد الأقصى
                        metadata=safe_meta,  # البيانات الوصفية السليمة
                    )  # نهاية بناء المصدر

        sorted_hits = sorted(merged_results.values(), key=lambda x: x.score, reverse=True)  # ترتيب المصادر من الأعلى تطابقاً للأقل
        return sorted_hits[:limit]  # إرجاع أفضل top_k مصدر لمرحلة إعادة الترتيب (Reranker)

    async def get_collection_stats(self) -> CollectionStatsResponse:  # جلب إحصائيات مجموعة Qdrant الحية بمهلة أمان
        """Return live point count and collection status from Qdrant."""  # وصف الدالة
        try:  # استعلام الحالة مع مهلة أمان وإخفاء تفاصيل الأخطاء الداخلية
            exists = await asyncio.wait_for(  # التحقق هل المجموعة أنشئت بالفعل
                self._client.collection_exists(self._collection),  # استعلام الوجود
                timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
            )  # نتيجة الفحص
            if not exists:  # لو لسه ماتبنتش نرجّع أصفار وحالة not_created بنظافة
                return CollectionStatsResponse(  # إرجاع رد متوافق تماماً مع الواجهة والاختبارات
                    collection_name=self._collection,  # اسم المجموعة
                    points_count=0,  # صفر نقاط
                    vectors_count=0,  # صفر متجهات
                    status="not_created",  # حالة واضحة
                )  # نهاية حالة عدم الإنشاء
            info = await asyncio.wait_for(  # جلب تفاصيل وإحصائيات المجموعة
                self._client.get_collection(self._collection),  # استعلام الإحصائيات
                timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
            )  # استلام معلومات المجموعة
            points = max(0, int(info.points_count or 0))  # ضمان عدد غير سالب مطابق لنموذج CollectionStatsResponse
            raw_status = info.status.value if hasattr(info.status, "value") else str(info.status)  # استخراج اسم الحالة كنص
            return CollectionStatsResponse(  # إرجاع الإحصائيات الموثقة
                collection_name=self._collection,  # اسم المجموعة
                points_count=points,  # عدد النقاط المفهرسة
                vectors_count=points,  # عدد المتجهات المفهرسة
                status=str(raw_status or "unknown")[:64],  # الحالة النصية ضمن سقف الطول
            )  # نهاية الرد
        except Exception as exc:  # تسجيل الخطأ داخلياً وإرجاع رد 503 آمن للعميل
            logger.error(  # تسجيل تفاصيل العطل داخلياً فقط
                "qdrant_stats_failed",  # اسم الحدث
                collection=self._collection,  # اسم المجموعة
                error_type=exc.__class__.__name__,  # نوع الخطأ
                error=str(exc),  # التفاصيل
            )  # نهاية التسجيل
            raise VectorStoreError(  # خطأ دومين آمن لا يكشف تفاصيل Qdrant
                "Failed to retrieve knowledge base statistics.",  # رسالة آمنة للعميل
                internal_detail=str(exc),  # التفاصيل الداخلية للوج فقط
            ) from exc  # ربط الاستثناء

    async def delete_collection(self) -> None:  # حذف المجموعة بالكامل (عملية إدارية) مع تصفير حالة الجاهزية بأمان
        """Drop the Qdrant collection cleanly (admin reset) and invalidate local readiness state."""  # وصف الدالة
        async with self._init_lock:  # منع التداخل مع أي محاولة إنشاء متزامنة أثناء الحذف
            try:  # فحص الوجود قبل الحذف علشان حذف مجموعة غير موجودة ما يرميش 404/500
                exists = await asyncio.wait_for(  # التحقق بمهلة أمان
                    self._client.collection_exists(self._collection),  # استعلام الوجود
                    timeout=_SEARCH_TIMEOUT_SECONDS,  # سقف المهلة
                )  # نتيجة الفحص
                if exists:  # تنفيذ الحذف فقط لو المجموعة قائمة بالفعل
                    await asyncio.wait_for(  # حذف المجموعة بمهلة أمان
                        self._client.delete_collection(self._collection),  # أمر الحذف
                        timeout=_UPSERT_BATCH_TIMEOUT_SECONDS,  # سقف المهلة
                    )  # اكتمال الحذف
                self._collection_ready = False  # إجبار ensure_collection_exists على إعادة البناء في الاستدعاء التالي
                logger.warning("qdrant_collection_deleted", collection=self._collection)  # تسجيل العملية الإدارية للرقابة
            except Exception as exc:  # تسجيل التفاصيل وإرجاع خطأ دومين آمن
                self._collection_ready = False  # تصفير الحالة احتياطياً
                logger.error(  # تسجيل العطل داخلياً
                    "qdrant_delete_collection_failed",  # اسم الحدث
                    collection=self._collection,  # اسم المجموعة
                    error_type=exc.__class__.__name__,  # نوع الخطأ
                    error=str(exc),  # التفاصيل
                )  # نهاية التسجيل
                raise VectorStoreError(  # رد 503 آمن للعميل
                    "Failed to reset the knowledge base collection.",  # رسالة آمنة
                    internal_detail=str(exc),  # التفاصيل التقنية للوج فقط
                ) from exc  # ربط الاستثناء

    async def check_health(self) -> bool:  # فحص جاهزية سريع ومحدد المهلة يناديه /api/v1/health/ready
        """Check Qdrant readiness with a strict timeout."""  # وصف الدالة
        try:  # فحص الاتصال بمهلة 3 ثواني فقط لمنع تعليق فحوصات Docker/K8s
            await asyncio.wait_for(self._client.get_collections(), timeout=_HEALTH_TIMEOUT_SECONDS)  # استعلام خفيف لقائمة المجموعات
            return True  # Qdrant حي وجاهز
        except Exception as exc:  # تسجيل سبب الفشل داخلياً فقط وإرجاع False بأمان
            logger.warning("qdrant_health_check_failed", error_type=exc.__class__.__name__, error=str(exc))  # تحذير منظم
            return False  # إبلاغ /health/ready إن Qdrant غير متاح

    async def close(self) -> None:  # إغلاق عميل Qdrant بنظافة وقت إيقاف السيرفر من app_lifespan
        """Close the async Qdrant client and release underlying HTTP sockets cleanly."""  # وصف الدالة
        self._collection_ready = False  # تصفير حالة الجاهزية
        try:  # إغلاق آمن بدون تعطيل إيقاف باقي خدمات السيرفر
            await self._client.close()  # إغلاق جلسة httpx داخل عميل Qdrant
            logger.info("qdrant_client_closed", collection=self._collection)  # تسجيل نجاح الإغلاق
        except Exception as exc:  # تسجيل تحذير فقط عند أي خطأ إغلاق
            logger.warning("qdrant_client_close_failed", error_type=exc.__class__.__name__, error=str(exc))  # تحذير منظم

    @staticmethod  # بناء فلتر Qdrant للتصنيف بعد تنظيفه والتحقق من سلامته
    def _build_metadata_filter(category_filter: str | None) -> models.Filter | None:  # تحويل اسم التصنيف لشرط مطابقة Qdrant آمن
        """Build a validated Qdrant keyword filter for the category payload field."""  # وصف الدالة
        if not category_filter or not isinstance(category_filter, str):  # لا يوجد فلتر
            return None  # البحث في كل التصنيفات
        cleaned = category_filter.strip()  # إزالة المسافات الزائدة
        if not cleaned or not _CATEGORY_FILTER_PATTERN.fullmatch(cleaned):  # تجاهل أي فلتر فاضي أو يحتوي رموزاً غير مسموحة
            logger.warning("qdrant_invalid_category_filter_ignored")  # تسجيل تحذير أمني بدون طباعة النص المرفوض الخام
            return None  # عدم تمرير فلتر غير صالح لـ Qdrant
        return models.Filter(  # بناء شرط تطابق تام على فهرس category
            must=[  # قائمة الشروط الإلزامية
                models.FieldCondition(  # شرط على حقل واحد
                    key="category",  # الحقل المفهرس كـ KEYWORD
                    match=models.MatchValue(value=cleaned),  # مطابقة دقيقة مع القيمة المنضّفة
                )
            ]
        )  # نهاية بناء الفلتر
