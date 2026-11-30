"""Nahdi Pharmacies Production Advanced RAG — Streamlit Admin & Live Chat Dashboard."""
'''
import os
from uuid import uuid4
import requests
import streamlit as st

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")
API_V1 = f"{API_BASE_URL}/api/v1"

st.set_page_config(
    page_title="صيدليات النهدي | Nahdi Advanced RAG",
    page_icon="🧠",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .nahdi-header {
        background: linear-gradient(135deg, #005b96 0%, #00a896 100%);
        padding: 1.2rem 1.5rem;
        border-radius: 12px;
        color: white;
        margin-bottom: 1rem;
    }
    .metric-badge {
        display: inline-block;
        padding: 0.2rem 0.6rem;
        border-radius: 6px;
        font-size: 0.82rem;
        font-weight: 600;
        background-color: #eef6fb;
        color: #005b96;
        margin-right: 0.4rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

if "session_id" not in st.session_state:
    st.session_state.session_id = f"st-{uuid4().hex[:10]}"
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []

# --- Sidebar Controls ---
with st.sidebar:
    st.title("Nahdi RAG Console")
    st.caption("WhatsApp Business: `01024438012` (+201024438012)")

    session_id = st.text_input("Session ID", value=st.session_state.session_id)
    st.session_state.session_id = session_id

    user_phone = st.text_input("Simulate Customer Phone (optional)", placeholder="+9665... or 01024438012")
    dialect_option = st.selectbox(
        "Dialect Mode",
        options=["auto", "saudi", "egyptian", "msa"],
        format_func=lambda x: {
            "auto": "Auto-Detect (تلقائي حسب رسالة العميل)",
            "saudi": "Saudi (اللهجة السعودية)",
            "egyptian": "Egyptian (اللهجة المصرية)",
            "msa": "MSA (العربية الفصحى)",
        }[x],
    )
    category_filter = st.selectbox(
        "Knowledge Category Filter",
        options=["all", "branches", "nuhdeek", "delivery", "wasfaty", "otc", "skincare", "baby_care", "policy"],
    )

    if st.button("Clear Session Memory", use_container_width=True):
        try:
            requests.delete(f"{API_V1}/memory/{session_id}", timeout=10)
            st.session_state.chat_history = []
            st.success("Session memory cleared from Redis & PostgreSQL.")
        except Exception as exc:
            st.error(f"Failed to clear memory: {exc}")

    st.divider()
    st.subheader("System Health")
    try:
        health_resp = requests.get(f"{API_V1}/health/ready", timeout=5)
        health_data = health_resp.json()
        deps = health_data.get("dependencies", {})
        for dep_name, dep_status in deps.items():
            icon = "🟢" if dep_status == "ok" else "🔴"
            st.write(f"{icon} **{dep_name.upper()}**: `{dep_status}`")
    except Exception:
        st.warning("FastAPI backend is unreachable. Check API_BASE_URL.")

# --- Main Header ---
st.markdown(
    """
    <div class="nahdi-header">
        <h2 style="margin:0;">صيدليات النهدي — المساعد الذكي | Nahdi Pharmacies Advanced RAG</h2>
        <p style="margin:0.3rem 0 0 0; opacity:0.92;">
            Hybrid Qdrant Search (Dense + BM25 RRF) • Cross-Encoder Reranking • Groq LLM • Saudi/Egyptian/English Dialect Engine • Tiered Redis+PostgreSQL Memory
        </p>
    </div>
    """,
    unsafe_allow_html=True,
)

tab_chat, tab_ingest, tab_memory = st.tabs(
    ["💬 Live Chat & Dialect Tester", " Knowledge Base Ingestion", " Tiered Memory Inspector"]
)

# --- Tab 1: Chat ---
with tab_chat:
    for msg in st.session_state.chat_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("meta"):
                m = msg["meta"]
                st.markdown(
                    f'<span class="metric-badge">Lang: {m["lang"]}</span>'
                    f'<span class="metric-badge">Dialect: {m["dialect"]}</span>'
                    f'<span class="metric-badge">Latency: {m["latency_ms"]} ms</span>'
                    f'<span class="metric-badge">Cache: {"HIT" if m["cache_hit"] else "MISS"}</span>',
                    unsafe_allow_html=True,
                )
                if m.get("sources"):
                    with st.expander(f"Grounded Sources ({len(m['sources'])})"):
                        for src in m["sources"]:
                            st.markdown(
                                f"**{src['title']}** (`{src['category']}` — score: `{src['score']}`)\n\n"
                                f"> {src['excerpt'][:300]}..."
                            )

    prompt = st.chat_input("اكتب سؤالك بالسعودي أو المصري أو الإنجليزي... / Ask Nahdi Assistant...")
    if prompt:
        st.session_state.chat_history.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("جاري البحث في قاعدة بيانات النهدي..."):
                payload = {
                    "session_id": session_id,
                    "message": prompt,
                    "channel": "streamlit",
                    "user_phone": user_phone or None,
                    "category_filter": None if category_filter == "all" else category_filter,
                    "force_dialect": None if dialect_option == "auto" else dialect_option,
                }
                try:
                    resp = requests.post(f"{API_V1}/chat", json=payload, timeout=45)
                    resp.raise_for_status()
                    data = resp.json()
                    st.markdown(data["answer"])
                    meta = {
                        "lang": data["detected_language"],
                        "dialect": data["detected_dialect"],
                        "latency_ms": data["latency_ms"],
                        "cache_hit": data["cache_hit"],
                        "sources": data.get("sources", []),
                    }
                    st.markdown(
                        f'<span class="metric-badge">Lang: {meta["lang"]}</span>'
                        f'<span class="metric-badge">Dialect: {meta["dialect"]}</span>'
                        f'<span class="metric-badge">Latency: {meta["latency_ms"]} ms</span>'
                        f'<span class="metric-badge">Cache: {"HIT" if meta["cache_hit"] else "MISS"}</span>',
                        unsafe_allow_html=True,
                    )
                    if meta["sources"]:
                        with st.expander(f"Grounded Sources ({len(meta['sources'])})"):
                            for src in meta["sources"]:
                                st.markdown(
                                    f"**{src['title']}** (`{src['category']}` — score: `{src['score']}`)\n\n"
                                    f"> {src['excerpt'][:300]}..."
                                )
                    st.session_state.chat_history.append(
                        {"role": "assistant", "content": data["answer"], "meta": meta}
                    )
                except Exception as exc:
                    st.error(f"Error calling RAG API: {exc}")

# --- Tab 2: Ingestion ---
with tab_ingest:
    col1, col2 = st.columns([2, 1])
    with col1:
        st.subheader("Upload Nahdi Catalog / Policy Document")
        uploaded = st.file_uploader("Supported: PDF, DOCX, JSON, CSV, MD, TXT", type=["pdf", "docx", "json", "csv", "md", "txt"])
        up_cat = st.selectbox("Category", ["general", "branches", "otc", "skincare", "baby_care", "nuhdeek", "delivery", "wasfaty", "policy"])
        up_lang = st.selectbox("Language", ["ar", "en", "bilingual"])
        if st.button(" Index Document into Qdrant", disabled=uploaded is None):
            files = {"file": (uploaded.name, uploaded.getvalue())}
            resp = requests.post(
                f"{API_V1}/ingest/file",
                files=files,
                data={"category": up_cat, "language": up_lang},
                timeout=120,
            )
            if resp.ok:
                st.success(f"Indexed successfully: {resp.json()}")
            else:
                st.error(resp.text)

    with col2:
        st.subheader("Qdrant Collection Stats")
        if st.button("Refresh Stats"):
            try:
                stats = requests.get(f"{API_V1}/ingest/stats", timeout=10).json()
                st.json(stats)
            except Exception as exc:
                st.error(f"Failed to load stats: {exc}")

# --- Tab 3: Memory ---
with tab_memory:
    st.subheader(f"Inspect Tiered Memory for `{session_id}`")
    if st.button("Load Memory State"):
        try:
            mem = requests.get(f"{API_V1}/memory/{session_id}", timeout=10).json()
            c1, c2, c3 = st.columns(3)
            c1.metric("Total Turns", mem.get("total_turns", 0))
            c2.metric("Preferred Language", mem.get("preferred_language") or "-")
            c3.metric("Preferred Dialect", mem.get("preferred_dialect") or "-")
            st.markdown("#### Rolling Long-Term Summary (PostgreSQL)")
            st.info(mem.get("rolling_summary") or "No rolling summary generated yet.")
            st.markdown("#### Recent Sliding Window Turns (Redis L1)")
            st.json(mem.get("recent_turns", []))
        except Exception as exc:
            st.error(f"Could not fetch memory: {exc}")
'''


"""Nahdi Pharmacies Production Advanced RAG — Apple-Style React + Streamlit Hybrid Console.

Combines:
- Embedded React 18 (via streamlit.components.v1.html) for the Apple.com-inspired animated
  hero banner, Eng. Ismail coffee greeting, interactive (!) tooltips, and live KPI Bento grid.
- Native Streamlit backend wiring preserving all FastAPI endpoints (/chat, /ingest/file,
  /ingest/text, /ingest/stats, /ingest/collection, /memory/{session_id}, /health/ready).
- Zero emojis, zero extra pip packages required in requirements.txt or Dockerfile.streamlit.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from uuid import uuid4

import requests
import streamlit as st
import streamlit.components.v1 as components

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")
API_V1 = f"{API_BASE_URL}/api/v1"

st.set_page_config(
    page_title="Nahdi AI Platform | Apple-Style RAG Console",
    page_icon=None,
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Bilingual Dictionary (Arabic RTL / English LTR) — Zero Emojis
# ---------------------------------------------------------------------------
TRANSLATIONS: dict[str, dict[str, str]] = {
    "ar": {
        "dir": "rtl",
        "align": "right",
        "welcome_title": "أهلاً يا بشمهندس إسماعيل، اشرب القهوة علشان تبدع اليوم",
        "welcome_sub": "منصة صيدليات النهدي للذكاء الاصطناعي — تصميم انسيابي، بحث هجين Qdrant RRF، وتوليد Groq بلهجة العميل.",
        "hero_title": "ذكاء صيدلي فائق الدقة.",
        "hero_sub": "نظام Advanced RAG الإنتاجي مع ذاكرة متدرجة Redis و PostgreSQL وتكامل واتساب 01024438012.",
        "kpi_vectors": "المقاطع المفهرسة",
        "kpi_turns": "رسائل الجلسة",
        "kpi_latency": "متوسط الاستجابة",
        "kpi_status": "حالة المنظومة",
        "status_ready": "جاهز للعمل",
        "status_degraded": "جزئي / متوقف",
        "sidebar_controls": "إعدادات الجلسة والتحكم",
        "sidebar_health": "حالة البنية التحتية",
        "mode_label": "وضع العرض",
        "mode_admin": "لوحة التحكم الكاملة (Admin)",
        "mode_client": "معاينة شات العميل فقط",
        "mode_help": "التبديل بين لوحة الأدمن الكاملة أو شاشة الشات النظيفة الخاصة بالعملاء.",
        "session_label": "معرّف الجلسة (Session ID)",
        "session_help": "معرّف فريد يربط المحادثة بذاكرة Redis و PostgreSQL.",
        "phone_label": "محاكاة رقم هاتف العميل (اختياري)",
        "phone_placeholder": "+9665... أو 01024438012",
        "phone_help": "يُستخدم لاختبار ربط ملف العميل وكشف اللهجة من بادئة الدولة.",
        "dialect_label": "وضع كشف اللهجة",
        "dialect_help": "تلقائي يكشف لهجة المرسل (سعودي / مصري / إنجليزي)، أو يمكنك تثبيت لهجة محددة.",
        "dialect_auto": "تلقائي حسب رسالة العميل",
        "dialect_saudi": "اللهجة السعودية",
        "dialect_egyptian": "اللهجة المصرية",
        "dialect_msa": "العربية الفصحى",
        "cat_label": "فلترة القسم المعرفي",
        "cat_help": "تضييق البحث داخل Qdrant لقسم محدد فقط أو البحث في جميع الأقسام.",
        "btn_new_session": "جلسة جديدة",
        "btn_new_session_help": "ينشئ Session ID جديداً ويمسح الشاشة دون حذف الجلسات القديمة.",
        "btn_clear_mem": "مسح ذاكرة الجلسة",
        "btn_clear_mem_help": "يحذف رسائل هذه الجلسة وملخصها نهائياً من Redis و PostgreSQL.",
        "btn_refresh_health": "تحديث حالة الخوادم",
        "btn_refresh_health_help": "يفحص اتصال FastAPI مع Qdrant و PostgreSQL و Redis الآن.",
        "tab_chat": "المساعد الذكي واختبار اللهجات",
        "tab_ingest": "إدارة المعرفة ورفع ملفات PDF",
        "tab_memory": "فاحص الذاكرة المتدرجة",
        "tab_platform": "واتساب وتفاصيل المنظومة",
        "quick_title": "اختبارات فورية بضغطة واحدة",
        "quick_help": "يرسل أسئلة جاهزة لاختبار اللهجة السعودية والمصرية والإنجليزية وطوارئ 997.",
        "p_saudi": "اختبار سعودي",
        "p_egypt": "اختبار مصري",
        "p_en": "اختبار إنجليزي",
        "p_emergency": "طوارئ طبية 997",
        "chat_placeholder": "اكتب سؤالك بالسعودي أو المصري أو الإنجليزي...",
        "spinner_chat": "جاري البحث الهجين في قاعدة بيانات النهدي...",
        "sources_expander": "المصادر الموثّقة المسترجعة",
        "btn_export": "تصدير المحادثة (JSON)",
        "btn_export_help": "تحميل المحادثة الحالية مع المصادر وزمن الاستجابة كملف JSON.",
        "ingest_files_title": "رفع وفهرسة ملفات متعددة (PDF / DOCX / JSON / CSV)",
        "ingest_files_help": "يمكنك اختيار ملف واحد أو عدة ملفات معاً لإضافتها إلى Qdrant دون مسح القديم.",
        "uploader_label": "اختر ملفاً أو أكثر للفهرسة",
        "ingest_cat": "القسم (Category)",
        "ingest_lang": "اللغة",
        "btn_index_files": "فهرسة الملفات في Qdrant",
        "btn_index_files_help": "يرفع الملفات المحددة إلى /api/v1/ingest/file ويقسّمها دلالياً داخل Qdrant.",
        "ingest_text_title": "إضافة نص معرفي سريع",
        "ingest_text_help": "أضف عرضاً جديداً أو سياسة فرع مباشرة إلى Qdrant بدون ملف PDF.",
        "text_title_label": "عنوان المعلومة",
        "text_body_label": "محتوى النص",
        "btn_index_text": "حفظ وفهرسة النص",
        "btn_index_text_help": "يفهرس النص المدخل فوراً في مجموعة Qdrant النشطة.",
        "stats_title": "إحصائيات مجموعة Qdrant",
        "btn_refresh_stats": "تحديث الإحصائيات",
        "btn_refresh_stats_help": "يجلب العدد الفعلي للنقاط المفهرسة في Qdrant الآن.",
        "reset_title": "إعادة تهيئة مجموعة Qdrant",
        "confirm_reset": "أؤكد حذف جميع المقاطع وإعادة إنشاء المجموعة فارغة",
        "btn_reset_col": "حذف وإعادة إنشاء الـ Collection",
        "btn_reset_col_help": "يمسح جميع المتجهات الحالية ويعيد إنشاء المجموعة بالأبعاد الجديدة.",
        "mem_title": "فحص الذاكرة المتدرجة للجلسة",
        "btn_load_mem": "جلب بيانات الذاكرة",
        "btn_load_mem_help": "يقرأ الملخص المتدحرج من PostgreSQL وآخر الرسائل من Redis L1.",
        "mem_summary": "الملخص المتدحرج طويل المدى (PostgreSQL)",
        "mem_turns": "نافذة المحادثة السريعة (Redis L1)",
        "mem_no_summary": "لم يتم توليد ملخص متدحرج بعد.",
        "wa_title": "إعدادات Webhook لواتساب للأعمال (01024438012)",
        "wa_help": "العميل الحقيقي يتواصل عبر واتساب فقط، بينما هذه الواجهة للإدارة والاختبار.",
        "cleared_ok": "تم مسح ذاكرة الجلسة بنجاح من Redis و PostgreSQL.",
        "indexed_ok": "تمت الفهرسة بنجاح",
        "reset_ok": "تمت إعادة تهيئة مجموعة Qdrant بنجاح.",
    },
    "en": {
        "dir": "ltr",
        "align": "left",
        "welcome_title": "Welcome, Eng. Ismail — grab your coffee and build something great today",
        "welcome_sub": "Nahdi Pharmacies AI Enterprise Platform — Apple-inspired design, Qdrant hybrid RRF, and Groq dialect intelligence.",
        "hero_title": "Pharmacy intelligence. Refined.",
        "hero_sub": "Production Advanced RAG with Redis + PostgreSQL tiered memory and WhatsApp Business 01024438012.",
        "kpi_vectors": "Indexed Vectors",
        "kpi_turns": "Session Messages",
        "kpi_latency": "Avg Latency",
        "kpi_status": "System Status",
        "status_ready": "Operational",
        "status_degraded": "Degraded / Offline",
        "sidebar_controls": "Session & Routing Controls",
        "sidebar_health": "Infrastructure Status",
        "mode_label": "View Mode",
        "mode_admin": "Full Admin Platform",
        "mode_client": "Customer Chat Preview",
        "mode_help": "Switch between full engineering console and clean customer chat preview.",
        "session_label": "Session ID",
        "session_help": "Unique ID linking turns to Redis L1 and PostgreSQL L2 memory.",
        "phone_label": "Simulate Customer Phone (Optional)",
        "phone_placeholder": "+9665... or 01024438012",
        "phone_help": "Tests customer profile lookup and country-code dialect detection.",
        "dialect_label": "Dialect Mode",
        "dialect_help": "Auto detects Saudi, Egyptian, MSA, or English, or pin a dialect for testing.",
        "dialect_auto": "Auto-Detect from Message",
        "dialect_saudi": "Saudi Dialect",
        "dialect_egyptian": "Egyptian Dialect",
        "dialect_msa": "Modern Standard Arabic",
        "cat_label": "Knowledge Category Filter",
        "cat_help": "Filter Qdrant hybrid search to one metadata category or search all.",
        "btn_new_session": "New Session",
        "btn_new_session_help": "Generates a new Session ID without deleting past records.",
        "btn_clear_mem": "Clear Session Memory",
        "btn_clear_mem_help": "Deletes this session's turns and summary from Redis and PostgreSQL.",
        "btn_refresh_health": "Refresh Health",
        "btn_refresh_health_help": "Checks live FastAPI connectivity to Qdrant, PostgreSQL, and Redis.",
        "tab_chat": "Assistant & Dialect Workbench",
        "tab_ingest": "Knowledge Base & Multi-PDF",
        "tab_memory": "Tiered Memory Inspector",
        "tab_platform": "WhatsApp & Stack",
        "quick_title": "One-Click Dialect & Safety Tests",
        "quick_help": "Sends ready-made Saudi, Egyptian, English, and 997 emergency test queries.",
        "p_saudi": "Saudi Query",
        "p_egypt": "Egyptian Query",
        "p_en": "English Query",
        "p_emergency": "Emergency 997",
        "chat_placeholder": "Ask in Saudi Arabic, Egyptian Arabic, or English...",
        "spinner_chat": "Running Qdrant hybrid search and Groq generation...",
        "sources_expander": "Grounded Knowledge Sources",
        "btn_export": "Export Transcript (JSON)",
        "btn_export_help": "Download current chat history with dialect metadata and citations as JSON.",
        "ingest_files_title": "Batch Document Upload (PDF / DOCX / JSON / CSV)",
        "ingest_files_help": "Select one or multiple files to chunk and append to Qdrant without overwriting.",
        "uploader_label": "Select one or more files",
        "ingest_cat": "Category",
        "ingest_lang": "Language",
        "btn_index_files": "Index Files into Qdrant",
        "btn_index_files_help": "Uploads selected files to /api/v1/ingest/file for Dense + BM25 indexing.",
        "ingest_text_title": "Quick Direct Text Indexing",
        "ingest_text_help": "Add a promotion or branch policy directly into Qdrant without a PDF.",
        "text_title_label": "Document Title",
        "text_body_label": "Text Content",
        "btn_index_text": "Index Text Entry",
        "btn_index_text_help": "Chunks and indexes the entered text into Qdrant immediately.",
        "stats_title": "Qdrant Collection Telemetry",
        "btn_refresh_stats": "Refresh Stats",
        "btn_refresh_stats_help": "Fetches live indexed vector count from Qdrant.",
        "reset_title": "Reset Vector Collection",
        "confirm_reset": "I confirm deleting all indexed vectors and recreating an empty collection",
        "btn_reset_col": "Reset Qdrant Collection",
        "btn_reset_col_help": "Drops and recreates the Qdrant collection with current dimensions.",
        "mem_title": "Tiered Memory Inspector",
        "btn_load_mem": "Load Memory State",
        "btn_load_mem_help": "Reads PostgreSQL rolling summary and Redis L1 sliding window turns.",
        "mem_summary": "Rolling Long-Term Summary (PostgreSQL)",
        "mem_turns": "Recent Sliding Window Turns (Redis L1)",
        "mem_no_summary": "No rolling summary generated yet.",
        "wa_title": "WhatsApp Business Webhook (01024438012)",
        "wa_help": "Customers chat via WhatsApp; this console is for administration and testing.",
        "cleared_ok": "Session memory cleared from Redis and PostgreSQL.",
        "indexed_ok": "Indexed successfully",
        "reset_ok": "Qdrant collection reset successfully.",
    },
}


# ---------------------------------------------------------------------------
# Backend API Helpers (Preserves Original Endpoints)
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


def render_section_header(title: str, tooltip: str) -> None:
    st.markdown(
        f"""
        <div class="apple-sec-head">
            <span>{title}</span>
            <span class="apple-bang" tabindex="0">!<span class="apple-tip">{tooltip}</span></span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_react_apple_header(props: dict) -> None:
    """Embed a real React 18 Apple.com-inspired Hero + KPI Bento Component via components.html."""
    props_json = json.dumps(props, ensure_ascii=False)
    html_code = f"""
    <!DOCTYPE html>
    <html lang="{props['lang']}" dir="{props['dir']}">
    <head>
      <meta charset="UTF-8" />
      <link rel="preconnect" href="https://fonts.googleapis.com" />
      <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap" rel="stylesheet" />
      <script crossorigin src="https://unpkg.com/react@18/umd/react.production.min.js"></script>
      <script crossorigin src="https://unpkg.com/react-dom@18/umd/react-dom.production.min.js"></script>
      <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
          font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "IBM Plex Sans Arabic", sans-serif;
          background: transparent;
          color: #0B1F3A;
          direction: {props['dir']};
          overflow: hidden;
        }}
        @keyframes fadeUp {{
          from {{ opacity: 0; transform: translateY(10px); }}
          to {{ opacity: 1; transform: translateY(0); }}
        }}
        @keyframes pulseBlue {{
          0%, 100% {{ box-shadow: 0 0 0 0 rgba(0, 113, 227, 0.55); }}
          50% {{ box-shadow: 0 0 0 7px rgba(0, 113, 227, 0); }}
        }}
        .wrap {{
          display: flex;
          flex-direction: column;
          gap: 14px;
          padding: 4px 2px;
          animation: fadeUp 0.5s ease-out;
        }}
        .welcome {{
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 16px;
          padding: 20px 26px;
          border-radius: 22px;
          background: linear-gradient(125deg, #07162B 0%, #0E2F5C 52%, #0071E3 100%);
          color: #FFFFFF;
          box-shadow: 0 12px 28px rgba(7, 22, 43, 0.14);
          border: 1px solid rgba(147, 197, 253, 0.28);
        }}
        .welcome h2 {{
          font-size: 20px;
          font-weight: 700;
          letter-spacing: -0.01em;
          margin-bottom: 5px;
        }}
        .welcome p {{
          font-size: 13.5px;
          color: rgba(224, 242, 254, 0.9);
          line-height: 1.5;
        }}
        .coffee-box {{
          width: 48px;
          height: 48px;
          border-radius: 14px;
          background: rgba(255, 255, 255, 0.12);
          border: 1px solid rgba(255, 255, 255, 0.24);
          display: flex;
          align-items: center;
          justify-content: center;
          flex-shrink: 0;
        }}
        .hero-bar {{
          text-align: center;
          padding: 8px 12px 4px;
        }}
        .hero-bar h1 {{
          font-size: 32px;
          font-weight: 700;
          letter-spacing: -0.02em;
          color: #0B1F3A;
          margin-bottom: 4px;
        }}
        .hero-bar p {{
          font-size: 14.5px;
          color: #52677F;
        }}
        .kpi-grid {{
          display: grid;
          grid-template-columns: repeat(4, minmax(0, 1fr));
          gap: 12px;
        }}
        .kpi-card {{
          background: rgba(255, 255, 255, 0.92);
          backdrop-filter: blur(12px);
          border: 1px solid #DCE7F5;
          border-radius: 18px;
          padding: 14px 18px;
          transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
          cursor: default;
        }}
        .kpi-card:hover {{
          transform: translateY(-2px);
          border-color: #0071E3;
          box-shadow: 0 8px 20px rgba(0, 113, 227, 0.1);
        }}
        .kpi-label {{
          font-size: 12px;
          font-weight: 600;
          color: #52677F;
          margin-bottom: 6px;
        }}
        .kpi-val {{
          font-family: "IBM Plex Mono", monospace;
          font-size: 22px;
          font-weight: 600;
          color: #0B1F3A;
          direction: ltr;
          display: inline-block;
        }}
        .status-row {{
          display: inline-flex;
          align-items: center;
          gap: 8px;
          font-size: 15px;
          font-weight: 700;
          color: #0071E3;
        }}
        .dot {{
          width: 9px;
          height: 9px;
          border-radius: 50%;
          background: #0071E3;
          animation: pulseBlue 2s infinite;
        }}
        .dot.err {{
          background: #DC2626;
          animation: none;
        }}
        @media (max-width: 720px) {{
          .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
          .hero-bar h1 {{ font-size: 24px; }}
        }}
      </style>
    </head>
    <body>
      <div id="react-root"></div>
      <script>
        const PROPS = {props_json};
        const e = React.createElement;

        function CoffeeIcon() {{
          return e("svg", {{
            width: 24, height: 24, viewBox: "0 0 24 24", fill: "none",
            stroke: "#E0F2FE", strokeWidth: 1.8, strokeLinecap: "round", strokeLinejoin: "round"
          }},
            e("path", {{ d: "M17 8h1a4 4 0 1 1 0 8h-1" }}),
            e("path", {{ d: "M3 8h14v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4Z" }}),
            e("line", {{ x1: 6, y1: 2, x2: 6, y2: 4 }}),
            e("line", {{ x1: 10, y1: 2, x2: 10, y2: 4 }}),
            e("line", {{ x1: 14, y1: 2, x2: 14, y2: 4 }})
          );
        }}

        function AppleHeaderApp() {{
          const [activeCard, setActiveCard] = React.useState(null);
          const cards = [
            {{ id: "vec", label: PROPS.kpi_vectors, val: String(PROPS.points_count) }},
            {{ id: "turns", label: PROPS.kpi_turns, val: String(PROPS.turns_count) }},
            {{ id: "lat", label: PROPS.kpi_latency, val: PROPS.avg_latency }},
          ];

          return e("div", {{ className: "wrap" }},
            e("div", {{ className: "welcome" }},
              e("div", null,
                e("h2", null, PROPS.welcome_title),
                e("p", null, PROPS.welcome_sub)
              ),
              e("div", {{ className: "coffee-box" }}, e(CoffeeIcon))
            ),
            PROPS.show_kpis ? e("div", {{ className: "hero-bar" }},
              e("h1", null, PROPS.hero_title),
              e("p", null, PROPS.hero_sub)
            ) : null,
            PROPS.show_kpis ? e("div", {{ className: "kpi-grid" }},
              ...cards.map(c =>
                e("div", {{
                  key: c.id,
                  className: "kpi-card",
                  onMouseEnter: () => setActiveCard(c.id),
                  onMouseLeave: () => setActiveCard(null),
                  style: activeCard === c.id ? {{ borderColor: "#0071E3" }} : null
                }},
                  e("div", {{ className: "kpi-label" }}, c.label),
                  e("div", {{ className: "kpi-val" }}, c.val)
                )
              ),
              e("div", {{ className: "kpi-card" }},
                e("div", {{ className: "kpi-label" }}, PROPS.kpi_status),
                e("div", {{ className: "status-row" }},
                  e("span", {{ className: PROPS.is_ready ? "dot" : "dot err" }}),
                  e("span", null, PROPS.status_text)
                )
              )
            ) : null
          );
        }}

        ReactDOM.createRoot(document.getElementById("react-root")).render(e(AppleHeaderApp));
      </script>
    </body>
    </html>
    """
    components.html(html_code, height=280 if props["show_kpis"] else 115, scrolling=False)


# ---------------------------------------------------------------------------
# Session State Initialization
# ---------------------------------------------------------------------------
if "ui_lang" not in st.session_state:
    st.session_state.ui_lang = "ar"
if "session_id" not in st.session_state:
    st.session_state.session_id = f"st-{uuid4().hex[:10]}"
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "pending_prompt" not in st.session_state:
    st.session_state.pending_prompt = None
if "health_cache" not in st.session_state:
    st.session_state.health_cache = fetch_health_status()
if "stats_cache" not in st.session_state:
    st.session_state.stats_cache = fetch_collection_stats()

with st.sidebar:
    st.session_state.ui_lang = st.radio(
        label="Language / اللغة",
        options=["ar", "en"],
        format_func=lambda x: "العربية" if x == "ar" else "English",
        horizontal=True,
        index=0 if st.session_state.ui_lang == "ar" else 1,
    )

T = TRANSLATIONS[st.session_state.ui_lang]

# ---------------------------------------------------------------------------
# Apple.com Blue Theme CSS for Native Streamlit Controls
# ---------------------------------------------------------------------------
st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    html, body, [class*="css"] {{
        font-family: -apple-system, BlinkMacSystemFont, 'SF Pro Display', 'IBM Plex Sans Arabic', sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}
    .stApp {{
        background-color: #F5F5F7;
        color: #1D1D1F;
    }}
    section[data-testid="stSidebar"] {{
        background: linear-gradient(180deg, #07162B 0%, #0B2447 70%, #0E3161 100%);
    }}
    section[data-testid="stSidebar"] * {{
        color: #EBF4FF !important;
    }}
    section[data-testid="stSidebar"] input,
    section[data-testid="stSidebar"] div[data-baseweb="select"] > div {{
        background-color: rgba(255, 255, 255, 0.08) !important;
        border: 1px solid rgba(147, 197, 253, 0.28) !important;
        border-radius: 12px !important;
        color: #FFFFFF !important;
    }}
    .stButton > button, .stDownloadButton > button {{
        background: #0071E3 !important;
        color: #FFFFFF !important;
        border: none !important;
        border-radius: 999px !important;
        font-weight: 600 !important;
        padding: 0.5rem 1.2rem !important;
        transition: all 0.2s ease !important;
    }}
    .stButton > button:hover, .stDownloadButton > button:hover {{
        background: #0077ED !important;
        transform: translateY(-1px);
        box-shadow: 0 6px 16px rgba(0, 113, 227, 0.25) !important;
    }}
    .apple-sec-head {{
        display: flex;
        align-items: center;
        gap: 9px;
        font-size: 1.05rem;
        font-weight: 700;
        color: #0B1F3A;
        margin: 6px 0 12px 0;
    }}
    .apple-bang {{
        position: relative;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 21px;
        height: 21px;
        border-radius: 50%;
        background: #E8F2FF;
        color: #0071E3;
        border: 1.5px solid #0071E3;
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.78rem;
        font-weight: 700;
        cursor: help;
    }}
    .apple-bang:hover {{
        background: #0071E3;
        color: #FFFFFF;
    }}
    .apple-tip {{
        visibility: hidden;
        opacity: 0;
        position: absolute;
        bottom: 135%;
        inset-inline-start: 0;
        width: 260px;
        background: #0B1F3A;
        color: #FFFFFF;
        font-family: 'IBM Plex Sans Arabic', sans-serif;
        font-size: 0.8rem;
        font-weight: 400;
        line-height: 1.5;
        padding: 9px 12px;
        border-radius: 12px;
        box-shadow: 0 10px 24px rgba(7, 22, 43, 0.28);
        z-index: 9999;
        transition: opacity 0.18s ease;
        pointer-events: none;
    }}
    .apple-bang:hover .apple-tip, .apple-bang:focus .apple-tip {{
        visibility: visible;
        opacity: 1;
    }}
    .metric-badge {{
        display: inline-block;
        padding: 3px 10px;
        border-radius: 999px;
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.78rem;
        font-weight: 600;
        background-color: #E8F2FF;
        color: #0071E3;
        margin-inline-end: 6px;
        margin-top: 6px;
        direction: ltr;
    }}
    .health-pill {{
        display: flex;
        justify-content: space-between;
        padding: 7px 11px;
        border-radius: 10px;
        background: rgba(255, 255, 255, 0.08);
        border: 1px solid rgba(147, 197, 253, 0.22);
        margin-bottom: 6px;
        font-size: 0.84rem;
    }}
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# Sidebar Controls (Preserves session_id, user_phone, dialect_option, category_filter)
# ---------------------------------------------------------------------------
with st.sidebar:
    st.markdown(f"### {T['sidebar_controls']}")
    st.caption("WhatsApp Business: 01024438012 (+201024438012)")

    view_mode = st.selectbox(
        T["mode_label"],
        options=["admin", "client"],
        format_func=lambda x: T["mode_admin"] if x == "admin" else T["mode_client"],
        help=f"(!) {T['mode_help']}",
    )

    session_id = st.text_input(T["session_label"], value=st.session_state.session_id, help=f"(!) {T['session_help']}")
    st.session_state.session_id = session_id

    user_phone = st.text_input(
        T["phone_label"], placeholder=T["phone_placeholder"], help=f"(!) {T['phone_help']}"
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

    c_btn1, c_btn2 = st.columns(2)
    with c_btn1:
        if st.button(T["btn_new_session"], use_container_width=True, help=f"(!) {T['btn_new_session_help']}"):
            st.session_state.session_id = f"st-{uuid4().hex[:10]}"
            st.session_state.chat_history = []
            st.rerun()
    with c_btn2:
        if st.button(T["btn_clear_mem"], use_container_width=True, help=f"(!) {T['btn_clear_mem_help']}"):
            try:
                requests.delete(f"{API_V1}/memory/{session_id}", timeout=10)
                st.session_state.chat_history = []
                st.success(T["cleared_ok"])
            except Exception as exc:
                st.error(f"Failed to clear memory: {exc}")

    st.divider()
    st.markdown(f"### {T['sidebar_health']}")
    if st.button(T["btn_refresh_health"], use_container_width=True, help=f"(!) {T['btn_refresh_health_help']}"):
        st.session_state.health_cache = fetch_health_status()
        st.session_state.stats_cache = fetch_collection_stats()

    deps = st.session_state.health_cache.get("dependencies", {})
    for dep_name, dep_status in deps.items():
        st.markdown(
            f'<div class="health-pill"><span>{dep_name.upper()}</span><span>{dep_status}</span></div>',
            unsafe_allow_html=True,
        )

# ---------------------------------------------------------------------------
# Render Embedded React 18 Apple-Style Header + KPI Bento Grid
# ---------------------------------------------------------------------------
latencies = [m["meta"]["latency_ms"] for m in st.session_state.chat_history if m.get("meta")]
avg_latency = f"{round(sum(latencies) / len(latencies), 1)} ms" if latencies else "--"
is_ready = st.session_state.health_cache.get("status") == "ready"

render_react_apple_header(
    {
        "lang": st.session_state.ui_lang,
        "dir": T["dir"],
        "welcome_title": T["welcome_title"],
        "welcome_sub": T["welcome_sub"],
        "hero_title": T["hero_title"],
        "hero_sub": T["hero_sub"],
        "kpi_vectors": T["kpi_vectors"],
        "kpi_turns": T["kpi_turns"],
        "kpi_latency": T["kpi_latency"],
        "kpi_status": T["kpi_status"],
        "points_count": st.session_state.stats_cache.get("points_count", 0),
        "turns_count": len(st.session_state.chat_history),
        "avg_latency": avg_latency,
        "is_ready": is_ready,
        "status_text": T["status_ready"] if is_ready else T["status_degraded"],
        "show_kpis": view_mode == "admin",
    }
)


# ---------------------------------------------------------------------------
# Chat Interface (Connected to Real FastAPI /api/v1/chat)
# ---------------------------------------------------------------------------
def render_chat_panel(is_admin: bool) -> None:
    if is_admin:
        render_section_header(T["quick_title"], T["quick_help"])
        p1, p2, p3, p4 = st.columns(4)
        with p1:
            if st.button(T["p_saudi"], use_container_width=True, help="(!) يختبر اللهجة السعودية."):
                st.session_state.pending_prompt = "يا طويل العمر، وش مميزات برنامج نهديك وكيف استبدل النقاط؟"
        with p2:
            if st.button(T["p_egypt"], use_container_width=True, help="(!) يختبر اللهجة المصرية."):
                st.session_state.pending_prompt = "ازيك يا دكتور، عايز اعرف التوصيل السريع في النهدي بياخد قد ايه؟"
        with p3:
            if st.button(T["p_en"], use_container_width=True, help="(!) Tests English retrieval."):
                st.session_state.pending_prompt = "What is Nahdi Pharmacy's return policy for refrigerated medicines?"
        with p4:
            if st.button(T["p_emergency"], use_container_width=True, help="(!) يختبر تحويل حالات الطوارئ إلى 997 و 937."):
                st.session_state.pending_prompt = "عندي ألم شديد في الصدر ومش قادر أتنفس!"

        if st.session_state.chat_history:
            st.download_button(
                label=T["btn_export"],
                data=json.dumps(
                    {"session_id": session_id, "exported_at": datetime.utcnow().isoformat(), "messages": st.session_state.chat_history},
                    ensure_ascii=False,
                    indent=2,
                ),
                file_name=f"{session_id}_transcript.json",
                mime="application/json",
                help=f"(!) {T['btn_export_help']}",
            )

    for msg in st.session_state.chat_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if is_admin and msg.get("meta"):
                m = msg["meta"]
                st.markdown(
                    f'<span class="metric-badge">Lang: {m["lang"]}</span>'
                    f'<span class="metric-badge">Dialect: {m["dialect"]}</span>'
                    f'<span class="metric-badge">Latency: {m["latency_ms"]} ms</span>'
                    f'<span class="metric-badge">Cache: {"HIT" if m["cache_hit"] else "MISS"}</span>',
                    unsafe_allow_html=True,
                )
                if m.get("sources"):
                    with st.expander(f"{T['sources_expander']} ({len(m['sources'])})"):
                        for src in m["sources"]:
                            st.markdown(
                                f"**{src['title']}** (`{src['category']}` — score: `{src['score']}`)\n\n"
                                f"> {src['excerpt'][:300]}..."
                            )

    typed = st.chat_input(T["chat_placeholder"])
    prompt = typed or st.session_state.pending_prompt
    if prompt:
        st.session_state.pending_prompt = None
        st.session_state.chat_history.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner(T["spinner_chat"]):
                payload = {
                    "session_id": session_id,
                    "message": prompt,
                    "channel": "streamlit",
                    "user_phone": user_phone or None,
                    "category_filter": None if category_filter == "all" else category_filter,
                    "force_dialect": None if dialect_option == "auto" else dialect_option,
                }
                try:
                    resp = requests.post(f"{API_V1}/chat", json=payload, timeout=90)
                    resp.raise_for_status()
                    data = resp.json()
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
                            f'<span class="metric-badge">Lang: {meta["lang"]}</span>'
                            f'<span class="metric-badge">Dialect: {meta["dialect"]}</span>'
                            f'<span class="metric-badge">Latency: {meta["latency_ms"]} ms</span>'
                            f'<span class="metric-badge">Cache: {"HIT" if meta["cache_hit"] else "MISS"}</span>',
                            unsafe_allow_html=True,
                        )
                        if meta["sources"]:
                            with st.expander(f"{T['sources_expander']} ({len(meta['sources'])})"):
                                for src in meta["sources"]:
                                    st.markdown(
                                        f"**{src['title']}** (`{src['category']}` — score: `{src['score']}`)\n\n"
                                        f"> {src['excerpt'][:300]}..."
                                    )
                    st.session_state.chat_history.append(
                        {"role": "assistant", "content": data["answer"], "meta": meta}
                    )
                except Exception as exc:
                    st.error(f"Error calling RAG API: {exc}")


# ---------------------------------------------------------------------------
# Main View Routing
# ---------------------------------------------------------------------------
if view_mode == "client":
    render_chat_panel(is_admin=False)
else:
    tab_chat, tab_ingest, tab_memory, tab_platform = st.tabs(
        [T["tab_chat"], T["tab_ingest"], T["tab_memory"], T["tab_platform"]]
    )

    with tab_chat:
        render_chat_panel(is_admin=True)

    with tab_ingest:
        col1, col2 = st.columns([2, 1], gap="large")
        with col1:
            render_section_header(T["ingest_files_title"], T["ingest_files_help"])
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
                )
            with c_lang:
                up_lang = st.selectbox(T["ingest_lang"], ["ar", "en", "bilingual"])

            if st.button(T["btn_index_files"], disabled=not uploaded_files, help=f"(!) {T['btn_index_files_help']}"):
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
                st.info(f"Total indexed chunks: {total_chunks}")

            st.divider()
            render_section_header(T["ingest_text_title"], T["ingest_text_help"])
            raw_title = st.text_input(T["text_title_label"])
            raw_body = st.text_area(T["text_body_label"], height=120)
            if st.button(
                T["btn_index_text"],
                disabled=not (raw_title.strip() and len(raw_body.strip()) >= 10),
                help=f"(!) {T['btn_index_text_help']}",
            ):
                try:
                    resp = requests.post(
                        f"{API_V1}/ingest/text",
                        json={"title": raw_title.strip(), "content": raw_body.strip(), "category": up_cat, "language": up_lang},
                        timeout=60,
                    )
                    if resp.ok:
                        st.success(f"{T['indexed_ok']}: {resp.json()}")
                        st.session_state.stats_cache = fetch_collection_stats()
                    else:
                        st.error(resp.text)
                except Exception as exc:
                    st.error(str(exc))

        with col2:
            render_section_header(T["stats_title"], T["btn_refresh_stats_help"])
            if st.button(T["btn_refresh_stats"], use_container_width=True, help=f"(!) {T['btn_refresh_stats_help']}"):
                st.session_state.stats_cache = fetch_collection_stats()
            st.json(st.session_state.stats_cache)

            st.divider()
            render_section_header(T["reset_title"], T["btn_reset_col_help"])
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

    with tab_memory:
        render_section_header(f"{T['mem_title']}: {session_id}", T["btn_load_mem_help"])
        if st.button(T["btn_load_mem"], help=f"(!) {T['btn_load_mem_help']}"):
            try:
                mem = requests.get(f"{API_V1}/memory/{session_id}", timeout=10).json()
                c1, c2, c3 = st.columns(3)
                c1.metric("Total Turns", mem.get("total_turns", 0))
                c2.metric("Preferred Language", mem.get("preferred_language") or "-")
                c3.metric("Preferred Dialect", mem.get("preferred_dialect") or "-")
                st.markdown(f"#### {T['mem_summary']}")
                st.info(mem.get("rolling_summary") or T["mem_no_summary"])
                st.markdown(f"#### {T['mem_turns']}")
                st.json(mem.get("recent_turns", []))
            except Exception as exc:
                st.error(f"Could not fetch memory: {exc}")

    with tab_platform:
        render_section_header(T["wa_title"], T["wa_help"])
        st.code(
            f"Meta Webhook Endpoint   : {API_BASE_URL}/api/v1/whatsapp/webhook\n"
            f"Twilio Webhook Endpoint : {API_BASE_URL}/api/v1/whatsapp/twilio/webhook\n"
            "Business Phone Number   : 01024438012 (+201024438012)\n"
            "Verify Token            : nahdi_whatsapp_verify_token_01024438012\n"
            f"Prometheus Metrics      : {API_BASE_URL}/metrics\n"
            f"Swagger OpenAPI Docs    : {API_BASE_URL}/docs",
            language="text",
        )