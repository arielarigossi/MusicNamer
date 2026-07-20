import os
import sys
from typing import Any, Dict, List, Tuple

import acoustid
import musicbrainzngs
from PyQt5.QtCore import QSize, Qt
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import __app_name__, __version__
from .helpers import clean_filename, title_case
from .workers import MetadataWorker, RenameWorker, ScanWorker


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
        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.setMinimumSize(QSize(1200, 800))
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        top = QHBoxLayout()
        self.folder_label = QLabel("No folder selected.")
        self.browse_btn = QPushButton("Browse Folder...")
        self.browse_btn.clicked.connect(self.browse_folder)
        top.addWidget(self.folder_label, 1)
        top.addWidget(self.browse_btn)
        main_layout.addLayout(top)

        settings = QHBoxLayout()

        self.api_group = QGroupBox("API Credentials")
        api_form = QFormLayout(self.api_group)

        self.acoustid_api_input = QLineEdit()
        self.test_acoustid_btn = QPushButton("Test Key")
        self.test_acoustid_btn.clicked.connect(self.test_acoustid_api)
        acoustid_layout = QHBoxLayout()
        acoustid_layout.addWidget(self.acoustid_api_input)
        acoustid_layout.addWidget(self.test_acoustid_btn)
        api_form.addRow("AcoustID Key:", acoustid_layout)

        api_form.addRow(QLabel("<b>MusicBrainz API (Required)</b>"))
        self.mb_app_name_input = QLineEdit()
        self.mb_app_version_input = QLineEdit()
        self.mb_contact_email_input = QLineEdit()
        api_form.addRow("Your App Name:", self.mb_app_name_input)
        api_form.addRow("Your App Version:", self.mb_app_version_input)
        api_form.addRow("Your Contact Email:", self.mb_contact_email_input)
        settings.addWidget(self.api_group, 1)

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

        tbl_ctrl = QHBoxLayout()
        self.select_all_btn = QPushButton("Select All")
        self.deselect_all_btn = QPushButton("Deselect All")
        self.select_all_btn.clicked.connect(lambda: self.toggle_all_checkboxes(True))
        self.deselect_all_btn.clicked.connect(lambda: self.toggle_all_checkboxes(False))
        tbl_ctrl.addWidget(self.select_all_btn)
        tbl_ctrl.addWidget(self.deselect_all_btn)
        tbl_ctrl.addStretch()
        main_layout.addLayout(tbl_ctrl)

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

        bottom = QHBoxLayout()
        self.log_output = QWidget()
        from PyQt5.QtWidgets import QTextEdit
        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setFixedHeight(120)
        self.progress_bar = QProgressBar()
        bottom.addWidget(self.log_output, 3)
        bottom.addWidget(self.progress_bar, 1)
        main_layout.addLayout(bottom)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.toggle_controls(True)

    def test_acoustid_api(self):
        api_key = self.acoustid_api_input.text().strip()
        if not api_key:
            QMessageBox.warning(
                self, "Missing Key", "Please enter an AcoustID API key to test."
            )
            return

        self.log_message("Testing AcoustID API key...")
        self.setCursor(Qt.WaitCursor)
        try:
            acoustid.lookup(api_key, "this-is-an-invalid-fingerprint", 1)
            self.log_message("AcoustID API seems OK (unexpected success).")
            QMessageBox.information(
                self, "Success", "AcoustID API key appears to be valid."
            )
        except acoustid.WebServiceError as e:
            if "invalid fingerprint" in e.message:
                self.log_message(
                    f"AcoustID API OK. Received expected error: {e.message}"
                )
                QMessageBox.information(
                    self,
                    "Success",
                    f"Success! The API key is valid.\n(Received expected error: {e.message})",
                )
            else:
                self.log_message(f"AcoustID API Error: {e.message}")
                QMessageBox.critical(
                    self, "API Error", f"AcoustID API check failed:\n{e.message}"
                )
        except Exception as e:
            self.log_message(f"AcoustID connection failed: {e}")
            QMessageBox.critical(
                self, "Connection Error", f"Could not connect to AcoustID service:\n{e}"
            )
        finally:
            self.unsetCursor()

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
            self.log_message("MusicBrainz user-agent configured.")
            return True
        except Exception as e:
            self.log_message(f"Failed to set MusicBrainz agent: {e}")
            QMessageBox.critical(self, "Error", str(e))
            return False

    def load_settings(self):
        from PyQt5.QtCore import QSettings
        s = QSettings(__app_name__, "Settings")
        self.acoustid_api_input.setText(s.value("acoustid_key", "", type=str))
        self.mb_app_name_input.setText(
            s.value("mb_app_name", __app_name__, type=str)
        )
        self.mb_app_version_input.setText(
            s.value("mb_app_version", __version__, type=str)
        )
        self.mb_contact_email_input.setText(
            s.value("mb_contact_email", "your_email@example.com", type=str)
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
        from PyQt5.QtCore import QSettings
        s = QSettings(__app_name__, "Settings")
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
