from typing import Any

import requests


EMAILJS_SEND_URL = "https://api.emailjs.com/api/v1.0/email/send"


class EmailDeliveryError(Exception):
    """Raised when EmailJS cannot accept a verification message."""


def emailjs_configured(config: Any) -> bool:
    return all(
        config.get(name)
        for name in (
            "EMAILJS_SERVICE_ID",
            "EMAILJS_TEMPLATE_ID",
            "EMAILJS_PUBLIC_KEY",
        )
    )


def send_verification_email(
    config: Any,
    *,
    email: str,
    name: str,
    code: str,
) -> None:
    if not emailjs_configured(config):
        raise EmailDeliveryError("Email verification is not configured.")

    payload = {
        "service_id": config["EMAILJS_SERVICE_ID"],
        "template_id": config["EMAILJS_TEMPLATE_ID"],
        "user_id": config["EMAILJS_PUBLIC_KEY"],
        "template_params": {
            "to_email": email,
            "to_name": name,
            "verification_code": code,
            "expiry_minutes": 10,
        },
    }
    if private_key := config.get("EMAILJS_PRIVATE_KEY"):
        payload["accessToken"] = private_key

    try:
        response = requests.post(EMAILJS_SEND_URL, json=payload, timeout=10)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise EmailDeliveryError("EmailJS could not deliver the message.") from exc
