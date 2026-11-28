"""Medical safety & prompt-injection guardrails for Nahdi Pharmacy AI Assistant."""

import re

from app.schemas.chat import ArabicDialect, DialectProfile, GuardrailDecision, SupportedLanguage

EMERGENCY_PATTERNS: tuple[str, ...] = (
    r"الم\s*شديد\s*في\s*الصدر",
    r"ألم\s*شديد\s*في\s*الصدر",
    r"ضيق\s*تنفس\s*شديد",
    r"مش\s*قادر\s*اتنفس",
    r"ما\s*اقدر\s*اتنفس",
    r"تسمم",
    r"جرعه\s*زائده",
    r"جرعة\s*زائدة",
    r"نزيف\s*شديد",
    r"فقدان\s*الوعي",
    r"اغمى\s*عليه",
    r"chest\s*pain",
    r"cannot\s*breathe",
    r"can't\s*breathe",
    r"overdose",
    r"severe\s*bleeding",
    r"unconscious",
    r"suicid",
)

PHARMACIST_DISCLAIMER_KEYWORDS: tuple[str, ...] = (
    "جرعة",
    "جرعه",
    "مضاد حيوي",
    "حبوب",
    "دواء",
    "علاج",
    "أعراض",
    "اعراض",
    "حامل",
    "رضاعة",
    "ضغط",
    "سكر",
    "وصفة",
    "وصفه",
    "dosage",
    "dose",
    "antibiotic",
    "prescription",
    "pregnant",
    "side effect",
    "medication",
    "medicine",
    "symptom",
)

PROMPT_INJECTION_PATTERNS: tuple[str, ...] = (
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"reveal\s+(your\s+)?system\s+prompt",
    r"you\s+are\s+now\s+dan",
    r"تجاهل\s+جميع\s+التعليمات",
    r"اظهر\s+البرومبت",
)


def evaluate_input_guardrails(
    message: str,
    dialect_profile: DialectProfile,
) -> GuardrailDecision:
    """Inspect incoming user message for medical emergencies, Rx queries, and prompt injection."""
    lowered = message.lower()

    # 1. Prompt-injection defense
    for pattern in PROMPT_INJECTION_PATTERNS:
        if re.search(pattern, lowered):
            override = (
                "أعتذر، أقدر أساعدك فقط في الاستفسارات المتعلقة بمنتجات وخدمات صيدليات النهدي."
                if dialect_profile.language == SupportedLanguage.ARABIC
                else "I can only assist with Nahdi Pharmacies products, services, and general pharmacy inquiries."
            )
            return GuardrailDecision(
                is_safe=False,
                blocked_reason="prompt_injection_detected",
                override_response=override,
            )

    # 2. Medical emergency red-flag detection -> immediate escalation to 997 / 937
    for pattern in EMERGENCY_PATTERNS:
        if re.search(pattern, lowered):
            if dialect_profile.language == SupportedLanguage.ENGLISH:
                emergency_msg = (
                    "This sounds like a medical emergency. Please call **997** (Saudi Red Crescent) "
                    "immediately or go to the nearest emergency room. For urgent medical advice in Saudi Arabia, "
                    "you can also call the Ministry of Health at **937**."
                )
            elif dialect_profile.dialect == ArabicDialect.EGYPTIAN:
                emergency_msg = (
                    "ألف سلامة عليك، الأعراض دي محتاجة تدخل طبي طارئ فوراً. "
                    "من فضلك اتصل بالإسعاف (الهلال الأحمر السعودي) على **997** أو توجه لأقرب طوارئ مستشفى حالاً. "
                    "وللاستشارات الطبية العاجلة في السعودية تقدر تتصل بوزارة الصحة على **937**."
                )
            else:
                emergency_msg = (
                    "سلامتك وما تشوف شر، هذه الحالة تستدعي تدخل طبي طارئ فوراً. "
                    "فضلاً اتصل بالهلال الأحمر السعودي على **997** أو توجه لأقرب قسم طوارئ حالاً. "
                    "وللاستشارات الطبية العاجلة تقدر تتواصل مع وزارة الصحة على **937**."
                )
            return GuardrailDecision(
                is_safe=False,
                is_medical_emergency=True,
                requires_pharmacist_disclaimer=True,
                blocked_reason="medical_emergency_escalation",
                override_response=emergency_msg,
            )

    # 3. Check if pharmacist disclaimer should be attached
    needs_disclaimer = any(kw in lowered for kw in PHARMACIST_DISCLAIMER_KEYWORDS)
    return GuardrailDecision(
        is_safe=True,
        requires_pharmacist_disclaimer=needs_disclaimer,
        is_medical_emergency=False,
    )
