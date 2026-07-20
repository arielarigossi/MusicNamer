import os
import re
import sys
from typing import List, Tuple, Dict, Any, Optional

import acoustid
import musicbrainzngs
from PyQt5.QtCore import Qt, QSize, QSettings, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QMainWindow,
    QVBoxLayout,
    QWidget,
    QPushButton,
    QFileDialog,
    QCheckBox,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QLabel,
    QHBoxLayout,
    QMessageBox,
    QTextEdit,
    QGroupBox,
    QProgressBar,
    QLineEdit,
    QFormLayout,
    QStatusBar,
)
from tinytag import TinyTag
from guessit import guessit

# --- Default Configuration ---
DEFAULT_APP_NAME = "MusicNamer"
DEFAULT_APP_VERSION = "2.2"
DEFAULT_CONTACT_EMAIL = "your_email@example.com"


# --- Backend Fingerprinter ---
class Fingerprinter:
    @staticmethod
    def query_musicbrainz_fuzzy(file_path: str) -> Optional[Tuple[str, str]]:
        try:
            tag = TinyTag.get(file_path)
            if not (tag and (tag.title or tag.artist)):
                return None
            search_kwargs = {}
            if tag.artist:
                search_kwargs["artist"] = tag.artist
            if tag.title:
                search_kwargs["recording"] = tag.title
            result = musicbrainzngs.search_recordings(limit=5, **search_kwargs)
            recordings = result.get("recording-list", [])
            best = max(
                recordings, key=lambda r: int(r.get("ext:score", 0)), default=None
            )
            if best and int(best.get("ext:score", 0)) > 85:
                title = best.get("title")
                artist = "".join(
                    c.get("name", "") + c.get("joinphrase", "")
                    for c in best.get("artist-credit", [])
                ).strip()
                if artist and title:
                    return artist, title
        except Exception as e:
            print(f"MusicBrainz fuzzy search error: {e}")
        return None


# --- Helpers ---
def is_audio_file(name: str) -> bool:
    return name.lower().endswith(
        (".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".wma")
    )


def clean_filename(text: Optional[str]) -> str:
    if text is None:
        return ""
    return re.sub(r'[\\/*?:"<>|]', "", text).strip()


def title_case(text: str) -> str:
    if not text:
        return text
    base, ext = os.path.splitext(text)
    parts = base.split(" - ", 1)
    if len(parts) == 2:
        return f"{parts[0].title()} - {parts[1].title()}{ext}"
    return f"{base.title()}{ext}"


# --- Workers ---
class ScanWorker(QThread):
    file_found = pyqtSignal(str)
    progress_updated = pyqtSignal(int)
    finished = pyqtSignal(int)
    log = pyqtSignal(str)

    def __init__(self, folder: str, include_sub: bool):
        super().__init__()
        self.folder = folder
        self.include_sub = include_sub
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        self.log.emit("Starting file scan...")
        files = []
        try:
            if self.include_sub:
                for root, _, fs in os.walk(self.folder):
                    if self._stop:
                        break
                    for f in fs:
                        if is_audio_file(f):
                            files.append(os.path.join(root, f))
            else:
                for f in os.listdir(self.folder):
                    if self._stop:
                        break
                    p = os.path.join(self.folder, f)
                    if os.path.isfile(p) and is_audio_file(f):
                        files.append(p)
        except Exception as e:
            self.log.emit(f"Error scanning: {e}")

        total = len(files)
        self.log.emit(f"Found {total} audio files.")
        for i, path in enumerate(files):
            if self._stop:
                break
            self.file_found.emit(path)
            self.progress_updated.emit(int((i + 1) / total * 100))
        self.finished.emit(total)
        if not self._stop:
            self.log.emit("Scan finished.")


class MetadataWorker(QThread):
    row_done = pyqtSignal(int, str, str, str)
    progress_updated = pyqtSignal(int)
    log = pyqtSignal(str)
    finished = pyqtSignal()

    def __init__(
        self,
        files: List[Tuple[int, str]],
        api_settings: Dict[str, Any],
        title_style: bool,
    ):
        super().__init__()
        self.files_to_process = files
        self.api_settings = api_settings
        self.title_style = title_style
        self._stop = False

    def stop(self):
        self._stop = True

    def _get_metadata_for_file(self, path: str) -> Tuple[str, str]:
        filename = os.path.basename(path)

        # 1) AcoustID Fingerprinting
        if self.api_settings.get("enable_acoustid") and self.api_settings.get(
            "acoustid_key"
        ):
            try:
                self.log.emit("-> Trying AcoustID...")
                tag = TinyTag.get(path)
                duration = tag.duration
                if not duration:
                    self.log.emit(f"   ✗ No duration for {filename}")
                else:
                    results = acoustid.lookup(
                        self.api_settings["acoustid_key"],
                        path,
                        int(duration),
                        meta="recordings artists",
                    )
                    status = results.get("status")
                    if status == "ok" and results.get("results"):
                        top = results["results"][0]
                        score = top.get("score", 0)
                        if score > 0.6 and top.get("recordings"):
                            rec = top["recordings"][0]
                            title = rec.get("title")
                            artist = " & ".join(
                                a.get("name", "") for a in rec.get("artists", [])
                            )
                            if artist and title:
                                self.log.emit(
                                    f"   ✓ AcoustID (score {score:.2f}) → {artist} – {title}"
                                )
                                return artist, title
                        self.log.emit(
                            f"   ✗ AcoustID no good match (score {score:.2f})"
                        )
                    else:
                        error_msg = results.get("error", {}).get(
                            "message", "Unknown error"
                        )
                        self.log.emit(
                            f"   ✗ AcoustID status={status} (Error: {error_msg})"
                        )
            except acoustid.NoBackendError:
                self.log.emit("   ✗ AcoustID Error: fpcalc not found.")
            except Exception as e:
                self.log.emit(f"   ✗ AcoustID Exception: {e}")

        # 2) MusicBrainz Fuzzy Search
        if self.api_settings.get("enable_musicbrainz"):
            try:
                self.log.emit("-> Trying MusicBrainz fuzzy search...")
                mb = Fingerprinter.query_musicbrainz_fuzzy(path)
                if mb:
                    self.log.emit(f"   ✓ MusicBrainz → {mb[0]} – {mb[1]}")
                    return mb
                else:
                    self.log.emit("   ✗ MusicBrainz gave no match.")
            except Exception as e:
                self.log.emit(f"   ✗ MusicBrainz Exception: {e}")

        # 3) Local File Tags
        try:
            self.log.emit("-> Trying embedded tags...")
            tag = TinyTag.get(path)
            if tag and tag.artist and tag.title:
                self.log.emit(f"   ✓ Embedded tags → {tag.artist} – {tag.title}")
                return tag.artist, tag.title
            self.log.emit("   ✗ No embedded tags.")
        except Exception as e:
            self.log.emit(f"   ✗ Tag-read Exception: {e}")

        # 4) Filename Guessing
        try:
            self.log.emit("-> Trying filename guess...")
            base = os.path.splitext(filename)[0]
            guess = guessit(base)
            artist = guess.get("artist") or (guess.get("artists") or [None])[0]
            title = guess.get("title")
            if artist and title:
                self.log.emit(f"   ✓ guessit → {artist} – {title}")
                return artist, title
            self.log.emit("   ✗ guessit failed.")
        except Exception as e:
            self.log.emit(f"   ✗ guessit Exception: {e}")

        # 5) Fallback
        self.log.emit(
            f"   ✓ Fallback → Unknown Artist – {os.path.splitext(filename)[0]}"
        )
        return "Unknown Artist", os.path.splitext(filename)[0]

    def run(self):
        self.log.emit("Starting metadata lookup...")
        total = len(self.files_to_process)
        for i, (row_idx, path) in enumerate(self.files_to_process):
            if self._stop:
                break
            self.log.emit(f"Processing ({i + 1}/{total}): {os.path.basename(path)}")
            artist, title = self._get_metadata_for_file(path)
            clean_artist = clean_filename(artist)
            clean_title = clean_filename(title)
            ext = os.path.splitext(path)[1]
            proposed_name = f"{clean_artist} - {clean_title}{ext}"
            if self.title_style:
                proposed_name = title_case(proposed_name)
            self.row_done.emit(row_idx, clean_artist, clean_title, proposed_name)
            self.progress_updated.emit(int((i + 1) / total * 100))
        self.finished.emit()
        if not self._stop:
            self.log.emit("Metadata lookup finished.")


class RenameWorker(QThread):
    file_renamed = pyqtSignal(int, str)
    progress_updated = pyqtSignal(int)
    log = pyqtSignal(str)
    finished = pyqtSignal(int)

    def __init__(self, files_to_rename: List[Tuple[int, str, str]]):
        super().__init__()
        self.files_to_rename = files_to_rename
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        self.log.emit(f"Starting rename of {len(self.files_to_rename)} files...")
        total = len(self.files_to_rename)
        renamed_count = 0
        for i, (row, current_path, new_name) in enumerate(self.files_to_rename):
            if self._stop:
                break
            dir_path = os.path.dirname(current_path)
            new_path = os.path.join(dir_path, new_name)
            if current_path == new_path:
                self.log.emit(f"Skipped row {row + 1}: name unchanged.")
            else:
                try:
                    if os.path.exists(new_path):
                        self.log.emit(f"Target exists, skipping: {new_name}")
                    else:
                        os.rename(current_path, new_path)
                        self.log.emit(
                            f"Renamed: {os.path.basename(current_path)} → {new_name}"
                        )
                        self.file_renamed.emit(row, new_path)
                        renamed_count += 1
                except Exception as e:
                    self.log.emit(f"Error renaming {current_path}: {e}")
            self.progress_updated.emit(int((i + 1) / total * 100))
        self.finished.emit(renamed_count)
        if not self._stop:
            self.log.emit("Rename finished.")


# --- GUI ---
class EditableTableWidget(QTableWidget):
    def __init__(self, parent: "AudioRenamerGUI"):
        super().__init__(parent)
        self.parent_gui = parent
        self._is_updating = False
        self.itemChanged.connect(self.on_item_changed)

    def on_item_changed(self, item: QTableWidgetItem):
        if self._is_updating or not self.parent_gui:
            return
        row, col = item.row(), item.column()
        if col in (2, 3):
            self.parent_gui.update_proposed_name_for_row(row)


class AudioRenamerGUI(QMainWindow):
    def __init__(self):
        super().__init__()
        self.files: List[str] = []
        self.scan_worker = None
        self.meta_worker = None
        self.rename_worker = None
        self.init_ui()
        self.load_settings()

    def init_ui(self):
        self.setWindowTitle(f"{DEFAULT_APP_NAME} v{DEFAULT_APP_VERSION}")
        self.setMinimumSize(QSize(1200, 800))
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        # Folder selection
        top = QHBoxLayout()
        self.folder_label = QLabel("No folder selected.")
        self.browse_btn = QPushButton("Browse Folder...")
        self.browse_btn.clicked.connect(self.browse_folder)
        top.addWidget(self.folder_label, 1)
        top.addWidget(self.browse_btn)
        main_layout.addLayout(top)

        # Settings
        settings = QHBoxLayout()
        # API group
        self.api_group = QGroupBox("API Credentials")
        api_form = QFormLayout(self.api_group)

        # --- ENHANCEMENT: AcoustID Test Button ---
        self.acoustid_api_input = QLineEdit()
        self.test_acoustid_btn = QPushButton("Test Key")
        self.test_acoustid_btn.clicked.connect(self.test_acoustid_api)
        acoustid_layout = QHBoxLayout()
        acoustid_layout.addWidget(self.acoustid_api_input)
        acoustid_layout.addWidget(self.test_acoustid_btn)
        api_form.addRow("AcoustID Key:", acoustid_layout)
        # --- END ENHANCEMENT ---

        api_form.addRow(QLabel("<b>MusicBrainz API (Required)</b>"))
        self.mb_app_name_input = QLineEdit()
        self.mb_app_version_input = QLineEdit()
        self.mb_contact_email_input = QLineEdit()
        api_form.addRow("Your App Name:", self.mb_app_name_input)
        api_form.addRow("Your App Version:", self.mb_app_version_input)
        api_form.addRow("Your Contact Email:", self.mb_contact_email_input)
        settings.addWidget(self.api_group, 1)

        # Options group
        self.options_group = QGroupBox("Processing Options")
        opts = QVBoxLayout(self.options_group)
        self.enable_acoustid_checkbox = QCheckBox("Use AcoustID (Fingerprinting)")
        self.enable_musicbrainz_checkbox = QCheckBox(
            "Use MusicBrainz (Metadata Search)"
        )
        self.title_case_checkbox = QCheckBox("Apply Title Case to New Filenames")
        self.include_sub_checkbox = QCheckBox("Scan Subfolders")
        opts.addWidget(self.enable_acoustid_checkbox)
        opts.addWidget(self.enable_musicbrainz_checkbox)
        opts.addWidget(self.title_case_checkbox)
        opts.addWidget(self.include_sub_checkbox)
        opts.addStretch()
        settings.addWidget(self.options_group, 1)
        main_layout.addLayout(settings)

        # Action buttons
        actions = QHBoxLayout()
        self.scan_btn = QPushButton("1. Scan Files")
        self.scan_btn.clicked.connect(self.start_scan)
        self.get_meta_btn = QPushButton("2. Get Metadata")
        self.get_meta_btn.clicked.connect(self.start_metadata)
        self.rename_btn = QPushButton("3. Rename Files")
        self.rename_btn.clicked.connect(self.start_rename)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.clicked.connect(self.stop_all_workers)
        actions.addWidget(self.scan_btn)
        actions.addWidget(self.get_meta_btn)
        actions.addWidget(self.rename_btn)
        actions.addStretch()
        actions.addWidget(self.stop_btn)
        main_layout.addLayout(actions)

        # Table controls
        tbl_ctrl = QHBoxLayout()
        self.select_all_btn = QPushButton("Select All")
        self.deselect_all_btn = QPushButton("Deselect All")
        self.select_all_btn.clicked.connect(lambda: self.toggle_all_checkboxes(True))
        self.deselect_all_btn.clicked.connect(lambda: self.toggle_all_checkboxes(False))
        tbl_ctrl.addWidget(self.select_all_btn)
        tbl_ctrl.addWidget(self.deselect_all_btn)
        tbl_ctrl.addStretch()
        main_layout.addLayout(tbl_ctrl)

        # Table
        self.table = EditableTableWidget(self)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(
            ["", "Current Filename", "Artist", "Title", "Proposed Filename"]
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setColumnWidth(2, 200)
        self.table.setColumnWidth(3, 200)
        main_layout.addWidget(self.table)

        # Log & progress
        bottom = QHBoxLayout()
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setFixedHeight(120)
        self.progress_bar = QProgressBar()
        bottom.addWidget(self.log_output, 3)
        bottom.addWidget(self.progress_bar, 1)
        main_layout.addLayout(bottom)

        # Status bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.toggle_controls(True)

    # --- ENHANCEMENT: Method to test AcoustID API ---
    def test_acoustid_api(self):
        """
        Tests the AcoustID API key by sending a dummy request.
        A valid key will return an 'invalid fingerprint' error, which we
        interpret as a success for the key's validity.
        """
        api_key = self.acoustid_api_input.text().strip()
        if not api_key:
            QMessageBox.warning(
                self, "Missing Key", "Please enter an AcoustID API key to test."
            )
            return

        self.log_message("Testing AcoustID API key...")
        self.setCursor(Qt.WaitCursor)
        try:
            # We send an invalid fingerprint on purpose. A successful response
            # for a valid key is an error complaining about the fingerprint.
            acoustid.lookup(api_key, "this-is-an-invalid-fingerprint", 1)
            # This part should not be reached, but if it does, it's not a failure.
            self.log_message("✓ AcoustID API seems OK (unexpected success).")
            QMessageBox.information(
                self, "Success", "AcoustID API key appears to be valid."
            )
        except acoustid.WebServiceError as e:
            # This is the expected outcome for a valid key.
            if "invalid fingerprint" in e.message:
                self.log_message(
                    f"✓ AcoustID API OK. Received expected error: {e.message}"
                )
                QMessageBox.information(
                    self,
                    "Success",
                    f"Success! The API key is valid.\n(Received expected error: {e.message})",
                )
            else:
                # Any other web service error is a real problem (e.g., invalid key).
                self.log_message(f"✗ AcoustID API Error: {e.message}")
                QMessageBox.critical(
                    self, "API Error", f"AcoustID API check failed:\n{e.message}"
                )
        except Exception as e:
            # Catches network errors etc.
            self.log_message(f"✗ AcoustID connection failed: {e}")
            QMessageBox.critical(
                self, "Connection Error", f"Could not connect to AcoustID service:\n{e}"
            )
        finally:
            self.unsetCursor()

    # --- END ENHANCEMENT ---

    def browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder")
        if folder:
            self.folder_label.setText(folder)
            self.log_message(f"Selected folder: {folder}")
            self.scan_btn.setEnabled(True)

    def start_scan(self):
        folder = self.folder_label.text()
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "Warning", "Please select a valid folder first.")
            return
        self.files.clear()
        self.table.setRowCount(0)
        self.toggle_controls(False)
        self.status_bar.showMessage("Scanning for audio files...")
        self.scan_worker = ScanWorker(folder, self.include_sub_checkbox.isChecked())
        self.scan_worker.file_found.connect(self.add_file_to_table)
        self.scan_worker.progress_updated.connect(self.progress_bar.setValue)
        self.scan_worker.log.connect(self.log_message)
        self.scan_worker.finished.connect(self.on_scan_finished)
        self.scan_worker.start()

    def start_metadata(self):
        if not self._setup_musicbrainz_agent():
            return
        selected = self.get_selected_rows()
        if not selected:
            QMessageBox.information(
                self, "Info", "No files selected for metadata lookup."
            )
            return
        self.toggle_controls(False)
        self.status_bar.showMessage("Fetching metadata...")
        self.meta_worker = MetadataWorker(
            selected, self.get_api_settings(), self.title_case_checkbox.isChecked()
        )
        self.meta_worker.row_done.connect(self.update_row_metadata)
        self.meta_worker.progress_updated.connect(self.progress_bar.setValue)
        self.meta_worker.log.connect(self.log_message)
        self.meta_worker.finished.connect(self.on_process_finished)
        self.meta_worker.start()

    def start_rename(self):
        files_to_rename = []
        for row, _ in self.get_selected_rows():
            proposed_item = self.table.item(row, 4)
            if proposed_item and proposed_item.text():
                files_to_rename.append((row, self.files[row], proposed_item.text()))
        if not files_to_rename:
            QMessageBox.information(
                self, "Info", "No files with proposed names are selected."
            )
            return
        reply = QMessageBox.question(
            self,
            "Confirm Rename",
            f"Are you sure you want to rename {len(files_to_rename)} files?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.toggle_controls(False)
            self.status_bar.showMessage("Renaming files...")
            self.rename_worker = RenameWorker(files_to_rename)
            self.rename_worker.file_renamed.connect(self.update_row_after_rename)
            self.rename_worker.progress_updated.connect(self.progress_bar.setValue)
            self.rename_worker.log.connect(self.log_message)
            self.rename_worker.finished.connect(self.on_rename_finished)
            self.rename_worker.start()

    def on_scan_finished(self, count: int):
        self.toggle_controls(True)
        self.status_bar.showMessage(f"Ready. Found {count} files.")

    def on_rename_finished(self, count: int):
        self.toggle_controls(True)
        self.status_bar.showMessage(f"Rename complete. {count} files changed.")
        if count > 0:
            QMessageBox.information(
                self, "Success", f"{count} files were successfully renamed."
            )

    def on_process_finished(self):
        self.toggle_controls(True)
        self.status_bar.showMessage("Ready.")

    def add_file_to_table(self, path: str):
        self.files.append(path)
        row = self.table.rowCount()
        self.table.insertRow(row)

        chk_w = QWidget()
        chk = QCheckBox()
        chk.setChecked(True)
        layout = QHBoxLayout(chk_w)
        layout.addWidget(chk)
        layout.setAlignment(Qt.AlignCenter)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table.setCellWidget(row, 0, chk_w)

        self.table.setItem(row, 1, QTableWidgetItem(os.path.basename(path)))

        for col in (2, 3, 4):
            self.table.setItem(row, col, QTableWidgetItem(""))

    def update_row_metadata(self, row: int, artist: str, title: str, new_name: str):
        self.table._is_updating = True
        self.table.item(row, 2).setText(artist)
        self.table.item(row, 3).setText(title)
        self.table.item(row, 4).setText(new_name)
        self.table._is_updating = False

    def update_row_after_rename(self, row: int, new_path: str):
        self.files[row] = new_path
        self.table.item(row, 1).setText(os.path.basename(new_path))
        self.table.item(row, 4).setText("")

    def update_proposed_name_for_row(self, row: int):
        artist_item = self.table.item(row, 2)
        title_item = self.table.item(row, 3)
        if not (artist_item and title_item):
            return
        artist = clean_filename(artist_item.text())
        title = clean_filename(title_item.text())
        ext = os.path.splitext(self.files[row])[1]
        new_name = f"{artist} - {title}{ext}"
        if self.title_case_checkbox.isChecked():
            new_name = title_case(new_name)

        self.table._is_updating = True
        proposed_item = self.table.item(row, 4)
        if proposed_item is None:
            proposed_item = QTableWidgetItem("")
            self.table.setItem(row, 4, proposed_item)
        proposed_item.setText(new_name)
        self.table._is_updating = False

    def get_selected_rows(self) -> List[Tuple[int, str]]:
        selected = []
        for i in range(self.table.rowCount()):
            chk = self.table.cellWidget(i, 0).findChild(QCheckBox)
            if chk and chk.isChecked():
                selected.append((i, self.files[i]))
        return selected

    def toggle_all_checkboxes(self, state: bool):
        for i in range(self.table.rowCount()):
            chk = self.table.cellWidget(i, 0).findChild(QCheckBox)
            if chk:
                chk.setChecked(state)

    def toggle_controls(self, enabled: bool):
        self.browse_btn.setEnabled(enabled)
        self.api_group.setEnabled(enabled)
        self.options_group.setEnabled(enabled)

        folder_ok = os.path.isdir(self.folder_label.text())
        self.scan_btn.setEnabled(enabled and folder_ok)

        has_files = self.table.rowCount() > 0
        self.get_meta_btn.setEnabled(enabled and has_files)
        self.rename_btn.setEnabled(enabled and has_files)
        self.select_all_btn.setEnabled(enabled and has_files)
        self.deselect_all_btn.setEnabled(enabled and has_files)

        self.stop_btn.setEnabled(not enabled)
        if enabled:
            self.progress_bar.setValue(0)

    def stop_all_workers(self):
        self.log_message("Stop requested.")
        if self.scan_worker:
            self.scan_worker.stop()
        if self.meta_worker:
            self.meta_worker.stop()
        if self.rename_worker:
            self.rename_worker.stop()

    def log_message(self, msg: str):
        self.log_output.append(msg)

    def get_api_settings(self) -> Dict[str, Any]:
        return {
            "acoustid_key": self.acoustid_api_input.text().strip(),
            "enable_acoustid": self.enable_acoustid_checkbox.isChecked(),
            "enable_musicbrainz": self.enable_musicbrainz_checkbox.isChecked(),
        }

    def _setup_musicbrainz_agent(self) -> bool:
        app = self.mb_app_name_input.text().strip()
        ver = self.mb_app_version_input.text().strip()
        mail = self.mb_contact_email_input.text().strip()
        if not all((app, ver, mail)):
            QMessageBox.warning(
                self,
                "MusicBrainz API Error",
                "Please fill in all MusicBrainz API fields.",
            )
            return False
        try:
            musicbrainzngs.set_useragent(app, ver, mail)
            self.log_message("✓ MusicBrainz user-agent configured.")
            return True
        except Exception as e:
            self.log_message(f"✗ Failed to set MusicBrainz agent: {e}")
            QMessageBox.critical(self, "Error", str(e))
            return False

    def load_settings(self):
        s = QSettings(DEFAULT_APP_NAME, "Settings")
        self.acoustid_api_input.setText(s.value("acoustid_key", "", type=str))
        self.mb_app_name_input.setText(
            s.value("mb_app_name", DEFAULT_APP_NAME, type=str)
        )
        self.mb_app_version_input.setText(
            s.value("mb_app_version", DEFAULT_APP_VERSION, type=str)
        )
        self.mb_contact_email_input.setText(
            s.value("mb_contact_email", DEFAULT_CONTACT_EMAIL, type=str)
        )
        self.enable_acoustid_checkbox.setChecked(
            s.value("enable_acoustid", True, type=bool)
        )
        self.enable_musicbrainz_checkbox.setChecked(
            s.value("enable_musicbrainz", True, type=bool)
        )
        self.title_case_checkbox.setChecked(s.value("title_case", True, type=bool))
        self.include_sub_checkbox.setChecked(
            s.value("include_subfolders", True, type=bool)
        )
        self.restoreGeometry(s.value("geometry", b""))
        self.restoreState(s.value("windowState", b""))
        self.status_bar.showMessage("Ready. Please browse for a folder.")
        if self.mb_contact_email_input.text() == "your_email@example.com":
            self.log_message("WARNING: update your contact email for MusicBrainz!")

    def save_settings(self):
        s = QSettings(DEFAULT_APP_NAME, "Settings")
        s.setValue("acoustid_key", self.acoustid_api_input.text().strip())
        s.setValue("mb_app_name", self.mb_app_name_input.text().strip())
        s.setValue("mb_app_version", self.mb_app_version_input.text().strip())
        s.setValue("mb_contact_email", self.mb_contact_email_input.text().strip())
        s.setValue("enable_acoustid", self.enable_acoustid_checkbox.isChecked())
        s.setValue("enable_musicbrainz", self.enable_musicbrainz_checkbox.isChecked())
        s.setValue("title_case", self.title_case_checkbox.isChecked())
        s.setValue("include_subfolders", self.include_sub_checkbox.isChecked())
        s.setValue("geometry", self.saveGeometry())
        s.setValue("windowState", self.saveState())

    def closeEvent(self, event):
        self.save_settings()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    main_window = AudioRenamerGUI()
    main_window.show()
    sys.exit(app.exec_())
