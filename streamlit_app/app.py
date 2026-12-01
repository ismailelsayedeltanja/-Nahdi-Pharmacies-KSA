"""Nahdi Pharmacies Production Advanced RAG — Minimalist Engineering Workbench (Streamlit).

Design principles:
- Pure functional engineering console: zero decorative clutter, zero unused buttons, zero emojis.
- High-contrast, distinct text and background colors per box type so every word is 100% readable
  in inputs, dropdowns, chat messages, sources, vision readouts, and memory panels.
- Full Production v2 wiring: /chat, /chat/vision (WebP + lazy loading), /ingest/file (multi-PDF),
  /ingest/text, /ingest/stats (Redis cached), /memory/{id}/messages (20/page pagination),
  and Skeleton Loading shimmer placeholders.

UI palette (teal pharmacy console):
  canvas #F3F6F5 | surface #FFFFFF | ink #10282C | primary teal #0B7A75 | deep teal #0C3B3F
  user #3C5BA9 | vision #6A4FB3 | summary amber #C9822B | danger #B3261E
"""

from __future__ import annotations

import os
from uuid import uuid4

import requests
import streamlit as st

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")
API_V1 = f"{API_BASE_URL}/api/v1"

st.set_page_config(
    page_title="Nahdi RAG | Engineering Console",
    page_icon=None,
    layout="wide",
    initial_sidebar_state="expanded",
)

TEXT = {
    "ar": {
        "dir": "rtl",
        "align": "right",
        "title": "Nahdi Advanced RAG — لوحة التحكم الهندسية",
        "sidebar_cfg": "إعدادات الجلسة والبحث",
        "sidebar_health": "حالة الخدمات",
        "session_id": "Session ID",
        "phone": "رقم هاتف العميل (اختياري)",
        "dialect": "اللهجة",
        "category": "القسم (Category)",
        "clear_mem": "مسح ذاكرة الجلسة (Redis + PG)",
        "refresh_sys": "فحص الاتصال",
        "tab_chat": "المحادثة وصور الأدوية",
        "tab_ingest": "فهرسة الملفات (Qdrant)",
        "tab_memory": "سجل الذاكرة (20/صفحة)",
        "vision_exp": "استفسار بصورة دواء (/api/v1/chat/vision)",
        "vision_file": "صورة عبوة الدواء (JPG / PNG / WebP)",
        "vision_q": "السؤال حول الدواء",
        "vision_default": "ما هو هذا الدواء وما استخدامه وأهم التنبيهات؟",
        "vision_send": "إرسال الصورة والتحليل",
        "chat_input": "أدخل السؤال هنا (سعودي / مصري / إنجليزي)...",
        "sources": "المصادر المسترجعة من Qdrant",
        "upload_files": "رفع ملفات (PDF / DOCX / JSON / CSV / TXT)",
        "btn_index_files": "فهرسة الملفات في Qdrant",
        "raw_title": "عنوان النص",
        "raw_body": "محتوى النص",
        "btn_index_text": "فهرسة النص مباشرة",
        "stats_head": "إحصائيات Qdrant (Redis Cache)",
        "btn_stats": "تحديث الإحصائيات",
        "confirm_reset": "تأكيد حذف وإعادة إنشاء الـ Collection",
        "btn_reset": "إعادة تهيئة Qdrant",
        "mem_prev": "السابق",
        "mem_load": "تحميل الصفحة",
        "mem_next": "التالي",
        "mem_summary": "الملخص المتدحرج (PostgreSQL L2)",
        "no_summary": "لا يوجد ملخص متدحرج لهذه الجلسة بعد.",
    },
    "en": {
        "dir": "ltr",
        "align": "left",
        "title": "Nahdi Advanced RAG — Engineering Console",
        "sidebar_cfg": "Session & Retrieval Config",
        "sidebar_health": "Service Health",
        "session_id": "Session ID",
        "phone": "Customer Phone (Optional)",
        "dialect": "Dialect",
        "category": "Category Filter",
        "clear_mem": "Clear Session Memory (Redis + PG)",
        "refresh_sys": "Check Health",
        "tab_chat": "Chat & Medication Vision",
        "tab_ingest": "Knowledge Ingestion (Qdrant)",
        "tab_memory": "Paginated Memory (20/Page)",
        "vision_exp": "Medication Photo Query (/api/v1/chat/vision)",
        "vision_file": "Medication Image (JPG / PNG / WebP)",
        "vision_q": "Question about this medication",
        "vision_default": "What is this medication used for and what are the precautions?",
        "vision_send": "Analyze Image & Query RAG",
        "chat_input": "Enter query (Saudi / Egyptian / English)...",
        "sources": "Retrieved Qdrant Sources",
        "upload_files": "Upload Files (PDF / DOCX / JSON / CSV / TXT)",
        "btn_index_files": "Index Files to Qdrant",
        "raw_title": "Document Title",
        "raw_body": "Document Text",
        "btn_index_text": "Index Raw Text",
        "stats_head": "Qdrant Collection Stats (Redis Cached)",
        "btn_stats": "Refresh Stats",
        "confirm_reset": "Confirm dropping and recreating collection",
        "btn_reset": "Reset Qdrant Collection",
        "mem_prev": "Previous",
        "mem_load": "Load Page",
        "mem_next": "Next",
        "mem_summary": "Rolling Summary (PostgreSQL L2)",
        "no_summary": "No rolling summary generated yet.",
    },
}

SKELETON_HTML = """
<div class="eng-skel">
  <div class="eng-skel-line" style="width:78%"></div>
  <div class="eng-skel-line" style="width:94%"></div>
  <div class="eng-skel-line" style="width:55%"></div>
</div>
"""


def get_health() -> dict:
    try:
        return requests.get(f"{API_V1}/health/ready", timeout=5).json()
    except Exception:
        return {"status": "offline", "dependencies": {"qdrant": "down", "postgres": "down", "redis": "down"}}


def get_stats() -> dict:
    try:
        r = requests.get(f"{API_V1}/ingest/stats", timeout=6)
        if r.ok:
            return r.json()
    except Exception:
        pass
    return {"collection_name": "nahdi_pharmacy_kb", "points_count": 0, "status": "unavailable"}


def get_categories() -> list[str]:
    try:
        r = requests.get(f"{API_V1}/ingest/categories", timeout=5)
        if r.ok:
            return r.json().get("categories", [])
    except Exception:
        pass
    return ["general", "branches", "otc", "skincare", "baby_care", "nuhdeek", "delivery", "wasfaty", "policy"]


# --- Session State ---
if "lang" not in st.session_state:
    st.session_state.lang = "ar"
if "session_id" not in st.session_state:
    st.session_state.session_id = f"eng-{uuid4().hex[:8]}"
if "chat_history" not in st.session_state:
    st.session_state.chat_history = []
if "mem_page" not in st.session_state:
    st.session_state.mem_page = 1
if "health" not in st.session_state:
    st.session_state.health = get_health()
if "stats" not in st.session_state:
    st.session_state.stats = get_stats()
if "categories" not in st.session_state:
    st.session_state.categories = get_categories()

with st.sidebar:
    st.session_state.lang = st.radio(
        "Language / اللغة",
        ["ar", "en"],
        format_func=lambda x: "العربية" if x == "ar" else "English",
        horizontal=True,
        index=0 if st.session_state.lang == "ar" else 1,
    )

T = TEXT[st.session_state.lang]

# --- Teal Engineering Theme (high contrast in every box) ---
st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    :root {{
        --canvas: #F3F6F5;
        --surface: #FFFFFF;
        --ink: #10282C;
        --muted: #4A6366;
        --line: #D3DEDC;
        --line-strong: #9DB3B0;
        --teal: #0B7A75;
        --teal-hover: #086661;
        --teal-deep: #0C3B3F;
        --teal-soft: #E3EFED;
        --danger: #B3261E;
        --danger-soft: #FCEDEC;
    }}

    html, body, [class*="css"] {{
        font-family: 'IBM Plex Sans Arabic', system-ui, sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}

    .stApp {{ background-color: var(--canvas) !important; color: var(--ink) !important; }}
    .stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp label, .stApp p {{ color: var(--ink); }}
    header[data-testid="stHeader"] {{ background: transparent !important; }}
    .block-container {{ padding-top: 2rem !important; max-width: 1280px; }}

    /* Sidebar */
    section[data-testid="stSidebar"] {{
        background-color: var(--teal-soft) !important;
        border-inline-end: 1px solid var(--line-strong) !important;
    }}
    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] p,
    section[data-testid="stSidebar"] h1,
    section[data-testid="stSidebar"] h2,
    section[data-testid="stSidebar"] h3 {{ color: var(--ink) !important; }}
    section[data-testid="stSidebar"] h3 {{
        font-size: 1rem; font-weight: 700;
        padding-bottom: 6px; border-bottom: 2px solid var(--teal);
    }}

    /* Inputs */
    input, textarea, div[data-baseweb="select"] > div {{
        background-color: var(--surface) !important;
        color: var(--ink) !important;
        border: 1px solid var(--line-strong) !important;
        border-radius: 8px !important;
    }}
    input:focus, textarea:focus {{ border-color: var(--teal) !important; box-shadow: 0 0 0 2px rgba(11,122,117,.22) !important; }}
    div[data-baseweb="popover"] li, div[data-baseweb="menu"] * {{
        color: var(--ink) !important;
        background-color: var(--surface) !important;
    }}
    div[data-baseweb="popover"] li:hover {{ background-color: var(--teal-soft) !important; }}

    /* File uploader */
    div[data-testid="stFileUploaderDropzone"] {{
        background: var(--surface) !important;
        border: 1.5px dashed var(--teal) !important;
        border-radius: 10px !important;
        color: var(--ink) !important;
    }}
    div[data-testid="stFileUploaderDropzone"] * {{ color: var(--ink) !important; }}
    div[data-testid="stFileUploaderDropzone"] button {{
        background: var(--surface) !important;
        border: 1px solid var(--teal) !important;
        color: var(--teal) !important;
    }}

    /* Buttons: primary = filled teal, secondary = outlined, destructive = red outline */
    .stButton > button {{
        border-radius: 8px !important;
        font-weight: 600 !important;
        padding: 0.5rem 1rem !important;
        transition: background-color .15s ease, border-color .15s ease;
    }}
    .stButton > button[kind="primary"],
    .stButton > button[data-testid="stBaseButton-primary"] {{
        background-color: var(--teal) !important;
        border: 1px solid var(--teal) !important;
        color: #FFFFFF !important;
    }}
    .stButton > button[kind="primary"]:hover,
    .stButton > button[data-testid="stBaseButton-primary"]:hover {{
        background-color: var(--teal-hover) !important;
        border-color: var(--teal-hover) !important;
    }}
    .stButton > button[kind="secondary"],
    .stButton > button[data-testid="stBaseButton-secondary"] {{
        background-color: var(--surface) !important;
        border: 1px solid var(--teal) !important;
        color: var(--teal) !important;
    }}
    .stButton > button[kind="secondary"]:hover,
    .stButton > button[data-testid="stBaseButton-secondary"]:hover {{
        background-color: var(--teal-soft) !important;
    }}
    .stButton > button p {{ color: inherit !important; }}
    .st-key-btn_clear_mem button, .st-key-btn_reset button {{
        background-color: var(--surface) !important;
        border: 1px solid var(--danger) !important;
        color: var(--danger) !important;
    }}
    .st-key-btn_clear_mem button:hover, .st-key-btn_reset button:hover {{
        background-color: var(--danger-soft) !important;
    }}
    .stButton > button:disabled {{
        background-color: #E4EBEA !important;
        border-color: var(--line) !important;
        color: #7A9092 !important;
        opacity: 1 !important;
    }}

    /* Tabs */
    div[data-baseweb="tab-list"] {{ gap: 6px; border-bottom: 1px solid var(--line-strong); }}
    button[data-baseweb="tab"] {{ color: var(--muted) !important; font-weight: 600; }}
    button[data-baseweb="tab"][aria-selected="true"] {{ color: var(--teal) !important; }}
    div[data-baseweb="tab-highlight"] {{ background-color: var(--teal) !important; height: 3px !important; }}

    /* Expanders, metrics, alerts, progress */
    div[data-testid="stExpander"] {{
        background: var(--surface);
        border: 1px solid var(--line) !important;
        border-radius: 10px !important;
    }}
    div[data-testid="stExpander"] summary, div[data-testid="stExpander"] summary * {{ color: var(--ink) !important; font-weight: 600; }}
    div[data-testid="stMetric"] {{
        background: var(--surface);
        border: 1px solid var(--line);
        border-radius: 10px;
        padding: 10px 14px;
    }}
    div[data-testid="stMetric"] * {{ color: var(--ink) !important; }}
    div[data-testid="stAlert"] {{
        background: var(--surface) !important;
        border: 1px solid var(--line-strong) !important;
        border-inline-start: 4px solid var(--teal) !important;
        border-radius: 8px !important;
    }}
    div[data-testid="stAlert"] * {{ color: var(--ink) !important; }}
    .stProgress > div > div > div > div {{ background-color: var(--teal) !important; }}

    /* Top bar (the one bold element) */
    .eng-topbar {{
        display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
        background: var(--teal-deep);
        border-radius: 10px;
        padding: 16px 22px;
        margin-bottom: 18px;
    }}
    .eng-topbar h2 {{ margin: 0; font-size: 1.2rem; font-weight: 700; color: #FFFFFF !important; }}
    .eng-meta-inline {{
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.82rem; color: #A9E3DC; direction: ltr;
    }}

    /* Message and info boxes */
    .box-user {{
        background: #E8EEF9; border: 1px solid #C3CFEA; border-inline-start: 4px solid #3C5BA9;
        color: #1F2E57; padding: 12px 15px; border-radius: 8px; margin-bottom: 8px; line-height: 1.65;
    }}
    .box-assistant {{
        background: var(--surface); border: 1px solid var(--line); border-inline-start: 4px solid var(--teal);
        color: var(--ink); padding: 14px 16px; border-radius: 8px; margin-bottom: 6px; line-height: 1.7;
    }}
    .box-source {{
        background: #EAF5F3; border: 1px solid #BFDDD9; border-inline-start: 3px solid var(--teal);
        color: #124A47; padding: 10px 13px; border-radius: 8px; margin-bottom: 8px;
        font-size: 0.88rem; line-height: 1.6;
    }}
    .box-summary {{
        background: #FFF6E5; border: 1px solid #F0D9A8; border-inline-start: 4px solid #C9822B;
        color: #6B4311; padding: 12px 15px; border-radius: 8px; margin: 10px 0; line-height: 1.65;
    }}
    .box-vision {{
        background: #EFEAF8; border: 1px solid #D3C8EC; border-inline-start: 4px solid #6A4FB3;
        color: #3A2A6B; padding: 10px 14px; border-radius: 8px; margin-bottom: 8px; font-size: 0.88rem;
    }}

    /* Telemetry tags */
    .tag-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 12px 0; }}
    .eng-tag {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.76rem; font-weight: 600;
        background: #DDE8E6; color: var(--ink); padding: 2px 8px; border-radius: 4px; direction: ltr;
    }}

    /* Health rows */
    .health-row {{
        display: flex; justify-content: space-between; padding: 7px 10px; margin-bottom: 6px;
        border-radius: 8px; background: var(--surface); border: 1px solid var(--line);
        font-family: 'IBM Plex Mono', monospace; font-size: 0.8rem; color: var(--ink);
    }}
    .st-ok {{ color: var(--teal); font-weight: 700; }}
    .st-err {{ color: var(--danger); font-weight: 700; }}

    /* Skeleton shimmer */
    @keyframes skelMove {{
        0% {{ background-position: -350px 0; }}
        100% {{ background-position: 350px 0; }}
    }}
    .eng-skel {{
        background: var(--surface); border: 1px solid var(--line); border-radius: 8px;
        padding: 14px; margin: 8px 0;
    }}
    .eng-skel-line {{
        height: 12px; border-radius: 4px; margin-bottom: 9px;
        background: linear-gradient(90deg, #DDE8E6 25%, #F1F6F5 50%, #DDE8E6 75%);
        background-size: 700px 100%;
        animation: skelMove 1.3s infinite linear;
    }}
    @media (prefers-reduced-motion: reduce) {{ .eng-skel-line {{ animation: none; }} }}

    .med-preview {{
        max-width: 220px; border: 1px solid var(--line); border-radius: 8px; padding: 6px;
        background: var(--surface); margin-bottom: 8px;
    }}
    .med-preview img {{ width: 100%; height: auto; border-radius: 4px; display: block; }}
    .med-cap {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; color: var(--teal);
        margin-top: 4px; direction: ltr;
    }}
    </style>
    """,
    unsafe_allow_html=True,
)

# --- Sidebar: Strictly Functional Controls Only ---
with st.sidebar:
    st.markdown(f"### {T['sidebar_cfg']}")
    session_id = st.text_input(T["session_id"], value=st.session_state.session_id)
    st.session_state.session_id = session_id

    user_phone = st.text_input(T["phone"], placeholder="+9665... / 01024438012")
    dialect_option = st.selectbox(T["dialect"], ["auto", "saudi", "egyptian", "msa"])
    category_filter = st.selectbox(T["category"], ["all", *st.session_state.categories])

    if st.button(T["clear_mem"], use_container_width=True, key="btn_clear_mem"):
        try:
            requests.delete(f"{API_V1}/memory/{session_id}", timeout=10)
            st.session_state.chat_history = []
            st.session_state.mem_page = 1
            st.success("Memory cleared.")
        except Exception as exc:
            st.error(str(exc))

    st.markdown(f"### {T['sidebar_health']}")
    if st.button(T["refresh_sys"], use_container_width=True):
        st.session_state.health = get_health()
        st.session_state.stats = get_stats()

    for dep, val in st.session_state.health.get("dependencies", {}).items():
        cls = "st-ok" if val == "ok" else "st-err"
        st.markdown(
            f'<div class="health-row"><span>{dep.upper()}</span><span class="{cls}">{val}</span></div>',
            unsafe_allow_html=True,
        )

# --- Compact Technical Top Bar ---
st.markdown(
    f"""
    <div class="eng-topbar">
        <h2>{T["title"]}</h2>
        <div class="eng-meta-inline">
            Vectors: {st.session_state.stats.get("points_count", 0)} | Session: {session_id} | WhatsApp: 01024438012
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

tab_chat, tab_ingest, tab_memory = st.tabs([T["tab_chat"], T["tab_ingest"], T["tab_memory"]])

# --- Tab 1: Chat + Medication Vision ---
with tab_chat:
    with st.expander(T["vision_exp"], expanded=False):
        vc1, vc2 = st.columns([1, 2])
        with vc1:
            med_photo = st.file_uploader(T["vision_file"], type=["jpg", "jpeg", "png", "webp"], key="med_img")
        with vc2:
            med_q = st.text_input(T["vision_q"], value=T["vision_default"], key="med_q")
            if st.button(T["vision_send"], disabled=med_photo is None, type="primary"):
                st.session_state.chat_history.append({"role": "user", "content": f"[{med_photo.name}] {med_q}"})
                slot = st.empty()
                slot.markdown(SKELETON_HTML, unsafe_allow_html=True)
                try:
                    resp = requests.post(
                        f"{API_V1}/chat/vision",
                        files={"image": (med_photo.name, med_photo.getvalue(), med_photo.type or "image/jpeg")},
                        data={
                            "message": med_q,
                            "session_id": session_id,
                            "channel": "streamlit",
                            "user_phone": user_phone or "",
                            "category_filter": "" if category_filter == "all" else category_filter,
                            "force_dialect": "" if dialect_option == "auto" else dialect_option,
                        },
                        timeout=90,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    slot.empty()
                    st.session_state.chat_history.append(
                        {
                            "role": "assistant",
                            "content": data["answer"],
                            "meta": {
                                "lang": data["detected_language"],
                                "dialect": data["detected_dialect"],
                                "latency_ms": data["latency_ms"],
                                "cache_hit": data["cache_hit"],
                                "sources": data.get("sources", []),
                                "vision_label": data.get("vision_extracted_label"),
                                "image_opt": data.get("image_optimization"),
                            },
                        }
                    )
                    st.rerun()
                except Exception as exc:
                    slot.empty()
                    st.error(f"Vision Error: {exc}")

    for msg in st.session_state.chat_history:
        if msg["role"] == "user":
            st.markdown(f'<div class="box-user"><strong>USER:</strong> {msg["content"]}</div>', unsafe_allow_html=True)
        else:
            m = msg.get("meta") or {}
            img_opt = m.get("image_opt")
            if img_opt and img_opt.get("thumbnail_data_uri"):
                st.markdown(
                    f"""
                    <div class="med-preview">
                        <img src="{img_opt['thumbnail_data_uri']}" loading="lazy" decoding="async" alt="Medication" />
                        <div class="med-cap">WebP {img_opt.get('compressed_kb')}KB (-{img_opt.get('saved_pct')}%)</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            if m.get("vision_label"):
                st.markdown(
                    f'<div class="box-vision"><strong>VISION EXTRACTED:</strong> {m["vision_label"]}</div>',
                    unsafe_allow_html=True,
                )
            st.markdown(f'<div class="box-assistant">{msg["content"]}</div>', unsafe_allow_html=True)
            st.markdown(
                f"""
                <div class="tag-row">
                    <span class="eng-tag">LANG:{m.get("lang")}</span>
                    <span class="eng-tag">DIALECT:{m.get("dialect")}</span>
                    <span class="eng-tag">LATENCY:{m.get("latency_ms")}ms</span>
                    <span class="eng-tag">CACHE:{"HIT" if m.get("cache_hit") else "MISS"}</span>
                </div>
                """,
                unsafe_allow_html=True,
            )
            if m.get("sources"):
                with st.expander(f"{T['sources']} ({len(m['sources'])})"):
                    for s in m["sources"]:
                        st.markdown(
                            f'<div class="box-source"><strong>{s["title"]}</strong> [{s["category"]} | {s["score"]}]<br/>{s["excerpt"][:320]}</div>',
                            unsafe_allow_html=True,
                        )

    prompt = st.chat_input(T["chat_input"])
    if prompt:
        st.session_state.chat_history.append({"role": "user", "content": prompt})
        st.markdown(f'<div class="box-user"><strong>USER:</strong> {prompt}</div>', unsafe_allow_html=True)
        slot = st.empty()
        slot.markdown(SKELETON_HTML, unsafe_allow_html=True)
        try:
            resp = requests.post(
                f"{API_V1}/chat",
                json={
                    "session_id": session_id,
                    "message": prompt,
                    "channel": "streamlit",
                    "user_phone": user_phone or None,
                    "category_filter": None if category_filter == "all" else category_filter,
                    "force_dialect": None if dialect_option == "auto" else dialect_option,
                },
                timeout=90,
            )
            resp.raise_for_status()
            data = resp.json()
            slot.empty()
            st.session_state.chat_history.append(
                {
                    "role": "assistant",
                    "content": data["answer"],
                    "meta": {
                        "lang": data["detected_language"],
                        "dialect": data["detected_dialect"],
                        "latency_ms": data["latency_ms"],
                        "cache_hit": data["cache_hit"],
                        "sources": data.get("sources", []),
                    },
                }
            )
            st.rerun()
        except Exception as exc:
            slot.empty()
            st.error(f"API Error: {exc}")

# --- Tab 2: Knowledge Ingestion ---
with tab_ingest:
    c1, c2 = st.columns([2, 1], gap="large")
    with c1:
        files = st.file_uploader(
            T["upload_files"],
            type=["pdf", "docx", "json", "csv", "md", "txt"],
            accept_multiple_files=True,
        )
        fc1, fc2 = st.columns(2)
        with fc1:
            up_cat = st.selectbox(T["category"], st.session_state.categories, key="ing_cat")
        with fc2:
            up_lang = st.selectbox("Document Language", ["ar", "en", "bilingual"], key="ing_lang")

        if st.button(T["btn_index_files"], disabled=not files, type="primary"):
            bar = st.progress(0)
            total = 0
            for idx, f in enumerate(files, start=1):
                r = requests.post(
                    f"{API_V1}/ingest/file",
                    files={"file": (f.name, f.getvalue())},
                    data={"category": up_cat, "language": up_lang},
                    timeout=180,
                )
                if r.ok:
                    cnt = int(r.json().get("chunks_indexed", 0))
                    total += cnt
                    st.success(f"{f.name}: {cnt} chunks indexed")
                else:
                    st.error(f"{f.name}: {r.text}")
                bar.progress(int((idx / len(files)) * 100))
            st.session_state.stats = get_stats()
            st.info(f"Batch complete: {total} total chunks indexed.")

        st.divider()
        raw_t = st.text_input(T["raw_title"])
        raw_b = st.text_area(T["raw_body"], height=110)
        if st.button(
            T["btn_index_text"],
            disabled=not (raw_t.strip() and len(raw_b.strip()) >= 10),
            type="primary",
        ):
            r = requests.post(
                f"{API_V1}/ingest/text",
                json={"title": raw_t.strip(), "content": raw_b.strip(), "category": up_cat, "language": up_lang},
                timeout=60,
            )
            if r.ok:
                st.success(f"Indexed: {r.json()}")
                st.session_state.stats = get_stats()
            else:
                st.error(r.text)

    with c2:
        # Stats refresh automatically after every indexing action and via the sidebar health check,
        # so the duplicate "Refresh Stats" button was removed.
        st.subheader(T["stats_head"])
        st.json(st.session_state.stats)

        st.divider()
        confirm = st.checkbox(T["confirm_reset"])
        if st.button(T["btn_reset"], disabled=not confirm, use_container_width=True, key="btn_reset"):
            r = requests.delete(f"{API_V1}/ingest/collection", timeout=30)
            if r.ok:
                st.session_state.stats = get_stats()
                st.success("Collection recreated.")
            else:
                st.error(r.text)

# --- Tab 3: Server-Side Paginated Memory (20/Page + Skeleton) ---
with tab_memory:
    n1, n2, n3 = st.columns([1, 2, 1])
    with n1:
        go_prev = st.button(T["mem_prev"], use_container_width=True)
    with n2:
        go_load = st.button(T["mem_load"], use_container_width=True, type="primary")
    with n3:
        go_next = st.button(T["mem_next"], use_container_width=True)

    if go_prev and st.session_state.mem_page > 1:
        st.session_state.mem_page -= 1
    if go_next:
        st.session_state.mem_page += 1

    if go_load or go_prev or go_next:
        mslot = st.empty()
        mslot.markdown(SKELETON_HTML, unsafe_allow_html=True)
        try:
            mem = requests.get(f"{API_V1}/memory/{session_id}", timeout=10).json()
            pg = requests.get(
                f"{API_V1}/memory/{session_id}/messages",
                params={"page": st.session_state.mem_page, "page_size": 20},
                timeout=10,
            ).json()
            mslot.empty()

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Total Rows", pg.get("total", 0))
            m2.metric("Page", f"{pg.get('page', 1)} / {pg.get('total_pages', 1)}")
            m3.metric("Language", mem.get("preferred_language") or "-")
            m4.metric("Dialect", mem.get("preferred_dialect") or "-")

            summary_text = mem.get("rolling_summary") or T["no_summary"]
            st.markdown(
                f'<div class="box-summary"><strong>{T["mem_summary"]}:</strong><br/>{summary_text}</div>',
                unsafe_allow_html=True,
            )
            st.json(pg.get("items", []))
        except Exception as exc:
            mslot.empty()
            st.error(f"Memory fetch failed: {exc}")
