# modern_marking_gui.py
# ---------------------
from __future__ import annotations

import os
import sys
import socket
import time
import math
import json
import re
import shutil
from dataclasses import dataclass
from typing import Generator, List, Optional, Tuple, Union, Dict, Any
from pathlib import Path

from PyQt6.QtCore import (
    Qt, QThread, pyqtSignal, QSettings, QSize, QByteArray, QPoint
)
from PyQt6.QtGui import (
    QColor, QPainter, QPen, QBrush, QPixmap, QShortcut, QKeySequence, QIcon,
    QAction, QPainterPath
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QDialog,
    QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox,
    QLabel, QLineEdit, QCheckBox, QComboBox,
    QSlider, QDoubleSpinBox, QSpinBox, QPushButton, QListWidget, QListWidgetItem,
    QMessageBox, QInputDialog, QDialogButtonBox, QFormLayout, QSplitter, QScrollArea,
    QTabWidget, QToolBar, QStatusBar, QColorDialog, QToolBox
)

# -----------------------------
# Pfade für Konfiguration/Profiles
# -----------------------------
CONFIG_DIR = Path.home() / ".simos_vision" / "markingapp"
CONFIG_DIR.mkdir(parents=True, exist_ok=True)

def _sanitize_name(name: str) -> str:
    name = (name or "").strip().replace(" ", "_")
    name = re.sub(r"[^A-Za-z0-9_\-]", "", name)
    return name or "default"

def _category_path(cat: str) -> Path:
    return CONFIG_DIR / _sanitize_name(cat)

def _profile_path(cat: str, name: str) -> Path:
    return _category_path(cat) / f"{_sanitize_name(name)}.json"

def _list_categories() -> list[str]:
    return sorted(p.name for p in CONFIG_DIR.iterdir() if p.is_dir())

def _list_profiles(cat: str) -> list[str]:
    cdir = _category_path(cat)
    if not cdir.exists():
        return []
    return sorted(p.stem for p in cdir.glob("*.json"))

# -----------------------------
# Einheiten / Umrechnung
# -----------------------------
UNIT_LIST = ["m", "cm", "mm", "um", "px"]  # µm als 'um'
_MM_FACTOR = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "um": 0.001}  # physikalisch zu mm

def convert_value(val: float, src: str, dst: str, px_pitch_mm: float) -> Optional[float]:
    if src == dst:
        return val
    phys_src = src in _MM_FACTOR
    phys_dst = dst in _MM_FACTOR
    if src == "px" and phys_dst:
        if px_pitch_mm > 0:
            mm = val * px_pitch_mm
            return mm / _MM_FACTOR[dst]
        return None
    if dst == "px" and phys_src:
        if px_pitch_mm > 0:
            mm = val * _MM_FACTOR[src]
            return mm / px_pitch_mm
        return None
    if phys_src and phys_dst:
        mm = val * _MM_FACTOR[src]
        return mm / _MM_FACTOR[dst]
    if src == "px" and dst == "px":
        return val
    return None

def to_mm(val: float, unit: str, px_pitch_mm: float) -> Optional[float]:
    if unit in _MM_FACTOR:
        return val * _MM_FACTOR[unit]
    if unit == "px" and px_pitch_mm > 0:
        return val * px_pitch_mm
    return None

# -----------------------------
# Disclaimer (einmalig anzeigen)
# -----------------------------
def show_disclaimer_once() -> None:
    settings = QSettings("SimosVision", "MarkingApp")
    if settings.value("disclaimer/accepted", "false") == "true":
        return
    dlg = QMessageBox()
    dlg.setIcon(QMessageBox.Icon.Warning)
    dlg.setWindowTitle("Hinweis / Haftungsausschluss")
    dlg.setTextFormat(Qt.TextFormat.RichText)
    dlg.setText(
        "<b>Hinweis / Haftungsausschluss</b><br>"
        "Diese Software dient ausschließlich der <b>optischen Visualisierung</b>.<br>"
        "Sie ist <b>nicht</b> für sicherheitsrelevante oder qualitätsentscheidende Funktionen vorgesehen.<br>"
        "Entscheidungen über Produktqualität dürfen <b>nicht</b> auf Basis dieser Anzeige allein getroffen werden."
    )
    chk = QCheckBox("Nicht mehr anzeigen")
    dlg.setCheckBox(chk)
    dlg.setStandardButtons(QMessageBox.StandardButton.Ok)
    dlg.exec()
    if chk.isChecked():
        settings.setValue("disclaimer/accepted", "true")

# -----------------------------
# Daten / Parser (+ Metadaten)
# -----------------------------
# Packet:
#   ("band", [floats]) | ("xy", [(x,y)]) | ("class", "KategorieName") | ("meta", Dict[str,str])
Packet = Tuple[str, Union[List[float], List[Tuple[float, float]], str, Dict[str, str]]]

_META_KV = re.compile(r"([A-Za-z0-9_\-.]+)\s*=\s*([^ \t]+)")

def _parse_line(line: str) -> Optional[Packet]:
    s = line.strip()
    if not s or s.startswith("#"):
        return None
    # class= / cls=
    m = re.match(r"^(?:class|cls)\s*=\s*(.+)$", s, re.IGNORECASE)
    if m:
        return ("class", m.group(1).strip())
    # meta key=value
    if "=" in s and "," not in s:
        kvs = dict(_META_KV.findall(s))
        if kvs:
            return ("meta", kvs)
    # xy
    if "," in s:
        pairs: List[Tuple[float, float]] = []
        for token in s.split():
            if "," not in token:
                continue
            xs, ys = token.split(",", 1)
            try:
                x = float(xs); y = float(ys)
                pairs.append((x, y))
            except ValueError:
                continue
        return ("xy", pairs) if pairs else None
    # band
    xs: List[float] = []
    for t in s.split():
        try:
            xs.append(float(t))
        except ValueError:
            continue
    return ("band", xs) if xs else None

def receive_packets(ip_address: str = "", port: int = 5000) -> Generator[Packet, None, None]:
    if not ip_address:
        yield from simulation_packets(mode="band")
        return
    try:
        with socket.create_connection((ip_address, port), timeout=5) as sock:
            sock.settimeout(2.0)
            buffer = b""
            while True:
                chunk = sock.recv(2048)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    pkt = _parse_line(line.decode(errors="ignore"))
                    if pkt is not None:
                        yield pkt
    except Exception as e:
        print(f"[Netzwerkfehler] {e} -> Simulation")
        yield from simulation_packets(mode="band")

def simulation_packets(mode: str = "band") -> Generator[Packet, None, None]:
    start = time.time()
    W = 4480.0
    classes = ["ok", "warn", "kritisch"]
    while True:
        t = time.time() - start
        if mode == "xy":
            r = 0.3
            x = 0.5 + r * math.cos(t * 0.9)
            y = 0.5 + r * math.sin(t * 1.2)
            yield ("xy", [(x, y)])
            if int(t) % 7 == 0:
                yield ("meta", {"temp": f"{30+int(5*math.sin(t))}"})
        else:
            speed_px_s = 2560 / 3.0
            x_px = (t * speed_px_s) % W
            x_val = (x_px / W) * 1.0
            yield ("band", [x_val])
            if int(t) % 5 == 0:
                yield ("class", classes[int(t) % len(classes)])
        time.sleep(0.02)

# -----------------------------
# Gemeinsames Zeichnen und Forms
# -----------------------------
def _draw_shape(p: QPainter, shape: str, x: int, y: int, g: int, brush_col: QColor) -> None:
    half = g // 2
    p.setBrush(QBrush(brush_col) if "gefüllt" in shape else Qt.BrushStyle.NoBrush)
    if shape == "Punkt":
        p.drawPoint(x, y); return
    if shape == "Kreuz":
        p.drawLine(x - half, y, x + half, y)
        p.drawLine(x, y - half, x, y + half); return
    if shape == "Kreis (Rand)":
        p.setBrush(Qt.BrushStyle.NoBrush); p.drawEllipse(x - half, y - half, g, g); return
    if shape == "Kreis (gefüllt)":
        p.drawEllipse(x - half, y - half, g, g); return
    if shape == "Quadrat (Rand)":
        p.setBrush(Qt.BrushStyle.NoBrush); p.drawRect(x - half, y - half, g, g); return
    if shape == "Quadrat (gefüllt)":
        p.fillRect(x - half, y - half, g, g, QBrush(brush_col)); return
    # Dreieck / Raute
    path = QPainterPath()
    if "Dreieck" in shape:
        path.moveTo(x, y - half); path.lineTo(x - half, y + half); path.lineTo(x + half, y + half); path.closeSubpath()
    elif "Raute" in shape:
        path.moveTo(x, y - half); path.lineTo(x - half, y); path.lineTo(x, y + half); path.lineTo(x + half, y); path.closeSubpath()
    if "(Rand)" in shape:
        brush = p.brush(); p.setBrush(Qt.BrushStyle.NoBrush); p.drawPath(path); p.setBrush(brush)
    else:
        p.fillPath(path, QBrush(brush_col))

def draw_projection(p: QPainter, W: int, H: int, s: "MarkerSettings",
                    packet: Optional[Packet], calib_on: bool) -> None:
    p.fillRect(0, 0, W, H, QColor("black"))

    def cat_colour() -> Optional[QColor]:
        cls = s.active_class
        if not cls: return None
        hexcol = s.categories.get(cls)
        return QColor(hexcol) if hexcol else None
    if s.mode == "band":
        if s.calib_active:
            start_px = int(W * s.calib_start_ppm / 1000); end_px = int(W * s.calib_end_ppm / 1000)
            p.setPen(QPen(QColor("green"), 2, Qt.PenStyle.DashLine))
            p.drawLine(start_px, 0, start_px, H); p.drawLine(end_px, 0, end_px, H)
            return
        col = cat_colour() or s.band_colour
        p.setPen(QPen(col, 3))
        y_px = int(H * s.y_percent / 100)
        start_px = int(W * s.calib_start_ppm / 1000); end_px = int(W * s.calib_end_ppm / 1000)
        if end_px > start_px:
            cal_len_in_input = convert_value(s.calib_length_value, s.calib_length_unit, s.band_input_unit, s.pixel_pitch_mm) or s.calib_length_value
            px_per_input = (end_px - start_px) / max(cal_len_in_input, 1e-9); origin_px = start_px
        else:
            cal_len_in_input = convert_value(s.calib_length_value, s.calib_length_unit, s.band_input_unit, s.pixel_pitch_mm) or s.calib_length_value
            px_per_input = W / max(cal_len_in_input, 1e-9); origin_px = 0
        xs: List[float] = []
        if packet and packet[0] == "band": xs = packet[1]  # type: ignore[assignment]
        for value in xs:
            x_px = int(origin_px + (value - s.offset_value) * px_per_input)
            _draw_shape(p, s.band_shape, x_px, y_px, s.band_size_px, col)
        if s.band_crosshair:
            p.setPen(QPen(QColor("white"), 1, Qt.PenStyle.DashLine))
            p.drawLine(0, y_px, W, y_px); p.drawLine(W // 2, 0, W // 2, H)
        return

    # Fläche
    rx0 = int(s.rect_x0 * W); ry0 = int(s.rect_y0 * H)
    rw  = int(s.rect_w  * W); rh  = int(s.rect_h  * H)
    rx1, ry1 = rx0 + rw, ry0 + rh
    if s.show_grid and s.grid_n > 1:
        p.setPen(QPen(QColor(60, 60, 60), 1, Qt.PenStyle.DotLine))
        for i in range(1, s.grid_n):
            gx = rx0 + int(rw * i / s.grid_n); gy = ry0 + int(rh * i / s.grid_n)
            p.drawLine(gx, ry0, gx, ry1); p.drawLine(rx0, gy, rx1, gy)
    col = cat_colour() or s.area_colour
    p.setPen(QPen(col, 3))
    pts: List[Tuple[float, float]] = []
    if packet and packet[0] == "xy": pts = packet[1]  # type: ignore[assignment]
    w_phys = convert_value(s.area_width_value, s.area_size_unit, s.area_input_unit, s.pixel_pitch_mm) or s.area_width_value
    h_phys = convert_value(s.area_height_value, s.area_size_unit, s.area_input_unit, s.pixel_pitch_mm) or s.area_height_value
    sx = rw / max(w_phys, 1e-9); sy = rh / max(h_phys, 1e-9)
    for (vx, vy) in pts:
        if 0 <= vx <= w_phys and 0 <= vy <= h_phys:
            x_px = int(rx0 + vx * sx); y_px = int(ry0 + vy * sy)
            _draw_shape(p, s.area_shape, x_px, y_px, s.area_size_px, col)
    if calib_on:
        p.setPen(QPen(QColor("green"), 2))
        p.setBrush(Qt.BrushStyle.NoBrush); p.drawRect(rx0, ry0, rw, rh)
        r = 7; p.setBrush(QBrush(QColor("green")))
        for cx, cy in [(rx0, ry0), (rx1, ry0), (rx0, ry1), (rx1, ry1)]:
            p.drawEllipse(cx - r, cy - r, 2*r, 2*r)
        p.setPen(QPen(QColor("green"), 1, Qt.PenStyle.DashLine))
        p.drawLine((rx0+rx1)//2, ry0, (rx0+rx1)//2, ry1)
        p.drawLine(rx0, (ry0+ry1)//2, rx1, (ry0+ry1)//2)

# -----------------------------
# Regel-Engine
# -----------------------------
@dataclass
class Rule:
    field: str  # 'band' | 'x' | 'y' | 'meta.<key>'
    op: str     # 'lt','le','gt','ge','eq','between','contains'
    value: str
    value2: Optional[str]
    category: str

@dataclass
class MarkerSettings:
    mode: str
    pixel_pitch_mm: float
    band_shape: str; band_colour: QColor; band_size_px: int; band_crosshair: bool
    y_percent: int; band_input_unit: str; offset_value: float
    calib_active: bool; calib_start_ppm: int; calib_end_ppm: int
    calib_length_value: float; calib_length_unit: str
    area_shape: str; area_colour: QColor; area_size_px: int
    area_input_unit: str; area_size_unit: str; area_width_value: float; area_height_value: float
    rect_x0: float; rect_y0: float; rect_w: float; rect_h: float
    show_grid: bool; grid_n: int
    categories: Dict[str, str]; rules: List[Rule]; active_class: Optional[str]

# -----------------------------
# Projektorfenster (rahmenlos, topmost optional)
# -----------------------------
class ProjectionWindow(QWidget):
    rectChanged = pyqtSignal(float, float, float, float)
    def __init__(self, s: MarkerSettings, always_on_top: bool, logo_path: str = "logo.png") -> None:
        super().__init__()
        flags = Qt.WindowType.FramelessWindowHint
        if always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        if os.path.exists(logo_path):
            self.setWindowIcon(QIcon(logo_path))
        self._s = s
        self._packet: Optional[Packet] = None
        QShortcut(QKeySequence("F11"), self).activated.connect(self._toggle_fullscreen)
        self._is_fullscreen = False
        self._calib_on = False
        self._drag_mode = None
        self._drag_start_px: Optional[Tuple[int, int]] = None
        self._rect_at_press: Optional[Tuple[float, float, float, float]] = None

    def set_always_on_top(self, on: bool) -> None:
        flags = Qt.WindowType.FramelessWindowHint
        if on:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.show(); self.raise_()

    def set_calibration(self, on: bool) -> None:
        self._calib_on = on
        self.update()

    def update_settings(self, s: MarkerSettings) -> None:
        self._s = s
        self.update()

    def update_packet(self, pkt: Packet) -> None:
        self._packet = pkt
        self.update()

    def show_on_secondary(self) -> None:
        screens = QApplication.screens()
        if len(screens) > 1:
            self.setGeometry(screens[1].geometry())
        self.showFullScreen()
        self._is_fullscreen = True

    def _toggle_fullscreen(self) -> None:
        if self._is_fullscreen:
            self.showNormal()
        else:
            self.showFullScreen()
        self._is_fullscreen = not self._is_fullscreen

    def paintEvent(self, _ev) -> None:  # type: ignore[override]
        p = QPainter(self)
        draw_projection(p, self.width(), self.height(), self._s, self._packet, self._calib_on)

    # Maus für Rechteck
    def mousePressEvent(self, e):  # type: ignore[override]
        if self._s.mode != "flaeche" or not self._calib_on:
            return
        W, H = self.width(), self.height()
        rx0 = int(self._s.rect_x0 * W); ry0 = int(self._s.rect_y0 * H)
        rw  = int(self._s.rect_w  * W); rh  = int(self._s.rect_h  * H)
        rx1, ry1 = rx0 + rw, ry0 + rh
        x, y = int(e.position().x()), int(e.position().y())
        r = 10
        if (abs(x - rx0) <= r and abs(y - ry0) <= r): self._drag_mode = "tl"
        elif (abs(x - rx1) <= r and abs(y - ry0) <= r): self._drag_mode = "tr"
        elif (abs(x - rx0) <= r and abs(y - ry1) <= r): self._drag_mode = "bl"
        elif (abs(x - rx1) <= r and abs(y - ry1) <= r): self._drag_mode = "br"
        elif rx0 <= x <= rx1 and ry0 <= y <= ry1: self._drag_mode = "move"
        else: self._drag_mode = None
        if self._drag_mode:
            self._drag_start_px = (x, y)
            self._rect_at_press = (self._s.rect_x0, self._s.rect_y0, self._s.rect_w, self._s.rect_h)

    def mouseMoveEvent(self, e):  # type: ignore[override]
        if not (self._s.mode == "flaeche" and self._calib_on and self._drag_mode and self._drag_start_px and self._rect_at_press):
            return
        W, H = self.width(), self.height()
        x, y = int(e.position().x()), int(e.position().y())
        dx = (x - self._drag_start_px[0]) / max(W, 1)
        dy = (y - self._drag_start_px[1]) / max(H, 1)
        x0, y0, w, h = self._rect_at_press
        if self._drag_mode == "move":
            nx0 = min(max(x0 + dx, 0.0), 1.0 - w)
            ny0 = min(max(y0 + dy, 0.0), 1.0 - h)
            self._s.rect_x0, self._s.rect_y0 = nx0, ny0
        elif self._drag_mode == "tl":
            nx0 = min(max(x0 + dx, 0.0), x0 + w - 0.02)
            ny0 = min(max(y0 + dy, 0.0), y0 + h - 0.02)
            self._s.rect_w  = (x0 + w) - nx0
            self._s.rect_h  = (y0 + h) - ny0
            self._s.rect_x0 = nx0
            self._s.rect_y0 = ny0
        elif self._drag_mode == "tr":
            nx1 = max(min(x0 + w + dx, 1.0), x0 + 0.02)
            ny0 = min(max(y0 + dy, 0.0), y0 + h - 0.02)
            self._s.rect_w  = nx1 - x0
            self._s.rect_h  = (y0 + h) - ny0
            self._s.rect_y0 = ny0
        elif self._drag_mode == "bl":
            nx0 = min(max(x0 + dx, 0.0), x0 + w - 0.02)
            ny1 = max(min(y0 + h + dy, 1.0), y0 + 0.02)
            self._s.rect_w  = (x0 + w) - nx0
            self._s.rect_h  = ny1 - y0
            self._s.rect_x0 = nx0
        elif self._drag_mode == "br":
            nx1 = max(min(x0 + w + dx, 1.0), x0 + 0.02)
            ny1 = max(min(y0 + h + dy, 1.0), y0 + 0.02)
            self._s.rect_w  = nx1 - x0
            self._s.rect_h  = ny1 - y0
        self.rectChanged.emit(self._s.rect_x0, self._s.rect_y0, self._s.rect_w, self._s.rect_h)
        self.update()

    def mouseReleaseEvent(self, _e):  # type: ignore[override]
        self._drag_mode = None
        self._drag_start_px = None
        self._rect_at_press = None

# -----------------------------
# Mini‑Vorschau (in der GUI)
# -----------------------------
class PreviewWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._s: Optional[MarkerSettings] = None
        self._packet: Optional[Packet] = None
        self.setMinimumHeight(250)
        self.setAutoFillBackground(True)
    def set_settings(self, s: MarkerSettings):
        self._s = s; self.update()
    def set_packet(self, pkt: Packet):
        self._packet = pkt; self.update()
    def paintEvent(self, _e):  # type: ignore[override]
        p = QPainter(self)
        if not self._s:
            p.fillRect(self.rect(), QColor("black")); return
        draw_projection(p, self.width(), self.height(), self._s, self._packet, calib_on=False)

# -----------------------------
# Daten-Thread
# -----------------------------
class DataReceiverThread(QThread):
    packet_signal = pyqtSignal(object)
    def __init__(self, ip_address: str, simulate: bool, sim_mode: str) -> None:
        super().__init__()
        self._running = True
        self._ip = ip_address
        self._simulate = simulate
        self._sim_mode = sim_mode
    def run(self) -> None:
        if self._simulate or not self._ip:
            gen = simulation_packets(mode=self._sim_mode)
        else:
            gen = receive_packets(ip_address=self._ip)
        for pkt in gen:
            if not self._running:
                break
            self.packet_signal.emit(pkt)
    def stop(self) -> None:
        self._running = False
        self.quit()

# -----------------------------
# Regel-Dialog (Kategorie-Zuordnung)
# -----------------------------
class RuleDialog(QDialog):
    def __init__(self, parent: QWidget, categories: list[str], rule: Optional[Rule] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Regel bearbeiten")
        if os.path.exists("logo.png"):
            self.setWindowIcon(QIcon("logo.png"))
        form = QFormLayout(self)
        self.field = QComboBox()
        self.field.addItems(["band", "x", "y", "meta.<key>"])
        self.op = QComboBox()
        self.op.addItems(["lt","le","gt","ge","eq","between","contains"])
        self.val1 = QLineEdit()
        self.val2 = QLineEdit(); self.val2.setPlaceholderText("nur für 'between'")
        self.cat  = QComboBox(); self.cat.addItems(categories if categories else ["default"])
        if rule:
            self.field.setCurrentText(rule.field)
            self.op.setCurrentText(rule.op)
            self.val1.setText(rule.value)
            self.val2.setText(rule.value2 or "")
            self.cat.setCurrentText(rule.category)
        form.addRow("Feld:", self.field)
        form.addRow("Operator:", self.op)
        form.addRow("Wert 1:", self.val1)
        form.addRow("Wert 2:", self.val2)
        form.addRow("Kategorie:", self.cat)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(btns)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
    def get_rule(self) -> Rule:
        v2 = self.val2.text().strip()
        return Rule(field=self.field.currentText(), op=self.op.currentText(), value=self.val1.text().strip(), value2=(v2 if v2 else None), category=self.cat.currentText())

# -----------------------------
# Hauptfenster – kompakte, freundliche UI
# -----------------------------
class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Simos Vision – Marker‑Projektor")
        if os.path.exists("logo.png"):
            self.setWindowIcon(QIcon("logo.png"))
        self.setMinimumSize(1200, 720)

        self.receiver_thread: Optional[DataReceiverThread] = None
        self.projector_window: Optional[ProjectionWindow] = None
        self.current_category: str = "default"
        self.current_profile: str = "default"
        self.always_on_top = False  # 1‑Monitor: Aus
        self.projector_visible = False

        self._colour_map = {"Rot": QColor("red"), "Grün": QColor("green"), "Blau": QColor("blue"),
                            "Gelb": QColor("yellow"), "Weiß": QColor("white"), "Orange": QColor("orange")}

        # Toolbar
        tb = QToolBar("Aktionen"); tb.setMovable(False); self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        self.act_start = QAction("Start", self)
        self.act_stop  = QAction("Stop", self)
        self.act_show  = QAction("Projektor anzeigen", self); self.act_show.setCheckable(True)
        self.act_top   = QAction("Immer oben", self); self.act_top.setCheckable(True)
        self.act_full  = QAction("Vollbild", self)
        self.act_save  = QAction("Speichern…", self)
        self.act_manage= QAction("Profile…", self)
        self.act_calib = QAction("Rechteck-Kalib", self); self.act_calib.setCheckable(True)
        self.act_focus = QAction("Hauptfenster nach vorn", self)
        for a in (self.act_start, self.act_stop, self.act_show, self.act_top, self.act_full, self.act_calib, self.act_save, self.act_manage, self.act_focus):
            tb.addAction(a)

        # Preview + Live rechts, Config links
        splitter = QSplitter(Qt.Orientation.Horizontal); self.setCentralWidget(splitter)
        # Linke Seite
        left_container = QWidget(); left_layout = QVBoxLayout(left_container); left_layout.setContentsMargins(6,6,6,6)
        tabs = QTabWidget(); left_layout.addWidget(tabs)
        self._build_tab_quelle(tabs)
        self._build_tab_band(tabs)
        self._build_tab_flaeche(tabs)
        self._build_tab_einheiten(tabs)
        self._build_tab_kategorien(tabs)
        self._build_tab_advanced(tabs)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(left_container)
        splitter.addWidget(scroll)
        # Rechte Seite
        right = QWidget(); rL = QVBoxLayout(right); rL.setContentsMargins(6,6,6,6)
        self.preview = PreviewWidget(); rL.addWidget(QLabel("Mini‑Vorschau")); rL.addWidget(self.preview, 1)
        rL.addSpacing(8); rL.addWidget(QLabel("Live‑Werte (kompakt)"))
        self.values_list = QListWidget(); self.values_list.setMaximumHeight(150); rL.addWidget(self.values_list)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1); splitter.setStretchFactor(1, 1)
        # Statusbar
        self.status = QStatusBar(); self.setStatusBar(self.status)
        self.status_profile = QLabel("Profil: –"); self.status.addPermanentWidget(self.status_profile)
        # Connections
        self.act_start.triggered.connect(self.start_projection)
        self.act_stop .triggered.connect(self.stop_projection)
        self.act_show .toggled.connect(self._toggle_projector_visible)
        self.act_top  .toggled.connect(self._toggle_topmost)
        self.act_full .triggered.connect(self._full_projector)
        self.act_save .triggered.connect(self.save_profile_dialog)
        self.act_manage.triggered.connect(self.open_profile_manager)
        self.act_calib.toggled.connect(self._toggle_rect_calib)
        self.act_focus.triggered.connect(self._focus_main)
        # Shortcut: F12 toggles projector
        QShortcut(QKeySequence("F12"), self).activated.connect(lambda: self.act_show.toggle())
        # Settings
        self._qs = QSettings("SimosVision", "MarkingApp")
        geo = self._qs.value("main/geometry", None, type=QByteArray)
        if isinstance(geo, QByteArray) and not geo.isEmpty(): self.restoreGeometry(geo)
        state = self._qs.value("main/splitter", None, type=QByteArray)
        if isinstance(state, QByteArray) and not state.isEmpty(): splitter.restoreState(state)
        splitter.splitterMoved.connect(lambda *_: self._qs.setValue("main/splitter", splitter.saveState()))
        last_cat = self._qs.value("profiles/last_cat", "default")
        last_name = self._qs.value("profiles/last_name", "default")
        if isinstance(last_cat, str) and isinstance(last_name, str) and _profile_path(last_cat, last_name).exists():
            self.current_category = last_cat; self.current_profile = last_name; self._load_profile(self.current_category, self.current_profile)
        self._refresh_profile_label()
        # initial sync
        self._toggle_mode_controls(self.mode_combo.currentText())
        self._update_band_offset_label()
        self._on_auto_pitch_changed(self.auto_pixel_pitch_check.isChecked())
        self._push_settings_to_preview()
        # meta/band history
        self._last_meta: Dict[str, str] = {}
        self._last_band_val: Optional[float] = None
        self._last_xy: Optional[Tuple[float, float]] = None
    # Tabs creation
    def _wrap_form(self, title: str, form: QFormLayout) -> QWidget:
        gb = QGroupBox(title); gb.setLayout(form)
        w = QWidget(); lay = QVBoxLayout(w); lay.addWidget(gb); lay.addStretch(); return w
    def _build_tab_quelle(self, tabs: QTabWidget) -> None:
        form = QFormLayout()
        self.ip_edit = QLineEdit(); self.ip_edit.setPlaceholderText("z. B. 192.168.0.10")
        self.sim_check = QCheckBox("Simulation")
        self.mode_combo = QComboBox(); self.mode_combo.addItems(["Band", "Fläche"])
        self.mode_combo.currentTextChanged.connect(self._toggle_mode_controls)
        form.addRow("IP‑Adresse:", self.ip_edit)
        form.addRow("Simulation:", self.sim_check)
        form.addRow("Modus:", self.mode_combo)
        tabs.addTab(self._wrap_form("Quelle & Modus", form), "Start")
    def _build_tab_band(self, tabs: QTabWidget) -> None:
        form = QFormLayout()
        self.band_shape_combo = QComboBox(); self.band_shape_combo.addItems([
            "Punkt","Kreuz","Kreis (Rand)","Kreis (gefüllt)","Quadrat (Rand)","Quadrat (gefüllt)","Dreieck (Rand)","Dreieck (gefüllt)","Raute (Rand)","Raute (gefüllt)"
        ])
        self.band_colour_combo = QComboBox(); self.band_colour_combo.addItems(list(self._colour_map.keys())); self.band_colour_combo.setCurrentText("Rot")
        self.band_size_slider = QSlider(Qt.Orientation.Horizontal); self.band_size_slider.setRange(5, 200); self.band_size_slider.setValue(32)
        self.band_crosshair_check = QCheckBox("Fadenkreuz anzeigen")
        self.y_slider = QSlider(Qt.Orientation.Horizontal); self.y_slider.setRange(0, 100); self.y_slider.setValue(50)
        self.calib_check  = QCheckBox("Kalibrier‑Ansicht (grüne Linien)")
        self.calib_start  = QSlider(Qt.Orientation.Horizontal); self.calib_start.setRange(0, 1000); self.calib_start.setValue(0)
        self.calib_end    = QSlider(Qt.Orientation.Horizontal); self.calib_end.setRange(0, 1000); self.calib_end.setValue(1000)
        self.calib_len_val  = QDoubleSpinBox(); self.calib_len_val.setRange(0.001, 1e12); self.calib_len_val.setDecimals(3); self.calib_len_val.setValue(1.0)
        self.calib_len_unit = QComboBox(); self.calib_len_unit.addItems(UNIT_LIST); self.calib_len_unit.setCurrentText("m")
        self.band_input_unit_combo = QComboBox(); self.band_input_unit_combo.addItems(UNIT_LIST); self.band_input_unit_combo.setCurrentText("m")
        self.offset_label = QLabel("Offset (m):")
        self.offset_spin = QDoubleSpinBox(); self.offset_spin.setRange(-1e9, 1e9); self.offset_spin.setDecimals(3); self.offset_spin.setValue(0.0)
        self.band_input_unit_combo.currentTextChanged.connect(self._update_band_offset_label)
        # Connect to preview
        for w in (self.band_shape_combo, self.band_colour_combo, self.band_size_slider, self.band_crosshair_check,
                  self.y_slider, self.calib_check, self.calib_start, self.calib_end, self.calib_len_val,
                  self.calib_len_unit, self.band_input_unit_combo, self.offset_spin):
            try: w.valueChanged.connect(self._push_settings_to_preview)
            except Exception: pass
        self.calib_check.toggled.connect(self._push_settings_to_preview)
        # Add rows
        form.addRow("Form:", self.band_shape_combo)
        form.addRow("Farbe:", self.band_colour_combo)
        form.addRow("Größe (px):", self.band_size_slider)
        form.addRow("", self.band_crosshair_check)
        form.addRow("Y‑Position (%):", self.y_slider)
        form.addRow("Eingangs‑Einheit:", self.band_input_unit_combo)
        form.addRow(self.offset_label, self.offset_spin)
        form.addRow("Kalibrier‑Start (‰):", self.calib_start)
        form.addRow("Kalibrier‑Ende (‰):", self.calib_end)
        row = QWidget(); rL = QHBoxLayout(row); rL.setContentsMargins(0,0,0,0)
        rL.addWidget(self.calib_len_val); rL.addWidget(self.calib_len_unit)
        form.addRow("Kalibrier‑Länge:", row)
        form.addRow("", self.calib_check)
        tabs.addTab(self._wrap_form("Band", form), "Band")
    def _build_tab_flaeche(self, tabs: QTabWidget) -> None:
        form = QFormLayout()
        self.area_shape_combo = QComboBox(); self.area_shape_combo.addItems([
            "Punkt","Kreuz","Kreis (Rand)","Kreis (gefüllt)","Quadrat (Rand)","Quadrat (gefüllt)","Dreieck (Rand)","Dreieck (gefüllt)","Raute (Rand)","Raute (gefüllt)"
        ])
        self.area_colour_combo = QComboBox(); self.area_colour_combo.addItems(list(self._colour_map.keys())); self.area_colour_combo.setCurrentText("Grün")
        self.area_size_slider = QSlider(Qt.Orientation.Horizontal); self.area_size_slider.setRange(5, 200); self.area_size_slider.setValue(32)
        self.area_input_unit_combo = QComboBox(); self.area_input_unit_combo.addItems(UNIT_LIST); self.area_input_unit_combo.setCurrentText("m")
        self.area_size_unit_combo  = QComboBox(); self.area_size_unit_combo.addItems(UNIT_LIST);  self.area_size_unit_combo.setCurrentText("m")
        self.area_w = QDoubleSpinBox(); self.area_w.setRange(0.001, 1e12); self.area_w.setDecimals(3); self.area_w.setValue(1.0)
        self.area_h = QDoubleSpinBox(); self.area_h.setRange(0.001, 1e12); self.area_h.setDecimals(3); self.area_h.setValue(1.0)
        self.rect_x0 = QDoubleSpinBox(); self.rect_x0.setRange(0.0, 1.0); self.rect_x0.setDecimals(3); self.rect_x0.setValue(0.0)
        self.rect_y0 = QDoubleSpinBox(); self.rect_y0.setRange(0.0, 1.0); self.rect_y0.setDecimals(3); self.rect_y0.setValue(0.0)
        self.rect_w  = QDoubleSpinBox(); self.rect_w .setRange(0.02, 1.0); self.rect_w .setDecimals(3); self.rect_w .setValue(1.0)
        self.rect_h  = QDoubleSpinBox(); self.rect_h .setRange(0.02, 1.0); self.rect_h .setDecimals(3); self.rect_h .setValue(1.0)
        self.grid_check = QCheckBox("Grid im Rechteck anzeigen"); self.grid_n = QSpinBox(); self.grid_n.setRange(2, 100); self.grid_n.setValue(10)
        self.btn_rect_calib = QPushButton("Rechteck kalibrieren"); self.btn_rect_calib.setCheckable(True)
        self.btn_rect_calib.toggled.connect(lambda on: self.act_calib.setChecked(on))
        # Connect preview
        for w in (self.area_shape_combo, self.area_colour_combo, self.area_size_slider,
                  self.area_input_unit_combo, self.area_size_unit_combo, self.area_w, self.area_h,
                  self.rect_x0, self.rect_y0, self.rect_w, self.rect_h, self.grid_check, self.grid_n):
            try: w.valueChanged.connect(self._push_settings_to_preview)
            except Exception: pass
        self.grid_check.toggled.connect(self._push_settings_to_preview)
        # Layout
        form.addRow("Form:", self.area_shape_combo)
        form.addRow("Farbe:", self.area_colour_combo)
        form.addRow("Größe (px):", self.area_size_slider)
        form.addRow("Eingangs‑Einheit:", self.area_input_unit_combo)
        form.addRow("Rechteck‑Maße Einheit:", self.area_size_unit_combo)
        form.addRow("Breite (physisch):", self.area_w)
        form.addRow("Höhe (physisch):", self.area_h)
        rr = QWidget(); rL = QGridLayout(rr); rL.setContentsMargins(0,0,0,0)
        rL.addWidget(QLabel("x0 (0..1):"), 0, 0); rL.addWidget(self.rect_x0, 0, 1)
        rL.addWidget(QLabel("y0 (0..1):"), 0, 2); rL.addWidget(self.rect_y0, 0, 3)
        rL.addWidget(QLabel("Breite (0..1):"), 1, 0); rL.addWidget(self.rect_w, 1, 1)
        rL.addWidget(QLabel("Höhe (0..1):"), 1, 2); rL.addWidget(self.rect_h, 1, 3)
        form.addRow("Projektions‑Rechteck:", rr)
        form.addRow("Grid:", self.grid_check)
        form.addRow("Grid N:", self.grid_n)
        form.addRow("", self.btn_rect_calib)
        tabs.addTab(self._wrap_form("Fläche", form), "Fläche")
    def _build_tab_einheiten(self, tabs: QTabWidget) -> None:
        form = QFormLayout()
        self.auto_pixel_pitch_check = QCheckBox("Pixelpitch automatisch berechnen")
        self.pixel_pitch = QDoubleSpinBox(); self.pixel_pitch.setRange(0.0, 1e6); self.pixel_pitch.setDecimals(6); self.pixel_pitch.setValue(0.0)
        self.pixel_pitch.setSingleStep(0.001)
        self.pixel_pitch_calc_label = QLabel("Berechnet: – mm/px")
        self.res_x = QSpinBox(); self.res_x.setRange(1, 100000); self.res_x.setValue(1920)
        self.res_y = QSpinBox(); self.res_y.setRange(1, 100000); self.res_y.setValue(1080)
        self.auto_pixel_pitch_check.toggled.connect(self._on_auto_pitch_changed)
        for w in (self.area_w, self.area_h, self.area_size_unit_combo, self.res_x, self.res_y):
            try: w.valueChanged.connect(self._refresh_calculated_pitch)
            except Exception: pass
        self.area_size_unit_combo.currentTextChanged.connect(self._refresh_calculated_pitch)
        form.addRow(self.auto_pixel_pitch_check)
        form.addRow("Pixelpitch (mm/px):", self.pixel_pitch)
        form.addRow(" ", self.pixel_pitch_calc_label)
        form.addRow("Beamer Auflösung X (px):", self.res_x)
        form.addRow("Beamer Auflösung Y (px):", self.res_y)
        tabs.addTab(self._wrap_form("Einheiten", form), "Einheiten")
    def _build_tab_kategorien(self, tabs: QTabWidget) -> None:
        box = QToolBox()
        # Kategorien
        cat_page = QWidget(); cl = QVBoxLayout(cat_page)
        self.cat_list = QListWidget()
        btns = QHBoxLayout()
        self.btn_cat_add = QPushButton("Kategorie hinzufügen")
        self.btn_cat_edit = QPushButton("Bearbeiten")
        self.btn_cat_del  = QPushButton("Löschen")
        btns.addWidget(self.btn_cat_add); btns.addWidget(self.btn_cat_edit); btns.addWidget(self.btn_cat_del)
        cl.addWidget(QLabel("Farben für Fehlerkategorien.")); cl.addWidget(self.cat_list); cl.addLayout(btns)
        self.btn_cat_add.clicked.connect(self._cat_add)
        self.btn_cat_edit.clicked.connect(self._cat_edit)
        self.btn_cat_del.clicked.connect(self._cat_del)
        box.addItem(cat_page, "Kategorien")
        # Regeln
        rule_page = QWidget(); rl = QVBoxLayout(rule_page)
        self.rule_list = QListWidget()
        rbtns = QHBoxLayout()
        self.btn_rule_add = QPushButton("Regel hinzufügen")
        self.btn_rule_edit = QPushButton("Regel bearbeiten")
        self.btn_rule_del  = QPushButton("Regel löschen")
        rbtns.addWidget(self.btn_rule_add); rbtns.addWidget(self.btn_rule_edit); rbtns.addWidget(self.btn_rule_del)
        rl.addWidget(QLabel("Wenn‑Dann‑Logik zur automatischen Klassifizierung.")); rl.addWidget(self.rule_list); rl.addLayout(rbtns)
        self.btn_rule_add.clicked.connect(self._rule_add)
        self.btn_rule_edit.clicked.connect(self._rule_edit)
        self.btn_rule_del.clicked.connect(self._rule_del)
        box.addItem(rule_page, "Regeln")
        w = QWidget(); l = QVBoxLayout(w); l.addWidget(box); tabs.addTab(w, "Kategorien")
    def _build_tab_advanced(self, tabs: QTabWidget) -> None:
        form = QFormLayout()
        self.chk_preview_follow = QCheckBox("Vorschau live aktualisieren"); self.chk_preview_follow.setChecked(True)
        form.addRow(self.chk_preview_follow)
        tabs.addTab(self._wrap_form("Erweitert", form), "Advanced")
    # Kategorien/Regeln – helper
    def _categories_dict(self) -> Dict[str, str]:
        return dict(getattr(self, "_persisted_categories", {}))
    def _set_categories_dict(self, d: Dict[str, str]) -> None:
        self._persisted_categories = dict(d)
        self._cat_refresh(); self._push_settings_to_preview()
    def _rules_list(self) -> List[Rule]:
        return list(getattr(self, "_persisted_rules", []))
    def _set_rules_list(self, rules: List[Rule]) -> None:
        self._persisted_rules = list(rules)
        self._rule_refresh(); self._push_settings_to_preview()
    def _cat_refresh(self) -> None:
        self.cat_list.clear()
        for name, hexcol in self._categories_dict().items():
            it = QListWidgetItem(f"{name}  [{hexcol}]")
            it.setForeground(QColor(hexcol)); self.cat_list.addItem(it)
    def _rule_refresh(self) -> None:
        self.rule_list.clear()
        for r in self._rules_list():
            desc = f"{r.field} {r.op} {r.value}" + (f" .. {r.value2}" if (r.op == "between" and r.value2) else "")
            self.rule_list.addItem(QListWidgetItem(f"{desc}  →  {r.category}"))
    def _cat_add(self) -> None:
        name, ok = QInputDialog.getText(self, "Neue Kategorie", "Name:")
        if not ok or not name.strip(): return
        col = QColorDialog.getColor(QColor("orange"), self, "Farbe wählen")
        if not col.isValid(): return
        d = self._categories_dict(); d[_sanitize_name(name)] = col.name(); self._set_categories_dict(d)
    def _cat_edit(self) -> None:
        it = self.cat_list.currentItem();
        if not it: return
        name = it.text().split("[")[0].strip(); d = self._categories_dict();
        if name not in d: return
        new_name, ok = QInputDialog.getText(self, "Kategorie umbenennen", "Neuer Name:", text=name)
        if not ok or not new_name.strip(): return
        col = QColorDialog.getColor(QColor(d[name]), self, "Farbe wählen");
        if not col.isValid(): col = QColor(d[name])
        del d[name]; d[_sanitize_name(new_name)] = col.name(); self._set_categories_dict(d)
    def _cat_del(self) -> None:
        it = self.cat_list.currentItem();
        if not it: return
        name = it.text().split("[")[0].strip(); d = self._categories_dict();
        if name in d: del d[name]; self._set_categories_dict(d)
    def _rule_add(self) -> None:
        cats = list(self._categories_dict().keys()); dlg = RuleDialog(self, cats)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            r = dlg.get_rule(); rules = self._rules_list(); rules.append(r); self._set_rules_list(rules)
    def _rule_edit(self) -> None:
        idx = self.rule_list.currentRow();
        if idx < 0: return
        cats = list(self._categories_dict().keys()); rules = self._rules_list();
        dlg = RuleDialog(self, cats, rules[idx])
        if dlg.exec() == QDialog.DialogCode.Accepted:
            rules[idx] = dlg.get_rule(); self._set_rules_list(rules)
    def _rule_del(self) -> None:
        idx = self.rule_list.currentRow();
        if idx < 0: return
        rules = self._rules_list(); rules.pop(idx); self._set_rules_list(rules)
    # Fokus/Topmost
    def _focus_main(self) -> None:
        self.showNormal(); self.raise_(); self.activateWindow()
    def _toggle_topmost(self, on: bool) -> None:
        self.always_on_top = on
        if self.projector_window: self.projector_window.set_always_on_top(on)
    def _toggle_projector_visible(self, on: bool) -> None:
        self.projector_visible = on
        if on:
            self._ensure_projector()
        else:
            if self.projector_window: self.projector_window.hide()
    def _full_projector(self) -> None:
        if self.projector_window: self.projector_window.showFullScreen()
    # Mode/Preview Sync
    def _toggle_mode_controls(self, text: str) -> None:
        flaeche = (text.lower() == "fläche")
        for w in (self.area_shape_combo, self.area_colour_combo, self.area_size_slider,
                  self.area_input_unit_combo, self.area_size_unit_combo, self.area_w, self.area_h,
                  self.rect_x0, self.rect_y0, self.rect_w, self.rect_h,
                  self.grid_check, self.grid_n, self.btn_rect_calib, self.act_calib): w.setEnabled(flaeche)
        for w in (self.band_shape_combo, self.band_colour_combo, self.band_size_slider, self.band_crosshair_check,
                  self.y_slider, self.calib_check, self.calib_start, self.calib_end, self.calib_len_val,
                  self.calib_len_unit, self.band_input_unit_combo, self.offset_spin): w.setEnabled(not flaeche)
        self._push_settings_to_preview()
    def _update_band_offset_label(self) -> None:
        self.offset_label.setText(f"Offset ({self.band_input_unit_combo.currentText()}):")
    def _effective_pixel_pitch_mm(self) -> float:
        if not self.auto_pixel_pitch_check.isChecked():
            return max(0.0, float(self.pixel_pitch.value()))
        w_mm = to_mm(self.area_w.value(), self.area_size_unit_combo.currentText(), px_pitch_mm=0.0)
        h_mm = to_mm(self.area_h.value(), self.area_size_unit_combo.currentText(), px_pitch_mm=0.0)
        rx = max(1, int(self.res_x.value()))
        ry = max(1, int(self.res_y.value()))
        pitch_x = (w_mm / rx) if (w_mm and rx > 0) else None
        pitch_y = (h_mm / ry) if (h_mm and ry > 0) else None
        if pitch_x and pitch_y: return (pitch_x + pitch_y) / 2.0
        if pitch_x: return pitch_x
        if pitch_y: return pitch_y
        return 0.0
    def _on_auto_pitch_changed(self, on: bool) -> None:
        self.pixel_pitch.setEnabled(not on)
        self._refresh_calculated_pitch()
    def _refresh_calculated_pitch(self) -> None:
        if self.auto_pixel_pitch_check.isChecked():
            p = self._effective_pixel_pitch_mm()
            self.pixel_pitch_calc_label.setText("Berechnet: – mm/px" if p <= 0 else f"Berechnet: {p:.6f} mm/px")
        else:
            self.pixel_pitch_calc_label.setText("Berechnet: –")
        self._push_settings_to_preview()
    # Persistenz (Profil)
    def _persistable_dict(self) -> dict:
        return {
            "ip": self.ip_edit.text().strip(), "simulate": self.sim_check.isChecked(), "mode": self.mode_combo.currentText(),
            "band_shape": self.band_shape_combo.currentText(), "band_colour_name": self.band_colour_combo.currentText(), "band_size_px": self.band_size_slider.value(),
            "band_crosshair": self.band_crosshair_check.isChecked(), "y_percent": self.y_slider.value(), "band_input_unit": self.band_input_unit_combo.currentText(),
            "offset_value": self.offset_spin.value(), "calib_active": self.calib_check.isChecked(), "calib_start_ppm": self.calib_start.value(), "calib_end_ppm": self.calib_end.value(),
            "calib_length_value": self.calib_len_val.value(), "calib_length_unit": self.calib_len_unit.currentText(), "area_shape": self.area_shape_combo.currentText(),
            "area_colour_name": self.area_colour_combo.currentText(), "area_size_px": self.area_size_slider.value(), "area_input_unit": self.area_input_unit_combo.currentText(),
            "area_size_unit": self.area_size_unit_combo.currentText(), "area_width_value": self.area_w.value(), "area_height_value": self.area_h.value(),
            "rect_x0": self.rect_x0.value(), "rect_y0": self.rect_y0.value(), "rect_w": self.rect_w.value(), "rect_h": self.rect_h.value(),
            "show_grid": self.grid_check.isChecked(), "grid_n": self.grid_n.value(), "auto_pixel_pitch": self.auto_pixel_pitch_check.isChecked(),
            "pixel_pitch_mm": self.pixel_pitch.value(), "res_x": self.res_x.value(), "res_y": self.res_y.value(), "categories": self._categories_dict(),
            "rules": [r.__dict__ for r in self._rules_list()],
        }
    def _apply_persisted_to_ui(self, d: dict) -> None:
        mode = d.get("mode", "Band")
        if mode not in ("Band", "Fläche"): mode = "Band"
        self.mode_combo.setCurrentText(mode)
        self.band_shape_combo.setCurrentText(d.get("band_shape", "Kreis (Rand)"))
        self.band_colour_combo.setCurrentText(d.get("band_colour_name", "Rot"))
        self.band_size_slider.setValue(int(d.get("band_size_px", 32)))
        self.band_crosshair_check.setChecked(bool(d.get("band_crosshair", False)))
        self.y_slider.setValue(int(d.get("y_percent", 50)))
        self.band_input_unit_combo.setCurrentText(d.get("band_input_unit", "m"))
        self.offset_spin.setValue(float(d.get("offset_value", 0.0)))
        self.calib_check.setChecked(bool(d.get("calib_active", False)))
        self.calib_start.setValue(int(d.get("calib_start_ppm", 0)))
        self.calib_end.setValue(int(d.get("calib_end_ppm", 1000)))
        self.calib_len_val.setValue(float(d.get("calib_length_value", 1.0)))
        self.calib_len_unit.setCurrentText(d.get("calib_length_unit", "m"))
        self.area_shape_combo.setCurrentText(d.get("area_shape", "Kreis (Rand)"))
        self.area_colour_combo.setCurrentText(d.get("area_colour_name", "Grün"))
        self.area_size_slider.setValue(int(d.get("area_size_px", 32)))
        self.area_input_unit_combo.setCurrentText(d.get("area_input_unit", "m"))
        self.area_size_unit_combo.setCurrentText(d.get("area_size_unit", "m"))
        self.area_w.setValue(float(d.get("area_width_value", 1.0)))
        self.area_h.setValue(float(d.get("area_height_value", 1.0)))
        self.rect_x0.setValue(float(d.get("rect_x0", 0.0)))
        self.rect_y0.setValue(float(d.get("rect_y0", 0.0)))
        self.rect_w .setValue(float(d.get("rect_w",  1.0)))
        self.rect_h .setValue(float(d.get("rect_h",  1.0)))
        self.grid_check.setChecked(bool(d.get("show_grid", False)))
        self.grid_n.setValue(int(d.get("grid_n", 10)))
        self.ip_edit.setText(d.get("ip", ""))
        self.sim_check.setChecked(bool(d.get("simulate", False)))
        self.auto_pixel_pitch_check.setChecked(bool(d.get("auto_pixel_pitch", False)))
        self.pixel_pitch.setValue(float(d.get("pixel_pitch_mm", 0.0)))
        self.res_x.setValue(int(d.get("res_x", 1920)))
        self.res_y.setValue(int(d.get("res_y", 1080)))
        # Kategorien/Regeln
        cats = d.get("categories", {}); self._set_categories_dict(cats)
        rules_json = d.get("rules", []);
        rules = []
        for r in rules_json:
            try:
                rules.append(Rule(field=r["field"], op=r["op"], value=r["value"], value2=r.get("value2"), category=r["category"]))
            except Exception: pass
        self._set_rules_list(rules)
        self._toggle_mode_controls(self.mode_combo.currentText())
        self._update_band_offset_label()
        self._on_auto_pitch_changed(self.auto_pixel_pitch_check.isChecked())
        self._refresh_calculated_pitch()
    # Profile Speichern/Laden
    def save_profile_dialog(self) -> None:
        cat, ok = QInputDialog.getText(self, "Speichern", "Kategorie:", text=self.current_category)
        if not ok: return
        name, ok2 = QInputDialog.getText(self, "Speichern", "Profilname:", text=self.current_profile)
        if not ok2: return
        cat = _sanitize_name(cat); name = _sanitize_name(name)
        self._save_profile(cat, name)
        self.current_category, self.current_profile = cat, name
        self._qs.setValue("profiles/last_cat", self.current_category)
        self._qs.setValue("profiles/last_name", self.current_profile)
        self._refresh_profile_label()
        self.status.showMessage(f"Profil ‘{name}’ in ‘{cat}’ gespeichert.", 3000)
    def open_profile_manager(self) -> None:
        dlg = ProfileManagerDialog(self, self.current_category, self.current_profile)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            res = dlg.loaded_result();
            if res:
                cat, name = res
                self._load_profile(cat, name)
                self.current_category, self.current_profile = cat, name
                self._qs.setValue("profiles/last_cat", self.current_category)
                self._qs.setValue("profiles/last_name", self.current_profile)
                self._refresh_profile_label()
                self.status.showMessage(f"Profil ‘{name}’ geladen.", 3000)
    def _save_profile(self, cat: str, name: str) -> None:
        data = self._persistable_dict()
        dirp = _category_path(cat); dirp.mkdir(parents=True, exist_ok=True)
        path = _profile_path(cat, name)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f: json.dump(data, f, indent=2, ensure_ascii=False)
        if path.exists(): os.replace(tmp, path)
        else: tmp.rename(path)
    def _load_profile(self, cat: str, name: str) -> None:
        path = _profile_path(cat, name)
        if not path.exists(): return
        with path.open("r", encoding="utf-8") as f: data = json.load(f)
        self._apply_persisted_to_ui(data)
    def _refresh_profile_label(self) -> None:
        self.status_profile.setText(f"Profil: {self.current_category}/{self.current_profile}")
    # Regel auswerten
    def _apply_rules(self):
        s = self._gather_settings()
        # default
        cls = None
        # latest values
        band_val = self._last_band_val
        meta = self._last_meta
        xy = self._last_xy
        for rule in self._rules_list():
            try:
                field = rule.field; op = rule.op; val = rule.value; val2 = rule.value2
                matched = False
                target = None
                if field == "band" and band_val is not None:
                    target = band_val
                elif field == "x" and xy is not None:
                    target = xy[0]
                elif field == "y" and xy is not None:
                    target = xy[1]
                elif field.startswith("meta."):
                    key = field.split(".",1)[1]
                    target = meta.get(key)
                if target is None: continue
                # cast numeric?
                if isinstance(target, str) and re.match(r"^-?\d+(\.\d+)?$", target):
                    try: target = float(target)
                    except Exception: pass
                if op == "lt": matched = (float(target) < float(val))
                elif op == "le": matched = (float(target) <= float(val))
                elif op == "gt": matched = (float(target) > float(val))
                elif op == "ge": matched = (float(target) >= float(val))
                elif op == "eq": matched = (str(target) == val)
                elif op == "contains": matched = (val in str(target))
                elif op == "between" and val2 is not None:
                    matched = (float(val) <= float(target) <= float(val2))
                if matched:
                    cls = rule.category; break
            except Exception:
                continue
        s.active_class = cls
        return s
    # Data/Projector
    def start_projection(self) -> None:
        self._save_profile(self.current_category, self.current_profile)
        s = self._gather_settings()
        s.active_class = None
        if self.projector_window is None:
            self.projector_window = ProjectionWindow(s, always_on_top=self.always_on_top, logo_path="logo.png")
            self.projector_window.rectChanged.connect(lambda x0,y0,w,h: (self.rect_x0.setValue(x0), self.rect_y0.setValue(y0), self.rect_w.setValue(w), self.rect_h.setValue(h)))
            if self.projector_visible: self.projector_window.show_on_secondary() if len(QApplication.screens())>1 else self.projector_window.show()
            else: self.projector_window.hide()
        else:
            self.projector_window.update_settings(s)
        ip = self.ip_edit.text().strip()
        simulate = self.sim_check.isChecked() or not ip
        sim_mode = "xy" if s.mode == "flaeche" else "band"
        if self.receiver_thread is None:
            self.receiver_thread = DataReceiverThread(ip_address=ip, simulate=simulate, sim_mode=sim_mode)
            self.receiver_thread.packet_signal.connect(self._handle_packet)
            self.receiver_thread.start()
        self.status.showMessage("Projektor gestartet.", 2000)
    def _toggle_rect_calib(self, on: bool) -> None:
        if self.projector_window: self.projector_window.set_calibration(on)
        self.btn_rect_calib.setChecked(on)
    def _toggle_projector_visible(self, on: bool) -> None:
        self.projector_visible = on
        if on: self._ensure_projector()
        else: self.stop_projection()
    def _ensure_projector(self) -> None:
        if not self.projector_window:
            self.start_projection(); return
        s = self._gather_settings(); s.active_class = None
        self.projector_window.update_settings(s)
        if len(QApplication.screens())>1: self.projector_window.show_on_secondary()
        else: self.projector_window.show()
    def _toggle_topmost(self, on: bool) -> None:
        self.always_on_top = on
        if self.projector_window: self.projector_window.set_always_on_top(on)
    def _full_projector(self) -> None:
        if self.projector_window: self.projector_window.showFullScreen()
    def stop_projection(self) -> None:
        if self.receiver_thread: self.receiver_thread.stop(); self.receiver_thread = None
        if self.projector_window: self.projector_window.hide(); self.projector_window = None
        self.status.showMessage("Projektor gestoppt.", 2000)
        self.values_list.clear(); self.preview.set_packet(None)
    def _push_settings_to_preview(self) -> None:
        if not self.chk_preview_follow.isChecked(): return
        s = self._gather_settings(); s.active_class = None
        self.preview.set_settings(s)
    def _push_settings_to_projector(self):
        if self.projector_window: self.projector_window.update_settings(self._gather_settings())
    def _handle_packet(self, pkt: Packet) -> None:
        # update last values
        if pkt[0] == "band": self._last_band_val = pkt[1][0] if pkt[1] else None
        elif pkt[0] == "xy": self._last_xy = pkt[1][0] if pkt[1] else None
        elif pkt[0] == "meta": self._last_meta.update(pkt[1])
        elif pkt[0] == "class": self._last_meta["class"] = str(pkt[1])
        # apply rules
        s = self._apply_rules();
        # update projector & preview
        if self.projector_window: self.projector_window.update_settings(s); self.projector_window.update_packet(pkt)
        if self.chk_preview_follow.isChecked(): self.preview.set_settings(s); self.preview.set_packet(pkt)
        # update live list
        self.values_list.clear()
        if pkt[0] == "band":
            for v in pkt[1]: self.values_list.addItem(f"{v:.3f} {self.band_input_unit_combo.currentText()}")
        elif pkt[0] == "xy":
            unit = self.area_input_unit_combo.currentText()
            for (x, y) in pkt[1]: self.values_list.addItem(f"({x:.3f}, {y:.3f}) {unit}")
        elif pkt[0] == "class": self.values_list.addItem(f"class→{pkt[1]}")
        elif pkt[0] == "meta":
            for k, v in pkt[1].items(): self.values_list.addItem(f"{k}={v}")
    def closeEvent(self, e) -> None:
        try:
            self._save_profile(self.current_category, self.current_profile)
            self._qs.setValue("profiles/last_cat", self.current_category)
            self._qs.setValue("profiles/last_name", self.current_profile)
            self._qs.setValue("main/geometry", self.saveGeometry())
        finally:
            super().closeEvent(e)
# -----------------------------
# Main
# -----------------------------
def main() -> None:
    app = QApplication(sys.argv)
    show_disclaimer_once()
    win = MainWindow()
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
