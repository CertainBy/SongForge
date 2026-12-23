"""Presentation of a single queue row and its progress / review indicators."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
)

from songforge.domain.models import SongDraftStatus, SongSummary
from songforge.ui.components import (
    LYRICS_SOURCE_LABELS_ZH,
    PILL_DANGER,
    PILL_INFO,
    PILL_MUTED,
    PILL_READY,
    PILL_STYLE_ROLE,
    PILL_SUCCESS,
    PILL_WARNING,
    STAGE_ROLE,
    STATUS_ROLE,
    SUBTITLE_ROLE,
    TONE_ROLE,
    format_review_summary,
    format_song_tooltip,
    paint_row_background,
    paint_semantic_pill,
    paint_two_line_song_cell,
    song_needs_review,
)
from songforge.ui.icons import svg_pixmap

_STATUS_LABELS = {
    SongDraftStatus.PENDING: "等待处理",
    SongDraftStatus.PROCESSING: "处理中",
    SongDraftStatus.REVIEW: "待校对",
    SongDraftStatus.READY: "准备发布",
    SongDraftStatus.PUBLISHING: "正在发布",
    SongDraftStatus.PUBLISHED: "已发布",
    SongDraftStatus.FAILED: "失败",
}

_STAGE_STYLE = {
    # icon, color, background alpha, outline alpha
    "done": ("check_circle", "#4ADE80", 34, 85),
    "running": ("dot_circle", "#38BDF8", 36, 95),
    "review": ("alert_circle", "#FBBF24", 36, 95),
    "failed": ("x_circle", "#F87171", 36, 95),
    "omitted": ("minus_circle", "#94A3B8", 24, 55),
    "pending": ("clock", "#64748B", 20, 50),
}

_STATUS_PILL_STYLE: dict[SongDraftStatus, tuple[str, str, str]] = {
    SongDraftStatus.PUBLISHED: PILL_SUCCESS,
    SongDraftStatus.REVIEW: PILL_WARNING,
    SongDraftStatus.FAILED: PILL_DANGER,
    SongDraftStatus.PROCESSING: PILL_INFO,
    SongDraftStatus.PUBLISHING: PILL_INFO,
    SongDraftStatus.READY: PILL_READY,
    SongDraftStatus.PENDING: PILL_MUTED,
}


class SongTableDelegate(QStyledItemDelegate):
    """Paints two-line song titles, vector stage badges, and semantic status pills."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index,
    ) -> None:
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
            )
        elif col in (1, 2, 3):
            self._paint_stage_cell(painter, option.rect, index)
        elif col == 4:
            pill_style = index.data(PILL_STYLE_ROLE)
            if not (isinstance(pill_style, tuple) and len(pill_style) == 3):
                status = index.data(STATUS_ROLE)
                if not isinstance(status, SongDraftStatus):
                    status = SongDraftStatus.PENDING
                pill_style = _STATUS_PILL_STYLE.get(
                    status, _STATUS_PILL_STYLE[SongDraftStatus.PENDING]
                )
            paint_semantic_pill(
                painter,
                option.rect,
                option.font,
                str(index.data(Qt.ItemDataRole.DisplayRole) or ""),
                *pill_style,
            )
        painter.restore()

    def _paint_stage_cell(self, painter: QPainter, rect, index) -> None:
        state = str(index.data(STAGE_ROLE) or "pending")
        icon_name, icon_hex, fill, border = _STAGE_STYLE.get(state, _STAGE_STYLE["pending"])
        bg, outline = QColor(icon_hex), QColor(icon_hex)
        bg.setAlpha(fill)
        outline.setAlpha(border)
        badge_d = 26
        cx = rect.center().x()
        cy = rect.center().y()
        circle = QRectF(cx - badge_d / 2, cy - badge_d / 2, badge_d, badge_d)
        painter.setBrush(bg)
        painter.setPen(QPen(outline, 1))
        painter.drawEllipse(circle)

        pm = svg_pixmap(icon_name, icon_hex, 15)
        painter.drawPixmap(int(cx - 7.5), int(cy - 7.5), pm)


def _song_subtitle(song: SongSummary) -> tuple[str, str]:
    if song.hard_errors:
        return song.hard_errors[0], "danger"
    if song.draft_status in (SongDraftStatus.PROCESSING, SongDraftStatus.PUBLISHING):
        msg = song.status_message_zh or "正在处理"
        return f"{msg} ({song.progress_pct}%)", "info"
    if song.review_flags:
        summary = format_review_summary(song.review_flags)
        if song.draft_status == SongDraftStatus.PUBLISHED:
            return f"待校对：{summary}", "warning"
        return summary, "warning"
    if song.manual_draft:
        return "存在已保存的校对草稿，确认后可重新发布", "warning"
    parts: list[str] = []
    src_label = LYRICS_SOURCE_LABELS_ZH.get(song.lyrics_source)
    if src_label:
        parts.append(src_label)
    if song.pitch_state == "omitted":
        parts.append("无旋律参考")
    elif song.pitch_state == "done":
        parts.append("含旋律参考")
    if song.published_batch_id:
        parts.append(f"批次 {song.published_batch_id}")
    if parts:
        return " · ".join(parts), "muted"
    return song.status_message_zh or "等待开始", "muted"


def render_song_row(table: QTableWidget, row: int, song: SongSummary) -> None:
    tooltip = format_song_tooltip(song)
    subtitle, tone = _song_subtitle(song)

    name_item = QTableWidgetItem(song.display_name)
    name_item.setToolTip(tooltip)
    name_item.setData(SUBTITLE_ROLE, subtitle)
    name_item.setData(TONE_ROLE, tone)
    table.setItem(row, 0, name_item)

    for col_idx, state in (
        (1, song.separation_state),
        (2, song.lyrics_state),
        (3, song.pitch_state),
    ):
        stage_item = QTableWidgetItem("")
        stage_item.setData(STAGE_ROLE, state)
        stage_item.setToolTip(tooltip)
        table.setItem(row, col_idx, stage_item)

    status_text = _STATUS_LABELS.get(song.draft_status, str(song.draft_status))
    pill_style = _STATUS_PILL_STYLE.get(
        song.draft_status, _STATUS_PILL_STYLE[SongDraftStatus.PENDING]
    )
    if song.draft_status == SongDraftStatus.PROCESSING and song.progress_pct > 0:
        status_text = f"处理中 {song.progress_pct}%"
    elif song.draft_status == SongDraftStatus.PUBLISHED and song_needs_review(song):
        batch_part = f" · {song.published_batch_id}" if song.published_batch_id else ""
        prefix = "强制发布 · 待校对" if song.forced_publish else "已发布 · 待校对"
        status_text = f"{prefix}{batch_part}"
        pill_style = PILL_WARNING
    elif song.published_batch_id:
        suffix = " · 强制发布" if song.forced_publish else ""
        status_text = f"{status_text} · {song.published_batch_id}{suffix}"
    status_item = QTableWidgetItem(status_text)
    status_item.setData(STATUS_ROLE, song.draft_status)
    status_item.setData(PILL_STYLE_ROLE, pill_style)
    status_item.setToolTip(tooltip)
    table.setItem(row, 4, status_item)
