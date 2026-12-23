"""Sidebar-navigated studio settings dialog with dynamic GPU discovery & model cards."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from songforge import __version__
from songforge.domain.models import AccompanimentFormat, ReleasePolicy, SeparationProfile
from songforge.domain.protocol import (
    CheckModelsCommand,
    DownloadModelCommand,
    ExportDiagnosticsCommand,
    GpuOption,
    ModelProgressEvent,
    ModelStatusItem,
    WorkerCommand,
    WorkerSettings,
)
from songforge.ui.components import format_model_size, model_card_meta
from songforge.ui.icons import svg_icon
from songforge.ui.theme import TOKENS, ChevronComboBox, apply_dark_titlebar, build_stylesheet


class SettingsDialog(QDialog):
    """Left-sidebar settings modal keeping advanced preferences cleanly organized."""

    def __init__(
        self,
        state: WorkerSettings,
        *,
        models: tuple[ModelStatusItem, ...] = (),
        available_gpus: Sequence[GpuOption] = (),
        on_command: Callable[[WorkerCommand], bool | None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._models = tuple(models)
        self._available_gpus = list(available_gpus)
        self._on_command = on_command
        self._request_seq = 0

        self.setWindowTitle("SongForge 设置")
        self.setWindowIcon(svg_icon("brand", size=24))
        self.setMinimumSize(760, 540)
        self.resize(800, 560)
        self.setStyleSheet(build_stylesheet())
        self._build_ui()
        apply_dark_titlebar(self)

    def _next_request_id(self) -> str:
        self._request_seq += 1
        return f"settings-{self._request_seq}"

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Left navigation sidebar
        sidebar = QFrame()
        sidebar.setObjectName("SidebarFrame")
        sidebar.setFixedWidth(184)
        nav_col = QVBoxLayout(sidebar)
        nav_col.setContentsMargins(12, 18, 12, 16)
        nav_col.setSpacing(6)

        nav_title = QLabel("设置")
        nav_title.setStyleSheet("font-size: 16px; font-weight: 700; padding: 0 8px 8px 8px;")
        nav_col.addWidget(nav_title)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self.pages = QStackedWidget()

        nav_items = [
            ("处理与输出", "sliders", self._build_processing_page()),
            ("下载与网络", "globe", self._build_integration_page()),
            ("模型管理", "layers", self._build_models_page()),
            ("诊断与关于", "shield", self._build_diagnostics_page()),
        ]
        self._nav_buttons: list[QPushButton] = []
        for idx, (label, icon_name, page_widget) in enumerate(nav_items):
            btn = QPushButton(label)
            btn.setObjectName("NavBtn")
            btn.setCheckable(True)
            btn.setIcon(svg_icon(icon_name, TOKENS.text_secondary, 16))
            btn.setIconSize(QSize(16, 16))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            nav_col.addWidget(btn)
            self.pages.addWidget(page_widget)

        self._nav_group.idClicked.connect(self._select_page)
        self._nav_buttons[0].setChecked(True)
        nav_col.addStretch()

        ver_lbl = QLabel(f"SongForge v{__version__}")
        ver_lbl.setObjectName("CaptionLabel")
        ver_lbl.setContentsMargins(10, 0, 0, 0)
        nav_col.addWidget(ver_lbl)
        body.addWidget(sidebar)

        # Right content stack
        content_wrap = QWidget()
        content_col = QVBoxLayout(content_wrap)
        content_col.setContentsMargins(22, 18, 22, 16)
        content_col.setSpacing(0)
        content_col.addWidget(self.pages, stretch=1)
        body.addWidget(content_wrap, stretch=1)

        root.addLayout(body, stretch=1)

        # Footer action bar
        footer = QFrame()
        footer.setObjectName("FooterBar")
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(20, 12, 20, 12)
        footer_row.setSpacing(10)

        self.lbl_settings_feedback = QLabel("修改后将在下一次处理生效。")
        self.lbl_settings_feedback.setObjectName("MutedLabel")
        footer_row.addWidget(self.lbl_settings_feedback, stretch=1)

        btn_cancel = QPushButton("取消")
        btn_cancel.setObjectName("GhostBtn")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)

        btn_ok = QPushButton("保存设置")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.setDefault(True)
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.clicked.connect(self.accept)

        footer_row.addWidget(btn_cancel)
        footer_row.addWidget(btn_ok)
        root.addWidget(footer)

    def _select_page(self, index: int) -> None:
        self.pages.setCurrentIndex(index)

    def select_tab(self, index: int) -> None:
        """Programmatically open a specific settings section (0..3)."""
        if 0 <= index < len(self._nav_buttons):
            self._nav_buttons[index].setChecked(True)
            self.pages.setCurrentIndex(index)

    # ------------------------------------------------------------------
    # Page 1: Processing & Output
    # ------------------------------------------------------------------

    def _build_processing_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)

        heading = QLabel("处理与输出")
        heading.setStyleSheet("font-size: 16px; font-weight: 700;")
        col.addWidget(heading)

        # Separation & format card
        audio_card = QFrame()
        audio_card.setObjectName("SurfaceCard")
        audio_col = QVBoxLayout(audio_card)
        audio_col.setContentsMargins(16, 14, 16, 14)
        audio_col.setSpacing(10)

        sep_lbl = QLabel("人声分离模式")
        sep_lbl.setStyleSheet("font-weight: 600;")
        self.combo_separation = ChevronComboBox()
        self.combo_separation.addItem("高质量（推荐）", SeparationProfile.ROCK_QUALITY)
        self.combo_separation.addItem("快速模式", SeparationProfile.FAST_GPU)
        idx = self.combo_separation.findData(self._state.separation_profile)
        if idx >= 0:
            self.combo_separation.setCurrentIndex(idx)
        self.lbl_sep_desc = QLabel("")
        self.lbl_sep_desc.setObjectName("CaptionLabel")
        self.lbl_sep_desc.setWordWrap(True)
        self.combo_separation.currentIndexChanged.connect(self._update_sep_desc)
        self._update_sep_desc()

        fmt_lbl = QLabel("伴奏输出格式")
        fmt_lbl.setStyleSheet("font-weight: 600;")
        self.combo_format = ChevronComboBox()
        self.combo_format.addItem(
            "320 kbps MP3（推荐，兼容性更好）", AccompanimentFormat.MP3_320
        )
        self.combo_format.addItem(
            "无损 FLAC（超过 80 MiB 时自动转为 MP3）", AccompanimentFormat.FLAC
        )
        idx = self.combo_format.findData(self._state.accompaniment_format)
        if idx >= 0:
            self.combo_format.setCurrentIndex(idx)

        audio_col.addWidget(sep_lbl)
        audio_col.addWidget(self.combo_separation)
        audio_col.addWidget(self.lbl_sep_desc)
        audio_col.addSpacing(4)
        audio_col.addWidget(fmt_lbl)
        audio_col.addWidget(self.combo_format)
        col.addWidget(audio_card)

        # Compute device & release card
        hw_card = QFrame()
        hw_card.setObjectName("SurfaceCard")
        hw_col = QVBoxLayout(hw_card)
        hw_col.setContentsMargins(16, 14, 16, 14)
        hw_col.setSpacing(10)

        dev_lbl = QLabel("计算设备")
        dev_lbl.setStyleSheet("font-weight: 600;")
        self.combo_device = ChevronComboBox()
        self._populate_device_combo()
        dev_hint = QLabel(
            "自动模式会优先使用独立显卡进行人声分离与语音识别，"
            "没有可用独立显卡时自动改用 CPU。"
        )
        dev_hint.setObjectName("CaptionLabel")
        dev_hint.setWordWrap(True)

        self.chk_direct_all = QCheckBox("跳过待校对区，处理完直接发布到 Output")
        self.chk_direct_all.setChecked(self._state.release_policy == ReleasePolicy.DIRECT_ALL)
        direct_hint = QLabel(
            "开启后，存在待校对项的歌曲也会直接发布；无法通过基本格式检查的文件仍会拦截。"
        )
        direct_hint.setObjectName("CaptionLabel")
        direct_hint.setWordWrap(True)
        direct_hint.setContentsMargins(24, 0, 0, 0)

        hw_col.addWidget(dev_lbl)
        hw_col.addWidget(self.combo_device)
        hw_col.addWidget(dev_hint)
        hw_col.addSpacing(6)
        hw_col.addWidget(self.chk_direct_all)
        hw_col.addWidget(direct_hint)
        col.addWidget(hw_card)
        col.addStretch()
        return page

    def _populate_device_combo(self) -> None:
        self.combo_device.clear()
        self.combo_device.addItem("自动选择（优先独立显卡，回退 CPU）", "auto")

        detected_names: set[str] = set()
        for card in self._available_gpus:
            detected_names.add(card.name.casefold())
            tags: list[str] = []
            if card.dedicated_bytes:
                gb = card.dedicated_bytes / (1024**3)
                mem = f"{gb:.0f} GiB" if gb >= 1.5 else f"{card.dedicated_bytes // (1024**2)} MiB"
                tags.append(mem)
            if not card.is_discrete:
                tags.append("集成显卡")
            label = f"{card.name}（{' · '.join(tags)}）" if tags else card.name
            self.combo_device.addItem(label, f"gpu:{card.name}")

        saved_gpu = self._state.preferred_gpu.strip()
        if saved_gpu and saved_gpu.casefold() not in detected_names and not self._state.force_cpu:
            self.combo_device.addItem(f"{saved_gpu}（当前设备未检测到）", f"gpu:{saved_gpu}")

        self.combo_device.addItem("仅使用 CPU", "cpu")

        if self._state.force_cpu:
            target_idx = self.combo_device.findData("cpu")
        elif saved_gpu:
            target_idx = self.combo_device.findData(f"gpu:{saved_gpu}")
            if target_idx < 0:
                for i in range(self.combo_device.count()):
                    data = str(self.combo_device.itemData(i) or "")
                    if data.startswith("gpu:") and saved_gpu.casefold() in data[4:].casefold():
                        target_idx = i
                        break
        else:
            target_idx = 0

        self.combo_device.setCurrentIndex(max(0, target_idx))

    def _update_sep_desc(self) -> None:
        profile = self.combo_separation.currentData()
        if profile == SeparationProfile.FAST_GPU:
            self.lbl_sep_desc.setText(
                "使用 MDX-Net 模型，处理速度更快，适合快速出稿或显存较小的设备。"
            )
        else:
            self.lbl_sep_desc.setText(
                "使用 Mel-Band RoFormer 模型，伴奏更干净、人声残留更少，适合大多数曲风。"
            )

    # ------------------------------------------------------------------
    # Page 2: Download & Network
    # ------------------------------------------------------------------

    def _build_integration_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)

        heading = QLabel("下载与网络")
        heading.setStyleSheet("font-size: 16px; font-weight: 700;")
        col.addWidget(heading)

        # Network card
        net_card = QFrame()
        net_card.setObjectName("SurfaceCard")
        net_col = QVBoxLayout(net_card)
        net_col.setContentsMargins(16, 14, 16, 14)
        net_col.setSpacing(10)

        mirror_lbl = QLabel("模型下载镜像")
        mirror_lbl.setStyleSheet("font-weight: 600;")
        self.edit_mirror = QLineEdit(self._state.model_mirror_url)
        self.edit_mirror.setPlaceholderText("例如 https://hf-mirror.com")

        proxy_lbl = QLabel("本地代理地址")
        proxy_lbl.setStyleSheet("font-weight: 600;")
        self.edit_proxy = QLineEdit(self._state.proxy_url)
        self.edit_proxy.setPlaceholderText("留空直连；例如 http://127.0.0.1:7890")
        proxy_hint = QLabel(
            "仅在下载模型时使用。如果网络不便，也可以在「模型管理」中直接导入离线文件。"
        )
        proxy_hint.setObjectName("CaptionLabel")
        proxy_hint.setWordWrap(True)

        net_col.addWidget(mirror_lbl)
        net_col.addWidget(self.edit_mirror)
        net_col.addSpacing(4)
        net_col.addWidget(proxy_lbl)
        net_col.addWidget(self.edit_proxy)
        net_col.addWidget(proxy_hint)
        col.addWidget(net_card)
        col.addStretch()
        return page

    # ------------------------------------------------------------------
    # Page 3: Model Management (Card List)
    # ------------------------------------------------------------------

    def _build_models_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        top_row = QHBoxLayout()
        head_col = QVBoxLayout()
        head_col.setSpacing(2)
        heading = QLabel("模型管理")
        heading.setStyleSheet("font-size: 16px; font-weight: 700;")
        if self._models:
            ready = sum(1 for m in self._models if m.installed and m.verified_sha256)
            summary = f"已就绪 {ready} / {len(self._models)} 项，存放在程序目录的 Models 文件夹内。"
        else:
            summary = "尚未收到模型状态，可点右侧按钮重新检查。"
        self.lbl_model_summary = QLabel(summary)
        self.lbl_model_summary.setObjectName("MutedLabel")
        head_col.addWidget(heading)
        head_col.addWidget(self.lbl_model_summary)

        self.btn_check_models = QPushButton("重新校验")
        self.btn_check_models.setIcon(svg_icon("refresh", "#E2E8F0", 14))
        self.btn_check_models.setIconSize(QSize(14, 14))
        self.btn_check_models.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_models.clicked.connect(self._check_models)

        top_row.addLayout(head_col, stretch=1)
        top_row.addWidget(self.btn_check_models)
        col.addLayout(top_row)

        # Scrollable cards
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setStyleSheet("background-color: transparent;")
        cards_wrap = QWidget()
        cards_wrap.setObjectName("ScrollContent")
        self._models_cards_col = QVBoxLayout(cards_wrap)
        self._models_cards_col.setContentsMargins(0, 0, 6, 0)
        self._models_cards_col.setSpacing(8)
        self._render_model_cards()
        scroll.setWidget(cards_wrap)
        col.addWidget(scroll, stretch=1)

        license_note = QLabel(
            "许可说明：默认使用的 Mel-Band RoFormer、SwiftF0 和 Whisper 均为 MIT 许可；"
            "快速模式模型不随安装包预置，按需下载并遵循上游权重许可。"
        )
        license_note.setObjectName("CaptionLabel")
        license_note.setWordWrap(True)
        col.addWidget(license_note)
        return page

    def _build_model_card(self, item: ModelStatusItem) -> QFrame:
        card = QFrame()
        card.setObjectName("ModelCard")
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(10)

        friendly_name, subtitle = model_card_meta(item.model_id, item.role)
        info_col = QVBoxLayout()
        info_col.setSpacing(3)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        lbl_name = QLabel(friendly_name)
        lbl_name.setStyleSheet("font-weight: 600;")
        lbl_size = QLabel(format_model_size(item.size_bytes))
        lbl_size.setObjectName("MonoLabel")
        badge = QLabel()
        if item.installed and item.verified_sha256:
            badge.setText("已就绪")
            badge.setStyleSheet(
                f"background-color: {TOKENS.success_soft}; color: {TOKENS.success_text}; "
                f"border: 1px solid {TOKENS.success_border}; border-radius: 9px; "
                "padding: 1px 8px; font-size: 11px; font-weight: 600;"
            )
        elif item.installed:
            badge.setText("校验未通过")
            badge.setStyleSheet(
                f"background-color: {TOKENS.danger_soft}; color: {TOKENS.danger_text}; "
                f"border: 1px solid {TOKENS.danger_border}; border-radius: 9px; "
                "padding: 1px 8px; font-size: 11px; font-weight: 600;"
            )
        else:
            badge.setText("未下载")
            badge.setStyleSheet(
                f"background-color: {TOKENS.bg_elevated}; color: {TOKENS.text_secondary}; "
                f"border: 1px solid {TOKENS.border}; border-radius: 9px; "
                "padding: 1px 8px; font-size: 11px;"
            )
        title_row.addWidget(lbl_name)
        title_row.addWidget(badge)
        title_row.addWidget(lbl_size)
        title_row.addStretch()

        lbl_sub = QLabel(f"{subtitle} · {item.model_id}")
        lbl_sub.setObjectName("CaptionLabel")
        lbl_sub.setWordWrap(True)
        info_col.addLayout(title_row)
        info_col.addWidget(lbl_sub)
        row.addLayout(info_col, stretch=1)

        btn_dl = QPushButton("重下" if item.installed else "下载")
        btn_dl.setObjectName("TableActionBtn")
        btn_dl.setIcon(svg_icon("download", "#E2E8F0", 13))
        btn_dl.setIconSize(QSize(13, 13))
        btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dl.clicked.connect(lambda _=False, mid=item.model_id: self._download_model(mid))

        btn_imp = QPushButton("导入")
        btn_imp.setObjectName("TableActionBtn")
        btn_imp.setToolTip("导入本地离线模型文件")
        btn_imp.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_imp.clicked.connect(lambda _=False, mid=item.model_id: self._import_offline_model(mid))

        row.addWidget(btn_dl)
        row.addWidget(btn_imp)
        return card

    # ------------------------------------------------------------------
    # Page 4: Diagnostics & About
    # ------------------------------------------------------------------

    def _build_diagnostics_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(14)

        heading = QLabel("诊断与关于")
        heading.setStyleSheet("font-size: 16px; font-weight: 700;")
        col.addWidget(heading)

        privacy_card = QFrame()
        privacy_card.setObjectName("SurfaceCard")
        priv_col = QVBoxLayout(privacy_card)
        priv_col.setContentsMargins(16, 14, 16, 14)
        priv_col.setSpacing(6)
        priv_title = QLabel("隐私与本地处理")
        priv_title.setStyleSheet("font-weight: 600;")
        priv_body = QLabel(
            "原唱和分离出的纯人声只在本地处理，不会上传到任何服务器。"
            "联网功能仅用于按歌名和歌手查询 LRCLIB 同步歌词，以及下载所需模型。"
        )
        priv_body.setObjectName("MutedLabel")
        priv_body.setWordWrap(True)
        priv_col.addWidget(priv_title)
        priv_col.addWidget(priv_body)
        col.addWidget(privacy_card)

        diag_card = QFrame()
        diag_card.setObjectName("SurfaceCard")
        diag_col = QVBoxLayout(diag_card)
        diag_col.setContentsMargins(16, 14, 16, 14)
        diag_col.setSpacing(10)
        diag_title = QLabel("诊断报告")
        diag_title.setStyleSheet("font-weight: 600;")
        diag_body = QLabel(
            "遇到处理报错或显卡未生效时，可以生成一份诊断报告保存到 Logs 目录。"
            "报告仅包含环境信息、显卡列表、模型状态和脱敏后的运行摘要，不包含歌曲文件名、路径、音频或歌词。"
        )
        diag_body.setObjectName("MutedLabel")
        diag_body.setWordWrap(True)

        diag_row = QHBoxLayout()
        self.btn_export_diagnostics = QPushButton("导出诊断报告")
        self.btn_export_diagnostics.setIcon(svg_icon("file_text", "#E2E8F0", 14))
        self.btn_export_diagnostics.setIconSize(QSize(14, 14))
        self.btn_export_diagnostics.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_diagnostics.clicked.connect(self._export_diagnostics)
        diag_row.addWidget(self.btn_export_diagnostics)
        diag_row.addStretch()

        diag_col.addWidget(diag_title)
        diag_col.addWidget(diag_body)
        diag_col.addLayout(diag_row)
        col.addWidget(diag_card)
        col.addStretch()
        return page

    def _render_model_cards(self) -> None:
        while self._models_cards_col.count():
            child = self._models_cards_col.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()

        if self._models:
            ready = sum(1 for m in self._models if m.installed and m.verified_sha256)
            self.lbl_model_summary.setText(
                f"已就绪 {ready} / {len(self._models)} 项，存放在程序目录的 Models 文件夹内。"
            )
            for item in self._models:
                self._models_cards_col.addWidget(self._build_model_card(item))
        else:
            self.lbl_model_summary.setText("尚未收到模型状态，可点右侧按钮重新检查。")
            empty = QLabel("点击右上角「重新校验」扫描本地模型文件。")
            empty.setObjectName("MutedLabel")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(120)
            self._models_cards_col.addWidget(empty)
        self._models_cards_col.addStretch()

    def update_models(self, models: Sequence[ModelStatusItem]) -> None:
        """Refresh model cards live when Worker emits ModelStatusEvent / SnapshotEvent."""
        self._models = tuple(models)
        self._render_model_cards()

    def apply_model_progress(self, event: ModelProgressEvent) -> None:
        self.lbl_settings_feedback.setText(event.message_zh)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _check_models(self) -> None:
        if self._on_command:
            self._on_command(CheckModelsCommand(request_id=self._next_request_id()))
            self.lbl_model_summary.setText("正在重新检查 Models 目录下的模型文件...")
            self.lbl_settings_feedback.setText("已提交模型校验。")

    def _download_model(self, model_id: str) -> None:
        if not model_id or not self._on_command:
            return
        proxy = self.edit_proxy.text().strip() or None
        source = "proxy" if proxy else "auto"
        self._on_command(
            DownloadModelCommand(
                request_id=self._next_request_id(),
                model_id=model_id,
                source=source,
                proxy_url=proxy,
            )
        )
        self.lbl_settings_feedback.setText(f"已开始下载模型 {model_id}，可在主窗口底部查看进度。")

    def _import_offline_model(self, model_id: str) -> None:
        if not model_id or not self._on_command:
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self, f"选择 {model_id} 的本地离线文件", "", "模型文件 (*.*)"
        )
        if not file_path:
            return
        self._on_command(
            DownloadModelCommand(
                request_id=self._next_request_id(),
                model_id=model_id,
                source="local",
                local_path=file_path,
            )
        )
        self.lbl_settings_feedback.setText(f"正在导入并校验 {model_id}...")

    def _export_diagnostics(self) -> None:
        if self._on_command:
            self._on_command(ExportDiagnosticsCommand(request_id=self._next_request_id()))
            self.lbl_settings_feedback.setText("正在生成诊断报告，完成后将在主窗口提示路径。")

    def to_state(self) -> WorkerSettings:
        raw_dev = str(self.combo_device.currentData() or "auto")
        if raw_dev == "cpu":
            preferred_gpu = self._state.preferred_gpu
            force_cpu = True
        elif raw_dev.startswith("gpu:"):
            preferred_gpu = raw_dev[4:]
            force_cpu = False
        else:
            preferred_gpu = ""
            force_cpu = False

        return WorkerSettings(
            separation_profile=SeparationProfile(self.combo_separation.currentData()),
            accompaniment_format=AccompanimentFormat(self.combo_format.currentData()),
            release_policy=(
                ReleasePolicy.DIRECT_ALL
                if self.chk_direct_all.isChecked()
                else ReleasePolicy.STAGING_DEFAULT
            ),
            model_mirror_url=self.edit_mirror.text().strip(),
            proxy_url=self.edit_proxy.text().strip(),
            preferred_gpu=preferred_gpu,
            force_cpu=force_cpu,
        )
