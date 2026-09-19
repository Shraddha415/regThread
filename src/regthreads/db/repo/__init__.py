"""The repository layer.

§13.4-1: **all SQL lives here.** Services, adapters, the API and the CLI call these functions; nothing
outside this package builds a query or imports ``sqlalchemy.text``.
"""
