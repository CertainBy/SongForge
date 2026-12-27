"""Offscreen PySide6 contract and regression tests for MainWindow, HistoryDialog, SettingsDialog."""

from __future__ import annotations

import ast
import os
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from songforge.domain.models import (
    AccompanimentFormat,
    BatchSummary,
    LyricsSource,
    PitchSource,
    ReleasePolicy,
    ReviewFlag,
    SeparationProfile,
    SongDraftStatus,
    SongSummary,
)
from songforge.domain.protocol import (
    AuditionReadyEvent,
    DeleteSongCommand,
    DiagnosticsExportedEvent,
    DownloadModelCommand,
    ErrorEvent,
    ExportDiagnosticsCommand,
    GetReviewDetailCommand,
    GpuOption,
    LogEvent,
    ModelProgressEvent,
    ModelStatusEvent,
    ModelStatusItem,
    ResearchLyricsCommand,
    ReviewDetailEvent,
    ReviewSavedEvent,
    SaveReviewCommand,
    SnapshotEvent,
    SongUpdatedEvent,
    StartBatchCommand,
    TaskProgressEvent,
    WorkerCommand,
    WorkerSettings,
    deserialize_event,
)
from songforge.domain.workspace import PortableWorkspace
from songforge.ui.components import SUBTITLE_ROLE
from songforge.ui.main_window import MainWindow
from songforge.ui.review_dialog import ReviewDialog
from songforge.ui.settings_dialog import SettingsDialog
from songforge.ui.worker_client import default_worker_module_args


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _action_button_texts(table, row: int, col: int) -> list[str]:
    cell = table.cellWidget(row, col)
    assert cell is not None
    return [btn.text() for btn in cell.findChildren(QPushButton)]


def test_main_window_renders_contract_fixture_and_emits_start_command(tmp_path: Path) -> None:
    _get_app()
    commands: list[WorkerCommand] = []
    ws = PortableWorkspace(tmp_path)
    window = MainWindow(ws, on_command=commands.append)

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "worker_events.jsonl"
    lines = [line for line in fixture.read_text(encoding="utf-8").splitlines() if line.strip()]
    window.apply_event(deserialize_event(lines[0]))

    # Published song moves to History; only unfinished songs stay in the center queue
    assert not hasattr(window, "btn_launch_shengyu")
    assert window.lbl_kpi_queue.text() == "1"
    assert window.lbl_kpi_done.text() == "1"
    assert window.lbl_kpi_review.text() == "1"
    assert window.lbl_kpi_failed.text() == "0"
    assert window.btn_history.text() == "历史记录 (1)"
    assert window.table.rowCount() == 1
    assert window.table.item(0, 0).text() == "Linkin Park - In the End"
    assert _action_button_texts(window.table, 0, 5) == ["校对", "强制发布"]

    hist = window.create_history_dialog()
    assert hist.table.rowCount() == 1
    assert hist.table.item(0, 0).text() == "Bon Jovi - It's My Life"
    assert "B0001" in hist.table.item(0, 1).text()
    hist.close()

    assert window.btn_start.isEnabled() is True
    window.btn_start.click()
    assert len(commands) == 1
    assert isinstance(commands[0], StartBatchCommand)
    assert commands[0].song_ids is None

    # Progress event marks task running -> prevents duplicate starts & enables pause/stop
    # Overall progress denominator uses active songs only (excluding published history)
    for extra in lines[1:]:
        window.apply_event(deserialize_event(extra))
    assert window.progress_bar.value() == 75
    assert window.btn_start.isEnabled() is False
    assert window.btn_pause.isEnabled() is True
    assert window.btn_stop.isEnabled() is True
    window.close()


def test_queue_updates_preserve_unrelated_rows_and_render_filtered_progress(tmp_path):
    _get_app()
    window = MainWindow(PortableWorkspace(tmp_path))
    first = SongSummary(
        "one", "Hidden", "", "Hidden", "one.wav", "a", SongDraftStatus.PENDING
    )
    second = replace(first, song_id="two", display_name="Visible A", title="Visible A")
    third = replace(second, song_id="three", display_name="Visible B", title="Visible B")
    try:
        window.apply_event(SnapshotEvent((first, second), (), active_task_id="t"))
        window.search_input.setText("Visible")
        actions = window.table.cellWidget(0, 5)
        window.apply_event(SongUpdatedEvent(third))
        assert window.table.cellWidget(0, 5) is actions
        assert window.table.rowCount() == 2
        window.apply_event(TaskProgressEvent("t", "three", "separation", 35, "正在分离"))
        assert window.table.item(1, 4).text() == "处理中 35%"
        assert "正在分离" in window.table.item(1, 0).data(SUBTITLE_ROLE)
        assert window.table.cellWidget(0, 5) is actions
        window.apply_event(
            SongUpdatedEvent(replace(second, draft_status=SongDraftStatus.PUBLISHED))
        )
        assert window.table.rowCount() == 1
        assert window.table.item(0, 0).text() == "Visible B"
        window.apply_event(SongUpdatedEvent(replace(first, display_name="Visible First")))
        assert [window.table.item(i, 0).text() for i in range(2)] == ["Visible First", "Visible B"]
    finally:
        window.close()


def test_history_reprocess_only_starts_the_confirmed_available_song(tmp_path, monkeypatch):
    _get_app()
    commands = []
    window = MainWindow(PortableWorkspace(tmp_path), on_command=commands.append)
    source = tmp_path / "song.wav"
    song = SongSummary(
        song_id="song",
        display_name="Artist - Song",
        artist="Artist",
        title="Song",
        source_path=str(source),
        input_sha256="sha",
        draft_status=SongDraftStatus.PUBLISHED,
        published_revision=1,
        published_batch_id="B0001",
    )
    window.apply_event(SnapshotEvent(songs=(song,), batches=()))
    hist = window.create_history_dialog()
    buttons = hist.table.cellWidget(0, 2).findChildren(QPushButton)
    rerun = next(btn for btn in buttons if btn.text() == "重新处理")
    replies = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: next(replies))
    rerun.click()
    assert "找不到原始音频" in hist.lbl_notice.text()
    source.touch()
    rerun.click()
    assert not commands
    rerun.click()
    assert len(commands) == 1 and isinstance(commands[0], StartBatchCommand)
    assert commands[0].song_ids == ["song"]
    hist.close()
    window.close()


def test_history_keeps_previous_release_during_review_and_after_failed_retry(tmp_path):
    _get_app()
    window = MainWindow(PortableWorkspace(tmp_path))
    draft = SongSummary(
        "old", "Artist - Song", "Artist", "Song", "demo.wav", "sha", SongDraftStatus.REVIEW,
        published_revision=1, published_batch_id="B0001", manual_draft=True,
    )
    window.apply_event(SnapshotEvent((draft,), ()))
    history = window.create_history_dialog()
    try:
        assert window.lbl_kpi_queue.text() == window.lbl_kpi_done.text() == "1"
        assert history.combo_batch.findData("B0001") >= 0
        assert history.table.rowCount() == 1
        assert "重新处理" not in _action_button_texts(history.table, 0, 2)
        failed = replace(
            draft, draft_status=SongDraftStatus.FAILED, manual_draft=False, hard_errors=("失败",)
        )
        window.apply_event(SongUpdatedEvent(failed))
        assert window.lbl_kpi_failed.text() == window.lbl_kpi_done.text() == "1"
        assert history.table.rowCount() == 1
        assert "B0001" in history.table.item(0, 1).text()
    finally:
        history.close()
        window.close()


def test_missing_song_folder_reports_the_exact_path_without_opening_parent(tmp_path, monkeypatch):
    _get_app()
    ws = PortableWorkspace(tmp_path)
    ws.batch_dir("B0001").mkdir(parents=True)
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    window = MainWindow(ws)
    song = SongSummary(
        "missing", "Song", "", "Song", "demo.wav", "sha", SongDraftStatus.PUBLISHED,
        published_revision=1, published_batch_id="B0001",
    )
    window.apply_event(SnapshotEvent((song,), ()))
    history = window.create_history_dialog()
    try:
        history.table.cellDoubleClicked.emit(0, 0)
        assert not opened
        assert "不存在" in history.lbl_notice.text() and "missing" in history.lbl_notice.text()
    finally:
        history.close()
        window.close()


def test_main_window_routes_review_detail_saved_error_and_audition_events(tmp_path: Path) -> None:
    _get_app()
    commands: list[WorkerCommand] = []
    order: list[tuple[str, str]] = []
    ws = PortableWorkspace(tmp_path)

    def sink(cmd: WorkerCommand) -> bool:
        commands.append(cmd)
        if isinstance(cmd, GetReviewDetailCommand):
            order.append(("emit_get_detail", cmd.request_id))
        return True

    window = MainWindow(ws, on_command=sink)

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "worker_events.jsonl"
    first_line = fixture.read_text(encoding="utf-8").splitlines()[0]
    window.apply_event(deserialize_event(first_line))

    orig_expect = ReviewDialog.expect_detail

    def spy_expect(self: ReviewDialog, request_id: str) -> None:
        order.append(("expect_detail", request_id))
        orig_expect(self, request_id)

    ReviewDialog.expect_detail = spy_expect  # type: ignore[method-assign]
    try:
        dlg = window.create_review_dialog("song-linkinpark")
    finally:
        ReviewDialog.expect_detail = orig_expect  # type: ignore[method-assign]

    assert dlg is not None
    assert isinstance(commands[-1], GetReviewDetailCommand)
    req_id = commands[-1].request_id
    assert order == [("expect_detail", req_id), ("emit_get_detail", req_id)]

    window.apply_event(
        ReviewDetailEvent(
            request_id=req_id,
            song_id="song-linkinpark",
            artist="Linkin Park",
            title="In the End",
            lyrics_text="[00:17.43]It starts with one",
            pitch_summary_zh="SwiftF0：268 段音符，活跃覆盖 51.4%，八度跳变 0.0%",
            vocals_path=str(tmp_path / "Vocals" / "song-linkinpark" / "rev1.flac"),
            original_path="E:/Media/Linkin Park - In the End.mp3",
            review_dir=str(tmp_path / "Review" / "song-linkinpark"),
            accompaniment_path=str(tmp_path / "Review" / "song-linkinpark" / "1" / "backing.mp3"),
            revision=2,
        )
    )
    assert dlg.lyrics_editor.toPlainText() == "[00:17.43]It starts with one"
    assert "单曲确认" in dlg.feedback.text()
    assert "51.4%" in dlg.lbl_pitch_summary.text()

    # AuditionReadyEvent is forwarded to dlg.apply_result(event)
    seen_results: list[object] = []
    orig_apply_result = dlg.apply_result

    def spy_apply_result(event: object) -> None:
        seen_results.append(event)
        orig_apply_result(event)  # type: ignore[arg-type]

    dlg.apply_result = spy_apply_result  # type: ignore[method-assign]
    audition_ev = AuditionReadyEvent(
        request_id="aud-1", track="vocals", pcm_path=str(tmp_path / "v.pcm")
    )
    window.apply_event(audition_ev)
    assert audition_ev in seen_results

    # Research lyrics -> worker ErrorEvent routes to dlg.apply_result without closing dialog
    dlg.btn_requery_lrclib.click()
    assert isinstance(commands[-1], ResearchLyricsCommand)
    assert commands[-1].artist == "Linkin Park"
    err_ev = ErrorEvent(
        code="LRCLIB_MISS",
        message_zh="未找到匹配的同步歌词",
        request_id=commands[-1].request_id,
    )
    window.apply_event(err_ev)
    assert err_ev in seen_results
    assert "未找到匹配的同步歌词" in dlg.feedback.text()

    # Save review -> ReviewSavedEvent routes to dlg.apply_result and accepts dialog
    dlg.btn_save_draft.click()
    assert isinstance(commands[-1], SaveReviewCommand)
    saved_ev = ReviewSavedEvent(request_id=commands[-1].request_id, song_id="song-linkinpark")
    window.apply_event(saved_ev)
    assert saved_ev in seen_results
    assert dlg.result() == ReviewDialog.DialogCode.Accepted

    dlg.close()
    window.close()


def test_emit_forwards_command_sink_return_value_and_handles_send_failure(tmp_path: Path) -> None:
    _get_app()
    ws = PortableWorkspace(tmp_path)
    window = MainWindow(ws, on_command=lambda _cmd: False)
    song = SongSummary(
        song_id="song-1",
        display_name="Artist - Song",
        artist="Artist",
        title="Song",
        source_path="E:/Media/Artist - Song.mp3",
        input_sha256="sha-1",
        draft_status=SongDraftStatus.REVIEW,
        review_flags=(ReviewFlag.ASR_LYRICS_UNVERIFIED,),
    )
    window.apply_event(SnapshotEvent(songs=(song,), batches=()))

    assert window._emit(StartBatchCommand(request_id="r-1")) is False
    dlg = window.create_review_dialog("song-1")
    assert dlg is not None
    # Because send returned False, pending state was unlocked with an error message
    assert dlg.btn_publish.isEnabled() is True
    assert "未就绪" in dlg.feedback.text()
    dlg.close()
    window.close()


def test_review_dialog_builds_omit_pitch_publish_command() -> None:
    _get_app()
    commands: list[WorkerCommand] = []
    song = SongSummary(
        song_id="song-lp",
        display_name="Linkin Park - In the End",
        artist="Linkin Park",
        title="In the End",
        source_path="E:/Media/Linkin Park - In the End.mp3",
        input_sha256="sha-lp",
        draft_status=SongDraftStatus.REVIEW,
        lyrics_source=LyricsSource.LOCAL_ASR,
        pitch_source=PitchSource.AUTO_F0,
        review_flags=(ReviewFlag.ASR_LYRICS_UNVERIFIED, ReviewFlag.PITCH_LOW_COVERAGE),
    )
    dlg = ReviewDialog(
        song,
        initial_lyrics="[00:01.00]It starts with one",
        on_command=commands.append,
    )
    dlg.radio_omit_pitch.setChecked(True)
    cmd = dlg.build_save_command(publish_now=True)
    assert isinstance(cmd, SaveReviewCommand)
    assert cmd.pitch_action == "omit"
    assert cmd.publish_now is True
    assert cmd.lyrics_text == "[00:01.00]It starts with one"
    dlg.close()


def test_settings_dialog_roundtrips_worker_settings_and_uses_snapshot_gpus(tmp_path: Path) -> None:
    _get_app()
    commands: list[WorkerCommand] = []
    initial = WorkerSettings(
        separation_profile=SeparationProfile.FAST_GPU,
        accompaniment_format=AccompanimentFormat.FLAC,
        release_policy=ReleasePolicy.DIRECT_ALL,
        proxy_url="http://127.0.0.1:7890",
        force_cpu=True,
    )
    dlg = SettingsDialog(initial, available_gpus=(), on_command=commands.append)
    restored = dlg.to_state()
    assert restored == initial
    assert restored.separation_profile.model_id == "uvr-voc-ft"
    assert not hasattr(restored, "shengyu_exe_path")
    assert dlg.btn_export_diagnostics.text() == "导出诊断报告"
    dlg.btn_export_diagnostics.click()
    assert isinstance(commands[-1], ExportDiagnosticsCommand)
    dlg.close()

    # MainWindow passes SnapshotEvent.gpus (GpuOption) into SettingsDialog
    ws = PortableWorkspace(tmp_path)
    window = MainWindow(ws, on_command=commands.append)
    gpus = (
        GpuOption("NVIDIA GeForce RTX 4060", 8 * 1024**3, True),
        GpuOption("Intel(R) UHD Graphics", 128 * 1024**2, False),
    )
    window.apply_event(SnapshotEvent(songs=(), batches=(), gpus=gpus))
    sdlg = window.create_settings_dialog()
    assert sdlg.to_state().preferred_gpu == ""
    assert sdlg.to_state().force_cpu is False

    rtx_idx = sdlg.combo_device.findData("gpu:NVIDIA GeForce RTX 4060")
    uhd_idx = sdlg.combo_device.findData("gpu:Intel(R) UHD Graphics")
    assert rtx_idx >= 0 and uhd_idx >= 0
    assert "集成显卡" in sdlg.combo_device.itemText(uhd_idx)
    sdlg.combo_device.setCurrentIndex(rtx_idx)
    chosen = sdlg.to_state()
    assert chosen.preferred_gpu == "NVIDIA GeForce RTX 4060"
    assert chosen.force_cpu is False
    sdlg.close()
    window.close()


def test_gui_never_creates_missing_directories_and_settings_has_no_adapter_imports(
    tmp_path: Path,
) -> None:
    _get_app()
    ws = PortableWorkspace(tmp_path / "portable")
    # S1/R4: Creating MainWindow and trying to open a non-existent folder must NOT create it
    window = MainWindow(ws)
    missing = ws.batch_dir("B0001") / "missing-song"
    assert window._open_path(missing) is False
    assert not missing.exists()
    assert not ws.output_dir.exists()
    assert "不存在" in window.lbl_status.text()

    # Clicking missing folder from HistoryDialog updates dialog notice without creating dir
    hist = window.create_history_dialog()
    assert window._open_path(ws.vocals_dir) is False
    assert not ws.vocals_dir.exists()
    assert "不存在" in hist.lbl_notice.text()
    hist.close()
    window.close()

    # S1: app.py must not call ensure_directories
    app_src = (
        Path(__file__).resolve().parents[2] / "src" / "songforge" / "app.py"
    ).read_text(encoding="utf-8")
    assert "ensure_directories" not in app_src

    # S2: settings_dialog.py must not import songforge.adapters
    settings_path = (
        Path(__file__).resolve().parents[2] / "src" / "songforge" / "ui" / "settings_dialog.py"
    )
    tree = ast.parse(settings_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(not alias.name.startswith("songforge.adapters") for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("songforge.adapters")


def test_forced_publish_stays_visible_in_review_filter_and_history_while_ordinary_history_stays_out(
    tmp_path: Path,
) -> None:
    _get_app()
    ws = PortableWorkspace(tmp_path)
    window = MainWindow(ws)

    ordinary = SongSummary(
        song_id="song-clean",
        display_name="Clean Band - Done Song",
        artist="Clean Band",
        title="Done Song",
        source_path="E:/Media/Clean.mp3",
        input_sha256="sha-clean",
        draft_status=SongDraftStatus.PUBLISHED,
        published_revision=1,
        published_batch_id="B0001",
        separation_state="done",
        lyrics_state="done",
        lyrics_source=LyricsSource.LRCLIB,
        pitch_state="done",
        pitch_source=PitchSource.AUTO_F0,
        progress_pct=100,
    )
    forced = SongSummary(
        song_id="song-forced",
        display_name="Rock Band - Forced Song",
        artist="Rock Band",
        title="Forced Song",
        source_path="E:/Media/Forced.mp3",
        input_sha256="sha-forced",
        draft_status=SongDraftStatus.PUBLISHED,
        published_revision=1,
        published_batch_id="B0001",
        separation_state="done",
        lyrics_state="review",
        lyrics_source=LyricsSource.LOCAL_ASR,
        pitch_state="review",
        pitch_source=PitchSource.AUTO_F0,
        review_flags=(ReviewFlag.ASR_LYRICS_UNVERIFIED, ReviewFlag.PITCH_UNSTABLE),
        forced_publish=True,
        progress_pct=100,
    )
    missing_lyrics = SongSummary(
        song_id="song-nolrc",
        display_name="Indie - Missing LRC",
        artist="Indie",
        title="Missing LRC",
        source_path="E:/Media/NoLrc.mp3",
        input_sha256="sha-nolrc",
        draft_status=SongDraftStatus.REVIEW,
        separation_state="done",
        lyrics_state="review",
        lyrics_source=LyricsSource.NONE,
        pitch_state="done",
        pitch_source=PitchSource.AUTO_F0,
        review_flags=(ReviewFlag.LYRICS_MISSING,),
        progress_pct=100,
    )
    batch = BatchSummary(
        batch_id="B0001",
        folder_path=str(ws.batch_dir("B0001")),
        song_count=2,
        total_bytes=20_000_000,
        song_ids=("song-clean", "song-forced"),
    )

    window.apply_event(SnapshotEvent(songs=(ordinary, forced, missing_lyrics), batches=(batch,)))

    # Default active queue shows ONLY unfinished song (ordinary & forced stay in History)
    assert window.lbl_kpi_queue.text() == "1"
    assert window.lbl_kpi_done.text() == "2"
    assert window.lbl_kpi_review.text() == "2"  # missing_lyrics + forced-published
    assert window.table.rowCount() == 1
    assert window.table.item(0, 0).text() == "Indie - Missing LRC"
    # Missing lyrics hides the force-publish button!
    assert _action_button_texts(window.table, 0, 5) == ["校对"]

    # Clicking 待校对 KPI shows BOTH missing_lyrics and forced-published, NEVER ordinary history
    window._on_filter_card_clicked("review")
    assert window._queue_stack.currentIndex() == 1
    assert window.table.rowCount() == 2
    shown_names = [window.table.item(r, 0).text() for r in range(window.table.rowCount())]
    assert shown_names == ["Rock Band - Forced Song", "Indie - Missing LRC"]
    assert "Clean Band - Done Song" not in shown_names
    assert "待校对" in window.table.item(0, 4).text()
    assert _action_button_texts(window.table, 0, 5) == ["校对"]

    # Even when active queue becomes 0, 待校对 filter still opens table for forced-published song
    window.apply_event(SnapshotEvent(songs=(ordinary, forced), batches=(batch,)))
    assert window.lbl_kpi_queue.text() == "0"
    assert window.lbl_kpi_review.text() == "1"
    assert window._queue_stack.currentIndex() == 1
    assert window.table.rowCount() == 1
    assert window.table.item(0, 0).text() == "Rock Band - Forced Song"

    # Resetting filter returns to empty active queue (ordinary history does NOT re-enter)
    window._reset_filters()
    assert window.table.rowCount() == 0
    assert window._queue_stack.currentIndex() == 0

    # HistoryDialog shows 待校对 + specific reason + edit entry for forced song
    edited: list[str] = []
    hist = window.create_history_dialog()
    hist._on_edit_song = edited.append
    assert hist.table.rowCount() == 2
    # History lists newest first -> forced is row 0, ordinary is row 1
    assert hist.table.item(0, 0).text() == "Rock Band - Forced Song"
    subtitle = str(hist.table.item(0, 0).data(SUBTITLE_ROLE))
    assert "待校对" in subtitle and "语音识别" in subtitle
    assert "待校对" in hist.table.item(0, 1).text()
    assert "校对" in _action_button_texts(hist.table, 0, 2)
    cell_btns = hist.table.cellWidget(0, 2).findChildren(QPushButton)
    next(b for b in cell_btns if b.text() == "校对").click()
    assert edited == ["song-forced"]

    # Ordinary song in History has no 待校对 label
    assert hist.table.item(1, 0).text() == "Clean Band - Done Song"
    assert "待校对" not in hist.table.item(1, 1).text()

    # Published song with manual_draft=True also enters 待校对 count/filter and History 待校对
    draft_published = SongSummary(
        song_id="song-drafted",
        display_name="Jazz Trio - Draft Song",
        artist="Jazz Trio",
        title="Draft Song",
        source_path="E:/Media/Jazz.mp3",
        input_sha256="sha-jazz",
        draft_status=SongDraftStatus.PUBLISHED,
        published_revision=1,
        published_batch_id="B0001",
        manual_draft=True,
        progress_pct=100,
    )
    window.apply_event(SnapshotEvent(songs=(ordinary, draft_published), batches=(batch,)))
    assert window.lbl_kpi_queue.text() == "0"
    assert window.lbl_kpi_review.text() == "1"
    window._on_filter_card_clicked("review")
    assert window.table.rowCount() == 1
    assert window.table.item(0, 0).text() == "Jazz Trio - Draft Song"
    assert "待校对" in hist.table.item(0, 1).text()
    assert "草稿" in str(hist.table.item(0, 0).data(SUBTITLE_ROLE))
    hist.close()
    window.close()


def test_main_window_empty_state_kpi_filter_search_and_history_archive(tmp_path: Path) -> None:
    _get_app()
    ws = PortableWorkspace(tmp_path)
    window = MainWindow(ws)
    assert window._queue_stack.currentIndex() == 0
    assert window.batch_frame.isHidden() is True
    assert window.btn_empty_history.isHidden() is True

    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "worker_events.jsonl"
    first_line = fixture.read_text(encoding="utf-8").splitlines()[0]
    window.apply_event(deserialize_event(first_line))
    assert window._queue_stack.currentIndex() == 1
    assert window.table.rowCount() == 1
    assert window.batch_frame.isHidden() is False

    # Filter by "review" KPI card keeps the review item; "failed" shows filtered-empty
    window._on_filter_card_clicked("review")
    assert window.table.rowCount() == 1
    assert window.table.item(0, 0).text() == "Linkin Park - In the End"

    window._on_filter_card_clicked("failed")
    assert window.table.rowCount() == 0
    assert window._queue_stack.currentIndex() == 2

    # Reset restores active queue
    window._reset_filters()
    assert window.table.rowCount() == 1
    assert window._queue_stack.currentIndex() == 1

    # Search with no match switches to filtered-empty state
    window.search_input.setText("nonexistent-track-xyz")
    assert window.table.rowCount() == 0
    assert window._queue_stack.currentIndex() == 2
    window._reset_filters()

    # Once the review song is confirmed & published, it leaves center queue into History
    hist = window.create_history_dialog()
    assert hist.table.rowCount() == 1
    published_lp = SongSummary(
        song_id="song-linkinpark",
        display_name="Linkin Park - In the End",
        artist="Linkin Park",
        title="In the End",
        source_path="E:/Media/Linkin Park - In the End.mp3",
        input_sha256="sha-lp",
        draft_status=SongDraftStatus.PUBLISHED,
        published_revision=2,
        published_batch_id="B0001",
        separation_state="done",
        lyrics_state="done",
        lyrics_source=LyricsSource.MANUAL,
        pitch_state="done",
        pitch_source=PitchSource.MANUAL,
        manual_lyrics_locked=True,
        progress_pct=100,
    )
    window.apply_event(SongUpdatedEvent(song=published_lp))
    assert window.table.rowCount() == 0
    assert window._queue_stack.currentIndex() == 0
    assert window.lbl_kpi_queue.text() == "0"
    assert window.lbl_kpi_done.text() == "2"
    assert window.btn_empty_history.isHidden() is False
    assert hist.table.rowCount() == 2

    # History dialog supports search & batch filtering
    hist.search_input.setText("Bon Jovi")
    assert hist.table.rowCount() == 1
    hist.search_input.clear()
    assert hist.table.rowCount() == 2
    hist.close()
    window.close()


def test_background_model_progress_preserves_the_song_progress(tmp_path):
    _get_app()
    window = MainWindow(PortableWorkspace(tmp_path))
    song = SongSummary("id", "Song", "", "Song", "demo.wav", "sha", SongDraftStatus.PENDING)
    try:
        window.apply_event(SnapshotEvent((song,), (), active_task_id="task"))
        window.apply_event(TaskProgressEvent("task", "id", "pitch", 80, "正在提取音高"))
        window.apply_event(ModelProgressEvent("batch", "swift-f0-0.3.0", 25, "准备模型 25%"))
        assert window.progress_bar.value() == 80
        assert window.lbl_status.text() == "正在提取音高"
        assert "25%" in window.lbl_model_progress.text()
        assert not window.lbl_model_progress.isHidden()
        window.apply_event(ModelStatusEvent(()))
        assert window.lbl_model_progress.isHidden()
    finally:
        window.close()


def test_model_progress_event_and_persistent_batch_warnings(tmp_path: Path) -> None:
    _get_app()
    commands: list[WorkerCommand] = []
    ws = PortableWorkspace(tmp_path)
    window = MainWindow(ws, on_command=commands.append)

    window.apply_event(
        ModelStatusEvent(
            models=(
                ModelStatusItem("mel-kim-fp16", "vocals", False, False, 464_050_097),
                ModelStatusItem("swift-f0-0.3.0", "pitch", True, True, 135_090),
            )
        )
    )
    assert window.model_banner.isHidden() is False
    window.btn_prepare_models.click()
    assert isinstance(commands[-1], DownloadModelCommand)
    assert commands[-1].model_id == "mel-kim-fp16"

    # S7: Dedicated ModelProgressEvent updates progress without toggling batch-running state
    sdlg = window.create_settings_dialog(tab_index=2)
    window._active_settings_dialog = sdlg
    try:
        window.apply_event(
            ModelProgressEvent(
                request_id="dl-1",
                model_id="mel-kim-fp16",
                progress_pct=55,
                message_zh="正在准备模型 mel-kim-fp16 (55%)",
            )
        )
        assert window.progress_bar.value() == 55
        assert window.btn_start.isEnabled() is True
        assert "55%" in sdlg.lbl_settings_feedback.text()

        window.apply_event(
            ModelStatusEvent(
                models=(
                    ModelStatusItem("mel-kim-fp16", "vocals", True, True, 464_050_097),
                    ModelStatusItem("swift-f0-0.3.0", "pitch", True, True, 135_090),
                )
            )
        )
        assert window.model_banner.isHidden() is True
        assert "已就绪 2 / 2 项" in sdlg.lbl_model_summary.text()
    finally:
        window._active_settings_dialog = None
        sdlg.close()

    # Persistent batch_warnings survive status bar updates from TaskProgressEvent / LogEvent
    window.apply_event(
        SnapshotEvent(
            songs=(),
            batches=(),
            batch_warnings=("Output/B0001 中发现未记录文件，已跳过覆盖",),
        )
    )
    assert window.batch_warning_banner.isHidden() is False
    assert "Output/B0001" in window.batch_warning_banner.lbl_warnings.text()

    window.apply_event(
        TaskProgressEvent(
            task_id="t-1",
            song_id="s-1",
            stage="separation",
            progress_pct=30,
            message_zh="正在分离人声",
        )
    )
    window.apply_event(LogEvent(level="info", message_zh="常规状态更新"))
    assert window.batch_warning_banner.isHidden() is False
    assert "Output/B0001" in window.batch_warning_banner.lbl_warnings.text()

    # Empty batch_warnings in a newer SnapshotEvent clears the banner
    window.apply_event(SnapshotEvent(songs=(), batches=(), batch_warnings=()))
    assert window.batch_warning_banner.isHidden() is True

    window.apply_event(
        DiagnosticsExportedEvent(
            request_id="d1",
            file_path=str(tmp_path / "Logs" / "diagnostics.txt"),
            message_zh="诊断报告已导出",
        )
    )
    assert "diagnostics.txt" in window.lbl_status.text()

    assert default_worker_module_args(tmp_path, frozen=True) == [
        "--worker",
        "--root",
        str(tmp_path),
    ]
    assert default_worker_module_args(tmp_path, frozen=False) == [
        "-m",
        "songforge.worker",
        "--root",
        str(tmp_path),
    ]
    window.close()


def test_failed_row_allows_deleting_unpublished_song_only(tmp_path: Path, monkeypatch) -> None:
    _get_app()
    commands: list[WorkerCommand] = []
    window = MainWindow(PortableWorkspace(tmp_path), on_command=commands.append)

    unpublished_failed = SongSummary(
        song_id="song-fail",
        display_name="Queen - Somebody to Love",
        artist="Queen",
        title="Somebody to Love",
        source_path=str(tmp_path / "Input" / "missing.flac"),
        input_sha256="sha-fail",
        draft_status=SongDraftStatus.FAILED,
        hard_errors=("[Errno 2] No such file or directory",),
    )
    published_failed = SongSummary(
        song_id="song-pub-fail",
        display_name="Band - Rerun Failed",
        artist="Band",
        title="Rerun Failed",
        source_path=str(tmp_path / "Input" / "pub.mp3"),
        input_sha256="sha-pub",
        draft_status=SongDraftStatus.FAILED,
        published_revision=1,
        published_batch_id="B0001",
        hard_errors=("重跑失败",),
    )
    window.apply_event(SnapshotEvent(songs=(unpublished_failed, published_failed), batches=()))

    assert _action_button_texts(window.table, 0, 5) == ["查看原因", "删除"]
    assert _action_button_texts(window.table, 1, 5) == ["查看原因"]

    replies = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: next(replies))
    del_btn = next(
        b for b in window.table.cellWidget(0, 5).findChildren(QPushButton) if b.text() == "删除"
    )
    del_btn.click()
    assert not commands
    del_btn.click()
    assert len(commands) == 1
    assert isinstance(commands[0], DeleteSongCommand)
    assert commands[0].song_id == "song-fail"
    window.close()
