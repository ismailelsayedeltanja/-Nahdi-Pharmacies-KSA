from __future__ import annotations  # تفعيل التقييم المؤجل للأنواع للتوافق مع بايثون 3.11+

import html  # تعقيم جميع النصوص قبل عرضها داخل HTML لمنع ثغرات XSS بالكامل
import io  # تحويل بايتات ملف PDF المرفق في الشات إلى مجرى ذاكرة للقراءة الآمنة
import json  # فك سطور NDJSON القادمة لحظياً من مسار البث الحقيقي /ingest/file/stream
import os  # قراءة متغيرات البيئة (رابط الـ API ومفتاح الإدارة)
import time  # قياس الزمن الفعلي عند استخدام المسار الاحتياطي
from uuid import uuid4  # توليد معرف جلسة فريد للربط مع ذاكرة Redis وPostgreSQL

import requests  # إرسال طلبات HTTP واستقبال البث اللحظي (stream=True) من FastAPI
import streamlit as st  # بناء الواجهة البسيطة السلسة
from requests.adapters import HTTPAdapter  # تجميع اتصالات TCP (Connection Pooling) لتسريع الردود
from urllib3.util.retry import Retry  # إعادة المحاولة التلقائية عند أخطاء الشبكة المؤقتة

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")  # رابط خادم FastAPI الأساسي
API_V1 = f"{API_BASE_URL}/api/v1"  # مسار الإصدار الأول لجميع نقاط النهاية
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "").strip()  # مفتاح حماية الفهرسة والإدارة (يُرسل تلقائياً إن وُجد)
MAX_CHAT_ATTACHMENT_CHARS = 6000  # سقف النص المستخرج من مرفق داخل الشات لحماية سياق الـ LLM

st.set_page_config(  # إعداد صفحة المتصفح بهوية هادئة ومريحة للعين
    page_title="Nahdi AI Assistant",  # عنوان التبويب
    page_icon="✚",  # أيقونة طبية بسيطة
    layout="wide",  # استخدام المساحة العرضية بمرونة
    initial_sidebar_state="expanded",  # إظهار الشريط الجانبي لرفع ملفات Vector Store مباشرة
)

TEXT = {  # نصوص الواجهة المختصرة باللغتين العربية والإنجليزية
    "ar": {  # الواجهة العربية (RTL)
        "dir": "rtl",  # اتجاه من اليمين لليسار
        "align": "right",  # محاذاة لليمين
        "title": "مساعد النهدي الذكي",  # العنوان الرئيسي
        "subtitle": "محادثة دوائية ذكية مدعومة بقاعدة معرفة Qdrant",  # وصف مختصر هادئ
        "lang_btn": "EN",  # زر التبديل للإنجليزية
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
        "stage_parsing": "جاري قراءة الملف واستخراج النص...",  # وصف مرحلة التحليل
        "stage_chunked": "تم التقطيع، جاري بدء الـ Embedding...",  # وصف نهاية التقطيع
        "stage_embedding": "جاري توليد الـ Embeddings وفهرسة Qdrant...",  # وصف مرحلة الـ Embedding الحقيقية
        "stage_done": "اكتملت الفهرسة بنجاح 100%",  # وصف الاكتمال
    },
    "en": {  # الواجهة الإنجليزية (LTR)
        "dir": "ltr",  # اتجاه من اليسار لليمين
        "align": "left",  # محاذاة لليسار
        "title": "Nahdi AI Assistant",  # العنوان الرئيسي
        "subtitle": "Smart pharmacy assistant powered by Qdrant Vector Store",  # وصف مختصر
        "lang_btn": "العربية",  # زر التبديل للعربية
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
        "stage_parsing": "Reading file & extracting text...",  # مرحلة القراءة
        "stage_chunked": "Chunking complete, starting embeddings...",  # مرحلة التقطيع
        "stage_embedding": "Generating embeddings & indexing in Qdrant...",  # مرحلة الـ Embedding
        "stage_done": "Indexing complete 100%",  # مرحلة الاكتمال
    },
}


@st.cache_resource(show_spinner=False)  # مشاركة جلسة HTTP واحدة على مستوى التطبيق لتقليل زمن الاستجابة
def get_http_session() -> requests.Session:  # إنشاء جلسة requests مع Connection Pooling وRetry تلقائي
    session = requests.Session()  # إنشاء الجلسة
    retry = Retry(total=2, backoff_factor=0.3, status_forcelist=[502, 503, 504], allowed_methods=["GET"])  # إعادة محاولة آمنة لـ GET
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=retry)  # ضبط تجمع الاتصالات
    session.mount("http://", adapter)  # تفعيل المحول على HTTP
    session.mount("https://", adapter)  # تفعيل المحول على HTTPS
    return session  # إرجاع الجلسة الجاهزة


def _admin_headers() -> dict[str, str]:  # تجهيز هيدر الحماية لمسارات الفهرسة عند تفعيله
    return {"X-API-Key": ADMIN_API_KEY} if ADMIN_API_KEY else {}  # تمرير X-API-Key تلقائياً


def _safe_data_uri(uri: str | None) -> str | None:  # التحقق من أمان رابط الصورة المصغرة لمنع XSS
    if isinstance(uri, str) and uri.startswith("data:image/"):  # السماح بالصور فقط
        return html.escape(uri, quote=True)  # تعقيم الرابط
    return None  # تجاهل أي قيمة غير صالحة


def _fetch_status() -> tuple[bool, int]:  # جلب حالة جاهزية النظام وعدد المتجهات الحالية في Qdrant
    http = get_http_session()  # استخدام الجلسة المجمعة
    is_online = False  # مؤشر اتصال الخدمات
    points = 0  # عدد المتجهات المفهرسة
    try:  # فحص جاهزية الـ API وقواعد البيانات
        r_health = http.get(f"{API_V1}/health/ready", timeout=4)  # طلب الجاهزية
        is_online = r_health.ok and (r_health.json().get("status") == "ready")  # التحقق من حالة ready
    except Exception:  # في حال توقف الخادم
        is_online = False  # تعيين الحالة غير متصل
    try:  # جلب عدد النقاط المفهرسة في Qdrant
        r_stats = http.get(f"{API_V1}/ingest/stats", timeout=4)  # طلب الإحصائيات
        if r_stats.ok:  # قراءة العدد عند النجاح
            points = int(r_stats.json().get("points_count", 0))  # تحويل العدد لرقم صحيح
    except Exception:  # تجاهل الفشل المؤقت
        points = 0  # قيمة افتراضية آمنة
    return is_online, points  # إرجاع الحالة وعدد المتجهات


def _extract_chat_file_text(uploaded_file) -> tuple[str, str | None]:  # استخراج نص ملف مرفق في الشات بما فيه PDF
    name = (uploaded_file.name or "file.txt").strip()  # اسم الملف
    raw = uploaded_file.getvalue()  # محتوى الملف بالبايت
    if name.lower().endswith(".pdf"):  # استخراج نص PDF لمنع إرسال بايتات ثنائية للـ LLM
        try:  # المحاولة الأولى عبر PyMuPDF (الأدق للعربية)
            import fitz  # استيراد ديناميكي

            doc = fitz.open(stream=raw, filetype="pdf")  # فتح الـ PDF من الذاكرة
            text = "\n\n".join(page.get_text("text") for page in doc).strip()  # استخراج جميع الصفحات
            doc.close()  # إغلاق المستند فوراً
            return (text[:MAX_CHAT_ATTACHMENT_CHARS], None) if text else ("", "PDF contains no extractable text.")
        except ImportError:  # الانتقال للبديل pypdf عند غياب PyMuPDF
            pass
        try:  # المحاولة البديلة عبر pypdf
            from pypdf import PdfReader  # استيراد ديناميكي

            reader = PdfReader(io.BytesIO(raw))  # فتح الـ PDF من مجرى الذاكرة
            text = "\n\n".join((p.extract_text() or "") for p in reader.pages).strip()  # استخراج النص
            return (text[:MAX_CHAT_ATTACHMENT_CHARS], None) if text else ("", "PDF contains no extractable text.")
        except Exception as exc:  # رسالة واضحة عند تعذر القراءة
            return "", f"Upload PDF in the Vector Store sidebar for full indexing ({exc})."
    return raw.decode("utf-8", errors="replace").strip()[:MAX_CHAT_ATTACHMENT_CHARS], None  # قراءة الملفات النصية بأمان


def _render_progress_card(  # دالة رسم بطاقة التقدم الحقيقي (0% -> 100%) بتصميم هادئ وواضح
    filename: str,  # اسم الملف الجاري فهرسته
    stage_text: str,  # وصف المرحلة الحقيقية الحالية
    percent: int,  # النسبة المئوية الحقيقية من 0 إلى 100
    processed: int,  # عدد الـ Chunks التي اكتمل الـ Embedding لها فعلياً
    total: int,  # إجمالي الـ Chunks في الملف
    elapsed_sec: float,  # الزمن المنقضي الفعلي بالثواني
    file_pos: str,  # ترتيب الملف في الدفعة (مثل 1 / 3)
) -> str:  # إرجاع كود HTML جاهز للعرض اللحظي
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


def _ingest_file_with_real_progress(  # دالة ترسل الملف لمسار البث الحقيقي وتحدّث الشريط لحظياً مع كل دفعة Embedding
    uploaded_file,  # كائن الملف المرفوع من Streamlit
    progress_slot,  # عنصر st.empty لتحديث شريط التقدم لحظياً
    t_dict: dict[str, str],  # قاموس النصوص للغة الحالية
    file_pos: str,  # ترتيب الملف في الدفعة
) -> tuple[bool, int, str]:  # ترجع (نجاح، عدد المتجهات المفهرسة، رسالة خطأ إن وجدت)
    http = get_http_session()  # استخدام الجلسة المجمعة
    filename = uploaded_file.name  # اسم الملف
    payload_files = {"file": (filename, uploaded_file.getvalue(), uploaded_file.type or "application/octet-stream")}  # بيانات الملف ونوع MIME
    payload_data = {"category": "general", "language": "bilingual"}  # حقول الفهرسة الافتراضية
    t0 = time.perf_counter()  # تسجيل وقت البداية

    progress_slot.markdown(  # عرض بداية الرفع الحقيقي (5%)
        _render_progress_card(filename, t_dict["stage_parsing"], 5, 0, 0, 0.0, file_pos),
        unsafe_allow_html=True,
    )

    try:  # الاتصال بمسار البث الحقيقي /ingest/file/stream مع stream=True
        with http.post(
            f"{API_V1}/ingest/file/stream",  # مسار بث تقدم الـ Embedding الحقيقي
            headers=_admin_headers(),  # تمرير X-API-Key عند تفعيله
            files=payload_files,  # تمرير الملف
            data=payload_data,  # تمرير التصنيف واللغة
            stream=True,  # تفعيل القراءة المتدفقة سطراً بسطر بدون انتظار نهاية الطلب
            timeout=(15, 300),  # مهلة 15 ثانية للاتصال و5 دقائق للملفات الضخمة
        ) as resp:  # ضمان إغلاق اتصال البث فور الانتهاء
            if resp.status_code == 404:  # مسار احتياطي تلقائي لو لم يُعاد بناء الـ API بعد بالتحديث الجديد
                fb = http.post(f"{API_V1}/ingest/file", headers=_admin_headers(), files=payload_files, data=payload_data, timeout=180)
                if fb.ok:  # في حال نجاح المسار التقليدي
                    cnt = int(fb.json().get("chunks_indexed", 0))  # عدد القطع المفهرسة
                    progress_slot.markdown(_render_progress_card(filename, t_dict["stage_done"], 100, cnt, cnt, time.perf_counter() - t0, file_pos), unsafe_allow_html=True)
                    return True, cnt, ""  # نجاح عبر المسار الاحتياطي
                return False, 0, f"HTTP {fb.status_code}: {fb.text}"  # إرجاع سبب الفشل

            if not resp.ok:  # في حال رفض الملف مبكراً (400 / 413 / 415 / 401)
                return False, 0, f"HTTP {resp.status_code}: {resp.text}"  # إرجاع رسالة الخطأ من السيرفر

            final_indexed = 0  # حفظ العدد النهائي للمتجهات المفهرسة
            for raw_line in resp.iter_lines(decode_unicode=True):  # قراءة كل حدث تقدم حقيقي فور وصوله من FastAPI
                if not raw_line:  # تجاهل السطور الفارغة
                    continue
                ev = json.loads(raw_line)  # تحليل حدث JSON اللحظي
                stage = str(ev.get("stage", "embedding"))  # اسم المرحلة الحقيقية
                if stage == "error":  # إيقاف وإرجاع الخطأ عند فشل التحليل أو Qdrant
                    return False, 0, str(ev.get("detail", "Unknown ingestion error"))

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
            return True, final_indexed, ""  # تأكيد اكتمال الفهرسة بنسبة 100%
    except Exception as exc:  # التقاط أي خطأ شبكي أثناء البث
        return False, 0, str(exc)  # إرجاع سبب الفشل


# --- تهيئة حالة الجلسة ---
if "lang" not in st.session_state:  # اللغة الافتراضية
    st.session_state.lang = "ar"  # البدء بالعربية
if "session_id" not in st.session_state:  # معرف جلسة فريد للذاكرة
    st.session_state.session_id = f"nahdi-{uuid4().hex[:8]}"
if "chat_history" not in st.session_state:  # سجل المحادثة المعروض
    st.session_state.chat_history = []
if "attach_key" not in st.session_state:  # عداد لتصفير مرفقات الشات بعد الإرسال
    st.session_state.attach_key = 0
if "sys_online" not in st.session_state or "vec_count" not in st.session_state:  # جلب الحالة الأولية مرة واحدة
    st.session_state.sys_online, st.session_state.vec_count = _fetch_status()

T = TEXT[st.session_state.lang]  # القاموس النشط
is_rtl = st.session_state.lang == "ar"  # اتجاه الصفحة
user_align = "flex-start" if is_rtl else "flex-end"  # محاذاة فقاعة المستخدم

# --- تصميم هادئ ومريح للعين (Soft Sage & Warm Alabaster) ---
st.markdown(  # ورقة أنماط خفيفة ونظيفة بدون تعقيد بصري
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

    .chat-box {{ max-width: 820px; margin: 0 auto; }}
    .welcome-card {{
        text-align: center; padding: 56px 20px; background: #FFFFFF;
        border: 1px solid #E2E8F0; border-radius: 20px; margin: 12px 0 20px 0;
    }}
    .welcome-icon {{
        width: 48px; height: 48px; border-radius: 14px; background: #0D7A6F; color: #FFFFFF;
        display: inline-flex; align-items: center; justify-content: center; font-size: 1.35rem; margin-bottom: 12px;
    }}
    .welcome-card h3 {{ margin: 0 0 6px 0; font-size: 1.32rem; color: #0F172A; }}
    .welcome-card p {{ margin: 0; font-size: 0.9rem; color: #64748B; }}

    .row-user {{ display: flex; justify-content: {user_align}; margin: 12px 0; }}
    .bubble-user {{
        background: #E6F4F1; color: #0F172A; border: 1px solid #C5E6DF;
        padding: 11px 16px; border-radius: 18px; max-width: 78%; line-height: 1.65;
        font-size: 0.95rem; white-space: pre-wrap; word-break: break-word;
    }}
    .row-ai {{
        display: flex; align-items: flex-start; gap: 12px; margin: 14px 0 6px 0;
        background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 18px; padding: 14px 18px;
    }}
    .ai-av {{
        width: 30px; height: 30px; border-radius: 9px; background: #0D7A6F; color: #FFFFFF;
        display: flex; align-items: center; justify-content: center; font-size: 0.85rem; flex-shrink: 0; margin-top: 2px;
    }}
    .ai-body {{ flex: 1; color: #1E293B; font-size: 0.95rem; line-height: 1.75; word-break: break-word; }}
    .meta-line {{
        display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; padding-top: 8px; border-top: 1px solid #F1F5F9;
    }}
    .meta-chip {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.7rem; color: #475569;
        background: #F8FAFC; border: 1px solid #E2E8F0; padding: 2px 8px; border-radius: 999px; direction: ltr;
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
)

# --- الشريط الجانبي: رفع ملفات Vector Store بشريط تقدم Embedding حقيقي ---
with st.sidebar:  # حاوية الشريط الجانبي المخصصة لقاعدة المعرفة والتحكم السريع
    s_col1, s_col2 = st.columns([3, 1.3], vertical_alignment="center")  # صف الحالة وزر تبديل اللغة
    with s_col1:  # عرض مؤشر اتصال الخدمات وعدد المتجهات
        p_cls = "pill-ok" if st.session_state.sys_online else "pill-err"  # لون الشارة
        d_cls = "dot-ok" if st.session_state.sys_online else "dot-err"  # لون النقطة
        s_txt = T["online"] if st.session_state.sys_online else T["offline"]  # نص الحالة
        st.markdown(f'<div class="status-pill {p_cls}"><span class="dot {d_cls}"></span>{html.escape(s_txt)}</div>', unsafe_allow_html=True)
    with s_col2:  # زر تبديل اللغة المختصر
        if st.button(T["lang_btn"], use_container_width=True):  # عكس اللغة عند الضغط
            st.session_state.lang = "en" if st.session_state.lang == "ar" else "ar"
            st.rerun()

    st.caption(f"{T['vectors']}: **{st.session_state.vec_count}**")  # عرض إجمالي المتجهات المخزنة في Qdrant
    st.divider()  # فاصل نظيف

    st.subheader(T["kb_title"])  # عنوان قسم رفع ملفات الـ Vector Store
    kb_files = st.file_uploader(  # رافع الملفات بجميع الصيغ المدعومة في Qdrant
        T["kb_hint"],  # النص التوضيحي
        type=["pdf", "docx", "json", "csv", "md", "txt"],  # الامتدادات المدعومة
        accept_multiple_files=True,  # السماح برفع ملف واحد أو عدة ملفات
    )
    run_ingest = st.button(T["btn_upload"], type="primary", use_container_width=True, disabled=not kb_files)  # زر بدء الفهرسة الحقيقية
    live_prog_slot = st.empty()  # موضع شريط التقدم الحقيقي الذي يتحدث لحظياً من 0% حتى 100%
    done_list_slot = st.container()  # قائمة بنتائج الملفات المكتملة

    if run_ingest and kb_files:  # تشغيل مسار الفهرسة المتدفق لكل ملف مرفوع
        total_indexed = 0  # إجمالي المتجهات المضافة في هذه الدفعة
        total_files = len(kb_files)  # عدد الملفات المختارة
        for idx, up_file in enumerate(kb_files, start=1):  # معالجة كل ملف ببث تقدم حقيقي
            ok, cnt, err = _ingest_file_with_real_progress(up_file, live_prog_slot, T, f"{idx}/{total_files}")  # تنفيذ البث الحقيقي
            if ok:  # عند اكتمال الملف 100%
                total_indexed += cnt  # تجميع عدد المتجهات
                with done_list_slot:  # عرض سطر النجاح الأخضر للملف
                    st.markdown(f'<div class="done-item">✓ {html.escape(up_file.name)} — {cnt} vectors</div>', unsafe_allow_html=True)
            else:  # عرض سبب الخطأ الحقيقي عند فشل ملف
                with done_list_slot:
                    st.error(f"{up_file.name}: {err}")
        st.session_state.sys_online, st.session_state.vec_count = _fetch_status()  # تحديث عداد المتجهات بعد الفهرسة
        st.success(f"100% — {total_indexed} vectors indexed")  # إشعار نهائي بالاكتمال

    st.divider()  # فاصل قبل أزرار التنظيف
    if st.button(T["new_chat"], use_container_width=True):  # بدء محادثة جديدة ومسح ذاكرة الجلسة الحالية
        try:  # محاولة مسح ذاكرة الجلسة من Redis وPostgreSQL
            get_http_session().delete(f"{API_V1}/memory/{st.session_state.session_id}", timeout=8)
        except Exception:  # المتابعة حتى لو كان الخادم متوقفاً
            pass
        st.session_state.chat_history = []  # تصفير رسائل الواجهة
        st.session_state.session_id = f"nahdi-{uuid4().hex[:8]}"  # توليد جلسة جديدة نظيفة
        st.rerun()  # تحديث الشاشة

    with st.popover(T["reset_kb"], use_container_width=True):  # زر إعادة تهيئة Qdrant محمي بتأكيد مزدوج
        if st.button(T["confirm_reset"], type="primary", use_container_width=True):  # تأكيد المسح الشامل
            try:  # إرسال طلب DELETE مع هيدر الإدارة
                r_del = get_http_session().delete(f"{API_V1}/ingest/collection", headers=_admin_headers(), timeout=20)
                r_del.raise_for_status()  # التحقق من نجاح المسح
                st.session_state.sys_online, st.session_state.vec_count = _fetch_status()  # تحديث العداد لـ 0
                st.rerun()  # تحديث الواجهة
            except Exception as exc:  # عرض الخطأ إن حدث
                st.error(str(exc))

# --- المساحة الرئيسية: الشات بوت البسيط السلس ---
st.markdown(  # شريط علوي مختصر وهادئ
    f'<div class="top-bar"><div><h2>{html.escape(T["title"])}</h2><p>{html.escape(T["subtitle"])}</p></div><div class="status-pill pill-ok">{html.escape(T["vectors"])}: {st.session_state.vec_count}</div></div>',
    unsafe_allow_html=True,
)

st.markdown('<div class="chat-box">', unsafe_allow_html=True)  # توسيط المحادثة بعرض مريح للقراءة
if not st.session_state.chat_history:  # عرض شاشة الترحيب الهادئة عند بدء جلسة فارغة
    st.markdown(
        f'<div class="welcome-card"><div class="welcome-icon">✦</div><h3>{html.escape(T["welcome_title"])}</h3><p>{html.escape(T["welcome_sub"])}</p></div>',
        unsafe_allow_html=True,
    )
else:  # عرض سجل المحادثة بتصميم نظيف وسلس
    for msg in st.session_state.chat_history:  # التكرار على جميع الرسائل
        if msg["role"] == "user":  # فقاعة المستخدم
            st.markdown(f'<div class="row-user"><div class="bubble-user">{html.escape(str(msg["content"]))}</div></div>', unsafe_allow_html=True)
        else:  # بطاقة رد المساعد الذكي
            m = msg.get("meta") or {}  # البيانات الوصفية للرد
            img_opt = m.get("image_opt")  # الصورة المصغرة في حالة Vision
            thumb_html = ""  # HTML الصورة المصغرة إن وجدت
            safe_uri = _safe_data_uri(img_opt.get("thumbnail_data_uri")) if isinstance(img_opt, dict) else None  # التحقق الأمني
            if safe_uri:  # عرض الصورة المصغرة المعقمة
                thumb_html = f'<img class="med-thumb" src="{safe_uri}" alt="Medication" />'
            ans_html = html.escape(str(msg["content"])).replace("\n", "<br/>")  # تعقيم الرد وتنسيق الأسطر
            lat = html.escape(str(m.get("latency_ms", "-")))  # زمن الاستجابة
            dial = html.escape(str(m.get("dialect", "-")))  # اللهجة المكتشفة
            cache_tag = "CACHE" if m.get("cache_hit") else "RAG"  # مصدر الإجابة
            st.markdown(  # رسم بطاقة الرد مع شريط قياس مختصر
                f'<div class="row-ai"><div class="ai-av">✦</div><div class="ai-body">{thumb_html}<div>{ans_html}</div><div class="meta-line"><span class="meta-chip">{dial}</span><span class="meta-chip">{lat}ms</span><span class="meta-chip">{cache_tag}</span></div></div></div>',
                unsafe_allow_html=True,
            )
            if m.get("sources"):  # عرض المصادر المرجعية من Qdrant داخل قائمة منسدلة خفيفة
                with st.expander(f"{T['sources']} ({len(m['sources'])})"):
                    for src in m["sources"]:  # عرض كل مصدر مسترجع
                        st.markdown(
                            f'<div class="src-card"><strong>{html.escape(str(src.get("title", "Document")))}</strong> [{html.escape(str(src.get("score", "")))}]<br/>{html.escape(str(src.get("excerpt", ""))[:260])}</div>',
                            unsafe_allow_html=True,
                        )
st.markdown("</div>", unsafe_allow_html=True)  # إغلاق حاوية الشات

# --- شريط الإدخال السلس مع زر مرفقات (+) اختياري ---
attached_photo = None  # صورة دواء اختيارية لـ Vision
attached_doc = None  # مستند اختياري مرفق بالسؤال
st.markdown('<div class="composer-anchor"></div>', unsafe_allow_html=True)  # تثبيت زر (+) يسار صندوق الكتابة
c_plus, c_inp = st.columns([0.7, 11.3], vertical_alignment="center")  # صف الإدخال
with c_plus:  # قائمة المرفقات البسيطة
    with st.popover("+", use_container_width=False):  # نافذة منبثقة خفيفة
        att_type = st.radio("Attach", ["photo", "file"], format_func=lambda x: "Photo" if x == "photo" else "PDF / Text", horizontal=True, key=f"t_{st.session_state.attach_key}")
        if att_type == "photo":  # رفع صورة دواء
            attached_photo = st.file_uploader("Photo", type=["jpg", "jpeg", "png", "webp"], key=f"p_{st.session_state.attach_key}")
        else:  # رفع ملف PDF أو نصي داخل الشات
            attached_doc = st.file_uploader("File", type=["pdf", "txt", "md", "json", "csv"], key=f"f_{st.session_state.attach_key}")

with c_inp:  # صندوق كتابة الرسالة
    prompt = st.chat_input(T["chat_placeholder"])  # إدخال السؤال

if attached_photo is not None:  # إشعار بسيط بجاهزية الصورة
    st.caption(f"📎 Photo ready: {attached_photo.name}")
elif attached_doc is not None:  # إشعار بسيط بجاهزية الملف
    st.caption(f"📎 File ready: {attached_doc.name}")

if prompt:  # معالجة إرسال السؤال للخادم
    doc_text = ""  # النص المستخرج من المرفق إن وجد
    if attached_doc is not None:  # استخراج النص بأمان قبل الإرسال
        doc_text, doc_err = _extract_chat_file_text(attached_doc)
        if doc_err:  # تنبيه واضح عند تعذر القراءة
            st.warning(doc_err)
            st.stop()

    shown_msg = f"[{attached_photo.name}] {prompt}" if attached_photo else (f"[{attached_doc.name}] {prompt}" if attached_doc else prompt)  # نص العرض
    st.session_state.chat_history.append({"role": "user", "content": shown_msg})  # إضافة رسالة المستخدم للسجل

    with st.spinner("..."):  # مؤشر انتظار خفيف وسلس أثناء استدعاء الـ RAG
        try:  # إرسال الطلب للـ API عبر الجلسة المجمعة
            http = get_http_session()  # الجلسة المشتركة
            if attached_photo is not None:  # مسار تحليل صور الأدوية (/chat/vision)
                resp = http.post(
                    f"{API_V1}/chat/vision",
                    files={"image": (attached_photo.name, attached_photo.getvalue(), attached_photo.type or "image/jpeg")},
                    data={"message": prompt, "session_id": st.session_state.session_id, "channel": "streamlit", "user_phone": "", "category_filter": "", "force_dialect": ""},
                    timeout=90,
                )
            else:  # مسار الشات النصي (/chat)
                full_msg = f"{prompt}\n\n[File: {attached_doc.name}]\n{doc_text}" if (attached_doc and doc_text) else prompt
                resp = http.post(
                    f"{API_V1}/chat",
                    json={"session_id": st.session_state.session_id, "message": full_msg, "channel": "streamlit", "user_phone": None, "category_filter": None, "force_dialect": None},
                    timeout=90,
                )
            resp.raise_for_status()  # التحقق من نجاح الطلب
            data = resp.json()  # تحليل الرد
            st.session_state.chat_history.append({  # حفظ رد المساعد وبياناته الوصفية
                "role": "assistant",
                "content": data["answer"],
                "meta": {
                    "dialect": data.get("detected_dialect"),
                    "latency_ms": data.get("latency_ms"),
                    "cache_hit": data.get("cache_hit"),
                    "sources": data.get("sources", []),
                    "image_opt": data.get("image_optimization"),
                },
            })
            if attached_photo is not None or attached_doc is not None:  # تصفير المرفق بعد الإرسال
                st.session_state.attach_key += 1
            st.rerun()  # تحديث الشات فوراً
        except Exception as exc:  # عرض الخطأ بوضوح بدون انهيار التطبيق
            st.error(f"API Error: {exc}")