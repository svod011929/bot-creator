"""Public LavePay Mini App signup link used in child-bot connection instructions.

Same URL and HTML helper as creator.lavepay_signup. Lives here so the child
process never imports the creator package.
"""
from __future__ import annotations

import html

LAVEPAY_SIGNUP_URL = "https://t.me/laveshka?startapp=ref_p8lzxfvu"


def lavepay_signup_link(label: str) -> str:
    """HTML anchor: the referral URL is hidden in the visible word."""
    return (
        f'<a href="{html.escape(LAVEPAY_SIGNUP_URL, quote=True)}">'
        f"{html.escape(label)}</a>"
    )
