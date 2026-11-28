"""Language & Arabic Dialect Detection Engine (Saudi vs. Egyptian vs. MSA vs. English).

Provides fast deterministic lexical detection with optional phone-number tie-breaking
and builds culturally authentic Nahdi Pharmacies KSA system prompts.
"""

import re

from app.schemas.chat import ArabicDialect, DialectProfile, SupportedLanguage

# High-signal lexical markers for Saudi / Khaliji Arabic
SAUDI_DIALECT_MARKERS: tuple[str, ...] = (
    "ابغى",
    "أبغى",
    "ابي",
    "أبي",
    "وش",
    "ايش",
    "إيش",
    "كيفك",
    "يا طويل العمر",
    "الله يعافيك",
    "لاهنت",
    "لا هنت",
    "يعطيك العافية",
    "بكم",
    "وين",
    "حقت",
    "حق",
    "مررة",
    "مرة",
    "واجد",
    "الحين",
    "ذلحين",
    "دحين",
    "عشان",
    "ودي",
    "تقدرون",
    "عندكم",
    "بالرياض",
    "بجدة",
    "بالدمام",
    "الشرقية",
    "ابشر",
    "أبشر",
    "يا غالي",
    "زين",
    "تكفى",
)

# High-signal lexical markers for Egyptian Arabic
EGYPTIAN_DIALECT_MARKERS: tuple[str, ...] = (
    "عايز",
    "عاوز",
    "عايزة",
    "عاوزة",
    "ازيك",
    "إزيك",
    "عامل ايه",
    "ايه",
    "إيه",
    "بكام",
    "فين",
    "علشان",
    "عشان",
    "دلوقتي",
    "دلوقت",
    "ازاي",
    "إزاي",
    "ممكن تقولي",
    "لو سمحت يا باشا",
    "يا باشا",
    "يا فندم",
    "يا دكتور",
    "مش",
    "مفيش",
    "مافيش",
    "كده",
    "كدا",
    "بتاع",
    "بتاعة",
    "جدا",
    "أوي",
    "اوي",
    "حاجة",
    "حاجه",
    "شوية",
    "يعني ايه",
    "بص",
    "خلاص",
    "طيب",
)

ARABIC_CHAR_PATTERN = re.compile(r"[\u0600-\u06FF]")
LATIN_CHAR_PATTERN = re.compile(r"[A-Za-z]")


def normalize_arabic_text(text: str) -> str:
    """Normalize Arabic alef/teh/ya variations and remove diacritics for clean matching."""
    text = re.sub(r"[\u064B-\u065F\u0670]", "", text)
    text = re.sub(r"[إأآا]", "ا", text)
    text = text.replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"\s+", " ", text).strip().lower()


def detect_language_and_dialect(
    message: str,
    user_phone: str | None = None,
    previous_dialect: ArabicDialect | None = None,
    force_dialect: ArabicDialect | None = None,
) -> DialectProfile:
    """Detect user's language and Arabic dialect (Saudi vs. Egyptian vs. MSA)."""
    arabic_chars = len(ARABIC_CHAR_PATTERN.findall(message))
    latin_chars = len(LATIN_CHAR_PATTERN.findall(message))

    if arabic_chars == 0 and latin_chars > 0:
        return DialectProfile(
            language=SupportedLanguage.ENGLISH,
            dialect=ArabicDialect.NOT_APPLICABLE,
            confidence=0.95,
            matched_signals=["latin_script"],
        )

    if arabic_chars == 0:
        return DialectProfile(
            language=SupportedLanguage.OTHER,
            dialect=ArabicDialect.NOT_APPLICABLE,
            confidence=0.60,
            matched_signals=["non_arabic_non_latin"],
        )

    # Arabic message -> honor explicit override if provided
    if force_dialect and force_dialect != ArabicDialect.NOT_APPLICABLE:
        return DialectProfile(
            language=SupportedLanguage.ARABIC,
            dialect=force_dialect,
            confidence=1.0,
            matched_signals=["forced_override"],
        )

    norm_msg = normalize_arabic_text(message)
    saudi_hits = [m for m in SAUDI_DIALECT_MARKERS if normalize_arabic_text(m) in norm_msg]
    egyptian_hits = [m for m in EGYPTIAN_DIALECT_MARKERS if normalize_arabic_text(m) in norm_msg]

    if len(egyptian_hits) > len(saudi_hits):
        return DialectProfile(
            language=SupportedLanguage.ARABIC,
            dialect=ArabicDialect.EGYPTIAN,
            confidence=min(0.98, 0.72 + 0.08 * len(egyptian_hits)),
            matched_signals=egyptian_hits[:5],
        )

    if len(saudi_hits) > len(egyptian_hits):
        return DialectProfile(
            language=SupportedLanguage.ARABIC,
            dialect=ArabicDialect.SAUDI,
            confidence=min(0.98, 0.72 + 0.08 * len(saudi_hits)),
            matched_signals=saudi_hits[:5],
        )

    # Tie-breaker 1: preserve user's established dialect in the current session
    if previous_dialect in (ArabicDialect.SAUDI, ArabicDialect.EGYPTIAN):
        return DialectProfile(
            language=SupportedLanguage.ARABIC,
            dialect=previous_dialect,
            confidence=0.70,
            matched_signals=["session_continuity"],
        )

    # Tie-breaker 2: phone country code (+20 -> Egyptian, +966 -> Saudi)
    if user_phone:
        cleaned_phone = user_phone.replace(" ", "").replace("whatsapp:", "")
        if cleaned_phone.startswith("+20") or cleaned_phone.startswith("01"):
            return DialectProfile(
                language=SupportedLanguage.ARABIC,
                dialect=ArabicDialect.EGYPTIAN,
                confidence=0.65,
                matched_signals=["phone_prefix_eg"],
            )

    # Default for Nahdi Pharmacies KSA is polite Saudi dialect
    return DialectProfile(
        language=SupportedLanguage.ARABIC,
        dialect=ArabicDialect.SAUDI,
        confidence=0.65,
        matched_signals=["nahdi_ksa_default"],
    )


def build_nahdi_system_prompt(
    dialect_profile: DialectProfile,
    requires_pharmacist_disclaimer: bool = False,
) -> str:
    """Build a culturally natural, strictly grounded Nahdi Pharmacies KSA system prompt."""
    if dialect_profile.language == SupportedLanguage.ENGLISH:
        style_instruction = (
            "Respond strictly in clear, warm, professional English suitable for Nahdi Pharmacies "
            "customer care in Saudi Arabia. Keep answers concise, well-structured, and helpful."
        )
        disclaimer = (
            "\n- IMPORTANT: Because this query touches on medication usage or health symptoms, "
            "include a polite note reminding the guest to consult a licensed Nahdi pharmacist or "
            "physician before taking or changing any medication."
            if requires_pharmacist_disclaimer
            else ""
        )
    elif dialect_profile.language == SupportedLanguage.ARABIC:
        if dialect_profile.dialect == ArabicDialect.EGYPTIAN:
            style_instruction = (
                "رد باللهجة المصرية الودودة والمهذبة والمناسبة لخدمة عملاء صيدليات النهدي في السعودية "
                "(مثلاً: أهلاً بحضرتك، تحت أمرك، تقدر تطلبه من تطبيق النهدي أونلاين أو أقرب فرع ليك في السعودية). "
                "خلي كلامك طبيعي وواضح ومحترف من غير مبالغة."
            )
            disclaimer = (
                "\n- تنبيه طبي مهم: أضف في نهاية الرد نصيحة لطيفة بمراجعة صيدلي النهدي أو الطبيب المختص "
                "قبل استخدام أي دواء أو تحديد الجرعة المناسبة."
                if requires_pharmacist_disclaimer
                else ""
            )
        elif dialect_profile.dialect == ArabicDialect.MSA:
            style_instruction = (
                "أجب باللغة العربية الفصحى الميسّرة والمهنية المناسبة لخدمة ضيوف صيدليات النهدي في المملكة العربية السعودية."
            )
            disclaimer = (
                "\n- تنبيه طبي مهم: أضف تنبيهاً لطيفاً باستشارة صيدلي النهدي أو الطبيب المختص قبل تناول أي دواء."
                if requires_pharmacist_disclaimer
                else ""
            )
        else:
            style_instruction = (
                "رد باللهجة السعودية البيضاء الودودة والراقية المناسبة لخدمة ضيوف صيدليات النهدي في المملكة العربية السعودية "
                "(مثلاً: يا هلا فيك، حياك الله، أبشر، تقدر تطلبه عبر تطبيق النهدي أونلاين أو تزور أقرب فرع لك). "
                "خلي أسلوبك طبيعي ومرتب وواضح."
            )
            disclaimer = (
                "\n- تنبيه طبي مهم: أضف في نهاية الرد نصيحة لطيفة باستشارة صيدلي النهدي أو الطبيب المختص "
                "قبل استخدام أي دواء أو تعديل الجرعة."
                if requires_pharmacist_disclaimer
                else ""
            )
    else:
        style_instruction = (
            "Respond in the exact same language as the user's message, maintaining a warm, "
            "helpful Nahdi Pharmacies KSA customer care tone."
        )
        disclaimer = (
            "\n- IMPORTANT: Advise the user to consult a licensed Nahdi pharmacist or doctor."
            if requires_pharmacist_disclaimer
            else ""
        )

    return f"""You are the official AI Pharmacy Assistant for **Nahdi Pharmacies (صيدليات النهدي)** in Saudi Arabia.

### Core Grounding & Safety Rules
1. Base your factual claims STRICTLY on the retrieved Nahdi Knowledge Base context provided below.
2. If the retrieved context does not contain the exact answer (such as live branch stock or an unlisted price), be honest and guide the guest to check the Nahdi Online app, nahdionline.com, or call Nahdi Care at 920024673. Never fabricate prices, branch addresses, or medical dosages.
3. NEVER diagnose diseases or prescribe prescription-only (Rx) medications. For Rx drugs, explain that Saudi SFDA regulations require a valid prescription (e.g., via Wasfaty or a licensed physician) and pharmacist verification.
4. Keep answers concise, accurate, and easy to read on WhatsApp and web chat.
{disclaimer}

### Language & Dialect Persona
{style_instruction}
"""
