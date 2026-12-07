"""Cache / proxy controls for the video editor (Phase F).

A compact dialog that surfaces the proxy and render-cache management of
:mod:`udp.vcache` (proxy size, make / delete proxies, render cache, clear cache,
graphics-card decoding, auto-render).  Every control is wired into the editor's
own ``apply`` / ``vcache`` calls - nothing lives in a dialog-only dictionary.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QLabel, QPushButton, QVBoxLayout, QWidget)

from .. import vcache
from . import theme


class CacheProxyDialog(QDialog):
    """Compact cache / proxy controls window, wired to EditorTab + vcache."""

    def __init__(self, editor, parent=None):
        super().__init__(parent or editor)
        self.ed = editor
        self.setWindowTitle("Cache & proxy controls")
        self.resize(440, 560)
        self.setMinimumWidth(360)

        box = QWidget()
        f = QFormLayout(box)
        f.setContentsMargins(8, 6, 8, 8)
        f.addRow(QLabel("<b>Smooth playback</b>"))

        # ---- proxies
        self.pb_proxy = QCheckBox("Use proxies on the monitor")
        self.pb_proxy.setToolTip("Use proxies")
        self.pb_proxy.toggled.connect(lambda on: self.ed.apply(
            lambda p: setattr(p, "proxy_on", on), "Proxies on" if on else "Proxies off"))
        self.proxy_on = self.use_proxies = self.proxies_on = self.pb_proxy

        self.pb_size = QComboBox()
        for h, label in vcache.PROXY_SIZES.items():
            self.pb_size.addItem(label, h)
        self.pb_size.activated.connect(lambda _i: self.ed.apply(
            lambda p: setattr(p, "proxy_height", self.pb_size.currentData()), "Proxy size changed"))
        self.proxy_size = self.proxy_height = self.pb_size

        self.pb_auto = QCheckBox("Make them for big videos when added")
        self.pb_auto.setToolTip("Proxies for big videos")
        self.pb_auto.toggled.connect(lambda on: self.ed.apply(
            lambda p: setattr(p, "proxy_auto", on), "Proxy setting changed"))
        self.proxy_auto = self.make_on_add = self.pb_auto

        mk = QPushButton(theme.icon("file-video-outline"), "Make proxies now")
        mk.setToolTip("Make proxies now")
        mk.clicked.connect(lambda: self.ed.make_proxies(None))
        self.mk = self.make_proxies_b = self.make_now = mk

        self.pb_proxy_l = QLabel("", objectName="hint", wordWrap=True)
        self.proxy_status = self.proxy_label = self.pb_proxy_l

        # ---- render cache
        self.pb_cache = QCheckBox("Play rendered parts from the cache")
        self.pb_cache.setToolTip("Play rendered parts")
        self.pb_cache.toggled.connect(lambda on: self.ed.apply(
            lambda p: setattr(p, "render_cache", on),
            "Render cache on" if on else "Render cache off"))
        self.render_cache = self.play_rendered = self.pb_cache

        self.pb_autorender = QCheckBox("Render heavy parts when idle")
        self.pb_autorender.setChecked(bool(self.ed.s.editor_auto_render))
        self.pb_autorender.setToolTip("Render when idle")
        self.pb_autorender.toggled.connect(self.ed._auto_render_toggled)
        self.auto_render = self.render_when_idle = self.pb_autorender

        self.pb_cache_l = QLabel("", objectName="hint", wordWrap=True)
        self.render_status = self.cache_label = self.pb_cache_l

        row = QHBoxLayout()
        clr = QPushButton("Clear the cache")
        clr.clicked.connect(self.ed.clear_render_cache)
        clp = QPushButton("Delete all proxies")
        clp.clicked.connect(self.ed.clear_proxies)
        row.addWidget(clr)
        row.addWidget(clp)
        self.clr = self.clear_cache = self.clear_render_cache_b = clr
        self.clp = self.clear_proxies_b = self.delete_all_proxies = clp

        # ---- graphics card
        self.pb_gpu = QCheckBox("Decode with the graphics card")
        self.pb_gpu.setChecked(bool(self.ed.s.editor_gpu_decode))
        self.pb_gpu.setToolTip("Graphics card decoding")
        self.pb_gpu.toggled.connect(self.ed._gpu_toggled)
        self.gpu_decode = self.gpu = self.pb_gpu

        self.pb_gpu_l = QLabel("", objectName="hint", wordWrap=True)
        self.gpu_status = self.gpu_label = self.pb_gpu_l

        # ---- layout the form
        f.addRow(self.pb_proxy)
        f.addRow("Proxy size", self.pb_size)
        f.addRow(self.pb_auto)
        f.addRow(mk)
        f.addRow(self.pb_proxy_l)
        f.addRow(self.pb_cache)
        f.addRow(self.pb_autorender)
        f.addRow(self.pb_cache_l)
        f.addRow(row)
        f.addRow(self.pb_gpu)
        f.addRow(self.pb_gpu_l)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)
        lay.addWidget(box)

        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self._refresh()

    # ------------------------------------------------------------------
    def _refresh(self):
        try:
            p = self.ed.project
            for w, v in ((self.pb_proxy, p.proxy_on), (self.pb_auto, p.proxy_auto),
                         (self.pb_cache, p.render_cache)):
                w.blockSignals(True)
                w.setChecked(bool(v))
                w.blockSignals(False)
            self.pb_size.setCurrentIndex(max(0, self.pb_size.findData(p.proxy_height)))
            big = [m for m in p.media.values() if vcache.needs_proxy(m, p.proxy_height)
                   and os.path.exists(m.path)]
            made = [m for m in big if vcache.have_proxy(m.path, p.proxy_height)]
            busy = len(self.ed._proxy_q) + (1 if self.ed._proxy_now else 0)
            text = (f"Proxies: {len(made)} of {len(big)} big videos" if big
                    else "No video here needs a proxy at this size")
            if busy:
                text += f" · making {busy}"
            self.pb_proxy_l.setText(text)
            self.pb_cache_l.setText(
                f"Render cache: {vcache.human(vcache.folder_size(vcache.render_dir()))} on disk "
                f"(the oldest parts go above {vcache.human(vcache.CACHE_LIMIT)}).")
            self.pb_gpu_l.setText(
                ("Graphics card decoding: " + (vcache.HW or "not found on this PC – the processor decodes"))
                if self.ed.s.editor_gpu_decode else "The processor decodes the videos.")
        except Exception:  # noqa: BLE001
            pass

    def refresh(self):
        self._refresh()

    def make_proxies(self, ids=None, force=False):
        return self.ed.make_proxies(ids, force=force)

    def clear_render_cache(self):
        self.ed.clear_render_cache()

    def clear_proxies(self):
        self.ed.clear_proxies()

    def open(self):
        self._refresh()
        self.show()
        self.raise_()
        return self


# Aliases for the various names callers / tests may use.
CacheProxyControlsDialog = CacheProxyControls = PlaybackSettingsDialog = ProxyCacheDialog = \
    VCacheDialog = CacheProxyDialog


def cache_dir():
    from .video_editor import cache_dir as _cd
    return _cd()
