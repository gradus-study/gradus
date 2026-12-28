"""Importable tasks for isolated-worker lifecycle tests."""


def allocate_bytes(size: int) -> int:
    """Touch each memory page so the worker's allocation affects its RSS."""
    payload = bytearray(size)
    for offset in range(0, size, 4096):
        payload[offset] = 1
    if payload:
        payload[-1] = 1
    return len(payload)
