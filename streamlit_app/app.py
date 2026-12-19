from __future__ import annotations  # تفعيل التقييم المؤجل لأنواع البيانات (Type Annotations) لدعم بايثون الحديث

import html  # تعقيم جميع النصوص قبل عرضها داخل HTML لمنع ثغرات XSS بالكامل
import io  # تحويل بايتات ملفات PDF المرفقة إلى مجرى ذاكرة (BytesIO) لقراءتها بأمان
import os  # قراءة متغيرات البيئة مثل رابط الـ API ومفتاح الإدارة ورقم الواتساب
import time  # قياس الزمن الفعلي أثناء فهرسة دفعات الملفات لعرض مؤشر TQDM دقيق
from uuid import uuid4  # توليد معرف جلسة فريد (Session ID) لكل مستخدم جديد تلقائياً

import requests  # مكتبة إرسال طلبات HTTP للاتصال بخدمة FastAPI الخلفية
import streamlit as st  # إطار العمل لبناء لوحة التحكم وواجهة المحادثة التفاعلية
from requests.adapters import HTTPAdapter  # إدارة تجميع الاتصالات (Connection Pooling) لتسريع كل الطلبات
from urllib3.util.retry import Retry  # إعادة المحاولة التلقائية عند حدوث تعثر مؤقت في الشبكة

try:  # محاولة استيراد مكتبة tqdm لتنسيق شريط التقدم بدقة هندسية
    from tqdm import tqdm as _tqdm  # استخدام دالة format_meter الجاهزة في tqdm
except ImportError:  # في حال عدم تثبيت tqdm داخل كونتينر Streamlit
    _tqdm = None  # الاعتماد على دالة التنسيق البديلة المكتوبة يدوياً بالأسفل

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")  # الرابط الأساسي لسيرفر FastAPI بعد إزالة الشرطة المائلة الأخيرة
API_V1 = f"{API_BASE_URL}/api/v1"  # نقطة الأساس الموحدة لجميع مسارات الإصدار الأول من الـ API
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "").strip()  # مفتاح حماية مسارات الإدارة والفهرسة (يُمرر تلقائياً في الهيدر عند تفعيله)
WHATSAPP_LABEL = os.getenv("WHATSAPP_DISPLAY_LABEL", "Connected").strip()  # حالة أو رقم الواتساب من متغير بيئة بدل كتابته ثابتاً في الكود
MAX_CHAT_ATTACHMENT_CHARS = 6000  # سقف الحروف المستخرجة من ملفات الشات لحماية نافذة سياق الـ LLM من التضخم

st.set_page_config(  # ضبط الإعدادات الأساسية لصفحة المتصفح قبل رسم أي عنصر
    page_title="Control Panel Mr ismail",  # عنوان التبويب في المتصفح
    page_icon="✚",  # أيقونة طبية نظيفة مناسبة لنظام صيدلية النهدي
    layout="wide",  # تفعيل العرض الكامل للشاشة لاستيعاب لوحة التحكم والمحادثة
    initial_sidebar_state="expanded",  # إظهار الشريط الجانبي مفتوحاً افتراضياً لمراقبة صحة الخدمات
)  # نهاية إعدادات الصفحة

TEXT = {  # قاموس الترجمة الموحد لدعم التبديل الفوري بين العربية والإنجليزية واتجاه الصفحة
    "ar": {  # النصوص العربية وإعدادات اتجاه اليمين لليسار
        "dir": "rtl",  # اتجاه الصفحة من اليمين إلى اليسار
        "align": "right",  # محاذاة النصوص لليمين
        "title": "Control Panel Mr ismail",  # العنوان الرئيسي للوحة التحكم
        "subtitle": "منصة النهدي الذكية للمحادثة الدوائية وإدارة قاعدة المعرفة",  # وصف فرعي احترافي أسفل العنوان
        "lang_switch": "🌐 EN",  # نص زر التحويل للغة الإنجليزية
        "sidebar_health": "حالة الاتصال بالخدمات",  # عنوان قسم مراقبة الخدمات في الشريط الجانبي
        "clear_mem": "مسح ذاكرة الجلسة (Redis + PG)",  # زر تصفير ذاكرة المحادثة الحالية
        "refresh_sys": "فحص الاتصال",  # زر إعادة فحص Qdrant وPostgres وRedis
        "conn_ok": "جميع الخدمات تعمل بكفاءة",  # رسالة الحالة السليمة باللون الأخضر
        "conn_err": "يوجد خلل في أحد الخدمات",  # رسالة الحالة المتعثرة باللون الأحمر
        "tab_chat": "المحادثة وصور الأدوية",  # عنوان التبويب الأول
        "tab_ingest": "(Qdrant)",  # عنوان تبويب فهرسة الملفات في Qdrant
        "tab_memory": "سجل الذاكرة",  # عنوان تبويب تحليل الذاكرة
        "chat_welcome": "كيف يمكنني مساعدتك اليوم؟",  # رسالة الترحيب عند بدء جلسة فارغة
        "chat_sub": "اسأل عن الأدوية أو أرفق صورة دواء أو ملف (PDF / TXT / MD / JSON / CSV) من زر (+) يسار صندوق الرسالة",  # توضيح استخدام زر المرفقات
        "chat_input": "أرسل رسالة إلى مساعد النهدي...",  # النص الإرشادي داخل صندوق الإدخال
        "sources": "المصادر المسترجعة من Qdrant",  # عنوان القائمة المنسدلة للمصادر المرجعية
        "upload_files": "رفع ملفات للفهرسة في Qdrant (PDF / DOCX / JSON / CSV / MD / TXT)",  # عنوان رافع ملفات الفهرسة
        "btn_index_files": "فهرسة الملفات في Qdrant",  # زر بدء عملية الفهرسة
        "stats_head": "إحصائيات Qdrant (Redis Cache)",  # عنوان لوحة إحصائيات المتجهات
        "btn_stats": "تحديث الإحصائيات",  # زر تحديث عدد النقاط المفهرسة
        "btn_reset": "إعادة تهيئة Qdrant",  # زر مسح وإعادة بناء الفهرس
        "dialog_title": "تأكيد مسح بيانات Qdrant",  # عنوان نافذة التحذير قبل المسح
        "dialog_body": "هل تود مسح جميع الملفات والبيانات المفهرسة داخل Qdrant والبدء من جديد؟ لا يمكن التراجع عن هذه الخطوة.",  # نص التحذير
        "dialog_yes": "نعم، امسح الكل",  # زر تأكيد الحذف النهائي
        "dialog_cancel": "إلغاء",  # زر التراجع عن الحذف
        "mem_title": "سجل الذاكرة والتحليلات",  # عنوان تبويب الذاكرة
        "mem_subtitle": "ملخص الجلسة التراكمي (PostgreSQL L2) وأحدث المحادثات المسجلة تلقائياً",  # وصف تبويب الذاكرة
        "mem_prev": "السابق",  # زر الصفحة السابقة في سجل الرسائل
        "mem_load": "تحديث السجل",  # زر فرض تحديث فوري من الـ API
        "mem_next": "التالي",  # زر الصفحة التالية في سجل الرسائل
        "mem_summary": "الملخص المتدحرج (PostgreSQL L2)",  # عنوان بطاقة ملخص الجلسة
        "no_summary": "لا يوجد ملخص متدحرج لهذه الجلسة بعد.",  # رسالة عند عدم توفر ملخص بعد
        "recent_10_title": "آخر 10 محادثات (تلقائي)",  # عنوان الخط الزمني لأحدث الرسائل
        "no_recent": "لا توجد محادثات مسجلة لهذه الجلسة بعد.",  # رسالة عند خلو السجل
        "raw_json": "عرض البيانات الخام (JSON)",  # عنوان القائمة المنسدلة للبيانات الخام
        "k_total": "إجمالي الرسائل",  # مؤشر إجمالي الرسائل
        "k_page": "الصفحة الحالية",  # مؤشر رقم الصفحة
        "k_lang": "اللغة المكتشفة",  # مؤشر اللغة النشطة
        "k_dialect": "اللهجة النشطة",  # مؤشر اللهجة المكتشفة
        "mem_cleared": "تم مسح ذاكرة الجلسة بنجاح.",  # إشعار نجاح مسح الذاكرة
    },  # نهاية القاموس العربي
    "en": {  # النصوص الإنجليزية وإعدادات اتجاه اليسار لليمين
        "dir": "ltr",  # اتجاه الصفحة من اليسار إلى اليمين
        "align": "left",  # محاذاة النصوص لليسار
        "title": "Control Panel Mr ismail",  # العنوان الرئيسي للوحة التحكم
        "subtitle": "Nahdi Clinical RAG Assistant & Vector Knowledge Console",  # الوصف الفرعي بالإنجليزية
        "lang_switch": "🌐 العربية",  # نص زر التحويل للعربية
        "sidebar_health": "Service Health",  # عنوان قسم فحص الخدمات
        "clear_mem": "Clear Session Memory (Redis + PG)",  # زر مسح ذاكرة الجلسة
        "refresh_sys": "Check Health",  # زر فحص الاتصال
        "conn_ok": "All Systems Operational",  # رسالة الحالة السليمة
        "conn_err": "Connection Issue Detected",  # رسالة وجود عطل
        "tab_chat": "Chat & Medication Vision",  # عنوان تبويب المحادثة
        "tab_ingest": "(Qdrant)",  # عنوان تبويب الفهرسة
        "tab_memory": "Memory Log",  # عنوان تبويب الذاكرة
        "chat_welcome": "How can I help you today?",  # رسالة الترحيب
        "chat_sub": "Ask about medications or attach a photo / file (PDF, TXT, MD, JSON, CSV) via (+) on the left",  # شرح المرفقات
        "chat_input": "Message Nahdi assistant...",  # النص الإرشادي لصندوق الشات
        "sources": "Retrieved Qdrant Sources",  # عنوان مصادر Qdrant
        "upload_files": "Upload Files to Index in Qdrant (PDF / DOCX / JSON / CSV / MD / TXT)",  # عنوان رافع الملفات
        "btn_index_files": "Index Files to Qdrant",  # زر الفهرسة
        "stats_head": "Qdrant Stats (Redis Cached)",  # عنوان الإحصائيات
        "btn_stats": "Refresh Stats",  # زر تحديث الإحصائيات
        "btn_reset": "Reset Qdrant",  # زر مسح الفهرس
        "dialog_title": "Confirm Qdrant Reset",  # عنوان نافذة التأكيد
        "dialog_body": "Do you want to delete all indexed files and vectors in Qdrant and start clean? This action cannot be undone.",  # نص التحذير
        "dialog_yes": "Yes, Delete All",  # زر التأكيد
        "dialog_cancel": "Cancel",  # زر الإلغاء
        "mem_title": "Memory & Session Inspector",  # عنوان تبويب الذاكرة
        "mem_subtitle": "Rolling PostgreSQL L2 summary and automatically synced recent transcripts",  # وصف تبويب الذاكرة
        "mem_prev": "Previous",  # زر السابق
        "mem_load": "Refresh Log",  # زر التحديث
        "mem_next": "Next",  # زر التالي
        "mem_summary": "Rolling Summary (PostgreSQL L2)",  # عنوان الملخص المتدحرج
        "no_summary": "No rolling summary generated yet.",  # نص عدم وجود ملخص
        "recent_10_title": "Last 10 Conversations (Auto)",  # عنوان آخر 10 محادثات
        "no_recent": "No conversations recorded for this session yet.",  # نص عدم وجود محادثات
        "raw_json": "View Raw JSON",  # عنوان عرض JSON
        "k_total": "Total Messages",  # مؤشر إجمالي الرسائل
        "k_page": "Current Page",  # مؤشر الصفحة
        "k_lang": "Detected Language",  # مؤشر اللغة
        "k_dialect": "Active Dialect",  # مؤشر اللهجة
        "mem_cleared": "Session memory cleared successfully.",  # إشعار نجاح المسح
    },  # نهاية القاموس الإنجليزي
}  # نهاية قاموس الترجمة

SKELETON_HTML = """
<div class="eng-skel">
  <div class="eng-skel-line" style="width:76%"></div>
  <div class="eng-skel-line" style="width:92%"></div>
  <div class="eng-skel-line" style="width:54%"></div>
</div>
"""  # هيكل تحميل متحرك (Skeleton Loader) يُعرض أثناء انتظار رد نموذج الذكاء الاصطناعي


@st.cache_resource(show_spinner=False)  # تخزين جلسة HTTP واحدة مشتركة على مستوى السيرفر لإعادة استخدام اتصالات TCP
def get_http_session() -> requests.Session:  # دالة إنشاء جلسة requests محسّنة للإنتاج مع إعادة محاولة تلقائية
    session = requests.Session()  # إنشاء كائن Session للاحتفاظ بـ Keep-Alive connections مع FastAPI
    retry_policy = Retry(  # سياسة إعادة المحاولة للطلبات القرائية عند الأخطاء الشبكية العابرة
        total=2,  # محاولتان إضافيتان بحد أقصى
        backoff_factor=0.3,  # انتظار تصاعدي بسيط بين المحاولات (0.3s ثم 0.6s)
        status_forcelist=[502, 503, 504],  # إعادة المحاولة فقط لأخطاء البوابة المؤقتة
        allowed_methods=["GET"],  # حصر الإعادة التلقائية على GET لتجنب تكرار الإرسال في POST/DELETE
    )  # نهاية سياسة الإعادة
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=retry_policy)  # ضبط حجم تجمع الاتصالات وربط سياسة الإعادة
    session.mount("http://", adapter)  # تطبيق المحول على اتصالات HTTP الداخلية داخل Docker
    session.mount("https://", adapter)  # تطبيق المحول على اتصالات HTTPS الخارجية
    return session  # إرجاع الجلسة المهيأة للاستخدام عبر التطبيق


def _admin_headers() -> dict[str, str]:  # دالة تجهيز ترويسات المصادقة لطلبات الفهرسة والحذف
    return {"X-API-Key": ADMIN_API_KEY} if ADMIN_API_KEY else {}  # إرسال X-API-Key تلقائياً إذا كان ADMIN_API_KEY مضبوطاً في البيئة


def _safe_data_uri(uri: str | None) -> str | None:  # دالة أمان للتحقق من رابط الصورة المصغرة قبل حقنه في HTML
    if isinstance(uri, str) and uri.startswith("data:image/"):  # السماح فقط بروابط Data URI الصورية الصريحة لمنع XSS
        return html.escape(uri, quote=True)  # تعقيم علامات الاقتباس داخل السمة src
    return None  # تجاهل أي رابط مشبوه أو غير صالح


def _extract_attached_file_text(uploaded_file) -> tuple[str, str | None]:  # دالة استخراج نص المرفقات في الشات بما فيها ملفات PDF بأمان
    filename = (uploaded_file.name or "attachment.txt").strip()  # الحصول على اسم الملف المرفق
    raw_bytes = uploaded_file.getvalue()  # قراءة بايتات الملف من ذاكرة Streamlit
    if filename.lower().endswith(".pdf"):  # معالجة خاصة لملفات PDF لمنع إرسال بايتات ثنائية مشوهة للـ LLM
        try:  # محاولة القراءة أولاً عبر PyMuPDF لأنه الأسرع والأدق مع العربية
            import fitz  # استيراد PyMuPDF ديناميكياً عند الحاجة

            doc = fitz.open(stream=raw_bytes, filetype="pdf")  # فتح ملف الـ PDF من الذاكرة مباشرة
            extracted = "\n\n".join(page.get_text("text") for page in doc).strip()  # استخراج نص جميع الصفحات ودمجه
            doc.close()  # إغلاق المستند لتحرير الذاكرة فوراً
            if extracted:  # التحقق من وجود نص فعلي قابل للقراءة
                return extracted[:MAX_CHAT_ATTACHMENT_CHARS], None  # إرجاع النص مقصوصاً ضمن السقف الآمن
            return "", "PDF contains no extractable text (likely scanned images)."  # تنبيه إذا كان الملف صوراً ممسوحة ضوئياً
        except ImportError:  # إذا لم تكن PyMuPDF مثبتة في كونتينر Streamlit
            pass  # الانتقال للمحاولة التالية عبر pypdf
        try:  # محاولة بديلة عبر مكتبة pypdf الخفيفة
            from pypdf import PdfReader  # استيراد قارئ pypdf ديناميكياً

            reader = PdfReader(io.BytesIO(raw_bytes))  # فتح الـ PDF من مجرى الذاكرة
            extracted = "\n\n".join((p.extract_text() or "") for p in reader.pages).strip()  # استخراج نص كل صفحة
            if extracted:  # التحقق من نجاح الاستخراج
                return extracted[:MAX_CHAT_ATTACHMENT_CHARS], None  # إرجاع النص المستخرج
            return "", "PDF contains no extractable text (likely scanned images)."  # تنبيه لملفات الصور
        except ImportError:  # في حال عدم توفر أي مكتبة PDF داخل كونتينر Streamlit
            return "", "PDF preview in chat requires 'pymupdf' or 'pypdf' in Streamlit container; upload it in the (Qdrant) tab instead."  # توجيه واضح للمستخدم
        except Exception as exc:  # التقاط أي خطأ تلف داخل ملف الـ PDF
            return "", f"Could not parse PDF: {exc}"  # إرجاع سبب الفشل بوضوح
    text = raw_bytes.decode("utf-8", errors="replace").strip()  # فك ترميز الملفات النصية (TXT/MD/JSON/CSV) بأمان
    return text[:MAX_CHAT_ATTACHMENT_CHARS], None  # إرجاع النص ضمن الحد الأقصى المسموح


def get_health() -> dict:  # دالة فحص جاهزية الـ API وقواعد البيانات (Qdrant, Postgres, Redis)
    try:  # تنفيذ طلب فحص الجاهزية بمهلة زمنية قصيرة
        resp = get_http_session().get(f"{API_V1}/health/ready", timeout=5)  # استدعاء مسار الـ Readiness عبر الجلسة المجمعة
        return resp.json()  # إرجاع تفاصيل حالة كل خدمة
    except Exception:  # في حال كان سيرفر الـ API متوقفاً أو غير قابل للوصول
        return {"status": "offline", "dependencies": {"qdrant": "down", "postgres": "down", "redis": "down"}}  # حالة طوارئ واضحة للواجهة


def get_stats() -> dict:  # دالة جلب إحصائيات قاعدة المتجهات من Qdrant
    try:  # تنفيذ طلب الإحصائيات بمهلة مناسبة
        r = get_http_session().get(f"{API_V1}/ingest/stats", timeout=6)  # استدعاء نقطة الإحصائيات عبر Connection Pool
        if r.ok:  # التأكد من نجاح الطلب قبل تحليل JSON
            return r.json()  # إرجاع عدد المتجهات وحالة الفهرس
    except Exception:  # تجاهل الفشل الشبكي المؤقت وعرض قيمة افتراضية آمنة
        pass  # منع تعطل الواجهة بالكامل إذا تعثرت الإحصائيات
    return {"collection_name": "nahdi_pharmacy_kb", "points_count": 0, "status": "unavailable"}  # بيانات احتياطية آمنة


@st.cache_data(ttl=15, show_spinner=False)  # تخزين مؤقت لبيانات الذاكرة لمدة 15 ثانية لمنع استدعاء الـ API مرتين مع كل رسالة شات
def fetch_memory_snapshot(session_id: str, page: int, nonce: int) -> tuple[dict, dict, bool]:  # دالة جلب ملخص الذاكرة وصفحة الرسائل من Postgres/Redis
    _ = nonce  # معامل لكسر الكاش فورياً عند مسح الذاكرة أو وصول رسالة جديدة أو ضغط زر التحديث
    mem_data: dict = {}  # قاموس ملخص الجلسة وتفضيلات اللغة واللهجة
    pg_data: dict = {}  # قاموس الرسائل المرقّمة من قاعدة البيانات
    api_ok = False  # مؤشر يحدد هل نجح الاتصال بمسار الرسائل
    try:  # تنفيذ طلبي الذاكرة عبر الجلسة المشتركة
        http = get_http_session()  # الحصول على كائن Session المشترك
        mem_resp = http.get(f"{API_V1}/memory/{session_id}", timeout=8)  # جلب الملخص المتدحرج وبيانات الجلسة
        pg_resp = http.get(  # جلب سجل المحادثات بترقيم الصفحات
            f"{API_V1}/memory/{session_id}/messages",  # مسار رسائل الجلسة
            params={"page": page, "page_size": 10},  # تحديد رقم الصفحة وعدد العناصر (10 رسائل)
            timeout=8,  # مهلة زمنية آمنة
        )  # نهاية طلب الرسائل
        if mem_resp.ok:  # فحص نجاح استجابة الملخص
            mem_data = mem_resp.json()  # تخزين بيانات الملخص
        if pg_resp.ok:  # فحص نجاح استجابة الرسائل
            pg_data = pg_resp.json()  # تخزين قائمة الرسائل وإجمالي الصفحات
            api_ok = True  # تأكيد أن البيانات حديثة من الـ API
    except Exception:  # في حال تعثر الاتصال بالخلفية
        api_ok = False  # تفعيل الاعتماد الاحتياطي على ذاكرة الجلسة المحلية
    return mem_data, pg_data, api_ok  # إرجاع حزمة بيانات الذاكرة


def _format_tqdm_bar(current: int, total: int, elapsed: float) -> str:  # دالة بناء نص عداد TQDM لمؤشر الفهرسة
    if _tqdm is not None:  # استخدام مكتبة tqdm الرسمية إذا كانت متوفرة
        return _tqdm.format_meter(  # توليد شريط التقدم بالسرعة والوقت المتبقي
            n=current,  # عدد الملفات المنجزة
            total=total,  # إجمالي عدد الملفات
            elapsed=max(elapsed, 1e-6),  # الزمن المنقضي مع تجنب القسمة على صفر
            ncols=64,  # عرض الشريط النصي
            unit="file",  # وحدة القياس المعروضة
        )  # نهاية التنسيق الرسمي
    pct = int((current / total) * 100) if total else 100  # حساب النسبة المئوية يدوياً كبديل
    filled = int((current / total) * 24) if total else 24  # حساب عدد المربعات الممتلئة
    bar = "█" * filled + "░" * (24 - filled)  # رسم الشريط النصي البديل
    rate = current / elapsed if elapsed > 0 else 0.0  # حساب معدل المعالجة (ملف/ثانية)
    rem = (total - current) / rate if rate > 0 else 0.0  # تقدير الزمن المتبقي بالثواني
    return f"{pct:3d}%|{bar}| {current}/{total} [{elapsed:05.2f}s<{rem:05.2f}s, {rate:.2f}file/s]"  # إرجاع السطر المنسق


def _render_tqdm_html(current: int, total: int, elapsed: float, completed: bool = False) -> str:  # دالة رسم بطاقة شريط التقدم الأخضر بتصميم HTML
    pct = 100 if completed else (int((current / total) * 100) if total else 0)  # تحديد نسبة التقدم النهائية
    meter = html.escape(_format_tqdm_bar(current, total, elapsed))  # تعقيم نص العداد قبل الحقن
    status_badge = "100% DONE" if completed else f"{pct}%"  # شارة الحالة في زاوية البطاقة
    return f"""
    <div class="tqdm-wrap">
        <div class="tqdm-header">
            <span class="tqdm-label">Indexing Pipeline Progress</span>
            <span class="tqdm-pct">{status_badge}</span>
        </div>
        <div class="tqdm-track">
            <div class="tqdm-fill" style="width:{pct}%;"></div>
        </div>
        <div class="tqdm-meter">{meter}</div>
    </div>
    """  # إرجاع كود HTML الخاص بشريط التقدم


def _render_recent_conversations(items: list[dict], heading: str, empty_msg: str) -> None:  # دالة رسم الخط الزمني لآخر 10 محادثات في تبويب الذاكرة
    recent_items = items[-10:] if len(items) > 10 else items  # الاقتصار على أحدث 10 عناصر فقط
    count_badge = f"{len(recent_items)} / 10"  # نص شارة العدد المعروض
    st.markdown(  # رسم ترويسة قسم أحدث المحادثات
        f"""
        <div class="mem-section-bar">
            <span class="mem-section-title">{html.escape(heading)}</span>
            <span class="mem-count-pill">{count_badge}</span>
        </div>
        """,  # HTML الترويسة المعقم
        unsafe_allow_html=True,  # تفعيل عرض التنسيق المخصص
    )  # نهاية رسم الترويسة
    if not recent_items:  # في حال عدم وجود أي محادثات بعد
        st.markdown(f'<div class="recent-empty">{html.escape(empty_msg)}</div>', unsafe_allow_html=True)  # عرض رسالة فراغ أنيقة
        return  # الخروج المبكر من الدالة

    cards_html: list[str] = ['<div class="mem-timeline">']  # تجميع بطاقات الخط الزمني في كتلة HTML واحدة لمنع تفكك DOM
    for idx, item in enumerate(reversed(recent_items), start=1):  # عرض المحادثات من الأحدث للأقدم مع ترقيم تسلسلي
        role_raw = str(item.get("role", "message")).strip().lower()  # قراءة دور المرسل (user أو assistant)
        is_user = role_raw == "user"  # تحديد هل الرسالة من المستخدم أم المساعد
        role_label = "USER" if is_user else "ASSISTANT"  # نص الشارة المعروضة
        avatar = "U" if is_user else "✦"  # أيقونة الأفاتار الدائرية
        avatar_cls = "tl-av-user" if is_user else "tl-av-ai"  # فئة اللون للأفاتار
        badge_cls = "recent-badge-user" if is_user else "recent-badge-assistant"  # فئة اللون لشارة الدور
        content = str(item.get("content") or item.get("message") or item.get("text") or "")  # استخراج نص الرسالة بمرونة حسب الحقل المتاح
        ts = str(item.get("created_at") or item.get("timestamp") or "")  # استخراج الطابع الزمني إن وجد
        ts_html = f'<span class="recent-ts">{html.escape(ts)}</span>' if ts else ""  # تنسيق وتعقيم الطابع الزمني
        cards_html.append(  # إضافة بطاقة الرسالة الحالية للقائمة
            f"""
            <div class="recent-card">
                <div class="tl-av {avatar_cls}">{avatar}</div>
                <div class="recent-card-main">
                    <div class="recent-card-head">
                        <span class="recent-badge {badge_cls}">#{idx:02d} · {role_label}</span>
                        {ts_html}
                    </div>
                    <div class="recent-card-body">{html.escape(content[:500])}</div>
                </div>
            </div>
            """  # نهاية HTML البطاقة الواحدة
        )  # نهاية الإضافة للقائمة
    cards_html.append("</div>")  # إغلاق حاوية الخط الزمني بشكل صحيح في نفس العنصر
    st.markdown("".join(cards_html), unsafe_allow_html=True)  # رسم الخط الزمني بالكامل في نداء واحد سريع


# --- تهيئة حالة الجلسة (Session State) ---
if "lang" not in st.session_state:  # تعيين اللغة الافتراضية عند أول فتح للصفحة
    st.session_state.lang = "ar"  # البدء بالعربية افتراضياً
if "session_id" not in st.session_state:  # توليد معرف جلسة ثابت للمستخدم طوال التصفح
    st.session_state.session_id = f"eng-{uuid4().hex[:8]}"  # معرف مختصر وفريد للربط مع Redis وPostgreSQL
if "chat_history" not in st.session_state:  # تهيئة سجل المحادثة المعروض في الواجهة
    st.session_state.chat_history = []  # قائمة فارغة للرسائل
if "mem_page" not in st.session_state:  # تهيئة رقم الصفحة الحالي في تبويب سجل الذاكرة
    st.session_state.mem_page = 1  # البدء من الصفحة الأولى
if "mem_nonce" not in st.session_state:  # عداد لكسر كاش الذاكرة فورياً عند تغير البيانات
    st.session_state.mem_nonce = 0  # القيمة الأولية للعداد
if "health" not in st.session_state:  # فحص صحة الخدمات مرة واحدة عند تحميل التطبيق
    st.session_state.health = get_health()  # حفظ نتيجة الفحص في الجلسة
if "stats" not in st.session_state:  # جلب إحصائيات Qdrant مرة واحدة عند تحميل التطبيق
    st.session_state.stats = get_stats()  # حفظ الإحصائيات في الجلسة
if "attach_counter" not in st.session_state:  # عداد لتصفير رافع المرفقات بعد كل رسالة
    st.session_state.attach_counter = 0  # البدء بصفر

T = TEXT[st.session_state.lang]  # اختيار قاموس النصوص الموافق للغة النشطة
session_id = st.session_state.session_id  # اختصار للوصول السريع لمعرف الجلسة
is_rtl = st.session_state.lang == "ar"  # تحديد اتجاه الصفحة الحالي
user_justify = "flex-start" if is_rtl else "flex-end"  # ضبط محاذاة فقاعة المستخدم لـ RTL وLTR


@st.dialog(T["dialog_title"])  # نافذة منبثقة لتأكيد المسح الكامل لـ Qdrant
def confirm_reset_qdrant_dialog() -> None:  # دالة تأكيد إعادة تهيئة قاعدة المتجهات
    st.warning(T["dialog_body"])  # عرض رسالة التحذير قبل المسح
    dc1, dc2 = st.columns(2)  # تقسيم أزرار التأكيد والإلغاء
    with dc1:  # عمود زر تأكيد المسح
        if st.button(T["dialog_yes"], type="primary", use_container_width=True):  # عند تأكيد الحذف
            try:  # إرسال طلب DELETE مع هيدر الحماية X-API-Key
                r = get_http_session().delete(f"{API_V1}/ingest/collection", headers=_admin_headers(), timeout=30)  # مسح وإعادة بناء المجموعة
                if r.ok:  # التحقق من نجاح الحذف في السيرفر
                    st.session_state.stats = get_stats()  # تحديث الإحصائيات لتعكس 0 متجهات
                    st.rerun()  # إعادة رسم الواجهة وإغلاق النافذة
                else:  # عرض خطأ الـ API عند الرفض
                    st.error(f"HTTP {r.status_code}: {r.text}")  # طباعة كود وسبب الرفض
            except Exception as exc:  # التقاط أخطاء الشبكة
                st.error(str(exc))  # عرض تفاصيل الخطأ
    with dc2:  # عمود زر الإلغاء
        if st.button(T["dialog_cancel"], use_container_width=True):  # عند الإلغاء
            st.rerun()  # إغلاق النافذة بدون حذف


# --- تصميم Nahdi Clinical Enterprise (Teal / Emerald / Alabaster) ---
st.markdown(  # حقن ورقة الأنماط CSS للهوية البصرية الاحترافية
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    :root {{
        --bg-canvas: #F1F5F9;
        --bg-canvas-end: #E6F0F2;
        --surface: #FFFFFF;
        --surface-muted: #F8FAFC;
        --border-subtle: #DCE5EE;
        --ink-primary: #0F172A;
        --ink-secondary: #475569;
        --brand-teal: #0F766E;
        --brand-teal-dark: #115E59;
        --sidebar-top: #0B2530;
        --sidebar-bot: #103542;
    }}
    html, body, [class*="css"] {{
        font-family: 'IBM Plex Sans Arabic', system-ui, -apple-system, sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}
    .stApp {{
        background: linear-gradient(160deg, var(--bg-canvas) 0%, var(--bg-canvas-end) 100%) !important;
        color: var(--ink-primary) !important;
    }}
    header[data-testid="stHeader"] {{ background: transparent !important; }}
    section[data-testid="stSidebar"] {{
        background: linear-gradient(180deg, var(--sidebar-top) 0%, var(--sidebar-bot) 100%) !important;
        border-inline-end: 1px solid rgba(148, 163, 184, 0.18) !important;
    }}
    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] p,
    section[data-testid="stSidebar"] span,
    section[data-testid="stSidebar"] h1,
    section[data-testid="stSidebar"] h2,
    section[data-testid="stSidebar"] h3 {{ color: #E2E8F0 !important; }}
    section[data-testid="stSidebar"] hr {{ border-color: rgba(148, 163, 184, 0.22) !important; }}

    .stButton > button {{
        background: var(--surface) !important; color: var(--ink-primary) !important;
        border: 1px solid #CBD5E1 !important; border-radius: 10px !important;
        font-weight: 600 !important; padding: 0.48rem 1.05rem !important;
        box-shadow: 0 1px 3px rgba(15, 23, 42, 0.06) !important; transition: all 0.18s ease !important;
    }}
    .stButton > button:hover {{
        background: #F0FDFA !important; border-color: var(--brand-teal) !important;
        color: var(--brand-teal-dark) !important; transform: translateY(-1px);
        box-shadow: 0 4px 12px rgba(15, 118, 110, 0.14) !important;
    }}
    .stButton > button[kind="primary"] {{
        background: linear-gradient(135deg, #0F766E 0%, #059669 100%) !important;
        color: #FFFFFF !important; border: none !important;
    }}
    .stButton > button[kind="primary"]:hover {{
        background: linear-gradient(135deg, #115E59 0%, #047857 100%) !important; color: #FFFFFF !important;
    }}
    .stButton > button:disabled {{
        background: #F1F5F9 !important; color: #94A3B8 !important;
        border-color: #E2E8F0 !important; opacity: 0.72 !important; transform: none !important;
    }}
    section[data-testid="stSidebar"] .stButton > button {{
        background: rgba(255, 255, 255, 0.08) !important; color: #F8FAFC !important;
        border: 1px solid rgba(255, 255, 255, 0.18) !important;
    }}
    section[data-testid="stSidebar"] .stButton > button:hover {{
        background: rgba(20, 184, 166, 0.22) !important; border-color: #2DD4BF !important; color: #FFFFFF !important;
    }}
    .lang-btn-wrap .stButton > button {{
        border-radius: 999px !important; padding: 0.34rem 0.9rem !important; font-size: 0.82rem !important; min-height: 38px !important;
    }}
    .eng-topbar {{
        display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
        background: var(--surface); border: 1px solid var(--border-subtle);
        border-inline-start: 5px solid var(--brand-teal); border-radius: 16px;
        padding: 14px 22px; margin-bottom: 14px; box-shadow: 0 4px 18px rgba(15, 23, 42, 0.06);
    }}
    .eng-topbar h2 {{ margin: 0; font-size: 1.32rem; font-weight: 700; color: var(--ink-primary); }}
    .eng-topbar-sub {{ margin: 2px 0 0 0; font-size: 0.84rem; color: var(--ink-secondary); }}
    .eng-meta-inline {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.78rem; font-weight: 500;
        color: #0F766E; background: #F0FDFA; padding: 6px 13px; border-radius: 999px;
        border: 1px solid #99F6E4; direction: ltr;
    }}
    div[data-baseweb="tab-list"] {{
        background: rgba(255, 255, 255, 0.78); backdrop-filter: blur(8px); padding: 6px;
        border-radius: 14px; gap: 6px; border: 1px solid var(--border-subtle); margin-bottom: 16px;
    }}
    button[data-baseweb="tab"] {{
        color: var(--ink-secondary) !important; border-radius: 10px !important;
        padding: 9px 18px !important; font-weight: 600 !important; font-size: 0.93rem !important;
    }}
    button[data-baseweb="tab"]:hover {{ color: var(--brand-teal-dark) !important; background: #F0FDFA !important; }}
    button[data-baseweb="tab"][aria-selected="true"] {{
        background: linear-gradient(135deg, #0F766E 0%, #0D9488 100%) !important;
        color: #FFFFFF !important; box-shadow: 0 4px 12px rgba(15, 118, 110, 0.25);
    }}
    div[data-baseweb="tab-highlight"] {{ display: none !important; }}
    div[data-testid="stVerticalBlockBorderWrapper"] {{
        background: var(--surface) !important; border: 1px solid var(--border-subtle) !important;
        border-radius: 18px !important; padding: 18px 22px !important;
        box-shadow: 0 6px 24px rgba(15, 23, 42, 0.05) !important;
    }}
    .health-overall {{
        display: flex; align-items: center; gap: 10px; padding: 10px 13px; border-radius: 10px;
        margin: 10px 0 12px 0; font-weight: 600; font-size: 0.85rem;
    }}
    .health-overall-ok {{ background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(52, 211, 153, 0.45); color: #A7F3D0; }}
    .health-overall-err {{ background: rgba(239, 68, 68, 0.16); border: 1px solid rgba(248, 113, 113, 0.45); color: #FECACA; }}
    .status-dot {{ width: 9px; height: 9px; border-radius: 50%; display: inline-block; flex-shrink: 0; }}
    .dot-ok {{ background: #34D399; box-shadow: 0 0 0 4px rgba(52, 211, 153, 0.22); }}
    .dot-err {{ background: #F87171; box-shadow: 0 0 0 4px rgba(248, 113, 113, 0.22); }}
    .health-row {{
        display: flex; justify-content: space-between; align-items: center; padding: 9px 12px;
        margin-bottom: 8px; border-radius: 10px; font-family: 'IBM Plex Mono', monospace; font-size: 0.78rem;
    }}
    .health-row-ok {{ background: rgba(255, 255, 255, 0.05); border: 1px solid rgba(52, 211, 153, 0.30); color: #E2E8F0; }}
    .health-row-err {{ background: rgba(239, 68, 68, 0.10); border: 1px solid rgba(248, 113, 113, 0.35); color: #FEE2E2; }}
    .health-pill {{ padding: 2px 9px; border-radius: 999px; font-weight: 700; font-size: 0.70rem; text-transform: uppercase; }}
    .pill-ok {{ background: #059669; color: #FFFFFF; }}
    .pill-err {{ background: #DC2626; color: #FFFFFF; }}
    .cgpt-wrap {{ max-width: 860px; margin: 0 auto 12px auto; }}
    .cgpt-empty {{ text-align: center; padding: 48px 18px; }}
    .cgpt-empty-logo {{
        width: 52px; height: 52px; border-radius: 16px;
        background: linear-gradient(135deg, #0F766E 0%, #10B981 100%); color: #FFFFFF;
        display: inline-flex; align-items: center; justify-content: center;
        font-size: 1.45rem; font-weight: 700; margin-bottom: 14px;
        box-shadow: 0 8px 20px rgba(15, 118, 110, 0.28);
    }}
    .cgpt-empty h3 {{ margin: 0 0 8px 0; font-size: 1.45rem; font-weight: 700; color: var(--ink-primary); }}
    .cgpt-empty p {{ margin: 0; font-size: 0.92rem; color: var(--ink-secondary); }}
    .cgpt-row-user {{ display: flex; justify-content: {user_justify}; margin: 14px 0; }}
    .cgpt-bubble-user {{
        background: #E6F4F1; color: #0F172A; border: 1px solid #B2E0D8; padding: 12px 18px;
        border-radius: 20px; max-width: 78%; line-height: 1.68; font-size: 0.96rem;
        white-space: pre-wrap; word-break: break-word;
    }}
    .cgpt-row-assistant {{ display: flex; align-items: flex-start; gap: 14px; margin: 18px 0 6px 0; }}
    .cgpt-avatar {{
        width: 34px; height: 34px; border-radius: 10px;
        background: linear-gradient(135deg, #0F766E 0%, #10B981 100%); color: #FFFFFF;
        display: flex; align-items: center; justify-content: center; font-size: 0.92rem;
        font-weight: 700; flex-shrink: 0; margin-top: 2px;
    }}
    .cgpt-assistant-body {{ flex: 1; color: var(--ink-primary); font-size: 0.96rem; line-height: 1.78; word-break: break-word; }}
    .box-vision {{
        background: #EEF2FF; border: 1px solid #C7D2FE; border-inline-start: 4px solid #4F46E5;
        color: #312E81; padding: 9px 13px; border-radius: 10px; margin-bottom: 10px; font-size: 0.87rem;
    }}
    .box-source {{
        background: #F8FAFC; border: 1px solid #E2E8F0; border-inline-start: 3px solid var(--brand-teal);
        color: #1E293B; padding: 10px 14px; border-radius: 10px; margin-bottom: 8px; font-size: 0.86rem; line-height: 1.6;
    }}
    .attach-banner {{
        background: #ECFDF5; border: 1px solid #6EE7B7; color: #065F46; padding: 8px 14px;
        border-radius: 12px; font-size: 0.85rem; margin: 0 auto 8px auto;
        max-width: 860px; direction: ltr; text-align: left;
    }}
    .tag-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 14px 48px; }}
    .eng-tag {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.71rem; font-weight: 600;
        background: #F1F5F9; color: #334155; border: 1px solid #E2E8F0;
        padding: 2px 9px; border-radius: 999px; direction: ltr;
    }}
    .composer-ltr-anchor + div[data-testid="stHorizontalBlock"] {{
        direction: ltr !important; max-width: 860px; margin: 0 auto !important;
        align-items: center !important; gap: 10px !important;
    }}
    div[data-testid="stPopover"] > button svg {{ display: none !important; }}
    div[data-testid="stPopover"] > button {{
        border-radius: 50% !important; width: 44px !important; height: 44px !important;
        min-width: 44px !important; padding: 0 !important; font-size: 1.45rem !important;
        font-weight: 600 !important; line-height: 1 !important; background: var(--surface) !important;
        color: var(--brand-teal) !important; border: 1.5px solid #99F6E4 !important;
        box-shadow: 0 3px 10px rgba(15, 118, 110, 0.12) !important;
        display: flex !important; align-items: center !important; justify-content: center !important;
    }}
    div[data-testid="stPopover"] > button:hover {{ background: #F0FDFA !important; border-color: var(--brand-teal) !important; }}
    div[data-testid="stPopoverBody"] {{
        direction: ltr !important; text-align: left !important; background: var(--surface) !important; color: var(--ink-primary) !important;
    }}
    div[data-testid="stChatInput"] {{
        background: var(--surface) !important; border-radius: 26px !important;
        border: 1.5px solid #CBD5E1 !important; box-shadow: 0 4px 14px rgba(15, 23, 42, 0.06) !important;
    }}
    div[data-testid="stChatInput"]:focus-within {{
        border-color: var(--brand-teal) !important; box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.14) !important;
    }}
    div[data-testid="stChatInput"] textarea {{ color: var(--ink-primary) !important; background: transparent !important; }}
    div[data-testid="stChatInputSubmitButton"] > button {{
        background: var(--brand-teal) !important; color: #FFFFFF !important; border-radius: 50% !important;
    }}
    section[data-testid="stFileUploaderDropzone"] {{
        background: #F8FAFC !important; border: 1.5px dashed #94A3B8 !important; border-radius: 14px !important;
    }}
    section[data-testid="stFileUploaderDropzone"]:hover {{ border-color: var(--brand-teal) !important; background: #F0FDFA !important; }}
    .tqdm-wrap {{ background: #ECFDF5; border: 1px solid #6EE7B7; border-radius: 12px; padding: 12px 15px; margin: 12px 0; }}
    .tqdm-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 7px; font-size: 0.85rem; font-weight: 700; color: #065F46; }}
    .tqdm-pct {{ background: #059669; color: #FFFFFF; padding: 2px 10px; border-radius: 999px; font-family: 'IBM Plex Mono', monospace; font-size: 0.75rem; direction: ltr; }}
    .tqdm-track {{ width: 100%; height: 12px; background: #D1FAE5; border-radius: 999px; overflow: hidden; margin-bottom: 8px; }}
    .tqdm-fill {{ height: 100%; background: linear-gradient(90deg, #0F766E 0%, #10B981 100%); border-radius: 999px; transition: width 0.25s ease; }}
    .tqdm-meter {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.77rem; color: #064E3B; direction: ltr; text-align: left; white-space: pre-wrap; }}
    .indexed-blue {{
        background: #EFF6FF; border: 1px solid #BFDBFE; border-inline-start: 4px solid #2563EB;
        color: #1E40AF; padding: 10px 14px; border-radius: 10px; margin: 7px 0;
        font-weight: 600; font-size: 0.9rem; direction: ltr; text-align: left;
    }}
    .mem-header {{
        display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
        padding-bottom: 14px; margin-bottom: 16px; border-bottom: 1px solid var(--border-subtle);
    }}
    .mem-header h3 {{ margin: 0; font-size: 1.18rem; font-weight: 700; color: var(--ink-primary); }}
    .mem-header p {{ margin: 3px 0 0 0; font-size: 0.86rem; color: var(--ink-secondary); }}
    .mem-session-chip {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.78rem; font-weight: 600;
        background: #F0FDFA; color: #0F766E; border: 1px solid #99F6E4; padding: 5px 12px; border-radius: 999px; direction: ltr;
    }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin: 14px 0; }}
    .kpi-card {{ background: var(--surface-muted); border: 1px solid var(--border-subtle); border-radius: 12px; padding: 14px 16px; }}
    .kpi-label {{ font-size: 0.78rem; font-weight: 600; color: var(--ink-secondary); margin-bottom: 5px; }}
    .kpi-value {{ font-family: 'IBM Plex Mono', monospace; font-size: 1.22rem; font-weight: 700; color: var(--ink-primary); direction: ltr; }}
    .box-summary {{
        background: #F0FDFA; border: 1px solid #99F6E4; border-inline-start: 4px solid var(--brand-teal);
        color: #134E4A; padding: 14px 16px; border-radius: 12px; margin: 14px 0; line-height: 1.72;
    }}
    .mem-section-bar {{
        display: flex; justify-content: space-between; align-items: center;
        margin: 18px 0 10px 0; padding-bottom: 8px; border-bottom: 1px solid var(--border-subtle);
    }}
    .mem-section-title {{ font-size: 1.02rem; font-weight: 700; color: var(--ink-primary); }}
    .mem-count-pill {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.75rem; font-weight: 700;
        background: #E2E8F0; color: #334155; padding: 3px 10px; border-radius: 999px; direction: ltr;
    }}
    .mem-timeline {{ display: flex; flex-direction: column; gap: 10px; }}
    .recent-card {{
        display: flex; align-items: flex-start; gap: 12px; background: var(--surface-muted);
        border: 1px solid var(--border-subtle); border-radius: 12px; padding: 12px 15px; transition: border-color 0.18s ease;
    }}
    .recent-card:hover {{ border-color: var(--brand-teal); }}
    .tl-av {{
        width: 30px; height: 30px; border-radius: 9px; flex-shrink: 0;
        display: flex; align-items: center; justify-content: center; font-size: 0.78rem; font-weight: 700; margin-top: 2px;
    }}
    .tl-av-user {{ background: #0F172A; color: #F8FAFC; }}
    .tl-av-ai {{ background: linear-gradient(135deg, #0F766E 0%, #10B981 100%); color: #FFFFFF; }}
    .recent-card-main {{ flex: 1; min-width: 0; }}
    .recent-card-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }}
    .recent-badge {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; font-weight: 700; padding: 2px 9px; border-radius: 999px; direction: ltr; }}
    .recent-badge-user {{ background: #E2E8F0; color: #1E293B; }}
    .recent-badge-assistant {{ background: #CCFBF1; color: #115E59; }}
    .recent-ts {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; color: #64748B; direction: ltr; }}
    .recent-card-body {{ color: #1E293B; font-size: 0.91rem; line-height: 1.65; white-space: pre-wrap; word-break: break-word; }}
    .recent-empty {{
        background: var(--surface-muted); border: 1.5px dashed #CBD5E1; color: var(--ink-secondary);
        padding: 16px; border-radius: 12px; font-size: 0.88rem; text-align: center;
    }}
    @keyframes skelMove {{ 0% {{ background-position: -350px 0; }} 100% {{ background-position: 350px 0; }} }}
    .eng-skel {{ background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 12px; padding: 14px; margin: 8px 0; }}
    .eng-skel-line {{
        height: 12px; border-radius: 4px; margin-bottom: 9px;
        background: linear-gradient(90deg, #E2E8F0 25%, #F1F5F9 50%, #E2E8F0 75%);
        background-size: 700px 100%; animation: skelMove 1.3s infinite linear;
    }}
    .med-preview {{ max-width: 220px; border: 1px solid #CBD5E1; border-radius: 10px; padding: 6px; background: #F8FAFC; margin-bottom: 8px; }}
    .med-preview img {{ width: 100%; height: auto; border-radius: 6px; display: block; }}
    .med-cap {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; color: #0F766E; margin-top: 4px; direction: ltr; }}
    </style>
    """,  # نهاية ورقة الأنماط
    unsafe_allow_html=True,  # تفعيل حقن CSS
)  # نهاية التصميم

# --- الشريط الجانبي: فحص الخدمات ومسح الذاكرة ---
with st.sidebar:  # فتح الشريط الجانبي
    st.markdown(f"### {html.escape(T['sidebar_health'])}")  # عنوان حالة الخدمات
    if st.button(T["refresh_sys"], use_container_width=True):  # زر إعادة فحص الاتصال
        st.session_state.health = get_health()  # تحديث حالة الخدمات
        st.session_state.stats = get_stats()  # تحديث إحصائيات Qdrant

    deps = st.session_state.health.get("dependencies", {})  # قراءة حالة الخدمات التابعة
    all_ok = bool(deps) and all(v == "ok" for v in deps.values()) and st.session_state.health.get("status") != "offline"  # تقييم الحالة الإجمالية
    overall_cls = "health-overall-ok" if all_ok else "health-overall-err"  # فئة لون الحالة
    dot_cls = "dot-ok" if all_ok else "dot-err"  # لون النقطة المضيئة
    overall_text = html.escape(T["conn_ok"] if all_ok else T["conn_err"])  # نص الحالة المعقم
    st.markdown(f'<div class="health-overall {overall_cls}"><span class="status-dot {dot_cls}"></span><span>{overall_text}</span></div>', unsafe_allow_html=True)  # رسم الحالة العامة

    for dep, val in deps.items():  # رسم بطاقة حالة كل خدمة على حدة
        is_ok = val == "ok"  # هل الخدمة تعمل
        row_cls = "health-row-ok" if is_ok else "health-row-err"  # تنسيق الصف
        pill_cls = "pill-ok" if is_ok else "pill-err"  # لون الشارة
        d_cls = "dot-ok" if is_ok else "dot-err"  # لون النقطة
        st.markdown(  # عرض صف الخدمة المعقم
            f'<div class="health-row {row_cls}"><span><span class="status-dot {d_cls}" style="margin-inline-end:8px;"></span>{html.escape(str(dep).upper())}</span><span class="health-pill {pill_cls}">{html.escape(str(val))}</span></div>',
            unsafe_allow_html=True,
        )

    st.divider()  # فاصل بصري
    if st.button(T["clear_mem"], use_container_width=True):  # زر مسح ذاكرة الجلسة الحالية
        try:  # إرسال طلب الحذف والتحقق من نجاحه فعلياً
            r = get_http_session().delete(f"{API_V1}/memory/{session_id}", timeout=10)  # حذف الذاكرة من Redis وPostgres
            r.raise_for_status()  # التأكد من نجاح الحذف قبل تصفير الواجهة
            st.session_state.chat_history = []  # تصفير سجل الشات
            st.session_state.mem_page = 1  # إعادة الصفحة لـ 1
            st.session_state.mem_nonce += 1  # كسر كاش تبويب الذاكرة
            st.success(T["mem_cleared"])  # إشعار نجاح المسح
        except Exception as exc:  # عرض الخطأ الحقيقي عند الفشل
            st.error(str(exc))  # رسالة الخطأ

# --- الشريط العلوي ---
top_main, top_lang = st.columns([10.5, 1.5], vertical_alignment="center")  # تقسيم الترويسة وزر اللغة
with top_main:  # شريط الهيدر الرئيسي
    st.markdown(  # رسم الترويسة والمؤشرات المعقمة
        f'<div class="eng-topbar"><div><h2>{html.escape(T["title"])}</h2><div class="eng-topbar-sub">{html.escape(T["subtitle"])}</div></div><div class="eng-meta-inline">Vectors: {html.escape(str(st.session_state.stats.get("points_count", 0)))} &nbsp;|&nbsp; Session: {html.escape(session_id)} &nbsp;|&nbsp; WhatsApp: {html.escape(WHATSAPP_LABEL)}</div></div>',
        unsafe_allow_html=True,
    )
with top_lang:  # زر تبديل اللغة
    st.markdown('<div class="lang-btn-wrap">', unsafe_allow_html=True)  # غلاف الزر الدائري
    if st.button(T["lang_switch"], key="top_globe_lang_btn", use_container_width=True):  # عند الضغط
        st.session_state.lang = "en" if st.session_state.lang == "ar" else "ar"  # عكس اللغة
        st.rerun()  # إعادة الرسم
    st.markdown("</div>", unsafe_allow_html=True)  # إغلاق الغلاف

tab_chat, tab_ingest, tab_memory = st.tabs([T["tab_chat"], T["tab_ingest"], T["tab_memory"]])  # التبويبات الثلاثة الرئيسية

# --- التبويب 1: المحادثة وصور الأدوية ---
with tab_chat:  # فتح تبويب الشات
    with st.container(border=True):  # بطاقة حقيقية تغلف منطقة المحادثة
        st.markdown('<div class="cgpt-wrap">', unsafe_allow_html=True)  # توسيط منطقة الشات
        if not st.session_state.chat_history:  # حالة جلسة فارغة
            st.markdown(f'<div class="cgpt-empty"><div class="cgpt-empty-logo">✦</div><h3>{html.escape(T["chat_welcome"])}</h3><p>{html.escape(T["chat_sub"])}</p></div>', unsafe_allow_html=True)  # شاشة الترحيب
        else:  # عرض رسائل المحادثة
            for msg in st.session_state.chat_history:  # تكرار على الرسائل
                if msg["role"] == "user":  # رسالة المستخدم
                    st.markdown(f'<div class="cgpt-row-user"><div class="cgpt-bubble-user">{html.escape(str(msg["content"]))}</div></div>', unsafe_allow_html=True)  # فقاعة المستخدم المعقمة
                else:  # رد المساعد الذكي
                    m = msg.get("meta") or {}  # البيانات الوصفية للرد
                    img_opt = m.get("image_opt")  # بيانات ضغط الصورة
                    extra_blocks = ""  # بطاقات Vision والمصغرة
                    safe_thumb = _safe_data_uri(img_opt.get("thumbnail_data_uri")) if isinstance(img_opt, dict) else None  # التحقق الأمني من Data URI
                    if safe_thumb:  # إضافة معاينة الصورة المصغرة
                        extra_blocks += f'<div class="med-preview"><img src="{safe_thumb}" loading="lazy" decoding="async" alt="Medication" /><div class="med-cap">WebP {html.escape(str(img_opt.get("compressed_kb", "")))}KB (-{html.escape(str(img_opt.get("saved_pct", "")))}%)</div></div>'
                    if m.get("vision_label"):  # إضافة نص الدواء المستخرج بـ Vision
                        extra_blocks += f'<div class="box-vision"><strong>VISION EXTRACTED:</strong> {html.escape(str(m["vision_label"]))}</div>'

                    safe_ans = html.escape(str(msg["content"])).replace("\n", "<br/>")  # تعقيم الرد وتنسيق الأسطر
                    cache_txt = "HIT" if m.get("cache_hit") else "MISS"  # حالة الكاش
                    st.markdown(  # رسم الرد وشريط المؤشرات
                        f'<div class="cgpt-row-assistant"><div class="cgpt-avatar">✦</div><div class="cgpt-assistant-body">{extra_blocks}<div>{safe_ans}</div></div></div><div class="tag-row"><span class="eng-tag">LANG:{html.escape(str(m.get("lang", "-")))}</span><span class="eng-tag">DIALECT:{html.escape(str(m.get("dialect", "-")))}</span><span class="eng-tag">LATENCY:{html.escape(str(m.get("latency_ms", "-")))}ms</span><span class="eng-tag">CACHE:{cache_txt}</span></div>',
                        unsafe_allow_html=True,
                    )
                    if m.get("sources"):  # عرض مصادر Qdrant المرجعية
                        with st.expander(f"{T['sources']} ({len(m['sources'])})"):  # قائمة المصادر المنسدلة
                            for s in m["sources"]:  # تكرار على المصادر
                                st.markdown(f'<div class="box-source"><strong>{html.escape(str(s.get("title", "Document")))}</strong> [{html.escape(str(s.get("score", "")))}]<br/>{html.escape(str(s.get("excerpt", ""))[:320])}</div>', unsafe_allow_html=True)  # بطاقة المصدر
        st.markdown("</div>", unsafe_allow_html=True)  # إغلاق غلاف الشات

    attached_photo = None  # الصورة المرفقة
    attached_file = None  # الملف المرفق (PDF / نصي)
    attach_banner_slot = st.empty()  # مكان إشعار جاهزية المرفق

    st.markdown('<div class="composer-ltr-anchor"></div>', unsafe_allow_html=True)  # إبقاء زر (+) يسار صندوق الكتابة دائماً
    col_plus, col_input = st.columns([0.8, 11.2], vertical_alignment="center")  # صف زر المرفقات وصندوق الإدخال
    with col_plus:  # زر (+)
        with st.popover("+", use_container_width=False):  # قائمة المرفقات المنبثقة
            st.markdown("**Attach to Message**")  # عنوان القائمة
            kind = st.radio("Attachment Type", ["photo", "file"], format_func=lambda x: "Photo" if x == "photo" else "File (PDF / Text)", horizontal=True, key=f"attach_kind_{st.session_state.attach_counter}")  # اختيار نوع المرفق
            if kind == "photo":  # رفع صورة دواء
                attached_photo = st.file_uploader("Select Photo (JPG / PNG / WebP)", type=["jpg", "jpeg", "png", "webp"], key=f"chat_photo_{st.session_state.attach_counter}")  # رافع الصور
            else:  # رفع ملف PDF أو نصي
                attached_file = st.file_uploader("Select File (PDF / TXT / MD / JSON / CSV)", type=["pdf", "txt", "md", "json", "csv"], key=f"chat_file_{st.session_state.attach_counter}")  # رافع الملفات شامل PDF

    with col_input:  # صندوق كتابة الرسالة
        prompt = st.chat_input(T["chat_input"])  # إدخال رسالة المستخدم

    if attached_photo is not None:  # إشعار جاهزية الصورة
        attach_banner_slot.markdown(f'<div class="attach-banner"><strong>Photo:</strong> {html.escape(attached_photo.name)} — Ready to analyze</div>', unsafe_allow_html=True)
    elif attached_file is not None:  # إشعار جاهزية الملف
        attach_banner_slot.markdown(f'<div class="attach-banner"><strong>File:</strong> {html.escape(attached_file.name)} — Ready to attach</div>', unsafe_allow_html=True)

    if prompt:  # تنفيذ الإرسال عند ضغط Enter
        extracted_text = ""  # النص المستخرج من الملف المرفق
        if attached_file is not None:  # استخراج نص الملف بما فيه PDF قبل الإرسال
            extracted_text, extract_err = _extract_attached_file_text(attached_file)  # فك النص بأمان
            if extract_err:  # إيقاف الإرسال مع تنبيه عند تعذر الاستخراج
                st.warning(extract_err)  # عرض السبب للمستخدم
                st.stop()  # منع إرسال بيانات تالفة

        display_user_text = f"[Photo: {attached_photo.name}] {prompt}" if attached_photo is not None else (f"[File: {attached_file.name}] {prompt}" if attached_file is not None else prompt)  # صياغة نص العرض
        st.session_state.chat_history.append({"role": "user", "content": display_user_text})  # حفظ رسالة المستخدم
        slot = st.empty()  # موضع مؤشر التحميل
        slot.markdown(SKELETON_HTML, unsafe_allow_html=True)  # عرض Skeleton Loader

        try:  # إرسال الطلب إلى FastAPI
            http = get_http_session()  # استخدام الجلسة المجمعة
            if attached_photo is not None:  # مسار Vision
                resp = http.post(f"{API_V1}/chat/vision", files={"image": (attached_photo.name, attached_photo.getvalue(), attached_photo.type or "image/jpeg")}, data={"message": prompt, "session_id": session_id, "channel": "streamlit", "user_phone": "", "category_filter": "", "force_dialect": ""}, timeout=90)  # تحليل صورة الدواء
            else:  # مسار الشات النصي
                final_message = f"{prompt}\n\n[Attached File: {attached_file.name}]\n{extracted_text}" if (attached_file is not None and extracted_text) else prompt  # دمج محتوى الملف بالسؤال
                resp = http.post(f"{API_V1}/chat", json={"session_id": session_id, "message": final_message, "channel": "streamlit", "user_phone": None, "category_filter": None, "force_dialect": None}, timeout=90)  # استدعاء محرك الـ RAG

            resp.raise_for_status()  # التحقق من نجاح HTTP
            data = resp.json()  # قراءة الرد
            slot.empty()  # إخفاء مؤشر التحميل
            st.session_state.chat_history.append({"role": "assistant", "content": data["answer"], "meta": {"lang": data.get("detected_language"), "dialect": data.get("detected_dialect"), "latency_ms": data.get("latency_ms"), "cache_hit": data.get("cache_hit"), "sources": data.get("sources", []), "vision_label": data.get("vision_extracted_label"), "image_opt": data.get("image_optimization")}})  # تسجيل رد المساعد
            st.session_state.mem_nonce += 1  # تحديث كاش تبويب الذاكرة
            if attached_photo is not None or attached_file is not None:  # تصفير المرفق بعد الإرسال
                st.session_state.attach_counter += 1  # توليد مفتاح رافع جديد
            st.rerun()  # تحديث الواجهة
        except Exception as exc:  # معالجة أخطاء الاتصال
            slot.empty()  # إخفاء مؤشر التحميل
            st.error(f"API Error: {exc}")  # عرض رسالة الخطأ

# --- التبويب 2: فهرسة الملفات في Qdrant ---
with tab_ingest:  # فتح تبويب الفهرسة
    with st.container(border=True):  # بطاقة بيضاء تغلف التبويب
        c1, c2 = st.columns([2, 1], gap="large")  # تقسيم رافع الملفات والإحصائيات
        with c1:  # عمود الرفع والفهرسة
            files = st.file_uploader(T["upload_files"], type=["pdf", "docx", "json", "csv", "md", "txt"], accept_multiple_files=True)  # رافع متعدد الصيغ مطابق للـ Backend
            start_indexing = st.button(T["btn_index_files"], type="primary", disabled=not files)  # زر بدء الفهرسة
            tqdm_slot = st.empty()  # موضع شريط التقدم الأخضر
            results_slot = st.container()  # حاوية نتائج كل ملف

            if start_indexing and files:  # بدء فهرسة الدفعة
                total_chunks = 0  # إجمالي القطع المفهرسة
                total_files = len(files)  # عدد الملفات
                t0 = time.perf_counter()  # وقت البداية
                http = get_http_session()  # الجلسة المجمعة
                tqdm_slot.markdown(_render_tqdm_html(0, total_files, 0.0, completed=False), unsafe_allow_html=True)  # عرض 0%

                for idx, f in enumerate(files, start=1):  # فهرسة كل ملف بالترتيب
                    try:  # إرسال الملف مع MIME Type وهيدر الإدارة
                        r = http.post(f"{API_V1}/ingest/file", headers=_admin_headers(), files={"file": (f.name, f.getvalue(), f.type or "application/octet-stream")}, data={"category": "general", "language": "bilingual"}, timeout=180)  # طلب فهرسة الملف
                        if r.ok:  # عند النجاح
                            cnt = int(r.json().get("chunks_indexed", 0))  # عدد القطع المفهرسة
                            total_chunks += cnt  # التجميع
                            with results_slot:  # عرض بطاقة النجاح
                                st.markdown(f'<div class="indexed-blue">{html.escape(f.name)}: {cnt} chunks indexed</div>', unsafe_allow_html=True)
                        else:  # عرض سبب الرفض من السيرفر
                            with results_slot:
                                st.error(f"{f.name} (HTTP {r.status_code}): {r.text}")
                    except Exception as exc:  # معالجة خطأ الشبكة
                        with results_slot:
                            st.error(f"{f.name}: {exc}")

                    tqdm_slot.markdown(_render_tqdm_html(idx, total_files, time.perf_counter() - t0, completed=(idx == total_files)), unsafe_allow_html=True)  # تحديث شريط التقدم

                st.session_state.stats = get_stats()  # تحديث إحصائيات Qdrant
                st.info(f"Batch complete: {total_chunks} total chunks indexed.")  # ملخص الدفعة

        with c2:  # عمود إحصائيات Qdrant
            st.subheader(T["stats_head"])  # العنوان
            b_stat, b_rst = st.columns(2)  # زرا التحديث وإعادة التهيئة
            with b_stat:
                if st.button(T["btn_stats"], use_container_width=True):  # تحديث الإحصائيات
                    st.session_state.stats = get_stats()
            with b_rst:
                if st.button(T["btn_reset"], use_container_width=True):  # إعادة تهيئة Qdrant
                    confirm_reset_qdrant_dialog()
            st.json(st.session_state.stats)  # عرض JSON الإحصائيات

# --- التبويب 3: سجل الذاكرة والتحليلات ---
with tab_memory:  # فتح تبويب الذاكرة
    with st.container(border=True):  # بطاقة بيضاء تغلف سجل الذاكرة
        st.markdown(f'<div class="mem-header"><div><h3>{html.escape(T["mem_title"])}</h3><p>{html.escape(T["mem_subtitle"])}</p></div><span class="mem-session-chip">SESSION · {html.escape(session_id)}</span></div>', unsafe_allow_html=True)  # ترويسة التبويب

        mem_data, pg_data, api_ok = fetch_memory_snapshot(session_id, st.session_state.mem_page, st.session_state.mem_nonce)  # جلب لقطة الذاكرة المخبأة مؤقتاً
        total_pages = max(1, int(pg_data.get("total_pages", 1))) if api_ok else 1  # إجمالي الصفحات بحد أدنى 1
        if st.session_state.mem_page > total_pages:  # منع تجاوز آخر صفحة
            st.session_state.mem_page = total_pages

        n1, n2, n3 = st.columns([1, 2, 1])  # أزرار التنقل والتحديث
        with n1:
            if st.button(T["mem_prev"], disabled=(st.session_state.mem_page <= 1), use_container_width=True):  # الصفحة السابقة
                st.session_state.mem_page -= 1
                st.rerun()
        with n2:
            if st.button(T["mem_load"], use_container_width=True):  # فرض التحديث الفوري
                st.session_state.mem_nonce += 1
                st.rerun()
        with n3:
            if st.button(T["mem_next"], disabled=(st.session_state.mem_page >= total_pages), use_container_width=True):  # الصفحة التالية
                st.session_state.mem_page += 1
                st.rerun()

        items = pg_data.get("items", []) if api_ok else st.session_state.chat_history[-10:]  # قائمة الرسائل
        total_rows = pg_data.get("total", len(st.session_state.chat_history)) if api_ok else len(st.session_state.chat_history)  # إجمالي الرسائل
        curr_page = pg_data.get("page", st.session_state.mem_page) if api_ok else st.session_state.mem_page  # الصفحة الحالية
        det_lang = mem_data.get("preferred_language") or st.session_state.lang  # اللغة المكتشفة
        det_dialect = mem_data.get("preferred_dialect") or "auto"  # اللهجة النشطة

        st.markdown(  # عرض شبكة مؤشرات الأداء الأربعة
            f'<div class="kpi-grid"><div class="kpi-card"><div class="kpi-label">{html.escape(T["k_total"])}</div><div class="kpi-value">{html.escape(str(total_rows))}</div></div><div class="kpi-card"><div class="kpi-label">{html.escape(T["k_page"])}</div><div class="kpi-value">{html.escape(str(curr_page))} / {html.escape(str(total_pages))}</div></div><div class="kpi-card"><div class="kpi-label">{html.escape(T["k_lang"])}</div><div class="kpi-value">{html.escape(str(det_lang))}</div></div><div class="kpi-card"><div class="kpi-label">{html.escape(T["k_dialect"])}</div><div class="kpi-value">{html.escape(str(det_dialect))}</div></div></div>',
            unsafe_allow_html=True,
        )
        summary_text = mem_data.get("rolling_summary") or T["no_summary"]  # الملخص المتدحرج من PostgreSQL L2
        st.markdown(f'<div class="box-summary"><strong>{html.escape(T["mem_summary"])}</strong><br/>{html.escape(str(summary_text))}</div>', unsafe_allow_html=True)  # بطاقة الملخص
        _render_recent_conversations(items, T["recent_10_title"], T["no_recent"])  # رسم الخط الزمني لآخر 10 محادثات
        if items:  # عرض JSON الخام عند وجود بيانات
            with st.expander(T["raw_json"]):
                st.json(items)