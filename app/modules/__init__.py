"""Domain modules (identity, host, listing, geo, ...), added gate by gate.

Boundary rules (spec section 6.2, enforced by `lint-imports`): each table belongs to one
module, and a module reaches another module only through that module's `service.py` or
`schemas.py`, never its models or router.
"""
