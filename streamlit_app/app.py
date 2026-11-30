"""Nahdi Pharmacies Enterprise Advanced RAG Platform — Professional Streamlit Console.

Features:
- Zero-emoji corporate blue design system with smooth CSS animations & micro-interactions
- Full Bilingual UI (Arabic RTL / English LTR) with instant switching
- Personalized welcome banner for Eng. Ismail
- Interactive (!) info tooltips beside every critical control and button
- Multi-file PDF/DOCX/JSON/CSV batch ingestion + direct text indexing
- Live KPI bar, quick dialect test presets, chat transcript export, and memory inspector
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from uuid import uuid4

import requests
import streamlit as st

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")
API_V1 = f"{API_BASE_URL}/api/v1"

st.set_page_config(
    page_title="Nahdi AI Platform | Enterprise RAG Console",
    page_icon=None,
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Bilingual Translation Dictionary (Arabic / English) — Zero Emojis
# ---------------------------------------------------------------------------
TRANSLATIONS: dict[str, dict[str, str]] = {
    "ar": {
        "dir": "rtl",
        "align": "right",
        "brand_title": "منصة صيدليات النهدي للذكاء الاصطناعي",
        "brand_sub": "نظام Advanced RAG الإنتاجي | بحث هجين Qdrant RRF • Groq LLM • ذاكرة متدرجة Redis و PostgreSQL • تكامل واتساب 01024438012",
        "welcome_title": "أهلاً يا بشمهندس إسماعيل، اشرب القهوة علشان تبدع اليوم",
        "welcome_sub": "جميع خدمات المنصة جاهزة لإدارة قاعدة المعرفة، اختبار اللهجات السعودية والمصرية، ومراقبة الذاكرة المتدرجة.",
        "lang_label": "لغة الواجهة",
        "lang_help": "التبديل الفوري بين الواجهة العربية (RTL) والإنجليزية (LTR).",
        "mode_label": "وضع العرض",
        "mode_admin": "لوحة التحكم الكاملة (Admin)",
        "mode_client": "معاينة شات العميل فقط",
        "mode_help": "التبديل بين لوحة المطور الكاملة أو شاشة المحادثة النظيفة الخاصة بالعملاء.",
        "session_label": "معرّف الجلسة (Session ID)",
        "session_help": "معرّف فريد يربط المحادثة بذاكرة Redis و PostgreSQL. غيّره لبدء جلسة مستقلة.",
        "phone_label": "محاكاة رقم هاتف العميل (اختياري)",
        "phone_placeholder": "+9665... أو 01024438012",
        "phone_help": "يُستخدم لاختبار ربط ملف العميل وتحديد اللهجة الافتراضية من بادئة الدولة.",
        "dialect_label": "وضع كشف اللهجة",
        "dialect_help": "تلقائي يكشف لهجة المرسل (سعودي / مصري / إنجليزي) تلقائياً، أو يمكنك تثبيت لهجة للاختبار.",
        "dialect_auto": "تلقائي حسب رسالة العميل",
        "dialect_saudi": "اللهجة السعودية",
        "dialect_egyptian": "اللهجة المصرية",
        "dialect_msa": "العربية الفصحى",
        "cat_label": "فلترة القسم المعرفي",
        "cat_help": "تضييق البحث داخل Qdrant لقسم محدد فقط (أو البحث في جميع الأقسام).",
        "btn_new_session": "بدء جلسة جديدة",
        "btn_new_session_help": "ينشئ Session ID جديداً ويمسح شاشة المحادثة الحالية دون حذف الجلسات السابقة.",
        "btn_clear_mem": "مسح ذاكرة الجلسة الحالية",
        "btn_clear_mem_help": "يحذف رسائل هذه الجلسة وملخصها نهائياً من Redis و PostgreSQL.",
        "btn_refresh_health": "تحديث حالة الخوادم",
        "btn_refresh_health_help": "يفحص اتصال FastAPI مع Qdrant و PostgreSQL و Redis مباشرة.",
        "sidebar_controls": "إعدادات التحكم والجلسة",
        "sidebar_health": "حالة البنية التحتية",
        "kpi_vectors": "المقاطع المفهرسة (Qdrant)",
        "kpi_turns": "رسائل الجلسة الحالية",
        "kpi_latency": "متوسط زمن الاستجابة",
        "kpi_status": "حالة المنظومة",
        "status_ready": "جاهز للعمل",
        "status_degraded": "جزئي / متوقف",
        "tab_chat": "المحادثة واختبار اللهجات",
        "tab_ingest": "إدارة المعرفة ورفع الملفات",
        "tab_memory": "فاحص الذاكرة المتدرجة",
        "tab_platform": "النظام وتكامل واتساب",
        "quick_tests_title": "اختبارات سريعة بضغطة واحدة",
        "quick_tests_help": "أزرار جاهزة لاختبار كشف اللهجة السعودية والمصرية والإنجليزية وحماية الطوارئ الطبية فوراً.",
        "preset_saudi": "اختبار اللهجة السعودية",
        "preset_egypt": "اختبار اللهجة المصرية",
        "preset_en": "اختبار الإنجليزية",
        "preset_emergency": "اختبار طوارئ طبية (997)",
        "chat_placeholder": "اكتب سؤالك هنا بالسعودي أو المصري أو الإنجليزي...",
        "spinner_chat": "جاري البحث الهجين في Qdrant وتوليد الرد الموثّق...",
        "sources_expander": "المصادر الموثّقة المسترجعة من قاعدة المعرفة",
        "btn_export_chat": "تصدير سجل المحادثة (JSON)",
        "btn_export_chat_help": "تحميل المحادثة الحالية مع تفاصيل اللهجة والمصادر وزمن الاستجابة كملف JSON.",
        "ingest_files_title": "رفع وفهرسة ملفات متعددة (PDF / DOCX / JSON / CSV)",
        "ingest_files_help": "يمكنك تحديد ملف واحد أو عدة ملفات معاً؛ يتم تقسيمها دلالياً وتوليد متجهات Dense و BM25 وحفظها في Qdrant.",
        "uploader_label": "اختر ملفاً أو أكثر للفهرسة",
        "ingest_cat": "القسم (Category)",
        "ingest_lang": "لغة المستند",
        "btn_index_files": "فهرسة الملفات في Qdrant",
        "btn_index_files_help": "يرسل الملفات المحددة إلى نقطة /api/v1/ingest/file ويضيفها إلى Qdrant دون حذف القديم.",
        "ingest_text_title": "إضافة نص معرفي سريع مباشرة",
        "ingest_text_help": "مفيد لإضافة عرض جديد، سياسة فرع، أو معلومة سريعة إلى Qdrant بدون إنشاء ملف PDF.",
        "text_title_label": "عنوان المعلومة",
        "text_body_label": "محتوى النص",
        "btn_index_text": "حفظ وفهرسة النص",
        "btn_index_text_help": "يقسّم النص المدخل ويفهرسه فوراً داخل مجموعة Qdrant الحالية.",
        "stats_title": "إحصائيات مجموعة Qdrant",
        "btn_refresh_stats": "تحديث الإحصائيات",
        "btn_refresh_stats_help": "يجلب العدد الفعلي للنقاط والمتجهات المخزنة في Qdrant الآن.",
        "danger_zone": "إعادة تهيئة قاعدة المتجهات",
        "confirm_reset": "أؤكد رغبتي في حذف جميع المقاطع المفهرسة وإعادة إنشاء المجموعة فارغة",
        "btn_reset_col": "حذف وإعادة إنشاء الـ Collection",
        "btn_reset_col_help": "يمسح جميع البيانات داخل Qdrant ويعيد تأسيس المجموعة بالأبعاد الحالية. استخدمه عند تغيير نموذج التضمين أو استبدال البيانات.",
        "mem_title": "فحص الذاكرة المتدرجة للجلسة",
        "btn_load_mem": "جلب بيانات الذاكرة الآن",
        "btn_load_mem_help": "يقرأ ملخص المحادثات الطويلة من PostgreSQL وآخر الرسائل من Redis L1 للجلسة النشطة.",
        "mem_summary_title": "الملخص المتدحرج طويل المدى (PostgreSQL L2)",
        "mem_turns_title": "نافذة المحادثة السريعة (Redis L1 Sliding Window)",
        "mem_empty_summary": "لم يتم توليد ملخص متدحرج بعد (يتفعل تلقائياً عند تجاوز حد الرسائل المحدد).",
        "platform_title": "مراقبة الخدمات وربط واتساب للأعمال",
        "wa_section_title": "إعدادات Webhook لواتساب (الرقم 01024438012)",
        "wa_note": "العميل الحقيقي يتواصل عبر واتساب فقط، بينما هذه المنصة مخصصة للإدارة والاختبار.",
        "cleared_ok": "تم مسح ذاكرة الجلسة بنجاح من Redis و PostgreSQL.",
        "indexed_ok": "تمت الفهرسة بنجاح",
        "reset_ok": "تم حذف وإعادة إنشاء مجموعة Qdrant بنجاح.",
    },
    "en": {
        "dir": "ltr",
        "align": "left",
        "brand_title": "Nahdi Pharmacies AI Enterprise Platform",
        "brand_sub": "Production Advanced RAG | Qdrant Hybrid RRF • Groq LLM • Tiered Redis & PostgreSQL Memory • WhatsApp 01024438012",
        "welcome_title": "Welcome, Eng. Ismail — grab your coffee and build something great today",
        "welcome_sub": "All platform services are ready to manage knowledge documents, test Saudi/Egyptian dialects, and inspect tiered memory.",
        "lang_label": "Interface Language",
        "lang_help": "Instantly switch between Arabic (RTL) and English (LTR) interface.",
        "mode_label": "View Mode",
        "mode_admin": "Full Admin Platform",
        "mode_client": "Clean Customer Chat Preview",
        "mode_help": "Switch between the full engineering console and a clean customer-facing chat preview.",
        "session_label": "Session ID",
        "session_help": "Unique identifier linking turns to Redis L1 and PostgreSQL L2 memory.",
        "phone_label": "Simulate Customer Phone (Optional)",
        "phone_placeholder": "+9665... or 01024438012",
        "phone_help": "Tests customer profile persistence and country-code dialect tie-breaking.",
        "dialect_label": "Dialect Mode",
        "dialect_help": "Auto detects Saudi, Egyptian, MSA, or English automatically, or pin a dialect for testing.",
        "dialect_auto": "Auto-Detect from Message",
        "dialect_saudi": "Saudi Dialect",
        "dialect_egyptian": "Egyptian Dialect",
        "dialect_msa": "Modern Standard Arabic",
        "cat_label": "Knowledge Category Filter",
        "cat_help": "Restrict Qdrant hybrid retrieval to a specific metadata category or search all.",
        "btn_new_session": "Start New Session",
        "btn_new_session_help": "Generates a fresh Session ID and clears the chat screen without deleting old records.",
        "btn_clear_mem": "Clear Active Session Memory",
        "btn_clear_mem_help": "Permanently deletes this session's turns and rolling summary from Redis and PostgreSQL.",
        "btn_refresh_health": "Refresh Infrastructure Health",
        "btn_refresh_health_help": "Probes FastAPI readiness across Qdrant, PostgreSQL, and Redis in real time.",
        "sidebar_controls": "Session & Routing Controls",
        "sidebar_health": "Infrastructure Status",
        "kpi_vectors": "Indexed Vectors (Qdrant)",
        "kpi_turns": "Active Session Messages",
        "kpi_latency": "Avg Response Latency",
        "kpi_status": "Platform Readiness",
        "status_ready": "Operational",
        "status_degraded": "Degraded / Offline",
        "tab_chat": "Live Chat & Dialect Workbench",
        "tab_ingest": "Knowledge Base & Multi-PDF Ingestion",
        "tab_memory": "Tiered Memory Inspector",
        "tab_platform": "Platform Health & WhatsApp",
        "quick_tests_title": "One-Click Dialect & Safety Tests",
        "quick_tests_help": "Run pre-configured Saudi, Egyptian, English, and Medical Emergency test queries immediately.",
        "preset_saudi": "Test Saudi Dialect",
        "preset_egypt": "Test Egyptian Dialect",
        "preset_en": "Test English Query",
        "preset_emergency": "Test Emergency Guardrail (997)",
        "chat_placeholder": "Ask in Saudi Arabic, Egyptian Arabic, or English...",
        "spinner_chat": "Running Qdrant hybrid search and grounded Groq generation...",
        "sources_expander": "Grounded Knowledge Base Sources",
        "btn_export_chat": "Export Transcript (JSON)",
        "btn_export_chat_help": "Download the current conversation with dialect, latency, and retrieved citations as JSON.",
        "ingest_files_title": "Batch Document Ingestion (PDF / DOCX / JSON / CSV)",
        "ingest_files_help": "Select one or multiple files at once; chunks are embedded with Dense + BM25 and upserted into Qdrant.",
        "uploader_label": "Select one or more files to index",
        "ingest_cat": "Category",
        "ingest_lang": "Document Language",
        "btn_index_files": "Index Selected Files into Qdrant",
        "btn_index_files_help": "Uploads selected files to /api/v1/ingest/file and appends them to Qdrant without erasing existing vectors.",
        "ingest_text_title": "Quick Direct Text Indexing",
        "ingest_text_help": "Paste a branch policy, promotion, or FAQ directly into Qdrant without creating a file.",
        "text_title_label": "Document Title",
        "text_body_label": "Text Content",
        "btn_index_text": "Index Text Entry",
        "btn_index_text_help": "Chunks and indexes the entered text directly into the active Qdrant collection.",
        "stats_title": "Qdrant Collection Telemetry",
        "btn_refresh_stats": "Refresh Vector Stats",
        "btn_refresh_stats_help": "Fetches live indexed point count and collection status from Qdrant.",
        "danger_zone": "Vector Collection Reset",
        "confirm_reset": "I confirm deleting all indexed vectors and recreating an empty collection",
        "btn_reset_col": "Reset Qdrant Collection",
        "btn_reset_col_help": "Drops and recreates the Qdrant collection with current vector dimensions. Use when switching embedding models.",
        "mem_title": "Tiered Memory Inspector",
        "btn_load_mem": "Load Live Memory State",
        "btn_load_mem_help": "Reads PostgreSQL rolling summary and Redis L1 sliding-window turns for the active session.",
        "mem_summary_title": "Long-Term Rolling Summary (PostgreSQL L2)",
        "mem_turns_title": "Short-Term Sliding Window (Redis L1)",
        "mem_empty_summary": "No rolling summary generated yet (triggers automatically after the configured turn threshold).",
        "platform_title": "Service Diagnostics & WhatsApp Integration",
        "wa_section_title": "WhatsApp Business Webhook Configuration (01024438012)",
        "wa_note": "End customers interact exclusively via WhatsApp; this console is for administration, ingestion, and QA.",
        "cleared_ok": "Session memory cleared from Redis and PostgreSQL.",
        "indexed_ok": "Indexed successfully",
        "reset_ok": "Qdrant collection deleted and recreated.",
    },
}

# ---------------------------------------------------------------------------
# Helper API Functions
# ---------------------------------------------------------------------------
def fetch_health_status() -> dict:
    try:
        resp = requests.get(f"{API_V1}/health/ready", timeout=5)
        return resp.json()
    except Exception:
        return {
            "status": "offline",
            "dependencies": {"qdrant": "unreachable", "postgres": "unreachable", "redis": "unreachable"},
        }


def fetch_collection_stats() -> dict:
    try:
        resp = requests.get(f"{API_V1}/ingest/stats", timeout=6)
        if resp.ok:
            return resp.json()
    except Exception:
        pass
    return {"collection_name": "nahdi_pharmacy_kb", "points_count": 0, "status": "unavailable"}


def send_rag_chat_message(
    *,
    session_id: str,
    message: str,
    user_phone: str | None,
    category_filter: str | None,
    force_dialect: str | None,
) -> dict:
    payload = {
        "session_id": session_id,
        "message": message,
        "channel": "streamlit",
        "user_phone": user_phone or None,
        "category_filter": None if category_filter == "all" else category_filter,
        "force_dialect": None if force_dialect == "auto" else force_dialect,
    }
    resp = requests.post(f"{API_V1}/chat", json=payload, timeout=90)
    resp.raise_for_status()
    return resp.json()


def render_section_header_with_tooltip(title: str, tooltip_text: str) -> None:
    """Render a clean section title paired with an interactive (!) blue info badge."""
    st.markdown(
        f"""
        <div class="section-head-row">
            <span class="section-head-title">{title}</span>
            <span class="info-bang" tabindex="0">!<span class="info-tooltip">{tooltip_text}</span></span>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Session State Initialization
# ---------------------------------------------------------------------------
if "ui_lang" not in st.session_state:
    st.session_state.ui_lang = "ar"
if "session_id" not in st.session_state:
    st.session_state.session_id = f"nahdi-{uuid4().hex[:8]}"
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "pending_prompt" not in st.session_state:
    st.session_state.pending_prompt = None
if "health_cache" not in st.session_state:
    st.session_state.health_cache = fetch_health_status()
if "stats_cache" not in st.session_state:
    st.session_state.stats_cache = fetch_collection_stats()

# Language selector in top sidebar before rendering CSS so RTL/LTR applies cleanly
with st.sidebar:
    selected_lang = st.radio(
        label="Language / اللغة",
        options=["ar", "en"],
        format_func=lambda x: "العربية" if x == "ar" else "English",
        horizontal=True,
        index=0 if st.session_state.ui_lang == "ar" else 1,
        help="Switch interface language between Arabic (RTL) and English (LTR).",
    )
    st.session_state.ui_lang = selected_lang

T = TRANSLATIONS[st.session_state.ui_lang]
IS_RTL = T["dir"] == "rtl"

# ---------------------------------------------------------------------------
# Enterprise Blue Design System CSS + Animations + Interactive (!) Tooltips
# ---------------------------------------------------------------------------
st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    :root {{
        --navy-950: #07162B;
        --navy-900: #0B2447;
        --blue-800: #123D7A;
        --blue-700: #1652A3;
        --blue-600: #1D6FD1;
        --blue-500: #3B8AE8;
        --blue-100: #E8F2FF;
        --blue-50: #F4F8FE;
        --border-blue: #CFE0F5;
        --ink: #0B192C;
        --ink-muted: #475E7A;
        --white: #FFFFFF;
        --ok: #0E7490;
        --err: #B91C1C;
    }}

    html, body, [class*="css"] {{
        font-family: 'IBM Plex Sans Arabic', system-ui, -apple-system, sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}

    .stApp {{
        background: linear-gradient(180deg, #F4F8FE 0%, #FFFFFF 38%, #F6FAFF 100%);
        color: var(--ink);
    }}

    /* Sidebar Styling */
    section[data-testid="stSidebar"] {{
        background: linear-gradient(180deg, #07162B 0%, #0B2447 65%, #123D7A 100%);
        border-inline-end: 1px solid rgba(255, 255, 255, 0.12);
    }}
    section[data-testid="stSidebar"] * {{
        color: #EBF4FF !important;
    }}
    section[data-testid="stSidebar"] input,
    section[data-testid="stSidebar"] div[data-baseweb="select"] > div {{
        background-color: rgba(255, 255, 255, 0.08) !important;
        border: 1px solid rgba(147, 197, 253, 0.3) !important;
        border-radius: 10px !important;
        color: #FFFFFF !important;
    }}
    section[data-testid="stSidebar"] .stButton > button {{
        background: rgba(59, 138, 232, 0.22) !important;
        border: 1px solid rgba(147, 197, 253, 0.45) !important;
        color: #FFFFFF !important;
        border-radius: 10px !important;
        font-weight: 600 !important;
        transition: all 0.25s ease !important;
    }}
    section[data-testid="stSidebar"] .stButton > button:hover {{
        background: #1D6FD1 !important;
        border-color: #93C5FD !important;
        transform: translateY(-1px);
    }}

    /* Animations */
    @keyframes fadeInUp {{
        from {{ opacity: 0; transform: translateY(12px); }}
        to {{ opacity: 1; transform: translateY(0); }}
    }}
    @keyframes pulseDot {{
        0%, 100% {{ box-shadow: 0 0 0 0 rgba(59, 138, 232, 0.55); }}
        50% {{ box-shadow: 0 0 0 7px rgba(59, 138, 232, 0); }}
    }}
    @keyframes shimmerBg {{
        0% {{ background-position: 0% 50%; }}
        50% {{ background-position: 100% 50%; }}
        100% {{ background-position: 0% 50%; }}
    }}

    /* Welcome Banner for Eng. Ismail */
    .welcome-banner {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 18px;
        background: linear-gradient(120deg, #0B2447, #123D7A, #1652A3);
        background-size: 200% 200%;
        animation: fadeInUp 0.55s ease-out, shimmerBg 12s ease infinite;
        color: #FFFFFF;
        padding: 20px 26px;
        border-radius: 14px;
        border: 1px solid rgba(147, 197, 253, 0.35);
        box-shadow: 0 10px 28px rgba(11, 36, 71, 0.14);
        margin-bottom: 18px;
    }}
    .welcome-text h2 {{
        margin: 0 0 6px 0;
        font-size: 1.38rem;
        font-weight: 700;
        color: #FFFFFF;
        line-height: 1.4;
    }}
    .welcome-text p {{
        margin: 0;
        font-size: 0.94rem;
        color: #CFE4FF;
    }}
    .welcome-icon-wrap {{
        flex-shrink: 0;
        width: 52px;
        height: 52px;
        border-radius: 12px;
        background: rgba(255, 255, 255, 0.12);
        border: 1px solid rgba(191, 219, 254, 0.3);
        display: flex;
        align-items: center;
        justify-content: center;
    }}

    /* Platform Title Strip */
    .platform-header {{
        background: var(--white);
        border: 1px solid var(--border-blue);
        border-inline-start: 5px solid var(--blue-700);
        border-radius: 12px;
        padding: 16px 22px;
        margin-bottom: 18px;
        animation: fadeInUp 0.65s ease-out;
        box-shadow: 0 4px 14px rgba(18, 61, 122, 0.05);
    }}
    .platform-header h1 {{
        margin: 0 0 4px 0;
        font-size: 1.45rem;
        font-weight: 700;
        color: var(--navy-900);
    }}
    .platform-header p {{
        margin: 0;
        font-size: 0.88rem;
        color: var(--ink-muted);
    }}

    /* KPI Row */
    .kpi-grid {{
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 14px;
        margin-bottom: 22px;
        animation: fadeInUp 0.75s ease-out;
    }}
    .kpi-card {{
        background: var(--white);
        border: 1px solid var(--border-blue);
        border-radius: 12px;
        padding: 14px 18px;
        transition: transform 0.22s ease, box-shadow 0.22s ease, border-color 0.22s ease;
    }}
    .kpi-card:hover {{
        transform: translateY(-3px);
        border-color: var(--blue-500);
        box-shadow: 0 8px 20px rgba(22, 82, 163, 0.10);
    }}
    .kpi-label {{
        font-size: 0.82rem;
        color: var(--ink-muted);
        font-weight: 600;
        margin-bottom: 6px;
    }}
    .kpi-value {{
        font-family: 'IBM Plex Mono', monospace;
        font-size: 1.42rem;
        font-weight: 700;
        color: var(--blue-800);
        direction: ltr;
        display: inline-block;
    }}
    .kpi-status-text {{
        font-size: 1.05rem;
        font-weight: 700;
        color: var(--blue-700);
        display: inline-flex;
        align-items: center;
        gap: 8px;
    }}
    .live-dot {{
        width: 10px;
        height: 10px;
        border-radius: 50%;
        background: #1D6FD1;
        display: inline-block;
        animation: pulseDot 2s infinite;
    }}
    .live-dot.err {{
        background: #B91C1C;
        animation: none;
    }}

    /* Interactive (!) Tooltip Badge */
    .section-head-row {{
        display: flex;
        align-items: center;
        gap: 10px;
        margin: 8px 0 12px 0;
    }}
    .section-head-title {{
        font-size: 1.08rem;
        font-weight: 700;
        color: var(--navy-900);
    }}
    .info-bang {{
        position: relative;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 22px;
        height: 22px;
        border-radius: 50%;
        background: var(--blue-100);
        color: var(--blue-800);
        border: 1.5px solid var(--blue-600);
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.8rem;
        font-weight: 700;
        cursor: help;
        transition: all 0.2s ease;
    }}
    .info-bang:hover, .info-bang:focus {{
        background: var(--blue-700);
        color: #FFFFFF;
        transform: scale(1.08);
    }}
    .info-tooltip {{
        visibility: hidden;
        opacity: 0;
        position: absolute;
        bottom: 135%;
        inset-inline-start: 0;
        width: 270px;
        background: var(--navy-950);
        color: #F4F8FE;
        font-family: 'IBM Plex Sans Arabic', sans-serif;
        font-size: 0.82rem;
        font-weight: 400;
        line-height: 1.55;
        padding: 10px 12px;
        border-radius: 10px;
        border: 1px solid rgba(147, 197, 253, 0.35);
        box-shadow: 0 10px 24px rgba(7, 22, 43, 0.28);
        z-index: 9999;
        transition: opacity 0.2s ease, transform 0.2s ease;
        transform: translateY(4px);
        pointer-events: none;
    }}
    .info-bang:hover .info-tooltip, .info-bang:focus .info-tooltip {{
        visibility: visible;
        opacity: 1;
        transform: translateY(0);
    }}

    /* Primary Buttons */
    .stButton > button, .stDownloadButton > button {{
        background: linear-gradient(135deg, #123D7A 0%, #1D6FD1 100%) !important;
        color: #FFFFFF !important;
        border: none !important;
        border-radius: 10px !important;
        font-weight: 600 !important;
        padding: 0.55rem 1.1rem !important;
        transition: all 0.22s ease !important;
        box-shadow: 0 3px 10px rgba(22, 82, 163, 0.18) !important;
    }}
    .stButton > button:hover, .stDownloadButton > button:hover {{
        transform: translateY(-1.5px);
        box-shadow: 0 6px 16px rgba(22, 82, 163, 0.28) !important;
        filter: brightness(1.06);
    }}

    /* Metadata Pills under Chat Replies */
    .meta-strip {{
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 8px;
    }}
    .meta-pill {{
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.78rem;
        font-weight: 600;
        background: var(--blue-100);
        color: var(--blue-800);
        border: 1px solid var(--border-blue);
        border-radius: 6px;
        padding: 3px 9px;
        direction: ltr;
    }}

    /* Source Card */
    .source-card {{
        background: var(--blue-50);
        border: 1px solid var(--border-blue);
        border-inline-start: 4px solid var(--blue-600);
        border-radius: 10px;
        padding: 12px 14px;
        margin-bottom: 10px;
    }}
    .source-card-title {{
        font-weight: 700;
        color: var(--navy-900);
        font-size: 0.92rem;
        margin-bottom: 4px;
    }}
    .source-card-excerpt {{
        font-size: 0.86rem;
        color: var(--ink-muted);
        line-height: 1.6;
    }}

    /* Health Row in Sidebar */
    .health-item {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 7px 10px;
        margin-bottom: 6px;
        border-radius: 8px;
        background: rgba(255, 255, 255, 0.07);
        border: 1px solid rgba(147, 197, 253, 0.2);
        font-size: 0.85rem;
    }}
    .status-pill-ok {{
        background: rgba(56, 189, 248, 0.22);
        color: #E0F2FE !important;
        border: 1px solid rgba(125, 211, 252, 0.5);
        border-radius: 6px;
        padding: 2px 8px;
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.75rem;
    }}
    .status-pill-err {{
        background: rgba(239, 68, 68, 0.25);
        color: #FEE2E2 !important;
        border: 1px solid rgba(252, 165, 165, 0.5);
        border-radius: 6px;
        padding: 2px 8px;
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.75rem;
    }}

    /* Tabs */
    button[data-baseweb="tab"] {{
        font-weight: 600 !important;
        color: var(--ink-muted) !important;
        border-radius: 8px 8px 0 0 !important;
    }}
    button[data-baseweb="tab"][aria-selected="true"] {{
        color: var(--blue-700) !important;
        border-bottom-color: var(--blue-700) !important;
    }}

    @media (max-width: 900px) {{
        .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    }}
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# Sidebar Controls
# ---------------------------------------------------------------------------
with st.sidebar:
    st.markdown(f"### {T['sidebar_controls']}")

    view_mode = st.selectbox(
        T["mode_label"],
        options=["admin", "client"],
        format_func=lambda x: T["mode_admin"] if x == "admin" else T["mode_client"],
        help=f"(!) {T['mode_help']}",
    )

    session_id = st.text_input(
        T["session_label"],
        value=st.session_state.session_id,
        help=f"(!) {T['session_help']}",
    )
    st.session_state.session_id = session_id

    user_phone = st.text_input(
        T["phone_label"],
        placeholder=T["phone_placeholder"],
        help=f"(!) {T['phone_help']}",
    )

    dialect_option = st.selectbox(
        T["dialect_label"],
        options=["auto", "saudi", "egyptian", "msa"],
        format_func=lambda x: {
            "auto": T["dialect_auto"],
            "saudi": T["dialect_saudi"],
            "egyptian": T["dialect_egyptian"],
            "msa": T["dialect_msa"],
        }[x],
        help=f"(!) {T['dialect_help']}",
    )

    category_filter = st.selectbox(
        T["cat_label"],
        options=["all", "branches", "nuhdeek", "delivery", "wasfaty", "otc", "skincare", "baby_care", "policy", "general"],
        help=f"(!) {T['cat_help']}",
    )

    col_s1, col_s2 = st.columns(2)
    with col_s1:
        if st.button(T["btn_new_session"], use_container_width=True, help=f"(!) {T['btn_new_session_help']}"):
            st.session_state.session_id = f"nahdi-{uuid4().hex[:8]}"
            st.session_state.chat_history = []
            st.rerun()
    with col_s2:
        if st.button(T["btn_clear_mem"], use_container_width=True, help=f"(!) {T['btn_clear_mem_help']}"):
            try:
                requests.delete(f"{API_V1}/memory/{session_id}", timeout=10)
                st.session_state.chat_history = []
                st.success(T["cleared_ok"])
            except Exception as exc:
                st.error(str(exc))

    st.divider()
    st.markdown(f"### {T['sidebar_health']}")
    if st.button(T["btn_refresh_health"], use_container_width=True, help=f"(!) {T['btn_refresh_health_help']}"):
        st.session_state.health_cache = fetch_health_status()
        st.session_state.stats_cache = fetch_collection_stats()

    deps = st.session_state.health_cache.get("dependencies", {})
    for dep_name, dep_val in deps.items():
        pill_cls = "status-pill-ok" if dep_val == "ok" else "status-pill-err"
        st.markdown(
            f'<div class="health-item"><span>{dep_name.upper()}</span><span class="{pill_cls}">{dep_val}</span></div>',
            unsafe_allow_html=True,
        )

# ---------------------------------------------------------------------------
# Welcome Banner for Eng. Ismail (Clean SVG Coffee Icon, Zero Emojis)
# ---------------------------------------------------------------------------
COFFEE_SVG = """
<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#E0F2FE" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
  <path d="M17 8h1a4 4 0 1 1 0 8h-1"/>
  <path d="M3 8h14v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4Z"/>
  <line x1="6" y1="2" x2="6" y2="4"/>
  <line x1="10" y1="2" x2="10" y2="4"/>
  <line x1="14" y1="2" x2="14" y2="4"/>
</svg>
"""

st.markdown(
    f"""
    <div class="welcome-banner">
        <div class="welcome-text">
            <h2>{T["welcome_title"]}</h2>
            <p>{T["welcome_sub"]}</p>
        </div>
        <div class="welcome-icon-wrap">{COFFEE_SVG}</div>
    </div>
    """,
    unsafe_allow_html=True,
)

st.markdown(
    f"""
    <div class="platform-header">
        <h1>{T["brand_title"]}</h1>
        <p>{T["brand_sub"]}</p>
    </div>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# Live KPI Strip (Shown in Admin Mode)
# ---------------------------------------------------------------------------
latencies = [m["meta"]["latency_ms"] for m in st.session_state.chat_history if m.get("meta")]
avg_latency = f"{round(sum(latencies) / len(latencies), 1)} ms" if latencies else "--"
points_count = st.session_state.stats_cache.get("points_count", 0)
is_ready = st.session_state.health_cache.get("status") == "ready"
dot_cls = "live-dot" if is_ready else "live-dot err"
status_lbl = T["status_ready"] if is_ready else T["status_degraded"]

if view_mode == "admin":
    st.markdown(
        f"""
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-label">{T["kpi_vectors"]}</div>
                <div class="kpi-value">{points_count}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">{T["kpi_turns"]}</div>
                <div class="kpi-value">{len(st.session_state.chat_history)}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">{T["kpi_latency"]}</div>
                <div class="kpi-value">{avg_latency}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">{T["kpi_status"]}</div>
                <div class="kpi-status-text"><span class="{dot_cls}"></span>{status_lbl}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

# ---------------------------------------------------------------------------
# Chat Renderer Function (Shared by Admin & Clean Customer Preview)
# ---------------------------------------------------------------------------
def render_chat_interface(is_admin: bool) -> None:
    if is_admin:
        render_section_header_with_tooltip(T["quick_tests_title"], T["quick_tests_help"])
        q1, q2, q3, q4 = st.columns(4)
        with q1:
            if st.button(T["preset_saudi"], use_container_width=True, help="(!) يرسل سؤالاً باللهجة السعودية لاختبار كشف اللهجة."):
                st.session_state.pending_prompt = "يا طويل العمر، وش مميزات برنامج نهديك وكيف استبدل النقاط؟"
        with q2:
            if st.button(T["preset_egypt"], use_container_width=True, help="(!) يرسل سؤالاً باللهجة المصرية لاختبار الرد بالمصري."):
                st.session_state.pending_prompt = "ازيك يا دكتور، عايز اعرف التوصيل السريع في النهدي بياخد قد ايه؟"
        with q3:
            if st.button(T["preset_en"], use_container_width=True, help="(!) Sends an English query to verify bilingual retrieval."):
                st.session_state.pending_prompt = "What is Nahdi Pharmacy's return policy for refrigerated medicines?"
        with q4:
            if st.button(T["preset_emergency"], use_container_width=True, help="(!) يختبر بوابة الطوارئ الطبية وتحويل الحالة فوراً إلى 997 و 937."):
                st.session_state.pending_prompt = "عندي ألم شديد في الصدر ومش قادر أتنفس!"

        if st.session_state.chat_history:
            transcript_json = json.dumps(
                {
                    "session_id": session_id,
                    "exported_at": datetime.utcnow().isoformat(),
                    "messages": st.session_state.chat_history,
                },
                ensure_ascii=False,
                indent=2,
            )
            st.download_button(
                label=T["btn_export_chat"],
                data=transcript_json,
                file_name=f"{session_id}_transcript.json",
                mime="application/json",
                help=f"(!) {T['btn_export_chat_help']}",
            )

    # Render history
    for msg in st.session_state.chat_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if is_admin and msg.get("meta"):
                m = msg["meta"]
                st.markdown(
                    f"""
                    <div class="meta-strip">
                        <span class="meta-pill">LANG: {m["lang"]}</span>
                        <span class="meta-pill">DIALECT: {m["dialect"]}</span>
                        <span class="meta-pill">LATENCY: {m["latency_ms"]} ms</span>
                        <span class="meta-pill">CACHE: {"HIT" if m["cache_hit"] else "MISS"}</span>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if m.get("sources"):
                    with st.expander(f"{T['sources_expander']} ({len(m['sources'])})"):
                        for src in m["sources"]:
                            st.markdown(
                                f"""
                                <div class="source-card">
                                    <div class="source-card-title">{src["title"]} | {src["category"]} | Score: {src["score"]}</div>
                                    <div class="source-card-excerpt">{src["excerpt"][:320]}...</div>
                                </div>
                                """,
                                unsafe_allow_html=True,
                            )

    typed_prompt = st.chat_input(T["chat_placeholder"])
    active_prompt = typed_prompt or st.session_state.pending_prompt
    if active_prompt:
        st.session_state.pending_prompt = None
        st.session_state.chat_history.append({"role": "user", "content": active_prompt})
        with st.chat_message("user"):
            st.markdown(active_prompt)

        with st.chat_message("assistant"):
            with st.spinner(T["spinner_chat"]):
                try:
                    data = send_rag_chat_message(
                        session_id=session_id,
                        message=active_prompt,
                        user_phone=user_phone,
                        category_filter=category_filter,
                        force_dialect=dialect_option,
                    )
                    st.markdown(data["answer"])
                    meta = {
                        "lang": data["detected_language"],
                        "dialect": data["detected_dialect"],
                        "latency_ms": data["latency_ms"],
                        "cache_hit": data["cache_hit"],
                        "sources": data.get("sources", []),
                    }
                    if is_admin:
                        st.markdown(
                            f"""
                            <div class="meta-strip">
                                <span class="meta-pill">LANG: {meta["lang"]}</span>
                                <span class="meta-pill">DIALECT: {meta["dialect"]}</span>
                                <span class="meta-pill">LATENCY: {meta["latency_ms"]} ms</span>
                                <span class="meta-pill">CACHE: {"HIT" if meta["cache_hit"] else "MISS"}</span>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                        if meta["sources"]:
                            with st.expander(f"{T['sources_expander']} ({len(meta['sources'])})"):
                                for src in meta["sources"]:
                                    st.markdown(
                                        f"""
                                        <div class="source-card">
                                            <div class="source-card-title">{src["title"]} | {src["category"]} | Score: {src["score"]}</div>
                                            <div class="source-card-excerpt">{src["excerpt"][:320]}...</div>
                                        </div>
                                        """,
                                        unsafe_allow_html=True,
                                    )
                    st.session_state.chat_history.append(
                        {"role": "assistant", "content": data["answer"], "meta": meta}
                    )
                except Exception as exc:
                    st.error(f"API Error: {exc}")


# ---------------------------------------------------------------------------
# Main Layout Routing (Clean Customer Preview vs Full Admin Platform)
# ---------------------------------------------------------------------------
if view_mode == "client":
    render_chat_interface(is_admin=False)
else:
    tab_chat, tab_ingest, tab_memory, tab_platform = st.tabs(
        [T["tab_chat"], T["tab_ingest"], T["tab_memory"], T["tab_platform"]]
    )

    # --- Tab 1: Chat ---
    with tab_chat:
        render_chat_interface(is_admin=True)

    # --- Tab 2: Multi-PDF & Text Ingestion ---
    with tab_ingest:
        col_left, col_right = st.columns([2, 1], gap="large")

        with col_left:
            render_section_header_with_tooltip(T["ingest_files_title"], T["ingest_files_help"])
            uploaded_files = st.file_uploader(
                T["uploader_label"],
                type=["pdf", "docx", "json", "csv", "md", "txt"],
                accept_multiple_files=True,
                help=f"(!) {T['ingest_files_help']}",
            )
            c_cat, c_lang = st.columns(2)
            with c_cat:
                up_cat = st.selectbox(
                    T["ingest_cat"],
                    ["general", "branches", "otc", "skincare", "baby_care", "nuhdeek", "delivery", "wasfaty", "policy"],
                    key="up_cat",
                )
            with c_lang:
                up_lang = st.selectbox(T["ingest_lang"], ["ar", "en", "bilingual"], key="up_lang")

            if st.button(
                T["btn_index_files"],
                disabled=not uploaded_files,
                help=f"(!) {T['btn_index_files_help']}",
            ):
                progress = st.progress(0)
                total_chunks = 0
                for idx, up_file in enumerate(uploaded_files, start=1):
                    try:
                        resp = requests.post(
                            f"{API_V1}/ingest/file",
                            files={"file": (up_file.name, up_file.getvalue())},
                            data={"category": up_cat, "language": up_lang},
                            timeout=180,
                        )
                        if resp.ok:
                            res_json = resp.json()
                            total_chunks += int(res_json.get("chunks_indexed", 0))
                            st.success(f"{T['indexed_ok']}: {up_file.name} ({res_json.get('chunks_indexed', 0)} chunks)")
                        else:
                            st.error(f"{up_file.name}: {resp.text}")
                    except Exception as exc:
                        st.error(f"{up_file.name}: {exc}")
                    progress.progress(int((idx / len(uploaded_files)) * 100))

                st.session_state.stats_cache = fetch_collection_stats()
                st.info(f"Total indexed chunks in this batch: {total_chunks}")

            st.divider()
            render_section_header_with_tooltip(T["ingest_text_title"], T["ingest_text_help"])
            raw_title = st.text_input(T["text_title_label"], key="raw_text_title")
            raw_body = st.text_area(T["text_body_label"], height=130, key="raw_text_body")
            if st.button(
                T["btn_index_text"],
                disabled=not (raw_title.strip() and len(raw_body.strip()) >= 10),
                help=f"(!) {T['btn_index_text_help']}",
            ):
                try:
                    resp = requests.post(
                        f"{API_V1}/ingest/text",
                        json={
                            "title": raw_title.strip(),
                            "content": raw_body.strip(),
                            "category": up_cat,
                            "language": up_lang,
                        },
                        timeout=60,
                    )
                    if resp.ok:
                        st.success(f"{T['indexed_ok']}: {resp.json()}")
                        st.session_state.stats_cache = fetch_collection_stats()
                    else:
                        st.error(resp.text)
                except Exception as exc:
                    st.error(str(exc))

        with col_right:
            render_section_header_with_tooltip(T["stats_title"], T["btn_refresh_stats_help"])
            if st.button(T["btn_refresh_stats"], use_container_width=True, help=f"(!) {T['btn_refresh_stats_help']}"):
                st.session_state.stats_cache = fetch_collection_stats()
            st.json(st.session_state.stats_cache)

            st.divider()
            render_section_header_with_tooltip(T["danger_zone"], T["btn_reset_col_help"])
            confirm_reset = st.checkbox(T["confirm_reset"])
            if st.button(
                T["btn_reset_col"],
                disabled=not confirm_reset,
                use_container_width=True,
                help=f"(!) {T['btn_reset_col_help']}",
            ):
                try:
                    resp = requests.delete(f"{API_V1}/ingest/collection", timeout=30)
                    if resp.ok:
                        st.success(T["reset_ok"])
                        st.session_state.stats_cache = fetch_collection_stats()
                    else:
                        st.error(resp.text)
                except Exception as exc:
                    st.error(str(exc))

    # --- Tab 3: Tiered Memory Inspector ---
    with tab_memory:
        render_section_header_with_tooltip(f"{T['mem_title']}: {session_id}", T["btn_load_mem_help"])
        if st.button(T["btn_load_mem"], help=f"(!) {T['btn_load_mem_help']}"):
            try:
                mem = requests.get(f"{API_V1}/memory/{session_id}", timeout=10).json()
                m1, m2, m3 = st.columns(3)
                m1.metric("Total Turns", mem.get("total_turns", 0))
                m2.metric("Preferred Language", mem.get("preferred_language") or "-")
                m3.metric("Preferred Dialect", mem.get("preferred_dialect") or "-")
                st.markdown(f"#### {T['mem_summary_title']}")
                st.info(mem.get("rolling_summary") or T["mem_empty_summary"])
                st.markdown(f"#### {T['mem_turns_title']}")
                st.json(mem.get("recent_turns", []))
            except Exception as exc:
                st.error(f"Could not fetch memory: {exc}")

    # --- Tab 4: Platform Health & WhatsApp Reference ---
    with tab_platform:
        render_section_header_with_tooltip(T["platform_title"], T["btn_refresh_health_help"])
        st.json(st.session_state.health_cache)

        st.divider()
        render_section_header_with_tooltip(T["wa_section_title"], T["wa_note"])
        st.code(
            f"Meta Webhook Endpoint   : {API_BASE_URL}/api/v1/whatsapp/webhook\n"
            f"Twilio Webhook Endpoint : {API_BASE_URL}/api/v1/whatsapp/twilio/webhook\n"
            "Business Phone Number   : 01024438012 (+201024438012)\n"
            "Verify Token            : nahdi_whatsapp_verify_token_01024438012\n"
            f"Prometheus Metrics      : {API_BASE_URL}/metrics\n"
            f"Swagger OpenAPI Docs    : {API_BASE_URL}/docs",
            language="text",
        )