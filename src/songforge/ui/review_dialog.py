"""Split-pane Studio Review Desk for confirming or editing a staged song."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from songforge.domain.models import PitchSource, ReviewFlag, SongSummary
from songforge.domain.protocol import (
    AuditionReadyEvent,
    CloseAuditionCommand,
    ErrorEvent,
    PrepareAuditionCommand,
    ResearchLyricsCommand,
    ReviewDetailEvent,
    ReviewSavedEvent,
    SaveReviewCommand,
    WorkerCommand,
)
from songforge.ui.audio_player import LocalAudioPlayer, format_ms
from songforge.ui.components import REVIEW_FLAG_LABELS_ZH
from songforge.ui.icons import svg_icon, svg_pixmap
from songforge.ui.theme import TOKENS, apply_dark_titlebar, build_stylesheet

_LRC_TS_RE = re.compile(r"\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]")


_DRAFT_HINT = "保存草稿后，需单曲确认或强制发布。"


class ReviewDialog(QDialog):
    """Split-pane review modal for auditioning, checking lyrics, and confirming export."""

    def __init__(
        self,
        song: SongSummary,
        *,
        initial_lyrics: str = "",
        pitch_summary_zh: str = "",
        vocals_path: str | None = None,
        accompaniment_path: str | None = None,
        original_path: str | None = None,
        review_dir: str | None = None,
        on_command: Callable[[WorkerCommand], bool | None] | None = None,
        on_open_folder: Callable[[Path], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._song = song
        self._on_command = on_command
        self._on_open_folder = on_open_folder
        self._vocals_path = Path(vocals_path) if vocals_path else None
        self._accompaniment_path = Path(accompaniment_path) if accompaniment_path else None
        self._original_path = Path(original_path) if original_path else Path(song.source_path)
        self._review_dir = Path(review_dir) if review_dir else None
        self._pending: str | None = None
        self._saving = False
        self._revision: int | None = None
        self._audition: str | None = None
        self._duration_ms = 0
        self._seeking = False
        self._selected_track: str = "vocals"

        self._player = LocalAudioPlayer(self)
        self._player.position_changed.connect(self._on_position_changed)
        self._player.duration_changed.connect(self._on_duration_changed)
        self._player.playing_changed.connect(self._on_playing_changed)
        self._player.playback_error.connect(self._on_playback_error)
        self._player.track_ready.connect(self._on_track_ready)

        self.setWindowTitle(f"校对歌曲 · {song.display_name}")
        self.setWindowIcon(svg_icon("brand", size=24))
        self.setMinimumSize(920, 660)
        self.resize(980, 720)
        self.setStyleSheet(build_stylesheet())
        self._build_ui(initial_lyrics=initial_lyrics, pitch_summary_zh=pitch_summary_zh)
        apply_dark_titlebar(self)

    @property
    def song_id(self) -> str:
        return self._song.song_id

    def _next_request_id(self) -> str:
        return f"review-{uuid4().hex}"

    def _build_ui(self, *, initial_lyrics: str, pitch_summary_zh: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header strip
        header = QFrame()
        header.setObjectName("DialogHeader")
        header_row = QHBoxLayout(header)
        header_row.setContentsMargins(20, 14, 20, 14)
        header_row.setSpacing(12)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(svg_pixmap("music", TOKENS.focus_ring, 20))
        header_row.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(self._song.display_name)
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        source_name = Path(self._song.source_path).name if self._song.source_path else ""
        sub = QLabel(f"源文件：{source_name}" if source_name else "校对后将整理到 Output 发布目录")
        sub.setObjectName("MutedLabel")
        title_col.addWidget(title)
        title_col.addWidget(sub)
        header_row.addLayout(title_col, stretch=1)

        self.btn_open_folder = QPushButton("打开暂存目录")
        self.btn_open_folder.setObjectName("GhostBtn")
        self.btn_open_folder.setIcon(svg_icon("folder_open", TOKENS.text_secondary, 15))
        self.btn_open_folder.setIconSize(QSize(15, 15))
        self.btn_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_folder.clicked.connect(self._open_folder)
        header_row.addWidget(self.btn_open_folder)
        root.addWidget(header)

        # Main split workspace
        body = QWidget()
        body_row = QHBoxLayout(body)
        body_row.setContentsMargins(18, 16, 18, 16)
        body_row.setSpacing(16)

        # Left column (scrollable control & diagnostic stack)
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setFixedWidth(372)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.viewport().setStyleSheet("background-color: transparent;")

        left_inner = QWidget()
        left_inner.setObjectName("ScrollContent")
        left_col = QVBoxLayout(left_inner)
        left_col.setContentsMargins(0, 0, 6, 0)
        left_col.setSpacing(10)

        # 1. Review callout
        callout = QFrame()
        callout.setObjectName("ReviewCallout" if self._song.review_flags else "ReviewCalloutOk")
        callout_col = QVBoxLayout(callout)
        callout_col.setContentsMargins(12, 10, 12, 10)
        callout_col.setSpacing(4)

        callout_head = QHBoxLayout()
        callout_head.setSpacing(8)
        callout_icon = QLabel()
        callout_icon.setPixmap(
            svg_pixmap(
                "alert_circle" if self._song.review_flags else "check_circle",
                TOKENS.warning_text if self._song.review_flags else TOKENS.success_text,
                16,
            )
        )
        callout_color = TOKENS.warning_text if self._song.review_flags else TOKENS.success_text
        callout_title = QLabel("需要校对的项" if self._song.review_flags else "各项检查均已通过")
        callout_title.setStyleSheet(f"font-weight: 600; color: {callout_color};")
        callout_head.addWidget(callout_icon)
        callout_head.addWidget(callout_title, stretch=1)
        callout_col.addLayout(callout_head)

        if self._song.review_flags:
            for flag in self._song.review_flags:
                text = REVIEW_FLAG_LABELS_ZH.get(flag, str(flag))
                lbl = QLabel(f"· {text}")
                lbl.setWordWrap(True)
                lbl.setStyleSheet(f"font-size: 12px; color: {TOKENS.text_primary};")
                callout_col.addWidget(lbl)
        else:
            ok_lbl = QLabel("没有待确认项，你仍可以在这里试听或微调歌词。")
            ok_lbl.setWordWrap(True)
            ok_lbl.setObjectName("MutedLabel")
            callout_col.addWidget(ok_lbl)
        left_col.addWidget(callout)

        # 2. Audio audition studio card
        audition_card = QFrame()
        audition_card.setObjectName("SurfaceCard")
        aud_col = QVBoxLayout(audition_card)
        aud_col.setContentsMargins(12, 10, 12, 10)
        aud_col.setSpacing(8)

        aud_head = QHBoxLayout()
        aud_icon = QLabel()
        aud_icon.setPixmap(svg_pixmap("headphones", TOKENS.success_text, 16))
        aud_title = QLabel("试听校对")
        aud_title.setObjectName("SectionHeading")
        aud_head.addWidget(aud_icon)
        aud_head.addWidget(aud_title, stretch=1)
        aud_col.addLayout(aud_head)

        # Segmented 3-track switcher (Vocals / Accompaniment / Original)
        seg_wrap = QFrame()
        seg_wrap.setObjectName("SegWrap")
        seg_row = QHBoxLayout(seg_wrap)
        seg_row.setContentsMargins(3, 3, 3, 3)
        seg_row.setSpacing(4)
        self._track_group = QButtonGroup(self)
        self._track_group.setExclusive(True)

        self.btn_play_vocals = QPushButton("纯人声")
        self.btn_play_vocals.setObjectName("SegmentBtn")
        self.btn_play_vocals.setCheckable(True)
        self.btn_play_vocals.setChecked(True)
        self.btn_play_vocals.setIcon(svg_icon("mic", "#E2E8F0", 14))
        self.btn_play_vocals.setIconSize(QSize(14, 14))
        self.btn_play_vocals.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_play_accompaniment = QPushButton("伴奏")
        self.btn_play_accompaniment.setObjectName("SegmentBtn")
        self.btn_play_accompaniment.setCheckable(True)
        self.btn_play_accompaniment.setIcon(svg_icon("waveform", "#E2E8F0", 14))
        self.btn_play_accompaniment.setIconSize(QSize(14, 14))
        self.btn_play_accompaniment.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_play_original = QPushButton("原唱")
        self.btn_play_original.setObjectName("SegmentBtn")
        self.btn_play_original.setCheckable(True)
        self.btn_play_original.setIcon(svg_icon("music", "#E2E8F0", 14))
        self.btn_play_original.setIconSize(QSize(14, 14))
        self.btn_play_original.setCursor(Qt.CursorShape.PointingHandCursor)

        self._track_group.addButton(self.btn_play_vocals)
        self._track_group.addButton(self.btn_play_accompaniment)
        self._track_group.addButton(self.btn_play_original)
        self.btn_play_vocals.clicked.connect(self._play_vocals)
        self.btn_play_accompaniment.clicked.connect(self._play_accompaniment)
        self.btn_play_original.clicked.connect(self._play_original)
        seg_row.addWidget(self.btn_play_vocals, stretch=1)
        seg_row.addWidget(self.btn_play_accompaniment, stretch=1)
        seg_row.addWidget(self.btn_play_original, stretch=1)
        aud_col.addWidget(seg_wrap)

        # Transport & seek row
        transport_row = QHBoxLayout()
        transport_row.setSpacing(8)
        self.btn_play_toggle = QPushButton()
        self.btn_play_toggle.setObjectName("PlayBtn")
        self.btn_play_toggle.setFixedSize(34, 34)
        self.btn_play_toggle.setIcon(svg_icon("play", "#FFFFFF", 14))
        self.btn_play_toggle.setIconSize(QSize(14, 14))
        self.btn_play_toggle.setToolTip("播放 / 暂停")
        self.btn_play_toggle.setAccessibleName("播放或暂停当前音轨")
        self.btn_play_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play_toggle.clicked.connect(self._toggle_play_current)

        self.btn_stop_audio = QPushButton()
        self.btn_stop_audio.setObjectName("StopBtn")
        self.btn_stop_audio.setFixedSize(34, 34)
        self.btn_stop_audio.setIcon(svg_icon("stop", TOKENS.text_secondary, 12))
        self.btn_stop_audio.setIconSize(QSize(12, 12))
        self.btn_stop_audio.setToolTip("停止试听")
        self.btn_stop_audio.setAccessibleName("停止试听")
        self.btn_stop_audio.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop_audio.clicked.connect(self._stop_audio)

        self.slider_seek = QSlider(Qt.Orientation.Horizontal)
        self.slider_seek.setRange(0, 0)
        self.slider_seek.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider_seek.sliderReleased.connect(self._on_seek_released)

        self.lbl_time = QLabel("00:00 / 00:00")
        self.lbl_time.setObjectName("MonoLabel")
        self.lbl_time.setMinimumWidth(84)
        self.lbl_time.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        transport_row.addWidget(self.btn_play_toggle)
        transport_row.addWidget(self.btn_stop_audio)
        transport_row.addWidget(self.slider_seek, stretch=1)
        transport_row.addWidget(self.lbl_time)
        aud_col.addLayout(transport_row)

        self.lbl_audio_status = QLabel("点击纯人声、伴奏或原唱可同进度切换试听。")
        self.lbl_audio_status.setObjectName("CaptionLabel")
        self.lbl_audio_status.setWordWrap(True)
        aud_col.addWidget(self.lbl_audio_status)
        left_col.addWidget(audition_card)

        # 3. Track metadata & online lyrics lookup card
        meta_card = QFrame()
        meta_card.setObjectName("SurfaceCard")
        meta_col = QVBoxLayout(meta_card)
        meta_col.setContentsMargins(12, 10, 12, 10)
        meta_col.setSpacing(6)

        meta_title = QLabel("歌曲信息与在线查词")
        meta_title.setObjectName("SectionHeading")
        meta_col.addWidget(meta_title)

        fields_row = QHBoxLayout()
        fields_row.setSpacing(8)
        artist_col = QVBoxLayout()
        artist_col.setSpacing(3)
        lbl_artist = QLabel("歌手")
        lbl_artist.setObjectName("CaptionLabel")
        self.artist_edit = QLineEdit(self._song.artist)
        self.artist_edit.setPlaceholderText("歌手名称")
        artist_col.addWidget(lbl_artist)
        artist_col.addWidget(self.artist_edit)

        title_col_m = QVBoxLayout()
        title_col_m.setSpacing(3)
        lbl_title = QLabel("歌名")
        lbl_title.setObjectName("CaptionLabel")
        self.title_edit = QLineEdit(self._song.title)
        self.title_edit.setPlaceholderText("歌曲名称")
        title_col_m.addWidget(lbl_title)
        title_col_m.addWidget(self.title_edit)

        fields_row.addLayout(artist_col, stretch=1)
        fields_row.addLayout(title_col_m, stretch=1)
        meta_col.addLayout(fields_row)

        lookup_row = QHBoxLayout()
        lookup_row.setSpacing(8)
        self.btn_requery_lrclib = QPushButton("按当前信息查词")
        self.btn_requery_lrclib.setIcon(svg_icon("search", "#E2E8F0", 14))
        self.btn_requery_lrclib.setIconSize(QSize(14, 14))
        self.btn_requery_lrclib.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_requery_lrclib.clicked.connect(self._emit_research_lyrics)
        lookup_hint = QLabel("只查询歌曲元数据")
        lookup_hint.setObjectName("CaptionLabel")
        lookup_row.addWidget(self.btn_requery_lrclib)
        lookup_row.addWidget(lookup_hint, stretch=1)
        meta_col.addLayout(lookup_row)
        left_col.addWidget(meta_card)

        # 4. Pitch reference decision card
        pitch_card = QFrame()
        pitch_card.setObjectName("SurfaceCard")
        pitch_col = QVBoxLayout(pitch_card)
        pitch_col.setContentsMargins(12, 10, 12, 10)
        pitch_col.setSpacing(6)

        pitch_title = QLabel("旋律参考")
        pitch_title.setObjectName("SectionHeading")
        pitch_col.addWidget(pitch_title)

        self._pitch_group = QButtonGroup(self)
        self.radio_keep_pitch = QRadioButton("保留旋律参考")
        self.radio_omit_pitch = QRadioButton("不附带旋律参考")
        self._pitch_group.addButton(self.radio_keep_pitch)
        self._pitch_group.addButton(self.radio_omit_pitch)

        self._card_keep = self._build_choice_card(
            self.radio_keep_pitch, "发布 reference.json，供练唱音准评分使用"
        )
        self._card_omit = self._build_choice_card(
            self.radio_omit_pitch, "仅发布原唱、伴奏与歌词，不附带旋律参考"
        )
        pitch_col.addWidget(self._card_keep)
        pitch_col.addWidget(self._card_omit)

        if (
            (
                ReviewFlag.MANUAL_DRAFT in self._song.review_flags
                and self._song.draft_pitch_action == "omit"
            )
            or ReviewFlag.PITCH_EXTRACTION_FAILED in self._song.review_flags
            or self._song.pitch_source == PitchSource.OMITTED_BY_USER
        ):
            self.radio_omit_pitch.setChecked(True)
        else:
            self.radio_keep_pitch.setChecked(True)
        self.radio_keep_pitch.toggled.connect(self._sync_choice_cards)
        self.radio_omit_pitch.toggled.connect(self._sync_choice_cards)
        self._sync_choice_cards()

        self.lbl_pitch_summary = QLabel(
            f"分析摘要：{pitch_summary_zh}" if pitch_summary_zh else "分析摘要：正在读取..."
        )
        self.lbl_pitch_summary.setObjectName("CaptionLabel")
        self.lbl_pitch_summary.setWordWrap(True)
        pitch_col.addWidget(self.lbl_pitch_summary)
        left_col.addWidget(pitch_card)
        left_col.addStretch()

        left_scroll.setWidget(left_inner)
        body_row.addWidget(left_scroll)

        # Right column (full-height LRC lyrics editor)
        right_card = QFrame()
        right_card.setObjectName("SurfaceCard")
        right_col = QVBoxLayout(right_card)
        right_col.setContentsMargins(16, 14, 16, 14)
        right_col.setSpacing(10)

        lrc_header = QHBoxLayout()
        lrc_header.setSpacing(8)
        lrc_icon = QLabel()
        lrc_icon.setPixmap(svg_pixmap("file_text", TOKENS.focus_ring, 16))
        lrc_title = QLabel("LRC 同步歌词")
        lrc_title.setObjectName("SectionHeading")

        self.lbl_lrc_meta = QLabel("")
        self.lbl_lrc_meta.setObjectName("CaptionLabel")

        self.btn_import_lrc = QPushButton("导入本地 LRC")
        self.btn_import_lrc.setIcon(svg_icon("upload", "#E2E8F0", 14))
        self.btn_import_lrc.setIconSize(QSize(14, 14))
        self.btn_import_lrc.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import_lrc.clicked.connect(self._import_local_lrc)

        lrc_header.addWidget(lrc_icon)
        lrc_header.addWidget(lrc_title)
        lrc_header.addSpacing(4)
        lrc_header.addWidget(self.lbl_lrc_meta, stretch=1)
        lrc_header.addWidget(self.btn_import_lrc)
        right_col.addLayout(lrc_header)

        self.lyrics_editor = QPlainTextEdit()
        self.lyrics_editor.setObjectName("LyricsEditor")
        self.lyrics_editor.setPlainText(initial_lyrics)
        self.lyrics_editor.setPlaceholderText(
            "[00:12.34] 在这里直接编辑或粘贴带时间轴的 LRC 同步歌词..."
        )
        self.lyrics_editor.textChanged.connect(self._refresh_lrc_meta)
        right_col.addWidget(self.lyrics_editor, stretch=1)
        self._refresh_lrc_meta()

        body_row.addWidget(right_card, stretch=1)
        root.addWidget(body, stretch=1)

        # Bottom action footer
        footer = QFrame()
        footer.setObjectName("FooterBar")
        footer_row = QHBoxLayout(footer)
        footer_row.setContentsMargins(20, 12, 20, 12)
        footer_row.setSpacing(10)

        self.feedback = hint = QLabel(_DRAFT_HINT)
        hint.setObjectName("MutedLabel")
        hint.setWordWrap(True)
        footer_row.addWidget(hint, stretch=1)

        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("GhostBtn")
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_save_draft = QPushButton("保存草稿")
        self.btn_save_draft.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_without_pitch = QPushButton("去掉旋律参考并发布")
        self.btn_without_pitch.setToolTip("仅发布原唱、伴奏和同步歌词")
        self.btn_without_pitch.clicked.connect(self._publish_without_pitch)
        self.btn_publish = QPushButton("确认发布")
        self.btn_publish.setObjectName("PrimaryBtn")
        self.btn_publish.setIcon(svg_icon("check", "#FFFFFF", 15))
        self.btn_publish.setIconSize(QSize(15, 15))
        self.btn_publish.setAutoDefault(False)
        self.btn_without_pitch.setAutoDefault(False)
        self.btn_publish.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_save_draft.clicked.connect(lambda: self._submit(publish_now=False))
        self.btn_publish.clicked.connect(lambda: self._submit(publish_now=True))
        self.btn_cancel.clicked.connect(self.reject)

        footer_row.addWidget(self.btn_cancel)
        footer_row.addWidget(self.btn_save_draft)
        footer_row.addWidget(self.btn_without_pitch)
        footer_row.addWidget(self.btn_publish)
        root.addWidget(footer)

    def _build_choice_card(self, radio: QRadioButton, description: str) -> QFrame:
        card = QFrame()
        card.setObjectName("ChoiceCard")
        col = QVBoxLayout(card)
        col.setContentsMargins(10, 8, 10, 8)
        col.setSpacing(3)
        radio.setStyleSheet("font-weight: 600;")
        desc = QLabel(description)
        desc.setObjectName("CaptionLabel")
        desc.setWordWrap(True)
        desc.setContentsMargins(24, 0, 0, 0)
        col.addWidget(radio)
        col.addWidget(desc)
        return card

    def _sync_choice_cards(self) -> None:
        for card, radio in (
            (self._card_keep, self.radio_keep_pitch),
            (self._card_omit, self.radio_omit_pitch),
        ):
            card.setProperty("selected", radio.isChecked())
            card.style().unpolish(card)
            card.style().polish(card)

    def _refresh_lrc_meta(self) -> None:
        text = self.lyrics_editor.toPlainText()
        lines = [line for line in text.splitlines() if line.strip()]
        ts_count = len(_LRC_TS_RE.findall(text))
        if not lines:
            self.lbl_lrc_meta.setText("未填写歌词")
            self.lbl_lrc_meta.setStyleSheet(f"color: {TOKENS.text_muted}; font-size: 11px;")
        elif ts_count == 0:
            self.lbl_lrc_meta.setText(f"{len(lines)} 行 · 缺少 [mm:ss.xx] 时间轴")
            self.lbl_lrc_meta.setStyleSheet(f"color: {TOKENS.warning_text}; font-size: 11px;")
        else:
            self.lbl_lrc_meta.setText(f"{len(lines)} 行 · {ts_count} 个时间点")
            self.lbl_lrc_meta.setStyleSheet(f"color: {TOKENS.success_text}; font-size: 11px;")

    def apply_review_detail(self, detail: ReviewDetailEvent) -> None:
        """Populate or refresh live dialog data sent by the Worker."""
        if detail.song_id != self.song_id or detail.request_id != self._pending or self._saving:
            return
        self._set_pending(None)
        if self._revision is not None and detail.revision != self._revision:
            self.feedback.setText("歌曲已更新，请保留当前编辑并重新打开校对窗口")
            return
        self._revision = detail.revision
        self.artist_edit.setText(detail.artist)
        self.title_edit.setText(detail.title)
        self.lyrics_editor.setPlainText(detail.lyrics_text)
        self.lbl_pitch_summary.setText(
            f"分析摘要：{detail.pitch_summary_zh}"
            if detail.pitch_summary_zh
            else "分析摘要：暂无额外指标"
        )
        if detail.vocals_path:
            self._vocals_path = Path(detail.vocals_path)
        if detail.accompaniment_path:
            self._accompaniment_path = Path(detail.accompaniment_path)
        if detail.original_path:
            self._original_path = Path(detail.original_path)
        if detail.review_dir:
            self._review_dir = Path(detail.review_dir)
        if self._audition is None and self._revision is not None and self._on_command:
            self._player.set_tracks(
                {
                    "vocals": self._vocals_path,
                    "accompaniment": self._accompaniment_path,
                    "original": self._original_path,
                }
            )
            self._audition = self._next_request_id()
            self.lbl_audio_status.setText("正在准备三轨试听…")
            self._on_command(
                PrepareAuditionCommand(
                    self._audition, self.song_id, self._player.sample_rate, self._revision
                )
            )

    def _on_track_ready(self, _track_key: str) -> None:
        if not self._player.is_playing:
            self.lbl_audio_status.setText("音频已就绪，切换纯人声、伴奏或原唱可无缝对比。")

    def _active_track_path(self) -> tuple[Path | None, str]:
        if self._selected_track == "vocals":
            return self._vocals_path, "纯人声"
        if self._selected_track == "accompaniment":
            return self._accompaniment_path, "伴奏"
        return self._original_path, "原唱"

    def _toggle_play_current(self) -> None:
        path, label = self._active_track_path()
        if path is None:
            self.lbl_audio_status.setText(f"尚未生成{label}文件，无法试听。")
            return
        start_ms = self.slider_seek.value()
        if self._player.toggle_play_pause(self._selected_track, start_ms=start_ms):
            state_verb = "正在试听" if self._player.is_playing else "已暂停"
            self.lbl_audio_status.setText(f"{state_verb}{label}：{path.name}")

    def _switch_track(self, track_key: str) -> None:
        self._selected_track = track_key
        btn_map = {
            "vocals": self.btn_play_vocals,
            "accompaniment": self.btn_play_accompaniment,
            "original": self.btn_play_original,
        }
        btn_map[track_key].setChecked(True)
        path, label = self._active_track_path()
        if path is None:
            self.lbl_audio_status.setText(f"尚未生成{label}音轨，无法试听。")
            return
        start_ms = self.slider_seek.value()
        if self._player.switch_track(track_key, auto_play=True, start_ms=start_ms):
            self.lbl_audio_status.setText(f"正在试听{label}：{path.name}")

    def _play_vocals(self) -> None:
        self._switch_track("vocals")

    def _play_accompaniment(self) -> None:
        self._switch_track("accompaniment")

    def _play_original(self) -> None:
        self._switch_track("original")

    def _stop_audio(self) -> None:
        self._player.stop()
        self.slider_seek.setValue(0)
        self.lbl_time.setText(f"00:00 / {format_ms(self._duration_ms)}")
        self.lbl_audio_status.setText("已停止试听。")

    def _on_playing_changed(self, playing: bool) -> None:
        icon_name = "pause" if playing else "play"
        self.btn_play_toggle.setIcon(svg_icon(icon_name, "#FFFFFF", 14))

    def _on_position_changed(self, pos_ms: int) -> None:
        if not self._seeking:
            self.slider_seek.setValue(pos_ms)
        self.lbl_time.setText(f"{format_ms(pos_ms)} / {format_ms(self._duration_ms)}")

    def _on_duration_changed(self, duration_ms: int) -> None:
        self._duration_ms = max(0, duration_ms)
        self.slider_seek.setRange(0, self._duration_ms)
        pos_text = format_ms(self.slider_seek.value())
        dur_text = format_ms(self._duration_ms)
        self.lbl_time.setText(f"{pos_text} / {dur_text}")

    def _on_seek_released(self) -> None:
        self._seeking = False
        self._player.seek(self.slider_seek.value())

    def _on_playback_error(self, message: str) -> None:
        self.lbl_audio_status.setText(f"试听提示：{message}")

    def _open_folder(self) -> None:
        if self._on_open_folder and self._review_dir is not None:
            self._on_open_folder(self._review_dir)

    def _import_local_lrc(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "选择本地 LRC 歌词文件", "", "LRC 歌词 (*.lrc);;所有文件 (*.*)"
        )
        if not path_str:
            return
        content = Path(path_str).read_text(encoding="utf-8", errors="replace")
        self.lyrics_editor.setPlainText(content)

    def _set_pending(self, request_id: str | None, *, saving=False):
        self._pending = request_id
        self._saving = saving
        for widget in (
            self.btn_save_draft,
            self.btn_publish,
            self.btn_without_pitch,
            self.btn_requery_lrclib,
            self.btn_import_lrc,
            self.radio_keep_pitch,
            self.radio_omit_pitch,
            self.artist_edit,
            self.title_edit,
            self.lyrics_editor,
        ):
            widget.setEnabled(request_id is None)
        self.feedback.setText("正在保存…" if saving else "正在读取…" if request_id else _DRAFT_HINT)

    def expect_detail(self, request_id: str):
        self._set_pending(request_id)

    def _send(self, cmd: ResearchLyricsCommand | SaveReviewCommand):
        if self._pending is not None:
            return
        self._set_pending(cmd.request_id, saving=isinstance(cmd, SaveReviewCommand))
        if self._on_command is None or self._on_command(cmd) is False:
            self._set_pending(None)
            self.feedback.setText("后台服务未就绪，请稍后重试")

    def apply_result(self, event: ReviewSavedEvent | ErrorEvent | AuditionReadyEvent):
        if isinstance(event, AuditionReadyEvent):
            if self._audition == event.request_id:
                self._player.attach_pcm(event.track, Path(event.pcm_path))
            return
        if isinstance(event, ErrorEvent):
            if self._audition and event.request_id == self._audition:
                self._on_playback_error(event.message_zh)
            elif self._pending and (
                self._pending == event.request_id
                or (event.request_id is None and event.code.startswith("WORKER_"))
            ):
                if self._saving and event.saved_revision is not None:
                    self._revision = event.saved_revision
                self._set_pending(None)
                self.feedback.setText(event.message_zh)
            return
        if self._saving and self._pending == event.request_id and event.song_id == self.song_id:
            self._set_pending(None)
            self.accept()

    def _emit_research_lyrics(self) -> None:
        self._send(
            ResearchLyricsCommand(
                request_id=self._next_request_id(),
                song_id=self.song_id,
                artist=self.artist_edit.text().strip(),
                title=self.title_edit.text().strip(),
            )
        )

    def build_save_command(self, *, publish_now: bool) -> SaveReviewCommand:
        return SaveReviewCommand(
            request_id=self._next_request_id(),
            song_id=self.song_id,
            artist=self.artist_edit.text().strip(),
            title=self.title_edit.text().strip(),
            expected_revision=self._revision,
            lyrics_text=self.lyrics_editor.toPlainText(),
            pitch_action="omit" if self.radio_omit_pitch.isChecked() else "keep",
            publish_now=publish_now,
        )

    def _publish_without_pitch(self):
        self.radio_omit_pitch.setChecked(True)
        self._submit(publish_now=True)

    def _submit(self, *, publish_now: bool) -> None:
        self._send(self.build_save_command(publish_now=publish_now))

    def _release_audio(self):
        self._player.close()
        if self._audition and self._on_command:
            request_id, self._audition = self._audition, None
            self._on_command(CloseAuditionCommand(request_id))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._release_audio()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        self._release_audio()
        super().done(result)
