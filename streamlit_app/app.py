from __future__ import annotations

import html
import os
import time
from uuid import uuid4

import requests
import streamlit as st

try:
    from tqdm import tqdm as _tqdm
except ImportError:
    _tqdm = None

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")
API_V1 = f"{API_BASE_URL}/api/v1"

st.set_page_config(
    page_title="Control Panel Mr ismail",
    page_icon=None,
    layout="wide",
    initial_sidebar_state="expanded",
)

TEXT = {
    "ar": {
        "dir": "rtl",
        "align": "right",
        "title": "Control Panel Mr ismail",
        "lang_switch": "🌐 EN",
        "sidebar_health": "حالة الاتصال بالخدمات",
        "clear_mem": "مسح ذاكرة الجلسة (Redis + PG)",
        "refresh_sys": "فحص الاتصال",
        "conn_ok": "الاتصال سليم",
        "conn_err": "يوجد خلل بالاتصال",
        "tab_chat": "المحادثة وصور الأدوية",
        "tab_ingest": "(Qdrant)",
        "tab_memory": "سجل الذاكرة",
        "chat_welcome": "كيف يمكنني مساعدتك اليوم؟",
        "chat_sub": "اسأل عن الأدوية أو أرفق صورة دواء أو ملف نصي من زر (+) يسار صندوق الرسالة",
        "chat_input": "أرسل رسالة إلى المساعد...",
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
        "mem_title": "سجل الذاكرة والتحليلات",
        "mem_subtitle": "ملخص الجلسة التراكمي وأحدث المحادثات المسجلة تلقائياً",
        "mem_prev": "السابق",
        "mem_load": "تحديث السجل",
        "mem_next": "التالي",
        "mem_summary": "الملخص المتدحرج (PostgreSQL L2)",
        "no_summary": "لا يوجد ملخص متدحرج لهذه الجلسة بعد.",
        "recent_10_title": "آخر 10 محادثات (تلقائي)",
        "no_recent": "لا توجد محادثات مسجلة لهذه الجلسة بعد.",
        "raw_json": "عرض البيانات الخام (JSON)",
        "k_total": "إجمالي الرسائل",
        "k_page": "الصفحة الحالية",
        "k_lang": "اللغة المكتشفة",
        "k_dialect": "اللهجة النشطة",
    },
    "en": {
        "dir": "ltr",
        "align": "left",
        "title": "Control Panel Mr ismail",
        "lang_switch": "🌐 العربية",
        "sidebar_health": "Service Health",
        "clear_mem": "Clear Session Memory (Redis + PG)",
        "refresh_sys": "Check Health",
        "conn_ok": "All Systems Operational",
        "conn_err": "Connection Issue Detected",
        "tab_chat": "Chat & Medication Vision",
        "tab_ingest": "(Qdrant)",
        "tab_memory": "Memory Log",
        "chat_welcome": "How can I help you today?",
        "chat_sub": "Ask about medications or attach a photo/file using the (+) button on the left",
        "chat_input": "Message assistant...",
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
        "mem_title": "Memory & Session Inspector",
        "mem_subtitle": "Rolling PostgreSQL L2 summary and automatically synced recent transcripts",
        "mem_prev": "Previous",
        "mem_load": "Refresh Log",
        "mem_next": "Next",
        "mem_summary": "Rolling Summary (PostgreSQL L2)",
        "no_summary": "No rolling summary generated yet.",
        "recent_10_title": "Last 10 Conversations (Auto)",
        "no_recent": "No conversations recorded for this session yet.",
        "raw_json": "View Raw JSON",
        "k_total": "Total Messages",
        "k_page": "Current Page",
        "k_lang": "Detected Language",
        "k_dialect": "Active Dialect",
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


def _format_tqdm_bar(current: int, total: int, elapsed: float) -> str:
    if _tqdm is not None:
        return _tqdm.format_meter(
            n=current,
            total=total,
            elapsed=max(elapsed, 1e-6),
            ncols=64,
            unit="file",
        )
    pct = int((current / total) * 100) if total else 100
    filled = int((current / total) * 24) if total else 24
    bar = "█" * filled + "░" * (24 - filled)
    rate = current / elapsed if elapsed > 0 else 0.0
    rem = (total - current) / rate if rate > 0 else 0.0
    return f"{pct:3d}%|{bar}| {current}/{total} [{elapsed:05.2f}s<{rem:05.2f}s, {rate:.2f}file/s]"


def _render_tqdm_html(current: int, total: int, elapsed: float, completed: bool = False) -> str:
    pct = 100 if completed else (int((current / total) * 100) if total else 0)
    meter = html.escape(_format_tqdm_bar(current, total, elapsed))
    status_badge = "100% DONE" if completed else f"{pct}%"
    return f"""
    <div class="tqdm-wrap">
        <div class="tqdm-header">
            <span class="tqdm-label">TQDM Progress</span>
            <span class="tqdm-pct">{status_badge}</span>
        </div>
        <div class="tqdm-track">
            <div class="tqdm-fill" style="width:{pct}%;"></div>
        </div>
        <div class="tqdm-meter">{meter}</div>
    </div>
    """


def _render_recent_conversations(items: list[dict], heading: str, empty_msg: str) -> None:
    recent_items = items[-10:] if len(items) > 10 else items
    count_badge = f"{len(recent_items)} / 10"
    st.markdown(
        f"""
        <div class="mem-section-bar">
            <span class="mem-section-title">{html.escape(heading)}</span>
            <span class="mem-count-pill">{count_badge}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if not recent_items:
        st.markdown(f'<div class="recent-empty">{html.escape(empty_msg)}</div>', unsafe_allow_html=True)
        return

    st.markdown('<div class="mem-timeline">', unsafe_allow_html=True)
    for idx, item in enumerate(reversed(recent_items), start=1):
        role_raw = str(item.get("role", "message")).strip().lower()
        is_user = role_raw == "user"
        role_label = "USER" if is_user else "ASSISTANT"
        avatar = "U" if is_user else "✦"
        avatar_cls = "tl-av-user" if is_user else "tl-av-ai"
        badge_cls = "recent-badge-user" if is_user else "recent-badge-assistant"
        content = str(item.get("content") or item.get("message") or item.get("text") or "")
        ts = str(item.get("created_at") or item.get("timestamp") or "")
        ts_html = f'<span class="recent-ts">{html.escape(ts)}</span>' if ts else ""
        st.markdown(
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
            """,
            unsafe_allow_html=True,
        )
    st.markdown("</div>", unsafe_allow_html=True)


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

T = TEXT[st.session_state.lang]
session_id = st.session_state.session_id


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


# --- Professional Terracotta Background + Light-Gray Surfaces & Buttons ---
is_rtl = st.session_state.lang == "ar"
user_justify = "flex-start" if is_rtl else "flex-end"

st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans+Arabic:wght@400;500;600;700&display=swap');

    html, body, [class*="css"] {{
        font-family: 'IBM Plex Sans Arabic', system-ui, -apple-system, sans-serif;
        direction: {T["dir"]};
        text-align: {T["align"]};
    }}

    /* ONLY the Page Background is Warm Terracotta / Brick */
    .stApp {{
        background: linear-gradient(155deg, #9B4536 0%, #87392C 55%, #732F24 100%) !important;
        color: #1F2937 !important;
    }}
    header[data-testid="stHeader"] {{
        background: transparent !important;
    }}

    /* Professional Light-Gray Sidebar Harmonized with Terracotta */
    section[data-testid="stSidebar"] {{
        background: #E5E7EB !important;
        border-inline-end: 1px solid #CBD2DA !important;
    }}
    section[data-testid="stSidebar"] label,
    section[data-testid="stSidebar"] p,
    section[data-testid="stSidebar"] span,
    section[data-testid="stSidebar"] h1,
    section[data-testid="stSidebar"] h2,
    section[data-testid="stSidebar"] h3 {{
        color: #1F2937 !important;
    }}

    /* ALL Buttons: Sleek Light Gray */
    .stButton > button {{
        background: #E5E7EB !important;
        color: #1F2937 !important;
        border: 1px solid #C7CDD6 !important;
        border-radius: 10px !important;
        font-weight: 600 !important;
        padding: 0.5rem 1.05rem !important;
        box-shadow: 0 2px 6px rgba(31, 41, 55, 0.10) !important;
        transition: all 0.18s ease !important;
    }}
    .stButton > button:hover {{
        background: #D5D9E0 !important;
        border-color: #9CA3AF !important;
        color: #111827 !important;
        transform: translateY(-1px);
        box-shadow: 0 4px 12px rgba(31, 41, 55, 0.16) !important;
    }}
    .stButton > button:disabled {{
        background: #ECEEF2 !important;
        color: #9CA3AF !important;
        border-color: #D8DCE2 !important;
        opacity: 0.72 !important;
        transform: none !important;
    }}

    /* Compact Top-Bar Globe Language Button */
    .lang-btn-wrap .stButton > button {{
        background: #E5E7EB !important;
        color: #1F2937 !important;
        border: 1px solid #C5CCD6 !important;
        border-radius: 999px !important;
        padding: 0.32rem 0.85rem !important;
        font-size: 0.82rem !important;
        font-weight: 600 !important;
        min-height: 36px !important;
        letter-spacing: 0.01em;
    }}
    .lang-btn-wrap .stButton > button:hover {{
        background: #D5D9E0 !important;
        border-color: #8F3D30 !important;
    }}

    /* Top Control Panel Header Bar (Light Gray Surface) */
    .eng-topbar {{
        display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px;
        background: #E9ECEF;
        border: 1px solid #D1D5DB;
        border-inline-start: 5px solid #732F24;
        border-radius: 14px;
        padding: 12px 20px;
        margin-bottom: 14px;
        box-shadow: 0 8px 24px rgba(42, 14, 9, 0.20);
    }}
    .eng-topbar h2 {{
        margin: 0;
        font-size: 1.32rem;
        font-weight: 700;
        color: #1F2937;
        letter-spacing: -0.01em;
    }}
    .eng-meta-inline {{
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.8rem;
        color: #374151;
        background: #DDE1E7;
        padding: 5px 12px;
        border-radius: 999px;
        border: 1px solid #C9CFD8;
        direction: ltr;
    }}

    /* Navigation Tabs */
    div[data-baseweb="tab-list"] {{
        background: rgba(229, 231, 235, 0.22);
        padding: 6px;
        border-radius: 14px;
        gap: 8px;
        border: 1px solid rgba(229, 231, 235, 0.30);
        margin-bottom: 16px;
    }}
    button[data-baseweb="tab"] {{
        color: #F3F4F6 !important;
        border-radius: 10px !important;
        padding: 9px 18px !important;
        font-weight: 600 !important;
        font-size: 0.94rem !important;
        transition: all 0.2s ease !important;
    }}
    button[data-baseweb="tab"][aria-selected="true"] {{
        background: #E5E7EB !important;
        color: #1F2937 !important;
        box-shadow: 0 4px 12px rgba(31, 41, 55, 0.18);
    }}
    div[data-baseweb="tab-highlight"] {{
        display: none !important;
    }}

    /* Elevated Light-Gray Content Panels */
    .surface-card {{
        background: #EAECEF;
        border: 1px solid #CFD4DC;
        border-radius: 16px;
        padding: 20px 22px;
        box-shadow: 0 10px 28px rgba(42, 14, 9, 0.20);
        margin-bottom: 16px;
    }}

    /* Health Status Cards (Green OK / Red Error) */
    .health-overall {{
        display: flex; align-items: center; gap: 10px;
        padding: 10px 14px; border-radius: 10px; margin: 10px 0 12px 0;
        font-weight: 700; font-size: 0.88rem;
    }}
    .health-overall-ok {{
        background: #DCFCE7;
        border: 1px solid #4ADE80;
        color: #166534;
    }}
    .health-overall-err {{
        background: #FEE2E2;
        border: 1px solid #F87171;
        color: #991B1B;
    }}
    .status-dot {{
        width: 10px; height: 10px; border-radius: 50%; display: inline-block; flex-shrink: 0;
    }}
    .dot-ok {{ background: #16A34A; box-shadow: 0 0 0 4px rgba(22, 163, 74, 0.22); }}
    .dot-err {{ background: #DC2626; box-shadow: 0 0 0 4px rgba(220, 38, 38, 0.22); }}

    .health-row {{
        display: flex; justify-content: space-between; align-items: center;
        padding: 9px 12px; margin-bottom: 8px; border-radius: 10px;
        font-family: 'IBM Plex Mono', monospace; font-size: 0.8rem;
    }}
    .health-row-ok {{
        background: #E8F8EE;
        border: 1px solid #86EFAC;
        color: #14532D;
    }}
    .health-row-err {{
        background: #FDECEC;
        border: 1px solid #FCA5A5;
        color: #7F1D1D;
    }}
    .health-pill {{
        padding: 2px 9px; border-radius: 999px; font-weight: 700; font-size: 0.72rem; text-transform: uppercase;
    }}
    .pill-ok {{ background: #16A34A; color: #FFFFFF; }}
    .pill-err {{ background: #DC2626; color: #FFFFFF; }}

    /* ChatGPT-Exact Layout in Light Gray */
    .cgpt-shell {{
        max-width: 840px;
        margin: 0 auto 14px auto;
        background: #ECEEF1;
        border-radius: 20px;
        padding: 24px 28px;
        box-shadow: 0 12px 32px rgba(42, 14, 9, 0.22);
        border: 1px solid #CFD4DC;
    }}
    .cgpt-empty {{
        text-align: center;
        padding: 46px 16px;
    }}
    .cgpt-empty-logo {{
        width: 48px; height: 48px; border-radius: 50%;
        background: #10A37F; color: #FFFFFF;
        display: inline-flex; align-items: center; justify-content: center;
        font-size: 1.4rem; font-weight: 700; margin-bottom: 14px;
        box-shadow: 0 6px 18px rgba(16, 163, 127, 0.28);
    }}
    .cgpt-empty h3 {{
        margin: 0 0 8px 0; font-size: 1.5rem; font-weight: 700; color: #111827;
    }}
    .cgpt-empty p {{
        margin: 0; font-size: 0.94rem; color: #4B5563;
    }}

    .cgpt-row-user {{
        display: flex;
        justify-content: {user_justify};
        margin: 14px 0;
    }}
    .cgpt-bubble-user {{
        background: #DCE0E6;
        color: #111827;
        padding: 12px 18px;
        border-radius: 22px;
        max-width: 78%;
        line-height: 1.65;
        font-size: 0.97rem;
        white-space: pre-wrap;
        word-break: break-word;
    }}

    .cgpt-row-assistant {{
        display: flex;
        align-items: flex-start;
        gap: 14px;
        margin: 18px 0 8px 0;
    }}
    .cgpt-avatar {{
        width: 32px; height: 32px; border-radius: 50%;
        background: #10A37F; color: #FFFFFF;
        display: flex; align-items: center; justify-content: center;
        font-size: 0.9rem; font-weight: 700; flex-shrink: 0;
        margin-top: 2px;
    }}
    .cgpt-assistant-body {{
        flex: 1;
        color: #111827;
        font-size: 0.97rem;
        line-height: 1.75;
        word-break: break-word;
    }}

    .box-vision {{
        background: #E0E7FF; border: 1px solid #C7D2FE; border-inline-start: 4px solid #4338CA;
        color: #312E81; padding: 9px 13px; border-radius: 10px; margin-bottom: 10px; font-size: 0.88rem;
    }}
    .box-source {{
        background: #E2E5EA; border: 1px solid #CBD2DA; border-inline-start: 3px solid #10A37F;
        color: #1F2937; padding: 10px 13px; border-radius: 10px; margin-bottom: 8px; font-size: 0.87rem; line-height: 1.6;
    }}
    .attach-banner {{
        background: #DBEAFE; border: 1px solid #93C5FD; color: #1E3A8A;
        padding: 8px 14px; border-radius: 12px; font-size: 0.86rem; margin-bottom: 8px;
        direction: ltr; text-align: left;
    }}

    .tag-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0 12px 46px; }}
    .eng-tag {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; font-weight: 600;
        background: #DDE1E7; color: #374151; padding: 2px 8px; border-radius: 999px; direction: ltr;
    }}

    /* Composer Row: Force LTR so (+) is ALWAYS on the physical LEFT of chat_input */
    .composer-ltr-anchor + div[data-testid="stHorizontalBlock"] {{
        direction: ltr !important;
        max-width: 840px;
        margin: 0 auto !important;
        align-items: center !important;
        gap: 10px !important;
    }}

    /* Hide dropdown chevron/arrow SVG on (+) popover button */
    div[data-testid="stPopover"] > button svg {{
        display: none !important;
    }}
    div[data-testid="stPopover"] > button {{
        border-radius: 50% !important;
        width: 44px !important;
        height: 44px !important;
        min-width: 44px !important;
        padding: 0 !important;
        font-size: 1.45rem !important;
        font-weight: 600 !important;
        line-height: 1 !important;
        background: #E5E7EB !important;
        color: #1F2937 !important;
        border: 1px solid #C5CCD6 !important;
        box-shadow: 0 3px 10px rgba(31, 41, 55, 0.14) !important;
        display: flex !important;
        align-items: center !important;
        justify-content: center !important;
    }}
    div[data-testid="stPopover"] > button:hover {{
        background: #D5D9E0 !important;
        border-color: #9CA3AF !important;
    }}
    div[data-testid="stPopoverBody"] {{
        direction: ltr !important;
        text-align: left !important;
        background: #ECEEF1 !important;
        color: #1F2937 !important;
    }}

    /* Chat Input Styled Light Gray */
    div[data-testid="stChatInput"] {{
        background: #ECEEF1 !important;
        border-radius: 26px !important;
        border: 1px solid #C5CCD6 !important;
        box-shadow: 0 4px 14px rgba(42, 14, 9, 0.15) !important;
    }}
    div[data-testid="stChatInput"] textarea {{
        color: #111827 !important;
        background: transparent !important;
    }}
    /* Hide send arrow button only? No — keep submit functional; style subtly */
    div[data-testid="stChatInputSubmitButton"] > button {{
        background: #D5D9E0 !important;
        color: #1F2937 !important;
        border-radius: 50% !important;
    }}

    /* File Uploader Light Gray */
    section[data-testid="stFileUploaderDropzone"] {{
        background: #E2E5EA !important;
        border: 1px dashed #9CA3AF !important;
        border-radius: 12px !important;
    }}

    /* TQDM Green Progress Bar */
    .tqdm-wrap {{
        background: #E8F8EE;
        border: 1px solid #86EFAC;
        border-radius: 12px;
        padding: 12px 14px;
        margin: 12px 0;
    }}
    .tqdm-header {{
        display: flex; justify-content: space-between; align-items: center;
        margin-bottom: 7px; font-size: 0.85rem; font-weight: 700; color: #166534;
    }}
    .tqdm-pct {{
        background: #16A34A; color: #FFFFFF; padding: 2px 10px; border-radius: 999px;
        font-family: 'IBM Plex Mono', monospace; font-size: 0.76rem; direction: ltr;
    }}
    .tqdm-track {{
        width: 100%; height: 14px; background: #DCFCE7; border-radius: 999px; overflow: hidden;
        margin-bottom: 8px;
    }}
    .tqdm-fill {{
        height: 100%;
        background: linear-gradient(90deg, #16A34A 0%, #22C55E 100%);
        border-radius: 999px;
        transition: width 0.25s ease;
    }}
    .tqdm-meter {{
        font-family: 'IBM Plex Mono', monospace;
        font-size: 0.78rem;
        color: #14532D;
        direction: ltr;
        text-align: left;
        white-space: pre-wrap;
    }}

    /* Blue Indexed File Result Box */
    .indexed-blue {{
        background: #DBEAFE;
        border: 1px solid #93C5FD;
        border-inline-start: 4px solid #2563EB;
        color: #1D4ED8;
        padding: 10px 14px;
        border-radius: 10px;
        margin: 7px 0;
        font-weight: 600;
        font-size: 0.92rem;
        direction: ltr;
        text-align: left;
    }}

    /* Professional Memory Log Layout */
    .mem-header {{
        display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px;
        padding-bottom: 14px; margin-bottom: 16px;
        border-bottom: 1px solid #CFD4DC;
    }}
    .mem-header h3 {{
        margin: 0; font-size: 1.18rem; font-weight: 700; color: #111827;
    }}
    .mem-header p {{
        margin: 3px 0 0 0; font-size: 0.86rem; color: #4B5563;
    }}
    .mem-session-chip {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.78rem; font-weight: 600;
        background: #DDE1E7; color: #374151; border: 1px solid #C5CCD6;
        padding: 5px 12px; border-radius: 999px; direction: ltr;
    }}
    .kpi-grid {{
        display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin: 14px 0;
    }}
    .kpi-card {{
        background: #E2E5EA;
        border: 1px solid #CBD2DA;
        border-radius: 12px;
        padding: 13px 15px;
    }}
    .kpi-label {{
        font-size: 0.78rem; font-weight: 600; color: #4B5563; margin-bottom: 5px;
    }}
    .kpi-value {{
        font-family: 'IBM Plex Mono', monospace; font-size: 1.2rem; font-weight: 700; color: #111827; direction: ltr;
    }}
    .box-summary {{
        background: #E2E5EA; border: 1px solid #C5CCD6; border-inline-start: 4px solid #8F3D30;
        color: #1F2937; padding: 14px 16px; border-radius: 12px; margin: 14px 0; line-height: 1.7;
    }}
    .mem-section-bar {{
        display: flex; justify-content: space-between; align-items: center;
        margin: 18px 0 10px 0; padding-bottom: 8px;
        border-bottom: 1px solid #CFD4DC;
    }}
    .mem-section-title {{
        font-size: 1.02rem; font-weight: 700; color: #111827;
    }}
    .mem-count-pill {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.76rem; font-weight: 700;
        background: #D5D9E0; color: #1F2937; padding: 3px 10px; border-radius: 999px; direction: ltr;
    }}
    .mem-timeline {{
        display: flex; flex-direction: column; gap: 10px;
    }}
    .recent-card {{
        display: flex; align-items: flex-start; gap: 12px;
        background: #E2E5EA;
        border: 1px solid #CBD2DA;
        border-radius: 12px;
        padding: 12px 15px;
        transition: border-color 0.18s ease;
    }}
    .recent-card:hover {{
        border-color: #8F3D30;
    }}
    .tl-av {{
        width: 30px; height: 30px; border-radius: 50%; flex-shrink: 0;
        display: flex; align-items: center; justify-content: center;
        font-size: 0.78rem; font-weight: 700; margin-top: 2px;
    }}
    .tl-av-user {{ background: #9B4536; color: #F9FAFB; }}
    .tl-av-ai {{ background: #10A37F; color: #FFFFFF; }}
    .recent-card-main {{ flex: 1; min-width: 0; }}
    .recent-card-head {{
        display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px;
    }}
    .recent-badge {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.73rem; font-weight: 700;
        padding: 2px 9px; border-radius: 999px; direction: ltr;
    }}
    .recent-badge-user {{ background: #D8DCE2; color: #732F24; }}
    .recent-badge-assistant {{ background: #D1FAE5; color: #065F46; }}
    .recent-ts {{
        font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; color: #6B7280; direction: ltr;
    }}
    .recent-card-body {{
        color: #1F2937; font-size: 0.91rem; line-height: 1.65; white-space: pre-wrap; word-break: break-word;
    }}
    .recent-empty {{
        background: #E2E5EA; border: 1px dashed #9CA3AF; color: #4B5563;
        padding: 14px 16px; border-radius: 10px; font-size: 0.88rem; text-align: center;
    }}

    @keyframes skelMove {{ 0% {{ background-position: -350px 0; }} 100% {{ background-position: 350px 0; }} }}
    .eng-skel {{ background: #E5E7EB; border: 1px solid #CBD2DA; border-radius: 12px; padding: 14px; margin: 8px 0; }}
    .eng-skel-line {{
        height: 12px; border-radius: 4px; margin-bottom: 9px;
        background: linear-gradient(90deg, #D1D5DB 25%, #E5E7EB 50%, #D1D5DB 75%);
        background-size: 700px 100%; animation: skelMove 1.3s infinite linear;
    }}
    .med-preview {{ max-width: 220px; border: 1px solid #CBD2DA; border-radius: 10px; padding: 6px; background: #E5E7EB; margin-bottom: 8px; }}
    .med-preview img {{ width: 100%; height: auto; border-radius: 6px; display: block; }}
    .med-cap {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.72rem; color: #1E40AF; margin-top: 4px; direction: ltr; }}
    </style>
    """,
    unsafe_allow_html=True,
)

# --- Sidebar: Clear Memory + Stylish Green/Red Health Check ---
with st.sidebar:
    st.markdown(f"### {T['sidebar_health']}")
    if st.button(T["refresh_sys"], use_container_width=True):
        st.session_state.health = get_health()
        st.session_state.stats = get_stats()

    deps = st.session_state.health.get("dependencies", {})
    all_ok = bool(deps) and all(v == "ok" for v in deps.values()) and st.session_state.health.get("status") != "offline"
    overall_cls = "health-overall-ok" if all_ok else "health-overall-err"
    dot_cls = "dot-ok" if all_ok else "dot-err"
    overall_text = T["conn_ok"] if all_ok else T["conn_err"]

    st.markdown(
        f'<div class="health-overall {overall_cls}"><span class="status-dot {dot_cls}"></span><span>{overall_text}</span></div>',
        unsafe_allow_html=True,
    )

    for dep, val in deps.items():
        is_ok = val == "ok"
        row_cls = "health-row-ok" if is_ok else "health-row-err"
        pill_cls = "pill-ok" if is_ok else "pill-err"
        d_cls = "dot-ok" if is_ok else "dot-err"
        st.markdown(
            f"""
            <div class="health-row {row_cls}">
                <span><span class="status-dot {d_cls}" style="margin-inline-end:8px;"></span>{dep.upper()}</span>
                <span class="health-pill {pill_cls}">{val}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.divider()
    if st.button(T["clear_mem"], use_container_width=True):
        try:
            requests.delete(f"{API_V1}/memory/{session_id}", timeout=10)
            st.session_state.chat_history = []
            st.session_state.mem_page = 1
            st.success("Memory cleared.")
        except Exception as exc:
            st.error(str(exc))

# --- Top Bar: Control Panel Mr ismail + Compact Globe Language Toggle ---
top_main, top_lang = st.columns([10.6, 1.4], vertical_alignment="center")
with top_main:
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
with top_lang:
    st.markdown('<div class="lang-btn-wrap">', unsafe_allow_html=True)
    if st.button(T["lang_switch"], key="top_globe_lang_btn", use_container_width=True):
        st.session_state.lang = "en" if st.session_state.lang == "ar" else "ar"
        st.rerun()
    st.markdown("</div>", unsafe_allow_html=True)

tab_chat, tab_ingest, tab_memory = st.tabs([T["tab_chat"], T["tab_ingest"], T["tab_memory"]])

# --- Tab 1: ChatGPT-Style Chat with (+) on Left of Input & English-Only Attachment Menu ---
with tab_chat:
    st.markdown('<div class="cgpt-shell">', unsafe_allow_html=True)

    if not st.session_state.chat_history:
        st.markdown(
            f"""
            <div class="cgpt-empty">
                <div class="cgpt-empty-logo">✦</div>
                <h3>{T["chat_welcome"]}</h3>
                <p>{T["chat_sub"]}</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        for msg in st.session_state.chat_history:
            if msg["role"] == "user":
                safe_user = html.escape(str(msg["content"]))
                st.markdown(
                    f'<div class="cgpt-row-user"><div class="cgpt-bubble-user">{safe_user}</div></div>',
                    unsafe_allow_html=True,
                )
            else:
                m = msg.get("meta") or {}
                img_opt = m.get("image_opt")
                extra_blocks = ""
                if img_opt and img_opt.get("thumbnail_data_uri"):
                    extra_blocks += (
                        f'<div class="med-preview">'
                        f'<img src="{img_opt["thumbnail_data_uri"]}" loading="lazy" decoding="async" alt="Medication" />'
                        f'<div class="med-cap">WebP {img_opt.get("compressed_kb")}KB (-{img_opt.get("saved_pct")}%)</div>'
                        f"</div>"
                    )
                if m.get("vision_label"):
                    extra_blocks += (
                        f'<div class="box-vision"><strong>VISION EXTRACTED:</strong> '
                        f'{html.escape(str(m["vision_label"]))}</div>'
                    )

                safe_ans = html.escape(str(msg["content"])).replace("\n", "<br/>")
                st.markdown(
                    f"""
                    <div class="cgpt-row-assistant">
                        <div class="cgpt-avatar">✦</div>
                        <div class="cgpt-assistant-body">
                            {extra_blocks}
                            <div>{safe_ans}</div>
                        </div>
                    </div>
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
                                f'<div class="box-source"><strong>{html.escape(str(s["title"]))}</strong> [{s["score"]}]<br/>{html.escape(str(s["excerpt"][:320]))}</div>',
                                unsafe_allow_html=True,
                            )

    st.markdown("</div>", unsafe_allow_html=True)

    # Composer: (+) strictly on the LEFT of the chat input, no arrow, English-only inside (+)
    attached_photo = None
    attached_file = None
    attach_banner_slot = st.empty()

    st.markdown('<div class="composer-ltr-anchor"></div>', unsafe_allow_html=True)
    col_plus, col_input = st.columns([0.8, 11.2], vertical_alignment="center")
    with col_plus:
        with st.popover("+", use_container_width=False):
            st.markdown("**Attach to Message**")
            kind = st.radio(
                "Attachment Type",
                ["photo", "file"],
                format_func=lambda x: "Photo" if x == "photo" else "File",
                horizontal=True,
                key=f"attach_kind_{st.session_state.attach_counter}",
            )
            if kind == "photo":
                attached_photo = st.file_uploader(
                    "Select Photo (JPG / PNG / WebP)",
                    type=["jpg", "jpeg", "png", "webp"],
                    key=f"chat_photo_{st.session_state.attach_counter}",
                )
            else:
                attached_file = st.file_uploader(
                    "Select File (TXT / MD / JSON / CSV)",
                    type=["txt", "md", "json", "csv"],
                    key=f"chat_file_{st.session_state.attach_counter}",
                )

    with col_input:
        prompt = st.chat_input(T["chat_input"])

    if attached_photo is not None:
        attach_banner_slot.markdown(
            f'<div class="attach-banner" style="max-width:840px;margin:0 auto 8px auto;"><strong>Photo:</strong> {html.escape(attached_photo.name)} — Attachment ready</div>',
            unsafe_allow_html=True,
        )
    elif attached_file is not None:
        attach_banner_slot.markdown(
            f'<div class="attach-banner" style="max-width:840px;margin:0 auto 8px auto;"><strong>File:</strong> {html.escape(attached_file.name)} — Attachment ready</div>',
            unsafe_allow_html=True,
        )

    if prompt:
        display_user_text = prompt
        if attached_photo is not None:
            display_user_text = f"[Photo: {attached_photo.name}] {prompt}"
        elif attached_file is not None:
            display_user_text = f"[File: {attached_file.name}] {prompt}"

        st.session_state.chat_history.append({"role": "user", "content": display_user_text})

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
                        "user_phone": "",
                        "category_filter": "",
                        "force_dialect": "",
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
                        "user_phone": None,
                        "category_filter": None,
                        "force_dialect": None,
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
            if attached_photo is not None or attached_file is not None:
                st.session_state.attach_counter += 1
            st.rerun()
        except Exception as exc:
            slot.empty()
            st.error(f"API Error: {exc}")

# --- Tab 2: (Qdrant) File Ingestion with TQDM Green 100% Bar + Blue Indexed Output ---
with tab_ingest:
    st.markdown('<div class="surface-card">', unsafe_allow_html=True)
    c1, c2 = st.columns([2, 1], gap="large")
    with c1:
        files = st.file_uploader(
            T["upload_files"],
            type=["pdf", "docx", "json", "csv", "md", "txt"],
            accept_multiple_files=True,
        )
        start_indexing = st.button(T["btn_index_files"], disabled=not files)
        tqdm_slot = st.empty()
        results_slot = st.container()

        if start_indexing and files:
            total_chunks = 0
            total_files = len(files)
            t0 = time.perf_counter()
            tqdm_slot.markdown(_render_tqdm_html(0, total_files, 0.0, completed=False), unsafe_allow_html=True)

            for idx, f in enumerate(files, start=1):
                try:
                    r = requests.post(
                        f"{API_V1}/ingest/file",
                        files={"file": (f.name, f.getvalue())},
                        data={"category": "general", "language": "bilingual"},
                        timeout=180,
                    )
                    if r.ok:
                        cnt = int(r.json().get("chunks_indexed", 0))
                        total_chunks += cnt
                        with results_slot:
                            st.markdown(
                                f'<div class="indexed-blue">{html.escape(f.name)}: {cnt} chunks indexed</div>',
                                unsafe_allow_html=True,
                            )
                    else:
                        with results_slot:
                            st.error(f"{f.name}: {r.text}")
                except Exception as exc:
                    with results_slot:
                        st.error(f"{f.name}: {exc}")

                elapsed = time.perf_counter() - t0
                tqdm_slot.markdown(
                    _render_tqdm_html(idx, total_files, elapsed, completed=(idx == total_files)),
                    unsafe_allow_html=True,
                )

            st.session_state.stats = get_stats()
            st.info(f"Batch complete: {total_chunks} total chunks indexed.")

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
    st.markdown("</div>", unsafe_allow_html=True)

# --- Tab 3: Professional Memory Log with Auto Last-10 Conversations ---
with tab_memory:
    st.markdown('<div class="surface-card">', unsafe_allow_html=True)
    st.markdown(
        f"""
        <div class="mem-header">
            <div>
                <h3>{T["mem_title"]}</h3>
                <p>{T["mem_subtitle"]}</p>
            </div>
            <span class="mem-session-chip">SESSION · {html.escape(session_id)}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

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

    mslot = st.empty()
    mslot.markdown(SKELETON_HTML, unsafe_allow_html=True)
    mem_data: dict = {}
    pg_data: dict = {}
    api_ok = False
    try:
        mem_resp = requests.get(f"{API_V1}/memory/{session_id}", timeout=8)
        pg_resp = requests.get(
            f"{API_V1}/memory/{session_id}/messages",
            params={"page": st.session_state.mem_page, "page_size": 10},
            timeout=8,
        )
        if mem_resp.ok:
            mem_data = mem_resp.json()
        if pg_resp.ok:
            pg_data = pg_resp.json()
            api_ok = True
        mslot.empty()
    except Exception:
        mslot.empty()

    items = pg_data.get("items", []) if api_ok else st.session_state.chat_history[-10:]
    total_rows = pg_data.get("total", len(st.session_state.chat_history)) if api_ok else len(st.session_state.chat_history)
    total_pages = pg_data.get("total_pages", 1) if api_ok else 1
    curr_page = pg_data.get("page", st.session_state.mem_page) if api_ok else st.session_state.mem_page
    det_lang = mem_data.get("preferred_language") or st.session_state.lang
    det_dialect = mem_data.get("preferred_dialect") or "auto"

    st.markdown(
        f"""
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-label">{T["k_total"]}</div>
                <div class="kpi-value">{total_rows}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">{T["k_page"]}</div>
                <div class="kpi-value">{curr_page} / {total_pages}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">{T["k_lang"]}</div>
                <div class="kpi-value">{html.escape(str(det_lang))}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">{T["k_dialect"]}</div>
                <div class="kpi-value">{html.escape(str(det_dialect))}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    summary_text = mem_data.get("rolling_summary") or T["no_summary"]
    st.markdown(
        f'<div class="box-summary"><strong>{T["mem_summary"]}</strong><br/>{html.escape(str(summary_text))}</div>',
        unsafe_allow_html=True,
    )

    _render_recent_conversations(items, T["recent_10_title"], T["no_recent"])

    if items:
        with st.expander(T["raw_json"]):
            st.json(items)

    st.markdown(f'<div class="box-assistant">{msg["content"]}</div>', unsafe_allow_html=True)