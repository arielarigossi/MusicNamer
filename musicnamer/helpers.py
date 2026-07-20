import os
import re
from typing import Optional


AUDIO_EXTENSIONS = (".mp3", ".flac", ".wav", ".ogg", ".m4a", ".aac", ".wma")


def is_audio_file(name: str) -> bool:
    return name.lower().endswith(AUDIO_EXTENSIONS)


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
