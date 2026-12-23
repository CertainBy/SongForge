"""Shared Dark Studio UI widgets, presenters, and paint helpers for SongForge."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from songforge.domain.models import (
    BatchSummary,
    LyricsSource,
    ModelId,
    ReviewFlag,
    SongDraftStatus,
    SongSummary,
)
from songforge.ui.icons import svg_icon, svg_pixmap
from songforge.ui.theme import TOKENS

SUBTITLE_ROLE = int(Qt.ItemDataRole.UserRole) + 1
STAGE_ROLE = int(Qt.ItemDataRole.UserRole) + 2
STATUS_ROLE = int(Qt.ItemDataRole.UserRole) + 3
TONE_ROLE = int(Qt.ItemDataRole.UserRole) + 4
PILL_STYLE_ROLE = int(Qt.ItemDataRole.UserRole) + 5

REVIEW_FLAG_LABELS_ZH: dict[ReviewFlag, str] = {
    ReviewFlag.ASR_LYRICS_UNVERIFIED: "歌词来自本地语音识别，建议校对断句和拼写",
    ReviewFlag.LRCLIB_LOW_CONFIDENCE: "在线歌词与这首歌的版本或时长有偏差，建议试听校对",
    ReviewFlag.LYRICS_MISSING: "暂未找到同步歌词，请调整歌名重查或导入本地 LRC",
    ReviewFlag.PITCH_LOW_CONFIDENCE: "旋律识别把握偏低（常见于伴奏较重、和声较多或特殊唱腔）",
    ReviewFlag.PITCH_LOW_COVERAGE: "检测到的主唱有效片段较少（如说唱或长间奏曲目）",
    ReviewFlag.PITCH_UNSTABLE: "旋律音高波动较大，音准评分参考度可能下降",
    ReviewFlag.PITCH_EXTRACTION_FAILED: "未能提取出可用旋律参考，可去掉旋律参考后发布",
    ReviewFlag.METADATA_AMBIGUOUS: "歌手或歌名信息不完整，建议补充后再查歌词",
    ReviewFlag.MANUAL_DRAFT: "存在已保存的校对草稿，确认后可重新发布",
}

LYRICS_SOURCE_LABELS_ZH: dict[LyricsSource, str] = {
    LyricsSource.LOCAL_LRC: "本地歌词",
    LyricsSource.LRCLIB: "在线歌词",
    LyricsSource.LOCAL_ASR: "语音识别歌词",
    LyricsSource.MANUAL: "手动编辑歌词",
}

# model_id -> (short_banner_name, card_title, card_subtitle)
MODEL_DISPLAY_META: dict[str, tuple[str, str, str]] = {
    ModelId.MEL: (
        "高质量人声分离模型",
        "高质量人声分离",
        "Mel-Band RoFormer FP16 · 默认推荐",
    ),
    ModelId.MDX: (
        "快速人声分离模型",
        "快速人声分离",
        "MDX-Net · 切换快速模式时按需使用",
    ),
    ModelId.SWIFT: (
        "旋律提取模型",
        "旋律音高提取",
        "SwiftF0 · 生成练唱音准参考",
    ),
    ModelId.WHISPER: (
        "本地语音识别模型",
        "本地语音识别",
        "Whisper · 找不到歌词时自动转写",
    ),
    ModelId.WHISPER_RUNTIME: (
        "语音识别运行库",
        "语音识别加速运行库",
        "Vulkan 运行库 · 加速本地转写",
    ),
}

PILL_SUCCESS = ("#4ADE80", "#132922", "#1F5E3F")
PILL_WARNING = ("#FBBF24", "#2B2112", "#6A4712")
PILL_DANGER = ("#F87171", "#2B1519", "#6E232B")
PILL_INFO = ("#38BDF8", "#122433", "#1F5577")
PILL_READY = ("#C7D2FE", "#1D2040", "#43498E")
PILL_MUTED = ("#94A3B8", "#1B2230", "#2E3A50")


def format_size_mib(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f} MiB"


def format_model_size(size_bytes: int) -> str:
    if size_bytes < 1024 * 1024:
        return f"{max(1, size_bytes // 1024)} KiB"
    return format_size_mib(size_bytes)


def model_short_name(model_id: str) -> str:
    meta = MODEL_DISPLAY_META.get(model_id)
    return meta[0] if meta is not None else model_id


def model_card_meta(model_id: str, role: str) -> tuple[str, str]:
    meta = MODEL_DISPLAY_META.get(model_id)
    if meta is not None:
        return meta[1], meta[2]
    return model_id, role


def song_needs_review(song: SongSummary) -> bool:
    """Return True for staged review songs and published songs carrying review flags/drafts."""
    return (
        song.draft_status == SongDraftStatus.REVIEW
        or bool(song.review_flags)
        or song.manual_draft
    )


def song_can_force_publish(song: SongSummary) -> bool:
    """Only staged review songs without hard errors or missing lyrics may be force-published."""
    return (
        song.draft_status == SongDraftStatus.REVIEW
        and not song.hard_errors
        and ReviewFlag.LYRICS_MISSING not in song.review_flags
    )


def review_flag_reasons(flags: Sequence[ReviewFlag]) -> list[str]:
    return [REVIEW_FLAG_LABELS_ZH.get(flag, flag.value) for flag in flags]


def format_review_summary(flags: Sequence[ReviewFlag]) -> str:
    if not flags:
        return ""
    reasons = review_flag_reasons(flags)
    if len(reasons) == 1:
        return reasons[0]
    return f"{reasons[0]} 等 {len(reasons)} 项"


def format_song_tooltip(song: SongSummary) -> str:
    lines = [song.display_name]
    if song.status_message_zh:
        lines.append(f"状态：{song.status_message_zh}")
    if song.hard_errors:
        lines.append("无法发布原因：" + "；".join(song.hard_errors))
    if song.review_flags:
        lines.append("待校对项：" + "；".join(review_flag_reasons(song.review_flags)))
    elif song.manual_draft:
        lines.append("待校对项：存在已保存的校对草稿，确认后可重新发布")
    return "\n".join(lines)


def paint_row_background(painter: QPainter, option: QStyleOptionViewItem) -> None:
    rect = option.rect
    is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
    is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
    if is_selected:
        painter.fillRect(rect, QColor(99, 102, 241, 36))
    elif is_hovered:
        painter.fillRect(rect, QColor(36, 45, 63, 140))

    painter.setPen(QPen(QColor(TOKENS.border), 1))
    painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())


def paint_two_line_song_cell(
    painter: QPainter,
    option: QStyleOptionViewItem,
    title: str,
    subtitle: str,
    tone: str = "muted",
    *,
    title_point_size: float = 9.8,
) -> None:
    inner = option.rect.adjusted(12, 8, -10, -8)
    title_font = QFont(option.font)
    title_font.setPointSizeF(title_point_size)
    title_font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(title_font)
    painter.setPen(QColor(TOKENS.text_primary))
    title_metrics = QFontMetrics(title_font)
    elided_title = title_metrics.elidedText(
        title, Qt.TextElideMode.ElideRight, max(20, inner.width())
    )

    if subtitle:
        half = inner.height() // 2
        top_rect = QRect(inner.left(), inner.top(), inner.width(), half + 2)
        bot_rect = QRect(inner.left(), inner.top() + half + 2, inner.width(), half)
        painter.drawText(
            top_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_title,
        )
        sub_font = QFont(option.font)
        sub_font.setPointSizeF(8.4)
        painter.setFont(sub_font)
        sub_color = {
            "danger": TOKENS.danger_text,
            "warning": TOKENS.warning_text,
            "info": TOKENS.info,
            "success": TOKENS.success_text,
        }.get(tone, TOKENS.text_secondary)
        painter.setPen(QColor(sub_color))
        sub_metrics = QFontMetrics(sub_font)
        elided_sub = sub_metrics.elidedText(
            subtitle, Qt.TextElideMode.ElideRight, max(20, inner.width())
        )
        painter.drawText(
            bot_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_sub,
        )
    else:
        painter.drawText(
            inner,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_title,
        )


def paint_semantic_pill(
    painter: QPainter,
    rect: QRect,
    base_font: QFont,
    text: str,
    fg_hex: str,
    bg_hex: str,
    bd_hex: str,
) -> None:
    font = QFont(base_font)
    font.setPointSizeF(8.6)
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    fm = QFontMetrics(font)
    max_w = max(56, rect.width() - 16)
    pill_text = fm.elidedText(text, Qt.TextElideMode.ElideRight, max_w - 20)
    pill_w = min(max_w, fm.horizontalAdvance(pill_text) + 20)
    pill_h = 24
    x = rect.left() + 8
    y = rect.center().y() - pill_h // 2

    path = QPainterPath()
    path.addRoundedRect(QRectF(x, y, pill_w, pill_h), 12, 12)
    painter.fillPath(path, QColor(bg_hex))
    painter.setPen(QPen(QColor(bd_hex), 1))
    painter.drawPath(path)

    painter.setPen(QColor(fg_hex))
    painter.drawText(
        QRect(x, y, pill_w, pill_h),
        int(Qt.AlignmentFlag.AlignCenter),
        pill_text,
    )


class KpiCard(QFrame):
    """Clickable, keyboard-focusable KPI filter card."""

    clicked = Signal(str)

    def __init__(
        self,
        filter_key: str,
        label_text: str,
        accent_color: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._filter_key = filter_key
        self.setObjectName("KpiCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(f"按{label_text}筛选")

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(14, 11, 14, 11)
        vbox.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(7)
        dot = QFrame()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background-color: {accent_color}; border-radius: 4px; border: none;")
        title = QLabel(label_text)
        title.setStyleSheet(f"font-size: 12px; color: {TOKENS.text_secondary}; font-weight: 500;")
        head.addWidget(dot)
        head.addWidget(title)
        head.addStretch()

        self.value_label = QLabel("0")
        self.value_label.setStyleSheet(
            f"font-size: 24px; font-weight: 700; color: {TOKENS.text_primary};"
        )
        vbox.addLayout(head)
        vbox.addWidget(self.value_label)

    def set_active(self, active: bool) -> None:
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._filter_key)
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self._filter_key)
            return
        super().keyPressEvent(event)


class BatchBar(QFrame):
    """Reusable batch quick-access strip shared between MainWindow and HistoryDialog."""

    def __init__(
        self,
        *,
        on_open_folder: Callable[[Path], object] | None = None,
        on_copy_path: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_open_folder = on_open_folder
        self._on_copy_path = on_copy_path
        self.setObjectName("BatchBar")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(8)

        self.lbl_batch_hint = QLabel("")
        self.lbl_batch_hint.setWordWrap(True)
        self.lbl_batch_hint.setStyleSheet(f"font-size: 12.5px; color: {TOKENS.text_primary};")
        layout.addWidget(self.lbl_batch_hint)

        self.batch_buttons_row = QHBoxLayout()
        self.batch_buttons_row.setSpacing(8)
        layout.addLayout(self.batch_buttons_row)
        self.setVisible(False)

    def set_batches(self, batches: Sequence[BatchSummary]) -> None:
        while self.batch_buttons_row.count():
            child = self.batch_buttons_row.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()

        if not batches:
            self.setVisible(False)
            return

        self.lbl_batch_hint.setText(
            f"已就绪 {len(batches)} 个发布批次（每批不超过 100 首、1 GiB），"
            "可打开批次目录或复制路径。"
        )
        for batch in batches:
            chip = QFrame()
            chip.setObjectName("BatchChip")
            chip_row = QHBoxLayout(chip)
            chip_row.setContentsMargins(10, 4, 6, 4)
            chip_row.setSpacing(6)

            lbl = QLabel(
                f"{batch.batch_id} · {batch.song_count} 首 · {format_size_mib(batch.total_bytes)}"
            )
            lbl.setObjectName("MonoLabel")
            lbl.setStyleSheet(f"color: {TOKENS.text_primary}; font-size: 12px;")

            btn_open = QPushButton("打开")
            btn_open.setObjectName("TableActionPrimary")
            btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_open.clicked.connect(
                lambda _=False, p=batch.folder_path: self._open_folder(Path(p))
            )

            btn_copy = QPushButton()
            btn_copy.setObjectName("GhostBtn")
            btn_copy.setFixedSize(26, 24)
            btn_copy.setIcon(svg_icon("copy", TOKENS.text_secondary, 13))
            btn_copy.setIconSize(QSize(13, 13))
            btn_copy.setToolTip("复制批次目录路径")
            btn_copy.setAccessibleName(f"复制 {batch.batch_id} 路径")
            btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_copy.clicked.connect(lambda _=False, p=batch.folder_path: self._copy_path(p))

            chip_row.addWidget(lbl)
            chip_row.addWidget(btn_open)
            chip_row.addWidget(btn_copy)
            self.batch_buttons_row.addWidget(chip)

        self.batch_buttons_row.addStretch()
        self.setVisible(True)

    def _open_folder(self, path: Path) -> None:
        if self._on_open_folder is not None:
            self._on_open_folder(path)

    def _copy_path(self, path_str: str) -> None:
        if self._on_copy_path is not None:
            self._on_copy_path(path_str)


class BatchWarningBanner(QFrame):
    """Persistent warning strip for SnapshotEvent.batch_warnings (never overwritten by status)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ReviewCallout")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(10)

        icon = QLabel()
        icon.setPixmap(svg_pixmap("alert_circle", TOKENS.warning_text, 17))
        icon.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        title = QLabel("批次异常提示")
        title.setStyleSheet(f"font-weight: 600; color: {TOKENS.warning_text}; font-size: 12.5px;")
        self.lbl_warnings = QLabel("")
        self.lbl_warnings.setWordWrap(True)
        self.lbl_warnings.setStyleSheet(f"color: {TOKENS.text_primary}; font-size: 12px;")
        text_col.addWidget(title)
        text_col.addWidget(self.lbl_warnings)

        row.addWidget(icon)
        row.addLayout(text_col, stretch=1)
        self.setVisible(False)

    def set_warnings(self, warnings: Sequence[str]) -> None:
        items = [w.strip() for w in warnings if w and w.strip()]
        if not items:
            self.lbl_warnings.setText("")
            self.setVisible(False)
            return
        self.lbl_warnings.setText("\n".join(f"· {item}" for item in items))
        self.setVisible(True)
