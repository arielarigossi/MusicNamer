import os
from typing import Any, Dict, List, Tuple

import acoustid
from PyQt5.QtCore import QThread, pyqtSignal
from tinytag import TinyTag
from guessit import guessit

from .fingerprinter import Fingerprinter
from .helpers import clean_filename, is_audio_file, title_case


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

        if self.api_settings.get("enable_acoustid") and self.api_settings.get(
            "acoustid_key"
        ):
            try:
                self.log.emit("-> Trying AcoustID...")
                tag = TinyTag.get(path)
                duration = tag.duration
                if not duration:
                    self.log.emit(f"   No duration for {filename}")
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
                                    f"   AcoustID (score {score:.2f}) -> {artist} - {title}"
                                )
                                return artist, title
                        self.log.emit(
                            f"   AcoustID no good match (score {score:.2f})"
                        )
                    else:
                        error_msg = results.get("error", {}).get(
                            "message", "Unknown error"
                        )
                        self.log.emit(
                            f"   AcoustID status={status} (Error: {error_msg})"
                        )
            except acoustid.NoBackendError:
                self.log.emit("   AcoustID Error: fpcalc not found.")
            except Exception as e:
                self.log.emit(f"   AcoustID Exception: {e}")

        if self.api_settings.get("enable_musicbrainz"):
            try:
                self.log.emit("-> Trying MusicBrainz fuzzy search...")
                mb = Fingerprinter.query_musicbrainz_fuzzy(path)
                if mb:
                    self.log.emit(f"   MusicBrainz -> {mb[0]} - {mb[1]}")
                    return mb
                else:
                    self.log.emit("   MusicBrainz gave no match.")
            except Exception as e:
                self.log.emit(f"   MusicBrainz Exception: {e}")

        try:
            self.log.emit("-> Trying embedded tags...")
            tag = TinyTag.get(path)
            if tag and tag.artist and tag.title:
                self.log.emit(f"   Embedded tags -> {tag.artist} - {tag.title}")
                return tag.artist, tag.title
            self.log.emit("   No embedded tags.")
        except Exception as e:
            self.log.emit(f"   Tag-read Exception: {e}")

        try:
            self.log.emit("-> Trying filename guess...")
            base = os.path.splitext(filename)[0]
            guess = guessit(base)
            artist = guess.get("artist") or (guess.get("artists") or [None])[0]
            title = guess.get("title")
            if artist and title:
                self.log.emit(f"   guessit -> {artist} - {title}")
                return artist, title
            self.log.emit("   guessit failed.")
        except Exception as e:
            self.log.emit(f"   guessit Exception: {e}")

        self.log.emit(
            f"   Fallback -> Unknown Artist - {os.path.splitext(filename)[0]}"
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
                            f"Renamed: {os.path.basename(current_path)} -> {new_name}"
                        )
                        self.file_renamed.emit(row, new_path)
                        renamed_count += 1
                except Exception as e:
                    self.log.emit(f"Error renaming {current_path}: {e}")
            self.progress_updated.emit(int((i + 1) / total * 100))
        self.finished.emit(renamed_count)
        if not self._stop:
            self.log.emit("Rename finished.")
