# توثيق الملف ويجب وضعه قبل __future__ ليُحفظ في __doc__

from __future__ import annotations  # تأجيل تقييم أنواع البيانات لدعم بايثون 3.11+ بسلاسة

import logging  # logging helper structlog
import re  # regex لاكتشاف الأسرار داخل النصوص
import sys  # للوصول إلى sys.stdout كي تطبع الحاوية السجلات مباشرة لـ Docker
from collections.abc import (  # أنواع القواميس للقراءة والتعديل في دوال الإخفاء
    Mapping,
    MutableMapping,
)
from typing import Any, cast  # Any للقيم الديناميكية وcast لتصريح نوع الإرجاع لـ mypy

import structlog  # مكتبة السجلات المنظمة التي تحول كل حدث إلى سطر JSON واحد

_LOG_LEVELS: dict[str, int] = {  # جدول صريح يربط اسم المستوى بالرقم الفعلي داخل logging لمنع ثغرة getattr
    "DEBUG": logging.DEBUG,  # أقل مستوى: تفاصيل دقيقة للتطوير فقط
    "INFO": logging.INFO,  # المستوى الافتراضي: أحداث التشغيل الطبيعية
    "WARNING": logging.WARNING,  # تحذيرات لا توقف السيرفر لكن تستحق المتابعة
    "WARN": logging.WARNING,  # دعم الصيغة المختصرة كاسم بديل لـ WARNING
    "ERROR": logging.ERROR,  # أخطاء أثّرت على طلب أو عملية محددة
    "CRITICAL": logging.CRITICAL,  # أعطال حرجة تهدد توقف الخدمة
}  # نهاية جدول مستويات السجل
_NOISY_LOGGERS: tuple[str, ...] = ("httpx", "httpcore", "urllib3")  # مكتبات شبكة تملأ اللوجات بتفاصيل وروابط عند INFO
_REDACTED = "[REDACTED]"  # النص البديل الذي يظهر مكان أي قيمة سرية مخفية
_SENSITIVE_KEY_PARTS: frozenset[str] = frozenset(  # مجموعة ثابتة بأسماء الحقول الحساسة لإخفاء قيمها تلقائياً
    {
        "password",  # كلمات السر
        "passwd",  # اختصار شائع لكلمة السر
        "secret",  # أي مفتاح أو سر مثل meta_whatsapp_app_secret
        "api_key",  # مفاتيح API مثل groq_api_key وadmin_api_key
        "apikey",  # صيغة بديلة بدون شرطة سفلية
        "access_token",  # توكنات الوصول مثل Meta Cloud API
        "auth_token",  # توكنات المصادقة مثل Twilio
        "verify_token",  # توكن التحقق الخاص بـ Webhook
        "refresh_token",  # توكنات تجديد الجلسات
        "authorization",  # هيدر المصادقة
        "cookie",  # الكوكيز وجلسات المتصفح
        "database_url",  # رابط قاعدة البيانات لاحتوائه غالباً على كلمة سر
        "redis_url",  # رابط Redis لاحتمال احتوائه على كلمة سر
    }
)  # نهاية قائمة الحقول الحساسة
_SECRET_VALUE_PATTERN = re.compile(  # نمط Regex لاكتشاف توكنات ومفاتيح مشهورة حتى لو ظهرت وسط رسالة نصية أو خطأ
    r"(?i)(bearer\s+[A-Za-z0-9._\-]{12,}|gsk_[A-Za-z0-9]{16,}|sk-[A-Za-z0-9]{16,}"  # يطابق Bearer ومفاتيح Groq وOpenAI
    r"|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{25,})"  # يطابق توكنات GitHub ومفاتيح Google
)  # نهاية تعبير اكتشاف الأسرار النصية


def _is_sensitive_key(key: str) -> bool:  # تفحص هل اسم الحقل يمثل سراً يجب إخفاء قيمته
    normalized = key.lower()  # توحيد الحروف إلى صغيرة لتطابق apiKey وAPI_KEY بنفس القاعدة
    return normalized == "token" or any(part in normalized for part in _SENSITIVE_KEY_PARTS)  # تطابق token بالضبط لتجنب إخفاء max_tokens


def _redact_value(value: Any, depth: int = 0) -> Any:  # إخفاء الأسرار داخل القيم المتداخلة (قواميس/قوائم/نصوص) بحد عمق آمن
    if depth > 6:  # سقف للعمق لمنع الدوران اللانهائي لو وُجدت بنية متداخلة جداً
        return value  # إرجاع القيمة كما هي عند تجاوز الحد
    if isinstance(value, str):  # إذا كانت القيمة نصاً عادياً أو نص خطأ
        return _SECRET_VALUE_PATTERN.sub(_REDACTED, value)  # استبدال أي مفتاح ظاهر وسط النص بـ [REDACTED]
    if isinstance(value, Mapping):  # إذا كانت القيمة قاموساً متداخلاً (مثل headers أو payload)
        return {  # بناء قاموس جديد بنفس المفاتيح مع إخفاء الحساس فقط
            k: (  # فحص كل مفتاح وقيمة داخله
                _REDACTED  # إخفاء القيمة إذا كان المفتاح حساساً ويحمل بيانات فعلية
                if isinstance(k, str) and v is not None and v != "" and not isinstance(v, bool) and _is_sensitive_key(k)  # الإبقاء على None والفراغ والـ bool للتشخيص
                else _redact_value(v, depth + 1)  # غير ذلك: متابعة الفحص بعمق أكبر
            )
            for k, v in value.items()  # المرور على جميع عناصر القاموس
        }  # نهاية بناء القاموس النظيف
    if isinstance(value, list):  # إذا كانت القيمة قائمة
        return [_redact_value(item, depth + 1) for item in value]  # تنظيف كل عنصر داخل القائمة
    if isinstance(value, tuple):  # إذا كانت القيمة Tuple
        return tuple(_redact_value(item, depth + 1) for item in value)  # تنظيف كل عنصر مع الحفاظ على نوع tuple
    return value  # الأرقام والقيم المنطقية والباقي تُرجَع كما هي


def _redact_sensitive_fields(  # معالج structlog مخصص يعمل تلقائياً قبل تحويل السجل إلى JSON
    logger: Any,  # كائن المسجّل (مطلوب في توقيع معالجات structlog)
    method_name: str,  # اسم الدالة المستدعاة مثل info أو warning أو error
    event_dict: MutableMapping[str, Any],  # قاموس الحدث الكامل قبل طباعته
) -> MutableMapping[str, Any]:  # يُرجع نفس القاموس بعد تنظيفه
    for key in list(event_dict.keys()):  # المرور على نسخة من أسماء الحقول لمنع أي مشكلة أثناء التعديل
        val = event_dict[key]  # قراءة القيمة الحالية للحقل
        if val is not None and val != "" and not isinstance(val, bool) and _is_sensitive_key(key):  # فحص الحقل مباشرة
            event_dict[key] = _REDACTED  # استبدال القيمة السرية بالنص البديل
        else:  # لو اسم الحقل عادياً (مثل event أو error أو headers)
            event_dict[key] = _redact_value(val)  # فحص محتواه الداخلي بحثاً عن أسرار متداخلة أو نصية
    return event_dict  # تمرير السجل النظيف للمعالج التالي (JSONRenderer)


def configure_structured_logging(log_level: str = "INFO") -> None:  # الدالة الأساسية لتهيئة logging وstructlog عند الإقلاع
    """Configure stdlib and structlog for production JSON logging."""  # وصف الدالة
    numeric_level = _LOG_LEVELS.get(log_level.strip().upper(), logging.INFO)  # تحويل النص إلى رقم مستوى صالح أو INFO كاحتياطي آمن

    root_logger = logging.getLogger()  # جلب المسجّل الجذري الذي ترث منه جميع مسجلات التطبيق
    root_logger.setLevel(numeric_level)  # فرض تحديث المستوى دائماً حتى لو كان هناك handler مضاف مسبقاً
    if not root_logger.handlers:  # إضافة مخرج stdout فقط إن لم يوجد handler (لعدم كسر caplog في اختبارات pytest)
        handler = logging.StreamHandler(sys.stdout)  # توجيه السجلات للمخرج القياسي stdout كما تتوقع حاويات Docker
        handler.setFormatter(logging.Formatter("%(message)s"))  # طباعة سطر JSON كما يخرجه structlog بدون إضافة بادئات تشوهه
        root_logger.addHandler(handler)  # ربط المخرج بالمسجّل الجذري

    for noisy_logger in _NOISY_LOGGERS:  # تقليل ضجيج مكتبات الشبكة الخارجية وحماية الروابط من التسريب
        logging.getLogger(noisy_logger).setLevel(max(numeric_level, logging.WARNING))  # لا تنخفض أقل من WARNING حتى في DEBUG

    structlog.configure(  # ضبط خط الإنتاج (Pipeline) الذي يمر عليه كل سجل بالترتيب من أعلى لأسفل
        processors=[  # قائمة المعالجات المتتابعة
            structlog.stdlib.filter_by_level,  # 1) تجاهل اللوجات الأقل من المستوى فوراً قبل أي معالجة مكلفة
            structlog.contextvars.merge_contextvars,  # 2) دمج بيانات الطلب الحالية مثل request_id وmethod وpath
            structlog.stdlib.add_logger_name,  # 3) إضافة اسم الملف/الوحدة (logger) لتحديد مصدر السجل
            structlog.stdlib.add_log_level,  # 4) إضافة مستوى السجل (info/warning/error) داخل الـ JSON
            structlog.processors.TimeStamper(fmt="iso", utc=True),  # 5) إضافة توقيت UTC بصيغة ISO-8601 الموحدة
            structlog.processors.StackInfoRenderer(),  # 6) إرفاق تتبع المكدس إذا مرّر المبرمج stack_info=True
            structlog.processors.format_exc_info,  # 7) تحويل الاستثناء (exc_info أو logger.exception) لنص مقروء داخل الحقل exception
            structlog.processors.UnicodeDecoder(),  # 8) تحويل أي bytes قادمة من مكتبات خارجية لنص UTF-8 آمن
            _redact_sensitive_fields,  # 9) إخفاء أي أسرار أو توكنات قبل الطباعة النهائية (حتى داخل نص exception)
            structlog.processors.JSONRenderer(ensure_ascii=False),  # 10) إخراج السجل كسطر JSON واحد مع حفظ الحروف العربية واضحة
        ],  # نهاية خط المعالجات
        wrapper_class=structlog.stdlib.BoundLogger,  # الكلاس المغلّف الذي يوفر دوال info/warning/error/exception
        logger_factory=structlog.stdlib.LoggerFactory(),  # ربط structlog بمسجلات بايثون القياسية ليعمل المستوى والـ handlers
        cache_logger_on_first_use=True,  # حفظ إعدادات المسجّل بعد أول استخدام لتسريع السجلات أثناء التشغيل
    )  # نهاية ضبط structlog


def get_logger(name: str) -> structlog.stdlib.BoundLogger:  # الدالة التي تستوردها كل ملفات المشروع لإنشاء مسجّل باسم الملف
    return cast(structlog.stdlib.BoundLogger, structlog.get_logger(name))  # cast ترضي mypy صراحةً بدون # type: ignore
