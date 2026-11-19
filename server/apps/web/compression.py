"""Gzip for text the site sends: pages, JSON (the sync API's file contents
are base64 in JSON) and the like. Not event streams, which must reach the
browser or app as each event is written, and not images or PDFs, which are
compressed already. Static files are WhiteNoise's, pre-compressed."""

from django.middleware.gzip import GZipMiddleware

COMPRESSIBLE = ("text/html", "text/plain", "text/css", "text/markdown", "application/json", "application/javascript", "text/javascript")


class TextGZipMiddleware(GZipMiddleware):
    def process_response(self, request, response):
        content_type = response.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type not in COMPRESSIBLE:
            return response
        return super().process_response(request, response)
