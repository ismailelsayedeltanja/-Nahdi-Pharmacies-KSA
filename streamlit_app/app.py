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
if "chat_history" not in st.session_state:  # ت