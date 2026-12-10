"""Identity: accounts, roles, phone verification, sessions and password reset (spec 8.1).

Owns users, user_roles, otp_codes, refresh_tokens and password_reset_tokens. Other modules use
`service.py` (and `schemas.py`) only.
"""
