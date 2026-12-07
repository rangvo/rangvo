"""File types the app knows – plain sets, no heavy imports.

Kept apart from reader_core (PyMuPDF) and images (Pillow) so that the main window can use them without loading
those libraries at start-up (measured: PyMuPDF alone adds ~38 MB of memory; Pillow + HEIC support ~13 MB)."""

BOOK_EXTS = {".pdf", ".epub", ".mobi", ".azw", ".azw3", ".fb2", ".cbz", ".cbr", ".xps", ".oxps",
             ".txt", ".html", ".htm", ".xhtml", ".svg", ".md",
             ".docx", ".doc", ".odt", ".rtf", ".djvu", ".djv"}      # (Phase 64: through reader_formats)
# Phase 64: office documents are read when you open them – a folder scan or a finished download doesn't make every
# letter and form a "book"
DOCUMENT_EXTS = {".docx", ".doc", ".odt", ".rtf"}
REFLOW_EXTS = {".epub", ".mobi", ".azw", ".azw3", ".fb2", ".txt", ".html", ".htm", ".xhtml", ".md"}

RAW_EXTS = {".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2", ".pef", ".srw", ".nrw",
            ".kdc", ".mrw", ".x3f", ".3fr", ".erf", ".mef", ".mos"}
IMAGE_INPUT_EXTS = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".apng", ".gif", ".bmp", ".dib", ".tif",
                    ".tiff", ".webp", ".avif", ".heic", ".heif", ".ico", ".icns", ".psd", ".tga", ".jp2",
                    ".j2k", ".jpx", ".pcx", ".ppm", ".pgm", ".pbm", ".pnm", ".sgi", ".rgb", ".dds", ".eps",
                    ".xbm", ".im", ".msp", ".qoi", ".pdf"} | RAW_EXTS
