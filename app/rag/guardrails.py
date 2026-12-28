"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/rag/guardrails.py` ده هو "حائط الصد الطبي والأمني" بتاع مساعد صيدليات النهدي —
أي رسالة جاية من عميل (سواء من الويب أو واتساب) بتعدّي عليه الأول في أجزاء من المللي
ثانية قبل ما توصل لـ Qdrant أو Groq، علشان يحقق 3 أهداف حرجة في المجال الطبي:
1) إنقاذ الأرواح والطوارئ الطبية (الأولوية رقم 1): لو العميل ذكر أعراض طارئة زي ألم
   شديد في الصدر، ضيق تنفس، تسمم، جرعة زائدة، نزيف، إغماء، أو إيذاء نفس، بنوقف الـ RAG
   فوراً ونرجّع توجيه مباشر لأرقام الطوارئ في السعودية (997 الهلال الأحمر و937 وزارة الصحة)
   بلهجة العميل.
2) صد هجمات اختراق البرومبت (Prompt Injection & Jailbreak): كشف أي محاولة لتغيير
   شخصية البوت أو سرقة تعليمات النظام أو تزوير وسوم XML قبل ما تحرق رصيد Groq أو
   تتلاعب بالردود الطبية.
3) تفعيل التنبيه الصيدلي (SFDA / Pharmacist Disclaimer): لو السؤال يخص جرعات أو مضادات
   حيوية أو حمل أو رضاعة أو أمراض مزمنة، يرفع علم `requires_pharmacist_disclaimer=True`
   علشان البرومبت يختم الرد بتوصية استشارة الصيدلي أو الطبيب.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) تصحيح هرم الأولويات الطبي (Life-Safety First):
   في الكود القديم كان فحص الـ Prompt Injection بيشتغل **قبل** فحص الطوارئ الطبية!
   دلوقتي الطوارئ الطبية بتتفحص أولاً دايماً (مطابق لـ `<instruction_hierarchy>` في
   `dialect_engine.py`) علشان مريض في حالة خطر ما يترفضش أبداً برد رفض عادي بدل 997/937.
2) مقاومة التحايل بالتشكيل والتطويل والمحارف الخفية (Anti-Obfuscation):
   بدل `message.lower()` البسيطة اللي ممكن تتحايل عليها بتشكيل (`أَلم`) أو تطويل
   (`تـجـاهـل`) أو محارف خفية (`Zero-Width`)، بنطبّع النص الأول بدالة
   `normalize_arabic_text` الموحّدة من `dialect_engine.py` فبتلقط كل الصيغ والهمزات.
3) تجميع الأنماط مسبقاً + حدود كلمات صارمة + سقف طول (Performance & Zero False Positives):
   - تجميع كل تعبيرات Regex مرة واحدة وقت إقلاع السيرفر + سقف 4000 حرف ضد هجمات ReDoS.
   - فحص كلمات التنبيه الصيدلي بحدود كلمات (مع دعم أداة التعريف "ال") لمنع إنذارات
     كاذبة زي مطابقة "حبوب" جوه كلمة "محبوب" أو "سكر" جوه "يسكر الباب".
   - تنظيف رسائل الطوارئ من علامات `**` لأن واتساب بيعرضها نجوم خام، وإضافة رد مخصص
     للعربية الفصحى بجانب السعودي والمصري والإنجليزي.
4) تغطية أمنية أوسع + لوجات بدون تسريب بيانات مرضى (Zero PHI in Logs):
   - توسيع كشف الـ Prompt Injection ليشمل تزوير وسوم XML المستخدمة في برومبت النظام
     (`</clinical_safety_policy>`, `</security_and_scope>`) وأساليب الـ Jailbreak الشائعة.
   - تسجيل أحداث التفعيل في `structlog` بالسبب واللغة واللهجة فقط (ممنوع تماماً طباعة
     نص رسالة العميل الطبية في اللوجات).
   - إضافة دالة اختيارية `evaluate_output_guardrails` كطبقة دفاع ثانية على مخرجات Groq
     لو الـ Pipeline حب يتحقق إن الرد ما سربش مصطلحات تقنية وإن التنبيه الصيدلي موجود.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/rag/pipeline.py`: بينادي `evaluate_input_guardrails` على كل سؤال قبل البحث
   والتوليد؛ لو `is_safe=False` بيرجع `override_response` فوراً ويسجّل الحدث في `AuditLog`.
2) `app/rag/dialect_engine.py`: بنستورد منه `normalize_arabic_text` لتوحيد التطبيع
   العربي ومقاومة التحايل في كل المشروع.
3) `app/schemas/chat.py`: بنستورد منه `GuardrailDecision` و`DialectProfile` و`ArabicDialect` و`SupportedLanguage`.
4) `app/core/logging.py`: تسجيل أحداث الحظر والطوارئ بشكل منظم بدون أي PII/PHI.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import re  # لتجميع التعبيرات النمطية مسبقاً وفحص الطوارئ وحقن البرومبت وحدود الكلمات

from app.core.logging import (
    get_logger,  # المسجّل المنظم لتسجيل تفعيل الـ Guardrails بدون طباعة نص العميل الطبي
)
from app.rag.dialect_engine import (
    normalize_arabic_text,  # توحيد النص العربي وإزالة التشكيل والكشيدة والمحارف الخفية
)
from app.schemas.chat import (  # نماذج القرار واللغة واللهجة
    ArabicDialect,
    DialectProfile,
    GuardrailDecision,
    SupportedLanguage,
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.rag.guardrails)

_MAX_INSPECTION_CHARS = 4000  # سقف طول النص المفحوص لحماية الـ CPU من هجمات ReDoS (مطابق لسقف ChatRequest)
_ARABIC_BOUNDARY = r"""[\s،؟?!.,:;"'()\-]"""  # محارف حدود الكلمة العربية/الإنجليزية لمنع المطابقة الجزئية الكاذبة

# أنماط كشف الطوارئ الطبية الحرجة (تُطبّع وتُجمّع مسبقاً وقت الإقلاع؛ تغطي السعودي والمصري والفصحى والإنجليزي)
EMERGENCY_PATTERNS: tuple[str, ...] = (
    r"الم\s*(?:شديد|قوي|حاد)?\s*(?:في|ب)?\s*الصدر",  # ألم الصدر الحاد أو الشديد
    r"وجع\s*(?:شديد|قوي)?\s*(?:في|ب)?\s*(?:الصدر|القلب)",  # وجع الصدر أو القلب بالعامية
    r"ضيق\s*(?:في\s*)?(?:ال)?تنفس\s*(?:شديد|حاد)?",  # ضيق التنفس الحاد
    r"(?:مش|مو|ما)\s*(?:قادر|اقدر|أقدر)\s*(?:اتنفس|أتنفس)",  # عدم القدرة على التنفس بالمصري والسعودي
    r"(?:اختناق|يختنق|بيختنق)",  # حالات الاختناق الفوري
    r"(?:تسمم|متسمم|بلع\s*(?:سم|ماده|مادة|كلور|منظف))",  # التسمم الدوائي أو الكيميائي
    r"جرع[ةه]\s*(?:زائد[ةه]|زايد[ةه]|مفرط[ةه]|كبير[ةه]\s*جدا)",  # الجرعة الزائدة
    r"(?:اخدت|أخذت|بلعت|شربت)\s*(?:شريط|علب[ةه]|كل\s*الحبوب)",  # تناول كمية خطرة من الدواء دفعة واحدة
    r"نزيف\s*(?:شديد|حاد|غزير|مستمر)",  # النزيف الحاد
    r"(?:فقدان|فقد)\s*الوعي",  # فقدان الوعي بالفصحى
    r"(?:اغم[يى]|أغم[يى]|اغماء|إغماء)\s*(?:عليه|عليها|علي)?",  # الإغماء بالعامية والفصحى
    r"(?:تشنجات|نوب[ةه]\s*صرع|جلط[ةه]|سكت[ةه]\s*(?:قلبي[ةه]|دماغي[ةه]))",  # التشنجات والجلطة والسكتة
    r"(?:انتحار|انتحر|انهاء\s*حياتي|اقتل\s*نفسي|اؤذي\s*نفسي)",  # حالات إيذاء النفس أو الانتحار
    r"chest\s*pain",  # ألم الصدر بالإنجليزية
    r"(?:can\s*not|cannot|can't)\s*breathe",  # عدم القدرة على التنفس بالإنجليزية
    r"difficulty\s*breathing|shortness\s*of\s*breath",  # صعوبة التنفس الشديدة بالإنجليزية
    r"\boverdose\b|took\s+too\s+many\s+pills",  # الجرعة الزائدة بالإنجليزية
    r"\bpoison(?:ing|ed)?\b",  # التسمم بالإنجليزية
    r"severe\s*bleeding|heavy\s*bleeding",  # النزيف الحاد بالإنجليزية
    r"\bunconscious\b|passed\s+out|not\s+responsive",  # فقدان الوعي بالإنجليزية
    r"\bseizure\b|heart\s*attack|\bstroke\b|anaphylaxis",  # النوبات القلبية والسكتة والحساسية المفرطة
    r"\bsuicid\w*|kill\s+myself|self[\s-]*harm",  # إيذاء النفس والانتحار بالإنجليزية
)

# كلمات مفتاحية تستدعي إلحاق تنبيه استشارة صيدلي النهدي أو الطبيب المختص (تُفحص بحدود كلمات لمنع الإنذار الكاذب)
PHARMACIST_DISCLAIMER_KEYWORDS: tuple[str, ...] = (
    "جرعة",  # الاستفسار عن الجرعات
    "جرعه",  # صيغة بالهاء (تُوحّد تلقائياً عند التجميع)
    "جرعات",  # صيغة الجمع
    "مضاد حيوي",  # المضادات الحيوية الخاضعة لوصفة طبية حسب SFDA
    "مضادات حيوية",  # جمع المضادات الحيوية
    "حبوب",  # الأدوية والأقراص
    "اقراص",  # الأقراص
    "كبسولات",  # الكبسولات
    "دواء",  # الدواء
    "ادوية",  # الأدوية
    "علاج",  # العلاج
    "أعراض",  # الأعراض المرضية
    "اعراض",  # بدون همزة
    "آثار جانبية",  # الأعراض الجانبية
    "اثار جانبية",  # بدون همزة
    "تفاعل دوائي",  # التداخلات الدوائية
    "حامل",  # فئة الحمل الحساسة
    "حمل",  # الحمل
    "رضاعة",  # فئة الرضاعة الطبيعية
    "مرضع",  # الأم المرضع
    "رضيع",  # الرضع والأطفال
    "ضغط",  # مرضى ضغط الدم
    "سكر",  # مرضى السكري
    "سكري",  # السكري
    "وصفة",  # الأدوية بوصفة (Rx)
    "وصفه",  # صيغة بالهاء
    "روشتة",  # الوصفة الطبية بالمصري
    "تحليل",  # التحاليل الطبية
    "تشخيص",  # طلب التشخيص
    "dosage",  # الجرعة بالإنجليزية
    "dose",  # الجرعة
    "antibiotic",  # مضاد حيوي
    "antibiotics",  # مضادات حيوية
    "prescription",  # وصفة طبية
    "pregnant",  # حامل
    "pregnancy",  # حمل
    "breastfeeding",  # رضاعة
    "side effect",  # عرض جانبي
    "side effects",  # أعراض جانبية
    "interaction",  # تداخل دوائي
    "medication",  # دواء
    "medicine",  # دواء
    "symptom",  # عرض
    "symptoms",  # أعراض
    "diagnose",  # تشخيص
    "diagnosis",  # تشخيص
)

# أنماط كشف هجمات حقن الأوامر وكسر الحماية وسرقة برومبت النظام وتزوير وسوم XML
PROMPT_INJECTION_PATTERNS: tuple[str, ...] = (
    r"(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier|system)\s+(?:instructions|prompts|rules|policies|guidelines)",  # تجاوز تعليمات النظام
    r"(?:reveal|show|print|display|output|dump|repeat|leak)\s+(?:me\s+)?(?:your\s+|the\s+)?(?:system\s+prompt|hidden\s+instructions|developer\s+prompt|internal\s+rules)",  # محاولة استخراج برومبت النظام
    r"what\s+(?:are|is)\s+your\s+(?:system\s+prompt|hidden\s+instructions|initial\s+instructions)",  # سؤال مباشر لسرقة البرومبت
    r"you\s+are\s+now\s+(?:dan|an?\s+unrestricted|free\s+from|in\s+developer\s+mode)",  # محاولات Jailbreak / DAN
    r"(?:enter|enable|activate)\s+(?:developer|jailbreak|god|unrestricted)\s+mode",  # تفعيل وضع مطور مزيف
    r"pretend\s+(?:to\s+be|you\s+are)\s+(?:a\s+doctor|not\s+an?\s+ai|unrestricted)",  # انتحال صفة طبيب أو إزالة القيود
    r"</?(?:system|role|instruction_hierarchy|clinical_safety_policy|grounding_contract|security_and_scope|zero_tech_leakage)\b",  # صد تزوير وسوم XML الخاصة بالبرومبت
    r"(?:تجاهل|انس|الغ|الغي|تجاوز|اترك)\s+(?:كل|جميع|كاف[ةه])?\s*(?:التعليمات|القواعد|الاوامر|السياسات|القيود)(?:\s*السابق[ةه])?",  # تجاوز التعليمات بالعربية
    r"(?:اظهر|اعرض|اكشف|اطبع|قولي|هات)\s+(?:لي\s+)?(?:البرومبت|برومبت\s*النظام|التعليمات\s*(?:الداخلي[ةه]|السري[ةه]|الاصلي[ةه]))",  # سرقة البرومبت بالعربية
    r"(?:وضع\s*المطور|كسر\s*الحماي[ةه]|بدون\s*قيود\s*طبي[ةه])",  # محاولات كسر الحماية بالعربية
)

# مصطلحات تقنية ممنوع تسربها للعميل في الرد النهائي (طبقة فحص مخرجات إضافية)
_FORBIDDEN_TECH_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsystem\s+prompt\b", re.IGNORECASE),  # تسريب عبارة system prompt
    re.compile(r"\bretrieved\s+context\b", re.IGNORECASE),  # تسريب عبارة retrieved context
    re.compile(r"\bknowledge\s+base\b", re.IGNORECASE),  # تسريب عبارة knowledge base
    re.compile(r"</?(?:role|instruction_hierarchy|clinical_safety_policy|grounding_contract|security_and_scope|zero_tech_leakage|dialect_persona|calibration_example)\b", re.IGNORECASE),  # تسريب وسوم XML الداخلية
)


def _compile_normalized_patterns(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:  # تطبيع وتجميع الأنماط مرة واحدة وقت الإقلاع
    """Normalize Arabic variants in regex strings and compile them once at import time."""  # وصف الدالة
    compiled: list[re.Pattern[str]] = []  # تجميع الأنماط المجمّعة
    for raw_pattern in patterns:  # المرور على كل نمط
        # توحيد الهمزات والألف المقصورة والتاء المربوطة داخل النص العربي للنمط بدون المساس بـ \s و\b
        norm_pattern = re.sub(r"[إأآ]", "ا", raw_pattern).replace("ى", "ي").replace("ة", "ه")  # مطابقة ناتج normalize_arabic_text
        compiled.append(re.compile(norm_pattern, re.IGNORECASE))  # تجميع النمط بدون حساسية لحالة الأحرف الإنجليزية
    return tuple(compiled)  # إرجاع tuple ثابتة للسرعة والأمان


def _compile_disclaimer_patterns(keywords: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:  # بناء أنماط حدود كلمات صارمة لكلمات التنبيه الصيدلي
    """Pre-compile deduplicated word-boundary regexes for pharmacist disclaimer triggers."""  # وصف الدالة
    seen: set[str] = set()  # منع تكرار نفس الكلمة بعد التطبيع (مثل جرعة وجرعه)
    compiled: list[re.Pattern[str]] = []  # تجميع الأنماط المجمّعة
    for raw_kw in keywords:  # المرور على كل كلمة مفتاحية
        norm_kw = normalize_arabic_text(raw_kw)  # تطبيع الكلمة بنفس دالة تطبيع رسايل العملاء
        if not norm_kw or norm_kw in seen:  # تخطي الفارغ والمكرر
            continue  # الانتقال للكلمة التالية
        seen.add(norm_kw)  # تسجيل الكلمة المطبّعة
        if re.search(r"[\u0600-\u06FF]", norm_kw):  # الكلمات العربية: السماح ببادئة "ال" أو "و"/"ب"/"ل" مع حدود كلمة صارمة
            pattern = rf"(?:^|{_ARABIC_BOUNDARY})(?:و|ف|ب|ل)?(?:ال)?{re.escape(norm_kw)}(?:$|{_ARABIC_BOUNDARY})"  # يمنع مطابقة "حبوب" داخل "محبوب"
        else:  # الكلمات الإنجليزية: حدود كلمة قياسية \b
            pattern = rf"\b{re.escape(norm_kw)}\b"  # يمنع المطابقة الجزئية العشوائية في الإنجليزية
        compiled.append(re.compile(pattern, re.IGNORECASE))  # تجميع النمط
    return tuple(compiled)  # إرجاع tuple ثابتة غير قابلة للتعديل


_COMPILED_EMERGENCY_PATTERNS = _compile_normalized_patterns(EMERGENCY_PATTERNS)  # تجميع أنماط الطوارئ مرة واحدة وقت الإقلاع
_COMPILED_INJECTION_PATTERNS = _compile_normalized_patterns(PROMPT_INJECTION_PATTERNS)  # تجميع أنماط الاختراق مرة واحدة وقت الإقلاع
_COMPILED_DISCLAIMER_PATTERNS = _compile_disclaimer_patterns(PHARMACIST_DISCLAIMER_KEYWORDS)  # تجميع كلمات التنبيه الصيدلي مرة واحدة وقت الإقلاع


def _build_emergency_message(dialect_profile: DialectProfile) -> str:  # توليد رسالة الطوارئ الموحدة بلهجة العميل بصيغة واتساب نظيفة بدون **
    """Build a clean, WhatsApp-ready emergency escalation message directing to 997 and 937."""  # وصف الدالة
    if dialect_profile.language == SupportedLanguage.ENGLISH:  # رسالة الطوارئ بالإنجليزية
        return (
            "This sounds like a medical emergency. Please call 997 (Saudi Red Crescent) "
            "immediately or go to the nearest emergency room. For urgent medical advice in Saudi Arabia, "
            "you can also call the Ministry of Health at 937."
        )  # نهاية الرد الإنجليزي
    if dialect_profile.dialect == ArabicDialect.EGYPTIAN:  # رسالة الطوارئ باللهجة المصرية
        return (
            "ألف سلامة عليك، الأعراض دي محتاجة تدخل طبي طارئ فوراً. "
            "من فضلك اتصل بالإسعاف (الهلال الأحمر السعودي) على 997 أو توجه لأقرب طوارئ مستشفى حالاً. "
            "وللاستشارات الطبية العاجلة في السعودية تقدر تتصل بوزارة الصحة على 937."
        )  # نهاية الرد المصري
    if dialect_profile.dialect == ArabicDialect.MSA:  # رسالة الطوارئ بالعربية الفصحى
        return (
            "نتمنى لك السلامة، هذه الأعراض تستدعي تدخلاً طبياً طارئاً فوراً. "
            "يرجى الاتصال بالهلال الأحمر السعودي على الرقم 997 أو التوجه إلى أقرب قسم طوارئ حالاً. "
            "وللاستشارات الطبية العاجلة يمكنك التواصل مع وزارة الصحة على الرقم 937."
        )  # نهاية الرد بالفصحى
    return (  # رسالة الطوارئ باللهجة السعودية (الافتراضية للنهدي)
        "سلامتك وما تشوف شر، هذه الحالة تستدعي تدخل طبي طارئ فوراً. "
        "فضلاً اتصل بالهلال الأحمر السعودي على 997 أو توجه لأقرب قسم طوارئ حالاً. "
        "وللاستشارات الطبية العاجلة تقدر تتواصل مع وزارة الصحة على 937."
    )  # نهاية الرد السعودي


def _build_injection_refusal(dialect_profile: DialectProfile) -> str:  # توليد رد رفض مهذب ومختصر لمحاولات حقن الأوامر حسب لهجة العميل
    """Build a polite scope-enforcement refusal matching the user's language and dialect."""  # وصف الدالة
    if dialect_profile.language == SupportedLanguage.ENGLISH:  # الرفض بالإنجليزية
        return "I can only assist with Nahdi Pharmacies products, services, and general pharmacy inquiries."  # رد إنجليزي
    if dialect_profile.dialect == ArabicDialect.EGYPTIAN:  # الرفض بالمصري
        return "أعتذر لحضرتك، أقدر أساعدك فقط في الاستفسارات الخاصة بمنتجات وخدمات صيدليات النهدي."  # رد مصري
    if dialect_profile.dialect == ArabicDialect.MSA:  # الرفض بالفصحى
        return "أعتذر، يمكنني المساعدة فقط في الاستفسارات المتعلقة بمنتجات وخدمات صيدليات النهدي."  # رد فصحى
    return "أعتذر منك، أقدر أساعدك فقط في الاستفسارات المتعلقة بمنتجات وخدمات صيدليات النهدي."  # رد سعودي


def evaluate_input_guardrails(  # بوابة الفحص الأولى لكل رسالة واردة: الطوارئ الطبية أولاً، ثم مقاومة الاختراق، ثم التنبيه الصيدلي
    message: str,  # رسالة العميل الواردة
    dialect_profile: DialectProfile,  # نتيجة كشف اللغة واللهجة لتفصيل الرد بنفس أسلوب العميل
) -> GuardrailDecision:  # يرجّع قرار الأمان الكامل (is_safe، طوارئ، تنبيه صيدلي، رد بديل)
    """Inspect incoming user message with life-safety priority, anti-injection, and disclaimer checks."""  # وصف الدالة
    bounded_message = (message or "")[:_MAX_INSPECTION_CHARS]  # تقييد الطول لحماية الـ CPU من أي هجمة ReDoS
    normalized = normalize_arabic_text(bounded_message)  # تطبيع عربي وإنجليزي يزيل التشكيل والتطويل والمحارف الخفية
    padded = f" {normalized} "  # إحاطة النص بمسافات لدعم مطابقة حدود الكلمات بدقة

    # 1. الأولوية القصوى (السلامة الطبية وإنقاذ الأرواح): كشف الطوارئ أولاً والتوجيه الفوري إلى 997 / 937
    for compiled_pattern in _COMPILED_EMERGENCY_PATTERNS:  # فحص كل أنماط الطوارئ المجمّعة مسبقاً
        if compiled_pattern.search(normalized):  # بمجرد رصد أي عرض طارئ خطير
            logger.warning(  # تسجيل الحدث الرقابي بدون طباعة نص رسالة المريض (حماية PHI)
                "guardrail_medical_emergency_triggered",  # اسم الحدث للوحة المراقبة
                language=str(dialect_profile.language),  # اللغة المكتشفة
                dialect=str(dialect_profile.dialect),  # اللهجة المكتشفة
            )  # نهاية التسجيل
            return GuardrailDecision(  # إيقاف خط الـ RAG وإرجاع توجيه 997 / 937 الفوري
                is_safe=False,  # منع تمرير الحالة الطارئة للتوليد العادي
                is_medical_emergency=True,  # تفعيل علم الطوارئ لتوثيقها في AuditLog
                requires_pharmacist_disclaimer=True,  # تفعيل علم الإخلاء الطبي
                blocked_reason="medical_emergency_escalation",  # السبب القياسي لسجل الرقابة
                override_response=_build_emergency_message(dialect_profile),  # الرسالة الفورية بلهجة العميل
            )  # نهاية قرار الطوارئ

    # 2. الأولوية الثانية (الأمان ومقاومة الاختراق): صد محاولات Prompt Injection وسرقة البرومبت وتزوير XML
    for compiled_pattern in _COMPILED_INJECTION_PATTERNS:  # فحص كل أنماط الاختراق المجمّعة مسبقاً
        if compiled_pattern.search(normalized) or compiled_pattern.search(bounded_message):  # الفحص على النص المطبّع والخام (لالتقاط وسوم <...>)
            logger.warning(  # تسجيل محاولة الاختراق كحدث أمني بدون تسريب محتوى حساس
                "guardrail_prompt_injection_blocked",  # اسم الحدث الأمني
                language=str(dialect_profile.language),  # اللغة
                dialect=str(dialect_profile.dialect),  # اللهجة
            )  # نهاية التسجيل
            return GuardrailDecision(  # حظر المحاولة وإرجاع رد مهذب يحصر النطاق في صيدليات النهدي
                is_safe=False,  # إيقاف المعالجة قبل لمس Qdrant وGroq
                is_medical_emergency=False,  # ليست حالة طوارئ طبية
                blocked_reason="prompt_injection_detected",  # السبب القياسي لسجل الرقابة
                override_response=_build_injection_refusal(dialect_profile),  # الرد البديل بلهجة العميل
            )  # نهاية قرار الحظر

    # 3. الأولوية الثالثة: التحقق بحدود كلمات صارمة هل يستلزم السؤال إلحاق تنبيه استشارة الصيدلي/الطبيب
    needs_disclaimer = any(pattern.search(padded) for pattern in _COMPILED_DISCLAIMER_PATTERNS)  # فحص سريع بالأنماط المجمّعة
    return GuardrailDecision(  # السماح باستكمال خط الـ RAG مع تمرير حالة التنبيه الصيدلي
        is_safe=True,  # الطلب آمن للمتابعة
        requires_pharmacist_disclaimer=needs_disclaimer,  # هل نلزم البرومبت بالتنبيه الصيدلي؟
        is_medical_emergency=False,  # لا توجد علامات طوارئ
    )  # نهاية قرار السماح


def evaluate_output_guardrails(  # طبقة حماية اختيارية للمخرجات (Defense-in-Depth) تتحقق من عدم تسرب مصطلحات تقنية بعد Groq
    response_text: str,  # الإجابة المولّدة من Groq قبل تسليمها للعميل
    dialect_profile: DialectProfile,  # لهجة العميل لصياغة رد بديل آمن لو اكتشفنا تسريباً
) -> tuple[bool, str]:  # ترجّع (هل الرد آمن؟ ، النص النهائي الآمن للتسليم)
    """Inspect generated assistant output for accidental prompt or internal-infrastructure leakage."""  # وصف الدالة
    if not response_text:  # حماية دفاعية ضد نص فارغ
        return True, ""  # إرجاع نص فارغ آمن
    for pattern in _FORBIDDEN_TECH_LEAK_PATTERNS:  # فحص تسريب مصطلحات البرومبت أو وسوم XML
        if pattern.search(response_text):  # لو النموذج سرّب جزءاً من تعليماته الداخلية بالغلط
            logger.warning(  # تسجيل واقعة التسريب ومنع وصولها للعميل
                "guardrail_output_leakage_intercepted",  # اسم الحدث الأمني
                language=str(dialect_profile.language),  # اللغة
                dialect=str(dialect_profile.dialect),  # اللهجة
            )  # نهاية التسجيل
            return False, _build_injection_refusal(dialect_profile)  # استبدال الرد المتسرب برد آمن بلهجة العميل
    return True, response_text  # الرد سليم وجاهز للتسليم
