"""Main desktop control panel for SongForge (PySide6 Dark Studio workbench).

Strictly renders read-only projections from ``domain.protocol.WorkerEvent`` and
dispatches user intents as ``domain.protocol.WorkerCommand`` through an injected
command sink. Never writes to SQLite or ``Output/`` directly.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDropEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from songforge.domain.models import (
    BatchSummary,
    ModelId,
    SongDraftStatus,
    SongSummary,
)
from songforge.domain.protocol import (
    AuditionReadyEvent,
    BatchUpdatedEvent,
    CancelCommand,
    DeleteSongCommand,
    DiagnosticsExportedEvent,
    DownloadModelCommand,
    ErrorEvent,
    ForceExportCommand,
    GetReviewDetailCommand,
    GpuOption,
    LogEvent,
    ModelProgressEvent,
    ModelStatusEvent,
    ModelStatusItem,
    PauseCommand,
    ResumeCommand,
    RetryFailedCommand,
    ReviewDetailEvent,
    ReviewSavedEvent,
    ScanInputsCommand,
    SnapshotEvent,
    SongUpdatedEvent,
    StartBatchCommand,
    TaskProgressEvent,
    UpdateSettingsCommand,
    WorkerCommand,
    WorkerEvent,
    WorkerSettings,
)
from songforge.domain.workspace import PortableWorkspace
from songforge.ui.components import (
    BatchBar,
    BatchWarningBanner,
    KpiCard,
    model_short_name,
    song_can_force_publish,
    song_needs_review,
)
from songforge.ui.history_dialog import HistoryDialog
from songforge.ui.icons import svg_icon, svg_pixmap
from songforge.ui.review_dialog import ReviewDialog
from songforge.ui.settings_dialog import SettingsDialog
from songforge.ui.song_table import SongTableDelegate, render_song_row
from songforge.ui.theme import TOKENS, apply_dark_titlebar, build_stylesheet


class MainWindow(QMainWindow):
    """Primary single-window Dark Studio workbench for SongForge."""

    def __init__(
        self,
        workspace: PortableWorkspace,
        *,
        on_command: Callable[[WorkerCommand], bool | None] | None = None,
        on_close: Callable[[], None] | None = None,
        settings: WorkerSettings | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._on_command = on_command
        self._on_close = on_close
        self._settings = settings or WorkerSettings()
        self._songs: dict[str, SongSummary] = {}
        self._song_order: list[str] = []
        self._visible_song_ids: list[str] = []
        self._batches: tuple[BatchSummary, ...] = ()
        self._models: tuple[ModelStatusItem, ...] = ()
        self._gpus: tuple[GpuOption, ...] = ()
        self._batch_warnings: tuple[str, ...] = ()
        self._active_review_dialog: ReviewDialog | None = None
        self._active_history_dialog: HistoryDialog | None = None
        self._active_settings_dialog: SettingsDialog | None = None
        self._active_filter: str = "all"
        self._search_query: str = ""
        self._is_paused = False
        self._is_running = False
        self._progress_song_id: str | None = None
        self._request_seq = 0

        self.setWindowTitle("SongForge · 练歌素材工作台")
        self.setWindowIcon(svg_icon("brand", size=24))
        self.setMinimumSize(1020, 720)
        self.resize(1100, 760)
        self.setAcceptDrops(True)
        self.setStyleSheet(build_stylesheet())
        self._build_ui()
        self._sync_control_states()
        self._refresh_queue_view()
        apply_dark_titlebar(self)

    @property
    def settings(self) -> WorkerSettings:
        return self._settings

    def _next_request_id(self) -> str:
        self._request_seq += 1
        return f"ui-{self._request_seq}"

    def _emit(self, command: WorkerCommand) -> bool | None:
        if self._on_command is None:
            return None
        return self._on_command(command)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top workspace container
        body = QWidget()
        body_col = QVBoxLayout(body)
        body_col.setContentsMargins(20, 18, 20, 14)
        body_col.setSpacing(14)

        # 1. Header bar
        header = QHBoxLayout()
        header.setSpacing(10)

        brand_icon = QLabel()
        brand_icon.setPixmap(svg_pixmap("brand", size=32))
        title = QLabel("SongForge")
        title.setObjectName("TitleLabel")
        header.addWidget(brand_icon)
        header.addWidget(title)
        header.addStretch()

        self.btn_add_files = QPushButton("添加歌曲")
        self.btn_add_files.setIcon(svg_icon("plus", "#E2E8F0", 15))
        self.btn_add_files.setIconSize(QSize(15, 15))
        self.btn_add_files.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_files.clicked.connect(self._pick_external_files)

        self.btn_folders_menu = QPushButton("打开目录")
        self.btn_folders_menu.setIcon(svg_icon("folder_open", TOKENS.text_secondary, 15))
        self.btn_folders_menu.setIconSize(QSize(15, 15))
        self.btn_folders_menu.setCursor(Qt.CursorShape.PointingHandCursor)
        folders_menu = QMenu(self.btn_folders_menu)
        act_input = folders_menu.addAction(
            svg_icon("folder", TOKENS.text_secondary, 14), "打开输入目录 (Input)"
        )
        act_output = folders_menu.addAction(
            svg_icon("folder_open", TOKENS.success_text, 14), "打开输出目录 (Output)"
        )
        act_vocals = folders_menu.addAction(
            svg_icon("mic", TOKENS.focus_ring, 14), "打开纯人声目录 (Vocals)"
        )
        folders_menu.addSeparator()
        act_rescan = folders_menu.addAction(
            svg_icon("refresh", TOKENS.text_secondary, 14), "重新扫描输入目录"
        )
        act_input.triggered.connect(lambda: self._open_path(self._workspace.input_dir))
        act_output.triggered.connect(lambda: self._open_path(self._workspace.output_dir))
        act_vocals.triggered.connect(lambda: self._open_path(self._workspace.vocals_dir))
        act_rescan.triggered.connect(self._trigger_scan_input)
        self.btn_folders_menu.setMenu(folders_menu)

        self.btn_history = QPushButton("历史记录")
        self.btn_history.setIcon(svg_icon("history", TOKENS.text_secondary, 15))
        self.btn_history.setIconSize(QSize(15, 15))
        self.btn_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_history.clicked.connect(self.open_history)

        self.btn_settings = QPushButton("设置")
        self.btn_settings.setIcon(svg_icon("settings", TOKENS.text_secondary, 15))
        self.btn_settings.setIconSize(QSize(15, 15))
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self._open_settings)

        header.addWidget(self.btn_add_files)
        header.addWidget(self.btn_folders_menu)
        header.addWidget(self.btn_history)
        header.addWidget(self.btn_settings)
        body_col.addLayout(header)

        # 2. Missing-model guidance banner (hidden once required models are ready)
        self.model_banner = QFrame()
        self.model_banner.setObjectName("ModelBanner")
        mb_row = QHBoxLayout(self.model_banner)
        mb_row.setContentsMargins(14, 10, 14, 10)
        mb_row.setSpacing(10)

        mb_icon = QLabel()
        mb_icon.setPixmap(svg_pixmap("download", TOKENS.warning_text, 17))
        self.lbl_model_banner = QLabel("首次使用前需准备好所需模型，下载完成后即可开始处理。")
        self.lbl_model_banner.setWordWrap(True)
        self.lbl_model_banner.setStyleSheet(f"color: {TOKENS.text_primary}; font-size: 12.5px;")

        self.btn_prepare_models = QPushButton("下载所需模型")
        self.btn_prepare_models.setObjectName("PrimaryBtn")
        self.btn_prepare_models.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prepare_models.clicked.connect(self._prepare_missing_models)

        self.btn_model_settings = QPushButton("代理或离线导入")
        self.btn_model_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_model_settings.clicked.connect(lambda: self._open_settings(tab_index=2))

        mb_row.addWidget(mb_icon)
        mb_row.addWidget(self.lbl_model_banner, stretch=1)
        mb_row.addWidget(self.btn_prepare_models)
        mb_row.addWidget(self.btn_model_settings)
        self.model_banner.setVisible(False)
        body_col.addWidget(self.model_banner)

        # 2b. Persistent batch warning banner (never overwritten by status bar progress)
        self.batch_warning_banner = BatchWarningBanner(self)
        body_col.addWidget(self.batch_warning_banner)

        # 3. Clickable KPI filter cards (queue filters + History launcher)
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self._kpi_cards: dict[str, KpiCard] = {}
        kpi_specs = [
            ("all", "当前队列", TOKENS.primary),
            ("review", "待校对", TOKENS.warning),
            ("failed", "失败", TOKENS.danger),
            ("history", "已完成历史", TOKENS.success),
        ]
        for col_idx, (key, label_text, color) in enumerate(kpi_specs):
            card = KpiCard(key, label_text, color, self)
            card.clicked.connect(self._on_filter_card_clicked)
            self._kpi_cards[key] = card
            kpi_grid.addWidget(card, 0, col_idx)

        self._kpi_cards["history"].setToolTip("点击打开历史记录窗口")
        self.lbl_kpi_queue = self._kpi_cards["all"].value_label
        self.lbl_kpi_total = self.lbl_kpi_queue
        self.lbl_kpi_review = self._kpi_cards["review"].value_label
        self.lbl_kpi_failed = self._kpi_cards["failed"].value_label
        self.lbl_kpi_done = self._kpi_cards["history"].value_label
        self._sync_kpi_active_state()
        body_col.addLayout(kpi_grid)

        # 4. Search & queue toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索歌名或歌手...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.addAction(
            svg_icon("search", TOKENS.text_muted, 14), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search_input.setMaximumWidth(320)
        self.search_input.textChanged.connect(self._on_search_changed)

        self.lbl_filter_summary = QLabel("")
        self.lbl_filter_summary.setObjectName("MutedLabel")

        self.btn_clear_filter = QPushButton("显示全部")
        self.btn_clear_filter.setObjectName("GhostBtn")
        self.btn_clear_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear_filter.clicked.connect(self._reset_filters)
        self.btn_clear_filter.setVisible(False)

        self.btn_rescan = QPushButton("刷新扫描")
        self.btn_rescan.setObjectName("GhostBtn")
        self.btn_rescan.setIcon(svg_icon("refresh", TOKENS.text_secondary, 14))
        self.btn_rescan.setIconSize(QSize(14, 14))
        self.btn_rescan.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rescan.clicked.connect(self._trigger_scan_input)

        toolbar.addWidget(self.search_input)
        toolbar.addWidget(self.lbl_filter_summary)
        toolbar.addWidget(self.btn_clear_filter)
        toolbar.addStretch()
        toolbar.addWidget(self.btn_rescan)
        body_col.addLayout(toolbar)

        # 5. Queue container (Empty dropzone / Table / Filtered-empty state)
        self._queue_container = QFrame()
        self._queue_container.setObjectName("QueueContainer")
        q_layout = QVBoxLayout(self._queue_container)
        q_layout.setContentsMargins(0, 0, 0, 0)
        q_layout.setSpacing(0)

        self._queue_stack = QStackedWidget()

        # Page 0: Empty drop zone
        self._empty_zone = QFrame()
        self._empty_zone.setObjectName("EmptyDropZone")
        ez_col = QVBoxLayout(self._empty_zone)
        ez_col.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ez_col.setSpacing(10)

        ez_badge = QLabel()
        ez_badge.setFixedSize(56, 56)
        ez_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ez_badge.setStyleSheet(
            f"background-color: {TOKENS.primary_soft}; border: 1px solid {TOKENS.primary_border}; "
            "border-radius: 28px;"
        )
        ez_badge.setPixmap(svg_pixmap("upload", TOKENS.focus_ring, 24))

        self.lbl_empty_title = QLabel("把原唱歌曲拖到这里")
        self.lbl_empty_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.lbl_empty_desc = QLabel(
            "支持 MP3、FLAC、WAV、M4A 等常见音频格式，也可以把歌曲直接放进 Input 目录。"
        )
        self.lbl_empty_desc.setObjectName("MutedLabel")
        self.lbl_empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)

        ez_btns = QHBoxLayout()
        ez_btns.setSpacing(10)
        ez_btns.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn_ez_pick = QPushButton("选择歌曲")
        btn_ez_pick.setObjectName("PrimaryBtn")
        btn_ez_pick.setIcon(svg_icon("plus", "#FFFFFF", 15))
        btn_ez_pick.setIconSize(QSize(15, 15))
        btn_ez_pick.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ez_pick.clicked.connect(self._pick_external_files)

        btn_ez_input = QPushButton("打开输入目录")
        btn_ez_input.setIcon(svg_icon("folder", TOKENS.text_secondary, 15))
        btn_ez_input.setIconSize(QSize(15, 15))
        btn_ez_input.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ez_input.clicked.connect(lambda: self._open_path(self._workspace.input_dir))

        self.btn_empty_history = QPushButton("查看历史记录")
        self.btn_empty_history.setIcon(svg_icon("history", TOKENS.success_text, 15))
        self.btn_empty_history.setIconSize(QSize(15, 15))
        self.btn_empty_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty_history.clicked.connect(self.open_history)
        self.btn_empty_history.setVisible(False)

        ez_btns.addWidget(btn_ez_pick)
        ez_btns.addWidget(btn_ez_input)
        ez_btns.addWidget(self.btn_empty_history)

        ez_col.addStretch()
        ez_col.addWidget(ez_badge, alignment=Qt.AlignmentFlag.AlignCenter)
        ez_col.addWidget(self.lbl_empty_title)
        ez_col.addWidget(self.lbl_empty_desc)
        ez_col.addSpacing(4)
        ez_col.addLayout(ez_btns)
        ez_col.addStretch()

        # Page 1: Song table
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["歌曲", "分离", "歌词", "音高", "状态", "操作"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(54)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setMouseTracking(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setItemDelegate(SongTableDelegate(self.table))
        self.table.cellDoubleClicked.connect(self._on_table_double_clicked)

        header_view = self.table.horizontalHeader()
        header_view.setHighlightSections(False)
        header_view.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col_idx, width in ((1, 64), (2, 64), (3, 64), (4, 174), (5, 176)):
            header_view.setSectionResizeMode(col_idx, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col_idx, width)
        for col_idx in (1, 2, 3):
            item = self.table.horizontalHeaderItem(col_idx)
            if item is not None:
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

        # Page 2: Filtered empty state
        filtered_empty = QWidget()
        fe_col = QVBoxLayout(filtered_empty)
        fe_col.setAlignment(Qt.AlignmentFlag.AlignCenter)
        fe_col.setSpacing(8)
        fe_lbl = QLabel("没有符合当前筛选条件的歌曲")
        fe_lbl.setObjectName("MutedLabel")
        btn_fe_reset = QPushButton("查看全部歌曲")
        btn_fe_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_fe_reset.clicked.connect(self._reset_filters)
        fe_col.addWidget(fe_lbl, alignment=Qt.AlignmentFlag.AlignCenter)
        fe_col.addWidget(btn_fe_reset, alignment=Qt.AlignmentFlag.AlignCenter)

        self._queue_stack.addWidget(self._empty_zone)
        self._queue_stack.addWidget(self.table)
        self._queue_stack.addWidget(filtered_empty)
        q_layout.addWidget(self._queue_stack)
        body_col.addWidget(self._queue_container, stretch=1)

        # 6. Shared batch quick-access bar (hidden until at least one batch is ready)
        self.batch_frame = BatchBar(
            on_open_folder=self._open_path,
            on_copy_path=self._copy_text,
            parent=self,
        )
        self.lbl_batch_hint = self.batch_frame.lbl_batch_hint
        self.batch_buttons_row = self.batch_frame.batch_buttons_row
        body_col.addWidget(self.batch_frame)

        root.addWidget(body, stretch=1)

        # 7. Bottom transport & progress footer
        footer = QFrame()
        footer.setObjectName("FooterBar")
        footer_col = QVBoxLayout(footer)
        footer_col.setContentsMargins(20, 12, 20, 14)
        footer_col.setSpacing(10)

        prog_row = QHBoxLayout()
        prog_row.setSpacing(10)
        self.lbl_status = QLabel("将歌曲拖到上方区域或放入 Input 目录后，点击「开始处理」。")
        self.lbl_status.setObjectName("MutedLabel")
        self.lbl_status.setWordWrap(True)

        self.lbl_model_progress = QLabel()
        self.lbl_model_progress.setObjectName("MonoLabel")
        self.lbl_model_progress.hide()

        self.lbl_progress_pct = QLabel("0%")
        self.lbl_progress_pct.setObjectName("MonoLabel")
        self.lbl_progress_pct.setMinimumWidth(38)
        self.lbl_progress_pct.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        prog_row.addWidget(self.lbl_status, stretch=1)
        prog_row.addWidget(self.lbl_model_progress)
        prog_row.addWidget(self.lbl_progress_pct)
        footer_col.addLayout(prog_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        footer_col.addWidget(self.progress_bar)

        controls = QHBoxLayout()
        controls.setSpacing(10)

        self.btn_start = QPushButton("开始处理")
        self.btn_start.setObjectName("PrimaryBtn")
        self.btn_start.setIcon(svg_icon("play", "#FFFFFF", 14))
        self.btn_start.setIconSize(QSize(14, 14))
        self.btn_start.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setIcon(svg_icon("pause", "#E2E8F0", 14))
        self.btn_pause.setIconSize(QSize(14, 14))
        self.btn_pause.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_stop = QPushButton("停止")
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_stop.setIcon(svg_icon("stop", TOKENS.danger_text, 13))
        self.btn_stop.setIconSize(QSize(13, 13))
        self.btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_retry = QPushButton("重试失败")
        self.btn_retry.setIcon(svg_icon("retry", "#E2E8F0", 14))
        self.btn_retry.setIconSize(QSize(14, 14))
        self.btn_retry.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_start.clicked.connect(self._on_start_clicked)
        self.btn_pause.clicked.connect(self._on_pause_clicked)
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        self.btn_retry.clicked.connect(self._on_retry_clicked)

        controls.addWidget(self.btn_start)
        controls.addWidget(self.btn_pause)
        controls.addWidget(self.btn_stop)
        controls.addWidget(self.btn_retry)
        controls.addStretch()

        self.lbl_footer_note = QLabel("原文件只读不改 · 输出保存在 Output / Vocals")
        self.lbl_footer_note.setObjectName("CaptionLabel")
        controls.addWidget(self.lbl_footer_note)
        footer_col.addLayout(controls)

        root.addWidget(footer)

    # ------------------------------------------------------------------
    # Filtering & Search (Active queue only; published songs live in History)
    # ------------------------------------------------------------------

    def _active_song_ids(self) -> list[str]:
        return [
            sid
            for sid in self._song_order
            if self._songs[sid].draft_status != SongDraftStatus.PUBLISHED
        ]

    def _review_song_ids(self) -> list[str]:
        return [sid for sid in self._song_order if song_needs_review(self._songs[sid])]

    def _history_songs(self) -> list[SongSummary]:
        # A new draft or failed rerun does not remove the last published revision.
        return [
            song for song in self._songs.values()
            if song.published_revision is not None or song.draft_status == SongDraftStatus.PUBLISHED
        ]

    def _on_filter_card_clicked(self, key: str) -> None:
        if key == "history":
            self.open_history()
            return
        if key != "all" and self._active_filter == key:
            self._active_filter = "all"
        else:
            self._active_filter = key
        self._sync_kpi_active_state()
        self._refresh_table()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip().casefold()
        self._refresh_table()

    def _reset_filters(self) -> None:
        self._active_filter = "all"
        self._search_query = ""
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self._sync_kpi_active_state()
        self._refresh_table()

    def _sync_kpi_active_state(self) -> None:
        for key, card in self._kpi_cards.items():
            card.set_active(key != "history" and key == self._active_filter)

    def _matches_filter(self, song: SongSummary) -> bool:
        if self._active_filter == "review":
            if not song_needs_review(song):
                return False
        elif self._active_filter == "failed":
            if song.draft_status != SongDraftStatus.FAILED:
                return False
        else:
            if song.draft_status == SongDraftStatus.PUBLISHED:
                return False

        if self._search_query:
            haystack = f"{song.display_name} {song.artist} {song.title}".casefold()
            if self._search_query not in haystack:
                return False
        return True

    def _refresh_queue_view(self) -> None:
        active_total = len(self._active_song_ids())
        review_total = len(self._review_song_ids())
        history_total = len(self._history_songs())
        shown = len(self._visible_song_ids)
        filtering = self._active_filter != "all" or bool(self._search_query)
        pool_total = review_total if self._active_filter == "review" else active_total

        if shown > 0:
            self.btn_clear_filter.setVisible(filtering)
            if self._active_filter == "review":
                self.lbl_filter_summary.setText(
                    f"待校对显示 {shown} / {review_total} 首"
                    if self._search_query
                    else f"待校对共 {shown} 首"
                )
            else:
                summary = (
                    f"显示 {shown} / {active_total} 首"
                    if filtering
                    else f"队列共 {active_total} 首"
                )
                self.lbl_filter_summary.setText(summary)
            self._queue_stack.setCurrentIndex(1)
        elif filtering and (active_total > 0 or review_total > 0):
            self.btn_clear_filter.setVisible(True)
            self.lbl_filter_summary.setText(f"显示 0 / {pool_total} 首")
            self._queue_stack.setCurrentIndex(2)
        else:
            self.btn_clear_filter.setVisible(False)
            self.lbl_filter_summary.setText("")
            if history_total > 0:
                self.lbl_empty_title.setText("当前队列已全部处理完成")
                if review_total > 0:
                    self.lbl_empty_desc.setText(
                        f"已发布 {history_total} 首歌曲（其中 {review_total} 首仍待校对），"
                        "可点击上方「待校对」卡片进入校对，或继续拖入新歌曲。"
                    )
                else:
                    self.lbl_empty_desc.setText(
                        f"已发布 {history_total} 首歌曲并收纳到历史记录，可继续拖入新歌曲。"
                    )
                self.btn_empty_history.setText(f"查看历史记录 ({history_total})")
                self.btn_empty_history.setVisible(True)
            else:
                self.lbl_empty_title.setText("把原唱歌曲拖到这里")
                self.lbl_empty_desc.setText(
                    "支持 MP3、FLAC、WAV、M4A 等常见音频格式，也可以把歌曲直接放进 Input 目录。"
                )
                self.btn_empty_history.setVisible(False)
            self._queue_stack.setCurrentIndex(0)

    # ------------------------------------------------------------------
    # Drag & Drop external files / folders (with visual highlight)
    # ------------------------------------------------------------------

    def _set_drag_active(self, active: bool) -> None:
        for widget in (self._queue_container, self._empty_zone):
            widget.setProperty("dragActive", active)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            self._set_drag_active(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # noqa: N802
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._set_drag_active(False)
        paths: list[str] = []
        skipped = 0
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            local_path = Path(url.toLocalFile())
            if self._workspace.is_excluded_input_path(local_path):
                skipped += 1
                continue
            paths.append(str(local_path))

        if paths:
            self._emit(ScanInputsCommand(request_id=self._next_request_id(), paths=paths))
            self.lbl_status.setText(f"已添加 {len(paths)} 个文件或目录，正在扫描...")
        elif skipped:
            self.lbl_status.setText("已跳过软件内部输出与缓存目录。")

    def _pick_external_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "选择原唱音频文件",
            "",
            "音频文件 (*.mp3 *.flac *.wav *.m4a *.ogg *.aac *.opus *.webm);;所有文件 (*.*)",
        )
        if not files:
            return
        safe_paths = [
            p for p in files if not self._workspace.is_excluded_input_path(Path(p))
        ]
        if safe_paths:
            self._emit(ScanInputsCommand(request_id=self._next_request_id(), paths=safe_paths))
            self.lbl_status.setText(f"已添加 {len(safe_paths)} 首歌曲，正在读取曲目信息...")

    # ------------------------------------------------------------------
    # Model readiness onboarding
    # ------------------------------------------------------------------

    def _missing_required_models(self) -> list[ModelStatusItem]:
        required = {self._settings.separation_profile.model_id, ModelId.SWIFT}
        return [
            m
            for m in self._models
            if m.model_id in required and not (m.installed and m.verified_sha256)
        ]

    def _refresh_model_banner(self) -> None:
        missing = self._missing_required_models()
        if not missing:
            self.model_banner.setVisible(False)
            return
        names = "、".join(model_short_name(m.model_id) for m in missing)
        total_mb = sum(m.size_bytes for m in missing) / (1024 * 1024)
        self.lbl_model_banner.setText(
            f"开始处理前需先下载 {names}（共约 {total_mb:.0f} MiB），也可以导入离线文件。"
        )
        self.model_banner.setVisible(True)

    def _prepare_missing_models(self) -> None:
        missing = self._missing_required_models()
        if not missing:
            return
        proxy = self._settings.proxy_url.strip() or None
        source = "proxy" if proxy else "auto"
        for item in missing:
            self._emit(
                DownloadModelCommand(
                    request_id=self._next_request_id(),
                    model_id=item.model_id,
                    source=source,
                    proxy_url=proxy,
                )
            )
        self.lbl_status.setText(f"正在下载 {len(missing)} 个所需模型...")

    # ------------------------------------------------------------------
    # Worker event projection (read-only UI state updates)
    # ------------------------------------------------------------------

    def _set_progress(self, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        self.progress_bar.setValue(clamped)
        self.lbl_progress_pct.setText(f"{clamped}%")

    def apply_event(self, event: WorkerEvent) -> None:
        if isinstance(event, SnapshotEvent):
            self._progress_song_id = None
            self.lbl_model_progress.hide()
            self._songs = {song.song_id: song for song in event.songs}
            self._song_order = [song.song_id for song in event.songs]
            self._batches = event.batches
            self._models = event.models
            self._gpus = event.gpus
            self._batch_warnings = event.batch_warnings
            if event.settings is not None:
                self._settings = event.settings
            self._is_running = event.active_task_id is not None
            if not self._is_running:
                self._is_paused = False
                self._sync_pause_button()
            self._set_progress(event.overall_progress_pct)
            self.batch_warning_banner.set_warnings(self._batch_warnings)
            self._refresh_table()
            self._refresh_kpis()
            self._refresh_batches()
            self._refresh_model_banner()
            self._sync_control_states()
            self._sync_idle_status()
            self._sync_history_dialog()
            if self._active_settings_dialog is not None:
                self._active_settings_dialog.update_models(self._models)
        elif isinstance(event, SongUpdatedEvent):
            if self._progress_song_id == event.song.song_id:
                self._progress_song_id = None
            self._update_song(event.song)
            self._refresh_kpis()
            self._sync_control_states()
            self._sync_idle_status()
            self._sync_history_dialog()
        elif isinstance(event, ModelProgressEvent):
            if self._songs or self._is_running:
                self.lbl_model_progress.setText(event.message_zh)
                self.lbl_model_progress.show()
            else:
                # Before any songs are queued the footer is free for initial setup.
                self.lbl_status.setText(event.message_zh)
                self._set_progress(event.progress_pct)
            if self._active_settings_dialog is not None:
                self._active_settings_dialog.apply_model_progress(event)
        elif isinstance(event, TaskProgressEvent):
            self.lbl_model_progress.hide()
            self.lbl_status.setText(event.message_zh)
            self._is_running = True
            if event.song_id in self._songs:
                old = self._songs[event.song_id]
                started = self._progress_song_id != event.song_id
                self._progress_song_id = event.song_id
                self._songs[event.song_id] = replace(
                    old,
                    progress_pct=event.progress_pct,
                    status_message_zh=event.message_zh,
                )
                active_ids = self._active_song_ids()
                if active_ids:
                    total = sum(self._songs[sid].progress_pct for sid in active_ids)
                    self._set_progress(total // len(active_ids))
                else:
                    self._set_progress(event.progress_pct)
                if event.song_id in self._visible_song_ids:
                    row = self._visible_song_ids.index(event.song_id)
                    self._render_row(row, event.song_id, actions=started)
            self._sync_control_states()
        elif isinstance(event, ReviewDetailEvent):
            if (
                self._active_review_dialog is not None
                and self._active_review_dialog.song_id == event.song_id
            ):
                self._active_review_dialog.apply_review_detail(event)
        elif isinstance(event, AuditionReadyEvent):
            if self._active_review_dialog is not None:
                self._active_review_dialog.apply_result(event)
        elif isinstance(event, ReviewSavedEvent):
            if (
                self._active_review_dialog is not None
                and self._active_review_dialog.song_id == event.song_id
            ):
                self._active_review_dialog.apply_result(event)
        elif isinstance(event, BatchUpdatedEvent):
            self._batches = event.batches
            self._refresh_batches()
            self._sync_history_dialog()
        elif isinstance(event, DiagnosticsExportedEvent):
            self.lbl_status.setText(f"{event.message_zh}：{event.file_path}")
        elif isinstance(event, LogEvent):
            self.lbl_status.setText(event.message_zh)
        elif isinstance(event, ErrorEvent):
            hint = f"（{event.action_hint_zh}）" if event.action_hint_zh else ""
            self.lbl_status.setText(f"出错：{event.message_zh}{hint}")
            if self._active_review_dialog is not None:
                self._active_review_dialog.apply_result(event)
        elif isinstance(event, ModelStatusEvent):
            self.lbl_model_progress.hide()
            self._models = event.models
            self._refresh_model_banner()
            if self._active_settings_dialog is not None:
                self._active_settings_dialog.update_models(self._models)

    def _sync_idle_status(self) -> None:
        if not self._songs:
            self.lbl_status.setText("将歌曲拖到上方区域或放入 Input 目录后，点击「开始处理」。")
            return
        if self._is_running:
            active = next(
                (
                    s
                    for s in self._songs.values()
                    if s.draft_status in (SongDraftStatus.PROCESSING, SongDraftStatus.PUBLISHING)
                ),
                None,
            )
            if active is not None:
                stage_msg = active.status_message_zh or "正在处理"
                self.lbl_status.setText(f"正在处理：{active.display_name} · {stage_msg}")
            else:
                self.lbl_status.setText("正在处理队列...")
            return
        active_count = len(self._active_song_ids())
        done = len(self._history_songs())
        review = len(self._review_song_ids())
        failed = sum(1 for s in self._songs.values() if s.draft_status == SongDraftStatus.FAILED)
        if active_count == 0 and done > 0:
            if review:
                self.lbl_status.setText(
                    f"当前队列已清空，已发布 {done} 首"
                    f"（其中 {review} 首仍待校对，点「待校对」卡片查看）。"
                )
            else:
                self.lbl_status.setText(
                    f"当前队列已清空，已发布 {done} 首（可在「历史记录」查看）。"
                )
            return
        parts = [f"当前队列 {active_count} 首"]
        if review:
            parts.append(f"待校对 {review} 首")
        if failed:
            parts.append(f"失败 {failed} 首")
        if done:
            parts.append(f"历史已发布 {done} 首")
        self.lbl_status.setText(" · ".join(parts))

    def _sync_pause_button(self) -> None:
        if self._is_paused:
            self.btn_pause.setText("继续")
            self.btn_pause.setIcon(svg_icon("play", "#E2E8F0", 14))
        else:
            self.btn_pause.setText("暂停")
            self.btn_pause.setIcon(svg_icon("pause", "#E2E8F0", 14))

    def _sync_control_states(self) -> None:
        failed_count = sum(
            1 for s in self._songs.values() if s.draft_status == SongDraftStatus.FAILED
        )
        self.btn_start.setEnabled(not self._is_running)
        self.btn_pause.setEnabled(self._is_running)
        self.btn_stop.setEnabled(self._is_running)
        self.btn_retry.setEnabled(not self._is_running and failed_count > 0)

    def _refresh_kpis(self) -> None:
        songs = list(self._songs.values())
        done = len(self._history_songs())
        queue = len(self._active_song_ids())
        review = sum(1 for s in songs if song_needs_review(s))
        failed = sum(1 for s in songs if s.draft_status == SongDraftStatus.FAILED)

        self.lbl_kpi_queue.setText(str(queue))
        self.lbl_kpi_review.setText(str(review))
        self.lbl_kpi_failed.setText(str(failed))
        self.lbl_kpi_done.setText(str(done))
        self.btn_history.setText(f"历史记录 ({done})" if done else "历史记录")

    def _refresh_table(self) -> None:
        self._visible_song_ids = [
            sid for sid in self._song_order if self._matches_filter(self._songs[sid])
        ]
        self.table.setRowCount(len(self._visible_song_ids))
        for row, song_id in enumerate(self._visible_song_ids):
            self._render_row(row, song_id)

        self._refresh_queue_view()

    def _render_row(self, row: int, song_id: str, *, actions: bool = True) -> None:
        song = self._songs[song_id]
        processing = song_id == self._progress_song_id
        if processing:
            song = replace(song, draft_status=SongDraftStatus.PROCESSING, hard_errors=())
        render_song_row(self.table, row, song)
        if actions:
            widget = QWidget() if processing else self._build_action_cell(song)
            self.table.setCellWidget(row, 5, widget)

    def _update_song(self, song: SongSummary) -> None:
        """Apply one Worker update without replacing unrelated rows or their controls."""
        sid = song.song_id
        previous = self._songs.get(sid)
        if previous is None:
            self._song_order.append(sid)
        self._songs[sid] = song
        visible = self._matches_filter(song)
        if sid in self._visible_song_ids:
            row = self._visible_song_ids.index(sid)
            if visible:
                self._render_row(row, sid)
            else:
                self._visible_song_ids.pop(row)
                self.table.removeRow(row)
        elif visible:
            row = len(self._visible_song_ids)
            if previous is not None:
                # A changed title or status can bring a filtered song back into view.
                earlier = self._song_order[:self._song_order.index(sid)]
                row = sum(self._matches_filter(self._songs[key]) for key in earlier)
            self._visible_song_ids.insert(row, sid)
            self.table.insertRow(row)
            self._render_row(row, sid)
        self._refresh_queue_view()

    def _on_table_double_clicked(self, row: int, _column: int) -> None:
        if not (0 <= row < len(self._visible_song_ids)):
            return
        song = self._songs[self._visible_song_ids[row]]
        if song.song_id == self._progress_song_id:
            return
        if song_needs_review(song):
            self.open_review(song.song_id)
        elif song.hard_errors:
            QMessageBox.warning(self, "无法发布这首歌", "\n".join(song.hard_errors))

    def _build_action_cell(self, song: SongSummary) -> QWidget:
        wrapper = QWidget()
        wrapper.setStyleSheet("background: transparent;")
        hbox = QHBoxLayout(wrapper)
        hbox.setContentsMargins(6, 0, 8, 0)
        hbox.setSpacing(6)
        hbox.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if song_needs_review(song):
            btn_review = QPushButton("校对")
            btn_review.setObjectName("TableActionPrimary")
            btn_review.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_review.clicked.connect(lambda _=False, sid=song.song_id: self.open_review(sid))
            hbox.addWidget(btn_review)

            if song_can_force_publish(song):
                btn_force = QPushButton("强制发布")
                btn_force.setObjectName("TableActionBtn")
                btn_force.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_force.clicked.connect(
                    lambda _=False, sid=song.song_id: self._confirm_force_export(sid)
                )
                hbox.addWidget(btn_force)
        elif song.draft_status == SongDraftStatus.FAILED or song.hard_errors:
            errs = song.hard_errors or (
                (song.status_message_zh,) if song.status_message_zh else ()
            )
            if errs:
                btn_err = QPushButton("查看原因")
                btn_err.setObjectName("TableActionBtn")
                btn_err.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_err.clicked.connect(
                    lambda _=False, e=errs: QMessageBox.warning(
                        self, "无法发布这首歌", "\n".join(e)
                    )
                )
                hbox.addWidget(btn_err)

            if song.can_delete_failed_record:
                btn_del = QPushButton("删除")
                btn_del.setObjectName("TableActionDanger")
                btn_del.setToolTip("仅从队列中删除该失败记录，不会删除原始音频文件")
                btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
                btn_del.setEnabled(not self._is_running)
                btn_del.clicked.connect(
                    lambda _=False, s=song: self._confirm_delete_song(s)
                )
                hbox.addWidget(btn_del)

        hbox.addStretch()
        return wrapper

    def _refresh_batches(self) -> None:
        self.batch_frame.set_batches(self._batches)

    # ------------------------------------------------------------------
    # Button actions
    # ------------------------------------------------------------------

    def _trigger_scan_input(self) -> None:
        self._emit(
            ScanInputsCommand(
                request_id=self._next_request_id(),
                paths=[str(self._workspace.input_dir)],
            )
        )
        self.lbl_status.setText("正在重新扫描 Input 目录...")

    def _on_start_clicked(self) -> None:
        self._start_batch()

    def _reprocess_history(self, song_id: str) -> None:
        self._start_batch([song_id])

    def _start_batch(self, song_ids: list[str] | None = None) -> None:
        self._is_paused = False
        self._sync_pause_button()
        self._emit(
            StartBatchCommand(
                request_id=self._next_request_id(),
                song_ids=song_ids,
                separation_profile=self._settings.separation_profile,
                accompaniment_format=self._settings.accompaniment_format,
                release_policy=self._settings.release_policy,
            )
        )

    def _on_pause_clicked(self) -> None:
        if not self._is_paused:
            self._is_paused = True
            self._sync_pause_button()
            self._emit(PauseCommand(request_id=self._next_request_id()))
        else:
            self._is_paused = False
            self._sync_pause_button()
            self._emit(ResumeCommand(request_id=self._next_request_id()))

    def _on_stop_clicked(self) -> None:
        self._emit(CancelCommand(request_id=self._next_request_id()))

    def _on_retry_clicked(self) -> None:
        self._emit(RetryFailedCommand(request_id=self._next_request_id()))

    def create_settings_dialog(self, *, tab_index: int = 0) -> SettingsDialog:
        dlg = SettingsDialog(
            self._settings,
            models=self._models,
            available_gpus=self._gpus,
            on_command=self._emit,
            parent=self,
        )
        if tab_index:
            dlg.select_tab(tab_index)
        return dlg

    def _open_settings(self, *, tab_index: int = 0) -> None:
        dlg = self.create_settings_dialog(tab_index=tab_index)
        self._active_settings_dialog = dlg
        try:
            if dlg.exec() == SettingsDialog.DialogCode.Accepted:
                self._settings = dlg.to_state()
                self._refresh_model_banner()
                self._emit(
                    UpdateSettingsCommand(
                        request_id=self._next_request_id(),
                        settings=self._settings,
                    )
                )
                self.lbl_status.setText("设置已保存，将在下一次处理生效。")
        finally:
            if self._active_settings_dialog is dlg:
                self._active_settings_dialog = None

    def create_review_dialog(self, song_id: str) -> ReviewDialog | None:
        song = self._songs.get(song_id)
        if song is None:
            return None
        dlg = ReviewDialog(
            song,
            review_dir=str(self._workspace.review_dir / song.song_id),
            on_command=self._emit,
            on_open_folder=self._open_path,
            parent=self,
        )
        self._active_review_dialog = dlg
        req_id = self._next_request_id()
        dlg.expect_detail(req_id)
        sent = self._emit(GetReviewDetailCommand(request_id=req_id, song_id=song_id))
        if sent is False:
            dlg.apply_result(
                ErrorEvent(
                    code="WORKER_NOT_RUNNING",
                    message_zh="后台服务尚未就绪，未能读取校对详情。",
                    recoverable=True,
                    request_id=req_id,
                )
            )
        return dlg

    def open_review(self, song_id: str) -> None:
        dlg = self.create_review_dialog(song_id)
        if dlg is None:
            return
        try:
            dlg.exec()
        finally:
            if self._active_review_dialog is dlg:
                self._active_review_dialog = None

    def _confirm_delete_song(self, song: SongSummary) -> None:
        reply = QMessageBox.question(
            self,
            "删除失败记录？",
            f"确定从队列中删除《{song.display_name}》的失败记录吗？\n\n"
            "仅清除 SongForge 的失败记录与临时缓存，不会删除原始音频文件。\n"
            "若该文件仍在 Input 目录中，下次扫描时会重新加入队列。",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._emit(
                DeleteSongCommand(
                    request_id=self._next_request_id(),
                    song_id=song.song_id,
                )
            )
            self.lbl_status.setText(f"正在删除失败记录：{song.display_name}...")

    def _confirm_force_export(self, song_id: str) -> None:
        reply = QMessageBox.question(
            self,
            "强制发布这首歌？",
            "这首歌还有待校对的内容。\n\n"
            "如果现在强制发布并导入到练唱软件，之后再修改歌词或旋律参考时，"
            "部分软件会按原唱识别为同一首歌，需要在软件里手动替换对应文件。\n\n"
            "确定仍要现在发布到 Output 吗？",
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._emit(ForceExportCommand(request_id=self._next_request_id(), song_id=song_id))

    def _open_path(self, target: Path) -> bool:
        if not target.is_dir():
            msg = f"目录尚未生成或不存在：{target}"
            self.lbl_status.setText(msg)
            if self._active_history_dialog is not None:
                self._active_history_dialog.set_notice(msg)
            return False
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        return True

    def _copy_text(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
            self.lbl_status.setText(f"已复制路径：{text}")

    def _sync_history_dialog(self) -> None:
        if self._active_history_dialog is not None:
            self._active_history_dialog.update_data(
                self._history_songs(),
                self._batches,
                batch_warnings=self._batch_warnings,
            )

    def create_history_dialog(self) -> HistoryDialog:
        dlg = HistoryDialog(
            self._workspace,
            songs=self._history_songs(),
            batches=self._batches,
            batch_warnings=self._batch_warnings,
            on_open_folder=self._open_path,
            on_edit_song=self.open_review,
            on_reprocess=self._reprocess_history,
            on_status=self.lbl_status.setText,
            parent=self,
        )
        self._active_history_dialog = dlg
        return dlg

    def open_history(self) -> None:
        dlg = self.create_history_dialog()
        try:
            dlg.exec()
        finally:
            if self._active_history_dialog is dlg:
                self._active_history_dialog = None

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self._on_close is not None:
            self._on_close()
        super().closeEvent(event)
