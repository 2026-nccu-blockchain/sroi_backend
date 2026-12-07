from functools import lru_cache
from io import BytesIO

import segno

from app.core.config import get_settings


def public_form_url(public_token: str) -> str:
    base_url = get_settings().frontend_base_url.rstrip("/")
    return f"{base_url}/forms/{public_token}"


@lru_cache(maxsize=128)
def render_form_qr(url: str) -> bytes:
    image = BytesIO()
    segno.make_qr(url, error="M").save(image, kind="png", scale=12, border=4)
    return image.getvalue()
