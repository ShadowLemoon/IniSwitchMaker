"""独立资源窗口：浏览与选择共用一套视图，预览异步且只读。"""
from __future__ import annotations

from pathlib import Path, PureWindowsPath
from threading import Event

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QListWidgetItem, QSplitter, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, CheckBox, ComboBox, LineEdit, ListWidget, MessageBox, MessageBoxBase, PrimaryPushButton, PushButton, SubtitleLabel, isDarkTheme, qconfig

from app.core.texture_preview import PreviewUnsupported, decode_texture
from app.i18n.core import _
from app.ui.info_bar import InfoBar

_POOL = None


def _preview_pool():
    global _POOL
    if _POOL is None:
        _POOL = QThreadPool(QApplication.instance())
        _POOL.setMaxThreadCount(1)
    return _POOL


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
    def __init__(self):
        super().__init__()
        self.pixmap = QPixmap()
        self.setMinimumSize(280, 240)

    def paintEvent(self, event):
        painter = QPainter(self)
        colors = (QColor("#777777"), QColor("#999999")) if isDarkTheme() else (QColor("#dddddd"), QColor("#ffffff"))
        for y in range(0, self.height(), 16):
            for x in range(0, self.width(), 16):
                painter.fillRect(x, y, 16, 16, colors[(x // 16 + y // 16) % 2])
        if not self.pixmap.isNull():
            size = self.pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            painter.drawPixmap((self.width() - size.width()) // 2, (self.height() - size.height()) // 2, self.pixmap.scaled(size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))


class ResourceManager(QDialog):
    def __init__(self, state, parent=None, *, choose=False, current="", allow_inherit=False, context=""):
        super().__init__(parent)
        self.state, self.choose = state, choose
        self.selection: str | None = None
        self.inherit = False
        self._token = 0
        self._preview_pixmaps = (QPixmap(), QPixmap())
        self._preview_errors = state.resource_preview_errors()
        self._cancelled = Event()
        self._result = _Result()
        self._result.ready.connect(self._decoded)
        self.setWindowTitle(_("选择资源") if choose else _("资源管理"))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(1000, 680)
        layout = QVBoxLayout(self)
        layout.addWidget(SubtitleLabel(context or self.windowTitle()))
        layout.addWidget(CaptionLabel(_("只登记资源声明，不复制或修改图片。新登记独立保留；取消选图不移除登记。")))
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.search = LineEdit()
        self.search.setPlaceholderText(_("搜索名称或路径"))
        self.search.textChanged.connect(self._refresh)
        left_layout.addWidget(self.search)
        self.filter = ComboBox()
        self.filter.addItems([_("全部"), _("已引用"), _("未引用"), _("有问题")])
        self.filter.currentIndexChanged.connect(self._refresh)
        left_layout.addWidget(self.filter)
        self.list = ListWidget()
        self.list.currentRowChanged.connect(self._selected)
        if choose:
            self.list.itemDoubleClicked.connect(lambda _: self._use())
        left_layout.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        for text, handler in [(_("登记 Resource"), self._register), (_("编辑"), self._edit), (_("移除登记"), self._remove)]:
            button = PushButton(text)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        left_layout.addLayout(buttons)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        self.ignore_alpha = CheckBox(_("忽略 Alpha（显示 RGB）"))
        self.ignore_alpha.setToolTip(_("仅改变预览，显示透明区域的原始颜色，不修改图片。"))
        self.ignore_alpha.setEnabled(False)
        self.ignore_alpha.toggled.connect(self._update_image)
        right_layout.addWidget(self.ignore_alpha)
        self.image = _ImageView()
        right_layout.addWidget(self.image, 1)
        self.details = BodyLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_layout.addWidget(self.details)
        self.status = CaptionLabel()
        self.status.setWordWrap(True)
        right_layout.addWidget(self.status)
        split.addWidget(left)
        split.addWidget(right)
        split.setSizes([430, 550])
        layout.addWidget(split, 1)
        footer = QHBoxLayout()
        if choose and allow_inherit:
            button = PushButton(_("改为沿用默认"))
            button.clicked.connect(self._use_inherit)
            footer.addWidget(button)
        footer.addStretch(1)
        close = PushButton(_("取消") if choose else _("关闭"))
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        self.use_button = PrimaryPushButton(_("使用"))
        self.use_button.setVisible(choose)
        self.use_button.clicked.connect(self._use)
        footer.addWidget(self.use_button)
        layout.addLayout(footer)
        self._theme()
        qconfig.themeChangedFinished.connect(self._theme)
        self._refresh(current)
        self.finished.connect(self._finished)

    def _finished(self, _result):
        self._cancelled.set()
        self._token += 1
        self._set_preview_images(QImage(), QImage())

    def _set_preview_images(self, image, rgb_image):
        self._preview_pixmaps = (QPixmap.fromImage(image), QPixmap.fromImage(rgb_image))
        self.ignore_alpha.setEnabled(image.hasAlphaChannel())
        self._update_image()

    def _update_image(self):
        self.image.pixmap = self._preview_pixmaps[int(self.ignore_alpha.isChecked())]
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
            if self.filter.currentIndex() == 1 and not refs or self.filter.currentIndex() == 2 and refs or self.filter.currentIndex() == 3 and exists and not preview_error:
                continue
            flags = [_("新登记") if resource.registered else _("源 INI"), _("已引用") if refs else _("未引用")]
            if not exists:
                flags.append(_("文件未见"))
            elif preview_error:
                flags.append(preview_error)
            item = QListWidgetItem(resource.name + "\n" + resource.path + " · " + " / ".join(flags))
            item.setData(Qt.ItemDataRole.UserRole, resource)
            self.list.addItem(item)
        row = next((i for i in range(self.list.count()) if self.list.item(i).data(Qt.ItemDataRole.UserRole).name.casefold() == current.casefold()), 0 if self.list.count() else -1)
        self.list.setCurrentRow(row)
        self.list.blockSignals(False)
        if reload_preview or self._current() != selected:
            self._selected(row)

    def _current(self):
        item = self.list.currentItem() if hasattr(self, "list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _selected(self, row):
        self._token += 1
        self._cancelled.set()
        self._cancelled = Event()
        self._set_preview_images(QImage(), QImage())
        resource = self._current()
        self.use_button.setEnabled(resource is not None)
        if resource is None:
            self.details.setText(_("没有匹配资源"))
            self.status.clear()
            return
        refs = self.state.resource_references(resource.name)
        self.details.setText(resource.name + "\n" + resource.path + "\n" + (_("新登记") if resource.registered else _("源 INI（名称与路径只读）")) + "\n" + (_("引用：") + "\n".join(refs) if refs else _("未引用")))
        self.status.setText(_("正在读取所选图片…"))
        _preview_pool().start(_Decode(self._token, self._path(resource), self._result, self._cancelled))

    def _decoded(self, token, payload, error, path):
        if token != self._token or self._cancelled.is_set():
            return
        if error:
            self._preview_errors[path] = error
            self.status.setText(error)
        else:
            self._preview_errors.pop(path, None)
            image, rgb_image, fmt, size = payload
            self._set_preview_images(image, rgb_image)
            self.status.setText(_("可预览：{width} × {height} · {format}").format(width=size[0], height=size[1], format=fmt))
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

    def _resource_form(self, resource=None):
        dialog = MessageBoxBase(self)
        dialog.viewLayout.addWidget(SubtitleLabel(_("编辑资源") if resource else _("登记 Resource")))
        holder = QWidget()
        form = QFormLayout(holder)
        name, path = LineEdit(), LineEdit()
        if resource:
            name.setText(resource.name)
            path.setText(resource.path)
        name.setPlaceholderText(_("名称，自动补 Resource 前缀"))
        path.setPlaceholderText(_("相对 INI 的路径，例如 Textures/red.dds"))
        form.addRow(_("资源名"), name)
        form.addRow(_("相对路径"), path)
        pick = PushButton(_("选择文件"))
        def choose_file():
            selected, _filter = QFileDialog.getOpenFileName(dialog, _("选择图片"), str(self.state.document().path.parent), _("图片 (*.dds *.png *.jpg *.jpeg *.bmp *.tga *.webp)"))
            if selected:
                import os
                try:
                    path.setText(os.path.relpath(selected, self.state.document().path.parent))
                except ValueError:
                    InfoBar.warning(title=_("路径无效"), content=_("请选择与 INI 同一目录或子目录内的图片。"), parent=dialog)
        pick.clicked.connect(choose_file)
        form.addRow(pick)
        error = CaptionLabel()
        error.setWordWrap(True)
        form.addRow(error)
        dialog.viewLayout.addWidget(holder)
        dialog.widget.setMinimumWidth(550)
        dialog.yesButton.setText(_("登记并保留") if resource is None else _("保存修改"))
        dialog.cancelButton.setText(_("取消"))
        dialog.yesButton.clicked.disconnect()
        def confirm():
            try:
                new = self.state.register_resource(name.text(), path.text(), resource)
            except ValueError as exc:
                error.setText(str(exc))
                return
            dialog.accept()
            self._refresh(new.name)
        dialog.yesButton.clicked.connect(confirm)
        dialog.exec()

    def _remove(self):
        resource = self._current()
        if resource is None:
            return
        if not resource.registered or self.state.resource_references(resource.name):
            InfoBar.warning(title=_("不能移除"), content=_("源资源不可删除；新登记资源须先移除全部引用。"), parent=self)
            return
        if MessageBox(_("移除登记"), _("仅从工程资源库移除登记，不删除图片文件。"), self).exec():
            self.state.remove_registered_resource(resource)
            self._refresh()
