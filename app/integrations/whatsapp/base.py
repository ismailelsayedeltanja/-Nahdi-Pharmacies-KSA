"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/integrations/whatsapp/base.py` ده هو "العقد البرمجي الموحّد (Strategy
Interface)" لمزودي خدمة واتساب في المنصة — بيحدد الدوال الأساسية اللي لازم أي
مزود واتساب ينفذها (`send_text_message` لإرسال الرد، و`mark_message_as_read`
لعلامة القراءة الزرقاء)، بالإضافة لدورة حياة إغلاق الاتصالات النظيفة (`close`)
ودعم `async with` — علشان `WhatsAppWebhookService` يتعامل مع Meta Cloud API أو
Twilio (أو أي مزود جديد مستقبلاً) بنفس الكود بالظبط بدون أي ارتباط مباشر بمزود بعينه.

ليه التعديلات دي شغل شركات وبروداكشن؟
1) ضبط الأنواع الصارم (Strict Typing لـ mypy وPython 3.11+):
   تبديل `dict` المجردة إلى `dict[str, Any]` مع `from __future__ import annotations`
   علشان فحص الأنواع الصارم (`check.ps1 -Strict`) يعدّي بصفر أخطاء وتبقى عقود
   الإرجاع واضحة وموثّقة لكل المزودين.
2) إضافة خطاف إغلاق الموارد (`close`) ودعم مدير السياق غير المتزامن (`async with`):
   أضفنا دالة `async def close(self) -> None` كـ default غير مجبرة (non-abstract)
   علشان `WhatsAppWebhookService.close()` في `app_lifespan` يقدر يقفل الـ
   `httpx.AsyncClient` بتاع Meta أو Twilio بنظافة عند إيقاف السيرفر، وفي نفس
   الوقت ما نكسرش أي مزود بسيط أو Mock في الاختبارات ما عندوش اتصالات دائمة.
3) توحيد هوية المزود (`provider_name`) كصفة قياسية آمنة:
   تعريف `provider_name: str = "unknown"` على الكلاس الأساسي (بيتم تخصيصها في
   `meta_cloud.py` إلى `"meta"` وفي `twilio_provider.py` إلى `"twilio"`) لتوحيد
   اللوجات ومقاييس Prometheus من غير الحاجة لتخمين اسم المزود.

إزاي الملف ده مربوط بباقي المشروع؟
1) `app/integrations/whatsapp/meta_cloud.py`: يرث من `WhatsAppProvider` وينفّذ الإرسال وعلامة القراءة عبر Meta Graph API.
2) `app/integrations/whatsapp/twilio_provider.py`: يرث من `WhatsAppProvider` وينفّذ الإرسال عبر Twilio REST API.
3) `app/integrations/whatsapp/service.py`: يعتمد على عقد `WhatsAppProvider` فقط (Dependency Inversion) في `build_whatsapp_provider()` و`WhatsAppWebhookService`.
==============================================================================
"""  # وصف معماري شامل لدور الملف في طبقة تكامل واتساب محفوظ رسمياً في __doc__

from __future__ import (
    annotations,  # تأجيل قراءة أنواع البيانات لآخر الملف لضمان التوافق الكامل مع بايثون 3.11+
)

from abc import (  # أدوات بايثون القياسية لتعريف واجهة استراتيجية مجرّدة (Abstract Base Class)
    ABC,
    abstractmethod,
)
from types import (
    TracebackType,  # نوع مسار الاستثناء القياسي لدالة __aexit__ المتوافقة تماماً مع mypy الصارم
)
from typing import (  # Any لمرونة استجابات JSON من Meta/Twilio، وSelf (بايثون 3.11+) لإرجاع نفس نوع المزود في __aenter__
    Any,
    Self,
)


class WhatsAppProvider(ABC):  # العقد المجرّد الموحّد الذي يجب على كل مزود واتساب (Meta أو Twilio أو Mock) تطبيقه
    """Strategy interface implemented by Meta WhatsApp Cloud API and Twilio providers."""  # وصف الواجهة

    provider_name: str = "unknown"  # اسم المزود القياسي المستخدم في اللوجات ومقاييس Prometheus (يُخصص في كل مزود فعلي)

    @abstractmethod  # عقد إجباري: كل مزود لازم يطبّق إرسال الرسالة النصية
    async def send_text_message(self, recipient_phone: str, text: str) -> dict[str, Any]:  # إرسال رد نصي موثق لعميل واتساب
        """Send a plain text message to a WhatsApp user and return provider metadata."""  # وصف الدالة

    @abstractmethod  # عقد إجباري: كل مزود لازم يوفّر معالجة لعلامة القراءة الزرقاء (أو تجاهلها بنظافة لو غير مدعومة)
    async def mark_message_as_read(self, message_id: str) -> None:  # إرسال إشعار "تمت القراءة" عند دعم المزود له
        """Send blue-tick read receipt when supported by the provider."""  # وصف الدالة

    async def close(self) -> None:  # خطاف اختياري (غير مجبر) لإغلاق جراج اتصالات HTTP بنظافة عند إيقاف FastAPI بدون كسر أي Mock
        """Release underlying HTTP pools or network resources cleanly on application shutdown."""  # وصف الدالة
        return None  # التنفيذ الافتراضي لا يفعل شيئاً للمزودين أو الـ Mocks التي لا تفتح جلسة دائمة

    async def __aenter__(self) -> Self:  # السماح باستخدام أي مزود واتساب داخل `async with` في السكريبتات والاختبارات
        """Enter async context manager returning the provider instance."""  # وصف الدالة
        return self  # إرجاع نفس نسخة المزود

    async def __aexit__(  # ضمان إغلاق الاتصالات تلقائياً عند الخروج من كتلة `async with` حتى لو حصل استثناء
        self,  # النسخة الحالية
        exc_type: type[BaseException] | None,  # نوع الاستثناء إن وُجد
        exc_val: BaseException | None,  # قيمة الاستثناء إن وُجد
        exc_tb: TracebackType | None,  # تتبع المكدس إن وُجد
    ) -> None:  # لا يكتم الاستثناءات
        """Ensure provider resources are closed cleanly upon exiting an async context."""  # وصف الدالة
        await self.close()  # استدعاء دالة الإغلاق الموحّدة
