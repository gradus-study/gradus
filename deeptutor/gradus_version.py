"""Gradus product version, independent of the DeepTutor distribution version."""

PRODUCT_VERSION = "0.2.4"
#: How Gradus names itself to the services it calls: product and version only.
USER_AGENT = f"Gradus/{PRODUCT_VERSION}"

__all__ = ("PRODUCT_VERSION", "USER_AGENT")
