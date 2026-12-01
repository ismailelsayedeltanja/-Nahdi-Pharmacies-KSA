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
        "clear_mem": "مسح ذاكرة الجلسة (Redis + PG)",
        "refresh_sys": "فحص الاتصال",
        "tab_chat": "المحادثة وصور الأدوية",
        "tab_ingest": "فهرسة الملفات (Qdrant)",
        "tab_memory": "سجل الذاكرة (20/صفحة)",
        "attach_title": "إرفاق مع الرسالة",
        "attach_type": "اختر نوع المرفق",
        "attach_photo": "صورة دواء (Photo)",
        "attach_file": "ملف نصي (File)",
        "attach_photo_up": "اختر صورة (JPG / PNG / WebP)",
        "attach_file_up": "اختر ملفاً (TXT / MD / JSON / CSV)",
        "attach_ready": "المرفق جاهز — اكتب سؤالك في صندوق المحادثة بالأسفل واضغط Enter",
        "attach_clear": "إزالة المرفق",
        "chat_input": "اكتب سؤالك هنا (سعودي / مصري / إنجليزي)...",
        "sources": "المصادر المسترجعة من Qdrant",
        "upload_files": "رفع ملفات للفهرسة في Qdrant (PDF / DOCX / JSON / CSV / TXT)",
        "btn_index_files": "فهرسة الملفات في Qdrant",
        "stats_head": "إحصائيات Qdrant (Redis Cache)",
        "btn_stats": "تحديث الإحصائيات",
        "btn_reset": "إعادة تهيئة Qdrant",
        "dialog_title": "تأكيد مسح بيانات Qdrant",
        "dialog_body": "هل تود مسح جميع الملفات والبيانات المفهرسة داخل Qdrant والبدء من جديد؟ لا يمكن التراجع عن هذه الخطوة.",
        "dialog_yes": "نعم، امسح الكل",
        "dialog_cancel": "إلغاء",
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
        "clear_mem": "Clear Session Memory (Redis + PG)",
        "refresh_sys": "Check Health",
        "tab_chat": "Chat & Medication Vision",
        "tab_ingest": "Knowledge Ingestion (Qdrant)",
        "tab_memory": "Paginated Memory (20/Page)",
        "attach_title": "Attach to Message",
        "attach_type": "Attachment Type",
        "attach_photo": "Photo",
        "attach_file": "File",
        "attach_photo_up": "Select Photo (JPG / PNG / WebP)",
        "attach_file_up": "Select File (TXT / MD / JSON / CSV)",
        "attach_ready": "Attachment ready — type your question below and press Enter",
        "attach_clear": "Remove Attachment",
        "chat_input": "Type your question (Saudi / Egyptian / English)...",
        "sources": "Retrieved Qdrant Sources",
        "upload_files": "Upload Files to Index in Qdrant (PDF / DOCX / JSON / CSV / TXT)",
        "btn_index_files": "Index Files to Qdrant",
        "stats_head": "Qdrant Stats (Redis Cached)",
        "btn_stats": "Refresh Stats",
        "btn_reset": "Reset Qdrant",
        "dialog_title": "Confirm Qdrant Reset",
        "dialog_body": "Do you want to delete all indexed files and vectors in Qdrant and start clean? This action cannot be undone.",
        "dialog_yes": "Yes, Delete All",
        "dialog_cancel": "Cancel",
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
if "attach_counter" not in st.session_state:
    st.session_state.attach_counter = 0

with st.sidebar:
    st.session_state.lang = st.radio(
        "Language / اللغة",
        ["ar", "en"],
        format_func=lambda x: "العربية" if x == "ar" else "English",
        horizontal=True,
        index=0 if st.session_state.lang == "ar" else 1,
    )

T = TEXT[st.session_state.lang]


@st.dialog(T["dialog_title"])
def confirm_reset_qdrant_dialog() -> None:
    st.write(T["dialog_body"])
    dc1, dc2 = st.columns(2)
    with dc1:
        if st.button(T["dialog_yes"], use_container_width=True):
            try:
                r = requests.delete(f"{API_V1}/ingest/collection", timeout=30)
                if r.ok:
                    st.session_state.stats = get_stats()
                    st.rerun()
                else:
                    st.error(r.text)
            except Exception as exc:
                st.error(str(exc))
    with dc2:
        if st.button(T["dialog_cancel"], use_container_width=True):
            st.rerun()


# --- High-Contrast Engineering CSS ---
st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    html, body, [class*="css"] {{
        font-family: 'IBM Plex Sans Arabic', system-ui, sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}
    .stApp {{ background-color: #F8FAFC !important; color: #0F172A !important; }}

    section[data-testid="stSidebar"] {{
        background-color: #EEF2F7 !important;
        border-inline-end: 1px solid #CBD5E1 !important;
    }}
    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] p,
    section[data-testid="stSidebar"] span,
    section[data-testid="stSidebar"] h1,
    section[data-testid="stSidebar"] h2,
    section[data-testid="stSidebar"] h3 {{
        color: #0F172A !important;
    }}

    input, textarea, div[data-baseweb="select"] > div {{
        background-color: #FFFFFF !important;
        color: #0F172A !important;
        border: 1px solid #94A3B8 !important;
        border-radius: 6px !important;
    }}
    div[data-baseweb="popover"] li, div[data-baseweb="menu"] * {{
        color: #0F172A !important;
        background-color: #FFFFFF !important;
    }}

    .stButton > button {{
        background-color: #0F4C81 !important;
        color: #FFFFFF !important;
        border: 1px solid #0B3A63 !important;
        border-radius: 6px !important;
        font-weight: 600 !important;
        padding: 0.45rem 1rem !important;
    }}
    .stButton > button:hover {{
        background-color: #1D4ED8 !important;
        border-color: #1E40AF !important;
    }}

    .eng-topbar {{
        display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
        background: #FFFFFF; border: 1px solid #CBD5E1; border-inline-start: 4px solid #0F4C81;
        border-radius: 6px; padding: 12px 18px; margin-bottom: 16px;
    }}
    .eng-topbar h2 {{ margin: 0; font-size: 1.15rem; font-weight: 700; color: #0F172A; }}
    .eng-meta-inline {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.82rem; color: #1E40AF; direction: ltr; }}

    /* Distinct Readable Color Boxes */
    .box-user {{
        background: #EFF6FF; border: 1px solid #BFDBFE; border-inline-start: 4px solid #1D4ED8;
        color: #1E3A8A; padding: 12px 15px; border-radius: 6px; margin-bottom: 8px; line-height: 1.65;
    }}
    .box-assistant {{
        background: #FFFFFF; border: 1px solid #CBD5E1; border-inline-start: 4px solid #0F766E;
        color: #0F172A; padding: 14px 16px; border-radius: 6px; margin-bottom: 6px; line-height: 1.7;
    }}
    .box-source {{
        background: #F0FDFA; border: 1px solid #99F6E4; border-inline-start: 3px solid #0F766E;
        color: #115E59; padding: 10px 13px; border-radius: 6px; margin-bottom: 8px; font-size: 0.88rem; line-height: 1.6;
    }}
    .box-summary {{
        background: #FFFBEB; border: 1px solid #FDE68A; border-inline-start: 4px solid #B45309;
        color: #78350F; padding: 12px 15px; border-radius: 6px; margin: 10px 0; line-height: 1.65;
    }}
    .box-vision {{
        background: #EEF2FF; border: 1px solid #C7D2FE; border-inline-start: 4px solid #4338CA;
        color: #312E81; padding: 10px 14px; border-radius: 6px; margin-bottom: 8px; font-size: 0.88rem;
    }}
    .attach-banner {{
        background: #EFF6FF; border: 1px solid #93C5FD; color: #1E3A8A;
        padding: 8px 12px; border-radius: 6px; font-size: 0.86rem; margin-bottom: 8px;
    }}

    .tag-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 12px 0; }}
    .eng-tag {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.76rem; font-weight: 600;
        background: #E2E8F0; color: #0F172A; padding: 2px 8px; border-radius: 4px; direction: ltr;
    }}

    .health-row {{
        display: flex; justify-content: space-between; padding: 6px 10px; margin-bottom: 6px;
        border-radius: 5px; background: #FFFFFF; border: 1px solid #CBD5E1;
        font-family: 'IBM Plex Mono', monospace; font-size: 0.8rem;
    }}
    .st-ok {{ color: #0F766E; font-weight: 700; }}
    .st-err {{ color: #B91C1C; font-weight: 700; }}

    @keyframes skelMove {{ 0% {{ background-position: -350px 0; }} 100% {{ background-position: 350px 0; }} }}
    .eng-skel {{ background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; padding: 14px; margin: 8px 0; }}
    .eng-skel-line {{
        height: 12px; border-radius: 4px; margin-bottom: 9px;
        background: linear-gradient(90deg, #E2E8F0 25%, #F1F5F9 50%, #E2E8F0 75%);
        background-size: 700px 100%; animation: skelMove 1.3s infinite linear;
    }}
    .med-preview {{ max-width: 220px; border: 1px solid #CBD5E1; border-radius: 6px; padding: 6px; background: #FFFFFF; margin-bottom: 8px; }}
    .med-preview img {{ width: 100%; height: auto; border-radius: 4px; display: block; }}
    .med-cap {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; color: #1E40AF; margin-top: 4px; direction: ltr; }}
    </style>
    """,
    unsafe_allow_html=True,
)

# --- Sidebar: Session, Phone, Dialect, Clear Memory, Live Health ---
with st.sidebar:
    st.markdown(f"### {T['sidebar_cfg']}")
    session_id = st.text_input(T["session_id"], value=st.session_state.session_id)
    st.session_state.session_id = session_id

    user_phone = st.text_input(T["phone"], placeholder="+9665... / 01024438012")
    dialect_option = st.selectbox(T["dialect"], ["auto", "saudi", "egyptian", "msa"])

    if st.button(T["clear_mem"], use_container_width=True):
        try:
            requests.delete(f"{API_V1}/memory/{session_id}", timeout=10)
            st.session_state.chat_history = []
            st.session_state.mem_page = 1
            st.success("Memory cleared.")
        except Exception as exc:
            st.error(str(exc))

    st.divider()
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

# --- Top Engineering Bar ---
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

# --- Tab 1: Chat with ChatGPT/Gemini-Style (+) Attachment Button ---
with tab_chat:
    # Render conversation history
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
                            f'<div class="box-source"><strong>{s["title"]}</strong> [{s["score"]}]<br/>{s["excerpt"][:320]}</div>',
                            unsafe_allow_html=True,
                        )

    # ChatGPT / Gemini-style (+) Popover for Photo or File (No PDF)
    attached_photo = None
    attached_file = None
    p_col, info_col = st.columns([1, 11])
    with p_col:
        with st.popover("+", use_container_width=True):
            st.markdown(f"**{T['attach_title']}**")
            kind = st.radio(
                T["attach_type"],
                ["photo", "file"],
                format_func=lambda x: T["attach_photo"] if x == "photo" else T["attach_file"],
                horizontal=True,
                key=f"attach_kind_{st.session_state.attach_counter}",
            )
            if kind == "photo":
                attached_photo = st.file_uploader(
                    T["attach_photo_up"],
                    type=["jpg", "jpeg", "png", "webp"],
                    key=f"chat_photo_{st.session_state.attach_counter}",
                )
            else:
                attached_file = st.file_uploader(
                    T["attach_file_up"],
                    type=["txt", "md", "json", "csv"],
                    key=f"chat_file_{st.session_state.attach_counter}",
                )

    with info_col:
        if attached_photo is not None:
            st.markdown(
                f'<div class="attach-banner"><strong>Photo:</strong> {attached_photo.name} — {T["attach_ready"]}</div>',
                unsafe_allow_html=True,
            )
        elif attached_file is not None:
            st.markdown(
                f'<div class="attach-banner"><strong>File:</strong> {attached_file.name} — {T["attach_ready"]}</div>',
                unsafe_allow_html=True,
            )

    prompt = st.chat_input(T["chat_input"])
    if prompt:
        display_user_text = prompt
        if attached_photo is not None:
            display_user_text = f"[Photo: {attached_photo.name}] {prompt}"
        elif attached_file is not None:
            display_user_text = f"[File: {attached_file.name}] {prompt}"

        st.session_state.chat_history.append({"role": "user", "content": display_user_text})
        st.markdown(f'<div class="box-user"><strong>USER:</strong> {display_user_text}</div>', unsafe_allow_html=True)

        slot = st.empty()
        slot.markdown(SKELETON_HTML, unsafe_allow_html=True)

        try:
            if attached_photo is not None:
                resp = requests.post(
                    f"{API_V1}/chat/vision",
                    files={"image": (attached_photo.name, attached_photo.getvalue(), attached_photo.type or "image/jpeg")},
                    data={
                        "message": prompt,
                        "session_id": session_id,
                        "channel": "streamlit",
                        "user_phone": user_phone or "",
                        "category_filter": "",
                        "force_dialect": "" if dialect_option == "auto" else dialect_option,
                    },
                    timeout=90,
                )
            else:
                final_message = prompt
                if attached_file is not None:
                    file_text = attached_file.getvalue().decode("utf-8", errors="ignore")[:3000]
                    final_message = f"{prompt}\n\n[Attached File: {attached_file.name}]\n{file_text}"

                resp = requests.post(
                    f"{API_V1}/chat",
                    json={
                        "session_id": session_id,
                        "message": final_message,
                        "channel": "streamlit",
                        "user_phone": user_phone or None,
                        "category_filter": None,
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
                        "vision_label": data.get("vision_extracted_label"),
                        "image_opt": data.get("image_optimization"),
                    },
                }
            )
            # Reset attachment widget cleanly after sending
            if attached_photo is not None or attached_file is not None:
                st.session_state.attach_counter += 1
            st.rerun()
        except Exception as exc:
            slot.empty()
            st.error(f"API Error: {exc}")

# --- Tab 2: Simplified File-Only Qdrant Ingestion + Confirmation Dialog Reset ---
with tab_ingest:
    c1, c2 = st.columns([2, 1], gap="large")
    with c1:
        files = st.file_uploader(
            T["upload_files"],
            type=["pdf", "docx", "json", "csv", "md", "txt"],
            accept_multiple_files=True,
        )
        if st.button(T["btn_index_files"], disabled=not files):
            bar = st.progress(0)
            total = 0
            for idx, f in enumerate(files, start=1):
                r = requests.post(
                    f"{API_V1}/ingest/file",
                    files={"file": (f.name, f.getvalue())},
                    data={"category": "general", "language": "bilingual"},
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

    with c2:
        st.subheader(T["stats_head"])
        b_stat, b_rst = st.columns(2)
        with b_stat:
            if st.button(T["btn_stats"], use_container_width=True):
                st.session_state.stats = get_stats()
        with b_rst:
            if st.button(T["btn_reset"], use_container_width=True):
                confirm_reset_qdrant_dialog()
        st.json(st.session_state.stats)

# --- Tab 3: Server-Side Paginated Memory (20/Page + Skeleton) ---
with tab_memory:
    n1, n2, n3 = st.columns([1, 2, 1])
    with n1:
        go_prev = st.button(T["mem_prev"], use_container_width=True)
    with n2:
        go_load = st.button(T["mem_load"], use_container_width=True)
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