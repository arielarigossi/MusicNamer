from typing import Optional, Tuple

import musicbrainzngs
from tinytag import TinyTag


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
