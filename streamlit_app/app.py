"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `streamlit_app/app.py` ده هو "واجهة الويب التفاعلية الهادئة" بتاعة مساعد
صيدليات النهدي — بيقدّم للمستخدمين وفريق الصيدلة تجربة شات بسيطة وسريعة ثنائية
اللغة (عربي RTL / إنجليزي LTR) مرتبطة مباشرة بخدمة FastAPI عبر 4 قدرات رئيسية:
1) الشات الدوائي الذكي (`/api/v1/chat`) مع عرض اللهجة المكتشفة وزمن الاستجابة
   والمصادر المرجعية المسترجعة من Qdrant، وإبراز فوري لحالات الطوارئ (997 / 937).
2) تحليل صور علب الأدوية والوصفات عبر Vision (`/api/v1/chat/vision`) أو إرفاق
   ملفات PDF ونصوص سريعة من زر (+) بجانب صندوق الكتابة.
3) رفع وفهرسة ملفات قاعدة المعرفة في الشريط الجانبي (PDF/DOCX/JSON/CSV/MD/TXT)
   مع شريط تقدم حقيقي لحظي (0% -> 100%) عبر بث NDJSON من `/ingest/file/stream`.
4) مراقبة جاهزية الخدمات وعدد متجهات Qdrant، وبدء محادثة جديدة أو إعادة تهيئة
   مجموعة Qdrant بتأكيد مزدوج وحماية `ADMIN_API_KEY`.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) سد خطأ HTTP 422 المؤكّد عند إرفاق ملف في الشات:
   في الكود القديم كان سقف المرفق `6000` حرف بينما `ChatRequest.message` في
   FastAPI سقفه الصارم `4000` حرف! فإرفاق أي ملف متوسط كان بيفشل بـ 422.
   دلوقتي بنحسب المساحة المتبقية بدقة (`4000 - طول السؤال - الترويسة`) وننبه
   المستخدم بنعومة لو النص اتقص، وبنفحص حجم الملف (10MB للصورة/المرفق و20MB
   لملفات الـ Vector Store) قبل ما نستهلك الباندويدث.
2) إصلاح المصادقة ومنع تسريب `ADMIN_API_KEY` (Security Hardening):
   - زر "محادثة جديدة" كان بينادي `DELETE /memory/{session_id}` بدون هيدر
     `X-API-Key` فكان بيترفض بـ 401 في الإنتاج! وكمان `GET /ingest/stats`
     ضفناله الهيدر الإداري، مع قفل `allow_redirects=False` في كل الطلبات
     علشان المفتاح السري ميتسرّبش أبداً عبر أي Redirect.
   - تشديد `_safe_data_uri` لمنع ثغرة `data:image/svg+xml` XSS (قصرناها
     على الصور النقطية `jpeg/png/webp` بقاعدة Regex صارمة على Base64).
   - تنظيف رسائل الأخطاء المعروضة للمستخدم (`_format_api_error`) علشان
     متكشفش عناوين Docker الداخلية (`http://api:8000`) أو تفاصيل الخادم،
     وإصلاح مشكلة بقاء رسالة المستخدم معلّقة في الشات لو الطلب فشل.
3) تحصين استخراج ملفات PDF وبث NDJSON ضد الانهيار:
   - عزل أخطاء `json.JSONDecodeError` و`ValueError` في كل ردود الـ API وبث
     NDJSON لو حصل انقطاع شبكة أو رد HTML من Proxy.
   - رفض ملفات PDF المشفّرة والملفات الثنائية المنتحلة (`Null Bytes`) وسقف
     30 صفحة لاستخراج المرفق السريع داخل الشات علشان الواجهة متتجمدش.
4) إصلاح بنية HTML المكسورة وتحسين تجربة الاستخدام:
   - إزالة وسم `<div class="chat-box">` المنقسم بين `st.markdown` منفصلين
     (لأن المتصفح كان بيقفله فوراً) وتوسيط البطاقات مباشرة بـ CSS نظيف،
     وإضافة تمييز بصري واضح لردود الطوارئ الطبية (997/937)، وزر تحديث سريع
     (↻) لحالة الاتصال وعدد المتجهات، وسقف 100 رسالة في ذاكرة المتصفح.

إزاي الملف ده مربوط بباقي المشروع؟
1) `docker/Dockerfile.ui` و`docker-compose.yml`: يشغّلان `streamlit run streamlit_app/app.py`
   ويمرّران `STREAMLIT_API_BASE_URL` و`ADMIN_API_KEY`.
2) `app/api/v1/chat.py`: مسارا `/api/v1/chat` و`/api/v1/chat/vision`.
3) `app/api/v1/ingest.py`: مسارات `/ingest/stats` و`/ingest/file/stream` و`/ingest/file` و`/ingest/collection`.
4) `app/api/v1/memory.py` و`app/api/v1/health.py`: مسارا `DELETE /memory/{session_id}` و`GET /health/ready`.
==============================================================================
"""  # وصف معماري وأمني شامل لدور واجهة Streamlit وربطها بخدمات FastAPI محفوظ رسمياً في __doc__

from __future__ import annotations  # تفعيل التقييم المؤجل للأنواع للتوافق الكامل مع بايثون 3.11+

import html  # تعقيم جميع النصوص قبل عرضها داخل HTML لمنع ثغرات XSS بالكامل
import io  # تحويل بايتات ملف PDF المرفق في الشات إلى مجرى ذاكرة للقراءة الآمنة
import json  # فك سطور NDJSON القادمة لحظياً من مسار البث الحقيقي /ingest/file/stream
import os  # قراءة متغيرات البيئة (رابط الـ API ومفتاح الإدارة) وتنظيف أسماء الملفات
import re  # للتحقق الصارم من روابط الصور المصغرة Base64 وحماية الواجهة من SVG XSS
import time  # قياس الزمن الفعلي عند استخدام المسار الاحتياطي للفهرسة
from typing import Any  # نوع مرن لكائنات UploadedFile وst.empty القادمة من Streamlit أمام mypy
from uuid import uuid4  # توليد معرف جلسة فريد للربط مع ذاكرة Redis وPostgreSQL

import requests  # إرسال طلبات HTTP واستقبال البث اللحظي (stream=True) من FastAPI
import streamlit as st  # بناء الواجهة البسيطة السلسة
from requests.adapters import HTTPAdapter  # تجميع اتصالات TCP (Connection Pooling) لتسريع الردود
from urllib3.util.retry import Retry  # إعادة المحاولة التلقائية الآمنة عند أخطاء الشبكة المؤقتة لطلبات GET فقط


def _resolve_api_base_url() -> str:  # قراءة والتحقق من رابط خادم FastAPI الأساسي من متغيرات البيئة بأمان
    """Validate STREAMLIT_API_BASE_URL scheme and strip any trailing slash."""  # وصف الدالة
    raw = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").strip().rstrip("/")  # قراءة الرابط من البيئة
    if raw.startswith(("http://", "https://")):  # قبول بروتوكولات HTTP/HTTPS فقط
        return raw  # إرجاع الرابط السليم
    return "http://localhost:8000"  # احتياطي آمن لو المتغير مضبوط بشكل غير صالح


API_BASE_URL = _resolve_api_base_url()  # رابط خادم FastAPI الأساسي المحقّق
API_V1 = f"{API_BASE_URL}/api/v1"  # مسار الإصدار الأول لجميع نقاط النهاية
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "").strip()  # مفتاح حماية الفهرسة والذاكرة والإدارة (لا يُعرض أبداً في المتصفح)

MAX_CHAT_MESSAGE_CHARS = 4000  # مطابق تماماً لسقف ChatRequest.message في app/schemas/chat.py لمنع أخطاء 422
MAX_KB_FILE_BYTES = 20 * 1024 * 1024  # سقف 20 MB لملفات الـ Vector Store (مطابق لـ app/api/v1/ingest.py)
MAX_VISION_IMAGE_BYTES = 10 * 1024 * 1024  # سقف 10 MB لصور الأدوية في Vision (مطابق لـ app/api/v1/chat.py)
MAX_CHAT_ATTACHMENT_BYTES = 10 * 1024 * 1024  # سقف 10 MB للمرفقات النصية السريعة داخل صندوق الشات
MAX_CHAT_PDF_PAGES = 30  # سقف صفحات PDF السريعة داخل الشات لمنع تجميد المتصفح (الكتب الضخمة مكانها الشريط الجانبي)
MAX_CHAT_HISTORY_ITEMS = 100  # سقف عدد الرسائل المحفوظة في جلسة المتصفح لمنع تضخم الذاكرة في الجلسات الطويلة

_SAFE_RASTER_DATA_URI_PATTERN = re.compile(  # السماح بالصور النقطية المشفرة Base64 فقط (يحظر data:image/svg+xml ضد XSS)
    r"^data:image/(?:jpeg|jpg|png|webp);base64,[A-Za-z0-9+/=]{16,2000000}$"
)  # نهاية نمط الصورة الآمنة

st.set_page_config(  # إعداد صفحة المتصفح بهوية هادئة ومريحة للعين
    page_title="Nahdi AI Assistant",  # عنوان التبويب
    page_icon="✚",  # أيقونة طبية بسيطة
    layout="wide",  # استخدام المساحة العرضية بمرونة
    initial_sidebar_state="expanded",  # إظهار الشريط الجانبي لرفع ملفات Vector Store مباشرة
)  # نهاية إعداد الصفحة

TEXT: dict[str, dict[str, str]] = {  # نصوص الواجهة المختصرة والواضحة باللغتين العربية والإنجليزية
    "ar": {  # الواجهة العربية (RTL)
        "dir": "rtl",  # اتجاه من اليمين لليسار
        "align": "right",  # محاذاة لليمين
        "title": "مساعد النهدي الذكي",  # العنوان الرئيسي
        "subtitle": "محادثة دوائية ذكية مدعومة بقاعدة معرفة Qdrant",  # وصف مختصر هادئ
        "lang_btn": "EN",  # زر التبديل للإنجليزية
        "refresh_help": "تحديث حالة الاتصال وعدد المتجهات",  # تلميح زر التحديث السريع
        "kb_title": "رفع ملفات Vector Store",  # عنوان قسم الرفع في الشريط الجانبي
        "kb_hint": "اختر ملفاتك (PDF / DOCX / JSON / CSV / MD / TXT)",  # نص رافع الملفات
        "btn_upload": "بدء الفهرسة والـ Embedding",  # زر بدء الفهرسة الحقيقية
        "online": "متصل بالخدمات",  # حالة الاتصال السليم
        "offline": "الخادم غير متصل",  # حالة انقطاع الاتصال
        "vectors": "متجهات Qdrant",  # تسمية عداد المتجهات
        "new_chat": "محادثة جديدة",  # زر مسح الشات والذاكرة
        "reset_kb": "مسح بيانات Qdrant",  # زر إعادة تهيئة قاعدة المتجهات
        "confirm_reset": "تأكيد المسح النهائي",  # زر تأكيد المسح داخل القائمة المنسدلة
        "welcome_title": "أهلاً بك، كيف أساعدك اليوم؟",  # رسالة الترحيب عند بدء الشات
        "welcome_sub": "اسأل عن أي دواء أو معلومة من ملفاتك المفهرسة، أو أرفق صورة دواء من (+)",  # سطر توضيحي
        "chat_placeholder": "اكتب سؤالك هنا...",  # النص داخل صندوق الإدخال
        "sources": "المصادر المرجعية",  # عنوان المصادر المسترجعة
        "emergency_badge": "تنبيه طوارئ طبية — 997 / 937",  # شارة واضحة عند تفعيل بروتوكول الطوارئ
        "stage_parsing": "جاري قراءة الملف واستخراج النص...",  # وصف مرحلة التحليل
        "stage_chunked": "تم التقطيع، جاري بدء الـ Embedding...",  # وصف نهاية التقطيع
        "stage_embedding": "جاري توليد الـ Embeddings وفهرسة Qdrant...",  # وصف مرحلة الـ Embedding الحقيقية
        "stage_done": "اكتملت الفهرسة بنجاح 100%",  # وصف الاكتمال
        "err_too_large": "حجم الملف يتجاوز الحد الأقصى المسموح به",  # تنبيه تجاوز الحجم
        "err_rate_limit": "تم تجاوز الحد المسموح من الطلبات مؤقتاً، يرجى الانتظار دقيقة والمحاولة مرة أخرى.",  # رسالة 429 واضحة
        "err_unauthorized": "يلزم ضبط مفتاح الإدارة (ADMIN_API_KEY) لإتمام هذه العملية.",  # رسالة 401/403 واضحة
        "err_connection": "تعذر الاتصال بخادم المساعد حالياً. تأكد من تشغيل خدمة API ثم أعد المحاولة.",  # رسالة انقطاع شبكة نظيفة
        "err_timeout": "استغرق الطلب وقتاً أطول من المعتاد، يرجى المحاولة مرة أخرى.",  # رسالة انتهاء مهلة
        "note_truncated": "تم اختصار جزء من نص المرفق ليتناسب مع الحد الأقصى للرسالة (للملفات الطويلة استخدم قسم Vector Store في الشريط الجانبي).",  # تنبيه اقتصاص المرفق
    },
    "en": {  # الواجهة الإنجليزية (LTR)
        "dir": "ltr",  # اتجاه من اليسار لليمين
        "align": "left",  # محاذاة لليسار
        "title": "Nahdi AI Assistant",  # العنوان الرئيسي
        "subtitle": "Smart pharmacy assistant powered by Qdrant Vector Store",  # وصف مختصر
        "lang_btn": "العربية",  # زر التبديل للعربية
        "refresh_help": "Refresh connection status and vector count",  # تلميح زر التحديث
        "kb_title": "Vector Store Upload",  # عنوان قسم الرفع
        "kb_hint": "Select files (PDF / DOCX / JSON / CSV / MD / TXT)",  # نص رافع الملفات
        "btn_upload": "Start Embedding & Indexing",  # زر بدء الفهرسة
        "online": "Services Connected",  # حالة الاتصال
        "offline": "Backend Offline",  # حالة الانقطاع
        "vectors": "Qdrant Vectors",  # عداد المتجهات
        "new_chat": "New Chat",  # زر محادثة جديدة
        "reset_kb": "Reset Qdrant",  # زر مسح Qdrant
        "confirm_reset": "Confirm Delete All",  # زر التأكيد
        "welcome_title": "Welcome, how can I help today?",  # عنوان الترحيب
        "welcome_sub": "Ask about medications or your indexed files, or attach a photo via (+)",  # توضيح
        "chat_placeholder": "Type your message...",  # نص الإدخال
        "sources": "Retrieved Sources",  # عنوان المصادر
        "emergency_badge": "Medical Emergency — Call 997 / 937",  # شارة الطوارئ الطبية
        "stage_parsing": "Reading file & extracting text...",  # مرحلة القراءة
        "stage_chunked": "Chunking complete, starting embeddings...",  # مرحلة التقطيع
        "stage_embedding": "Generating embeddings & indexing in Qdrant...",  # مرحلة الـ Embedding
        "stage_done": "Indexing complete 100%",  # مرحلة الاكتمال
        "err_too_large": "File exceeds the maximum allowed size limit",  # تنبيه الحجم
        "err_rate_limit": "Rate limit reached temporarily. Please wait a minute and try again.",  # رسالة 429
        "err_unauthorized": "A valid ADMIN_API_KEY is required to perform this action.",  # رسالة 401/403
        "err_connection": "Unable to reach the assistant backend right now. Verify the API service is running.",  # رسالة انقطاع
        "err_timeout": "The request timed out. Please try again shortly.",  # رسالة انتهاء مهلة
        "note_truncated": "Attachment text was shortened to fit the chat limit (for large files, index them via the Vector Store sidebar).",  # تنبيه الاقتصاص
    },
}


@st.cache_resource(show_spinner=False)  # مشاركة جلسة HTTP واحدة على مستوى التطبيق لتقليل زمن الاستجابة وإعادة استخدام TCP
def get_http_session() -> requests.Session:  # إنشاء جلسة requests مع Connection Pooling وRetry آمن لطلبات GET فقط
    """Create a cached requests.Session with connection pooling and idempotent GET retries."""  # وصف الدالة
    session = requests.Session()  # إنشاء الجلسة المشتركة
    retry = Retry(total=2, backoff_factor=0.3, status_forcelist=[502, 503, 504], allowed_methods=["GET"])  # إعادة محاولة آمنة لـ GET
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=retry)  # ضبط تجمع الاتصالات
    session.mount("http://", adapter)  # تفعيل المحول على HTTP
    session.mount("https://", adapter)  # تفعيل المحول على HTTPS
    return session  # إرجاع الجلسة الجاهزة


def _admin_headers() -> dict[str, str]:  # تجهيز هيدر الحماية لمسارات الفهرسة والذاكرة والإدارة عند تفعيله
    """Return X-API-Key header when ADMIN_API_KEY is configured."""  # وصف الدالة
    return {"X-API-Key": ADMIN_API_KEY} if ADMIN_API_KEY else {}  # تمرير المفتاح تلقائياً بدون إظهاره في الواجهة


def _safe_json(resp: requests.Response) -> dict[str, Any]:  # فك JSON بأمان بدون انهيار لو الوكيل أو السيرفر رجّع HTML
    """Safely parse a JSON object from an HTTP response, returning an empty dict on failure."""  # وصف الدالة
    try:  # محاولة فك الاستجابة كـ JSON
        parsed = resp.json()  # تحليل الجسم
        return parsed if isinstance(parsed, dict) else {}  # ضمان إرجاع قاموس دائماً
    except ValueError:  # لو الرد نص عادي أو صفحة خطأ HTML من Proxy
        return {}  # قاموس فارغ آمن


def _format_http_error(resp: requests.Response, t_dict: dict[str, str]) -> str:  # صياغة رسالة خطأ مفهومة وآمنة بدون كشف روابط داخلية
    """Translate backend HTTP error status codes into concise, user-safe messages."""  # وصف الدالة
    if resp.status_code in (401, 403):  # خطأ صلاحية/مفتاح إدارة
        return t_dict["err_unauthorized"]  # رسالة واضحة بخصوص ADMIN_API_KEY
    if resp.status_code == 429:  # تجاوز معدل الطلبات
        return t_dict["err_rate_limit"]  # رسالة الانتظار المهذبة
    body = _safe_json(resp)  # محاولة استخراج حقل detail المنظم من FastAPI
    detail = body.get("detail") or body.get("error")  # قراءة التفصيل الرسمي
    if isinstance(detail, str) and detail.strip():  # عرض التفصيل الآمن المقصوص بحد 220 حرف
        return f"HTTP {resp.status_code}: {detail.strip()[:220]}"  # رسالة نظيفة
    return f"HTTP {resp.status_code}"  # رد مختصر وآمن لا يكشف HTML خام


def _safe_data_uri(uri: str | None) -> str | None:  # التحقق الصارم من أمان رابط الصورة المصغرة (صور نقطية فقط ضد SVG XSS)
    """Validate that a thumbnail data URI is a strict base64 JPEG/PNG/WebP image."""  # وصف الدالة
    if isinstance(uri, str) and _SAFE_RASTER_DATA_URI_PATTERN.fullmatch(uri.strip()):  # فحص النوع والـ Base64 والطول
        return html.escape(uri.strip(), quote=True)  # تعقيم إضافي لخصائص HTML
    return None  # رفض أي رابط غير موثوق أو SVG


def _fetch_status() -> tuple[bool, int]:  # جلب حالة جاهزية النظام وعدد المتجهات الحالية في Qdrant بأمان
    """Fetch backend readiness and live Qdrant point count without failing the UI."""  # وصف الدالة
    http = get_http_session()  # استخدام الجلسة المجمعة
    is_online = False  # مؤشر اتصال الخدمات
    points = 0  # عدد المتجهات المفهرسة
    try:  # فحص جاهزية الـ API وقواعد البيانات (PostgreSQL + Redis + Qdrant)
        r_health = http.get(f"{API_V1}/health/ready", timeout=4, allow_redirects=False)  # طلب الجاهزية
        is_online = r_health.ok and (_safe_json(r_health).get("status") == "ready")  # التحقق الآمن من حالة ready
    except requests.RequestException:  # في حال توقف الخادم أو انقطاع الشبكة
        is_online = False  # تعيين الحالة غير متصل
    try:  # جلب عدد النقاط المفهرسة في Qdrant مع تمرير هيدر الإدارة إن وُجد
        r_stats = http.get(f"{API_V1}/ingest/stats", headers=_admin_headers(), timeout=4, allow_redirects=False)  # طلب الإحصائيات
        if r_stats.ok:  # قراءة العدد عند النجاح
            points = max(0, int(_safe_json(r_stats).get("points_count", 0)))  # تحويل آمن لرقم غير سالب
    except (requests.RequestException, ValueError, TypeError):  # تجاهل الفشل المؤقت بدون كسر الشاشة
        points = 0  # قيمة افتراضية آمنة
    return is_online, points  # إرجاع الحالة وعدد المتجهات


def _extract_chat_file_text(uploaded_file: Any) -> tuple[str, str | None]:  # استخراج نص ملف مرفق سريع في الشات مع فحص الحجم والتشفير والبايتات الثنائية
    """Safely extract bounded UTF-8 or PDF text from a quick chat attachment."""  # وصف الدالة
    name = os.path.basename((getattr(uploaded_file, "name", None) or "file.txt").strip())  # تنظيف اسم الملف ضد Path Traversal
    raw: bytes = uploaded_file.getvalue()  # قراءة بايتات الملف
    if not raw:  # رفض الملف الفارغ
        return "", "Attached file is empty."  # رسالة واضحة
    if len(raw) > MAX_CHAT_ATTACHMENT_BYTES:  # حماية الرام ووقت الاستجابة قبل القراءة
        return "", f"File is larger than {MAX_CHAT_ATTACHMENT_BYTES // (1024 * 1024)} MB. Upload it via the Vector Store sidebar."

    if name.lower().endswith(".pdf"):  # استخراج نص PDF بأمان (بحد أقصى 30 صفحة للمرفق السريع)
        if not raw.lstrip().startswith(b"%PDF-"):  # التحقق من توقيع PDF الحقيقي
            return "", "Invalid PDF file header."  # رفض الملفات المنتحلة
        try:  # المحاولة الأولى عبر PyMuPDF (الأدق للنصوص العربية)
            import fitz  # استيراد ديناميكي لتسريع إقلاع الواجهة

            doc = fitz.open(stream=raw, filetype="pdf")  # فتح الـ PDF من الذاكرة
            try:  # ضمان إغلاق المستند في finally مهما حدث
                if doc.is_encrypted:  # رفض ملفات PDF المحمية بكلمة مرور برسالة واضحة
                    return "", "Encrypted PDF is not supported. Please unlock it first."  # رسالة واضحة
                pages_text = [doc[i].get_text("text") for i in range(min(len(doc), MAX_CHAT_PDF_PAGES))]  # قراءة حتى 30 صفحة فقط
                text = "\n\n".join(p.strip() for p in pages_text if p and p.strip()).strip()  # دمج الصفحات غير الفارغة
            finally:  # إغلاق فوري لتحرير الذاكرة
                doc.close()  # تحرير مقبض الملف
            return (text[:MAX_CHAT_MESSAGE_CHARS], None) if text else ("", "PDF contains no extractable text.")
        except ImportError:  # الانتقال للبديل pypdf عند غياب PyMuPDF
            pass  # متابعة للبديل
        except Exception as exc:  # رسالة واضحة عند تلف الـ PDF
            return "", f"Could not read PDF ({exc.__class__.__name__}). Try uploading it in the Vector Store sidebar."

        try:  # المحاولة البديلة عبر pypdf
            from pypdf import PdfReader  # استيراد ديناميكي

            reader = PdfReader(io.BytesIO(raw))  # فتح الـ PDF من مجرى الذاكرة
            if reader.is_encrypted:  # فحص التشفير
                return "", "Encrypted PDF is not supported. Please unlock it first."  # رسالة واضحة
            pages_text = [(p.extract_text() or "").strip() for p in reader.pages[:MAX_CHAT_PDF_PAGES]]  # قراءة حتى 30 صفحة
            text = "\n\n".join(p for p in pages_text if p).strip()  # دمج الصفحات غير الفارغة
            return (text[:MAX_CHAT_MESSAGE_CHARS], None) if text else ("", "PDF contains no extractable text.")
        except Exception as exc:  # رسالة واضحة عند تعذر القراءة
            return "", f"Could not read PDF ({exc.__class__.__name__}). Try uploading it in the Vector Store sidebar."

    if b"\x00" in raw[:8192]:  # رفض الملفات الثنائية المتنكرة بامتداد نصي
        return "", "Binary files cannot be attached as text."  # رسالة واضحة
    decoded = raw.decode("utf-8-sig", errors="replace").strip()  # فك ترميز UTF-8 (مع دعم BOM) بأمان
    return (decoded[:MAX_CHAT_MESSAGE_CHARS], None) if decoded else ("", "Attached file has no readable text.")


def _compose_chat_message_with_doc(prompt: str, filename: str, doc_text: str) -> tuple[str, bool]:  # دمج السؤال مع نص المرفق ضمن سقف 4000 حرف بالضبط لمنع 422
    """Combine user prompt and optional attachment text strictly within ChatRequest's 4000-char limit."""  # وصف الدالة
    clean_prompt = prompt.strip()  # تنظيف السؤال
    if not doc_text:  # لو مفيش مرفق نصي نلتزم بسقف 4000 حرف للسؤال فقط
        return clean_prompt[:MAX_CHAT_MESSAGE_CHARS], len(clean_prompt) > MAX_CHAT_MESSAGE_CHARS  # إرجاع السؤال وحالة الاقتصاص
    safe_name = os.path.basename(filename or "file.txt")[:80]  # اسم ملف نظيف ومقصور الطول
    header = f"\n\n[File: {safe_name}]\n"  # ترويسة واضحة للملف المرفق
    available = MAX_CHAT_MESSAGE_CHARS - len(clean_prompt) - len(header)  # المساحة الدقيقة المتبقية لنص الملف
    if available <= 100:  # لو السؤال نفسه طويل جداً نرسل السؤال فقط وننبه المستخدم
        return clean_prompt[:MAX_CHAT_MESSAGE_CHARS], True  # إرجاع السؤال مع إشارة الاقتصاص
    was_truncated = len(doc_text) > available  # هل اضطررنا لاقتصاص جزء من الملف؟
    return f"{clean_prompt}{header}{doc_text[:available]}", was_truncated  # إرجاع الرسالة المضمونة <= 4000 حرف


def _render_progress_card(  # دالة رسم بطاقة التقدم الحقيقي (0% -> 100%) بتصميم هادئ وواضح
    filename: str,  # اسم الملف الجاري فهرسته
    stage_text: str,  # وصف المرحلة الحقيقية الحالية
    percent: int,  # النسبة المئوية الحقيقية من 0 إلى 100
    processed: int,  # عدد الـ Chunks التي اكتمل الـ Embedding لها فعلياً
    total: int,  # إجمالي الـ Chunks في الملف
    elapsed_sec: float,  # الزمن المنقضي الفعلي بالثواني
    file_pos: str,  # ترتيب الملف في الدفعة (مثل 1 / 3)
) -> str:  # إرجاع كود HTML معقم جاهز للعرض اللحظي
    """Render a sanitized HTML progress card showing live server-side embedding progress."""  # وصف الدالة
    pct = max(0, min(100, int(percent)))  # ضمان بقاء النسبة بين 0 و100
    chunks_info = f"{processed} / {total} chunks" if total > 0 else "Preparing..."  # عرض عداد القطع الحقيقي
    done_cls = "prog-fill-done" if pct == 100 else ""  # تمييز بصري عند الوصول الحقيقي إلى 100%
    return f"""
    <div class="prog-card">
        <div class="prog-top">
            <span class="prog-file">{html.escape(filename)} <small>({html.escape(file_pos)})</small></span>
            <span class="prog-pct">{pct}%</span>
        </div>
        <div class="prog-track"><div class="prog-fill {done_cls}" style="width:{pct}%;"></div></div>
        <div class="prog-meta">
            <span>{html.escape(stage_text)}</span>
            <span class="prog-mono">{html.escape(chunks_info)} · {elapsed_sec:.1f}s</span>
        </div>
    </div>
    """  # نهاية بطاقة التقدم الحقيقي


def _ingest_file_with_real_progress(  # إرسال الملف لمسار البث الحقيقي وتحديث الشريط لحظياً مع فحص الحجم وعزل أخطاء NDJSON
    uploaded_file: Any,  # كائن الملف المرفوع من Streamlit
    progress_slot: Any,  # عنصر st.empty لتحديث شريط التقدم لحظياً
    t_dict: dict[str, str],  # قاموس النصوص للغة الحالية
    file_pos: str,  # ترتيب الملف في الدفعة
) -> tuple[bool, int, str]:  # ترجع (نجاح، عدد المتجهات المفهرسة، رسالة خطأ آمنة إن وجدت)
    """Stream a document upload to /ingest/file/stream and render real-time embedding progress."""  # وصف الدالة
    http = get_http_session()  # استخدام الجلسة المجمعة
    filename = os.path.basename((getattr(uploaded_file, "name", None) or "document.txt").strip())  # تنظيف اسم الملف
    raw_bytes: bytes = uploaded_file.getvalue()  # قراءة بايتات الملف مرة واحدة
    if not raw_bytes:  # فحص فوري قبل استهلاك الشبكة
        return False, 0, "File is empty."  # رفض الملف الفارغ
    if len(raw_bytes) > MAX_KB_FILE_BYTES:  # فحص سقف 20 MB مبكراً على جهاز المستخدم
        return False, 0, f"{t_dict['err_too_large']} (20 MB)."  # رسالة فورية واضحة

    payload_files = {"file": (filename, raw_bytes, uploaded_file.type or "application/octet-stream")}  # بيانات الملف ونوع MIME
    payload_data = {"category": "general", "language": "bilingual"}  # حقول الفهرسة الافتراضية
    t0 = time.perf_counter()  # تسجيل وقت البداية

    progress_slot.markdown(  # عرض بداية الرفع الحقيقي (5%)
        _render_progress_card(filename, t_dict["stage_parsing"], 5, 0, 0, 0.0, file_pos),
        unsafe_allow_html=True,
    )

    try:  # الاتصال بمسار البث الحقيقي /ingest/file/stream مع منع Redirects لحماية X-API-Key
        with http.post(
            f"{API_V1}/ingest/file/stream",  # مسار بث تقدم الـ Embedding الحقيقي
            headers=_admin_headers(),  # تمرير X-API-Key عند تفعيله
            files=payload_files,  # تمرير الملف
            data=payload_data,  # تمرير التصنيف واللغة
            stream=True,  # تفعيل القراءة المتدفقة سطراً بسطر بدون انتظار نهاية الطلب
            timeout=(15, 300),  # مهلة 15 ثانية للاتصال و5 دقائق للملفات الضخمة
            allow_redirects=False,  # حماية مفتاح الإدارة من التسرب عبر أي Redirect
        ) as resp:  # ضمان إغلاق اتصال البث فور الانتهاء
            if resp.status_code == 404:  # مسار احتياطي تلقائي لو نسخة الـ API الأقدم لا تدعم /stream بعد
                fb = http.post(
                    f"{API_V1}/ingest/file",  # المسار التقليدي
                    headers=_admin_headers(),  # نفس مفتاح الإدارة
                    files=payload_files,  # نفس الملف
                    data=payload_data,  # نفس الحقول
                    timeout=180,  # مهلة 3 دقائق
                    allow_redirects=False,  # منع Redirects
                )  # استلام الرد
                if fb.ok:  # في حال نجاح المسار التقليدي
                    cnt = int(_safe_json(fb).get("chunks_indexed", 0))  # عدد القطع المفهرسة
                    progress_slot.markdown(
                        _render_progress_card(filename, t_dict["stage_done"], 100, cnt, cnt, time.perf_counter() - t0, file_pos),
                        unsafe_allow_html=True,
                    )
                    return True, cnt, ""  # نجاح عبر المسار الاحتياطي
                return False, 0, _format_http_error(fb, t_dict)  # رسالة خطأ آمنة

            if not resp.ok:  # في حال رفض الملف مبكراً (400 / 401 / 413 / 415)
                return False, 0, _format_http_error(resp, t_dict)  # رسالة خطأ آمنة ومفهومة

            final_indexed = 0  # حفظ العدد النهائي للمتجهات المفهرسة
            saw_done_event = False  # التأكد من وصول حدث done فعلياً قبل إعلان اكتمال 100%
            for raw_line in resp.iter_lines(decode_unicode=True):  # قراءة كل حدث تقدم حقيقي فور وصوله من FastAPI
                if not raw_line or not raw_line.strip():  # تجاهل السطور الفارغة
                    continue  # الانتقال للسطر التالي
                try:  # عزل أي سطر غير JSON تالف لمنع انهيار واجهة Streamlit
                    ev = json.loads(raw_line)  # تحليل حدث JSON اللحظي
                except json.JSONDecodeError:  # تخطي السطور غير الصالحة بأمان
                    continue  # الانتقال للسطر التالي
                if not isinstance(ev, dict):  # ضمان أن الحدث قاموس سليم
                    continue  # الانتقال للسطر التالي

                stage = str(ev.get("stage", "embedding"))  # اسم المرحلة الحقيقية
                if stage == "error":  # إيقاف وإرجاع الخطأ عند فشل التحليل أو Qdrant
                    return False, 0, str(ev.get("detail", "Unknown ingestion error"))[:220]

                pct = int(ev.get("percent", 0))  # النسبة المئوية الحقيقية من السيرفر
                proc = int(ev.get("processed_chunks", 0))  # عدد الـ Chunks المعالجة فعلياً
                tot = int(ev.get("total_chunks", 0))  # إجمالي الـ Chunks المستخرجة
                elapsed_s = float(ev.get("elapsed_ms", 0.0)) / 1000.0  # الزمن الفعلي من السيرفر بالثواني
                label = t_dict.get(f"stage_{stage}", t_dict["stage_embedding"])  # نص المرحلة المناسب للغة النشطة

                progress_slot.markdown(  # تحديث شريط التقدم الحقيقي في الواجهة فوراً
                    _render_progress_card(filename, label, pct, proc, tot, elapsed_s, file_pos),
                    unsafe_allow_html=True,
                )
                if stage == "done":  # تسجيل النتيجة النهائية عند الوصول الحقيقي لـ 100%
                    final_indexed = int(ev.get("indexed_chunks", proc))  # عدد المتجهات المخزنة
                    saw_done_event = True  # تأكيد الاكتمال الفعلي
            if not saw_done_event:  # لو انقطع البث قبل الوصول لـ done ننبه المستخدم بدل إعلان نجاح وهمي
                return False, final_indexed, t_dict["err_connection"]  # إبلاغ بالانقطاع
            return True, final_indexed, ""  # تأكيد اكتمال الفهرسة بنسبة 100%
    except requests.Timeout:  # رسالة واضحة عند انتهاء المهلة
        return False, 0, t_dict["err_timeout"]  # رسالة مهذبة
    except requests.RequestException:  # رسالة واضحة عند انقطاع الاتصال بدون كشف رابط السيرفر الداخلي
        return False, 0, t_dict["err_connection"]  # رسالة آمنة


# --- تهيئة حالة الجلسة في المتصفح ---
if "lang" not in st.session_state:  # اللغة الافتراضية
    st.session_state.lang = "ar"  # البدء بالعربية
if "session_id" not in st.session_state:  # معرف جلسة فريد متوافق مع نمط ChatRequest.session_id
    st.session_state.session_id = f"nahdi-{uuid4().hex[:12]}"  # معرف آمن وفريد
if "chat_history" not in st.session_state:  # سجل المحادثة المعروض
    st.session_state.chat_history = []  # قائمة فارغة في البداية
if "attach_key" not in st.session_state:  # عداد لتصفير مرفقات الشات تلقائياً بعد الإرسال
    st.session_state.attach_key = 0  # بداية العداد
if "sys_online" not in st.session_state or "vec_count" not in st.session_state:  # جلب الحالة الأولية مرة واحدة
    st.session_state.sys_online, st.session_state.vec_count = _fetch_status()  # فحص جاهزية الخدمات

T = TEXT[st.session_state.lang]  # القاموس النشط للغة الحالية
is_rtl = st.session_state.lang == "ar"  # اتجاه الصفحة
user_align = "flex-start" if is_rtl else "flex-end"  # محاذاة فقاعة المستخدم

# --- تصميم هادئ ومريح للعين (Soft Sage & Warm Alabaster) بدون وسوم HTML مكسورة ---
st.markdown(  # ورقة أنماط خفيفة ونظيفة مع توسيط تلقائي للبطاقات وإبراز واضح لحالات الطوارئ الطبية
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    html, body, [class*="css"] {{
        font-family: 'IBM Plex Sans Arabic', system-ui, -apple-system, sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}
    .stApp {{
        background: #F6F8F7 !important;
        color: #1E293B !important;
    }}
    header[data-testid="stHeader"] {{ background: transparent !important; }}
    section[data-testid="stSidebar"] {{
        background: #FFFFFF !important;
        border-inline-end: 1px solid #E2E8F0 !important;
    }}
    .top-bar {{
        display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;
        background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 16px;
        padding: 14px 20px; margin-bottom: 16px; box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    }}
    .top-bar h2 {{ margin: 0; font-size: 1.24rem; font-weight: 700; color: #0F172A; }}
    .top-bar p {{ margin: 2px 0 0 0; font-size: 0.84rem; color: #64748B; }}
    .status-pill {{
        display: inline-flex; align-items: center; gap: 7px; padding: 5px 12px; border-radius: 999px;
        font-size: 0.78rem; font-weight: 600; font-family: 'IBM Plex Mono', monospace;
    }}
    .pill-ok {{ background: #ECFDF5; color: #065F46; border: 1px solid #A7F3D0; }}
    .pill-err {{ background: #FEF2F2; color: #991B1B; border: 1px solid #FECACA; }}
    .dot {{ width: 8px; height: 8px; border-radius: 50%; display: inline-block; }}
    .dot-ok {{ background: #10B981; }}
    .dot-err {{ background: #EF4444; }}

    .welcome-card {{
        max-width: 820px; text-align: center; padding: 56px 20px; background: #FFFFFF;
        border: 1px solid #E2E8F0; border-radius: 20px; margin: 12px auto 20px auto;
    }}
    .welcome-icon {{
        width: 48px; height: 48px; border-radius: 14px; background: #0D7A6F; color: #FFFFFF;
        display: inline-flex; align-items: center; justify-content: center; font-size: 1.35rem; margin-bottom: 12px;
    }}
    .welcome-card h3 {{ margin: 0 0 6px 0; font-size: 1.32rem; color: #0F172A; }}
    .welcome-card p {{ margin: 0; font-size: 0.9rem; color: #64748B; }}

    .row-user {{ max-width: 820px; display: flex; justify-content: {user_align}; margin: 12px auto; }}
    .bubble-user {{
        background: #E6F4F1; color: #0F172A; border: 1px solid #C5E6DF;
        padding: 11px 16px; border-radius: 18px; max-width: 78%; line-height: 1.65;
        font-size: 0.95rem; white-space: pre-wrap; word-break: break-word;
    }}
    .row-ai {{
        max-width: 820px; display: flex; align-items: flex-start; gap: 12px; margin: 14px auto 6px auto;
        background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 18px; padding: 14px 18px;
    }}
    .row-ai-emergency {{
        background: #FEF2F2; border: 1.5px solid #FCA5A5;
    }}
    .emergency-pill {{
        display: inline-block; background: #DC2626; color: #FFFFFF; font-size: 0.75rem; font-weight: 700;
        padding: 3px 10px; border-radius: 999px; margin-bottom: 8px;
    }}
    .ai-av {{
        width: 30px; height: 30px; border-radius: 9px; background: #0D7A6F; color: #FFFFFF;
        display: flex; align-items: center; justify-content: center; font-size: 0.85rem; flex-shrink: 0; margin-top: 2px;
    }}
    .ai-av-emergency {{ background: #DC2626; }}
    .ai-body {{ flex: 1; color: #1E293B; font-size: 0.95rem; line-height: 1.75; word-break: break-word; }}
    .meta-line {{
        display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; padding-top: 8px; border-top: 1px solid #F1F5F9;
    }}
    .meta-chip {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.7rem; color: #475569;
        background: #F8FAFC; border: 1px solid #E2E8F0; padding: 2px 8px; border-radius: 999px; direction: ltr;
    }}
    div[data-testid="stExpander"] {{
        max-width: 820px; margin: 0 auto 10px auto;
    }}
    .src-card {{
        background: #F8FAFC; border: 1px solid #E2E8F0; border-inline-start: 3px solid #0D7A6F;
        padding: 9px 12px; border-radius: 10px; margin-bottom: 7px; font-size: 0.84rem; line-height: 1.55;
    }}
    .med-thumb {{ max-width: 200px; border-radius: 10px; border: 1px solid #E2E8F0; margin-bottom: 8px; display: block; }}

    /* Real Progress Card */
    .prog-card {{
        background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 12px; padding: 11px 12px; margin: 10px 0;
    }}
    .prog-top {{
        display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 7px;
        font-size: 0.8rem; font-weight: 600; color: #0F172A; direction: ltr;
    }}
    .prog-file {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .prog-pct {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.76rem; font-weight: 700;
        background: #0D7A6F; color: #FFFFFF; padding: 2px 8px; border-radius: 999px;
    }}
    .prog-track {{ width: 100%; height: 10px; background: #E2E8F0; border-radius: 999px; overflow: hidden; margin-bottom: 7px; }}
    .prog-fill {{
        height: 100%; background: linear-gradient(90deg, #0D7A6F 0%, #10B981 100%);
        border-radius: 999px; transition: width 0.2s ease;
    }}
    .prog-fill-done {{ background: linear-gradient(90deg, #059669 0%, #16A34A 100%); }}
    .prog-meta {{
        display: flex; flex-direction: column; gap: 3px; font-size: 0.76rem; color: #475569;
    }}
    .prog-mono {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.73rem; color: #0F766E; direction: ltr; }}
    .done-item {{
        background: #ECFDF5; border: 1px solid #A7F3D0; color: #065F46; border-radius: 9px;
        padding: 7px 10px; margin: 5px 0; font-size: 0.8rem; direction: ltr; text-align: left;
    }}

    /* Composer Alignment */
    .composer-anchor + div[data-testid="stHorizontalBlock"] {{
        direction: ltr !important; max-width: 820px; margin: 8px auto 0 auto !important;
        align-items: center !important; gap: 8px !important;
    }}
    div[data-testid="stPopover"] > button svg {{ display: none !important; }}
    div[data-testid="stPopover"] > button {{
        border-radius: 50% !important; width: 42px !important; height: 42px !important; min-width: 42px !important;
        padding: 0 !important; font-size: 1.35rem !important; background: #FFFFFF !important;
        color: #0D7A6F !important; border: 1px solid #CBD5E1 !important;
    }}
    div[data-testid="stChatInput"] {{
        background: #FFFFFF !important; border-radius: 24px !important; border: 1px solid #CBD5E1 !important;
    }}
    .stButton > button[kind="primary"] {{
        background: #0D7A6F !important; color: #FFFFFF !important; border: none !important; border-radius: 10px !important;
    }}
    .stButton > button[kind="primary"]:hover {{ background: #0B6158 !important; }}
    </style>
    """,
    unsafe_allow_html=True,
)  # نهاية ورقة الأنماط

# --- الشريط الجانبي: رفع ملفات Vector Store بشريط تقدم Embedding حقيقي ---
with st.sidebar:  # حاوية الشريط الجانبي المخصصة لقاعدة المعرفة والتحكم السريع
    s_col1, s_col2, s_col3 = st.columns([2.6, 0.9, 1.3], vertical_alignment="center")  # صف الحالة + زر التحديث + تبديل اللغة
    with s_col1:  # عرض مؤشر اتصال الخدمات الحية
        p_cls = "pill-ok" if st.session_state.sys_online else "pill-err"  # لون الشارة
        d_cls = "dot-ok" if st.session_state.sys_online else "dot-err"  # لون النقطة
        s_txt = T["online"] if st.session_state.sys_online else T["offline"]  # نص الحالة
        st.markdown(f'<div class="status-pill {p_cls}"><span class="dot {d_cls}"></span>{html.escape(s_txt)}</div>', unsafe_allow_html=True)
    with s_col2:  # زر تحديث فوري لحالة الخدمات وعدد متجهات Qdrant (مفيد لو الـ API اشتغل بعد فتح الواجهة)
        if st.button("↻", help=T["refresh_help"], use_container_width=True):  # إعادة فحص الحالة عند الضغط
            st.session_state.sys_online, st.session_state.vec_count = _fetch_status()  # تحديث الحالة
            st.rerun()  # تحديث العرض
    with s_col3:  # زر تبديل اللغة المختصر
        if st.button(T["lang_btn"], use_container_width=True):  # عكس اللغة عند الضغط
            st.session_state.lang = "en" if st.session_state.lang == "ar" else "ar"  # تبديل اللغة
            st.rerun()  # إعادة الرسم بالاتجاه الجديد

    st.caption(f"{T['vectors']}: **{st.session_state.vec_count}**")  # عرض إجمالي المتجهات المخزنة في Qdrant
    st.divider()  # فاصل نظيف

    st.subheader(T["kb_title"])  # عنوان قسم رفع ملفات الـ Vector Store
    kb_files = st.file_uploader(  # رافع الملفات بجميع الصيغ المدعومة في Qdrant
        T["kb_hint"],  # النص التوضيحي
        type=["pdf", "docx", "json", "csv", "md", "txt"],  # الامتدادات المدعومة
        accept_multiple_files=True,  # السماح برفع ملف واحد أو عدة ملفات
    )  # نهاية رافع الملفات
    run_ingest = st.button(T["btn_upload"], type="primary", use_container_width=True, disabled=not kb_files)  # زر بدء الفهرسة الحقيقية
    live_prog_slot = st.empty()  # موضع شريط التقدم الحقيقي الذي يتحدث لحظياً من 0% حتى 100%
    done_list_slot = st.container()  # قائمة بنتائج الملفات المكتملة

    if run_ingest and kb_files:  # تشغيل مسار الفهرسة المتدفق لكل ملف مرفوع
        total_indexed = 0  # إجمالي المتجهات المضافة في هذه الدفعة
        succeeded_files = 0  # عداد الملفات التي اكتملت بنجاح فعلي
        total_files = len(kb_files)  # عدد الملفات المختارة
        for idx, up_file in enumerate(kb_files, start=1):  # معالجة كل ملف ببث تقدم حقيقي
            ok, cnt, err = _ingest_file_with_real_progress(up_file, live_prog_slot, T, f"{idx}/{total_files}")  # تنفيذ البث الحقيقي
            if ok:  # عند اكتمال الملف 100%
                total_indexed += cnt  # تجميع عدد المتجهات
                succeeded_files += 1  # زيادة عداد النجاح
                with done_list_slot:  # عرض سطر النجاح الأخضر للملف
                    st.markdown(f'<div class="done-item">✓ {html.escape(up_file.name)} — {cnt} vectors</div>', unsafe_allow_html=True)
            else:  # عرض سبب الخطأ الآمن عند فشل ملف
                with done_list_slot:
                    st.error(f"{up_file.name}: {err}")
        st.session_state.sys_online, st.session_state.vec_count = _fetch_status()  # تحديث عداد المتجهات بعد الفهرسة
        if succeeded_files > 0:  # إظهار إشعار النجاح النهائي فقط لو تم فهرسة ملف واحد على الأقل بنجاح
            st.success(f"{succeeded_files}/{total_files} — {total_indexed} vectors indexed")

    st.divider()  # فاصل قبل أزرار التنظيف
    if st.button(T["new_chat"], use_container_width=True):  # بدء محادثة جديدة ومسح ذاكرة الجلسة الحالية بأمان
        try:  # مسح ذاكرة الجلسة من Redis وPostgreSQL مع تمرير X-API-Key المطلوب في memory.py
            get_http_session().delete(
                f"{API_V1}/memory/{st.session_state.session_id}",
                headers=_admin_headers(),
                timeout=8,
                allow_redirects=False,
            )  # نهاية طلب المسح
        except requests.RequestException:  # المتابعة حتى لو كان الخادم متوقفاً
            pass  # لا نمنع المستخدم من بدء شات جديد
        st.session_state.chat_history = []  # تصفير رسائل الواجهة
        st.session_state.session_id = f"nahdi-{uuid4().hex[:12]}"  # توليد جلسة جديدة نظيفة
        st.rerun()  # تحديث الشاشة

    with st.popover(T["reset_kb"], use_container_width=True):  # زر إعادة تهيئة Qdrant محمي بتأكيد مزدوج
        if st.button(T["confirm_reset"], type="primary", use_container_width=True):  # تأكيد المسح الشامل
            try:  # إرسال طلب DELETE مع هيدر الإدارة ومنع Redirects
                r_del = get_http_session().delete(
                    f"{API_V1}/ingest/collection",
                    headers=_admin_headers(),
                    timeout=20,
                    allow_redirects=False,
                )  # استلام الرد
                if not r_del.ok:  # عرض رسالة خطأ منظمة وآمنة لو رُفض الطلب (مثل 401/503)
                    st.error(_format_http_error(r_del, T))
                else:  # تحديث العداد لـ 0 وإعادة رسم الواجهة عند النجاح
                    st.session_state.sys_online, st.session_state.vec_count = _fetch_status()
                    st.rerun()
            except requests.RequestException:  # عرض رسالة اتصال نظيفة بدون تسريب عنوان داخلي
                st.error(T["err_connection"])

# --- المساحة الرئيسية: الشات بوت البسيط السلس ---
st.markdown(  # شريط علوي مختصر وهادئ
    f'<div class="top-bar"><div><h2>{html.escape(T["title"])}</h2><p>{html.escape(T["subtitle"])}</p></div>'
    f'<div class="status-pill pill-ok">{html.escape(T["vectors"])}: {st.session_state.vec_count}</div></div>',
    unsafe_allow_html=True,
)  # نهاية الشريط العلوي

if not st.session_state.chat_history:  # عرض شاشة الترحيب الهادئة عند بدء جلسة فارغة
    st.markdown(
        f'<div class="welcome-card"><div class="welcome-icon">✦</div>'
        f'<h3>{html.escape(T["welcome_title"])}</h3><p>{html.escape(T["welcome_sub"])}</p></div>',
        unsafe_allow_html=True,
    )
else:  # عرض سجل المحادثة بتصميم نظيف وسلس مع توسيط سليم وتمييز فوري لحالات الطوارئ الطبية
    for msg in st.session_state.chat_history:  # التكرار على جميع الرسائل
        if msg["role"] == "user":  # فقاعة المستخدم
            st.markdown(
                f'<div class="row-user"><div class="bubble-user">{html.escape(str(msg["content"]))}</div></div>',
                unsafe_allow_html=True,
            )
        else:  # بطاقة رد المساعد الذكي
            m = msg.get("meta") or {}  # البيانات الوصفية للرد
            is_emergency = bool(m.get("is_emergency"))  # هل فُعّل بروتوكول الطوارئ الطبية (997 / 937)؟
            row_cls = "row-ai row-ai-emergency" if is_emergency else "row-ai"  # إبراز بصري فوري لحالة الطوارئ
            av_cls = "ai-av ai-av-emergency" if is_emergency else "ai-av"  # لون الأيقونة
            emerg_html = (  # شارة الطوارئ أعلى الرد عند الحاجة
                f'<div class="emergency-pill">{html.escape(T["emergency_badge"])}</div>' if is_emergency else ""
            )  # نهاية شارة الطوارئ
            img_opt = m.get("image_opt")  # الصورة المصغرة في حالة Vision
            thumb_html = ""  # HTML الصورة المصغرة إن وجدت
            safe_uri = _safe_data_uri(img_opt.get("thumbnail_data_uri")) if isinstance(img_opt, dict) else None  # فحص صارم ضد SVG XSS
            if safe_uri:  # عرض الصورة المصغرة المعقمة فقط
                thumb_html = f'<img class="med-thumb" src="{safe_uri}" alt="Medication" />'
            ans_html = html.escape(str(msg["content"])).replace("\n", "<br/>")  # تعقيم الرد وتنسيق الأسطر
            lat = html.escape(str(m.get("latency_ms", "-")))  # زمن الاستجابة
            dial = html.escape(str(m.get("dialect", "-")))  # اللهجة المكتشفة
            cache_tag = "CACHE" if m.get("cache_hit") else "RAG"  # مصدر الإجابة
            st.markdown(  # رسم بطاقة الرد مع شريط قياس مختصر
                f'<div class="{row_cls}"><div class="{av_cls}">✦</div><div class="ai-body">'
                f'{emerg_html}{thumb_html}<div>{ans_html}</div>'
                f'<div class="meta-line"><span class="meta-chip">{dial}</span>'
                f'<span class="meta-chip">{lat}ms</span><span class="meta-chip">{cache_tag}</span></div>'
                f"</div></div>",
                unsafe_allow_html=True,
            )
            if m.get("sources"):  # عرض المصادر المرجعية من Qdrant داخل قائمة منسدلة خفيفة
                with st.expander(f"{T['sources']} ({len(m['sources'])})"):
                    for src in m["sources"]:  # عرض كل مصدر مسترجع
                        st.markdown(
                            f'<div class="src-card"><strong>{html.escape(str(src.get("title", "Document")))}</strong> '
                            f'[{html.escape(str(src.get("score", "")))}]<br/>'
                            f'{html.escape(str(src.get("excerpt", ""))[:260])}</div>',
                            unsafe_allow_html=True,
                        )

# --- شريط الإدخال السلس مع زر مرفقات (+) اختياري ---
attached_photo: Any = None  # صورة دواء اختيارية لـ Vision
attached_doc: Any = None  # مستند اختياري مرفق بالسؤال
st.markdown('<div class="composer-anchor"></div>', unsafe_allow_html=True)  # تثبيت زر (+) يسار صندوق الكتابة
c_plus, c_inp = st.columns([0.7, 11.3], vertical_alignment="center")  # صف الإدخال
with c_plus:  # قائمة المرفقات البسيطة
    with st.popover("+", use_container_width=False):  # نافذة منبثقة خفيفة
        att_type = st.radio(  # اختيار نوع المرفق
            "Attach",
            ["photo", "file"],
            format_func=lambda x: "Photo" if x == "photo" else "PDF / Text",
            horizontal=True,
            key=f"t_{st.session_state.attach_key}",
        )
        if att_type == "photo":  # رفع صورة دواء لـ Vision
            attached_photo = st.file_uploader(
                "Photo",
                type=["jpg", "jpeg", "png", "webp"],
                key=f"p_{st.session_state.attach_key}",
            )
        else:  # رفع ملف PDF أو نصي سريع داخل الشات
            attached_doc = st.file_uploader(
                "File",
                type=["pdf", "txt", "md", "json", "csv"],
                key=f"f_{st.session_state.attach_key}",
            )

with c_inp:  # صندوق كتابة الرسالة
    prompt = st.chat_input(T["chat_placeholder"])  # إدخال السؤال

if attached_photo is not None:  # إشعار بسيط بجاهزية الصورة
    st.caption(f"📎 Photo ready: {attached_photo.name}")
elif attached_doc is not None:  # إشعار بسيط بجاهزية الملف
    st.caption(f"📎 File ready: {attached_doc.name}")

if prompt and prompt.strip():  # معالجة إرسال السؤال للخادم بعد التحقق من سلامة المرفق قبل تعديل سجل الشات
    doc_text = ""  # النص المستخرج من المرفق إن وجد
    was_truncated = False  # هل تم اختصار جزء من المرفق للالتزام بسقف 4000 حرف؟

    if attached_photo is not None:  # فحص حجم الصورة قبل إرسالها إلى /chat/vision (السقف 10 MB)
        photo_bytes = attached_photo.getvalue()  # قراءة البايتات مرة واحدة
        if not photo_bytes:  # رفض الصورة الفارغة
            st.warning("Attached photo is empty.")
            st.stop()
        if len(photo_bytes) > MAX_VISION_IMAGE_BYTES:  # فحص الحد الأقصى قبل استهلاك الشبكة
            st.warning(f"{T['err_too_large']} (10 MB).")
            st.stop()
    elif attached_doc is not None:  # استخراج نص المرفق بأمان قبل الإرسال
        doc_text, doc_err = _extract_chat_file_text(attached_doc)  # فحص الحجم والتشفير واستخراج النص
        if doc_err:  # تنبيه واضح عند تعذر القراءة
            st.warning(doc_err)
            st.stop()

    shown_msg = (  # تنسيق رسالة المستخدم الظاهرة في السجل
        f"[{os.path.basename(attached_photo.name)}] {prompt.strip()}"
        if attached_photo is not None
        else (f"[{os.path.basename(attached_doc.name)}] {prompt.strip()}" if attached_doc is not None else prompt.strip())
    )  # نهاية نص العرض

    with st.spinner("..."):  # مؤشر انتظار خفيف وسلس أثناء استدعاء الـ RAG
        try:  # إرسال الطلب للـ API عبر الجلسة المجمعة بدون إضافة رسالة يتيمة للسجل لو فشل الطلب
            http = get_http_session()  # الجلسة المشتركة
            if attached_photo is not None:  # مسار تحليل صور الأدوية (/chat/vision)
                resp = http.post(
                    f"{API_V1}/chat/vision",  # مسار الرؤية الطبية
                    files={"image": (os.path.basename(attached_photo.name), attached_photo.getvalue(), attached_photo.type or "image/jpeg")},
                    data={
                        "message": prompt.strip()[:MAX_CHAT_MESSAGE_CHARS],  # الالتزام الصارم بسقف 4000 حرف
                        "session_id": st.session_state.session_id,  # معرف الجلسة
                        "channel": "streamlit",  # القناة
                        "user_phone": "",  # اختياري
                        "category_filter": "",  # اختياري
                        "force_dialect": "",  # اختياري
                    },
                    timeout=90,  # مهلة كافية للرؤية والـ RAG
                    allow_redirects=False,  # منع Redirects غير المتوقعة
                )
            else:  # مسار الشات النصي (/chat) مع دمج مضمون ضمن سقف 4000 حرف لمنع 422
                full_msg, was_truncated = _compose_chat_message_with_doc(
                    prompt,
                    attached_doc.name if attached_doc is not None else "",
                    doc_text,
                )  # بناء الرسالة ضمن السقف الآمن
                resp = http.post(
                    f"{API_V1}/chat",  # مسار الـ RAG الرئيسي
                    json={
                        "session_id": st.session_state.session_id,  # معرف الجلسة
                        "message": full_msg,  # السؤال (أو السؤال + المرفق ضمن 4000 حرف)
                        "channel": "streamlit",  # القناة
                        "user_phone": None,  # اختياري
                        "category_filter": None,  # اختياري
                        "force_dialect": None,  # اختياري
                    },
                    timeout=90,  # مهلة كافية للـ RAG والـ Reranker
                    allow_redirects=False,  # منع Redirects
                )

            if not resp.ok:  # عرض خطأ واضح ومهذب بدون إضافة رسالة يتيمة للسجل
                st.error(_format_http_error(resp, T))
            else:  # تحليل الرد وتحديث سجل الشات بأمان
                data = _safe_json(resp)  # فك JSON بأمان
                answer_text = str(data.get("answer") or "").strip()  # استخراج نص الإجابة
                if not answer_text:  # حماية ضد رد فارغ غير متوقع
                    st.error(T["err_connection"])
                else:  # حفظ سؤال المستخدم ورد المساعد معاً كزوج متكامل
                    guardrail_info = data.get("guardrail") if isinstance(data.get("guardrail"), dict) else {}  # قراءة قرار الحماية
                    st.session_state.chat_history.append({"role": "user", "content": shown_msg})  # إضافة رسالة المستخدم
                    st.session_state.chat_history.append(  # إضافة رد المساعد وبياناته الوصفية
                        {
                            "role": "assistant",
                            "content": answer_text,
                            "meta": {
                                "dialect": data.get("detected_dialect"),
                                "latency_ms": data.get("latency_ms"),
                                "cache_hit": data.get("cache_hit"),
                                "sources": data.get("sources") if isinstance(data.get("sources"), list) else [],
                                "image_opt": data.get("image_optimization"),
                                "is_emergency": bool(guardrail_info.get("is_medical_emergency")),
                            },
                        }
                    )  # نهاية إضافة الرد
                    if len(st.session_state.chat_history) > MAX_CHAT_HISTORY_ITEMS:  # تقليم السجل للحفاظ على سرعة المتصفح
                        st.session_state.chat_history = st.session_state.chat_history[-MAX_CHAT_HISTORY_ITEMS:]
                    if was_truncated:  # تنبيه هادئ لو تم اختصار جزء من المرفق النصي السريع
                        st.toast(T["note_truncated"])
                    if attached_photo is not None or attached_doc is not None:  # تصفير المرفق تلقائياً بعد نجاح الإرسال
                        st.session_state.attach_key += 1
                    st.session_state.sys_online = True  # تأكيد إن الخدمة متصلة بعد نجاح الرد
                    st.rerun()  # تحديث الشات فوراً
        except requests.Timeout:  # رسالة انتهاء مهلة واضحة بدون كشف عناوين داخلية
            st.error(T["err_timeout"])
        except requests.RequestException:  # رسالة انقطاع شبكة واضحة وتحديث مؤشر الاتصال
            st.session_state.sys_online = False  # عكس الحالة فوراً
            st.error(T["err_connection"])