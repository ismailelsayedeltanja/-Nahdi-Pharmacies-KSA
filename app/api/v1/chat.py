"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/chat.py` ده هو "شباك الاستقبال الرئيسي لأسئلة العملاء" —
أي سؤال يكتبه العميل من واجهة Streamlit أو من أي تطبيق خارجي بيدخل من هنا
عن طريق مسارين:
1) `POST /api/v1/chat`: بياخد السؤال، يمرّره على محرك الـ RAG الكامل (فهم اللهجة +
   البحث الهجين في Qdrant + إعادة الترتيب + ذاكرة Redis/PostgreSQL + Groq)،
   ويرجّع الإجابة كاملة مرة واحدة بصيغة JSON (`ChatResponse`).
2) `POST /api/v1/chat/stream`: نفس خط الـ RAG لكنه بيبث الإجابة كلمة بكلمة لحظياً
   بتقنية Server-Sent Events (SSE) علشان العميل ميسرحش قدام شاشة فاضية مستني الرد.

ليه التعديلات دي شغل شركات وبروداكشن؟
- منع هجمة كسر وتزوير إطارات SSE (SSE Frame Injection): في الكود القديم كان
  `f"data: {token}\n\n"` لو Groq رجّع سطر جديد `\n` وسط التوكن بيكسر بروتوكول SSE؛
  عملنا `_format_sse_data` علشان تقسّم السطور صح حسب المعيار وتمنع كسر البث.
- حماية خصوصية بيانات المرضى (PHI/PII): بنسجل فقط `session_id` والزمن وحالة النجاح
  أو الفشل، وممنوع تماماً طباعة نص سؤال العميل الطبي في اللوجات.
- حماية الرام والرصيد عند قطع الاتصال: في البث الحي بنفحص `await request.is_disconnected()`
  علشان لو العميل قفل الصفحة في نص الإجابة، السيرفر يوقف البث فوراً وميحرقش رصيد Groq.
- مهلة أمان ضد التعليق (Timeouts): حطينا سقف زمني (`asyncio.wait_for` و`asyncio.timeout`)
  علشان لو Groq أو Qdrant هنّجوا ميفضلش اتصال PostgreSQL محجوز للأبد.
- معالجة الأخطاء وسط البث + حفظ `request_id`: بما إن هيدرات HTTP بتكون اتبعتت فعلاً
  وقت البث، لو حصل خطأ في النص بنبعت حدث `event: error` منظم بدل قطع الاتصال بصمت،
  وبنربط `request_id` بالمسجّل قبل خروج الرد علشان ميتفقدش بعد انتهاء الـ Middleware.
- منع تخزين البروكسي للبث (Nginx Buffering): ضفنا هيدر `X-Accel-Buffering: no`
  علشان البث يظهر لحظياً في الإنتاج مش متجمع مرة واحدة في الآخر.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/router.py`: بيركّب `chat.router` تحت `/api/v1` وبيديها حارس حجم 15 MB وهيدرات منع الكاش.
2) `app/schemas/chat.py`: بنستورد منه `ChatRequest` (للتحقق من مدخلات العميل) و`ChatResponse` (لشكل الرد).
3) `app/api/dependencies.py`: بنجيب منه `ServiceContainer` اللي جواه `rag_pipeline`.
4) `app/db/session.py`: بنجيب منه `AsyncSession` لـ PostgreSQL علشان الـ RAG يحفظ ويقرأ ذاكرة الجلسة.
5) `app/core/exceptions.py`: لو حصل Timeout بنرمي `NahdiRAGError` بكود 504 فتتولاه مصيدة الأخطاء الموحدة.
6) `app/rag/pipeline.py`: ده المحرك الفعلي اللي بننادي منه `process_chat_request` و`stream_chat_request`.
==============================================================================
"""  # شرح معماري وأمني لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import annotations  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+

import asyncio  # لإدارة المهل الزمنية (wait_for وtimeout) والتعامل الآمن مع إلغاء المهام (CancelledError)
import json  # لتحويل جسم خطأ البث الحي إلى نص JSON قياسي ومقروء بالعربي
import time  # لحساب زمن معالجة الشات أو البث بالمللي ثانية لمراقبة الأداء
from collections.abc import AsyncGenerator  # نوع الإرجاع الصحيح لدالة البث غير المتزامنة (async def + yield)
from typing import Annotated  # الصيغة الحديثة النظيفة لكتابة Depends في FastAPI بدون تحذيرات Ruff B008

import structlog  # لقراءة request_id من contextvars قبل ما الـ Middleware ينضّفه عند بدء البث
from fastapi import APIRouter, Depends, Request, status  # أدوات بناء المسارات وحقن الاعتماديات وكود 504
from fastapi.responses import StreamingResponse  # كلاس الاستجابة المتدفقة لبث التوكنات لحظياً عبر SSE
from sqlalchemy.ext.asyncio import AsyncSession  # نوع جلسة PostgreSQL غير المتزامنة لتمريرها للـ RAG

from app.api.dependencies import ServiceContainer, get_container  # صندوق الخدمات المشتركة ودالة جلبه
from app.core.exceptions import NahdiRAGError  # الكلاس الأب لأخطاء المنصة للرد الموحد في حالات Timeout وSSE
from app.core.logging import get_logger  # المسجّل المنظم لتسجيل أحداث الشات بدون تسريب بيانات طبية
from app.db.session import get_db_session  # دالة توفير جلسة قاعدة بيانات نظيفة لكل طلب مع حماية Rollback
from app.schemas.chat import ChatRequest, ChatResponse  # نماذج Pydantic للتحقق الصارم من الطلب وتوثيق الرد

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.api.v1.chat)
router = APIRouter(prefix="/chat", tags=["Chat & RAG"])  # تجميع مسارات الشات تحت /chat وتصنيفها في Swagger

_CHAT_TIMEOUT_SECONDS = 90.0  # سقف أمان (90 ثانية) لطلب الشات الكامل علشان ميحجزش اتصال DB للأبد لو Groq بطيء
_STREAM_TIMEOUT_SECONDS = 120.0  # سقف أمان (120 ثانية) لجلسة البث الحي كاملة للحماية من تعليق الموارد
_SSE_HEADERS: dict[str, str] = {  # هيدرات بروداكشن أساسية لضمان وصول البث لحظياً ومنع تخزين المحادثات الطبية
    "Cache-Control": "no-store, no-cache, no-transform",  # منع المتصفح والبروكسي من تخزين أو ضغط إطارات البث
    "Connection": "keep-alive",  # إبقاء الاتصال مفتوحاً بسلاسة طوال فترة إرسال التوكنات
    "X-Accel-Buffering": "no",  # أمر مباشر لـ Nginx وReverse Proxies بعدم تجميع البث وتوصيله فوراً للعميل
}  # نهاية هيدرات الـ SSE


def _format_sse_data(token: str) -> str:  # تنسيق كل توكن حسب معيار SSE لمنع كسر البث أو حقن حقول مزيفة عند وجود سطور جديدة
    """Encode a text chunk as a valid SSE data frame preserving newlines safely."""  # وصف الدالة
    normalized = token.replace("\r\n", "\n").replace("\r", "\n")  # توحيد كل أنواع فواصل السطور (Windows/Mac) إلى \n فقط
    lines = normalized.split("\n")  # تقسيم التوكن لسطور منفصلة علشان كل سطر ياخد بادئة data: حسب معيار SSE
    return "".join(f"data: {line}\n" for line in lines) + "\n"  # إغلاق الحدث بسطر فاضي (\n\n) كما يشترط البروتوكول


def _format_sse_error(  # تجهيز حدث خطأ موحّد داخل البث الحي لو حصل عطل بعد ما هيدرات 200 اتبعتت بالفعل
    error_name: str,  # اسم نوع الخطأ (مثل RateLimitExceededError أو StreamTimeoutError)
    detail: str,  # رسالة آمنة للعميل لا تكشف تفاصيل السيرفر أو قواعد البيانات
    request_id: str | None,  # رقم تتبع الطلب لربط رسالة العميل بلوجات Docker
) -> str:  # ترجع إطار SSE جاهز للإرسال
    """Build a structured SSE error event matching the platform's JSON error schema."""  # وصف الدالة
    body: dict[str, str] = {"error": error_name, "detail": detail}  # نفس الهيكل الموحد المعتمد في app/core/exceptions.py
    if request_id:  # إضافة رقم التتبع لو متاح لتسهيل الدعم والتشخيص
        body["request_id"] = request_id  # ربط الخطأ برقم الطلب
    return f"event: error\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"  # إرسال حدث باسم error ومحتوى JSON عربي مقروء


async def _safe_rollback(db: AsyncSession, bound_logger: structlog.stdlib.BoundLogger) -> None:  # تنظيف آمن لجلسة DB لو البث اتقطع أو فشل
    """Roll back any open database transaction without masking the original error."""  # وصف الدالة
    try:  # محاولة التراجع عن أي معاملة غير مكتملة علشان الاتصال يرجع للـ Pool نظيف
        await db.rollback()  # تنفيذ Rollback غير متزامن
    except Exception as exc:  # لو الاتصال كان مقفول أصلاً، نسجل تحذير بس ومنخفيش الخطأ الأصلي
        bound_logger.warning("chat_stream_db_rollback_failed", error=str(exc))  # تسجيل التحذير


@router.post("", response_model=ChatResponse, summary="Ask Nahdi AI Assistant (Advanced RAG)")  # مسار الشات الكامل (POST /api/v1/chat)
async def chat_with_nahdi_assistant(  # دالة غير متزامنة تعالج السؤال وترجّع الإجابة الكاملة
    payload: ChatRequest,  # جسم الطلب المحقّق تلقائياً عبر Pydantic قبل دخول الدالة
    db: Annotated[AsyncSession, Depends(get_db_session)],  # حقن جلسة PostgreSQL للطلب الحالي بالصيغة الحديثة
    container: Annotated[ServiceContainer, Depends(get_container)],  # حقن صندوق الخدمات (اللي جواه rag_pipeline)
) -> ChatResponse:  # ترجّع نموذج الإجابة الكامل والموثق في Swagger
    """Process a user query through the full Advanced RAG + Dialect + Memory pipeline."""  # وصف المسار
    started_at = time.perf_counter()  # بدء قياس زمن المعالجة الإجمالي للطلب
    session_id = getattr(payload, "session_id", None)  # استخراج معرف الجلسة بأمان للوجات بدون افتراض حقول غير مضمونة
    channel = getattr(payload, "channel", "api")  # استخراج القناة للتحليل والمتابعة
    try:  # تغليف استدعاء الـ RAG بمهلة زمنية لحماية موارد السيرفر من التعليق
        result = await asyncio.wait_for(  # انتظار انتهاء خط الـ RAG بحد أقصى 90 ثانية بدون تجميد باقي المستخدمين
            container.rag_pipeline.process_chat_request(db=db, request=payload),  # تشغيل خط البحث وإعادة الترتيب والذاكرة والتوليد
            timeout=_CHAT_TIMEOUT_SECONDS,  # سقف المهلة الزمنية
        )  # استلام كائن ChatResponse النهائي
    except TimeoutError as exc:  # لو خط الـ RAG عدّى 90 ثانية بدون رد
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب الزمن المستغرق حتى انتهاء المهلة
        logger.error(  # تسجيل العطل كـ error في اللوجات (ومعاه request_id تلقائياً)
            "chat_request_timeout",  # اسم الحدث للبحث والمراقبة
            session_id=session_id,  # معرف الجلسة فقط (ممنوع تسجيل نص السؤال الطبي)
            channel=channel,  # القناة
            latency_ms=elapsed_ms,  # الزمن قبل الـ Timeout
        )  # نهاية التسجيل
        raise NahdiRAGError(  # رمي خطأ دومين موحد بكود 504 ليتولاه معالج app/core/exceptions.py
            "The assistant took too long to respond. Please try again shortly.",  # رسالة واضحة وآمنة للعميل
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,  # كود 504 القياسي لانتهاء مهلة خدمة خلفية
            internal_detail=f"process_chat_request exceeded {_CHAT_TIMEOUT_SECONDS}s",  # تفاصيل للوج الداخلي فقط
        ) from exc  # ربط سبب الاستثناء الأصلي

    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)  # حساب زمن الرد الناجح بالمللي ثانية
    logger.info(  # تسجيل إتمام المحادثة بنجاح بدون أي محتوى شخصي أو طبي
        "chat_request_completed",  # اسم الحدث
        session_id=session_id,  # معرف الجلسة
        channel=channel,  # القناة
        latency_ms=elapsed_ms,  # زمن الاستجابة
    )  # نهاية التسجيل
    return result  # إرجاع رد ChatResponse للعميل


@router.post("/stream", summary="Stream Nahdi AI Assistant response via Server-Sent Events")  # مسار البث الحي (POST /api/v1/chat/stream)
async def stream_nahdi_assistant(  # دالة تُنشئ مولّد البث وتُرجع StreamingResponse فوري
    request: Request,  # كائن الطلب الأصلي علشان نقدر نكشف لو العميل قطع الاتصال في نص البث (is_disconnected)
    payload: ChatRequest,  # جسم الطلب المحقق عبر Pydantic
    db: Annotated[AsyncSession, Depends(get_db_session)],  # جلسة PostgreSQL للذاكرة الدائمة
    container: Annotated[ServiceContainer, Depends(get_container)],  # صندوق الخدمات المشتركة
) -> StreamingResponse:  # ترجع بث حي بصيغة text/event-stream
    """Stream grounded RAG tokens in real time with disconnect detection and error framing."""  # وصف المسار
    raw_request_id = structlog.contextvars.get_contextvars().get("request_id")  # التقاط request_id قبل ما الـ Middleware يمسحه وقت بدء البث
    request_id = str(raw_request_id) if raw_request_id else None  # تحويله لنص آمن أو None
    session_id = getattr(payload, "session_id", None)  # معرف الجلسة للمتابعة في اللوج
    channel = getattr(payload, "channel", "api")  # القناة
    bound_logger = logger.bind(  # ربط البيانات بمسجّل خاص بالبث علشان كل سجل جوه المولّد يحتفظ برقم الطلب
        request_id=request_id,  # ضمان بقاء رقم التتبع طول فترة البث
        session_id=session_id,  # معرف الجلسة
        channel=channel,  # القناة
    )  # نهاية ربط المسجّل

    async def event_generator() -> AsyncGenerator[str, None]:  # المولّد غير المتزامن اللي بيبعت التوكنات واحد ورا التاني للعميل
        started_at = time.perf_counter()  # تسجيل لحظة بداية البث
        chunks_sent = 0  # عدّاد التوكنات المرسلة لمراقبة جودة البث
        try:  # عزل كل أخطاء البث علشان نبعت event: error منظم بدل قطع الاتصال المفاجئ
            async with asyncio.timeout(_STREAM_TIMEOUT_SECONDS):  # فرض سقف زمني 120 ثانية على كامل البث (مدعوم في بايثون 3.11+)
                async for token in container.rag_pipeline.stream_chat_request(db=db, request=payload):  # سحب التوكنات من خط الـ RAG لحظياً
                    if await request.is_disconnected():  # فحص هل العميل قفل الصفحة أو ألغى الطلب أثناء التوليد
                        bound_logger.info(  # تسجيل قطع الاتصال لتفسير توقف التوليد المبكر
                            "chat_stream_client_disconnected",  # اسم الحدث
                            chunks_sent=chunks_sent,  # عدد التوكنات اللي وصلت قبل القطع
                            latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # مدة البث حتى القطع
                        )  # نهاية التسجيل
                        await _safe_rollback(db, bound_logger)  # تنظيف جلسة قاعدة البيانات قبل الخروج
                        return  # إيقاف المولّد فوراً لتوفير رصيد Groq وموارد السيرفر
                    if not token:  # تجاهل أي قطعة نصية فاضية علشان منبعتش إطارات فاضية بلا فائدة
                        continue  # الانتقال للتوكن التالي
                    chunks_sent += 1  # زيادة عدّاد التوكنات المرسلة
                    yield _format_sse_data(token)  # إرسال التوكن منسّقاً بأمان ضد كسر أو حقن إطارات SSE
            yield "data: [DONE]\n\n"  # إشارة النهاية القياسية المتوافقة مع عملاء البث وStreamlit
            bound_logger.info(  # تسجيل اكتمال البث بنجاح
                "chat_stream_completed",  # اسم الحدث
                chunks_sent=chunks_sent,  # إجمالي القطع المرسلة
                latency_ms=round((time.perf_counter() - started_at) * 1000, 1),  # إجمالي زمن البث
            )  # نهاية التسجيل
        except asyncio.CancelledError:  # لو Uvicorn أو العميل ألغى المهمة على مستوى asyncio
            bound_logger.info("chat_stream_cancelled", chunks_sent=chunks_sent)  # تسجيل الإلغاء
            await _safe_rollback(db, bound_logger)  # تنظيف جلسة DB
            raise  # قاعدة asyncio ذهبية: لازم نعيد رفع CancelledError وما نبلعهاش أبداً
        except TimeoutError:  # لو البث عدّى سقف الـ 120 ثانية
            bound_logger.error(  # تسجيل انتهاء المهلة في اللوجات
                "chat_stream_timeout",  # اسم الحدث
                chunks_sent=chunks_sent,  # عدد القطع قبل التوقف
                timeout_seconds=_STREAM_TIMEOUT_SECONDS,  # السقف اللي اتعدى
            )  # نهاية التسجيل
            await _safe_rollback(db, bound_logger)  # تنظيف جلسة DB
            yield _format_sse_error(  # إبلاغ العميل بحدث خطأ منظم بدل السكوت المفاجئ
                "StreamTimeoutError",  # اسم الخطأ
                "The response stream timed out. Please try again.",  # رسالة واضحة وآمنة
                request_id,  # رقم التتبع
            )  # نهاية إرسال حدث الخطأ
        except NahdiRAGError as exc:  # لو حصل خطأ دومين معروف (زي RateLimit أو VectorStoreError أو GroqError)
            log_method = bound_logger.error if exc.status_code >= 500 else bound_logger.warning  # التفريق بين 4xx و5xx في مستوى اللوج
            log_method(  # تسجيل تفاصيل الخطأ داخلياً
                "chat_stream_domain_error",  # اسم الحدث
                error_type=exc.__class__.__name__,  # اسم نوع الخطأ
                status_code=exc.status_code,  # كود الحالة المنطقي
                detail=exc.message,  # الرسالة الآمنة
                internal_detail=exc.internal_detail,  # التفاصيل الداخلية للوج فقط
                chunks_sent=chunks_sent,  # عدد القطع المرسلة قبل العطل
            )  # نهاية التسجيل
            await _safe_rollback(db, bound_logger)  # تنظيف جلسة DB
            yield _format_sse_error(exc.__class__.__name__, exc.message, request_id)  # إرسال رسالة الخطأ الآمنة للعميل داخل البث
        except Exception as exc:  # شبكة الأمان الأخيرة لأي خطأ مفاجئ غير متوقع وسط البث
            bound_logger.exception(  # تسجيل الـ Traceback كاملاً في اللوجات (ومؤمّن بفلتر الأسرار في logging.py)
                "chat_stream_unexpected_error",  # اسم الحدث الحرج
                error_type=exc.__class__.__name__,  # نوع الاستثناء
                chunks_sent=chunks_sent,  # عدد القطع المرسلة
            )  # نهاية التسجيل
            await _safe_rollback(db, bound_logger)  # تنظيف جلسة DB
            yield _format_sse_error(  # إرسال رسالة عامة للعميل بدون كشف أي تفاصيل داخلية
                "InternalServerError",  # اسم عام وآمن
                "An unexpected error occurred while streaming the response.",  # رسالة آمنة
                request_id,  # رقم التتبع للدعم
            )  # نهاية إرسال حدث الخطأ

    return StreamingResponse(  # إرجاع استجابة البث الحي لـ FastAPI
        event_generator(),  # تمرير المولّد غير المتزامن اللي هيبث الإطارات تدريجياً
        media_type="text/event-stream",  # النوع القياسي لبروتوكول Server-Sent Events
        headers=_SSE_HEADERS,  # إضافة هيدرات منع الكاش ومنع التخزين المؤقت في Nginx/Proxies
    )  # نهاية المسار