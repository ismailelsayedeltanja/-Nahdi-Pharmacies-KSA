"""
ملف `app/api/dependencies.py` مش هو اللي بيستقبل رسايل واتساب أو Streamlit مباشرة
(اللي بيستقبلهم هما ملفات الراوترات زي `chat.py` و`whatsapp.py` و`ingest.py`)؛
الملف ده هو "مخزن الخدمات ولوحة التوصيل" (Dependency Injection Container) بتاعة المشروع كله —
وظيفته إنه يجمع ويربّط كل أدوات النظام (Redis, Qdrant, Groq, Reranker, RAG, WhatsApp)
في صندوق واحد مرّة واحدة بس وقت إقلاع السيرفر، وبعدين أي راوتر يجيله رسالة من واتساب
أو Streamlit يطلب الصندوق ده جاهز بـ `Depends(get_container)` بدل ما يعيد بناء الخدمات
مع كل طلب ويضيع الرام والوقت.

ليه مفيش `async def` أو `await` هنا؟
لأن بناء الكائنات في الرام وقراءة `app.state` عمليات لحظية ومفيش فيها انتظار شبكة أو
قواعد بيانات؛ الاتصالات الفعلية بالشبكة بتحصل جوه دوال الـ `async` بتاعة كل خدمة بعدين.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/main.py`: بينادي `build_service_container()` مرة واحدة جوه `app_lifespan` ويحفظ الناتج في `app.state.container`.
2) `app/api/v1/chat.py` و`ingest.py` و`whatsapp.py` و`memory.py` و`health.py`:
كلهم بيحطوا `container: ServiceContainer = Depends(get_container)` علشان ياخدوا الخدمات جاهزة لكل طلب.
3) طبقات `app/memory/` و`app/rag/` و`app/integrations/whatsapp/`: ده المكان اللي بيربطهم ببعض بالترتيب الصح.
"""  # وصف وظيفة الملف وربطه بالمشروع في أول سطر علشان بايثون يحفظه في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق مع بايثون 3.11+
)

from dataclasses import (
    dataclass,  # أداة جاهزة في بايثون لبناء كلاس تخزين بيانات نظيف بدل كتابة __init__ يدوياً
)
from typing import cast  # تعريف أداة mypy بنوع القيمة الراجعة صراحةً بدون الحاجة لـ # type: ignore

from fastapi import (  # Request لقراءة app.state وHTTPException لرد 503 آمن لو الحاوية مش جاهزة
    HTTPException,
    Request,
    status,
)

from app.core.logging import (
    get_logger,  # جلب المسجّل المنظم لتسجيل اكتمال أو فشل تجميع الخدمات وقت الإقلاع
)
from app.integrations.whatsapp.service import (
    WhatsAppWebhookService,  # خدمة معالجة والرد على رسايل Webhook بتاعة واتساب
)
from app.memory.redis_client import (
    RedisMemoryClient,  # عميل Redis المسؤول عن الذاكرة القصيرة L1 والكاش وحماية المعدل (Rate Limit)
)
from app.memory.tiered_memory_manager import (
    TieredMemoryManager,  # مدير الذاكرة متعددة الطبقات (يربط Redis السريع بـ PostgreSQL الدائم)
)
from app.rag.embeddings import (
    HybridEmbeddingService,  # خدمة تحويل النصوص لمتجهات دلالية (Dense) ومعجمية (BM25) عبر FastEmbed
)
from app.rag.groq_client import (
    GroqLLMClient,  # العميل غير المتزامن اللي بيكلم نماذج Groq لتوليد الإجابات وإعادة صياغة الأسئلة
)
from app.rag.pipeline import (
    AdvancedRAGPipeline,  # خط أنابيب الـ RAG الكامل اللي بيجمع البحث وإعادة الترتيب والذاكرة وتوليد الرد
)
from app.rag.qdrant_store import (
    QdrantHybridStore,  # عميل قاعدة بيانات المتجهات Qdrant لتخزين الفقرات والبحث الهجين
)
from app.rag.reranker import (
    DocumentReranker,  # نموذج Cross-Encoder اللي بيعيد ترتيب نتائج Qdrant ويختار أدق فقرات للإجابة
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.api.dependencies)


@dataclass(frozen=True, slots=True)  # frozen=True تمنع تعديل الخدمات بالغلط وقت تشغيل async، وslots=True توفر رام وتمنع إضافة خصائص عشوائية
class ServiceContainer:  # الصندوق الواحد (Singleton) اللي شايل كل خدمات المشروع المشتركة بين جميع الطلبات
    """Immutable container holding initialized singleton services attached to FastAPI app.state."""  # وصف الكلاس

    redis_client: RedisMemoryClient  # نسخة واحدة مشتركة من عميل Redis (ذاكرة L1 + كاش + Rate Limit)
    memory_manager: TieredMemoryManager  # مدير الذاكرة اللي بيقرأ ويكتب في Redis وPostgreSQL
    embedding_service: HybridEmbeddingService  # خدمة توليد المتجهات علشان النموذج يتحمّل في الرام مرة واحدة مش مع كل طلب
    qdrant_store: QdrantHybridStore  # عميل Qdrant المشترك للبحث والفهرسة والإحصائيات
    groq_client: GroqLLMClient  # عميل Groq المشترك لإعادة استخدام اتصالات HTTP المفتوحة (Connection Pooling)
    reranker: DocumentReranker  # نموذج إعادة الترتيب المحمّل مرة واحدة فقط لتوفير الذاكرة والوقت
    rag_pipeline: AdvancedRAGPipeline  # العقل المدبر اللي بتناديه مسارات الشات والواتساب للحصول على الإجابة
    whatsapp_service: WhatsAppWebhookService  # الخدمة الجاهزة للتعامل مع رسائل وردود واتساب


def build_service_container() -> ServiceContainer:  # المصنع اللي بيبني الخدمات بالترتيب الصحيح (من الأساس للأعلى) ويوصلها ببعض
    """Wire up all application dependencies cleanly in dependency order."""  # وصف الدالة
    redis_client = RedisMemoryClient()  # 1) طبقة الأساس: عميل Redis مبيعتمدش على خدمات تانية
    memory_manager = TieredMemoryManager(redis_client=redis_client)  # 2) مدير الذاكرة بياخد نفس نسخة Redis (Dependency Injection)
    embedding_service = HybridEmbeddingService()  # 3) خدمة المتجهات الأساسية لـ Dense + BM25
    qdrant_store = QdrantHybridStore(embedding_service=embedding_service)  # 4) Qdrant بياخد خدمة المتجهات علشان يحول النصوص قبل البحث والحفظ
    groq_client = GroqLLMClient()  # 5) عميل Groq المستقل للتوليد وإعادة الصياغة
    reranker = DocumentReranker()  # 6) خدمة إعادة ترتيب النتائج المستقلة
    rag_pipeline = AdvancedRAGPipeline(  # 7) تجميع كل الخدمات السابقة داخل خط أنابيب الـ RAG الرئيسي
        qdrant_store=qdrant_store,  # تمرير مخزن المتجهات للبحث الهجين
        groq_client=groq_client,  # تمرير عميل Groq لتوليد الإجابات
        reranker=reranker,  # تمرير نموذج إعادة الترتيب لتصفية أدق النتائج
        memory_manager=memory_manager,  # تمرير مدير الذاكرة لقراءة وتحديث سياق المحادثة
        redis_client=redis_client,  # تمرير Redis للكاش الدلالي وحماية حد الطلبات
    )  # نهاية بناء خط الـ RAG
    whatsapp_service = WhatsAppWebhookService(  # 8) طبقة واتساب بتاخد خط الـ RAG وRedis جاهزين بدون ما تبنيهم من جديد
        rag_pipeline=rag_pipeline,  # علشان ترد على رسايل العملاء من نفس محرك الذكاء الاصطناعي
        redis_client=redis_client,  # لمنع تكرار معالجة نفس الرسالة (Deduplication) والـ Rate Limit
    )  # نهاية بناء خدمة واتساب
    container = ServiceContainer(  # تجميع الـ 8 خدمات داخل الصندوق المجمد غير القابل للتعديل
        redis_client=redis_client,  # حفظ عميل Redis
        memory_manager=memory_manager,  # حفظ مدير الذاكرة
        embedding_service=embedding_service,  # حفظ خدمة المتجهات
        qdrant_store=qdrant_store,  # حفظ عميل Qdrant
        groq_client=groq_client,  # حفظ عميل Groq
        reranker=reranker,  # حفظ نموذج إعادة الترتيب
        rag_pipeline=rag_pipeline,  # حفظ خط الـ RAG
        whatsapp_service=whatsapp_service,  # حفظ خدمة واتساب
    )  # نهاية إنشاء الصندوق
    logger.info("service_container_initialized")  # تسجيل نجاح تجميع كل الخدمات في اللوج وقت الإقلاع
    return container  # إرجاع الصندوق لـ app/main.py علشان يحطه في app.state.container


def get_container(request: Request) -> ServiceContainer:  # دالة FastAPI Dependency بتسحب الصندوق من التطبيق وتديه لأي مسار يطلبه
    """FastAPI dependency returning the initialized ServiceContainer from app.state."""  # وصف الدالة
    container = getattr(request.app.state, "container", None)  # قراءة الصندوق بأمان بدل ضرب AttributeError لو السيرفر لسه بيقلع
    if container is None:  # لو وصل طلب قبل ما app_lifespan يخلص تهيئة الصندوق (أو في اختبار بدون lifespan)
        logger.error("service_container_not_initialized", path=request.url.path)  # تسجيل العطل بوضوح في اللوج
        raise HTTPException(  # إرجاع رد 503 منظم ومفهوم للعميل بدل انهيار غير متوقع 500
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,  # كود 503 معناه السيرفر لسه مش جاهز يستقبل طلبات
            detail="Service container is not initialized. Please retry shortly.",  # رسالة واضحة وآمنة
        )  # نهاية رفع الاستثناء
    return cast(ServiceContainer, container)  # تعريف mypy إن النوع هو ServiceContainer مع السماح بحقن Mocks في اختبارات pytest
