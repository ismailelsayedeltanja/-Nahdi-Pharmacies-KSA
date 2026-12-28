"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/core/security.py` ده هو "بوابة الأمان وتوحيد الهويات" بتاعة المشروع كله —
بيجمع أدوات الحماية الحساسة في مكان مركزي واحد بدل ما تتكرر في كل ملف:
1) توحيد أرقام تليفونات العملاء (`normalize_phone_number`) لصيغة E.164 العالمية
   (سواء الرقم مصري أو سعودي، مكتوب بأرقام إنجليزي أو عربي `٠٥٠...` أو جاي من Twilio
   ببادئة `whatsapp:`) علشان نفس العميل ميتسجلش مرتين في PostgreSQL وRedis.
2) التحقق التشفيري من توقيعات Webhooks (`verify_meta_webhook_signature` لـ Meta
   و`verify_twilio_webhook_signature` لـ Twilio) علشان نتأكد إن الرسالة جاية فعلاً
   من Meta أو Twilio مش من مهاجم بيزوّر رسايل ويحرق رصيد Groq.
3) أدوات مقارنة مشفرة بزمن ثابت (`constant_time_equals`) وتشفير معرفات العملاء للوجات
   (`hash_sensitive_identifier`) لمنع تسريب أرقام التليفونات والبيانات الطبية (PII).

ليه التعديلات دي شغل شركات وبروداكشن؟
- قفل ثغرة الـ Fail-Open في الإنتاج: الكود القديم كان بيرجّع `True` لو `app_secret`
  فاضي حتى في بيئة الإنتاج! دلوقتي لو `settings.is_production` بـ `True` والسر فاضي
  بيرفض الطلب فوراً (`False`) ويسجل خطأ أمني حرج، وبيسمح بالمرور التحذيري في التطوير فقط.
- دعم الأرقام العربية الهندية (`٠١٢٣٤٥٦٧٨٩`) وحماية E.164: أي رقم عربي بيتحوّل لأرقام
  إنجليزي قياسية الأول، وبنمنع وجود علامة `+` في نص الرقم أو أرقام وهمية أطول من 15 رقم
  (سقف معيار ITU-T E.164) علشان متكسرش عمود `String(32)` في PostgreSQL.
- فحص صارم لصيغة التوقيع قبل المقارنة: التأكد إن توقيع Meta هو 64 حرف Hex بالظبط
  ومقارنته كبايتات ASCII عبر `hmac.compare_digest` لمنع هجمات التوقيت (Timing Attacks)
  ومنع أي `TypeError` لو المهاجم بعت حروف غير ASCII في الهيدر.
- إزالة أي رقم تليفون حقيقي من أمثلة الكود والتوثيق واستبداله بأرقام تجريبية آمنة.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/api/v1/whatsapp.py`: بيستورد `verify_meta_webhook_signature` لفحص كل Webhook جاي من Meta.
2) `app/integrations/whatsapp/service.py` و`meta_client.py` و`twilio_client.py`: بيستخدموا `normalize_phone_number` لتوحيد أرقام العملاء قبل الحفظ أو الإرسال.
3) `app/core/config.py`: بنجيب منه `is_production` لتفعيل سياسة Fail-Closed في بيئة الإنتاج.
4) `app/core/logging.py`: بنجيب منه `get_logger` لتسجيل محاولات التوقيع الفاشلة أو غياب الأسرار كأحداث أمنية منظمة.
5) `app/memory/` وباقي الراوترات: تقدر تستورد منه `constant_time_equals` و`hash_sensitive_identifier` لتوحيد الحماية في المشروع كله.
==============================================================================
"""  # وصف معماري وأمني شامل لدور الملف في المشروع محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

import base64  # لترميز ناتج HMAC-SHA1 بصيغة Base64 كما يشترط بروتوكول توقيع Twilio
import hashlib  # لتوليد بصمات SHA-256 (لـ Meta وتجهيل الهويات) وSHA-1 (لتوقيع Twilio الرسمي)
import hmac  # لحساب ومقارنة التوقيعات المشفرة بزمن ثابت (Constant-Time) ضد هجمات التوقيت
import re  # للتعبيرات النمطية الصارمة لفحص أرقام الموبايل وصيغة توقيع SHA-256
from collections.abc import Mapping  # نوع القاموس للقراءة فقط المستخدم في تمرير حقول نموذج Twilio

from app.core.config import (
    get_settings,  # قراءة حالة بيئة التشغيل (is_production) لتطبيق سياسة Fail-Closed في الإنتاج
)
from app.core.logging import (
    get_logger,  # المسجّل المنظم لتسجيل التنبيهات والأخطاء الأمنية بصيغة JSON
)

logger = get_logger(__name__)  # إنشاء مسجّل أحداث باسم الملف الحالي (app.core.security)

_MAX_RAW_PHONE_LENGTH = 64  # سقف لطول النص الخام قبل المعالجة لمنع استهلاك الـ CPU على مدخلات ضخمة
_MAX_E164_DIGITS = 15  # الحد الأقصى الرسمي لعدد أرقام أي رقم هاتف دولي حسب معيار ITU-T E.164
_ARABIC_TO_ASCII_DIGITS = str.maketrans(  # جدول تحويل سريع يحول الأرقام العربية والفارسية إلى أرقام إنجليزية قياسية 0-9
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",  # الأرقام العربية الهندية (السعودية/مصر) والفارسية الشائعة في لوحات المفاتيح
    "01234567890123456789",  # المقابل القياسي ASCII المطلوب لصيغة E.164 وقواعد البيانات وWhatsApp API
)  # نهاية جدول التحويل
_WHATSAPP_PREFIX_PATTERN = re.compile(r"^\s*whatsapp:\s*", re.IGNORECASE)  # إزالة بادئة whatsapp: من أول النص بغض النظر عن حالة الحروف
_NON_ASCII_DIGIT_PATTERN = re.compile(r"[^0-9]")  # حذف أي مسافة أو شرطة أو قوس أو علامة + متكررة والاحتفاظ بالأرقام ASCII فقط
_EGYPT_LOCAL_MOBILE_PATTERN = re.compile(r"^01[0125][0-9]{8}$")  # نمط رقم الموبايل المصري المحلي (11 رقم يبدأ بـ 010/011/012/015)
_SAUDI_LOCAL_MOBILE_PATTERN = re.compile(r"^05[0-9]{8}$")  # نمط رقم الجوال السعودي المحلي (10 أرقام يبدأ بـ 05)
_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")  # التوقيع السليم من Meta لازم يكون 64 حرف Hex بالظبط (256 بت)


def constant_time_equals(provided: str | None, expected: str | None) -> bool:  # دالة مقارنة نصوص مشفرة بزمن ثابت لمنع Timing Attacks
    """Compare two secret strings in constant time using UTF-8 byte encoding."""  # وصف الدالة
    if not provided or not expected:  # رفض فوري لو أي من القيمتين None أو نص فاضي
        return False  # لا تطابق عند غياب إحدى القيمتين
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))  # مقارنة على بايتات UTF-8 لتجنب TypeError مع الحروف غير الإنجليزية


def hash_sensitive_identifier(value: str, *, length: int = 12) -> str:  # توليد بصمة غير قابلة للعكس لأرقام الهواتف ومعرفات الجلسات قبل اللوج
    """Return a truncated non-reversible SHA-256 hex digest safe for structured logging."""  # وصف الدالة
    safe_length = max(8, min(length, 64))  # حصر طول البصمة بين 8 و64 حرف لضمان التوازن بين التمييز والاختصار
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:safe_length]  # حساب SHA-256 واقتطاع البادئة الآمنة للربط في اللوجات


def normalize_phone_number(phone: str) -> str:  # توحيد أرقام الهواتف المصرية/السعودية/الدولية لصيغة E.164 النظيفة (+20... / +966...)
    """Normalize local Egyptian/Saudi or E.164 phone numbers into digits-only E.164 form.

    Examples:
        '01000000000' -> '+201000000000'
        '0501234567'  -> '+966501234567'
        'whatsapp:+201000000000' -> '+201000000000'
    """  # أمثلة توضيحية بأرقام تجريبية آمنة بدل أي أرقام شخصية حقيقية
    if not isinstance(phone, str):  # حماية دفاعية لو وصل نوع غير نصي بالغلط
        return ""  # إرجاع نص فاضي آمن بدون رمي استثناء
    stripped = phone.strip()  # إزالة المسافات والأسطر الزائدة من الطرفين
    if not stripped or len(stripped) > _MAX_RAW_PHONE_LENGTH:  # رفض النص الفاضي أو النص الضخم المشبوه مبكراً
        return ""  # إرجاع نص فاضي آمن

    ascii_text = stripped.translate(_ARABIC_TO_ASCII_DIGITS)  # تحويل أي أرقام عربية مثل ٠٥٠ إلى 050 قبل الفحص
    without_prefix = _WHATSAPP_PREFIX_PATTERN.sub("", ascii_text).strip()  # إزالة بادئة whatsapp: إن وُجدت بأي حالة حروف
    has_leading_plus = without_prefix.startswith("+")  # تذكّر هل الرقم كان يبدأ بالفعل بعلامة + الدولية
    digits = _NON_ASCII_DIGIT_PATTERN.sub("", without_prefix)  # استخراج أرقام 0-9 فقط ومنع أي + وسط الرقم أو رموز غريبة
    if not digits:  # لو المستخدم بعت "+" أو "whatsapp:" بدون أي أرقام
        return ""  # إرجاع نص فاضي بدل "+" مكسورة

    if not has_leading_plus:  # معالجة الصيغ المحلية والدولية التي لا تبدأ بـ +
        if digits.startswith("00"):  # الصيغة الدولية القديمة مثل 00966501234567
            digits = digits[2:]  # استبدال 00 ببادئة + لاحقاً
            if not digits:  # لو الإدخال كان "00" فقط بدون رقم
                return ""  # إرجاع نص فاضي آمن
        elif _EGYPT_LOCAL_MOBILE_PATTERN.fullmatch(digits):  # رقم موبايل مصري محلي (010/011/012/015 + 8 أرقام)
            digits = f"20{digits[1:]}"  # حذف الصفر الأول وإضافة كود مصر الدولي 20
        elif _SAUDI_LOCAL_MOBILE_PATTERN.fullmatch(digits):  # رقم جوال سعودي محلي (05 + 8 أرقام)
            digits = f"966{digits[1:]}"  # حذف الصفر الأول وإضافة كود السعودية الدولي 966

    if len(digits) > _MAX_E164_DIGITS:  # تطبيق السقف الدولي (15 رقم) لحماية عمود قاعدة البيانات ومنع المدخلات التالفة
        return ""  # رفض الرقم المخالف لمعيار E.164
    return f"+{digits}"  # إرجاع الرقم الموحّد بصيغة E.164 القياسية


def verify_meta_webhook_signature(  # التحقق التشفيري من هيدر X-Hub-Signature-256 القادم من Meta WhatsApp Cloud API
    raw_body: bytes,  # جسم الطلب الخام كبايتات بالظبط كما وصل عبر الشبكة قبل أي تعديل أو json.loads
    signature_header: str | None,  # قيمة هيدر X-Hub-Signature-256 (بصيغة sha256=<64 hex chars>)
    app_secret: str,  # سر تطبيق Meta السري (META_WHATSAPP_APP_SECRET) من ملف .env
) -> bool:  # ترجع True فقط لو التوقيع سليم ومطابق 100%
    """Verify Meta WhatsApp Cloud API X-Hub-Signature-256 header using constant-time HMAC."""  # وصف الدالة
    cleaned_secret = (app_secret or "").strip()  # تنظيف السر من أي مسافات طرفية عرضية
    if not cleaned_secret:  # في حالة عدم ضبط سر التطبيق في البيئة
        if get_settings().is_production:  # قاعدة Fail-Closed في الإنتاج: ممنوع تماماً قبول Webhooks بدون توقيع
            logger.error("meta_webhook_secret_missing_in_production")  # تسجيل خطأ أمني حرج في اللوج
            return False  # رفض فوري في بيئة الإنتاج
        logger.warning("meta_webhook_signature_bypassed_dev_mode")  # تحذير واضح بأن التحقق متجاوز في التطوير المحلي فقط
        return True  # السماح بالاختبار المحلي فقط عندما يكون app_secret فارغاً عمداً خارج الإنتاج

    if not isinstance(raw_body, (bytes, bytearray)):  # التأكد من أن جسم الطلب بايتات فعلية قبل حساب HMAC
        return False  # رفض أي نوع غير صالح
    if not signature_header:  # رفض فوري لو هيدر التوقيع مفقود أو فاضي
        return False  # توقيع غير صالح

    cleaned_header = signature_header.strip()  # إزالة المسافات الطرفية من قيمة الهيدر
    if not cleaned_header.lower().startswith("sha256="):  # التأكد من وجود البادئة القياسية لخوارزمية SHA-256
        return False  # رفض أي خوارزمية غير متوقعة أو هيدر تالف

    received_signature = cleaned_header[7:].strip().lower()  # استخراج نص التوقيع بعد "sha256=" وتوحيد الحروف للصغيرة
    if not _SHA256_HEX_PATTERN.fullmatch(received_signature):  # التأكد إن الطول 64 حرف Hex بالظبط قبل المقارنة المشفرة
        return False  # رفض أي توقيع مقصوص أو يحتوي على حروف غير Hex

    expected_signature = hmac.new(  # حساب التوقيع المتوقع محلياً باستخدام نفس المفتاح السري والجسم الخام
        key=cleaned_secret.encode("utf-8"),  # المفتاح السري كبايتات
        msg=raw_body,  # جسم الطلب الخام كما استلمه السيرفر
        digestmod=hashlib.sha256,  # خوارزمية HMAC-SHA256 المعتمدة من Meta
    ).hexdigest()  # استخراج البصمة كنص Hex بحروف صغيرة (64 حرف)
    return hmac.compare_digest(  # مقارنة بزمن ثابت على بايتات ASCII لمنع هجمات التوقيت
        expected_signature.encode("ascii"),  # التوقيع المحسوب محلياً
        received_signature.encode("ascii"),  # التوقيع القادم من الهيدر (مضمون ASCII بعد فحص Regex)
    )  # إرجاع نتيجة التطابق النهائية


def verify_twilio_webhook_signature(  # التحقق التشفيري الموحّد لتوقيع Twilio الرسمي (X-Twilio-Signature بـ HMAC-SHA1 Base64)
    url: str,  # الرابط الكامل الذي أرسلت عليه Twilio الطلب (كما تراه من الخارج)
    form_params: Mapping[str, str],  # جميع حقول النموذج (Form fields) الواردة في الطلب
    signature_header: str | None,  # قيمة هيدر X-Twilio-Signature القادم من الطلب
    auth_token: str,  # مفتاح TWILIO_AUTH_TOKEN السري من .env
) -> bool:  # ترجع True فقط لو التوقيع مطابق لخوارزمية Twilio الرسمية
    """Verify Twilio X-Twilio-Signature header using constant-time HMAC-SHA1 comparison."""  # وصف الدالة
    cleaned_token = (auth_token or "").strip()  # تنظيف توكن Twilio السري
    if not cleaned_token:  # لو التوكن مش مضبوط في البيئة
        if get_settings().is_production:  # سياسة Fail-Closed: رفض فوري في بيئة الإنتاج
            logger.error("twilio_webhook_token_missing_in_production")  # تسجيل خطأ أمني حرج
            return False  # رفض الطلب في الإنتاج
        logger.warning("twilio_webhook_signature_bypassed_dev_mode")  # تحذير أمني في التطوير المحلي فقط
        return True  # السماح مؤقتاً في التطوير المحلي فقط

    provided = (signature_header or "").strip()  # تنظيف قيمة الهيدر القادم من الطلب
    if not provided or not url:  # رفض فوري لو الهيدر أو الرابط فاضي
        return False  # توقيع غير صالح-

    signing_base = url + "".join(f"{key}{form_params[key]}" for key in sorted(form_params.keys()))  # دمج الرابط ثم الحقول مرتبة أبجدياً كما تشترط Twilio
    digest = hmac.new(  # حساب توقيع HMAC-SHA1 المشفر باستخدام TWILIO_AUTH_TOKEN
        key=cleaned_token.encode("utf-8"),  # التوكن السري كبايتات
        msg=signing_base.encode("utf-8"),  # النص المجمّع كبايتات
        digestmod=hashlib.sha1,  # خوارزمية SHA-1 الرسمية لبروتوكول Twilio Webhook
    ).digest()  # استخراج البصمة الثنائية
    expected = base64.b64encode(digest).decode("ascii")  # ترميزها Base64 لمطابقة شكل هيدر X-Twilio-Signature
    return constant_time_equals(provided, expected)  # مقارنة مشفرة بزمن ثابت لمنع هجمات التوقيت
