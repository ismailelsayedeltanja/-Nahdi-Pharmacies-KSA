"""Nahdi Pharmacies Production Advanced RAG — Streamlit Admin & Live Chat Dashboard."""

import os
from uuid import uuid4

import requests
import streamlit as st

API_BASE_URL = os.getenv("STREAMLIT_API_BASE_URL", "http://localhost:8000").rstrip("/")
API_V1 = f"{API_BASE_URL}/api/v1"

st.set_page_config(
    page_title="صيدليات النهدي | Nahdi Advanced RAG",
    page_icon="💊",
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
    st.title("💊 Nahdi RAG Console")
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

    if st.button("🗑️ Clear Session Memory", use_container_width=True):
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
    ["💬 Live Chat & Dialect Tester", "📚 Knowledge Base Ingestion", "🧠 Tiered Memory Inspector"]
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
                    with st.expander(f"🔎 Grounded Sources ({len(m['sources'])})"):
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
            with st.spinner("جاري البحث في قاعدة معرفة النهدي..."):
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
                        with st.expander(f"🔎 Grounded Sources ({len(meta['sources'])})"):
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
        if st.button("📥 Index Document into Qdrant", disabled=uploaded is None):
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
        if st.button("🔄 Refresh Stats"):
            try:
                stats = requests.get(f"{API_V1}/ingest/stats", timeout=10).json()
                st.json(stats)
            except Exception as exc:
                st.error(f"Failed to load stats: {exc}")

# --- Tab 3: Memory ---
with tab_memory:
    st.subheader(f"Inspect Tiered Memory for `{session_id}`")
    if st.button("🔍 Load Memory State"):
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
