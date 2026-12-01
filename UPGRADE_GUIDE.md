# دليل الترقية الإنتاجية v2 — Nahdi Advanced RAG (Production Hardening + Medication Vision)

تُطبّق هذه الترقية المعايير الهندسية الخمسة الحقيقية للإنتاج + ميزة الاستفسار عن الدواء بإرسال صورته، مع الحفاظ الكامل على أسماء الدوال والمعمارية الحالية:

## 1) خريطة الملفات (جديد vs استبدال مباشر)

| المسار داخل مشروعك | الحالة | ماذا يضيف هذا الملف؟ |
| :--- | :--- | :--- |
| `app/rag/vision_service.py` | **ملف جديد (NEW)** | ضغط وتصغير صور الأدوية (5-10MB ← WebP ~70KB) + قراءة عبوة الدواء عبر Groq Vision (`llama-4-scout-17b-16e-instruct`). |
| `app/core/config.py` | **استبدال** | إضافة `groq_vision_model`، `image_max_dimension=1024`، `image_webp_quality=80`، و`static_cache_ttl_seconds=60`. |
| `app/db/models.py` | **استبدال** | إضافة فهارس مركبة (Composite Indexes) على `user_profiles`, `conversation_sessions`, `conversation_messages`, `audit_logs` لمنع Full Table Scans. |
| `app/schemas/memory.py` | **استبدال** | إضافة `PaginatedMessagesResponse` للتصفح المقسّم 20 بـ 20. |
| `app/memory/redis_client.py` | **استبدال** | إضافة `get_json_cache`، `set_json_cache`، و`invalidate_cache_key` لتخزين البيانات الثابتة والإحصائيات في Redis. |
| `app/memory/tiered_memory_manager.py` | **استبدال** | القضاء على N+1 عبر `joinedload(ConversationSession.user_profile)` (استعلام JOIN واحد) + إضافة `get_paginated_session_messages`. |
| `app/api/v1/chat.py` | **استبدال** | إضافة مسار `POST /api/v1/chat/vision` لاستقبال صورة الدواء + السؤال وربطه مباشرة بـ `AdvancedRAGPipeline`. |
| `app/api/v1/memory.py` | **استبدال** | إضافة مسار `GET /api/v1/memory/{session_id}/messages?page=1&page_size=20`. |
| `app/api/v1/ingest.py` | **استبدال** | كاش Redis لإحصائيات `/stats` (60 ثانية) والأقسام `/categories` (ساعة) مع إبطال تلقائي عند رفع أو حذف بيانات. |
| `requirements.txt` & `docker/Dockerfile.streamlit` | **استبدال** | إضافة `Pillow==11.0.0` لمعالجة وضغط الصور إلى WebP. |
| `streamlit_app/app.py` | **استبدال** | إضافة **رفع صورة الدواء داخل الشات** مع عرض WebP و`loading="lazy"`، و**Skeleton Loading** متحرك، و**تصفح الذاكرة 20 بـ 20** (Pagination)، بنفس واجهة Apple.com + React 18 بدون إيموجي. |

## 2) خطوات التطبيق والتشغيل في PowerShell

1. فك ضغط `nahdi-production-v2-upgrade.zip` وانسخ المجلدات (`app/`, `docker/`, `streamlit_app/`, `requirements.txt`) فوق مجلد مشروعك الحالي مع الموافقة على الاستبدال (Replace).
2. أعد بناء وتشغيل حاويتي الـ API وStreamlit:
   ```powershell
   docker compose up -d --build api streamlit
   ```
3. (اختياري لقاعدة بيانات موجودة بالفعل) إنشاء الفهارس الجديدة على الجداول القائمة في PostgreSQL:
   ```powershell
   docker compose exec postgres psql -U nahdi_rag -d nahdi_rag_db -c "CREATE INDEX IF NOT EXISTS ix_conv_sessions_profile_updated ON conversation_sessions (user_profile_id, updated_at); CREATE INDEX IF NOT EXISTS ix_conv_sessions_channel_updated ON conversation_sessions (channel, updated_at); CREATE INDEX IF NOT EXISTS ix_conv_messages_session_role ON conversation_messages (session_id, role); CREATE INDEX IF NOT EXISTS ix_audit_logs_event_created ON audit_logs (event_type, created_at); CREATE INDEX IF NOT EXISTS ix_user_profiles_lang_dialect ON user_profiles (preferred_language, preferred_dialect);"
   ```
4. افتح `http://localhost:8501` وجرّب:
   - رفع صورة علبة دواء داخل تبويب الشات وسؤال البوت عنها (ستُضغط تلقائياً إلى WebP وتظهر بـ `loading="lazy"` وتُقرأ عبر Groq Vision + Qdrant RAG).
   - تصفح سجل المحادثة 20 رسالة في كل صفحة من تبويب **فاحص الذاكرة المتدرجة** مع **Skeleton Loading** أثناء التحميل.
