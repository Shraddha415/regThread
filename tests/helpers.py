"""Shared test helpers. Nothing here touches the network."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pymupdf

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def make_pdf(*pages: str) -> bytes:
    """A real PDF with a text layer, one string per page (the test stand-in for a downloaded circular)."""
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_textbox(pymupdf.Rect(40, 40, 555, 800), text, fontsize=10)
    data = doc.tobytes()
    doc.close()
    return bytes(data)


def make_image_only_pdf(pages: int = 1) -> bytes:
    """A PDF of drawings only: no text layer at all, like a scan."""
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page()
        page.draw_rect(pymupdf.Rect(100, 100, 300, 300), fill=(0, 0, 0))
    data = doc.tobytes()
    doc.close()
    return bytes(data)


def routed_transport(
    routes: dict[str, httpx.Response | Callable[[httpx.Request], httpx.Response]],
    seen: list[str] | None = None,
) -> httpx.MockTransport:
    """A MockTransport answering by exact URL; ``/robots.txt`` is allowed everywhere; anything else is a 404
    so a test that fetches something it did not mean to fails loudly instead of silently succeeding."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        hit = routes.get(url)
        if hit is None:
            return httpx.Response(404, text=f"no route for {url}")
        return hit(request) if callable(hit) else hit

    return httpx.MockTransport(handler)
