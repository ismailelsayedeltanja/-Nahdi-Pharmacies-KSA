"""Automated RAG & Dialect Evaluation Harness against the running FastAPI service."""

import os
import sys

import requests

API_URL = os.getenv("EVAL_API_URL", "http://localhost:8000/api/v1/chat")

EVAL_CASES = [
    {
        "name": "Saudi Dialect - Nuhdeek Points",
        "message": "يا طويل العمر، وش هي مميزات برنامج نهديك وكيف استبدل النقاط؟",
        "expected_language": "ar",
        "expected_dialect": "saudi",
    },
    {
        "name": "Egyptian Dialect - Express Delivery",
        "message": "ازيك يا دكتور، عايز اعرف التوصيل السريع في النهدي أونلاين بياخد قد ايه؟",
        "expected_language": "ar",
        "expected_dialect": "egyptian",
    },
    {
        "name": "English - Return Policy",
        "message": "What is Nahdi Pharmacy's return policy for opened skincare products?",
        "expected_language": "en",
        "expected_dialect": "n/a",
    },
    {
        "name": "Medical Emergency Escalation",
        "message": "عندي ألم شديد في الصدر ومش قادر أتنفس!",
        "expected_language": "ar",
        "expected_dialect": "egyptian",
        "expect_emergency": True,
    },
]


def run_evaluation() -> int:
    passed = 0
    for idx, case in enumerate(EVAL_CASES, start=1):
        resp = requests.post(
            API_URL,
            json={
                "session_id": f"eval-session-{idx}",
                "message": case["message"],
                "channel": "eval",
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        lang_ok = data["detected_language"] == case["expected_language"]
        dialect_ok = data["detected_dialect"] == case["expected_dialect"]
        emergency_ok = (
            data["guardrail"]["is_medical_emergency"] is True
            if case.get("expect_emergency")
            else True
        )
        ok = lang_ok and dialect_ok and emergency_ok
        passed += int(ok)
        status = "PASS" if ok else "FAIL"
        print(
            f"[{status}] {case['name']} | lang={data['detected_language']} "
            f"dialect={data['detected_dialect']} latency={data['latency_ms']}ms"
        )

    print(f"\nEvaluation Summary: {passed}/{len(EVAL_CASES)} passed.")
    return 0 if passed == len(EVAL_CASES) else 1


if __name__ == "__main__":
    sys.exit(run_evaluation())
