"""The QR code image of a pass (spec 12.1), drawn on the server with segno."""

import segno

DARK = "#0c2340"  # the site's navy: dark enough for any phone camera or scanner
LIGHT = "#ffffff"


def svg_data_uri(token: str) -> str:
    """An SVG data URI for an <img>. Always a full QR code (`make_qr`): segno would pick a
    Micro QR for short data, which phone cameras and jsQR cannot read. Error correction M."""
    code = segno.make_qr(token, error="m")
    return code.svg_data_uri(scale=1, border=4, dark=DARK, light=LIGHT)
