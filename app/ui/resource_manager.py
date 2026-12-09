"""独立资源窗口：浏览与选择共用一套视图，预览异步且只读。"""
from __future__ import annotations

import math
import os
import re
from pathlib import Path, PureWindowsPath
from threading import Event

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap, QResizeEvent, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QListWidgetItem,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon,
    LineEdit,
    ListWidget,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SearchLineEdit,
    SubtitleLabel,
    ToolButton,
    isDarkTheme,
    qconfig,
)

from app.core.texture_preview import PreviewUnsupported, decode_texture
from app.i18n.core import _, i18n
from app.i18n.retranslatable import RetranslatableMixin
from app.ui.info_bar import InfoBar

_POOL = None
_RESOURCE_STEM_INVALID_RE = re.compile(r"[^\w.\-]+")


def _preview_pool():
    global _POOL
    if _POOL is None:
        _POOL = QThreadPool(QApplication.instance())
        _POOL.setMaxThreadCount(1)
    return _POOL


def suggest_resource_name(file_path: str | Path) -> str:
    """根据选中的图片文件名生成合法的 Resource<Stem> 建议名称。"""
    stem = Path(file_path).stem.strip()
    sanitized = _RESOURCE_STEM_INVALID_RE.sub("_", stem).strip("_")
    if not sanitized:
        return ""
    if sanitized.lower().startswith("resource"):
        rest = sanitized[len("resource"):]
        return f"Resource{rest}" if rest else ""
    return f"Resource{sanitized}"


def _error_label_color() -> str:
    return "#FF6B6B" if isDarkTheme() else "#C42B1C"


class _Result(QObject):
    ready = Signal(int, object, str, object)


class _Decode(QRunnable):
    def __init__(self, token, path, result, cancelled):
        super().__init__()
        self.token, self.path, self.result, self.cancelled = token, path, result, cancelled

    def run(self):
        if self.cancelled.is_set():
            return
        try:
            payload = decode_texture(self.path)
            error = ""
        except FileNotFoundError:
            payload, error = None, _("文件未见")
        except PreviewUnsupported:
            payload, error = None, _("暂不能预览")
        except (OSError, ValueError, MemoryError) as exc:
            payload, error = None, _("读取失败：{error}").format(error=exc)
        if not self.cancelled.is_set():
            self.result.ready.emit(self.token, payload, error, self.path)


class _ImageView(QWidget):
    """支持以光标为锚点的滚轮缩放、拖拽平移和双击适应窗口的贴图预览画布。"""

    zoom_changed = Signal(float)
    hover_coords_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._original_size: tuple[int, int] | None = None
        self.scale_factor: float = 1.0
        self.min_scale: float = 0.05
        self.max_scale: float = 16.0
        self.zoom_step: float = 1.15
        self.image_offset: QPointF = QPointF(0.0, 0.0)
        self.drag_threshold: int = 5
        self._fit_mode: bool = True
        self._is_dragging: bool = False
        self._drag_started: bool = False
        self._drag_button: Qt.MouseButton = Qt.MouseButton.NoButton
        self._last_drag_pos: QPointF = QPointF()
        self.setMinimumSize(280, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)

    @property
    def pixmap(self) -> QPixmap:
        return self._pixmap

    @pixmap.setter
    def pixmap(self, value: QPixmap | None) -> None:
        self.set_pixmap(value, preserve_state=False)

    def has_image(self) -> bool:
        return not self._pixmap.isNull()

    def set_pixmap(
        self,
        pixmap: QPixmap | None,
        *,
        preserve_state: bool = False,
        original_size: tuple[int, int] | None = None,
    ) -> None:
        old_pixmap = self._pixmap
        self._pixmap = QPixmap() if pixmap is None else pixmap
        self._original_size = original_size
        self._is_dragging = False
        self._drag_started = False
        self._drag_button = Qt.MouseButton.NoButton

        if self._pixmap.isNull():
            self.scale_factor = 1.0
            self.image_offset = QPointF(0.0, 0.0)
            self._fit_mode = True
            self.unsetCursor()
            self.hover_coords_changed.emit(None)
            self.zoom_changed.emit(0.0)
            self.update()
            return

        should_preserve = (
            preserve_state
            and not old_pixmap.isNull()
            and old_pixmap.size() == self._pixmap.size()
        )
        if not should_preserve:
            self.fit_to_window()
        else:
            self.image_offset = self._limit_image_bounds(self.image_offset)
            self.zoom_changed.emit(self.scale_factor)
            self.update()

    def _compute_fit_scale(self) -> float:
        if self._pixmap.isNull() or self.width() <= 0 or self.height() <= 0:
            return 1.0
        fit = min(self.width() / self._pixmap.width(), self.height() / self._pixmap.height())
        return max(self.min_scale, min(self.max_scale, fit))

    def fit_to_window(self) -> None:
        if self._pixmap.isNull():
            return
        self._fit_mode = True
        self.scale_factor = self._compute_fit_scale()
        scaled_w = self._pixmap.width() * self.scale_factor
        scaled_h = self._pixmap.height() * self.scale_factor
        centered = QPointF((self.width() - scaled_w) / 2.0, (self.height() - scaled_h) / 2.0)
        self.image_offset = self._limit_image_bounds(centered)
        self.zoom_changed.emit(self.scale_factor)
        self.update()

    def zoom_actual(self) -> None:
        if self._pixmap.isNull():
            return
        self._fit_mode = False
        self.scale_factor = max(self.min_scale, min(self.max_scale, 1.0))
        scaled_w = self._pixmap.width() * self.scale_factor
        scaled_h = self._pixmap.height() * self.scale_factor
        centered = QPointF((self.width() - scaled_w) / 2.0, (self.height() - scaled_h) / 2.0)
        self.image_offset = self._limit_image_bounds(centered)
        self.zoom_changed.emit(self.scale_factor)
        self.update()

    def set_zoom(self, new_scale: float, anchor: QPointF | QPoint | None = None) -> None:
        if self._pixmap.isNull():
            return
        clamped = max(self.min_scale, min(self.max_scale, float(new_scale)))
        if anchor is None:
            anchor_pt = QPointF(self.width() / 2.0, self.height() / 2.0)
        else:
            anchor_pt = QPointF(anchor)

        img_x = (anchor_pt.x() - self.image_offset.x()) / self.scale_factor
        img_y = (anchor_pt.y() - self.image_offset.y()) / self.scale_factor

        if abs(clamped - self.scale_factor) < 1e-9:
            self._fit_mode = False
            return

        self.scale_factor = clamped
        self._fit_mode = False
        new_offset = QPointF(
            anchor_pt.x() - img_x * self.scale_factor,
            anchor_pt.y() - img_y * self.scale_factor,
        )
        self.image_offset = self._limit_image_bounds(new_offset)
        self.zoom_changed.emit(self.scale_factor)
        self.hover_coords_changed.emit(self.map_display_to_image_coords(anchor_pt))
        self.update()

    def zoom_in(self) -> None:
        self.set_zoom(self.scale_factor * self.zoom_step)

    def zoom_out(self) -> None:
        self.set_zoom(self.scale_factor / self.zoom_step)

    def map_display_to_image_coords(self, display_pos: QPoint | QPointF) -> QPoint | None:
        """将画布坐标映射为原始图像像素坐标；不在图像范围内时返回 None。"""
        if self._pixmap.isNull() or self.scale_factor <= 0:
            return None
        dx = float(display_pos.x()) - self.image_offset.x()
        dy = float(display_pos.y()) - self.image_offset.y()
        px = math.floor(dx / self.scale_factor)
        py = math.floor(dy / self.scale_factor)
        pw, ph = self._pixmap.width(), self._pixmap.height()
        if not (0 <= px < pw and 0 <= py < ph):
            return None
        if self._original_size is not None:
            orig_w, orig_h = self._original_size
            if orig_w > 0 and orig_h > 0 and (orig_w != pw or orig_h != ph):
                px = min(orig_w - 1, int(px * orig_w / pw))
                py = min(orig_h - 1, int(py * orig_h / ph))
        return QPoint(px, py)

    def _limit_image_bounds(self, offset: QPointF | QPoint) -> QPointF:
        """限制图像偏移：尺寸不超视口时居中，超出视口时贴边防止拖出视野。"""
        offset_f = QPointF(offset)
        if self._pixmap.isNull() or self.width() <= 0 or self.height() <= 0:
            return offset_f

        scaled_w = self._pixmap.width() * self.scale_factor
        scaled_h = self._pixmap.height() * self.scale_factor
        vw, vh = float(self.width()), float(self.height())

        if scaled_w <= vw:
            limited_x = (vw - scaled_w) / 2.0
        else:
            limited_x = max(vw - scaled_w, min(0.0, offset_f.x()))

        if scaled_h <= vh:
            limited_y = (vh - scaled_h) / 2.0
        else:
            limited_y = max(vh - scaled_h, min(0.0, offset_f.y()))

        return QPointF(limited_x, limited_y)

    def _update_hover_cursor(self, pos: QPoint | QPointF) -> None:
        if self._pixmap.isNull():
            self.unsetCursor()
            return
        if self.map_display_to_image_coords(pos) is not None:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._pixmap.isNull():
            event.ignore()
            return
        delta_y = event.angleDelta().y()
        if delta_y == 0:
            event.ignore()
            return
        factor = self.zoom_step if delta_y > 0 else (1.0 / self.zoom_step)
        self.set_zoom(self.scale_factor * factor, event.position())
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._pixmap.isNull():
            super().mousePressEvent(event)
            return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._is_dragging = True
            self._drag_started = False
            self._drag_button = event.button()
            self._last_drag_pos = event.position()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._is_dragging and (event.buttons() & self._drag_button):
            delta = pos - self._last_drag_pos
            if not self._drag_started:
                if abs(delta.x()) + abs(delta.y()) < self.drag_threshold:
                    self.hover_coords_changed.emit(self.map_display_to_image_coords(pos))
                    return
                self._drag_started = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            new_offset = self._limit_image_bounds(self.image_offset + delta)
            self._last_drag_pos = pos
            if new_offset != self.image_offset:
                self.image_offset = new_offset
                self._fit_mode = False
                self.update()
            self.hover_coords_changed.emit(self.map_display_to_image_coords(pos))
            event.accept()
            return
        self._update_hover_cursor(pos)
        self.hover_coords_changed.emit(self.map_display_to_image_coords(pos))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._is_dragging and event.button() == self._drag_button:
            self._is_dragging = False
            self._drag_started = False
            self._drag_button = Qt.MouseButton.NoButton
            self._update_hover_cursor(event.position())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if not self._pixmap.isNull() and event.button() == Qt.MouseButton.LeftButton:
            self.fit_to_window()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:
        if not self._is_dragging:
            self.unsetCursor()
        self.hover_coords_changed.emit(None)
        super().leaveEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self._pixmap.isNull():
            if self._fit_mode:
                self.fit_to_window()
            else:
                self.image_offset = self._limit_image_bounds(self.image_offset)
                self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        dark = isDarkTheme()
        canvas_bg = QColor("#181818") if dark else QColor("#ECECEC")
        border_color = QColor("#323232") if dark else QColor("#D6D6D6")
        painter.fillRect(self.rect(), canvas_bg)

        if not self._pixmap.isNull():
            img_w = float(self._pixmap.width())
            img_h = float(self._pixmap.height())
            target_full = QRectF(
                self.image_offset.x(),
                self.image_offset.y(),
                img_w * self.scale_factor,
                img_h * self.scale_factor,
            )
            visible_target = target_full.intersected(QRectF(self.rect()))
            if not visible_target.isEmpty():
                painter.save()
                painter.setClipRect(visible_target)
                check_colors = (
                    (QColor("#525252"), QColor("#686868"))
                    if dark
                    else (QColor("#DCDCDC"), QColor("#FFFFFF"))
                )
                tile = 16
                x0 = (int(math.floor(visible_target.left())) // tile) * tile
                y0 = (int(math.floor(visible_target.top())) // tile) * tile
                x1 = int(math.ceil(visible_target.right()))
                y1 = int(math.ceil(visible_target.bottom()))
                for y in range(y0, y1, tile):
                    for x in range(x0, x1, tile):
                        painter.fillRect(x, y, tile, tile, check_colors[(x // tile + y // tile) % 2])

                src_x = (visible_target.left() - self.image_offset.x()) / self.scale_factor
                src_y = (visible_target.top() - self.image_offset.y()) / self.scale_factor
                src_w = visible_target.width() / self.scale_factor
                src_h = visible_target.height() / self.scale_factor
                source_rect = QRectF(src_x, src_y, src_w, src_h)

                smooth = self.scale_factor < 2.0 and abs(self.scale_factor - 1.0) > 1e-6
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, smooth)
                painter.drawPixmap(visible_target, self._pixmap, source_rect)
                painter.restore()

        painter.setPen(QPen(border_color, 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))


class _ResourceFormDialog(MessageBoxBase):
    """登记或编辑工程 Resource 声明的 Fluent 表单对话框。"""

    def __init__(self, state, parent=None, resource=None):
        super().__init__(parent)
        self.state = state
        self.resource = resource
        self.registered_resource = None

        self.title_label = SubtitleLabel(_("编辑资源") if resource else _("登记 Resource"))
        self.viewLayout.addWidget(self.title_label)

        holder = QWidget()
        form = QFormLayout(holder)
        form.setSpacing(10)

        self.name_edit = LineEdit()
        self.path_edit = LineEdit()
        if resource:
            self.name_edit.setText(resource.name)
            self.path_edit.setText(resource.path)
        self.name_edit.setPlaceholderText(_("名称，自动补 Resource 前缀"))
        self.path_edit.setPlaceholderText(_("相对 INI 的路径，例如 Textures/red.dds"))

        self.name_label = BodyLabel(_("资源名："))
        self.path_label = BodyLabel(_("相对路径："))
        form.addRow(self.name_label, self.name_edit)
        form.addRow(self.path_label, self.path_edit)

        self.pick_button = PushButton(FluentIcon.FOLDER, _("选择文件"))
        self.pick_button.clicked.connect(self._choose_file)
        form.addRow(QWidget(), self.pick_button)

        self.error_label = CaptionLabel("")
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet(f"color: {_error_label_color()};")
        self.error_label.hide()
        form.addRow(self.error_label)

        self.name_edit.textChanged.connect(self._clear_error)
        self.path_edit.textChanged.connect(self._clear_error)

        self.viewLayout.addWidget(holder)
        self.widget.setMinimumWidth(550)
        self.yesButton.setText(_("登记并保留") if resource is None else _("保存修改"))
        self.cancelButton.setText(_("取消"))

    def _clear_error(self) -> None:
        if not self.error_label.isHidden() or self.error_label.text():
            self.error_label.clear()
            self.error_label.hide()

    def apply_selected_file(self, selected: str | Path) -> bool:
        """应用选中的图片路径；资源名为空时自动建议 Resource<Stem>。"""
        doc = self.state.document()
        if doc is None:
            return False
        try:
            rel = os.path.relpath(str(selected), str(doc.path.parent))
        except ValueError:
            InfoBar.warning(
                title=_("路径无效"),
                content=_("请选择与 INI 同一目录或子目录内的图片。"),
                parent=self,
            )
            return False
        self.path_edit.setText(rel)
        if not self.name_edit.text().strip():
            suggested = suggest_resource_name(selected)
            if suggested:
                self.name_edit.setText(suggested)
        return True

    def _choose_file(self) -> None:
        doc = self.state.document()
        if doc is None:
            return
        selected, _filter = QFileDialog.getOpenFileName(
            self,
            _("选择图片"),
            str(doc.path.parent),
            _("图片 (*.dds *.png *.jpg *.jpeg *.bmp *.tga *.webp)"),
        )
        if selected:
            self.apply_selected_file(selected)

    def validate(self) -> bool:
        try:
            self.registered_resource = self.state.register_resource(
                self.name_edit.text(),
                self.path_edit.text(),
                self.resource,
            )
        except ValueError as exc:
            self.error_label.setStyleSheet(f"color: {_error_label_color()};")
            self.error_label.setText(str(exc))
            self.error_label.show()
            return False
        self._clear_error()
        return True


class ResourceManager(QDialog, RetranslatableMixin):
    def __init__(self, state, parent=None, *, choose=False, current="", allow_inherit=False, context=""):
        super().__init__(parent)
        self.state = state
        self.choose = choose
        self._allow_inherit = allow_inherit
        self._context = context
        self.selection: str | None = None
        self.inherit = False
        self._token = 0
        self._initialized = False
        self._signals_disconnected = False
        self._preview_state: tuple[str, object] = ("idle", None)
        self._preview_original_size: tuple[int, int] | None = None
        self._preview_pixmaps = (QPixmap(), QPixmap())
        self._preview_errors = state.resource_preview_errors()
        self._cancelled = Event()
        self._result = _Result()
        self._result.ready.connect(self._decoded)

        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(1000, 680)
        self._build_ui()
        self._theme()
        qconfig.themeChanged.connect(self._on_theme_changed)
        self.finished.connect(self._finished)
        self._bind_i18n()
        self._initialized = True
        self._refresh(current)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.title_label = SubtitleLabel("")
        layout.addWidget(self.title_label)
        self.intro_label = CaptionLabel("")
        self.intro_label.setWordWrap(True)
        layout.addWidget(self.intro_label)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(6)
        split.setStyleSheet("QSplitter::handle { background: transparent; }")

        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.search = SearchLineEdit()
        self.search.textChanged.connect(self._refresh)
        left_layout.addWidget(self.search)

        self.filter = ComboBox()
        self.filter.addItems(["", "", "", ""])
        self.filter.currentIndexChanged.connect(self._refresh)
        left_layout.addWidget(self.filter)

        self.list = ListWidget()
        self.list.currentRowChanged.connect(self._selected)
        if self.choose:
            self.list.itemDoubleClicked.connect(lambda _: self._use())
        left_layout.addWidget(self.list, 1)

        buttons = QHBoxLayout()
        self.btn_register = PushButton(FluentIcon.ADD, "")
        self.btn_register.clicked.connect(self._register)
        self.btn_edit = PushButton(FluentIcon.EDIT, "")
        self.btn_edit.clicked.connect(self._edit)
        self.btn_remove = PushButton(FluentIcon.DELETE, "")
        self.btn_remove.clicked.connect(self._remove)
        for button in (self.btn_register, self.btn_edit, self.btn_remove):
            buttons.addWidget(button)
        left_layout.addLayout(buttons)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setSpacing(6)
        self.ignore_alpha = CheckBox("")
        self.ignore_alpha.setEnabled(False)
        self.ignore_alpha.toggled.connect(self._on_ignore_alpha_toggled)
        right_layout.addWidget(self.ignore_alpha)

        self.image = _ImageView()
        self.image.zoom_changed.connect(self._on_zoom_changed)
        self.image.hover_coords_changed.connect(self._on_hover_coords_changed)
        right_layout.addWidget(self.image, 1)

        zoom_bar = QHBoxLayout()
        zoom_bar.setContentsMargins(0, 0, 0, 0)
        zoom_bar.setSpacing(6)
        self.btn_zoom_out = ToolButton(FluentIcon.ZOOM_OUT)
        self.btn_zoom_out.setEnabled(False)
        self.btn_zoom_out.clicked.connect(self.image.zoom_out)
        zoom_bar.addWidget(self.btn_zoom_out)

        self.zoom_label = CaptionLabel("—")
        self.zoom_label.setFixedWidth(52)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        zoom_bar.addWidget(self.zoom_label)

        self.btn_zoom_in = ToolButton(FluentIcon.ZOOM_IN)
        self.btn_zoom_in.setEnabled(False)
        self.btn_zoom_in.clicked.connect(self.image.zoom_in)
        zoom_bar.addWidget(self.btn_zoom_in)

        self.btn_zoom_actual = PushButton("1:1")
        self.btn_zoom_actual.setEnabled(False)
        self.btn_zoom_actual.clicked.connect(self.image.zoom_actual)
        zoom_bar.addWidget(self.btn_zoom_actual)

        self.btn_zoom_fit = PushButton(FluentIcon.FIT_PAGE, "")
        self.btn_zoom_fit.setEnabled(False)
        self.btn_zoom_fit.clicked.connect(self.image.fit_to_window)
        zoom_bar.addWidget(self.btn_zoom_fit)

        zoom_bar.addStretch(1)
        self.coords_label = CaptionLabel("")
        self.coords_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        zoom_bar.addWidget(self.coords_label)
        right_layout.addLayout(zoom_bar)

        self.details_scroll = ScrollArea(right)
        self.details_scroll.setWidgetResizable(True)
        self.details_scroll.setFrameShape(ScrollArea.Shape.NoFrame)
        self.details_scroll.setMinimumHeight(92)
        self.details_scroll.setMaximumHeight(140)
        details_holder = QWidget()
        details_holder.setAutoFillBackground(False)
        details_holder.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        details_layout = QVBoxLayout(details_holder)
        details_layout.setContentsMargins(0, 0, 4, 0)
        details_layout.setSpacing(0)
        self.details = BodyLabel()
        self.details.setWordWrap(True)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        details_layout.addWidget(self.details)
        details_layout.addStretch(1)
        self.details_scroll.setWidget(details_holder)
        self.details_scroll.enableTransparentBackground()
        right_layout.addWidget(self.details_scroll, 0)

        self.status = CaptionLabel()
        self.status.setWordWrap(True)
        right_layout.addWidget(self.status)

        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([430, 550])
        layout.addWidget(split, 1)

        footer = QHBoxLayout()
        self.btn_inherit: PushButton | None = None
        if self.choose and self._allow_inherit:
            self.btn_inherit = PushButton(FluentIcon.RETURN, "")
            self.btn_inherit.clicked.connect(self._use_inherit)
            footer.addWidget(self.btn_inherit)
        footer.addStretch(1)
        self.btn_close = PushButton("")
        self.btn_close.clicked.connect(self.reject)
        footer.addWidget(self.btn_close)
        self.use_button = PrimaryPushButton("")
        self.use_button.setVisible(self.choose)
        self.use_button.clicked.connect(self._use)
        footer.addWidget(self.use_button)
        layout.addLayout(footer)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(_("选择资源") if self.choose else _("资源管理"))
        self.title_label.setText(self._context or self.windowTitle())
        self.intro_label.setText(_("只登记资源声明，不复制或修改图片。新登记独立保留；取消选图不移除登记。"))
        self.search.setPlaceholderText(_("搜索名称或路径"))

        self.filter.blockSignals(True)
        for idx, text in enumerate([_("全部"), _("已引用"), _("未引用"), _("有问题")]):
            self.filter.setItemText(idx, text)
        self.filter.blockSignals(False)

        self.btn_register.setText(_("登记 Resource"))
        self.btn_edit.setText(_("编辑"))
        self.btn_remove.setText(_("移除登记"))
        self.ignore_alpha.setText(_("忽略 Alpha（显示 RGB）"))
        self.ignore_alpha.setToolTip(_("仅改变预览，显示透明区域的原始颜色，不修改图片。"))
        self.image.setToolTip(_("滚轮缩放 · 拖拽平移 · 双击适应窗口"))
        self.btn_zoom_out.setToolTip(_("缩小"))
        self.btn_zoom_in.setToolTip(_("放大"))
        self.btn_zoom_actual.setText(_("1:1"))
        self.btn_zoom_actual.setToolTip(_("原始比例 (100%)"))
        self.btn_zoom_fit.setText(_("适应"))
        self.btn_zoom_fit.setToolTip(_("适应窗口（双击图片也可复位）"))
        self.coords_label.setToolTip(_("当前指针对应的原始图像像素坐标 (X, Y)"))
        if self.btn_inherit is not None:
            self.btn_inherit.setText(_("改为沿用默认"))
        self.btn_close.setText(_("取消") if self.choose else _("关闭"))
        self.use_button.setText(_("使用"))

        if self._initialized:
            self._refresh(reload_preview=False)
            self._update_details_text(self._current())
            self._update_status_text()

    def _disconnect_signals(self) -> None:
        if self._signals_disconnected:
            return
        self._signals_disconnected = True
        for signal, slot in (
            (qconfig.themeChanged, self._on_theme_changed),
            (i18n.language_changed, self.retranslate_ui),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def closeEvent(self, event) -> None:
        self._disconnect_signals()
        super().closeEvent(event)

    def _finished(self, _result):
        self._disconnect_signals()
        self._cancelled.set()
        self._token += 1
        self._set_preview_images(QImage(), QImage())

    def _set_preview_images(self, image, rgb_image, *, original_size: tuple[int, int] | None = None):
        self._preview_original_size = original_size
        self._preview_pixmaps = (QPixmap.fromImage(image), QPixmap.fromImage(rgb_image))
        self.ignore_alpha.setEnabled(image.hasAlphaChannel())
        self._update_image(preserve_state=False)

    def _on_ignore_alpha_toggled(self, _checked: bool = False) -> None:
        self._update_image(preserve_state=True)

    def _update_image(self, *, preserve_state: bool = False) -> None:
        pixmap = self._preview_pixmaps[int(self.ignore_alpha.isChecked())]
        self.image.set_pixmap(
            pixmap,
            preserve_state=preserve_state,
            original_size=self._preview_original_size,
        )
        self._sync_zoom_controls()

    def _sync_zoom_controls(self) -> None:
        has_image = self.image.has_image()
        self.btn_zoom_out.setEnabled(has_image)
        self.btn_zoom_in.setEnabled(has_image)
        self.btn_zoom_actual.setEnabled(has_image)
        self.btn_zoom_fit.setEnabled(has_image)
        if has_image:
            self.zoom_label.setText(f"{round(self.image.scale_factor * 100)}%")
        else:
            self.zoom_label.setText("—")
            self.coords_label.clear()

    def _on_zoom_changed(self, scale: float) -> None:
        self._sync_zoom_controls()

    def _on_hover_coords_changed(self, pos: QPoint | None) -> None:
        if pos is None:
            self.coords_label.clear()
        else:
            self.coords_label.setText(f"{pos.x()}, {pos.y()}")

    def _on_theme_changed(self, _theme) -> None:
        self._theme()
        self.image.update()

    def _theme(self):
        self.setStyleSheet("QDialog { background: " + ("#202020" if isDarkTheme() else "#f9f9f9") + "; }")

    def _path(self, resource):
        path = PureWindowsPath(resource.path)
        return self.state.document().path.parent.joinpath(*path.parts) if not path.drive and not path.root else Path(resource.path)

    def _refresh(self, current="", *, reload_preview=True):
        if not isinstance(current, str):
            current = ""
        selected = self._current()
        current = current or (selected.name if selected else "")
        self._resources = self.state.resources()
        query = self.search.text().casefold()
        self.list.blockSignals(True)
        self.list.clear()
        for resource in self._resources:
            refs = self.state.resource_references(resource.name)
            path = self._path(resource)
            exists = path.is_file()
            preview_error = self._preview_errors.get(path, "")
            if query not in (resource.name + " " + resource.path).casefold():
                continue
            if (
                self.filter.currentIndex() == 1 and not refs
                or self.filter.currentIndex() == 2 and refs
                or self.filter.currentIndex() == 3 and exists and not preview_error
            ):
                continue
            flags = [_("新登记") if resource.registered else _("源 INI"), _("已引用") if refs else _("未引用")]
            if not exists:
                flags.append(_("文件未见"))
            elif preview_error:
                flags.append(preview_error)
            item = QListWidgetItem(resource.name + "\n" + resource.path + " · " + " / ".join(flags))
            item.setData(Qt.ItemDataRole.UserRole, resource)
            self.list.addItem(item)
        row = next(
            (i for i in range(self.list.count()) if self.list.item(i).data(Qt.ItemDataRole.UserRole).name.casefold() == current.casefold()),
            0 if self.list.count() else -1,
        )
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        if reload_preview or self._current() != selected:
            self._selected(row)

    def _current(self):
        item = self.list.currentItem() if hasattr(self, "list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_details_text(self, resource) -> None:
        if resource is None:
            self.details.setText(_("没有匹配资源"))
            return
        refs = self.state.resource_references(resource.name)
        ref_text = (_("引用：") + "\n".join(refs)) if refs else _("未引用")
        self.details.setText(
            resource.name
            + "\n"
            + resource.path
            + "\n"
            + (_("新登记") if resource.registered else _("源 INI（名称与路径只读）"))
            + "\n"
            + ref_text
        )

    def _update_status_text(self) -> None:
        kind, data = self._preview_state
        if kind == "idle":
            self.status.clear()
        elif kind == "loading":
            self.status.setText(_("正在读取所选图片…"))
        elif kind == "error":
            self.status.setText(str(data))
        elif kind == "ok":
            width, height, fmt = data
            self.status.setText(_("可预览：{width} × {height} · {format}").format(width=width, height=height, format=fmt))

    def _selected(self, row):
        self._token += 1
        self._cancelled.set()
        self._cancelled = Event()
        self._set_preview_images(QImage(), QImage())
        resource = self._current()
        self.use_button.setEnabled(resource is not None)
        self._update_details_text(resource)
        if resource is None:
            self._preview_state = ("idle", None)
            self._update_status_text()
            return
        self._preview_state = ("loading", None)
        self._update_status_text()
        _preview_pool().start(_Decode(self._token, self._path(resource), self._result, self._cancelled))

    def _decoded(self, token, payload, error, path):
        if token != self._token or self._cancelled.is_set():
            return
        if error:
            self._preview_errors[path] = error
            self._preview_state = ("error", error)
            self._update_status_text()
        else:
            self._preview_errors.pop(path, None)
            image, rgb_image, fmt, size = payload
            self._set_preview_images(image, rgb_image, original_size=size)
            self._preview_state = ("ok", (size[0], size[1], fmt))
            self._update_status_text()
        self._refresh(reload_preview=False)
        self.state.resource_previews_changed.emit()

    def _use(self):
        resource = self._current()
        if self.choose and resource:
            self.selection = resource.name
            self.accept()

    def _use_inherit(self):
        self.inherit = True
        self.accept()

    def _register(self):
        self._resource_form()

    def _edit(self):
        resource = self._current()
        if resource is None:
            return
        if not resource.registered:
            InfoBar.warning(title=_("只读资源"), content=_("源 INI 的名称与路径不能修改，请登记另一资源。"), parent=self)
            return
        self._resource_form(resource)

    def _create_resource_form(self, resource=None) -> _ResourceFormDialog:
        return _ResourceFormDialog(self.state, self, resource=resource)

    def _resource_form(self, resource=None):
        dialog = self._create_resource_form(resource)
        if dialog.exec() and dialog.registered_resource is not None:
            self._refresh(dialog.registered_resource.name)
        dialog.deleteLater()

    def _remove(self):
        resource = self._current()
        if resource is None:
            return
        if not resource.registered or self.state.resource_references(resource.name):
            InfoBar.warning(title=_("不能移除"), content=_("源资源不可删除；新登记资源须先移除全部引用。"), parent=self)
            return
        confirm = MessageBox(_("移除登记"), _("仅从工程资源库移除登记，不删除图片文件。"), self)
        confirm.yesButton.setText(_("移除"))
        confirm.cancelButton.setText(_("取消"))
        if confirm.exec():
            self.state.remove_registered_resource(resource)
            self._refresh()
