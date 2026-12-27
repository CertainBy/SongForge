"""Dedicated Dark Studio History modal for published songs and batch access."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from songforge.domain.models import BatchSummary, SongSummary
from songforge.domain.workspace import PortableWorkspace
from songforge.ui.components import (
    LYRICS_SOURCE_LABELS_ZH,
    PILL_STYLE_ROLE,
    PILL_SUCCESS,
    PILL_WARNING,
    SUBTITLE_ROLE,
    TONE_ROLE,
    BatchBar,
    BatchWarningBanner,
    format_review_summary,
    format_song_tooltip,
    paint_row_background,
    paint_semantic_pill,
    paint_two_line_song_cell,
    song_needs_review,
)
from songforge.ui.icons import svg_icon, svg_pixmap
from songforge.ui.theme import TOKENS, ChevronComboBox, apply_dark_titlebar, build_stylesheet


class _HistoryTableDelegate(QStyledItemDelegate):
    """Paints two-line song rows and semantic batch/review pills inside HistoryDialog."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        paint_row_background(painter, option)

        col = index.column()
        if col == 0:
            paint_two_line_song_cell(
                painter,
                option,
                str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                str(index.data(SUBTITLE_ROLE) or ""),
                str(index.data(TONE_ROLE) or "muted"),
                title_point_size=9.6,
            )
        elif col == 1:
            style = index.data(PILL_STYLE_ROLE)
            fg, bg, bd = style if isinstance(style, tuple) and len(style) == 3 else PILL_SUCCESS
            paint_semantic_pill(
                painter,
                option.rect,
                option.font,
                str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                fg,
                bg,
                bd,
            )
        painter.restore()


class HistoryDialog(QDialog):
    """Modal archive showing published songs, batch folders, and review/edit actions."""

    def __init__(
        self,
        workspace: PortableWorkspace,
        *,
        songs: Sequence[SongSummary] = (),
        batches: Sequence[BatchSummary] = (),
        batch_warnings: Sequence[str] = (),
        on_open_folder: Callable[[Path], object] | None = None,
        on_edit_song: Callable[[str], None] | None = None,
        on_reprocess: Callable[[str], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._songs: list[SongSummary] = list(songs)
        self._batches: list[BatchSummary] = list(batches)
        self._batch_warnings: tuple[str, ...] = tuple(batch_warnings)
        self._visible_songs: list[SongSummary] = []
        self._on_open_folder = on_open_folder
        self._on_edit_song = on_edit_song
        self._on_reprocess = on_reprocess
        self._on_status = on_status
        self._search_query = ""
        self._selected_batch = ""

        self.setWindowTitle("历史记录 · SongForge")
        self.setWindowIcon(svg_icon("brand", size=24))
        self.setMinimumSize(900, 580)
        self.resize(980, 630)
        self.setStyleSheet(build_stylesheet())
        self._build_ui()
        self.update_data(self._songs, self._batches, batch_warnings=self._batch_warnings)
        apply_dark_titlebar(self)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        header = QFrame()
        header.setObjectName("DialogHeader")
        h_row = QHBoxLayout(header)
        h_row.setContentsMargins(20, 14, 20, 14)
        h_row.setSpacing(10)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(svg_pixmap("history", TOKENS.success_text, 20))
        title = QLabel("历史记录")
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("MutedLabel")

        h_row.addWidget(icon_lbl)
        h_row.addWidget(title)
        h_row.addSpacing(4)
        h_row.addWidget(self.lbl_count, stretch=1)
        root.addWidget(header)

        # Body
        body = QWidget()
        body_col = QVBoxLayout(body)
        body_col.setContentsMargins(20, 16, 20, 14)
        body_col.setSpacing(12)

        # Persistent batch warnings (if any)
        self.batch_warning_banner = BatchWarningBanner(self)
        body_col.addWidget(self.batch_warning_banner)

        # Shared batch quick-access bar
        self.batch_frame = BatchBar(
            on_open_folder=self._open_folder,
            on_copy_path=self._copy_path,
            parent=self,
        )
        self.lbl_batch_hint = self.batch_frame.lbl_batch_hint
        self.batch_buttons_row = self.batch_frame.batch_buttons_row
        body_col.addWidget(self.batch_frame)

        # Filter bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索歌名或歌手...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.addAction(
            svg_icon("search", TOKENS.text_muted, 14), QLineEdit.ActionPosition.LeadingPosition
        )
        self.search_input.setMinimumWidth(260)
        self.search_input.setMaximumWidth(340)
        self.search_input.textChanged.connect(self._on_search_changed)

        self.combo_batch = ChevronComboBox()
        self.combo_batch.setMinimumWidth(160)
        self.combo_batch.currentIndexChanged.connect(self._on_batch_filter_changed)

        self.lbl_filter_info = QLabel("")
        self.lbl_filter_info.setObjectName("MutedLabel")

        filter_row.addWidget(self.search_input)
        filter_row.addWidget(self.combo_batch)
        filter_row.addWidget(self.lbl_filter_info, stretch=1)
        body_col.addLayout(filter_row)

        # History table / empty stack
        container = QFrame()
        container.setObjectName("QueueContainer")
        c_col = QVBoxLayout(container)
        c_col.setContentsMargins(0, 0, 0, 0)
        self._stack = QStackedWidget()

        # Page 0: Empty state
        empty_page = QWidget()
        ep_col = QVBoxLayout(empty_page)
        ep_col.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ep_col.setSpacing(8)
        ep_icon = QLabel()
        ep_icon.setPixmap(svg_pixmap("history", TOKENS.text_muted, 28))
        self.lbl_empty = QLabel("还没有已发布的歌曲")
        self.lbl_empty.setStyleSheet("font-size: 14px; font-weight: 600;")
        self.lbl_empty_sub = QLabel("处理并确认发布后，歌曲会自动收纳到这里。")
        self.lbl_empty_sub.setObjectName("MutedLabel")
        ep_col.addWidget(ep_icon, alignment=Qt.AlignmentFlag.AlignCenter)
        ep_col.addWidget(self.lbl_empty, alignment=Qt.AlignmentFlag.AlignCenter)
        ep_col.addWidget(self.lbl_empty_sub, alignment=Qt.AlignmentFlag.AlignCenter)

        # Page 1: History table
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["歌曲", "发布批次", "操作"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(56)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setMouseTracking(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setItemDelegate(_HistoryTableDelegate(self.table))
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)

        hv = self.table.horizontalHeader()
        hv.setHighlightSections(False)
        hv.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hv.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hv.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hv.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 184)
        self.table.setColumnWidth(2, 290)

        self._stack.addWidget(empty_page)
        self._stack.addWidget(self.table)
        c_col.addWidget(self._stack)
        body_col.addWidget(container, stretch=1)
        root.addWidget(body, stretch=1)

        # Footer
        footer = QFrame()
        footer.setObjectName("FooterBar")
        f_row = QHBoxLayout(footer)
        f_row.setContentsMargins(20, 12, 20, 12)
        f_row.setSpacing(10)

        btn_output = QPushButton("打开输出目录")
        btn_output.setIcon(svg_icon("folder_open", TOKENS.text_secondary, 14))
        btn_output.setIconSize(QSize(14, 14))
        btn_output.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_output.clicked.connect(lambda: self._open_folder(self._workspace.output_dir))

        btn_vocals = QPushButton("打开纯人声目录")
        btn_vocals.setIcon(svg_icon("mic", TOKENS.text_secondary, 14))
        btn_vocals.setIconSize(QSize(14, 14))
        btn_vocals.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_vocals.clicked.connect(lambda: self._open_folder(self._workspace.vocals_dir))

        self.lbl_notice = QLabel("")
        self.lbl_notice.setObjectName("MutedLabel")
        self.lbl_notice.setWordWrap(True)

        btn_close = QPushButton("关闭")
        btn_close.setObjectName("PrimaryBtn")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)

        f_row.addWidget(btn_output)
        f_row.addWidget(btn_vocals)
        f_row.addWidget(self.lbl_notice, stretch=1)
        f_row.addWidget(btn_close)
        root.addWidget(footer)

    def set_notice(self, message: str) -> None:
        self.lbl_notice.setText(message)

    def update_data(
        self,
        songs: Sequence[SongSummary],
        batches: Sequence[BatchSummary],
        *,
        batch_warnings: Sequence[str] | None = None,
    ) -> None:
        """Refresh archived songs and batches without disrupting current search/filter."""
        self._songs = list(songs)
        self._batches = list(batches)
        if batch_warnings is not None:
            self._batch_warnings = tuple(batch_warnings)
            self.batch_warning_banner.set_warnings(self._batch_warnings)

        pending_review = sum(1 for s in self._songs if song_needs_review(s))
        if pending_review:
            self.lbl_count.setText(
                f"共 {len(self._songs)} 首已发布 · 其中 {pending_review} 首待校对"
            )
        else:
            self.lbl_count.setText(f"共 {len(self._songs)} 首已发布")

        self.batch_frame.set_batches(self._batches)
        self._refresh_batch_combo()
        self._refresh_table()

    def _refresh_batch_combo(self) -> None:
        current = self._selected_batch
        self.combo_batch.blockSignals(True)
        self.combo_batch.clear()
        self.combo_batch.addItem("全部批次", "")
        counts: dict[str, int] = {}
        for song in self._songs:
            bid = song.published_batch_id or ""
            if bid:
                counts[bid] = counts.get(bid, 0) + 1
        for bid in sorted(counts):
            self.combo_batch.addItem(f"批次 {bid}（{counts[bid]} 首）", bid)
        idx = self.combo_batch.findData(current)
        if idx >= 0:
            self.combo_batch.setCurrentIndex(idx)
        else:
            self._selected_batch = ""
            self.combo_batch.setCurrentIndex(0)
        self.combo_batch.blockSignals(False)

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip().casefold()
        self._refresh_table()

    def _on_batch_filter_changed(self) -> None:
        self._selected_batch = str(self.combo_batch.currentData() or "")
        self._refresh_table()

    def _song_subtitle(self, song: SongSummary) -> tuple[str, str]:
        if song.hard_errors:
            return "重跑失败，保留上次发布版本", "warning"
        if song.review_flags:
            reason = format_review_summary(song.review_flags)
            extra = " · 有校对草稿" if song.manual_draft else ""
            return f"待校对：{reason}{extra}", "warning"
        if song.manual_draft:
            return "待校对：存在已保存的校对草稿，确认后可重新发布", "warning"

        parts: list[str] = []
        src_label = LYRICS_SOURCE_LABELS_ZH.get(song.lyrics_source)
        if src_label:
            parts.append(src_label)
        if song.pitch_state == "omitted":
            parts.append("无旋律参考")
        elif song.pitch_state == "done":
            parts.append("含旋律参考")
        if song.manual_lyrics_locked or song.manual_pitch_locked:
            parts.append("已人工确认")
        return (" · ".join(parts) or "已发布"), "muted"

    def _batch_pill(self, song: SongSummary) -> tuple[str, tuple[str, str, str]]:
        base = song.published_batch_id or "已发布"
        needs_review = song_needs_review(song)
        if needs_review and song.forced_publish:
            return f"{base} · 强制发布 · 待校对", PILL_WARNING
        if needs_review:
            return f"{base} · 待校对", PILL_WARNING
        if song.forced_publish:
            return f"{base} · 强制发布", PILL_WARNING
        return base, PILL_SUCCESS

    def _refresh_table(self) -> None:
        filtered: list[SongSummary] = []
        for song in reversed(self._songs):
            if self._selected_batch and (song.published_batch_id or "") != self._selected_batch:
                continue
            if self._search_query:
                haystack = f"{song.display_name} {song.artist} {song.title}".casefold()
                if self._search_query not in haystack:
                    continue
            filtered.append(song)

        self._visible_songs = filtered
        self.table.setRowCount(len(filtered))
        for row, song in enumerate(filtered):
            tooltip = format_song_tooltip(song)
            subtitle, tone = self._song_subtitle(song)
            name_item = QTableWidgetItem(song.display_name)
            name_item.setData(SUBTITLE_ROLE, subtitle)
            name_item.setData(TONE_ROLE, tone)
            name_item.setToolTip(tooltip)
            self.table.setItem(row, 0, name_item)

            batch_label, pill_style = self._batch_pill(song)
            batch_item = QTableWidgetItem(batch_label)
            batch_item.setData(PILL_STYLE_ROLE, pill_style)
            batch_item.setToolTip(tooltip)
            self.table.setItem(row, 1, batch_item)

            self.table.setCellWidget(row, 2, self._build_action_cell(song))
            self.table.setRowHeight(row, 56)

        total = len(self._songs)
        if total == 0:
            self.lbl_empty.setText("还没有已发布的歌曲")
            self.lbl_empty_sub.setText("处理并确认发布后，歌曲会自动收纳到这里。")
            self.lbl_filter_info.setText("")
            self._stack.setCurrentIndex(0)
        elif not filtered:
            self.lbl_empty.setText("没有符合筛选条件的记录")
            self.lbl_empty_sub.setText("可以清空搜索关键词或切换到「全部批次」。")
            self.lbl_filter_info.setText(f"显示 0 / {total} 首")
            self._stack.setCurrentIndex(0)
        else:
            self.lbl_filter_info.setText(
                f"显示 {len(filtered)} / {total} 首"
                if (self._search_query or self._selected_batch)
                else ""
            )
            self._stack.setCurrentIndex(1)

    def _build_action_cell(self, song: SongSummary) -> QWidget:
        wrapper = QWidget()
        wrapper.setStyleSheet("background: transparent;")
        hbox = QHBoxLayout(wrapper)
        hbox.setContentsMargins(6, 0, 8, 0)
        hbox.setSpacing(6)
        hbox.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        needs_review = song_needs_review(song)
        btn_dir = QPushButton("打开目录")
        btn_dir.setObjectName("TableActionBtn" if needs_review else "TableActionPrimary")
        btn_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dir.clicked.connect(lambda _=False, s=song: self._open_song_folder(s))

        btn_edit = QPushButton("校对" if needs_review else "校对/调整")
        btn_edit.setObjectName("TableActionPrimary" if needs_review else "TableActionBtn")
        btn_edit.setToolTip("试听纯人声、伴奏、原唱，校对歌词与旋律参考并重新发布")
        btn_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_edit.clicked.connect(lambda _=False, sid=song.song_id: self._edit_song(sid))

        if needs_review:
            hbox.addWidget(btn_edit)
            hbox.addWidget(btn_dir)
        else:
            hbox.addWidget(btn_dir)
            hbox.addWidget(btn_edit)
        if self._on_reprocess and not song.manual_draft:
            rerun = QPushButton("重新处理")
            rerun.setObjectName("TableActionBtn")
            rerun.setToolTip("按当前设置单独重新处理这首歌，保留人工校对内容")
            rerun.clicked.connect(lambda _=False, s=song: self._reprocess(s))
            hbox.addWidget(rerun)
        hbox.addStretch()
        return wrapper

    def _reprocess(self, song: SongSummary) -> None:
        from PySide6.QtWidgets import QMessageBox

        if not Path(song.source_path).is_file():
            self.set_notice("找不到原始音频，请先恢复文件或重新扫描")
            return
        if self._on_reprocess and QMessageBox.question(
            self, "重新处理这首歌？",
            f"将按当前设置重新检查《{song.display_name}》。如需重新发布，旧版将归档。",
        ) == QMessageBox.StandardButton.Yes:
            self._on_reprocess(song.song_id)
            self.accept()

    def _on_row_double_clicked(self, row: int, _column: int) -> None:
        if 0 <= row < len(self._visible_songs):
            self._open_song_folder(self._visible_songs[row])

    def _open_song_folder(self, song: SongSummary) -> None:
        if not song.published_batch_id:
            self.set_notice("找不到这首歌的发布批次，请刷新扫描")
            return
        target = self._workspace.batch_dir(song.published_batch_id) / song.song_id
        if not target.is_dir():
            self.set_notice(f"歌曲目录不存在：{target}")
            return
        self._open_folder(target)

    def _open_folder(self, target: Path) -> None:
        if self._on_open_folder:
            self._on_open_folder(target)

    def _edit_song(self, song_id: str) -> None:
        if self._on_edit_song:
            self._on_edit_song(song_id)

    def _copy_path(self, text: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
            msg = f"已复制路径：{text}"
            self.lbl_notice.setText(msg)
            if self._on_status:
                self._on_status(msg)
