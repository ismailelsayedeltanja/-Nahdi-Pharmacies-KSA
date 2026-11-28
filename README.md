# 💊 Nahdi Pharmacies KSA — Production Advanced RAG System

نظام **Advanced RAG** إنتاجي متكامل ومصمم وفق أحدث معايير هندسة الأنظمة الحديثة خصيصاً لـ **صيدليات النهدي في المملكة العربية السعودية**، يدعم الرد التلقائي بـ **اللهجة السعودية والمصرية والإنجليزية** (ونفس لغة المرسل)، مع ذاكرة متدرجة احترافية وربط مباشر بواتساب للأعمال (`01024438012`).

## التقنيات المستخدمة (Production Tech Stack)

- **Advanced RAG Pipeline**: Hybrid Search (Dense `intfloat/multilingual-e5-large` + Sparse `BM25` + Reciprocal Rank Fusion)، إعادة صياغة وتوسيع الاستعلامات (`Query Rewriting + Multi-Query`)، وإعادة ترتيب النتائج بـ Cross-Encoder (`BAAI/bge-reranker-v2-m3`).
- **FastAPI + Pydantic v2**: واجهة برمجية غير متزامنة بالكامل، توثيق Swagger تلقائي (`/docs`)، معالجة Webhook في الخلفية، وحقن اعتماديات نظيف.
- **Qdrant Vector Database**: تخزين متجهات هجينة (Dense + Sparse) مع فلاتر Metadata حسب القسم واللغة.
- **Groq LLM Inference**: نموذج `llama-3.3-70b-versatile` للتوليد الدقيق و `llama-3.1-8b-instant` لإعادة صياغة الاستعلامات والتلخيص السريع.
- **Tiered Memory (Redis 7.4 + PostgreSQL 16 + Alembic)**:
  - **L1 Redis**: نافذة محادثة سريعة (Sliding Window) + كاش للاستجابات + Rate Limiting + منع تكرار رسائل واتساب (Idempotency).
  - **L2 PostgreSQL**: حفظ السجل الكامل، ملف العميل واللهجة المفضلة، وتلخيص متدحرج تلقائي (`Rolling Summary`) للمحادثات الطويلة، وسجل تدقيق (`Audit Logs`).
- **WhatsApp Business Integration (`01024438012` / `+201024438012`)**: دعم كامل لـ **Meta WhatsApp Cloud API** (مع تحقق HMAC-SHA256 وإشعار القراءة) بالإضافة إلى مزود **Twilio** كبديل جاهز.
- **Medical Safety Guardrails**: كشف تلقائي لحالات الطوارئ الطبية وتحويلها فوراً للهلال الأحمر السعودي (`997`) ووزارة الصحة (`937`)، وتنبيهات استشارة الصيدلي للأدوية والجرعات، وحماية ضد Prompt Injection.
- **Streamlit Dashboard**: لوحة تحكم واختبار حي للمحادثات واللهجات، رفع وفهرسة ملفات PDF/DOCX/JSON/CSV، وفحص الذاكرة وحالة النظام.
- **Observability & DevOps**: `Structlog` JSON Logging، مقاييس `Prometheus` (`/metrics`)، `Docker Compose` متعدد الحاويات، واختبارات `Pytest`.

## طريقة التشغيل السريعة في VS Code

1. فك الضغط وافتح المجلد `nahdi-rag-production` في VS Code.
2. انسخ ملف البيئة وعدّل `GROQ_API_KEY` وبيانات واتساب:
   ```bash
   cp .env.example .env
   ```
3. شغّل المنظومة بالكامل عبر Docker:
   ```bash
   docker compose up -d --build
   ```
4. قم بفهرسة قاعدة معرفة صيدليات النهدي داخل Qdrant:
   ```bash
   docker compose exec api python -m scripts.ingest_nahdi_kb
   ```
5. افتح الروابط:
   - **Swagger API Docs**: `http://localhost:8000/docs`
   - **Streamlit Dashboard**: `http://localhost:8501`
   - **Qdrant Dashboard**: `http://localhost:6333/dashboard`
   - **Prometheus Metrics**: `http://localhost:8000/metrics`

راجع ملف `git_inist.md` (المضاف تلقائياً في `.gitignore`) للحصول على جميع أوامر Git والتشغيل وربط واتساب بالتفصيل، وملف `docs/SYSTEM_DESIGN.md` لشرح التصميم الهندسي الكامل.
